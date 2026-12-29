"""Opt-in suggestions for the node actually shown to the Writer on reviewed turns."""
from ..story.matcher import cast_match, newly_ready, story_graph
from ..story.model import apply_node_status

SCHEMA = '{"node_id":"id","suggested_status":"completed|paused|active","outcome":"","progress":"","reason":""}'
RULES = (
    '\nСюжетные узлы. active_nodes — замыслы, не факты. Только по сыгранным событиям Шага 1 '
    'в указанных ходах предложи story_node_updates. Если цель явно достигнута, предложи completed '
    'с конкретным исходом (id из outcomes, если заданы). При явном прерывании — paused, '
    'при существенном продвижении — active с progress. Обоснуй reason конкретным событием. '
    'Само присутствие, смена места или план не доказывают исход. При сомнении верни [].'
)


def _turns(node, snapshot):
    for turn in snapshot.get('turns') or []:
        if snapshot.get('ledger_snapshot'):
            if (turn.get('active_node_id') == node['id']
                    and turn.get('activation_id', '') == node.get('activation_id', '')):
                yield turn
            continue
        if turn.get('active_node_id', node['id']) != node['id']:
            continue
        pid = (snapshot.get('protagonist') or {}).get('id', '')
        needed, _, full, partial = cast_match(node, set(turn.get('present_actors') or []), pid)
        if not needed or full or partial or turn.get('present_actors') is None:
            yield turn


def active_nodes(state, snapshot):
    result = []
    for node in story_graph(state).get('nodes', {}).values():
        if node.get('status') != 'active':
            continue
        turns = list(_turns(node, snapshot))
        if turns:
            entry = {k: node.get(k) for k in ('id', 'title', 'premise', 'beats', 'outcomes', 'progress')}
            entry['turns'] = [t.get('seq') for t in turns]
            result.append(entry)
    return result


def clean_updates(raw, nodes):
    eligible = {n['id']: n for n in nodes}
    result = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        key = item.get('node_id')
        node = eligible.get(key) if isinstance(key, str) else None
        status = item.get('suggested_status')
        if not node or status not in ('completed', 'paused', 'active'):
            continue
        if any(not isinstance(item.get(k, ''), str) for k in ('reason', 'outcome', 'progress')):
            continue
        reason = item.get('reason', '').strip()
        progress = item.get('progress', '').strip()
        if not reason or (status == 'active' and not progress):
            continue
        outcome = item.get('outcome', '').strip() if status == 'completed' else ''
        options = node.get('outcomes') or []
        if status == 'completed' and (not outcome or options and outcome not in {o['id'] for o in options}):
            continue
        result.append(dict(node_id=key, title=node['title'], suggested_status=status, outcome=outcome,
                           outcomes=options, progress=progress, reason=reason))
        del eligible[key]
    return result


def apply_updates(state, base, snapshot, selected, *, day, leap_years):
    checked = clean_updates(selected, active_nodes(base, snapshot))
    if len(checked) != len(selected):
        raise ValueError('Проверь исход и обоснование узла в Разборе.')
    before = story_graph(state)
    initial = {'world_state': {'story_graph': dict(before)}}
    for change in checked:
        key = change['node_id']
        node = story_graph(base)['nodes'][key]
        if node != before['nodes'].get(key):
            raise ValueError('Сюжетный узел изменился. Обнови Разбор или сними отметку.')
        turns = list(_turns(node, snapshot))
        played = turns[-1].get('game_date') or (base.get('scene') or {}).get('clock')
        if not snapshot.get('ledger_snapshot'):
            played = turns[-1].get('game_date') or snapshot.get('current_date') or played
        apply_node_status(state, key, change['suggested_status'], outcome=change['outcome'],
                          progress=change['progress'] or None, completed_at=str(played or '')[:10])
    return newly_ready(initial, state, day, leap_years)
