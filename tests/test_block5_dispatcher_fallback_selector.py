"""Block 5 tests: writer fallback on failure, pre-turn memory selector, and OpenRouter USD pricing."""
import json
from pathlib import Path
import tempfile
import unittest

from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.connector.pricing import PriceCatalog
from connector_neon.store import open_store


class Block5DispatcherFallbackSelectorTest(unittest.TestCase):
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

    def test_writer_fallback_triggers_on_primary_error_and_logs_attempts(self):
        cfg = self.presets.load()
        cfg['active']['fallback'] = 'openrouter_default'
        cfg['selector_mode'] = 'shadow'
        self.presets.save(cfg)

        roles_called = []

        def fake_llm(role, route, body):
            roles_called.append(role)
            if role == 'writer':
                raise RuntimeError('primary timed out')
            if role == 'fallback':
                return {'model': 'deepseek/deepseek-v3.2', 'choices': [{'message': {'role': 'assistant', 'content': 'Ответ от запасной модели.'}}], 'usage': {'prompt_tokens': 1000, 'completion_tokens': 200}}
            if role == 'arbiter':
                return {'choices': [{'message': {'role': 'assistant', 'content': '{"needs_roll": false}'}}]}
            if role == 'selector':
                return {'choices': [{'message': {'role': 'assistant', 'content': '{"picked_ids": []}'}}]}
            return {'choices': [{'message': {'role': 'assistant', 'content': '{"resolution":{"plausibility":"trivial"},"api":{},"meta":{"time_passed":"2 minutes","mentioned_entities":[]}}'}}]}

        pipe = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)
        req = {
            'messages': [{
                'role': 'user',
                'content': json.dumps({
                    'scenario_context': '[Current location: Hall]\n[Characters in this location: Катрин; Феликс]\nCurrent datetime: 1180-06-01 09:00',
                    'conversation_history': [],
                    'player_input': 'Осматриваю зал.',
                }, ensure_ascii=False),
            }]
        }
        resp = pipe.complete(req)
        payload = json.loads(resp['choices'][0]['message']['content'])
        self.assertEqual(payload['story'], 'Ответ от запасной модели.')
        self.assertIn('writer', roles_called)
        self.assertIn('fallback', roles_called)

        attempts = self.db.execute('SELECT ordinal, status FROM call_attempts ORDER BY ordinal ASC').fetchall()
        self.assertEqual(attempts, [(1, 'writer:error'), (2, 'fallback:ok')])

    def test_price_catalog_usd_calculation(self):
        p = Path(self.tmp.name) / 'prices.json'
        p.write_text(json.dumps({'models': {'deepseek/deepseek-v3.2': {'prompt': 0.000001, 'completion': 0.000002}}}), encoding='utf-8')
        cat = PriceCatalog(p)
        usd = cat.estimate_usd('deepseek/deepseek-v3.2', {'prompt_tokens': 10000, 'completion_tokens': 2000})
        self.assertAlmostEqual(usd, 0.014, places=6)


if __name__ == '__main__':
    unittest.main()
