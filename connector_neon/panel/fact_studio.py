"""Panel REST handlers for the 3-stage Protagonist Fact Studio."""
from ..memory import active_commit


def list_fact_studio_jobs(studio, *, limit: int = 20) -> dict:
    with studio.pipeline.db_lock:
        cid = active_commit(studio.db)
    return {'commit_id': cid, 'jobs': studio.list_jobs(limit=limit)}


def get_fact_studio_job(studio, job_id: str) -> tuple[int, dict]:
    jid = str(job_id or '').strip()
    if not jid:
        return 400, {'error': 'job_id is required.'}
    try:
        with studio.pipeline.db_lock:
            cid = active_commit(studio.db)
        return 200, {'commit_id': cid, 'job': studio.get_job(jid)}
    except KeyError as exc:
        return 404, {'error': str(exc)}


def handle_fact_studio(studio, op: str, body: dict) -> tuple[int, dict]:
    try:
        if op == 'plan':
            draft = studio.run_plan(
                fact_ids=list(body.get('fact_ids') or []),
                hint=str(body.get('hint') or ''),
            )
            return 200, {'status': 'planned', 'draft': draft}
        if op == 'plan/update':
            jid = str(body.get('job_id') or '').strip()
            if not jid:
                return 400, {'error': 'job_id is required.'}
            draft = studio.update_plan(
                jid,
                groups=body.get('groups') if isinstance(body.get('groups'), list) else None,
                prune=body.get('prune') if isinstance(body.get('prune'), list) else None,
                keep_separate=body.get('keep_separate') if isinstance(body.get('keep_separate'), list) else None,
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
        if op == 'group/update':
            jid = str(body.get('job_id') or '').strip()
            gid = str(body.get('group_id') or '').strip()
            if not jid or not gid:
                return 400, {'error': 'job_id and group_id are required.'}
            draft = studio.update_group(
                jid,
                gid,
                selected=body.get('selected') if 'selected' in body else None,
                title=body.get('title') if 'title' in body else None,
                truth=body.get('truth') if 'truth' in body else None,
                anchors=body.get('anchors') if isinstance(body.get('anchors'), list) else None,
                public=body.get('public') if 'public' in body else None,
                known_by=body.get('known_by') if isinstance(body.get('known_by'), list) else None,
                versions=body.get('versions') if isinstance(body.get('versions'), list) else None,
            )
            return 200, {'status': 'saved', 'draft': draft}
        if op == 'prune/update':
            jid = str(body.get('job_id') or '').strip()
            fid = str(body.get('fact_id') or '').strip()
            if not jid or not fid:
                return 400, {'error': 'job_id and fact_id are required.'}
            draft = studio.update_prune(jid, fid, selected=bool(body.get('selected', True)))
            return 200, {'status': 'saved', 'draft': draft}
        if op == 'audit/apply':
            jid = str(body.get('job_id') or '').strip()
            ttype = str(body.get('target_type') or 'group').strip()
            tid = str(body.get('target_id') or body.get('group_id') or body.get('fact_id') or '').strip()
            if not jid or not tid:
                return 400, {'error': 'job_id and target_id are required.'}
            return 200, {'status': 'saved', 'draft': studio.apply_audit_suggestion(jid, target_type=ttype, target_id=tid)}
        if op == 'apply':
            jid = str(body.get('job_id') or '').strip()
            if not jid:
                return 400, {'error': 'job_id is required.'}
            exp = body.get('expected_commit')
            res = studio.apply_job(jid, expected_commit=int(exp) if exp is not None else None)
            return 200, {'status': 'applied', **res}
        if op == 'unfold':
            fid = str(body.get('fact_id') or '').strip()
            if not fid:
                return 400, {'error': 'fact_id is required.'}
            return 200, {'status': 'unfolded', **studio.unfold_fact(fid)}
        if op == 'discard':
            jid = str(body.get('job_id') or '').strip()
            if not jid:
                return 400, {'error': 'job_id is required.'}
            return 200, {'status': 'discarded' if studio.discard_job(jid) else 'unchanged'}
        return 404, {'error': f'Unknown fact-studio operation: {op}'}
    except KeyError as exc:
        return 404, {'error': str(exc)}
    except ValueError as exc:
        return 400, {'error': str(exc)}
    except RuntimeError as exc:
        msg = str(exc)
        if msg.startswith('CONFLICT:') or 'Head commit mismatch' in msg:
            return 409, {'error': msg.removeprefix('CONFLICT:').strip()}
        return 400, {'error': msg}
