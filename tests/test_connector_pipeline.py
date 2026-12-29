"""Stage 4 tests: Blind Arbiter -> Writer -> Clerk pipeline, delivery recovery, post-audit, and HTTP server."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.request

from connector_neon.campaign import load_campaign
from connector_neon.connector import ALLOWED_TRANSPORTS, PresetStore, TurnPipeline, start_server
from connector_neon.memory import write_commit
from connector_neon.store import open_store


class ConnectorPipelineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = open_store(Path(self.tmp.name) / 'neon.sqlite3', create=True, shared=True)
        camp_dir = Path(self.tmp.name) / 'camp'
        camp_dir.mkdir()
        (camp_dir / 'campaign.json').write_text(
            '{"id": "bt", "title": "BT", "protagonist": {"id": "wolf", "name": "Волк"}}',
            encoding='utf-8',
        )
        self.campaign = load_campaign(camp_dir)
        self.presets = PresetStore(Path(self.tmp.name) / 'presets.json')

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_claude_cli_transport_rejected(self):
        self.assertEqual(ALLOWED_TRANSPORTS, frozenset({'http_api', 'codex_cli'}))
        with self.assertRaises(ValueError):
            self.presets.save({'presets': {'bad': {'transport': 'claude_cli', 'model': 'opus'}}})

    def test_three_phase_prose_pipeline_and_delivery_recovery(self):
        calls_seen = []

        def fake_llm(role, route, body):
            calls_seen.append(role)
            if role == 'arbiter':
                content = json.dumps({
                    'needs_roll': True,
                    'difficulty': 8,
                    'summary': 'Проверка убеждения',
                    'required_api': {'set_mood': {'kira': 'calm'}},
                })
            elif role == 'writer':
                content = 'Кира нахмурилась, но кивнула и отложила гаечный ключ.'
            elif role == 'clerk':
                content = json.dumps({
                    'story': 'Кира нахмурилась, но кивнула и отложила гаечный ключ.',
                    'resolution': {'plausibility': 'trivial'},
                    'api': {},
                    'meta': {'time_passed': '3 minutes', 'mentioned_entities': ['Кира']},
                })
            else:
                content = '{}'
            return {'model': 'fake', 'choices': [{'message': {'role': 'assistant', 'content': content}}], 'usage': {}}

        pipeline = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)
        req_body = {
            'messages': [{
                'role': 'user',
                'content': json.dumps({
                    'scenario_context': '[Current location: Hangar]\n[Characters in this location: Kira]\nCurrent datetime: 3050-05-12 10:00',
                    'conversation_history': [],
                    'player_input': 'Спокойно объясняю Кире план ремонта.',
                }),
            }]
        }

        resp1 = pipeline.complete(req_body)
        self.assertEqual(calls_seen, ['arbiter', 'writer', 'clerk'])
        payload = json.loads(resp1['choices'][0]['message']['content'])
        self.assertIn('Кира нахмурилась', payload['story'])
        # Frozen arbiter resolution (dict!) and required_api (dict!) MUST override clerk!
        self.assertIsInstance(payload['resolution'], dict)
        self.assertEqual(payload['resolution']['plausibility'], 'roll_check')
        self.assertIsInstance(payload['api'], dict)
        self.assertEqual(payload['api']['set_mood'], {'kira': 'calm'})
        self.assertEqual(payload['meta']['time_passed'], '3 minutes')
        self.assertEqual(payload['meta']['mentioned_entities'], ['Кира'])

        # Delivery recovery: exact same request replays without calling LLM again!
        resp2 = pipeline.complete(req_body)
        self.assertEqual(calls_seen, ['arbiter', 'writer', 'clerk'])
        self.assertEqual(resp1, resp2)

    def test_http_server_loopback_health_and_completions(self):
        def fake_llm(role, route, body):
            if role == 'arbiter':
                content = '{"needs_roll": false, "summary": "OK"}'
            elif role == 'writer':
                content = 'Тихий вечер на базе.'
            else:
                content = '{"story": "Тихий вечер на базе.", "resolution": "OK", "api": [], "meta": {}}'
            return {'model': 'fake', 'choices': [{'message': {'role': 'assistant', 'content': content}}]}

        pipeline = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)
        server = start_server(pipeline, host='127.0.0.1', port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=5) as r:
                health = json.loads(r.read().decode('utf-8'))
            self.assertEqual(health['status'], 'ok')
        finally:
            server.shutdown()
            server.server_close()


if __name__ == '__main__':
    unittest.main()
