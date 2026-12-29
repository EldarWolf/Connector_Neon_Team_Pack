"""Per-speaker forms belong to a memory branch, not to the transcript or the roster."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from connector_neon.air import writer_request_body
from connector_neon.assemble import PromptV2
from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.director.ensemble import ScenePacket
from connector_neon.director.scene_director import _director_body
from connector_neon.director.corrector import run_scene_corrector_llm
from connector_neon.director.scene_context import context_for_scene
from connector_neon.memory import active_commit, set_active_commit, write_commit
from connector_neon.memory.address import normalize_address, read_address
from connector_neon.panel import PanelApi
from connector_neon.panel.trace_diff import compare_traces
from connector_neon.review import TwoStepReview
from connector_neon.store import open_store


class AddressTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / 'campaign.json').write_text('{"id":"test","protagonist":{"id":"alex","name":"Алекс"}}', encoding='utf8')
        self.db = open_store(home / 'copy.db', create=True, shared=True)
        self.addCleanup(self.db.close)
        self.calls = {}

        def fake(role, route, body):
            self.calls[role] = body['messages']
            answer = {'arbiter': {'plausibility': 'trivial', 'reason': 'Беседа'},
                      'writer': {'story': 'Ответ.'}, 'corrector': {'summary': 'Беседа.'}}
            return {'choices': [{'message': {'content': json.dumps(answer.get(role, {}))}}]}

        self.pipe = TurnPipeline(self.db, load_campaign(home), PresetStore(home / 'routes.json'), llm_caller=fake)
        self.pipe.presets.save({'selector_mode': 'off', 'prose_mode': True, 'corrector_enabled': False})
        self.api = PanelApi(self.pipe, TwoStepReview(self.pipe))

        def seed(s):
            s['characters']['sheets'] = {
                'alex': {'name': 'Алекс'},
                'lia': {'name': 'Лия', 'relationship': 'Недавняя заметка.',
                        'relationships': {'alex': {'text': 'Знакомы.', 'revision': 13}}},
                'tara': {'name': 'Тара', 'protagonist_address': {'mode': 'formal', 'names': ['Сударь']}},
                'off': {'name': 'Сара', 'protagonist_address': {'mode': 'informal', 'names': ['Чужое']}},
            }

        self.base = write_commit(self.db, self.pipe.tree, seed)

    def state(self):
        return self.pipe.view.state(active_commit(self.db))

    def catalog(self):
        return {r['id']: r['protagonist_address'] for r in self.api._get_characters_catalog()['characters']}

    def save(self, data, **extra):
        return self.api.handle_post('/panel/api/character/save', dict(id='lia', protagonist_address=data, **extra))

    def test_patch_round_trip_and_clear_with_branch_restore(self):
        before = deepcopy(self.state())
        self.assertIsNone(self.catalog()['alex'])
        self.assertEqual(self.catalog()['lia'], {'mode': 'situational', 'names': []})
        code, result = self.save({'mode': 'informal', 'names': ' Айд,  Кот , , кот, Айд '}, expected_commit=self.base)
        self.assertEqual(code, 200)
        saved = result['commit_id']
        value = {'mode': 'informal', 'names': ['Айд', 'Кот']}
        self.assertEqual(self.catalog()['lia'], value)
        expected = deepcopy(before)
        expected['characters']['sheets']['lia']['protagonist_address'] = value
        self.assertEqual(self.state(), expected)
        self.assertEqual(self.save({'names': 'Мимо'}, expected_commit=self.base)[0], 409)
        self.assertEqual(active_commit(self.db), saved)
        self.assertEqual(self.api.handle_post('/panel/api/character/save', {'id': 'lia', 'current_goal': 'Дело'})[0], 200)
        self.assertEqual(self.catalog()['lia'], value)
        self.assertEqual(self.save({'mode': 'situational', 'names': ' , '})[0], 200)
        self.assertNotIn('protagonist_address', self.state()['characters']['sheets']['lia'])
        set_active_commit(self.db, saved)
        self.assertEqual(self.catalog()['lia'], value)
        set_active_commit(self.db, self.base)
        self.assertEqual(self.state(), before)

    def test_reject_bad_input_before_writing(self):
        for bad in [None, [], {'mode': 'always'}, {'mode': {}}, {'names': [2]}, {'names': ['А, Б']},
                    {'names': 'А\n[Другое]'}, {'names': 'а'*321}]:
            self.assertEqual(self.save(bad)[0], 400, bad)
        self.assertEqual(self.api.handle_post('/panel/api/character/save',
                                              {'id': 'alex', 'protagonist_address': {'mode': 'formal'}})[0], 400)
        self.assertEqual(self.save({}, expected_commit='bad')[0], 400)
        self.assertEqual(active_commit(self.db), self.base)
        self.assertEqual(normalize_address({'names': 'Господин   капитан,  Лис'})['names'], ['Господин капитан', 'Лис'])
        self.assertEqual(read_address({'protagonist_address': 42}), normalize_address({}))

    def test_real_pipeline_prioritizes_speaker_over_history(self):
        self.save({'mode': 'informal', 'names': 'Лис, Алекс'})
        old = [{'story': '— Ступайте, капитан!', 'player': 'Я иду.'}]
        prompt = dict(player_input='Киваю.', conversation_history=old,
                      scenario_context='[Current location: Город]\n[Characters in this location: Тара; Лия]\n'
                                       'Current datetime: 1180-06-01 10:00\nСтарая речь, капитан.')
        self.pipe.complete({'messages': [{'role': 'system', 'content': 'Старые правила AIR'},
                                         {'role': 'user', 'content': json.dumps(prompt)}]})
        system, user = self.calls['writer']
        self.assertTrue(system['content'].startswith('[ОБРАЩЕНИЯ К ГЕРОЮ · Алекс]'))
        self.assertIn('Лия (lia) — на «ты» · только «Лис» или «Алекс»', system['content'])
        self.assertIn('Тара (tara) — на «вы» · только «Сударь»', system['content'])
        self.assertLess(system['content'].index('Сударь'), system['content'].index('Старые правила AIR'))
        self.assertNotIn('Чужое', system['content'])
        self.assertNotIn('Сударь', str(self.calls['arbiter']))
        self.assertEqual(json.loads(user['content'])['conversation_history'], old)
        tr = self.api._get_traces(limit=1)['traces'][0]['trace']
        self.assertEqual(tr['sent_to_writer']['messages_sent'], self.calls['writer'])
        self.assertTrue(system['content'].startswith(tr['address_block']))
        self.assertNotIn('Айден', tr['address_block'])

    def test_background_actor_and_role_specific_prefix(self):
        self.save({'mode': 'informal'})
        actors = ['lia', 'npc1', 'npc2', 'npc3', 'tara']
        packet = ScenePacket('sid', 'Room', actors, [], '')
        def assemble():
            return PromptV2(self.pipe.campaign).build(
                state=self.state(), cards={}, events=[], packet=packet, player_action='Здравствуй.', history=[])
        out = assemble()
        self.assertIn('tara', out.trace['spotlight_background'])
        self.assertIn('Лия (lia) — на «ты»', out.address_block)
        self.assertIn('Сударь', out.address_block)
        self.assertNotIn('Чужое', out.address_block)
        self.assertNotIn('Сударь', out.arbiter_block)
        for prose in (True, False):
            result = writer_request_body({'messages': [{'role':'user','content':'{}'}]},
                                         updated_prompt={}, prose_mode=prose, address_block=out.address_block)
            self.assertEqual(result['messages'][0]['role'], 'system')
            self.assertTrue(result['messages'][0]['content'].startswith(out.address_block.strip()))
        context = context_for_scene(self.pipe, state=self.state(), cards={}, events=[], actors=actors, place='Room',
                                    day='1180-06-01', turns=[], brief={}, node=None, prompt='')
        body = _director_body(context)
        self.assertTrue(body['messages'][0]['content'].startswith(out.address_block))
        self.assertNotIn('address_block', json.loads(body['messages'][1]['content']))
        run_scene_corrector_llm(self.pipe, brief={}, story='Тихо.', player_action='', present_actors=actors,
                                context=context)
        self.assertTrue(self.calls['corrector'][0]['content'].startswith(out.address_block))
        self.save({'mode': 'formal'})
        after = assemble()
        self.assertNotEqual(out.trace['stable_hash'], after.trace['stable_hash'])
        for obj in [out, after]:
            obj.trace['sent_to_writer'] = {'stable_block': obj.stable_block, 'turn_block': obj.turn_block}
        self.assertTrue(compare_traces(out.trace, after.trace)['stable_changed'])
        packet.present_actors = []
        self.assertEqual(assemble().address_block, '')
