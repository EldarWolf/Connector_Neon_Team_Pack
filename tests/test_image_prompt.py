"""Tests for AIR illustration image-prompt interception and live outfit/chain overrides."""
import json
from pathlib import Path
import tempfile
import unittest

from connector_neon.air.image_prompt import is_image_prompt_request, prepare_image_prompt_request
from connector_neon.assemble.prompt_v2 import PromptV2
from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.director.ensemble import ScenePacket
from connector_neon.memory import CampaignView, active_commit, write_commit
from connector_neon.store import open_store


SAMPLE_AIR_IMG_REQ = {
    'messages': [
        {'role': 'system', 'content': 'You answer questions or complete text succinctly and without preamble.'},
        {
            'role': 'user',
            'content': (
                'Possibly relevant supplemental info:\n\n'
                'Жилые покои наставника Айдена (Current location) - Послеполуденный свет льётся сквозь окна.\n'
                'Айден (You) - Сейчас ты одет в мундир, а на запястье видна цепь.\n'
                'Байлет - Носит тёмный плащ и сапоги.\n\n'
                'Passage: Байлет читает у камина. Айден в пижаме ставит чайник на очаг.\n\n'
                'Write an English image prompt for an anime illustration of the visible scene in the passage. '
                'Output only the prompt, as one line of 45-90 words.'
            ),
        },
    ],
    'temperature': 0.01,
    'model': 'connector',
}


class ImagePromptTest(unittest.TestCase):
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

    def test_detects_air_image_prompt_and_ignores_other_utility_calls(self):
        self.assertTrue(is_image_prompt_request(SAMPLE_AIR_IMG_REQ))
        other_util = {
            'messages': [
                {'role': 'system', 'content': 'You answer questions succinctly.'},
                {'role': 'user', 'content': 'Eligible attributes: Strength, Dexterity. Pick the most appropriate attribute.'},
            ],
        }
        self.assertFalse(is_image_prompt_request(other_util))

    def test_pipeline_injects_live_outfit_npc_clothing_and_night_lighting(self):
        captured: list[dict] = []

        def fake_llm(role, route, body):
            captured.append({'role': role, 'body': body})
            return {'choices': [{'message': {'content': 'anime illustration, dim lamplight, two friends drinking tea by a stone hearth.'}}]}

        pipeline = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)

        def seed(state: dict):
            state.setdefault('scene', {})['clock'] = '1180-06-01 23:40'
            state.setdefault('characters', {})['protagonist_sheet'] = {
                'appearance': {'text': 'Длинные чёрные волосы в низком хвосте.', 'scene_visible': True},
                'outfit': {'text': 'В синей пижаме', 'scene_visible': True},
                'wounds': {'text': 'Старый рубец (скрыто).', 'scene_visible': False},
            }

        write_commit(self.db, pipeline.tree, seed, origin='test:seed_pc', lock=pipeline.db_lock)
        self.db.execute(
            "INSERT INTO scene_sessions(id, place_key, status, roster_json, brief_json, opened_at, updated_at, revision) "
            "VALUES('sc_img', 'Гаррег Мах -> Жилые покои наставника Айдена', 'open', ?, ?, '2026-12-18T00:00:00Z', '2026-12-18T00:00:00Z', 1)",
            (
                json.dumps(['byleth']),
                json.dumps({'manual_npc_state': {'byleth': {'clothing': 'В зелёной пижаме', 'condition': 'Спокойный взгляд'}}}, ensure_ascii=False),
            ),
        )

        resp = pipeline.complete(SAMPLE_AIR_IMG_REQ)
        self.assertIn('anime illustration', resp['choices'][0]['message']['content'])
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]['role'], 'utility')
        sent_user = captured[0]['body']['messages'][-1]['content']
        self.assertIn('LIVE SCENE STATE OVERRIDES', sent_user)
        self.assertIn('В синей пижаме', sent_user)
        self.assertIn('В зелёной пижаме', sent_user)
        self.assertIn('wrist chain', sent_user)
        self.assertIn('nighttime', sent_user)
        self.assertNotIn('Старый рубец (скрыто)', sent_user)
        # Overrides must appear BEFORE the final Write an English image prompt instruction
        self.assertLess(sent_user.index('LIVE SCENE STATE OVERRIDES'), sent_user.index('Write an English image prompt'))

    def test_prompt_v2_adds_outfit_and_chain_priority_rule(self):
        pipeline = TurnPipeline(self.db, self.campaign, self.presets)
        cid = write_commit(
            self.db,
            pipeline.tree,
            lambda s: s.setdefault('characters', {}).__setitem__(
                'protagonist_sheet',
                {'outfit': {'text': 'В синей пижаме', 'scene_visible': True}},
            ),
            origin='test:pc_outfit',
            lock=pipeline.db_lock,
        )
        state = CampaignView(self.db, pipeline.tree).state(cid)
        pv2 = PromptV2(self.campaign)
        pkt = ScenePacket(scene_id='s1', place_key='Жилые покои', present_actors=['byleth'], scene_tags=[], brief='')
        bundle = pv2.build(state=state, cards={}, events=[], packet=pkt, player_action='Наливаю чай.', history=[])
        self.assertIn('В синей пижаме', bundle.stable_block)
        self.assertIn('цепь на запястье', bundle.stable_block)


if __name__ == '__main__':
    unittest.main()
