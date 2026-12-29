"""Living Quests («Доска дела и канон расследований») for Connector Neon.

Provides an open-ended multi-turn quest entity separate from rigid `story_graph` nodes:
- Tracks canonical established facts (`known_facts`) with per-fact `known_by` epistemics
  (defaulting to `party_actors`) so the LLM never forgets or contradicts its own improvised facts.
- Strictly isolates `gm_truth`, `gm_next_move`, and untriggered `hidden_clues` from the Writer,
  `arbiter_block`, and `trace['quests']`.
- Triggers hidden clues only on manual `armed_now` or explicit place/actor/keyword matches
  (strict AND when both place and actor triggers are configured; empty triggers never auto-fire).
- Supports Director full GM view, Review Step 2 updates (with blind-spoiler protection),
  deterministic Day Tick notices, graph migration, closing to Memory Events, and opt-in LLM tools.
"""
from __future__ import annotations

from copy import deepcopy
import json
import re
import uuid

from ..memory.model import utc_now
from .calendar import days_between, render_calendar_months_rule

QUEST_KINDS = ('investigation', 'arc', 'mission', 'personal', 'politics')
QUEST_KIND_LABELS = {
    'investigation': 'расследование',
    'arc': 'арка',
    'mission': 'миссия',
    'personal': 'личное',
    'politics': 'политика',
}
QUEST_STATUSES = ('active', 'paused', 'completed', 'failed', 'abandoned')
LEAD_STATUSES = ('open', 'closed', 'dead_end')

_WORD_RE = re.compile(r'[a-zа-яё0-9]{3,}', re.I)
_STOP_WORDS = frozenset({
    'это', 'как', 'что', 'или', 'для', 'при', 'под', 'над', 'без', 'про', 'через',
    'где', 'кто', 'его', 'её', 'их', 'они', 'она', 'он', 'так', 'уже', 'ещё',
    'дело', 'след', 'путь', 'глав', 'част', 'пока', 'толь', 'быть', 'есть',
})


def _fold(text: str) -> str:
    return re.sub(r'\s+', ' ', str(text or '').strip().lower().replace('ё', 'е'))


def _clean_date(val) -> str:
    s = str(val or '').strip()[:10]
    return s if re.fullmatch(r'\d{4}-\d{2}-\d{2}', s) else ''


def _str_list(val) -> list[str]:
    if isinstance(val, str):
        raw = [x.strip() for x in val.replace('\n', ',').split(',')]
    elif isinstance(val, (list, tuple, set)):
        raw = [str(x).strip() for x in val]
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _tokens(text: str) -> set[str]:
    out = set()
    for m in _WORD_RE.finditer(_fold(text)):
        w = m.group(0)
        if w in _STOP_WORDS:
            continue
        out.add(w[:5] if len(w) >= 5 else w)
    return out


def _keyword_in_text(keywords: list[str], haystack_folded: str, haystack_tokens: set[str]) -> bool:
    if not keywords or not haystack_folded:
        return False
    for kw in keywords:
        fk = _fold(kw)
        if not fk:
            continue
        if len(fk) >= 4 and fk in haystack_folded:
            return True
        if ' ' in fk:
            parts = _tokens(fk)
            if parts and parts.issubset(haystack_tokens):
                return True
        else:
            stem = fk[:5] if len(fk) >= 5 else fk
            if stem and stem in haystack_tokens:
                return True
    return False


def _place_matches(trigger_places: list[str], place_key: str) -> bool:
    if not trigger_places or not place_key:
        return False
    fp = _fold(place_key)
    for tp in trigger_places:
        ftp = _fold(tp)
        if ftp and ftp in fp:
            return True
    return False


def _clip(text: str, limit: int) -> str:
    s = str(text or '').strip()
    if len(s) <= limit:
        return s
    head = s[:limit].rstrip()
    min_pos = int(limit * 0.55)
    for ch in ('.', '!', '?', '…'):
        pos = head.rfind(ch)
        if pos >= min_pos:
            return head[:pos + 1].strip()
    sp = head.rfind(' ')
    if sp >= min_pos:
        return head[:sp].rstrip(' ,;:-—') + '…'
    return head + '…'


def ensure_quests(state: dict) -> dict:
    ws = state.setdefault('world_state', {})
    q = ws.get('quests')
    if not isinstance(q, dict):
        q = {'items': {}}
        ws['quests'] = q
    if not isinstance(q.get('items'), dict):
        q['items'] = {}
    return q


def _normalize_known_fact(raw, idx: int, used_ids: set[str], default_date: str) -> dict | None:
    if isinstance(raw, str):
        raw = {'text': raw}
    if not isinstance(raw, dict):
        return None
    text = str(raw.get('text') or '').strip()
    if not text:
        return None
    fid = str(raw.get('id') or '').strip()
    if not fid or fid in used_ids:
        fid = f'kf_{idx + 1}_{uuid.uuid4().hex[:6]}'
        while fid in used_ids:
            fid = f'kf_{uuid.uuid4().hex[:8]}'
    used_ids.add(fid)
    source = str(raw.get('source') or 'manual').strip().lower()
    if source not in ('manual', 'review', 'generate', 'graph', 'compressed', 'clue', 'world_advance'):
        source = 'manual'
    return {
        'id': fid,
        'text': text,
        'date': _clean_date(raw.get('date') or raw.get('game_date')) or default_date,
        'known_by': _str_list(raw.get('known_by')),
        'source': source,
        'pinned': bool(raw.get('pinned', False)),
    }


def _normalize_lead(raw, idx: int, used_ids: set[str], default_date: str) -> dict | None:
    if isinstance(raw, str):
        raw = {'text': raw}
    if not isinstance(raw, dict):
        return None
    text = str(raw.get('text') or '').strip()
    if not text:
        return None
    lid = str(raw.get('id') or '').strip()
    if not lid or lid in used_ids:
        lid = f'ld_{idx + 1}_{uuid.uuid4().hex[:6]}'
        while lid in used_ids:
            lid = f'ld_{uuid.uuid4().hex[:8]}'
    used_ids.add(lid)
    status = str(raw.get('status') or 'open').strip().lower()
    if status not in LEAD_STATUSES:
        status = 'open'
    return {
        'id': lid,
        'text': text,
        'status': status,
        'date': _clean_date(raw.get('date') or raw.get('game_date')) or default_date,
        'target_actors': _str_list(raw.get('target_actors')),
        'target_places': _str_list(raw.get('target_places')),
    }


def _normalize_hidden_clue(raw, idx: int, used_ids: set[str]) -> dict | None:
    if isinstance(raw, str):
        raw = {'text': raw}
    if not isinstance(raw, dict):
        return None
    text = str(raw.get('text') or '').strip()
    if not text:
        return None
    cid = str(raw.get('id') or '').strip()
    if not cid or cid in used_ids:
        cid = f'hc_{idx + 1}_{uuid.uuid4().hex[:6]}'
        while cid in used_ids:
            cid = f'hc_{uuid.uuid4().hex[:8]}'
    used_ids.add(cid)
    return {
        'id': cid,
        'text': text,
        'trigger_places': _str_list(raw.get('trigger_places')),
        'trigger_actors': _str_list(raw.get('trigger_actors')),
        'trigger_keywords': _str_list(raw.get('trigger_keywords')),
        'condition': str(raw.get('condition') or '').strip(),
        'armed_now': bool(raw.get('armed_now', False)),
        'discovered': bool(raw.get('discovered', False)),
        'discovered_date': _clean_date(raw.get('discovered_date')),
    }


