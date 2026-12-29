"""Calendar projections and operator-selected day transitions, scoped to one memory snapshot."""
from copy import deepcopy
import json
from uuid import uuid4

from ..air.request import parse_request
from ..campaign.schema import CalendarConfig
from ..memory import active_commit, write_commit
from ..memory.model import utc_now
from ..store import node_text, text_node, transaction
from .calendar import add_days, agenda_lines, days_between
from .clocks import extract_clocks, store_clock
from .quests import quest_day_tick_notices
from .rumors import apply_rumor_tick_row, project_rumors_day_tick


def valid_day(value, calendar):
    day = str(value or '')[:10]
    return day if len(day) == 10 and add_days(day, 0, leap_years=calendar.leap_years) == day else ''


def remember_day(state, old, new, calendar):
    """Preserve the previous scene date before the first review or manual date change."""
    day = valid_day(old, calendar)
    if day and day < valid_day(new, calendar):
        state.setdefault('world_state', {}).setdefault('day_tick_start', day)


def schedule_with_birthdays(state, cards):
    schedule = (state.get('commitments') or {}).get('schedule') or {}
    entries = dict(schedule.get('entries') or {})
    for key, card in (cards or {}).items():
        if not isinstance(card, dict):
            continue
        birthday = card.get('birthday') or card.get('birth_date')
        if isinstance(birthday, dict):
            birthday = f"{str(birthday.get('month', '')).zfill(2)}-{str(birthday.get('day', '')).zfill(2)}"
        if not isinstance(birthday, str) or len(birthday) < 5:
            continue
        name = card.get('name') or key
        if any(e.get('kind') == 'birthday' and (key in (e.get('who') or []) or name in (e.get('title') or ''))
               for e in entries.values() if isinstance(e, dict)):
            continue
        entries['birth_' + key] = dict(kind='birthday', repeat='yearly', title='День рождения · ' + name,
                                       date=birthday[-5:], notice=0)
    return {**schedule, 'entries': entries}


def commitments_due(state, day, calendar, events=()):
    out = []
    linked = {str(e['id']): e for e in events if 'id' in e}
    closed = ('done', 'completed', 'played', 'cancelled', 'expired', 'closed', 'fulfilled', 'resolved')
    for key, item in (state.get('commitments') or {}).get('items', {}).items():
        event = linked.get(key.split(':', 1)[-1], {})
        if not isinstance(item, dict) or item.get('status') in closed or event.get('status') in closed:
            continue
        due = valid_day(item.get('due') or item.get('due_date') or item.get('comes') or item.get('deadline'), calendar)
        if due and due <= day:
            text = (item.get('text') or item.get('reminder') or item.get('summary') or item.get('what')
                    or item.get('deed') or event.get('text') or item.get('title') or key)
            title = item.get('title') or event.get('title') or ('Бумеранг' if item.get('kind') == 'boomerang' else 'Обещание')
            out.append(dict(id=key, due=due, title=title, text=text, overdue=due < day, promised_to=item.get('promised_to') or []))
    return sorted(out, key=lambda x: x['due'])


def completion_rows(state, clock, day, parent=''):
    """Only propose effects. The story graph's normal readiness and status rules still apply."""
    effects = clock['on_complete']
    rows = []
    common = dict(clock_id=clock['id'], date=day, requires=[parent] if parent else [])
    node_id = effects.get('arm_node_id')
    if node_id:
        node = state.get('world_state', {}).get('story_graph', {}).get('nodes', {}).get(node_id)
        if node and node.get('status', 'prepared') == 'prepared' and not node.get('armed'):
            rows.append(dict(common, kind='arm', node_id=node_id, text=node.get('title') or node_id))
    if effects.get('rumor_text'):
        rtxt = str(effects['rumor_text']).strip()
        circles = effects.get('rumor_circles')
        if not isinstance(circles, list) or not circles:
            circles = ['church', 'other']
        try:
            fade_days = max(3, min(60, int(effects.get('rumor_fade_days') or 14)))
        except (TypeError, ValueError):
            fade_days = 14
        rows.append(dict(
            common,
            kind='rumor',
            title=str(clock.get('title') or rtxt[:60]).strip(),
            text=rtxt,
            truth='true',
            note='',
            about=[],
            circles=list(circles),
            spread=str(effects.get('rumor_spread') or 'normal'),
            fade_days=fade_days,
            origin='clock',
        ))
    if effects.get('letter_from'):
        rows.append(dict(common, kind='letter', sender=effects['letter_from'], text=effects.get('letter_text', '')))
    for row in rows:
        row['id'] = f"{parent}:{row['kind']}"
    return rows


