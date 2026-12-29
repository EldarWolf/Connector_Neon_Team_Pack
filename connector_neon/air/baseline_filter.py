"""Flexible native AIR dossier interceptor (`baseline_filter`).

Strips AIR's native `Personality:` and `Background:` spans inside `[Name extra details: ...]`
for NPCs whose `character_baselines[actor_id]['enabled']` is True, leaving visual appearance
and `Relationship to ...` intact.

Unlike Connector_Evo's fail-closed 400 crash on native text drift, Connector Neon excises
the span cleanly and records a warning in the report (visible in `/panel` Trace) so a live
game turn is never aborted by a minor edit in AIR.
"""
from dataclasses import dataclass, field
import re
import unicodedata

_BLOCK_START_RE = re.compile(r'(?m)^\[([^\r\n:\[\]]{1,160}?)(?:\s+extra)?\s+details:\s*')
_SPAN_RE = re.compile(r'(?m)^(Personality|Background|Relationship to [^\r\n:]+):\s*')
_AIR_STORY_TAIL_RE = re.compile(r'\r?\n\r?\n\*{3,}\r?\n\r?\n')
_AIR_HEADER_HINTS = ('[Current location:', 'Current datetime:', 'Recent/favorited entities', 'Your available abilities:')
_NATIVE_ABILITIES_LINES_RE = re.compile(r'(?mi)^[ \t]*(?:Your available abilities|Player class):[^\r\n]*(?:\r?\n)?')
_NATIVE_EQUIPPED_LINE_RE = re.compile(r'(?mi)^[ \t]*Your currently equipped items:[^\r\n]*(?:\r?\n)?')
_OPINION_TAG_RE = re.compile(r'[ \t]*\(\s*Opinion of you\s*:[^()]*\)', re.I)
_KEEP_META_PAREN_RE = re.compile(r'\(\s*(?:Faction|Health|mod|Status)\s*[:\s][^()]*\)', re.I)
_FACTIONS_BLOCK_START_RE = re.compile(r'(?m)^\[Factions:\s*', re.I)
_PLAYER_REP_RE = re.compile(r'Player\s+reputation\s*:', re.I)
_STANDALONE_PLAYER_REP_LINE_RE = re.compile(r'(?mi)^[ \t]*Player\s+reputation\s*:[^\r\n]*(?:\r?\n)?')
_SPOILER_FACTION_RE = re.compile(
    r'(?:тех,\s*кто\s*(?:скрывается|прячется)\s*(?:во|в)\s*(?:тьме|тени)'
    r'|those\s+who\s+slither\s+in\s+the\s+dark'
    r'|\bагарт\w*|\bagarthan\w*|\bшамбал\w*|\bshambhal\w*|\btwsitd\b)',
    re.I,
)


def _strip_air_story_tail(text: str) -> tuple[str, int]:
    """Remove AIR's un-filtered narrative recap tail appended after `\\n\\n***\\n\\n`.

    Connector Neon provides its own epistemically filtered memory and conversation_history;
    AIR's raw `***` tail frequently leaks prior-room scenes (e.g. bedroom scenes with absent NPCs).
    """
    if not text:
        return text, 0
    m = _AIR_STORY_TAIL_RE.search(text)
    if m is None:
        return text, 0
    head = text[:m.start()]
    if not any(hint in head for hint in _AIR_HEADER_HINTS):
        return text, 0
    removed = len(text) - m.start()
    return head.rstrip(), removed


def _fold(text: str) -> str:
    clean = unicodedata.normalize('NFKC', str(text or '')).casefold().replace('ё', 'е')
    return re.sub(r'\s+', ' ', clean).strip()


@dataclass
class BaselineFilterReport:
    replaced_actors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    stripped_story_tail_chars: int = 0
    stripped_factions_reputation_count: int = 0
    stripped_spoiler_factions: list[str] = field(default_factory=list)
    stripped_player_abilities_lines: int = 0
    stripped_equipped_items_lines: int = 0
    stripped_opinion_tags_count: int = 0
    visual_replaced_actors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            'replaced_actors': list(self.replaced_actors),
            'warnings': list(self.warnings),
            'stripped_story_tail_chars': int(self.stripped_story_tail_chars),
            'stripped_factions_reputation_count': int(self.stripped_factions_reputation_count),
            'stripped_spoiler_factions': list(self.stripped_spoiler_factions),
            'stripped_player_abilities_lines': int(self.stripped_player_abilities_lines),
            'stripped_equipped_items_lines': int(self.stripped_equipped_items_lines),
            'stripped_opinion_tags_count': int(self.stripped_opinion_tags_count),
            'visual_replaced_actors': list(self.visual_replaced_actors),
        }


