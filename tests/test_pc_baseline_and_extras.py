"""Tests for flexible baseline_filter, PC status & version clash detection, World Clocks, Pacing, and Arc compression."""
import json
from pathlib import Path
import tempfile
import unittest

from connector_neon.air.baseline_filter import rewrite_native_context
from connector_neon.assemble import PromptV2
from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.director import ScenePacket
from connector_neon.memory import empty_memory_state
from connector_neon.review.maintenance import MemoryMaintenance, common_knowers
from connector_neon.store import open_store
from connector_neon.world.clocks import render_clocks_lines
from connector_neon.world.pacing import render_pacing_block


class PcBaselineAndExtrasTest(unittest.TestCase):
    def test_flexible_baseline_filter_excises_personality_and_background_without_crash(self):
        native = (
            '[Monica extra details:\n'
            'Visual: Red hair, academy uniform.\n'
            'Personality: Cheerful and overly devoted.\n'
            'Background: Rescued noble from Empire.\n'
            'Relationship to Aiden: Friendly]\n'
            'Current datetime: 1180-05-22 14:00'
        )
        baselines = {
            'monica': {
                'enabled': True,
                'character': 'Острая на язык, но честная.',
                'speech': 'Говорит быстро и прямо.',
                'background': 'Пережила плен и ценит независимость.',
                'native_personality': 'Old different native text that drifted in AIR',
            }
        }
        cards = {'monica': {'name': 'Моника', 'aliases': ['Monica']}}
        patched, report = rewrite_native_context(native, baselines=baselines, cards=cards)
        self.assertEqual(report.replaced_actors, ['monica'])
        self.assertEqual(len(report.warnings), 1)  # warns on drift instead of crashing 400!
        self.assertIn('Visual: Red hair', patched)
        self.assertIn('Relationship to Aiden: Friendly', patched)
        self.assertNotIn('Cheerful and overly devoted', patched)
        self.assertNotIn('Rescued noble from Empire', patched)

    def test_protagonist_status_and_version_clash_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            camp_dir = Path(tmp) / 'camp'
            camp_dir.mkdir()
            (camp_dir / 'campaign.json').write_text(
                '{"id": "f", "title": "F", "protagonist": {"id": "aiden", "name": "Айден"}}',
                encoding='utf-8',
            )
            camp = load_campaign(camp_dir)
            state = empty_memory_state('aiden')
            state['characters']['protagonist_sheet'] = {
                'appearance': {'text': 'Шрам на левой щеке', 'scene_visible': True},
                'outfit': {'text': 'Тёмный плащ наставника', 'scene_visible': True},
                'wounds': {'text': 'Ушиб правого плеча', 'scene_visible': False},
            }
            state['knowledge']['items']['fact:f1'] = {
                'id': 'fact:f1',
                'source_domain': 'protagonist_facts',
                'title': 'Гибель капитана',
                'truth': 'Капитан спас Айдена в бою.',
                'known_by': ['byleth'],
                'versions': [{'kind': 'half', 'text': 'Айден сам виноват в гибели отца.', 'heard_by': ['edelgard']}],
            }
            packet = ScenePacket(scene_id='s1', place_key='Hall', present_actors=['byleth', 'edelgard'], scene_tags=[], brief='')
            out = PromptV2(camp).build(
                state=state,
                cards={},
                events=[],
                packet=packet,
                player_action='Стою у окна.',
                history=[],
                current_day='1180-05-22',
            )
            self.assertIn('Шрам на левой щеке', out.stable_block)
            self.assertIn('[скрыто под одеждой]', out.stable_block)
            self.assertIn('[КОНФЛИКТ ВЕРСИЙ В СЦЕНЕ!]', out.turn_block)

    def test_arc_compression_strict_known_by_intersection(self):
        from connector_neon.review.maintenance import cluster_episodes_by_scene, safe_arc_visibility
        from connector_neon.memory import CampaignView, active_commit, write_commit
        from connector_neon.store import node_text

        evs = [
            {'id': 1, 'known_by': ['aiden', 'monica', 'hubert'], 'visibility': 'restricted'},
            {'id': 2, 'known_by': ['aiden', 'monica', 'edelgard'], 'visibility': 'restricted'},
        ]
        # Only actors who know EVERY episode stay in the arc!
        self.assertEqual(common_knowers(evs), ['aiden', 'monica'])

        # Restricted episodes with disjoint knowers MUST NEVER degrade to 'public'!
        disjoint = [
            {'id': 10, 'known_by': ['felix'], 'visibility': 'restricted'},
            {'id': 11, 'known_by': ['edelgard'], 'visibility': 'restricted'},
        ]
        self.assertEqual(common_knowers(disjoint), [])
        self.assertEqual(safe_arc_visibility(disjoint, []), 'restricted')

        # Scene clustering separates solo (1 NPC) from group (3+ NPCs) — solo can NEVER swallow a group lecture!
        day_eps = [
            {'id': 1, 'date': '1180-06-01', 'known_by': ['aiden', 'bernadetta'], 'important': False},
            {'id': 2, 'date': '1180-06-01', 'known_by': ['aiden', 'bernadetta'], 'important': False},
            {'id': 3, 'date': '1180-06-01', 'known_by': ['aiden', 'edelgard', 'hubert', 'petra', 'bernadetta'], 'important': True},
            {'id': 4, 'date': '1180-06-01', 'known_by': ['aiden', 'edelgard', 'hubert', 'petra', 'bernadetta'], 'important': False},
            {'id': 5, 'date': '1180-06-01', 'known_by': ['aiden', 'edelgard', 'hubert', 'petra'], 'important': False},
        ]
        clusters = cluster_episodes_by_scene(day_eps, protagonist_id='aiden')
        self.assertEqual(len(clusters), 2)
        by_scope = {c['scope']: set(c['event_ids']) for c in clusters}
        self.assertEqual(by_scope['solo'], {1, 2})
        self.assertEqual(by_scope['group'], {4, 5})
        # Important episode #3 was NOT pulled into any cluster!
        self.assertTrue(all(3 not in s for s in by_scope.values()))

        # Full draft -> protect important -> edit -> accept flow
        with tempfile.TemporaryDirectory() as tmp:
            db = open_store(Path(tmp) / 'neon.sqlite3', create=True, shared=True)
            camp_dir = Path(tmp) / 'camp'
            camp_dir.mkdir()
            (camp_dir / 'campaign.json').write_text(
                '{"id": "f", "title": "F", "protagonist": {"id": "aiden", "name": "Айден"}}',
                encoding='utf-8',
            )
            camp = load_campaign(camp_dir)
            presets = PresetStore(Path(tmp) / 'presets.json')

            def fake_llm(role, route, body):
                return {'choices': [{'message': {'role': 'assistant', 'content': json.dumps({'title': 'Урок', 'summary': 'Сводка урока.'}, ensure_ascii=False)}}]}

            pipeline = TurnPipeline(db, camp, presets, llm_caller=fake_llm)
            def after_seed(cid):
                for ev in (
                    {'date': '1180-06-01', 'text': 'Обычный 1', 'known_by': ['aiden', 'hubert'], 'visibility': 'restricted', 'important': False},
                    {'date': '1180-06-01', 'text': 'Обычный 2', 'known_by': ['aiden', 'hubert', 'edelgard'], 'visibility': 'restricted', 'important': False},
                    {'date': '1180-06-01', 'text': 'Веха!', 'known_by': ['aiden', 'hubert'], 'visibility': 'restricted', 'important': True},
                ):
                    db.execute('INSERT INTO memory_events(commit_id, payload_node) VALUES(?, ?)', (cid, node_text(pipeline.tree.put(ev))))
            write_commit(db, pipeline.tree, lambda s: None, origin='test:seed', after=after_seed, lock=pipeline.db_lock)

            maint = MemoryMaintenance(pipeline)
            evs_all = CampaignView(db, pipeline.tree).events(active_commit(db))
            all_ids = [int(e['id']) for e in evs_all]
            draft = maint.create_arc_draft(event_ids=all_ids, include_important=False)
            # Important episode skipped; arc defaults to important=False and visibility='restricted'
            self.assertEqual(len(draft['folded_event_ids']), 2)
            self.assertEqual(len(draft['skipped_important_ids']), 1)
            self.assertEqual(draft['visibility'], 'restricted')
            self.assertFalse(draft['important'])
            self.assertEqual(draft['known_by'], ['aiden', 'hubert'])

            edited = maint.update_arc_draft(
                draft['job_id'],
                title='Правленая арка',
                known_by=['aiden', 'hubert', 'edelgard'],
                important=True,
            )
            self.assertEqual(edited['title'], 'Правленая арка')
            self.assertTrue(edited['important'])

            cid2 = maint.accept_arc_draft(draft['job_id'])
            evs_after = CampaignView(db, pipeline.tree).events(cid2)
            # 1 preserved important event + 1 new arc event
            self.assertEqual(len(evs_after), 2)
            arc_ev = next(e for e in evs_after if e.get('kind') == 'arc')
            self.assertIn('Правленая арка', arc_ev['text'])
            self.assertEqual(arc_ev['known_by'], ['aiden', 'hubert', 'edelgard'])
            self.assertEqual(arc_ev['visibility'], 'restricted')
            self.assertTrue(arc_ev['important'])

            # Unfold restores all 3 original episodes and removes the arc event!
            cid3, restored = maint.unfold_arc(draft['job_id'])
            self.assertEqual(restored, 2)
            evs_unfolded = CampaignView(db, pipeline.tree).events(cid3)
            self.assertEqual(len(evs_unfolded), 3)
            self.assertFalse(any(e.get('kind') == 'arc' for e in evs_unfolded))
            db.close()

    def test_world_clocks_and_pacing_rendering(self):
        state = empty_memory_state('aiden')
        state['rumors']['world_clocks'] = {'c1': {'title': 'Заговор на юге', 'segments': 4, 'filled': 2, 'status': 'active'}}
        lines = render_clocks_lines(state)
        self.assertEqual(len(lines), 1)
        self.assertIn('●●○○ 2/4', lines[0])
        block = render_pacing_block({'lethality': 'harsh'}, {'downtime': 8})
        self.assertIn('летальность=harsh', block)
        self.assertIn('быт/паузы=8', block)


if __name__ == '__main__':
    unittest.main()
