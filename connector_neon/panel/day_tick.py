"""Clock editor and persistent day preview API."""
from ..memory import active_commit, write_commit
from ..store import transaction
from ..world.calendar import format_human_date
from ..world.clocks import clock_store, edit_clock, extract_clocks
from ..world.day_tick import (
    StaleDayTick, apply_actions, apply_day_tick_draft, build_day_tick_draft, completion_rows,
    current_draft, detect_day_change, game_day,
)
from ..world.rumors import rumors_eligible_for_mutation


def day_status(pipeline, *, banner=False):
    with pipeline.db_lock:
        head = active_commit(pipeline.db)
        state = pipeline.view.state(head)
        ws = state.get('world_state') or {}
        day = game_day(pipeline, head, state)
        calendar = pipeline.campaign.calendar
        draft = current_draft(pipeline, head, day)
        if not draft and not ws.get('day_tick_pending') and (not day or day == ws.get('last_day_tick')):
            plan = None
        else:
            plan = detect_day_change(state, day, calendar=calendar,
                                     events=pipeline.view.events(head, include_retired=True),
                                     cards={**pipeline.campaign.cast_catalog, **pipeline.view.cards(head)},
                                     protagonist_id=pipeline.campaign.protagonist.id)
        target = (draft or plan or {}).get('to_day', day)
        if banner:
            current = draft or plan
            if not current:
                return {}
            rumor_kinds = {'rumor', 'rumor_spread', 'rumor_expire', 'rumor_mutate', 'rumor_promote'}
            return dict(commit_id=head, target_day=target, date_label=format_human_date(target, calendar),
                        has_draft=bool(draft), continuing=current['continuing'], days_passed=current['days_passed'],
                        steps=len(current['clocks_due']), agenda=len(current['agenda_today']), due=len(current['commitments']),
                        rumors=len([r for r in current['items'] if r.get('kind') in rumor_kinds]),
                        quest_notices=len(current.get('quest_notices') or []))
        pending = ws.get('day_tick_pending')
        blocked = bool(pending and pending['to_day'] > day or ws.get('last_day_tick', '') > day)
        nodes = (ws.get('story_graph') or {}).get('nodes') or {}
        eligible_mut = len(rumors_eligible_for_mutation(state, target, calendar=calendar)) if target else 0
        return dict(commit_id=head, current_day=day, target_day=target, date_label=format_human_date(target, calendar),
                    change=plan, draft=draft, history=ws.get('day_tick_log', []), last_day_tick=ws.get('last_day_tick'),
                    available=bool(day and not blocked and (plan or draft or not ws.get('last_day_tick'))),
                    clocks=list(extract_clocks(state).values()), blocked=blocked,
                    eligible_rumor_mutations=eligible_mut,
                    nodes=[dict(id=k, title=n.get('title', k), armed=n.get('armed', False), status=n.get('status'))
                           for k, n in nodes.items() if isinstance(n, dict)])


def _clock_action(pipeline, op, body, expected):
    key = body.get('id')
    if op not in ('save', 'tick', 'delete', 'pause'):
        return 404, {'error': 'Неизвестная операция с часами.'}
    if op != 'save' and not isinstance(key, str):
        raise ValueError('Нужен ID часов.')
    result = {}
    calendar = pipeline.campaign.calendar

    def mutate(state):
        old = extract_clocks(state).get(key)
        if op != 'save' and old is None:
            raise KeyError(key)
        if op == 'delete':
            del clock_store(state)[key]
            result['id'] = key
            return
        day = game_day(pipeline, expected, state)
        patch = body
        if op == 'tick':
            delta = body.get('delta', 1)
            if type(delta) is not int or delta not in (-1, 1):
                raise ValueError('Шаг должен быть +1 или −1.')
            if old['status'] in ('paused', 'cancelled'):
                raise ValueError('Сначала возобнови часы.')
            patch = dict(id=key, filled=old['filled'] + delta, status='active')
        elif op == 'pause':
            if old['status'] not in ('active', 'paused'):
                raise ValueError('Поставить на паузу можно только действующие часы.')
            patch = dict(id=key, status='active' if old['status'] == 'paused' else 'paused')
        clock = edit_clock(state, patch, day, leap_years=calendar.leap_years)
        result['id'] = clock['id']
        if clock['filled'] == clock['segments'] and (not old or old['filled'] < old['segments']):
            effects = completion_rows(state, clock, day)
            if effects and 'selected' not in body:
                raise PreviewRequired(effects, clock['on_complete'].get('note', ''))
            apply_actions(state, effects, body.get('selected', []), body.get('edits', {}),
                          pipeline.campaign.protagonist, 'manual:' + clock['id'])

    cid = write_commit(pipeline.db, pipeline.tree, mutate, origin='panel:clock:' + op, expected=expected,
                       lock=pipeline.db_lock)
    return 200, dict(result, status='deleted' if op == 'delete' else 'saved', commit_id=cid)


class PreviewRequired(Exception):
    """Rollback the edit and display completion choices before a manual final step."""


def handle_day_tick(pipeline, path, body):
    try:
        if not isinstance(body, dict):
            raise ValueError('Нужен объект JSON.')
        op = path.rsplit('/', 1)[-1]
        legacy = path == '/panel/api/world-clocks/save'
        expected = body.get('expected_commit')
        if type(expected) is not int and not (legacy and expected is None):
            raise ValueError('Укажи текущую точку памяти (expected_commit).')
        with pipeline.db_lock:
            head = active_commit(pipeline.db)
            if expected is not None and head != expected:
                raise StaleDayTick('Память изменилась. Обнови часы.')
        if '/day-tick/' not in path:
            return _clock_action(pipeline, op, body, head)
        if op == 'run':
            draft = build_day_tick_draft(pipeline, target_day=body.get('target_day', ''), options=body)
            return 200, draft
        job_id = body.get('job_id')
        if not isinstance(job_id, str):
            raise ValueError('Нужен ID черновика.')
        if op == 'discard':
            with transaction(pipeline.db, lock=pipeline.db_lock):
                if active_commit(pipeline.db) != head:
                    raise StaleDayTick('Память изменилась.')
                cur = pipeline.db.execute(
                    "UPDATE assistant_jobs SET status='discarded' WHERE id=? AND commit_id=? "
                    "AND kind='day_tick' AND status='draft'", (job_id, head))
                if not cur.rowcount:
                    raise StaleDayTick('Черновик уже закрыт или принадлежит другой ветке.')
            return 200, dict(status='discarded', commit_id=head)
        if op == 'apply':
            cid = apply_day_tick_draft(pipeline, job_id, body.get('selected'), edits=body.get('edits'),
                                       finish=body.get('finish', False), expected_commit=head)
            return 200, dict(status='accepted', commit_id=cid)
        return 404, {'error': 'Неизвестная операция тика.'}
    except PreviewRequired as exc:
        return 200, dict(status='preview', items=exc.args[0], note=exc.args[1], commit_id=head)
    except KeyError:
        return 404, {'error': 'Запись не найдена в текущей точке.'}
    except (ValueError, TypeError) as exc:
        return 400, {'error': str(exc)}
    except RuntimeError as exc:
        if isinstance(exc, StaleDayTick) or str(exc).startswith('Head commit mismatch'):
            return 409, {'error': str(exc)}
        raise
