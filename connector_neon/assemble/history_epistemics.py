"""Epistemic boundary enforcement over AIR's native `conversation_history`.

AI Roguelite sends the last ~10 turns as a flat `conversation_history` array with no
location or witness metadata. When the player moves to another location or meets NPCs
who were NOT present in earlier turns, the LLM naturally leaks prior-room details
(food, jokes, private remarks) into the new NPCs' mouths.

Using Connector Neon's `turn_log` (`place_key` + `present` roster per turn), this module:
1. Identifies newcomers (`never_seen_in_history`) and `late_joiners` among currently
   present actors, plus `companions` who came along from the immediately preceding turn.
2. In `'auto'` mode, when a scene transition happens AND uninformed newcomers are present,
   trims older turns from the previous scene down to `keep_transition_turns` (default 1)
   so old-room chatter physically cannot leak, while preserving continuity when travelling
   alone or solely with companions from the previous scene.
3. In both `'auto'` and `'tag_only'` modes, stamps remaining history entries where current
   NPCs were absent with a compact epistemic header, and renders a priority-1
   `[ЭПИСТЕМИЧЕСКАЯ ГРАНИЦА ТЕКУЩЕЙ СЦЕНЫ]` prompt block.
"""
from copy import deepcopy
import re

HISTORY_ISOLATION_MODES = frozenset({'auto', 'tag_only', 'off'})
_MOVE_ACTION_RE = re.compile(r'^(?:go to|move to|travel to|walk to|enter|head to)\b', re.I)
_TRAVEL_CARD_RE = re.compile(
    r'^\s*(?:Вы\s+(?:прибываете|приходите|заходите|перемещаетесь)\s+в\b|You\s+(?:arrive|travel|enter|walk)\s+(?:at|in|to|into)\b)',
    re.I,
)


def _is_travel_card(item: dict) -> bool:
    if not isinstance(item, dict):
        return False
    p_txt = str(item.get('player') or item.get('player_input') or '').strip()
    s_txt = str(item.get('story') or '').strip()
    return (not p_txt) and bool(_TRAVEL_CARD_RE.match(s_txt))


def _actor_label(aid: str, cards: dict, sheets: dict) -> str:
    cd = cards.get(aid) if isinstance(cards.get(aid), dict) else {}
    sh = sheets.get(aid) if isinstance(sheets.get(aid), dict) else {}
    return str(cd.get('name') or sh.get('name') or aid)


def _place_leaf(place_key: str) -> str:
    parts = [p.strip() for p in str(place_key or '').split('->') if p.strip()]
    return parts[-1] if parts else ''


