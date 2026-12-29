"""Living World helpers: NPC-to-NPC bonds, contacts, circle reputation, lives, offscreen threads/finds, and secret clues."""
import uuid

from ..memory.model import utc_now


def list_bonds(state: dict) -> list[dict]:
    chars = state.get('characters') or {}
    out: list[dict] = []
    seen_ids: set[str] = set()
    raw = chars.get('bonds') or {}
    items = [{**v, 'id': k} for k, v in raw.items() if isinstance(v, dict)] if isinstance(raw, dict) else (list(raw) if isinstance(raw, list) else [])
    for v in items:
        if not isinstance(v, dict):
            continue
        bid = str(v.get('id') or '')
        if bid:
            seen_ids.add(bid)
        out.append({
            **v,
            'actor_a': str(v.get('actor_a') or v.get('from') or v.get('from_id') or ''),
            'actor_b': str(v.get('actor_b') or v.get('to') or v.get('to_id') or ''),
            'summary': str(v.get('summary') or v.get('text') or ''),
        })
    legacy = chars.get('legacy_relationships') or []
    if isinstance(legacy, list):
        for v in legacy:
            if not isinstance(v, dict):
                continue
            bid = str(v.get('id') or '')
            if bid and bid in seen_ids:
                continue
            a = str(v.get('from_id') or v.get('actor_a') or '')
            b = str(v.get('to_id') or v.get('actor_b') or '')
            txt = str(v.get('text') or v.get('summary') or '').strip()
            if a and b and txt:
                out.append({**v, 'id': bid or f'leg_{a}_{b}', 'actor_a': a, 'actor_b': b, 'summary': txt})
    return out


def _clip(text: str, limit: int) -> str:
    s = str(text or '').strip()
    if len(s) <= limit:
        return s
    head = s[:limit].rstrip()
    min_pos = int(limit * 0.55)
    best = max((head.rfind(ch) for ch in ('.', '!', '?', '…')), default=-1)
    if best >= min_pos:
        return head[:best + 1].strip()
    sp = head.rfind(' ')
    return (head[:sp].rstrip(' ,;:-—') + '…') if sp >= min_pos else (head + '…')


def render_scene_bonds(state: dict, present_actors: list[str]) -> list[str]:
    present_set = set(present_actors)
    lines: list[str] = []
    seen_pairs: set[tuple[str, str]] = set()
    # 1. Explicit per-character sheet.relationships between present NPCs (richest source!)
    sheets = (state.get('characters') or {}).get('sheets') or {}
    for a in present_actors:
        sh = sheets.get(a)
        if not isinstance(sh, dict):
            continue
        rels = sh.get('relationships')
        if not isinstance(rels, dict):
            continue
        for c in present_actors:
            if c == a or c not in rels:
                continue
            val = rels[c]
            txt = str(val.get('text') or val.get('summary') or '').strip() if isinstance(val, dict) else (val.strip() if isinstance(val, str) else '')
            if txt:
                seen_pairs.add((a, c))
                lines.append(f'- {a} → {c}: {_clip(txt, 700)}')
    # 2. Dedicated bonds & migrated legacy_relationships between present NPCs
    for b in list_bonds(state):
        a = str(b.get('actor_a') or b.get('from') or '')
        c = str(b.get('actor_b') or b.get('to') or '')
        if a in present_set and c in present_set and a != c and (a, c) not in seen_pairs:
            summary = str(b.get('summary') or b.get('text') or '').strip()
            if summary:
                seen_pairs.add((a, c))
                lines.append(f'- {a} ↔ {c}: {_clip(summary, 600)}')
    return lines[:10]


