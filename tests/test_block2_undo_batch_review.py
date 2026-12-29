"""Block 2 tests: TurnLedger Undo & regeneration tracking, batch review by call_ids, draft edit, and memory audit."""
import json
from pathlib import Path
import tempfile
import unittest

from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.memory import CampaignView, active_commit
from connector_neon.review import TwoStepReview
from connector_neon.review.memory_audit import audit_tainted_memory
from connector_neon.store import open_store


class Block2UndoBatchReviewTest(unittest.TestCase):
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

    def test_regeneration_and_undo_excluded_from_review(self):
        turn_num = {'n': 0}

        def fake_llm(role, route, body):
            if role == 'arbiter':
                return {'choices': [{'message': {'role': 'assistant', 'content': '{"needs_roll": false}'}}]}
            if role == 'writer':
                turn_num['n'] += 1
                return {'choices': [{'message': {'role': 'assistant', 'content': f'Сцена вариант номер {turn_num["n"]}.'}}]}
            return {'choices': [{'message': {'role': 'assistant', 'content': '{"resolution":{"plausibility":"trivial"},"api":{},"meta":{"time_passed":"2 minutes","mentioned_entities":[]}}'}}]}

        pipe = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)

        def make_req(action, history):
            return {
                'messages': [{
                    'role': 'user',
                    'content': json.dumps({
                        'scenario_context': '[Current location: Plats]\n[Characters in this location: Катрин; Феликс]\nCurrent datetime: 1180-06-01 08:00',
                        'conversation_history': history,
                        'player_input': action,
                    }, ensure_ascii=False),
                }]
            }

        # Turn 1 (applied)
        r1 = pipe.complete(make_req('Приветствую.', []))
        s1 = json.loads(r1['choices'][0]['message']['content'])['story']

        # Turn 2A (will be regenerated!)
        pipe.complete(make_req('Нападаю слева.', [{'player': 'Приветствую.', 'story': s1}]))

        # Turn 2B (regeneration of Turn 2 with slightly different action -> same parent s1!)
        r2b = pipe.complete(make_req('Нападаю справа.', [{'player': 'Приветствую.', 'story': s1}]))
        s2b = json.loads(r2b['choices'][0]['message']['content'])['story']

        # Turn 3 confirms 2B in history!
        pipe.complete(make_req('Отступаю.', [
            {'player': 'Приветствую.', 'story': s1},
            {'player': 'Нападаю справа.', 'story': s2b},
        ]))

        statuses = pipe.ledger.statuses()
        rows = self.db.execute('SELECT call_id, seq FROM turn_log ORDER BY seq ASC').fetchall()
        c1, c2a, c2b, c3 = [r[0] for r in rows]
        self.assertEqual(statuses[c1], 'applied')
        self.assertEqual(statuses[c2a], 'regenerated')
        self.assertEqual(statuses[c2b], 'applied')
        self.assertEqual(statuses[c3], 'pending')

        # Build snapshot for review: MUST include c1 and c2b, NEVER c2a (regenerated)!
        rev = TwoStepReview(pipe)
        snap = rev.build_source_snapshot()
        snap_ids = [t['call_id'] for t in snap['turns']]
        self.assertEqual(snap_ids, [c1, c2b])

        # Batch selection of ONLY c2b
        snap_one = rev.build_source_snapshot(call_ids=[c2b])
        self.assertEqual([t['call_id'] for t in snap_one['turns']], [c2b])

    def test_memory_audit_flags_tainted_episode_after_undo(self):
        pipe = TurnPipeline(self.db, self.campaign, self.presets)
        # Seed calls + turn_log + review commit referencing it, then mark it undone in review_meta
        for cid, seq in (('c_bad', 1), ('c_good', 2)):
            self.db.execute(
                "INSERT INTO calls(id, seq, commit_id, adapted, status, request_node, created_at) VALUES(?, ?, 1, 1, 'ok', '{}', '2026-01-01T00:00:00Z')",
                (cid, seq),
            )
        pipe.ledger.record_request(call_id='c_bad', seq=1, player_action='A', history=[], place_key='Hall')
        pipe.ledger.record_reply(call_id='c_bad', story='Старый отброшенный вариант.')
        pipe.ledger.record_request(call_id='c_good', seq=2, player_action='B', history=[], place_key='Hall')
        pipe.ledger.record_reply(call_id='c_good', story='Новый вариант.')

        from connector_neon.memory import write_commit
        from connector_neon.store import node_text

        def add_ep(cid):
            self.db.execute(
                'INSERT INTO memory_events(commit_id, payload_node) VALUES(?, ?)',
                (cid, node_text(pipe.tree.put({'text': 'Эпизод из отброшенного хода', 'source_calls': ['c_bad']}))),
            )

        write_commit(self.db, pipe.tree, lambda s: s['review_meta']['undo_calls'].append('c_bad'), after=add_ep, lock=pipe.db_lock)
        report = audit_tainted_memory(pipe)
        self.assertEqual(report['total_issues'], 1)
        self.assertEqual(report['tainted_events'][0]['tainted_calls'], ['c_bad'])


if __name__ == '__main__':
    unittest.main()
