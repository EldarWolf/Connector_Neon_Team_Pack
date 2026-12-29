"""Block 3 tests: LLM Scene Director + automatic Corrector updating beats & 2-layer npc_state."""
import json
from pathlib import Path
import tempfile
import unittest

from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.director.npc_state import replay_npc_states
from connector_neon.director.scene_director import run_corrector_for_turn, run_scene_director
from connector_neon.store import open_store


class Block3DirectorCorrectorTest(unittest.TestCase):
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

    def test_scene_director_and_corrector_update_beats_and_npc_state(self):
        def fake_llm(role, route, body):
            if role == 'director':
                content = json.dumps({
                    'theme': 'Разбор ошибок после спарринга',
                    'rationale': 'Феликс злится на себя, Катрин наблюдает со стороны.',
                    'beats': [
                        {'text': 'Феликс признаёт ошибку на пятой минуте', 'completion': 'Феликс вслух говорит про плечо', 'focus': ['felix']},
                        {'text': 'Катрин предлагает короткий контрольный спарринг', 'completion': 'Катрин берёт тренировочный клинок', 'focus': ['catherine']},
                    ],
                    'participants': [{'actor_id': 'felix', 'entry_prep': 'Убирает пот со лба', 'arrives_later': False}],
                }, ensure_ascii=False)
            elif role == 'corrector':
                content = json.dumps({
                    'summary': 'Феликс признал ошибку, Катрин скрестила руки у стойки.',
                    'beat_progress': {'status': 'done', 'quote': 'я увидел про плечо уже после'},
                    'npc_state': {
                        'felix': {
                            'position': 'посреди плаца',
                            'clothing': 'тренировочная туника',
                            'condition': 'тяжело дышит, сосредоточен',
                            'activity': 'разминает запястье',
                            'quote': 'Феликс разминает запястье посреди плаца',
                        },
                        'catherine': {
                            'position': 'у стойки с оружием',
                            'activity': 'наблюдает молча',
                            'quote': 'Катрин у стойки с оружием наблюдает молча',
                        },
                    },
                }, ensure_ascii=False)
            else:
                content = '{}'
            return {'choices': [{'message': {'role': 'assistant', 'content': content}}]}

        pipe = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)
        res = run_scene_director(
            pipe,
            place_key='Plats',
            present_actors=['catherine', 'felix'],
            author_request='Разобрать технику Феликса',
            desired_beats=2,
        )
        self.assertEqual(res['brief']['theme'], 'Разбор ошибок после спарринга')
        self.assertEqual(len(res['brief']['beats']), 2)
        self.assertEqual(res['brief']['beats'][0]['status'], 'now')

        story = 'Феликс разминает запястье посреди плаца: «Да, я увидел про плечо уже после». Катрин у стойки с оружием наблюдает молча.'
        updated = run_corrector_for_turn(
            pipe,
            call_id='c_100',
            story=story,
            player_action='Пусть гнев толкает ноги.',
            place_key='Plats',
            day='1180-06-01',
            present_actors=['catherine', 'felix'],
        )
        self.assertEqual(updated['beats'][0]['status'], 'done')
        self.assertEqual(updated['beats'][1]['status'], 'now')
        states = replay_npc_states(updated['marks'], present_actors=['catherine', 'felix'])
        self.assertEqual(states['felix']['position'], 'посреди плаца')
        self.assertEqual(states['felix']['clothing'], 'тренировочная туника')
        self.assertIn('Феликс разминает', states['felix']['quote'])
        self.assertEqual(states['catherine']['position'], 'у стойки с оружием')

    def test_double_json_unwrap_live_beats_prompt_and_no_premature_resolve(self):
        from connector_neon.air.prose import compose_final_reply, extract_writer_output, writer_request_body
        from connector_neon.director.corrector import apply_corrector_mark
        from connector_neon.director.ensemble import ScenePacket

        # 1. Writer accidentally returns full AIR JSON envelope (even fenced) -> must unwrap pure prose!
        raw_writer = '```json\n' + json.dumps({
            'resolution': {'plausibility': 'roll_check', 'final_roll': 67, 'attr_roll_outcome': 'major_success', 'final_roll_outcome': 'major_success'},
            'story': 'Ты срываешься с места, клинки звенят.',
            'api': {'xp_gain': {'reason': 'Спарринг', 'magnitude': 2}},
            'meta': {'time_passed': '10 minutes', 'mentioned_entities': ['Феликс', 'Катрин']},
        }, ensure_ascii=False) + '\n```'
        story, emb = extract_writer_output(raw_writer)
        self.assertEqual(story, 'Ты срываешься с места, клинки звенят.')
        final = compose_final_reply(raw_writer, None, embedded_json=emb)
        self.assertEqual(final['story'], 'Ты срываешься с места, клинки звенят.')
        self.assertEqual(final['resolution']['final_roll_outcome'], 'major_success')
        self.assertEqual(final['meta']['time_passed'], '10 minutes')
        self.assertEqual(final['api']['xp_gain']['magnitude'], 2)

        # 2. Writer prose_mode strips AIR JSON schema instructions from system prompt
        wb = writer_request_body(
            {'messages': [
                {'role': 'system', 'content': 'You receive a JSON request and output a JSON response.\n### Narrative\nGood prose.\n### Output Format\nReturn JSON.'},
                {'role': 'user', 'content': '{}'},
            ]},
            updated_prompt={'player_input': 'test'},
            prose_mode=True,
        )
        self.assertNotIn('### Output Format', wb['messages'][0]['content'])
        self.assertIn('ЗАПРЕЩЕНО возвращать JSON', wb['messages'][0]['content'])

        # 3. Free live scene (active_node=None) MUST still render current_beat, next_beat, narrator_note!
        pkt = ScenePacket(
            scene_id='s1',
            place_key='Plats',
            present_actors=['catherine', 'felix'],
            scene_tags=[],
            brief='Конфликт на тренировке',
            active_node=None,
            current_beat={'text': 'Катрин делает колкое замечание Феликсу', 'completion': 'Феликс реагирует'},
            next_beat={'text': 'Перепалка накаляется'},
            narrator_note='Держи темп острым',
        )
        rendered = pkt.render_prompt_block('Айден')
        self.assertIn('Катрин делает колкое замечание Феликсу', rendered)
        self.assertIn('Перепалка накаляется', rendered)
        self.assertIn('Держи темп острым', rendered)

        # 4. Corrector must NOT mark scene resolved while open beats remain and no departures happened
        brief = {
            'beats': [
                {'id': 'b1', 'text': 'Бит 1', 'status': 'now'},
                {'id': 'b2', 'text': 'Бит 2', 'status': 'next'},
            ],
            'marks': [],
        }
        updated = apply_corrector_mark(
            brief,
            call_id='c1',
            story='Айден остановил клинок у шеи Феликса.',
            place_key='Plats',
            day='1180-06-01',
            raw_output={
                'beat_progress': {'status': 'none', 'quote': ''},
                'resolution': {'ended': True, 'note': 'Спарринг окончен', 'quote': 'Айден остановил клинок у шеи Феликса.'},
            },
        )
        self.assertFalse(updated.get('resolved', False))

    def test_full_air_roll_info_modifiers_and_sent_to_writer_trace(self):
        from connector_neon.air.adjudication import arbiter_request_body, freeze_adjudication

        roll_info = {
            'seed': 57,
            'seed_includes': 'Контроль темпа',
            'attr_breakpoints': [3, 9, 20, 34, 55, 77],
            'skill_breakpoints': [2, 7, 16, 29, 50, 73],
            'coin_flip_direction': 'up',
        }
        # Blind arbiter request MUST NOT expose seed or breakpoints
        arb_req = arbiter_request_body('Спарринг с Феликсом', 'Плац', native_context='Феликс (mod -2)', roll_info=roll_info)
        arb_user = arb_req['messages'][1]['content']
        self.assertNotIn('"seed": 57', arb_user)
        self.assertNotIn('attr_breakpoints', arb_user)
        self.assertIn('Контроль темпа', arb_user)

        frozen = freeze_adjudication(
            {
                'plausibility': 'roll_check',
                'reason': 'Оспариваемый спарринг в предельном темпе',
                'target_entity': 'Феликс',
                'physical_plausibility': 6,
                'physical_plausibility_reason': 'Айден в отличной форме',
                'likelihood_of_success': 4,
                'likelihood_of_success_reason': 'Сильная стойка и контроль',
                'free_form_name': 'Поведение Феликса',
                'free_form': -2,
                'free_form_reason': 'Феликс зол и непредсказуем',
                'stakes': {'success': 'Чистая победа в обмене', 'partial': 'Ничья', 'failure': 'Феликс перехватывает темп'},
            },
            seed_key='k1',
            roll_info=roll_info,
            native_context='Феликс (mod -2)',
        )
        res = frozen.air_resolution()
        # 57 + (-2 target) + 6 + 4 + (-2) = 63 -> attr>=55 (idx 5 major_success), skill>=50 (idx 5 major_success)
        self.assertEqual(res['final_roll'], 63)
        self.assertEqual(res['target_modifier'], -2)
        self.assertEqual(res['physical_plausibility'], 6)
        self.assertEqual(res['physical_plausibility_reason'], 'Айден в отличной форме')
        self.assertEqual(res['likelihood_of_success'], 4)
        self.assertEqual(res['free_form_name'], 'Поведение Феликса')
        self.assertEqual(res['free_form'], -2)
        self.assertEqual(res['attr_roll_outcome'], 'major_success')
        self.assertEqual(res['skill_roll_outcome'], 'major_success')
        self.assertEqual(res['final_roll_outcome'], 'major_success')
        self.assertEqual(frozen.selected_stake, 'Чистая победа в обмене')

    def test_passive_turn_skips_arbiter_and_removes_sentence_cap(self):
        from connector_neon.air import (
            is_passive_generation_instruction,
            passive_turn_adjudication,
            writer_request_body,
        )

        passive_txt = '[Generate the next 5-7 sentences of the story (present tense), in which you remain passive or continue your current action without initiating new ones, while events and other characters naturally progress around you]:'
        prompt = {'context': 'Классная комната', 'generation_instruction': passive_txt}
        self.assertTrue(is_passive_generation_instruction(passive_txt, prompt))
        self.assertFalse(is_passive_generation_instruction('Спрашиваю Феликса про клинок', {'player_input': 'Спрашиваю'}))

        frozen = passive_turn_adjudication()
        self.assertEqual(frozen.plausibility, 'trivial')
        self.assertFalse(frozen.needs_roll)

        orig = {'messages': [{'role': 'system', 'content': 'Sys'}, {'role': 'user', 'content': '{}'}]}
        w_body = writer_request_body(orig, updated_prompt=prompt, adjudication=frozen, prose_mode=True)
        sys_msg = w_body['messages'][0]['content']
        user_msg = json.loads(w_body['messages'][1]['content'])
        self.assertNotIn('5-7 sentences', user_msg['generation_instruction'])
        self.assertIn('2–4 развёрнутых живых абзаца', sys_msg)
        self.assertIn('ПАССИВНЫЙ ХОД', sys_msg)

    def test_story_length_modes_and_style_rules(self):
        from connector_neon.air import clerk_request_body, passive_turn_adjudication, writer_request_body

        orig = {'messages': [{'role': 'system', 'content': 'Sys'}, {'role': 'user', 'content': '{}'}]}
        base_prompt = {
            'story_length': '4-6 sentences',
            'player_input': (
                'Я наблюдаю за разговором за чашкой чая. '
                '(describe the player doing the action, followed by the resulting story; '
                'do not describe the player taking additional actions)'
            ),
            'scenario_context': '[Current location: Класс]',
        }
        # Standard overrides AIR's "4-6 sentences", removes "describe the player doing the action", and adds style rules
        w_std = writer_request_body(orig, updated_prompt=base_prompt, prose_mode=True, story_length_mode='standard')
        u_std = json.loads(w_std['messages'][1]['content'])
        s_std = w_std['messages'][0]['content']
        self.assertIn('2-4 rich paragraphs', u_std['story_length'])
        self.assertNotIn('describe the player doing the action', u_std['player_input'])
        self.assertIn('do NOT repeat, paraphrase', u_std['player_input'])
        self.assertIn('НЕ повторяй, НЕ пересказывай', s_std)
        self.assertIn('цвета глаз', s_std)
        self.assertIn('англицизмов', s_std)

        # Compact sets tight 1-2 paragraphs
        w_cmp = writer_request_body(orig, updated_prompt=base_prompt, prose_mode=True, story_length_mode='compact')
        u_cmp = json.loads(w_cmp['messages'][1]['content'])
        self.assertIn('1-2 crisp paragraphs', u_cmp['story_length'])
        self.assertIn('компактный', w_cmp['messages'][0]['content'])

        # Air preserves AIR's native story_length untouched
        w_air = writer_request_body(orig, updated_prompt=base_prompt, prose_mode=True, story_length_mode='air')
        u_air = json.loads(w_air['messages'][1]['content'])
        self.assertEqual(u_air['story_length'], '4-6 sentences')

        # Clerk demands Russian names in mentioned_entities
        c_body = clerk_request_body('Фердинанд посмотрел на карту.', adjudication=passive_turn_adjudication())
        self.assertIn('СТРОГО на русском языке', c_body['messages'][0]['content'])

    def test_director_and_corrector_receive_active_story_node_for_matching_cast(self):
        from connector_neon.director.ensemble import ScenePacket
        from connector_neon.director.scene_director import pick_active_story_node
        from connector_neon.memory import write_commit
        from connector_neon.story.model import ensure_story_graph

        long_premise = (
            'Теперь Марианна ищет Айдена наедине не из-за дневного происшествия, а ради обещанного им разговора о семьдесят пятом годе. '
            'Она помнит, что он назвал эту тему болезненной и всё же сказал, что готов услышать её. '
            'Она не хочет вытягивать исповедь: ей важно понять, может ли он спорить о прошлом и о собственных решениях, '
            'оставаясь рядом, и можно ли ей не соглашаться с ним без страха потерять это право из-за благодарности или его боли.'
        )
        captured = []

        def fake_llm(role, route, body):
            captured.append((role, body))
            if role == 'director':
                return {'choices': [{'message': {'role': 'assistant', 'content': json.dumps({
                    'theme': 'Остаться и возразить — разговор о 1175 годе',
                    'rationale': 'По активному узлу Марианны.',
                    'beats': [{'text': 'Марианна напоминает про 1175 год', 'completion': 'Тема 1175 года поднята', 'focus': ['marianne']}],
                    'participants': [],
                }, ensure_ascii=False)}}]}
            return {'choices': [{'message': {'role': 'assistant', 'content': json.dumps({
                'summary': 'Марианна начала разговор.',
                'beat_progress': {'status': 'none', 'quote': ''},
                'npc_state': {},
            }, ensure_ascii=False)}}]}

        pipe = TurnPipeline(self.db, self.campaign, self.presets, llm_caller=fake_llm)

        def add_node(state):
            g = ensure_story_graph(state)
            g['nodes']['node_marianne_a'] = {
                'id': 'node_marianne_a',
                'title': 'A — Остаться и возразить',
                'kind': 'support',
                'rank': 'A',
                'status': 'active',
                'premise': long_premise,
                'boundaries': 'Не принуждать Марианну к исповеди.',
                'participants': ['marianne'],
                'beats': [{'id': 'b1', 'text': 'Марианна решается возразить и не извиниться', 'status': 'next'}],
            }

        write_commit(pipe.db, pipe.tree, add_node, origin='test:active_node')

        # 1. Matching cast ('marianne' present): director AND corrector receive active_story_node
        res = run_scene_director(pipe, place_key='Сады Академии', present_actors=['marianne'], desired_beats=3)
        self.assertEqual(res['brief']['active_node_id'], 'node_marianne_a')
        dir_role, dir_body = captured[-1]
        self.assertEqual(dir_role, 'director')
        self.assertIn('active_story_node', dir_body['messages'][0]['content'])
        dir_payload = json.loads(dir_body['messages'][1]['content'])
        self.assertEqual(dir_payload['active_story_node']['id'], 'node_marianne_a')
        self.assertIn('без страха потерять это право', dir_payload['active_story_node']['premise'])

        run_corrector_for_turn(
            pipe,
            call_id='c_node_1',
            story='Марианна тихо поднимает взгляд и вспоминает обещание о семьдесят пятом годе.',
            player_action='Слушаю её.',
            place_key='Сады Академии',
            day='1180-06-01',
            present_actors=['marianne'],
        )
        cor_role, cor_body = captured[-1]
        self.assertEqual(cor_role, 'corrector')
        cor_payload = json.loads(cor_body['messages'][1]['content'])
        self.assertEqual(cor_payload['active_story_node']['id'], 'node_marianne_a')

        # 2. Non-matching cast ('felix' only): Marianne's node is NOT leaked into Felix's scene
        run_scene_director(pipe, place_key='Плац', present_actors=['felix'], desired_beats=2)
        _, felix_body = captured[-1]
        felix_payload = json.loads(felix_body['messages'][1]['content'])
        self.assertNotIn('active_story_node', felix_payload)

        # 3. ScenePacket renders full premise (>300 chars) without mid-sentence cutoff
        st = pipe.view.state(pipe.db.execute("SELECT value FROM meta WHERE key='active_commit'").fetchone()[0])
        node = pick_active_story_node(st, ['marianne'])
        pkt = ScenePacket(scene_id='s1', place_key='Сады', present_actors=['marianne'], scene_tags=[], brief='', active_node=node)
        rendered = pkt.render_prompt_block('Айден')
        self.assertIn('без страха потерять это право', rendered)


if __name__ == '__main__':
    unittest.main()
