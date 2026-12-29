"""Tests for structured Rumors ("испорченный телефон", epistemic valves, scene selection, Day Tick, Review, API)."""
import json
from pathlib import Path
import tempfile
import unittest

from connector_neon.assemble import PromptV2
from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.director.ensemble import ScenePacket
from connector_neon.director.scene_context import context_for_scene
from connector_neon.memory import active_commit, write_commit
from connector_neon.panel import PanelApi
from connector_neon.panel.trace_diff import compare_traces
from connector_neon.review import TwoStepReview
from connector_neon.store import open_store
from connector_neon.world.day_tick import apply_actions, build_day_tick_draft, day_plan
from connector_neon.world.rumors import (
    ALL_CIRCLES,
    ISOLATED_CIRCLES,
    actor_circles,
    apply_rumor_update,
    compute_rumor_lifecycle,
    list_rumors,
    normalize_rumor,
    plan_spread_step,
    project_rumors_day_tick,
    promote_rumor_to_reputation,
    render_rumors_for_director,
    render_rumors_for_writer,
    rumors_eligible_for_mutation,
    save_rumor,
    select_scene_rumors,
)


class RumorsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = self.root = Path(tmp.name)
        (root / 'campaign.json').write_text(
            '{"id":"test","protagonist":{"id":"aiden","name":"Айден"}}', encoding='utf-8')
        self.db = open_store(root / 'test.db', create=True, shared=True)
        self.addCleanup(self.db.close)

        self.step2_reply = {}
        self.day_tick_reply = {'items': [], 'mutations': []}
        self.suggester_reply = {'summary': '', 'items': []}
        self.last_suggester_payload = None

        def fake(role, route, body):
            if role == 'review':
                data = json.loads(body['messages'][-1]['content'])
                if data.get('kind') in ('rumors', 'offscreen'):
                    self.last_suggester_payload = data
                    return {'choices': [{'message': {'content': json.dumps(self.suggester_reply, ensure_ascii=False)}}]}
                if 'active_rumors' in data:
                    return {'choices': [{'message': {'content': json.dumps(self.step2_reply, ensure_ascii=False)}}]}
                if 'eligible_for_mutation' in data or 'projected_ticks' in data:
                    return {'choices': [{'message': {'content': json.dumps(self.day_tick_reply, ensure_ascii=False)}}]}
                return {'choices': [{'message': {'content': '{}'}}]}
            return {'choices': [{'message': {'content': 'Спокойный день.'}}]}

        self.pipe = TurnPipeline(self.db, load_campaign(root), PresetStore(root / 'presets.json'), llm_caller=fake)
        self.review = TwoStepReview(self.pipe)
        self.api = PanelApi(self.pipe, self.review)

        self.cards = {
            'edelgard': {'name': 'Эдельгард', 'group': 'black_eagles'},
            'felix': {'name': 'Феликс', 'group': 'blue_lions'},
            'claude': {'name': 'Клод', 'group': 'golden_deer'},
            'seteth': {'name': 'Сетет', 'group': 'church'},
            'yuri': {'name': 'Юрий', 'group': 'ashen_wolves'},
            'kerr': {'name': 'Керр', 'group': 'wolves_first'},
            'solon': {'name': 'Солон', 'group': 'antagonists'},
        }

        def initial(state):
            state['scene']['clock'] = '1180-06-05 12:00'
            state['scene']['location'] = 'Главный плац'
            state['characters']['sheets'].update({k: {'name': v['name'], 'faction': v['group']} for k, v in self.cards.items()})
            state['rumors']['reputation'] = {
                'circles': {
                    'c_eagles': {
                        'key': 'c_eagles',
                        'label': 'Орлы',
                        'groups': ['black_eagles'],
                        'text': 'Строгий наставник.',
                        'tone': 1,
                        'history': [],
                    },
                    'c_lions': {
                        'key': 'c_lions',
                        'label': 'Львы',
                        'groups': ['blue_lions'],
                        'text': 'Требовательный командир.',
                        'tone': 1,
                        'history': [],
                    },
                }
            }

        write_commit(self.db, self.pipe.tree, initial)

    def state(self):
        return self.pipe.view.state(active_commit(self.db))

    def test_legacy_normalization_and_lifecycle_stages(self):
        cal = self.pipe.campaign.calendar
        flat = normalize_rumor({'id': 'old_1', 'text': 'На плаце видели спор.', 'status': 'active'}, current_day='1180-06-05', calendar=cal)
        self.assertTrue(flat['legacy'])
        self.assertEqual(flat['status'], 'active')
        self.assertEqual(flat['stage'], 'circulating')
        self.assertIsNone(flat['fade_days'])

        self.assertEqual(compute_rumor_lifecycle('1180-06-01', 10, '1180-06-03', cal)[0], 'fresh')
        self.assertEqual(compute_rumor_lifecycle('1180-06-01', 10, '1180-06-06', cal)[0], 'circulating')
        self.assertEqual(compute_rumor_lifecycle('1180-06-01', 10, '1180-06-10', cal)[0], 'fading')
        self.assertEqual(compute_rumor_lifecycle('1180-06-01', 10, '1180-06-12', cal)[0], 'expired')
        # Non-expiring manual rumor
        self.assertEqual(compute_rumor_lifecycle('1180-06-01', None, '1180-07-01', cal)[0], 'circulating')

    def test_asymmetric_epistemic_valves_in_spread(self):
        cal = self.pipe.campaign.calendar

        # 1. Closed circles NEVER leak outward automatically
        abyss_secret = normalize_rumor({
            'id': 'abyss_1', 'title': 'Тайник Бездны', 'text': 'Юрий сменил замок.',
            'circles': ['ashen_wolves'], 'spread': 'fast', 'started_at': '1180-06-01', 'fade_days': 14,
        }, current_day='1180-06-05', calendar=cal)
        self.assertEqual(plan_spread_step(abyss_secret, '1180-06-05', calendar=cal), [])

        wolves_secret = normalize_rumor({
            'id': 'wolf_1', 'title': 'Долг Волков', 'text': 'Керр проверяет караван.',
            'circles': ['wolves_first'], 'spread': 'fast', 'started_at': '1180-06-01', 'fade_days': 14,
        }, current_day='1180-06-05', calendar=cal)
        self.assertEqual(plan_spread_step(wolves_secret, '1180-06-05', calendar=cal), [])

        antag_secret = normalize_rumor({
            'id': 'ant_1', 'title': 'План Солона', 'text': 'Солон переносит реагенты.',
            'circles': ['antagonists'], 'spread': 'fast', 'started_at': '1180-06-01', 'fade_days': 14,
        }, current_day='1180-06-05', calendar=cal)
        self.assertEqual(plan_spread_step(antag_secret, '1180-06-05', calendar=cal), [])

        # 2. Monastery rumor flows to monastery + inward-only circles (ashen_wolves, wolves_first), NEVER to antagonists
        monastery_rm = normalize_rumor({
            'id': 'mon_1', 'title': 'Дуэль на плацу', 'text': 'Феликс вызвал Катрин.',
            'circles': ['blue_lions'], 'spread': 'fast', 'started_at': '1180-06-01', 'fade_days': 14,
        }, current_day='1180-06-03', calendar=cal)
        added = plan_spread_step(monastery_rm, '1180-06-03', calendar=cal)
        self.assertIn('other', added)
        self.assertIn('church', added)
        self.assertIn('ashen_wolves', added)
        self.assertIn('wolves_first', added)
        for iso in ISOLATED_CIRCLES:
            self.assertNotIn(iso, added)

        # 3. Spread == 'none' never expands
        static_rm = normalize_rumor({
            'id': 'st_1', 'title': 'Тихий слух', 'text': 'Шепчутся в библиотеке.',
            'circles': ['church'], 'spread': 'none', 'started_at': '1180-06-01', 'fade_days': 14,
        }, current_day='1180-06-04', calendar=cal)
        self.assertEqual(plan_spread_step(static_rm, '1180-06-04', calendar=cal), [])

    def test_selection_epistemics_ego_budget_antirepeat_and_no_gm_leaks(self):
        cal = self.pipe.campaign.calendar

        def seed(state):
            save_rumor(state, {
                'id': 'rm_pond',
                'title': 'Рассветный ритуал у пруда',
                'text': 'Рыбаки видели Айдена и Байлет у пруда на рассвете.',
                'versions': [{
                    'text': 'Говорят, у пруда вода закипела от запретного ритуала Айдена.',
                    'circle': 'church',
                    'circles': ['church'],
                    'added_on': '1180-06-03',
                }],
                'truth': 'false',
                'note': 'СЕКРЕТ ГМ: это была просто паническая атака, никакого ритуала.',
                'about': ['aiden', 'seteth'],
                'circles': ['church'],
                'spread': 'normal',
                'reactions': [{'who': 'seteth', 'what': 'Требует отчёт о дисциплине.', 'triggered': False}],
                'started_at': '1180-06-01',
                'fade_days': 10,
            }, current_day='1180-06-05', calendar=cal)
            save_rumor(state, {
                'id': 'rm_cheese',
                'title': 'Спор о сырах',
                'text': 'Клод и Лоренц спорили о выдержанном сыре.',
                'truth': 'true',
                'note': 'СЕКРЕТ ГМ: спор был прикрытием.',
                'about': ['claude'],
                'circles': ['golden_deer', 'church'],
                'spread': 'slow',
                'started_at': '1180-06-04',
                'fade_days': 10,
            }, current_day='1180-06-05', calendar=cal)
            save_rumor(state, {
                'id': 'rm_abyss',
                'title': 'Шёпот Бездны',
                'text': 'В Бездне открыли старый ход.',
                'circles': ['ashen_wolves'],
                'started_at': '1180-06-04',
                'fade_days': 10,
            }, current_day='1180-06-05', calendar=cal)

        write_commit(self.db, self.pipe.tree, seed)
        st = self.state()

        # Circle isolation: Edelgard (black_eagles) hears NONE of church / golden_deer / ashen_wolves
        res_ed = select_scene_rumors(st, self.cards, present=['edelgard'], current_day='1180-06-05', ego_rumors=5, calendar=cal)
        self.assertEqual(res_ed['selected'], [])
        self.assertTrue(all(s['reason'] == 'circle_mismatch' for s in res_ed['skipped']))

        # Seteth (church) with ego=5 -> budget 1, picks rm_pond (reaction beats circle_chatter) and uses circulating version!
        res_st = select_scene_rumors(st, self.cards, present=['seteth'], current_day='1180-06-05', ego_rumors=5, calendar=cal)
        self.assertEqual(res_st['budget'], 1)
        self.assertEqual([r['id'] for r in res_st['selected']], ['rm_pond'])
        sel0 = res_st['selected'][0]
        self.assertEqual(sel0['reason'], 'reaction')
        self.assertEqual(sel0['surface_source'], 'version')
        self.assertIn('закипела', sel0['text'])
        # Strict 1-layer check: NO note or truth anywhere!
        self.assertNotIn('note', sel0)
        self.assertNotIn('truth', sel0)
        writer_txt = render_rumors_for_writer(res_st['selected'], {'seteth': 'Сетет'})
        director_lines = render_rumors_for_director(res_st['selected'], {'seteth': 'Сетет'})
        self.assertNotIn('СЕКРЕТ ГМ', writer_txt)
        self.assertNotIn('СЕКРЕТ ГМ', '\n'.join(director_lines))
        self.assertIn('молва', writer_txt.lower())

        # Blocked tags: combat, stealth, intimate
        for tag in ('combat', 'stealth', 'intimate'):
            res_blk = select_scene_rumors(st, self.cards, present=['seteth'], context_tags=[tag], current_day='1180-06-05', ego_rumors=8, calendar=cal)
            self.assertEqual(res_blk['selected'], [])
            self.assertEqual(res_blk['blocked_reason'], 'scene_tag')

        # Solo scene blocked
        res_solo = select_scene_rumors(st, self.cards, present=[], current_day='1180-06-05', ego_rumors=8, calendar=cal)
        self.assertEqual(res_solo['blocked_reason'], 'solo_scene')

        # Ego 1..2 -> budget 0 normally, BUT direct player mention overrides with 1 rumor!
        res_low = select_scene_rumors(st, self.cards, present=['seteth'], player_text='Доброе утро.', current_day='1180-06-05', ego_rumors=2, calendar=cal)
        self.assertEqual(res_low['selected'], [])
        self.assertEqual(res_low['blocked_reason'], 'ego_zero')

        res_override = select_scene_rumors(
            st, self.cards, present=['seteth'],
            player_text='Сетет, что тут болтают про ритуал у пруда?',
            current_day='1180-06-05', ego_rumors=1, calendar=cal,
        )
        self.assertEqual([r['id'] for r in res_override['selected']], ['rm_pond'])
        self.assertEqual(res_override['selected'][0]['reason'], 'direct_mention')

        # Level-1 cooldown: recently_surfaced_ids skips rm_pond unless directly mentioned
        res_cd = select_scene_rumors(
            st, self.cards, present=['seteth'], current_day='1180-06-05',
            ego_rumors=5, recently_surfaced_ids=['rm_pond'], calendar=cal,
        )
        self.assertEqual([r['id'] for r in res_cd['selected']], ['rm_cheese'])
        self.assertTrue(any(s['id'] == 'rm_pond' and s['reason'] == 'cooldown' for s in res_cd['skipped']))

        # Level-2 anti-repeat: with_aiden skips for Seteth
        def mark_discussed(state):
            apply_rumor_update(state, {'rumor_id': 'rm_pond', 'add_with_aiden': ['seteth']}, current_day='1180-06-05')
        write_commit(self.db, self.pipe.tree, mark_discussed)
        res_wa = select_scene_rumors(self.state(), self.cards, present=['seteth'], current_day='1180-06-05', ego_rumors=5, calendar=cal)
        self.assertTrue(any(s['id'] == 'rm_pond' and s['reason'] == 'already_discussed' for s in res_wa['skipped']))

    def test_prompt_v2_cache_invariant_arbiter_exclusion_and_director_context(self):
        cal = self.pipe.campaign.calendar
        pkt = ScenePacket('s1', 'Главный плац', ['seteth'], [], 'Главный плац')

        out_before = PromptV2(self.pipe.campaign).build(
            state=self.state(), cards=self.cards, events=[], packet=pkt, player_action='Привет.', history=[],
        )

        def add_rumor(state):
            save_rumor(state, {
                'id': 'rm_cache',
                'title': 'Тайная проверка',
                'text': 'Рыцари шепчутся о внезапном смотре.',
                'truth': 'false',
                'note': 'Секрет ГМ про засаду',
                'circles': ['church'],
                'started_at': '1180-06-05',
                'fade_days': 7,
            }, current_day='1180-06-05', calendar=cal)

        write_commit(self.db, self.pipe.tree, add_rumor)
        out_after = PromptV2(self.pipe.campaign).build(
            state=self.state(), cards=self.cards, events=[], packet=pkt, player_action='Привет.', history=[],
        )

        # Prompt cache invariant: stable_block & stable_hash MUST NOT change!
        self.assertEqual(out_before.stable_block, out_after.stable_block)
        self.assertEqual(out_before.trace['stable_hash'], out_after.trace['stable_hash'])
        # Rumor appears in turn_block, NOT in arbiter_block, and NEVER contains GM note
        self.assertIn('Тайная проверка', out_after.turn_block)
        self.assertNotIn('Секрет ГМ', out_after.turn_block)
        self.assertNotIn('Тайная проверка', out_after.arbiter_block)
        self.assertEqual([r['id'] for r in out_after.trace['rumors']['selected']], ['rm_cache'])
        self.assertNotIn('note', out_after.trace['rumors']['selected'][0])

        # Director context also strips GM note
        dctx = context_for_scene(
            self.pipe, state=self.state(), cards=self.cards, events=[], actors=['seteth'],
            place='Главный плац', day='1180-06-05', turns=[], brief={'theme': 'Смотр', 'marks': []}, prompt='',
        )
        d_blob = json.dumps(dctx, ensure_ascii=False)
        self.assertIn('Тайная проверка', d_blob)
        self.assertNotIn('Секрет ГМ', d_blob)

        # Trace diff tracks added rumors
        tr_a = {**out_before.trace, 'sent_to_writer': {'stable_block': out_before.stable_block, 'turn_block': out_before.turn_block}}
        tr_b = {**out_after.trace, 'sent_to_writer': {'stable_block': out_after.stable_block, 'turn_block': out_after.turn_block}}
        diff = compare_traces(tr_a, tr_b)
        self.assertEqual([r['id'] for r in diff['rumors_diff']['added']], ['rm_cache'])

    def test_day_tick_spread_expire_mutate_and_promote(self):
        cal = self.pipe.campaign.calendar

        def seed(state):
            state['scene']['clock'] = '1180-06-06 08:00'
            state['world_state']['last_day_tick'] = '1180-06-05'
            save_rumor(state, {
                'id': 'rm_spread',
                'title': 'Подвиг на плацу',
                'text': 'Айден остановил драку одним словом.',
                'about': ['aiden'],
                'circles': ['black_eagles', 'church'],
                'spread': 'fast',
                'started_at': '1180-06-01',
                'fade_days': 14,
            }, current_day='1180-06-05', calendar=cal)
            save_rumor(state, {
                'id': 'rm_npc_only',
                'title': 'Спор о сырах',
                'text': 'Клод и Лоренц спорили о сырах.',
                'about': ['claude'],
                'circles': ['black_eagles', 'other'],
                'spread': 'slow',
                'started_at': '1180-06-01',
                'fade_days': 14,
            }, current_day='1180-06-05', calendar=cal)
            save_rumor(state, {
                'id': 'rm_old',
                'title': 'Старая байка',
                'text': 'Кто-то уронил ведро.',
                'circles': ['other'],
                'spread': 'slow',
                'started_at': '1180-06-01',
                'fade_days': 4,
            }, current_day='1180-06-05', calendar=cal)

        write_commit(self.db, self.pipe.tree, seed)
        st = self.state()

        # Projected deterministic rows for 1180-06-06 (only protagonist rumors offered for reputation promotion!)
        rows = project_rumors_day_tick(st, '1180-06-05', '1180-06-06', calendar=cal, protagonist_id='aiden')
        kinds = {r['kind'] for r in rows}
        self.assertIn('rumor_spread', kinds)
        self.assertIn('rumor_expire', kinds)
        self.assertIn('rumor_promote', kinds)
        proms = [r for r in rows if r['kind'] == 'rumor_promote']
        self.assertEqual([r['rumor_id'] for r in proms], ['rm_spread'])
        self.assertFalse(proms[0]['default_selected'])

        # Eligible for mutation
        elig = rumors_eligible_for_mutation(st, '1180-06-06', calendar=cal)
        self.assertIn('rm_spread', [r['id'] for r in elig])

        # Build full Day Tick draft with opt-in LLM mutation
        self.day_tick_reply = {
            'items': [],
            'mutations': [{
                'rumor_id': 'rm_spread',
                'circle': 'blue_lions',
                'text': 'Говорят, Айден разоружил сразу троих рыцарей голыми руками!',
            }],
        }
        draft = build_day_tick_draft(
            self.pipe,
            target_day='1180-06-06',
            options={'include_rumors': False, 'include_rumor_mutations': True},
        )
        mut_rows = [r for r in draft['items'] if r['kind'] == 'rumor_mutate']
        self.assertEqual(len(mut_rows), 1)

        # Apply spread, expire, mutate, and promote
        sel_ids = [r['id'] for r in draft['items'] if r['kind'] in ('rumor_spread', 'rumor_expire', 'rumor_mutate', 'rumor_promote')]
        st_mut = self.state()
        apply_actions(st_mut, draft['items'], sel_ids, {}, self.pipe.campaign.protagonist, draft['job_id'])

        rm_sp = normalize_rumor(st_mut['rumors']['items']['rm_spread'], current_day='1180-06-06', calendar=cal)
        self.assertIn('blue_lions', rm_sp['circles'])
        self.assertTrue(any('голыми руками' in v['text'] for v in rm_sp['versions']))
        self.assertIn('c_eagles', rm_sp['promoted_circles'])
        self.assertIn('Айден остановил драку', st_mut['rumors']['reputation']['circles']['c_eagles']['text'])
        self.assertEqual(st_mut['rumors']['items']['rm_old']['status'], 'archived')

    def test_two_step_review_structured_rumors_and_updates(self):
        cal = self.pipe.campaign.calendar

        def seed(state):
            save_rumor(state, {
                'id': 'rm_rev',
                'title': 'Спор у ворот',
                'text': 'Стража обсуждала ночного гостя.',
                'circles': ['church'],
                'reactions': [{'who': 'seteth', 'what': 'Расспросит Айдена.', 'triggered': False}],
                'started_at': '1180-06-04',
                'fade_days': 10,
            }, current_day='1180-06-05', calendar=cal)

        write_commit(self.db, self.pipe.tree, seed)
        self.step2_reply = {
            'rumors': [{
                'title': 'Странная песня в классе',
                'text': 'Говорят, Айден пел на древнем языке.',
                'initial_version': 'Шепчутся, будто он читал древнее заклятие.',
                'truth': 'partial',
                'note': 'Это была старая адрестийская песня.',
                'about': ['aiden', 'edelgard'],
                'circles': ['black_eagles'],
                'spread': 'slow',
                'fade_days': 12,
                'reactions': [{'who': 'edelgard', 'what': 'Хочет поговорить наедине.'}],
            }],
            'rumor_updates': [
                {'rumor_id': 'rm_rev', 'action': 'heard_by_aiden', 'who': 'seteth', 'reason': 'Сетет поднял тему.'},
                {'rumor_id': 'rm_rev', 'action': 'reaction_triggered', 'who': 'seteth', 'reason': 'Сетет расспросил.'},
                {'rumor_id': 'rm_rev', 'action': 'add_circle', 'circle': 'black_eagles', 'reason': 'Эдельгард подслушала.'},
            ],
        }
        draft = self.review.run_review(source_snapshot={
            'commit_id': active_commit(self.db),
            'current_date': '1180-06-05',
            'turns': [{'call_id': 'c1', 'seq': 1, 'place_key': 'hall', 'present_actors': ['seteth', 'edelgard'], 'story': 'Разговор о ночном госте и древней песне.'}],
            'protagonist': {'id': 'aiden', 'name': 'Айден'},
        })
        self.assertEqual(len(draft['step2']['rumors']), 1)
        self.assertEqual(len(draft['step2']['rumor_updates']), 3)

        self.review.accept_job(draft['job_id'], selected={'rumors': [0], 'rumor_updates': [0, 1, 2]})
        st = self.state()
        rm_rev = st['rumors']['items']['rm_rev']
        self.assertIn('seteth', rm_rev['with_aiden'])
        self.assertTrue(rm_rev['reactions'][0]['triggered'])
        self.assertIn('black_eagles', rm_rev['circles'])
        new_rm = next(v for k, v in st['rumors']['items'].items() if k != 'rm_rev')
        self.assertEqual(new_rm['title'], 'Странная песня в классе')
        self.assertEqual(len(new_rm['versions']), 1)

    def test_panel_api_crud_preview_promote_conflict_and_offscreen_bridge(self):
        code, _, raw = self.api.handle_get('/panel/api/rumors', {})
        self.assertEqual(code, 200)
        cat = json.loads(raw.decode('utf-8'))
        head = cat['commit_id']

        # Save new rumor
        code, saved = self.api.handle_post('/panel/api/rumors/save', {
            'title': 'Гроза над собором',
            'text': 'Монахи говорят о дурном знамении.',
            'circles': ['church'],
            'truth': 'false',
            'note': 'Обычная гроза',
            'expected_commit': head,
        })
        self.assertEqual(code, 200)
        rid = saved['id']

        # Stale expected_commit returns 409 Conflict
        code, _ = self.api.handle_post('/panel/api/rumors/save', {
            'id': rid, 'status': 'paused', 'expected_commit': head,
        })
        self.assertEqual(code, 409)

        # Preview sandbox
        code, prev = self.api.handle_post('/panel/api/rumors/preview', {
            'present': ['seteth'],
            'ego_rumors': 5,
            'current_day': '1180-06-05',
        })
        self.assertEqual(code, 200)
        self.assertEqual([r['id'] for r in prev['selected']], [rid])
        self.assertNotIn('Обычная гроза', prev['writer_block'])

        # Promote via /promote alias
        code, prom = self.api.handle_post('/panel/api/rumors/promote', {
            'rumor_id': rid,
            'circle_id': 'c_eagles',
            'note_text': 'У Орлов говорят о знамении над собором.',
            'expected_commit': saved['commit_id'],
        })
        self.assertEqual(code, 200)
        self.assertIn('знамении', prom['circle']['text'])

        # Offscreen -> structured rumor bridge
        code, off = self.api.handle_post('/panel/api/offscreen/to-rumor', {
            'title': 'Письмо из Энбарра',
            'text': 'Скрытая правда о курьере.',
            'visible_trace': 'У ворот видели курьера в красном плаще.',
            'actors': ['edelgard'],
        })
        self.assertEqual(code, 200)
        self.assertEqual(off['rumor']['circles'], ['black_eagles'])
        self.assertEqual(off['rumor']['note'], 'Скрытая правда о курьере.')

        # Delete
        code, deleted = self.api.handle_post('/panel/api/rumors/delete', {
            'id': rid,
            'expected_commit': off['commit_id'],
        })
        self.assertEqual(code, 200)
        self.assertEqual(deleted['status'], 'deleted')

    def test_rumor_suggester_generates_and_accepts_structured_rumors_and_protagonist_solo_filter(self):
        cal = self.pipe.campaign.calendar

        def seed(state):
            save_rumor(state, {
                'id': 'rm_existing',
                'title': 'Старый слух',
                'text': 'На кухне сожгли кашу.',
                'circles': ['other'],
                'started_at': '1180-06-04',
                'fade_days': 7,
            }, current_day='1180-06-05', calendar=cal)

        write_commit(self.db, self.pipe.tree, seed)

        # Solo scene with protagonist passed in `present` must still be treated as solo_scene!
        res_solo = select_scene_rumors(
            self.state(), self.cards, present=['aiden'],
            current_day='1180-06-05', ego_rumors=8, calendar=cal, protagonist_id='aiden',
        )
        self.assertEqual(res_solo['selected'], [])
        self.assertEqual(res_solo['blocked_reason'], 'solo_scene')

        # Run structured rumor suggester
        self.suggester_reply = {
            'summary': 'Два свежих слуха в монастыре.',
            'items': [{
                'title': 'Шёпот в библиотеке',
                'text': 'Студенты шепчутся, что Эдельгард искала старые имперские хроники.',
                'initial_version': 'Говорят, Эдельгард вынесла из архива запрещённую книгу.',
                'truth': 'partial',
                'note': 'Она просто сверяла даты договора.',
                'about': ['Эдельгард', 'aiden'],
                'circles': ['black_eagles', 'invalid_circle'],
                'spread': 'slow',
                'fade_days': 10,
                'reactions': [{'who': 'Сетет', 'what': 'Проверяет формуляры библиотеки.'}],
            }],
        }
        code, run_res = self.api.handle_post('/panel/api/suggest/run', {
            'kind': 'rumors',
            'actor_ids': ['edelgard'],
            'hint': 'библиотека',
        })
        self.assertEqual(code, 200)
        self.assertIsNotNone(self.last_suggester_payload)
        self.assertTrue(any(r['id'] == 'rm_existing' for r in self.last_suggester_payload['existing_rumors']))
        self.assertTrue(any(c['id'] == 'ashen_wolves' and c['closed'] for c in self.last_suggester_payload['valid_circles']))

        draft = run_res['draft']
        self.assertEqual(len(draft['items']), 1)
        it = draft['items'][0]
        self.assertEqual(it['circles'], ['black_eagles'])
        self.assertEqual(it['about'], ['edelgard', 'aiden'])
        self.assertEqual(it['reactions'][0]['who'], 'seteth')

        code, acc = self.api.handle_post('/panel/api/suggest/accept', {
            'job_id': draft['job_id'],
            'indices': [0],
        })
        self.assertEqual(code, 200)
        saved_all = list_rumors(self.state(), current_day='1180-06-05', calendar=cal)
        new_rm = next(r for r in saved_all if r['id'] != 'rm_existing')
        self.assertFalse(new_rm['legacy'])
        self.assertEqual(new_rm['title'], 'Шёпот в библиотеке')
        self.assertEqual(new_rm['circles'], ['black_eagles'])
        self.assertEqual(new_rm['truth'], 'partial')
        self.assertEqual(new_rm['note'], 'Она просто сверяла даты договора.')
        self.assertEqual(len(new_rm['versions']), 1)
        self.assertEqual(new_rm['reactions'][0]['who'], 'seteth')
        self.assertEqual(new_rm['origin'], 'suggester')

    def test_suggester_discard_deep_echo_offscreen_life_and_target_circles(self):
        # Seed 1 old important arc/episode with Yuri & Felix + 12 fresh episodes on one date with Edelgard
        old_events = [
            {'id': 1, 'date': '1180-05-10', 'kind': 'arc', 'important': True,
             'known_by': ['yuri', 'felix'], 'text': 'Юрий и Феликс тайно договорились о проходе через Бездну.'},
            {'id': 2, 'date': '1180-05-15', 'kind': 'episode', 'important': False,
             'known_by': ['yuri'], 'text': 'Юрий проверял старые печати под собором.'},
        ]
        fresh_same_day = [
            {'id': 10 + i, 'date': '1180-06-05', 'kind': 'episode', 'important': False,
             'known_by': ['edelgard', 'aiden'], 'text': f'Эпизод урока истории #{i} с Эдельгард.'}
            for i in range(12)
        ]

        def seed(state):
            state['world_state'].setdefault('lives', {})['yuri'] = {
                'actor_id': 'yuri', 'current_focus': 'Расследует утечку припасов в Бездне', 'status': 'active',
            }

        write_commit(self.db, self.pipe.tree, seed)
        for ev in old_events + fresh_same_day:
            code, _ = self.api.handle_post('/panel/api/episode/add', {
                'text': ev['text'],
                'date': ev['date'],
                'known_by': ev['known_by'],
                'visibility': 'restricted',
            })
            self.assertEqual(code, 200)
        stored_evs = self.pipe.view.events(active_commit(self.db))
        arc_id = next(e['id'] for e in stored_evs if 'тайно договорились' in e['text'])
        yuri_ep_id = next(e['id'] for e in stored_evs if 'старые печати' in e['text'])

        # 1. deep_echo for Felix pulls the old May episode instead of getting drowned out by 12 fresh June lessons
        self.suggester_reply = {
            'summary': 'Отголосок давней встречи.',
            'items': [{
                'title': 'Старый сговор в Бездне',
                'text': 'В Бездне снова вспомнили о тайном проходе, о котором договаривался Феликс.',
                'circles': ['church'],  # model forgot target circle -> must enforce target_circles!
                'about': ['yuri', 'felix'],
                'truth': 'true',
                'note': 'Отголосок майской сделки.',
            }],
        }
        code, res = self.api.handle_post('/panel/api/suggest/run', {
            'kind': 'rumors',
            'focus_mode': 'deep_echo',
            'actor_ids': ['felix'],
            'circles': ['ashen_wolves'],
            'hint': 'Бездна',
        })
        self.assertEqual(code, 200)
        past_ids = [e['id'] for e in self.last_suggester_payload['relevant_past_scenes']]
        self.assertIn(arc_id, past_ids[:3])
        # Target circle enforced
        self.assertIn('ashen_wolves', res['draft']['items'][0]['circles'])

        # 2. Discard draft via /panel/api/suggest/discard
        jid = res['draft']['job_id']
        code, disc = self.api.handle_post('/panel/api/suggest/discard', {'job_id': jid})
        self.assertEqual(code, 200)
        self.assertEqual(disc['status'], 'discarded')
        # Second discard fails cleanly with 400; missing draft gives 404
        code, _ = self.api.handle_post('/panel/api/suggest/discard', {'job_id': jid})
        self.assertEqual(code, 400)
        code, _ = self.api.handle_post('/panel/api/suggest/discard', {'job_id': 'no_such_job'})
        self.assertEqual(code, 404)
        # Accepting a discarded draft fails
        with self.assertRaises(RuntimeError):
            self.api.suggesters.accept_suggestion(jid)

        # 3. offscreen_life with empty actors & target_circles=['ashen_wolves'] auto-picks Yuri!
        code, _ = self.api.handle_post('/panel/api/suggest/run', {
            'kind': 'rumors',
            'focus_mode': 'offscreen_life',
            'circles': ['ashen_wolves'],
        })
        self.assertEqual(code, 200)
        self.assertEqual(self.last_suggester_payload['rumor_mode'], 'offscreen_life')
        self.assertEqual(self.last_suggester_payload['recent_events'], [])
        dossier_ids = [d['id'] for d in self.last_suggester_payload['spotlight_dossiers']]
        self.assertIn('yuri', dossier_ids)

        # 4. Offscreen generator also receives relevant_past_scenes for picked actors
        self.suggester_reply = {
            'summary': 'За кадром в Бездне.',
            'items': [{'subtype': 'happening', 'title': 'Тайная встреча', 'text': 'Юрий проверил печати.', 'actors': ['yuri']}],
        }
        code, _ = self.api.handle_post('/panel/api/suggest/run', {
            'kind': 'offscreen',
            'actor_ids': ['yuri'],
        })
        self.assertEqual(code, 200)
        off_past_ids = [e['id'] for e in self.last_suggester_payload['relevant_past_scenes']]
        self.assertIn(arc_id, off_past_ids[:3])
        self.assertIn(yuri_ep_id, off_past_ids[:3])

    def test_server_silently_ignores_client_connection_abort(self):
        from connector_neon.connector.server import make_handler

        handler_cls = make_handler(self.pipe, self.api)
        h = handler_cls.__new__(handler_cls)
        h.send_response = lambda *a, **kw: None
        h.send_header = lambda *a, **kw: None
        h.end_headers = lambda *a, **kw: None

        class AbortedWriter:
            def write(self, _data):
                raise ConnectionAbortedError('WinError 10053')

        h.wfile = AbortedWriter()
        # Must not raise!
        h._send_bytes(200, b'ok', 'text/plain')


if __name__ == '__main__':
    unittest.main()
