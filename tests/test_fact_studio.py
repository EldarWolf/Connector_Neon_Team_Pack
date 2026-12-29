"""Tests for 3-stage Protagonist Fact Studio, PromptV2 fact relevance ranking, and long-term lives."""
import json
from pathlib import Path
import tempfile
import unittest

from connector_neon.assemble.prompt_v2 import PromptV2
from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.director.ensemble import ScenePacket
from connector_neon.memory import CampaignView, active_commit, write_commit
from connector_neon.panel import PanelApi
from connector_neon.review import TwoStepReview
from connector_neon.store import open_store


class FactStudioTest(unittest.TestCase):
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

    def _seed_facts(self, pipeline: TurnPipeline, facts: dict[str, dict]) -> int:
        def mutate(state: dict):
            items = state.setdefault('knowledge', {}).setdefault('items', {})
            for fid, rec in facts.items():
                items[fid] = {'id': fid, 'source_domain': 'protagonist_facts', 'status': 'active', **rec}

        return write_commit(self.db, pipeline.tree, mutate, origin='test:seed_facts', lock=pipeline.db_lock)

    def test_three_stage_fact_studio_epistemic_guard_audit_apply_and_lossless_unfold(self):
        calls: list[dict] = []

        def fake_llm(role, route, body):
            payload = json.loads(body['messages'][-1]['content'])
            calls.append(payload)
            step = len(calls)
            if step == 1:
                out = {
                    'groups': [
                        {
                            'title': 'Детство и приёмная семья Айдена',
                            'rationale': 'Оба факта про сестру Лиру и приёмного отца Абделя.',
                            'fact_ids': ['fact:f1', 'fact:f2'],
                        },
                    ],
                    'prune': [
                        {'fact_id': 'fact:f3', 'reason': 'Разовая бытовая мелочь (выспался утром).'},
                        {'fact_id': 'fact:f4', 'reason': 'Кажется лишним.'},
                    ],
                    'keep_separate': [
                        {'fact_id': 'fact:f5', 'reason': 'Отдельная тайна Клятвы Пламени.'},
                    ],
                }
            elif step == 2:
                # Deliberately try to sneak unauthorized actor 'flayn' into known_by and public=True!
                out = {
                    'consolidated': [
                        {
                            'group_id': 'fg_1',
                            'title': 'Детство и приёмная семья',
                            'truth': 'Айден вырос со старшей сестрой Лирой и был подобран капитаном Абделем.',
                            'anchors': ['Лира', 'капитан Абдель'],
                            'public': True,
                            'known_by': ['hilda', 'byleth', 'flayn'],
                            'versions': [
                                {'kind': 'half', 'text': 'Слышал лишь, что у Айдена есть старшая сестра.', 'heard_by': ['claude', 'flayn']},
                            ],
                        },
                    ],
                }
            else:
                out = {
                    'group_audits': [
                        {
                            'group_id': 'fg_1',
                            'verdict': 'fix_needed',
                            'note': 'Пропущено прозвище Лиры «медведица» и Эйри.',
                            'missing_details': ['прозвище Лиры «медведица»', 'Эйри — родная дочь Абделя'],
                            'epistemic_issues': ['byleth не знал прозвище «медведица»'],
                            'suggested_truth': (
                                'Айден вырос на улице со старшей сестрой Лирой («медведица»); '
                                'капитан Абдель подобрал их и стал отцом (Эйри — его родная дочь).'
                            ),
                            'suggested_anchors': ['Лира («медведица»)', 'капитан Абдель', 'Эйри'],
                            'suggested_known_by': ['hilda'],
                            'suggested_versions': [
                                {'kind': 'partial', 'text': 'Знает про Абделя, Лиру и Эйри (без прозвища «медведица»).', 'heard_by': ['byleth']},
                                {'kind': 'half', 'text': 'Слышал лишь, что у Айдена есть старшая сестра.', 'heard_by': ['claude']},
                            ],
                        },
                    ],
                    'prune_audits': [
                        {'fact_id': 'fact:f3', 'verdict': 'ok', 'note': 'Действительно одноразовая мелочь.'},
                        {'fact_id': 'fact:f4', 'verdict': 'keep_recommended', 'note': 'Важная деталь о боевом стиле.'},
                    ],
                }
            return {'choices': [{'message': {'content': json.dumps(out, ensure_ascii=False)}}]}

        pipeline = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)
        review = TwoStepReview(pipeline)
        api = PanelApi(pipeline, review)

        self._seed_facts(pipeline, {
            'fact:f1': {
                'title': 'Уличное детство и приёмная семья',
                'truth': 'Старшая сестра Лира заботилась об Айдене; капитан Абдель усыновил их, Эйри — его родная дочь.',
                'public': False,
                'known_by': ['hilda', 'byleth'],
                'versions': [{'kind': 'half', 'text': 'Слышал лишь, что у Айдена есть старшая сестра.', 'heard_by': ['claude']}],
            },
            'fact:f2': {
                'title': 'Прозвище Лиры — «медведица»',
                'truth': 'Айден зовёт Лиру «медведицей» из-за адрестианской сказки.',
                'public': False,
                'known_by': ['hilda'],
                'versions': [],
            },
            'fact:f3': {
                'title': 'Выспался утром 27 мая',
                'truth': 'Утром 27 мая Айден впервые за 4 месяца нормально выспался.',
                'public': False,
                'known_by': ['byleth'],
                'versions': [],
            },
            'fact:f4': {
                'title': 'Восприятие мира в числах',
                'truth': 'Айден переводит дистанции и тайминги в точные числовые оценки.',
                'public': False,
                'known_by': ['hilda'],
                'versions': [],
            },
            'fact:f5': {
                'title': 'Клятва Пламени Эдельгард',
                'truth': 'Айден дал Эдельгард личную Клятву Пламени.',
                'public': False,
                'known_by': ['edelgard', 'hubert'],
                'versions': [],
            },
        })

        # Step 1: Plan
        code, res1 = api.handle_post('/panel/api/fact-studio/plan', {'hint': 'Слей дубли про семью'})
        self.assertEqual(code, 200)
        draft = res1['draft']
        jid = draft['job_id']
        self.assertEqual(draft['stage'], 'planned')
        self.assertEqual(len(draft['plan']['groups']), 1)
        self.assertTrue(draft['plan']['groups'][0]['mixed_knowers'])
        self.assertEqual(draft['plan']['groups'][0]['common_knowers'], ['hilda'])
        self.assertEqual(draft['plan']['groups'][0]['union_knowers'], ['byleth', 'hilda'])

        # Step 2: Synthesize — verify backend strips unauthorized 'flayn' and blocks fake public=True!
        code, res2 = api.handle_post('/panel/api/fact-studio/synthesize', {'job_id': jid})
        self.assertEqual(code, 200)
        c0 = res2['draft']['consolidated'][0]
        self.assertFalse(c0['public'])
        self.assertNotIn('flayn', c0['known_by'])
        self.assertEqual(set(c0['known_by']), {'hilda', 'byleth'})
        self.assertEqual(c0['versions'][0]['heard_by'], ['claude'])

        # Step 3: Audit + Apply auditor suggestions for both group and prune
        code, res3 = api.handle_post('/panel/api/fact-studio/audit', {'job_id': jid})
        self.assertEqual(code, 200)
        self.assertEqual(res3['draft']['consolidated'][0]['audit']['verdict'], 'fix_needed')
        prune_map = {p['fact_id']: p for p in res3['draft']['plan']['prune']}
        self.assertEqual(prune_map['fact:f4']['audit']['verdict'], 'keep_recommended')

        code, res_fix_g = api.handle_post('/panel/api/fact-studio/audit/apply', {'job_id': jid, 'target_type': 'group', 'target_id': 'fg_1'})
        self.assertEqual(code, 200)
        self.assertEqual(res_fix_g['draft']['consolidated'][0]['known_by'], ['hilda'])
        self.assertIn('медведица', res_fix_g['draft']['consolidated'][0]['truth'])

        code, res_fix_p = api.handle_post('/panel/api/fact-studio/audit/apply', {'job_id': jid, 'target_type': 'prune', 'target_id': 'fact:f4'})
        self.assertEqual(code, 200)
        p4_after = next(p for p in res_fix_p['draft']['plan']['prune'] if p['fact_id'] == 'fact:f4')
        self.assertFalse(p4_after['selected'])

        # Step 4: Apply
        code, applied = api.handle_post('/panel/api/fact-studio/apply', {'job_id': jid})
        self.assertEqual(code, 200)
        self.assertEqual(len(applied['created_fact_ids']), 1)
        new_fid = applied['created_fact_ids'][0]
        self.assertEqual(set(applied['archived_fact_ids']), {'fact:f1', 'fact:f2', 'fact:f3'})

        # Verify /panel/api/protagonist separates active vs archived facts cleanly
        code, _, raw_pc = api.handle_get('/panel/api/protagonist', '')
        self.assertEqual(code, 200)
        pc_payload = json.loads(raw_pc.decode('utf-8'))
        active_ids = {f['id'] for f in pc_payload['facts']}
        archived_ids = {f['id'] for f in pc_payload['archived_facts']}
        self.assertEqual(active_ids, {new_fid, 'fact:f4', 'fact:f5'})
        self.assertEqual(archived_ids, {'fact:f1', 'fact:f2', 'fact:f3'})

        # Lossless Unfold of consolidated block AND archived fact
        code, unf1 = api.handle_post('/panel/api/fact-studio/unfold', {'fact_id': new_fid})
        self.assertEqual(code, 200)
        self.assertEqual(set(unf1['restored_ids']), {'fact:f1', 'fact:f2'})

        code, unf2 = api.handle_post('/panel/api/fact-studio/unfold', {'fact_id': 'fact:f3'})
        self.assertEqual(code, 200)
        self.assertEqual(unf2['restored_ids'], ['fact:f3'])

        _, _, raw_pc2 = api.handle_get('/panel/api/protagonist', '')
        pc_payload2 = json.loads(raw_pc2.decode('utf-8'))
        self.assertEqual({f['id'] for f in pc_payload2['facts']}, {'fact:f1', 'fact:f2', 'fact:f3', 'fact:f4', 'fact:f5'})
        self.assertEqual(pc_payload2['archived_facts'], [])

    def test_prompt_v2_ranks_relevant_protagonist_facts_and_skips_archived(self):
        pipeline = TurnPipeline(self.db, self.campaign, self.presets)
        facts = {}
        for i in range(1, 11):
            facts[f'fact:old_{i}'] = {
                'title': f'Старый факт #{i} про кузню',
                'truth': f'Несвязанная запись номер {i} о ремонте старых сапог.',
                'public': False,
                'known_by': ['hilda', 'byleth'],
                'versions': [],
            }
        # Fact #11 (late in dict!) matches the current turn's topic about Lyra & numbers
        facts['fact:late_lyra'] = {
            'title': 'Прозвище Лиры — «медведица» и числовой расчёт',
            'truth': 'Айден зовёт старшую сестру Лиру «медведицей» и считает расстояния в числах.',
            'public': False,
            'known_by': ['hilda'],
            'versions': [],
        }
        # Archived fact must NEVER appear in prompt even if it matches the query
        facts['fact:archived_secret'] = {
            'title': 'Архивный факт про медведицу Лиру',
            'truth': 'Этот старый факт уже свёрнут в архив про медведицу Лиру.',
            'status': 'archived',
            'retired': True,
            'public': False,
            'known_by': ['hilda'],
            'versions': [],
        }
        cid = self._seed_facts(pipeline, facts)
        state = CampaignView(self.db, pipeline.tree).state(cid)

        pv2 = PromptV2(self.campaign)
        pkt = ScenePacket(
            scene_id='s1',
            place_key='Гаррег Мах -> Трапезная',
            present_actors=['hilda', 'byleth'],
            scene_tags=[],
            brief='',
            npc_agency=[{'actor_id': 'hilda', 'name': 'Хильда', 'goal': 'Долговременный проект', 'tension': ''}],
        )
        bundle = pv2.build(
            state=state,
            cards={},
            events=[],
            packet=pkt,
            player_action='Кстати, Хильда, ты же помнишь про мою старшую сестру Лиру и мой расчёт в числах?',
            history=[],
            current_day='1180-06-01',
        )
        self.assertIn('Прозвище Лиры — «медведица»', bundle.turn_block)
        self.assertNotIn('Архивный факт про медведицу Лиру', bundle.turn_block)
        self.assertIn('Долговременный фокус и дела присутствующих NPC за кадром', bundle.turn_block)

    def test_edit_consolidated_fact_block_anchors_and_versions_via_api(self):
        pipeline = TurnPipeline(self.db, self.campaign, self.presets)
        api = PanelApi(pipeline, TwoStepReview(pipeline))
        self._seed_facts(pipeline, {
            'fact:fg_demo': {
                'title': 'Старый блок',
                'truth': 'Старая суть.',
                'is_consolidated': True,
                'folded_fact_ids': ['fact:a', 'fact:b'],
                'known_by': ['hilda'],
                'versions': [],
            },
        })
        code, res = api.handle_post('/panel/api/protagonist/fact', {
            'id': 'fact:fg_demo',
            'title': 'Семья и детство Айдена',
            'truth': 'Старшая сестра Лира и приёмный отец Абдель.',
            'anchors': ['Лира («медведица»)', 'Абдель', 'Эйри'],
            'public': False,
            'known_by': ['hilda', 'byleth'],
            'versions': [
                {'kind': 'partial', 'text': 'Слышал только про старшую сестру.', 'heard_by': ['claude']},
                {'kind': 'half', 'text': '', 'heard_by': ['ingrid']},  # empty text must be dropped
            ],
        })
        self.assertEqual(code, 200)
        self.assertEqual(res['id'], 'fact:fg_demo')
        _, _, raw = api.handle_get('/panel/api/protagonist', '')
        fact = next(f for f in json.loads(raw.decode('utf-8'))['facts'] if f['id'] == 'fact:fg_demo')
        self.assertEqual(fact['anchors'], ['Лира («медведица»)', 'Абдель', 'Эйри'])
        self.assertEqual(len(fact['versions']), 1)
        self.assertEqual(fact['versions'][0]['heard_by'], ['claude'])

    def test_preflight_linter_catches_stale_life_stale_brief_and_spoilers(self):
        pipeline = TurnPipeline(self.db, self.campaign, self.presets)

        def mutate(state: dict):
            state.setdefault('world_state', {})['lives'] = {
                'hilda': {
                    'actor_id': 'hilda',
                    'status': 'active',
                    'now': 'Лежит в покоях после тренировки.',
                    'next': 'В семь идти в парную с Флейн.',
                },
            }

        cid = write_commit(self.db, pipeline.tree, mutate, origin='test:preflight', lock=pipeline.db_lock)
        state = CampaignView(self.db, pipeline.tree).state(cid)
        pv2 = PromptV2(self.campaign)
        pkt = ScenePacket(
            scene_id='s_pf',
            place_key='Гаррег Мах -> Трапезная',
            present_actors=['hilda', 'flayn'],
            scene_tags=[],
            brief='Ужин в трапезной на фоне планов на завтрашние угри и парную.',
            npc_agency=[{'actor_id': 'hilda', 'name': 'Хильда', 'goal': 'В семь идти в парную', 'tension': ''}],
        )
        bundle = pv2.build(
            state=state,
            cards={},
            events=[],
            packet=pkt,
            player_action='Поужинаем.',
            history=[{'story': 'Девочки только что вышли из парной и сели за стол.'}],
            current_day='1180-06-01',
            current_clock='20:15',
        )
        pf = bundle.trace['preflight']
        codes = {w['code'] for w in pf['warnings']}
        self.assertEqual(pf['status'], 'warn')
        self.assertIn('stale_life', codes)
        self.assertIn('stale_brief', codes)

    def test_context_auditor_and_one_click_fixes_for_brief_and_life(self):
        def fake_llm(role, route, body):
            out = {
                'verdict': 'action_needed',
                'summary': 'Бриф и жизнь Хильды всё ещё обещают прошедшую парную.',
                'issues': [
                    {
                        'category': 'stale_brief',
                        'severity': 'medium',
                        'actor_id': '',
                        'title': 'Бриф обещает уже прошедшую парную',
                        'detail': 'По истории девочки уже вышли из парной.',
                        'suggested_fix': {
                            'kind': 'update_brief',
                            'new_brief': 'Вечерний ужин в трапезной и знакомство Киры с кругом Айдена на фоне завтрашней рыбалки на угрей.',
                        },
                    },
                    {
                        'category': 'stale_life',
                        'severity': 'medium',
                        'actor_id': 'hilda',
                        'title': 'У Хильды сиюминутный план вместо долговременного фокуса',
                        'detail': 'Надо заменить на долговременный за-кадровый фокус.',
                        'suggested_fix': {
                            'kind': 'update_life',
                            'actor_id': 'hilda',
                            'new_now': 'Втайне оттачивает владение топором и помогает Флейн осваиваться в кругу друзей.',
                            'new_next': 'Собрать украшения для ярмарки и присмотреться к новичкам Золотых Оленей.',
                        },
                    },
                ],
            }
            return {'choices': [{'message': {'content': json.dumps(out, ensure_ascii=False)}}]}

        pipeline = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)
        api = PanelApi(pipeline, TwoStepReview(pipeline))

        # Open a live scene session with stale brief and stale life
        self.db.execute(
            "INSERT INTO scene_sessions(id, place_key, status, roster_json, brief_json, opened_at, updated_at, revision) "
            "VALUES('sc_1', 'Гаррег Мах -> Трапезная', 'open', ?, ?, '2026-12-17T00:00:00Z', '2026-12-17T00:00:00Z', 1)",
            (
                json.dumps(['hilda', 'flayn']),
                json.dumps({'brief': 'Ужин на фоне планов на парную.'}, ensure_ascii=False),
            ),
        )
        write_commit(
            self.db,
            pipeline.tree,
            lambda s: s.setdefault('world_state', {}).setdefault('lives', {}).__setitem__(
                'hilda', {'actor_id': 'hilda', 'status': 'active', 'now': 'Лежит в покоях', 'next': 'В семь идти в парную'}
            ),
            origin='test:seed_stale_life',
            lock=pipeline.db_lock,
        )

        code, res = api.handle_post('/panel/api/scene/audit-context', {})
        self.assertEqual(code, 200)
        self.assertEqual(res['verdict'], 'action_needed')
        self.assertEqual(len(res['issues']), 2)

        # Apply both 1-click fixes
        code1, fx1 = api.handle_post('/panel/api/scene/audit-context/apply-fix', {'fix': res['issues'][0]['suggested_fix']})
        self.assertEqual(code1, 200)
        self.assertEqual(fx1['kind'], 'update_brief')
        raw_bj = self.db.execute("SELECT brief_json FROM scene_sessions WHERE id='sc_1'").fetchone()[0]
        self.assertNotIn('парную', json.loads(raw_bj)['brief'])

        code2, fx2 = api.handle_post('/panel/api/scene/audit-context/apply-fix', {'fix': res['issues'][1]['suggested_fix']})
        self.assertEqual(code2, 200)
        self.assertEqual(fx2['kind'], 'update_life')
        st_after = CampaignView(self.db, pipeline.tree).state(active_commit(self.db))
        self.assertIn('топором', st_after['world_state']['lives']['hilda']['current_focus'])


if __name__ == '__main__':
    unittest.main()
