"""Independent Loss, Dates & Epistemics Auditor for Two-Step Scene Review.

Compares the pending review draft (step1 + step2) against the original confirmed turns:
1. Deterministic zero-token checks (missing dates, missing due dates on relative-time promises,
   missing participants, closed-room public visibility, existing warning badges).
2. LLM Loss Auditor (`run_review_loss_audit`) proposing strictly concrete missing items
   (episodes, commitments with dates/due, hooks, beliefs, protagonist_facts) and targeted fixes.
3. Atomic 1-click apply (`apply_review_loss_audit`) back into the pending draft so the operator
   can review checkboxes before accepting into memory.
"""
from copy import deepcopy
import json
import re
import uuid

from ..connector.transport import extract_assistant_content
from ..memory.model import utc_now
from ..store import text_node
from ..world.calendar import clock_summary
from .two_step import _clean_game_date, _parse_json_reply, _resolve_actor_id

_DUE_HINT_RE = re.compile(
    r'\b(?:завтра|послезавтра|утром|вечером|днём|днем|ночью|к\s+полудню|'
    r'на\s+следующ\w*\s+дн\w*|через\s+\w+\s+дн\w*|'
    r'в\s+понедельник|во\s+вторник|в\s+среду|в\s+четверг|в\s+пятницу|в\s+субботу|в\s+воскресенье)\b',
    re.I,
)
_PRIVATE_PLACE_RE = re.compile(
    r'(?:покои|комнат\w*\s+(?:наставник|айден|байлет|эдельгард|клод|димитр)|кабинет|лаборатори|спальн|кель)',
    re.I,
)
_ALLOWED_PATCH_FIELDS = {
    'episode': {'text', 'date', 'game_date', 'known_by', 'visibility', 'important'},
    'commitment': {'text', 'date', 'game_date', 'due', 'deadline', 'promised_to', 'status'},
    'new_hook': {'title', 'text', 'target_ids', 'kind', 'created_day', 'expires_day'},
    'belief': {'text', 'belief_kind', 'evidence', 'available_from', 'game_date'},
    'protagonist_fact': {'title', 'truth', 'known_by', 'version_text', 'heard_by', 'date'},
}
_TARGET_LOC = {
    'episode': ('step1', 'episodes'),
    'commitment': ('step2', 'commitments'),
    'new_hook': ('step2', 'new_hooks'),
    'belief': ('step2', 'belief_updates'),
    'protagonist_fact': ('step2', 'protagonist_facts'),
}


