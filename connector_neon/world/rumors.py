"""Structured Rumors engine ("испорченный телефон" & epistemic rumor circles).

Key invariants:
- 100% backward compatible with legacy flat rumor items ({id, text, status}).
- Strict epistemic circles with asymmetric valves:
    * MONASTERY_CIRCLES flow freely among themselves by spread speed.
    * INWARD_ONLY_CIRCLES (ashen_wolves, wolves_first) receive monastery rumors
      with a delay, but rumors originating inside them NEVER leak out automatically.
    * ISOLATED_CIRCLES (antagonists) never exchange rumors automatically either way.
    * EXTERNAL_CIRCLES (regional, campaign) receive only wide/fast monastery rumors.
- Strict 1-layer battle output: `note` and `truth` are NEVER included in selected
  scene rumors, Writer prompt, Director context, Arbiter block, or trace selected list.
- Zero extra LLM calls during live turns: mutations happen only in Day Tick (opt-in)
  or upon creation/update in Scene Review (opt-in).
"""
from __future__ import annotations

import hashlib
import re
import uuid
from collections import OrderedDict
from typing import Iterable

from ..campaign.schema import CalendarConfig
from ..memory.model import utc_now
from ..names import _compile_name_patterns
from .calendar import add_days, days_between

ALL_CIRCLES: dict[str, str] = OrderedDict([
    ('black_eagles', 'Чёрные Орлы'),
    ('blue_lions', 'Синие Львы'),
    ('golden_deer', 'Золотые Олени'),
    ('church', 'Церковь и рыцари Сейрос'),
    ('other', 'Монастырь (слуги, гости, прочие)'),
    ('ashen_wolves', 'Пепельные Волки (Бездна)'),
    ('wolves_first', 'Золотые Волки Айдена'),
    ('antagonists', 'Антагонисты'),
    ('regional', 'Регионы Фодлана'),
    ('campaign', 'Спутники и внешний лагерь'),
])

MONASTERY_CIRCLES: tuple[str, ...] = (
    'black_eagles',
    'blue_lions',
    'golden_deer',
    'church',
    'other',
)
INWARD_ONLY_CIRCLES: tuple[str, ...] = ('ashen_wolves', 'wolves_first')
ISOLATED_CIRCLES: tuple[str, ...] = ('antagonists',)
EXTERNAL_CIRCLES: tuple[str, ...] = ('regional', 'campaign')
CLOSED_CIRCLES: tuple[str, ...] = INWARD_ONLY_CIRCLES + ISOLATED_CIRCLES

# Deterministic monastery spread priority: common hallways/church first, then houses
_MONASTERY_SPREAD_ORDER: tuple[str, ...] = (
    'other',
    'church',
    'black_eagles',
    'blue_lions',
    'golden_deer',
)

VALID_TRUTHS = {'true', 'partial', 'false', 'unknown'}
VALID_SPREADS = {'none', 'slow', 'normal', 'fast'}
VALID_STATUSES = {'active', 'paused', 'closed', 'archived'}
BLOCKED_SCENE_TAGS = {'combat', 'stealth', 'intimate'}

STAGE_LABELS = {
    'fresh': 'свежий',
    'circulating': 'в обороте',
    'fading': 'утихает',
    'expired': 'истёк',
}

_WORD_RE = re.compile(r'[a-zа-яё0-9]{4,}', re.IGNORECASE)
_STOPWORDS = {
    'этот', 'этого', 'этой', 'этим', 'этих', 'быть', 'была', 'было', 'были', 'будет',
    'очень', 'чтобы', 'после', 'перед', 'между', 'через', 'потом', 'теперь', 'когда',
    'будто', 'якобы', 'говорят', 'ходит', 'слух', 'слухи', 'шепчутся', 'рассказывают',
    'монастыре', 'монастыря', 'академии', 'только', 'всегда', 'никогда', 'можно',
    'нужно', 'своего', 'своей', 'своих', 'себя', 'себе', 'него', 'неё', 'них', 'кого',
    'просто', 'пока', 'даже', 'если', 'хотя', 'почти', 'вчера', 'сегодня', 'утром',
}


def _clean_str(val) -> str:
    return str(val or '').strip()


def _clean_str_list(val) -> list[str]:
    if isinstance(val, str):
        parts = [s.strip() for s in val.replace('\n', ',').split(',') if s.strip()]
        return list(dict.fromkeys(parts))
    if isinstance(val, (list, tuple, set)):
        out = [str(x).strip() for x in val if str(x).strip()]
        return list(dict.fromkeys(out))
    return []


def _clip(text: str, limit: int) -> str:
    s = _clean_str(text)
    if len(s) <= limit:
        return s
    head = s[:limit].rstrip()
    min_pos = int(limit * 0.55)
    best = max((head.rfind(ch) for ch in ('.', '!', '?', '…')), default=-1)
    if best >= min_pos:
        return head[:best + 1].strip()
    sp = head.rfind(' ')
    return (head[:sp].rstrip(' ,;:-—') + '…') if sp >= min_pos else (head + '…')


def _normalize_status(raw) -> str:
    st = _clean_str(raw).lower()
    if st in ('open', ''):
        return 'active'
    if st in ('retired', 'expired'):
        return 'archived'
    return st if st in VALID_STATUSES else 'active'


def _normalize_fade_days(raw, *, default: int | None = 14) -> int | None:
    if raw is None or raw == '':
        return default
    if raw is False:
        return None
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return default
    if n <= 0:
        return None
    return max(3, min(60, n))