def normalize_quest(quest_id: str, raw: dict | None, *, current_day: str = '') -> dict:
    d = deepcopy(raw) if isinstance(raw, dict) else {}
    qid = str(d.get('id') or quest_id or f'q_{uuid.uuid4().hex[:8]}').strip()
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_:-]{1,63}', qid):
        qid = f'q_{uuid.uuid4().hex[:8]}'
    kind = str(d.get('kind') or 'investigation').strip().lower()
    if kind not in QUEST_KINDS:
        kind = 'investigation'
    status = str(d.get('status') or 'active').strip().lower()
    if status not in QUEST_STATUSES:
        status = 'active'
    default_day = _clean_date(d.get('started_at')) or _clean_date(current_day)

    used_kf: set[str] = set()
    known_facts = []
    for i, item in enumerate(d.get('known_facts') or []):
        norm = _normalize_known_fact(item, i, used_kf, default_day)
        if norm:
            known_facts.append(norm)

    used_ld: set[str] = set()
    leads = []
    for i, item in enumerate(d.get('leads') or []):
        norm = _normalize_lead(item, i, used_ld, default_day)
        if norm:
            leads.append(norm)

    used_hc: set[str] = set()
    hidden_clues = []
    for i, item in enumerate(d.get('hidden_clues') or []):
        norm = _normalize_hidden_clue(item, i, used_hc)
        if norm:
            hidden_clues.append(norm)

    ref = d.get('source_graph_ref')
    source_ref = None
    if isinstance(ref, dict) and ref.get('kind') in ('line', 'node') and str(ref.get('id') or '').strip():
        source_ref = {'kind': str(ref['kind']), 'id': str(ref['id']).strip()}

    return {
        'id': qid,
        'title': str(d.get('title') or qid).strip()[:140],
        'kind': kind,
        'status': status,
        'pinned': bool(d.get('pinned', False)),
        'blind_spoiler': bool(d.get('blind_spoiler', False)),
        'premise': str(d.get('premise') or '').strip(),
        'gm_truth': str(d.get('gm_truth') or '').strip(),
        'gm_next_move': str(d.get('gm_next_move') or '').strip(),
        'party_actors': _str_list(d.get('party_actors')),
        'related_actors': _str_list(d.get('related_actors')),
        'places': _str_list(d.get('places')),
        'keywords': _str_list(d.get('keywords')),
        'known_facts': known_facts,
        'leads': leads,
        'hidden_clues': hidden_clues,
        'world_pressure': str(d.get('world_pressure') or '').strip(),
        'deadline_date': _clean_date(d.get('deadline_date')),
        'clock_id': str(d.get('clock_id') or '').strip(),
        'linked_node_id': str(d.get('linked_node_id') or '').strip(),
        'source_graph_ref': source_ref,
        'started_at': _clean_date(d.get('started_at')) or _clean_date(current_day),
        'updated_at': str(d.get('updated_at') or utc_now()),
        'updated_day': _clean_date(d.get('updated_day')) or _clean_date(current_day) or _clean_date(d.get('started_at')),
        'completed_at': _clean_date(d.get('completed_at')),
        'resolution': str(d.get('resolution') or '').strip(),
        'archived_memory_id': str(d.get('archived_memory_id') or '').strip(),
    }


def list_quests(state: dict, *, status: str = '') -> list[dict]:
    items = (ensure_quests(state).get('items') or {})
    out = []
    for qid, raw in items.items():
        if not isinstance(raw, dict):
            continue
        q = normalize_quest(qid, raw)
        if status and q['status'] != status:
            continue
        out.append(q)
    status_order = {'active': 0, 'paused': 1, 'completed': 2, 'failed': 3, 'abandoned': 4}
    out.sort(key=lambda x: (status_order.get(x['status'], 9), not x['pinned'], x['deadline_date'] or '9999-99-99', x['title'].lower()))
    return out


def get_quest(state: dict, quest_id: str) -> dict | None:
    raw = (ensure_quests(state).get('items') or {}).get(str(quest_id or '').strip())
    if not isinstance(raw, dict):
        return None
    return normalize_quest(str(quest_id).strip(), raw)


def save_quest(state: dict, payload: dict, *, current_day: str = '') -> dict:
    if not isinstance(payload, dict):
        raise ValueError('Нужен объект квеста.')
    title = str(payload.get('title') or '').strip()
    if not title:
        raise ValueError('Укажи название квеста.')
    store = ensure_quests(state)['items']
    qid = str(payload.get('id') or '').strip()
    existing = store.get(qid) if qid and isinstance(store.get(qid), dict) else {}
    merged = {**existing, **payload, 'title': title, 'updated_at': utc_now()}
    if current_day:
        merged['updated_day'] = _clean_date(current_day) or merged.get('updated_day', '')
    norm = normalize_quest(qid or f'q_{uuid.uuid4().hex[:8]}', merged, current_day=current_day)
    store[norm['id']] = norm
    return norm


def delete_quest(state: dict, quest_id: str) -> bool:
    store = ensure_quests(state)['items']
    qid = str(quest_id or '').strip()
    if qid in store:
        del store[qid]
        return True
    return False


def arm_quest_clue(state: dict, quest_id: str, clue_id: str, armed: bool = True) -> dict:
    store = ensure_quests(state)['items']
    qid = str(quest_id or '').strip()
    if qid not in store or not isinstance(store[qid], dict):
        raise KeyError(f'Квест не найден: {qid}')
    q = normalize_quest(qid, store[qid])
    found = False
    for cl in q['hidden_clues']:
        if cl['id'] == clue_id:
            if cl['discovered']:
                raise ValueError('Эта улика уже обнаружена.')
            cl['armed_now'] = bool(armed)
            found = True
            break
    if not found:
        raise KeyError(f'Улика не найдена: {clue_id}')
    q['updated_at'] = utc_now()
    store[qid] = q
    return q


def _build_recent_haystack(player_text: str, recent_turns: list[dict] | tuple = ()) -> tuple[str, set[str]]:
    parts = [str(player_text or '')]
    for t in list(recent_turns or ())[-2:]:
        if isinstance(t, dict):
            parts.append(str(t.get('player_action') or t.get('player_input') or ''))
            parts.append(str(t.get('story') or '')[-1400:])
        elif isinstance(t, str):
            parts.append(t[-1400:])
    folded = _fold('\n'.join(parts))
    return folded, _tokens(folded)


def _clue_triggered(
    clue: dict,
    *,
    present_set: set[str],
    place_key: str,
    haystack_folded: str,
    haystack_tokens: set[str],
) -> tuple[bool, str]:
    if clue.get('discovered'):
        return False, ''
    if clue.get('armed_now'):
        return True, 'manual_armed'
    t_places = _str_list(clue.get('trigger_places'))
    t_actors = _str_list(clue.get('trigger_actors'))
    t_kws = _str_list(clue.get('trigger_keywords'))
    # Empty trigger NEVER auto-fires.
    if not t_places and not t_actors and not t_kws:
        return False, ''
    # Strict AND when both place and actor triggers are configured.
    if t_places and not _place_matches(t_places, place_key):
        return False, ''
    if t_actors and not (present_set & set(t_actors)):
        return False, ''
    if t_kws and not _keyword_in_text(t_kws, haystack_folded, haystack_tokens):
        return False, ''
    reasons = []
    if t_places:
        reasons.append('place')
    if t_actors:
        reasons.append('actor')
    if t_kws:
        reasons.append('keyword')
    return True, '+'.join(reasons)


def _annotate_facts(quest: dict, present_set: set[str], protagonist_id: str) -> list[dict]:
    default_party = set(quest.get('party_actors') or [])
    npc_present = sorted(a for a in present_set if a != protagonist_id)
    out = []
    for f in quest.get('known_facts') or []:
        explicit_kb = f.get('known_by') or []
        if explicit_kb:
            eff = set(explicit_kb)
            pc_knows = protagonist_id in eff
        else:
            eff = set(default_party)
            pc_knows = True
        knowers = [a for a in npc_present if a in eff]
        outsiders = [a for a in npc_present if a not in eff]
        pc_only = bool(pc_knows and npc_present and not knowers)
        out.append({
            'id': f['id'],
            'text': f['text'],
            'date': f.get('date', ''),
            'known_by': sorted(eff),
            'source': f.get('source', 'manual'),
            'pinned': bool(f.get('pinned', False)),
            'present_knowers': knowers,
            'present_outsiders': outsiders,
            'pc_only': pc_only,
            'pc_knows': pc_knows,
        })
    return out


def _public_view(quest: dict, triggered_clues: list[dict], annotated_facts: list[dict], reason: str, score: int) -> dict:
    """Strictly spoiler-free view for Writer and Trace — NEVER includes gm_truth, gm_next_move, or untriggered clues."""
    hidden_total = sum(1 for c in quest.get('hidden_clues') or [] if not c.get('discovered'))
    visible_facts = [
        f for f in annotated_facts
        if f.get('pc_knows', True) or bool(f.get('present_knowers'))
    ]
    return {
        'id': quest['id'],
        'title': quest['title'],
        'kind': quest['kind'],
        'status': quest['status'],
        'pinned': bool(quest.get('pinned', False)),
        'blind_spoiler': bool(quest.get('blind_spoiler', False)),
        'premise': quest['premise'],
        'party_actors': list(quest['party_actors']),
        'related_actors': list(quest['related_actors']),
        'known_facts': visible_facts,
        'leads': [dict(ld) for ld in (quest.get('leads') or []) if ld.get('status') == 'open'],
        'triggered_clues': triggered_clues,
        'hidden_clues_total': hidden_total,
        'world_pressure': quest['world_pressure'],
        'deadline_date': quest['deadline_date'],
        'clock_id': quest['clock_id'],
        'linked_node_id': quest['linked_node_id'],
        'started_at': quest['started_at'],
        'reason': reason,
        'score': score,
    }


def _gm_view(quest: dict, triggered_clues: list[dict], annotated_facts: list[dict], reason: str) -> dict:
    """Full GM view exclusively for Director and Review Step 2."""
    pub = _public_view(quest, triggered_clues, annotated_facts, reason, 0)
    undiscovered = [dict(c) for c in (quest.get('hidden_clues') or []) if not c.get('discovered')]
    return {
        **pub,
        'known_facts': annotated_facts,
        'gm_truth': quest['gm_truth'],
        'gm_next_move': quest['gm_next_move'],
        'hidden_clues': undiscovered,
        'all_leads': [dict(ld) for ld in (quest.get('leads') or [])],
    }


