"""Tests for TwoStepReview.regenerate_job (with operator_hint) and revert_accepted_job."""
from __future__ import annotations

import json
from pathlib import Path
import re
import tempfile
import threading
import unittest

from connector_neon.connector import TurnPipeline  # noqa: F401
from connector_neon.campaign.schema import CalendarConfig, CampaignConfig, ProtagonistConfig
from connector_neon.memory import CampaignView, active_commit, empty_memory_state, ensure_root_commit, write_commit
from connector_neon.observe.ledger import TurnLedger
from connector_neon.review.two_step import TwoStepReview
from connector_neon.store import TreeStore, node_text, open_store


def _make_campaign() -> CampaignConfig:
    return CampaignConfig(
        id='test-review-regen',
        title='Test Review Regen',
        root=Path('.'),
        raw={},
        protagonist=ProtagonistConfig(id='aiden', name='Айден', aliases=('Айдена',)),
        calendar=CalendarConfig(leap_years=False, default_date='1180-06-02'),
        factions={'blue_lions': 'Синие Львы'},
    )


class _FakePipeline:
    def __init__(self, db_path: Path):
        self.db = open_store(db_path, create=True)
        self.tree = TreeStore(self.db)
        self.view = CampaignView(self.db, self.tree)
        self.ledger = TurnLedger(self.db)
        self.db_lock = threading.RLock()
        self.review_lock = threading.RLock()
        self.campaign = _make_campaign()
        self.calls: list[dict] = []
        ensure_root_commit(self.db, self.tree)

    def dispatch_llm(self, role, body, *, purpose=''):
        self.calls.append({'role': role, 'purpose': purpose, 'body': body})
        if 'Шаг 1' in purpose:
            content = json.dumps({
                'episodes': [{
                    'text': 'Айден рассказал Димитрию о задании на 3-й день Луны Гирлянд.',
                    'known_by': ['aiden', 'dimitri'],
                    'visibility': 'restricted',
                    'important': False,
                    'date': '1180-06-02',
                }],
                'participant_notes': [{'actor_id': 'dimitri', 'highlights': 'Принял приказ'}],
                'conflicts': [],
                'hook_updates': [],
                'recap': 'Разговор со Львами.',
            }, ensure_ascii=False)
        else:
            content = json.dumps({
                'belief_updates': [],
                'relationship_updates': [],
                'life_updates': [],
                'goal_updates': [],
                'bond_updates': [],
                'protagonist_facts': [],
                'commitments': [],
                'rumors': [],
                'rumor_updates': [],
                'lore_candidates': [],
                'keepsake_updates': [],
                'story_node_updates': [],
                'quest_updates': [],
                'new_quests': [],
                'new_hooks': [],
            }, ensure_ascii=False)
        return {'choices': [{'finish_reason': 'stop', 'message': {'content': content}}]}

    def seed_turn(self, call_id: str, seq: int):
        cid = active_commit(self.db)
        req = {
            'messages': [{'role': 'user', 'content': 'Я рассказываю Львам про задание на завтра.'}],
            'metadata': {'clock': '1180-06-02 20:00'},
        }
        resp = {'choices': [{'message': {'content': 'Димитрий внимательно выслушал план.'}}]}
        self.db.execute(
            "INSERT INTO calls(id, commit_id, seq, status, adapted, request_node, response_node, created_at) "
            "VALUES(?, ?, ?, 'ok', 1, ?, ?, '2026-12-24T00:00:00Z')",
            (call_id, cid, seq, node_text(self.tree.put(req)), node_text(self.tree.put(resp))),
        )
        self.db.execute(
            "INSERT INTO turn_log(call_id, seq, input_key, parent_state, story_hash, place_key) "
            "VALUES(?, ?, ?, 'root', ?, 'Плац')",
            (call_id, seq, f'in_{call_id}', f'hash_{call_id}'),
        )
        self.ledger.manual_confirm(call_id, 'Димитрий внимательно выслушал план.')