def _normalize_versions(raw) -> list[dict]:
    out: list[dict] = []
    if not isinstance(raw, list):
        return out
    seen: set[str] = set()
    for v in raw:
        if isinstance(v, str):
            txt = v.strip()
            if txt and txt not in seen:
                seen.add(txt)
                out.append({'text': txt, 'circle': '', 'circles': [], 'added_on': '', 'stage': ''})
            continue
        if not isinstance(v, dict):
            continue
        txt = _clean_str(v.get('text'))
        if not txt or txt in seen:
            continue
        seen.add(txt)
        circles = [c for c in _clean_str_list(v.get('circles')) if c in ALL_CIRCLES]
        circle = _clean_str(v.get('circle'))
        if circle and circle not in ALL_CIRCLES:
            circle = ''
        if circle and circle not in circles:
            circles.insert(0, circle)
        elif not circle and circles:
            circle = circles[0]
        out.append({
            'text': txt,
            'circle': circle,
            'circles': circles,
            'added_on': _clean_str(v.get('added_on') or v.get('date'))[:10],
            'stage': _clean_str(v.get('stage')),
        })
    return out


def _normalize_reactions(raw) -> list[dict]:
    out: list[dict] = []
    if not isinstance(raw, list):
        return out
    seen: set[tuple[str, str]] = set()
    for rc in raw:
        if not isinstance(rc, dict):
            continue
        who = _clean_str(rc.get('who'))
        what = _clean_str(rc.get('what') or rc.get('text'))
        if not who or not what:
            continue
        sig = (who, what)
        if sig in seen:
            continue
        seen.add(sig)
        out.append({
            'who': who,
            'what': what,
            'triggered': bool(rc.get('triggered', False)),
        })
    return out


def _normalize_with_aiden(raw) -> list[str]:
    if raw is True:
        return ['__all__']
    if not raw:
        return []
    return _clean_str_list(raw)


def compute_rumor_lifecycle(
    started_at: str,
    fade_days: int | None,
    current_day: str,
    calendar: CalendarConfig | None = None,
) -> tuple[str, int | None, int | None]:
    """Return `(stage, age_days, life_pct)` deterministically from game dates."""
    leap = bool(getattr(calendar, 'leap_years', False))
    s_day = _clean_str(started_at)[:10]
    c_day = _clean_str(current_day)[:10]
    age: int | None = None
    if s_day and c_day:
        diff = days_between(s_day, c_day, leap_years=leap)
        if diff is not None:
            age = max(0, diff)

    if age is None:
        return ('circulating', None, None)

    if fade_days is None or fade_days <= 0:
        stage = 'fresh' if age <= 2 else 'circulating'
        return (stage, age, None)

    pct = int(round((age / float(fade_days)) * 100))
    if age > fade_days:
        return ('expired', age, min(100, pct))
    ratio = age / float(fade_days)
    if ratio < 0.30:
        return ('fresh', age, pct)
    if ratio < 0.80:
        return ('circulating', age, pct)
    return ('fading', age, min(100, pct))


def select_surface_version(rumor: dict, heard_circles: set[str] | None = None) -> tuple[str, str, str]:
    """Pick the text to surface for a rumor given its lifecycle stage and present circles.

    Returns `(surface_text, surface_source, version_circle)`.
    """
    orig = _clean_str(rumor.get('text'))
    versions = rumor.get('versions') or []
    stage = _clean_str(rumor.get('stage') or 'circulating')
    if not versions:
        return (orig, 'original', '')

    # Fresh rumors normally surface their original wording unless a circle-specific version matches.
    if stage == 'fresh':
        if heard_circles:
            for v in reversed(versions):
                vc = set(v.get('circles') or ([] if not v.get('circle') else [v['circle']]))
                if vc and (vc & heard_circles):
                    return (v['text'], 'version', v.get('circle') or next(iter(vc & heard_circles)))
        return (orig, 'original', '')

    # Circulating / fading: prefer latest version matching present circles, otherwise latest version.
    if heard_circles:
        for v in reversed(versions):
            vc = set(v.get('circles') or ([] if not v.get('circle') else [v['circle']]))
            if vc and (vc & heard_circles):
                return (v['text'], 'version', v.get('circle') or next(iter(vc & heard_circles)))
    last = versions[-1]
    return (last['text'], 'version', last.get('circle') or '')


def normalize_rumor(
    raw: dict,
    *,
    rid: str = '',
    current_day: str = '',
    calendar: CalendarConfig | None = None,
) -> dict:
    """Normalize a raw rumor dict (including legacy flat entries) and compute derived fields."""
    d = dict(raw) if isinstance(raw, dict) else {}
    rumor_id = _clean_str(rid or d.get('id')) or f'rm_{uuid.uuid4().hex[:8]}'
    text = _clean_str(d.get('text') or d.get('summary'))
    title = _clean_str(d.get('title')) or (_clip(text, 64) if text else rumor_id)
    status = _normalize_status(d.get('status'))
    truth = _clean_str(d.get('truth') or 'unknown').lower()
    if truth not in VALID_TRUTHS:
        truth = 'unknown'
    spread = _clean_str(d.get('spread') or 'normal').lower()
    if spread not in VALID_SPREADS:
        spread = 'normal'

    raw_circles = _clean_str_list(d.get('circles'))
    circles = [c for c in raw_circles if c in ALL_CIRCLES]
    is_legacy = not raw_circles and not d.get('started_at') and not d.get('title')

    started_at = _clean_str(d.get('started_at') or d.get('date'))[:10]
    if 'fade_days' in d and d.get('fade_days') is not None:
        fade_days = _normalize_fade_days(d.get('fade_days'), default=14)
    else:
        # Legacy entries without started_at/fade_days stay circulating until revised
        fade_days = None if is_legacy and not started_at else 14

    versions = _normalize_versions(d.get('versions'))
    reactions = _normalize_reactions(d.get('reactions'))
    with_aiden = _normalize_with_aiden(d.get('with_aiden'))
    about = _clean_str_list(d.get('about'))
    promoted = _clean_str_list(d.get('promoted_circles'))

    stage, age_days, life_pct = compute_rumor_lifecycle(started_at, fade_days, current_day, calendar)
    surface_text, surface_source, version_circle = select_surface_version(
        {'text': text, 'versions': versions, 'stage': stage}
    )

    origin = _clean_str(d.get('origin') or d.get('source') or ('legacy' if is_legacy else 'manual'))

    return {
        'id': rumor_id,
        'kind': 'rumor',
        'title': title,
        'text': text,
        'versions': versions,
        'truth': truth,
        'note': _clean_str(d.get('note')),
        'about': about,
        'circles': circles,
        'spread': spread,
        'reactions': reactions,
        'started_at': started_at,
        'fade_days': fade_days,
        'with_aiden': with_aiden,
        'status': status,
        'promoted_circles': promoted,
        'origin': origin,
        'source': origin,
        'updated_at': _clean_str(d.get('updated_at')),
        'legacy': is_legacy,
        # Derived view fields
        'stage': stage,
        'stage_label': STAGE_LABELS.get(stage, stage),
        'age_days': age_days,
        'life_pct': life_pct,
        'surface_text': surface_text,
        'surface_source': surface_source,
        'version_circle': version_circle,
    }


