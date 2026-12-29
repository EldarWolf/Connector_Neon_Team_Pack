"""Setting-agnostic game calendar, weekday anchor, and agenda engine for Connector Neon.

Supports both non-leap 365-day fantasy calendars (e.g. Fodlan) and standard Gregorian
leap-year calendars, driven strictly by `CampaignConfig.calendar`.
"""
from datetime import date, timedelta
import re

from ..campaign.schema import CalendarConfig

MONTH_LENGTHS_365 = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
WEEKDAYS_RU = ('Понедельник', 'Вторник', 'Среда', 'Четверг', 'Пятница', 'Суббота', 'Воскресенье')
_GREGORIAN_RU = (
    'Январь', 'Февраль', 'Март', 'Апрель', 'Май', 'Июнь',
    'Июль', 'Август', 'Сентябрь', 'Октябрь', 'Ноябрь', 'Декабрь',
)
DEFAULT_NOTICE = {'birthday': 3, 'feast': 5, 'trial': 5, 'mission': 3}


def has_custom_months(calendar: CalendarConfig) -> bool:
    return tuple(calendar.month_names) != _GREGORIAN_RU


def render_calendar_months_rule(calendar: CalendarConfig) -> str:
    if not has_custom_months(calendar):
        return ''
    pairs = [
        f'{i + 1:02d} ({_GREGORIAN_RU[i]}) → {calendar.month_label(i + 1)}'
        for i in range(min(12, len(calendar.month_names)))
    ]
    return (
        'Месяцы календаря мира (в репликах NPC и повествовании ВСЕГДА переводи числовые даты и земные месяцы '
        'в местные названия, например «2-й день Луны Гирлянд» вместо «2 июня»): '
        + '; '.join(pairs) + '.'
    )


def _parse_ymd(text: str) -> tuple[int, int, int] | None:
    s = str(text or '').strip()[:10]
    parts = s.split('-')
    if len(parts) != 3:
        return None
    try:
        y, m, d = int(parts[0]), int(parts[1]), int(parts[2])
    except ValueError:
        return None
    if not (1 <= y <= 9999 and 1 <= m <= 12 and 1 <= d <= 31):
        return None
    return y, m, d


def date_ordinal(date_str: str, *, leap_years: bool = False) -> int | None:
    ymd = _parse_ymd(date_str)
    if ymd is None:
        return None
    y, m, d = ymd
    if leap_years:
        try:
            return date(y, m, d).toordinal()
        except ValueError:
            return None
    if d > MONTH_LENGTHS_365[m - 1]:
        return None
    return (y - 1) * 365 + sum(MONTH_LENGTHS_365[:m - 1]) + (d - 1)


def add_days(date_str: str, delta: int, *, leap_years: bool = False) -> str | None:
    ord_val = date_ordinal(date_str, leap_years=leap_years)
    if ord_val is None:
        return None
    target = ord_val + int(delta)
    if leap_years:
        try:
            return date.fromordinal(target).isoformat()
        except ValueError:
            return None
    if target < 0:
        return None
    year_zero, rem = divmod(target, 365)
    year = year_zero + 1
    for m_idx, m_len in enumerate(MONTH_LENGTHS_365):
        if rem < m_len:
            return f'{year:04d}-{m_idx + 1:02d}-{rem + 1:02d}'
        rem -= m_len
    return None


def days_between(older: str, newer: str, *, leap_years: bool = False) -> int | None:
    o1 = date_ordinal(older, leap_years=leap_years)
    o2 = date_ordinal(newer, leap_years=leap_years)
    if o1 is None or o2 is None:
        return None
    return o2 - o1


def weekday_for_date(date_str: str, anchor: dict | None, *, leap_years: bool = False) -> int | None:
    if not isinstance(anchor, dict) or not anchor.get('date') or anchor.get('weekday') is None:
        return None
    diff = days_between(str(anchor['date']), date_str, leap_years=leap_years)
    if diff is None:
        return None
    return (int(anchor['weekday']) + diff) % 7


def format_human_date(date_str: str, calendar: CalendarConfig, *, anchor: dict | None = None) -> str:
    ymd = _parse_ymd(date_str)
    if ymd is None:
        return str(date_str or '')
    y, m, d = ymd
    month_lbl = calendar.month_label(m)
    wd = weekday_for_date(date_str, anchor, leap_years=calendar.leap_years)
    wd_prefix = f'{WEEKDAYS_RU[wd]}, ' if wd is not None else ''
    return f'{wd_prefix}{d} {month_lbl} {y}'


def time_of_day_hint(date_str: str, time_str: str) -> str:
    """Return a season-aware Russian time-of-day label so models stop treating evening as deep night."""
    t = str(time_str or '').strip()
    m_hm = re.match(r'^(\d{1,2}):(\d{2})$', t)
    if not m_hm:
        return ''
    h, m = int(m_hm.group(1)), int(m_hm.group(2))
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return ''
    ymd = _parse_ymd(date_str)
    month = ymd[1] if ymd is not None else 0
    if month in (5, 6, 7, 8):
        season = 'summer'
    elif month in (11, 12, 1, 2):
        season = 'winter'
    else:
        season = 'shoulder'

    if 0 <= h < 4:
        return 'глубокая ночь (до рассвета ещё несколько часов)'
    if 4 <= h < 6:
        if season == 'summer':
            return 'ранний рассвет / предрассветные сумерки'
        if season == 'winter':
            return 'предрассветная ночь (ещё темно)'
        return 'предрассветные сумерки'
    if 6 <= h < 9:
        return 'утро'
    if 9 <= h < 12:
        return 'позднее утро / первая половина дня'
    if 12 <= h < 15:
        return 'полдень / разгар дня'
    if 15 <= h < 18:
        if season == 'winter' and ((h == 16 and m >= 30) or h >= 17):
            return 'ранние зимние сумерки'
        return 'вторая половина дня'
    if 18 <= h < 21:
        if season == 'summer':
            return 'вечер (ещё светло или мягкие сумерки; до ночи далеко)'
        if season == 'winter':
            return 'тёмный вечер (уже стемнело, но это ещё НЕ глубокая ночь)'
        return 'вечер (сумерки; до глубокой ночи далеко)'
    if 21 <= h < 23:
        if season == 'summer':
            return 'поздний вечер / сумерки (ещё НЕ глубокая ночь, до рассвета далеко — не пиши «пока не рассвело» и не гони героев спать без причины)'
        return 'поздний вечер (уже темно, но ещё НЕ глубокая ночь, до рассвета много часов — не пиши «пока не рассвело»)'
    return 'начало ночи (до рассвета ещё много часов)'


