"""Regression tests preventing epistemic leaks via commitments, public-with-known_by episodes, and scene recaps."""
import json
from pathlib import Path
import tempfile
import unittest

from connector_neon.assemble import PromptV2
from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.director.ensemble import ScenePacket
from connector_neon.director.scene_context import context_for_scene
from connector_neon.memory import active_commit, write_commit
from connector_neon.review import TwoStepReview
from connector_neon.store import open_store


class EpistemicLeakGuardsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / 'campaign.json').write_text(
            '{"id":"test","protagonist":{"id":"aiden","name":"Айден"}}', encoding='utf-8')
        self.db = open_store(root / 'test.db', create=True, shared=True)
        self.addCleanup(self.db.close)

        self.step1_reply = {}
        self.step2_reply = {}

        def fake(role, route, body):
            data = json.loads(body['messages'][-1]['content'])
            if 'chunk' in data:
                return {'choices': [{'message': {'content': json.dumps(self.step1_reply, ensure_ascii=False)}}]}
            return {'choices': [{'message': {'content': json.dumps(self.step2_reply, ensure_ascii=False)}}]}

        self.pipe = TurnPipeline(self.db, load_campaign(root), PresetStore(root / 'presets.json'), llm_caller=fake)
        self.review = TwoStepReview(self.pipe)
        self.cards = {
            'hilda': {'name': 'Хильда', 'group': 'golden_deer'},
            'flayn': {'name': 'Флейн', 'group': 'church'},
            'kira': {'name': 'Кира', 'group': 'golden_deer'},
            'lysithea': {'name': 'Лисития', 'group': 'golden_deer'},
            'hanneman': {'name': 'Ханнеман', 'group': 'church'},
        }

        def seed(state):
            state['scene']['clock'] = '1180-06-01 18:00'
            state['characters']['sheets'].update({k: {'name': v['name']} for k, v in self.cards.items()})
            state['commitments']['items'] = {
                'comm_eels': {
                    'id': 'comm_eels',
                    'text': 'Айден и Флейн договорились завтра приготовить угрей по-оксски; Кира приглашена.',
                    'promised_to': ['flayn', 'kira'],
                    'status': 'open',
                },
                'comm_bathhouse': {
                    'id': 'comm_bathhouse',
                    'text': 'Айден пригласил Киру в парную к семи вместе с Флейн и Хильдой.',
                    'promised_to': ['kira'],  # Hilda was mentioned, NOT present!
                    'status': 'open',
                },
                'comm_legacy_no_promised': {
                    'id': 'comm_legacy_no_promised',
                    'text': 'Айден обещал Лиситии не скрывать раны.',
                    'status': 'open',
                },
                'comm_hilda': {
                    'id': 'comm_hilda',
                    'text': 'Айден и Хильда договорились выпить чаю после парной.',
                    'promised_to': ['hilda'],
                    'status': 'open',
                },
            }
            state['episodes']['scene_recaps'] = [
                {
                    'job_id': 'j1',
                    'game_date': '1180-06-01',
                    'present_actors': ['lysithea', 'hanneman'],
                    'summary': 'Лисития и Ханнеман обсуждали тайный ритуал Выравнивания Знаков и Знак Эрнеста.',
                },
                {
                    'job_id': 'j2',
                    'game_date': '1180-06-01',
                    # Legacy recap without present_actors, mentioning only Lysithea & Hanneman
                    'summary': 'Ханнеман и Лисития проводили замеры призмой в лаборатории.',
                },
                {
                    'job_id': 'j3',
                    'game_date': '1180-06-01',
                    'present_actors': ['hilda'],
                    'summary': 'Хильда и Айден болтали в саду про книги.',
                },
            ]

        write_commit(self.db, self.pipe.tree, seed)

    def state(self):
        return self.pipe.view.state(active_commit(self.db))

    def test_hilda_does_not_receive_flayn_eels_kira_bathhouse_or_lysithea_recap(self):
        events = [
            {
                'id': 1716,
                'date': '1180-06-01',
                'visibility': 'public',  # Narrow known_by MUST NOT be rendered as "[публично]" to Hilda!
                'known_by': ['aiden', 'kira', 'flayn'],
                'text': 'Айден объявляет Кире условия перевода: завтра до угрей подать заявление.',
            },
            {
                'id': 1672,
                'date': '1180-06-01',
                'visibility': 'restricted',
                'known_by': ['aiden', 'hilda'],
                'text': 'На обеде Хильда шутила про пунктуальность Айдена.',
            },
            {
                'id': 1800,
                'date': '1180-06-01',
                'visibility': 'public',
                'known_by': [],  # Truly academy-wide public event
                'text': 'Объявлен летний праздник Гаррег Маха.',
            },
        ]
        pkt = ScenePacket('s1', 'Сад', ['hilda'], [], 'Сад')
        out = PromptV2(self.pipe.campaign).build(
            state=self.state(),
            cards=self.cards,
            events=events,
            packet=pkt,
            player_action='Пожалуй, откажусь от парной, надо зайти к Сетету.',
            history=[],
            current_day='1180-06-01',
        )
        tb = out.turn_block

        # 1. Commitments: Hilda sees ONLY her own commitment, NEVER eels / Lysithea / Kira's bathhouse invite
        self.assertIn('выпить чаю после парной', tb)
        self.assertNotIn('приготовить угрей', tb)
        self.assertNotIn('пригласил Киру в парную', tb)
        self.assertNotIn('обещал Лиситии', tb)
        self.assertGreaterEqual(out.trace['commitments_hidden_epistemic'], 3)

        # 2. Episodes: #1716 (known_by=[aiden, kira, flayn]) MUST NOT be labelled [публично] for Hilda!
        self.assertNotIn('[публично] Айден объявляет Кире', tb)
        if 'Айден объявляет Кире' in tb:
            self.assertIn('ЛИЧНАЯ ПАМЯТЬ ПРОТАГОНИСТА', tb)
            self.assertIn('Хильда этого не знают', tb)
        self.assertIn('[знают в сцене: Айден, Хильда] На обеде Хильда', tb)
        self.assertIn('[публично] Объявлен летний праздник', tb)

        # 3. Recaps: Lysithea/Hanneman recaps (both structured and legacy) are hidden from Hilda's room!
        self.assertNotIn('Выравнивания Знаков', tb)
        self.assertNotIn('замеры призмой', tb)
        self.assertIn('Хильда и Айден болтали в саду', tb)
        self.assertEqual(out.trace['recaps_hidden_epistemic'], 2)

        # 4. Director context also hides non-Hilda commitments
        dctx = context_for_scene(
            self.pipe, state=self.state(), cards=self.cards, events=[], actors=['hilda'],
            place='Сад', day='1180-06-01', turns=[], brief={'theme': 'Отдых', 'marks': []}, prompt='',
        )
        d_blob = json.dumps(dctx, ensure_ascii=False)
        self.assertIn('выпить чаю после парной', d_blob)
        self.assertNotIn('приготовить угрей', d_blob)
        self.assertNotIn('пригласил Киру в парную', d_blob)

    def test_player_explicitly_mentioning_offscreen_commitment_places_it_in_pc_only_section(self):
        pkt = ScenePacket('s1', 'Сад', ['hilda'], [], 'Сад')
        out = PromptV2(self.pipe.campaign).build(
            state=self.state(),
            cards=self.cards,
            events=[],
            packet=pkt,
            player_action='Вспоминаю, что завтра надо приготовить угрей с Флейн.',
            history=[],
            current_day='1180-06-01',
        )
        tb = out.turn_block
        self.assertIn('ЛИЧНЫЕ ОБЯЗАТЕЛЬСТВА ПРОТАГОНИСТА', tb)
        self.assertIn('приготовить угрей', tb)
        self.assertIn('присутствующие NPC не знают', tb)

    def test_two_step_review_stores_promised_to_and_recap_present_actors(self):
        self.step1_reply = {
            'episodes': [{'text': 'Айден договорился с Флейн про угрей.', 'known_by': ['aiden', 'flayn'], 'visibility': 'restricted', 'date': '1180-06-01'}],
            'recap': 'Айден и Флейн обсудили готовку угрей.',
        }
        self.step2_reply = {
            'commitments': [{
                'id': 'cm_new_eels',
                'text': 'Айден и Флейн приготовят угрей.',
                'promised_to': ['Флейн', 'aiden'],
                'status': 'open',
            }],
        }
        draft = self.review.run_review(source_snapshot={
            'commit_id': active_commit(self.db),
            'current_date': '1180-06-01',
            'turns': [{'call_id': 'c1', 'seq': 1, 'place_key': 'kitchen', 'present_actors': ['flayn'], 'story': 'Договорились про угрей.'}],
            'protagonist': {'id': 'aiden', 'name': 'Айден'},
        })
        self.review.accept_job(draft['job_id'], selected={'episodes': [0], 'commitments': [0]})
        st = self.state()
        self.assertEqual(st['commitments']['items']['cm_new_eels']['promised_to'], ['flayn'])
        last_recap = st['episodes']['scene_recaps'][-1]
        self.assertEqual(last_recap['present_actors'], ['flayn'])

    def test_strip_air_story_tail_hides_absent_secrets_pc_flood_and_mixed_recap(self):
        from connector_neon.air.baseline_filter import rewrite_native_context

        # 1. AIR raw *** story tail stripped even with empty baselines
        native = (
            '[Current location: Кабинет Сетета]\n'
            'Current datetime: 1180-06-01 18:00\n'
            'Recent/favorited entities, reference only: Хильда, Сетет\n\n***\n\n'
            'Хильда тихо мурлыкнула под его прикосновениями — Мур-мур.'
        )
        cleaned, rep = rewrite_native_context(native, baselines={}, cards=self.cards)
        self.assertNotIn('мурлыкнула', cleaned)
        self.assertIn('[Current location: Кабинет Сетета]', cleaned)
        self.assertGreater(rep.stripped_story_tail_chars, 40)

        # 2. Absent NPC secret (known to Aiden) & mixed multi-room recap & off-topic PC-only episodes are hidden!
        def seed_extra(state):
            state['knowledge']['items']['sec_hilda_axe'] = {
                'id': 'sec_hilda_axe',
                'source_domain': 'secrets',
                'visibility': 'secret',
                'owner': 'hilda',
                'known_by': ['aiden', 'hilda'],
                'truth': 'Хильда по ночам тайком отрабатывает удары топором.',
            }
            state['knowledge']['items']['sec_flayn_present'] = {
                'id': 'sec_flayn_present',
                'source_domain': 'secrets',
                'visibility': 'secret',
                'owner': 'flayn',
                'known_by': ['aiden', 'flayn'],
                'truth': 'Флейн тайно тренируется играть на флейте.',
            }
            state['episodes']['scene_recaps'].append({
                'job_id': 'j_mix',
                'game_date': '1180-06-01',
                'present_actors': ['hilda', 'flayn'],
                'summary': 'В покоях Хильда смеялась и говорила про лавандовое масло, потом Айден встретил Флейн.',
            })

        write_commit(self.db, self.pipe.tree, seed_extra)
        events = [
            {
                'id': 2001,
                'date': '1180-06-01',
                'visibility': 'restricted',
                'known_by': ['aiden', 'hilda'],
                'text': 'В покоях Хильда сказала, что обыграет Айдена в шахматы, и пошла в парную.',
            },
            {
                'id': 2002,
                'date': '1180-06-01',
                'visibility': 'restricted',
                'known_by': ['aiden', 'flayn'],
                'text': 'Флейн показала Айдена свой список продуктов для кухни.',
            },
        ]
        pkt = ScenePacket('s2', 'Кухня', ['flayn'], [], 'Кухня')
        out = PromptV2(self.pipe.campaign).build(
            state=self.state(),
            cards=self.cards,
            events=events,
            packet=pkt,
            player_action='Флейн, проверим список продуктов на завтра.',
            history=[],
            current_day='1180-06-01',
        )
        tb = out.turn_block
        # Hilda's axe secret is hidden from Flayn's kitchen; Flayn's own secret is kept
        self.assertNotIn('удары топором', tb)
        self.assertIn('играть на флейте', tb)
        self.assertGreaterEqual(out.trace['knowledge_hidden_epistemic'], 1)
        # Off-topic PC-only Hilda episode is hidden from Flayn's kitchen
        self.assertNotIn('обыграет Айдена в шахматы', tb)
        self.assertGreaterEqual(out.trace['pc_only_episodes_hidden'], 1)
        # Mixed multi-room recap mentioning absent Hilda is hidden from Flayn's kitchen
        self.assertNotIn('лавандовое масло', tb)


if __name__ == '__main__':
    unittest.main()
