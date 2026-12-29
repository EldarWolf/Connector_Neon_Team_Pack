"""Stage 2 tests: Evo state conversion & synthetic Evo->Neon migration verification."""
from pathlib import Path
import sqlite3
import tempfile
import unittest

from connector_neon.jsonfmt import compact
from connector_neon.migrate import convert_evo_state, migrate_from_evo
from connector_neon.store.db import SCHEMA
from connector_neon.store.tree import TreeStore, node_text


class MigrateEvoTest(unittest.TestCase):
    def test_convert_evo_state_consolidates_all_domains(self):
        evo = {
            'scene': {'location': 'Library', 'clock': '1180-06-12 14:00', 'present': ['monica']},
            'character_sheets': {
                'aiden': {'summary': 'Mentor'},
                'monica': {
                    'summary': 'Black Eagles student',
                    'beliefs': {'b1': {'text': 'Trusts Aiden', 'available_from': '1180-05-01'}},
                },
            },
            'aiden_facts': {'f1': {'text': 'Knows fencing'}},
            'secrets': {'s1': {'text': 'Hidden crest', 'known_by': ['edelgard']}},
            'promises': {'p1': {'text': 'Train tomorrow'}},
            'boomerangs': {'bm1': {'text': 'Missed appointment'}},
            'npc_initiatives': {'i1': {'actor_id': 'monica', 'title': 'Tea', 'text': 'Tea with honey'}},
            'rumors': {'r1': {'text': 'Bandits near road', 'carrier': 'dorothea'}},
            'letters': {'l1': {'from': 'jeralt', 'text': 'Be careful'}},
            'scenarios': {'sc1': {'title': 'Arc 1'}},
            'assistant_accepted_calls': ['c1', 'c2'],
        }
        neon = convert_evo_state(evo, protagonist_id='aiden')
        self.assertEqual(neon['characters']['protagonist_sheet']['summary'], 'Mentor')
        self.assertIn('monica', neon['characters']['sheets'])
        self.assertNotIn('beliefs', neon['characters']['sheets']['monica'])
        self.assertEqual(neon['beliefs']['monica']['b1']['available_from'], '1180-05-01')
        self.assertIn('fact:f1', neon['knowledge']['items'])
        self.assertIn('secret:s1', neon['knowledge']['items'])
        self.assertIn('promise:p1', neon['commitments']['items'])
        self.assertIn('boomerang:bm1', neon['commitments']['items'])
        self.assertIn('init:i1', neon['hooks'])
        self.assertEqual(neon['hooks']['init:i1']['status'], 'active')
        self.assertEqual(neon['rumors']['items']['r1']['suggested_carriers'], ['dorothea'])
        self.assertIn('l1', neon['letters'])
        self.assertIn('sc1', neon['world_state']['scenarios'])

    def test_migrate_from_synthetic_evo_db(self):
        with tempfile.TemporaryDirectory() as tmp:
            src_path = Path(tmp) / 'evo.sqlite3'
            dst_path = Path(tmp) / 'neon.sqlite3'
            src = sqlite3.connect(src_path)
            for stmt in [s.strip() for s in SCHEMA.split(';') if s.strip()]:
                src.execute(stmt)
            src.execute("INSERT INTO meta VALUES('schema_version', '1')")
            tree = TreeStore(src)
            evo_state = {
                'scene': {'location': 'Courtyard', 'present': ['monica']},
                'character_sheets': {'aiden': {'name': 'Aiden'}, 'monica': {'name': 'Monica', 'beliefs': {'b1': {'text': 'Hi'}}}},
                'npc_initiatives': {'tea': {'actor_id': 'monica', 'text': 'Tea'}},
                'rumors': {'r1': {'text': 'News'}},
            }
            src.execute(
                'INSERT INTO commits(id, parent_id, branch, created_at, origin, stage, '
                'flags_node, facts_node, notes_node, evidence_node, state_node) '
                'VALUES(1, NULL, "main", "2026-01-01T00:00:00Z", "legacy", "slice_end", ?, ?, ?, ?, ?)',
                (
                    node_text(tree.put_text(compact({}))),
                    node_text(tree.put_text(compact([]))),
                    node_text(tree.put_text(compact([]))),
                    node_text(tree.put_text(compact([]))),
                    node_text(tree.put_text(compact(evo_state))),
                ),
            )
            src.execute("INSERT INTO meta VALUES('active_commit', '1')")
            src.execute(
                'INSERT INTO memory_events(id, commit_id, payload_node) VALUES(10, 1, ?)',
                (node_text(tree.put_text(compact({'id': 10, 'text': 'First lesson'}))),),
            )
            src.execute(
                'INSERT INTO character_cards(character_id, commit_id, payload_node) VALUES("monica", 1, ?)',
                (node_text(tree.put_text(compact({'id': 'monica', 'name': 'Monica'}))),),
            )
            tree.flush(in_transaction=False)
            src.commit()
            src.close()

            report = migrate_from_evo(src_path, dst_path, protagonist_id='aiden')
            self.assertTrue(report.verified)
            self.assertEqual(report.characters_migrated, 2)
            self.assertEqual(report.beliefs_migrated, 1)
            self.assertEqual(report.episodes_migrated, 1)
            self.assertEqual(report.cards_migrated, 1)
            self.assertEqual(report.hooks_migrated, 1)


if __name__ == '__main__':
    unittest.main()
