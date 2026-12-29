"""Scene/graph integration through AIR requests, panel actions and reviewed turns."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.director.scene_director import run_corrector_for_turn
from connector_neon.memory import active_commit, set_active_commit, write_commit
from connector_neon.panel import PanelApi
from connector_neon.review import TwoStepReview
from connector_neon.review.story_nodes import clean_updates
from connector_neon.store import open_store
from connector_neon.story.matcher import find_matching_nodes, readiness, story_graph
from connector_neon.story.model import apply_node_status, upsert_line, upsert_node
from connector_neon.story.session import open_session


class Matching(unittest.TestCase):
    def setUp(self):
        self.state = {'protagonist_id': 'pc'}
        upsert_line(self.state, dict(id='line'))

    def node(self, key, **data):
        return upsert_node(self.state, dict(id=key, participants=['pc', 'lia']) | data)

    def matches(self, *actors, day='1180-06-02'):
        return find_matching_nodes(self.state, present_actors=actors, place_key='Школа → Зал', current_day=day)

    def test_strict_cast_location_ranking_and_cap(self):
        self.node('missing_pair', participants=['pc', 'lia', 'kim'])
        self.node('crowd', participants=['pc', 'lia', 'kim', 'a', 'b', 'c'])
        self.node('group', participants=['pc', 'lia', 'kim', 'a', 'b'])
        self.node('unbound', participants=[])
        self.node('place', participants=[], place_hints=['зал'])
        self.node('solo', kind='support')
        self.assertEqual(self.matches('pc')[0]['id'], 'place')
        self.assertFalse(self.matches('pc')[0]['full_match'])
        self.assertEqual([x['id'] for x in self.matches('pc', 'lia')], ['solo', 'place'])
        self.assertTrue(self.matches('lia')[0]['one_on_one'])
        both = self.matches('lia', 'kim')
        self.assertEqual({x['id'] for x in both}, {'solo', 'group', 'missing_pair', 'place'})
        self.assertTrue(next(x for x in both if x['id']=='group')['partial_match'])
        self.node('armed', armed=True)
        for k in range(7):
            self.node('n' + str(k))
        self.node('nearby', location_hint='Зал')
        before = deepcopy(self.state)
        self.assertEqual([x['id'] for x in self.matches('lia')], ['armed', 'solo', 'nearby', 'n0', 'n1'])
        self.assertEqual(self.state, before)

    def test_outcome_any_all_day_bounds_snooze_cooldown_and_leap(self):
        self.node('first', line_id='line', status='completed', completed_at='1180-02-28', outcome='yes')
        self.node('cool', line_id='line', cooldown_days=1)
        self.node('later', requires=['first'], relative_to={'id': 'first', 'days': 2})
        self.node('other')
        deps = ['other', dict(id='first', outcome='yes')]
        self.node('all', requires=deps)
        self.node('any', requires=deps, require_mode='any')
        self.node('wrong', requires=[dict(id='first', outcome='no')])
        self.node('window', starts_at='1180-03-01 09:00', ends_at='1180-03-01 12:00')
        self.node('snooze', snoozed_until_day='1180-03-01')
        self.assertEqual({x['id'] for x in self.matches('lia', day='1180-03-01')},
                         {'cool', 'other', 'any', 'window'})
        self.assertTrue(readiness(self.state, '1180-03-01', True)['later'][0])
        self.assertFalse(readiness(self.state, '')['window'][0])
        self.assertIn('snooze', {n['id'] for n in self.matches('lia', day='1180-03-02')})
        story_graph(self.state)['lines']['line']['status'] = 'paused'
        self.assertFalse(readiness(self.state, '1180-03-05')['cool'][0])

    def test_no_system_date_and_unknown_previous_completion(self):
        self.node('first', line_id='line')
        self.node('cool', line_id='line', cooldown_days=1)
        node = apply_node_status(self.state, 'first', 'completed')
        self.assertEqual(node['completed_at'], '')
        self.assertFalse(self.matches('lia'))


class Bridge(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / 'campaign.json').write_text(
            '{"id":"test","protagonist":{"id":"aiden","name":"Айден"}}', encoding='utf-8')
        self.db = open_store(root / 'test.db', create=True, shared=True)
        self.addCleanup(self.db.close)
        self.requests = []
        self.direction = {'beats': [{'text': 'Бит Режиссёра', 'completion': 'Лия взяла чашку.'}]}
        self.suggestion = dict(node_id='tea', suggested_status='completed', outcome='yes',
                               progress='Чай принят.', reason='Лия взяла чашку.')

        def fake(role, route, body):
            self.requests.append((role, body))
            result = {'writer': {'story': 'Лия взяла чашку.'}, 'director': self.direction,
                      'corrector': {'beat_progress': {'status': 'done', 'quote': 'Лия взяла чашку.'}},
                      'review': {'story_node_updates': [self.suggestion]}}.get(role, {})
            return {'choices': [{'message': {'content': json.dumps(result, ensure_ascii=False)}}]}

        self.pipe = TurnPipeline(self.db, load_campaign(root), PresetStore(root / 'presets.json'), llm_caller=fake)
        self.pipe.presets.save({'prose_mode': False})
        self.review = TwoStepReview(self.pipe)
        self.api = PanelApi(self.pipe, self.review)

        def init(state):
            state['scene'].update(clock='1180-06-01 11:30', present=['lia'], location='Hall')
            state['characters']['sheets'] = {'lia': {'name': 'Лия'}}
            upsert_node(state, dict(id='tea', participants=['aiden', 'lia'], title='Чаепитие',
                                    premise='СКРЫТЫЙ_ЗАМЫСЕЛ', beats=['Авторский бит'],
                                    outcomes=[{'id': 'yes'}, {'id': 'no'}]))
            upsert_node(state, dict(id='next', participants=['lia'], title='Дальше',
                                    requires=[dict(id='tea', outcome='no')]))
        self.root = self.commit(init)

    def commit(self, mutate):
        def apply(state):
            mutate(state)
        return write_commit(self.db, self.pipe.tree, apply)

    def node(self):
        return story_graph(self.pipe.view.state(active_commit(self.db)))['nodes']['tea']

    def post(self, action, code=200, **args):
        path = 'settings' if action == 'settings' else 'node/' + action
        args.setdefault('expected_commit', active_commit(self.db))
        if path != 'settings':
            args.setdefault('node_id', 'tea')
        status, result = self.api.handle_post('/panel/api/story/' + path, args)
        self.assertEqual(status, code, result)
        return result

    def turn(self, name='Лия', action='Слушаю.'):
        self.pipe.complete({'messages': [{'role': 'user', 'content': json.dumps({
            'scenario_context': f'[Current location: Hall]\n[Characters in this location: {name}]\n'
                                'Current datetime: 1180-06-05 10:00',
            'conversation_history': [], 'player_input': action})}]})
        return self.api._get_traces(limit=1)['traces'][0]

    def enable(self):
        self.post('settings', mode='auto_armed')
        self.post('arm', armed=True)

    def test_suggest_no_leak_snooze_stale_and_next_day(self):
        self.post('arm', armed=True)
        data = json.loads(self.api.handle_get('/panel/api/story/matches', '')[2])
        self.assertEqual(data['mode'], 'suggest')
        self.assertEqual(data['matching_nodes'], self.api._get_overview()['matching_story_nodes'])
        self.assertEqual(data['matching_nodes'][0]['id'], 'tea')
        self.post('snooze', 409, expected_commit=self.root)
        self.post('snooze')
        self.assertFalse(self.api._get_overview()['matching_story_nodes'])
        self.post('activate-live', 409)
        self.commit(lambda s: s['scene'].update(clock='1180-06-02'))
        self.assertTrue(self.api._get_overview()['matching_story_nodes'])
        trace = self.turn()['trace']
        self.assertNotIn('auto_activated_node', trace)
        self.assertNotIn('СКРЫТЫЙ_ЗАМЫСЕЛ', str(self.requests))
        self.assertEqual(self.node()['status'], 'prepared')

    def test_manual_activate_beats_hint_does_not_close_and_unlock(self):
        self.post('activate-live')
        self.assertEqual(self.requests, [])
        self.assertFalse(self.api._get_live_scene()['node_beats_finished'])
        sid, _, _, raw, _ = open_session(self.db)
        brief = json.loads(raw)
        self.assertEqual(brief['beats'][0]['status'], 'now')
        brief['beats'][0]['status'] = 'done'
        brief['beats'].append({'text':'Конец', 'status':'skipped'})
        self.db.execute('UPDATE scene_sessions SET brief_json=? WHERE id=?', (json.dumps(brief), sid))
        self.assertTrue(self.api._get_live_scene()['node_beats_finished'])
        self.assertEqual(self.node()['status'], 'active')
        self.post('status', 400, status='completed', outcome='wrong')
        r = self.post('status', status='completed', outcome='no')
        self.assertEqual(r['completed_at'], '1180-06-01')
        self.assertEqual(r['unlocked'], [{'id':'next', 'title':'Дальше'}])
        self.assertFalse(self.api._get_live_scene()['beats'])

    def test_manual_director_failure_is_atomic_and_retry_binds_plan(self):
        self.direction = {}
        self.post('activate-live', 409, run_director=True)
        self.assertEqual(active_commit(self.db), self.root)
        self.assertIsNone(open_session(self.db))
        self.direction = {'beats': [{'text': 'Бит Режиссёра', 'completion': 'Лия взяла чашку.'}]}
        self.post('activate-live', run_director=True)
        role, body = self.requests[-1]
        self.assertEqual(role, 'director')
        self.assertEqual(json.loads(body['messages'][-1]['content'])['active_story_node']['id'], 'tea')
        self.assertEqual(self.api._get_live_scene()['beats'][0]['text'], 'Бит Режиссёра')
        self.turn()
        self.assertIn('Бит Режиссёра', str(self.requests[-1]))

    def test_auto_without_beats_keeps_premise_and_does_not_generate_a_plan(self):
        self.commit(lambda s: upsert_node(s, dict(id='tea', beats=[])))
        self.enable()
        tr = self.turn()['trace']
        self.assertEqual(tr['auto_node_beats'], 0)
        self.assertEqual([role for role, _ in self.requests], ['writer'])
        self.assertIn('СКРЫТЫЙ_ЗАМЫСЕЛ', str(self.requests[-1]))
        self.assertFalse(self.api._get_live_scene()['beats'])

    def test_auto_only_armed_full_match_no_replacement_or_retry(self):
        self.post('settings', mode='auto_armed')
        self.turn()
        self.assertEqual(self.node()['status'], 'prepared')
        self.post('arm', armed=True)
        self.turn('Ким')
        self.assertEqual(self.node()['status'], 'prepared')
        tr = self.turn()['trace']
        self.assertEqual(tr['auto_activated_node'], 'tea')
        self.assertEqual(tr['auto_node_beats'], 1)
        self.assertNotIn('auto_director_fallback', tr)
        self.assertNotIn('director', [role for role, _ in self.requests])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM llm_dispatch_log WHERE role='director'").fetchone()[0], 0)
        self.assertIn('Авторский бит', str(self.requests[-1]))
        self.assertEqual(self.api._get_live_scene()['beats'][0]['status'], 'now')
        self.assertIn('СКРЫТЫЙ_ЗАМЫСЕЛ', str(self.requests[-1]))
        self.assertFalse(self.node()['armed'])
        count = len(self.requests)
        self.turn()
        self.assertEqual(len(self.requests), count)
        self.commit(lambda s: upsert_node(s, dict(id='else', participants=['lia'], armed=True)))
        self.turn(action='Потом.')
        self.assertEqual(self.node()['status'], 'active')
        self.turn('Ким', 'Отошёл.')
        self.assertNotIn('Авторский бит', str(self.requests[-1]))
        self.assertNotIn('СКРЫТЫЙ_ЗАМЫСЕЛ', str(self.requests[-1]))

    def test_partial_group_does_not_start(self):
        self.commit(lambda s: upsert_node(s, dict(id='tea', participants=['lia', 'kim', 'other'])))
        self.enable()
        self.turn('Лия; kim')
        self.assertEqual(self.node()['status'], 'prepared')
        self.assertTrue(self.api._get_overview()['matching_story_nodes'][0]['partial_match'])

    def test_corrector_and_review_cannot_reuse_old_activation_or_old_beats(self):
        self.post('activate-live')
        call = self.turn()['call_id']
        self.pipe.ledger.manual_confirm(call, 'Лия взяла чашку.')
        sc = self.api._get_live_scene()
        args = dict(call_id=call, story='Лия взяла чашку.', player_action='Слушаю.',
                    place_key='Hall', day='1180-06-05', present_actors=['lia'])
        self.assertIsNotNone(run_corrector_for_turn(self.pipe, **args))
        self.assertTrue(self.api._get_live_scene()['node_beats_finished'])
        self.assertEqual(self.node()['status'], 'active')
        code, _ = self.api.handle_post('/panel/api/live-scene/beats', {
            'beats': sc['beats'], 'scene_id': sc['scene_id'], 'revision': sc['revision'],
            'expected_commit': sc['commit_id']})
        self.assertEqual(code, 409)
        self.post('status', status='paused')
        self.post('status', status='active')
        self.assertIsNone(run_corrector_for_turn(self.pipe, **args))
        self.assertFalse(self.api._get_live_scene()['node_beats_finished'])
        self.assertEqual(self.review.run_review(call_ids=[call])['step2']['story_node_updates'], [])

    def test_roster_correction_and_other_branch_do_not_trigger_auto(self):
        self.enable()
        self.commit(lambda s: s['scene'].update(corrections=dict(place_key='Hall', removed=['lia'])))
        self.turn()
        self.assertEqual(self.node()['status'], 'prepared')
        self.assertFalse(self.api._get_overview()['matching_story_nodes'])
        self.turn('Ким')
        set_active_commit(self.db, self.root)
        self.assertEqual(self.api._get_overview()['matching_story_nodes'][0]['id'], 'tea')

    def test_invalid_window_is_rejected_without_writing(self):
        self.post('save', 400, id='tea', starts_at='1180-06-32')
        self.post('save', 400, id='tea', starts_at='1180-06-08', ends_at='1180-06-05')
        self.assertEqual(active_commit(self.db), self.root)

    def test_writer_cannot_arm_a_launch_or_bypass_approval(self):
        state = self.pipe.view.state(self.root)
        upsert_line(state, {'id': 'line'})
        ops = [{'op': 'add', 'node': {'id': 'fresh', 'armed': True, 'status': 'active'}},
               {'op': 'change', 'node_id': 'tea', 'patch': {'armed': True}}]
        draft = self.api.screenwriter.dry_run_draft(state, 'line', {'ops': ops})
        for item in draft['ops']:
            self.assertTrue(item['ok'], item)
            self.assertFalse(item['result']['after']['armed'])
            self.assertEqual(item['result']['after']['status'], 'prepared')

    def review_draft(self):
        self.post('activate-live', run_director=True)
        call = self.turn()['call_id']
        self.pipe.ledger.manual_confirm(call, 'Лия взяла чашку.')
        draft = self.review.run_review(call_ids=[call])
        payload = json.loads(self.requests[-1][1]['messages'][-1]['content'])
        self.assertEqual(payload['active_nodes'][0]['id'], 'tea')
        self.assertEqual(len(draft['step2']['story_node_updates']), 1)
        return draft

    def test_opt_in_and_reviewed_date_edited_outcome_same_commit(self):
        draft = self.review_draft()
        base = active_commit(self.db)
        draft['step2']['story_node_updates'][0]['outcome'] = 'no'
        self.review.update_draft(draft['job_id'], draft)
        code, result = self.api.handle_post('/panel/api/review/accept', dict(
            job_id=draft['job_id'], expected_commit=base, selected={'story_node_updates':[0]}))
        self.assertEqual(code, 200, result)
        self.assertEqual(result['unlocked'][0]['id'], 'next')
        self.assertEqual(self.pipe.view.commit_row(result['commit_id'])['parent_id'], base)
        self.assertEqual(self.node()['completed_at'], '1180-06-05')
        self.assertEqual(self.node()['outcome'], 'no')
        self.assertFalse(self.api._get_live_scene()['beats'])

    def test_review_unchecked_and_forged_ids(self):
        draft = self.review_draft()
        self.review.accept_job(draft['job_id'])
        self.assertEqual(self.node()['status'], 'active')
        self.assertEqual(clean_updates([{**self.suggestion, 'node_id':'else'}], [self.node()]), [])

    def test_paused_and_progress_are_opt_in(self):
        self.suggestion['suggested_status'] = 'active'
        job = self.review_draft()
        self.review.accept_job(job['job_id'], selected={'story_node_updates':[0]})
        self.assertEqual(self.node()['progress'], 'Чай принят.')
        self.assertEqual(self.node()['status'], 'active')
        self.assertTrue(self.api._get_live_scene()['beats'])
        self.suggestion.update(suggested_status='paused', reason='Лия отвлеклась.')
        call = self.turn(action='Потом.')['call_id']
        self.pipe.ledger.manual_confirm(call, 'Лия отвлеклась.')
        job = self.review.run_review(call_ids=[call])
        self.review.accept_job(job['job_id'], selected={'story_node_updates':[0]})
        self.assertEqual(self.node()['status'], 'paused')
        self.assertFalse(self.api._get_live_scene()['beats'])

    def test_review_cannot_overwrite_changed_node(self):
        draft = self.review_draft()
        self.post('status', status='paused')
        with self.assertRaises(ValueError):
            self.review.accept_job(draft['job_id'], selected={'story_node_updates':[0]})
        self.assertEqual(self.node()['status'], 'paused')

    def test_stale_review_or_changed_text_refused(self):
        draft = self.review_draft()
        self.pipe.ledger.manual_confirm(draft['source_calls'][0], 'Лия ушла.')
        with self.assertRaises(ValueError):
            self.review.accept_job(draft['job_id'], selected={'story_node_updates':[0]})
        self.assertEqual(self.node()['status'], 'active')
        self.assertEqual(self.review.list_jobs()[0]['status'], 'draft')

    def test_unrelated_turn_cannot_close_a_node(self):
        self.post('activate-live')
        call = self.turn('Ким')['call_id']
        self.pipe.ledger.manual_confirm(call, 'Ким ушла.')
        draft = self.review.run_review(call_ids=[call])
        self.assertEqual(draft['step2']['story_node_updates'], [])
