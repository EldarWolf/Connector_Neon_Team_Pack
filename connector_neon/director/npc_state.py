"""Two-layer NPC physical & current state tracker (`npc_state`).

Fixes Connector_Evo's state-loss bugs:
- Persistent layer (`clothing`, `condition`, `items`) SURVIVES room transitions until
  explicitly changed or a new day begins.
- Scene/room layer (`position`, `activity`, `interest`, `talk_to`) resets on room change;
  `interest` & `talk_to` persist for up to `INTEREST_TTL = 3` turns instead of expiring in 1 turn.
- Branch-bound corrector marks replay cleanly against active history hashes (Undo-safe),
  while manual panel overrides live separately and are never wiped by beat edits.
"""
from copy import deepcopy

PERSISTENT_FIELDS = ('clothing', 'condition', 'items')
ROOM_FIELDS = ('position', 'activity', 'interest', 'talk_to')
INTEREST_TTL = 3


def empty_actor_state() -> dict:
    return {
        'clothing': '',
        'condition': '',
        'items': '',
        'position': '',
        'activity': '',
        'interest': '',
        'talk_to': '',
        'interest_ttl': 0,
    }


def apply_npc_state_updates(
    current_states: dict[str, dict],
    updates: dict[str, dict],
    *,
    room_changed: bool = False,
    day_changed: bool = False,
    present_actors: list[str] | None = None,
) -> dict[str, dict]:
    """Advance `npc_state` one turn with strict two-layer persistence rules."""
    out: dict[str, dict] = {}
    for aid, st in (current_states or {}).items():
        rec = {**empty_actor_state(), **(deepcopy(st) if isinstance(st, dict) else {})}
        if day_changed:
            rec['clothing'] = ''
            rec['items'] = ''
        if room_changed:
            # Room-scoped fields reset, while clothing / condition / items SURVIVE!
            for f in ROOM_FIELDS:
                rec[f] = ''
            rec['interest_ttl'] = 0
        else:
            ttl = int(rec.get('interest_ttl') or 0)
            if ttl > 1:
                rec['interest_ttl'] = ttl - 1
            elif ttl == 1:
                rec['interest'] = ''
                rec['talk_to'] = ''
                rec['interest_ttl'] = 0
        out[aid] = rec

    for aid, patch in (updates or {}).items():
        if not isinstance(patch, dict):
            continue
        rec = out.setdefault(aid, empty_actor_state())
        for f in PERSISTENT_FIELDS + ROOM_FIELDS:
            if f in patch:
                val = patch[f]
                rec[f] = '' if val is None else str(val).strip()
        if patch.get('quote'):
            rec['quote'] = str(patch['quote']).strip()[:240]
        if patch.get('interest') or patch.get('talk_to'):
            rec['interest_ttl'] = INTEREST_TTL

    if present_actors is not None:
        # Keep persistent fields for absent actors, clear room fields if they left
        present_set = set(present_actors)
        for aid, rec in out.items():
            if aid not in present_set:
                for f in ROOM_FIELDS:
                    rec[f] = ''
                rec['interest_ttl'] = 0
    return out


def replay_npc_states(
    marks: list[dict],
    *,
    active_story_hashes: set[str] | None = None,
    manual_overrides: dict[str, dict] | None = None,
    present_actors: list[str] | None = None,
) -> dict[str, dict]:
    """Replay branch-bound corrector marks chronologically, then apply manual overrides."""
    state: dict[str, dict] = {}
    prev_place = ''
    prev_day = ''
    for mark in marks or []:
        if not isinstance(mark, dict):
            continue
        shash = mark.get('story_hash')
        if active_story_hashes is not None and shash and shash not in active_story_hashes:
            continue
        place = str(mark.get('place_key') or '')
        day = str(mark.get('day') or '')[:10]
        room_changed = bool(prev_place and place and place != prev_place)
        day_changed = bool(prev_day and day and day != prev_day)
        state = apply_npc_state_updates(
            state,
            mark.get('npc_state') or {},
            room_changed=room_changed,
            day_changed=day_changed,
        )
        if place:
            prev_place = place
        if day:
            prev_day = day

    if manual_overrides:
        state = apply_npc_state_updates(state, manual_overrides, present_actors=present_actors)
    elif present_actors is not None:
        state = apply_npc_state_updates(state, {}, present_actors=present_actors)
    return state


def render_npc_state_lines(npc_states: dict[str, dict], present_actors: list[str], name_map: dict[str, str]) -> list[str]:
    lines: list[str] = []
    for aid in present_actors:
        st = npc_states.get(aid)
        if not isinstance(st, dict):
            continue
        parts = []
        if st.get('position'):
            parts.append(f"где: {st['position']}")
        if st.get('clothing'):
            parts.append(f"одежда: {st['clothing']}")
        if st.get('condition'):
            parts.append(f"состояние: {st['condition']}")
        if st.get('items'):
            parts.append(f"при себе: {st['items']}")
        if st.get('activity'):
            parts.append(f"занят(а): {st['activity']}")
        if st.get('interest'):
            target = f" (к {name_map.get(st['talk_to'], st['talk_to'])})" if st.get('talk_to') else ''
            parts.append(f"интерес: {st['interest']}{target}")
        if parts:
            lines.append(f"- {name_map.get(aid, aid)}: " + '; '.join(parts))
    return lines
