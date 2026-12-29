"""Model-facing director/corrector payloads and non-destructive plan changes."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.director.corrector import apply_corrector_mark
from connector_neon.director.scene_context import fit_director_context
from connector_neon.memory import active_commit, write_commit
from connector_neon.panel import PanelApi
from connector_neon.review import TwoStepReview
from connector_neon.store import node_text, open_store
from connector_neon.story.matcher import story_graph
from connector_neon.story.model import upsert_node
from connector_neon.world.lore import add_articles


class SceneContext(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / 'campaign.json').write_text(
            '{"id":"test","protagonist":{"id":"aiden","name":"Айден"}}', encoding='utf-8')
        self.db = open_store(root / 'copy.db', create=True, shared=True)
        self.addCleanup(self.db.close)
        self.payloads = {}
        self.story = 'Тихий вечер. ' * 420 + 'Лия развернула письмо.'
        self.action = 'Я прошу прочесть письмо.'
        self.plan = {'theme': 'Письмо', 'beats': [
            dict(text='Получить письмо', completion='Лия держит письмо.', focus=['lia']),
            dict(text='Вскрыть конверт', completion='Лия развернула письмо.', focus=['lia'])]}
        self.answer = {'beat_progress': {'status': 'done', 'quote': 'Лия развернула письмо.'},
                       'summary': 'Прочла.', 'replan_future': ['Конверт открыт', 'Дубль']}
        self.on_request = None
        self.picks = [1, 2, 3, 500]
        self.usage = {}
        self.pipe = TurnPipeline(self.db, load_campaign(root), PresetStore(root / 'routes.json'),
                                 llm_caller=self.fake)
        self.pipe.presets.save({'prose_mode': False, 'selector_mode': 'live'})
        self.api = PanelApi(self.pipe, TwoStepReview(self.pipe))

        def seed(state):
            state['scene'].update(clock='1180-06-05 10:00', present=['lia'], location='Hall')
            state['characters']['sheets'] = {'lia': {
                'name': 'Лия', 'relationships': {'aiden': {'text': 'Близкая подруга. ' * 38 + 'Хранит письмо.',
                                                          'available_from': {'date': '1180-06-04'}}},
                'fields': {'goals': {'text': 'Спросить о письме.'},
                           'future': {'text': 'БУДУЩИЙ_ПЛАН', 'available_from': {'date': '1180-06-06'}}}}}
            state['characters']['baselines'] = {'lia': dict(
                enabled=True, character='Молчалива. ' * 95 + 'Наблюдательна.', speech='Тихо.', background='На почте.')}
            state['beliefs'] = {'lia': {'yes': {'text': 'Верит Айдену.'},
                                       'no': {'text': 'БУДУЩАЯ_МЫСЛЬ', 'available_from': '1180-06-06'}}}
            state['knowledge'] = {'items': {'fact': dict(
                source_domain='protagonist_facts', truth='ЧУЖАЯ_ПРАВДА', known_by=['absent'],
                versions=[dict(text='Знакомая версия', heard_by=['lia'])])}}

        def after(cid):
            for event in [dict(text='Письмо из дома', known_by=['lia'], secret=True),
                          dict(text='СЕКРЕТ_ГОСТЯ', known_by=['absent'], secret=True),
                          dict(text='ПОЗДНЕЕ_ПИСЬМО', date='1180-06-06', pinned=True)]:
                self.db.execute('INSERT INTO memory_events(commit_id,payload_node) VALUES(?,?)',
                                (cid, node_text(self.pipe.tree.put(event))))
        write_commit(self.db, self.pipe.tree, seed, after=after)

    def fake(self, role, route, body):
        payload = json.loads(body['messages'][-1]['content'])
        self.payloads[role] = payload
        if self.on_request:
            self.on_request(role)
        result = {'director': self.plan, 'corrector': self.answer, 'writer': {'story': self.story},
                  'selector': {'picked_ids': self.picks}}.get(role, {})
        return {'choices': [{'message': {'content': json.dumps(result, ensure_ascii=False)}}],
                'usage': self.usage.get(role, {})}

    def post(self, op, code=200, **args):
        status, result = self.api.handle_post('/panel/api/live-scene/' + op, args)
        self.assertEqual(status, code, result)
        return result

    def turn(self):
        self.pipe.complete({'messages': [{'role': 'user', 'content': json.dumps({
            'scenario_context': '[Current location: Hall]\n[Characters in this location: Лия]\n'
                                'Current datetime: 1180-06-05 10:00',
            'conversation_history': [], 'player_input': self.action})}]})
        return self.api._get_traces(limit=1)['traces'][0]['call_id']

    def test_director_reads_full_dossier_selects_visible_memory_and_distinguishes_pending(self):
        call = self.turn()
        self.payloads.clear()
        head = active_commit(self.db)
        self.post('director', author_request='Что с письмом?')
        data = self.payloads['director']
        self.assertEqual(data['unconfirmed_turn']['story'], self.story)
        self.assertEqual(data['already_happened_recently'], [])
        who = data['present'][0]
        self.assertTrue(who['character'].endswith('Наблюдательна.'))
        self.assertTrue(who['relationship'].endswith('Хранит письмо.'))
        self.assertEqual(who['current_goals'], 'Спросить о письме.')
        self.assertEqual(who['beliefs'], ['Верит Айдену.'])
        self.assertEqual(who['speech'], 'Тихо.')
        self.assertEqual(who['background'], 'На почте.')
        self.assertEqual(data['knowledge'][0]['versions'][0]['heard_by'], ['lia'])
        self.assertEqual([e['id'] for e in self.payloads['selector']['episodes']], [1])
        self.assertEqual(data['episodes'][0]['known_by'], ['lia'])
        self.assertEqual(data['episodes'][0]['visibility'], 'secret')
        for word in ('ПОЗДНЕЕ_ПИСЬМО', 'СЕКРЕТ_ГОСТЯ', 'БУДУЩАЯ_МЫСЛЬ', 'БУДУЩИЙ_ПЛАН', 'ЧУЖАЯ_ПРАВДА'):
            self.assertNotIn(word, str(self.payloads))
        self.assertEqual(active_commit(self.db), head)
        before = self.api._get_live_scene()['beats']
        self.assertTrue(self.post('corrector')['plan_locked'])
        self.assertEqual(before, self.api._get_live_scene()['beats'])
        self.assertTrue(self.payloads['corrector']['plan_locked'])
        self.assertEqual(self.payloads['corrector']['player_action'], self.action)
        self.assertEqual(self.payloads['corrector']['story'], self.story)
        self.assertEqual(self.payloads['corrector']['beats'], before)
        self.assertNotIn('unconfirmed_turn', self.payloads['corrector'])
        self.pipe.ledger.manual_confirm(call, 'Авторская правка. Лия развернула письмо.')
        self.post('corrector')
        self.assertTrue(self.payloads['corrector']['story'].startswith('Авторская правка.'))
        self.post('director')
        self.assertNotIn('unconfirmed_turn', self.payloads['director'])
        self.assertEqual(self.payloads['director']['already_happened_recently'][-1]['story'],
                         'Авторская правка. Лия развернула письмо.')

    def test_manual_repeat_cannot_consume_the_next_beat_or_cross_scenes(self):
        self.plan['beats'][0]['completion'] = 'Лия развернула письмо.'
        self.post('director', place_key='Hall', actors=['lia'])
        self.post('corrector', 400)
        self.turn()
        self.payloads.clear()
        self.assertFalse(self.post('corrector')['plan_locked'])
        self.assertNotIn('selector', self.payloads)
        self.assertTrue(self.post('corrector')['plan_locked'])
        scene = self.api._get_live_scene()
        self.assertEqual([b['status'] for b in scene['beats']], ['done', 'now'])
        self.assertEqual(scene['marks_count'], 1)
        self.post('close')
        self.post('corrector', 400)

    def test_director_salvages_valid_steps_without_inventing_criteria_or_retrying(self):
        requests = []
        self.on_request = requests.append
        self.plan['beats'] = [
            dict(text='Получить письмо', focus=['lia']),
            dict(text='Снять печать', completion='Печать снята.', focus=' lia '),
            dict(text='Вскрыть конверт', completion='Лия развернула письмо.', focus=['lia']),
            dict(text='Позвать адресата', completion='Адресат пришёл.', focus=['lia'])]
        self.post('director', actors=['lia'], desired_beats=4)
        scene = self.api._get_live_scene()
        self.assertEqual(requests.count('director'), 1)
        self.assertEqual([b['status'] for b in scene['beats']], ['now', 'next', 'next'])
        self.assertEqual(scene['beats'][0]['focus'], ['lia'])
        self.assertTrue(all(b['completion'] for b in scene['beats']))
        meta = scene['director_meta']
        self.assertEqual(meta['accepted_beats'], 3)
        self.assertEqual([s['index'] for s in meta['skipped_beats']], [1])
        self.plan['beats'].insert(2, self.plan['beats'][1])
        self.post('director', actors=['lia'], desired_beats=2)
        scene = self.api._get_live_scene()
        self.assertEqual([b['text'] for b in scene['beats']], ['Снять печать', 'Вскрыть конверт'])

    def test_solo_recalls_recent_personal_memories_without_changing_cast_or_visibility(self):
        def seed(state):
            state['scene']['present'] = []

        def after(cid):
            for event in [dict(text='Звенит колокол', date='1180-06-05', known_by=['aiden'], secret=True),
                          dict(text='Тёплый дождь', date='1180-06-05', participants=['aiden']),
                          dict(text='Уже остыло', date='1180-01-01', known_by=['aiden']),
                          dict(text='Нейтральное', date='1180-06-05', participants=['absent'])]:
                self.db.execute('INSERT INTO memory_events(commit_id,payload_node) VALUES(?,?)',
                                (cid, node_text(self.pipe.tree.put(event))))
        write_commit(self.db, self.pipe.tree, seed, after=after)
        self.picks = []
        self.post('director', author_request='Размышления')
        data = self.payloads['director']
        self.assertEqual(data['present'], [])
        self.assertEqual(self.payloads['selector']['present'], ['aiden'])
        self.assertEqual({e['text'] for e in data['episodes']}, {'Звенит колокол', 'Тёплый дождь'})
        self.assertNotIn('СЕКРЕТ_ГОСТЯ', str(self.payloads['selector']))
        self.assertNotIn('Письмо из дома', str(self.payloads['selector']))
        self.post('director', actors=['lia'], author_request='Размышления')
        self.assertEqual([e['text'] for e in self.payloads['director']['episodes']], ['Письмо из дома'])

    def test_director_usage_counts_both_selectors_and_distinguishes_zero_from_unknown(self):
        def seed(state):
            add_articles(state, [dict(title=f'Том {i}', aliases=['Архив'], public_text='Книга.')
                                 for i in range(6)], source='test')
            state['world_state']['lore']['settings'].update(use_llm_selector=True, max_entries=1)
        write_commit(self.db, self.pipe.tree, seed)
        self.usage = {'director': dict(prompt_tokens=12345, cached_tokens=0, cost=.02),
                      'selector': dict(prompt_tokens=500, cost=.001)}
        self.post('director', actors=['lia'], author_request='Архив')
        meta = self.api._get_live_scene()['director_meta']
        self.assertEqual(meta['llm_calls'], 3)
        self.assertAlmostEqual(meta['total_usd'], .022)
        self.assertEqual((meta['prompt_tokens'], meta['cached_tokens']), (12345, 0))
        del self.usage['selector']
        self.post('director', actors=['lia'], author_request='Архив')
        self.assertIsNone(self.api._get_live_scene()['director_meta']['total_usd'])
        self.usage['director']['cost'] = 0
        self.pipe.presets.save({'selector_mode': 'off'})
        self.post('director', actors=['lia'], author_request='Идёт снег')
        meta = self.api._get_live_scene()['director_meta']
        self.assertEqual(meta['llm_calls'], 1)
        self.assertEqual(meta['total_usd'], 0)

    def test_no_plan_change_for_bad_response_and_edited_turn_during_dispatch(self):
        call = self.turn()
        self.post('director')
        before = self.api._get_live_scene()
        for beat in self.plan['beats']:
            beat.pop('completion')
        self.post('director', 400)
        self.assertEqual(before['beats'], self.api._get_live_scene()['beats'])
        self.on_request = lambda r: self.pipe.ledger.manual_confirm(call, 'Новый вариант.') if r == 'corrector' else None
        self.post('corrector', 409)
        self.assertEqual(before['revision'], self.api._get_live_scene()['revision'])
        self.plan['beats'][0]['completion'] = 'Лия развернула письмо.'
        self.on_request = lambda r: self.pipe.ledger.manual_confirm(call, 'Правка во время планирования.') if r == 'director' else None
        self.post('director', 409)
        self.assertEqual(before['revision'], self.api._get_live_scene()['revision'])

    def test_optional_selector_failure_or_off_still_uses_local_ranking(self):
        def fail(role):
            if role == 'selector':
                raise ValueError('offline')
        self.on_request = fail
        self.post('director', place_key='Hall', actors=['lia'])
        self.assertTrue(self.api._get_live_scene()['director_meta']['selector']['fallback'])
        self.assertEqual(self.payloads['director']['episodes'][0]['id'], 1)
        self.payloads.clear()
        self.pipe.presets.save({'selector_mode': 'off'})
        self.post('director', actors=['lia'])
        self.assertNotIn('selector', self.payloads)
        self.assertTrue(self.payloads['director']['episodes'])

    def test_shadow_logs_without_changing_rank_and_live_promotes_the_pick(self):
        def extra(cid):
            for n in range(25):
                event = dict(text=f'Из архива {n}', known_by=['lia'])
                self.db.execute('INSERT INTO memory_events(commit_id,payload_node) VALUES(?,?)',
                                (cid, node_text(self.pipe.tree.put(event))))
        write_commit(self.db, self.pipe.tree, lambda state: None, after=extra)
        self.picks = [4]
        for mode in ('shadow', 'live'):
            self.pipe.presets.save({'selector_mode': mode})
            self.post('director', actors=['lia'], place_key='Hall')
            meta = self.api._get_live_scene()['director_meta']
            self.assertEqual(meta['selector']['picked_ids'], [4])
            self.assertEqual(len(meta['episode_ids']), 20)
            self.assertEqual(4 in meta['episode_ids'], mode == 'live')

    def test_rebuild_keeps_pinned_and_played_beats(self):
        self.post('director', actors=['lia'], place_key='Hall')
        before = self.api._get_live_scene()['beats']
        before[0].update(status='done', quote='Лия держит письмо.')
        before[1].update(status='now', pinned=True)
        self.post('beats', beats=before)
        self.plan['beats'] = [dict(text='Ответить', completion='Лия начала писать ответ.')]
        self.post('director', actors=['lia'], place_key='Hall')
        after = self.api._get_live_scene()['beats']
        self.assertEqual(after[:2], before)
        self.assertEqual(after[2]['status'], 'next')


class BeatSafety(unittest.TestCase):
    def test_replans_require_id_quote_future_unpinned_step_and_completion(self):
        beats = [dict(id=str(n), text=f'Контрольный шаг номер {n}', completion=f'Результат {n}',
                      status='now' if n == 1 else 'next', pinned=n == 2) for n in range(1, 5)]
        story = 'Лия открыла окно.'
        change = dict(id='3', text='Поздороваться', completion='Лия ответила.', quote=story)
        for bad in ['Строка', dict(change, id='1'), dict(change, id='2'), dict(change, id='99'),
                    dict(change, quote='Цитата старого хода'), dict(change, completion=''), dict(change, focus='lia'),
                    dict(change, text=beats[0]['text'])]:
            result = apply_corrector_mark(dict(beats=beats), call_id='turn', story=story, day='', place_key='',
                                          raw_output={'replan_future': [bad], 'beat_progress': {
                                              'beat_id': '4', 'status': 'done', 'quote': story}})
            self.assertEqual(result['beats'], beats)
        state = {}
        upsert_node(state, dict(id='step', title='Лия', beats=[dict(change, focus=['lia'])]))
        step = story_graph(state)['nodes']['step']['beats'][0]
        self.assertEqual(step['completion'], change['completion'])
        self.assertEqual(step['focus'], ['lia'])

    def test_context_budget_keeps_newest_turn_and_cast(self):
        payload = dict(present=[dict(id='lia', character='Полное досье')], episodes=[],
                       already_happened_recently=[dict(seq=n, story='а' * 3100) for n in range(10)])
        full = deepcopy(payload)
        self.assertEqual(fit_director_context(payload, 100000), [])
        self.assertEqual(payload, full)
        self.assertEqual(fit_director_context(payload, 12000), ['history'])
        self.assertEqual([t['seq'] for t in payload['already_happened_recently']], [7, 8, 9])
        self.assertEqual(payload['present'], full['present'])