def strip_native_equipped_items(native_context: str) -> tuple[str, int]:
    """Remove AIR's `Your currently equipped items:` line for the Writer (Arbiter keeps it)."""
    if not native_context:
        return native_context, 0
    cleaned, count = _NATIVE_EQUIPPED_LINE_RE.subn('', native_context)
    if count > 0:
        cleaned = re.sub(r'\n{3,}', '\n\n', cleaned).strip()
        return cleaned, count
    return native_context, 0


def strip_native_player_abilities(native_context: str) -> tuple[str, int]:
    """Remove AIR's `Player class:` and `Your available abilities:` lines for the Writer.

    The Blind Arbiter still receives the unstripped `filtered_native` so ability modifiers
    and roll arithmetic remain exact.
    """
    if not native_context:
        return native_context, 0
    cleaned, count = _NATIVE_ABILITIES_LINES_RE.subn('', native_context)
    if count > 0:
        cleaned = re.sub(r'\n{3,}', '\n\n', cleaned).strip()
        return cleaned, count
    return native_context, 0


def _split_top_level_semicolons(body: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    start = 0
    for idx, ch in enumerate(body):
        if ch == '(':
            depth += 1
        elif ch == ')':
            depth = max(0, depth - 1)
        elif ch == ';' and depth == 0:
            parts.append(body[start:idx])
            start = idx + 1
    parts.append(body[start:])
    return parts


def _strip_player_reputation_from_entry(entry: str) -> tuple[str, int]:
    cur = entry
    removed = 0
    while True:
        m = _PLAYER_REP_RE.search(cur)
        if m is None:
            break
        depth = 0
        stop = len(cur)
        for idx in range(m.end(), len(cur)):
            ch = cur[idx]
            if ch == '(':
                depth += 1
            elif ch == ')':
                if depth == 0:
                    stop = idx
                    break
                depth -= 1
        before = cur[:m.start()].rstrip(' \t;,')
        after = cur[stop:]
        cur = before + after
        removed += 1
    cur = re.sub(r'\s*\(\s*\)', '', cur)
    cur = re.sub(r'\s+\)', ')', cur)
    cur = re.sub(r'\s{2,}', ' ', cur)
    return cur.strip(), removed


def _sanitize_native_factions(text: str) -> tuple[str, int, list[str]]:
    if not text:
        return text, 0, []
    rep_removed = 0
    removed_spoilers: list[str] = []
    out_parts: list[str] = []
    cursor = 0
    pos = 0
    while True:
        m = _FACTIONS_BLOCK_START_RE.search(text, pos)
        if m is None:
            break
        start = m.start()
        depth = 0
        end = -1
        for idx in range(start, len(text)):
            ch = text[idx]
            if ch == '[':
                depth += 1
            elif ch == ']':
                depth -= 1
                if depth == 0:
                    end = idx + 1
                    break
        if end == -1:
            break
        out_parts.append(text[cursor:start])
        header = text[start:m.end()]
        body = text[m.end():end - 1]
        kept: list[str] = []
        for raw_entry in _split_top_level_semicolons(body):
            entry = raw_entry.strip()
            if not entry:
                continue
            if _SPOILER_FACTION_RE.search(entry):
                label = entry.split('(', 1)[0].strip()[:80]
                if label:
                    removed_spoilers.append(label)
                continue
            cleaned_entry, count = _strip_player_reputation_from_entry(entry)
            rep_removed += count
            if cleaned_entry:
                kept.append(cleaned_entry)
        if kept:
            out_parts.append(f"{header}{'; '.join(kept)}]")
            cursor = end
        else:
            # Drop the entire empty [Factions: ...] line (and a single trailing newline if present)
            drop_end = end
            if drop_end < len(text) and text[drop_end:drop_end + 2] == '\r\n':
                drop_end += 2
            elif drop_end < len(text) and text[drop_end] == '\n':
                drop_end += 1
            cursor = drop_end
        pos = end
    out_parts.append(text[cursor:])
    sanitized = ''.join(out_parts)
    sanitized, line_reps = _STANDALONE_PLAYER_REP_LINE_RE.subn('', sanitized)
    rep_removed += line_reps
    return sanitized, rep_removed, removed_spoilers


def _find_bracket_blocks(text: str) -> list[tuple[int, int, str, int]]:
    """Return list of (start, end, raw_name, body_start) for top-level `[Name details: ...]` blocks."""
    out = []
    pos = 0
    while True:
        m = _BLOCK_START_RE.search(text, pos)
        if m is None:
            break
        start = m.start()
        depth = 0
        end = -1
        for idx in range(start, len(text)):
            ch = text[idx]
            if ch == '[':
                depth += 1
            elif ch == ']':
                depth -= 1
                if depth == 0:
                    end = idx + 1
                    break
        if end == -1:
            break
        out.append((start, end, m.group(1).strip(), m.end()))
        pos = end
    return out


def _strip_personality_and_background(block_body: str, saved: dict, actor_id: str, warnings: list[str]) -> str:
    matches = list(_SPAN_RE.finditer(block_body))
    if not matches:
        return block_body

    cut_ranges: list[tuple[int, int]] = []
    for i, m in enumerate(matches):
        label = m.group(1)
        if label not in ('Personality', 'Background'):
            continue
        span_start = m.start()
        span_end = matches[i + 1].start() if i + 1 < len(matches) else len(block_body)
        native_val = block_body[m.end():span_end].strip()
        expected_key = 'native_personality' if label == 'Personality' else 'native_background'
        expected_val = str(saved.get(expected_key) or '').strip()
        if expected_val and _fold(native_val) != _fold(expected_val):
            warnings.append(f'{actor_id}: нативный текст {label} в AIR изменился (вырезан гибко).')
        cut_ranges.append((span_start, span_end))

    if not cut_ranges:
        return block_body

    result_parts = []
    cursor = 0
    for s, e in cut_ranges:
        result_parts.append(block_body[cursor:s])
        cursor = e
    result_parts.append(block_body[cursor:])
    return re.sub(r'\n{3,}', '\n\n', ''.join(result_parts)).strip()


def _strip_native_visual(block_body: str) -> str:
    """Replace AIR's static appearance/clothing prose while preserving meta tags and dossier spans."""
    m = _SPAN_RE.search(block_body)
    head = block_body[:m.start()] if m else block_body
    tail = block_body[m.start():].strip() if m else ''
    meta_tags = [tag.strip() for tag in _KEEP_META_PAREN_RE.findall(head) if tag.strip()]
    parts: list[str] = []
    if meta_tags:
        parts.append(' '.join(meta_tags))
    if tail:
        parts.append(tail)
    return '\n'.join(parts).strip()


def rewrite_native_context(
    native_context: str,
    *,
    baselines: dict[str, dict],
    cards: dict[str, dict],
) -> tuple[str, BaselineFilterReport]:
    """Strip AIR's raw `***` tail, factions reputation/spoilers, `(Opinion of you: ...)`,
    native Personality/Background, and optionally native visual/clothing prose per actor.
    """
    report = BaselineFilterReport()
    if not native_context:
        return native_context, report

    native_context, tail_chars = _strip_air_story_tail(native_context)
    report.stripped_story_tail_chars = tail_chars

    native_context, rep_count, spoiler_factions = _sanitize_native_factions(native_context)
    report.stripped_factions_reputation_count = rep_count
    report.stripped_spoiler_factions = spoiler_factions

    # Always strip AIR's `(Opinion of you: ...)` across the ENTIRE native context
    # (both character detail blocks and `Recent/favorited entities` lines).
    native_context, op_count = _OPINION_TAG_RE.subn('', native_context)
    if op_count:
        native_context = re.sub(r'[ \t]{2,}\(', ' (', native_context)
    report.stripped_opinion_tags_count = op_count

    blocks = _find_bracket_blocks(native_context)
    if not blocks:
        return native_context, report

    base_map = baselines if isinstance(baselines, dict) else {}
    active_ids = {
        aid: rec
        for aid, rec in base_map.items()
        if isinstance(rec, dict) and (rec.get('enabled') or rec.get('visual_override_enabled'))
    }

    # Build folded name -> actor_id index for NPCs with either dossier or visual override enabled
    name_to_id: dict[str, str] = {}
    for aid in active_ids:
        name_to_id[_fold(aid)] = aid
        card = cards.get(aid) if isinstance(cards.get(aid), dict) else {}
        if card.get('name'):
            name_to_id[_fold(card['name'])] = aid
        for alias in (card.get('aliases') or ()):
            if alias:
                name_to_id[_fold(alias)] = aid

    out_parts = []
    cursor = 0
    for start, end, raw_name, body_start in blocks:
        out_parts.append(native_context[cursor:start])
        header = native_context[start:body_start]
        body = native_context[body_start:end - 1]
        aid = name_to_id.get(_fold(raw_name))
        if aid is not None:
            rec = active_ids[aid]
            if rec.get('enabled'):
                body = _strip_personality_and_background(body, rec, aid, report.warnings)
                if aid not in report.replaced_actors:
                    report.replaced_actors.append(aid)
            if rec.get('visual_override_enabled'):
                body = _strip_native_visual(body)
                if aid not in report.visual_replaced_actors:
                    report.visual_replaced_actors.append(aid)

        body = re.sub(r'[ \t]{2,}', ' ', body)
        body = re.sub(r'\n{3,}', '\n\n', body).strip()
        out_parts.append(header + body + ']')
        cursor = end
    out_parts.append(native_context[cursor:])
    return ''.join(out_parts), report
