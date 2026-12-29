"""SQLite schema v2 for Connector Neon.

Improvements over Connector_Evo:
- Sets PRAGMA busy_timeout=15000 on every open_store() call.
- Adds missing indexes on character_cards, memory_events, memory_event_revisions,
  memory_retirements, memory_link_revisions, and assistant_jobs to eliminate full-table scans.
- Provides `transaction(db, tree, lock)` context manager that guarantees `tree.flush()` executes
  inside the SQLite transaction before COMMIT and calls `tree.on_rollback()` on error.
"""
from contextlib import contextmanager
from pathlib import Path
import sqlite3

SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE blobs(
    hash BLOB PRIMARY KEY,
    codec INTEGER NOT NULL,
    size INTEGER NOT NULL,
    data BLOB NOT NULL
) WITHOUT ROWID;

CREATE TABLE commits(
    id INTEGER PRIMARY KEY,
    parent_id INTEGER REFERENCES commits(id),
    branch TEXT NOT NULL,
    created_at TEXT NOT NULL,
    origin TEXT NOT NULL,
    stage TEXT NOT NULL,
    flags_node TEXT NOT NULL,
    facts_node TEXT NOT NULL,
    notes_node TEXT NOT NULL,
    evidence_node TEXT NOT NULL,
    state_node TEXT NOT NULL
);
CREATE INDEX commits_parent ON commits(parent_id);