def _resolve_actor_list(
    raw_list,
    cards: dict | None,
    sheets: dict | None,
    *,
    protagonist_id: str = '',
    protagonist_name: str = '',
) -> list[str]:
    """Map Russian display names / aliases (e.g. 'Димитрий') to canonical actor IDs ('dimitri')."""
    out: list[str] = []
    seen: set[str] = set()
    p_low = _fold(protagonist_name)
    for raw in _str_list(raw_list):
        if protagonist_id and (raw == protagonist_id or (p_low and _fold(raw) == p_low)):
            rid = protagonist_id
        else:
            rid = _resolve_actor_id(raw, cards or {}, sheets or {})
        if rid and rid not in seen:
            seen.add(rid)
            out.append(rid)
    return out


def _resolve_quest_actors(quest: dict, cards: dict | None, sheets: dict | None, *, protagonist_id: str = '', protagonist_name: str = '') -> dict:
    q = deepcopy(quest)
    kw = dict(protagonist_id=protagonist_id, protagonist_name=protagonist_name)
    q['party_actors'] = _resolve_actor_list(q.get('party_actors'), cards, sheets, **kw)
    q['related_actors'] = _resolve_actor_list(q.get('related_actors'), cards, sheets, **kw)
    for f in q.get('known_facts') or []:
        if f.get('known_by'):
            f['known_by'] = _resolve_actor_list(f.get('known_by'), cards, sheets, **kw)
    for ld in q.get('leads') or []:
        if ld.get('target_actors'):
            ld['target_actors'] = _resolve_actor_list(ld.get('target_actors'), cards, sheets, **kw)
    for cl in q.get('hidden_clues') or []:
        if cl.get('trigger_actors'):
            cl['trigger_actors'] = _resolve_actor_list(cl.get('trigger_actors'), cards, sheets, **kw)
    return q


def select_scene_quests(
    state: dict,
    cards: dict | None = None,
    *,
    present: list[str] | set[str] = (),
    place_key: str = '',
    player_text: str = '',
    recent_turns: list[dict] | tuple = (),
    armed_node_id: str = '',
    protagonist_id: str = 'player',
    max_auto: int = 2,
    max_total: int = 3,
) -> dict:
    present_set = {str(a).strip() for a in (present or ()) if str(a).strip()}
    hay_folded, hay_tokens = _build_recent_haystack(player_text, recent_turns)
    active = list_quests(state, status='active')
    if not active:
        return {'selected': [], 'selected_gm': [], 'skipped': [], 'budget': max_total}

    sheets = (state.get('characters') or {}).get('sheets') or {}
    pinned_rows = []
    linked_rows = []
    auto_rows = []
    skipped = []

    for q_raw in active:
        q = _resolve_quest_actors(q_raw, cards, sheets, protagonist_id=protagonist_id)
        triggered = []
        for cl in q.get('hidden_clues') or []:
            ok, trig_reason = _clue_triggered(
                cl,
                present_set=present_set,
                place_key=place_key,
                haystack_folded=hay_folded,
                haystack_tokens=hay_tokens,
            )
            if ok:
                triggered.append({
                    'id': cl['id'],
                    'text': cl['text'],
                    'condition': cl.get('condition', ''),
                    'armed_now': bool(cl.get('armed_now', False)),
                    'trigger_reason': trig_reason,
                })

        if q['pinned']:
            pinned_rows.append((100, q, triggered, 'pinned'))
            continue
        if armed_node_id and q.get('linked_node_id') == armed_node_id:
            linked_rows.append((90, q, triggered, 'linked_armed_node'))
            continue

        score = 0
        reasons = []
        if triggered:
            score += 6
            reasons.append('triggered_clue')
        title_kws = [w for w in _tokens(q['title']) if len(w) >= 4]
        kw_hit = _keyword_in_text(q['keywords'], hay_folded, hay_tokens)
        title_hit = bool(title_kws and len(set(title_kws) & hay_tokens) >= (2 if len(title_kws) >= 2 else 1))
        if kw_hit or title_hit:
            score += 5
            reasons.append('mention')
        if _place_matches(q['places'], place_key):
            score += 4
            reasons.append('place')
        npc_present = present_set - {protagonist_id}
        party_hits = npc_present & set(q['party_actors'])
        rel_hits = npc_present & set(q['related_actors'])
        has_strong_signal = bool(triggered or kw_hit or title_hit or _place_matches(q['places'], place_key))
        # Outsider-majority gate: don't drag a confidential quest into a large outsider dinner
        # solely because one permanent companion (e.g. Byleth) happens to sit next to the protagonist.
        party_ok = bool(party_hits) and (
            has_strong_signal or len(party_hits) >= 2 or len(party_hits) * 2 >= len(npc_present)
        )
        rel_ok = bool(rel_hits) and (
            has_strong_signal or len(rel_hits) >= 2 or len(npc_present) <= 2
        )
        if party_ok:
            score += 3
            reasons.append('party_actor')
        if rel_ok:
            score += 2
            reasons.append('related_actor')

        if score == 0:
            skipped.append({'id': q['id'], 'title': q['title'], 'reason': 'no_scene_relevance'})
            continue
        auto_rows.append((score, q, triggered, '+'.join(reasons)))

    auto_rows.sort(key=lambda x: (-x[0], x[1]['deadline_date'] or '9999-99-99', x[1]['title'].lower()))

    chosen = []
    for row in pinned_rows:
        if len(chosen) < max_total:
            chosen.append(row)
        else:
            skipped.append({'id': row[1]['id'], 'title': row[1]['title'], 'reason': 'budget'})
    for row in linked_rows:
        if len(chosen) < max_total:
            chosen.append(row)
        else:
            skipped.append({'id': row[1]['id'], 'title': row[1]['title'], 'reason': 'budget'})
    auto_taken = 0
    for row in auto_rows:
        if auto_taken < max_auto and len(chosen) < max_total:
            chosen.append(row)
            auto_taken += 1
        else:
            skipped.append({'id': row[1]['id'], 'title': row[1]['title'], 'reason': 'budget'})

    selected_pub = []
    selected_gm = []
    for score, q, triggered, reason in chosen:
        ann_facts = _annotate_facts(q, present_set, protagonist_id)
        selected_pub.append(_public_view(q, triggered, ann_facts, reason, score))
        selected_gm.append(_gm_view(q, triggered, ann_facts, reason))

    return {
        'selected': selected_pub,
        'selected_gm': selected_gm,
        'skipped': skipped,
        'budget': max_total,
    }


def _epistemic_label(fact: dict, name_map: dict[str, str], protagonist_name: str) -> str:
    knowers = fact.get('present_knowers') or []
    outsiders = fact.get('present_outsiders') or []
    if not fact.get('pc_knows', True):
        p_name = protagonist_name or 'герой'
        kn = ', '.join(name_map.get(a, a) for a in knowers)
        if outsiders:
            ot = ', '.join([p_name] + [name_map.get(a, a) for a in outsiders])
            return f'[в курсе в сцене: {kn}; {ot} об этом ЕЩЁ НЕ ЗНАЮТ — могут сообщить/доложить]'
        return f'[в курсе в сцене: {kn}; {p_name} об этом ЕЩЁ НЕ ЗНАЕТ — могут сообщить/доложить в сцене]'
    if fact.get('pc_only'):
        out_names = ', '.join(name_map.get(a, a) for a in outsiders)
        return f'[только {protagonist_name or "герой"}; {out_names} этого НЕ знают]'
    if knowers and outsiders:
        kn = ', '.join(name_map.get(a, a) for a in knowers)
        ot = ', '.join(name_map.get(a, a) for a in outsiders)
        return f'[в курсе в сцене: {kn}; НЕ знают: {ot}]'
    if knowers:
        kn = ', '.join(name_map.get(a, a) for a in knowers)
        return f'[в курсе в сцене: {kn}]'
    return ''


