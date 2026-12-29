"""Block 4 tests: bonds, reputation, secret clues, belief audit, and LLM suggesters."""
import json
from pathlib import Path
import tempfile
import unittest

from connector_neon.assemble.prompt_v2 import PromptV2
from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.director.ensemble import ScenePacket
from connector_neon.memory import CampaignView, empty_memory_state, write_commit
from connector_neon.panel import PanelApi
from connector_neon.review import TwoStepReview
from connector_neon.review.suggesters import SuggesterEngine, audit_npc_beliefs
from connector_neon.store import open_store
from connector_neon.world.living_world import (
    list_offscreen_bundle,
    list_reputation_circles,
    render_offscreen_for_scene,
    render_scene_bonds,
    save_bond,
    save_reputation,
    toggle_secret_clue,
)


class Block4LivingWorldTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = open_store(Path(self.tmp.name) / 'neon.sqlite3', create=True, shared=True)
        camp_dir = Path(self.tmp.name) / 'camp'
        camp_dir.mkdir()
        (camp_dir / 'campaign.json').write_text(
            '{"id": "f", "title": "F", "protagonist": {"id": "aiden", "name": "Айден"}}',
            encoding='utf-8',
        )
        self.campaign = load_campaign(camp_dir)
        self.presets = PresetStore(Path(self.tmp.name) / 'presets.json')

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_bonds_reputation_and_secret_clues(self):
        st = empty_memory_state('aiden')
        save_bond(st, {'actor_a': 'felix', 'actor_b': 'catherine', 'summary': 'Уважает её клинок, хочет реванш'})
        lines = render_scene_bonds(st, ['felix', 'catherine'])
        self.assertEqual(len(lines), 1)
        self.assertIn('реванш', lines[0])

        save_reputation(st, {'title': 'Синие львы', 'standing': 'высокое уважение', 'text': 'Ценят как наставника'})
        circles = list_reputation_circles(st)
        self.assertEqual(circles[0]['title'], 'Синие львы')

        st['knowledge']['items']['secret:s1'] = {'id': 'secret:s1', 'clues': [{'id': 'c1', 'text': 'Брошь', 'found': False}]}
        sec = toggle_secret_clue(st, 'secret:s1', 'c1', found=True, day='1180-06-01')
        self.assertTrue(sec['clues'][0]['found'])
        self.assertEqual(sec['clues'][0]['found_on'], '1180-06-01')

    def test_belief_audit_and_suggester_draft_accept(self):
        st = empty_memory_state('aiden')
        st['beliefs']['monica'] = {
            f'b{i}': {'text': f'Убеждение номер {i} о монастыре и тренировках на плацу'} for i in range(22)
        }
        st['beliefs']['monica']['long_one'] = {'text': 'А' * 300}
        audit = audit_npc_beliefs(st, max_per_actor=20)
        self.assertEqual(len(audit), 1)
        kinds = {f['kind'] for f in audit[0]['flags']}
        self.assertIn('over_limit', kinds)
        self.assertIn('long', kinds)

        def fake_llm(role, route, body):
            return {'choices': [{'message': {'role': 'assistant', 'content': json.dumps({
                'summary': 'Свежие слухи',
                'items': [{'title': 'Караван', 'text': 'У южных ворот видели обоз из Империи.'}],
            }, ensure_ascii=False)}}]}

        pipe = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)
        eng = SuggesterEngine(pipe)
        draft = eng.suggest('rumors', hint='южные ворота')
        self.assertEqual(len(draft['items']), 1)
        cid = eng.accept_suggestion(draft['job_id'])
        view = CampaignView(self.db, pipe.tree)
        rumors = view.state(cid)['rumors']['items']
        self.assertTrue(any('обоз из Империи' in r['text'] for r in rumors.values()))

    def test_multi_actor_offscreen_suggest_accept_prompt_and_panel_crud(self):
        captured = {}

        def fake_llm(role, route, body):
            captured['payload'] = json.loads(body['messages'][1]['content'])
            return {'choices': [{'message': {'role': 'assistant', 'content': json.dumps({
                'summary': 'Ночью в арсенале случился скрытый спор.',
                'items': [
                    {
                        'subtype': 'happening',
                        'title': 'Спор о клинке',
                        'text': 'Феликс и Катрин поспорили о заточке тренировочного меча и разошлись на взводе.',
                        'actors': ['felix', 'catherine'],
                        'location': 'Арсенал',
                        'visible_trace': 'У Феликса сбиты костяшки, а Катрин холодно отводит взгляд.',
                        'date': '1180-06-02',
                    },
                    {
                        'subtype': 'thread',
                        'title': 'Пропавшая накладная',
                        'text': 'Из кладовой исчез список поставок стали.',
                        'actors': ['catherine'],
                        'location': 'Кладовая',
                        'visible_trace': 'Замок кладовой поцарапан.',
                        'date': '1180-06-02',
                    },
                    {
                        'subtype': 'find',
                        'title': 'Смятая расписка',
                        'text': 'Под стойкой с оружием завалялась расписка с печатью кузнеца.',
                        'actors': ['felix'],
                        'location': 'Главный тренировочный плац',
                        'visible_trace': 'Белеет край пергамента под скамьёй.',
                        'date': '1180-06-02',
                    },
                ],
            }, ensure_ascii=False)}}]}

        pipe = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)

        def seed(st: dict):
            st['scene']['clock'] = '1180-06-02 09:00'
            st['characters']['sheets']['felix'] = {
                'name': 'Феликс',
                'summary': 'Резкий мечник.',
                'current_goal': 'Одолеть Айдена в спарринге',
                'relationships': {'catherine': {'text': 'Уважает её как бойца'}},
            }
            st['characters']['sheets']['catherine'] = {
                'name': 'Катрин',
                'summary': 'Рыцарь Сейрос.',
                'relationships': {'felix': {'text': 'Считает талантливым, но вспыльчивым'}},
            }
            st['world_state']['lives'] = {'felix': {'actor_id': 'felix', 'current_focus': 'Отрабатывает контроль темпа'}}
            st['world_state']['location_catalog'] = {'nodes': [{'name': 'Арсенал'}, {'name': 'Главный тренировочный плац'}]}

        write_commit(self.db, pipe.tree, seed, origin='test:seed', lock=pipe.db_lock)

        panel = PanelApi(pipe, TwoStepReview(pipe))
        st_code, res = panel.handle_post('/panel/api/suggest/run', {
            'kind': 'offscreen',
            'actor_ids': ['felix', 'catherine'],
            'focus_mode': 'mix',
            'hint': 'После вечернего спарринга',
        })
        self.assertEqual(st_code, 200)
        self.assertEqual(len(res['draft']['items']), 3)
        sel_ids = [c['id'] for c in captured['payload']['selected_characters']]
        self.assertEqual(sel_ids, ['felix', 'catherine'])
        self.assertIn('catherine', captured['payload']['selected_characters'][0]['peer_relationships'])
        self.assertEqual(captured['payload']['focus_mode'], 'mix')

        st_acc, acc = panel.handle_post('/panel/api/suggest/accept', {'job_id': res['draft']['job_id'], 'indices': [0, 1, 2]})
        self.assertEqual(st_acc, 200)

        view = CampaignView(self.db, pipe.tree)
        state = view.state(acc['commit_id'])
        bundle = list_offscreen_bundle(state)
        self.assertEqual(len(bundle['happenings']), 1)
        self.assertEqual(len(bundle['threads']), 1)
        self.assertEqual(len(bundle['finds']), 1)

        # Prompt injection: render_offscreen_for_scene + PromptV2
        off_lines = render_offscreen_for_scene(state, ['felix'], 'Гаррег Мах -> Главный тренировочный плац')
        self.assertTrue(any('Спор о клинке' in ln for ln in off_lines))
        self.assertTrue(any('Смятая расписка' in ln for ln in off_lines))

        prompt_builder = PromptV2(self.campaign, max_chars=40000)
        built = prompt_builder.build(
            state=state,
            cards={},
            events=[],
            packet=ScenePacket(
                scene_id='sc_test',
                place_key='Гаррег Мах -> Главный тренировочный плац',
                present_actors=['felix'],
                scene_tags=(),
                brief={},
            ),
            player_action='Осматриваюсь на плацу и здороваюсь с Феликсом',
            history=[],
            current_day='1180-06-02',
        )
        self.assertIn('[ЗА КАДРОМ И СЛЕДЫ В ЛОКАЦИИ]', built.turn_block)
        self.assertIn('Спор о клинке', built.turn_block)
        self.assertIn('Смятая расписка', built.turn_block)

        # CRUD: edit happening, promote to rumor, delete
        hap_id = bundle['happenings'][0]['id']
        sc_save, _ = panel.handle_post('/panel/api/offscreen/save', {
            'subtype': 'happening', 'id': hap_id, 'title': 'Спор о клинке (обновлён)',
            'text': 'Разошлись молча.', 'actors': ['felix'], 'visible_trace': 'Свежий скол на деревянном мече.',
        })
        self.assertEqual(sc_save, 200)
        sc_rm, rm_res = panel.handle_post('/panel/api/offscreen/to-rumor', {
            'title': 'Спор о клинке', 'visible_trace': 'Говорят, Феликс и Катрин повздорили в арсенале.',
        })
        self.assertEqual(sc_rm, 200)
        rm_state = view.state(rm_res['commit_id'])
        self.assertTrue(any('повздорили в арсенале' in r['text'] for r in rm_state['rumors']['items'].values()))

        sc_del, del_res = panel.handle_post('/panel/api/offscreen/delete', {'subtype': 'happening', 'id': hap_id})
        self.assertEqual(sc_del, 200)
        self.assertEqual(len(list_offscreen_bundle(view.state(del_res['commit_id']))['happenings']), 0)

    def test_pairwise_conflicts_cooling_hook_scoping_and_hot_scene_render(self):
        from connector_neon.memory.hooks import is_hook_eligible
        from connector_neon.world.conflicts import (
            conflicted_pairs_for_hooks,
            list_conflicts,
            render_scene_conflicts,
            save_conflict,
        )

        st = empty_memory_state('aiden')
        save_conflict(st, {
            'actor_a': 'byleth', 'actor_b': 'shez', 'severity': 'hot',
            'summary': 'Байлет в прошлом вырезала отряд Шез — старая рана не зажила.',
            'trigger': 'упоминание отряда Шез или Пепельного Демона',
        }, current_day='1180-06-01')
        save_conflict(st, {
            'actor_a': 'ferdinand', 'actor_b': 'monica', 'severity': 'rift',
            'summary': 'Моника публично уличила дом Эгир в лицемерии на лекции.',
        }, current_day='1180-06-01')
        save_conflict(st, {
            'actor_a': 'felix', 'actor_b': 'dimitri', 'severity': 'tension',
            'summary': 'Феликс презирает рыцарскую маску Димитрия.',
        }, current_day='1180-06-01')

        # Auto-cooling check: day 7 -> tension cools (>=6d), rift/hot stay active (<10d)
        on_day7 = {c['actor_a']: c['effective_status'] for c in list_conflicts(st, current_day='1180-06-08', leap_years=False)}
        self.assertEqual(on_day7['felix'], 'cooling')
        self.assertEqual(on_day7['byleth'], 'active')
        self.assertEqual(on_day7['ferdinand'], 'active')

        # Pair-scoped hook suppression: Ferdinand's rift with Monica blocks his hook to Monica,
        # but NEVER blocks his hook to Aiden!
        pairs = conflicted_pairs_for_hooks(st, protagonist_id='aiden', current_day='1180-06-02', leap_years=False)
        h_to_aiden = {'id': 'h1', 'actor_id': 'ferdinand', 'target_ids': ['aiden'], 'title': 'Архив', 'text': 'Поговорить'}
        h_to_monica = {'id': 'h2', 'actor_id': 'ferdinand', 'target_ids': ['monica'], 'title': 'Чай', 'text': 'Позвать на чай'}
        ok_aiden, _ = is_hook_eligible(h_to_aiden, present_actors=['ferdinand', 'monica'], turn_seq=5, conflicted_pairs=pairs, protagonist_id='aiden')
        ok_monica, reason_m = is_hook_eligible(h_to_monica, present_actors=['ferdinand', 'monica'], turn_seq=5, conflicted_pairs=pairs, protagonist_id='aiden')
        self.assertTrue(ok_aiden)
        self.assertFalse(ok_monica)
        self.assertEqual(reason_m, 'actor_in_conflict')

        # Hot NPC↔NPC conflict renders witness-clash guidance when both are present
        lines = render_scene_conflicts(
            st,
            present_actors=['byleth', 'shez'],
            protagonist_id='aiden',
            protagonist_name='Айден',
            name_map={'byleth': 'Байлет', 'shez': 'Шез'},
            current_day='1180-06-02',
            leap_years=False,
        )
        self.assertEqual(len(lines), 1)
        self.assertIn('ГОРЯЧИЙ КОНФЛИКТ NPC↔NPC: Байлет ↔ Шез', lines[0])
        self.assertIn('на глазах Айден', lines[0])


if __name__ == '__main__':
    unittest.main()
