"""Read the roster of one explicitly bound AI Roguelite save. Never issue a turn."""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from uuid import UUID

from ..observe.ledger import story_keys
from .scene_moves import MoveReport, confirmed_moves


class SnapshotUnavailable(ValueError):
    """A safe, user-facing explanation. Never expose the save path or JSON."""


@dataclass(frozen=True)
class SavedScene:
    saved_at: datetime
    place: str
    player: str
    occupants: tuple[tuple[str, str], ...]
    last_story_hash: str | None
    arrived_after_story: bool
    moves: MoveReport | None = None


def _save_file(slot):
    if not slot:
        raise SnapshotUnavailable('Слот AIR не привязан к кампании. Укажи air_save_slot в neon_config.json.')
    try:
        if str(UUID(slot)) != slot.lower():
            raise ValueError
    except ValueError:
        raise SnapshotUnavailable('Проверь UUID слота AIR в настройках кампании.') from None
    return Path.home() / 'AppData/LocalLow/MaxLoh/AI Roguelite/save' / slot / 'my_save.txt'


def _stamp(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def read_saved_scene(campaign):
    """No slot discovery, fallback to older backups, caching or database writes."""
    path = _save_file(campaign.air_save_slot)
    try:
        with path.open('r', encoding='utf-8-sig') as file:
            before = os.fstat(file.fileno())
            data = json.load(file)
            if _stamp(os.fstat(file.fileno())) != _stamp(before) or _stamp(path.stat()) != _stamp(before):
                raise SnapshotUnavailable('AIR обновляет сохранение. Повтори сверку через несколько секунд.')
    except FileNotFoundError:
        raise SnapshotUnavailable('Сохранение привязанного слота AIR не найдено.') from None
    except OSError:
        raise SnapshotUnavailable('Сохранение AIR сейчас недоступно для чтения. Повтори сверку позже.') from None
    except (json.JSONDecodeError, UnicodeError, RecursionError):
        raise SnapshotUnavailable('Не удалось прочитать сохранение. Дождись окончания записи AIR и повтори сверку.') from None

    if not isinstance(data, dict) or data.get('saveVersion') != 2:
        raise SnapshotUnavailable('Неизвестный формат сохранения AIR. Нужен формат версии 2.')
    try:
        log = path.parent.parent.parent / 'Player.log'
        scene = _decode(data, campaign, datetime.fromtimestamp(before.st_mtime, timezone.utc), log)
        if _stamp(path.stat()) != _stamp(before):
            raise SnapshotUnavailable('AIR обновляет сохранение. Повтори сверку через несколько секунд.')
        return scene
    except (KeyError, TypeError, AttributeError, OSError):
        raise SnapshotUnavailable('В сохранении AIR не хватает данных для надёжной сверки состава.') from None


def _decode(data, campaign, saved_at, log):
    entities = {e['uuid']: e for e in data['serializableGameEntities']}
    if len(entities) != len(data['serializableGameEntities']):
        raise SnapshotUnavailable('В сохранении AIR повторяются идентификаторы объектов.')
    place = entities[data['currentPlaceUuid']]
    scenario = entities[data['scenarioStateUuid']]
    player_id = data['serializablePlayerCharacter']['serializablePcGameEntV2']['chaUuid']

    def label(entity):
        owner = entities[entity['parentInGameEntUuid']] if entity.get('parentInGameEntUuid') else entity
        name = owner.get('name') or entity.get('name')
        if not isinstance(name, str) or not name.strip():
            raise KeyError('name')
        return name.strip()

    player = label(entities[player_id])
    if player.casefold() not in {campaign.protagonist.name.casefold(), campaign.protagonist.id.casefold()}:
        raise SnapshotUnavailable('Герой в слоте AIR отличается от героя кампании. Проверь привязку слота.')

    # Physical presence comes from the current place only. Separate companions
    # travel with the player. A mention, a previous room or a nearby room is not evidence.
    seen = {player_id}
    people = {}
    for kind, owner, key in [('npc', place, 'npcUuids'), ('follower', scenario, 'followerUuids'),
                             ('enemy', place, 'enemyUuids')]:
        if not isinstance(owner[key], list):
            raise TypeError(key)
        for uid in owner[key]:
            if uid in seen:
                continue
            actor = entities[uid]
            if type(actor['corpseState']) is not int or actor['corpseState'] not in (0, 1, 2):
                raise TypeError('corpseState')
            if actor['corpseState'] != 0:
                continue
            seen.add(uid)
            people[uid] = (kind, label(actor))

    # V2 names and containment normally live on the InGameEntity wrapper.
    parts = []
    visited = set()
    node = place
    while node:
        owner = entities[node['parentInGameEntUuid']] if node.get('parentInGameEntUuid') else node
        if owner['uuid'] in visited:
            raise SnapshotUnavailable('Не удалось разобрать иерархию локации AIR.')
        visited.add(owner['uuid'])
        parts.append(label(owner))
        parent = (owner.get('parentEntUuid') or node.get('parentPlaceUuid') or node.get('parentRegionUuid')
                  or node.get('parentVwUuid'))
        node = entities[parent] if parent else None
    if place.get('parentVwUuid') and place['parentVwUuid'] not in visited:
        parts.append(label(entities[place['parentVwUuid']]))

    # AIR can append ARRIVAL_AT_PLACE (2) without another REGULAR (1) story.
    # Do not expose story text, or use these records to confirm a Neon turn.
    chain = entities.get(scenario.get('storyChainUuid')) or {}
    digest = None
    arrived = False
    for uid in reversed(chain.get('storyTurnUuids') or []):
        turn = entities.get(uid)
        if not turn:
            break
        if turn.get('storyTurnType') == 2:
            arrived = True
        if turn.get('storyTurnType') == 1:
            digest = story_keys(turn.get('resultingStoryStr'))[0]
            break
    moves = confirmed_moves(log, saved_at, entities, place, player_id, scenario['followerUuids'], people)
    return SavedScene(saved_at, ' -> '.join(reversed(parts)), player, tuple(people.values()), digest, arrived, moves)
