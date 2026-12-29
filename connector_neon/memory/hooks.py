"""Strict lifecycle engine for NPC hooks / initiatives.

Directly solves the "Monica's tea & honey 3 times in one day" failure mode from Connector_Evo:
- Every hook has an explicit status: active | touched | resolved | expired | suppressed.
- Touching a hook increments `touch_count`, sets turn & day cooldowns, and auto-expires once
  `touch_count >= max_touches` unless explicitly renewed.
- Context appropriateness check blocks casual/domestic hooks during formal/hostile/urgent scenes
  (e.g. a lecture, combat, or right after an argument with that NPC).
- Conflict suppression automatically cools down / suppresses an NPC's casual hooks when an
  unresolved conflict with that NPC is active.
"""
from copy import deepcopy
from datetime import datetime, timezone

HOOK_STATUSES = frozenset({'active', 'touched', 'resolved', 'expired', 'suppressed'})
DEFAULT_COOLDOWN_TURNS = 6
DEFAULT_COOLDOWN_DAYS = 1
DEFAULT_MAX_TOUCHES = 2


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def normalize_hook(hook_id: str, raw: dict, *, current_day: str = '') -> dict:
    hook = deepcopy(raw) if isinstance(raw, dict) else {}
    hook['id'] = str(hook.get('id') or hook_id)
    hook['actor_id'] = str(hook.get('actor_id') or hook.get('character_id') or hook.get('who') or '').strip()
    kind = str(hook.get('kind') or ('residue' if str(hook_id).startswith('residue:') else 'initiative')).strip().lower()
    raw_title = str(hook.get('title') or hook.get('topic') or '').strip()
    if not raw_title and kind == 'residue' and hook['actor_id']:
        toward = str(hook.get('toward') or '').strip()
        raw_title = f'Осадок: {hook["actor_id"]} → {toward}' if toward else f'Осадок: {hook["actor_id"]}'
    hook['title'] = raw_title
    raw_text = str(hook.get('text') or hook.get('intent') or hook.get('prompt') or hook.get('reason') or '').strip()
    if not raw_text and hook.get('what'):
        parts = [str(hook.get('what') or '').strip(), str(hook.get('how') or '').strip()]
        raw_text = ' '.join(p for p in parts if p)
    hook['text'] = raw_text
    status = str(hook.get('status') or 'active').strip().lower()
    if status not in HOOK_STATUSES:
        status = 'active'
    hook['status'] = status
    hook['kind'] = kind
    hook['priority'] = int(hook.get('priority', 1) or 1)
    hook['touch_count'] = int(hook.get('touch_count', 0) or 0)
    hook['max_touches'] = max(1, int(hook.get('max_touches', DEFAULT_MAX_TOUCHES) or DEFAULT_MAX_TOUCHES))
    hook['cooldown_turns'] = max(0, int(hook.get('cooldown_turns', DEFAULT_COOLDOWN_TURNS) or 0))
    hook['cooldown_days'] = max(0, int(hook.get('cooldown_days', DEFAULT_COOLDOWN_DAYS) or 0))
    hook['last_touched_turn'] = hook.get('last_touched_turn')
    hook['last_touched_day'] = str(hook.get('last_touched_day') or '')
    hook['expires_day'] = str(hook.get('expires_day') or '')
    day_clean = str(current_day or '').strip()[:10]
    hook['created_day'] = str(
        hook.get('created_day') or hook.get('game_date') or hook.get('date') or day_clean or ''
    ).strip()[:10]
    hook['updated_day'] = str(
        hook.get('updated_day') or day_clean or hook['created_day'] or ''
    ).strip()[:10]
    hook['context_tags'] = [str(x).strip().lower() for x in (hook.get('context_tags') or []) if str(x).strip()]
    hook['blocked_contexts'] = [
        str(x).strip().lower() for x in (hook.get('blocked_contexts') or ['combat', 'lecture', 'formal', 'crisis'])
        if str(x).strip()
    ]
    hook['suppressed_reason'] = str(hook.get('suppressed_reason') or '')
    hook['updated_at'] = str(hook.get('updated_at') or _utc_now())
    return hook