def render_quests_for_writer(
    selected: list[dict],
    name_map: dict[str, str],
    *,
    protagonist_name: str = '',
    max_chars: int = 2400,
    armed_node_id: str = '',
) -> str:
    if not selected:
        return ''
    header = (
        '[АКТИВНЫЕ КВЕСТЫ И КАНОН ДЕЛА]\n'
        '(Установленные факты нельзя противоречить или «забывать». Соблюдай метки «в курсе / НЕ знают» — '
        'посторонние NPC не осведомлены о тайных деталях дела.)'
    )

    def _build_entry(q: dict, fact_limit: int, lead_limit: int) -> str:
        kind_lbl = QUEST_KIND_LABELS.get(q.get('kind', ''), q.get('kind', ''))
        is_linked = bool(armed_node_id and q.get('linked_node_id') == armed_node_id)
        tag = f'канон дела для активного узла · {kind_lbl}' if is_linked else kind_lbl
        lines = [f"- «{q['title']}» [{tag}]"]
        if q.get('premise') and not is_linked:
            lines.append(f"  Завязка: {_clip(q['premise'], 380)}")
        facts = q.get('known_facts') or []
        if facts and fact_limit > 0:
            pinned_f = [f for f in facts if f.get('pinned')]
            other_f = [f for f in facts if not f.get('pinned')]
            kept = (pinned_f + other_f[-max(0, fact_limit - len(pinned_f)):])[:fact_limit]
            # Preserve chronological order
            kept_ids = {f['id'] for f in kept}
            ordered = [f for f in facts if f['id'] in kept_ids]
            lines.append('  Установлено (канон):')
            for f in ordered:
                d_lbl = f"[{f['date']}] " if f.get('date') else ''
                e_lbl = _epistemic_label(f, name_map, protagonist_name)
                e_part = f"{e_lbl} " if e_lbl else ''
                lines.append(f"  • {d_lbl}{e_part}{_clip(f['text'], 300)}")
        leads = q.get('leads') or []
        if leads and lead_limit > 0:
            lines.append('  Открытые зацепки:')
            for ld in leads[:lead_limit]:
                lines.append(f"  • {_clip(ld['text'], 220)}")
        if q.get('world_pressure'):
            lines.append(f"  Фон/давление: {_clip(q['world_pressure'], 260)}")
        clues = q.get('triggered_clues') or []
        if clues:
            lines.append('  Возможное открытие в ЭТОЙ сцене (ТОЛЬКО если игрок проверит/спросит, не навязывать в лоб):')
            for cl in clues:
                cond = f" (условие: {cl['condition']})" if cl.get('condition') else ''
                lines.append(f"  • {_clip(cl['text'], 300)}{cond}")
        return '\n'.join(lines)

    # Graceful budget degradation: trim leads first, then older non-pinned facts.
    for fact_lim, lead_lim in ((12, 5), (10, 3), (8, 2), (6, 1), (4, 0), (2, 0)):
        body = '\n\n'.join(_build_entry(q, fact_lim, lead_lim) for q in selected)
        full = f'{header}\n{body}'
        if len(full) <= max_chars:
            return full
    body = '\n\n'.join(_build_entry(q, 2, 0) for q in selected)
    return _clip(f'{header}\n{body}', max_chars)


def render_quests_for_director(selected_gm: list[dict], name_map: dict[str, str]) -> list[dict]:
    """Full GM-layer quest brief for the Scene Director (never sent to Writer)."""
    out = []
    for q in selected_gm or ():
        out.append({
            'id': q['id'],
            'title': q['title'],
            'kind': q['kind'],
            'reason': q.get('reason', ''),
            'premise': q.get('premise', ''),
            'gm_truth': q.get('gm_truth', ''),
            'gm_next_move': q.get('gm_next_move', ''),
            'world_pressure': q.get('world_pressure', ''),
            'deadline_date': q.get('deadline_date', ''),
            'party': [name_map.get(a, a) for a in (q.get('party_actors') or [])],
            'known_facts': [
                {
                    'date': f.get('date', ''),
                    'text': f['text'],
                    'present_knowers': [name_map.get(a, a) for a in (f.get('present_knowers') or [])],
                    'present_outsiders': [name_map.get(a, a) for a in (f.get('present_outsiders') or [])],
                }
                for f in (q.get('known_facts') or [])
            ],
            'open_leads': [ld['text'] for ld in (q.get('leads') or [])],
            'hidden_clues': [
                {
                    'id': cl['id'],
                    'text': cl['text'],
                    'condition': cl.get('condition', ''),
                    'trigger_places': cl.get('trigger_places') or [],
                    'trigger_actors': cl.get('trigger_actors') or [],
                    'trigger_keywords': cl.get('trigger_keywords') or [],
                    'armed_now': bool(cl.get('armed_now', False)),
                }
                for cl in (q.get('hidden_clues') or [])
            ],
            'rule': 'gm_truth и нетриггернутые hidden_clues — ТОЛЬКО ориентир для постановки. Не раскрывай развязку в лоб.',
        })
    return out


def sanitize_quests_for_trace(sel_result: dict, *, trimmed: bool = False) -> dict:
    """Spoiler-free trace snapshot for X-Ray and Diff (zero gm_truth / gm_next_move / untriggered clues)."""
    sel = sel_result.get('selected') or []
    skipped = list(sel_result.get('skipped') or [])
    if trimmed:
        for q in sel:
            skipped.append({'id': q['id'], 'title': q['title'], 'reason': 'budget'})
        sel = []
    return {
        'selected': [
            {
                'id': q['id'],
                'title': q['title'],
                'kind': q.get('kind', ''),
                'reason': q.get('reason', ''),
                'facts_count': len(q.get('known_facts') or []),
                'leads_count': len(q.get('leads') or []),
                'triggered_clues_count': len(q.get('triggered_clues') or []),
                'triggered_clue_ids': [c['id'] for c in (q.get('triggered_clues') or [])],
                'hidden_clues_total': int(q.get('hidden_clues_total', 0) or 0),
                'blind_spoiler': bool(q.get('blind_spoiler', False)),
            }
            for q in sel
        ],
        'skipped': skipped,
        'budget': int(sel_result.get('budget', 3) or 3),
    }


def build_quest_from_graph(
    state: dict,
    *,
    line_id: str = '',
    node_id: str = '',
    current_day: str = '',
    protagonist_id: str = 'player',
) -> dict:
    """Deterministic instant migration draft from a story_graph line or node (never deletes source)."""
    sg = (state.get('world_state') or {}).get('story_graph') or {}
    lines = sg.get('lines') or {}
    nodes = sg.get('nodes') or {}
    if node_id:
        nd = nodes.get(node_id)
        if not isinstance(nd, dict):
            raise KeyError(f'Узел графа не найден: {node_id}')
        participants = _str_list([protagonist_id, *(nd.get('participants') or [])])
        places = _str_list(nd.get('place_hints') or ([nd['location_hint']] if nd.get('location_hint') else []))
        leads = [
            {'text': str(b.get('text') if isinstance(b, dict) else b).strip(), 'status': 'open', 'date': current_day}
            for b in (nd.get('beats') or [])
            if str(b.get('text') if isinstance(b, dict) else b).strip()
        ]
        return normalize_quest(
            f'q_node_{uuid.uuid4().hex[:6]}',
            {
                'title': str(nd.get('title') or node_id),
                'kind': 'mission' if nd.get('kind') == 'plot' else 'arc',
                'status': 'active',
                'premise': str(nd.get('premise') or ''),
                'party_actors': participants,
                'places': places,
                'leads': leads,
                'linked_node_id': node_id,
                'source_graph_ref': {'kind': 'node', 'id': node_id},
                'started_at': current_day,
            },
            current_day=current_day,
        )
    if line_id:
        ln = lines.get(line_id)
        if not isinstance(ln, dict):
            raise KeyError(f'Линейка графа не найдена: {line_id}')
        child_nodes = [n for n in nodes.values() if isinstance(n, dict) and n.get('line_id') == line_id]
        people = set(ln.get('people') or [])
        people.add(protagonist_id)
        places_set = []
        leads = []
        for n in child_nodes:
            for p in n.get('participants') or []:
                people.add(str(p))
            for ph in n.get('place_hints') or []:
                if ph not in places_set:
                    places_set.append(ph)
            st = 'closed' if n.get('status') in ('completed', 'cancelled') else 'open'
            summary = str(n.get('title') or '').strip()
            prem = str(n.get('premise') or '').strip()
            leads.append({
                'text': f"{summary}: {_clip(prem, 200)}" if prem else summary,
                'status': st,
                'date': current_day,
            })
        premise = ' '.join(x for x in (str(ln.get('brief') or '').strip(), str(ln.get('direction') or '').strip()) if x)
        if not premise and child_nodes:
            premise = _clip(str(child_nodes[0].get('premise') or ''), 450)
        return normalize_quest(
            f'q_line_{uuid.uuid4().hex[:6]}',
            {
                'title': str(ln.get('title') or line_id),
                'kind': 'arc',
                'status': 'active',
                'premise': premise,
                'party_actors': sorted(people),
                'places': places_set,
                'leads': leads,
                'source_graph_ref': {'kind': 'line', 'id': line_id},
                'started_at': current_day,
            },
            current_day=current_day,
        )
    raise ValueError('Укажи line_id или node_id для конвертации.')


def build_memory_entry_for_quest(
    quest: dict,
    *,
    current_day: str = '',
    protagonist_id: str = 'player',
) -> dict:
    """Create a canonical memory_events arc entry from a closed quest."""
    q = normalize_quest(quest.get('id', ''), quest, current_day=current_day)
    end_day = _clean_date(q.get('completed_at')) or _clean_date(current_day)
    start_day = _clean_date(q.get('started_at')) or end_day
    status_ru = {'completed': 'завершён', 'failed': 'провален', 'abandoned': 'прерван'}.get(q['status'], q['status'])
    lines = [f"[Арка квеста: {q['title']} ({status_ru})]"]
    if q.get('resolution'):
        lines.append(f"Итог: {q['resolution']}")
    elif q.get('premise'):
        lines.append(f"Завязка: {_clip(q['premise'], 300)}")
    facts = [f['text'] for f in (q.get('known_facts') or [])][:10]
    if facts:
        lines.append('Установленные факты: ' + ' '.join(f"• {f}" for f in facts))
    knowers = sorted(set(q.get('party_actors') or []) | {protagonist_id})
    return {
        'kind': 'arc',
        'title': f"Квест: {q['title']}",
        'text': '\n'.join(lines),
        'date': end_day,
        'game_date': start_day,
        'game_date_end': end_day,
        'known_by': knowers,
        'participants': knowers,
        'visibility': 'restricted',
        'important': True,
        'source': 'quest_close',
        'quest_id': q['id'],
        'created_at': utc_now(),
    }


