"""Scene-specific story suggestions and guarded graph actions."""
from ..memory import active_commit, write_commit
from ..story import apply_node_status, ensure_story_graph
from ..story.bridge import activate_live
from ..story.matcher import find_matching_nodes, launch_mode, newly_ready, story_graph
from ..story.session import detach_session, open_session, session_version
from ..world.day_tick import game_day
from ..world.keepsakes import actor_names


def matches(pipeline, head, state, cards, place, actors):
    day = game_day(pipeline, head, state)
    graph = story_graph(state)
    candidates = find_matching_nodes(
        state, present_actors=actors, place_key=place, current_day=day,
        protagonist_id=pipeline.campaign.protagonist.id, leap_years=pipeline.campaign.calendar.leap_years,
        name_map=actor_names(pipeline.campaign, state, cards))
    return dict(commit_id=head, current_day=day, mode=launch_mode(state), matching_nodes=candidates,
                active_nodes=[{'id': n['id'], 'title': n['title']} for n in graph.get('nodes', {}).values()
                              if n.get('status') == 'active'])


def story_context(api):
    head = active_commit(api.db)
    state = api.view.state(head)
    cards = api.view.cards(head)
    row = open_session(api.db)
    place, roster, _ = api._compute_live_roster(state, cards, row)
    data = matches(api.pipeline, head, state, cards, place, roster.effective)
    return state, data, place, roster.effective, session_version(row)


def story_action(api, path, body):
    op = path.rsplit('/', 1)[-1]
    expected = body.get('expected_commit')
    if type(expected) is not int and not (expected is None and op == 'status'):
        return 400, {'error': 'Нужен номер точки памяти.'}
    key = body.get('node_id')
    try:
        with api.pipeline.db_lock:
            state, data, place, actors, version = story_context(api)
            head, day = data['commit_id'], data['current_day']
            if expected is not None and head != expected:
                return 409, {'error': 'Изменилась память. Обнови сцену.'}
            if op != 'settings' and (not isinstance(key, str) or key not in story_graph(state).get('nodes', {})):
                return 404, {'error': 'Узел отсутствует в текущей ветке.'}
            if op in ('snooze', 'activate-live'):
                if not any(n['id'] == key for n in data['matching_nodes']):
                    return 409, {'error': 'Узел больше не подходит к текущему составу или дате.'}
                if data['active_nodes'] and op == 'activate-live':
                    return 409, {'error': 'Уже идёт другой узел. Сначала заверши его или поставь на паузу.'}
            status = body.get('status') if op == 'status' else ''
            if op == 'status' and status not in ('active', 'completed', 'paused', 'prepared', 'cancelled'):
                raise ValueError('Укажи новый статус.')
            if op == 'activate-live' or status == 'active':
                if type(body.get('run_director', False)) is not bool:
                    raise ValueError('Проверь параметр запуска Режиссёра.')
                if status == 'active' and story_graph(state)['nodes'][key].get('status') == 'active':
                    return 409, {'error': 'Узел уже активен.'}
            else:
                result = {}

                def mutate(snapshot):
                    graph = ensure_story_graph(snapshot)
                    if op == 'settings':
                        mode = body.get('mode')
                        if mode not in ('suggest', 'auto_armed'):
                            raise ValueError('Неизвестный режим подсказок.')
                        graph['mode'] = mode
                    elif op == 'snooze':
                        if not day:
                            raise ValueError('Для откладывания нужна игровая дата.')
                        graph['nodes'][key]['snoozed_until_day'] = day
                    elif op == 'arm':
                        if type(body.get('armed')) is not bool or graph['nodes'][key].get('status') != 'prepared':
                            raise ValueError('Взвести можно только подготовленный узел.')
                        graph['nodes'][key]['armed'] = body['armed']
                    elif op == 'status':
                        node = apply_node_status(snapshot, key, status, outcome=str(body.get('outcome') or '').strip(),
                                                 progress=body.get('progress'), completed_at=day)
                        result['completed_at'] = node.get('completed_at', '')
                        result['unlocked'] = newly_ready(state, snapshot, day, api.pipeline.campaign.calendar.leap_years)

                def after(_):
                    if op == 'status':
                        detach_session(api.db, {key})

                cid = write_commit(api.db, api.tree, mutate, after=after, expected=head,
                                   origin=f'panel:node_{op}:{key or "graph"}')
                return 200, dict(result, status='ok', commit_id=cid)

        result = activate_live(api.pipeline, key, expected=head, actors=actors, place=place, version=version,
                               run_director=body.get('run_director', False))
        return 200, dict(result, status='ok')
    except ValueError as exc:
        return 400, {'error': str(exc)}
    except RuntimeError as exc:
        return 409, {'error': str(exc)}
