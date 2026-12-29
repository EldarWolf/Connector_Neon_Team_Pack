"""Tests for native AIR `[Factions: ...]` sanitization, anti-glaze Writer rules, and Scene Review Step 2 guards."""
import json
from pathlib import Path
import tempfile
import unittest

from connector_neon.air.baseline_filter import rewrite_native_context, strip_native_player_abilities
from connector_neon.air.prose import writer_request_body
from connector_neon.assemble import PromptV2
from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.memory import write_commit
from connector_neon.panel.api import PanelApi
from connector_neon.review.two_step import _looks_like_event_log_rel
from connector_neon.store import TreeStore, open_store, text_node


REAL_AIR_FACTIONS_LINE = (
    '[Factions: Священный Орден Адрестийского Пламени; Благородное Собрание Вердильных Земель; '
    'Гильдия Вольных Клинков; Круг Теневых Архивов; Союз Горных Ремесленников; '
    'Тех, Кто Скрывается во Тьме; '
    'Адрестийская Империя (Обладающая древней историей и традициями военной мощи, '
    'стремящаяся к объединению Фодлана под своей властью. Player reputation: Extremely positive (Revered)); '
    'Священное Королевство Фаэргус; Альянс Лестера; '
    'Центральная Церковь (Хранительница хрупкого мира и духовной власти на континенте Фодлан. '
    'Player reputation: Positive (Honored), distinguished)]'
)


