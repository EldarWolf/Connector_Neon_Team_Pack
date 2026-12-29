"""On-demand LLM Scene Context Auditor (run by button in Live Scene, never slowing down every turn).

Builds a read-only preview of what PromptV2 would send to the Writer for the open live scene,
runs the zero-cost deterministic preflight linter, then executes one focused LLM audit call
returning actionable warnings and 1-click fixes for stale scene brief / stale NPC lives.
"""
import json
import re

from ..assemble.prompt_v2 import PromptV2
from ..connector.transport import extract_assistant_content
from ..director.ensemble import ScenePacket
from ..director.scene_context import scene_turns
from ..memory import active_commit, write_commit
from ..memory.model import utc_now
from ..store import transaction
from ..world.calendar import clock_summary
from ..world.keepsakes import actor_names
from .maintenance import _parse_json_loose


def _extract_section(block: str, header_prefix: str, limit: int = 1800) -> str:
    idx = block.find(header_prefix)
    if idx == -1:
        return ''
    tail = block[idx:]
    m = re.search(r'\n\[[А-ЯA-Z]', tail[len(header_prefix):])
    end = len(header_prefix) + m.start() if m else len(tail)
    return tail[:min(end, limit)].strip()


def _sanitize_fix(raw_fix, *, valid_actors: set[str]) -> dict | None:
    if not isinstance(raw_fix, dict):
        return None
    kind = str(raw_fix.get('kind') or '').strip().lower()
    if kind == 'update_brief':
        new_brief = str(raw_fix.get('new_brief') or '').strip()
        if not new_brief:
            return None
        return {'kind': 'update_brief', 'new_brief': new_brief[:600]}
    if kind == 'update_life':
        aid = str(raw_fix.get('actor_id') or '').strip()
        new_now = str(raw_fix.get('new_now') or '').strip()
        new_next = str(raw_fix.get('new_next') or '').strip()
        if not aid or aid not in valid_actors or not new_now:
            return None
        return {'kind': 'update_life', 'actor_id': aid, 'new_now': new_now[:360], 'new_next': new_next[:240]}
    if kind == 'clear_life':
        aid = str(raw_fix.get('actor_id') or '').strip()
        if not aid or aid not in valid_actors:
            return None
        return {'kind': 'clear_life', 'actor_id': aid}
    return None


def _build_npc_agency(state: dict, cards: dict, present: list[str], names: dict[str, str]) -> list[dict]:
    sheets = (state.get('characters') or {}).get('sheets') or {}
    lives = (state.get('world_state') or {}).get('lives') or {}
    out: list[dict] = []
    for aid in present:
        sheet = sheets.get(aid) if isinstance(sheets.get(aid), dict) else {}
        life = lives.get(aid) if isinstance(lives.get(aid), dict) else {}
        if life.get('status') not in (None, 'active'):
            life = {}
        lf = str(life.get('current_focus') or life.get('now') or life.get('text') or '').strip()
        ln = str(life.get('next') or life.get('notes') or '').strip()
        combined = f'{lf[:220]} (дальше: {ln[:140]})' if (lf and ln and ln not in lf) else lf[:320]
        goal = combined or str(sheet.get('current_goal') or sheet.get('motivation') or '')[:220]
        out.append({'actor_id': aid, 'name': names.get(aid, aid), 'goal': goal, 'tension': ''})
    return out


