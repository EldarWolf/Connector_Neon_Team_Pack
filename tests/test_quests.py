"""Tests for Living Quests (world/quests.py, PromptV2 isolation, Director, Day Tick, Review Step 2, Diff, Panel API)."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from connector_neon.connector import TurnPipeline  # noqa: F401
from connector_neon.panel.api import PanelApi
from connector_neon.panel.quests import handle_quests
from connector_neon.panel.trace_diff import compare_traces
from connector_neon.assemble.prompt_v2 import PromptV2
from connector_neon.campaign.schema import CalendarConfig, CampaignConfig, ProtagonistConfig
from connector_neon.director.ensemble import ScenePacket
from connector_neon.memory import active_commit, empty_memory_state, ensure_root_commit, write_commit
from connector_neon.store import TreeStore, open_store
from connector_neon.world.quests import (
    _parse_json_obj,
    apply_review_quest_updates,
    arm_quest_clue,
    build_memory_entry_for_quest,
    build_quest_from_graph,
    clean_review_quest_updates,
    delete_quest,
    generate_quest_via_llm,
    quest_day_tick_notices,
    render_quests_for_director,
    render_quests_for_writer,
    sanitize_quests_for_trace,
    save_quest,
    select_scene_quests,
)


def _make_campaign() -> CampaignConfig:
    return CampaignConfig(
        id='test-quests',
        title='Test Quests',
        root=Path('.'),
        raw={},
        protagonist=ProtagonistConfig(id='aiden', name='Айден', aliases=('Айдена',)),
        calendar=CalendarConfig(leap_years=False, default_date='1180-06-02'),
        factions={'church': 'Церковь'},
    )


def _sample_quest(**overrides) -> dict:
    base = {
        'id': 'q_convoy',
        'title': 'Пропавший обоз',
        'kind': 'investigation',
        'status': 'active',
        'pinned': False,
        'blind_spoiler': True,
        'premise': 'Пропал обоз с лекарствами для госпиталя.',
        'gm_truth': 'СЕКРЕТ_ИНТЕНДАНТ_ГАНС_ПОДКУПИЛ_СТРАЖУ',
        'gm_next_move': 'СЕКРЕТ_ПОДЖОГ_САРАЯ',
        'party_actors': ['aiden', 'shamir'],
        'related_actors': ['manuela'],
        'places': ['госпиталь', 'конюшни'],
        'keywords': ['обоз', 'накладн'],
        'known_facts': [
            {'id': 'kf_1', 'text': 'Болты с оси открутили чистым ключом.', 'date': '1180-06-02', 'known_by': []},
            {'id': 'kf_2', 'text': 'Айден один видел серый плащ у ворот.', 'date': '1180-06-02', 'known_by': ['aiden']},
        ],
        'leads': [
            {'id': 'ld_1', 'text': 'Сверить накладную у Мануэлы.', 'status': 'open', 'target_actors': ['manuela'], 'target_places': ['госпиталь']},
        ],
        'hidden_clues': [
            {
                'id': 'hc_and',
                'text': 'УЛИКА_МЕСТО_И_NPC_СКЛАД_3',
                'trigger_places': ['госпиталь'],
                'trigger_actors': ['manuela'],
                'trigger_keywords': [],
                'condition': 'Осмотреть накладную',
            },
            {
                'id': 'hc_kw',
                'text': 'УЛИКА_ТОЛЬКО_ПО_СЛОВУ_СУРГУЧ',
                'trigger_places': [],
                'trigger_actors': [],
                'trigger_keywords': ['сургуч'],
                'condition': 'Проверить печать',
            },
            {
                'id': 'hc_empty',
                'text': 'УЛИКА_ПУСТОЙ_ТРИГГЕР_НИКОГДА',
                'trigger_places': [],
                'trigger_actors': [],
                'trigger_keywords': [],
                'condition': '',
            },
        ],
        'world_pressure': 'Лекарств хватит на 3 дня.',
        'deadline_date': '1180-06-05',
        'started_at': '1180-06-02',
    }
    base.update(overrides)
    return base


class QuestsCoreTests(unittest.TestCase):
    def test_zero_leak_in_writer_arbiter_and_trace(self):
        state = empty_memory_state()
        save_quest(state, _sample_quest(), current_day='1180-06-02')
        camp = _make_campaign()
        cards = {
            'shamir': {'name': 'Шамир', 'group': 'church'},
            'ignatz': {'name': 'Игнац', 'group': 'golden_deer'},
            'manuela': {'name': 'Мануэла', 'group': 'church'},
        }
        sel = select_scene_quests(
            state,
            cards,
            present=['shamir', 'ignatz'],
            place_key='Фодлан -> Гаррег Мах -> Столовая',
            player_text='Говорим про обоз',
            protagonist_id='aiden',
        )
        self.assertEqual(len(sel['selected']), 1)
        pub = sel['selected'][0]
        self.assertNotIn('gm_truth', pub)
        self.assertNotIn('gm_next_move', pub)
        self.assertEqual(pub['triggered_clues'], [])

        # PromptV2 build check: zero leak in stable_block, turn_block, arbiter_block, trace
        packet = ScenePacket(
            scene_id='s1',
            place_key='Фодлан -> Гаррег Мах -> Столовая',
            present_actors=['shamir', 'ignatz'],
            scene_tags=[],
            brief='Обед в столовой',
        )
        prompt = PromptV2(camp).build(
            state=state,
            cards=cards,
            events=[],
            packet=packet,
            history=[],
            player_action='Что ты думаешь про обоз?',
            current_clock='1180-06-02 12:00',
        )
        forbidden = (
            'СЕКРЕТ_ИНТЕНДАНТ_ГАНС_ПОДКУПИЛ_СТРАЖУ',
            'СЕКРЕТ_ПОДЖОГ_САРАЯ',
            'УЛИКА_МЕСТО_И_NPC_СКЛАД_3',
            'УЛИКА_ТОЛЬКО_ПО_СЛОВУ_СУРГУЧ',
            'УЛИКА_ПУСТОЙ_ТРИГГЕР_НИКОГДА',
        )
        combined = prompt.stable_block + '\n' + prompt.turn_block + '\n' + prompt.arbiter_block + '\n' + str(prompt.trace.get('quests'))
        for secret in forbidden:
            self.assertNotIn(secret, combined)
        # Quest lives in dynamic turn_block, NEVER stable_block or arbiter_block
        self.assertIn('[АКТИВНЫЕ КВЕСТЫ И КАНОН ДЕЛА]', prompt.turn_block)
        self.assertNotIn('[АКТИВНЫЕ КВЕСТЫ И КАНОН ДЕЛА]', prompt.stable_block)
        self.assertNotIn('[АКТИВНЫЕ КВЕСТЫ И КАНОН ДЕЛА]', prompt.arbiter_block)
        # Epistemic labels for mixed room & PC-only fact
        self.assertIn('[в курсе в сцене: Шамир; НЕ знают: Игнац]', prompt.turn_block)
        self.assertIn('[только Айден; Игнац, Шамир этого НЕ знают]', prompt.turn_block)

    def test_clue_triggers_strict_and_and_manual_arm(self):
        state = empty_memory_state()
        save_quest(state, _sample_quest(), current_day='1180-06-02')

        # Place matches, actor missing -> MUST NOT trigger hc_and
        s1 = select_scene_quests(state, {}, present=['shamir'], place_key='госпиталь', protagonist_id='aiden')
        self.assertEqual([c['id'] for c in s1['selected'][0]['triggered_clues']], [])

        # Actor matches, place missing -> MUST NOT trigger hc_and
        s2 = select_scene_quests(state, {}, present=['manuela'], place_key='столовая', protagonist_id='aiden')
        self.assertEqual([c['id'] for c in s2['selected'][0]['triggered_clues']], [])

        # Both match -> MUST trigger hc_and ONLY (empty trigger never fires)
        s3 = select_scene_quests(state, {}, present=['manuela'], place_key='монастырь -> госпиталь', protagonist_id='aiden')
        self.assertEqual([c['id'] for c in s3['selected'][0]['triggered_clues']], ['hc_and'])

        # Keyword match triggers hc_kw
        s4 = select_scene_quests(state, {}, present=['shamir'], place_key='двор', player_text='Проверяю сургучную печать', protagonist_id='aiden')
        self.assertEqual([c['id'] for c in s4['selected'][0]['triggered_clues']], ['hc_kw'])

        # Manual arm triggers hc_empty even without matching place/actor/keywords
        arm_quest_clue(state, 'q_convoy', 'hc_empty', armed=True)
        s5 = select_scene_quests(state, {}, present=['shamir'], place_key='двор', protagonist_id='aiden')
        self.assertEqual([c['id'] for c in s5['selected'][0]['triggered_clues']], ['hc_empty'])

    def test_director_sees_full_gm_layer(self):
        state = empty_memory_state()
        save_quest(state, _sample_quest(), current_day='1180-06-02')
        sel = select_scene_quests(state, {}, present=['shamir'], place_key='двор', protagonist_id='aiden')
        d_items = render_quests_for_director(sel['selected_gm'], {'aiden': 'Айден', 'shamir': 'Шамир'})
        self.assertEqual(len(d_items), 1)
        self.assertEqual(d_items[0]['gm_truth'], 'СЕКРЕТ_ИНТЕНДАНТ_ГАНС_ПОДКУПИЛ_СТРАЖУ')
        self.assertEqual(d_items[0]['gm_next_move'], 'СЕКРЕТ_ПОДЖОГ_САРАЯ')
        self.assertEqual(len(d_items[0]['hidden_clues']), 3)

    def test_budget_pinned_linked_and_no_relevance(self):
        state = empty_memory_state()
        save_quest(state, _sample_quest(id='q_pin', title='Pinned', pinned=True, party_actors=[], related_actors=[], places=[], keywords=[]))
        save_quest(state, _sample_quest(id='q_link', title='Linked', linked_node_id='node_climax', party_actors=[], related_actors=[], places=[], keywords=[]))
        save_quest(state, _sample_quest(id='q_auto1', title='Auto1', party_actors=['shamir'], related_actors=[], places=[], keywords=[]))
        save_quest(state, _sample_quest(id='q_auto2', title='Auto2', party_actors=['shamir'], related_actors=[], places=[], keywords=[]))
        save_quest(state, _sample_quest(id='q_irrel', title='Irrelevant', party_actors=['claude'], related_actors=[], places=['альмира'], keywords=['неведомое']))

        sel = select_scene_quests(state, {}, present=['shamir'], place_key='двор', armed_node_id='node_climax', protagonist_id='aiden')
        picked_ids = [q['id'] for q in sel['selected']]
        self.assertEqual(picked_ids, ['q_pin', 'q_link', 'q_auto1'])
        skip_map = {s['id']: s['reason'] for s in sel['skipped']}
        self.assertEqual(skip_map['q_auto2'], 'budget')
        self.assertEqual(skip_map['q_irrel'], 'no_scene_relevance')

    def test_graph_migration_and_close_memory_entry(self):
        state = empty_memory_state()
        state.setdefault('world_state', {})['story_graph'] = {
            'lines': {
                'line_x': {'id': 'line_x', 'title': 'Линия X', 'brief': 'Краткое описание', 'people': ['shamir'], 'status': 'active'},
            },
            'nodes': {
                'node_1': {
                    'id': 'node_1', 'line_id': 'line_x', 'title': 'Сцена 1', 'premise': 'Начало',
                    'participants': ['catherine'], 'place_hints': ['двор'], 'beats': [{'text': 'Найти письмо'}],
                    'status': 'prepared',
                },
            },
        }
        q_line = build_quest_from_graph(state, line_id='line_x', current_day='1180-06-02', protagonist_id='aiden')
        self.assertEqual(q_line['source_graph_ref'], {'kind': 'line', 'id': 'line_x'})
        self.assertIn('shamir', q_line['party_actors'])
        self.assertIn('catherine', q_line['party_actors'])
        self.assertIn('line_x', state['world_state']['story_graph']['lines'])  # original untouched

        q_node = build_quest_from_graph(state, node_id='node_1', current_day='1180-06-02', protagonist_id='aiden')
        self.assertEqual(q_node['linked_node_id'], 'node_1')
        self.assertEqual(q_node['leads'][0]['text'], 'Найти письмо')

        mem = build_memory_entry_for_quest({**q_line, 'status': 'completed', 'resolution': 'Угроза устранена'}, current_day='1180-06-05', protagonist_id='aiden')
        self.assertEqual(mem['kind'], 'arc')
        self.assertEqual(mem['game_date'], '1180-06-02')
        self.assertEqual(mem['game_date_end'], '1180-06-05')
        self.assertIn('aiden', mem['known_by'])
        self.assertIn('shamir', mem['known_by'])

    def test_day_tick_notices(self):
        state = empty_memory_state()
        camp = _make_campaign()
        save_quest(state, _sample_quest(id='q_today', title='Today', deadline_date='1180-06-05', updated_day='1180-06-05'))
        save_quest(state, _sample_quest(id='q_over', title='Overdue', deadline_date='1180-06-03', updated_day='1180-06-01', clock_id='clk_1'))
        notices = quest_day_tick_notices(state, '1180-06-05', calendar=camp.calendar, completed_clock_ids={'clk_1'})
        kinds = {(n['quest_id'], n['kind']) for n in notices}
        self.assertIn(('q_today', 'deadline_today'), kinds)
        self.assertIn(('q_over', 'deadline_overdue'), kinds)
        self.assertIn(('q_over', 'clock_completed'), kinds)
        self.assertIn(('q_over', 'stale'), kinds)

    def test_review_step2_clean_and_apply(self):
        state = empty_memory_state()
        save_quest(state, _sample_quest(), current_day='1180-06-02')
        raw_upd = [{
            'quest_id': 'q_convoy',
            'add_known': [{'text': 'Интендант хромал на левую ногу.', 'known_by': ['Шамир']}],
            'discover_clues': ['hc_kw'],
            'add_leads': [{'text': 'Проверить сапожную лавку.'}],
            'close_leads': [{'lead_id': 'ld_1', 'status': 'closed'}],
            'world_pressure': 'Осталось 2 дня.',
            'gm_updates': {'gm_next_move': 'НОВЫЙ_ХОД_ОППОНЕНТОВ'},
        }]
        raw_new = [{'title': 'Новая арка', 'kind': 'arc', 'premise': 'Что-то важное', 'party_actors': ['Шамир']}]
        cards = {'shamir': {'name': 'Шамир'}}
        cleaned, new_qs = clean_review_quest_updates(raw_upd, raw_new, state, cards, {}, current_day='1180-06-03', protagonist_id='aiden')
        self.assertEqual(len(cleaned), 1)
        self.assertTrue(cleaned[0]['blind_spoiler'])
        self.assertEqual(cleaned[0]['add_known'][0]['known_by'], ['shamir'])

        # Apply WITHOUT gm_allowed_ids -> gm_next_move MUST stay untouched
        apply_review_quest_updates(state, cleaned, new_qs, current_day='1180-06-03', protagonist_id='aiden', gm_allowed_ids=set())
        q_after = state['world_state']['quests']['items']['q_convoy']
        self.assertEqual(q_after['gm_next_move'], 'СЕКРЕТ_ПОДЖОГ_САРАЯ')
        self.assertTrue(any(c['id'] == 'hc_kw' and c['discovered'] for c in q_after['hidden_clues']))
        self.assertTrue(any('УЛИКА_ТОЛЬКО_ПО_СЛОВУ_СУРГУЧ' in f['text'] for f in q_after['known_facts']))
        self.assertEqual(q_after['leads'][0]['status'], 'closed')
        self.assertEqual(q_after['world_pressure'], 'Осталось 2 дня.')
        self.assertEqual(len(state['world_state']['quests']['items']), 2)

        # Now apply WITH gm_allowed_ids -> gm_next_move updates
        apply_review_quest_updates(state, cleaned, [], current_day='1180-06-03', protagonist_id='aiden', gm_allowed_ids={'q_convoy'})
        self.assertEqual(state['world_state']['quests']['items']['q_convoy']['gm_next_move'], 'НОВЫЙ_ХОД_ОППОНЕНТОВ')

    def test_trace_diff_quests(self):
        a = {
            'sent_to_writer': {'stable_block': 'S', 'turn_block': 'T1'},
            'quests': {'selected': [{'id': 'q1', 'title': 'Q1', 'reason': 'place', 'triggered_clues_count': 0}]},
        }
        b = {
            'sent_to_writer': {'stable_block': 'S', 'turn_block': 'T2'},
            'quests': {'selected': [
                {'id': 'q1', 'title': 'Q1', 'reason': 'place', 'triggered_clues_count': 1},
                {'id': 'q2', 'title': 'Q2', 'reason': 'mention', 'triggered_clues_count': 0},
            ]},
        }
        diff = compare_traces(a, b)['quests_diff']
        self.assertEqual([x['id'] for x in diff['added']], ['q2'])
        self.assertEqual([x['id'] for x in diff['changed']], ['q1'])

    def test_panel_api_roundtrip(self):
        import threading
        from connector_neon.memory import CampaignView

        class _DummyPipeline:
            def __init__(self, db_path):
                self.db = open_store(Path(db_path), create=True)
                self.tree = TreeStore(self.db)
                self.view = CampaignView(self.db, self.tree)
                self.db_lock = threading.RLock()
                self.campaign = _make_campaign()
                ensure_root_commit(self.db, self.tree)

        with tempfile.TemporaryDirectory() as tmp:
            p = _DummyPipeline(str(Path(tmp) / 't.sqlite3'))
            try:
                code, res = handle_quests(p, 'save', {'quest': _sample_quest()})
                self.assertEqual(code, 200)
                self.assertEqual(res['quest']['id'], 'q_convoy')

                code, prev = handle_quests(p, 'preview', {'place_key': 'госпиталь', 'present': ['manuela'], 'respect_blind_spoiler': True})
                self.assertEqual(code, 200)
                self.assertIn('УЛИКА_МЕСТО_И_NPC_СКЛАД_3', prev['writer_text'])
                self.assertNotIn('СЕКРЕТ_ИНТЕНДАНТ_ГАНС_ПОДКУПИЛ_СТРАЖУ', prev['writer_text'])
                self.assertTrue(prev['director_items'][0]['blind_spoiler'])

                code, closed = handle_quests(p, 'close', {'quest_id': 'q_convoy', 'status': 'completed', 'resolution': 'Раскрыто', 'save_to_memory': True})
                self.assertEqual(code, 200)
                self.assertIsNotNone(closed.get('memory_event_id'))

                code, deleted = handle_quests(p, 'delete', {'id': 'q_convoy'})
                self.assertEqual(code, 200)
            finally:
                p.db.close()

    def test_parse_json_obj_fenced_and_trailing_commas(self):
        raw = 'Вот результат:\n```json\n{"title": "Дело {А}", "keywords": ["раз", "два",],}\n```\nКонец.'
        parsed = _parse_json_obj(raw)
        self.assertEqual(parsed['title'], 'Дело {А}')
        self.assertEqual(parsed['keywords'], ['раз', 'два'])

    def test_generate_quest_retries_without_reasoning_on_length_truncation(self):
        calls = []

        class _StubPipeline:
            campaign = _make_campaign()

            def dispatch_llm(self, role, body, *, purpose=''):
                calls.append({'role': role, 'body': body, 'purpose': purpose})
                if len(calls) == 1:
                    return {
                        'choices': [{
                            'finish_reason': 'length',
                            'message': {'content': '{"title": "Лисития", "known_facts": [{"text": "Анна", "date": "118'},
                        }]
                    }
                return {
                    'choices': [{
                        'finish_reason': 'stop',
                        'message': {'content': '{"title": "Спасти Лиситию", "premise": "Поиск лекарства", "party_actors": ["aiden", "lysithea"], "hidden_clues": []}'},
                    }]
                }

        q = generate_quest_via_llm(
            _StubPipeline(),
            empty_memory_state(),
            {'lysithea': {'name': 'Лисития'}},
            idea='Помочь Лиситии с двумя гербами',
            current_day='1180-06-02',
        )
        self.assertEqual(len(calls), 2)
        self.assertNotIn('reasoning', calls[0]['body'])
        self.assertEqual(calls[1]['body'].get('reasoning'), {'enabled': False})
        self.assertEqual(q['title'], 'Спасти Лиситию')

    def test_generate_quest_raises_clear_russian_error_when_truncated_twice(self):
        class _AlwaysTruncated:
            campaign = _make_campaign()

            def dispatch_llm(self, role, body, *, purpose=''):
                return {
                    'choices': [{
                        'finish_reason': 'length',
                        'message': {'content': '{"title": "Обрез'},
                    }]
                }

        with self.assertRaises(ValueError) as ctx:
            generate_quest_via_llm(
                _AlwaysTruncated(),
                empty_memory_state(),
                {},
                idea='Тест обрезки',
                current_day='1180-06-02',
            )
        msg = str(ctx.exception)
        self.assertIn('finish_reason=length', msg)
        self.assertIn('utility', msg)

    def test_no_double_quoted_onclick_with_jsattr(self):
        import re
        panel_dir = Path(__file__).resolve().parent.parent / 'connector_neon' / 'panel'
        for name in ('quests.js', 'day_tick.js'):
            text = (panel_dir / name).read_text(encoding='utf-8')
            self.assertEqual(
                re.findall(r'onclick="[^"]*jsAttr', text),
                [],
                f'Found double-quoted onclick containing jsAttr in {name}',
            )
            # Also ensure no single-quoted string literal breaks a single-quoted onclick attribute using jsAttr.
            for m in re.finditer(r"onclick='([^']*jsAttr[^']*)'", text):
                self.assertNotIn("'", m.group(1).replace("''", ''), f'Unexpected single quote inside onclick in {name}: {m.group(0)}')


if __name__ == '__main__':
    unittest.main()