def deterministic_review_checks(
    draft: dict,
    turns: list[dict],
    protagonist_id: str,
    current_date: str,
) -> list[dict]:
    """Run zero-cost structural checks over a review draft."""
    findings: list[dict] = []
    s1 = draft.get('step1') or {}
    s2 = draft.get('step2') or {}
    episodes = s1.get('episodes') or []
    commitments = s2.get('commitments') or []
    new_hooks = s2.get('new_hooks') or []
    beliefs = s2.get('belief_updates') or []
    pnotes = s1.get('participant_notes') or []

    # 1. Episodes missing date or marked public in private room
    ep_missing_date = [i for i, e in enumerate(episodes) if isinstance(e, dict) and not _clean_game_date(e.get('date') or e.get('game_date'))]
    if ep_missing_date:
        findings.append({
            'severity': 'warn',
            'code': 'episode_missing_date',
            'message': f'Эпизоды без игровой даты (индексы: {ep_missing_date}).',
        })
    for i, e in enumerate(episodes):
        if not isinstance(e, dict):
            continue
        if str(e.get('visibility') or '').lower() == 'public':
            kb_npcs = {a for a in (e.get('known_by') or []) if a and a != protagonist_id}
            place_str = ' '.join(str(t.get('place_key') or '') for t in turns)
            if len(kb_npcs) <= 3 and _PRIVATE_PLACE_RE.search(place_str):
                findings.append({
                    'severity': 'warn',
                    'code': 'private_room_public_ep',
                    'message': f'Эпизод #{i + 1} помечен как public, хотя сцена шла в закрытом помещении (≤3 NPC).',
                })

    # 2. Commitments missing date or due date on relative-time promises
    for i, cm in enumerate(commitments):
        if not isinstance(cm, dict):
            continue
        txt = str(cm.get('text') or '')
        status = str(cm.get('status') or 'open').lower()
        if not _clean_game_date(cm.get('date') or cm.get('game_date') or cm.get('created_day')):
            findings.append({
                'severity': 'warn',
                'code': 'commitment_missing_date',
                'message': f'Обязательство #{i + 1} без даты заключения: «{txt[:70]}».',
            })
        if status not in ('completed', 'played', 'cancelled', 'expired'):
            has_due = bool(_clean_game_date(cm.get('due') or cm.get('deadline') or cm.get('due_date')))
            if not has_due and _DUE_HINT_RE.search(txt):
                findings.append({
                    'severity': 'warn',
                    'code': 'commitment_missing_due',
                    'message': f'Обязательство #{i + 1} содержит временной ориентир, но не имеет срока (due): «{txt[:80]}».',
                })

    # 3. Hooks missing created_day
    hk_missing = [i for i, h in enumerate(new_hooks) if isinstance(h, dict) and not _clean_game_date(h.get('created_day') or h.get('date'))]
    if hk_missing:
        findings.append({
            'severity': 'warn',
            'code': 'hook_missing_date',
            'message': f'Новые поводы без даты created_day (индексы: {hk_missing}).',
        })

    # 4. Beliefs missing available_from
    bl_missing = [i for i, b in enumerate(beliefs) if isinstance(b, dict) and not _clean_game_date(b.get('available_from') or b.get('game_date'))]
    if bl_missing:
        findings.append({
            'severity': 'warn',
            'code': 'belief_missing_date',
            'message': f'Убеждения без даты available_from (индексы: {bl_missing}).',
        })

    # 5. Present NPCs with >= 2 turns not reflected in any episode known_by or participant_notes
    turn_counts: dict[str, int] = {}
    for t in turns:
        for a in (t.get('present_actors') or []):
            aid = str(a or '').strip()
            if aid and aid != protagonist_id:
                turn_counts[aid] = turn_counts.get(aid, 0) + 1
    seen_in_draft: set[str] = set()
    for e in episodes:
        if isinstance(e, dict):
            seen_in_draft.update(str(a) for a in (e.get('known_by') or []) if a)
    for pn in pnotes:
        if isinstance(pn, dict) and pn.get('actor_id'):
            seen_in_draft.add(str(pn['actor_id']))
    missing_npcs = sorted(aid for aid, cnt in turn_counts.items() if cnt >= 2 and aid not in seen_in_draft)
    if missing_npcs:
        findings.append({
            'severity': 'warn',
            'code': 'unaccounted_participants',
            'message': f'NPC были в сцене ≥2 ходов, но отсутствуют в эпизодах и заметках: {", ".join(missing_npcs)}.',
        })

    # 6. Existing warning flags on relationships / goals
    for u in (s2.get('relationship_updates') or []):
        if isinstance(u, dict) and u.get('warning'):
            findings.append({
                'severity': 'warn',
                'code': 'relationship_warning',
                'message': f"Предупреждение в отношении ({u.get('actor_id')}): {u['warning']}",
            })
    for g in (s2.get('goal_updates') or []):
        if isinstance(g, dict) and g.get('warning'):
            findings.append({
                'severity': 'warn',
                'code': 'goal_warning',
                'message': f"Предупреждение в цели ({g.get('actor_id')}): {g['warning']}",
            })

    return findings


