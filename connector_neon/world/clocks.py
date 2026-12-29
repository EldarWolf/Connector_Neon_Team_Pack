"""World clocks. Reading a legacy clock never advances it or stamps today's date."""
import uuid

from ..memory.model import utc_now
from .calendar import date_ordinal

CATEGORIES = ('threat', 'politics', 'personal', 'expedition', 'mystery')
STATUSES = ('active', 'paused', 'done', 'cancelled')
EFFECTS = ('arm_node_id', 'rumor_text', 'letter_from', 'letter_text', 'note')


def _number(value, default):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def normalize_clock(clock_id: str, raw: dict) -> dict:
    d = raw if isinstance(raw, dict) else {}
    cid = str(clock_id or d.get('id') or f'clk_{uuid.uuid4().hex[:8]}').strip()
    stages = d.get('stages') if isinstance(d.get('stages'), list) else []
    segments = max(2, min(12, _number(d.get('segments', d.get('total')), len(stages) or 4)))
    filled = max(0, min(segments, _number(d.get('filled', d.get('current', d.get('base'))), 0)))
    status = str(d.get('status') or 'active').strip().lower()
    if status not in STATUSES:
        status = 'paused'
    if filled == segments and status == 'active':
        status = 'done'
    milestones = d.get('milestones')
    if not isinstance(milestones, list):
        milestones = [{'at': i, 'note': s.get('text')} for i, s in enumerate(stages, 1) if isinstance(s, dict)]
    notes = {_number(m.get('at'), 0): str(m.get('note') or '').strip() for m in milestones if isinstance(m, dict)}
    completion = d.get('on_complete') if isinstance(d.get('on_complete'), dict) else {}
    return {
        'id': cid,
        'title': str(d.get('title') or d.get('name') or cid).strip()[:100],
        'description': str(d.get('description', d.get('text') or d.get('note')) or '').strip(),
        'segments': segments, 'filled': filled, 'status': status,
        'step_days': max(0, min(30, _number(d.get('step_days', d.get('every_days')), 3))),
        'last_tick_day': str(d.get('last_tick_day', d.get('base_at')) or '').strip()[:10],
        'category': d.get('category') if d.get('category') in CATEGORIES else 'threat',
        'visible_to_writer': d.get('visible_to_writer', True) is True,
        'milestones': [{'at': n, 'note': notes[n]} for n in sorted(notes) if 1 <= n <= segments and notes[n]],
        'on_complete': {k: str(completion[k]).strip() for k in EFFECTS if completion.get(k)},
        'updated_at': str(d.get('updated_at') or ''),
        'source_events': d.get('source_events') if isinstance(d.get('source_events'), list) else [],
    }


def clock_store(state):
    raw = state.setdefault('rumors', {}).setdefault('world_clocks', {})
    return raw['items'] if isinstance(raw.get('items'), dict) else raw


def extract_clocks(state: dict) -> dict[str, dict]:
    raw = (state.get('rumors') or {}).get('world_clocks') or {}
    if not isinstance(raw, dict):
        return {}
    if isinstance(raw.get('items'), dict):
        raw = raw['items']
    return {cid: normalize_clock(cid, rec) for cid, rec in raw.items() if isinstance(rec, dict)}


def store_clock(state, clock):
    store = clock_store(state)
    key = clock['id']
    store[key] = {**store.get(key, {}), **clock, 'updated_at': utc_now()}