class ReviewRegenerateAndRevertTests(unittest.TestCase):
    def test_regenerate_discards_old_draft_and_passes_operator_hint(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _FakePipeline(Path(tmp) / 'db.sqlite3')
            try:
                p.seed_turn('call_t1', 1)
                rev = TwoStepReview(p)
                first = rev.run_review(call_ids=['call_t1'])
                first_id = first['job_id']
                p.calls.clear()

                hint = 'Не упусти разговор со Львами про задание на завтра!'
                second = rev.regenerate_job(first_id, operator_hint=hint)
                self.assertNotEqual(second['job_id'], first_id)
                self.assertEqual(second['source_calls'], ['call_t1'])
                self.assertEqual(second['operator_hint'], hint)

                old_status = p.db.execute('SELECT status FROM assistant_jobs WHERE id=?', (first_id,)).fetchone()[0]
                self.assertEqual(old_status, 'discarded')

                # Verify operator_hint reached BOTH Step 1 and Step 2 LLM payloads
                self.assertGreaterEqual(len(p.calls), 2)
                for call in p.calls:
                    user_msg = call['body']['messages'][1]['content']
                    self.assertIn(hint, user_msg)
            finally:
                p.db.close()

    def test_revert_latest_accepted_review_restores_commit_and_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _FakePipeline(Path(tmp) / 'db.sqlite3')
            try:
                p.seed_turn('call_t1', 1)
                base_cid = active_commit(p.db)
                rev = TwoStepReview(p)
                draft = rev.run_review(call_ids=['call_t1'])
                new_cid = rev.accept_job(draft['job_id'], expected_commit=base_cid)
                self.assertGreater(new_cid, base_cid)
                self.assertEqual(active_commit(p.db), new_cid)
                self.assertEqual(len(p.view.events(new_cid)), 1)
                self.assertIn('call_t1', (p.view.state(new_cid).get('review_meta') or {}).get('accepted_calls') or [])

                res = rev.revert_accepted_job(draft['job_id'], expected_commit=new_cid)
                self.assertEqual(res['commit_id'], base_cid)
                self.assertEqual(res['reverted_commit_id'], new_cid)
                self.assertEqual(res['source_calls'], ['call_t1'])
                self.assertEqual(active_commit(p.db), base_cid)
                self.assertEqual(len(p.view.events(base_cid)), 0)
                self.assertNotIn('call_t1', (p.view.state(base_cid).get('review_meta') or {}).get('accepted_calls') or [])
                st = p.db.execute('SELECT status FROM assistant_jobs WHERE id=?', (draft['job_id'],)).fetchone()[0]
                self.assertEqual(st, 'reverted')
            finally:
                p.db.close()

    def test_revert_blocked_if_newer_commit_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _FakePipeline(Path(tmp) / 'db.sqlite3')
            try:
                p.seed_turn('call_t1', 1)
                base_cid = active_commit(p.db)
                rev = TwoStepReview(p)
                draft = rev.run_review(call_ids=['call_t1'])
                acc_cid = rev.accept_job(draft['job_id'], expected_commit=base_cid)
                later_cid = write_commit(p.db, p.tree, lambda st: st.setdefault('notes', []).append('later'), origin='panel:edit')
                self.assertNotEqual(later_cid, acc_cid)

                with self.assertRaises(ValueError):
                    rev.revert_accepted_job(draft['job_id'])
                self.assertEqual(active_commit(p.db), later_cid)
            finally:
                p.db.close()

    def test_review_js_has_no_double_quoted_onclick_with_jsattr(self):
        panel_js = Path(__file__).resolve().parent.parent / 'connector_neon' / 'panel' / 'review.js'
        text = panel_js.read_text(encoding='utf-8')
        self.assertEqual(re.findall(r'onclick="[^"]*jsAttr', text), [])


if __name__ == '__main__':
    unittest.main()
