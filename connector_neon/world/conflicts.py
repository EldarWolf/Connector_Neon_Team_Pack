"""Directed pairwise conflict & tension engine (`A ↔ B`) for Connector Neon.

Supports BOTH protagonist↔NPC and NPC↔NPC dynamics with 3 severity tiers:
- `tension`: coldness, bruised ego, or unresolved past wound (never suppresses hooks to 3rd parties;
  auto-cools after `TENSION_COOL_DAYS` without escalation).
- `rift`: genuine personal quarrel / fallout (suppresses casual hooks strictly between A and B;
  auto-cools after `RIFT_COOL_DAYS`).
- `hot`: active/explosive conflict (A and B may clash openly in front of the protagonist — sharp
  barbs, heated argument, throwing things — leaving the player free to intervene or watch).
"""
from copy import deepcopy
import uuid

from ..memory.model import utc_now
from .calendar import days_between

CONFLICT_SEVERITIES = frozenset({'tension', 'rift', 'hot'})
CONFLICT_STATUSES = frozenset({'active', 'cooling', 'resolved'})
TENSION_COOL_DAYS = 6
RIFT_COOL_DAYS = 10
SCENE_CONFLICT_LIMIT = 4


def normalize_conflict(cid: str, raw: dict, *, default_day: str = '') -> dict:
    rec = deepcopy(raw) if isinstance(raw, dict) else {}
    a = str(rec.get('actor_a') or rec.get('actor_id') or '').strip()
    b = str(rec.get('actor_b') or rec.get('target_id') or '').strip()
    sev = str(rec.get('severity') or 'tension').strip().lower()
    if sev not in CONFLICT_SEVERITIES:
        sev = 'tension'
    st = str(rec.get('status') or 'active').strip().lower()
    if st not in CONFLICT_STATUSES:
        st = 'active'
    opened = str(rec.get('opened_on') or default_day or '').strip()[:10]
    touched = str(rec.get('last_touched_on') or opened or default_day or '').strip()[:10]
    return {
        'id': str(rec.get('id') or cid),
        'actor_a': a,
        'actor_b': b,
        'severity': sev,
        'status': st,
        'persistent': rec.get('persistent') is True,
        'summary': str(rec.get('summary') or rec.get('text') or '').strip(),
        'trigger': str(rec.get('trigger') or '').strip(),
        'evidence': str(rec.get('evidence') or '').strip(),
        'opened_on': opened,
        'last_touched_on': touched,
        'updated_at': str(rec.get('updated_at') or utc_now()),
    }


def _cooling_info(conflict: dict, current_day: str, leap_years: bool) -> dict:
    st = str(conflict.get('status') or 'active').strip().lower()
    ref_day = str(conflict.get('last_touched_on') or conflict.get('opened_on') or '')[:10]
    age = days_between(ref_day, current_day[:10], leap_years=leap_years) if ref_day and current_day else None
    if age is not None and age < 0:
        age = None
    sev = str(conflict.get('severity') or 'tension').strip().lower()
    cool_after = TENSION_COOL_DAYS if sev == 'tension' else RIFT_COOL_DAYS
    if conflict.get('persistent') is True:
        cool_after = None
    auto = st == 'active' and cool_after is not None and age is not None and age >= cool_after
    return {'effective_status': 'cooling' if auto else st, 'auto_cooled': auto,
            'idle_days': age, 'cool_after_days': cool_after}


def effective_conflict_status(conflict: dict, *, current_day: str = '', leap_years: bool = True) -> str:
    """Compute effective status with time-based auto-cooling (never mutates stored record)."""
    return _cooling_info(conflict, current_day, leap_years)['effective_status']


def list_conflicts(state: dict, *, current_day: str = '', leap_years: bool = True) -> list[dict]:
    raw = (state.get('world_state') or {}).get('conflicts') or {}
    out: list[dict] = []
    if isinstance(raw, dict):
        for cid, rec in raw.items():
            if not isinstance(rec, dict):
                continue
            item = normalize_conflict(cid, rec)
            if not item['actor_a'] or not item['actor_b'] or item['actor_a'] == item['actor_b']:
                continue
            item.update(_cooling_info(item, current_day, leap_years))
            out.append(item)
    sev_order = {'hot': 0, 'rift': 1, 'tension': 2}
    st_order = {'active': 0, 'cooling': 1, 'resolved': 2}
    out.sort(key=lambda c: (st_order.get(c['effective_status'], 9), sev_order.get(c['severity'], 9),
                            c['idle_days'] if c['idle_days'] is not None else float('inf'), c['id']))
    return out


