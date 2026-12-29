"""Preview the bound AIR slot. Only an explicit, revalidated action changes Neon."""
from datetime import datetime, timezone
import hashlib
import json

from ..air.save_scene import SnapshotUnavailable, read_saved_scene
from ..memory import active_commit, write_commit
from ..observe.ledger import story_keys
from ..story.session import open_session, session_version
from ..world.keepsakes import actor_names


def _fold(value):
    return ' '.join(value.casefold().replace('ё', 'е').split())


def _turn_check(db, snapshot, request, state):
    if not request:
        return 'unknown'
    _, call_id, _, stamp, status = request
    if status != 'ok' or call_id in ((state.get('review_meta') or {}).get('undo_calls') or []):
        return 'unknown'
    if stamp:
        try:
            created = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
            if snapshot.saved_at < (created if created.tzinfo else created.replace(tzinfo=timezone.utc)):
                return 'older'
        except ValueError:
            pass
    row = db.execute(
        'SELECT l.story_hash,m.story FROM turn_log l LEFT JOIN manual_review_turns m ON m.call_id=l.call_id '
        'WHERE l.call_id=?', (call_id,)).fetchone()
    if not row or not snapshot.last_story_hash:
        return 'unknown'
    expected = story_keys(row[1])[0] if row[1] is not None else row[0]
    if not expected:
        return 'unknown'
    return 'match' if snapshot.last_story_hash == expected else 'different'


def compare_air_scene(api):
    snapshot = read_saved_scene(api.pipeline.campaign)
    with api.pipeline.db_lock:
        return _preview(api, snapshot)[0]


def _preview(api, snapshot):
    """Caller owns db_lock. Keep canonical IDs server-side even on apply."""
    pipe = api.pipeline
    campaign = pipe.campaign
    head = active_commit(pipe.db)
    state, cards = pipe.view.state(head), pipe.view.cards(head)
    session = open_session(pipe.db)
    # A roster edit supersedes the old room, but the story can still be checked.
    place, roster, request = api._compute_live_roster(state, cards, session)
    check = _turn_check(pipe.db, snapshot, request, state)

    # Match exact, unambiguous aliases only. Never assign an unknown visitor
    # to the first character with the same title or first name.
    names = actor_names(campaign, state, cards)
    aliases = {}
    sheets = (state.get('characters') or {}).get('sheets') or {}
    for aid, name in names.items():
        labels = [aid, name]
        for source in (campaign.cast_catalog, cards, sheets):
            card = source.get(aid) or {}
            labels.extend(card.get(k) for k in ('name', 'display_name', 'short_name', 'ru_name'))
            labels.extend(card.get('aliases') or [])
        for label in labels:
            if isinstance(label, str) and label.strip():
                aliases.setdefault(_fold(label), set()).add(aid)

    people = []
    matched = []
    moves = snapshot.moves
    for kind, name in (moves.occupants if moves else snapshot.occupants):
        candidates = aliases.get(_fold(name), set())
        aid = next(iter(candidates)) if len(candidates) == 1 else None
        if aid == campaign.protagonist.id:
            aid = None
        if aid:
            matched.append(aid)
        people.append({'kind': kind, 'name': name, 'in_neon': aid in roster.effective if aid else None})
    result = {
        'commit_id': head,
        'saved_at': snapshot.saved_at.isoformat(), 'place': snapshot.place, 'player': snapshot.player,
        'moves': {'entered': moves.entered, 'left': moves.left} if moves else None,
        'people': people, 'same_place': _fold(snapshot.place) == _fold(place),
        'neon_place': place, 'neon_names': [names.get(a, a) for a in roster.effective],
        'manual': roster.corrections_active,
        'only_neon': [names.get(a, a) for a in roster.effective if a not in matched],
        'seq': request[2] if request else None, 'turn_check': check,
        'arrived_after_story': snapshot.arrived_after_story,
    }
    if check in ('older', 'different') or (request and check == 'unknown'):
        blocked = 'Сначала проверь последний ход и слот AIR.'
    elif len(matched) != len(people):
        blocked = 'Не все имена однозначно связаны с досье. Проверь имена и псевдонимы NPC.'
    elif len(set(matched)) != len(matched):
        blocked = 'Несколько персонажей AIR совпали с одним досье. Проверь псевдонимы NPC.'
    elif result['same_place'] and set(matched) == set(roster.effective) and not roster.corrections_active:
        blocked = 'Локация и состав уже совпадают.'
    else:
        blocked = ''
    # Bind the click to the exact preview, including moves that did not touch my_save.txt.
    identity = [result, campaign.air_save_slot, snapshot.last_story_hash, matched,
                session_version(session), request[1] if request else None]
    result['snapshot_id'] = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    result['apply_blocked'] = blocked
    return result, matched


def apply_air_scene(api, body):
    if not isinstance(body, dict):
        return 400, {'error': 'Нужны данные сверки с AIR.'}
    key = body.get('snapshot_id')
    expected = body.get('expected_commit')
    if not isinstance(key, str) or len(key) != 64 or type(expected) is not int:
        return 400, {'error': 'Сначала нажми «Сверить с AIR».'}
    pipe = api.pipeline
    # Never hold the game or database lock while reading the save and Player.log.
    try:
        snapshot = read_saved_scene(pipe.campaign)
    except SnapshotUnavailable as exc:
        return 409, {'error': str(exc)}
    if not pipe.game_lock.acquire(blocking=False):
        return 409, {'error': 'Идёт ход AIR. Повтори сверку после его завершения.'}
    try:
        with pipe.db_lock:
            preview, actors = _preview(api, snapshot)
            if expected != preview['commit_id'] or key != preview['snapshot_id']:
                return 409, {'error': 'Сцена AIR или Неона изменилась. Повтори сверку.'}
            if preview['apply_blocked']:
                return 409, {'error': preview['apply_blocked']}

            def mutate(state):
                state.setdefault('scene', {}).update(location=snapshot.place, present=actors, corrections={})

            # Unlike panel:scene this edit must not reset the source of the game date.
            try:
                cid = write_commit(pipe.db, pipe.tree, mutate, origin='panel:air_scene', expected=expected,
                                   lock=pipe.db_lock)
            except RuntimeError:
                if active_commit(pipe.db) != expected:
                    return 409, {'error': 'Память изменилась. Повтори сверку.'}
                raise
            return 200, {'commit_id': cid, 'count': len(actors), 'place': snapshot.place}
    finally:
        pipe.game_lock.release()
