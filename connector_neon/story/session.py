"""Bind story beats to the open scene, inside the caller's memory transaction."""
from copy import deepcopy
import json
from uuid import uuid4

from ..memory.model import utc_now
from .matcher import cast_match, story_graph


def open_session(db):
    return db.execute(
        "SELECT id,place_key,roster_json,brief_json,revision FROM scene_sessions WHERE status='open' LIMIT 1"
    ).fetchone()


def session_version(row):
    return (row[0], row[4]) if row else ('', 0)


def active_for_cast(state, present):
    pid = state.get('protagonist_id', '')
    for node in story_graph(state).get('nodes', {}).values():
        if node.get('status') != 'active':
            continue
        if present is None:
            return node
        needed, _, full, partial = cast_match(node, set(present) - {pid}, pid)
        if not needed or full or partial:
            return node
    return None


def clear_binding(brief):
    for key in ('active_node_id', 'active_node_title', 'activation_id', 'beats', 'summary', 'theme', 'participants_prep',
                'director_meta', 'corrector_meta', 'resolved', 'resolution_note'):
        brief.pop(key, None)


def bound_to(brief, node):
    return bool(node and brief.get('active_node_id') == node['id']
                and brief.get('activation_id', '') == node.get('activation_id', ''))


def compatible_brief(brief, node):
    """Never replay another cast's beats, including after switching branches."""
    if brief.get('active_node_id') and not bound_to(brief, node):
        brief = dict(brief)
        clear_binding(brief)
    return brief


def bind_node(brief, node, direction=None):
    if brief.get('active_node_id'):
        clear_binding(brief)
    pinned = [b for b in brief.get('beats') or [] if b.get('pinned')]
    beats = deepcopy(node.get('beats') or [])
    if not any(b.get('status') == 'now' for b in beats):
        first = next((b for b in beats if b.get('status') not in ('done', 'skipped')), None)
        if first:
            first['status'] = 'now'
    clear_binding(brief)
    brief.update(active_node_id=node['id'], active_node_title=node['title'],
                 activation_id=node.get('activation_id', ''),
                 summary='Сцена: ' + node['title'], beats=beats)
    if direction:
        brief.update(direction)
    if pinned:
        for b in pinned:
            if b.get('status') == 'now' and any(x.get('status') == 'now' for x in brief['beats']):
                b['status'] = 'next'
        brief['beats'] = pinned + brief['beats']


def attach_session(db, *, node, actors, place, version, direction=None):
    row = open_session(db)
    if session_version(row) != version:
        raise RuntimeError('Сцена изменилась во время подготовки узла. Обнови панель.')
    now = utc_now()
    if row and row[1] and row[1] != place:
        db.execute("UPDATE scene_sessions SET status='closed', closed_at=?, close_reason='location_change' WHERE id=?",
                   (now, row[0]))
        row = None
    brief = json.loads(row[3] or '{}') if row else {'marks': []}
    bind_node(brief, node, direction)
    roster = json.dumps(actors, ensure_ascii=False)
    payload = json.dumps(brief, ensure_ascii=False)
    if row:
        db.execute('UPDATE scene_sessions SET place_key=?, roster_json=?, brief_json=?, updated_at=?, '
                   'revision=revision+1 WHERE id=?', (place, roster, payload, now, row[0]))
        return row[0]
    sid = 'scene_' + uuid4().hex[:10]
    db.execute("INSERT INTO scene_sessions(id,status,place_key,roster_json,brief_json,opened_at,updated_at,revision) "
               "VALUES(?,'open',?,?,?,?,?,1)", (sid, place, roster, payload, now, now))
    return sid


def detach_session(db, node_ids):
    row = open_session(db)
    if not row:
        return
    brief = json.loads(row[3] or '{}')
    if brief.get('active_node_id') not in node_ids:
        return
    clear_binding(brief)
    db.execute('UPDATE scene_sessions SET brief_json=?, updated_at=?, revision=revision+1 WHERE id=?',
               (json.dumps(brief, ensure_ascii=False), utc_now(), row[0]))
