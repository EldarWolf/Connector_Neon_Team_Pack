"""Share one activation transaction between the panel and live AIR turns."""
import json

from ..memory import active_commit, write_commit
from ..observe import resolve_scene_roster
from .matcher import find_matching_nodes, story_graph
from .model import apply_node_status
from .session import attach_session, open_session, session_version


def activate_live(pipeline, node_id, *, expected, actors, place, run_director=False, version=None):
    """Only an explicit panel action can request a new plan from the Director."""
    with pipeline.db_lock:
        if active_commit(pipeline.db) != expected:
            raise RuntimeError('Память изменилась. Обнови сцену.')
        state = pipeline.view.state(expected)
        node = story_graph(state)['nodes'][node_id]
        row = open_session(pipeline.db)
        if version is not None and version != session_version(row):
            raise RuntimeError('Изменился состав сцены. Проверь подсказку.')
        version = session_version(row)
        brief = json.loads(row[3] or '{}') if run_director and row and row[1] == place else {}
    direction = None
    if run_director:
        from ..director.scene_director import run_scene_director
        # Keep SQLite unlocked during inference. Publish the node and its prepared beats together.
        try:
            direction = run_scene_director(
                pipeline, place_key=place, present_actors=actors, prepare_for=node,
                author_request=brief.get('author_request', ''), desired_beats=brief.get('desired_beats') or 4,
                narrator_note=brief.get('narrator_note', ''),
            )
        except Exception as exc:
            raise RuntimeError(f'Активация отменена. Режиссёр не подготовил сцену. {exc}') from exc
    return _commit_activation(pipeline, node_id, expected=expected, actors=actors, place=place,
                              version=version, origin='panel:node_status:', direction=direction)


def _commit_activation(pipeline, node_id, *, expected, actors, place, version, origin, direction=None):
    """Publish the active node and the bound scene together, with no model calls."""
    node = None
    result = {'node_id': node_id}

    def mutate(snapshot):
        nonlocal node
        node = apply_node_status(snapshot, node_id, 'active')

    def after(_):
        result['title'] = node['title']
        result['node_beat_count'] = len(node.get('beats') or [])
        result['scene_id'] = attach_session(pipeline.db, node=node, actors=actors, place=place,
                                            version=version, direction=direction)

    result['commit_id'] = write_commit(pipeline.db, pipeline.tree, mutate, after=after, expected=expected,
                                       origin=origin + node_id, lock=pipeline.db_lock)
    return result


def auto_activate(pipeline, req, head):
    from ..director import resolve_present_actors
    with pipeline.db_lock:
        if pipeline.view.get_path(head, 'world_state', 'story_graph', 'mode', default='suggest') != 'auto_armed':
            return None
        state = pipeline.view.state(head)
        if any(n.get('status') == 'active' for n in story_graph(state).get('nodes', {}).values()):
            return None
        cards = pipeline.view.cards(head)
        place = req.scene.place_key if req.scene else str(state.get('scene', {}).get('location') or 'unknown')
        observed = resolve_present_actors(req.scene.names if req.scene else None, state, pipeline.campaign, cards)
        actors = resolve_scene_roster(place_key=place, observed_actors=observed, state=state).effective
        day = req.clock.date if req.clock else str(state.get('scene', {}).get('clock') or '')[:10]
        matches = find_matching_nodes(state, present_actors=actors, place_key=place, current_day=day,
                                      protagonist_id=pipeline.campaign.protagonist.id,
                                      leap_years=pipeline.campaign.calendar.leap_years)
        chosen = next((m for m in matches if m['armed'] and m['full_match']), None)
        if not chosen:
            return None
        # Do not delay AIR or let a late background plan overwrite played beats.
        return _commit_activation(pipeline, chosen['id'], expected=head, actors=actors, place=place,
                                  version=session_version(open_session(pipeline.db)), origin='world:auto_armed:')