def _stored_rumor_fields(norm: dict) -> dict:
    """Strip derived view-only fields before persisting to state['rumors']['items']."""
    return {
        'id': norm['id'],
        'kind': 'rumor',
        'title': norm['title'],
        'text': norm['text'],
        'versions': norm['versions'],
        'truth': norm['truth'],
        'note': norm['note'],
        'about': norm['about'],
        'circles': norm['circles'],
        'spread': norm['spread'],
        'reactions': norm['reactions'],
        'started_at': norm['started_at'],
        'fade_days': norm['fade_days'],
        'with_aiden': norm['with_aiden'],
        'status': norm['status'],
        'promoted_circles': norm['promoted_circles'],
        'origin': norm['origin'],
        'source': norm['source'],
        'updated_at': norm['updated_at'] or utc_now(),
    }


def _raw_items_map(state: dict) -> dict:
    raw = (state.get('rumors') or {}).get('items')
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, list):
        return {str(x.get('id') or f'rm_{i}'): x for i, x in enumerate(raw) if isinstance(x, dict)}
    return {}


def list_rumors(
    state: dict,
    *,
    current_day: str = '',
    calendar: CalendarConfig | None = None,
    status: str | None = None,
) -> list[dict]:
    items = _raw_items_map(state)
    out: list[dict] = []
    for rid, raw in items.items():
        if not isinstance(raw, dict):
            continue
        norm = normalize_rumor(raw, rid=str(rid), current_day=current_day, calendar=calendar)
        if status and norm['status'] != status:
            continue
        out.append(norm)
    stage_rank = {'fresh': 0, 'circulating': 1, 'fading': 2, 'expired': 3}
    status_rank = {'active': 0, 'paused': 1, 'closed': 2, 'archived': 3}
    out.sort(key=lambda r: (
        status_rank.get(r['status'], 9),
        stage_rank.get(r['stage'], 9),
        r['age_days'] if r['age_days'] is not None else 999,
        r['title'].lower(),
    ))
    return out


def save_rumor(
    state: dict,
    item: dict,
    *,
    current_day: str = '',
    origin: str = 'manual',
    calendar: CalendarConfig | None = None,
) -> dict:
    if not isinstance(item, dict):
        raise ValueError('Запись слуха должна быть словарём.')
    rumors_root = state.setdefault('rumors', {})
    items = rumors_root.get('items')
    if not isinstance(items, dict):
        items = _raw_items_map(state)
        rumors_root['items'] = items

    rid = _clean_str(item.get('id')) or f'rm_{uuid.uuid4().hex[:8]}'
    existing = items.get(rid) if isinstance(items.get(rid), dict) else {}
    merged = {**existing, **item, 'id': rid}

    if not _clean_str(merged.get('text')):
        if _clean_str(merged.get('title')):
            merged['text'] = _clean_str(merged['title'])
        else:
            raise ValueError('Нужен текст слуха.')

    if not _clean_str(merged.get('started_at')) and current_day:
        merged['started_at'] = _clean_str(current_day)[:10]

    # Support optional initial_version shorthand (from TwoStepReview)
    init_ver = _clean_str(merged.pop('initial_version', ''))
    if init_ver and init_ver != _clean_str(merged.get('text')):
        vers = list(merged.get('versions') or [])
        if not any(isinstance(v, dict) and _clean_str(v.get('text')) == init_ver for v in vers):
            first_circles = _clean_str_list(merged.get('circles'))
            vers.append({
                'text': init_ver,
                'circle': first_circles[0] if first_circles else '',
                'circles': first_circles[:2],
                'added_on': _clean_str(merged.get('started_at') or current_day)[:10],
                'stage': 'fresh',
            })
        merged['versions'] = vers

    if not _clean_str(merged.get('origin')):
        merged['origin'] = origin or 'manual'
    merged['updated_at'] = utc_now()

    norm = normalize_rumor(merged, rid=rid, current_day=current_day, calendar=calendar)
    items[rid] = _stored_rumor_fields(norm)
    return norm


def delete_rumor(state: dict, rid: str) -> bool:
    items = (state.get('rumors') or {}).get('items')
    if not isinstance(items, dict) or rid not in items:
        return False
    del items[rid]
    return True


