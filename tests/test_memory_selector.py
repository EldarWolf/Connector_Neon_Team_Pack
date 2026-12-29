"""Replay a complete turn locally and inspect the actual per-role requests."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.assemble.retrieval import rank_episodes_explained
from connector_neon.assemble.selector import episode_excerpt, run_memory_selector
from connector_neon.memory import write_commit
from connector_neon.panel import PanelApi
from connector_neon.review import TwoStepReview
from connector_neon.store import node_text, open_store


class SelectorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / 'campaign.json').write_text('{"id":"test","protagonist":{"id":"aiden","name":"Айден"}}', encoding='utf8')
        self.db = open_store(home / 'copy.db', create=True, shared=True)
        self.addCleanup(self.db.close)
        self.payload = {}
        self.reply = '{"picked_ids":[99,1,1,2,3,4,5,6,7,8,9]}'
        self.pipe = TurnPipeline(self.db, load_campaign(home), PresetStore(home / 'routes.json'), llm_caller=self.fake)
        self.api = PanelApi(self.pipe, TwoStepReview(self.pipe))
        self.pipe.semantic = Mock()
        self.pipe.semantic.score_events.return_value = {1: .6}
        self.pipe.semantic.score_texts.return_value = {}
        self.action = 'Слушаю. ' * 80 + 'Лия, как прошла примерка сапог у мастера?'
        self.history = [{'player': 'Реплика', 'story': f'Разговор {i}.'} for i in range(6)]

        def seed(state):
            state['review_meta']['undo_calls'] = ['undo']
            state['characters']['sheets'] = {
                'lia': {'name': 'Лия', 'relationship': 'Доверяет.'},
                'tara': {'name': 'Тара', 'relationships': {'aiden': {
                    'text': 'ЗАВТРА', 'available_from': {'date': '1180-06-02'}}}},
            }
            state['episodes']['scene_recaps'] = [dict(date='1180-06-01', summary='Чужой пересказ.' * 50)] * 4

        def populate(cid):
            events = [
                dict(text='Предыдущая примерка сапог у мастера.', subjects=['tara'], known_by=['lia', 'offstage']),
                dict(text='Скрыто_нет_свидетеля', visibility='restricted', known_by=[]),
                dict(text='Скрыто_будущее', game_date='1180-05-01', game_date_end='1180-06-02'),
                dict(text='Скрыто_отмена', source_calls=['undo']),
                dict(text='Скрыто_чужое', known_by=['offstage'], secret=True),
                dict(text='Скрыто_позже', available_from={'date': '1180-06-02'}),
                dict(text='Личная тайна Лии о примерке сапог.', known_by=['lia'], secret=True),
                dict(text='Закреплённая запись', public=True, pinned=True),
                dict(text='Вчерашняя беседа', known_by=['lia'], date='1180-05-31'),
                *[dict(text=f'Далёкий край {i}.', public=True) for i in range(55)],
            ]
            for event in events:
                self.db.execute('INSERT INTO memory_events(commit_id,payload_node) VALUES(?,?)',
                                (cid, node_text(self.pipe.tree.put(event))))
        write_commit(self.db, self.pipe.tree, seed, after=populate)

    def fake(self, role, route, body):
        self.payload[role] = json.loads(body['messages'][-1]['content'])
        if role == 'selector':
            content = self.reply
        else:
            content = json.dumps({'arbiter': {'plausibility': 'trivial', 'reason': 'Беседа'},
                                  'writer': {'story': 'Ответ.'}}.get(role, {}))
        return {'choices': [{'message': {'content': content}}]}

    def play(self, mode='live', suffix='', passive=False):
        self.payload = {}
        self.pipe.presets.save({'selector_mode': mode, 'prose_mode': True, 'corrector_enabled': False})
        native = ('[Current location: Город -> Мастерская]\n[Characters in this location: Лия; Тара]\n'
                  'Your available abilities: Ремесло (mod +1)\nCurrent datetime: 1180-06-01 10:00\n'
                  + 'Старая реплика\n' * 480)
        prompt = dict(scenario_context=native, conversation_history=self.history,
                      roll_info={'seed': 123, 'attr_breakpoints': [4, 9], 'coin_flip_direction': 'up'})
        if passive:
            prompt['generation_instruction'] = 'Generate the next turn'
        else:
            prompt['player_input'] = self.action + suffix
        self.pipe.complete({'messages': [{'role': 'user', 'content': json.dumps(prompt)}]})
        return self.api._get_traces(limit=1)['traces'][0]

    def test_select_before_clipping_and_deliver_to_both_roles(self):
        with patch.object(self.pipe.ledger, 'lookup_history_meta',
                          return_value=[{'place_key': 'Двор', 'present': ['lia']}] * 6):
            row = self.play()
        tr = row['trace']
        sel = self.payload['selector']
        self.assertEqual(sel['action'], self.action)
        self.assertEqual(sel['scene']['place'], 'Город -> Мастерская')
        self.assertEqual(len(sel['scene']['recent']), 4)
        self.assertTrue(all('НЕ слышали: Тара' in h['story'] for h in sel['scene']['recent']))
        recent = sel['scene']['recent'][-1]
        self.assertEqual(recent['player'], 'Реплика')
        self.assertIn('НЕ слышали: Тара', recent['story'])
        self.assertTrue(recent['story'].endswith('Разговор 5.'))
        self.assertEqual(sel['scene']['relationships']['to_player']['lia'], 'Доверяет.')
        self.assertNotIn('ЗАВТРА', str(sel))
        self.assertNotIn('Скрыто_', str(self.payload))
        self.assertNotIn('Скрыто_', str(self.pipe.semantic.score_events.call_args))
        ids = [e['id'] for e in sel['episodes']]
        self.assertEqual(ids, tr['selector']['candidate_ids'])
        self.assertEqual(len(ids), 40)
        self.assertIn(1, ids[:3])
        self.assertNotIn(8, ids)
        self.assertEqual(sel['episodes'][ids.index(1)]['known_by'], ['lia'])
        self.assertEqual(tr['selector']['picked_ids'], [1, 7, 9])
        self.assertEqual(self.db.execute("SELECT call_id FROM llm_dispatch_log WHERE role='selector'").fetchone()[0],
                         row['call_id'])
        writer = self.payload['writer']['scenario_context']
        self.assertIn('[знают в сцене: Лия] Предыдущая примерка', writer)
        self.assertIn('[секрет, знают в сцене: Лия]', writer)
        self.assertIn('Чужой пересказ', writer)
        arb = self.payload['arbiter']
        self.assertIn('Предыдущая примерка', arb['scene_excerpt'])
        self.assertIn('Мастерская', arb['scene_excerpt'])
        self.assertIn('Ремесло', arb['native_state_excerpt'])
        self.assertIn(1, tr['arbiter_episode_ids'])
        for bad in ['Старая реплика', 'Чужой пересказ', 'Личная тайна', 'attr_breakpoints', 'coin_flip_direction']:
            self.assertNotIn(bad, str(arb))
        self.assertNotIn('seed', arb)

    def test_shadow_and_malformed_reply_are_local_only(self):
        a = self.play('off')['trace']
        self.assertNotIn('selector', self.payload)
        b = self.play('shadow', ' ')['trace']
        self.assertIn(1, b['selector']['picked_ids'])
        self.assertEqual(a['episode_xray'], b['episode_xray'])
        self.reply = '{"picked_ids":"17"}'
        c = self.play('live', '  ')['trace']
        self.assertTrue(c['selector']['fallback'])
        self.assertEqual(a['episode_xray'], c['episode_xray'])

    def test_empty_picks_and_passive_turn(self):
        self.reply = '{"picked_ids":[]}'
        trace = self.play(passive=True)['trace']
        self.assertFalse(trace['selector']['picked_ids'])
        self.assertNotIn('fallback', trace['selector'])
        self.assertFalse(trace['arbiter_called'])
        self.assertNotIn('arbiter', self.payload)
        self.assertEqual(trace['arbiter_episode_ids'], [])

    def test_budget_and_integer_ids_only(self):
        self.reply = '{"picked_ids":[true,1.3,9999,{}, "2",2,3,4,5,6,7,8,9,10]}'
        meta = {}
        picks = run_memory_selector(self.pipe, player_action=self.action, present_actors=['lia'],
                                    events=[dict(id=i, text='Сапоги ' * 65) for i in range(1, 42)],
                                    current_day='1180-06-01', context={'recent': ['x' * 3000] * 4}, trace=meta,
                                    max_chars=12000)
        self.assertLessEqual(meta['input_chars'], 12000)
        self.assertLess(len(meta['candidate_ids']), 40)
        self.assertEqual(picks, [i for i in range(2, 10) if i in meta['candidate_ids']])
        text = 'Вступление. ' * 250 + 'Тресс исправил обувь.' + ' Конец.' * 5
        self.assertIn('Тресс', episode_excerpt(text, 'Тресс обувь', 900))

    def test_subjects_affect_relevance_only(self):
        events = [dict(id=1, subjects=['lia'], text='Письмо.', known_by=['aiden']),
                  dict(id=2, subjects=['lia'], text='Чужое.', known_by=['anna'])]
        _, x = rank_episodes_explained(events, query='Письмо', present_actors={'lia'}, protagonist_id='aiden')
        self.assertEqual(x['selected_ids'], [1])
        self.assertEqual(x['selected'][0]['actor_overlap'], .7)
