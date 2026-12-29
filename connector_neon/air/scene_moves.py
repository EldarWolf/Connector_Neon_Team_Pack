"""Corroborate manual AIR moves after a save, solely for the comparison panel."""
from dataclasses import dataclass
from datetime import datetime, timedelta
import os
import re


_SAVE = 'eloworld got to save game.'
_STAMP = 'GenerationCancelManager: SetCurrAsLast: '
_PARENT = 'TEMP_LOG attempt set parent ent for '
_MOVE = [
    'InGameEntity:SetParentEnt (GameEntity)',
    'InGameEntity:SetAsChildOfPl (Place)',
    'InGameCpn:SetAsChildOfPl (Place)',
    'GameplayManager:MoveEntityToPlace (InGameCpn,Place)',
]
_RESET = ('ActuallyDoUndo', 'wtfsavedata', 'Applying location change:', 'PostArrivalAtPlaceLogic:',
          'eloworld got to delete save game.', 'Loading save', 'Loaded scene', 'Unloading scene')
_COUNT = re.compile(r'GetTargetedNpc \d+ \.\. (\d{1,6})')


@dataclass(frozen=True)
class MoveReport:
    occupants: tuple[tuple[str, str], ...]
    entered: tuple[str, ...]
    left: tuple[str, ...]


def _after_save(log, saved_at):
    # Never consult Player-prev.log. Ignore truncated lines, rotated files,
    # and old sessions without an identifiable save boundary.
    with log.open('rb') as stream:
        before = os.fstat(stream.fileno())
        if datetime.fromtimestamp(before.st_mtime, saved_at.tzinfo) < saved_at:
            return []
        start = max(0, before.st_size - 2 * 1024 * 1024)
        stream.seek(start)
        raw = stream.read(before.st_size - start)
        after = log.stat()
        if ((before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns)
                or not raw.endswith(b'\n')):
            return []
    lines = raw.decode('utf-8', 'replace').splitlines()[int(start > 0):]
    anchor = max((i for i, line in enumerate(lines) if line == _SAVE), default=-1)
    if anchor < 0:
        return []
    tail = lines[anchor + 1:]
    if not tail or tail[0] != 'doing backup logic.' or any(l.startswith(_RESET) for l in tail):
        return []
    # AIR reports local .NET milliseconds for the action that triggered the save.
    # Require the stamp to belong to this file, not just another log with similar names.
    for i, line in enumerate(tail[:64]):
        if line.startswith(_PARENT):
            return []
        if line.startswith(_STAMP):
            when = datetime(1, 1, 1) + timedelta(milliseconds=int(line[len(_STAMP):]))
            if abs((when - saved_at.astimezone().replace(tzinfo=None)).total_seconds()) > 5:
                return []
            return tail[i+1:]
    return []


def _replay(lines, entities, place, player_id, followers, saved):
    # The log uses InGameEntity UUIDs for the actor, its old parent and its
    # new parent. The save's npcUuids lists use the *component* UUID instead.
    here = place['parentInGameEntUuid']
    roster = dict(saved)
    parents = {}
    pending = refreshed = False
    for i, line in enumerate(lines):
        if line.startswith((_STAMP, 'Exception:', 'NullReferenceException:', 'ArgumentException:')):
            return None
        if line.startswith(_PARENT):
            if pending:
                return None
            fields = line[len(_PARENT):].split(' .. ')
            if len(fields) != 6 or fields[4] != 'True' or lines[i+1:i+5] != _MOVE:
                return None
            _, owner_id, tag = fields[0].rsplit(':', 2)
            destination, new, old = (field.rsplit(':', 1)[1] for field in fields[1:4])
            owner = entities[owner_id]
            if (tag != 'InGameEntity' or entities[new]['plUuid'] != destination
                    or entities[destination]['parentInGameEntUuid'] != new):
                return None
            uid = owner.get('chaUuid')
            if not uid:  # Moving an item cannot add an NPC.
                continue
            actor = entities[uid]
            if (uid == player_id or uid in followers or actor['parentInGameEntUuid'] != owner_id
                    or type(actor['corpseState']) is not int or actor['corpseState'] != 0
                    or parents.get(uid, owner['parentEntUuid']) != old
                    or (uid in roster) != (old == here)):
                return None
            original = entities[entities[owner['parentEntUuid']]['plUuid']]
            if original['parentInGameEntUuid'] != owner['parentEntUuid']:
                return None
            if uid in original['npcUuids']:
                kind = 'npc'
            elif uid in original['enemyUuids']:
                kind = 'enemy'
            else:
                return None
            parents[uid] = new
            roster.pop(uid, None)
            if new == here:
                name = owner.get('name') or actor.get('name')
                if not isinstance(name, str) or not name.strip():
                    return None
                roster[uid] = (kind, name.strip())
            pending, refreshed = True, False
        elif line == 'got update grid selections.':
            refreshed = True
        elif count := _COUNT.fullmatch(line):
            # A menu click or an attempted change alone is not confirmation.
            if (pending and not refreshed) or int(count[1]) != len(roster):
                return None
            pending = False
    if pending or roster.keys() == saved.keys():
        return None
    return MoveReport(tuple(roster.values()),
                      tuple(name for uid, (_, name) in roster.items() if uid not in saved),
                      tuple(name for uid, (_, name) in saved.items() if uid not in roster))


def confirmed_moves(log, saved_at, entities, place, player_id, followers, saved):
    """Fail closed on unavailable, ambiguous or incomplete diagnostics."""
    try:
        lines = _after_save(log, saved_at)
        if lines:
            return _replay(lines, entities, place, player_id, followers, saved)
    except (OSError, KeyError, TypeError, ValueError, IndexError, OverflowError):
        pass
    return None