def apply_rumor_update(
    state: dict,
    update: dict,
    *,
    current_day: str = '',
    calendar: CalendarConfig | None = None,
) -> dict | None:
    """Apply an incremental update (from TwoStepReview or API) to an existing rumor."""
    if not isinstance(update, dict):
        return None
    rid = _clean_str(update.get('rumor_id') or update.get('id'))
    items = (state.get('rumors') or {}).get('items')
    if not rid or not isinstance(items, dict) or rid not in items:
        return None

    cur = normalize_rumor(items[rid], rid=rid, current_day=current_day, calendar=calendar)
    changed = False

    # 1. Mark heard/discussed with Aiden (per-NPC list or __all__)
    wa_in = update.get('with_aiden')
    if wa_in is True:
        if '__all__' not in cur['with_aiden']:
            cur['with_aiden'].append('__all__')
            changed = True
    elif wa_in:
        for aid in _clean_str_list(wa_in):
            if aid not in cur['with_aiden']:
                cur['with_aiden'].append(aid)
                changed = True
    for aid in _clean_str_list(update.get('add_with_aiden')):
        if aid not in cur['with_aiden']:
            cur['with_aiden'].append(aid)
            changed = True

    # 2. Mark reactions triggered
    trig = set(_clean_str_list(update.get('triggered_reactions') or update.get('trigger_reactions')))
    if trig:
        for rc in cur['reactions']:
            if rc['who'] in trig and not rc['triggered']:
                rc['triggered'] = True
                changed = True

    # 3. Add explicit circle(s) (e.g. someone spilled a secret in-scene)
    for c in _clean_str_list(update.get('add_circles')):
        if c in ALL_CIRCLES and c not in cur['circles']:
            cur['circles'].append(c)
            changed = True

    # 4. Add distorted version
    add_ver = update.get('add_version')
    if isinstance(add_ver, dict) and _clean_str(add_ver.get('text')):
        vtxt = _clean_str(add_ver['text'])
        vcircle = _clean_str(add_ver.get('circle'))
        if vcircle not in ALL_CIRCLES:
            vcircle = cur['circles'][0] if cur['circles'] else ''
        vcircles = [c for c in _clean_str_list(add_ver.get('circles')) if c in ALL_CIRCLES]
        if vcircle and vcircle not in vcircles:
            vcircles.insert(0, vcircle)
        if not any(v['text'] == vtxt for v in cur['versions']) and vtxt != cur['text']:
            cur['versions'].append({
                'text': vtxt,
                'circle': vcircle,
                'circles': vcircles,
                'added_on': _clean_str(current_day)[:10],
                'stage': cur['stage'],
            })
            changed = True

    # 5. Status change
    new_status = _clean_str(update.get('status') or update.get('set_status'))
    if new_status:
        norm_st = _normalize_status(new_status)
        if norm_st != cur['status']:
            cur['status'] = norm_st
            changed = True

    if changed:
        cur['updated_at'] = utc_now()
        items[rid] = _stored_rumor_fields(cur)
    return normalize_rumor(items[rid], rid=rid, current_day=current_day, calendar=calendar)


def promote_rumor_to_reputation(
    state: dict,
    rumor_id: str,
    circle_id: str,
    *,
    note_text: str = '',
    current_day: str = '',
) -> dict:
    """Soft bridge: weave a viral rumor into a reputation circle without blind overwrite."""
    items = (state.get('rumors') or {}).get('items')
    if not isinstance(items, dict) or rumor_id not in items:
        raise KeyError(rumor_id)
    rumor = normalize_rumor(items[rumor_id], rid=rumor_id, current_day=current_day)

    rep_root = state.setdefault('rumors', {}).setdefault('reputation', {})
    circles = rep_root.get('circles')
    if not isinstance(circles, dict):
        circles = {}
        rep_root['circles'] = circles
    circle = circles.get(circle_id)
    if not isinstance(circle, dict):
        raise ValueError('Круг репутации не найден.')

    addition = _clean_str(note_text) or rumor['surface_text'] or rumor['text']
    if not addition:
        raise ValueError('Нужен текст для добавления в репутацию.')

    prev_text = _clean_str(circle.get('text'))
    if addition not in prev_text:
        sep = ' ' if (not prev_text or prev_text.endswith(('.', '!', '?', '…'))) else '. '
        circle['text'] = f'{prev_text}{sep}{addition}'.strip() if prev_text else addition

    on_day = _clean_str(current_day)[:10] or _clean_str((state.get('scene') or {}).get('clock'))[:10]
    history = circle.get('history')
    if not isinstance(history, list):
        history = []
        circle['history'] = history
    history.append({
        'on': on_day,
        'text': circle['text'],
        'why': f'Из слуха «{rumor["title"]}»',
    })
    circle['why'] = f'Обновлено из слуха «{rumor["title"]}»'
    circle['updated_at'] = utc_now()

    if circle_id not in rumor['promoted_circles']:
        rumor['promoted_circles'].append(circle_id)
    rumor['updated_at'] = utc_now()
    items[rumor_id] = _stored_rumor_fields(rumor)
    return dict(circle)


# ---------------------------------------------------------------------------
# Epistemic circles & asymmetric spread
# ---------------------------------------------------------------------------

def actor_circle_map(cards: dict | None, actors: Iterable[str], sheets: dict | None = None) -> dict[str, set[str]]:
    """Return `{actor_id: set_of_circle_ids}` for given actor IDs."""
    cards = cards if isinstance(cards, dict) else {}
    sheets = sheets if isinstance(sheets, dict) else {}
    result: dict[str, set[str]] = {}
    for aid in actors or ():
        aid_s = _clean_str(aid)
        if not aid_s:
            continue
        card = cards.get(aid_s) if isinstance(cards.get(aid_s), dict) else {}
        sheet = sheets.get(aid_s) if isinstance(sheets.get(aid_s), dict) else {}
        cs: set[str] = set()
        for cand in (card.get('group'), card.get('faction'), sheet.get('faction')):
            c = _clean_str(cand)
            if c in ALL_CIRCLES:
                cs.add(c)
        for extra in _clean_str_list(card.get('circles') or sheet.get('circles')):
            if extra in ALL_CIRCLES:
                cs.add(extra)
        if not cs:
            cs.add('other')
        result[aid_s] = cs
    return result


def actor_circles(cards: dict | None, actors: Iterable[str], sheets: dict | None = None) -> set[str]:
    """Return the union of all rumor circles represented by `actors`."""
    out: set[str] = set()
    for cs in actor_circle_map(cards, actors, sheets=sheets).values():
        out.update(cs)
    return out