def _window(state, day, calendar):
    ws = state.get('world_state') or {}
    pending = ws.get('day_tick_pending')
    if pending:
        return pending['from_day'], pending['to_day']
    start = valid_day(ws.get('last_day_tick') or ws.get('day_tick_start'), calendar)
    if not start:
        dates = [valid_day(c['last_tick_day'], calendar) for c in extract_clocks(state).values()
                 if c['status'] == 'active' and c['step_days']]
        start = min((d for d in [*dates, valid_day(state.get('scene', {}).get('clock'), calendar), day] if d))
    # Bound one preview, not the elapsed time. The next batch starts exactly here.
    limit = add_days(start, 31, leap_years=calendar.leap_years)
    return start, min(day, limit) if limit else day


def _project(state, start, end, calendar, cards, overrides, protagonist_id=''):
    clocks = extract_clocks(state)
    if not isinstance(overrides, dict) or any(
        k not in clocks or clocks[k]['status'] != 'active' or type(x) is not int or x not in (0, 1)
        for k, x in overrides.items()
    ):
        raise ValueError('Укажи для активных часов 0 (пропустить) или 1 (один шаг в последний день).')
    schedule = schedule_with_birthdays(state, cards)
    entries, rows, previous = [], [], {}
    leap = calendar.leap_years
    span = days_between(start, end, leap_years=leap)
    for i in range(1 if span else 0, span + 1):
        day = add_days(start, i, leap_years=leap)
        agenda = agenda_lines(schedule, day, calendar, max_lines=len(schedule['entries']), today_only=True)
        entries.append(dict(date=day, agenda=agenda))
        for key, clock in clocks.items():
            if clock['status'] != 'active' or clock['filled'] >= clock['segments']:
                continue
            anchor = clock['last_tick_day'] or state.get('world_state', {}).get('day_tick_start') or start
            elapsed = days_between(anchor, day, leap_years=leap)
            step = clock['step_days']
            if elapsed is None or elapsed <= 0:
                continue
            if key in overrides:
                if not overrides[key] or day != end:
                    continue
            elif not step or elapsed % step:
                continue
            clock['filled'] += 1
            at = clock['filled']
            clock['last_tick_day'] = day
            uid = f'tick:{key}:{day}'
            entry = dict(kind='tick', id=uid, date=day, clock_id=key, title=clock['title'],
                         requires=[previous[key]] if key in previous else [], filled=at, segments=clock['segments'],
                         milestone=next((m['note'] for m in clock['milestones'] if m['at'] == at), ''))
            rows.append(entry)
            previous[key] = uid
            if at == clock['segments']:
                clock['status'] = 'done'
                entry['note'] = clock['on_complete'].get('note', '')
                effects = completion_rows(state, clock, day, uid)
                if clock['on_complete'].get('arm_node_id') and not any(r['kind'] == 'arm' for r in effects):
                    entry['note'] += ' Узел отсутствует, уже взведён или вышел из подготовки. Статус сохранится.'
                rows.extend(effects)
    valid_dates = {e['date'] for e in entries}
    for idx, rrow in enumerate(project_rumors_day_tick(state, start, end, calendar=calendar, protagonist_id=protagonist_id) or []):
        if not isinstance(rrow, dict) or rrow.get('kind') not in ('rumor_spread', 'rumor_expire', 'rumor_promote'):
            continue
        rdate = valid_day(rrow.get('date'), calendar) or end
        if valid_dates and rdate not in valid_dates:
            rdate = end
        rid = str(rrow.get('id') or f"{rrow['kind']}:{rrow.get('rumor_id', idx)}:{rdate}")
        rows.append({**rrow, 'id': rid, 'date': rdate, 'requires': list(rrow.get('requires') or [])})
    return entries, rows