def apply_history_epistemics(
    *,
    history: list[dict],
    history_meta: list[dict | None],
    current_place_key: str,
    current_present: list[str],
    player_action: str = '',
    input_kind: str | None = None,
    cards: dict | None = None,
    sheets: dict | None = None,
    protagonist_id: str = 'player',
    mode: str = 'auto',
    keep_transition_turns: int = 1,
    keep_companion_turns: int = 4,
) -> tuple[list[dict], str, dict]:
    """Filter/annotate `conversation_history` and build `[ЭПИСТЕМИЧЕСКАЯ ГРАНИЦА]` block.

    Returns `(filtered_history, boundary_block_text, trace_report)`.
    """
    clean_mode = str(mode or 'auto').strip().lower()
    if clean_mode not in HISTORY_ISOLATION_MODES:
        clean_mode = 'auto'
    cards = cards or {}
    sheets = sheets or {}
    npcs_now = [a for a in (current_present or []) if a and a != protagonist_id]

    empty_report = {
        'mode': clean_mode,
        'original_turns': len(history or []),
        'kept_turns': len(history or []),
        'trimmed_count': 0,
        'scene_transition': False,
        'newcomers': [],
        'late_joiners': [],
        'companions': [],
    }
    if clean_mode == 'off' or not history or not npcs_now:
        return deepcopy(history or []), '', empty_report

    # Pair each history turn with its TurnLedger metadata (aligned by index)
    paired: list[tuple[int, dict, dict | None]] = []
    for idx, item in enumerate(history):
        meta = history_meta[idx] if idx < len(history_meta) else None
        paired.append((idx, item, meta))

    known_metas = [(idx, meta) for idx, _, meta in paired if isinstance(meta, dict)]
    if not known_metas:
        return deepcopy(history), '', empty_report

    # Determine per-NPC presence across matched history entries
    never_seen: list[str] = []
    late_joiners: list[str] = []
    companions: list[str] = []
    last_known_idx, last_meta = known_metas[-1]
    last_present = set(last_meta.get('present') or [])

    for aid in npcs_now:
        seen_indices = [idx for idx, m in known_metas if aid in set(m.get('present') or [])]
        if not seen_indices:
            never_seen.append(aid)
        else:
            if aid in last_present:
                companions.append(aid)
            # Present later in history, but missed at least 2 earlier known turns
            missed_before = sum(1 for idx, _ in known_metas if idx < seen_indices[0])
            if missed_before >= 2:
                late_joiners.append(aid)

    # Detect scene transition (move action, location change, or sharp roster turnover < 30% overlap)
    is_move_action = (
        (input_kind == 'ui_action' and bool(_MOVE_ACTION_RE.match((player_action or '').strip())))
        or bool(_MOVE_ACTION_RE.match((player_action or '').strip()))
    )
    last_place = str(last_meta.get('place_key') or '').strip()
    cur_place = str(current_place_key or '').strip()
    place_changed = bool(last_place and cur_place and last_place != cur_place)
    overlap_ratio = (len(set(npcs_now) & last_present) / len(npcs_now)) if (npcs_now and last_present) else 1.0
    roster_turnover = bool(last_present) and overlap_ratio < 0.30
    scene_transition = is_move_action or place_changed or roster_turnover

    # Step 1 (optional smart trim in 'auto' mode): ONLY trim when transitioning AND uninformed newcomers are present!
    keep_start_idx = 0
    if clean_mode == 'auto' and scene_transition and never_seen:
        real_keep_n = (
            max(1, int(keep_companion_turns))
            if companions
            else max(0, int(keep_transition_turns))
        )
        if real_keep_n == 0:
            # Keep only trailing travel cards if any
            keep_start_idx = len(paired)
            while keep_start_idx > 0 and _is_travel_card(paired[keep_start_idx - 1][1]):
                keep_start_idx -= 1
        else:
            real_seen = 0
            keep_start_idx = len(paired)
            for idx in range(len(paired) - 1, -1, -1):
                keep_start_idx = idx
                if not _is_travel_card(paired[idx][1]):
                    real_seen += 1
                    if real_seen >= real_keep_n:
                        break

    kept_pairs = paired[keep_start_idx:]
    trimmed_count = len(paired) - len(kept_pairs)

    # Step 2: Tag remaining history entries where currently present NPCs were absent
    filtered_history: list[dict] = []
    for _, item, meta in kept_pairs:
        item_copy = deepcopy(item) if isinstance(item, dict) else item
        if isinstance(item_copy, dict) and isinstance(meta, dict):
            turn_present = set(meta.get('present') or [])
            if turn_present:
                absent_now = [aid for aid in npcs_now if aid not in turn_present]
                if absent_now:
                    absent_names = ', '.join(_actor_label(a, cards, sheets) for a in absent_now)
                    leaf = _place_leaf(str(meta.get('place_key') or ''))
                    loc_part = f' · локация: «{leaf}»' if leaf else ''
                    tag = f'[РАНЕЕ{loc_part} · НЕ присутствовали и НЕ слышали: {absent_names}]\n'
                    if isinstance(item_copy.get('story'), str) and item_copy['story'].strip():
                        if not item_copy['story'].startswith('[РАНЕЕ'):
                            item_copy['story'] = tag + item_copy['story']
                    elif isinstance(item_copy.get('player'), str) and item_copy['player'].strip():
                        if not item_copy['player'].startswith('[РАНЕЕ'):
                            item_copy['player'] = tag + item_copy['player']
        filtered_history.append(item_copy)

    # Step 3: Build priority-1 epistemic boundary block for turn_block
    boundary_lines: list[str] = []
    if never_seen or late_joiners:
        boundary_lines.append('[ЭПИСТЕМИЧЕСКАЯ ГРАНИЦА ТЕКУЩЕЙ СЦЕНЫ — КТО ЧЕГО НЕ СЛЫШАЛ]')
        if never_seen:
            names_str = ', '.join(_actor_label(a, cards, sheets) for a in never_seen)
            prev_leaf = _place_leaf(last_place)
            prev_hint = f' (в том числе всё, что происходило в «{prev_leaf}»)' if prev_leaf and (place_changed or is_move_action or roster_turnover) else ''
            boundary_lines.append(
                f'- Только что встречены / НЕ присутствовали в предыдущих ходах: {names_str}.'
            )
            boundary_lines.append(
                f'- КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО вкладывать им в реплики, подколы, упрёки или мысли знание о словах, '
                f'шутках, еде, песнях или событиях из прошлых ходов{prev_hint} — они этого НЕ видели и НЕ слышали, '
                f'пока протагонист или спутник прямо не расскажет им об этом вслух в новой сцене!'
            )
        if late_joiners:
            lj_str = ', '.join(_actor_label(a, cards, sheets) for a in late_joiners)
            boundary_lines.append(
                f'- Присоединились позже по ходу сцены (не слышали раннюю часть разговора): {lj_str}.'
            )
        if companions:
            comp_str = ', '.join(_actor_label(a, cards, sheets) for a in companions)
            if scene_transition:
                prev_leaf = _place_leaf(last_place)
                from_hint = f' из «{prev_leaf}»' if prev_leaf and place_changed else ''
                boundary_lines.append(
                    f'- Пришли вместе с протагонистом{from_hint} и в курсе недавних событий: {comp_str} '
                    f'(НЕ изображай их так, будто они давно сидели в новой локации и ждали его возвращения!).'
                )
            else:
                boundary_lines.append(
                    f'- Были в прошлой сцене (в курсе недавних событий): {comp_str}.'
                )

    report = {
        'mode': clean_mode,
        'original_turns': len(history),
        'kept_turns': len(filtered_history),
        'trimmed_count': trimmed_count,
        'scene_transition': scene_transition,
        'newcomers': never_seen,
        'late_joiners': late_joiners,
        'companions': companions,
    }
    return filtered_history, '\n'.join(boundary_lines), report