def _effective_rumor_circles(rumor: dict) -> set[str]:
    """Circles that know this rumor. Legacy entries without circles fall back to monastery-only."""
    if rumor['circles']:
        return set(rumor['circles'])
    # Legacy fallback: monastery circles only (NEVER closed/isolated circles)
    return set(MONASTERY_CIRCLES)


def plan_spread_step(
    rumor: dict,
    current_day: str,
    *,
    calendar: CalendarConfig | None = None,
) -> list[str]:
    """Compute which new circles a rumor naturally spreads into on `current_day`.

    Enforces asymmetric epistemic valves:
    - Rumors originating inside `ashen_wolves`, `wolves_first`, or `antagonists`
      (with NO monastery circles) NEVER leak outward automatically.
    - `antagonists` NEVER receives or sends rumors automatically.
    - Monastery rumors flow within `MONASTERY_CIRCLES` by `spread` speed, enter
      `INWARD_ONLY_CIRCLES` with a delay, and reach `EXTERNAL_CIRCLES` only when wide.
    """
    if rumor['status'] != 'active':
        return []
    spread = rumor['spread']
    if spread == 'none':
        return []
    if rumor['stage'] == 'expired':
        return []

    cur = set(rumor['circles'])
    if not cur:
        return []

    monastery_set = set(MONASTERY_CIRCLES)
    has_monastery = bool(cur & monastery_set)
    # Closed-circle valve: if the rumor has NOT entered the monastery, it stays sealed.
    if not has_monastery:
        return []

    age = rumor['age_days']
    if age is None:
        age = 1
    if age <= 0:
        return []

    added: list[str] = []

    # 1. Spread inside monastery circles
    missing_monastery = [c for c in _MONASTERY_SPREAD_ORDER if c not in cur]
    if missing_monastery:
        if spread == 'fast':
            added.extend(missing_monastery[:2])
        elif spread == 'normal':
            added.extend(missing_monastery[:1])
        elif spread == 'slow' and age >= 2 and (age % 2 == 0):
            added.extend(missing_monastery[:1])

    projected = cur | set(added)
    monastery_count = len(projected & monastery_set)

    # 2. One-way inward valve: Monastery -> ashen_wolves / wolves_first (with delay)
    inward_min_age = {'fast': 1, 'normal': 2, 'slow': 3}.get(spread, 2)
    if age >= inward_min_age:
        for ic in INWARD_ONLY_CIRCLES:
            if ic not in projected:
                added.append(ic)
                projected.add(ic)
                # Slow/normal add at most 1 inward circle per day
                if spread != 'fast':
                    break

    # 3. External valve: Monastery (>= 3 circles) -> regional / campaign
    if monastery_count >= 3 and (spread == 'fast' or (spread == 'normal' and age >= 4)):
        for ec in EXTERNAL_CIRCLES:
            if ec not in projected:
                added.append(ec)
                projected.add(ec)
                break

    # Safety assertion: NEVER auto-add isolated circles
    added = [c for c in added if c not in ISOLATED_CIRCLES and c not in cur]
    return list(dict.fromkeys(added))


def project_rumors_day_tick(
    state: dict,
    start_day: str,
    end_day: str,
    *,
    calendar: CalendarConfig | None = None,
    protagonist_id: str = '',
) -> list[dict]:
    """Project deterministic rumor spread, expiration, and optional reputation promotion rows."""
    leap = bool(getattr(calendar, 'leap_years', False))
    span = days_between(start_day, end_day, leap_years=leap)
    if span is None or span < 0:
        span = 0
    rows: list[dict] = []

    raw_items = _raw_items_map(state)
    # Simulate sequentially across days in the window without mutating `state`
    sim_circles: dict[str, list[str]] = {}
    expired_seen: set[str] = set()

    for rid, raw in raw_items.items():
        if not isinstance(raw, dict):
            continue
        norm0 = normalize_rumor(raw, rid=str(rid), current_day=start_day, calendar=calendar)
        if norm0['status'] != 'active':
            continue
        sim_circles[norm0['id']] = list(norm0['circles'])

    for step_i in range(1 if span else 0, span + 1):
        day = add_days(start_day, step_i, leap_years=leap) or end_day
        for rid, raw in raw_items.items():
            if not isinstance(raw, dict):
                continue
            cur_circles = sim_circles.get(str(rid))
            if cur_circles is None:
                continue
            sim_raw = {**raw, 'circles': list(cur_circles)}
            norm = normalize_rumor(sim_raw, rid=str(rid), current_day=day, calendar=calendar)
            if norm['status'] != 'active':
                continue

            if norm['stage'] == 'expired':
                if norm['id'] not in expired_seen:
                    expired_seen.add(norm['id'])
                    rows.append({
                        'id': f"rumor_expire:{norm['id']}:{day}",
                        'kind': 'rumor_expire',
                        'date': day,
                        'rumor_id': norm['id'],
                        'title': norm['title'],
                        'text': norm['surface_text'] or norm['text'],
                        'age_days': norm['age_days'],
                        'fade_days': norm['fade_days'],
                        'requires': [],
                    })
                continue

            new_circles = plan_spread_step(norm, day, calendar=calendar)
            if new_circles:
                sim_circles[norm['id']] = list(dict.fromkeys(cur_circles + new_circles))
                rows.append({
                    'id': f"rumor_spread:{norm['id']}:{day}",
                    'kind': 'rumor_spread',
                    'date': day,
                    'rumor_id': norm['id'],
                    'title': norm['title'],
                    'add_circles': new_circles,
                    'circles_after': list(sim_circles[norm['id']]),
                    'text': f"Распространяется в: {', '.join(ALL_CIRCLES.get(c, c) for c in new_circles)}",
                    'requires': [],
                })

    # Optional reputation promotion candidates on the target day (opt-in, unchecked by default in UI)
    rep_circles = ((state.get('rumors') or {}).get('reputation') or {}).get('circles') or {}
    if isinstance(rep_circles, dict) and rep_circles:
        for rid, raw in raw_items.items():
            if not isinstance(raw, dict):
                continue
            norm = normalize_rumor(
                {**raw, 'circles': sim_circles.get(str(rid), raw.get('circles') or [])},
                rid=str(rid),
                current_day=end_day,
                calendar=calendar,
            )
            if norm['status'] != 'active' or norm['stage'] == 'expired':
                continue
            if protagonist_id and protagonist_id not in norm['about']:
                continue
            if (norm['age_days'] or 0) < 3 or len(norm['circles']) < 2:
                continue
            # Match a reputation circle overlapping rumor circles that wasn't promoted yet
            rumor_cset = set(norm['circles'])
            for rep_cid, rep_obj in rep_circles.items():
                if not isinstance(rep_obj, dict) or rep_cid in norm['promoted_circles']:
                    continue
                rep_groups = set(_clean_str_list(rep_obj.get('groups')))
                if rep_groups & rumor_cset:
                    rows.append({
                        'id': f"rumor_promote:{norm['id']}:{rep_cid}:{end_day}",
                        'kind': 'rumor_promote',
                        'date': end_day,
                        'rumor_id': norm['id'],
                        'circle_id': rep_cid,
                        'circle_label': _clean_str(rep_obj.get('label') or rep_cid),
                        'title': norm['title'],
                        'text': norm['surface_text'] or norm['text'],
                        'default_selected': False,
                        'requires': [],
                    })
                    break

    return rows