CREATE TABLE calls(
    id TEXT PRIMARY KEY,
    seq INTEGER NOT NULL UNIQUE,
    commit_id INTEGER REFERENCES commits(id),
    adapted INTEGER NOT NULL,
    status TEXT NOT NULL,
    request_node TEXT NOT NULL,
    response_node TEXT,
    usage_node TEXT,
    error TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX calls_commit ON calls(commit_id);

CREATE TABLE call_attempts(
    id INTEGER PRIMARY KEY,
    call_id TEXT NOT NULL REFERENCES calls(id),
    ordinal INTEGER NOT NULL,
    status TEXT NOT NULL,
    http_status INTEGER,
    error TEXT,
    usage_node TEXT,
    elapsed_seconds REAL,
    created_at TEXT NOT NULL,
    UNIQUE(call_id, ordinal)
);

CREATE TABLE call_routes(call_id TEXT PRIMARY KEY REFERENCES calls(id), route_node TEXT NOT NULL);
CREATE TABLE call_context_traces(call_id TEXT PRIMARY KEY REFERENCES calls(id), trace_node TEXT NOT NULL);

CREATE TABLE character_cards(
    revision INTEGER PRIMARY KEY,
    character_id TEXT NOT NULL,
    commit_id INTEGER REFERENCES commits(id),
    payload_node TEXT NOT NULL
);
CREATE INDEX character_cards_commit ON character_cards(commit_id);
CREATE INDEX character_cards_char_rev ON character_cards(character_id, revision);

CREATE TABLE memory_events(
    id INTEGER PRIMARY KEY,
    commit_id INTEGER NOT NULL REFERENCES commits(id),
    payload_node TEXT NOT NULL
);
CREATE INDEX memory_events_commit ON memory_events(commit_id);

CREATE TABLE memory_event_revisions(
    revision INTEGER PRIMARY KEY,
    event_id INTEGER NOT NULL REFERENCES memory_events(id),
    commit_id INTEGER NOT NULL REFERENCES commits(id),
    payload_node TEXT NOT NULL
);
CREATE INDEX memory_event_revisions_event ON memory_event_revisions(event_id, revision);
CREATE INDEX memory_event_revisions_commit ON memory_event_revisions(commit_id);

CREATE TABLE memory_retirements(
    id INTEGER PRIMARY KEY,
    commit_id INTEGER NOT NULL REFERENCES commits(id),
    event_id INTEGER NOT NULL REFERENCES memory_events(id),
    reason TEXT NOT NULL
);
CREATE INDEX memory_retirements_event ON memory_retirements(event_id);
CREATE INDEX memory_retirements_commit ON memory_retirements(commit_id);

CREATE TABLE memory_link_revisions(
    revision INTEGER PRIMARY KEY,
    link_id TEXT NOT NULL,
    commit_id INTEGER NOT NULL REFERENCES commits(id),
    payload_node TEXT NOT NULL,
    retired INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX memory_link_revisions_link ON memory_link_revisions(link_id, revision);
CREATE INDEX memory_link_revisions_commit ON memory_link_revisions(commit_id);

CREATE TABLE memory_board(board_id TEXT PRIMARY KEY, payload_node TEXT NOT NULL, updated_at TEXT NOT NULL);

CREATE TABLE assistant_jobs(
    id TEXT PRIMARY KEY,
    commit_id INTEGER NOT NULL REFERENCES commits(id),
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    input_node TEXT NOT NULL,
    output_node TEXT,
    call_id TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    accepted_commit_id INTEGER REFERENCES commits(id)
);
CREATE INDEX assistant_jobs_status_kind ON assistant_jobs(status, kind);
CREATE INDEX assistant_jobs_commit ON assistant_jobs(commit_id);

CREATE TABLE import_runs(
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    source_path TEXT NOT NULL,
    source_bytes INTEGER NOT NULL,
    source_sha256 TEXT NOT NULL,
    report_node TEXT
);
"""

OBSERVE_SCHEMA = """
CREATE TABLE IF NOT EXISTS turn_log(
    call_id TEXT PRIMARY KEY REFERENCES calls(id),
    seq INTEGER NOT NULL UNIQUE,
    input_key TEXT NOT NULL,
    parent_call_id TEXT,
    parent_state TEXT NOT NULL,
    gap INTEGER NOT NULL DEFAULT 0,
    story_hash TEXT,
    story_prefix TEXT,
    place_key TEXT,
    scene_node TEXT
);
CREATE INDEX IF NOT EXISTS turn_log_hash ON turn_log(story_hash);
CREATE INDEX IF NOT EXISTS turn_log_prefix ON turn_log(story_prefix);
CREATE INDEX IF NOT EXISTS turn_log_parent_seq ON turn_log(parent_call_id, seq);

CREATE TABLE IF NOT EXISTS confirmed_history_edits(
    witness_call TEXT PRIMARY KEY REFERENCES calls(id),
    edited_call TEXT NOT NULL REFERENCES calls(id),
    story TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS history_edit_call ON confirmed_history_edits(edited_call);

CREATE TABLE IF NOT EXISTS manual_review_turns(
    call_id TEXT PRIMARY KEY REFERENCES calls(id),
    story TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scene_sessions(
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    place_key TEXT NOT NULL,
    roster_json TEXT NOT NULL,
    brief_json TEXT NOT NULL,
    opened_call TEXT,
    opened_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    closed_at TEXT,
    close_reason TEXT,
    revision INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS scene_sessions_status ON scene_sessions(status);

CREATE TABLE IF NOT EXISTS hook_events(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    call_id TEXT,
    hook_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    action TEXT NOT NULL,
    day TEXT,
    turn_seq INTEGER,
    note TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS hook_events_hook ON hook_events(hook_id, id);

CREATE TABLE IF NOT EXISTS director_log(
    call_id TEXT PRIMARY KEY REFERENCES calls(id),
    scene_id TEXT,
    place_key TEXT,
    roster_json TEXT NOT NULL,
    packet_json TEXT NOT NULL,
    hooks_offered_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS prose_turns(
    turn_key TEXT PRIMARY KEY,
    phase TEXT NOT NULL,
    plan_json TEXT,
    writer_text TEXT,
    final_json TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS delivery_state(
    request_key TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    call_id TEXT,
    response_json TEXT,
    error TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS storyline_drafts(
    id TEXT PRIMARY KEY,
    line_id TEXT NOT NULL,
    task TEXT NOT NULL,
    status TEXT NOT NULL,
    route TEXT NOT NULL,
    base_commit INTEGER,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    draft TEXT,
    error TEXT,
    taken TEXT
);
CREATE INDEX IF NOT EXISTS storyline_drafts_line ON storyline_drafts(line_id, started_at);

CREATE TABLE IF NOT EXISTS autopilot_runs(
    job_id TEXT PRIMARY KEY,
    day TEXT NOT NULL,
    kind TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS autopilot_runs_day ON autopilot_runs(day);

CREATE TABLE IF NOT EXISTS llm_dispatch_log(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    call_id TEXT,
    role TEXT NOT NULL,
    purpose TEXT NOT NULL DEFAULT '',
    route_name TEXT NOT NULL DEFAULT '',
    transport TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    http_status INTEGER,
    error TEXT,
    elapsed_seconds REAL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    request_node TEXT,
    response_node TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS llm_dispatch_role ON llm_dispatch_log(role, id DESC);
CREATE INDEX IF NOT EXISTS llm_dispatch_call ON llm_dispatch_log(call_id);

CREATE TABLE IF NOT EXISTS llm_dispatch_usage(
    dispatch_id INTEGER PRIMARY KEY REFERENCES llm_dispatch_log(id) ON DELETE CASCADE,
    cached_tokens INTEGER,
    cache_write_tokens INTEGER
);
"""


class StoreError(RuntimeError):
    pass


def open_store(path: str | Path, *, create: bool = False, shared: bool = False, busy_timeout_ms: int = 15000):
    """Open or create a Connector Neon SQLite database."""
    path = Path(path)
    exists = path.exists()
    if not exists and not create:
        raise StoreError(f'No database at {path}.')
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(
        path,
        isolation_level=None,
        check_same_thread=not shared,
        cached_statements=0 if shared else 128,
    )
    db.execute(f'PRAGMA busy_timeout={int(busy_timeout_ms)}')
    db.execute('PRAGMA foreign_keys=ON')
    db.execute('PRAGMA journal_mode=WAL')
    if not exists:
        db.execute('BEGIN')
        try:
            for statement in _statements(SCHEMA):
                db.execute(statement)
            db.execute("INSERT INTO meta VALUES('schema_version', ?)", (str(SCHEMA_VERSION),))
            db.execute('COMMIT')
        except Exception:
            if db.in_transaction:
                db.execute('ROLLBACK')
            db.close()
            raise
    else:
        row = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if row is None or int(row[0]) != SCHEMA_VERSION:
            db.close()
            raise StoreError(f'Unsupported schema version {row and row[0]!r}; expected {SCHEMA_VERSION}.')
    for statement in _statements(OBSERVE_SCHEMA):
        db.execute(statement)
    return db


@contextmanager
def transaction(db, tree=None, lock=None):
    """Atomic BEGIN IMMEDIATE transaction that always flushes TreeStore before COMMIT.

    Prevents dangling blob references and `_known` corruption on rollback.
    """
    if lock is not None:
        lock.acquire()
    try:
        db.execute('BEGIN IMMEDIATE')
        try:
            yield db
            if tree is not None:
                tree.flush(in_transaction=True)
            db.execute('COMMIT')
            if tree is not None:
                tree.commit_staged()
        except BaseException:
            if db.in_transaction:
                db.execute('ROLLBACK')
            if tree is not None:
                tree.on_rollback()
            raise
    finally:
        if lock is not None:
            lock.release()


def _statements(script: str) -> list[str]:
    return [part.strip() for part in script.split(';') if part.strip()]
