"""Regression tests for stripping trailing JSON meta blocks and prose_mode rule hygiene."""
import json
from pathlib import Path
import tempfile
import unittest

from connector_neon.air.adjudication import FrozenAdjudication
from connector_neon.air.prose import extract_writer_output, writer_request_body
from connector_neon.assemble import PromptV2
from connector_neon.campaign import load_campaign
from connector_neon.director.ensemble import ScenePacket
from connector_neon.memory import empty_memory_state


class ProseCleanupTest(unittest.TestCase):
    def test_strips_labeled_fenced_resolution_block(self):
        raw = (
            '— Зато ты выглядишь довольным. Удалось убедить старого ворчуна?\n\n'
            '**resolution**:\n'
            '```json\n'
            '{\n'
            '  "resolution": {\n'
            '    "summary": "Айден передал Каспару разрешение от Мануэлы."\n'
            '  }\n'
            '}\n'
            '```'
        )
        story, env = extract_writer_output(raw)
        self.assertIsNone(env)
        self.assertEqual(story, '— Зато ты выглядишь довольным. Удалось убедить старого ворчуна?')

    def test_strips_bare_fenced_and_inline_labeled_meta_json(self):
        raw_fence = 'Шез кивнула и отошла к стойке.\n\n```json\n{"meta": {"time_passed": "2 minutes"}}\n```'
        self.assertEqual(extract_writer_output(raw_fence)[0], 'Шез кивнула и отошла к стойке.')

        raw_inline = 'Байлет молча проверила стойку.\n\n**resolution**: {"summary": "Проверка стойки."}'
        self.assertEqual(extract_writer_output(raw_inline)[0], 'Байлет молча проверила стойку.')

    def test_keeps_plain_prose_untouched(self):
        prose = '— Никакого "секрета" тут нет, — фыркнула Шез и прищурилась.'
        self.assertEqual(extract_writer_output(prose)[0], prose)

    def test_prose_mode_omits_air_json_rules_and_air_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'campaign.json').write_text(json.dumps({
                'id': 't',
                'protagonist': {'id': 'aiden', 'name': 'Айден'},
                'rules': [
                    'Сохраняй действующий формат ответа AI Roguelite, resolution, api, meta и все требования.',
                    'Береги голос каждого персонажа.',
                ],
            }), encoding='utf-8')
            camp = load_campaign(root)
            st = empty_memory_state('aiden')
            pkt = ScenePacket('s', 'Зал', [], [], '')

            out_prose = PromptV2(camp, prose_mode=True).build(
                state=st, cards={}, events=[], packet=pkt, player_action='Привет', history=[],
            )
            self.assertNotIn('Сохраняй точную схему ответа AI Roguelite', out_prose.stable_block)
            self.assertNotIn('формат ответа AI Roguelite', out_prose.stable_block)
            self.assertIn('Береги голос каждого персонажа.', out_prose.stable_block)

            out_json = PromptV2(camp, prose_mode=False).build(
                state=st, cards={}, events=[], packet=pkt, player_action='Привет', history=[],
            )
            self.assertIn('Сохраняй точную схему ответа AI Roguelite', out_json.stable_block)
            self.assertIn('формат ответа AI Roguelite', out_json.stable_block)

        adj = FrozenAdjudication(
            needs_roll=False, difficulty=0, roll_value=0, outcome='narrative',
            plausibility='trivial', summary='Обычный разговор.',
            resolution_fields={'plausibility': 'trivial', 'reason': 'Обычный разговор.'},
        )
        req_prose = writer_request_body(
            {'messages': [{'role': 'system', 'content': 'Sys'}, {'role': 'user', 'content': '{}'}]},
            updated_prompt={'player_input': 'Привет'},
            adjudication=adj,
            prose_mode=True,
        )
        payload = json.loads(req_prose['messages'][-1]['content'])
        self.assertNotIn('air_resolution', payload['mechanical_resolution'])
        self.assertEqual(payload['mechanical_resolution']['summary'], 'Обычный разговор.')


if __name__ == '__main__':
    unittest.main()
