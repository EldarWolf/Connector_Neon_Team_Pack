"""Atomic commit writing and branch head management."""
from copy import deepcopy

from ..store.db import transaction
from ..store.tree import node_text, text_node
from .model import empty_memory_state, utc_now


def active_commit(db) -> int | None:
    row = db.execute("SELECT value FROM meta WHERE key='active_commit'").fetchone()
    return int(row[0]) if row is not None else None


def set_active_commit(db, commit_id: int, *, lock=None) -> None:
    with transaction(db, lock=lock):
        db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('active_commit', ?)", (str(commit_id),))


def ensure_root_commit(
    db,
    tree,
    *,
    branch: str = 'main',
    stage: str = '',
    protagonist_id: str = 'player',
    lock=None,
) -> int:
    head = active_commit(db)
    if head is not None:
        return head
    with transaction(db, tree=tree, lock=lock):
        head = active_commit(db)
        if head is not None:
            return head
        state = empty_memory_state(protagonist_id=protagonist_id)
        cur = db.execute(
            'INSERT INTO commits(parent_id, branch, created_at, origin, stage, '
            'flags_node, facts_node, notes_node, evidence_node, state_node) '
            'VALUES(NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (
                branch,
                utc_now(),
                'neon_init',
                stage,
                node_text(tree.put({})),
                node_text(tree.put([])),
                node_text(tree.put([])),
                node_text(tree.put([])),
                node_text(tree.put(state)),
            ),
        )
        cid = int(cur.lastrowid)
        db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('active_commit', ?)", (str(cid),))
        return cid


def write_commit(
    db,
    tree,
    mutate,
    *,
    origin: str = 'neon',
    expected: int | None = None,
    after=None,
    lock=None,
) -> int:
    """Atomically read head commit, apply `mutate(state)`, write child commit, and flush blobs inside tx."""
    with transaction(db, tree=tree, lock=lock):
        parent_id = active_commit(db)
        if parent_id is None:
            raise RuntimeError('No active commit exists; call ensure_root_commit first.')
        if expected is not None and parent_id != expected:
            raise RuntimeError(f'Head commit mismatch: expected {expected}, actual {parent_id}.')

        row = db.execute(
            'SELECT branch, stage, flags_node, facts_node, notes_node, evidence_node, state_node '
            'FROM commits WHERE id=?',
            (parent_id,),
        ).fetchone()
        branch, stage, flags_n, facts_n, notes_n, ev_n, state_n = row
        state = deepcopy(tree.get(text_node(state_n)))
        mutated = mutate(state)
        final_state = state if mutated is None else mutated

        cur = db.execute(
            'INSERT INTO commits(parent_id, branch, created_at, origin, stage, '
            'flags_node, facts_node, notes_node, evidence_node, state_node) '
            'VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (
                parent_id,
                branch,
                utc_now(),
                origin,
                stage,
                flags_n,
                facts_n,
                notes_n,
                ev_n,
                node_text(tree.put(final_state)),
            ),
        )
        new_id = int(cur.lastrowid)
        if after is not None:
            after(new_id)
        db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('active_commit', ?)", (str(new_id),))
        return new_id
