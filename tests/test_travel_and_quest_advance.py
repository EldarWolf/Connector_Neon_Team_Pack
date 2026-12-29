"""Tests for off-screen ally quest advancement, NPC-to-NPC prose rules, and road event generator."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path

from connector_neon.connector import TurnPipeline  # noqa: F401
from connector_neon.air.prose import STORY_LENGTH_MODES, _PASSIVE_OVERRIDE_TEXT, writer_request_body
from connector_neon.campaign.schema import CalendarConfig, CampaignConfig, ProtagonistConfig
from connector_neon.director.road_event import (
    ROAD_EVENT_KINDS,
    apply_road_event_to_live_scene,
    generate_road_event,
)
from connector_neon.memory import CampaignView, active_commit, empty_memory_state, ensure_root_commit, write_commit
from connector_neon.panel.quests import handle_quests
from connector_neon.store import TreeStore, open_store
from connector_neon.world.clocks import unread_mail_line
from connector_neon.world.quests import (
    advance_quest_via_llm,
    render_quests_for_writer,
    save_quest,
    select_scene_quests,
)


def _make_campaign() -> CampaignConfig:
    return CampaignConfig(
        id='test-travel-quests',
        title='Test Travel & Quests',
        root=Path('.'),
        raw={},
        protagonist=ProtagonistConfig(id='aiden', name='Айден', aliases=('Айдена',)),
        calendar=CalendarConfig(leap_years=False, default_date='1180-06-03'),
        factions={'church': 'Церковь', 'blue_lions': 'Синие Львы'},
    )


class _DummyPipeline:
    def __init__(self, db, tree, campaign, reply_payload: dict | list[dict]):
        self.db = db
        self.tree = tree
        self.view = CampaignView(db, tree)
        self.campaign = campaign
        self.db_lock = threading.RLock()
        self.ledger = _DummyLedger()
        self.calls: list[dict] = []
        self._replies = list(reply_payload) if isinstance(reply_payload, list) else [reply_payload]

    def dispatch_llm(self, role, body, *, purpose=''):
        self.calls.append({'role': role, 'body': body, 'purpose': purpose})
        idx = min(len(self.calls) - 1, len(self._replies) - 1)
        content = json.dumps(self._replies[idx], ensure_ascii=False)
        return {'choices': [{'message': {'content': content}, 'finish_reason': 'stop'}]}


class _DummyLedger:
    def statuses(self, undo_calls=()):
        return {}


class QuestAllyEpistemicsTests(unittest.TestCase):
    def test_ally_finding_hidden_until_knower_present(self):
        state = empty_memory_state()
        save_quest(
            state,
            {
                'id': 'q_cell',
                'title': 'Кроты в белых плащах',
                'kind': 'investigation',
                'status': 'active',
                'pinned': True,
                'premise': 'Расследование ячейки Западной церкви.',
                'gm_truth': 'СЕКРЕТ_КРОТА_В_ОХРАНЕ',
                'party_actors': ['aiden', 'shamir', 'seteth'],
                'known_facts': [
                    {'id': 'kf_shared', 'text': 'Тилло под стражей у Сетета.', 'date': '1180-06-02', 'known_by': []},
                    {'id': 'kf_ally', 'text': 'ШАМИР_НАШЛА_ПРОПАВШИЙ_ЛИСТ_ИЗ_ЖУРНАЛА', 'date': '1180-06-03', 'known_by': ['shamir', 'seteth']},
                ],
                'leads': [{'id': 'ld_1', 'text': 'Проверить журнал южных ворот', 'status': 'open', 'target_actors': ['shamir']}],
            },
            current_day='1180-06-03',
        )
        cards = {
            'shamir': {'name': 'Шамир'},
            'seteth': {'name': 'Сетет'},
            'dimitri': {'name': 'Димитрий'},
            'felix': {'name': 'Феликс'},
        }
        names = {'aiden': 'Айден', 'shamir': 'Шамир', 'seteth': 'Сетет', 'dimitri': 'Димитрий', 'felix': 'Феликс'}

        # On the road with Dimitri & Felix: neither Aiden nor present NPCs know kf_ally -> MUST NOT appear in Writer!
        sel_road = select_scene_quests(
            state, cards, present=['dimitri', 'felix'], place_key='Восточный тракт', protagonist_id='aiden',
        )
        txt_road = render_quests_for_writer(sel_road['selected'], names, protagonist_name='Айден')
        self.assertIn('Тилло под стражей', txt_road)
        self.assertNotIn('ШАМИР_НАШЛА_ПРОПАВШИЙ_ЛИСТ_ИЗ_ЖУРНАЛА', txt_road)
        # But GM view (for Director / Review) keeps it!
        gm_texts = [f['text'] for f in sel_road['selected_gm'][0]['known_facts']]
        self.assertIn('ШАМИР_НАШЛА_ПРОПАВШИЙ_ЛИСТ_ИЗ_ЖУРНАЛА', gm_texts)

        # Back in Garreg Mach with Shamir: Shamir DOES know -> appears WITH explicit "Aiden doesn't know yet" tag!
        sel_back = select_scene_quests(
            state, cards, present=['shamir', 'dimitri'], place_key='Кабинет Сетета', protagonist_id='aiden',
        )
        txt_back = render_quests_for_writer(sel_back['selected'], names, protagonist_name='Айден')
        self.assertIn('ШАМИР_НАШЛА_ПРОПАВШИЙ_ЛИСТ_ИЗ_ЖУРНАЛА', txt_back)
        self.assertIn('в курсе в сцене: Шамир', txt_back)
        self.assertIn('Айден', txt_back)
        self.assertIn('ЕЩЁ НЕ ЗНА', txt_back)
        self.assertIn('могут сообщить/доложить', txt_back)

    def test_advance_quest_allies_close_leads_and_letter(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = open_store(Path(tmp) / 'test.sqlite3', create=True)
            try:
                tree = TreeStore(db)
                camp = _make_campaign()
                state = empty_memory_state()
                save_quest(
                    state,
                    {
                        'id': 'q_cell',
                        'title': 'Кроты в белых плащах',
                        'kind': 'investigation',
                        'status': 'active',
                        'blind_spoiler': True,
                        'premise': 'Расследование ячейки.',
                        'gm_truth': 'ТАЙНА_КРОТОВ',
                        'party_actors': ['aiden', 'shamir', 'seteth'],
                        'known_facts': [],
                        'leads': [
                            {'id': 'ld_gate', 'text': 'Проверить журнал южных ворот', 'status': 'open', 'target_actors': ['shamir']},
                            {'id': 'ld_remire', 'text': 'Разведка у Ремира', 'status': 'open', 'target_actors': ['seteth']},
                        ],
                    },
                    current_day='1180-06-02',
                )
                ensure_root_commit(db, tree)
                write_commit(db, tree, lambda st: st.update(state), origin='test:seed')
                head = active_commit(db)
                view = CampaignView(db, tree)
                cards = {'shamir': {'name': 'Шамир'}, 'seteth': {'name': 'Сетет'}}
                llm_reply = {
                    'summary': 'Шамир сверила журнал и нашла подмену смены.',
                    'world_pressure': 'Кроты нервничают после проверки ворот.',
                    'gm_next_move': 'Попытаются сменить курьера ночью.',
                    'ally_findings': [
                        {'text': 'На странице за 25 мая вырвана подпись дежурного.', 'known_by': ['Шамир', 'aiden'], 'date': '1180-06-03'},
                    ],
                    'close_leads': [
                        {'lead_id': 'ld_gate', 'status': 'closed'},
                        {'lead_id': 'ld_nonexistent', 'status': 'closed'},
                    ],
                    'add_leads': [{'text': 'Выяснить, кто менял караул 25 мая', 'target_actors': ['Сетет'], 'target_places': ['Южные ворота']}],
                    'add_hidden_clues': [],
                    'letter': {
                        'sender': 'Шамир',
                        'delivery': 'waiting',
                        'gist': 'В журнале южных ворот не хватает подписи за 25 мая. Жду твоего возвращения, детали при личной встрече.',
                    },
                }
                pipe = _DummyPipeline(db, tree, camp, llm_reply)

                # 1. Draft generation via advance_quest_via_llm
                st0 = view.state(head)
                q0 = st0['world_state']['quests']['items']['q_cell']
                prop = advance_quest_via_llm(pipe, st0, cards, q0, current_day='1180-06-03', include_allies=True, allow_letter=True)
                self.assertEqual(len(prop['ally_findings']), 1)
                # Aiden MUST be stripped from ally_findings known_by
                self.assertEqual(prop['ally_findings'][0]['known_by'], ['shamir'])
                self.assertEqual(prop['close_leads'], [{'lead_id': 'ld_gate', 'status': 'closed'}])
                self.assertEqual(prop['add_leads'][0]['target_actors'], ['seteth'])
                self.assertIsNotNone(prop['letter'])
                self.assertEqual(prop['letter']['sender'], 'Шамир')
                self.assertEqual(prop['letter']['delivery'], 'waiting')

                # 2. Apply via Panel handler -> commits facts, closes lead, inserts unread letter
                code, res = handle_quests(pipe, 'advance', {'quest_id': 'q_cell', 'apply': True, 'proposal': prop, 'apply_letter': True})
                self.assertEqual(code, 200)
                self.assertTrue(res.get('letter_id'))
                head2 = active_commit(db)
                st2 = view.state(head2)
                q2 = st2['world_state']['quests']['items']['q_cell']
                self.assertEqual(len(q2['known_facts']), 1)
                self.assertEqual(q2['known_facts'][0]['known_by'], ['shamir'])
                self.assertEqual(q2['known_facts'][0]['source'], 'world_advance')
                lead_statuses = {ld['id']: ld['status'] for ld in q2['leads']}
                self.assertEqual(lead_statuses['ld_gate'], 'closed')
                self.assertEqual(lead_statuses['ld_remire'], 'open')

                lt = st2['letters'][res['letter_id']]
                self.assertEqual(lt['status'], 'unread')
                self.assertEqual(lt['direction'], 'in')
                self.assertEqual(lt['sender'], 'Шамир')
                self.assertEqual(lt['delivery'], 'waiting')
                mail_line = unread_mail_line(st2, camp.protagonist, '1180-06-03')
                self.assertIn('Шамир', mail_line)
                self.assertIn('непрочитанная почта', mail_line)
            finally:
                db.close()


class ProseNpcBanterRulesTests(unittest.TestCase):
    def test_rich_and_passive_encourage_npc_to_npc(self):
        self.assertIn('МЕЖДУ СОБОЙ', STORY_LENGTH_MODES['rich']['sys_rule'])
        self.assertIn('друг с другом', _PASSIVE_OVERRIDE_TEXT)
        body = writer_request_body(
            {'messages': [{'role': 'system', 'content': 'Base.'}, {'role': 'user', 'content': '{}'}]},
            updated_prompt={'player_input': 'Осматриваюсь'},
            prose_mode=True,
            story_length_mode='rich',
        )
        sys_txt = body['messages'][0]['content']
        self.assertIn('NPC↔NPC', sys_txt)
        self.assertIn('молчаливой массовкой', sys_txt)
        self.assertIn('ЗАПРЕТ СУПЕРСЛУХА', sys_txt)


class RoadEventGeneratorTests(unittest.TestCase):
    def test_generate_and_apply_road_event_all_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = open_store(Path(tmp) / 'test.sqlite3', create=True)
            try:
                tree = TreeStore(db)
                camp = _make_campaign()
                state = empty_memory_state()
                state['scene']['clock'] = '1180-06-03T14:20'
                state['characters']['sheets'] = {
                    'dimitri': {'name': 'Димитрий'},
                    'felix': {'name': 'Феликс'},
                    'ingrid': {'name': 'Ингрид'},
                }
                ensure_root_commit(db, tree)
                write_commit(db, tree, lambda st: st.update(state), origin='test:seed')
                db.execute(
                    "INSERT INTO scene_sessions(id, status, place_key, roster_json, brief_json, opened_at, updated_at, revision) "
                    "VALUES('sc_1', 'open', 'Восточный тракт', ?, ?, '2026-12-24T10:00:00Z', '2026-12-24T10:00:00Z', 1)",
                    (
                        json.dumps(['dimitri', 'felix', 'ingrid']),
                        json.dumps({
                            'theme': 'Выезд',
                            'beats': [{'id': 'done_1', 'text': 'Выехали из ворот', 'completion': 'За воротами', 'status': 'done', 'pinned': True}],
                        }, ensure_ascii=False),
                    ),
                )
                db.commit()

                llm_ev = {
                    'title': 'Спор на старом броде',
                    'hook': 'Возница застрял с повозкой, рядом дежурит подозрительный патруль.',
                    'author_request': 'Разыграть встречу у брода с выбором между помощью и обходом.',
                    'narrator_note': 'Феликс раздражается от задержки, Ингрид настаивает проверить повозку.',
                    'beats': [
                        {'text': 'Спутники замечают повозку и спорят, вмешиваться ли.', 'completion': 'Выбрана линия поведения.', 'focus': ['Феликс', 'Ингрид']},
                        {'text': 'Возница объясняет, что везёт овёс для гарнизона.', 'completion': 'Повозка либо проверена, либо оставлена позади.', 'focus': ['dimitri']},
                    ],
                    'npc_angles': [
                        {'actor_id': 'Феликс', 'angle': 'Считает, что это потеря времени.'},
                        {'actor_id': 'Ингрид', 'angle': 'Видит долг помочь путнику.'},
                    ],
                    'possible_outcomes': ['Помочь и узнать слух о заставе', 'Объехать по лесной тропе'],
                }
                pipe = _DummyPipeline(db, tree, camp, llm_ev)
                ev = generate_road_event(
                    pipe,
                    kind='road',
                    hint='После полудня на лесной дороге',
                    place_key='Восточный тракт',
                    present_actors=['dimitri', 'felix', 'ingrid'],
                    blind_spoiler=True,
                )
                self.assertEqual(ev['kind'], 'road')
                self.assertEqual(ev['kind_label'], ROAD_EVENT_KINDS['road'])
                self.assertEqual(len(ev['beats']), 2)
                self.assertEqual(ev['beats'][0]['focus'], ['felix', 'ingrid'])
                self.assertEqual(ev['npc_angles'][0]['actor_id'], 'felix')

                # 1. replace_beats with blind_spoiler=True keeps done/pinned beat and marks new beats blind
                res1 = apply_road_event_to_live_scene(pipe, ev, mode='replace_beats', blind_spoiler=True)
                self.assertEqual(res1['beats_count'], 2)
                brief1 = json.loads(db.execute("SELECT brief_json FROM scene_sessions WHERE id='sc_1'").fetchone()[0])
                self.assertEqual(len(brief1['beats']), 3)
                self.assertEqual(brief1['beats'][0]['id'], 'done_1')
                self.assertTrue(brief1['beats'][1]['blind'])
                self.assertEqual(brief1['beats'][1]['status'], 'now')
                self.assertEqual(brief1['beats'][2]['status'], 'next')

                # 2. append_beats adds to end without wiping existing
                res2 = apply_road_event_to_live_scene(pipe, ev, mode='append_beats', blind_spoiler=False)
                self.assertEqual(res2['beats_count'], 2)
                brief2 = json.loads(db.execute("SELECT brief_json FROM scene_sessions WHERE id='sc_1'").fetchone()[0])
                self.assertEqual(len(brief2['beats']), 5)

                # 3. request_only leaves beats unchanged
                ev_req = {**ev, 'title': 'Новое дело у костра', 'author_request': 'Вечерний разговор у костра.'}
                res3 = apply_road_event_to_live_scene(pipe, ev_req, mode='request_only', blind_spoiler=False)
                self.assertEqual(res3['beats_count'], 0)
                brief3 = json.loads(db.execute("SELECT brief_json FROM scene_sessions WHERE id='sc_1'").fetchone()[0])
                self.assertEqual(len(brief3['beats']), 5)
                self.assertEqual(brief3['theme'], 'Новое дело у костра')
            finally:
                db.close()


if __name__ == '__main__':
    unittest.main()
