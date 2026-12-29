"""Indexed, ancestry-scoped read view over Connector Neon's database.

Fixes Connector_Evo's full-table scans by querying via indexed `commit_id` IN (lineage)
and avoiding redundant `links()` rescans inside `events()`.
"""
from ..store.tree import text_node


class CampaignView:
    def __init__(self, db, tree):
        self.db = db
        self.tree = tree

    def lineage(self, commit_id: int) -> list[int]:
        """Walk parent_id pointers from commit_id to root, returning oldest-to-newest IDs."""
        chain: list[int] = []
        seen: set[int] = set()
        current = commit_id
        while current is not None:
            if current in seen:
                raise RuntimeError(f'Cycle detected in commits lineage at {current}.')
            seen.add(current)
            chain.append(current)
            row = self.db.execute('SELECT parent_id FROM commits WHERE id=?', (current,)).fetchone()
            if row is None:
                break
            current = row[0]
        chain.reverse()
        return chain

    def commit_row(self, commit_id: int) -> dict | None:
        row = self.db.execute(
            'SELECT id, parent_id, branch, created_at, origin, stage, '
            'flags_node, facts_node, notes_node, evidence_node, state_node '
            'FROM commits WHERE id=?',
            (commit_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            'id': row[0],
            'parent_id': row[1],
            'branch': row[2],
            'created_at': row[3],
            'origin': row[4],
            'stage': row[5],
            'flags_node': text_node(row[6]),
            'facts_node': text_node(row[7]),
            'notes_node': text_node(row[8]),
            'evidence_node': text_node(row[9]),
            'state_node': text_node(row[10]),
        }

    def state(self, commit_id: int) -> dict:
        row = self.db.execute('SELECT state_node FROM commits WHERE id=?', (commit_id,)).fetchone()
        if row is None:
            return {}
        return self.tree.get(text_node(row[0]))

    def get_path(self, commit_id: int, *keys, default=None):
        row = self.db.execute('SELECT state_node FROM commits WHERE id=?', (commit_id,)).fetchone()
        if row is None:
            return default
        return self.tree.get_path(text_node(row[0]), *keys, default=default)

    def _in_clause(self, ids: list[int]) -> tuple[str, tuple[int, ...]]:
        return ','.join('?' for _ in ids), tuple(ids)

    def cards(self, commit_id: int) -> dict[str, dict]:
        ids = self.lineage(commit_id)
        if not ids:
            return {}
        placeholders, params = self._in_clause(ids)
        rows = self.db.execute(
            f'SELECT character_id, payload_node FROM character_cards '
            f'WHERE commit_id IS NULL OR commit_id IN ({placeholders}) ORDER BY revision ASC',
            params,
        ).fetchall()
        result: dict[str, dict] = {}
        for cid, node in rows:
            result[cid] = self.tree.get(text_node(node))
        return result

    def links(self, commit_id: int, *, lineage_ids: list[int] | None = None) -> dict[str, dict]:
        ids = lineage_ids if lineage_ids is not None else self.lineage(commit_id)
        if not ids:
            return {}
        placeholders, params = self._in_clause(ids)
        rows = self.db.execute(
            f'SELECT link_id, payload_node, retired FROM memory_link_revisions '
            f'WHERE commit_id IN ({placeholders}) ORDER BY revision ASC',
            params,
        ).fetchall()
        active: dict[str, dict] = {}
        for link_id, node, retired in rows:
            if retired:
                active.pop(link_id, None)
            else:
                active[link_id] = self.tree.get(text_node(node))
        return active

    def events(
        self,
        commit_id: int,
        *,
        include_retired: bool = False,
        links: dict[str, dict] | None = None,
    ) -> list[dict]:
        ids = self.lineage(commit_id)
        if not ids:
            return []
        placeholders, params = self._in_clause(ids)

        retired_ids = {
            row[0]: row[1]
            for row in self.db.execute(
                f'SELECT event_id, reason FROM memory_retirements WHERE commit_id IN ({placeholders})',
                params,
            ).fetchall()
        }

        base_rows = self.db.execute(
            f'SELECT id, payload_node FROM memory_events WHERE commit_id IN ({placeholders}) ORDER BY id ASC',
            params,
        ).fetchall()
        by_id: dict[int, dict] = {}
        for event_id, node in base_rows:
            payload = self.tree.get(text_node(node))
            if isinstance(payload, dict):
                payload = dict(payload)
                payload.setdefault('id', event_id)
                by_id[event_id] = payload

        rev_rows = self.db.execute(
            f'SELECT event_id, payload_node FROM memory_event_revisions '
            f'WHERE commit_id IN ({placeholders}) ORDER BY revision ASC',
            params,
        ).fetchall()
        for event_id, node in rev_rows:
            if event_id in by_id:
                payload = self.tree.get(text_node(node))
                if isinstance(payload, dict):
                    merged = dict(payload)
                    merged.setdefault('id', event_id)
                    by_id[event_id] = merged

        resolved_links = links if links is not None else self.links(commit_id, lineage_ids=ids)
        fulfilled_targets: set[int] = set()
        for link in resolved_links.values():
            if isinstance(link, dict) and link.get('kind') == 'fulfills':
                target = link.get('target_event_id') or link.get('to')
                if isinstance(target, int):
                    fulfilled_targets.add(target)

        out: list[dict] = []
        for event_id, event in by_id.items():
            if event_id in retired_ids:
                if not include_retired:
                    continue
                event['retired'] = True
                event['retire_reason'] = retired_ids[event_id]
            if event.get('kind') == 'commitment' and event_id in fulfilled_targets:
                event['status'] = 'completed'
            out.append(event)
        return out
