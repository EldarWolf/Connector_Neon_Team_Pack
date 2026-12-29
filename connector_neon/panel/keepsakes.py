"""Operator actions on the current branch. All mutations require the displayed commit."""
from collections import Counter
from dataclasses import asdict

from ..memory import active_commit, write_commit
from ..world.keepsakes import actor_names, get_keepsakes, save_keepsake, select_keepsakes, transfer_keepsake
from ..world.lore import string_list


def catalog(pipeline):
    with pipeline.db_lock:
        cid = active_commit(pipeline.db)
        items = pipeline.view.get_path(cid, 'world_state', 'keepsakes', default={}) or {}
    holders = Counter(c['holder_id'] for c in items.values() if c['status'] == 'active')
    return {'commit_id': cid, 'items': items, 'by_holder': dict(holders),
            'active': sum(holders.values()), 'total': len(items)}


def handle_keepsakes(pipeline, op, body):
    if op not in ('save', 'transfer', 'archive', 'delete', 'preview'):
        return 404, {'error': 'Неизвестная операция с вещами.'}
    expected = body.get('expected_commit')
    if op != 'preview' and type(expected) is not int:
        return 400, {'error': 'Нужен номер точки памяти (expected_commit).'}
    key = body.get('id')
    if op not in ('save', 'preview') and not isinstance(key, str):
        return 400, {'error': 'Укажи ID вещи.'}
    result = {}

    def mutate(state):
        items = get_keepsakes(state)
        day = str((state.get('scene') or {}).get('clock') or '')[:10]
        if op != 'save' and key not in items:
            raise KeyError(key)
        if op == 'delete':
            del items[key]
            result['id'] = key
            return
        if op == 'transfer':
            saved = transfer_keepsake(
                state, key, holder_type=body.get('holder_type', 'actor'), holder_id=body.get('holder_id'),
                visibility=body.get('visibility'), actor_ids=names, current_day=day, reason=body.get('reason') or '',
            )
        else:
            item = {'id': key, 'status': 'archived'} if op == 'archive' else body.get('item', body)
            if not isinstance(item, dict):
                raise ValueError('Нужна карточка вещи.')
            if item.get('id') and item['id'] not in items:
                raise KeyError(item['id'])
            saved = save_keepsake(state, item, actor_ids=names, current_day=day)
        result['id'] = saved['id']

    try:
        with pipeline.db_lock:
            head = active_commit(pipeline.db)
            if expected is not None and expected != head:
                return 409, {'error': 'Память изменилась. Обнови полку и проверь держателя вещи.'}
            state = pipeline.view.state(head)
            names = actor_names(pipeline.campaign, state, pipeline.view.cards(head))
            if op == 'preview':
                selected = select_keepsakes(
                    state, present_actors=string_list(body.get('present_actors')),
                    protagonist_id=pipeline.campaign.protagonist.id, name_map=names, history=[],
                    place_key=str(body.get('place_key') or ''), player_action=str(body.get('player_action') or ''),
                )
                return 200, {**asdict(selected), 'commit_id': head}
            cid = write_commit(pipeline.db, pipeline.tree, mutate, origin='panel:keepsakes:' + op, expected=head)
        return 200, {**result, 'status': 'deleted' if op == 'delete' else 'saved', 'commit_id': cid}
    except KeyError:
        return 404, {'error': 'Вещь не найдена в текущей точке.'}
    except (ValueError, TypeError) as exc:
        return 400, {'error': str(exc)}
    except RuntimeError as exc:
        if str(exc).startswith('Head commit mismatch'):
            return 409, {'error': 'Память изменилась. Обнови полку.'}
        raise
