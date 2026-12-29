"""Stage 5 & 6 tests: Two-step scene review (with Monica conflict + hook suppression + belief provenance) and /panel API."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.request

from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline, start_server
from connector_neon.memory import CampaignView, active_commit, normalize_hook, write_commit
from connector_neon.panel import PanelApi
from connector_neon.review import TwoStepReview
from connector_neon.store import open_store


class ReviewAndPanelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = open_store(Path(self.tmp.name) / 'neon.sqlite3', create=True, shared=True)
        camp_dir = Path(self.tmp.name) / 'camp'
        camp_dir.mkdir()
        (camp_dir / 'campaign.json').write_text(
            '{"id": "fodlan", "title": "Fodlan", "protagonist": {"id": "aiden", "name": "Айден"}}',
            encoding='utf-8',
        )
        self.campaign = load_campaign(camp_dir)
        self.presets = PresetStore(Path(self.tmp.name) / 'presets.json')

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_two_step_review_suppresses_hook_and_preserves_belief_provenance(self):
        step_calls = []

        def fake_llm(role, route, body):
            step_calls.append(len(step_calls) + 1)
            if len(step_calls) == 1:
                content = json.dumps({
                    'episodes': [{
                        'text': 'Айден резко осадил Монику за пренебрежительный тон.',
                        'known_by': ['aiden', 'monica'],
                        'visibility': 'restricted',
                        'important': True,
                        'date': '1180-06-12',
                    }],
                    'conflicts': [{
                        'actor_id': 'monica',
                        'summary': 'Ссора из-за пренебрежительного тона',
                        'evidence': 'Подумай над своим поведением.',
                    }],
                    'hook_updates': [{
                        'hook_id': 'monica_tea',
                        'action': 'resolve',
                        'reason': 'Чаепитие уже состоялось и закончилось ссорой',
                    }],
                    'recap': 'Напряжённый разговор с Моникой.',
                }, ensure_ascii=False)
            else:
                content = json.dumps({
                    'belief_updates': [{
                        'actor_id': 'monica',
                        'belief_id': 'bel_tone',
                        'text': 'Айден не терпит пренебрежительного тона.',
                        'belief_kind': 'relation',
                        'evidence': 'Подумай над своим поведением.',
                        'change_reason': 'Утренняя ссора',
                        'available_from': '1180-06-12',
                    }],
                    'sheet_updates': [{'actor_id': 'monica', 'relationship': 'Обижена и насторожена'}],
                    'commitments': [],
                    'rumors': [{'id': 'r_campus', 'text': 'В академии обсуждают визит рыцарей.'}],
                    'new_hooks': [],
                }, ensure_ascii=False)
            return {'choices': [{'message': {'role': 'assistant', 'content': content}}]}

        pipeline = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)
        write_commit(
            self.db,
            pipeline.tree,
            lambda s: s['hooks'].update({'monica_tea': normalize_hook('monica_tea', {'actor_id': 'monica', 'title': 'Чай и мёд', 'text': 'Позвать на чай'})}),
            lock=pipeline.db_lock,
        )

        review = TwoStepReview(pipeline)
        draft = review.run_review(source_snapshot={
            'commit_id': active_commit(self.db),
            'protagonist': {'id': 'aiden', 'name': 'Айден'},
            'turns': [{'call_id': 'call_42', 'seq': 42, 'place_key': 'Hall', 'story': 'Подумай над своим поведением.'}],
            'active_hooks': [{'id': 'monica_tea', 'actor_id': 'monica', 'title': 'Чай и мёд'}],
        })
        new_cid = review.accept_job(draft['job_id'])

        view = CampaignView(self.db, pipeline.tree)
        state = view.state(new_cid)
        # 1. Monica's tea hook is permanently resolved
        self.assertEqual(state['hooks']['monica_tea']['status'], 'resolved')
        # 2. Belief provenance is 100% preserved!
        bel = state['beliefs']['monica']['bel_tone']
        self.assertEqual(bel['available_from'], '1180-06-12')
        self.assertEqual(bel['origin'], 'scene_review_step2')
        self.assertEqual(bel['source_calls'], ['call_42'])
        self.assertEqual(bel['job_id'], draft['job_id'])
        # 3. Conflict belief also recorded
        self.assertIn(f"conflict_{draft['job_id']}", state['beliefs']['monica'])
        # 4. Episode stored in relational table
        events = view.events(new_cid)
        self.assertEqual(len(events), 1)
        self.assertIn('осадил Монику', events[0]['text'])

    def test_panel_http_endpoints(self):
        pipeline = TurnPipeline(self.db, self.campaign, self.presets)
        review = TwoStepReview(pipeline)
        panel = PanelApi(pipeline, review, backups_dir=Path(self.tmp.name) / 'backups')
        server = start_server(pipeline, panel, host='127.0.0.1', port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/panel', timeout=5) as r:
                html = r.read().decode('utf-8')
            self.assertIn('Connector Neon', html)

            with urllib.request.urlopen(f'http://127.0.0.1:{port}/panel/api/state', timeout=5) as r:
                state = json.loads(r.read().decode('utf-8'))
            self.assertEqual(state['service'], 'connector_neon')
            self.assertEqual(state['active_commit'], 1)

            with urllib.request.urlopen(f'http://127.0.0.1:{port}/panel/api/memory/hooks', timeout=5) as r:
                hooks_resp = json.loads(r.read().decode('utf-8'))
            self.assertIn('hooks', hooks_resp)

            # Test granular CRUD endpoints used by the human-friendly UI
            def post_json(path, data):
                req = urllib.request.Request(
                    f'http://127.0.0.1:{port}{path}',
                    data=json.dumps(data, ensure_ascii=False).encode('utf-8'),
                    headers={'Content-Type': 'application/json'},
                    method='POST',
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return json.loads(resp.read().decode('utf-8'))

            self.assertEqual(post_json('/panel/api/character/save', {'id': 'monica', 'name': 'Моника', 'summary': 'Студентка'})['status'], 'saved')
            self.assertEqual(post_json('/panel/api/belief/save', {'actor_id': 'monica', 'text': 'Помнит утренний спор', 'available_from': '1180-06-12'})['status'], 'saved')
            self.assertEqual(post_json('/panel/api/hook/save', {'actor_id': 'monica', 'title': 'Тренировка', 'text': 'Позвать на спарринг'})['status'], 'saved')
            self.assertEqual(post_json('/panel/api/presets/upsert', {'name': 'or_ds', 'transport': 'http_api', 'model': 'deepseek/deepseek-v3.2', 'base_url': 'https://openrouter.ai/api/v1/chat/completions'})['status'], 'saved')

            with urllib.request.urlopen(f'http://127.0.0.1:{port}/panel/api/characters/catalog', timeout=5) as r:
                cat = json.loads(r.read().decode('utf-8'))
            mon = next(c for c in cat['characters'] if c['id'] == 'monica')
            self.assertEqual(mon['name'], 'Моника')
            self.assertEqual(len(mon['beliefs']), 1)
            self.assertEqual(len(mon['hooks']), 1)

            # Block 6 endpoints: scene corrections, review turns/audit, live-scene meta, living-world, dispatcher, 10-role presets
            self.assertNotIn('__CAMPAIGN_TITLE__', html)
            self.assertIn('charPickerHtml', html)
            self.assertIn('renderDispatcherView', html)

            self.assertEqual(
                post_json('/panel/api/scene/corrections', {'place_key': 'Плац', 'added': ['felix'], 'removed': ['monica']})['status'],
                'saved',
            )
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/panel/api/state', timeout=5) as r:
                ov = json.loads(r.read().decode('utf-8'))
            self.assertIn('roster_info', ov)
            self.assertEqual(post_json('/panel/api/scene/reset', {})['status'], 'reset')

            self.assertEqual(post_json('/panel/api/live-scene/meta', {'theme': 'Спарринг', 'desired_beats': 5, 'narrator_note': 'Спокойно'})['status'], 'saved')
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/panel/api/live-scene', timeout=5) as r:
                ls = json.loads(r.read().decode('utf-8'))
            self.assertEqual(ls['theme'], 'Спарринг')
            self.assertEqual(ls['desired_beats'], 5)
            self.assertEqual(post_json('/panel/api/live-scene/close', {})['status'], 'closed')

            self.assertEqual(post_json('/panel/api/bond/save', {'actor_a': 'felix', 'actor_b': 'catherine', 'summary': 'Спарринг-партнёры'})['status'], 'saved')
            self.assertEqual(post_json('/panel/api/reputation/save', {'title': 'Рыцари', 'standing': 'уважение', 'text': 'Надёжный боец'})['status'], 'saved')
            self.assertEqual(post_json('/panel/api/life/save', {'actor_id': 'felix', 'current_focus': 'Оттачивает стойку'})['status'], 'saved')

            with urllib.request.urlopen(f'http://127.0.0.1:{port}/panel/api/living-world', timeout=5) as r:
                lw = json.loads(r.read().decode('utf-8'))
            self.assertEqual(len(lw['bonds']), 1)
            self.assertEqual(len(lw['reputation']), 1)
            self.assertEqual(len(lw['lives']), 1)

            with urllib.request.urlopen(f'http://127.0.0.1:{port}/panel/api/review/turns', timeout=5) as r:
                self.assertIn('turns', json.loads(r.read().decode('utf-8')))
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/panel/api/review/audit', timeout=5) as r:
                self.assertIn('total_issues', json.loads(r.read().decode('utf-8')))
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/panel/api/dispatcher', timeout=5) as r:
                disp = json.loads(r.read().decode('utf-8'))
                self.assertIn('totals', disp)
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/panel/api/presets', timeout=5) as r:
                pr = json.loads(r.read().decode('utf-8'))
                self.assertIn('turn_timeout', pr)
                self.assertIn('selector_mode', pr)
        finally:
            server.shutdown()
            server.server_close()

    def test_scene_review_v2_chunking_no_truncation_lives_bonds_facts(self):
        from connector_neon.review.two_step import split_turns_into_chunks

        # 1. Verify chunk splitting: 4 dining-hall turns + 18 classroom turns -> 3 chunks (4, 15, 3)
        turns = [
            {'call_id': f'c_d{i}', 'seq': i, 'place_key': 'Столовая', 'game_date': '1180-06-01', 'story': f'Завтрак {i}'}
            for i in range(1, 5)
        ] + [
            {'call_id': f'c_l{i}', 'seq': 10 + i, 'place_key': 'Класс', 'game_date': '1180-06-01', 'story': f'Лекция {i}'}
            for i in range(1, 19)
        ]
        chunks = split_turns_into_chunks(turns, max_chunk_turns=15)
        self.assertEqual([len(c['turns']) for c in chunks], [4, 15, 3])
        self.assertEqual(chunks[0]['place_key'], 'Столовая')
        self.assertEqual(chunks[1]['place_key'], 'Класс')

        # 2. Verify full relationship (no 700-char truncation!), existing_beliefs/lives/goals, selective accept
        long_rel = ('История доверия и совместных тренировок. ' * 28).strip() + ' ФИНАЛЬНАЯ_ФРАЗА_БЕЗ_ОБРЕЗКИ.'
        self.assertGreater(len(long_rel), 1000)

        captured = {'step1_calls': 0, 'step2_payload': None}

        def fake_llm(role, route, body):
            sys_txt = body['messages'][0]['content']
            user_obj = json.loads(body['messages'][1]['content'])
            if 'Шаг 1 из 2' in sys_txt:
                captured['step1_calls'] += 1
                pk = user_obj.get('place_key') or ''
                return {'choices': [{'message': {'role': 'assistant', 'content': json.dumps({
                    'episodes': [{'text': f'Эпизод в {pk} (#{captured["step1_calls"]})', 'known_by': ['ferdinand', 'monica'], 'visibility': 'restricted', 'important': False, 'date': '1180-06-01'}],
                    'participant_notes': [{'actor_id': 'ferdinand', 'highlights': 'Защищал честь дома и задумался о клятвах'}, {'actor_id': 'monica', 'highlights': 'Осадила Фердинанда фактом о компенсации'}],
                    'conflicts': [], 'hook_updates': [], 'recap': f'Итог {pk}.',
                }, ensure_ascii=False)}}]}
            captured['step2_payload'] = user_obj
            return {'choices': [{'message': {'role': 'assistant', 'content': json.dumps({
                'belief_updates': [{'action': 'update', 'actor_id': 'ferdinand', 'belief_id': 'b_duty', 'text': 'Долг требует проверки источников, а не слепой веры', 'belief_kind': 'belief', 'evidence': 'Спор на лекции'}],
                'relationship_updates': [{'actor_id': 'ferdinand', 'why_changed': 'Личный разговор о долге после лекции', 'relationship': long_rel + ' После лекции стал ценить честность Айдена ещё сильнее.'}],
                'life_updates': [{'actor_id': 'ferdinand', 'now': 'Изучает архивы дома Эгир и происхождение фамильных клятв', 'next': 'Сверить записи с Хьюбертом', 'why': 'После лекции'}],
                'goal_updates': [{'actor_id': 'ferdinand', 'why_changed': 'Тест отдельной галочки цели', 'current_goal': 'Новая долгосрочная цель'}],
                'bond_updates': [
                    {'actor_a': 'monica', 'actor_b': 'ferdinand', 'tone': 'tense', 'summary': 'Моника жёстко прибила аргумент Фердинанда фактом о компенсации'},
                    {'actor_a': 'aiden', 'actor_b': 'ferdinand', 'tone': 'warm', 'summary': 'Должно отфильтроваться — протагонист!'},
                ],
                'protagonist_facts': [{'id': 'pc_hymn', 'title': 'Знает староадрестийский гимн', 'truth': 'Айден исполнил имперский оригинал гимна Сейрос', 'known_by': ['ferdinand', 'monica'], 'version_text': 'Слух о запрещённой песне', 'heard_by': ['monica']}],
                'commitments': [],
                'rumors': [],
                'new_hooks': [
                    {'id': 'hk_ferd', 'actor_id': 'ferdinand', 'target_ids': ['aiden'], 'title': 'Архив Эгиров', 'text': 'Хочет обсудить найденную грамоту'},
                    {'id': 'hk_bad_pc', 'actor_id': 'aiden', 'title': 'Тайное общество', 'text': 'Должно отфильтроваться — протагонист!'},
                ],
            }, ensure_ascii=False)}}]}

        pipeline = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)

        def seed(st: dict):
            st['characters']['sheets']['ferdinand'] = {
                'name': 'Фердинанд',
                'current_goal': 'Старая цель: стать достойным наследником Эгира',
                'relationships': {'aiden': {'text': long_rel}},
            }
            st['beliefs']['ferdinand'] = {'b_duty': {'text': 'Долг дворянина незыблем', 'status': 'active'}}
            st['world_state']['lives']['ferdinand'] = {'actor_id': 'ferdinand', 'now': 'Старый фокус'}

        write_commit(self.db, pipeline.tree, seed, origin='test:seed_v2', lock=pipeline.db_lock)

        review = TwoStepReview(pipeline)
        draft = review.run_review(source_snapshot={
            'commit_id': active_commit(self.db),
            'current_date': '1180-06-01',
            'protagonist': {'id': 'aiden', 'name': 'Айден'},
            'turns': turns,
            'active_hooks': [],
        })
        self.assertEqual(captured['step1_calls'], 3)
        self.assertEqual(len(draft['step1']['episodes']), 3)
        # Step 2 MUST receive full untruncated relationship + existing beliefs/goals/lives
        s2p = captured['step2_payload']
        self.assertIn('ФИНАЛЬНАЯ_ФРАЗА_БЕЗ_ОБРЕЗКИ.', s2p['existing_relationships']['ferdinand'])
        self.assertEqual(s2p['existing_goals']['ferdinand'], 'Старая цель: стать достойным наследником Эгира')
        self.assertTrue(any(b['id'] == 'b_duty' for b in s2p['existing_beliefs']['ferdinand']))
        self.assertEqual(s2p['existing_lives']['ferdinand']['now'], 'Старый фокус')
        # Protagonist hooks & protagonist bonds MUST be stripped out cleanly
        self.assertEqual(len(draft['step2']['new_hooks']), 1)
        self.assertEqual(len(draft['step2']['bond_updates']), 1)

        # Selective accept: accept relationship & life & bond & fact & hook, REJECT goal_updates!
        new_cid = review.accept_job(draft['job_id'], selected={'goal_updates': []})
        view = CampaignView(self.db, pipeline.tree)
        st_after = view.state(new_cid)
        # Relationship updated WITHOUT truncation; old goal preserved because goal_updates was unchecked!
        self.assertIn('ФИНАЛЬНАЯ_ФРАЗА_БЕЗ_ОБРЕЗКИ.', st_after['characters']['sheets']['ferdinand']['relationships']['aiden']['text'])
        self.assertEqual(st_after['characters']['sheets']['ferdinand']['current_goal'], 'Старая цель: стать достойным наследником Эгира')
        # Life updated with history preserved
        self.assertIn('архивы дома Эгир', st_after['world_state']['lives']['ferdinand']['now'])
        self.assertEqual(st_after['world_state']['lives']['ferdinand']['history'][-1]['now'], 'Старый фокус')
        # Bond and protagonist fact saved
        self.assertTrue(any(b['actor_a'] == 'monica' and b['actor_b'] == 'ferdinand' for b in st_after['characters']['bonds'].values()))
        self.assertIn('pc_hymn', st_after['knowledge']['items'])
        self.assertEqual(len(st_after['knowledge']['items']['pc_hymn']['versions']), 1)

    def test_step2_incremental_relationship_addition_blocks_npc_bleed_and_dedups(self):
        long_rel = ('Фердинанд уважает Айдена и ценит спарринги. ' * 12).strip() + ' ХВОСТ_ИСТОРИИ.'

        def fake_llm(role, route, body):
            sys_txt = body['messages'][0]['content']
            if 'Шаг 1 из 2' in sys_txt:
                return {'choices': [{'message': {'role': 'assistant', 'content': json.dumps({
                    'episodes': [{'text': 'Тактическая игра в классе', 'known_by': ['ferdinand', 'hubert'], 'visibility': 'public', 'important': False, 'date': '1180-06-01'}],
                    'participant_notes': [{'actor_id': 'ferdinand', 'highlights': 'Принял командование'}],
                    'conflicts': [], 'hook_updates': [], 'recap': 'Игра.',
                }, ensure_ascii=False)}}]}
            return {'choices': [{'message': {'role': 'assistant', 'content': json.dumps({
                'belief_updates': [],
                'relationship_updates': [
                    {
                        'actor_id': 'ferdinand',
                        'why_changed': 'Хьюберт публично признал логику командования Фердинанда',
                        'relationship': 'Хьюберт оценивает Фердинанда не по громкости речей, а по делу.',
                    },
                    {
                        'actor_id': 'ferdinand',
                        'why_changed': 'Айден дал ему настоящий опыт лидерства через игру',
                        'addition': 'После тактической игры Фердинанд ещё глубже доверяет педагогическим методам Айдена.',
                    },
                    {
                        'actor_id': 'ferdinand',
                        'why_changed': 'Убедился в глубине исторических знаний Айдена',
                        'addition': 'Видит в Айдене проводника в вопросах долга и командования.',
                    },
                ],
                'life_updates': [
                    {'actor_id': 'ferdinand', 'now': 'Первое дело'},
                    {'actor_id': 'ferdinand', 'now': 'Итоговое дело'},
                ],
                'goal_updates': [
                    {'actor_id': 'hubert', 'why_changed': 'Поручение', 'current_goal': 'Выполнить заказ кофе сегодня вечером'},
                ],
                'bond_updates': [
                    {'actor_a': 'ferdinand', 'actor_b': 'hubert', 'tone': 'neutral', 'summary': 'Деловое признание'},
                ],
                'protagonist_facts': [],
                'commitments': [],
                'rumors': [],
                'new_hooks': [],
            }, ensure_ascii=False)}}]}

        pipeline = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)

        def seed(st: dict):
            st['characters']['sheets']['ferdinand'] = {
                'name': 'Фердинанд',
                'relationships': {'aiden': {'text': long_rel}},
            }
            st['characters']['sheets']['hubert'] = {'name': 'Хьюберт'}

        write_commit(self.db, pipeline.tree, seed, origin='test:seed_inc', lock=pipeline.db_lock)

        review = TwoStepReview(pipeline)
        draft = review.run_review(source_snapshot={
            'commit_id': active_commit(self.db),
            'current_date': '1180-06-01',
            'protagonist': {'id': 'aiden', 'name': 'Айден'},
            'turns': [{'call_id': 'c1', 'seq': 1, 'place_key': 'Класс', 'game_date': '1180-06-01', 'story': 'Игра'}],
            'active_hooks': [],
        })
        rels = draft['step2']['relationship_updates']
        # 1) Hubert<->Ferdinand bleed filtered out; 2) two valid Aiden additions merged into ONE entry; 3) full history preserved!
        self.assertEqual(len(rels), 1)
        rel_txt = rels[0]['relationship']
        self.assertIn('ХВОСТ_ИСТОРИИ.', rel_txt)
        self.assertIn('педагогическим методам Айдена', rel_txt)
        self.assertIn('вопросах долга и командования', rel_txt)
        self.assertNotIn('Хьюберт оценивает', rel_txt)
        # Deduplicated life_updates
        self.assertEqual(len(draft['step2']['life_updates']), 1)
        self.assertEqual(draft['step2']['life_updates'][0]['now'], 'Итоговое дело')
        # Short-term errand in goal_updates flagged with warning
        self.assertEqual(len(draft['step2']['goal_updates']), 1)
        self.assertIn('краткосрочное', draft['step2']['goal_updates'][0].get('warning', ''))

        # Event-log date in relationship_updates flagged with warning
        from connector_neon.review.two_step import _looks_like_event_log_rel
        self.assertTrue(_looks_like_event_log_rel('1 июня Айден попросил его заказать кофе.'))
        self.assertFalse(_looks_like_event_log_rel('Стал больше доверять Айдену и уважать его прямоту.'))


if __name__ == '__main__':
    unittest.main()
