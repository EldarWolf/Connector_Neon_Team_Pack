"""Stage 3 tests: AIR parser, TurnLedger, Dynamic Ensemble, epistemic retrieval, PromptV2 budget degradation."""
import json
from pathlib import Path
import tempfile
import unittest

from connector_neon.air.request import inject_cache_friendly_context, parse_request, strip_adapter_blocks
from connector_neon.assemble import PromptV2, is_readable
from connector_neon.campaign import load_campaign
from connector_neon.director import DynamicEnsemble, ScenePacket
from connector_neon.memory import empty_memory_state
from connector_neon.observe import TurnLedger
from connector_neon.store import open_store


class AssembleAndDirectorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = open_store(Path(self.tmp.name) / 'neon.sqlite3', create=True)
        camp_dir = Path(self.tmp.name) / 'camp'
        camp_dir.mkdir()
        (camp_dir / 'campaign.json').write_text(
            '{"id": "bt", "title": "Battletech", "protagonist": {"id": "wolf", "name": "Волк"}, '
            '"public_world": "Внутренняя Сфера, 3050 год."}',
            encoding='utf-8',
        )
        self.campaign = load_campaign(camp_dir)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_air_request_parse_and_cache_layout(self):
        native = (
            '[Current location: Dropship -> Bridge (currently controlled by Wolf)]\n'
            '[Characters in this location: Kira (100/100 HP), Marcus (mod +2)]\n'
            'Current datetime: 3050-05-12 14:30\n'
            'Some dynamic stats'
        )
        wrapped = inject_cache_friendly_context(native, 'STABLE_BLOCK', 'TURN_BLOCK')
        self.assertIn('[NEON-ADAPTER:1]', wrapped)
        self.assertIn('[NEON-NATIVE-RESUME:1]', wrapped)
        self.assertIn('[NEON-ADAPTER-TURN:1]', wrapped)
        self.assertEqual(strip_adapter_blocks(wrapped), native)

        body = {
            'messages': [{
                'role': 'user',
                'content': '{"scenario_context": ' + repr(wrapped).replace("'", '"') + ', "conversation_history": [], "player_input": "Осматриваю мостик."}',
            }]
        }
        import json
        body['messages'][0]['content'] = json.dumps({
            'scenario_context': wrapped,
            'conversation_history': [],
            'player_input': 'Осматриваю мостик.',
        })
        req = parse_request(body)
        self.assertTrue(req.is_unified)
        self.assertEqual(req.scene.place_key, 'Dropship -> Bridge')
        self.assertEqual(req.scene.names, ('Kira', 'Marcus'))
        self.assertEqual(req.clock.date, '3050-05-12')

    def test_epistemic_gate_blocks_secrets_before_scoring(self):
        secret_ev = {'id': 1, 'text': 'Тайный заговор', 'secret': True, 'known_by': ['hubert']}
        self.assertFalse(is_readable(secret_ev, present_actors={'monica'}, protagonist_id='wolf'))
        self.assertTrue(is_readable(secret_ev, present_actors={'hubert'}, protagonist_id='wolf'))

        future_ev = {'id': 2, 'text': 'Завтрашнее письмо', 'available_from': '3050-05-20'}
        self.assertFalse(is_readable(future_ev, present_actors={'kira'}, protagonist_id='wolf', current_day='3050-05-12'))

    def test_dynamic_ensemble_and_graceful_budget_degradation(self):
        state = empty_memory_state(protagonist_id='wolf')
        state['characters']['sheets'] = {
            'kira': {'name': 'Кира', 'summary': 'Старший техник.'},
            'marcus': {'name': 'Маркус', 'summary': 'Пилот меха.'},
            'elena': {'name': 'Елена', 'summary': 'Навигатор.'},
        }
        state['hooks'] = {
            'tea': {
                'id': 'tea',
                'actor_id': 'kira',
                'title': 'Кофе',
                'text': 'Предложить кофе',
                'kind': 'initiative',
                'blocked_contexts': ['combat'],
            }
        }
        state['episodes']['scene_recaps'] = [{'summary': 'X' * 300} for _ in range(4)]

        ensemble = DynamicEnsemble(self.db, self.campaign)
        packet = ensemble.build_packet(
            state=state,
            cards={},
            place_key='Dropship -> Hangar',
            native_names=('Кира', 'Маркус', 'Елена'),
            player_action='Спрашиваю Киру про реактор.',
            history=[],
            turn_seq=5,
            current_day='3050-05-12',
        )
        self.assertEqual(packet.present_actors, ['kira', 'marcus', 'elena'])
        self.assertEqual(len(packet.npc_to_npc_beats), 1)
        self.assertEqual(len(packet.eligible_hooks), 1)

        # Tight budget must degrade gracefully without raising!
        assembler = PromptV2(self.campaign, max_chars=1400, spotlight=True)
        out = assembler.build(
            state=state,
            cards={},
            events=[{'id': i, 'text': f'Эпизод {i} ' + ('текст ' * 40)} for i in range(10)],
            packet=packet,
            player_action='Спрашиваю Киру про реактор.',
            history=[],
            current_day='3050-05-12',
        )
        self.assertLessEqual(out.trace['total_chars'], 1400 + 60)
        self.assertIn('kira', out.trace['spotlight_focused'])
        self.assertTrue(len(out.trace['trimmed_sections']) >= 1)
        # Ensure zero hardcoded 'Айден' leaked into Battletech prompt
        self.assertNotIn('Айден', out.stable_block + out.turn_block)

    def test_mentioned_offscene_cards_spoiler_free_and_russian_inflections(self):
        state = empty_memory_state('alex')
        cards = {
            'kira': {'id': 'kira', 'name': 'Кира', 'profile': 'Кира — инженер-механик.'},
            'claude': {
                'id': 'claude',
                'name': 'Клод',
                'aliases': ['Claude', 'Клод фон Риган'],
                'group': 'golden_deer',
                'profile': 'Клод фон Риган, 17 лет. Наследник дома Риган, глава Золотых Оленей.\n\nЛюбит загадки и пиры.',
                'director_notes': 'Секрет: настоящее имя Халид, сын короля Альмиры.',
            },
            'lorenz': {
                'id': 'lorenz',
                'name': 'Лоренц',
                'group': 'golden_deer',
                'profile': 'Лоренц Хеллман Глостер, 18 лет. Студент Золотых Оленей.',
            },
            'rhea': {'id': 'rhea', 'name': 'Рея', 'profile': 'Рея — архиепископ.'},
            'lyra': {'id': 'lyra', 'name': 'Лира', 'profile': 'Лира — фехтовальщица.'},
        }
        camp_dir = Path(self.tmp.name) / 'camp_mentions'
        camp_dir.mkdir()
        (camp_dir / 'campaign.json').write_text(
            json.dumps({
                'id': 'm', 'title': 'M',
                'protagonist': {'id': 'alex', 'name': 'Алекс'},
                'factions': {'golden_deer': 'Золотые олени'},
            }, ensure_ascii=False),
            encoding='utf-8',
        )
        camp = load_campaign(camp_dir)
        packet = ScenePacket(
            scene_id='sc_mention',
            place_key='Столовая',
            present_actors=['kira'],
            scene_tags=(),
            brief={},
        )
        assembler = PromptV2(camp, max_chars=20000)
        out = assembler.build(
            state=state,
            cards=cards,
            events=[],
            packet=packet,
            player_action='Моральная победа за Клодом, а чем спор закончился? Смотрю на реку и читаю лирику.',
            history=[{'story': 'Лоренц тридцать минут спорил о сыре.'}],
            current_day='1180-06-02',
        )
        self.assertEqual(out.trace['mentioned_offscene'], ['claude', 'lorenz'])
        self.assertIn('[УПОМЯНУТЫ В РАЗГОВОРЕ — НЕ В СЦЕНЕ', out.turn_block)
        self.assertIn('Клод (Золотые олени)', out.turn_block)
        self.assertIn('Лоренц (Золотые олени)', out.turn_block)
        # Never leak director_notes or second paragraph, and never false-match Рея/Лира on реку/лирику
        self.assertNotIn('Халид', out.turn_block)
        self.assertNotIn('Рея', out.turn_block)
        self.assertNotIn('Лира', out.turn_block)

    def test_history_epistemics_transition_trim_companion_keep_and_tag_only(self):
        from connector_neon.assemble import apply_history_epistemics

        cards = {
            'caspar': {'name': 'Каспар'},
            'bernadetta': {'name': 'Бернадетта'},
            'felix': {'name': 'Феликс'},
            'leonie': {'name': 'Леони'},
        }
        history = [
            {'player': f'Ход {i}', 'story': f'В классе ели пряники и пили сладкий чай (#{i}).'}
            for i in range(9)
        ] + [
            {'player': 'Каспар, бегом на плац!', 'story': 'Каспар вскакивает и бежит следом за тобой к дверям.'}
        ]
        meta_class = [
            {'place_key': 'Академия -> Класс Чёрных Орлов', 'present': ['caspar', 'bernadetta']}
            for _ in range(10)
        ]

        # 1. Move to training ground where uninformed newcomers Felix & Leonie are waiting -> trims 9 old turns!
        fh, bound, rep = apply_history_epistemics(
            history=history,
            history_meta=meta_class,
            current_place_key='Академия -> Главный тренировочный плац',
            current_present=['felix', 'leonie'],
            player_action='Go to the Главный тренировочный плац',
            input_kind='ui_action',
            cards=cards,
            protagonist_id='aiden',
            mode='auto',
        )
        self.assertEqual(rep['trimmed_count'], 9)
        self.assertEqual(len(fh), 1)
        self.assertIn('[РАНЕЕ · локация: «Класс Чёрных Орлов» · НЕ присутствовали и НЕ слышали: Феликс, Леони]', fh[0]['story'])
        self.assertNotIn('пряники', json.dumps(fh, ensure_ascii=False))
        self.assertIn('[ЭПИСТЕМИЧЕСКАЯ ГРАНИЦА ТЕКУЩЕЙ СЦЕНЫ', bound)
        self.assertIn('Феликс, Леони', bound)

        # 2. Walk into corridor alone with companion Caspar (0 newcomers!) -> NEVER trims conversation!
        fh2, bound2, rep2 = apply_history_epistemics(
            history=history,
            history_meta=meta_class,
            current_place_key='Академия -> Коридор',
            current_present=['caspar'],
            player_action='Go to the Коридор',
            input_kind='ui_action',
            cards=cards,
            protagonist_id='aiden',
            mode='auto',
        )
        self.assertEqual(rep2['trimmed_count'], 0)
        self.assertEqual(len(fh2), 10)
        self.assertEqual(bound2, '')

        # 3. `tag_only` mode keeps all 10 turns intact but stamps epistemic tags + boundary block
        fh3, bound3, rep3 = apply_history_epistemics(
            history=history,
            history_meta=meta_class,
            current_place_key='Академия -> Главный тренировочный плац',
            current_present=['felix', 'leonie'],
            player_action='Go to the Главный тренировочный плац',
            input_kind='ui_action',
            cards=cards,
            protagonist_id='aiden',
            mode='tag_only',
        )
        self.assertEqual(rep3['trimmed_count'], 0)
        self.assertEqual(len(fh3), 10)
        self.assertTrue(all('[РАНЕЕ' in h['story'] for h in fh3))
        self.assertIn('Феликс, Леони', bound3)

        # 4. Late joiner in the SAME room -> keeps all turns, flags late_joiner, tags earlier turns
        meta_late = [
            {'place_key': 'Академия -> Класс Чёрных Орлов', 'present': ['caspar']}
            for _ in range(8)
        ] + [
            {'place_key': 'Академия -> Класс Чёрных Орлов', 'present': ['caspar', 'felix']}
            for _ in range(2)
        ]
        fh4, bound4, rep4 = apply_history_epistemics(
            history=history,
            history_meta=meta_late,
            current_place_key='Академия -> Класс Чёрных Орлов',
            current_present=['caspar', 'felix'],
            player_action='Продолжаю разговор',
            cards=cards,
            protagonist_id='aiden',
            mode='auto',
        )
        self.assertEqual(rep4['trimmed_count'], 0)
        self.assertEqual(rep4['late_joiners'], ['felix'])
        self.assertIn('НЕ присутствовали и НЕ слышали: Феликс', fh4[0]['story'])
        self.assertNotIn('[РАНЕЕ', fh4[-1]['story'])
        self.assertIn('Присоединились позже', bound4)

    def test_history_epistemics_travel_card_and_companions_keep_context(self):
        from connector_neon.assemble import apply_history_epistemics

        cards = {
            'byleth': {'name': 'Байлет'},
            'ingrid': {'name': 'Ингрид'},
            'shamir': {'name': 'Шамир'},
            'corvin': {'name': 'Корвин'},
            'kerra': {'name': 'Керра'},
        }
        history = [
            {'player': f'Реплика {i}', 'story': f'Спор на рынке (#{i}).'}
            for i in range(9)
        ] + [
            {'player': '', 'story': 'Вы прибываете в Подворье Золотых Волков: двор с коновязями.'}
        ]
        meta = [
            {'place_key': 'Слобода -> Рыночная площадь', 'present': ['byleth', 'ingrid', 'shamir', 'corvin']}
            for _ in range(9)
        ] + [None]

        # 1. Group transition with companions + uninformed newcomer Kerra + trailing travel card
        fh, bound, rep = apply_history_epistemics(
            history=history,
            history_meta=meta,
            current_place_key='Слобода -> Подворье Золотых Волков',
            current_present=['byleth', 'ingrid', 'shamir', 'corvin', 'kerra'],
            player_action='Капитан вернулся!',
            cards=cards,
            protagonist_id='aiden',
            mode='auto',
        )
        # Must keep 4 real market turns + 1 travel card = 5 (never just the travel card!)
        self.assertEqual(len(fh), 5)
        self.assertEqual(rep['trimmed_count'], 5)
        self.assertEqual(rep['newcomers'], ['kerra'])
        self.assertTrue(all(
            '[РАНЕЕ · локация: «Рыночная площадь» · НЕ присутствовали и НЕ слышали: Керра]' in h['story']
            for h in fh[:4]
        ))
        self.assertTrue(fh[4]['story'].startswith('Вы прибываете в Подворье Золотых Волков:'))
        self.assertIn('Керра', bound)
        self.assertIn('Пришли вместе с протагонистом из «Рыночная площадь»', bound)
        self.assertIn('НЕ изображай их так, будто они давно сидели в новой локации', bound)

        # 2. Solo transition (no companions) + travel card -> travel card must NOT eat the 1 real transition turn
        fh_solo, bound_solo, rep_solo = apply_history_epistemics(
            history=history,
            history_meta=meta,
            current_place_key='Слобода -> Подворье Золотых Волков',
            current_present=['kerra'],
            player_action='Захожу один.',
            cards=cards,
            protagonist_id='aiden',
            mode='auto',
        )
        self.assertEqual(len(fh_solo), 2)
        self.assertEqual(rep_solo['trimmed_count'], 8)
        self.assertIn('Спор на рынке (#8).', fh_solo[0]['story'])
        self.assertIn('НЕ присутствовали и НЕ слышали: Керра', fh_solo[0]['story'])
        self.assertTrue(fh_solo[1]['story'].startswith('Вы прибываете в Подворье Золотых Волков:'))
        self.assertIn('Керра', bound_solo)

    def test_panel_api_presets_redacted_returns_history_isolation_and_story_length(self):
        from connector_neon.connector import PresetStore, TurnPipeline
        from connector_neon.panel.api import PanelApi
        from connector_neon.store import open_store

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'campaign.json').write_text(
                '{"id":"t","protagonist":{"id":"aiden","name":"Айден"}}', encoding='utf-8')
            db = open_store(root / 't.db', create=True, shared=True)
            try:
                pipe = TurnPipeline(db, load_campaign(root), PresetStore(root / 'presets.json'), llm_caller=lambda *a: {})
                api = PanelApi(pipe, None)
                code, _ = api._save_presets({
                    'history_isolation': 'tag_only',
                    'story_length_mode': 'rich',
                })
                self.assertEqual(code, 200)
                redacted = api._get_presets_redacted()
                self.assertEqual(redacted['history_isolation'], 'tag_only')
                self.assertEqual(redacted['story_length_mode'], 'rich')
            finally:
                db.close()


if __name__ == '__main__':
    unittest.main()