def edit_clock(state, body, day, *, leap_years=False):
    """Validate writes strictly. A pause, manual advance or changed interval resets cadence."""
    key = body.get('id') or f'clk_{uuid.uuid4().hex[:12]}'
    if not isinstance(key, str) or not key.strip() or key in ('items', '__proto__'):
        raise ValueError('Некорректный ID часов.')
    old = extract_clocks(state).get(key)
    raw = {**(old or {}), **body}
    for k, lo, hi in [('segments', 2, 12), ('filled', 0, raw.get('segments', 4)), ('step_days', 0, 30)]:
        if k in raw and (type(raw[k]) is not int or not lo <= raw[k] <= hi):
            raise ValueError(f'Проверь поле {k} ({lo}–{hi}).')
    if (not isinstance(raw.get('title'), str) or not raw['title'].strip() or len(raw['title']) > 100
            or raw.get('status', 'active') not in STATUSES or raw.get('category', 'threat') not in CATEGORIES
            or type(raw.get('visible_to_writer', True)) is not bool):
        raise ValueError('Проверь название, статус, категорию и видимость часов.')
    milestones = raw.get('milestones', [])
    if not isinstance(milestones, list) or any(
        not isinstance(m, dict) or type(m.get('at')) is not int or not 1 <= m['at'] <= raw.get('segments', 4)
        or not isinstance(m.get('note'), str) or not m['note'].strip() for m in milestones
    ) or len({m['at'] for m in milestones}) != len(milestones):
        raise ValueError('Укажи одну непустую веху на каждое выбранное деление.')
    effects = raw.get('on_complete', {})
    if not isinstance(effects, dict) or any(k not in EFFECTS or not isinstance(v, str) for k, v in effects.items()):
        raise ValueError('Проверь последствия заполнения.')
    node = effects.get('arm_node_id', '').strip()
    if node and node not in state.get('world_state', {}).get('story_graph', {}).get('nodes', {}):
        raise ValueError('Такого узла нет в текущем графе.')
    if effects.get('letter_text', '').strip() and not effects.get('letter_from', '').strip():
        raise ValueError('Укажи отправителя письма.')
    clock = normalize_clock(key, raw)
    if not old or any(old[k] != clock[k] for k in ('filled', 'step_days', 'status')):
        clock['last_tick_day'] = body.get('last_tick_day') if not old and body.get('last_tick_day') else day
    anchor = clock['last_tick_day']
    if anchor and (not isinstance(anchor, str) or len(anchor) != 10
                   or date_ordinal(anchor, leap_years=leap_years) is None or (day and anchor > day)):
        raise ValueError('Проверь игровую дату отсчёта.')
    store_clock(state, clock)
    return clock


def render_clocks_lines(state: dict) -> list[str]:
    lines = []
    for c in extract_clocks(state).values():
        if c['status'] != 'active' or not c['visible_to_writer']:
            continue
        bar = '●' * c['filled'] + '○' * (c['segments'] - c['filled'])
        desc = f": {c['description'][:160]}" if c['description'] else ''
        reached = [m['note'] for m in c['milestones'] if m['at'] <= c['filled']]
        milestone = ' · ' + reached[-1][:160] if reached else ''
        near = ' [ПОЧТИ СРАБОТАЛО]' if c['filled'] == c['segments'] - 1 else ''
        lines.append(f"- [{bar} {c['filled']}/{c['segments']}] {c['title']}{desc}{milestone}{near}")
    return lines


def unread_mail_line(state, protagonist, day):
    recipients = {s.casefold() for s in protagonist.all_names()}
    senders = []
    for rec in (state.get('letters') or {}).values():
        if not isinstance(rec, dict) or rec.get('status') != 'unread' or rec.get('direction') in ('out', 'outgoing'):
            continue
        recipient = str(rec.get('to') or rec.get('to_name') or '').strip().casefold()
        date = str(rec.get('date') or '')[:10]
        if (recipient and recipient not in recipients) or (day and date > day):
            continue
        sender = str(rec.get('sender') or rec.get('from') or 'неизвестный отправитель').strip()
        if sender.casefold() not in recipients:
            senders.append((date, ' '.join(sender.split())[:70]))
    if not senders:
        return ''
    names = ', '.join(s for _, s in sorted(senders, reverse=True)[:3])
    return f'У героя непрочитанная почта ({len(senders)}). Отправители — {names}. Содержание пока неизвестно.'
