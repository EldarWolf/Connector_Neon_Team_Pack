"""Tests for systematic game dates across scene review, PromptV2, manual saves, and the Loss Auditor."""
import json
from pathlib import Path
import tempfile
import unittest

from connector_neon.assemble import PromptV2
from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.director.ensemble import ScenePacket
from connector_neon.memory import active_commit, empty_memory_state, write_commit
from connector_neon.panel import PanelApi
from connector_neon.review import TwoStepReview
from connector_neon.review.review_auditor import deterministic_review_checks
from connector_neon.store import open_store


def _llm_resp(data):
    txt = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    return {'choices': [{'message': {'role': 'assistant', 'content': txt}}]}


class ReviewDatesAndAuditorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'campaign.json').write_text(json.dumps({
            'id': 'dates-trial',
            'protagonist': {'id': 'aiden', 'name': 'Айден'},
            'factions': {'eagles': 'Чёрные Орлы'},
        }), encoding='utf-8')
        self.camp = load_campaign(self.root)

    def _make_pipe(self, fake=None):
        db = open_store(self.root / 'neon.sqlite3', create=True, shared=True)
        self.addCleanup(db.close)
        pipe = TurnPipeline(db, self.camp, PresetStore(self.root / 'presets.json'), llm_caller=fake)
        review = TwoStepReview(pipe)
        api = PanelApi(pipe, review)

        def seed(state):
            state['scene']['clock'] = '1180-06-02 09:15'
            state['characters']['sheets'] = {
                'flayn': {'name': 'Флейн', 'relationship': 'Тепло.'},
                'kira': {'name': 'Кира', 'relationship': 'Спокойно.'},
                'seteth': {'name': 'Сетет', 'relationship': 'Настороженно.'},
            }
        write_commit(db, pipe.tree, seed)
        return db, pipe, review, api

    def test_systematic_dates_in_two_step_review_and_accept(self):
        seen_step2_payload = {}

        def fake(role, route, body):
            sys_txt = body['messages'][0]['content']
            usr_obj = json.loads(body['messages'][1]['content'])
            if 'Шаг 1' in sys_txt:
                return _llm_resp({
                    'episodes': [{'text': 'Договорились об угрях.', 'known_by': ['aiden', 'flayn'], 'visibility': 'restricted'}],
                    'participant_notes': [{'actor_id': 'flayn', 'highlights': 'Ждёт угрей завтра'}],
                    'recap': 'Ужин и уговор.',
                })
            if 'Шаг 2' in sys_txt:
                seen_step2_payload.update(usr_obj)
                return _llm_resp({
                    'belief_updates': [{'action': 'add', 'actor_id': 'flayn', 'text': 'Айден умеет готовить угрей.', 'evidence': 'Сцена'}],
                    'relationship_updates': [{'actor_id': 'flayn', 'why_changed': 'Теплота', 'addition': 'Флейн доверяет Айдену ещё сильнее.'}],
                    'goal_updates': [{'actor_id': 'seteth', 'why_changed': 'Новая линия', 'current_goal': 'Обеспечить безопасность академии в летнем семестре.'}],
                    'life_updates': [{'actor_id': 'flayn', 'now': 'Учится готовить рыбу.', 'next': 'Выбирает специи.', 'why': 'Кулинария'}],
                    'bond_updates': [{'actor_a': 'flayn', 'actor_b': 'kira', 'tone': 'warm', 'summary': 'Сдружились.'}],
                    'protagonist_facts': [{'title': 'Умеет готовить', 'truth': 'Айден хорошо готовит угрей.', 'known_by': ['flayn']}],
                    'commitments': [
                        {'id': 'cm_eels', 'text': 'Приготовить угрей завтра.', 'promised_to': ['flayn'], 'status': 'open', 'due': '1180-06-02'},
                        {'id': 'cm_old', 'text': 'Старое обещание.', 'promised_to': ['kira'], 'status': 'completed'},
                    ],
                    'new_hooks': [{'id': 'hk_eels', 'actor_id': 'flayn', 'target_ids': ['aiden'], 'title': 'Угри', 'text': 'Напомнить про угрей.', 'expires_day': '1180-06-03'}],
                })
            return _llm_resp({})

        db, pipe, review, _api = self._make_pipe(fake)
        snap = {
            'commit_id': active_commit(db),
            'current_date': '1180-06-01',
            'current_clock': '1180-06-01 20:00',
            'protagonist': {'id': 'aiden', 'name': 'Айден'},
            'turns': [
                {'call_id': 't1', 'seq': 1, 'place_key': 'Столовая', 'game_date': '1180-06-01',
                 'present_actors': ['aiden', 'flayn'], 'player_action': 'Завтра сделаем угрей.', 'story': 'Флейн кивает.'},
                {'call_id': 't2', 'seq': 2, 'place_key': 'Двор', 'game_date': '1180-06-02',
                 'present_actors': ['aiden', 'kira'], 'player_action': 'Проверим.', 'story': 'Кира согласна.'},
            ],
            'active_hooks': [],
        }
        draft = review.run_review(source_snapshot=snap)

        # Step 2 received current_date
        self.assertEqual(seen_step2_payload.get('current_date'), '1180-06-01')
        # Multi-day chunk episodes got their chunk game_date
        self.assertEqual(draft['step1']['episodes'][0]['date'], '1180-06-01')
        self.assertEqual(draft['step1']['episodes'][1]['date'], '1180-06-02')
        # Step 2 draft entities have deterministic dates
        self.assertEqual(draft['step2']['commitments'][0]['date'], '1180-06-01')
        self.assertEqual(draft['step2']['commitments'][0]['due'], '1180-06-02')
        self.assertEqual(draft['step2']['new_hooks'][0]['created_day'], '1180-06-01')
        self.assertEqual(draft['step2']['new_hooks'][0]['expires_day'], '1180-06-03')
        self.assertEqual(draft['step2']['belief_updates'][0]['available_from'], '1180-06-01')
        self.assertEqual(draft['step2']['bond_updates'][0]['date'], '1180-06-01')
        self.assertEqual(draft['step2']['protagonist_facts'][0]['date'], '1180-06-01')

        cid = review.accept_job(draft['job_id'])
        st = pipe.view.state(cid)

        cm_eels = st['commitments']['items']['cm_eels']
        self.assertEqual(cm_eels['date'], '1180-06-01')
        self.assertEqual(cm_eels['created_day'], '1180-06-01')
        self.assertEqual(cm_eels['due'], '1180-06-02')
        self.assertEqual(cm_eels['deadline'], '1180-06-02')
        self.assertEqual(st['commitments']['items']['cm_old']['completed_day'], '1180-06-01')

        hk = st['hooks']['hk_eels']
        self.assertEqual(hk['created_day'], '1180-06-01')
        self.assertEqual(hk['expires_day'], '1180-06-03')

        bl = next(iter(st['beliefs']['flayn'].values()))
        self.assertEqual(bl['available_from'], '1180-06-01')
        self.assertEqual(bl['created_day'], '1180-06-01')
        self.assertEqual(bl['game_date'], '1180-06-01')

        bond = next(iter(st['characters']['bonds'].values()))
        self.assertEqual(bond['created_day'], '1180-06-01')
        self.assertEqual(bond['game_date'], '1180-06-01')

        pf = next(iter(st['knowledge']['items'].values()))
        self.assertEqual(pf['created_day'], '1180-06-01')
        self.assertEqual(pf['game_date'], '1180-06-01')

        lv = st['world_state']['lives']['flayn']
        self.assertEqual(lv['updated_on'], '1180-06-01')
        self.assertFalse(lv['updated_on'].startswith('202'))

        self.assertEqual(st['characters']['sheets']['flayn']['relationship_updated_day'], '1180-06-01')
        self.assertEqual(st['characters']['sheets']['flayn']['relationships']['aiden']['updated_day'], '1180-06-01')
        self.assertEqual(st['characters']['sheets']['seteth']['goal_updated_day'], '1180-06-01')
        self.assertEqual(st['episodes']['scene_recaps'][0]['game_date'], '1180-06-01')
        self.assertEqual(st['episodes']['scene_recaps'][1]['game_date'], '1180-06-02')

    def test_prompt_v2_shows_commitment_dates_today_and_overdue(self):
        st = empty_memory_state('aiden')
        st['commitments']['items'] = {
            'c_today': {'id': 'c_today', 'text': 'Приготовить угрей.', 'promised_to': ['flayn'], 'status': 'open', 'date': '1180-06-01', 'due': '1180-06-02'},
            'c_late': {'id': 'c_late', 'text': 'Вернуть книгу.', 'promised_to': ['flayn'], 'status': 'open', 'date': '1180-05-30', 'due': '1180-06-01'},
            'c_future': {'id': 'c_future', 'text': 'Пирог в субботу.', 'promised_to': ['flayn'], 'status': 'open', 'date': '1180-06-01', 'due': '1180-06-06'},
        }
        cards = {'flayn': {'name': 'Флейн'}}
        out = PromptV2(self.camp, max_chars=24000).build(
            state=st, cards=cards, events=[],
            packet=ScenePacket('s', 'Зал', ['flayn'], [], ''),
            player_action='Пора на кухню.', history=[],
            current_clock='1180-06-02 08:00',
        )
        self.assertIn('(от 1180-06-01; срок: 1180-06-02 — СЕГОДНЯ)', out.turn_block)
        self.assertIn('(от 1180-05-30; срок: 1180-06-01 — ПРОСРОЧЕНО)', out.turn_block)
        self.assertIn('(от 1180-06-01; срок: 1180-06-06)', out.turn_block)

    def test_manual_panel_saves_autofill_game_date(self):
        db, pipe, _review, api = self._make_pipe()
        s1, r1 = api.handle_post('/panel/api/commitment/save', {'text': 'Купить ленту.', 'promised_to': ['flayn']})
        self.assertEqual(s1, 200)
        s2, r2 = api.handle_post('/panel/api/hook/save', {'actor_id': 'flayn', 'title': 'Флейта', 'text': 'Сыграть вечером.'})
        self.assertEqual(s2, 200)
        s3, r3 = api.handle_post('/panel/api/protagonist/fact', {'title': 'Тайна', 'truth': 'Знает старый язык.', 'known_by': ['flayn']})
        self.assertEqual(s3, 200)
        s4, r4 = api.handle_post('/panel/api/episode/add', {'text': 'Короткая беседа.', 'known_by': ['flayn']})
        self.assertEqual(s4, 200)

        head = active_commit(db)
        st = pipe.view.state(head)
        self.assertEqual(st['commitments']['items'][r1['id']]['date'], '1180-06-02')
        self.assertEqual(st['hooks'][r2['hook_id']]['created_day'], '1180-06-02')
        self.assertEqual(st['knowledge']['items'][r3['id']]['created_day'], '1180-06-02')
        evs = pipe.view.events(head)
        self.assertEqual(evs[-1]['date'], '1180-06-02')
        self.assertEqual(evs[-1]['game_date'], '1180-06-02')

    def test_loss_auditor_detects_applies_and_persists_into_memory(self):
        def fake(role, route, body):
            sys_txt = body['messages'][0]['content']
            if 'Шаг 1' in sys_txt:
                return _llm_resp({
                    'episodes': [{'text': 'Ужин с Флейн.', 'known_by': ['aiden', 'flayn'], 'visibility': 'public', 'date': '1180-06-01'}],
                })
            if 'Шаг 2' in sys_txt:
                return _llm_resp({
                    'commitments': [{'text': 'Айден обещал приготовить угрей завтра.', 'promised_to': ['flayn'], 'status': 'open'}],
                })
            if 'Аудитор потерь' in sys_txt:
                return _llm_resp({
                    'status': 'warnings',
                    'summary': 'Пропущены срок угрей, повод Киры и эпизод про сачок.',
                    'missing_episodes': [
                        {'text': 'Кира подготовила сачок и корзинку.', 'known_by': ['aiden', 'flayn', 'kira'], 'visibility': 'restricted', 'important': False, 'reason': 'Потеряна деталь.'},
                    ],
                    'missing_commitments': [
                        {'text': 'Кира принесёт заявление Клоду утром.', 'promised_to': ['kira'], 'status': 'open', 'due': '1180-06-02', 'reason': 'Пропущен договор.'},
                    ],
                    'missing_hooks': [
                        {'actor_id': 'aiden', 'title': 'Нельзя', 'text': 'Фильтруется.'},
                        {'actor_id': 'kira', 'target_ids': ['aiden'], 'title': 'Сачок', 'text': 'Звать на пруд.', 'expires_day': '1180-06-02', 'reason': 'Пропущен повод.'},
                    ],
                    'missing_beliefs': [
                        {'actor_id': 'kira', 'text': 'С Айденом и Флейн спокойно.', 'evidence': 'Ужин.', 'reason': 'Сдвиг.'},
                    ],
                    'missing_protagonist_facts': [
                        {'title': 'Рецепт окских угрей', 'truth': 'Айден знает рецепт.', 'known_by': ['flayn'], 'reason': 'Факт.'},
                    ],
                    'fixes': [
                        {'target': 'commitment', 'index': 0, 'issue': 'Не указан срок «завтра».', 'patch': {'due': '1180-06-02', 'date': '1180-06-01'}},
                        {'target': 'episode', 'index': 99, 'issue': 'Неверный индекс — отбросить.', 'patch': {'text': 'bad'}},
                    ],
                })
            return _llm_resp({})

        db, pipe, review, api = self._make_pipe(fake)
        snap = {
            'commit_id': active_commit(db),
            'current_date': '1180-06-01',
            'current_clock': '1180-06-01 21:00',
            'protagonist': {'id': 'aiden', 'name': 'Айден'},
            'turns': [
                {'call_id': 'c1', 'seq': 1, 'place_key': 'Покои Айдена', 'game_date': '1180-06-01',
                 'present_actors': ['aiden', 'flayn', 'kira'], 'player_action': 'Завтра угри.', 'story': 'Кира взяла сачок.'},
                {'call_id': 'c2', 'seq': 2, 'place_key': 'Покои Айдена', 'game_date': '1180-06-01',
                 'present_actors': ['aiden', 'flayn', 'kira'], 'player_action': 'Хорошо.', 'story': 'Договорились.'},
            ],
            'active_hooks': [],
        }
        draft = review.run_review(source_snapshot=snap)

        # Deterministic checks catch missing due on "завтра", private room public ep, and unaccounted kira
        det_codes = {w['code'] for w in deterministic_review_checks(draft, snap['turns'], 'aiden', '1180-06-01')}
        self.assertIn('commitment_missing_due', det_codes)
        self.assertIn('private_room_public_ep', det_codes)
        self.assertIn('unaccounted_participants', det_codes)

        # Run Loss Auditor via PanelApi
        st_code, au_resp = api.handle_post('/panel/api/review/audit-losses', {'job_id': draft['job_id']})
        self.assertEqual(st_code, 200)
        au = au_resp['job']['loss_audit']
        self.assertEqual(au['status'], 'warnings')
        self.assertEqual(len(au['missing_hooks']), 1)  # protagonist filtered out
        self.assertEqual(len(au['fixes']), 1)  # invalid index 99 filtered out

        # Apply single fix first
        fx_id = au['fixes'][0]['finding_id']
        st_fx, fx_resp = api.handle_post('/panel/api/review/audit-losses/apply', {'job_id': draft['job_id'], 'finding_id': fx_id})
        self.assertEqual(st_fx, 200)
        self.assertEqual(fx_resp['job']['step2']['commitments'][0]['due'], '1180-06-02')

        # Apply all remaining
        st_all, all_resp = api.handle_post('/panel/api/review/audit-losses/apply', {'job_id': draft['job_id'], 'apply_all': True})
        self.assertEqual(st_all, 200)
        self.assertIn('episodes', all_resp['added'])
        self.assertIn('commitments', all_resp['added'])
        self.assertIn('new_hooks', all_resp['added'])
        self.assertIn('belief_updates', all_resp['added'])
        self.assertIn('protagonist_facts', all_resp['added'])

        # Accept into memory and verify dates persisted
        cid = review.accept_job(draft['job_id'])
        state = pipe.view.state(cid)
        self.assertEqual(len(state['commitments']['items']), 2)
        for cm in state['commitments']['items'].values():
            self.assertEqual(cm['date'], '1180-06-01')
            self.assertEqual(cm['due'], '1180-06-02')
        self.assertEqual(len(state['hooks']), 1)
        self.assertEqual(next(iter(state['hooks'].values()))['created_day'], '1180-06-01')
        self.assertIn('kira', state['beliefs'])


if __name__ == '__main__':
    unittest.main()
