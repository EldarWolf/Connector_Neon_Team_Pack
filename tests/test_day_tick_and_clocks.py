"""Game dates, reviewed day transitions, branch isolation and optional day generation."""
import json
from pathlib import Path
import tempfile
import unittest

from connector_neon.assemble import PromptV2
from connector_neon.campaign import load_campaign
from connector_neon.campaign.schema import CalendarConfig
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.director.ensemble import ScenePacket
from connector_neon.memory import active_commit, set_active_commit, write_commit
from connector_neon.panel import PanelApi
from connector_neon.review import TwoStepReview
from connector_neon.store import open_store
from connector_neon.world.calendar import add_days
from connector_neon.world.clocks import extract_clocks, normalize_clock, render_clocks_lines
from connector_neon.world.day_tick import commitments_due, day_plan, detect_day_change


class DayTickTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / 'campaign.json').write_text(
            '{"id":"test","protagonist":{"id":"aiden","name":"Айден"}}', encoding='utf-8')
        self.db = open_store(root / 'test.db', create=True, shared=True)
        self.addCleanup(self.db.close)
        self.requests = []
        self.answers = []

        def fake(role, route, body):
            self.requests.append((role, body))
            if role == 'writer':
                return {'choices': [{'message': {'content': '{"story":"Утро."}'}}]}
            result = self.answers.pop(0)
            return {'choices': [{'message': {'content': json.dumps({'items': result})}}]}

        self.pipe = TurnPipeline(self.db, load_campaign(root), PresetStore(root / 'presets.json'), llm_caller=fake)
        self.review = TwoStepReview(self.pipe)
        self.api = PanelApi(self.pipe, self.review)

        def init(state):
            state['scene']['clock'] = '1180-06-01 11:30'
            state['world_state'].update(story_graph={'lines': {}, 'nodes': {
                'gate': dict(status='prepared', title='Врата', armed=False),
                'other': dict(id='other', status='active', title='Другая сцена', armed=False, beats=[]),
            }}, lives={'npc': dict(status='active', current_focus='Посещение сада')})
            state['rumors']['world_clocks'] = {'items': {
                'a': dict(title='Посольство', filled=1, segments=3, step_days=2,
                          milestones=[dict(at=2, note='Показались флаги')],
                          on_complete=dict(arm_node_id='gate', rumor_text='Посол в пути', letter_from='Лорд',
                                           note='СВЕДЕНИЯ_ОПЕРАТОРА')),
                'hidden': dict(title='ЧАСТНЫЙ_ПРОЦЕСС', step_days=3, visible_to_writer=False),
                'pause': dict(title='Пауза', status='paused', step_days=1),
                'manual': dict(title='Вручную', step_days=0),
            }, 'metadata': 'keep'}
            state['commitments']['items'] = {
                'promise:77': dict(due='1180-06-04'), 'open': dict(text='Обещание', due='1180-06-06'),
                'done': dict(status='completed', due='1180-06-06'),
            }
            state['commitments']['schedule'] = {'entries': {
                'tea': dict(date='1180-06-02', title='Чай'),
                'festival': dict(date='1180-06-09', title='Праздник', notice=5),
            }}
        self.root = self.commit(init)

    def commit(self, mutate):
        return write_commit(self.db, self.pipe.tree, mutate)

    def state(self):
        return self.pipe.view.state(active_commit(self.db))

    def status(self):
        return json.loads(self.api.handle_get('/panel/api/day-tick/status', '')[2])

    def post(self, op, code=200, **args):
        path = 'memory/clock/' if op in ('save', 'delete', 'tick', 'pause') else 'day-tick/'
        args.setdefault('expected_commit', active_commit(self.db))
        status, result = self.api.handle_post('/panel/api/' + path + op, args)
        self.assertEqual(status, code, result)
        return result

    def advance(self, day='1180-06-06'):
        self.api.handle_post('/panel/api/scene/update', {'clock': day + ' 10:00'})

    def test_calendar_iteration_and_legacy_clocks(self):
        self.assertIsNone(self.status()['change'])
        self.advance()
        change = self.status()['change']
        self.assertEqual(change['days_passed'], 5)
        self.assertEqual([(t['date'], t['clock_id']) for t in change['clocks_due']],
                         [('1180-06-03', 'a'), ('1180-06-04', 'hidden'), ('1180-06-05', 'a')])
        self.assertEqual(change['clocks_due'][0]['milestone'], 'Показались флаги')
        self.assertIn('Чай', change['days'][0]['agenda'][0])
        self.assertFalse(change['agenda_today'])
        self.assertEqual([r['id'] for r in change['overdue_commitments']], ['promise:77'])
        self.assertEqual(len(change['commitments']), 2)
        self.assertEqual(len(commitments_due(self.state(), '1180-06-06', self.pipe.campaign.calendar,
                                             [dict(id=77, status='completed')])), 1)
        self.assertFalse(self.requests)
        legacy = normalize_clock('legacy', dict(base=3, base_at='1180-06-01', every_days=1,
                                                stages=[{'text': str(i)} for i in range(3)]))
        self.assertEqual((legacy['status'], legacy['filled'], legacy['segments']), ('done', 3, 3))

    def test_nonleap_birthday_and_bounded_catchup(self):
        state = {'world_state': {'last_day_tick': '1180-02-28'}}
        cards = {'f': dict(name='Феликс', birthday='03-01')}
        day = '1180-03-01'
        flat = detect_day_change(state, day, cards=cards)
        self.assertEqual(flat['days_passed'], 1)
        self.assertIn('Феликс', flat['agenda_today'][0])
        self.assertEqual(day_plan(state, day, calendar=CalendarConfig(leap_years=True))['days_passed'], 2)
        self.assertIsNone(detect_day_change(state, '1180-02-29'))
        self.assertEqual(day_plan(state, '1180-05-01')['days_passed'], 31)
        self.advance('1180-08-03')
        for end in ('1180-07-02', '1180-08-02', '1180-08-03'):
            draft = self.post('run')
            self.assertEqual(draft['to_day'], end)
            self.post('apply', job_id=draft['job_id'], selected=[], finish=True)
        self.assertFalse(self.status()['available'])

    def test_draft_persists_discard_and_branch_isolation(self):
        self.advance()
        head = active_commit(self.db)
        draft = self.post('run')
        self.assertEqual(self.status()['draft'], draft)
        self.assertEqual(self.post('run')['job_id'], draft['job_id'])
        self.assertEqual(active_commit(self.db), head)
        with self.assertRaises(RuntimeError):
            self.review.update_draft(draft['job_id'], {})
        set_active_commit(self.db, self.root)
        self.assertIsNone(self.status()['draft'])
        self.post('apply', 409, job_id=draft['job_id'], selected=[], finish=True)
        set_active_commit(self.db, head)
        self.post('discard', job_id=draft['job_id'])
        self.assertIsNone(self.status()['draft'])
        self.assertEqual(active_commit(self.db), head)
        self.post('apply', 409, job_id=draft['job_id'], selected=[], finish=True)
        self.assertTrue(self.status()['change'])

    def test_atomic_completion_and_partial_retry(self):
        self.advance()
        draft = self.post('run')
        job = draft['job_id']
        initial = active_commit(self.db)
        first, hidden, last = draft['clocks_due']
        self.post('apply', 400, job_id=job, selected=[last['id']])
        ids = [r['id'] for r in draft['items']]
        self.post('apply', 400, job_id=job, selected=ids)
        self.assertEqual(active_commit(self.db), initial)
        self.assertEqual(extract_clocks(self.state())['a']['filled'], 1)
        self.assertFalse(self.state()['world_state']['story_graph']['nodes']['gate']['armed'])
        self.assertEqual(self.status()['draft']['job_id'], job)
        first_cid = self.post('apply', job_id=job, selected=[first['id'], hidden['id']])['commit_id']
        self.assertEqual(first_cid, initial + 1)
        self.assertEqual(extract_clocks(self.state())['a']['last_tick_day'], '1180-06-03')
        self.assertIn('[ПОЧТИ СРАБОТАЛО]', render_clocks_lines(self.state())[0])
        self.assertIn('Показались флаги', render_clocks_lines(self.state())[0])
        self.assertNotIn('ЧАСТНЫЙ', str(render_clocks_lines(self.state())))
        self.assertNotIn('Пауза', str(render_clocks_lines(self.state())))
        self.post('apply', 409, job_id=job, selected=ids)
        rest = self.post('run')
        self.assertTrue(rest['continuing'])
        self.assertEqual([r['id'] for r in rest['items']], ids[2:])
        letter, = [r for r in rest['items'] if r['kind'] == 'letter']
        cid = self.post('apply', job_id=rest['job_id'], selected=ids[2:], edits={letter['id']: 'Письмо.'})['commit_id']
        self.assertEqual(cid, first_cid + 1)
        self.assertEqual(self.db.execute('SELECT origin FROM commits WHERE id=?', (cid,)).fetchone()[0],
                         'world:day_tick:1180-06-06')
        state = self.state()
        self.assertEqual(state['world_state']['last_day_tick'], '1180-06-06')
        self.assertEqual(extract_clocks(state)['a']['last_tick_day'], '1180-06-05')
        nodes = state['world_state']['story_graph']['nodes']
        self.assertTrue(nodes['gate']['armed'])
        self.assertEqual(nodes['gate']['status'], 'prepared')
        self.assertEqual(nodes['other']['status'], 'active')
        self.assertEqual(len(state['letters']), 1)
        self.assertEqual(len(state['rumors']['items']), 1)
        self.assertEqual(state['rumors']['world_clocks']['metadata'], 'keep')
        self.assertIsNone(self.status()['change'])
        self.post('run', 409)
        self.advance('1180-06-07')
        tick, = self.status()['change']['clocks_due']
        self.assertEqual(tick['clock_id'], 'hidden')

    def test_optional_generation_is_filtered_and_not_repeated(self):
        self.advance()
        self.pipe.campaign.cast_catalog['npc'] = {'name': 'Моника'}
        self.answers = [[dict(text='Зашла в сад', actors=['npc'], requires=[]),
                         dict(text='Ошибка', actors=['aiden'], requires=[])],
                        [dict(text='Первая версия', sender='Друг', requires=[])],
                        [dict(text='Слух из сада', requires=[])]]
        flags = dict(include_offscreen=True, include_letters=True, include_rumors=True)
        draft = self.post('run', **flags)
        self.assertEqual([x[0] for x in self.requests], ['review'] * 3)
        for word in ('ЧАСТНЫЙ_ПРОЦЕСС', 'СВЕДЕНИЯ_ОПЕРАТОРА', 'Посол в пути'):
            self.assertNotIn(word, str(self.requests))
        self.assertIn('Посещение сада', str(self.requests[0]))
        off, letter, rumor = [r for r in draft['items'] if r.get('generated')]
        self.post('apply', job_id=draft['job_id'], selected=[off['id'], letter['id']],
                  edits={letter['id']: 'ЛИЧНЫЙ_ТЕКСТ'})
        self.assertNotIn('Слух из сада', str(self.state()))
        rest = self.post('run', **flags)
        self.assertEqual(len(self.requests), 3)
        self.assertEqual([r for r in rest['items'] if r.get('generated')], [rumor])
        self.post('apply', job_id=rest['job_id'], selected=[rumor['id']], finish=True)
        s = self.state()
        self.assertEqual(len(s['world_state']['offscreen']), 1)
        self.assertNotIn('offscreen_events', s['world_state'])
        self.assertEqual(len(s['letters']), 1)
        self.assertEqual(extract_clocks(s)['a']['filled'], 1)
        out = PromptV2(self.pipe.campaign).build(
            state=s, cards={}, events=[], packet=ScenePacket('s', 'hall', [], [], 'hall'),
            player_action='...', history=[], current_day='1180-06-06')
        self.assertIn('Друг', out.turn_block)
        for value in ('ЛИЧНЫЙ_ТЕКСТ', 'ЧАСТНЫЙ_ПРОЦЕСС', 'СВЕДЕНИЯ_ОПЕРАТОРА', 'Показались флаги'):
            self.assertNotIn(value, out.turn_block)

    def test_editor_manual_completion_and_validation(self):
        head = active_commit(self.db)
        for patch in [dict(step_days=-1), dict(step_days=31), dict(visible_to_writer='no'), dict(segments=15),
                      dict(milestones=[{'at': 6, 'note': 'За пределами'}]), dict(on_complete={'arm_node_id': 'x'})]:
            self.post('save', 400, title='Ошибка', **patch)
        self.assertEqual(active_commit(self.db), head)
        self.post('pause', id='a')
        self.post('tick', 400, id='a')
        self.post('pause', id='a')
        self.post('tick', id='a')
        head = active_commit(self.db)
        preview = self.post('tick', id='a')
        self.assertEqual(active_commit(self.db), head)
        self.assertEqual(preview['status'], 'preview')
        self.post('tick', id='a', selected=[':arm'])
        self.assertTrue(self.state()['world_state']['story_graph']['nodes']['gate']['armed'])
        self.assertFalse(self.state()['letters'])
        self.post('tick', id='a', delta=-1)
        self.assertEqual(extract_clocks(self.state())['a']['status'], 'active')
        self.post('delete', 409, id='a', expected_commit=head)
        self.post('delete', id='a')
        self.assertNotIn('a', extract_clocks(self.state()))

    def test_skip_overrides_stale_draft_and_history_limit(self):
        self.advance()
        self.post('run', 400, target_day='1180-06-07')
        self.post('run', 400, include_letters='false')
        draft = self.post('run', clock_overrides={'manual': 1, 'a': 0})
        self.assertEqual([t['clock_id'] for t in draft['clocks_due']], ['hidden', 'manual'])
        self.post('pause', id='a')
        self.post('apply', 409, job_id=draft['job_id'], selected=[], finish=True)
        for i in range(15):
            date = add_days('1180-06-07', i)
            self.advance(date)
            draft = self.post('run')
            self.post('apply', job_id=draft['job_id'], selected=[], finish=True)
        log = self.status()['history']
        self.assertEqual(len(log), 14)
        self.assertEqual(log[-1]['day'], date)

    def test_only_confirmed_air_time_on_this_branch_and_undo(self):
        self.pipe.presets.save({'prose_mode': False})
        self.pipe.complete({'messages': [{'role': 'user', 'content': json.dumps({
            'scenario_context': '[Current location: Hall]\nCurrent datetime: 1180-06-05 10:00',
            'conversation_history': [], 'player_input': 'Слушаю.',
        })}]})
        call_id = self.db.execute('SELECT call_id FROM turn_log').fetchone()[0]
        self.assertIsNone(self.status()['change'])
        self.pipe.ledger.manual_confirm(call_id, 'Утро.')
        self.assertEqual(self.status()['current_day'], '1180-06-05')
        draft = self.post('run')
        self.commit(lambda s: s['review_meta']['undo_calls'].append(call_id))
        self.assertIsNone(self.status()['change'])
        self.post('apply', 409, job_id=draft['job_id'], selected=[], finish=True)
        set_active_commit(self.db, self.root - 1)
        self.assertIsNone(self.status()['change'])
        self.assertNotEqual(self.status()['current_day'], '1180-06-05')

    def test_delayed_completion_effects_cannot_reopen_a_finished_node(self):
        self.advance()
        draft = self.post('run')
        self.post('apply', job_id=draft['job_id'], selected=[r['id'] for r in draft['clocks_due']])
        self.commit(lambda s: s['world_state']['story_graph']['nodes']['gate'].update(status='completed'))
        rest = self.post('run')
        arm, = [r for r in rest['items'] if r['kind'] == 'arm']
        self.post('apply', 400, job_id=rest['job_id'], selected=[arm['id']])
        self.post('apply', job_id=rest['job_id'], selected=[], finish=True)
        self.assertFalse(self.state()['world_state']['story_graph']['nodes']['gate']['armed'])

    def test_short_days_preserve_cadence_and_resume_does_not_catch_up_from_pause(self):
        self.advance('1180-06-02')
        draft = self.post('run')
        self.assertEqual(draft['items'], [])
        self.post('apply', job_id=draft['job_id'], selected=[])
        self.advance('1180-06-03')
        self.assertEqual([r['clock_id'] for r in self.status()['change']['clocks_due']], ['a'])
        self.post('pause', id='pause')
        self.advance('1180-06-04')
        self.assertEqual([r['date'] for r in self.status()['change']['clocks_due'] if r['clock_id'] == 'pause'],
                         ['1180-06-04'])

    def test_dates_are_checked_again_when_an_older_draft_is_open(self):
        self.advance()
        draft = self.post('run')
        self.post('apply', job_id=draft['job_id'], selected=[draft['clocks_due'][0]['id']])
        self.post('pause', id='a')
        rest = self.post('run')
        self.post('apply', 409, job_id=rest['job_id'], selected=[r['id'] for r in rest['clocks_due']])
        self.post('apply', job_id=rest['job_id'], selected=[], finish=True)
        self.assertEqual(extract_clocks(self.state())['a']['filled'], 2)