def list_reputation_circles(state: dict) -> list[dict]:
    raw = (state.get('rumors') or {}).get('reputation') or {}
    if isinstance(raw, dict) and isinstance(raw.get('circles'), dict):
        raw = raw['circles']
    elif isinstance(raw, dict) and isinstance(raw.get('items'), dict):
        raw = raw['items']
    out = []
    if isinstance(raw, dict):
        for cid, rec in raw.items():
            if isinstance(rec, dict):
                tone = rec.get('tone')
                tone_lbl = f'тон {tone:+d}' if isinstance(tone, (int, float)) else ''
                out.append({
                    'id': cid,
                    'title': str(rec.get('label') or rec.get('title') or rec.get('name') or cid),
                    'standing': str(rec.get('standing') or rec.get('level') or tone_lbl or ''),
                    'text': str(rec.get('text') or rec.get('notes') or rec.get('summary') or ''),
                    'members': list(rec.get('members') or rec.get('who') or rec.get('groups') or []),
                })
    return out


def render_reputation_lines(state: dict, protagonist_name: str) -> list[str]:
    lines = []
    for c in list_reputation_circles(state):
        body = c['text'] or c['standing']
        if body:
            lines.append(f"- {c['title']}: {_clip(body, 600)}")
    return lines[:5]


def list_contacts_for_actor(state: dict, actor_id: str) -> list[dict]:
    acq = (state.get('characters') or {}).get('acquaintances') or {}
    by_other: dict[str, dict] = {}
    if isinstance(acq, dict):
        for key, val in acq.items():
            if isinstance(val, dict):
                a = str(val.get('a') or val.get('from') or val.get('observer') or '')
                b = str(val.get('b') or val.get('to') or val.get('person') or '')
                if not a and ':' in key:
                    parts = key.split(':', 1)
                    a, b = parts[0], parts[1]
                if actor_id in (a, b) and a and b and a != b:
                    other = b if a == actor_id else a
                    facet = str(val.get('facet') or '')
                    note = str(val.get('note') or val.get('summary') or val.get('how') or '')
                    if not note and facet:
                        dt = str(val.get('date') or '')
                        note = f'{facet}: {val.get("value") or ""}' + (f' ({dt})' if dt else '')
                    prev = by_other.get(other)
                    if prev is None:
                        by_other[other] = {
                            'key': key,
                            'other': other,
                            'status': str(val.get('status') or facet or 'known'),
                            'note': note,
                        }
                    elif note and note not in prev['note'] and len(prev['note']) < 160:
                        prev['note'] = (prev['note'] + '; ' + note).strip('; ')
    return list(by_other.values())


def list_lives(state: dict) -> list[dict]:
    raw = (state.get('world_state') or {}).get('lives') or {}
    out = []
    if isinstance(raw, dict):
        for aid, rec in raw.items():
            if isinstance(rec, dict):
                out.append({
                    'actor_id': str(rec.get('actor_id') or rec.get('who') or aid),
                    'current_focus': str(rec.get('current_focus') or rec.get('now') or rec.get('text') or rec.get('goal') or rec.get('line') or ''),
                    'status': str(rec.get('status') or 'active'),
                    'notes': str(rec.get('notes') or rec.get('next') or rec.get('details') or rec.get('why') or ''),
                })
            elif isinstance(rec, str) and rec.strip():
                out.append({'actor_id': aid, 'current_focus': rec.strip(), 'status': 'active', 'notes': ''})
    return out


def list_offscreen_bundle(state: dict) -> dict:
    ws = state.get('world_state') or {}
    threads_raw = ws.get('threads') or {}
    threads = [
        {**v, 'id': k} for k, v in threads_raw.items() if isinstance(v, dict)
    ] if isinstance(threads_raw, dict) else []

    finds_raw = ws.get('finds') or {}
    finds = [
        {**v, 'id': k} for k, v in finds_raw.items() if isinstance(v, dict)
    ] if isinstance(finds_raw, dict) else []

    happenings = list(ws.get('offscreen') or [])
    return {'happenings': happenings[-40:], 'threads': threads, 'finds': finds}


