"""Revision must not confuse silence, cooling and reconciliation."""
import json
from pathlib import Path
import tempfile
import unittest

from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.memory import active_commit, normalize_hook, write_commit
from connector_neon.panel import PanelApi
from connector_neon.review import TwoStepReview
from connector_neon.store import open_store
from connector_neon.world.conflicts import conflicted_pairs_for_hooks, list_conflicts, render_scene_conflicts, save_conflict


class ConflictReviewTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / 'campaign.json').write_text(
            '{"id":"test","protagonist":{"id":"aiden","name":"Айден"}}', encoding='utf-8')
        self.db = open_store(root / 'test.db', create=True, shared=True)
        self.addCleanup(self.db.close)
        self.proposals = []
        self.requests = []

        def fake(role, route, body):
            if role == 'writer':
                return {'choices': [{'message': {'content': json.dumps({'story': self.turn['story']})}}]}
            data = json.loads(body['messages'][-1]['content'])
            self.requests.append(data)
            result = {'conflicts': self.proposals} if 'existing_conflicts' in data else {}
            return {'choices': [{'message': {'content': json.dumps(result)}}]}

        self.pipe = TurnPipeline(self.db, load_campaign(root), PresetStore(root / 'presets.json'), llm_caller=fake)
        self.review = TwoStepReview(self.pipe)
        self.api = PanelApi(self.pipe, self.review)
        self.item = dict(id='last', actor_a='m', actor_b='f', severity='tension', summary='Старый спор', trigger='Книга')
        self.turn = dict(call_id='call_10', seq=10, place_key='hall', game_date='1180-06-05',
                         present_actors=['m', 'f'], story='Моника кивнула. Я тебя прощаю.')
        self.change = dict(id='last', actor_a='f', actor_b='m', action='resolve', evidence='Я тебя прощаю.')

        def initial(state):
            for i in range(25):
                save_conflict(state, dict(actor_a=f'x{i}', actor_b='m', severity='hot'), current_day='1180-06-01')
            save_conflict(state, self.item, current_day='1180-06-01')
            state['hooks']['tea'] = normalize_hook('tea', {'actor_id': 'm', 'title': 'Чай', 'text': 'Зайти'})

        self.commit(initial)

    def commit(self, f):
        write_commit(self.db, self.pipe.tree, f, lock=self.pipe.db_lock)

    def state(self):
        return self.review.view.state(active_commit(self.db))

    def saved(self):
        return self.state()['world_state']['conflicts']['last']

    def run_draft(self, proposals, turns=None):
        self.proposals = proposals
        return self.review.run_review(source_snapshot={
            'commit_id': active_commit(self.db), 'current_date': '1180-06-06',
            'turns': turns or [self.turn], 'protagonist': {'id': 'aiden', 'name': 'Айден'},
        })

    def test_calendar_is_reversible_and_never_resolves(self):
        state = self.state()

        def last(date):
            return next(c for c in list_conflicts(state, current_day=date) if c['id'] == 'last')

        self.assertEqual(last('1180-06-06')['effective_status'], 'active')
        self.assertEqual(last('1180-06-07')['idle_days'], 6)
        self.assertTrue(last('1180-06-07')['auto_cooled'])
        self.assertEqual(last('1181-01-01')['effective_status'], 'cooling')
        self.assertEqual(last('1180-06-05')['effective_status'], 'active')
        self.assertEqual(last('1180-06-09')['status'], 'active')
        self.assertIsNone(last('1180-05-10')['idle_days'])
        self.assertEqual(list_conflicts(state, current_day='1180-06-10')[0]['effective_status'], 'active')
        self.assertEqual(list_conflicts(state, current_day='1180-06-11')[0]['effective_status'], 'cooling')

    def test_filter_before_limit_and_confirm_against_source(self):
        draft = self.run_draft([self.change])
        self.assertEqual([x['id'] for x in self.requests[0]['existing_conflicts']], ['last'])
        item, = draft['step1']['conflicts']
        self.assertEqual(item['previous_summary'], self.item['summary'])
        self.assertEqual(item['evidence_seq'], 10)
        self.assertEqual(self.saved()['status'], 'active')
        self.review.accept_job(draft['job_id'], selected={'conflicts': [0]})
        saved = self.saved()
        self.assertEqual(saved['status'], 'resolved')
        self.assertEqual(saved['summary'], self.item['summary'])
        self.assertEqual(saved['trigger'], self.item['trigger'])
        self.assertEqual(saved['opened_on'], '1180-06-01')
        self.assertEqual(saved['last_touched_on'], '1180-06-05')
        self.assertEqual(saved['actor_a'], 'm')

    def test_quote_typography_preserves_exact_source_in_review_and_after_edit(self):
        phrase = '— Ты всё ещё\n  мой «друг»?'
        turn = dict(self.turn, story='Моника спросила.\n' + phrase + '\nИ замолчала.')
        for action in ('cool', 'resolve', 'escalate'):
            with self.subTest(action=action):
                draft = self.run_draft([dict(self.change, action=action, evidence='«- ТЫ все еще мой "друг"?»')], [turn])
                item, = draft['step1']['conflicts']
                self.assertEqual(item['evidence'], phrase)
                self.assertEqual(item['evidence_call'], turn['call_id'])
        item['evidence'] = '"– ты все еще мой „друг“?"'
        self.review.update_draft(draft['job_id'], draft)
        self.review.accept_job(draft['job_id'], selected={'conflicts': [0]})
        self.assertEqual(self.saved()['evidence'], phrase)
        for bad in ['Ты мой друг?', 'руг', '«—»', 'Ты уже мой «друг»?']:
            self.assertEqual(self.run_draft([dict(self.change, evidence=bad)], [turn])['step1']['conflicts'], [])

    def test_explicit_cooling_after_elapsed_timer_is_a_real_update(self):
        self.commit(lambda s: s['world_state']['conflicts']['last'].update(
            last_touched_on='1180-05-25', opened_on='1180-05-25'))
        cooled = dict(self.change, action='cool', summary='Впервые снова заговорили.')
        draft = self.run_draft([cooled])
        candidate, = self.requests[0]['existing_conflicts']
        self.assertEqual(candidate['status'], 'cooling')
        self.assertEqual(candidate['stored_status'], 'active')
        self.assertTrue(candidate['auto_cooled'])
        self.assertTrue(draft['step1']['conflicts'][0]['previous_auto_cooled'])
        self.review.accept_job(draft['job_id'], selected={'conflicts': [0]})
        self.assertEqual(self.saved()['status'], 'cooling')
        self.assertEqual(self.saved()['summary'], cooled['summary'])
        self.assertEqual(self.saved()['last_touched_on'], self.turn['game_date'])
        self.assertEqual(self.run_draft([cooled])['step1']['conflicts'], [])

    def test_date_gate_precedes_draft_and_skips_stale_duplicate_quotes(self):
        self.commit(lambda s: s['world_state']['conflicts']['last'].update(last_touched_on='1180-06-05'))
        old = dict(self.turn, game_date='1180-06-04', call_id='yesterday', seq=9)
        self.assertEqual(self.run_draft([self.change], [old])['step1']['conflicts'], [])
        draft = self.run_draft([self.change], [old, self.turn])
        self.assertEqual(draft['step1']['conflicts'][0]['evidence_call'], self.turn['call_id'])
        draft['step1']['conflicts'][0]['evidence_call'] = 'yesterday'
        self.review.update_draft(draft['job_id'], draft)
        with self.assertRaisesRegex(ValueError, 'старше'):
            self.review.accept_job(draft['job_id'], selected={'conflicts': [0]})
        self.assertEqual(self.saved()['status'], 'active')
        self.commit(lambda s: s['world_state']['conflicts']['last'].update(last_touched_on='1180-06-07'))
        no_date = dict(self.turn, game_date='')
        self.assertEqual(self.run_draft([self.change], [no_date])['step1']['conflicts'], [])

    def test_persistent_conflicts_bypass_only_the_timer(self):
        state = {}
        save_conflict(state, dict(self.item, severity='hot'), current_day='1180-06-01')
        edit = dict(id='last', actor_a='m', actor_b='f', persistent=True)
        saved = save_conflict(state, edit, current_day='1180-07-01')
        self.assertEqual(saved['last_touched_on'], '1180-06-01')
        now, = list_conflicts(state, current_day='1181-01-01')
        self.assertEqual(now['effective_status'], 'active')
        self.assertFalse(now['auto_cooled'])
        self.assertIsNone(now['cool_after_days'])
        self.assertIn(frozenset(('m','f')), conflicted_pairs_for_hooks(state, current_day='1181-01-01'))
        save_conflict(state, dict(edit, persistent=False), current_day='1180-07-01')
        self.assertTrue(list_conflicts(state, current_day='1180-07-01')[0]['auto_cooled'])
        self.assertEqual(self.api.handle_post('/panel/api/conflict/save', dict(edit, persistent='false'))[0], 400)
        self.assertEqual(self.api.handle_post('/panel/api/conflict/save', edit)[0], 200)
        draft = self.run_draft([dict(self.change, action='cool')])
        self.review.accept_job(draft['job_id'], selected={'conflicts': [0]})
        self.assertTrue(self.saved()['persistent'])
        self.assertEqual(self.saved()['status'], 'cooling')

    def test_scene_cap_after_participation_and_priority(self):
        state = {}
        for i, severity in enumerate(['hot', 'tension', 'hot', 'rift', 'hot', 'hot', 'hot']):
            save_conflict(state, dict(id=str(i), actor_a='m', actor_b='p'+str(i), severity=severity,
                                      summary='marker'+str(i), status='cooling' if i==6 else 'active'),
                          current_day='1180-06-01')
        lines = render_scene_conflicts(state, present_actors=['m']+[f'p{i}' for i in range(1,7)],
                                       protagonist_id='aiden', protagonist_name='Айден', name_map={},
                                       current_day='1180-06-02')
        self.assertEqual(len(lines), 4)
        for line, i in zip(lines, [2, 4, 5, 3]):
            self.assertIn('marker'+str(i), line)

    def test_close_and_cool_require_opt_in(self):
        for selected in (None, {}, {'conflicts': []}):
            draft = self.run_draft([self.change])
            self.review.accept_job(draft['job_id'], selected=selected)
            self.assertEqual(self.saved()['status'], 'active')
        draft = self.run_draft([dict(self.change, action='cool')])
        self.review.accept_job(draft['job_id'], selected={'conflicts': [0]})
        self.assertEqual(self.saved()['status'], 'cooling')

    def test_wrong_pair_absent_unquoted_or_different_turn(self):
        bad = [dict(self.change, id='unknown'), dict(self.change, actor_b='wrong'),
               dict(self.change, evidence=''), dict(self.change, evidence='Они помирились.')]
        self.assertEqual(self.run_draft(bad)['step1']['conflicts'], [])
        for turns in ([dict(self.turn, present_actors=['f']), dict(self.turn, present_actors=['m'], seq=11)],
                      [dict(self.turn, present_actors=None)],
                      [dict(self.turn, story='Тишина.'), dict(self.turn, seq=11, present_actors=['m'])]):
            self.assertEqual(self.run_draft([self.change], turns)['step1']['conflicts'], [])

    def test_stale_and_edited_draft_are_rechecked_before_writes(self):
        draft = self.run_draft([self.change])
        draft['step1']['conflicts'][0]['evidence'] = 'выдумано'
        self.review.update_draft(draft['job_id'], draft)
        with self.assertRaisesRegex(ValueError, 'цитата'):
            self.review.accept_job(draft['job_id'], selected={'conflicts': [0]})
        draft = self.run_draft([self.change])
        self.commit(lambda s: s['world_state']['conflicts']['last'].update(summary='Новая ссора'))
        head = active_commit(self.db)
        with self.assertRaisesRegex(ValueError, 'изменился'):
            self.review.accept_job(draft['job_id'], selected={'conflicts': [0]})
        self.assertEqual(head, active_commit(self.db))
        self.assertEqual(self.saved()['summary'], 'Новая ссора')

    def test_pair_hook_recovers_without_erasing_legacy_belief(self):
        draft = self.run_draft([dict(id='last', actor_a='m', actor_b='aiden', action='open',
                                     severity='hot', summary='Чай остыл')])
        self.review.accept_job(draft['job_id'])
        state = self.state()
        self.assertEqual(state['hooks']['tea']['status'], 'active')
        self.assertEqual(self.saved()['actor_b'], 'f')
        pair = frozenset(('m', 'aiden'))

        def pairs(date):
            return conflicted_pairs_for_hooks(state, current_day=date, protagonist_id='aiden')

        self.assertIn(pair, pairs('1180-06-07'))
        self.assertNotIn(pair, pairs('1180-06-16'))
        state['beliefs']['m']['legacy'] = {'belief_kind': 'conflict', 'text': 'Другая причина'}
        self.assertIn(pair, pairs('1180-06-16'))

    def test_manual_reheat_and_stale_quick_edit(self):
        self.commit(lambda s: s.setdefault('scene', {}).update(clock='1180-06-11 08:00'))
        data = self.api._get_conflicts()
        item = next(c for c in data['conflicts'] if c['id'] == 'last')
        self.assertTrue(item['auto_cooled'])
        body = dict(id='last', actor_a='m', actor_b='f', status='active', expected_commit=data['commit_id'])
        self.assertEqual(self.api.handle_post('/panel/api/conflict/save', body)[0], 200)
        self.assertEqual(self.saved()['last_touched_on'], '1180-06-11')
        self.assertEqual(self.saved()['trigger'], self.item['trigger'])
        self.assertEqual(self.api.handle_post('/panel/api/conflict/save', dict(body, status='resolved'))[0], 409)
        self.assertEqual(self.saved()['status'], 'active')

    def test_edit_after_ledger_snapshot_invalidates_conflict_only(self):
        self.pipe.presets.save({'prose_mode': False})
        self.pipe.complete({'messages': [{'role': 'user', 'content': json.dumps({
            'scenario_context': '[Current location: Hall]\nCurrent datetime: 1180-06-05 10:00',
            'conversation_history': [], 'player_input': 'Слушаю.',
        })}]})
        call_id = self.db.execute('SELECT call_id FROM turn_log').fetchone()[0]
        self.db.execute('UPDATE director_log SET roster_json=? WHERE call_id=?', (json.dumps(['m', 'f']), call_id))
        self.pipe.ledger.manual_confirm(call_id, self.turn['story'])
        self.proposals = [self.change]
        draft = self.review.run_review(call_ids=[call_id])
        self.assertEqual(draft['step1']['conflicts'][0]['evidence_call'], call_id)
        self.pipe.ledger.manual_confirm(call_id, 'Моника не ответила.')
        status, _ = self.api.handle_post('/panel/api/review/accept',
                                         {'job_id': draft['job_id'], 'selected': {'conflicts': [0]}})
        self.assertEqual(status, 409)
        self.assertEqual(self.saved()['status'], 'active')
        self.review.accept_job(draft['job_id'], selected={'conflicts': []})
        self.assertEqual(self.saved()['status'], 'active')

    def test_flag_edit_checks_head_and_keeps_old_event(self):
        draft = self.run_draft([])
        draft['step1']['episodes'] = [{'text': 'Итог.'}]
        self.review.update_draft(draft['job_id'], draft)
        head = self.review.accept_job(draft['job_id'])
        event, = self.review.view.events(head)
        body = dict(event_id=event['id'], flag='important', value=True, expected_commit=head)
        for key in ('expected_commit', 'event_id'):
            for value in ('abc', None, False, [], {}, 2.4, '9'*200):
                status, _ = self.api.handle_post('/panel/api/episode/flag', {**body, key: value})
                self.assertEqual(status, 400, (key, value))
        self.assertEqual(active_commit(self.db), head)
        status, _ = self.api.handle_post('/panel/api/episode/flag', body)
        self.assertEqual(status, 200)
        status, _ = self.api.handle_post('/panel/api/episode/flag', dict(body, flag='pinned'))
        self.assertEqual(status, 409)
        self.assertFalse(self.review.view.events(head)[0].get('important'))
        self.assertTrue(self.review.view.events(active_commit(self.db))[0]['important'])