def quest_day_tick_notices(
    state: dict,
    target_day: str,
    *,
    calendar,
    completed_clock_ids: set[str] | list[str] | tuple = (),
) -> list[dict]:
    """Deterministic calm reminders for Day Tick (zero LLM calls)."""
    day = _clean_date(target_day)
    if not day:
        return []
    done_clocks = set(completed_clock_ids or ())
    leap = bool(getattr(calendar, 'leap_years', False))
    notices = []
    for q in list_quests(state, status='active'):
        dl = q.get('deadline_date') or ''
        if dl:
            if dl == day:
                notices.append({
                    'quest_id': q['id'],
                    'title': q['title'],
                    'kind': 'deadline_today',
                    'message': f"Сегодня дедлайн квеста ({dl}).",
                })
            elif dl < day:
                notices.append({
                    'quest_id': q['id'],
                    'title': q['title'],
                    'kind': 'deadline_overdue',
                    'message': f"Дедлайн квеста просрочен ({dl}).",
                })
        if q.get('clock_id') and q['clock_id'] in done_clocks:
            notices.append({
                'quest_id': q['id'],
                'title': q['title'],
                'kind': 'clock_completed',
                'message': f"Заполнились привязанные часы мира ({q['clock_id']}).",
            })
        last_day = _clean_date(q.get('updated_day')) or _clean_date(q.get('started_at'))
        if last_day and last_day < day:
            gap = days_between(last_day, day, leap_years=leap)
            if gap is not None and gap >= 4:
                notices.append({
                    'quest_id': q['id'],
                    'title': q['title'],
                    'kind': 'stale',
                    'days_idle': gap,
                    'message': f"Квест не обновлялся {gap} дн. — можно продвинуть за кадром.",
                })
    return notices


# ===================== REVIEW STEP 2 INTEGRATION =====================

QUEST_REVIEW_SCHEMA = (
    '{"quest_id": str, "add_known": [{"text": str, "date": "YYYY-MM-DD", "known_by": ["actor_id"]}], '
    '"discover_clues": ["clue_id"], "add_leads": [{"text": str, "target_actors": ["actor_id"], "target_places": [str]}], '
    '"close_leads": [{"lead_id": str, "status": "closed"|"dead_end"}], "world_pressure": str, '
    '"gm_updates": {"gm_truth": str, "gm_next_move": str, "add_hidden_clues": [{"text": str, "trigger_places": [str], '
    '"trigger_actors": [str], "trigger_keywords": [str], "condition": str}]}, '
    '"set_status": ""|"paused"|"completed"|"failed"|"abandoned"}'
)

NEW_QUEST_REVIEW_SCHEMA = (
    '{"title": str, "kind": "investigation"|"arc"|"mission"|"personal"|"politics", "premise": str, '
    '"party_actors": ["actor_id"], "places": [str], "keywords": [str], '
    '"known_facts": [{"text": str, "date": "YYYY-MM-DD", "known_by": ["actor_id"]}], '
    '"leads": [{"text": str}], "world_pressure": str}'
)


def quests_for_review_context(
    state: dict,
    *,
    involved_actors: list[str] | set[str] = (),
    place_key: str = '',
    limit: int = 10,
) -> list[dict]:
    actors = set(involved_actors or ())
    active = list_quests(state, status='active')

    def _rank(q: dict) -> tuple:
        rel = 0
        if q.get('pinned'):
            rel += 10
        if actors & (set(q.get('party_actors') or []) | set(q.get('related_actors') or [])):
            rel += 5
        if _place_matches(q.get('places') or [], place_key):
            rel += 4
        return (-rel, q['title'].lower())

    active.sort(key=_rank)
    out = []
    for q in active[:limit]:
        out.append({
            'id': q['id'],
            'title': q['title'],
            'kind': q['kind'],
            'blind_spoiler': q['blind_spoiler'],
            'premise': q['premise'],
            'party_actors': q['party_actors'],
            'known_facts': [{'id': f['id'], 'date': f['date'], 'text': f['text'], 'known_by': f['known_by']} for f in q['known_facts'][-12:]],
            'open_leads': [{'id': ld['id'], 'text': ld['text']} for ld in q['leads'] if ld['status'] == 'open'],
            'hidden_clues': [
                {'id': c['id'], 'text': c['text'], 'condition': c['condition']}
                for c in q['hidden_clues'] if not c['discovered']
            ],
            'world_pressure': q['world_pressure'],
            'gm_truth': q['gm_truth'],
            'gm_next_move': q['gm_next_move'],
        })
    return out


def _resolve_actor_id(raw: str, cards: dict, sheets: dict) -> str:
    val = str(raw or '').strip()
    if not val:
        return ''
    if val in cards or val in sheets:
        return val
    low = val.lower()
    for cid, cd in (cards or {}).items():
        if not isinstance(cd, dict):
            continue
        if cid.lower() == low or str(cd.get('name') or '').strip().lower() == low:
            return cid
        for al in (cd.get('aliases') or []):
            if str(al or '').strip().lower() == low:
                return cid
    for sid, sh in (sheets or {}).items():
        if sid.lower() == low or (isinstance(sh, dict) and str(sh.get('name') or '').strip().lower() == low):
            return sid
    return val


def clean_review_quest_updates(
    raw_updates,
    raw_new,
    state: dict,
    cards: dict,
    sheets: dict,
    *,
    current_day: str = '',
    protagonist_id: str = 'player',
) -> tuple[list[dict], list[dict]]:
    qmap = ensure_quests(state)['items']
    updates: list[dict] = []
    for ru in (raw_updates or []):
        if not isinstance(ru, dict):
            continue
        qid = str(ru.get('quest_id') or ru.get('id') or '').strip()
        if not qid or qid not in qmap:
            continue
        q = normalize_quest(qid, qmap[qid])
        valid_clue_ids = {c['id'] for c in q['hidden_clues'] if not c['discovered']}
        valid_lead_ids = {ld['id'] for ld in q['leads'] if ld['status'] == 'open'}

        add_known = []
        for kf in (ru.get('add_known') or []):
            if isinstance(kf, str):
                kf = {'text': kf}
            if not isinstance(kf, dict) or not str(kf.get('text') or '').strip():
                continue
            kb = [_resolve_actor_id(a, cards, sheets) for a in _str_list(kf.get('known_by'))]
            add_known.append({
                'text': str(kf['text']).strip(),
                'date': _clean_date(kf.get('date')) or _clean_date(current_day),
                'known_by': list(dict.fromkeys(a for a in kb if a)),
            })

        discover_clues = [str(cid).strip() for cid in _str_list(ru.get('discover_clues')) if str(cid).strip() in valid_clue_ids]

        add_leads = []
        for ld in (ru.get('add_leads') or []):
            if isinstance(ld, str):
                ld = {'text': ld}
            if not isinstance(ld, dict) or not str(ld.get('text') or '').strip():
                continue
            add_leads.append({
                'text': str(ld['text']).strip(),
                'target_actors': [_resolve_actor_id(a, cards, sheets) for a in _str_list(ld.get('target_actors'))],
                'target_places': _str_list(ld.get('target_places')),
                'date': _clean_date(current_day),
            })

        close_leads = []
        for cl in (ru.get('close_leads') or []):
            if isinstance(cl, str):
                cl = {'lead_id': cl, 'status': 'closed'}
            if not isinstance(cl, dict):
                continue
            lid = str(cl.get('lead_id') or cl.get('id') or '').strip()
            st = str(cl.get('status') or 'closed').strip().lower()
            if lid in valid_lead_ids and st in ('closed', 'dead_end'):
                close_leads.append({'lead_id': lid, 'status': st})

        wp = str(ru.get('world_pressure') or '').strip()
        set_status = str(ru.get('set_status') or '').strip().lower()
        if set_status not in QUEST_STATUSES or set_status == q['status']:
            set_status = ''

        gm_raw = ru.get('gm_updates')
        gm_updates = None
        if isinstance(gm_raw, dict):
            g_truth = str(gm_raw.get('gm_truth') or '').strip()
            g_next = str(gm_raw.get('gm_next_move') or '').strip()
            g_clues = []
            for hc in (gm_raw.get('add_hidden_clues') or []):
                if isinstance(hc, dict) and str(hc.get('text') or '').strip():
                    g_clues.append({
                        'text': str(hc['text']).strip(),
                        'trigger_places': _str_list(hc.get('trigger_places')),
                        'trigger_actors': [_resolve_actor_id(a, cards, sheets) for a in _str_list(hc.get('trigger_actors'))],
                        'trigger_keywords': _str_list(hc.get('trigger_keywords')),
                        'condition': str(hc.get('condition') or '').strip(),
                    })
            if g_truth or g_next or g_clues:
                gm_updates = {'gm_truth': g_truth, 'gm_next_move': g_next, 'add_hidden_clues': g_clues}

        if not (add_known or discover_clues or add_leads or close_leads or wp or gm_updates or set_status):
            continue
        updates.append({
            'quest_id': qid,
            'title': q['title'],
            'blind_spoiler': bool(q['blind_spoiler']),
            'add_known': add_known,
            'discover_clues': discover_clues,
            'add_leads': add_leads,
            'close_leads': close_leads,
            'world_pressure': wp,
            'gm_updates': gm_updates,
            'set_status': set_status,
        })

    new_quests: list[dict] = []
    for rn in (raw_new or []):
        if not isinstance(rn, dict) or not str(rn.get('title') or '').strip():
            continue
        party = [_resolve_actor_id(a, cards, sheets) for a in _str_list(rn.get('party_actors'))]
        party = list(dict.fromkeys([protagonist_id, *(a for a in party if a)]))
        norm = normalize_quest(
            f'q_rev_{uuid.uuid4().hex[:6]}',
            {
                **rn,
                'party_actors': party,
                'status': 'active',
                'started_at': _clean_date(current_day),
            },
            current_day=current_day,
        )
        new_quests.append(norm)
    return updates, new_quests