def day_plan(state, current_day, *, calendar=None, cards=None, target_day='', overrides=None, events=(), protagonist_id=''):
    calendar = calendar or CalendarConfig(leap_years=False)
    day = valid_day(current_day, calendar)
    if not day:
        raise ValueError('Нет корректной игровой даты.')
    start, last = _window(state, day, calendar)
    end = target_day or last
    ws = state.get('world_state', {})
    pending = ws.get('day_tick_pending')
    if not isinstance(end, str) or not end or end != valid_day(end, calendar) or end > day or end < start or end > last:
        raise ValueError('Дата вне доступного периода. Проверь календарь и текущую ветку.')
    if pending:
        if end != last or overrides:
            raise ValueError('Сначала разбери остаток предыдущего тика.')
        days, rows = deepcopy(pending['days']), deepcopy(pending['items'])
    else:
        days, rows = _project(state, start, end, calendar, cards, overrides if overrides is not None else {}, protagonist_id=protagonist_id)
    due = commitments_due(state, end, calendar, events)
    completed_clock_ids = {
        r['clock_id'] for r in rows
        if r.get('kind') == 'tick' and r.get('clock_id') and r.get('filled') == r.get('segments')
    }
    quest_notices = quest_day_tick_notices(state, end, calendar=calendar, completed_clock_ids=completed_clock_ids)
    return dict(from_day=start, to_day=end, current_day=day, days=days, items=rows,
                days_passed=days_between(start, end, leap_years=calendar.leap_years), continuing=bool(pending),
                agenda_today=days[-1]['agenda'], overdue_commitments=[item for item in due if item['overdue']],
                commitments=due, clocks_due=[row for row in rows if row['kind'] == 'tick'],
                quest_notices=quest_notices)


def detect_day_change(state, current_day, *, calendar=None, cards=None, events=(), protagonist_id=''):
    calendar = calendar or CalendarConfig(leap_years=False)
    day = valid_day(current_day, calendar)
    if not day:
        return None
    start, end = _window(state, day, calendar)
    if end > day or (end <= start and not state.get('world_state', {}).get('day_tick_pending')):
        return None
    return dict(day_plan(state, day, calendar=calendar, cards=cards, events=events, protagonist_id=protagonist_id), pending=True)


def apply_actions(state, items, selected, edits, protagonist, job_id):
    """Consume only server-side rows and ensure all dependencies precede each selection."""
    if not isinstance(selected, list) or not all(isinstance(s, str) for s in selected):
        raise ValueError('Нужен список ID отмеченных изменений.')
    chosen = set(selected)
    if chosen - {r['id'] for r in items} or not isinstance(edits, dict):
        raise ValueError('Проверь список изменений и правки текста.')
    clocks = extract_clocks(state)
    remaining, applied = [], set()
    for row in items:
        uid, kind, day = row['id'], row['kind'], row['date']
        requires = set(row.get('requires', [])) - applied
        if uid not in chosen:
            remaining.append({**row, 'requires': sorted(requires)})
            continue
        if requires:
            raise ValueError('Сначала отметь предыдущие шаги этих часов.')
        applied.add(uid)
        if kind == 'tick':
            c = clocks.get(row['clock_id'])
            if not c or c['status'] != 'active' or c['filled'] + 1 != row['filled'] or c['segments'] != row['segments']:
                raise ValueError('Эти часы изменились. Сними отметку или закрой остаток.')
            c.update(filled=row['filled'], last_tick_day=day)
            if c['filled'] == c['segments']:
                c['status'] = 'done'
            store_clock(state, c)
            continue
        if kind == 'arm':
            node = state['world_state'].get('story_graph', {}).get('nodes', {}).get(row['node_id'])
            if not node or node.get('status', 'prepared') != 'prepared':
                raise ValueError('Узел уже вышел из подготовки или удалён. Сними отметку.')
            node['armed'] = True
            continue
        if kind in ('rumor_spread', 'rumor_expire'):
            apply_rumor_tick_row(state, row, day)
            continue
        text = edits.get(uid, row.get('text'))
        if not isinstance(text, str) or not text.strip():
            raise ValueError('Введите текст выбранного письма, слуха или события.')
        rec = dict(text=text.strip(), date=day, source='day_tick', job_id=job_id, updated_at=utc_now(), status='active')
        key = uuid4().hex[:12]
        if kind == 'letter':
            key = 'lt_' + key
            state.setdefault('letters', {})[key] = dict(rec, id=key, direction='in', sender=row['sender'],
                                                       to=protagonist.id, to_name=protagonist.name, status='unread')
        elif kind in ('rumor', 'rumor_mutate', 'rumor_promote'):
            apply_rumor_tick_row(state, {**row, 'text': text.strip(), 'job_id': job_id}, day)
        elif kind == 'offscreen':
            state['world_state'].setdefault('offscreen', []).append(dict(
                rec, id='off_' + key, title=row['title'], actors=row['actors'], location=row['location'],
                visible_trace=row['visible_trace'], created_at=rec['updated_at']))
        else:
            raise ValueError('Неизвестный тип изменения.')
    return remaining


