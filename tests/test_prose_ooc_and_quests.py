"""Regression tests for OOC ongoing-song directives, literal newline cleanup, and quest outsider gating/name resolution."""
from __future__ import annotations

import json
import unittest

from connector_neon.air.adjudication import (
    arbiter_request_body,
    extract_ooc_directives,
    is_ongoing_performance_ooc,
)
from connector_neon.air.prose import extract_writer_output, writer_request_body
from connector_neon.memory import empty_memory_state
from connector_neon.world.quests import save_quest, select_scene_quests


class ProseOocAndQuestsTests(unittest.TestCase):
    def test_extract_ooc_and_ongoing_song_detection(self):
        raw = '(ooc: Песня будет длиться ещё несколько ходов, не прерывай её, пока я сам не закончу) Я беру гитару и начинаю перебор.'
        clean, dirs = extract_ooc_directives(raw)
        self.assertEqual(clean, 'Я беру гитару и начинаю перебор.')
        self.assertEqual(dirs, ['Песня будет длиться ещё несколько ходов, не прерывай её, пока я сам не закончу'])
        self.assertTrue(is_ongoing_performance_ooc(dirs))

        clean2, dirs2 = extract_ooc_directives('Обычная реплика без OOC.')
        self.assertEqual(clean2, 'Обычная реплика без OOC.')
        self.assertEqual(dirs2, [])
        self.assertFalse(is_ongoing_performance_ooc(dirs2))

    def test_writer_elevates_ooc_and_includes_anti_fast_forward(self):
        body = {'messages': [{'role': 'system', 'content': 'BASE SYS'}, {'role': 'user', 'content': '{}'}]}
        updated = {
            'player_input': '(ooc: Песня будет длиться ещё несколько ходов, не прерывай её, пока я сам не закончу) Беру первый аккорд.'
        }
        out = writer_request_body(body, updated_prompt=updated, prose_mode=True, story_length_mode='rich')
        sys_txt = out['messages'][0]['content']
        usr_obj = json.loads(out['messages'][1]['content'])
        self.assertEqual(usr_obj['player_input'], 'Беру первый аккорд.')
        self.assertIn('НЕЗАВЕРШЁННЫЕ ДЕЙСТВИЯ И ПЕСНИ', sys_txt)
        self.assertIn('[УКАЗАНИЕ ИГРОКА (OOC) — ВЫСШИЙ ПРИОРИТЕТ', sys_txt)
        self.assertIn('Песня будет длиться ещё несколько ходов', sys_txt)
        # Ensure rich mode discourages round-robin chorus aimed at protagonist while encouraging NPC↔NPC banter
        self.assertIn('1–3 собеседника', sys_txt)
        self.assertIn('МЕЖДУ СОБОЙ', sys_txt)
        # OOC block must be at the very end for maximum recency priority
        self.assertGreater(sys_txt.find('[УКАЗАНИЕ ИГРОКА (OOC)'), sys_txt.find('ОБЪЁМ ХОДА (развёрнутый)'))

    def test_arbiter_receives_ooc_directives(self):
        body = arbiter_request_body(
            '(ooc: не прерывай песню) Играю на гитаре',
            'Обеденный зал',
            roll_info={'seed': 50},
        )
        usr = json.loads(body['messages'][1]['content'])
        self.assertEqual(usr['player_action'], 'Играю на гитаре')
        self.assertEqual(usr['player_ooc_directives'], ['не прерывай песню'])
        self.assertIn('player_ooc_directives', body['messages'][0]['content'])

    def test_extract_writer_output_unescapes_literal_newlines(self):
        raw = 'Первый абзац.\\n\\nВторой абзац.'
        story, _ = extract_writer_output(raw)
        self.assertEqual(story, 'Первый абзац.\n\nВторой абзац.')
        self.assertNotIn('\\n', story)

    def test_quest_outsider_majority_gate_and_russian_actor_names(self):
        state = empty_memory_state()
        cards = {
            'byleth': {'name': 'Байлет'},
            'shamir': {'name': 'Шамир'},
            'edelgard': {'name': 'Эдельгард'},
            'hubert': {'name': 'Хьюберт'},
            'dimitri': {'name': 'Димитрий'},
            'felix': {'name': 'Феликс'},
            'ingrid': {'name': 'Ингрид'},
        }
        save_quest(state, {
            'id': 'q_wc',
            'title': 'Кроты в белых плащах',
            'status': 'active',
            'party_actors': ['aiden', 'byleth', 'shamir'],
            'places': ['Сухой Лог', 'Ремир'],
            'keywords': ['Сухой Лог', 'Ремир'],
        })
        save_quest(state, {
            'id': 'q_lions',
            'title': 'Задание для Синих Львов',
            'status': 'active',
            'party_actors': ['Айден', 'Димитрий', 'Ингрид', 'Феликс'],
            'places': ['Дальняя застава'],
            'keywords': ['застава'],
        })

        # Dinner with 6 NPCs where only Byleth belongs to q_wc and 3 belong to q_lions:
        # q_wc MUST be skipped (outsider majority), q_lions MUST be selected via resolved Russian names!
        sel = select_scene_quests(
            state,
            cards,
            present=['byleth', 'edelgard', 'hubert', 'dimitri', 'felix', 'ingrid'],
            place_key='Общий обеденный зал',
            player_text='Просто едим ужин и поём песню',
            protagonist_id='aiden',
        )
        sel_ids = [q['id'] for q in sel['selected']]
        self.assertEqual(sel_ids, ['q_lions'])
        self.assertIn('dimitri', sel['selected'][0]['party_actors'])
        self.assertIn('ingrid', sel['selected'][0]['party_actors'])

        # When Byleth is alone with Aiden (or with Shamir), q_wc IS selected!
        sel_alone = select_scene_quests(
            state,
            cards,
            present=['byleth'],
            place_key='Столовая',
            player_text='Тихий вечер',
            protagonist_id='aiden',
        )
        self.assertIn('q_wc', [q['id'] for q in sel_alone['selected']])


if __name__ == '__main__':
    unittest.main()