def audit_live_scene_context(pipeline, *, focus_hint: str = '') -> dict:
    """Inspect current live scene context via read-only PromptV2 + preflight + 1 focused LLM audit call."""
    with pipeline.db_lock:
        cid = active_commit(pipeline.db)
        state = pipeline.view.state(cid) if cid is not None else {}
        cards = pipeline.view.cards(cid) if cid is not None else {}
        events = pipeline.view.events(cid) if cid is not None else []
        row = pipeline.db.execute(
            "SELECT id, place_key, roster_json, brief_json FROM scene_sessions WHERE status='open' LIMIT 1"
        ).fetchone()

    pid = pipeline.campaign.protagonist.id
    scene_state = state.get('scene') if isinstance(state.get('scene'), dict) else {}
    if row is not None:
        sid = str(row[0] or '')
        place_key = str(row[1] or scene_state.get('location') or 'Текущая локация').strip()
        raw_roster = json.loads(row[2] or '[]')
        brief_obj = json.loads(row[3] or '{}')
    else:
        sid = ''
        place_key = str(scene_state.get('location') or 'Текущая локация').strip()
        raw_roster = list(scene_state.get('present') or [])
        brief_obj = {}

    present = [str(a).strip() for a in raw_roster if str(a).strip() and str(a).strip() != pid]
    if not present:
        present = [str(a).strip() for a in (scene_state.get('present') or []) if str(a).strip() and str(a).strip() != pid]
    brief = str(brief_obj.get('brief') or scene_state.get('brief') or '').strip()

    try:
        recent_turns = scene_turns(pipeline, cid, state, scene_id=sid, place=place_key, limit=4)
    except Exception:
        recent_turns = []

    clk = clock_summary(str(scene_state.get('clock') or ''), pipeline.campaign.calendar)
    cur_day = str(clk.get('date') or '')[:10]
    cur_clock = str(clk.get('time') or '')
    names = actor_names(pipeline.campaign, state, cards)

    history = [
        {
            'player_input': str(t.get('player_input') or t.get('player') or '')[:300],
            'story': str(t.get('story') or '')[:900],
        }
        for t in (recent_turns or [])[-3:]
        if isinstance(t, dict)
    ]
    last_player_action = history[-1]['player_input'] if history else ''

    packet = ScenePacket(
        scene_id=sid or 'live_audit',
        place_key=place_key,
        present_actors=present,
        scene_tags=list(scene_state.get('context_tags') or []),
        brief=brief,
        npc_agency=_build_npc_agency(state, cards, present, names),
    )
    pv2 = PromptV2(
        pipeline.campaign,
        max_chars=getattr(pipeline, 'max_context_chars', 80000),
        spotlight=getattr(pipeline, 'spotlight', False),
    )
    bundle = pv2.build(
        state=state,
        cards=cards,
        events=events,
        packet=packet,
        player_action=last_player_action,
        history=history,
        current_day=cur_day,
        current_clock=cur_clock,
    )
    preflight = (bundle.trace or {}).get('preflight') or {}

    lives_raw = (state.get('world_state') or {}).get('lives') or {}
    present_lives = []
    for aid in present:
        lv = lives_raw.get(aid) if isinstance(lives_raw.get(aid), dict) else {}
        if lv.get('status') not in (None, 'active'):
            continue
        now_t = str(lv.get('current_focus') or lv.get('now') or lv.get('text') or '').strip()
        nxt_t = str(lv.get('next') or lv.get('notes') or '').strip()
        if now_t or nxt_t:
            present_lives.append({'actor_id': aid, 'name': names.get(aid, aid), 'now': now_t[:320], 'next': nxt_t[:220]})

    tb = bundle.turn_block
    payload = {
        'protagonist': {'id': pid, 'name': pipeline.campaign.protagonist.name},
        'scene': {
            'place_key': place_key,
            'date': cur_day,
            'clock': cur_clock,
            'present_actors': [{'id': a, 'name': names.get(a, a)} for a in present],
            'brief': brief,
        },
        'present_lives': present_lives,
        'recent_turns': history,
        'prompt_sections': {
            'protagonist_facts': _extract_section(tb, '[ФАКТЫ О ', 1800),
            'knowledge_and_secrets': _extract_section(tb, '[ЗНАНИЯ И СЕКРЕТЫ', 1400),
            'commitments': _extract_section(tb, '[ОБЯЗАТЕЛЬСТВА', 1200),
            'episodes': _extract_section(tb, '[РЕЛЕВАНТНЫЕ ЭПИЗОДЫ', 2400),
            'lore': _extract_section(tb, '[ЛОР МИРА', 1200),
        },
        'preflight_warnings': preflight.get('warnings') or [],
        'user_focus_hint': str(focus_hint or '').strip(),
    }

    sys_prompt = (
        'Ты строгий ревизор контекста перед Писателем в RPG-коннекторе.\n'
        'ПРОВЕРЬ компактный срез того, что сейчас уходит Писателю, на реальные проблемы:\n'
        '1. `stale_brief`: бриф сцены (`scene.brief`) устарел или противоречит последним ходам (например, планирует событие, которое уже прошло).\n'
        '2. `stale_life`: в `present_lives` («Чем живут NPC») висят сиюминутные планы на прошедший час/комнату вместо долговременного за-кадрового фокуса на дни.\n'
        '3. `epistemic_risk`: в фактах/знаниях/обязательствах/эпизодах есть риск утечки тайны тому, кого не было, или спойлер.\n'
        '4. `missing_context`: присутствует важный NPC, но в срезе заметно не хватает ключевого контекста или есть разрыв с последними ходами.\n'
        '5. `contradiction`: прямое противоречие между секциями контекста.\n'
        'НЕ придирайся на пустом месте — если всё чисто, верни verdict="clean" и issues=[].\n'
        'Если проблема в `scene.brief` или `present_lives`, ОБЯЗАТЕЛЬНО приложи готовый `suggested_fix`:\n'
        '- {"kind": "update_brief", "new_brief": "актуальный 1–2-предложный бриф текущей сцены"}\n'
        '- {"kind": "update_life", "actor_id": "id_npc", "new_now": "долговременный за-кадровый фокус на дни (без привязки к часу)", "new_next": "вектор на ближайшие дни"}\n'
        '- {"kind": "clear_life", "actor_id": "id_npc"}\n'
        'Верни строго JSON:\n'
        '{"verdict": "clean"|"warnings"|"action_needed", "summary": "1–2 предложения", '
        '"issues": [{"category": "stale_brief"|"stale_life"|"epistemic_risk"|"missing_context"|"contradiction", '
        '"severity": "low"|"medium"|"high", "actor_id": str, "title": str, "detail": str, "suggested_fix": object|null}]}.'
    )
    resp = pipeline.dispatch_llm(
        'review',
        {
            'messages': [
                {'role': 'system', 'content': sys_prompt},
                {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
            ],
            'temperature': 0.15,
        },
        purpose='Ревизор контекста сцены (до Писателя)',
    )
    parsed = _parse_json_loose(extract_assistant_content(resp).strip()) or {}
    verdict = str(parsed.get('verdict') or 'warnings').strip().lower()
    if verdict not in ('clean', 'warnings', 'action_needed'):
        verdict = 'warnings'
    valid_actors = set(present)
    issues = []
    for idx, raw in enumerate(parsed.get('issues') or [], 1):
        if not isinstance(raw, dict):
            continue
        title = str(raw.get('title') or '').strip()
        detail = str(raw.get('detail') or '').strip()
        if not title and not detail:
            continue
        sev = str(raw.get('severity') or 'medium').strip().lower()
        if sev not in ('low', 'medium', 'high'):
            sev = 'medium'
        cat = str(raw.get('category') or 'contradiction').strip().lower()
        aid = str(raw.get('actor_id') or '').strip()
        fix = _sanitize_fix(raw.get('suggested_fix'), valid_actors=valid_actors)
        issues.append({
            'id': f'ca_{idx}',
            'category': cat,
            'severity': sev,
            'actor_id': aid if aid in valid_actors else '',
            'title': title[:200],
            'detail': detail[:500],
            'suggested_fix': fix,
        })
    if not issues and verdict != 'clean':
        verdict = 'clean'

    return {
        'commit_id': cid,
        'checked_at': utc_now(),
        'verdict': verdict,
        'summary': str(parsed.get('summary') or ('Контекст сцены чист.' if not issues else f'Найдено замечаний: {len(issues)}.')).strip()[:500],
        'issues': issues,
        'preflight': preflight,
        'snapshot_stats': {
            'place_key': place_key,
            'clock': f'{cur_day} {cur_clock}'.strip(),
            'present_count': len(present),
            'pc_facts_sent': preflight.get('pc_facts_sent', 0),
            'episodes_sent': preflight.get('episodes_sent', 0),
            'total_chars': (bundle.trace or {}).get('total_chars', 0),
        },
    }


def apply_context_audit_fix(pipeline, fix: dict) -> dict:
    """Atomically apply one validated 1-click fix returned by the Context Auditor."""
    if not isinstance(fix, dict):
        raise ValueError('fix object is required.')
    kind = str(fix.get('kind') or '').strip().lower()
    if kind not in ('update_brief', 'update_life', 'clear_life'):
        raise ValueError(f'Unsupported fix kind: {kind!r}')

    now_ts = utc_now()

    if kind == 'update_brief':
        new_brief = str(fix.get('new_brief') or '').strip()
        if not new_brief:
            raise ValueError('new_brief is required.')
        with transaction(pipeline.db, lock=pipeline.db_lock):
            row = pipeline.db.execute(
                "SELECT id, brief_json, revision FROM scene_sessions WHERE status='open' LIMIT 1"
            ).fetchone()
            if row is not None:
                sid, raw_bj, rev = row
                bj = json.loads(raw_bj or '{}')
                bj['brief'] = new_brief
                bj['updated_at'] = now_ts
                pipeline.db.execute(
                    'UPDATE scene_sessions SET brief_json=?, updated_at=?, revision=? WHERE id=?',
                    (json.dumps(bj, ensure_ascii=False), now_ts, int(rev or 0) + 1, sid),
                )

        def _mut_brief(state: dict) -> None:
            if isinstance(state.get('scene'), dict):
                state['scene']['brief'] = new_brief
                state['scene']['updated_at'] = now_ts

        cid = write_commit(
            pipeline.db,
            pipeline.tree,
            _mut_brief,
            origin='panel:context_audit_fix:update_brief',
            lock=pipeline.db_lock,
        )
        return {'status': 'applied', 'commit_id': cid, 'kind': kind, 'summary': 'Бриф живой сцены обновлён.'}

    aid = str(fix.get('actor_id') or '').strip()
    if not aid:
        raise ValueError('actor_id is required.')

    def mutate_life(state: dict) -> None:
        lives = state.setdefault('world_state', {}).setdefault('lives', {})
        prev = dict(lives.get(aid) or {}) if isinstance(lives.get(aid), dict) else {}
        if kind == 'update_life':
            new_now = str(fix.get('new_now') or '').strip()
            new_next = str(fix.get('new_next') or '').strip()
            if not new_now:
                raise ValueError('new_now is required.')
            prev['actor_id'] = aid
            prev['who'] = aid
            prev['status'] = 'active'
            prev['current_focus'] = new_now
            prev['now'] = new_now
            prev['next'] = new_next
            prev['notes'] = new_next
            prev['updated_at'] = now_ts
            lives[aid] = prev
        else:
            prev['actor_id'] = aid
            prev['who'] = aid
            prev['current_focus'] = ''
            prev['now'] = ''
            prev['next'] = ''
            prev['notes'] = ''
            prev['status'] = 'archived'
            prev['updated_at'] = now_ts
            lives[aid] = prev

    cid = write_commit(
        pipeline.db,
        pipeline.tree,
        mutate_life,
        origin=f'panel:context_audit_fix:{kind}:{aid}',
        lock=pipeline.db_lock,
    )
    msg = f'Долговременная жизнь ({aid}) обновлена.' if kind == 'update_life' else f'Протухший фокус ({aid}) очищен.'
    return {'status': 'applied', 'commit_id': cid, 'kind': kind, 'summary': msg}
