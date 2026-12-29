"""Consolidated 9-entity memory model for Connector Neon.

Replaces the 27 overlapping subsystems of Connector_Evo with 9 crisp, non-overlapping domains:
1. characters   — sheets, baselines, relationships (single source), acquaintances, protagonist sheet
2. beliefs      — per-actor beliefs WITH guaranteed provenance preservation (fixes Evo's silent copy bug)
3. episodes     — branch-scoped relational events/revisions/retirements/links + arcs + recaps
4. knowledge    — unified facts & secrets with explicit `known_by` / `visibility` / `available_from`
5. commitments  — unified commitments, promises, boomerangs, deadlines/schedule
6. hooks        — NPC initiatives/sparks/habits/residue/supports with strict TTL/cooldown lifecycle
7. rumors       — world/faction rumors + reputation + world_clocks (decoupled from hardcoded carriers)
8. letters      — in-world correspondence with delivery & read status
9. world_state  — scenarios, storylines, threads, offscreen lives, signs, finds, absence, contract, ego
"""
from copy import deepcopy
from datetime import datetime, timezone

MEMORY_VERSION = 2
LORE_DEFAULTS = {
    'enabled': True, 'max_entries': 4, 'max_chars': 3200,
    'min_score': 0.34, 'use_llm_selector': False,
}


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def empty_memory_state(protagonist_id: str = 'player') -> dict:
    return {
        'schema_version': MEMORY_VERSION,
        'protagonist_id': protagonist_id,
        'scene': {
            'location': '',
            'clock': '',
            'present': [],
            'context_tags': [],
            'corrections': {},
        },
        # 1. Characters (dossiers, baselines, acquaintances, protagonist sheet)
        'characters': {
            'sheets': {},
            'baselines': {},
            'acquaintances': {},
            'protagonist_sheet': {},
        },
        # 2. Beliefs (keyed by actor_id -> {belief_id: record_with_provenance})
        'beliefs': {},
        # 3. Episodes metadata (relational events live in memory_events; recaps/arcs metadata here)
        'episodes': {
            'scene_recaps': [],
            'arcs': {},
        },
        # 4. Knowledge & secrets (unified facts with explicit known_by & visibility)
        'knowledge': {
            'items': {},
            'current_facts': [],
        },
        # 5. Commitments, promises, boomerangs, schedule
        'commitments': {
            'items': {},
            'schedule': {},
        },
        # 6. Hooks / NPC initiatives with strict lifecycle (active/touched/resolved/expired/suppressed)
        'hooks': {},
        # 7. World rumors, reputation, world clocks (carrier-agnostic!)
        'rumors': {
            'items': {},
            'reputation': {},
            'world_clocks': {},
        },
        # 8. Letters
        'letters': {},
        # 9. World state (scenarios, storylines, threads, offscreen lives, signs, finds, absence, contract, ego)
        'world_state': {
            'lore': {'settings': LORE_DEFAULTS.copy(), 'items': {}},
            'keepsakes': {},
            'scenarios': {},
            'storylines': {},
            'threads': {},
            'offscreen': [],
            'lives': {},
            'signs': {},
            'finds': {},
            'absence': {},
            'contract': {},
            'ego': {},
        },
        # Review & operator tracking (bounded!)
        'review_meta': {
            'accepted_calls': [],
            'undo_calls': [],
        },
    }


def normalize_memory_state(state: dict | None, *, protagonist_id: str = 'player') -> dict:
    """Ensure all 9 canonical top-level keys exist without mutating the input."""
    base = empty_memory_state(protagonist_id=protagonist_id)
    if not isinstance(state, dict):
        return base
    out = deepcopy(state)
    out['schema_version'] = MEMORY_VERSION
    out.setdefault('protagonist_id', protagonist_id)
    for key, default_val in base.items():
        if key not in out or out[key] is None:
            out[key] = deepcopy(default_val)
        elif isinstance(default_val, dict) and isinstance(out[key], dict):
            for sub_key, sub_val in default_val.items():
                if sub_key not in out[key] or out[key][sub_key] is None:
                    out[key][sub_key] = deepcopy(sub_val)
    return out


def apply_belief_update(
    state: dict,
    actor_id: str,
    belief_id: str,
    record: dict,
    *,
    provenance: dict | None = None,
) -> dict:
    """Insert or update an actor's belief while GUARANTEED preserving provenance.

    Fixes Connector_Evo's silent bug in `review/jobs.py:739-742` where `_apply_sheet_update()`
    stored a shallow copy and returned the original dict, causing caller-attached provenance
    fields (`available_from`, `origin`, `job_id`, `evidence`, `source_calls`, etc.) to be lost.
    """
    beliefs_root = state.setdefault('beliefs', {})
    actor_beliefs = beliefs_root.setdefault(actor_id, {})
    previous = actor_beliefs.get(belief_id)

    stored = deepcopy(record)
    stored['id'] = belief_id
    stored.setdefault('status', 'active')
    stored.setdefault('belief_kind', 'fact')
    if provenance:
        for key in (
            'available_from',
            'game_date',
            'created_day',
            'updated_day',
            'origin',
            'job_id',
            'evidence',
            'source_calls',
            'change_reason',
        ):
            if key in provenance and provenance[key] is not None:
                stored[key] = deepcopy(provenance[key])
    if not stored.get('available_from') and (stored.get('game_date') or stored.get('updated_day')):
        stored['available_from'] = str(stored.get('game_date') or stored.get('updated_day') or '')[:10]
    if previous is not None:
        prev_created = str(previous.get('created_day') or previous.get('game_date') or previous.get('available_from') or '').strip()[:10]
        if prev_created:
            stored['created_day'] = prev_created
        if 'previous_revision' not in stored:
            stored['previous_revision'] = {
                'text': previous.get('text', ''),
                'status': previous.get('status', 'active'),
                'updated_at': previous.get('updated_at', ''),
            }
    elif not stored.get('created_day'):
        cday = str(stored.get('game_date') or stored.get('available_from') or stored.get('updated_day') or '').strip()[:10]
        if cday:
            stored['created_day'] = cday
    stored['updated_at'] = utc_now()
    actor_beliefs[belief_id] = stored
    return stored
