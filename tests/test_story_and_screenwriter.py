"""Stage 1 tests: unified Storylines & Nodes graph, DFS cycle guard, Evo auto-import, LLM Screenwriter Draft+Dry-Run."""
import json
from pathlib import Path
import tempfile
import unittest

from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.memory import CampaignView, active_commit, empty_memory_state, write_commit
from connector_neon.store import open_store
from connector_neon.story import (
    GraphValidationError,
    StoryScreenwriter,
    apply_node_status,
    delete_line,
    delete_node,
    ensure_story_graph,
    is_node_ready,
    upsert_line,
    upsert_node,
)
from connector_neon.world.conflicts import save_conflict


class StoryAndScreenwriterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = open_store(Path(self.tmp.name) / 'neon.sqlite3', create=True, shared=True)
        camp_dir = Path(self.tmp.name) / 'camp'
        camp_dir.mkdir()
        (camp_dir / 'campaign.json').write_text(
            '{"id": "fodlan", "title": "Fodlan", "protagonist": {"id": "aiden", "name": "Айден"}}',
            encoding='utf-8',
        )
        self.campaign = load_campaign(camp_dir)
        self.presets = PresetStore(Path(self.tmp.name) / 'presets.json')

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_graph_cycle_detection_and_dependencies(self):
        state = empty_memory_state('aiden')
        line = upsert_line(state, {'id': 'line_lonato', 'title': 'Линейка Лонато'})
        upsert_node(state, {
            'id': 'lonato_1',
            'line_id': line['id'],
            'kind': 'plot',
            'title': 'Письмо от лорда',
            'outcomes': [{'id': 'peace', 'label': 'Переговоры'}, {'id': 'war', 'label': 'Бой'}],
        })
        upsert_node(state, {
            'id': 'lonato_2',
            'line_id': line['id'],
            'kind': 'plot',
            'title': 'Дорога к Гаспару',
            'requires': [{'id': 'lonato_1', 'outcome': 'peace'}],
            'relative_to': {'id': 'lonato_1', 'days': 3},
        })

        # Cycle lonato_1 -> lonato_2 -> lonato_1 must be rejected!
        with self.assertRaises(GraphValidationError):
            upsert_node(state, {
                'id': 'lonato_1',
                'line_id': line['id'],
                'requires': [{'id': 'lonato_2', 'outcome': ''}],
            })

        # lonato_2 is blocked until lonato_1 finishes with 'peace' + 3 days
        nodes = state['world_state']['story_graph']['nodes']
        ok, reason = is_node_ready(nodes['lonato_2'], nodes, current_day='1180-06-10')
        self.assertFalse(ok)
        self.assertEqual(reason, 'waiting_dependencies')

        apply_node_status(state, 'lonato_1', 'completed', outcome='peace', completed_at='1180-06-10')
        nodes = state['world_state']['story_graph']['nodes']
        ok, reason = is_node_ready(nodes['lonato_2'], nodes, current_day='1180-06-11')
        self.assertFalse(ok)
        self.assertEqual(reason, 'cooldown_until:1180-06-13')

        ok, _ = is_node_ready(nodes['lonato_2'], nodes, current_day='1180-06-14')
        self.assertTrue(ok)

    def test_evo_supports_and_scenarios_auto_convert(self):
        state = empty_memory_state('aiden')
        state['world_state']['scenarios'] = {
            'road_1': {'title': 'Дорога', 'lane': 'Поход Лонато', 'kind': 'plot', 'beats': 'Шаг 1\nШаг 2'},
        }
        state['world_state']['supports'] = {
            'monica_s': {
                'who': 'monica',
                'title': 'Чай и доверие',
                'days': 2,
                'ranks': [
                    {'label': 'C', 'title': 'Первый разговор', 'premise': 'В саду', 'done_on': '1180-05-10'},
                    {'label': 'B', 'title': 'После ссоры', 'premise': 'В библиотеке'},
                ],
            }
        }
        graph = ensure_story_graph(state)
        self.assertIn('road_1', graph['nodes'])
        self.assertTrue(graph['nodes']['road_1']['line_id'].startswith('line_'))
        self.assertIn('sup_monica_s_c', graph['nodes'])
        self.assertIn('sup_monica_s_b', graph['nodes'])
        self.assertEqual(graph['nodes']['sup_monica_s_b']['requires'][0]['id'], 'sup_monica_s_c')
        self.assertEqual(graph['nodes']['sup_monica_s_c']['status'], 'completed')

    def test_screenwriter_draft_dry_run_and_selective_take(self):
        def fake_llm(role, route, body):
            content = json.dumps({
                'summary': 'Добавлены два узла и одна ошибочная операция для проверки валидатора',
                'ops': [
                    {'op': 'add', 'node': {'id': 'n_intro', 'kind': 'plot', 'title': 'Завязка', 'beats': ['Встреча']}},
                    {'op': 'add', 'node': {'id': 'n_bad', 'kind': 'plot', 'title': 'Битый', 'requires': [{'id': 'ghost_node', 'outcome': ''}]}},
                    {'op': 'chronicle', 'text': 'Линейка запущена.'},
                ],
            }, ensure_ascii=False)
            return {'choices': [{'message': {'role': 'assistant', 'content': content}}]}

        pipeline = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)
        def add_line(s):
            upsert_line(s, {'id': 'line_test', 'title': 'Тестовая ветка'})

        write_commit(
            self.db,
            pipeline.tree,
            add_line,
            lock=pipeline.db_lock,
        )
        sw = StoryScreenwriter(pipeline)
        res = sw.generate_draft(line_id='line_test', task='build')
        ops = res['draft']['ops']
        self.assertTrue(ops[0]['ok'])
        self.assertFalse(ops[1]['ok'])  # ghost_node caught by dry-run!
        self.assertTrue(ops[2]['ok'])

        new_cid = sw.take_draft(res['id'])  # auto-takes only ok ops
        view = CampaignView(self.db, pipeline.tree)
        graph = ensure_story_graph(view.state(new_cid))
        self.assertIn('n_intro', graph['nodes'])
        self.assertNotIn('n_bad', graph['nodes'])
        self.assertEqual(len(graph['lines']['line_test']['chronicle']), 1)

    def test_delete_node_and_delete_line_clean_references(self):
        state = empty_memory_state('aiden')
        upsert_line(state, {'id': 'line_a', 'title': 'Линия А'})
        upsert_line(state, {'id': 'line_b', 'title': 'Линия Б'})
        upsert_node(state, {'id': 'a1', 'line_id': 'line_a', 'kind': 'scene', 'title': 'Старт'})
        upsert_node(state, {
            'id': 'a2',
            'line_id': 'line_a',
            'kind': 'scene',
            'title': 'Развитие',
            'requires': [{'id': 'a1', 'outcome': ''}],
            'relative_to': {'id': 'a1', 'days': 2},
        })
        upsert_node(state, {
            'id': 'b1',
            'line_id': 'line_b',
            'kind': 'scene',
            'title': 'Соседняя ветка',
            'requires': [{'id': 'a2', 'outcome': ''}],
        })

        self.assertTrue(delete_node(state, 'a1'))
        self.assertFalse(delete_node(state, 'nonexistent'))
        nodes = state['world_state']['story_graph']['nodes']
        self.assertNotIn('a1', nodes)
        self.assertEqual(nodes['a2']['requires'], [])
        self.assertIsNone(nodes['a2']['relative_to'])

        removed = delete_line(state, 'line_a')
        self.assertEqual(removed, 1)
        graph = state['world_state']['story_graph']
        self.assertNotIn('line_a', graph['lines'])
        self.assertNotIn('a2', graph['nodes'])
        self.assertEqual(graph['nodes']['b1']['requires'], [])

    def test_two_stage_screenwriter_context_normalization_and_discard(self):
        captured_payloads = []

        def fake_llm(role, route, body):
            payload = json.loads(body['messages'][1]['content'])
            captured_payloads.append((role, body['messages'][0]['content'], payload))
            task = payload['task']
            if task == 'skeleton':
                content = json.dumps({
                    'summary': 'Скелет из двух сцен с развилкой',
                    'ops': [
                        {
                            'op': 'add',
                            'node': {
                                'id': 'outpost_arrival',
                                'kind': 'scene',
                                'title': 'Прибытие на заставу',
                                'premise': 'На заставе не хватает людей, Димитрий спорит с командиром.',
                                'participants': ['Димитрий', 'Ингрид'],
                                'boundaries': 'Не решать за Айдена, вмешается ли он в спор.',
                                'outcomes': [
                                    {'id': 'scout', 'label': 'Разведка ночью'},
                                    {'id': 'parley', 'label': 'Переговоры'},
                                ],
                                'beats': [],
                            },
                        },
                        {
                            'op': 'add',
                            'node': {
                                'id': 'outpost_night',
                                'kind': 'scene',
                                'title': 'Ночной дозор',
                                'premise': 'Наёмники выходят к оврагу под дождём.',
                                'participants': ['dimitri'],
                                'requires': [{'id': 'outpost_arrival', 'outcome': 'scout'}],
                                'boundaries': 'Не навязывать боевой исход.',
                                'beats': [],
                            },
                        },
                    ],
                }, ensure_ascii=False)
            elif task == 'detail':
                content = json.dumps({
                    'summary': 'Проработаны биты и границы',
                    'ops': [
                        {
                            'op': 'change',
                            'node_id': 'outpost_arrival',
                            'patch': {
                                'beats': [
                                    'Командир заставы требует немедленного выступления',
                                    'Димитрий сдерживает раздражение, но его пальцы сжимают рукоять',
                                    'Ингрид приносит свежую сводку о следах у брода',
                                ],
                                'boundaries': 'Не решать за Айдена, чью сторону поддержать.',
                            },
                        },
                    ],
                }, ensure_ascii=False)
            else:
                content = json.dumps({'summary': 'Черновик на отклонение', 'ops': []}, ensure_ascii=False)
            return {'choices': [{'message': {'role': 'assistant', 'content': content}}]}

        pipeline = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)

        def seed(s):
            s['characters']['cards'] = {
                'dimitri': {
                    'name': 'Димитрий',
                    'group': 'blue_lions',
                    'profile': 'Наследный принц Святого Королевства Фаргус, староста Синих Львов.',
                },
                'ingrid': {
                    'name': 'Ингрид',
                    'group': 'blue_lions',
                    'profile': 'Рыцарственная ученица дома Галатея, старая подруга Димитрия и Феликса.',
                },
                'felix': {
                    'name': 'Феликс',
                    'group': 'blue_lions',
                    'profile': 'Острый на язык мечник дома Фралдариус.',
                },
            }
            s['characters']['sheets']['dimitri'] = {
                'name': 'Димитрий',
                'relationship': 'Уважает Айдена как старшего наставника.',
                'goal': 'Сохранить дисциплину отряда.',
            }
            s['world_state']['lives'] = {
                'dimitri': {'now': 'Готовит Синих Львов к выходу на заставу.'},
            }
            save_conflict(s, {
                'actor_a': 'felix',
                'actor_b': 'dimitri',
                'severity': 'tension',
                'summary': 'Феликс считает упрямство Димитрия опасным.',
            }, current_day='1180-06-01')
            s['episodes']['ep_1'] = {
                'id': 'ep_1',
                'date': '1180-06-01',
                'text': 'На плацу Димитрий и Феликс резко разошлись во мнениях о тактике.',
                'witnesses': ['aiden', 'dimitri', 'felix'],
            }
            upsert_line(s, {
                'id': 'line_outpost',
                'title': 'Дальняя застава',
                'brief': 'Выезд Синих Львов на северную заставу.',
                'people': ['dimitri', 'felix'],
            })

        write_commit(self.db, pipeline.tree, seed, lock=pipeline.db_lock)

        sw = StoryScreenwriter(pipeline)
        # Stage 1: skeleton
        sk = sw.generate_draft(line_id='line_outpost', task='skeleton', hint='Сделай акцент на напряжении в отряде')
        self.assertEqual(sk['task'], 'skeleton')
        self.assertEqual(len(sk['draft']['ops']), 2)
        self.assertTrue(all(o['ok'] for o in sk['draft']['ops']))
        # Participant names resolved to canonical IDs in dry-run preview!
        self.assertEqual(sk['draft']['ops'][0]['result']['after']['participants'], ['dimitri', 'ingrid'])

        # Verify rich context sent to LLM
        role, sys_prompt, payload = captured_payloads[0]
        self.assertEqual(role, 'screenwriter')
        self.assertIn('ШАГ 1', sys_prompt)
        self.assertEqual(payload['hint'], 'Сделай акцент на напряжении в отряде')
        dossier_ids = [d['id'] for d in payload['cast_dossiers']]
        self.assertIn('dimitri', dossier_ids)
        dim_dos = next(d for d in payload['cast_dossiers'] if d['id'] == 'dimitri')
        self.assertIn('Наследный принц', dim_dos['profile'])
        self.assertIn('Уважает Айдена', dim_dos['relationship_to_protagonist'])
        self.assertIn('ingrid', payload['cast_directory'])
        self.assertTrue(len(payload['active_conflicts']) >= 1)
        self.assertTrue(len(payload['recent_events']) >= 1)

        # Take Stage 1 draft
        cid1 = sw.take_draft(sk['id'])
        view = CampaignView(self.db, pipeline.tree)
        g1 = ensure_story_graph(view.state(cid1))
        self.assertEqual(g1['nodes']['outpost_arrival']['participants'], ['dimitri', 'ingrid'])
        self.assertEqual(g1['nodes']['outpost_arrival']['beats'], [])

        # Stage 2: detail
        dt = sw.generate_draft(line_id='line_outpost', task='detail')
        self.assertEqual(dt['task'], 'detail')
        self.assertTrue(dt['draft']['ops'][0]['ok'])
        cid2 = sw.take_draft(dt['id'])
        g2 = ensure_story_graph(view.state(cid2))
        self.assertEqual(len(g2['nodes']['outpost_arrival']['beats']), 3)
        self.assertIn('Не решать за Айдена', g2['nodes']['outpost_arrival']['boundaries'])

        # Discard draft
        d3 = sw.generate_draft(line_id='line_outpost', task='revise')
        self.assertTrue(sw.discard_draft(d3['id']))
        visible_ids = [d['id'] for d in sw.list_drafts(line_id='line_outpost')]
        self.assertNotIn(d3['id'], visible_ids)


if __name__ == '__main__':
    unittest.main()
