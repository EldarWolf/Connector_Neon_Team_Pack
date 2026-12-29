"""Epistemic-first hybrid episode retrieval with Evo's calibrated temporal decay.

Decay invariants:
- HALF_LIFE_DAYS = 7 (standard episodes), SETTLED_HALF_LIFE_DAYS = 3 (completed/cancelled commitments)
- IMPORTANT_FLOOR = 0.55 (important memories never cool below 55% and never drop out)
- COLD_LIMIT = 0.20 (episodes below 20% warmth are dropped UNLESS `tied_to_topic`)
- `pinned` episodes bypass decay and COLD_LIMIT completely
- Score blending: `final = value * (0.8 + 0.2 * weight) + 0.6 * weight`
"""
from collections import Counter
import math
import re

from ..world.calendar import days_between

HALF_LIFE_DAYS = 7.0
SETTLED_HALF_LIFE_DAYS = 3.0
IMPORTANT_FLOOR = 0.55
COLD_LIMIT = 0.20
SELECTOR_BONUS = 1.5

# Common speech and stage directions often start sentences in dialogue.
# Exclude them before stemming, especially from the capitalized-name bonus.
_DIALOGUE_WORDS = frozenset("""
ага вот там тут это этою этой этот этого этих этим эту как что где когда пока если зачем почему потому
который которая которое которые чтобы кто чей уже ещё еще надо можно тоже только даже очень просто будто
для без или при над под так тогда потом сейчас здесь меня мне мой моя мою мои тебе себя его её нее неё
него тебя нам вам вас они она оно ему ней них свой своя свои свою своей своих своего
твой твои твою твоя наш ваши чем ведь давай будет буду было были быть один раз два нет
можешь могу может сказал говорит знаю знаешь снова опять
""".split())

_WORD_RE = re.compile(r'[a-zа-яё0-9]{3,}', re.I)
_PROPER_RE = re.compile(r'\b[A-ZА-ЯЁ][a-zа-яё]{2,}\b')


def _stem(word: str) -> str:
    w = word.lower()
    if len(w) > 6:
        return w[:6]
    if len(w) > 4:
        return w[:4]
    return w


def tokenize(text: str, *, stop_words: frozenset[str] = frozenset()) -> set[str]:
    out: set[str] = set()
    for m in _WORD_RE.finditer(text or ''):
        w = m.group(0).lower()
        if w not in stop_words:
            out.add(_stem(w))
    return out


def proper_names(text: str, *, stop_words: frozenset[str] = frozenset()) -> set[str]:
    return {
        m.group(0).lower()
        for m in _PROPER_RE.finditer(text or '')
        if m.group(0).lower() not in stop_words
    }


def _date(value):
    if isinstance(value, dict):
        value = value.get('date')
    return str(value or '')[:10]


def is_readable(
    event: dict,
    *,
    present_actors: set[str],
    protagonist_id: str,
    current_day: str = '',
    undo_calls: set | frozenset = frozenset(),
) -> bool:
    """Strict epistemic & temporal visibility gate executed BEFORE scoring."""
    if not isinstance(event, dict):
        return False
    if event.get('retired') or (undo_calls and undo_calls.intersection(event.get('source_calls') or [])):
        return False

    if current_day and any(_date(event.get(k)) > current_day[:10]
                           for k in ('available_from', 'date', 'game_date', 'game_date_end')):
        return False

    visibility, known = memory_access(event, present_actors | {protagonist_id})
    return bool(known) or visibility in ('public', 'unspecified')


def memory_access(event, listeners):
    """Only explicit knowledge grants access. Subjects are relevance hints, not witnesses."""
    visibility = str(event.get('visibility') or '').strip().lower()
    known = sorted({str(a) for a in event.get('known_by') or [] if a} & listeners)
    if event.get('secret') or visibility == 'secret':
        return 'secret', known
    if visibility == 'restricted':
        return 'restricted', known
    if event.get('public') or visibility == 'public':
        return 'public', known
    return ('restricted' if event.get('known_by') else 'unspecified'), known


def event_warmth(
    event: dict,
    current_day: str,
    *,
    important_ids: set | frozenset = frozenset(),
    leap_years: bool = False,
) -> float | None:
    """Compute warmth in [0.0, 1.0] using Evo's 7/3-day half-life and 0.55 important floor."""
    ev_id = event.get('id')
    is_important = bool(event.get('important')) or (ev_id in important_ids) or (str(ev_id) in important_ids)
    ev_day = _date(event.get('game_date_end') or event.get('game_date') or event.get('date') or event.get('available_from'))
    if not ev_day or not current_day:
        return IMPORTANT_FLOOR if is_important else None

    diff = days_between(ev_day, current_day[:10], leap_years=leap_years)
    if diff is None:
        return IMPORTANT_FLOOR if is_important else None
    age_days = max(0.0, float(diff))
    is_settled = (event.get('kind') == 'commitment') and (event.get('status') in ('completed', 'cancelled'))
    half_life = SETTLED_HALF_LIFE_DAYS if is_settled else HALF_LIFE_DAYS
    weight = math.pow(0.5, age_days / half_life) if age_days > 0 else 1.0
    if is_important:
        weight = max(IMPORTANT_FLOOR, weight)
    return round(weight, 4)


def rank_episodes(events: list[dict], **kwargs) -> list[tuple[float, dict]]:
    return rank_episodes_explained(events, **kwargs)[0]


