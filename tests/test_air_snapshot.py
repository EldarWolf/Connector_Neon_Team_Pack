"""Preview AIR's roster and apply it explicitly without playing or confirming a turn."""
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from connector_neon.air.save_scene import _save_file, read_saved_scene, SnapshotUnavailable
from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.memory import active_commit, set_active_commit, write_commit
from connector_neon.panel import PanelApi
from connector_neon.review import TwoStepReview
from connector_neon.store import open_store
from connector_neon.story.session import open_session


SLOT = '12345678-0000-0000-0000-000000000001'
STORY = 'Лия осталась у окна.'
ENDPOINT = '/panel/api/live-scene/air-snapshot'
APPLY = ENDPOINT + '/apply'


def save_marker(path):
    elapsed = datetime.fromtimestamp(path.stat().st_mtime) - datetime.min
    return ('eloworld got to save game.\ndoing backup logic.\npostarrival sw 17: 539\n'
            f'GenerationCancelManager: SetCurrAsLast: {int(elapsed.total_seconds()*1000)}\n')


def manual_move(who, count, leaving=False):
    old, new, dest = ('outer', 'garden', 'other_room') if leaving else ('garden', 'outer', 'room')
    return ('GOT to move here.\n'
            f'TEMP_LOG attempt set parent ent for Name:{who}:InGameEntity .. Room:{dest} .. '
            f'Room:{new} .. Previous:{old} .. True .. UnityEngine.StackTraceUtility:ExtractStackTrace ()\n'
            'InGameEntity:SetParentEnt (GameEntity)\nInGameEntity:SetAsChildOfPl (Place)\n'
            'InGameCpn:SetAsChildOfPl (Place)\nGameplayManager:MoveEntityToPlace (InGameCpn,Place)\n'
            'got update grid selections.\n'
            f'GetTargetedNpc 0 .. {count}\n')


def empty_square_with_visitors(data):
    entities = data['serializableGameEntities']
    by_id = {e['uuid']: e for e in entities}
    by_id['room'].update(npcUuids=[], enemyUuids=[])
    by_id['other_room']['parentInGameEntUuid'] = 'garden'
    by_id['scenario']['followerUuids'] = []
    entities.append(dict(uuid='garden', name='Сад', plUuid='other_room'))
    for who, name in [('first', 'Фердинанд'), ('second', 'Лоренц'), ('third', 'Лисития'), ('fourth', 'Йеритца')]:
        uid = 'cha-' + who
        by_id['other_room']['npcUuids'].append(uid)
        entities.append(dict(uuid=who, chaUuid=uid, parentEntUuid='garden', name=name))
        entities.append(dict(uuid=uid, parentInGameEntUuid=who, corpseState=0))