def is_hook_eligible(
    hook: dict,
    *,
    present_actors: set[str] | list[str],
    turn_seq: int,
    current_day: str = '',
    scene_tags: set[str] | list[str] = (),
    conflicted_actors: set[str] | list[str] = (),
    conflicted_pairs: set[frozenset[str]] | None = None,
    protagonist_id: str = '',
) -> tuple[bool, str]:
    """Return (eligible, reason_code) for offering a hook in the current scene turn."""
    h = normalize_hook(hook.get('id', ''), hook)
    if h['status'] not in ('active', 'touched'):
        return False, f"status:{h['status']}"
    present_set = set(present_actors)
    if not h['actor_id'] or h['actor_id'] not in present_set:
        return False, 'actor_absent'
    # If hook targets specific NPC(s) (not the protagonist), require at least one target NPC to be present
    raw_targets = [str(t).strip() for t in (hook.get('target_ids') or []) if str(t).strip()]
    if raw_targets and (not protagonist_id or protagonist_id not in raw_targets):
        if not any(t in present_set and t != h['actor_id'] for t in raw_targets):
            return False, 'target_absent'
    if h['touch_count'] >= h['max_touches']:
        return False, 'max_touches_reached'
    if h['expires_day'] and current_day and current_day > h['expires_day']:
        return False, 'expired_by_day'

    # Cooldown by turn count
    if h['last_touched_turn'] is not None and h['cooldown_turns'] > 0:
        if (turn_seq - int(h['last_touched_turn'])) < h['cooldown_turns']:
            return False, 'turn_cooldown'

    # Cooldown by in-game day (e.g. don't offer tea & honey again on the same day!)
    if h['last_touched_day'] and current_day and h['cooldown_days'] > 0:
        if current_day <= h['last_touched_day']:
            return False, 'same_day_cooldown'

    # Scene appropriateness check (e.g. don't interrupt a lecture or combat with casual tea)
    active_tags = {str(t).strip().lower() for t in scene_tags if str(t).strip()}
    if active_tags and h['kind'] not in ('urgent', 'crisis'):
        blocked = active_tags.intersection(h['blocked_contexts'])
        if blocked:
            return False, f"blocked_context:{sorted(blocked)[0]}"

    # Active interpersonal conflict blocks casual hooks ONLY toward the conflicted partner(s)!
    if h['kind'] not in ('conflict', 'apology', 'urgent'):
        if conflicted_pairs is not None:
            effective_targets = raw_targets if raw_targets else ([protagonist_id] if protagonist_id else [])
            if effective_targets and all(frozenset({h['actor_id'], t}) in conflicted_pairs for t in effective_targets):
                return False, 'actor_in_conflict'
        elif h['actor_id'] in set(conflicted_actors):
            return False, 'actor_in_conflict'

    return True, 'eligible'


def touch_hook(hook: dict, *, turn_seq: int, current_day: str = '') -> dict:
    """Record that a hook was surfaced or played in a turn."""
    h = normalize_hook(hook.get('id', ''), hook)
    h['touch_count'] += 1
    h['last_touched_turn'] = int(turn_seq)
    if current_day:
        h['last_touched_day'] = current_day
    h['status'] = 'expired' if h['touch_count'] >= h['max_touches'] else 'touched'
    h['updated_at'] = _utc_now()
    return h


def resolve_hook(hook: dict, *, reason: str = 'played') -> dict:
    """Permanently close a hook once it has been played out or resolved."""
    h = normalize_hook(hook.get('id', ''), hook)
    h['status'] = 'resolved'
    h['suppressed_reason'] = reason
    h['updated_at'] = _utc_now()
    return h


def suppress_hook(hook: dict, *, reason: str = 'conflict') -> dict:
    """Suppress a hook (e.g., after an argument makes a casual invite inappropriate)."""
    h = normalize_hook(hook.get('id', ''), hook)
    h['status'] = 'suppressed'
    h['suppressed_reason'] = reason
    h['updated_at'] = _utc_now()
    return h


def expire_stale_hooks(hooks: dict[str, dict], *, current_day: str) -> dict[str, dict]:
    """Mark hooks past their `expires_day` as expired."""
    updated = {}
    for hook_id, raw in hooks.items():
        h = normalize_hook(hook_id, raw)
        if h['status'] in ('active', 'touched') and h['expires_day'] and current_day and current_day > h['expires_day']:
            h['status'] = 'expired'
            h['updated_at'] = _utc_now()
        updated[hook_id] = h
    return updated