def rumors_eligible_for_mutation(
    state: dict,
    current_day: str,
    *,
    calendar: CalendarConfig | None = None,
    limit: int = 4,
) -> list[dict]:
    """Return active rumors ready for an opt-in 'telephone game' mutation on `current_day`."""
    out: list[dict] = []
    day_s = _clean_str(current_day)[:10]
    for rm in list_rumors(state, current_day=day_s, calendar=calendar, status='active'):
        if rm['stage'] == 'expired' or rm['spread'] == 'none':
            continue
        if not rm['circles']:
            continue
        # Skip if already mutated today
        if any(v.get('added_on') == day_s for v in rm['versions']):
            continue
        # Eligible if circulating/fading, or fresh with multiple circles / already spreading
        age = rm['age_days']
        if rm['stage'] in ('circulating', 'fading') or (age is not None and age >= 1 and len(rm['circles']) >= 2):
            out.append(rm)
    # Prioritize rumors with fewer versions and active spread
    out.sort(key=lambda r: (
        len(r['versions']),
        0 if r['stage'] == 'circulating' else 1,
        -(len(r['circles'])),
        r['id'],
    ))
    return out[:max(0, int(limit))]


def apply_rumor_tick_row(state: dict, row: dict, day: str) -> dict | None:
    """Apply a single Day Tick rumor row (`rumor`, `rumor_spread`, `rumor_expire`, `rumor_mutate`, `rumor_promote`)."""
    kind = _clean_str(row.get('kind'))
    if kind == 'rumor_spread':
        return apply_rumor_update(
            state,
            {'rumor_id': row.get('rumor_id'), 'add_circles': row.get('add_circles') or []},
            current_day=day,
        )
    if kind == 'rumor_expire':
        return apply_rumor_update(
            state,
            {'rumor_id': row.get('rumor_id'), 'status': 'archived'},
            current_day=day,
        )
    if kind == 'rumor_mutate':
        txt = _clean_str(row.get('text'))
        if not txt:
            return None
        return apply_rumor_update(
            state,
            {
                'rumor_id': row.get('rumor_id'),
                'add_version': {
                    'text': txt,
                    'circle': _clean_str(row.get('circle')),
                    'circles': _clean_str_list(row.get('circles') or ([row['circle']] if row.get('circle') else [])),
                },
            },
            current_day=day,
        )
    if kind == 'rumor_promote':
        return promote_rumor_to_reputation(
            state,
            _clean_str(row.get('rumor_id')),
            _clean_str(row.get('circle_id')),
            note_text=_clean_str(row.get('text')),
            current_day=day,
        )
    if kind == 'rumor':
        payload = {
            'title': _clean_str(row.get('title')),
            'text': _clean_str(row.get('text')),
            'truth': _clean_str(row.get('truth') or 'unknown'),
            'note': _clean_str(row.get('note')),
            'about': _clean_str_list(row.get('about')),
            'circles': _clean_str_list(row.get('circles')),
            'spread': _clean_str(row.get('spread') or 'normal'),
            'fade_days': row.get('fade_days', 14),
            'reactions': row.get('reactions') or [],
            'started_at': _clean_str(day)[:10],
            'origin': _clean_str(row.get('origin') or 'day_tick'),
        }
        return save_rumor(state, payload, current_day=day, origin=payload['origin'])
    return None


# ---------------------------------------------------------------------------
# Scene selection & strict 1-layer rendering
# ---------------------------------------------------------------------------

def ego_rumor_budget(ego_rumors: int) -> int:
    val = max(1, min(10, int(ego_rumors)))
    if val <= 2:
        return 0
    if val <= 5:
        return 1
    if val <= 8:
        return 2
    return 3


def _tokenize(text: str) -> set[str]:
    words = _WORD_RE.findall(_clean_str(text).lower().replace('ё', 'е'))
    out: set[str] = set()
    for w in words:
        if w in _STOPWORDS:
            continue
        # Light Russian stem prefix (first 5 chars) for robust inflected matching
        out.add(w[:6] if len(w) >= 6 else w)
    return out