def game_save():
    return dict(
        saveVersion=2, scenarioStateUuid='scenario', currentPlaceUuid='room',
        serializablePlayerCharacter={'serializablePcGameEntV2': {'chaUuid': 'pc'}},
        serializableGameEntities=[
            dict(uuid='scenario', followerUuids=['companion', 'visitor'], storyChainUuid='chain'),
            dict(uuid='room', name='Плац', parentInGameEntUuid='outer', parentVwUuid='world',
                 npcUuids=['visitor', 'gone', 'pc'], enemyUuids=['rival']),
            dict(uuid='outer', name='Плац', parentEntUuid='region', plUuid='room'),
            dict(uuid='region', name='Академия', parentVwUuid='world'),
            dict(uuid='world', name='Мир'),
            dict(uuid='pc', name='Айден', corpseState=0),
            dict(uuid='visitor', name='Устаревшее имя', parentInGameEntUuid='npc', corpseState=0),
            dict(uuid='npc', name='Профессор Лия'),
            dict(uuid='gone', name='Умерший', corpseState=2),
            dict(uuid='companion', name='Спутник', corpseState=0),
            dict(uuid='rival', name='Соперник', corpseState=0),
            dict(uuid='other_room', name='Сад', npcUuids=['distant']),
            dict(uuid='distant', name='Кто-то в саду', corpseState=0),
            dict(uuid='chain', storyTurnUuids=['story', 'move']),
            dict(uuid='story', storyTurnType=1, resultingStoryStr=STORY),
            dict(uuid='move', storyTurnType=2, resultingStoryStr='Переход без вызова Писателя.'),
        ])


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        mock_home = patch('connector_neon.air.save_scene.Path.home', return_value=home)
        mock_home.start()
        self.addCleanup(mock_home.stop)
        (home / 'campaign.json').write_text('{"id":"test"}', encoding='utf-8')
        (home / 'neon_config.json').write_text(json.dumps({
            'air_save_slot': SLOT, 'protagonist': {'id': 'aiden', 'name': 'Айден'}}), encoding='utf-8')
        (home / 'characters.json').write_text(json.dumps([
            dict(id='lia', name='Лия', aliases=['Профессор Лия', 'Общее имя']),
            dict(id='anna', name='Анна', aliases=['Общее имя'])]), encoding='utf-8')
        self.campaign = load_campaign(home)
        self.file = _save_file(SLOT)
        self.file.parent.mkdir(parents=True)
        self.data = game_save()
        self.by_id = {e['uuid']: e for e in self.data['serializableGameEntities']}
        self.save()
        self.db = open_store(home / 'test.db', create=True, shared=True)
        self.addCleanup(self.db.close)
        self.calls = []
        def fake(role, route, body):
            self.calls.append(role)
            return {'choices': [{'message': {'content': json.dumps({'story': STORY})}}]}
        self.pipe = TurnPipeline(self.db, self.campaign, PresetStore(home / 'routes.json'), llm_caller=fake)
        self.pipe.presets.save({'prose_mode': False})
        self.api = PanelApi(self.pipe, TwoStepReview(self.pipe))
        def seed(state):
            state['scene'].update(location='Сад', present=['lia'])
            state['characters']['sheets'] = {'lia': {'name': 'Лия'}, 'anna': {'name': 'Анна'}}
        write_commit(self.db, self.pipe.tree, seed)

    def save(self):
        self.file.write_text(json.dumps(self.data, ensure_ascii=False), encoding='utf-8-sig')

    def log(self, tail):
        path = self.file.parents[2] / 'Player.log'
        path.write_text(save_marker(self.file) + tail, encoding='utf-8')

    def test_four_moves_after_arrival_leave_the_save_and_neon_unchanged(self):
        self.turn()
        empty_square_with_visitors(self.data)
        self.save()
        before = self.file.read_bytes()
        moves = ''.join(manual_move(key, n) for n, key in enumerate(('first', 'second', 'third', 'fourth'), 1))
        self.log(moves)
        observed = self.check()
        expected = ['Фердинанд', 'Лоренц', 'Лисития', 'Йеритца']
        self.assertEqual(observed['moves'], {'entered': expected, 'left': []})
        self.assertEqual([p['name'] for p in observed['people']], expected)
        self.assertEqual(observed['neon_names'], ['Лия'])
        self.assertEqual(self.file.read_bytes(), before)
        self.log(moves + manual_move('third', 3, leaving=True))
        self.assertEqual(self.check()['moves']['entered'], ['Фердинанд', 'Лоренц', 'Йеритца'])
        self.log(moves + 'ActuallyDoUndo debug: False\n')
        self.assertIsNone(self.check()['moves'])
        self.assertEqual(self.check()['people'], [])

    def test_departure_is_reported_even_when_nobody_remains(self):
        empty_square_with_visitors(self.data)
        self.by_id['other_room']['npcUuids'].remove('cha-first')
        self.by_id['room']['npcUuids'].append('cha-first')
        next(e for e in self.data['serializableGameEntities'] if e['uuid'] == 'first')['parentEntUuid'] = 'outer'
        self.save()
        self.log(manual_move('first', 0, leaving=True))
        result = self.check()
        self.assertEqual(result['moves'], {'entered': [], 'left': ['Фердинанд']})
        self.assertEqual(result['people'], [])

    def test_no_guessing_from_tooltips_stale_logs_bad_ids_or_partial_moves(self):
        empty_square_with_visitors(self.data)
        self.save()
        move = manual_move('first', 1)
        for bad in ['ShowEditDetailsOrRedoImageMenu: Фердинанд .. False .. True\nGOT to move here.\n',
                    move.split('GetTargetedNpc')[0], manual_move('first', 2),
                    move.replace('first:', 'wrong:'), move.replace(':garden', ':wrong-parent'),
                    move.replace('Room:room', 'Room:wrong'), move.replace('MoveEntityToPlace', 'SomethingElse'),
                    move + 'GetTargetedNpc 0 .. 2\n', move + 'Applying location change: Двор\n',
                    move + 'wtfsavedata1 False\n', move + 'eloworld got to save game.\n',
                    move + 'GenerationCancelManager: SetCurrAsLast: 1\n', move + manual_move('second', 3)]:
            with self.subTest(tail=bad[-60:]):
                self.log(bad)
                self.assertIsNone(self.check()['moves'])
        self.by_id['other_room']['parentInGameEntUuid'] = 'outer'
        self.save()
        self.log(move)
        self.assertIsNone(self.check()['moves'])
        self.by_id['other_room']['parentInGameEntUuid'] = 'garden'
        self.save()
        self.log(move)
        os.utime(self.file, (123456789, 123456789))
        self.assertIsNone(self.check()['moves'])

    def check(self, expected=200):
        before = (active_commit(self.db), self.db.total_changes, list(self.calls))
        status, _, raw = self.api.handle_get(ENDPOINT, 'path=/ignored&slot=other')
        self.assertEqual(status, expected, raw)
        self.assertEqual((active_commit(self.db), self.db.total_changes, self.calls), before)
        self.assertNotIn(STORY, raw.decode())
        self.assertNotIn(str(self.file), raw.decode())
        return json.loads(raw)

    def turn(self):
        self.pipe.complete({'messages': [{'role': 'user', 'content': json.dumps({
            'scenario_context': '[Current location: Сад]\n[Characters in this location: Лия]\n'
                                'Current datetime: 1180-06-05 10:00',
            'conversation_history': [], 'player_input': 'Смотрю на окно.'})}]})
        self.save()

    def apply(self, preview, expected=200, **extra):
        body = dict(snapshot_id=preview['snapshot_id'], expected_commit=preview['commit_id'])
        before = (active_commit(self.db), self.db.total_changes)
        status, response = self.api.handle_post(APPLY, {**body, **extra})
        self.assertEqual(status, expected, response)
        if status != 200:
            self.assertEqual((active_commit(self.db), self.db.total_changes), before)
        return response

    def test_apply_moves_once_keeps_plan_and_clock_and_yields_to_next_header(self):
        def setup(state):
            state['scene'].update(clock='1180-06-05 09:59', context_tags=['дискуссия'])
            for aid, name in [('ferdinand', 'Фердинанд'), ('lorenz', 'Лоренц'),
                              ('lysithea', 'Лисития'), ('jeritza', 'Йеритца')]:
                state['characters']['sheets'][aid] = {'name': name}
        write_commit(self.db, self.pipe.tree, setup)
        self.turn()
        self.api.handle_post('/panel/api/scene/corrections',
                             {'place_key': 'Сад', 'added': ['anna'], 'removed': ['lia']})
        empty_square_with_visitors(self.data)
        self.save()
        self.log(''.join(manual_move(key, n) for n, key in enumerate(('first', 'second', 'third', 'fourth'), 1)))
        preview = self.check()
        self.assertEqual(preview['apply_blocked'], '')
        self.assertTrue(preview['manual'])
        parent = active_commit(self.db)
        expected_state = deepcopy(self.pipe.view.state(parent))
        session = open_session(self.db)
        calls, log, save = list(self.calls), self.file.parents[2] / 'Player.log', self.file.read_bytes()
        original_log = log.read_bytes()
        result = self.apply(preview, place='Лес', present=['anna'], clock='9999', corrections={'added': ['lia']})
        ids = ['ferdinand', 'lorenz', 'lysithea', 'jeritza']
        expected_state['scene'].update(location=preview['place'], present=ids, corrections={})
        self.assertEqual(result['count'], 4)
        self.assertEqual(active_commit(self.db), result['commit_id'])
        self.assertEqual(self.db.execute('SELECT parent_id,origin FROM commits WHERE id=?',
                                         (result['commit_id'],)).fetchone(), (parent, 'panel:air_scene'))
        self.assertEqual(self.pipe.view.state(result['commit_id']), expected_state)
        self.assertEqual(self.api._get_overview()['roster_info']['effective'], ids)
        live = self.api._get_live_scene()
        self.assertEqual(live['place_key'], preview['place'])
        self.assertEqual([a['id'] for a in live['actors']], ids)
        self.assertEqual(open_session(self.db), session)
        self.assertEqual((self.calls, log.read_bytes(), self.file.read_bytes()), (calls, original_log, save))
        self.apply(preview, 409)
        synced = self.check()
        self.assertTrue(synced['same_place'])
        self.assertEqual(synced['turn_check'], 'match')
        self.assertIn('уже совпадают', synced['apply_blocked'])
        self.apply(synced, 409)
        set_active_commit(self.db, parent)
        self.assertEqual(self.api._get_live_scene()['place_key'], 'Сад')
        set_active_commit(self.db, result['commit_id'])
        self.turn()
        self.assertEqual(self.api._get_live_scene()['place_key'], 'Сад')
        self.assertEqual(self.api._get_live_scene()['roster_info']['effective'], ['lia'])

    def test_apply_rechecks_save_log_memory_and_inflight_turn(self):
        self.turn()
        empty_square_with_visitors(self.data)
        self.save()
        preview = self.check()
        self.assertFalse(preview['apply_blocked'])
        with self.pipe.game_lock:
            self.assertIn('Идёт ход', self.apply(preview, 409)['error'])
        self.assertEqual(self.api.handle_post(APPLY, {})[0], 400)
        self.apply(preview, 400, expected_commit='bad')
        self.apply(preview, 409, snapshot_id='x' * 64)
        self.log(manual_move('first', 1))
        self.assertIn('изменилась', self.apply(preview, 409)['error'])
        self.log('')
        self.by_id['outer']['name'] = 'Другая комната'
        self.save()
        self.apply(preview, 409)
        preview = self.check()
        write_commit(self.db, self.pipe.tree, lambda state: None)
        self.apply(preview, 409)
        self.apply(preview, 409, expected_commit=active_commit(self.db))
        fresh = self.check()
        self.file.rename(self.file.with_name('offline.txt'))
        self.apply(fresh, 409)

    def test_no_partial_apply_or_guessing_on_conflicting_evidence(self):
        self.turn()
        self.assertIn('имена', self.apply(self.check(), 409)['error'])
        self.by_id['room']['enemyUuids'] = []
        self.by_id['companion']['name'] = 'Общее имя'
        self.save()
        self.apply(self.check(), 409)
        self.by_id['companion']['name'] = 'Лия'
        self.save()
        self.assertIn('одним досье', self.apply(self.check(), 409)['error'])
        self.by_id['companion']['name'] = 'Анна'
        self.save()
        os.utime(self.file, (123456789, 123456789))
        self.apply(self.check(), 409)
        self.by_id['story']['resultingStoryStr'] = 'Другая ветка.'
        self.save()
        self.apply(self.check(), 409)

    def test_explicit_empty_room_does_not_inherit_the_previous_npc(self):
        self.turn()
        empty_square_with_visitors(self.data)
        self.save()
        self.assertEqual(self.apply(self.check())['count'], 0)
        self.assertEqual(self.api._get_live_scene()['actors'], [])
        self.assertEqual(self.check()['neon_names'], [])

    def test_before_first_turn_an_open_plan_survives_but_cannot_replace_the_import(self):
        self.pipe.ensemble.ensure_session(place_key='Библиотека', present_actors=['anna'])
        self.by_id['room']['enemyUuids'] = []
        self.by_id['scenario']['followerUuids'] = []
        self.save()
        preview = self.check()
        self.assertEqual(preview['neon_place'], 'Библиотека')
        self.assertEqual(preview['turn_check'], 'unknown')
        self.pipe.ensemble.ensure_session(place_key='Библиотека', present_actors=['anna', 'lia'])
        self.apply(preview, 409)
        current = open_session(self.db)
        self.apply(self.check())
        self.assertEqual(open_session(self.db), current)
        self.assertEqual(self.api._get_live_scene()['place_key'], preview['place'])
        self.assertEqual(self.api._get_live_scene()['roster_info']['effective'], ['lia'])

    def test_arrival_after_turn_and_new_empty_room_do_not_change_live_scene(self):
        self.turn()
        scene = deepcopy(self.api._get_live_scene())
        before = self.file.read_bytes()
        result = self.check()
        self.assertEqual(result['turn_check'], 'match')
        self.assertTrue(result['arrived_after_story'])
        self.assertEqual(result['place'], 'Мир -> Академия -> Плац')
        self.assertEqual(result['neon_place'], 'Сад')
        self.assertFalse(result['same_place'])
        self.assertEqual([p['kind'] for p in result['people']], ['npc', 'follower', 'enemy'])
        self.assertTrue(result['people'][0]['in_neon'])
        self.assertEqual(self.file.read_bytes(), before)
        self.by_id['room'].update(npcUuids=[], enemyUuids=[])
        self.by_id['scenario']['followerUuids'] = []
        self.save()
        second = self.check()
        self.assertEqual(second['people'], [])
        self.assertEqual(second['only_neon'], ['Лия'])
        self.assertEqual(self.api._get_live_scene(), scene)

    def test_comparison_respects_manual_overrides_and_does_not_guess_ambiguous_names(self):
        code, _ = self.api.handle_post('/panel/api/scene/corrections',
                                       {'place_key': 'Сад', 'added': ['anna'], 'removed': ['lia']})
        self.assertEqual(code, 200)
        result = self.check()
        self.assertTrue(result['manual'])
        self.assertEqual(result['neon_names'], ['Анна'])
        self.assertIs(result['people'][0]['in_neon'], False)
        self.by_id['npc']['name'] = 'Общее имя'
        self.save()
        result = self.check()
        self.assertIsNone(result['people'][0]['in_neon'])
        self.assertEqual(result['only_neon'], ['Анна'])
        self.assertEqual(result['turn_check'], 'unknown')

    def test_old_or_divergent_story_is_explicit(self):
        self.turn()
        os.utime(self.file, (123456789, 123456789))
        self.assertEqual(self.check()['turn_check'], 'older')
        self.by_id['story']['resultingStoryStr'] = 'Другая ветка.'
        self.save()
        self.assertEqual(self.check()['turn_check'], 'different')
        call = self.db.execute('SELECT call_id FROM turn_log ORDER BY seq DESC LIMIT 1').fetchone()[0]
        self.pipe.ledger.manual_confirm(call, 'Другая ветка.')
        self.assertEqual(self.check()['turn_check'], 'match')

    def test_no_fallback_to_another_slot_or_previous_roster(self):
        self.check()
        self.file.rename(self.file.with_name('my_save_old.txt'))
        self.assertIn('не найдено', self.check(409)['error'])
        self.file.write_text('{"saveVersion":2,', encoding='utf-8')
        self.check(409)
        self.by_id['pc']['name'] = 'Не тот герой'
        self.save()
        self.assertIn('Герой', self.check(409)['error'])
        for slot in ('', '../../other', 'bad-slot'):
            with self.assertRaises(SnapshotUnavailable):
                read_saved_scene(replace(self.campaign, air_save_slot=slot))

    def test_unstable_partial_or_cyclic_save_is_not_an_empty_scene(self):
        original = json.load
        def changing(file):
            result = original(file)
            with self.file.open('ab') as other:
                other.write(b' ')
            return result
        with patch('connector_neon.air.save_scene.json.load', side_effect=changing):
            self.assertIn('обновляет', self.check(409)['error'])
        self.by_id['outer']['parentEntUuid'] = 'outer'
        self.save()
        self.check(409)
        self.by_id['outer']['parentEntUuid'] = 'region'
        self.by_id['room']['npcUuids'] = ['unresolved']
        self.save()
        self.check(409)
