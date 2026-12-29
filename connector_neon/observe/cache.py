"""Provider-reported usage and the stable block are independent measurements."""
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
import math

from ..store import text_node


_run_usage = ContextVar('run_usage', default=None)


@contextmanager
def collect_run_usage():
    """Scope the cost of a panel action to its own calls, even while AIR plays."""
    calls = []
    token = _run_usage.set(calls)
    try:
        yield calls
    finally:
        _run_usage.reset(token)


def note_run_usage(role, usage):
    calls = _run_usage.get()
    if calls is None:
        return
    usd = usage.get('cost') if isinstance(usage, dict) else None
    if type(usd) not in (int, float) or not math.isfinite(usd) or usd < 0:
        usd = None
    calls.append({'role': role, 'usd': usd, **cache_stats(usage)})


def _count(*values):
    for value in values:
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
        if isinstance(value, str) and value.isdigit() and value.isascii() and len(value) < 20:
            return int(value)
    return None


def cache_stats(usage) -> dict:
    if isinstance(usage, str):
        try:
            usage = json.loads(usage)
        except ValueError:
            usage = {}
    u = usage if isinstance(usage, dict) else {}
    details = u.get('prompt_tokens_details') or u.get('input_tokens_details')
    d = details if isinstance(details, dict) else {}
    read = _count(d.get('cached_tokens'), u.get('cached_tokens'), u.get('cache_read_input_tokens'),
                  u.get('prompt_cache_hit_tokens'))
    written = _count(d.get('cache_write_tokens'), u.get('cache_write_tokens'), u.get('cache_creation_input_tokens'))
    total = _count(u.get('prompt_tokens'))
    if total is None:
        total = _count(u.get('input_tokens'))
        # Native Anthropic input_tokens excludes cache reads and creation.
        if total is not None and ('cache_read_input_tokens' in u or 'cache_creation_input_tokens' in u):
            total += (read or 0) + (written or 0)
    pct = round(100 * read / total, 2) if total and read is not None and read <= total else None
    return {'prompt_tokens': total, 'cached_tokens': read, 'cache_write_tokens': written, 'cache_hit_pct': pct}


def stable_hash(block: str) -> str:
    return sha256(block.encode('utf-8')).hexdigest()[:12]


def parent_hash(db, tree, parent_call_id):
    if not parent_call_id:
        return None
    row = db.execute('SELECT trace_node FROM call_context_traces WHERE call_id=?', (parent_call_id,)).fetchone()
    if not row or not row[0]:
        return None
    node = text_node(row[0])
    digest = tree.get_path(node, 'stable_hash')
    if digest:
        return digest
    block = tree.get_path(node, 'sent_to_writer', 'stable_block')
    return stable_hash(block) if isinstance(block, str) else None


def recent_writer_cache(db, tree, limit=20):
    """One final writer result per successful turn, even on retries and fallbacks."""
    rows = db.execute(
        "SELECT c.usage_node FROM calls c JOIN call_context_traces t ON t.call_id=c.id "
        "WHERE c.status='ok' ORDER BY c.seq DESC LIMIT ?", (limit,),
    ).fetchall()
    reports = [cache_stats(tree.get(text_node(node)) if node else {}) for node, in rows]
    known = [r for r in reports if r['cache_hit_pct'] is not None]
    return {
        'turns': len(rows), 'reported': len(known),
        'cached_tokens': sum(r['cached_tokens'] for r in known) if known else None,
        'cache_hit_pct': round(sum(r['cache_hit_pct'] for r in known) / len(known), 2) if known else None,
    }
