"""Tests for background Auto-Director (1+ NPC), confident Corrector (append_beats + scene_tension), and UI preset."""
import json
from pathlib import Path
import tempfile
import unittest

from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.director.corrector import apply_corrector_mark
from connector_neon.director.ensemble import ScenePacket
from connector_neon.director.scene_director import (
    _director_body,
    maybe_run_auto_director,
    spawn_background_corrector,
)
from connector_neon.store import open_store, transaction


class AutoDirectorAndCorrectorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = open_store(Path(self.tmp.name) / 'neon.sqlite3', create=True, shared=True)
        camp_dir = Path(self.tmp.name) / 'camp'
        camp_dir.mkdir()
        (camp_dir / 'campaign.json').write_text(
            '{"id": "f", "title": "F", "protagonist": {"id": "aiden", "name": "Айден"}}',
            encoding='utf-8',
        )
        self.campaign = load_campaign(camp_dir)
        self.presets = PresetStore(Path(self.tmp.name) / 'presets.json')

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_preset_store_auto_director_enabled_default_and_save(self):
        self.assertTrue(self.presets.load()['auto_director_enabled'])
        cfg = self.presets.load()
        cfg['auto_director_enabled'] = False
        self.presets.save(cfg)
        self.assertFalse(self.presets.load()['auto_director_enabled'])
        cfg['auto_director_enabled'] = True
        self.presets.save(cfg)
        self.assertTrue(self.presets.load()['auto_director_enabled'])

    def test_director_body_dramaturgy_and_auto_mode(self):
        body_auto = _director_body({'auto_mode': True, 'present': []})
        sys_auto = body_auto['messages'][0]['content']
        self.assertIn('РЕЖИМ ФОНОВОГО АВТО-РЕЖИССЁРА', sys_auto)
        self.assertIn('NPC↔NPC', sys_auto)
        self.assertIn('conflicts', sys_auto)
        self.assertIn('если в сцене 1 NPC', sys_auto)

        body_manual = _director_body({'auto_mode': False, 'present': []})
        sys_manual = body_manual['messages'][0]['content']
        self.assertNotIn('РЕЖИМ ФОНОВОГО АВТО-РЕЖИССЁРА', sys_manual)
        self.assertIn('NPC↔NPC', sys_manual)

    def test_scene_packet_renders_scene_tension(self):
        pkt = ScenePacket(
            scene_id='s1',
            place_key='DiningHall',
            present_actors=['hilda', 'claude'],
            scene_tags=[],
            brief='Обед Орлов',
            scene_tension='Хильда уклоняется от вопроса Клода про ночное письмо',
        )
        rendered = pkt.render_prompt_block('Айден')
        self.assertIn(
            'Текущий нерв и напряжение сцены: Хильда уклоняется от вопроса Клода про ночное письмо',
            rendered,
        )

        pkt_calm = ScenePacket(
            scene_id='s2',
            place_key='DiningHall',
            present_actors=['hilda'],
            scene_tags=[],
            brief='Тихий чай',
            scene_tension='',
        )
        self.assertNotIn('Текущий нерв и напряжение сцены:', pkt_calm.render_prompt_block('Айден'))

    def test_corrector_scene_tension_and_append_beats_on_exhaustion(self):
        brief = {
            'beats': [
                {'id': 'b1', 'text': 'Передать записку', 'completion': 'Записка передана', 'status': 'now', 'pinned': False},
            ],
            'marks': [],
        }
        story = 'Клод положил запечатанную записку на стол. Хильда прищурилась и отодвинула кружку.'
        updated = apply_corrector_mark(
            brief,
            call_id='c1',
            story=story,
            place_key='Hall',
            day='1180-06-05',
            present_actors=['claude', 'hilda'],
            raw_output={
                'scene_tension': 'Хильда насторожилась из-за печати на записке Клода',
                'beat_progress': {'status': 'done', 'quote': 'положил запечатанную записку на стол'},
                'append_beats': [
                    {
                        'text': 'Хильда требует объяснить, откуда у Клода эта печать',
                        'completion': 'Клод даёт прямой или уклончивый ответ про источник',
                        'focus': ['hilda', 'claude'],
                        'quote': 'Хильда прищурилась и отодвинула кружку',
                    },
                    {
                        # Bad quote -> must be rejected
                        'text': 'Выдуманный шаг с кривым цитированием',
                        'completion': 'Что-то случилось',
                        'focus': ['claude'],
                        'quote': 'несуществующая цитата в тексте',
                    },
                    {
                        # Duplicate -> must be rejected
                        'text': 'Передать записку',
                        'completion': 'Записка передана снова',
                        'focus': ['claude'],
                        'quote': 'положил запечатанную записку на стол',
                    },
                ],
                # Because append_beats added a new open beat, scene must NOT prematurely resolve!
                'resolution': {'ended': True, 'note': 'Конец', 'quote': 'Хильда прищурилась и отодвинула кружку'},
            },
        )
        self.assertEqual(updated['scene_tension'], 'Хильда насторожилась из-за печати на записке Клода')
        self.assertEqual(len(updated['beats']), 2)
        self.assertEqual(updated['beats'][0]['status'], 'done')
        self.assertEqual(updated['beats'][1]['status'], 'now')
        self.assertEqual(updated['beats'][1]['source'], 'corrector')
        self.assertEqual(len(updated['marks'][-1]['appended_beats']), 1)
        self.assertFalse(updated.get('resolved', False))

        # Resolving clears scene_tension
        resolved = apply_corrector_mark(
            updated,
            call_id='c2',
            story='Клод кивнул и коротко ответил, после чего они оба разошлись.',
            place_key='Hall',
            day='1180-06-05',
            present_actors=['claude', 'hilda'],
            raw_output={
                'scene_tension': 'Старое напряжение',
                'beat_progress': {'status': 'done', 'quote': 'Клод кивнул и коротко ответил'},
                'resolution': {'ended': True, 'note': 'Разошлись', 'quote': 'после чего они оба разошлись'},
            },
        )
        self.assertTrue(resolved.get('resolved'))
        self.assertEqual(resolved.get('scene_tension'), '')

    def test_corrector_append_beats_on_mass_departure_and_guards(self):
        brief = {
            'beats': [
                {'id': 'b1', 'text': 'Обсудить дозор', 'completion': 'Решение принято', 'status': 'now', 'pinned': False},
            ],
            'marks': [],
        }
        story = 'Феликс и Сильвен поднялись и вышли за дверь. Ингрид осталась за столом.'
        # 2 departures -> append_beats ALLOWED even with open beat b1
        updated = apply_corrector_mark(
            brief,
            call_id='c1',
            story=story,
            place_key='Hall',
            day='1180-06-05',
            present_actors=['felix', 'sylvain', 'ingrid'],
            raw_output={
                'beat_progress': {'status': 'none', 'quote': ''},
                'departures': ['felix', 'sylvain'],
                'append_beats': [{
                    'text': 'Ингрид остаётся наедине с планом и решает, кому верить',
                    'completion': 'Ингрид озвучивает своё решение или прячет бумагу',
                    'focus': ['ingrid'],
                    'quote': 'Ингрид осталась за столом',
                }],
            },
        )
        self.assertEqual(len(updated['marks'][-1]['appended_beats']), 1)
        self.assertEqual(len(updated['beats']), 2)

        # Locked plan blocks append_beats
        locked = apply_corrector_mark(
            {'beats': [{'id': 'b1', 'text': 'Шаг', 'status': 'done'}], 'marks': []},
            call_id='c2',
            story=story,
            place_key='Hall',
            day='1180-06-05',
            present_actors=['ingrid'],
            plan_locked=True,
            raw_output={
                'scene_tension': 'Не должно записаться',
                'append_beats': [{
                    'text': 'Новый шаг',
                    'completion': 'Готово',
                    'focus': ['ingrid'],
                    'quote': 'Ингрид осталась за столом',
                }],
            },
        )
        self.assertEqual(locked['marks'][-1]['appended_beats'], [])
        self.assertNotIn('scene_tension', locked)

        # Active story node blocks append_beats
        node_locked = apply_corrector_mark(
            {'active_node_id': 'node_1', 'beats': [{'id': 'b1', 'text': 'Шаг', 'status': 'done'}], 'marks': []},
            call_id='c3',
            story=story,
            place_key='Hall',
            day='1180-06-05',
            present_actors=['ingrid'],
            raw_output={
                'append_beats': [{
                    'text': 'Новый шаг',
                    'completion': 'Готово',
                    'focus': ['ingrid'],
                    'quote': 'Ингрид осталась за столом',
                }],
            },
        )
        self.assertEqual(node_locked['marks'][-1]['appended_beats'], [])

    def test_maybe_run_auto_director_guards_and_1_npc(self):
        calls = []

        def fake_llm(role, route, body):
            calls.append(role)
            if role == 'director':
                content = json.dumps({
                    'theme': 'Тихое напряжение за чаем',
                    'rationale': 'Хильда проверяет границы.',
                    'beats': [
                        {'text': 'Хильда уклоняется от прямого ответа', 'completion': 'Хильда переводит тему или отводит взгляд', 'focus': ['hilda']},
                        {'text': 'Разговор касается обещания', 'completion': 'Айден или Хильда называют цену услуги', 'focus': ['hilda']},
                    ],
                    'participants': [{'actor_id': 'hilda', 'entry_prep': 'Лениво крутит чашку', 'arrives_later': False}],
                }, ensure_ascii=False)
                return {'choices': [{'message': {'role': 'assistant', 'content': content}}]}
            return {'choices': [{'message': {'role': 'assistant', 'content': '{}'}}]}

        pipe = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)

        # 0 NPC (empty or protagonist only) -> skips
        self.assertIsNone(maybe_run_auto_director(pipe, place_key='DiningHall', present_actors=[]))
        self.assertIsNone(maybe_run_auto_director(pipe, place_key='DiningHall', present_actors=['aiden']))
        self.assertEqual(calls, [])

        # 1 NPC + empty beats -> RUNS in auto_mode!
        res = maybe_run_auto_director(pipe, place_key='DiningHall', present_actors=['aiden', 'hilda'])
        self.assertIsNotNone(res)
        self.assertTrue(res['brief']['director_meta']['auto_mode'])
        self.assertEqual(calls, ['director'])

        # Calling again now that beats + director_meta exist -> skips!
        self.assertIsNone(maybe_run_auto_director(pipe, place_key='DiningHall', present_actors=['hilda']))
        self.assertEqual(calls, ['director'])

        # Resolved scene with empty beats -> skips!
        with transaction(self.db):
            self.db.execute(
                "UPDATE scene_sessions SET brief_json=? WHERE status='open'",
                (json.dumps({'resolved': True, 'beats': []}),),
            )
        self.assertIsNone(maybe_run_auto_director(pipe, place_key='DiningHall', present_actors=['hilda']))
        self.assertEqual(calls, ['director'])

    def test_spawn_background_worker_runs_corrector_then_auto_director_sequentially(self):
        order = []

        def fake_llm(role, route, body):
            order.append(role)
            if role == 'corrector':
                content = json.dumps({
                    'summary': 'Хильда улыбнулась слишком широко.',
                    'scene_tension': 'Хильда что-то недоговаривает',
                    'beat_progress': {'status': 'none', 'quote': ''},
                    'npc_state': {'hilda': {'position': 'у окна', 'quote': 'Хильда встала у окна'}},
                }, ensure_ascii=False)
            elif role == 'director':
                content = json.dumps({
                    'theme': 'Встреча у окна',
                    'rationale': 'Хильда тянет время.',
                    'beats': [
                        {'text': 'Хильда переводит разговор на поручение', 'completion': 'Хильда называет имя или место', 'focus': ['hilda']},
                        {'text': 'В комнате появляется новая неловкая пауза', 'completion': 'Один из собеседников меняет тон', 'focus': ['hilda']},
                    ],
                }, ensure_ascii=False)
            else:
                content = '{}'
            return {'choices': [{'message': {'role': 'assistant', 'content': content}}]}

        with transaction(self.db):
            self.db.execute(
                "INSERT INTO scene_sessions(id, status, place_key, roster_json, brief_json, opened_at, updated_at, revision) "
                "VALUES('s_seq', 'open', 'Hall', '[\"hilda\"]', '{\"marks\":[]}', '2026-01-01', '2026-01-01', 1)"
            )
        pipe = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)
        t = spawn_background_corrector(
            pipe,
            call_id='c_seq',
            story='Хильда встала у окна и улыбнулась слишком широко.',
            player_action='Смотрю на Хильду.',
            place_key='Hall',
            day='1180-06-05',
            present_actors=['hilda'],
            run_corrector=True,
            run_auto_director=True,
        )
        t.join(timeout=5)
        self.assertEqual(order, ['corrector', 'director'])
        row = self.db.execute("SELECT brief_json FROM scene_sessions WHERE id='s_seq'").fetchone()
        brief = json.loads(row[0])
        self.assertEqual(brief['scene_tension'], 'Хильда что-то недоговаривает')
        self.assertTrue(brief['director_meta']['auto_mode'])
        self.assertEqual(len(brief['beats']), 2)

    def test_corrector_also_completed_out_of_order_and_resolve(self):
        brief = {
            'beats': [
                {'id': 'b1', 'text': 'Назвать границу риска', 'completion': 'Граница названа', 'status': 'now', 'pinned': False},
                {'id': 'b2', 'text': 'Решить про охрану Моники', 'completion': 'Решение принято', 'status': 'next', 'pinned': False},
                {'id': 'b3', 'text': 'Не должно закрыться по кривой цитате', 'completion': 'Что-то', 'status': 'next', 'pinned': False},
            ],
            'marks': [],
        }
        story = 'Айден ушёл от ответа шуткой и полез в окно. Эдельгард распорядилась выставить стражу у двери Моники.'
        updated = apply_corrector_mark(
            brief,
            call_id='c_also_1',
            story=story,
            place_key='Hall',
            day='1180-06-05',
            present_actors=['edelgard'],
            raw_output={
                'beat_progress': {
                    'beat_id': 'b1',
                    'status': 'skipped',
                    'reason': 'Айден ушёл от вопроса шуткой и покинул комнату',
                    'quote': 'Айден ушёл от ответа шуткой',
                },
                'also_completed': [
                    {
                        'beat_id': 'b2',
                        'status': 'done',
                        'reason': 'Охрана Моники назначена раньше очереди',
                        'quote': 'распорядилась выставить стражу у двери Моники',
                    },
                    {
                        'beat_id': 'b3',
                        'status': 'done',
                        'reason': 'Фальшивая цитата',
                        'quote': 'несуществующая цитата в тексте',
                    },
                ],
                'resolution': {'ended': True, 'note': 'Не конец, b3 ещё открыт', 'quote': 'полез в окно'},
            },
        )
        statuses = {b['id']: b['status'] for b in updated['beats']}
        self.assertEqual(statuses['b1'], 'skipped')
        self.assertEqual(statuses['b2'], 'done')
        self.assertEqual(statuses['b3'], 'now')  # promoted after b1 & b2 closed
        self.assertEqual(updated['marks'][-1]['also_closed'], ['b2'])
        self.assertFalse(updated.get('resolved', False))

        # plan_locked ignores also_completed
        locked = apply_corrector_mark(
            {'beats': [
                {'id': 'b1', 'text': 'Шаг 1', 'status': 'now'},
                {'id': 'b2', 'text': 'Шаг 2', 'status': 'next'},
            ], 'marks': []},
            call_id='c_also_lock',
            story=story,
            place_key='Hall',
            day='1180-06-05',
            present_actors=['edelgard'],
            plan_locked=True,
            raw_output={
                'also_completed': [{
                    'beat_id': 'b2',
                    'status': 'done',
                    'quote': 'распорядилась выставить стражу у двери Моники',
                }],
            },
        )
        self.assertEqual(locked['marks'][-1]['also_closed'], [])
        self.assertEqual(locked['beats'][1]['status'], 'next')

        # Closing all remaining open beats via skipped + also_completed allows resolved=True
        brief_all = {
            'beats': [
                {'id': 'x1', 'text': 'Вопрос', 'status': 'now'},
                {'id': 'x2', 'text': 'Охрана', 'status': 'next'},
            ],
            'marks': [],
        }
        closed = apply_corrector_mark(
            brief_all,
            call_id='c_also_res',
            story=story,
            place_key='Hall',
            day='1180-06-05',
            present_actors=['edelgard'],
            raw_output={
                'beat_progress': {'beat_id': 'x1', 'status': 'skipped', 'quote': 'Айден ушёл от ответа шуткой'},
                'also_completed': [{'beat_id': 'x2', 'status': 'done', 'quote': 'распорядилась выставить стражу у двери Моники'}],
                'resolution': {'ended': True, 'note': 'Сцена завершена', 'quote': 'полез в окно'},
            },
        )
        self.assertTrue(closed.get('resolved'))

    def test_corrector_llm_prompt_and_length_finish_reason_error(self):
        from connector_neon.director.corrector import run_scene_corrector_llm

        captured = {}

        def fake_llm_length(role, route, body):
            captured['sys'] = body['messages'][0]['content']
            return {
                'choices': [{
                    'finish_reason': 'length',
                    'message': {'role': 'assistant', 'content': None, 'reasoning': 'thinking forever'},
                }],
            }

        pipe = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm_length)
        with self.assertRaises(ValueError) as ctx:
            run_scene_corrector_llm(
                pipe,
                brief={'beats': [{'id': 'b1', 'text': 'Шаг', 'status': 'now'}]},
                story='Айден ушёл в окно.',
                player_action='Ухожу.',
                present_actors=['edelgard'],
            )
        msg = str(ctx.exception)
        self.assertIn('лимит токенов', msg)
        self.assertIn('reasoning', msg)
        self.assertIn('also_completed', captured['sys'])
        self.assertIn('ушли от вопроса', captured['sys'])
        self.assertIn('Отвечай коротко и без затянутых рассуждений', captured['sys'])

    def test_auto_director_in_flight_guard(self):
        import threading
        from connector_neon.director.scene_director import is_auto_director_running

        started = threading.Event()
        release = threading.Event()
        calls = []

        def fake_llm(role, route, body):
            calls.append(role)
            if role == 'director':
                started.set()
                release.wait(timeout=5)
                content = json.dumps({
                    'theme': 'Тест дедупликации',
                    'rationale': 'Проверка in-flight.',
                    'beats': [
                        {'text': 'Бит 1', 'completion': 'Готово 1', 'focus': ['hilda']},
                        {'text': 'Бит 2', 'completion': 'Готово 2', 'focus': ['hilda']},
                    ],
                }, ensure_ascii=False)
                return {'choices': [{'message': {'role': 'assistant', 'content': content}}]}
            return {'choices': [{'message': {'role': 'assistant', 'content': '{}'}}]}

        pipe = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)
        place = 'InFlightRoom'
        self.assertFalse(is_auto_director_running(place))

        t1 = threading.Thread(target=lambda: maybe_run_auto_director(pipe, place_key=place, present_actors=['hilda']))
        t1.start()
        self.assertTrue(started.wait(timeout=3))
        self.assertTrue(is_auto_director_running(place))

        # Second concurrent call while first is in flight must skip immediately without calling LLM
        self.assertIsNone(maybe_run_auto_director(pipe, place_key=place, present_actors=['hilda']))
        release.set()
        t1.join(timeout=5)

        self.assertFalse(is_auto_director_running(place))
        self.assertEqual(calls, ['director'])

    def test_director_tone_respect_and_corrector_anti_loop_prompts(self):
        from connector_neon.director.corrector import run_scene_corrector_llm

        body_auto = _director_body({'auto_mode': True, 'present': []})
        sys_auto = body_auto['messages'][0]['content']
        self.assertIn('РЕЖИМ ФОНОВОГО АВТО-РЕЖИССЁРА', sys_auto)
        self.assertIn('NPC↔NPC', sys_auto)
        self.assertIn('conflicts', sys_auto)
        self.assertIn('если в сцене 1 NPC', sys_auto)
        self.assertIn('НЕ выдумывай искусственных ссор', sys_auto)
        self.assertIn('time_of_day', sys_auto)
        self.assertIn('не гони героев спать', sys_auto)

        captured = {}

        def fake_corr(role, route, body):
            captured['sys'] = body['messages'][0]['content']
            return {'choices': [{'message': {'role': 'assistant', 'content': '{}'}}]}

        pipe = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_corr)
        run_scene_corrector_llm(
            pipe,
            brief={'beats': [{'id': 'b1', 'text': 'Шаг', 'status': 'now'}]},
            story='Айден рассмеялся.',
            player_action='Обнимаю.',
            present_actors=['byleth'],
        )
        self.assertIn('явно сменил эмоциональный тон', captured['sys'])
        self.assertIn('НЕ переноси исчерпанный бытовой предлог', captured['sys'])
        self.assertIn('ОБНОВЛЁННЫЙ настрой NPC', captured['sys'])

    def test_scene_packet_soft_auto_plan_and_theme_expiry(self):
        from connector_neon.director.ensemble import DynamicEnsemble

        pkt_auto = ScenePacket(
            scene_id='s1',
            place_key='Quarters',
            present_actors=['byleth', 'eiri'],
            scene_tags=[],
            brief='Возвращение',
            auto_director_plan=True,
            current_beat={'text': 'Эйри заваривает чай', 'completion': 'Чай заварен'},
        )
        rendered_auto = pkt_auto.render_prompt_block('Айден')
        self.assertIn('факультативно', rendered_auto)
        self.assertIn('НЕ продавливай шаг', rendered_auto)
        self.assertIn('пересматривать решения и отступать', rendered_auto)

        pkt_manual = ScenePacket(
            scene_id='s2',
            place_key='Quarters',
            present_actors=['byleth', 'eiri'],
            scene_tags=[],
            brief='Важная сцена',
            auto_director_plan=False,
            current_beat={'text': 'Байлет передаёт письмо', 'completion': 'Письмо передано'},
        )
        rendered_manual = pkt_manual.render_prompt_block('Айден')
        self.assertIn('Текущий шаг сцены (now — веди сцену к этому', rendered_manual)
        self.assertNotIn('факультативно', rendered_manual)

        # DynamicEnsemble.build_packet clears `brief` when an auto_mode plan has all beats closed
        ens = DynamicEnsemble(self.db, self.campaign)
        exhausted_brief = {
            'summary': 'мелкая домашняя стычка',
            'director_meta': {'auto_mode': True},
            'beats': [{'id': 'b1', 'text': 'Поспорить о сне', 'status': 'done'}],
            'marks': [],
        }
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO scene_sessions(id, status, place_key, roster_json, brief_json, opened_at, updated_at, revision) "
                "VALUES('s_auto_done', 'open', 'Quarters', '[\"byleth\",\"eiri\"]', ?, '2026-01-01', '2026-01-01', 1)",
                (json.dumps(exhausted_brief, ensure_ascii=False),),
            )
        p_exhausted = ens.build_packet(
            state={}, cards={}, place_key='Quarters',
            native_names=('byleth', 'eiri'), player_action='Обнимаю.',
            history=[], current_day='1180-06-02', turn_seq=10,
        )
        self.assertTrue(p_exhausted.auto_director_plan)
        self.assertEqual(p_exhausted.brief, '')

        # Manual plan with all beats closed keeps `brief`
        manual_brief = {
            'summary': 'важный итог ручной сцены',
            'director_meta': {'auto_mode': False},
            'beats': [{'id': 'b1', 'text': 'Шаг', 'status': 'done'}],
            'marks': [],
        }
        with transaction(self.db):
            self.db.execute(
                "UPDATE scene_sessions SET brief_json=? WHERE id='s_auto_done'",
                (json.dumps(manual_brief, ensure_ascii=False),),
            )
        p_manual = ens.build_packet(
            state={}, cards={}, place_key='Quarters',
            native_names=('byleth', 'eiri'), player_action='Слушаю.',
            history=[], current_day='1180-06-02', turn_seq=11,
        )
        self.assertFalse(p_manual.auto_director_plan)
        self.assertEqual(p_manual.brief, 'важный итог ручной сцены')

    def test_time_of_day_hint_and_prompt_calendar(self):
        from connector_neon.assemble.prompt_v2 import PromptV2
        from connector_neon.world.calendar import clock_summary, time_of_day_hint

        self.assertIn('поздний вечер / сумерки', time_of_day_hint('1180-06-02', '21:19'))
        self.assertIn('НЕ глубокая ночь', time_of_day_hint('1180-06-02', '21:19'))
        self.assertIn('поздний вечер (уже темно', time_of_day_hint('1180-12-10', '21:19'))
        self.assertIn('глубокая ночь', time_of_day_hint('1180-06-02', '02:30'))
        self.assertIn('полдень', time_of_day_hint('1180-06-02', '13:00'))
        self.assertIn('ранний рассвет', time_of_day_hint('1180-06-02', '05:00'))
        self.assertIn('предрассветная ночь', time_of_day_hint('1180-12-10', '05:00'))
        self.assertIn('ранние зимние сумерки', time_of_day_hint('1180-12-10', '16:45'))
        self.assertEqual(time_of_day_hint('1180-06-02', ''), '')

        clk = clock_summary('1180-06-02 21:19:00', self.campaign.calendar)
        self.assertEqual(clk['time'], '21:19')
        self.assertIn('поздний вечер / сумерки', clk['time_of_day'])

        pkt = ScenePacket(
            scene_id='s_t', place_key='Plats', present_actors=['byleth'],
            scene_tags=[], brief='',
        )
        pv2 = PromptV2(self.campaign)
        assembled = pv2.build(
            state={}, cards={}, events=[], packet=pkt,
            player_action='Стою на плацу.', history=[],
            current_day='1180-06-02', current_clock='1180-06-02 21:19:00',
        )
        self.assertIn('поздний вечер / сумерки', assembled.turn_block)
        self.assertIn('НЕ глубокая ночь', assembled.turn_block)


if __name__ == '__main__':
    unittest.main()