def save_conflict(state: dict, body: dict, *, current_day: str = '') -> dict:
    conflicts = state.setdefault('world_state', {}).setdefault('conflicts', {})
    a = str(body.get('actor_a') or '').strip()
    b = str(body.get('actor_b') or '').strip()
    if not a or not b or a == b:
        raise ValueError('Укажите двух разных участников конфликта (actor_a и actor_b).')
    cid = str(body.get('id') or '').strip()
    # Reuse existing open conflict for the same unordered pair if no explicit id given
    if not cid:
        pair = {a, b}
        for ex_id, ex in conflicts.items():
            if isinstance(ex, dict) and {str(ex.get('actor_a') or ''), str(ex.get('actor_b') or '')} == pair:
                if str(ex.get('status') or 'active') != 'resolved':
                    cid = ex_id
                    break
    if not cid:
        cid = f'cfl_{uuid.uuid4().hex[:8]}'
    prev = conflicts.get(cid) if isinstance(conflicts.get(cid), dict) else {}
    # Changing a timer setting is not an event in the relationship.
    touched = current_day
    if prev and 'persistent' in body:
        old = normalize_conflict(cid, prev)
        story_fields = ('actor_a', 'actor_b', 'severity', 'status', 'summary', 'trigger', 'evidence')
        if all(body.get(k, old[k]) == old[k] for k in story_fields):
            touched = old['last_touched_on']
    merged = {
        **prev,
        **body,
        'id': cid,
        'actor_a': a,
        'actor_b': b,
        'last_touched_on': str(body.get('last_touched_on') or touched or prev.get('last_touched_on') or '')[:10],
        'updated_at': utc_now(),
    }
    rec = normalize_conflict(cid, merged, default_day=current_day)
    conflicts[cid] = rec
    return rec


def delete_conflict(state: dict, conflict_id: str) -> bool:
    conflicts = (state.get('world_state') or {}).get('conflicts')
    if isinstance(conflicts, dict) and conflict_id in conflicts:
        del conflicts[conflict_id]
        return True
    return False


def conflicted_pairs_for_hooks(
    state: dict,
    *,
    protagonist_id: str = '',
    current_day: str = '',
    leap_years: bool = True,
) -> set[frozenset[str]]:
    """Return unordered pairs `{a, b}` whose casual hooks toward each other should be suppressed.

    Only active `rift` or `hot` pairwise conflicts suppress hooks strictly between that pair.
    Also preserves backward compatibility for legacy `belief_kind == 'conflict'` (scoped to `{actor, protagonist}`).
    """
    pairs: set[frozenset[str]] = set()
    for c in list_conflicts(state, current_day=current_day, leap_years=leap_years):
        if c['effective_status'] == 'active' and c['severity'] in ('rift', 'hot'):
            pairs.add(frozenset({c['actor_a'], c['actor_b']}))
    if protagonist_id:
        for aid, bm in (state.get('beliefs') or {}).items():
            if not isinstance(bm, dict):
                continue
            for rec in bm.values():
                if isinstance(rec, dict) and rec.get('status') in (None, 'active'):
                    if str(rec.get('belief_kind') or '').strip().lower() == 'conflict':
                        pairs.add(frozenset({aid, protagonist_id}))
                        break
    return pairs


def render_scene_conflicts(
    state: dict,
    *,
    present_actors: list[str],
    protagonist_id: str,
    protagonist_name: str,
    name_map: dict[str, str],
    current_day: str = '',
    leap_years: bool = True,
) -> list[str]:
    """Render active/cooling pairwise conflicts whose BOTH participants are present in this scene."""
    in_scene = set(present_actors) | ({protagonist_id} if protagonist_id else set())
    names = {**name_map}
    if protagonist_id:
        names[protagonist_id] = protagonist_name

    lines: list[str] = []
    for c in list_conflicts(state, current_day=current_day, leap_years=leap_years):
        if len(lines) >= SCENE_CONFLICT_LIMIT:
            break
        est = c['effective_status']
        if est == 'resolved':
            continue
        a, b = c['actor_a'], c['actor_b']
        if a not in in_scene or b not in in_scene:
            continue
        na = names.get(a, a)
        nb = names.get(b, b)
        trig = f' (триггер: {c["trigger"][:120]})' if c.get('trigger') else ''
        summary = c['summary'][:240]
        is_npc_pair = (a != protagonist_id and b != protagonist_id)
        if est == 'cooling':
            lines.append(f'- [Остывающее трение: {na} ↔ {nb}] {summary}{trig}. Осадок ещё помнят, но острота спала.')
        elif c['severity'] == 'hot':
            if is_npc_pair:
                lines.append(
                    f'- [ГОРЯЧИЙ КОНФЛИКТ NPC↔NPC: {na} ↔ {nb}] {summary}{trig}. '
                    f'НЕ сглаживай ради уюта: при искре они могут открыто сцепиться прямо на глазах {protagonist_name} '
                    f'(колкости, спор, резкие жесты), оставляя {protagonist_name} выбор — вмешаться или наблюдать.'
                )
            else:
                lines.append(
                    f'- [ГОРЯЧИЙ КОНФЛИКТ: {na} ↔ {nb}] {summary}{trig}. '
                    f'Острая конфронтация не улажена — никакой дежурной дружелюбности, напряжение слышно сразу.'
                )
        elif c['severity'] == 'rift':
            lines.append(
                f'- [Ссора / разрыв: {na} ↔ {nb}] {summary}{trig}. '
                f'Держи ощутимую дистанцию, обиду или колкость, пока конфликт не проговорён.'
            )
        else:
            lines.append(
                f'- [Трение: {na} ↔ {nb}] {summary}{trig}. '
                f'Затаённый холодок или острая тема; при подходящем слове может вспыхнуть колкостью или спором.'
            )
    return lines