def rank_episodes_explained(
    events: list[dict],
    *,
    query: str,
    present_actors: set[str],
    protagonist_id: str,
    current_day: str = '',
    stop_words: frozenset[str] = frozenset(),
    important_ids: set | frozenset = frozenset(),
    leap_years: bool = False,
    limit: int = 18,
    semantic_scores: dict[int, float] | None = None,
    selector_ids: set[int] | frozenset[int] = frozenset(),
    scene_hint: str = '',
    undo_calls: set | frozenset = frozenset(),
) -> tuple[list[tuple[float, dict]], dict]:
    """Filter epistemically, apply Evo temporal decay & COLD_LIMIT, and rank."""
    stop_words = stop_words | _DIALOGUE_WORDS
    q_tokens = tokenize(query, stop_words=stop_words)
    q_names = proper_names(query, stop_words=stop_words)
    name_stems = {_stem(w) for w in q_names}
    context_tokens = tokenize(scene_hint, stop_words=stop_words) - q_tokens
    sem = semantic_scores or {}

    pinned, scored, cold = [], [], []
    readable = []
    counts = Counter()
    for ev in events:
        if is_readable(ev, present_actors=present_actors, protagonist_id=protagonist_id,
                       current_day=current_day, undo_calls=undo_calls):
            text = str(ev.get('text') or ev.get('summary') or '')
            tokens = tokenize(text, stop_words=stop_words)
            counts.update(tokens & q_tokens)
            readable.append((ev, text, tokens))
    hidden = len(events) - len(readable)

    for ev, text, ev_tokens in readable:
        ev_names = proper_names(text, stop_words=stop_words)
        participants = set(ev.get('participants') or []) | set(ev.get('subjects') or [])
        if not participants:
            participants = set(ev.get('known_by') or [])

        word_hits = len(q_tokens & ev_tokens)
        name_hits = len(q_names & ev_names)
        eid = ev.get('id')
        raw_sem = float(sem.get(eid, 0.0))
        boosted = eid in selector_ids and not ev.get('pinned')
        # Rare terms (a craftsperson, a named technique) can be more specific than
        # an entire scene about the same cast. Count only the readable corpus.
        rare = {w for w in ev_tokens & q_tokens if (len(w) >= 5 or w in name_stems)
                and counts[w] <= len(readable) * .04}
        topic_bonus = min(2.4, 1.6 * len(rare))
        scene_bonus = min(1.0, .25 * sum(len(w) >= 5 for w in context_tokens & ev_tokens))

        lexical = min(4.0, word_hits * 0.6)
        name_bonus = min(3.5, name_hits * 1.5)
        actor_overlap = min(2.0, len(present_actors & participants) * 0.7)
        value = lexical + name_bonus + actor_overlap + raw_sem * 4.0 + topic_bonus + scene_bonus

        tied_to_topic = bool(rare) or word_hits >= 2 or name_hits >= 1 or raw_sem >= 0.45
        weight = event_warmth(ev, current_day, important_ids=important_ids, leap_years=leap_years)

        # Cooling cutoff: drop cold episodes unless directly tied to topic
        if weight is not None:
            final = value * (0.8 + 0.2 * weight) + 0.6 * weight
        else:
            final = value

        bucket = scored
        if ev.get('pinned'):
            bucket, final = pinned, 100.0
        elif weight is not None and weight < COLD_LIMIT and not tied_to_topic:
            bucket = cold
            boosted = False
        elif boosted:
            final += SELECTOR_BONUS
        bucket.append((round(final, 3), ev, {
            'lexical': round(lexical, 3), 'name_bonus': name_bonus, 'actor_overlap': round(actor_overlap, 3),
            'topic_bonus': topic_bonus, 'scene_bonus': round(scene_bonus, 2),
            'selector_bonus': SELECTOR_BONUS if boosted else 0,
            'semantic': raw_sem, 'selector_boost': boosted, 'tied_to_topic': tied_to_topic,
            'warmth': round(weight, 5) if weight is not None else None,
            'important': bool(ev.get('important') or eid in important_ids or str(eid) in important_ids),
        }))

    def explain(row, status):
        score, ev, factors = row
        return {
            'id': ev.get('id'), 'kind': ev.get('kind') or 'episode',
            'date': str(ev.get('game_date') or ev.get('date') or ev.get('game_date_end') or '')[:10],
            'snippet': str(ev.get('text') or ev.get('summary') or '')[:140],
            'status': status, 'final_score': score, **factors,
        }

    scored.sort(key=lambda row: (-row[0], -int(row[1].get('id') or 0)))
    cold.sort(key=lambda row: (-row[2]['warmth'], -row[0]))
    slots = max(0, limit - len(pinned))
    winners = pinned + scored[:slots]
    result = [(score, ev) for score, ev, _ in winners]
    return result, {
        'total_readable': len(pinned) + len(scored) + len(cold),
        'total_epistemic_hidden': hidden, 'total_cold': len(cold),
        'selected': [explain(row, 'pinned' if row[1].get('pinned') else 'selected') for row in winners[:24]],
        'selected_ids': [ev.get('id') for _, ev in result],
        'runner_up': [explain(row, 'runner_up') for row in scored[slots:slots + 8]],
        'cold_dropped': [explain(row, 'cold_dropped') for row in cold[:6]],
    }