def apply_review_quest_updates(
    state: dict,
    updates: list[dict] | None,
    new_quests: list[dict] | None = None,
    *,
    current_day: str = '',
    protagonist_id: str = 'player',
    gm_allowed_ids: set[str] | None = None,
) -> list[str]:
    """Apply accepted Review Step 2 quest updates and new quests. Returns modified quest IDs."""
    store = ensure_quests(state)['items']
    day = _clean_date(current_day)
    touched: list[str] = []

    for upd in (updates or []):
        if not isinstance(upd, dict):
            continue
        qid = str(upd.get('quest_id') or '').strip()
        if not qid or qid not in store:
            continue
        q = normalize_quest(qid, store[qid], current_day=day)
        existing_texts = {_fold(f['text']) for f in q['known_facts']}
        used_kf = {f['id'] for f in q['known_facts']}
        used_ld = {ld['id'] for ld in q['leads']}
        used_hc = {hc['id'] for hc in q['hidden_clues']}

        for kf in upd.get('add_known') or []:
            txt = str((kf or {}).get('text') or '').strip()
            if not txt or _fold(txt) in existing_texts:
                continue
            existing_texts.add(_fold(txt))
            norm_f = _normalize_known_fact({**kf, 'source': 'review'}, len(q['known_facts']), used_kf, day)
            if norm_f:
                q['known_facts'].append(norm_f)

        disc_set = set(upd.get('discover_clues') or [])
        for cl in q['hidden_clues']:
            if cl['id'] in disc_set and not cl['discovered']:
                cl['discovered'] = True
                cl['armed_now'] = False
                cl['discovered_date'] = day
                if _fold(cl['text']) not in existing_texts:
                    existing_texts.add(_fold(cl['text']))
                    norm_f = _normalize_known_fact(
                        {'text': cl['text'], 'date': day, 'source': 'clue'},
                        len(q['known_facts']),
                        used_kf,
                        day,
                    )
                    if norm_f:
                        q['known_facts'].append(norm_f)

        for ld in upd.get('add_leads') or []:
            norm_l = _normalize_lead(ld, len(q['leads']), used_ld, day)
            if norm_l:
                q['leads'].append(norm_l)

        close_map = {str(c['lead_id']): str(c.get('status') or 'closed') for c in (upd.get('close_leads') or []) if isinstance(c, dict) and c.get('lead_id')}
        for ld in q['leads']:
            if ld['id'] in close_map:
                ld['status'] = close_map[ld['id']]

        if str(upd.get('world_pressure') or '').strip():
            q['world_pressure'] = str(upd['world_pressure']).strip()

        if upd.get('set_status') in QUEST_STATUSES:
            q['status'] = upd['set_status']
            if q['status'] in ('completed', 'failed', 'abandoned') and day:
                q['completed_at'] = day

        gm = upd.get('gm_updates')
        if isinstance(gm, dict) and (gm_allowed_ids is None or qid in gm_allowed_ids):
            if str(gm.get('gm_truth') or '').strip():
                q['gm_truth'] = str(gm['gm_truth']).strip()
            if str(gm.get('gm_next_move') or '').strip():
                q['gm_next_move'] = str(gm['gm_next_move']).strip()
            for hc in gm.get('add_hidden_clues') or []:
                norm_c = _normalize_hidden_clue(hc, len(q['hidden_clues']), used_hc)
                if norm_c:
                    q['hidden_clues'].append(norm_c)

        q['updated_at'] = utc_now()
        if day:
            q['updated_day'] = day
        store[qid] = q
        touched.append(qid)

    for nq in (new_quests or []):
        if not isinstance(nq, dict) or not str(nq.get('title') or '').strip():
            continue
        norm_q = normalize_quest(nq.get('id') or f'q_rev_{uuid.uuid4().hex[:6]}', nq, current_day=day)
        store[norm_q['id']] = norm_q
        touched.append(norm_q['id'])

    return touched


# ===================== OPT-IN LLM ASSISTANTS (PANEL ONLY) =====================

def _extract_balanced_json(text: str) -> str:
    """Return the outermost balanced `{...}` substring while ignoring braces inside JSON strings."""
    start = text.find('{')
    if start == -1:
        return ''
    depth = 0
    in_str = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escaped:
                escaped = False
            elif ch == '\\':
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return ''


def _parse_json_obj(text: str) -> dict:
    raw = str(text or '').strip()
    m = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', raw, re.S | re.I)
    if m:
        raw = m.group(1)
    candidates = [raw]
    balanced = _extract_balanced_json(raw)
    if balanced and balanced != raw:
        candidates.append(balanced)
    s, e = raw.find('{'), raw.rfind('}')
    if s != -1 and e > s:
        span = raw[s:e + 1]
        if span not in candidates:
            candidates.append(span)
    last_err: Exception | None = None
    for cand in candidates:
        cleaned = re.sub(r',(\s*[}\]])', r'\1', cand)
        for variant in (cand, cleaned):
            try:
                obj = json.loads(variant)
                if isinstance(obj, dict):
                    return obj
                last_err = ValueError('Модель вернула не JSON-объект.')
            except (ValueError, json.JSONDecodeError) as exc:
                last_err = exc
    raise ValueError(f'Не удалось разобрать JSON от модели: {last_err}')


_BREVITY_RULES = (
    'Краткость: 1–2 предложения на поле, 2–3 факта, 2–3 зацепки, 3–4 улики, 5–8 ключевых слов; '
    'внутри русских строк используй «ёлочки», а не прямые двойные кавычки.'
)
_RETRY_BREVITY_NOTE = (
    '\nВАЖНО: Ответь максимально лаконично: 1–2 коротких предложения на поле, без воды, '
    'только валидный JSON, используй «ёлочки» вместо прямых двойных кавычек внутри текстов.'
)


def _dispatch_quest_json(
    pipeline,
    *,
    sys_prompt: str,
    payload: dict,
    purpose: str,
    temperature: float = 0.35,
) -> dict:
    """Dispatch a utility LLM call expecting JSON, with 1 automatic compact retry without reasoning on truncation/parse failure."""
    user_content = json.dumps(payload, ensure_ascii=False)
    resp = pipeline.dispatch_llm(
        'utility',
        {
            'messages': [
                {'role': 'system', 'content': sys_prompt},
                {'role': 'user', 'content': user_content},
            ],
            'temperature': temperature,
        },
        purpose=purpose,
    )
    finish_reason = str((((resp or {}).get('choices') or [{}])[0]).get('finish_reason') or '').strip().lower()
    content = _extract_content(resp)
    if finish_reason != 'length':
        try:
            return _parse_json_obj(content)
        except ValueError:
            pass

    # One automatic compact retry with reasoning disabled to prevent exhausting max_tokens in thinking.
    retry_resp = pipeline.dispatch_llm(
        'utility',
        {
            'messages': [
                {'role': 'system', 'content': sys_prompt + _RETRY_BREVITY_NOTE},
                {'role': 'user', 'content': user_content},
            ],
            'temperature': min(temperature, 0.25),
            'reasoning': {'enabled': False},
        },
        purpose=f'{purpose} (повтор без reasoning)',
    )
    retry_finish = str((((retry_resp or {}).get('choices') or [{}])[0]).get('finish_reason') or '').strip().lower()
    retry_content = _extract_content(retry_resp)
    try:
        return _parse_json_obj(retry_content)
    except ValueError as exc:
        if retry_finish == 'length' or finish_reason == 'length':
            raise ValueError(
                'Ответ модели обрезан по лимиту токенов (finish_reason=length). '
                'Увеличь лимит ответа (например, оставь пустым = 16384) или отключи Reasoning в пресете роли utility.'
            ) from exc
        raise ValueError(f'Модель не вернула валидный JSON ({exc}). Попробуй ещё раз или смени пресет utility.') from exc