def _recent_text(recent_turns: list | tuple, max_turns: int = 2) -> str:
    parts: list[str] = []
    for t in list(recent_turns or [])[-max_turns:]:
        if isinstance(t, dict):
            parts.append(_clean_str(t.get('content') or t.get('text') or t.get('story')))
        elif isinstance(t, str):
            parts.append(t)
    return ' '.join(p for p in parts if p)


def _match_direct_mention(
    rumor: dict,
    player_text: str,
    recent_blob: str,
    about_patterns: dict[str, list[re.Pattern]],
) -> tuple[bool, bool, float]:
    """Return `(player_hit, recent_hit, overlap_score)`."""
    p_low = _clean_str(player_text).lower().replace('ё', 'е')
    r_low = _clean_str(recent_blob).lower().replace('ё', 'е')
    rumor_tokens = _tokenize(f"{rumor['title']} {rumor['text']} {rumor['surface_text']}")
    if not rumor_tokens:
        return (False, False, 0.0)

    p_tokens = _tokenize(p_low)
    r_tokens = _tokenize(r_low)
    p_overlap = len(rumor_tokens & p_tokens)
    r_overlap = len(rumor_tokens & r_tokens)

    about_in_player = any(
        any(pat.search(p_low) for pat in about_patterns.get(aid, ()))
        for aid in rumor['about']
    ) if p_low else False

    player_hit = (p_overlap >= 2) or (p_overlap >= 1 and about_in_player)
    recent_hit = (r_overlap >= 3)
    score = p_overlap * 1.5 + (1.0 if about_in_player else 0.0) + r_overlap * 0.5
    return (player_hit, recent_hit, score)


def _public_rumor_view(
    rumor: dict,
    *,
    surface_text: str,
    surface_source: str,
    version_circle: str,
    heard_by: list[str],
    active_reactions: list[dict],
    reason: str,
    score: float,
) -> dict:
    """Strictly 1-layer public dict: NEVER includes `note` or `truth`."""
    return {
        'id': rumor['id'],
        'title': rumor['title'],
        'text': surface_text,
        'stage': rumor['stage'],
        'stage_label': rumor['stage_label'],
        'age_days': rumor['age_days'],
        'fade_days': rumor['fade_days'],
        'circles': list(rumor['circles']),
        'heard_by': list(heard_by),
        'about': list(rumor['about']),
        'reactions': [{'who': rc['who'], 'what': rc['what']} for rc in active_reactions],
        'reason': reason,
        'surface_source': surface_source,
        'version_circle': version_circle,
        'score': round(score, 3),
    }


def select_scene_rumors(
    state: dict,
    cards: dict | None,
    *,
    present: Iterable[str],
    player_text: str = '',
    recent_turns: list | tuple = (),
    context_tags: Iterable[str] = (),
    current_day: str = '',
    place_key: str = '',
    ego_rumors: int = 5,
    recently_surfaced_ids: Iterable[str] = (),
    calendar: CalendarConfig | None = None,
    limit_override: int | None = None,
    protagonist_id: str = '',
) -> dict:
    """Select epistemically valid, non-spammy rumors for a live scene.

    Returns `{selected: [...], skipped: [{id, title, reason}], budget: int, blocked_reason: str}`.
    Selected items are strictly stripped of `note` and `truth`.
    """
    pid_clean = _clean_str(protagonist_id)
    present_list = [a for a in _clean_str_list(present) if a != pid_clean]
    tags = {t.lower() for t in _clean_str_list(context_tags)}
    budget = max(0, int(limit_override)) if limit_override is not None else ego_rumor_budget(ego_rumors)

    if tags & BLOCKED_SCENE_TAGS:
        return {'selected': [], 'skipped': [], 'budget': 0, 'blocked_reason': 'scene_tag'}
    if not present_list:
        return {'selected': [], 'skipped': [], 'budget': 0, 'blocked_reason': 'solo_scene'}

    sheets = (state.get('characters') or {}).get('sheets') or {}
    actor_cmap = actor_circle_map(cards, present_list, sheets=sheets)
    recent_ids = set(_clean_str_list(recently_surfaced_ids))
    recent_blob = _recent_text(recent_turns, max_turns=2)

    # Precompile name patterns for `about` actors across active rumors
    active_rumors = list_rumors(state, current_day=current_day, calendar=calendar, status='active')
    about_patterns: dict[str, list[re.Pattern]] = {}
    cards_dict = cards if isinstance(cards, dict) else {}
    for rm in active_rumors:
        for aid in rm['about']:
            if aid in about_patterns:
                continue
            card = cards_dict.get(aid) if isinstance(cards_dict.get(aid), dict) else {}
            sh = sheets.get(aid) if isinstance(sheets.get(aid), dict) else {}
            names = [n for n in (card.get('name'), sh.get('name'), aid) if _clean_str(n)]
            aliases = _clean_str_list(card.get('aliases'))
            pats = _compile_name_patterns(names + aliases)
            about_patterns[aid] = pats

    present_set = set(present_list)
    skipped: list[dict] = []
    candidates: list[tuple[tuple, dict]] = []

    for rm in active_rumors:
        rm_circles = _effective_rumor_circles(rm)
        heard_by = [aid for aid in present_list if actor_cmap.get(aid, set()) & rm_circles]
        if not heard_by:
            skipped.append({'id': rm['id'], 'title': rm['title'], 'reason': 'circle_mismatch'})
            continue

        player_hit, recent_hit, overlap_score = _match_direct_mention(rm, player_text, recent_blob, about_patterns)

        if rm['stage'] == 'expired' and not player_hit:
            skipped.append({'id': rm['id'], 'title': rm['title'], 'reason': 'expired'})
            continue

        if rm['id'] in recent_ids and not player_hit:
            skipped.append({'id': rm['id'], 'title': rm['title'], 'reason': 'cooldown'})
            continue

        # Level-2 anti-repeat: with_aiden
        discussed = set(rm['with_aiden'])
        if '__all__' in discussed:
            undiscussed_heard = []
        else:
            undiscussed_heard = [aid for aid in heard_by if aid not in discussed]
        if not undiscussed_heard and not player_hit:
            skipped.append({'id': rm['id'], 'title': rm['title'], 'reason': 'already_discussed'})
            continue
        effective_heard = undiscussed_heard if undiscussed_heard else heard_by

        # When ego budget is 0, only direct player mentions may pass (up to 1)
        if budget <= 0 and not player_hit:
            skipped.append({'id': rm['id'], 'title': rm['title'], 'reason': 'ego_zero'})
            continue

        heard_circles: set[str] = set()
        for aid in effective_heard:
            heard_circles.update(actor_cmap.get(aid, set()))
        surface_text, surface_source, version_circle = select_surface_version(rm, heard_circles)

        active_reactions = [
            rc for rc in rm['reactions']
            if not rc['triggered'] and rc['who'] in effective_heard
        ]

        about_present = bool(set(rm['about']) & present_set)
        stage_weight = {'fresh': 3.0, 'circulating': 2.0, 'fading': 1.0, 'expired': 0.5}.get(rm['stage'], 1.5)
        legacy_penalty = -0.8 if rm['legacy'] else 0.0

        if player_hit:
            tier = 4
            reason = 'direct_mention'
        elif active_reactions:
            tier = 3
            reason = 'reaction'
        elif recent_hit or about_present:
            tier = 2
            reason = 'about_present' if about_present else 'recent_topic'
        else:
            tier = 1
            reason = 'circle_chatter'

        score = tier * 10.0 + stage_weight + overlap_score + (1.5 if active_reactions else 0.0) + legacy_penalty
        tie = hashlib.sha256(f'{current_day}:{place_key}:{rm["id"]}'.encode('utf-8')).hexdigest()

        pub = _public_rumor_view(
            rm,
            surface_text=surface_text,
            surface_source=surface_source,
            version_circle=version_circle,
            heard_by=effective_heard,
            active_reactions=active_reactions,
            reason=reason,
            score=score,
        )
        # Sort key: higher tier/score first, deterministic tie-breaker ascending
        candidates.append(((-tier, -score, tie), pub))

    candidates.sort(key=lambda pair: pair[0])

    # Effective cap: if budget == 0, allow at most 1 direct player mention
    cap = budget if budget > 0 else 1
    selected: list[dict] = []
    for _, pub in candidates:
        if len(selected) < cap:
            selected.append(pub)
        else:
            skipped.append({'id': pub['id'], 'title': pub['title'], 'reason': 'budget'})

    blocked_reason = ''
    if budget <= 0 and not selected:
        blocked_reason = 'ego_zero'

    return {
        'selected': selected,
        'skipped': skipped,
        'budget': budget,
        'blocked_reason': blocked_reason,
    }