class StaleDayTick(RuntimeError):
    """The displayed job no longer matches this branch or game date."""


def game_day(pipeline, head, state):
    """The request creating an unconfirmed response cannot by itself advance the world."""
    calendar = pipeline.campaign.calendar
    day = valid_day(state.get('scene', {}).get('clock'), calendar)
    statuses = pipeline.ledger.statuses(undo_calls=set(state.get('review_meta', {}).get('undo_calls') or []))
    if not statuses:
        return day
    lineage = pipeline.view.lineage(head)
    # A manual scene date takes precedence over requests from before that edit.
    marks = ','.join('?' for _ in lineage)
    floor = pipeline.db.execute(
        f"SELECT MAX(id) FROM commits WHERE id IN ({marks}) AND origin='panel:scene'", lineage
    ).fetchone()[0] or 0
    eligible = {c for c in lineage if c >= floor}
    for key, cid, node in pipeline.db.execute(
        'SELECT l.call_id,c.commit_id,c.request_node FROM turn_log l JOIN calls c ON c.id=l.call_id ORDER BY l.seq DESC'
    ):
        if cid not in eligible or statuses.get(key) != 'applied':
            continue
        req = pipeline.tree.get(text_node(node))
        try:
            if isinstance(req, str):
                req = json.loads(req)
            parsed = parse_request(req) if isinstance(req, dict) else None
        except (ValueError, TypeError):
            continue
        if parsed and parsed.clock:
            return max(day, valid_day(parsed.clock.date, calendar))
    return day


def current_draft(pipeline, head, day):
    row = pipeline.db.execute(
        "SELECT output_node FROM assistant_jobs WHERE kind='day_tick' AND status='draft' "
        "AND commit_id=? ORDER BY rowid DESC LIMIT 1", (head,)
    ).fetchone()
    if row:
        draft = pipeline.tree.get(text_node(row[0]))
        if draft.get('current_day') == day:
            return draft
    return None


def _restore_pending(pipeline, plan, pending):
    # Unapproved prose lives only in the original assistant job, never in the campaign snapshot.
    row = pipeline.db.execute(
        "SELECT output_node FROM assistant_jobs WHERE id=? AND kind='day_tick' AND status='accepted'",
        (pending['job_id'],)).fetchone()
    if not row:
        raise StaleDayTick('Не найден исходный черновик тика.')
    original = pipeline.tree.get(text_node(row[0]))
    by_id = {r['id']: r for r in original['items']}
    plan['items'] = [{**by_id[r['id']], 'requires': r['requires']} for r in pending['items']]
    plan['clocks_due'] = [r for r in plan['items'] if r['kind'] == 'tick']


def build_day_tick_draft(pipeline, *, target_day='', options=None):
    """Freeze a preview. No campaign writes and no database lock during optional model calls."""
    from ..review.day_tick import suggestions
    options = options or {}
    flags = ('include_offscreen', 'include_letters', 'include_rumors', 'include_rumor_mutations')
    if not isinstance(options, dict) or any(type(options.get(k, False)) is not bool for k in flags):
        raise ValueError('Проверь параметры генерации.')
    effective_options = dict(options)
    if 'include_rumor_mutations' not in effective_options:
        effective_options['include_rumor_mutations'] = bool(effective_options.get('include_rumors', False))
    with pipeline.review_lock:
        with pipeline.db_lock:
            head = active_commit(pipeline.db)
            if options.get('expected_commit', head) != head:
                raise StaleDayTick('Память изменилась. Обнови часы.')
            state = pipeline.view.state(head)
            day = game_day(pipeline, head, state)
            existing = current_draft(pipeline, head, day)
            if existing:
                if target_day and target_day != existing['to_day']:
                    raise StaleDayTick('Сначала разбери открытый черновик.')
                return existing
            ws = state.get('world_state') or {}
            cards = pipeline.view.cards(head)
            events = pipeline.view.events(head, include_retired=True)
            plan = day_plan(state, day, target_day=target_day, calendar=pipeline.campaign.calendar,
                            cards={**pipeline.campaign.cast_catalog, **cards}, overrides=options.get('clock_overrides'),
                            events=events, protagonist_id=pipeline.campaign.protagonist.id)
            if not plan['continuing'] and ws.get('last_day_tick') == plan['to_day']:
                raise StaleDayTick('Этот день уже обработан.')
            if plan['continuing']:
                _restore_pending(pipeline, plan, ws['day_tick_pending'])
            generate = not plan['continuing'] and any(effective_options.get(k) for k in flags)
        if generate:
            plan['items'].extend(suggestions(pipeline, state, cards, events, plan, effective_options))
        job_id = 'day_' + uuid4().hex[:16]
        draft = dict(plan, job_id=job_id, commit_id=head, target_day=plan['to_day'])
        with transaction(pipeline.db, pipeline.tree, lock=pipeline.db_lock):
            if active_commit(pipeline.db) != head or game_day(pipeline, head, state) != day:
                raise StaleDayTick('За время подготовки изменилась память или дата. Пересобери тик.')
            if current_draft(pipeline, head, day):
                raise StaleDayTick('Черновик уже собран. Обнови часы.')
            pipeline.db.execute(
                "INSERT INTO assistant_jobs(id,commit_id,kind,status,input_node,output_node,created_at) "
                "VALUES(?,?,'day_tick','draft',?,?,?)",
                (job_id, head, node_text(pipeline.tree.put(options)), node_text(pipeline.tree.put(draft)), utc_now()))
        return draft