def _extract_content(resp: dict) -> str:
    choices = (resp or {}).get('choices') or []
    if choices:
        return str((choices[0].get('message') or {}).get('content') or '')
    return str((resp or {}).get('content') or '')


def _actors_brief(cards: dict, protagonist_id: str, protagonist_name: str) -> list[dict]:
    out = [{'id': protagonist_id, 'name': protagonist_name}]
    for aid, cd in sorted((cards or {}).items()):
        if isinstance(cd, dict) and aid != protagonist_id:
            out.append({'id': aid, 'name': str(cd.get('name') or aid)})
    return out[:60]


def generate_quest_via_llm(
    pipeline,
    state: dict,
    cards: dict,
    *,
    idea: str,
    kind: str = 'investigation',
    party_actors: list[str] = (),
    places: list[str] = (),
    blind_spoiler: bool = False,
    current_day: str = '',
) -> dict:
    idea = str(idea or '').strip()
    if not idea:
        raise ValueError('Опиши идею квеста.')
    camp = pipeline.campaign
    cal_rule = render_calendar_months_rule(camp.calendar)
    sys_prompt = (
        'Ты дизайнер открытых RPG-квестов и расследований. По короткой задумке создай живую «Доску дела» '
        '(не жёсткие рельсы, а факты, зацепки и триггерные скрытые улики). Верни СТРОГО JSON:\n'
        '{"title": str, "kind": "investigation"|"arc"|"mission"|"personal"|"politics", "premise": str, '
        '"gm_truth": str, "gm_next_move": str, "party_actors": ["actor_id"], "related_actors": ["actor_id"], '
        '"places": [str], "keywords": [str], "known_facts": [{"text": str, "date": "YYYY-MM-DD", "known_by": []}], '
        '"leads": [{"text": str, "target_actors": [str], "target_places": [str]}], '
        '"hidden_clues": [{"text": str, "trigger_places": [str], "trigger_actors": [str], '
        '"trigger_keywords": [str], "condition": str}], "world_pressure": str, "deadline_date": "YYYY-MM-DD"}\n'
        'Правила: hidden_clues — 3–4 конкретные улики с чёткими триггерами (место и/или actor_id и/или ключевые слова). '
        'Не сливай gm_truth в premise/leads/known_facts! '
        + _BREVITY_RULES + ' '
        + (cal_rule or '')
    )
    payload = {
        'idea': idea,
        'kind': kind,
        'current_date': current_day,
        'suggested_party_actors': list(party_actors or ()),
        'suggested_places': list(places or ()),
        'campaign_premise': camp.premise[:800],
        'actors': _actors_brief(cards, camp.protagonist.id, camp.protagonist.name),
    }
    data = _dispatch_quest_json(
        pipeline,
        sys_prompt=sys_prompt,
        payload=payload,
        purpose='Квесты · генерация доски квеста',
        temperature=0.4,
    )
    data['blind_spoiler'] = bool(blind_spoiler)
    data['status'] = 'active'
    data['started_at'] = current_day or data.get('started_at', '')
    if not data.get('party_actors') and party_actors:
        data['party_actors'] = list(party_actors)
    sheets = (state.get('characters') or {}).get('sheets') or {}
    norm = normalize_quest(f'q_{uuid.uuid4().hex[:8]}', data, current_day=current_day)
    return _resolve_quest_actors(norm, cards, sheets, protagonist_id=camp.protagonist.id, protagonist_name=camp.protagonist.name)


def generate_quest_truth_via_llm(
    pipeline,
    state: dict,
    cards: dict,
    quest: dict,
    *,
    current_day: str = '',
) -> dict:
    camp = pipeline.campaign
    cal_rule = render_calendar_months_rule(camp.calendar)
    sys_prompt = (
        'Ты мастер детективных RPG. Для существующего квеста придумай закулисную правду (`gm_truth`), '
        'следующий ход оппонентов (`gm_next_move`) и 3–4 скрытые улики (`hidden_clues`) с чёткими триггерами, '
        'строго согласуясь с уже установленными фактами. Верни СТРОГО JSON:\n'
        '{"gm_truth": str, "gm_next_move": str, "hidden_clues": [{"text": str, "trigger_places": [str], '
        '"trigger_actors": [str], "trigger_keywords": [str], "condition": str}]}\n'
        + _BREVITY_RULES + ' '
        + (cal_rule or '')
    )
    payload = {
        'current_date': current_day,
        'quest': {k: quest.get(k) for k in ('title', 'kind', 'premise', 'party_actors', 'places', 'known_facts', 'leads', 'world_pressure')},
        'actors': _actors_brief(cards, camp.protagonist.id, camp.protagonist.name),
    }
    data = _dispatch_quest_json(
        pipeline,
        sys_prompt=sys_prompt,
        payload=payload,
        purpose='Квесты · генерация тайны вслепую',
        temperature=0.5,
    )
    used: set[str] = {c['id'] for c in quest.get('hidden_clues') or []}
    sheets = (state.get('characters') or {}).get('sheets') or {}
    clues = []
    for i, hc in enumerate(data.get('hidden_clues') or []):
        norm = _normalize_hidden_clue(hc, i, used)
        if norm:
            if norm.get('trigger_actors'):
                norm['trigger_actors'] = _resolve_actor_list(
                    norm['trigger_actors'], cards, sheets,
                    protagonist_id=camp.protagonist.id, protagonist_name=camp.protagonist.name,
                )
            clues.append(norm)
    return {
        'gm_truth': str(data.get('gm_truth') or '').strip(),
        'gm_next_move': str(data.get('gm_next_move') or '').strip(),
        'hidden_clues': clues,
    }


def _actor_display_name(raw: str, cards: dict | None, sheets: dict | None, protagonist_id: str, protagonist_name: str) -> tuple[str, str]:
    s = str(raw or '').strip()
    if not s:
        return '', ''
    if protagonist_id and s == protagonist_id:
        return protagonist_id, protagonist_name or protagonist_id
    aid = _resolve_actor_id(s, cards or {}, sheets or {})
    if aid and aid in (cards or {}):
        name = str(((cards or {}).get(aid) or {}).get('name') or aid).strip()
        return aid, name
    if aid and aid in (sheets or {}):
        name = str(((sheets or {}).get(aid) or {}).get('name') or aid).strip()
        return aid, name
    return '', s


