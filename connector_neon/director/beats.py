"""Beat identity and the observable boundary between a plan and a played event."""
from difflib import SequenceMatcher
import re


def ensure_current(beats):
    """Preserve pins and closed steps, give the writer and corrector the same target."""
    current = next((b for b in beats if b.get('status') == 'now'), None)
    if current is None:
        current = next((b for b in beats if b.get('status') in (None, 'next', 'pending')), None)
    for beat in beats:
        if beat is current:
            beat['status'] = 'now'
        elif beat.get('status') == 'now':
            beat['status'] = 'next'
    return current


def plan_rows(beats):
    return [{k: beat[k] for k in ('id', 'status', 'pinned', 'text', 'completion', 'focus', 'quote') if k in beat}
            for beat in beats]


def duplicate_step(text, beats, *, ignore=None):
    def words(value):
        return re.findall(r'\w+', value.casefold().replace('ё', 'е'))

    candidate = words(text)
    for other in beats:
        if other is ignore:
            continue
        tokens = words(other.get('text') or '')
        if tokens == candidate or (min(len(tokens), len(candidate)) >= 5 and
                                   SequenceMatcher(None, tokens, candidate, autojunk=False).ratio() >= .85):
            return True
    return False


def beat_fields(value, cast, *, default_focus=None):
    """Incomplete model output cannot silently turn a verifiable step into plain prose."""
    if not isinstance(value, dict):
        return None
    text, completion = value.get('text'), value.get('completion')
    if not isinstance(text, str) or not text.strip() or not isinstance(completion, str) or not completion.strip():
        return None
    focus = value.get('focus', default_focus or [])
    if not isinstance(focus, list) or not all(isinstance(a, str) for a in focus):
        return None
    return dict(text=text.strip(), completion=completion.strip(),
                focus=list(dict.fromkeys(a for a in focus if a in cast)))
