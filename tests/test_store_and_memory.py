"""Stage 1 tests: transaction-safe TreeStore, indexed CampaignView, belief provenance, hook lifecycle, CampaignConfig."""
from pathlib import Path
import tempfile
import unittest

from connector_neon.campaign import load_campaign
from connector_neon.memory import (
    CampaignView,
    active_commit,
    apply_belief_update,
    ensure_root_commit,
    is_hook_eligible,
    resolve_hook,
    suppress_hook,
    touch_hook,
    write_commit,
)
from connector_neon.store import TreeStore, node_text, open_store, text_node, transaction


class StoreAndMemoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / 'neon.sqlite3'
        self.db = open_store(self.db_path, create=True)
        self.tree = TreeStore(self.db, flush_every=2, known_limit=10)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_rollback_after_auto_flush_does_not_poison_known(self):
        """Regression for Evo bug: auto-flush inside rolled-back tx must NOT leave hashes in _known."""
        big_a = {'payload': 'A' * 500}
        big_b = {'payload': 'B' * 500}
        big_c = {'payload': 'C' * 500}
        with self.assertRaises(RuntimeError):
            with transaction(self.db, self.tree):
                self.tree.put(big_a)
                self.tree.put(big_b)  # triggers auto-flush into active tx
                self.tree.put(big_c)
                raise RuntimeError('simulated failure')

        # Now commit the exact same payloads in a fresh transaction: must NOT raise Missing blob!
        with transaction(self.db, self.tree):
            node_a = self.tree.put(big_a)
            node_b = self.tree.put(big_b)
            self.db.execute(
                "INSERT INTO memory_board VALUES('b1', ?, '2026-01-01T00:00:00Z')",
                (node_text(node_a),),
            )
            self.db.execute(
                "INSERT INTO memory_board VALUES('b2', ?, '2026-01-01T00:00:00Z')",
                (node_text(node_b),),
            )

        # Verify fresh TreeStore can read them back from SQLite
        fresh = TreeStore(self.db)
        row_a = self.db.execute("SELECT payload_node FROM memory_board WHERE board_id='b1'").fetchone()[0]
        row_b = self.db.execute("SELECT payload_node FROM memory_board WHERE board_id='b2'").fetchone()[0]
        self.assertEqual(fresh.get(text_node(row_a)), big_a)
        self.assertEqual(fresh.get(text_node(row_b)), big_b)

    def test_belief_provenance_preserved(self):
        """Regression for Evo review/jobs.py:739-742 silent provenance loss."""
        ensure_root_commit(self.db, self.tree, protagonist_id='hero')

        def mutate(state):
            apply_belief_update(
                state,
                'monica',
                'bel_quarrel',
                {'text': 'Герой резко осадил её за пренебрежительный тон.', 'belief_kind': 'relation'},
                provenance={
                    'available_from': '1180-06-12',
                    'origin': 'scene_review',
                    'job_id': 'job-123',
                    'evidence': 'Подумай над своим поведением.',
                    'source_calls': ['call-99'],
                    'change_reason': 'Утренняя ссора',
                },
            )

        cid = write_commit(self.db, self.tree, mutate)
        view = CampaignView(self.db, self.tree)
        saved = view.get_path(cid, 'beliefs', 'monica', 'bel_quarrel')
        self.assertEqual(saved['available_from'], '1180-06-12')
        self.assertEqual(saved['origin'], 'scene_review')
        self.assertEqual(saved['job_id'], 'job-123')
        self.assertEqual(saved['source_calls'], ['call-99'])
        self.assertEqual(saved['change_reason'], 'Утренняя ссора')

    def test_monica_tea_and_honey_hook_lifecycle(self):
        """Regression for the 'tea & honey 3 times in one day' bug."""
        hook = {
            'id': 'monica_tea',
            'actor_id': 'monica',
            'title': 'Чай и мёд',
            'text': 'Пригласить на чай с мёдом',
            'kind': 'initiative',
            'cooldown_turns': 5,
            'cooldown_days': 1,
            'max_touches': 2,
        }
        ok, _ = is_hook_eligible(hook, present_actors={'monica'}, turn_seq=10, current_day='1180-06-12')
        self.assertTrue(ok)

        # Blocked during a lecture!
        ok, reason = is_hook_eligible(
            hook, present_actors={'monica'}, turn_seq=10, current_day='1180-06-12', scene_tags={'lecture'},
        )
        self.assertFalse(ok)
        self.assertEqual(reason, 'blocked_context:lecture')

        # Touched once on turn 10 -> blocked same day & within turn cooldown
        touched = touch_hook(hook, turn_seq=10, current_day='1180-06-12')
        ok, reason = is_hook_eligible(touched, present_actors={'monica'}, turn_seq=12, current_day='1180-06-12')
        self.assertFalse(ok)
        self.assertEqual(reason, 'turn_cooldown')

        ok, reason = is_hook_eligible(touched, present_actors={'monica'}, turn_seq=20, current_day='1180-06-12')
        self.assertFalse(ok)
        self.assertEqual(reason, 'same_day_cooldown')

        # Next day, but active conflict with Monica -> blocked!
        ok, reason = is_hook_eligible(
            touched, present_actors={'monica'}, turn_seq=20, current_day='1180-06-13', conflicted_actors={'monica'},
        )
        self.assertFalse(ok)
        self.assertEqual(reason, 'actor_in_conflict')

        # Suppressed or resolved -> never offered again
        suppressed = suppress_hook(touched, reason='argument')
        ok, reason = is_hook_eligible(suppressed, present_actors={'monica'}, turn_seq=30, current_day='1180-06-15')
        self.assertFalse(ok)
        self.assertEqual(reason, 'status:suppressed')

        resolved = resolve_hook(hook, reason='tea_party_happened')
        ok, reason = is_hook_eligible(resolved, present_actors={'monica'}, turn_seq=30, current_day='1180-06-15')
        self.assertFalse(ok)
        self.assertEqual(reason, 'status:resolved')

    def test_campaign_view_indexed_lineage_and_fulfills(self):
        root = ensure_root_commit(self.db, self.tree)

        def add_event(cid):
            self.db.execute(
                'INSERT INTO memory_events(id, commit_id, payload_node) VALUES(1, ?, ?)',
                (cid, node_text(self.tree.put({'id': 1, 'kind': 'commitment', 'text': 'Принести книгу'}))),
            )

        c1 = write_commit(self.db, self.tree, lambda s: s, after=add_event)
        view = CampaignView(self.db, self.tree)
        events = view.events(c1)
        self.assertEqual(len(events), 1)
        self.assertNotEqual(events[0].get('status'), 'completed')

        def fulfill(cid):
            self.db.execute(
                'INSERT INTO memory_link_revisions(link_id, commit_id, payload_node, retired) VALUES(?, ?, ?, 0)',
                ('lnk-1', cid, node_text(self.tree.put({'kind': 'fulfills', 'target_event_id': 1}))),
            )

        c2 = write_commit(self.db, self.tree, lambda s: s, after=fulfill)
        self.assertEqual(active_commit(self.db), c2)
        events_after = view.events(c2)
        self.assertEqual(events_after[0]['status'], 'completed')

    def test_declarative_campaign_config_fodlan_and_generic(self):
        fodlan_dir = Path(__file__).resolve().parent.parent / 'campaign' / 'fodlan-oc-slice-01'
        cfg = load_campaign(fodlan_dir)
        self.assertEqual(cfg.protagonist.id, 'aiden')
        self.assertEqual(cfg.protagonist.name, 'Айден')
        self.assertEqual(cfg.calendar.month_label(1), 'Луна Хранителя')
        self.assertIn('black_eagles', cfg.factions)

        # Generic campaign with no Fodlan data
        generic_dir = Path(self.tmp.name) / 'battletech-camp'
        generic_dir.mkdir()
        (generic_dir / 'campaign.json').write_text(
            '{"id": "bt-01", "title": "Mercenary Star", "protagonist": {"id": "wolf", "name": "Волк"}}',
            encoding='utf-8',
        )
        bt = load_campaign(generic_dir)
        self.assertEqual(bt.protagonist.id, 'wolf')
        self.assertEqual(bt.protagonist.name, 'Волк')
        self.assertEqual(bt.calendar.month_label(1), 'Январь')


if __name__ == '__main__':
    unittest.main()
