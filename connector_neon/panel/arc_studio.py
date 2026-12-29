"""Panel REST handlers for the 3-stage Arc Studio."""
from ..memory import active_commit


def list_studio_jobs(studio, *, limit: int = 20) -> dict:
    with studio.pipeline.db_lock:
        cid = active_commit(studio.db)
    return {'commit_id': cid, 'jobs': studio.list_jobs(limit=limit)}


def get_studio_job(studio, job_id: str) -> tuple[int, dict]:
    jid = str(job_id or '').strip()
    if not jid:
        return 400, {'error': 'job_id is required.'}
    try:
        with studio.pipeline.db_lock:
            cid = active_commit(studio.db)
        return 200, {'commit_id': cid, 'job': studio.get_job(jid)}
    except KeyError as exc:
        return 404, {'error': str(exc)}


def handle_arc_studio(studio, op: str, body: dict) -> tuple[int, dict]:
    try:
        if op == 'plan':
            draft = studio.run_plan(
                mode=str(body.get('mode') or 'episodes').strip(),
                item_ids=list(body.get('item_ids') or []),
                include_important=bool(body.get('include_important', False)),
                hint=str(body.get('hint') or ''),
            )
            return 200, {'status': 'planned', 'draft': draft}
        if op == 'plan/update':
            jid = str(body.get('job_id') or '').strip()
            if not jid:
                return 400, {'error': 'job_id is required.'}
            draft = studio.update_plan(
                jid,
                groups=list(body.get('groups') or []),
                keep_separate=list(body.get('keep_separate') or []),
            )
            return 200, {'status': 'saved', 'draft': draft}
        if op == 'synthesize':
            jid = str(body.get('job_id') or '').strip()
            if not jid:
                return 400, {'error': 'job_id is required.'}
            return 200, {'status': 'synthesized', 'draft': studio.run_synthesize(jid)}
        if op == 'audit':
            jid = str(body.get('job_id') or '').strip()
            if not jid:
                return 400, {'error': 'job_id is required.'}
            return 200, {'status': 'audited', 'draft': studio.run_audit(jid)}
        if op == 'arc/update':
            jid = str(body.get('job_id') or '').strip()
            gid = str(body.get('group_id') or '').strip()
            if not jid or not gid:
                return 400, {'error': 'job_id and group_id are required.'}
            draft = studio.update_arc(
                jid, gid,
                selected=body.get('selected') if 'selected' in body else None,
                title=body.get('title') if 'title' in body else None,
                summary=body.get('summary') if 'summary' in body else None,
                anchors=body.get('anchors') if isinstance(body.get('anchors'), list) else None,
                game_date=body.get('game_date') if 'game_date' in body else None,
                game_date_end=body.get('game_date_end') if 'game_date_end' in body else None,
                known_by=body.get('known_by') if isinstance(body.get('known_by'), list) else None,
                witness_notes=body.get('witness_notes') if 'witness_notes' in body else None,
                important=body.get('important') if 'important' in body else None,
                visibility=body.get('visibility') if 'visibility' in body else None,
                is_chapter=body.get('is_chapter') if 'is_chapter' in body else None,
            )
            return 200, {'status': 'saved', 'draft': draft}
        if op == 'revise':
            target_id = str(body.get('target_arc_id') or '').strip()
            if not target_id:
                return 400, {'error': 'target_arc_id is required.'}
            draft = studio.run_revise_draft(
                target_arc_id=target_id,
                add_episode_ids=list(body.get('add_episode_ids') or []),
                add_arc_ids=list(body.get('add_arc_ids') or []),
                as_chapter=body.get('as_chapter') if ('as_chapter' in body and body.get('as_chapter') is not None) else None,
                tighten=bool(body.get('tighten', False)),
                hint=str(body.get('hint') or ''),
                auto_synthesize=bool(body.get('auto_synthesize', True)),
            )
            return 200, {'status': 'synthesized' if draft.get('stage') == 'synthesized' else 'planned', 'draft': draft}
        if op == 'library-audit':
            audit = studio.run_library_audit(
                hint=str(body.get('hint') or ''),
                focus_actor=str(body.get('focus_actor') or ''),
            )
            return 200, {'status': 'audited', 'audit': audit}
        if op == 'audit/apply':
            jid = str(body.get('job_id') or '').strip()
            gid = str(body.get('group_id') or '').strip()
            if not jid or not gid:
                return 400, {'error': 'job_id and group_id are required.'}
            return 200, {'status': 'saved', 'draft': studio.apply_audit_suggestion(jid, gid)}
        if op == 'apply':
            jid = str(body.get('job_id') or '').strip()
            if not jid:
                return 400, {'error': 'job_id is required.'}
            exp = body.get('expected_commit')
            res = studio.apply_job(jid, expected_commit=int(exp) if exp is not None else None)
            return 200, {'status': 'applied', **res}
        if op == 'discard':
            jid = str(body.get('job_id') or '').strip()
            if not jid:
                return 400, {'error': 'job_id is required.'}
            return 200, {'status': 'discarded' if studio.discard_job(jid) else 'unchanged'}
        return 404, {'error': f'Unknown arc-studio operation: {op}'}
    except KeyError as exc:
        return 404, {'error': str(exc)}
    except ValueError as exc:
        return 400, {'error': str(exc)}
    except RuntimeError as exc:
        msg = str(exc)
        if msg.startswith('CONFLICT:') or 'Head commit mismatch' in msg:
            return 409, {'error': msg.removeprefix('CONFLICT:').strip()}
        return 400, {'error': msg}