def render_rumors_for_writer(
    selected: list[dict],
    name_map: dict[str, str] | None = None,
    *,
    max_chars: int = 1200,
) -> str:
    """Render public-only rumor block for PromptV2 turn_block (NEVER includes note/truth)."""
    if not selected:
        return ''
    nmap = name_map or {}
    header = (
        '[СЛУХИ В КРУГАХ ПРИСУТСТВУЮЩИХ]\n'
        '(Это молва и пересказы, не доказанный факт. NPC относятся к ним в рамках своего характера; '
        'поднять слух могут только указанные в «в курсе», и только если это уместно по ходу сцены.)'
    )
    lines = [header]
    total = len(header)
    for item in selected:
        if not isinstance(item, dict):
            continue
        title = _clean_str(item.get('title'))
        text = _clean_str(item.get('text'))
        if not text:
            continue
        stage_lbl = STAGE_LABELS.get(_clean_str(item.get('stage')), _clean_str(item.get('stage_label') or 'в обороте'))
        heard = [nmap.get(aid, aid) for aid in (item.get('heard_by') or [])]
        heard_s = f' (в курсе: {", ".join(heard)})' if heard else ''
        prefix = f'«{title}» [{stage_lbl}] — ' if title and not text.startswith(title) else f'[{stage_lbl}] '
        entry = f'- {prefix}{_clip(text, 340)}{heard_s}'
        for rc in (item.get('reactions') or [])[:2]:
            who_name = nmap.get(rc.get('who', ''), rc.get('who', ''))
            what = _clip(rc.get('what', ''), 180)
            if who_name and what:
                entry += f'\n  ↳ Реакция ({who_name}): {what}'
        if total + len(entry) + 1 > max_chars and len(lines) > 1:
            break
        lines.append(entry)
        total += len(entry) + 1
    return '\n'.join(lines) if len(lines) > 1 else ''


def render_rumors_for_director(
    selected: list[dict],
    name_map: dict[str, str] | None = None,
) -> list[str]:
    """Render compact public-only rumor lines for Scene Director context (no note/truth)."""
    if not selected:
        return []
    nmap = name_map or {}
    out: list[str] = []
    for item in selected:
        if not isinstance(item, dict):
            continue
        title = _clean_str(item.get('title'))
        text = _clean_str(item.get('text'))
        if not text:
            continue
        stage_lbl = STAGE_LABELS.get(_clean_str(item.get('stage')), 'в обороте')
        heard = [nmap.get(aid, aid) for aid in (item.get('heard_by') or [])]
        heard_s = f' [в курсе: {", ".join(heard)}]' if heard else ''
        line = f'«{title}» ({stage_lbl}, молва — не факт): {_clip(text, 240)}{heard_s}'
        rc_parts = []
        for rc in (item.get('reactions') or [])[:2]:
            who_name = nmap.get(rc.get('who', ''), rc.get('who', ''))
            what = _clip(rc.get('what', ''), 140)
            if who_name and what:
                rc_parts.append(f'{who_name}: {what}')
        if rc_parts:
            line += ' | Реакции: ' + '; '.join(rc_parts)
        out.append(line)
    return out