def clock_summary(clock_str: str, calendar: CalendarConfig, *, anchor: dict | None = None) -> dict:
    s = str(clock_str or '').strip()
    cur_date = s[:10] if len(s) >= 10 else calendar.default_date
    cur_time = s[11:16] if len(s) >= 16 else ''
    yest = add_days(cur_date, -1, leap_years=calendar.leap_years) or ''
    tom = add_days(cur_date, 1, leap_years=calendar.leap_years) or ''
    wd = weekday_for_date(cur_date, anchor, leap_years=calendar.leap_years)
    return {
        'date': cur_date,
        'time': cur_time,
        'time_of_day': time_of_day_hint(cur_date, cur_time),
        'human': format_human_date(cur_date, calendar, anchor=anchor),
        'weekday': WEEKDAYS_RU[wd] if wd is not None else '',
        'yesterday': yest,
        'tomorrow': tom,
    }


def _entry_offset(entry: dict, current_date: str, anchor: dict | None, *, leap_years: bool) -> int | None:
    """Return days until event start (<=0 means ongoing/today, >0 means upcoming), or None if out of window."""
    if not isinstance(entry, dict) or entry.get('status') == 'off':
        return None
    repeat = str(entry.get('repeat') or 'once').lower()
    kind = str(entry.get('kind') or 'other').lower()
    notice = int(entry.get('notice', DEFAULT_NOTICE.get(kind, 0)) or 0)
    duration = max(1, int(entry.get('days', 1) or 1))
    cur_ord = date_ordinal(current_date, leap_years=leap_years)
    if cur_ord is None:
        return None
    ymd = _parse_ymd(current_date)
    if ymd is None:
        return None
    cy, cm, _cd = ymd

    if repeat == 'once':
        ev_ord = date_ordinal(str(entry.get('date') or ''), leap_years=leap_years)
        if ev_ord is None:
            return None
        offset = ev_ord - cur_ord
        if -(duration - 1) <= offset <= notice:
            return offset
        return None

    if repeat == 'yearly':
        raw_d = str(entry.get('date') or '')
        mm_dd = raw_d[-5:] if len(raw_d) >= 5 else ''
        for year in (cy - 1, cy, cy + 1):
            ev_ord = date_ordinal(f'{year:04d}-{mm_dd}', leap_years=leap_years)
            if ev_ord is None:
                continue
            offset = ev_ord - cur_ord
            if -(duration - 1) <= offset <= notice:
                return offset
        return None

    if repeat == 'monthly':
        target_day = max(1, min(31, int(entry.get('day', 1) or 1)))
        for delta_m in (-1, 0, 1):
            m = cm + delta_m
            y = cy
            if m < 1:
                m, y = 12, y - 1
            elif m > 12:
                m, y = 1, y + 1
            clamped = min(target_day, MONTH_LENGTHS_365[m - 1])
            ev_ord = date_ordinal(f'{y:04d}-{m:02d}-{clamped:02d}', leap_years=leap_years)
            if ev_ord is None:
                continue
            offset = ev_ord - cur_ord
            if -(duration - 1) <= offset <= notice:
                return offset
        return None

    if repeat == 'weekly':
        wds = [int(x) for x in (entry.get('weekdays') or []) if isinstance(x, int)]
        cur_wd = weekday_for_date(current_date, anchor, leap_years=leap_years)
        if cur_wd is None or not wds:
            return None
        best = None
        for w in wds:
            diff = (w - cur_wd) % 7
            if diff <= notice and (best is None or diff < best):
                best = diff
        return best
    return None


def agenda_lines(
    schedule: dict | None,
    current_date: str,
    calendar: CalendarConfig,
    *,
    max_lines: int = 6,
    today_only: bool = False,
) -> list[str]:
    """Build up to `max_lines` Russian agenda strings for ongoing and upcoming calendar events."""
    if not isinstance(schedule, dict):
        return []
    anchor = schedule.get('week') if isinstance(schedule.get('week'), dict) else None
    entries = schedule.get('entries') if isinstance(schedule.get('entries'), dict) else {}
    hits: list[tuple[int, str, dict]] = []
    for entry in entries.values():
        off = _entry_offset(entry, current_date, anchor, leap_years=calendar.leap_years)
        if off is not None and (not today_only or off <= 0):
            hits.append((off, str(entry.get('title') or ''), entry))
    hits.sort(key=lambda t: (t[0] > 0, t[0], t[1]))
    lines: list[str] = []
    for off, title, entry in hits[:max_lines]:
        when = 'сегодня' if off == 0 else ('идёт сейчас' if off < 0 else f'через {off} дн.')
        t_str = f" ({entry['time']})" if entry.get('time') else ''
        note = f": {entry['text'][:160]}" if entry.get('text') else ''
        lines.append(f'- [{when}{t_str}] {title}{note}')
    return lines