def advance_quest_via_llm(
    pipeline,
    state: dict,
    cards: dict,
    quest: dict,
    *,
    current_day: str = '',
    note: str = '',
    include_allies: bool = True,
    allow_letter: bool = True,
) -> dict:
    camp = pipeline.campaign
    cal_rule = render_calendar_months_rule(camp.calendar)
    schema_parts = [
        '"summary": str',
        '"world_pressure": str',
        '"gm_next_move": str',
    ]
    extra_rules = []
    if include_allies:
        schema_parts.extend([
            '"ally_findings": [{"text": str, "known_by": ["actor_id"], "date": "YYYY-MM-DD"}]',
            '"close_leads": [{"lead_id": str, "status": "closed"|"dead_end"}]',
        ])
        extra_rules.append(
            f'СОЮЗНИКИ ЗА КАДРОМ: союзники из party_actors/related_actors выполняют открытые поручения из `leads` '
            f'без участия протагониста. В `ally_findings` запиши 0–3 конкретные находки или результата их работы; '
            f'в `known_by` указывай ТОЛЬКО тех союзников, кто реально это узнал или выполнил '
            f'(НЕ добавляй `{camp.protagonist.id}` — протагонист в отъезде!). '
            f'В `close_leads` разрешены ТОЛЬКО реальные `id` из `quest.leads` со статусом "closed" или "dead_end".'
        )
    if allow_letter:
        schema_parts.append(
            '"letter": null | {"sender": "actor_id или имя", "delivery": "waiting"|"road", "gist": str}'
        )
        extra_rules.append(
            'ПИСЬМО/ВОРОН: поле `letter` оставь `null`, если ничего срочного нет; '
            'если союзникам есть что доложить по итогам дня или срочно — создай короткое донесение '
            '(`gist` на 2–4 предложения от первого лица или по сути), строго в рамках того, что знает сам отправитель '
            '(НЕ спойлери `gm_truth`, которого отправитель не знает!). '
            '`delivery`: "waiting" — ждёт возвращения в ставке/подворье, "road" — гонец/ворон отправлен вдогонку.'
        )
    schema_parts.extend([
        '"add_leads": [{"text": str, "target_actors": [str], "target_places": [str]}]',
        '"add_hidden_clues": [{"text": str, "trigger_places": [str], "trigger_actors": [str], '
        '"trigger_keywords": [str], "condition": str}]',
    ])
    sys_prompt = (
        'Ты ведущий живого мира RPG. Пока протагонист занят другими делами, оппоненты, союзники и мир по квесту делают шаг. '
        'Опирайся на `gm_truth`, `gm_next_move`, `leads` и `world_pressure`, НЕ противоречь `known_facts`. Верни СТРОГО JSON:\n'
        '{' + ', '.join(schema_parts) + '}\n'
        + (' '.join(extra_rules) + ' ' if extra_rules else '')
        + _BREVITY_RULES + ' '
        + (cal_rule or '')
    )
    payload = {
        'current_date': current_day,
        'operator_note': str(note or '').strip(),
        'include_allies': bool(include_allies),
        'allow_letter': bool(allow_letter),
        'quest': quest,
        'actors': _actors_brief(cards, camp.protagonist.id, camp.protagonist.name),
    }
    data = _dispatch_quest_json(
        pipeline,
        sys_prompt=sys_prompt,
        payload=payload,
        purpose='Квесты · ход сторон за кадром',
        temperature=0.35,
    )
    sheets = (state.get('characters') or {}).get('sheets') or {}
    pid = camp.protagonist.id
    pname = camp.protagonist.name
    fallback_allies = [a for a in (quest.get('party_actors') or []) if a and a != pid]

    ally_findings = []
    if include_allies:
        for x in (data.get('ally_findings') or []):
            if not isinstance(x, dict):
                continue
            txt = str(x.get('text') or '').strip()
            if not txt:
                continue
            kb = _resolve_actor_list(x.get('known_by'), cards, sheets, protagonist_id=pid, protagonist_name=pname)
            kb = [a for a in kb if a != pid]
            if not kb and fallback_allies:
                kb = [fallback_allies[0]]
            if not kb:
                continue
            ally_findings.append({
                'text': txt,
                'known_by': kb,
                'date': _clean_date(x.get('date')) or current_day,
                'source': 'world_advance',
            })

    valid_open_leads = {
        str(ld.get('id') or '').strip()
        for ld in (quest.get('leads') or [])
        if isinstance(ld, dict) and ld.get('status', 'open') == 'open' and str(ld.get('id') or '').strip()
    }
    close_leads = []
    seen_close: set[str] = set()
    if include_allies:
        for x in (data.get('close_leads') or []):
            if not isinstance(x, dict):
                continue
            lid = str(x.get('lead_id') or x.get('id') or '').strip()
            st = str(x.get('status') or 'closed').strip().lower()
            if lid in valid_open_leads and lid not in seen_close and st in ('closed', 'dead_end'):
                seen_close.add(lid)
                close_leads.append({'lead_id': lid, 'status': st})

    add_leads = []
    for x in (data.get('add_leads') or []):
        if isinstance(x, dict) and str(x.get('text') or '').strip():
            item = dict(x)
            if item.get('target_actors'):
                item['target_actors'] = _resolve_actor_list(
                    item['target_actors'], cards, sheets,
                    protagonist_id=pid, protagonist_name=pname,
                )
            add_leads.append(item)

    add_clues = []
    for x in (data.get('add_hidden_clues') or []):
        if isinstance(x, dict) and str(x.get('text') or '').strip():
            item = dict(x)
            if item.get('trigger_actors'):
                item['trigger_actors'] = _resolve_actor_list(
                    item['trigger_actors'], cards, sheets,
                    protagonist_id=pid, protagonist_name=pname,
                )
            add_clues.append(item)

    letter = None
    raw_letter = data.get('letter') if allow_letter else None
    if isinstance(raw_letter, dict):
        gist = str(raw_letter.get('gist') or raw_letter.get('text') or '').strip()
        if gist:
            raw_sender = str(raw_letter.get('sender') or raw_letter.get('from') or '').strip()
            sender_id, sender_name = _actor_display_name(raw_sender, cards, sheets, pid, pname)
            if not sender_name and fallback_allies:
                sender_id, sender_name = _actor_display_name(fallback_allies[0], cards, sheets, pid, pname)
            delivery = str(raw_letter.get('delivery') or 'waiting').strip().lower()
            if delivery not in ('waiting', 'road'):
                delivery = 'waiting'
            letter = {
                'sender_id': sender_id,
                'sender': sender_name or 'Союзник',
                'delivery': delivery,
                'gist': gist,
            }

    return {
        'summary': str(data.get('summary') or '').strip(),
        'world_pressure': str(data.get('world_pressure') or '').strip(),
        'gm_next_move': str(data.get('gm_next_move') or '').strip(),
        'ally_findings': ally_findings,
        'close_leads': close_leads,
        'add_leads': add_leads,
        'add_hidden_clues': add_clues,
        'letter': letter,
    }


def compress_quest_facts_via_llm(
    pipeline,
    state: dict,
    cards: dict,
    quest: dict,
    *,
    current_day: str = '',
) -> dict:
    facts = list(quest.get('known_facts') or [])
    if len(facts) < 2:
        raise ValueError('Недостаточно фактов для сжатия.')
    sys_prompt = (
        'Ты архивариус канона расследования. Сожми список `known_facts` в 5–7 плотных канонических буллитов, '
        'СОХРАНЯЯ ВСЕ имена, даты, числа, приметы, улики и договорённости. '
        'СТРОГО группируй факты с одинаковым `known_by` — НИКОГДА не объединяй в один буллит факты с разным `known_by`, '
        'чтобы не нарушить границы знаний! Верни СТРОГО JSON:\n'
        '{"summary": str, "after_facts": [{"text": str, "date": "YYYY-MM-DD", "known_by": ["actor_id"], "pinned": bool}]}\n'
        + _BREVITY_RULES
    )
    payload = {'title': quest['title'], 'party_actors': quest['party_actors'], 'known_facts': facts}
    data = _dispatch_quest_json(
        pipeline,
        sys_prompt=sys_prompt,
        payload=payload,
        purpose='Квесты · сжатие доски фактов',
        temperature=0.1,
    )
    used: set[str] = set()
    after = []
    for i, f in enumerate(data.get('after_facts') or []):
        norm = _normalize_known_fact({**(f if isinstance(f, dict) else {'text': str(f)}), 'source': 'compressed'}, i, used, current_day)
        if norm:
            after.append(norm)
    if not after:
        raise ValueError('Модель не вернула сжатые факты.')
    return {'summary': str(data.get('summary') or '').strip(), 'before_facts': facts, 'after_facts': after}


def convert_graph_via_llm(
    pipeline,
    state: dict,
    cards: dict,
    *,
    line_id: str = '',
    node_id: str = '',
    current_day: str = '',
    blind_spoiler: bool = False,
) -> dict:
    base = build_quest_from_graph(
        state,
        line_id=line_id,
        node_id=node_id,
        current_day=current_day,
        protagonist_id=pipeline.campaign.protagonist.id,
    )
    sg = (state.get('world_state') or {}).get('story_graph') or {}
    source_blob = (sg.get('nodes') or {}).get(node_id) if node_id else {
        'line': (sg.get('lines') or {}).get(line_id),
        'nodes': [n for n in (sg.get('nodes') or {}).values() if isinstance(n, dict) and n.get('line_id') == line_id],
    }
    camp = pipeline.campaign
    sys_prompt = (
        'Разложи заготовку сюжетной ветки/узла графа на живой квест («Доску дела»). '
        'Не теряй имена и важные детали. Отдели публичную завязку/зацепки от секретов (`gm_truth`, `hidden_clues`). '
        'Верни СТРОГО JSON:\n'
        '{"title": str, "kind": "investigation"|"arc"|"mission"|"personal"|"politics", "premise": str, '
        '"gm_truth": str, "gm_next_move": str, "party_actors": [str], "related_actors": [str], '
        '"places": [str], "keywords": [str], "known_facts": [{"text": str, "date": "YYYY-MM-DD", "known_by": []}], '
        '"leads": [{"text": str}], "hidden_clues": [{"text": str, "trigger_places": [str], "trigger_actors": [str], '
        '"trigger_keywords": [str], "condition": str}], "world_pressure": str}\n'
        + _BREVITY_RULES
    )
    payload = {
        'current_date': current_day,
        'source': source_blob,
        'actors': _actors_brief(cards, camp.protagonist.id, camp.protagonist.name),
    }
    data = _dispatch_quest_json(
        pipeline,
        sys_prompt=sys_prompt,
        payload=payload,
        purpose='Квесты · перенос ветки графа (LLM)',
        temperature=0.25,
    )
    merged = {
        **base,
        **data,
        'source_graph_ref': base['source_graph_ref'],
        'linked_node_id': base['linked_node_id'],
        'blind_spoiler': bool(blind_spoiler),
    }
    sheets = (state.get('characters') or {}).get('sheets') or {}
    norm = normalize_quest(base['id'], merged, current_day=current_day)
    return _resolve_quest_actors(norm, cards, sheets, protagonist_id=camp.protagonist.id, protagonist_name=camp.protagonist.name)
