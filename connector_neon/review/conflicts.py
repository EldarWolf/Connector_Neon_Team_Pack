"""Ground conflict changes in a specific turn shared by the two participants."""
import re

from ..world.conflicts import list_conflicts, save_conflict

# Length-preserving translation lets us store the exact passage, including its original punctuation.
# Story hashes and Undo matching use their own, stricter normalization.
_TYPOGRAPHY = str.maketrans({
    'ё': 'е', 'Ё': 'Е',
    **dict.fromkeys('«»“”„‟', '"'),
    **dict.fromkeys('‘’‚', "'"),
    **dict.fromkeys('‐‑‒–—―−', '-'),
})


def _pair(rec):
    return {rec.get('actor_a'), rec.get('actor_b')}


def _present(pair, turn, pid):
    roster = turn.get('present_actors')
    return isinstance(roster, list) and pair <= set(roster) | {pid}


def scene_conflicts(state, turns, pid, current_day, leap_years):
    """Filter before limiting. A and B appearing in separate turns is insufficient."""
    items = list_conflicts(state, current_day=current_day, leap_years=leap_years)
    return [
        {'id': c['id'], 'actor_a': c['actor_a'], 'actor_b': c['actor_b'],
         'severity': c['severity'], 'status': c['effective_status'], 'summary': c['summary'][:180],
         'stored_status': c['status'], 'last_touched_on': c['last_touched_on'],
         'persistent': c['persistent'], 'idle_days': c['idle_days'], 'auto_cooled': c['auto_cooled']}
        for c in items if c['effective_status'] != 'resolved'
        and any(_present(_pair(c), t, pid) for t in turns)
    ][:20]


def _quote_turn(item, turns, pid, *, since='', fallback_day=''):
    quote = str(item.get('evidence') or '').strip().translate(_TYPOGRAPHY)
    if len(quote) >= 2 and quote[0] == quote[-1] and quote[0] in ('"', "'"):
        quote = quote[1:-1].strip()
    if not any(ch.isalpha() for ch in quote):
        return None
    pattern = r'\s+'.join(re.escape(word) for word in quote.split())
    if quote[0].isalnum():
        pattern = r'(?<!\w)' + pattern
    if quote[-1].isalnum():
        pattern += r'(?!\w)'
    matcher = re.compile(pattern, re.IGNORECASE)
    for t in turns:
        day = str(t.get('game_date') or fallback_day or '')[:10]
        if (day and since and day < since) or not _present(_pair(item), t, pid):
            continue
        story = str(t.get('story') or '')
        match = matcher.search(story.translate(_TYPOGRAPHY))
        if match:
            return {**t, 'evidence': story[match.start():match.end()]}
    return None


def _escalated(previous, proposed):
    order = ('tension', 'rift', 'hot')
    return proposed if proposed in order and order.index(proposed) > order.index(previous) else previous


def proposal(item, candidates, turns, pid, *, current_day=''):
    action = item['action']
    pair = _pair(item)
    if action == 'open':
        if not item.get('summary') or any(_pair(c) == pair for c in candidates):
            return None
        if any(isinstance(t.get('present_actors'), list) for t in turns):
            if not any(_present(pair, t, pid) for t in turns):
                return None
        # A model-provided id must never overwrite an unrelated record.
        return {**item, 'id': ''}
    if action not in ('cool', 'resolve', 'escalate'):
        return None
    match = next((c for c in candidates if c['id'] == item.get('id') and _pair(c) == pair), None)
    if not match:
        return None
    stored = match.get('stored_status') or ('active' if match.get('auto_cooled') else match['status'])
    if action == 'cool' and stored == 'cooling':
        return None
    source = _quote_turn(item, turns, pid, since=match.get('last_touched_on'), fallback_day=current_day)
    if not source or not source.get('call_id'):
        return None
    return {**item, 'actor_a': match['actor_a'], 'actor_b': match['actor_b'],
            'severity': _escalated(match['severity'], item['severity']) if action == 'escalate' else match['severity'],
            'previous_summary': match['summary'], 'previous_status': match['status'],
            'previous_auto_cooled': bool(match.get('auto_cooled')), 'evidence': source['evidence'],
            'evidence_call': source['call_id'], 'evidence_seq': source.get('seq')}


def apply_change(state, item, original, turns, pid, day):
    """Validate again against the stored review input, independently of draft edits."""
    action = str(item.get('action') or 'open').strip().lower()
    cid = str(item.get('id') or '').strip()
    current = (state.get('world_state') or {}).get('conflicts') or {}
    previous = {}
    evidence = str(item.get('evidence') or '').strip()
    if action == 'open':
        if any(_pair(c) == _pair(item) and c.get('status') != 'resolved' for c in current.values() if isinstance(c, dict)):
            raise ValueError('У этой пары уже есть конфликт. Сними отметку или обнови разбор.')
        cid = ''
    else:
        previous = original.get(cid)
        if (action not in ('cool', 'resolve', 'escalate') or not previous or previous != current.get(cid)
                or (action == 'cool' and previous.get('status') == 'cooling')
                or _pair(previous) != _pair(item) or previous.get('status') == 'resolved'):
            raise ValueError('Конфликт изменился. Сними отметку или обнови разбор.')
        source = _quote_turn(item, [t for t in turns if t.get('call_id') == item.get('evidence_call')], pid)
        if not source:
            raise ValueError('Для изменения конфликта нужна цитата из общего хода пары. Обнови разбор.')
        evidence = source['evidence']
        day = str(source.get('game_date') or day or '')[:10]
        if day and day < str(previous.get('last_touched_on') or previous.get('opened_on') or '')[:10]:
            raise ValueError('Этот ход старше последнего изменения конфликта.')
    severity = str(item.get('severity') or 'rift').lower()
    if action in ('cool', 'resolve'):
        severity = previous.get('severity') or 'tension'
    elif action == 'escalate':
        severity = _escalated(previous.get('severity') or 'tension', severity)
    return save_conflict(state, {
        'id': cid, 'actor_a': item['actor_a'], 'actor_b': item['actor_b'],
        'severity': severity, 'status': {'cool': 'cooling', 'resolve': 'resolved'}.get(action, 'active'),
        'summary': str(item.get('summary') or '').strip() or previous.get('summary', ''),
        'trigger': str(item.get('trigger') or '').strip() or previous.get('trigger', ''),
        'evidence': evidence,
    }, current_day=day)