def _load_draft_and_context(review, job_id: str) -> tuple[dict, dict, dict, dict, dict]:
    with review.pipeline.db_lock:
        row = review.db.execute(
            "SELECT status, output_node, input_node, commit_id FROM assistant_jobs "
            "WHERE id=? AND kind='scene_review_2step'",
            (job_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f'Черновик разбора {job_id!r} не найден.')
        status, out_node, in_node, commit_id = row
        if status != 'draft':
            raise RuntimeError(f'Черновик {job_id!r} уже в статусе {status!r} — аудит доступен только для draft.')
        draft = deepcopy(review.tree.get(text_node(out_node)) or {})
        snapshot = deepcopy(review.tree.get(text_node(in_node)) or {}) if in_node else {}
        state = review.view.state(commit_id) if commit_id is not None else {}
        cards = review.view.cards(commit_id) if commit_id is not None else {}
    return draft, snapshot, state, cards, {'commit_id': commit_id}


def _normalize_id_list(raw, cards: dict, sheets: dict, exclude_id: str = '') -> list[str]:
    if not isinstance(raw, list):
        return []
    out = []
    for x in raw:
        s = str(x or '').strip()
        if not s:
            continue
        rid = _resolve_actor_id(s, cards, sheets)
        if rid and rid != exclude_id and rid not in out:
            out.append(rid)
    return out


def _normalize_audit_output(
    raw_parsed: dict,
    draft: dict,
    cards: dict,
    sheets: dict,
    pid: str,
    draft_date: str,
) -> dict:
    def _fid(prefix: str) -> str:
        return f'{prefix}_{uuid.uuid4().hex[:8]}'

    missing_episodes = []
    for item in (raw_parsed.get('missing_episodes') or []):
        if not isinstance(item, dict) or not str(item.get('text') or '').strip():
            continue
        d = _clean_game_date(item.get('date') or item.get('game_date')) or draft_date
        vis = str(item.get('visibility') or 'restricted').strip().lower()
        if vis not in ('public', 'restricted', 'secret'):
            vis = 'restricted'
        missing_episodes.append({
            'finding_id': _fid('ep'),
            'applied': False,
            'text': str(item['text']).strip(),
            'known_by': _normalize_id_list(item.get('known_by'), cards, sheets),
            'visibility': vis,
            'important': bool(item.get('important', False)),
            'date': d,
            'game_date': d,
            'reason': str(item.get('reason') or '').strip(),
        })

    missing_commitments = []
    for item in (raw_parsed.get('missing_commitments') or []):
        if not isinstance(item, dict) or not str(item.get('text') or '').strip():
            continue
        d = _clean_game_date(item.get('date') or item.get('game_date') or item.get('created_day')) or draft_date
        due = _clean_game_date(item.get('due') or item.get('deadline') or item.get('due_date'))
        st_val = str(item.get('status') or 'open').strip().lower()
        if st_val not in ('open', 'completed', 'cancelled'):
            st_val = 'open'
        missing_commitments.append({
            'finding_id': _fid('cm'),
            'applied': False,
            'id': str(item.get('id') or '').strip(),
            'text': str(item['text']).strip(),
            'promised_to': _normalize_id_list(item.get('promised_to'), cards, sheets, exclude_id=pid),
            'status': st_val,
            'date': d,
            'game_date': d,
            'due': due,
            'deadline': due,
            'reason': str(item.get('reason') or '').strip(),
        })

    missing_hooks = []
    for item in (raw_parsed.get('missing_hooks') or []):
        if not isinstance(item, dict) or not str(item.get('text') or '').strip():
            continue
        aid = _resolve_actor_id(str(item.get('actor_id') or ''), cards, sheets)
        if not aid or aid == pid:
            continue
        cday = _clean_game_date(item.get('created_day') or item.get('date')) or draft_date
        eday = _clean_game_date(item.get('expires_day'))
        missing_hooks.append({
            'finding_id': _fid('hk'),
            'applied': False,
            'actor_id': aid,
            'target_ids': _normalize_id_list(item.get('target_ids'), cards, sheets),
            'title': str(item.get('title') or '').strip(),
            'text': str(item['text']).strip(),
            'kind': str(item.get('kind') or 'initiative').strip().lower(),
            'created_day': cday,
            'expires_day': eday,
            'reason': str(item.get('reason') or '').strip(),
        })

    missing_beliefs = []
    for item in (raw_parsed.get('missing_beliefs') or []):
        if not isinstance(item, dict) or not str(item.get('text') or '').strip():
            continue
        aid = _resolve_actor_id(str(item.get('actor_id') or ''), cards, sheets)
        if not aid or aid == pid:
            continue
        aday = _clean_game_date(item.get('available_from') or item.get('game_date') or item.get('date')) or draft_date
        missing_beliefs.append({
            'finding_id': _fid('bl'),
            'applied': False,
            'action': 'add',
            'actor_id': aid,
            'belief_kind': str(item.get('belief_kind') or 'fact').strip() or 'fact',
            'text': str(item['text']).strip(),
            'evidence': str(item.get('evidence') or '').strip(),
            'available_from': aday,
            'game_date': aday,
            'reason': str(item.get('reason') or '').strip(),
        })

    missing_pc_facts = []
    for item in (raw_parsed.get('missing_protagonist_facts') or []):
        if not isinstance(item, dict) or not (str(item.get('title') or '').strip() or str(item.get('truth') or '').strip()):
            continue
        pday = _clean_game_date(item.get('date') or item.get('game_date')) or draft_date
        missing_pc_facts.append({
            'finding_id': _fid('pf'),
            'applied': False,
            'id': str(item.get('id') or '').strip(),
            'title': str(item.get('title') or '').strip(),
            'truth': str(item.get('truth') or '').strip(),
            'known_by': _normalize_id_list(item.get('known_by'), cards, sheets, exclude_id=pid),
            'version_text': str(item.get('version_text') or '').strip(),
            'heard_by': _normalize_id_list(item.get('heard_by'), cards, sheets, exclude_id=pid),
            'date': pday,
            'reason': str(item.get('reason') or '').strip(),
        })

    fixes = []
    for item in (raw_parsed.get('fixes') or []):
        if not isinstance(item, dict):
            continue
        target = str(item.get('target') or '').strip().lower()
        if target not in _TARGET_LOC:
            continue
        s_key, arr_key = _TARGET_LOC[target]
        arr = (draft.get(s_key) or {}).get(arr_key) or []
        try:
            idx = int(item.get('index'))
        except (TypeError, ValueError):
            continue
        if not (0 <= idx < len(arr)):
            continue
        raw_patch = item.get('patch')
        if not isinstance(raw_patch, dict):
            continue
        allowed = _ALLOWED_PATCH_FIELDS[target]
        patch: dict = {}
        for k, v in raw_patch.items():
            if k not in allowed:
                continue
            if k in ('date', 'game_date', 'due', 'deadline', 'created_day', 'expires_day', 'available_from'):
                patch[k] = _clean_game_date(v)
            elif k in ('known_by', 'promised_to', 'target_ids', 'heard_by'):
                excl = pid if k in ('promised_to', 'heard_by') else ''
                patch[k] = _normalize_id_list(v, cards, sheets, exclude_id=excl)
            elif k == 'important':
                patch[k] = bool(v)
            else:
                patch[k] = str(v or '').strip()
        if not patch:
            continue
        fixes.append({
            'finding_id': _fid('fx'),
            'applied': False,
            'target': target,
            'index': idx,
            'issue': str(item.get('issue') or '').strip(),
            'patch': patch,
        })

    return {
        'missing_episodes': missing_episodes,
        'missing_commitments': missing_commitments,
        'missing_hooks': missing_hooks,
        'missing_beliefs': missing_beliefs,
        'missing_protagonist_facts': missing_pc_facts,
        'fixes': fixes,
    }


def run_review_loss_audit(review, job_id: str) -> dict:
    """Run deterministic + LLM Loss Auditor on a pending `scene_review_2step` draft."""
    draft, snapshot, state, cards, _meta = _load_draft_and_context(review, job_id)
    sheets = (state.get('characters') or {}).get('sheets') or {}
    pid = review.campaign.protagonist.id
    pname = review.campaign.protagonist.name
    turns = list(snapshot.get('turns') or [])
    draft_date = _clean_game_date(draft.get('current_date') or snapshot.get('current_date'))
    schedule_obj = (state.get('commitments') or {}).get('schedule') or {}
    week_anchor = schedule_obj.get('week') if isinstance(schedule_obj, dict) else None
    clk_info = clock_summary(draft_date, review.campaign.calendar, anchor=week_anchor) if draft_date else {}
    cur_weekday = str(clk_info.get('weekday') or clk_info.get('weekday_name') or '')

    det_warnings = deterministic_review_checks(draft, turns, pid, draft_date)

    # Scoped cast directory for involved / present actors
    cast_ids = {pid}
    for t in turns:
        cast_ids.update(str(a) for a in (t.get('present_actors') or []) if a)
    s1 = draft.get('step1') or {}
    s2 = draft.get('step2') or {}
    for e in (s1.get('episodes') or []):
        if isinstance(e, dict):
            cast_ids.update(str(a) for a in (e.get('known_by') or []) if a)
    for pn in (s1.get('participant_notes') or []):
        if isinstance(pn, dict) and pn.get('actor_id'):
            cast_ids.add(str(pn['actor_id']))
    cast_dir = {
        aid: str((cards.get(aid) or {}).get('name') or (sheets.get(aid) or {}).get('name') or aid)
        for aid in sorted(cast_ids) if aid
    }

    open_commitments = [
        {
            'id': cid_k,
            'text': str(c.get('text') or '')[:200],
            'date': _clean_game_date(c.get('date') or c.get('game_date') or c.get('created_day')),
            'due': _clean_game_date(c.get('due') or c.get('deadline')),
        }
        for cid_k, c in ((state.get('commitments') or {}).get('items') or {}).items()
        if isinstance(c, dict) and str(c.get('status') or 'open').lower() not in ('completed', 'played', 'cancelled', 'expired')
    ][:25]

    story_cap = 3500 if len(turns) <= 20 else 1800
    compact_turns = [
        {
            'seq': t.get('seq'),
            'game_date': _clean_game_date(t.get('game_date')) or draft_date,
            'place_key': str(t.get('place_key') or ''),
            'present_actors': list(t.get('present_actors') or []),
            'player_action': str(t.get('player_action') or '')[:900],
            'story': str(t.get('story') or '')[:story_cap],
        }
        for t in turns
    ]

    draft_summary = {
        'episodes': [
            {
                'idx': i,
                'date': e.get('date') or e.get('game_date') or '',
                'visibility': e.get('visibility') or '',
                'important': bool(e.get('important')),
                'known_by': list(e.get('known_by') or []),
                'text': str(e.get('text') or ''),
            }
            for i, e in enumerate(s1.get('episodes') or []) if isinstance(e, dict)
        ],
        'conflicts': s1.get('conflicts') or [],
        'hook_updates': s1.get('hook_updates') or [],
        'commitments': [
            {
                'idx': i,
                'id': c.get('id') or '',
                'status': c.get('status') or 'open',
                'date': c.get('date') or c.get('game_date') or '',
                'due': c.get('due') or c.get('deadline') or '',
                'promised_to': list(c.get('promised_to') or []),
                'text': str(c.get('text') or ''),
            }
            for i, c in enumerate(s2.get('commitments') or []) if isinstance(c, dict)
        ],
        'new_hooks': [
            {
                'idx': i,
                'actor_id': h.get('actor_id') or '',
                'target_ids': list(h.get('target_ids') or []),
                'title': h.get('title') or '',
                'text': str(h.get('text') or ''),
                'created_day': h.get('created_day') or '',
                'expires_day': h.get('expires_day') or '',
            }
            for i, h in enumerate(s2.get('new_hooks') or []) if isinstance(h, dict)
        ],
        'belief_updates': [
            {
                'idx': i,
                'actor_id': b.get('actor_id') or '',
                'action': b.get('action') or 'add',
                'available_from': b.get('available_from') or '',
                'text': str(b.get('text') or ''),
            }
            for i, b in enumerate(s2.get('belief_updates') or []) if isinstance(b, dict)
        ],
        'protagonist_facts': [
            {
                'idx': i,
                'title': f.get('title') or '',
                'truth': str(f.get('truth') or ''),
                'known_by': list(f.get('known_by') or []),
                'date': f.get('date') or '',
            }
            for i, f in enumerate(s2.get('protagonist_facts') or []) if isinstance(f, dict)
        ],
        'bond_updates': s2.get('bond_updates') or [],
        'life_updates': s2.get('life_updates') or [],
        'relationship_updates': [
            {'actor_id': r.get('actor_id'), 'why_changed': r.get('why_changed'), 'addition': r.get('addition')}
            for r in (s2.get('relationship_updates') or []) if isinstance(r, dict)
        ],
        'goal_updates': s2.get('goal_updates') or [],
        'rumors': s2.get('rumors') or [],
    }

    sys_prompt = (
        'Ты независимый Аудитор потерь, дат и эпистемики Разбора сцены RPG.\n'
        'Критически сверь исходные ходы `turns` с черновиком `draft_summary` и найди ТОЛЬКО реальные упущения '
        '(не выдумывай находки ради галочки: если черновик полон и точен — верни пустые списки и status="clean").\n'
        'Проверь:\n'
        '1. `missing_episodes` — пропущенные значимые события, яркие детали/шутки/предметы/повороты (особенно на стыке чанков).\n'
        '2. `missing_commitments` — пропущенные обещания/договоры ИЛИ выполненные `open_commitments`, которые забыли закрыть. '
        'ОБЯЗАТЕЛЬНО проставляй `date` (YYYY-MM-DD из ходов/`current_date`) и `due` (YYYY-MM-DD, если прозвучало «завтра», «послезавтра», «в субботу» и т.п. относительно `current_date`).\n'
        f'3. `missing_hooks` — пропущенные живые поводы NPC (СТРОГО `actor_id != "{pid}"`).\n'
        f'4. `missing_beliefs` — важные выводы или перемены мнений NPC (СТРОГО `actor_id != "{pid}"`).\n'
        f'5. `missing_protagonist_facts` — всплывшие факты/версии о {pname}, которых нет в черновике.\n'
        '6. `fixes` — точечные исправления к существующим пунктам черновика по их `idx`: пропущенный `due` или `date`, '
        'утечка/потеря свидетелей в `known_by` или `promised_to`, неверная `visibility`, потерянная ключевая деталь в `text`.\n'
        'Верни строго JSON:\n'
        '{\n'
        '  "status": "clean"|"warnings"|"critical",\n'
        '  "summary": str,\n'
        '  "missing_episodes": [{"text": str, "known_by": [str], "visibility": "public"|"restricted"|"secret", "important": bool, "date": "YYYY-MM-DD", "reason": str}],\n'
        '  "missing_commitments": [{"id": str, "text": str, "promised_to": [str], "status": "open"|"completed", "date": "YYYY-MM-DD", "due": "YYYY-MM-DD", "reason": str}],\n'
        '  "missing_hooks": [{"actor_id": str, "target_ids": [str], "title": str, "text": str, "kind": str, "created_day": "YYYY-MM-DD", "expires_day": "YYYY-MM-DD", "reason": str}],\n'
        '  "missing_beliefs": [{"actor_id": str, "text": str, "belief_kind": str, "evidence": str, "available_from": "YYYY-MM-DD", "reason": str}],\n'
        '  "missing_protagonist_facts": [{"id": str, "title": str, "truth": str, "known_by": [str], "version_text": str, "heard_by": [str], "date": "YYYY-MM-DD", "reason": str}],\n'
        '  "fixes": [{"target": "episode"|"commitment"|"new_hook"|"belief"|"protagonist_fact", "index": int, "issue": str, "patch": {}}]\n'
        '}'
    )
    payload = {
        'current_date': draft_date,
        'current_weekday': cur_weekday,
        'protagonist': {'id': pid, 'name': pname},
        'cast_directory': cast_dir,
        'open_commitments': open_commitments,
        'deterministic_warnings': [w['message'] for w in det_warnings],
        'turns': compact_turns,
        'draft_summary': draft_summary,
    }
    resp = review.pipeline.dispatch_llm(
        'review',
        {
            'messages': [
                {'role': 'system', 'content': sys_prompt},
                {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
            ],
            'temperature': 0.1,
        },
        purpose='Разбор сцены · Аудитор потерь',
    )
    parsed = _parse_json_reply(extract_assistant_content(resp))
    normalized = _normalize_audit_output(parsed, draft, cards, sheets, pid, draft_date)

    total_items = sum(len(v) for v in normalized.values())
    status = str(parsed.get('status') or 'clean').strip().lower()
    if status not in ('clean', 'warnings', 'critical'):
        status = 'warnings' if (total_items or det_warnings) else 'clean'
    if status == 'clean' and (total_items or det_warnings):
        status = 'warnings'

    audit_report = {
        'status': status,
        'summary': str(parsed.get('summary') or '').strip() or (
            'Существенных потерь и проблем с датами не обнаружено.'
            if status == 'clean' else
            f'Найдено предложений: {total_items}, структурных предупреждений: {len(det_warnings)}.'
        ),
        'audited_at': utc_now(),
        'deterministic_warnings': det_warnings,
        **normalized,
    }
    draft['loss_audit'] = audit_report
    return review.update_draft(job_id, draft)


def _apply_single_finding(draft: dict, category: str, entry: dict, added: dict[str, list[int]]) -> bool:
    if entry.get('applied'):
        return False
    s1 = draft.setdefault('step1', {})
    s2 = draft.setdefault('step2', {})

    if category == 'missing_episodes':
        arr = s1.setdefault('episodes', [])
        arr.append({
            'text': entry['text'],
            'known_by': list(entry.get('known_by') or []),
            'visibility': entry.get('visibility') or 'restricted',
            'important': bool(entry.get('important', False)),
            'date': entry.get('date') or '',
            'game_date': entry.get('game_date') or entry.get('date') or '',
        })
        added.setdefault('episodes', []).append(len(arr) - 1)
    elif category == 'missing_commitments':
        arr = s2.setdefault('commitments', [])
        due = entry.get('due') or entry.get('deadline') or ''
        rec = {
            'id': entry.get('id') or '',
            'text': entry['text'],
            'promised_to': list(entry.get('promised_to') or []),
            'status': entry.get('status') or 'open',
            'date': entry.get('date') or '',
            'game_date': entry.get('game_date') or entry.get('date') or '',
            'due': due,
            'deadline': due,
        }
        if not rec['id']:
            rec.pop('id', None)
        arr.append(rec)
        added.setdefault('commitments', []).append(len(arr) - 1)
    elif category == 'missing_hooks':
        arr = s2.setdefault('new_hooks', [])
        arr.append({
            'actor_id': entry['actor_id'],
            'target_ids': list(entry.get('target_ids') or []),
            'title': entry.get('title') or '',
            'text': entry['text'],
            'kind': entry.get('kind') or 'initiative',
            'created_day': entry.get('created_day') or '',
            'expires_day': entry.get('expires_day') or '',
        })
        added.setdefault('new_hooks', []).append(len(arr) - 1)
    elif category == 'missing_beliefs':
        arr = s2.setdefault('belief_updates', [])
        arr.append({
            'action': 'add',
            'actor_id': entry['actor_id'],
            'belief_kind': entry.get('belief_kind') or 'fact',
            'text': entry['text'],
            'evidence': entry.get('evidence') or '',
            'available_from': entry.get('available_from') or '',
            'game_date': entry.get('game_date') or entry.get('available_from') or '',
            'before_text': '',
        })
        added.setdefault('belief_updates', []).append(len(arr) - 1)
    elif category == 'missing_protagonist_facts':
        arr = s2.setdefault('protagonist_facts', [])
        arr.append({
            'id': entry.get('id') or '',
            'title': entry.get('title') or '',
            'truth': entry.get('truth') or '',
            'known_by': list(entry.get('known_by') or []),
            'version_text': entry.get('version_text') or '',
            'heard_by': list(entry.get('heard_by') or []),
            'date': entry.get('date') or '',
        })
        added.setdefault('protagonist_facts', []).append(len(arr) - 1)
    elif category == 'fixes':
        target = entry.get('target') or ''
        if target not in _TARGET_LOC:
            return False
        s_key, arr_key = _TARGET_LOC[target]
        arr = (draft.get(s_key) or {}).get(arr_key) or []
        idx = int(entry.get('index', -1))
        if not (0 <= idx < len(arr)) or not isinstance(arr[idx], dict):
            return False
        patch = entry.get('patch') or {}
        for k, v in patch.items():
            if k in _ALLOWED_PATCH_FIELDS[target]:
                arr[idx][k] = deepcopy(v)
        # Keep paired date keys in sync
        if 'due' in patch and 'deadline' not in patch:
            arr[idx]['deadline'] = patch['due']
        elif 'deadline' in patch and 'due' not in patch:
            arr[idx]['due'] = patch['deadline']
        if 'date' in patch and 'game_date' not in patch and target in ('episode', 'commitment'):
            arr[idx]['game_date'] = patch['date']
        elif 'game_date' in patch and 'date' not in patch and target in ('episode', 'commitment'):
            arr[idx]['date'] = patch['game_date']
    else:
        return False

    entry['applied'] = True
    return True


def apply_review_loss_audit(
    review,
    job_id: str,
    *,
    finding_id: str = '',
    apply_all: bool = False,
) -> tuple[dict, dict[str, list[int]]]:
    """Apply one or all pending findings from `draft['loss_audit']` into the draft."""
    draft, _snap, _state, _cards, _meta = _load_draft_and_context(review, job_id)
    audit = draft.get('loss_audit')
    if not isinstance(audit, dict):
        raise ValueError('Аудитор потерь ещё не запускался для этого черновика.')

    added: dict[str, list[int]] = {}
    changed = False
    categories = (
        'fixes',
        'missing_episodes',
        'missing_commitments',
        'missing_hooks',
        'missing_beliefs',
        'missing_protagonist_facts',
    )
    for cat in categories:
        for entry in (audit.get(cat) or []):
            if not isinstance(entry, dict):
                continue
            if apply_all or (finding_id and entry.get('finding_id') == finding_id):
                if _apply_single_finding(draft, cat, entry, added):
                    changed = True

    if not changed and not apply_all and finding_id:
        raise KeyError(f'Находка {finding_id!r} не найдена или уже применена.')

    updated = review.update_draft(job_id, draft)
    return updated, added