def apply_day_tick_draft(pipeline, job_id, selected, *, edits=None, finish=False, expected_commit=None):
    """The head, date, draft status and all choices are checked inside the same transaction."""
    if type(finish) is not bool or not isinstance(job_id, str) or not isinstance(selected, list):
        raise ValueError('Проверь ID черновика и параметры завершения.')
    with pipeline.db_lock:
        head = active_commit(pipeline.db)
        if expected_commit is not None and head != expected_commit:
            raise StaleDayTick('Память изменилась. Обнови часы.')
        draft = current_draft(pipeline, head, game_day(pipeline, head, pipeline.view.state(head)))
        if not draft or draft['job_id'] != job_id:
            raise StaleDayTick('Черновик закрыт либо изменились дата или точка памяти. Обнови часы.')
        day = draft['to_day']

        def mutate(state):
            if game_day(pipeline, head, state) != draft['current_day']:
                raise StaleDayTick('Игровая дата изменилась.')
            ws = state.setdefault('world_state', {})
            if not selected and draft['items'] and not finish:
                raise ValueError('Выбери изменения или явно заверши период без остатка.')
            pending = ws.get('day_tick_pending') or {}
            clocks = extract_clocks(state)
            for item in draft['items']:
                key = item.get('clock_id')
                if key and pending and pending['clocks'].get(key) != clocks.get(key):
                    if not finish or item['id'] in selected:
                        raise StaleDayTick('Часы изменились после частичного тика. Сними их отметки и заверши период.')
            left = apply_actions(state, draft['items'], selected, edits or {}, pipeline.campaign.protagonist, job_id)
            ws.setdefault('day_tick_start', draft['from_day'])
            ws['last_day_tick'] = day
            if left and not finish:
                clocks = extract_clocks(state)
                refs = [{k: r[k] for k in ('id', 'kind', 'date', 'clock_id', 'requires') if k in r} for r in left]
                ws['day_tick_pending'] = dict(
                    from_day=draft['from_day'], to_day=day, days=draft['days'], items=refs, job_id=job_id,
                    clocks={r['clock_id']: clocks[r['clock_id']] for r in left if r.get('clock_id')})
            else:
                ws.pop('day_tick_pending', None)
            log = list(ws.get('day_tick_log') or [])
            log.append(dict(from_day=draft['from_day'], day=day, job_id=job_id,
                            applied=[dict(id=r['id'], kind=r['kind'], date=r['date'],
                                          title=r.get('title') or r.get('sender') or r.get('text', '')[:90])
                                     for r in draft['items'] if r['id'] in selected],
                            remaining=0 if finish else len(left), skipped=len(left) if finish else 0))
            ws['day_tick_log'] = log[-14:]

        def accept(cid):
            cur = pipeline.db.execute(
                "UPDATE assistant_jobs SET status='accepted', accepted_commit_id=? "
                "WHERE id=? AND commit_id=? AND kind='day_tick' AND status='draft'", (cid, job_id, head))
            if cur.rowcount != 1:
                raise StaleDayTick('Черновик уже закрыт.')

        return write_commit(pipeline.db, pipeline.tree, mutate, after=accept, expected=head,
                            origin='world:day_tick:' + day)
