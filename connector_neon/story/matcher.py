"""Read-only readiness, cast matching and ranking for the scene and graph."""
import re

from .model import ensure_story_graph, is_node_ready, line_completions

RANK = {'C': 0, 'C+': 1, 'C++': 2, 'B': 3, 'B+': 4, 'A': 5, 'A+': 6, 'S': 7}


def story_graph(state):
    world = state.get('world_state') or {}
    if world.get('story_graph'):
        return world['story_graph']
    if any(world.get(k) for k in ('storylines', 'scenarios', 'supports')):
        # Import legacy content into an ephemeral container until the first graph write.
        return ensure_story_graph({'world_state': dict(world)})
    return {}


def launch_mode(state):
    return 'auto_armed' if story_graph(state).get('mode') == 'auto_armed' else 'suggest'


def readiness(state, current_day='', leap_years=False):
    """Graph readiness is independent of the current roster and temporary snooze."""
    graph = story_graph(state)
    nodes, lines = graph.get('nodes', {}), graph.get('lines', {})
    completed = line_completions(nodes)
    ready = {}
    for key, node in nodes.items():
        if node.get('status') != 'prepared':
            ready[key] = False, 'status:' + str(node.get('status'))
        elif lines.get(node.get('line_id'), {}).get('status', 'active') != 'active':
            ready[key] = False, 'line_inactive'
        else:
            ready[key] = is_node_ready(node, nodes, current_day=current_day, leap_years=leap_years,
                                       completions=completed)
    return ready


def newly_ready(before, after, day, leap_years):
    old = readiness(before, day, leap_years)
    nodes = story_graph(after).get('nodes', {})
    return [{'id': key, 'title': nodes[key]['title']} for key, (ready, _) in readiness(after, day, leap_years).items()
            if ready and not old.get(key, (False,))[0]]


def _place(value):
    return ' '.join(re.sub(r'\s*(?:->|→)\s*', ' → ', value.casefold().replace('ё', 'е')).split())


def cast_match(node, present, protagonist_id):
    needed = set(node.get('participants') or ()) - {protagonist_id}
    matched = needed & present
    full = bool(needed) and matched == needed
    partial = len(needed) >= 3 and not full and len(matched) >= 2 and 2 * len(matched) >= len(needed)
    return needed, matched, full, partial


def find_matching_nodes(state, *, present_actors, place_key='', current_day='', protagonist_id='',
                        leap_years=False, name_map=None):
    graph = story_graph(state)
    nodes, lines = graph.get('nodes', {}), graph.get('lines', {})
    ready = readiness(state, current_day, leap_years)
    pid = protagonist_id or state.get('protagonist_id', '')
    present = set(present_actors or ()) - {pid}
    place = _place(place_key or '')
    sheets = (state.get('characters') or {}).get('sheets') or {}
    names = name_map or {}
    ranked = []
    for order, (key, node) in enumerate(nodes.items()):
        snooze = node.get('snoozed_until_day') or ''
        if not ready[key][0] or snooze and snooze >= (current_day or '')[:10]:
            continue
        needed, matched, full, partial = cast_match(node, present, pid)
        if needed and not (full or partial):
            continue
        hints = node.get('place_hints') or []
        if isinstance(hints, str):
            hints = [hints]
        nearby = bool(place and any(re.search(r'(?<!\w)' + re.escape(_place(t)) + r'(?!\w)', place)
                                    for t in [*hints, node.get('location_hint')] if t and t.strip()))
        # With no named NPC, require an explicit location anchor and leave activation to the operator.
        if not needed and not nearby:
            continue
        one = node.get('kind') == 'support' and full and len(needed) == len(present) == 1
        armed = node.get('armed') is True
        labels = [names.get(a) or (sheets.get(a) or {}).get('name') or a for a in sorted(matched)]
        reasons = ['Взведён'] if armed else []
        if labels:
            reasons.append(', '.join(labels) + ' в сцене' + (' (1-на-1)' if one else ''))
        if partial:
            reasons.append(f'часть группы · {len(matched)} из {len(needed)}')
        if nearby:
            reasons.append('подходит место')
        if node.get('requires'):
            reasons.append('зависимости выполнены')
        line = lines.get(node.get('line_id')) or {}
        rank = node.get('rank') or ''
        score = (not armed, not full, not one, not nearby, RANK.get(rank.upper(), 8), order)
        ranked.append((score, dict(id=key, title=node.get('title') or key, kind=node.get('kind'), rank=rank,
                                   line_id=node.get('line_id', ''), line_title=line.get('title', ''),
                                   premise=str(node.get('premise') or '')[:260], armed=armed, full_match=full,
                                   partial_match=partial, one_on_one=one, location_match=nearby,
                                   missing=sorted(needed - matched), reason=' · '.join(reasons))))
    return [entry for _, entry in sorted(ranked)[:5]]
