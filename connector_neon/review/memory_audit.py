"""Memory Audit («Проверка памяти»): detects episodes & beliefs backed by undone/regenerated turns."""
from ..memory import active_commit, write_commit


def audit_tainted_memory(pipeline) -> dict:
    """Find any active episodes or NPC beliefs whose `source_calls` include undone or regenerated turns."""
    with pipeline.db_lock:
        cid = active_commit(pipeline.db)
        state = pipeline.view.state(cid) if cid is not None else {}
        review_meta = state.get('review_meta') or {}
        statuses = pipeline.ledger.statuses(
            accepted_calls=set(review_meta.get('accepted_calls') or []),
            undo_calls=set(review_meta.get('undo_calls') or []),
        )
        bad_calls = {k for k, v in statuses.items() if v in ('undone', 'regenerated')}
        tainted_events = []
        for ev in pipeline.view.events(cid) if cid is not None else []:
            sc = [str(x) for x in (ev.get('source_calls') or []) if x]
            if ev.get('call_id'):
                sc.append(str(ev['call_id']))
            hit = [c for c in sc if c in bad_calls]
            if hit:
                tainted_events.append({
                    'kind': 'episode',
                    'id': ev.get('id'),
                    'text': str(ev.get('text') or ev.get('summary') or '')[:300],
                    'tainted_calls': hit,
                    'all_calls': sc,
                    'partial': len(hit) < len(set(sc)),
                })

        tainted_beliefs = []
        for aid, bmap in (state.get('beliefs') or {}).items():
            if not isinstance(bmap, dict):
                continue
            for bid, rec in bmap.items():
                if not isinstance(rec, dict) or rec.get('status') not in (None, 'active'):
                    continue
                sc = [str(x) for x in (rec.get('source_calls') or []) if x]
                hit = [c for c in sc if c in bad_calls]
                if hit:
                    tainted_beliefs.append({
                        'kind': 'belief',
                        'actor_id': aid,
                        'id': bid,
                        'text': str(rec.get('text') or '')[:260],
                        'tainted_calls': hit,
                        'partial': len(hit) < len(set(sc)),
                    })

        return {
            'bad_calls_count': len(bad_calls),
            'tainted_events': tainted_events,
            'tainted_beliefs': tainted_beliefs,
            'total_issues': len(tainted_events) + len(tainted_beliefs),
        }


def retire_tainted_episode(pipeline, event_id: int, *, reason: str = 'undone_source_turn') -> int:
    def after(new_cid: int):
        pipeline.db.execute(
            'INSERT INTO memory_retirements(commit_id, event_id, reason) VALUES(?, ?, ?)',
            (new_cid, int(event_id), reason),
        )
    return write_commit(pipeline.db, pipeline.tree, lambda s: s, origin=f'audit:retire:{event_id}', after=after, lock=pipeline.db_lock)
