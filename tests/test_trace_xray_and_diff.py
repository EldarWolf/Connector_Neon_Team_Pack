"""Trace tests use an isolated pipeline with synthetic AIR histories."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from connector_neon.assemble import PromptV2
from connector_neon.assemble.retrieval import rank_episodes, rank_episodes_explained
from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.director.ensemble import ScenePacket
from connector_neon.memory import active_commit, empty_memory_state, write_commit
from connector_neon.observe.cache import cache_stats
from connector_neon.panel import PanelApi
from connector_neon.panel.trace_diff import compare_traces
from connector_neon.review import TwoStepReview
from connector_neon.store import open_store


class TraceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / 'campaign.json').write_text(
            '{"id":"test","protagonist":{"id":"aiden","name":"Айден"}}', encoding='utf-8')
        self.camp = load_campaign(root)
        self.db = open_store(root / 'test.db', create=True, shared=True)
        self.addCleanup(self.db.close)
        self.presets = PresetStore(root / 'presets.json')

    def test_scoring_privacy_and_limits(self):
        old = '1180-04-04'
        events = [
            {'id': 1, 'text': 'Письмо', 'date': old, 'pinned': True},
            {'id': 2, 'text': 'Сад', 'date': '1180-06-01', 'kind': 'arc'},
            {'id': 3, 'text': 'чай с мёдом', 'date': old},
            {'id': 4, 'text': 'Привет', 'date': old, 'important': True},
            {'id': 5, 'text': 'НЕ ПОКАЗЫВАТЬ', 'secret': True, 'known_by': ['d'], 'pinned': True},
            {'id': 6, 'text': 'НЕ ПОКАЗЫВАТЬ', 'available_from': '1180-08-01'},
            {'id': 7, 'text': 'НЕ ПОКАЗЫВАТЬ', 'retired': True},
            *[{'id': i, 'text': 'x' * 180} for i in range(10, 27)],
        ]
        opts = dict(query='чай мёдом', present_actors={'m'}, protagonist_id='aiden',
                    current_day='1180-06-01', limit=3, semantic_scores={2: 0.1}, selector_ids={2})
        ranked, x = rank_episodes_explained(events, **opts)
        self.assertEqual(ranked, rank_episodes(events, **opts))
        self.assertEqual(x['selected_ids'], [1, 2, 3])
        self.assertEqual(x['selected'][0]['status'], 'pinned')
        self.assertEqual(x['selected'][1]['kind'], 'arc')
        self.assertEqual(x['selected'][1]['semantic'], 0.1)
        self.assertTrue(x['selected'][1]['selector_boost'])
        self.assertEqual(x['selected'][1]['selector_bonus'], 1.5)
        self.assertEqual(x['selected'][1]['final_score'], 2.5)
        self.assertEqual(x['runner_up'][0]['warmth'], 0.55)
        self.assertEqual(len(x['runner_up']), 8)
        self.assertEqual(len(x['runner_up'][1]['snippet']), 140)
        self.assertEqual(x['total_epistemic_hidden'], 3)
        self.assertNotIn('НЕ ПОКАЗЫВАТЬ', str(x))
        self.assertEqual(x['total_readable'], len(events) - 3)
        cold = [{'id': i, 'text': 'сад', 'date': f'1180-04-{i:02}'} for i in range(1, 10)]
        _, x = rank_episodes_explained(cold, **opts)
        self.assertEqual(x['total_cold'], 9)
        self.assertFalse(x['selected_ids'])
        self.assertEqual(len(x['cold_dropped']), 6)
        self.assertEqual(x['cold_dropped'][0]['id'], 9)
        _, x = rank_episodes_explained([dict(e, pinned=True) for e in cold], **opts)
        self.assertEqual(x['selected_ids'], list(range(1, 10)))

    def test_budget_describes_sent_sections_only(self):
        args = dict(state=empty_memory_state(), cards={}, packet=ScenePacket('s', 'hall', [], [], 'hall'),
                    events=[{'id': i, 'text': 'Весна ' * 140} for i in range(1, 9)], player_action='...', history=[])
        full = PromptV2(self.camp, max_chars=50000).build(**args)
        self.assertEqual(full.trace['episodes_selected'], 8)
        self.assertIn('episodes', full.trace['section_chars'])
        self.assertEqual(full.trace['stable_hash'], hashlib.sha256(full.stable_block.encode()).hexdigest()[:12])
        small = PromptV2(self.camp, max_chars=1200).build(**args)
        self.assertEqual(small.trace['episodes_selected'], 0)
        self.assertEqual(len(small.trace['episode_xray']['budget_dropped']), 8)
        self.assertNotIn('episodes', small.trace['section_chars'])
        self.assertNotIn('Весна', small.turn_block)

    def test_usage_unknown_zero_and_native(self):
        self.assertIsNone(cache_stats({'prompt_tokens': 100})['cache_hit_pct'])
        self.assertEqual(cache_stats({'prompt_tokens': 100, 'prompt_tokens_details': {'cached_tokens': 0}})['cache_hit_pct'], 0)
        self.assertEqual(cache_stats({'input_tokens': 25, 'cache_read_input_tokens': 60, 'cache_creation_input_tokens': 15}),
                         {'cached_tokens': 60, 'cache_write_tokens': 15, 'prompt_tokens': 100, 'cache_hit_pct': 60})
        self.assertIsNone(cache_stats('invalid')['cache_hit_pct'])
        self.assertIsNone(cache_stats({'prompt_tokens': 10, 'cached_tokens': 15})['cache_hit_pct'])

    def test_dispatch_list_uses_attempt_counters_and_caches_only_legacy_usage(self):
        examples = iter([
            {'input_tokens': 5, 'cache_read_input_tokens': 12, 'cache_creation_input_tokens': 3},
            {'prompt_tokens': 50, 'prompt_tokens_details': {'cached_tokens': 0}},
            {'prompt_tokens': 100},
        ])

        def fake(role, route, body):
            return {'choices': [{'message': {'content': 'Длинный ответ ' * 2000}}], 'usage': next(examples)}

        pipe = TurnPipeline(self.db, self.camp, self.presets, llm_caller=fake)
        api = PanelApi(pipe, TwoStepReview(pipe))
        for n in range(3):
            pipe.dispatch_llm('review', {'number': n})
        with patch.object(pipe.tree, 'get_path', side_effect=AssertionError('read response path')), \
                patch.object(pipe.tree, 'get', side_effect=AssertionError('read entire response')):
            rows = api._get_dispatcher()['items']
        self.assertEqual(len(rows), 3)
        self.assertEqual([r['cache_hit_pct'] for r in rows], [None, 0, 60])
        self.assertEqual(rows[-1]['prompt_tokens'], 20)
        self.assertEqual(rows[-1]['cache_write_tokens'], 3)
        # Simulate one attempt logged before the new table existed.
        self.db.execute('DELETE FROM llm_dispatch_usage WHERE dispatch_id=?', (rows[-1]['dispatch_id'],))
        with patch.object(pipe.tree, 'get_path', wraps=pipe.tree.get_path) as spy:
            for _ in range(2):
                self.assertEqual(api._get_dispatcher()['items'], rows)
            self.assertEqual(spy.call_count, 1)
            self.assertEqual(spy.call_args.args[-1], 'usage')

    def test_structured_diff_and_missing_legacy_data(self):
        def side(block, who, ev, secret):
            return {'sent_to_writer': {'stable_block': block, 'turn_block': 'Q\n' + block},
                    'spotlight_focused': [who], 'spotlight_background': [],
                    'episode_xray': {'selected': [{'id': ev, 'snippet': block}]},
                    'eligible_hooks': [who], 'section_chars': {'episodes': ev},
                    'lore_selected': [{'id': 'l', 'secret_included': secret}, {'id': who}]}

        a, b = side('A', 'm', 10, False), side('BB', 'f', 14, True)
        a['spotlight_background'] = ['k']
        b['spotlight_focused'].append('k')
        d = compare_traces(a, b)
        self.assertEqual(d['roster_diff']['added'], ['f'])
        self.assertEqual(d['roster_diff']['removed'], ['m'])
        self.assertEqual(d['roster_diff']['shifted'][0]['id'], 'k')
        self.assertEqual(d['episodes_diff']['added'][0]['id'], 14)
        self.assertEqual(d['episodes_diff']['removed'][0]['id'], 10)
        self.assertEqual(d['lore_diff']['changed'][0]['id'], 'l')
        self.assertEqual(d['lore_diff']['removed'][0]['id'], 'm')
        self.assertEqual(d['hooks_diff']['added'], ['f'])
        self.assertEqual(d['section_deltas'], {'episodes': 4, 'stable': 1})
        self.assertTrue(d['stable_changed'])
        self.assertIn('-A\n+BB', d['turn_block_diff'])
        self.assertIn('-A\n+BB', d['stable_diff'])
        self.assertFalse(compare_traces(a, a)['stable_changed'])
        del a['episode_xray']
        self.assertIsNone(compare_traces(a, b)['episodes_diff'])

    def test_actual_history_parent_manual_gap_and_cache(self):
        stories = iter(['Первый ход', 'Отменённый ход', 'Новый вариант', 'После пропуска'])

        def fake(role, route, body):
            self.assertEqual(role, 'writer')
            return {'choices': [{'message': {'content': json.dumps({'story': next(stories)})}}],
                    'usage': {'prompt_tokens': 100, 'prompt_tokens_details': {'cached_tokens': 41}}}

        self.presets.save({'prose_mode': False})
        pipe = TurnPipeline(self.db, self.camp, self.presets, llm_caller=fake)
        review = TwoStepReview(pipe)
        api = PanelApi(pipe, review)

        def turn(action, *history):
            pipe.complete({'messages': [{'role': 'user', 'content': json.dumps({
                'scenario_context': '[Current location: Hall]\nCurrent datetime: 1180-06-01 10:00',
                'conversation_history': [{'story': s} for s in history], 'player_input': action,
            })}]})
            return self.db.execute('SELECT id FROM calls ORDER BY seq DESC LIMIT 1').fetchone()[0]

        def get(query, expected=200):
            status, _, data = api.handle_get('/panel/api/trace/diff', query)
            self.assertEqual(status, expected, data)
            return json.loads(data)

        a = turn('Начинаю')
        b = turn('Первый вариант', 'Первый ход')
        c = turn('Второй вариант', 'Первый ход')
        self.assertEqual(get('b=' + c)['a']['id'], a)
        self.assertFalse(get(f'a={b}&b={c}')['is_parent'])
        self.assertEqual(get(f'a={b}&b={c}')['a']['id'], b)
        get('b=' + a, 409)
        get('b=missing', 404)
        get('', 400)
        trace = api._get_traces(limit=1)['traces'][0]['trace']
        self.assertEqual(trace['cache_stats']['parent_call_id'], a)
        self.assertTrue(trace['cache_stats']['stable_same_as_prev'])
        self.assertEqual(trace['cache_stats']['cache_hit_pct'], 41)
        gap = turn('Дальше', 'Новый вариант', 'Недостающий текст')
        self.assertEqual(get('b=' + gap)['b']['gap'], 1)
        _, _, data = api.handle_get('/panel/api/dispatcher', '')
        wc = json.loads(data)['writer_cache']
        self.assertEqual(wc['cache_hit_pct'], 41)
        self.assertEqual(wc['reported'], 4)
        self.assertEqual(wc['cached_tokens'], 164)
        snap = review.build_source_snapshot(call_ids=[a])
        self.assertIsInstance(snap['turns'][0]['present_actors'], list)

    def test_chronicle_only_full_accepted_and_manually_corrected_stories(self):
        long_text = 'Подтверждённая ручная правка.\n' * 250
        texts = iter(['Начало', 'Лишняя версия', 'Продолжение', 'Ещё не подтверждено'])

        def fake(role, route, body):
            payload = {'story': next(texts), 'meta': {'private': 'служебное поле'}}
            return {'choices': [{'message': {'content': json.dumps(payload)}}]}

        self.presets.save({'prose_mode': False})
        pipe = TurnPipeline(self.db, self.camp, self.presets, llm_caller=fake)
        api = PanelApi(pipe, TwoStepReview(pipe))
        for i, history in enumerate([[], ['Начало'], ['Начало'], ['Продолжение']]):
            pipe.complete({'messages': [{'role': 'user', 'content': json.dumps({
                'scenario_context': '[Current location: Hall]\nCurrent datetime: 1180-06-01 10:00',
                'conversation_history': [{'story': s} for s in history], 'player_input': f'Скрытый ввод {i}',
            })}]})
        first, _, third, _ = [r[0] for r in self.db.execute('SELECT id FROM calls ORDER BY seq')]
        pipe.ledger.manual_confirm(first, long_text)
        write_commit(self.db, pipe.tree, lambda s: s.setdefault('review_meta', {}).update(accepted_calls=[first]))
        head = active_commit(self.db)
        status, _, data = api.handle_get('/panel/api/chronicle', '')
        self.assertEqual(status, 200)
        current, initial = json.loads(data)['turns']
        self.assertEqual(current['story'], 'Продолжение')
        self.assertEqual(initial['story'], long_text)
        self.assertEqual(initial['game_clock'], '1180-06-01 10:00')
        self.assertTrue(initial['edited'])
        self.assertEqual(set(initial), {'seq', 'game_clock', 'place_key', 'story', 'edited'})
        self.assertEqual(active_commit(self.db), head)
        _, _, data = api.handle_get('/panel/api/chronicle', 'before=' + str(current['seq']))
        self.assertEqual(json.loads(data)['turns'], [initial])
        self.assertEqual(api.handle_get('/panel/api/chronicle', 'before=bad')[0], 400)
        write_commit(self.db, pipe.tree, lambda s: s['review_meta'].update(undo_calls=[third]))
        _, _, data = api.handle_get('/panel/api/chronicle', '')
        self.assertEqual(json.loads(data)['turns'], [initial])