class AntiGlazeAndNativeFilterTest(unittest.TestCase):
    def test_sanitize_real_air_factions_even_without_baselines(self):
        native = f'Current datetime: 1180-06-01 10:00\n{REAL_AIR_FACTIONS_LINE}\n[Current location: Courtyard]'
        patched, report = rewrite_native_context(native, baselines={}, cards={})

        self.assertEqual(report.stripped_spoiler_factions, ['Тех, Кто Скрывается во Тьме'])
        self.assertEqual(report.stripped_factions_reputation_count, 2)
        self.assertNotIn('Тех, Кто Скрывается во Тьме', patched)
        self.assertNotIn('Player reputation:', patched)
        self.assertNotIn('Revered', patched)
        self.assertNotIn('Honored', patched)
        self.assertNotIn('distinguished', patched)
        self.assertIn(
            'Адрестийская Империя (Обладающая древней историей и традициями военной мощи, '
            'стремящаяся к объединению Фодлана под своей властью.)',
            patched,
        )
        self.assertIn(
            'Центральная Церковь (Хранительница хрупкого мира и духовной власти на континенте Фодлан.)',
            patched,
        )
        self.assertIn('Священное Королевство Фаэргус', patched)
        self.assertIn('Альянс Лестера', patched)
        # Ensure report serialization exposes the new fields
        rdict = report.to_dict()
        self.assertEqual(rdict['stripped_factions_reputation_count'], 2)
        self.assertEqual(rdict['stripped_spoiler_factions'], ['Тех, Кто Скрывается во Тьме'])

    def test_sanitize_factions_edge_cases(self):
        native = (
            '[Factions: Тест (Player reputation: Positive (Honored)); '
            'Those Who Slither in the Dark (Secret cabal); '
            'Агартианцы; '
            'Нормальная Гильдия]\n'
            'Player reputation: Neutral\n'
            '[Current location: Hall]'
        )
        patched, report = rewrite_native_context(native, baselines={}, cards={})
        self.assertIn('[Factions: Тест; Нормальная Гильдия]', patched)
        self.assertNotIn('()', patched)
        self.assertNotIn('Those Who Slither in the Dark', patched)
        self.assertNotIn('Агартианцы', patched)
        self.assertNotIn('Player reputation:', patched)
        self.assertEqual(report.stripped_factions_reputation_count, 2)
        self.assertEqual(
            report.stripped_spoiler_factions,
            ['Those Who Slither in the Dark', 'Агартианцы'],
        )

    def test_prompt_v2_rules_contain_anti_glaze_and_decentralization(self):
        with tempfile.TemporaryDirectory() as tmp:
            camp_dir = Path(tmp) / 'camp'
            camp_dir.mkdir()
            (camp_dir / 'campaign.json').write_text(
                '{"id": "f", "title": "F", "protagonist": {"id": "aiden", "name": "Айден"}}',
                encoding='utf-8',
            )
            camp = load_campaign(camp_dir)
            rules = PromptV2(camp, prose_mode=True)._rules_block()
            self.assertIn('Никакой телепатии', rules)
            self.assertIn('4+ NPC', rules)
            self.assertIn('1–3 уместных персонажа', rules)
            self.assertIn('Без культа протагониста', rules)
            self.assertIn('Децентрализация и живой скепсис', rules)

    def test_writer_request_body_anti_glaze_and_passive_focus_shift(self):
        base_req = {
            'model': 'test',
            'messages': [
                {'role': 'system', 'content': 'System base.'},
                {'role': 'user', 'content': '{}'},
            ],
        }
        active_body = writer_request_body(
            base_req,
            updated_prompt={'player_input': 'Я пожимаю плечами и зеваю.'},
            prose_mode=True,
        )
        active_sys = active_body['messages'][0]['content']
        self.assertIn('ЗАПРЕТ ТЕЛЕПАТИИ', active_sys)
        self.assertIn('комичных оговорок', active_sys)
        self.assertIn('АНТИ-ПОДХАЛИМАЖ И ЖИВОЙ АНСАМБЛЬ', active_sys)
        self.assertIn('хор комментаторов', active_sys)
        self.assertIn('4+ NPC', active_sys)
        self.assertNotIn('смещай фокус с протагониста на самих NPC', active_sys)

        passive_body = writer_request_body(
            base_req,
            updated_prompt={'generation_instruction': 'Passive turn: observe the NPCs.'},
            prose_mode=True,
        )
        passive_sys = passive_body['messages'][0]['content']
        self.assertIn('АНТИ-ПОДХАЛИМАЖ И ЖИВОЙ АНСАМБЛЬ', passive_sys)
        self.assertIn('смещай фокус с протагониста на самих NPC', passive_sys)

    def test_review_rel_event_log_flags_relative_time_words(self):
        for bad in (
            'Сегодня он почувствовал благодарность к Айдену.',
            'Ждёт завтрашнего спарринга с Айденом.',
            'Завтра собирается спросить Айдена.',
            'После вчерашнего спора держится насторожённо.',
            'После разговора этой ночью стал мягче.',
            'Вспоминает события прошлой ночью.',
        ):
            self.assertTrue(_looks_like_event_log_rel(bad), f'Expected match for: {bad}')

        self.assertFalse(
            _looks_like_event_log_rel(
                'Уважает Айдена, но считает его безрассудным и держит дистанцию.'
            )
        )

    def test_strip_native_player_abilities(self):
        native = (
            'Player class: Владыка Войны: Мастер бесчисленного количества школ боя.\n\n'
            'Your currently equipped items: Полуторник "Клык".\n\n'
            'Your available abilities: Остановить мгновение для анализа - Замедлить восприятие (mod +14), '
            'Стальной вихрь - Смертоносный поток (mod +14).\n\n'
            'Current datetime: 1180-06-02 09:09 AM\n'
            '[Current location: Courtyard]'
        )
        cleaned, count = strip_native_player_abilities(native)
        self.assertEqual(count, 2)
        self.assertNotIn('Player class:', cleaned)
        self.assertNotIn('Your available abilities:', cleaned)
        self.assertNotIn('mod +14', cleaned)
        self.assertIn('Your currently equipped items: Полуторник "Клык".', cleaned)
        self.assertIn('Current datetime: 1180-06-02 09:09 AM', cleaned)
        self.assertIn('[Current location: Courtyard]', cleaned)
        self.assertNotIn('\n\n\n', cleaned)

        unchanged, zero = strip_native_player_abilities('Current datetime: 1180-06-02 09:09 AM')
        self.assertEqual(zero, 0)
        self.assertEqual(unchanged, 'Current datetime: 1180-06-02 09:09 AM')

    def test_pipeline_hides_native_abilities_from_writer_keeps_for_arbiter(self):
        ab_text = (
            'Умеет на миг фокусировать восприятие для расчёта дистанции, гибок и акробатичен в ближнем бою. '
            'Совершенно не умеет стрелять из лука. Вспыльчив и легко заводится.'
        )
        native_ctx = (
            'Player class: Владыка Войны: Мастер всех школ.\n\n'
            'Your currently equipped items: Полуторник "Клык".\n\n'
            'Your available abilities: Остановить мгновение для анализа - Замедлить время (mod +14), '
            'Стальной вихрь - Смертоносный поток (mod +14).\n\n'
            '[Current location: Courtyard]\n'
            '[Characters in this location: Petra]\n'
            'Current datetime: 1180-06-02 09:09 AM'
        )
        for replace_native in (True, False):
            with tempfile.TemporaryDirectory() as tmp:
                db = open_store(Path(tmp) / 'neon.sqlite3', create=True, shared=True)
                try:
                    camp_dir = Path(tmp) / 'camp'
                    camp_dir.mkdir()
                    (camp_dir / 'campaign.json').write_text(
                        '{"id": "f", "title": "F", "protagonist": {"id": "aiden", "name": "Айден"}}',
                        encoding='utf-8',
                    )
                    camp = load_campaign(camp_dir)
                    presets = PresetStore(Path(tmp) / 'presets.json')
                    seen: dict[str, str] = {}

                    def fake_llm(role, route, body):
                        user_content = body['messages'][-1]['content']
                        seen[role] = user_content
                        if role == 'arbiter':
                            content = json.dumps({'plausibility': 'trivial', 'reason': 'Спокойный диалог'})
                        elif role == 'writer':
                            content = 'Петра кивнула и поправила тетиву.'
                        else:
                            content = json.dumps({
                                'story': 'Петра кивнула и поправила тетиву.',
                                'resolution': {'plausibility': 'trivial'},
                                'api': {},
                                'meta': {'time_passed': '2 minutes', 'mentioned_entities': ['Петра']},
                            })
                        return {'model': 'fake', 'choices': [{'message': {'role': 'assistant', 'content': content}}], 'usage': {}}

                    pipeline = TurnPipeline(db, camp, presets, llm_caller=fake_llm)

                    def mutate(state: dict):
                        ps = state.setdefault('characters', {}).setdefault('protagonist_sheet', {})
                        ps['abilities'] = {'text': ab_text, 'replace_native': replace_native}

                    write_commit(db, pipeline.tree, mutate, origin='test:abilities', lock=pipeline.db_lock)

                    req_body = {
                        'messages': [{
                            'role': 'user',
                            'content': json.dumps({
                                'scenario_context': native_ctx,
                                'conversation_history': [],
                                'player_input': 'Беру учебный лук и пробую натянуть тетиву.',
                            }),
                        }]
                    }
                    pipeline.complete(req_body)

                    arb_payload = json.loads(seen['arbiter'])
                    writer_payload = json.loads(seen['writer'])
                    writer_sc = writer_payload['scenario_context']

                    # Arbiter always gets native abilities AND Neon's grounded profile
                    self.assertIn('Your available abilities:', arb_payload['native_state_excerpt'])
                    self.assertIn('Player class:', arb_payload['native_state_excerpt'])
                    self.assertIn('[ПРОФИЛЬ СПОСОБНОСТЕЙ И СЛАБОСТЕЙ (Айден)]', arb_payload['scene_excerpt'])
                    self.assertIn('Совершенно не умеет стрелять из лука', arb_payload['scene_excerpt'])

                    # Writer always gets Neon's grounded profile
                    self.assertIn('- Способности, навыки и слабости:', writer_sc)
                    self.assertIn('Совершенно не умеет стрелять из лука', writer_sc)

                    row = db.execute('SELECT trace_node FROM call_context_traces LIMIT 1').fetchone()
                    trace = TreeStore(db).get(text_node(row[0]))
                    if replace_native:
                        self.assertNotIn('Your available abilities:', writer_sc)
                        self.assertNotIn('Player class:', writer_sc)
                        self.assertNotIn('mod +14', writer_sc)
                        self.assertEqual(trace['baseline_filter']['stripped_player_abilities_lines'], 2)
                    else:
                        self.assertIn('Your available abilities:', writer_sc)
                        self.assertIn('Player class:', writer_sc)
                        self.assertEqual(trace['baseline_filter']['stripped_player_abilities_lines'], 0)
                finally:
                    db.close()

    def test_panel_api_protagonist_abilities_save_and_preserve(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = open_store(Path(tmp) / 'neon.sqlite3', create=True, shared=True)
            try:
                camp_dir = Path(tmp) / 'camp'
                camp_dir.mkdir()
                (camp_dir / 'campaign.json').write_text(
                    '{"id": "f", "title": "F", "protagonist": {"id": "aiden", "name": "Айден"}}',
                    encoding='utf-8',
                )
                camp = load_campaign(camp_dir)
                presets = PresetStore(Path(tmp) / 'presets.json')
                pipeline = TurnPipeline(db, camp, presets, llm_caller=lambda r, rt, b: {})
                api = PanelApi(pipeline, None)

                # Default before anything is saved
                initial = api._get_protagonist()
                self.assertEqual(initial['status']['abilities'], {'text': '', 'replace_native': True})

                # Save with abilities + replace_native=False
                code, _ = api._protagonist_save_status({
                    'appearance': 'Шрам на щеке',
                    'outfit': 'Белая рубаха',
                    'wounds': 'Без ран',
                    'wounds_visible': False,
                    'abilities': 'Ловкость и меч, плохой стрелок.',
                    'abilities_replace_native': False,
                })
                self.assertEqual(code, 200)
                saved = api._get_protagonist()
                self.assertEqual(
                    saved['status']['abilities'],
                    {'text': 'Ловкость и меч, плохой стрелок.', 'replace_native': False},
                )

                # Save status WITHOUT abilities keys -> must preserve existing abilities
                code, _ = api._protagonist_save_status({
                    'appearance': 'Шрам на щеке (обновлено)',
                    'outfit': 'Тёмный плащ',
                    'wounds': 'Лёгкий ушиб',
                    'wounds_visible': True,
                })
                self.assertEqual(code, 200)
                after = api._get_protagonist()
                self.assertEqual(after['status']['appearance']['text'], 'Шрам на щеке (обновлено)')
                self.assertEqual(
                    after['status']['abilities'],
                    {'text': 'Ловкость и меч, плохой стрелок.', 'replace_native': False},
                )
            finally:
                db.close()

    def test_custom_world_months_and_relative_date_rule_in_prompt_v2(self):
        from connector_neon.campaign.schema import CalendarConfig
        from connector_neon.director.ensemble import ScenePacket
        from connector_neon.memory import empty_memory_state
        from connector_neon.world.calendar import has_custom_months, render_calendar_months_rule

        greg = CalendarConfig()
        self.assertFalse(has_custom_months(greg))
        self.assertEqual(render_calendar_months_rule(greg), '')

        fodlan = CalendarConfig(
            epoch_year=1180,
            leap_years=False,
            month_names=(
                'Луна Хранителя', 'Луна Пегаса', 'Луна Одиночества', 'Великая Древесная Луна',
                'Луна Арфы', 'Луна Гирлянд', 'Синяя Морская Луна', 'Зелёная Луна',
                'Конская Луна', 'Луна Виверны', 'Луна Красного Волка', 'Призрачная Луна',
            ),
            default_date='1180-06-02',
        )
        self.assertTrue(has_custom_months(fodlan))
        rule = render_calendar_months_rule(fodlan)
        self.assertIn('05 (Май) → Луна Арфы', rule)
        self.assertIn('06 (Июнь) → Луна Гирлянд', rule)
        self.assertIn('2-й день Луны Гирлянд', rule)

        with tempfile.TemporaryDirectory() as tmp:
            camp_dir = Path(tmp) / 'camp'
            camp_dir.mkdir()
            (camp_dir / 'campaign.json').write_text(
                '{"id": "f", "title": "F", "protagonist": {"id": "aiden", "name": "Айден"}}',
                encoding='utf-8',
            )
            (camp_dir / 'neon_config.json').write_text(
                json.dumps({'calendar': {'epoch_year': 1180, 'leap_years': False, 'month_names': list(fodlan.month_names)}}, ensure_ascii=False),
                encoding='utf-8',
            )
            camp = load_campaign(camp_dir)
            out = PromptV2(camp, prose_mode=True).build(
                state=empty_memory_state('aiden'),
                cards={},
                events=[],
                packet=ScenePacket('s1', 'Плац', [], [], ''),
                player_action='Стою.',
                history=[],
                current_day='1180-06-02',
                current_clock='1180-06-02 10:00',
            )
            self.assertIn('Даты в памяти:', out.stable_block)
            self.assertIn('Календарь мира:', out.stable_block)
            self.assertIn('06 (Июнь) → Луна Гирлянд', out.turn_block)


if __name__ == '__main__':
    unittest.main()
