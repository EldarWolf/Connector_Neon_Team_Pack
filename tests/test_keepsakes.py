"""Custody, evidence and independent disclosure rules for narrative possessions."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from connector_neon.assemble import PromptV2
from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.director.ensemble import ScenePacket
from connector_neon.memory import active_commit, write_commit
from connector_neon.migrate.seed_keepsakes import seed_keepsakes
from connector_neon.panel import PanelApi
from connector_neon.panel.trace_diff import compare_traces
from connector_neon.review import TwoStepReview
from connector_neon.store import open_store
from connector_neon.world.keepsakes import HEADER, get_keepsakes, save_keepsake, select_keepsakes
from connector_neon.world.lore import GM_ONLY


class KeepsakesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = self.root = Path(tmp.name)
        (root / 'campaign.json').write_text(
            '{"id":"test","protagonist":{"id":"aiden","name":"Айден"}}', encoding='utf-8')
        self.db = open_store(root / 'test.db', create=True, shared=True)
        self.addCleanup(self.db.close)
        self.requests = []
        self.payloads = {}

        def fake(role, route, body):
            if role != 'review':
                self.payloads[role] = json.dumps(body, ensure_ascii=False)
                return {'choices': [{'message': {'content': 'Вечереет.' if role == 'writer' else '{}'}}]}
            data = json.loads(body['messages'][-1]['content'])
            self.requests.append(data)
            result = {'keepsake_updates': self.changes} if 'existing_keepsakes' in data else {}
            return {'choices': [{'message': {'content': json.dumps(result)}}]}

        self.pipe = TurnPipeline(self.db, load_campaign(root), PresetStore(root / 'presets.json'), llm_caller=fake)
        self.review = TwoStepReview(self.pipe)
        self.api = PanelApi(self.pipe, self.review)
        self.names = {'m': 'Моника', 'f': 'Феликс', 'h': 'Хьюберт', 'aiden': 'Айден'}
        self.item = dict(id='chain', name='Цепочка', holder_id='aiden', seen_by=['aiden', 'm'],
                         aliases=['воронёная цепь'], appearance='Чёрный металл', meaning='Подарок матери',
                         meaning_known_by=['f'], secret_text='Послание в застёжке', secret_known_by=['h'])

        def initial(state):
            state['characters']['sheets'].update({k: {'name': v} for k, v in self.names.items()})
            save_keepsake(state, self.item)

        write_commit(self.db, self.pipe.tree, initial)

    def state(self):
        return self.pipe.view.state(active_commit(self.db))

    def seed_items(self, *items):
        def fill(state):
            for item in items:
                save_keepsake(state, item, actor_ids=self.names)
        write_commit(self.db, self.pipe.tree, fill)

    def select(self, *actors, action='', history=(), place='', **opts):
        return select_keepsakes(self.state(), present_actors=actors, protagonist_id='aiden', place_key=place,
                                player_action=action, history=history, name_map=self.names, **opts)

    def post(self, op, status=200, **args):
        args.setdefault('expected_commit', active_commit(self.db))
        code, result = self.api.handle_post('/panel/api/keepsakes/' + op, args)
        self.assertEqual(code, status, result)
        return result

    def draft(self, *changes):
        self.changes = list(changes)
        return self.review.run_review(source_snapshot={
            'commit_id': active_commit(self.db), 'current_date': '1180-06-01',
            'turns': [dict(call_id='call_10', seq=10, place_key='hall', present_actors=['m', 'f'],
                           story='Моника заметила цепочку. Айден передал её Феликсу.')],
            'protagonist': {'id': 'aiden', 'name': 'Айден'},
        })

    def test_hidden_and_independent_access(self):
        self.assertEqual(get_keepsakes({}), {})
        self.assertEqual('', self.select('aiden').text)
        seen = self.select('m')
        self.assertIn('Чёрный металл', seen.text)
        self.assertNotIn('Подарок', seen.text)
        self.assertNotIn('Послание', seen.text)
        self.assertEqual('', seen.public_text)
        self.assertIn('Подарок', self.select('f').text)
        self.assertNotIn('Послание', self.select('f').text)
        self.assertIn('Послание', self.select('h').text)
        self.assertNotIn('Подарок', self.select('h').text)
        self.assertFalse(self.select(action='Он говорит о цепи событий.').text)

    def test_only_one_holder_reminder_across_the_room_and_no_implicit_access(self):
        self.post('save', item=dict(id='chain', status='archived'))
        self.seed_items(
            dict(id='aa', name='Письмо', holder_id='m', seen_by=['aiden', 'm'],
                 secret_text='Подпись', secret_known_by=['h']),
            dict(id='bb', name='Лента', holder_id='f', meaning='Память', meaning_known_by=['f']),
            dict(id='cc', name='Незнакомый ключ', holder_id='m', seen_by=['aiden']),
        )
        preview = self.post('preview', present_actors=['m', 'f', 'aiden'])
        self.assertEqual([(x['id'], x['reason']) for x in preview['selected']], [('aa', 'holder_reminder')])
        self.assertEqual(preview['skipped'], ['bb'])
        self.assertEqual(preview['reminder_skipped'], 1)
        self.assertNotIn('Подпись', preview['text'])
        self.assertNotIn('Незнакомый ключ', preview['text'])
        self.assertFalse(preview['public_text'])
        out = PromptV2(self.pipe.campaign).build(
            state=self.state(), cards={}, events=[], packet=ScenePacket('s', 'hall', ['m', 'f'], [], 'hall'),
            player_action='...', history=[])
        self.assertEqual(out.trace['keepsakes_reminder_skipped'], 1)
        self.assertEqual(out.trace['keepsakes_budget_skipped'], ['bb'])
        self.assertNotIn('Письмо', out.arbiter_block)
        self.assertNotIn('Подпись', out.turn_block)
        self.assertNotIn('Лента', out.turn_block)
        # A present NPC with independent knowledge makes the first item relevant in its own right.
        joint = self.select('m', 'f', 'h')
        self.assertEqual([x['reason'] for x in joint.selected], ['known_hidden', 'holder_reminder'])
        self.assertIn('Подпись', joint.text)
        self.assertEqual(joint.selected[0]['secret_known_by'], ['h'])
        self.assertFalse(joint.public_text)

    def test_large_shelf_prefers_mentions_visibility_and_other_witnesses(self):
        def fill(state):
            for i in range(25):
                save_keepsake(state, dict(id=f'aa{i:02}', name=f'Медальон {i}', holder_id='m',
                                          seen_by=['m', 'aiden']))
            for key, name in [('now', 'Роза'), ('recent', 'Лилия')]:
                save_keepsake(state, dict(id=key, name=name, holder_id='m', seen_by=['m']))
            save_keepsake(state, dict(id='worn', name='Брошь', holder_id='m', visibility='worn_visible'))
            save_keepsake(state, dict(id='zz', name='Кулон', holder_id='m', seen_by=['f']))
        write_commit(self.db, self.pipe.tree, fill)
        args = dict(action='Роза', history=[{'story': 'Лилия'}])
        found = self.select('m', 'f', **args)
        self.assertEqual([(x['id'], x['reason']) for x in found.selected], [
            ('now', 'mention'), ('recent', 'history'), ('worn', 'visible'),
            ('chain', 'known_hidden'), ('zz', 'known_hidden'), ('aa00', 'holder_reminder')])
        self.assertEqual(len(found.skipped), 24)
        self.assertIn('Брошь', found.public_text)
        self.assertNotIn('Медальон', found.public_text)
        self.assertNotIn('Кулон', found.public_text)
        self.assertEqual([x['id'] for x in self.select('m', 'f', max_items=5, **args).selected],
                         ['now', 'recent', 'worn', 'chain', 'zz'])
        self.assertEqual([x['id'] for x in self.select('m', 'f', max_items=1).selected], ['worn'])

    def test_oversized_reminder_does_not_consume_the_only_slot(self):
        self.post('save', item=dict(id='chain', holder_id='m', appearance='Ж' * 900))
        self.seed_items(dict(id='small', name='Перо', holder_id='m', seen_by=['m']),
                        dict(id='tiny', name='Значок', holder_id='m', seen_by=['m']))
        out = self.select('m', max_chars=500)
        self.assertEqual([k['id'] for k in out.selected], ['small'])
        self.assertEqual(out.skipped, ['chain', 'tiny'])
        self.assertEqual(out.reminder_skipped, 1)
        self.assertLessEqual(len(out.text), 500)

    def test_offstage_inflected_alias_and_only_two_recent_turns(self):
        self.post('transfer', id='chain', holder_id='m')
        self.assertFalse(self.select().text)
        result = self.select(action='Что с вороненой цепью?')
        self.assertIn('вне сцены', result.text)
        self.assertEqual(result.selected[0]['reason'], 'mention')
        self.assertFalse(result.public_text)
        history = [{'story': 'Он спрашивает о воронёной цепи.'}, {}]
        self.assertEqual(self.select(history=history).selected[0]['reason'], 'history')
        self.assertFalse(self.select(history=history + [{}]).text)
        self.assertTrue(self.select(history=[{'player': 'Где цепочка?', 'story': 'Нет ответа.'}]).text)
        self.assertFalse(self.select(history=[{'api': 'цепочка'}]).text)

    def test_pipeline_delivery_and_trace_after_deletion(self):
        self.post('save', item=dict(id='chain', secret_mode='gm_only', visibility='worn_visible'))

        def turn(action):
            self.payloads.clear()
            self.pipe.complete({'messages': [{'role': 'user', 'content': json.dumps({
                'scenario_context': '[Current location: Hall]\n[Characters in this location: none]\n'
                                    'Current datetime: 1180-05-01 10:00',
                'conversation_history': [], 'player_input': action,
            })}]})
            return self.api._get_traces(limit=1)['traces'][0]['trace']

        first = turn('Смотрю на дверь.')
        self.assertEqual(list(self.payloads), ['arbiter', 'writer', 'clerk'])
        self.assertIn('Чёрный металл', self.payloads['arbiter'])
        for role, payload in self.payloads.items():
            self.assertEqual('Послание в застёжке' in payload, role == 'writer')
        self.assertIn('Послание в застёжке', first['sent_to_writer']['turn_block'])
        self.post('delete', id='chain')
        second = turn('Смотрю на окно.')
        self.assertNotIn(HEADER, self.payloads['writer'])
        diff = compare_traces(first, second)
        self.assertEqual(diff['keepsakes_diff']['removed'][0]['id'], 'chain')
        self.assertFalse(second['keepsakes_selected'])

    def test_writer_and_arbiter_keep_different_layers(self):
        def prompt(actors, budget=24000):
            return PromptV2(self.pipe.campaign, max_chars=budget).build(
                state=self.state(), cards={}, events=[], packet=ScenePacket('s', 'hall', actors, [], 'hall'),
                player_action='...', history=[])

        self.post('save', item=dict(id='chain', visibility='worn_visible'))
        out = prompt([])
        self.assertIn('Чёрный металл', out.arbiter_block)
        self.assertNotIn('Послание', out.turn_block)
        self.assertNotIn('Подарок', out.turn_block)
        out = prompt(['f', 'h'])
        self.assertIn('Послание', out.turn_block)
        self.assertIn('Подарок', out.turn_block)
        self.assertNotIn('Послание', out.arbiter_block)
        self.assertNotIn('Подарок', out.arbiter_block)
        row, = out.trace['keepsakes_selected']
        self.assertTrue(row['secret_included'])
        self.assertNotIn('Послание', str(row))
        self.post('save', item=dict(id='chain', secret_mode='gm_only'))
        self.assertIn(GM_ONLY, prompt([]).turn_block)
        self.assertNotIn('Послание', prompt([]).arbiter_block)
        self.post('save', item=dict(id='chain', appearance='ж' * 1400))
        out = prompt([], 1200)
        self.assertNotIn(HEADER, out.turn_block)
        self.assertNotIn(HEADER, out.arbiter_block)
        self.assertEqual(out.trace['keepsakes_selected'], [])
        self.assertEqual(out.trace['keepsakes_budget_skipped'], ['chain'])
        clipped = self.select(max_chars=1550)
        self.assertTrue(clipped.selected[0]['secret_budget_skipped'])
        self.assertNotIn(GM_ONLY, clipped.text)

    def test_location_matching_and_budget(self):
        self.post('transfer', id='chain', holder_type='location', holder_id='Крыло → Зал')
        self.assertFalse(self.select(place='Двор -> Зал').text)
        self.assertFalse(self.select(place='Крыло -> Зал заседаний').text)
        self.assertIn('Чёрный металл', self.select(place='Дом -> крыло -> зал').public_text)
        for i in range(7):
            self.post('save', item=dict(name=f'Ключ {i}', holder_id='aiden', visibility='worn_visible'))
        result = self.select(action='Цепочка')
        self.assertEqual(len(result.selected), 6)
        self.assertEqual(result.selected[0]['id'], 'chain')
        self.assertEqual(len(result.skipped), 2)
        self.assertLessEqual(len(self.select(max_chars=330).text), 330)

    def test_preview_create_transfer_archive_delete_and_old_snapshot(self):
        initial = active_commit(self.db)
        self.assertTrue(self.post('preview', present_actors=['m'])['text'])
        self.assertEqual(initial, active_commit(self.db))
        new = self.post('save', item=dict(name='Ключ', holder_id='m', kind='key', seen_by=['m']))
        key = new['id']
        self.post('transfer', id=key, holder_id='h', expected_commit=initial, status=409)
        self.post('delete', id=key, expected_commit=initial, status=409)
        self.post('delete', id=key, expected_commit=True, status=400)
        self.post('transfer', id=key, holder_id='h')
        code, _, raw = self.api.handle_get('/panel/api/keepsakes', '')
        self.assertEqual(200, code)
        data = json.loads(raw)
        self.assertEqual(data['by_holder'], {'h': 1, 'aiden': 1})
        moved = data['items'][key]
        self.assertEqual(moved['seen_by'], ['m'])
        self.assertEqual(moved['meaning_known_by'], [])
        self.assertEqual([r['holder_id'] for r in moved['history']], ['m', 'h'])
        self.post('archive', id=key)
        self.assertNotIn('Ключ', self.select('h', action='Ключ').text)
        self.post('transfer', id=key, holder_id='f', status=400)
        self.post('save', item=dict(id=key, status='active'))
        self.assertIn('Ключ', self.select(action='Ключ').text)
        self.post('delete', id=key)
        self.assertNotIn(key, get_keepsakes(self.state()))
        self.assertEqual(get_keepsakes(self.pipe.view.state(new['commit_id']))[key]['holder_id'], 'm')
        self.post('delete', id=key, status=404)
        self.post('save', item=moved, status=404)

    def test_invalid_cards_do_not_move_head(self):
        head = active_commit(self.db)
        for patch in [dict(visibility='placed'), dict(holder_id='absent'), dict(seen_by=['unknown']),
                      dict(kind='not_a_kind'), dict(secret_mode='all'), dict(origin_date='1180-02-31')]:
            self.post('save', item=dict(self.item, **patch), status=400)
        self.assertEqual(active_commit(self.db), head)

    def test_review_only_explicit_selections_and_valid_witnesses(self):
        valid = dict(action='seen', id='chain', add_seen_by=['f'], reason='Феликс осмотрел цепочку.')
        draft = self.draft(valid, dict(valid, add_seen_by=['h']), dict(valid, action='delete'),
                           dict(valid, action='update', visibility='placed'),
                           dict(valid, action='add', name='Тень', kind='unknown', holder_id='m'))
        self.assertEqual(1, len(draft['step2']['keepsake_updates']))
        existing, = self.requests[-1]['existing_keepsakes']
        self.assertNotIn('secret_text', existing)
        self.assertNotIn('meaning', existing)
        self.review.accept_job(draft['job_id'])
        self.assertNotIn('f', get_keepsakes(self.state())['chain']['seen_by'])

    def test_edited_review_and_transfer_share_one_commit(self):
        draft = self.draft(dict(action='transfer', id='chain', holder_id='f', reason='Передал.'),
                           dict(action='seen', id='chain', add_seen_by=['f'], reason='Заметил.'),
                           dict(action='add', name='Метка', kind='mark', holder_id='m', reason='Увидела.',
                                secret_known_by=['m'], meaning_known_by=['m']))
        draft['step2']['keepsake_updates'][0]['reason'] = 'Отдал Феликсу.'
        self.review.update_draft(draft['job_id'], draft)
        parent = active_commit(self.db)
        cid = self.review.accept_job(draft['job_id'], selected={'keepsake_updates': [0, 1, 2]})
        self.assertEqual(self.db.execute('SELECT parent_id FROM commits WHERE id=?', (cid,)).fetchone()[0], parent)
        items = get_keepsakes(self.state())
        chain = items['chain']
        self.assertEqual(chain['holder_id'], 'f')
        self.assertIn('f', chain['seen_by'])
        self.assertEqual(chain['history'][1]['reason'], 'Отдал Феликсу.')
        self.assertEqual(chain['source_calls'], ['call_10'])
        mark, = [v for k, v in items.items() if k != 'chain']
        self.assertFalse(mark['secret_known_by'] or mark['meaning_known_by'])
        self.assertEqual(mark['source'], 'review')

    def test_stale_review_cannot_resurrect_a_deleted_card(self):
        draft = self.draft(dict(action='archive', id='chain', reason='Убрана.'))
        head = self.post('delete', id='chain')['commit_id']
        with self.assertRaisesRegex(ValueError, 'изменилась'):
            self.review.accept_job(draft['job_id'], selected={'keepsake_updates': [0]})
        self.assertEqual(active_commit(self.db), head)
        self.assertFalse(get_keepsakes(self.state()))
        self.review.accept_job(draft['job_id'], selected={'keepsake_updates': []})

    def test_review_loss_keeps_the_card_and_disables_selection(self):
        draft = self.draft(dict(action='update', id='chain', status='lost', reason='Потеряна.'))
        self.review.accept_job(draft['job_id'], selected={'keepsake_updates': [0]})
        self.assertEqual(get_keepsakes(self.state())['chain']['status'], 'lost')
        self.assertFalse(self.select(action='Цепочка').text)

    def test_seed_validates_sources_and_takes_a_precommit_backup(self):
        self.api._add_episode({'text': 'Феликс получил записку.'})
        path = self.root / 'test.db'
        head = active_commit(self.db)
        event, = self.pipe.view.events(head)
        item = dict(id='letter', name='Записка', holder_id='f', source_events=[event['id']])

        def seed(entry, expected=head):
            (self.root / 'keepsakes.json').write_text(json.dumps({
                'campaign_id': 'test', 'protagonist_id': 'aiden', 'items': [entry],
            }), encoding='utf-8')
            return seed_keepsakes(path, self.root, expected=expected)

        for invalid in [dict(source_events=[-1]), dict(source_turns=[-1]), dict(source_beliefs={'f': 'unknown'})]:
            with self.assertRaises(ValueError):
                seed(dict(item, **invalid))
        self.assertEqual(active_commit(self.db), head)
        result = seed(item)
        with closing(sqlite3.connect(result['backup'])) as backup:
            self.assertEqual(active_commit(backup), head)
            self.assertEqual(backup.execute('PRAGMA integrity_check').fetchone(), ('ok',))
        new = result['commit_id']
        self.assertEqual(new, head + 1)
        self.assertNotIn('letter', get_keepsakes(self.pipe.view.state(head)))
        self.assertIn('chain', get_keepsakes(self.state()))
        self.assertEqual(get_keepsakes(self.state())['letter']['source_events'], [event['id']])
        with self.assertRaises(ValueError):
            seed(item, new)
        self.assertEqual(active_commit(self.db), new)