def render_offscreen_for_scene(state: dict, present_actors: list[str], place_key: str) -> list[str]:
    """Surface relevant offscreen happenings (for present NPCs) and unfound clues in the current location."""
    ws = state.get('world_state') or {}
    present_set = set(present_actors)
    place_low = str(place_key or '').lower()
    place_leaf = place_low.split('->')[-1].strip() if '->' in place_low else place_low.strip()
    lines: list[str] = []

    # 1. Recent offscreen happenings involving any present NPC (protagonist didn't witness them!)
    haps = [h for h in (ws.get('offscreen') or []) if isinstance(h, dict) and str(h.get('status') or 'active') == 'active']
    matched_haps = []
    for h in reversed(haps):
        actors = set(h.get('actors') or [])
        if h.get('actor_id'):
            actors.add(str(h['actor_id']))
        if actors & present_set:
            matched_haps.append(h)
        if len(matched_haps) >= 4:
            break
    for h in matched_haps:
        title = str(h.get('title') or '').strip()
        txt = _clip(str(h.get('text') or ''), 360)
        trace = str(h.get('visible_trace') or '').strip()
        extra = f' (видимый след: {_clip(trace, 160)})' if trace else ''
        lines.append(f'- [За кадром — игрок НЕ видел, но участники знают] {title + ": " if title else ""}{txt}{extra}')

    # 2. Unfound finds located in the current place
    finds_raw = ws.get('finds') or {}
    if isinstance(finds_raw, dict) and place_leaf:
        for f in finds_raw.values():
            if not isinstance(f, dict) or f.get('found') or str(f.get('status') or 'active') != 'active':
                continue
            floc = str(f.get('location') or '').strip().lower()
            if floc and (floc in place_low or place_leaf in floc):
                title = str(f.get('title') or '').strip()
                txt = _clip(str(f.get('text') or f.get('description') or ''), 300)
                lines.append(f'- [Находка в этой локации] {title + ": " if title else ""}{txt}')
    return lines[:6]


def toggle_secret_clue(state: dict, secret_id: str, clue_id: str, *, found: bool, day: str = '') -> dict:
    items = (state.get('knowledge') or {}).get('items') or {}
    sec = items.get(secret_id)
    if not isinstance(sec, dict):
        raise KeyError(f'Secret {secret_id!r} not found.')
    clues = list(sec.get('clues') or [])
    matched = None
    for c in clues:
        if isinstance(c, dict) and str(c.get('id')) == clue_id:
            c['found_on'] = (day or utc_now()[:10]) if found else ''
            c['found'] = bool(found)
            matched = c
            break
    if matched is None:
        raise KeyError(f'Clue {clue_id!r} not found in secret {secret_id!r}.')
    sec['clues'] = clues
    sec['updated_at'] = utc_now()
    return sec


def save_bond(state: dict, body: dict, *, current_day: str = '') -> dict:
    bonds = state.setdefault('characters', {}).setdefault('bonds', {})
    a = str(body.get('actor_a') or '').strip()
    b = str(body.get('actor_b') or '').strip()
    bid = str(body.get('id') or f'bond_{min(a, b)}_{max(a, b)}').strip()
    prev = bonds.get(bid) or {}
    day = str(
        body.get('game_date') or body.get('date') or current_day
        or (state.get('scene') or {}).get('clock') or ''
    ).strip()[:10]
    rec = {
        **prev,
        'id': bid,
        'actor_a': a,
        'actor_b': b,
        'summary': str(body.get('summary') or '').strip(),
        'tone': str(body.get('tone') or 'neutral').strip(),
        'created_day': str(prev.get('created_day') or day),
        'game_date': day or str(prev.get('game_date') or ''),
        'updated_day': day or str(prev.get('updated_day') or ''),
        'updated_at': utc_now(),
    }
    bonds[bid] = rec
    return rec


def save_reputation(state: dict, body: dict) -> dict:
    rep = state.setdefault('rumors', {}).setdefault('reputation', {})
    target = rep.setdefault('circles', {}) if 'circles' in rep and isinstance(rep['circles'], dict) else rep
    cid = str(body.get('id') or f'rep_{uuid.uuid4().hex[:8]}').strip()
    rec = {
        **(target.get(cid) or {}),
        'id': cid,
        'title': str(body.get('title') or cid).strip(),
        'standing': str(body.get('standing') or '').strip(),
        'text': str(body.get('text') or '').strip(),
        'members': [str(x).strip() for x in (body.get('members') or []) if str(x).strip()],
        'updated_at': utc_now(),
    }
    target[cid] = rec
    return rec
