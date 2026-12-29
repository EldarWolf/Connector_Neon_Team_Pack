"""Tests for `(Opinion of you: ...)` stripping, native visual override, switchable wardrobe, and AIR extraction."""
import json
from pathlib import Path
import tempfile
import unittest

from connector_neon.air.baseline_filter import rewrite_native_context
from connector_neon.air.image_prompt import prepare_image_prompt_request
from connector_neon.assemble import PromptV2
from connector_neon.campaign import load_campaign
from connector_neon.connector import PresetStore, TurnPipeline
from connector_neon.director.ensemble import ScenePacket
from connector_neon.director.scene_context import context_for_scene
from connector_neon.memory import active_commit, write_commit
from connector_neon.panel.api import PanelApi
from connector_neon.store import node_text, open_store


class WardrobeAndOpinionFilterTest(unittest.TestCase):
    def test_strips_opinion_of_you_even_without_baselines(self):
        native = (
            '[Шамир details: Бледная молодая женщина. Носит кожаный доспех. '
            '(Faction: Центральная Церковь) (Opinion of you: slightly positive) (Health: 100/100)]\n'
            '[Ингрид details: Светловолосая рыцарка. Мундир академии. '
            '(Opinion of you: very positive) (Health: 95/100)]\n'
            'Recent/favorited entities, reference only: Доротея: Описание. '
            '(Faction: Адрестийская Империя) (Opinion of you: very positive) (Health: 100/100) (Located in: Гаррег Мах)'
        )
        patched, report = rewrite_native_context(native, baselines={}, cards={})
        self.assertEqual(report.stripped_opinion_tags_count, 3)
        self.assertNotIn('Opinion of you', patched)
        self.assertNotIn('slightly positive', patched)
        self.assertNotIn('very positive', patched)
        self.assertIn('(Faction: Центральная Церковь)', patched)
        self.assertIn('(Faction: Адрестийская Империя)', patched)
        self.assertIn('(Health: 100/100)', patched)
        self.assertIn('(Health: 95/100)', patched)
        self.assertIn('(Located in: Гаррег Мах)', patched)
        self.assertIn('Мундир академии.', patched)
        self.assertEqual(report.to_dict()['stripped_opinion_tags_count'], 3)

    def test_visual_override_replaces_native_prose_keeps_meta_and_dossier(self):
        native = (
            '[Ингрид extra details: Светловолосая девушка в школьной форме академии. '
            '(Faction: Фаэргус) (Opinion of you: positive) (Health: 92/100)\n'
            'Personality: Native old personality.\n'
            'Background: Native old background.\n'
            'Relationship to Aiden: Friendly]\n'
            '[Леони details: Рыжая девушка в шортах. (Opinion of you: positive) (Health: 100/100)]'
        )
        baselines = {
            'ingrid': {
                'enabled': False,
                'visual_override_enabled': True,
                'appearance': 'Рост 165 см, золотистая коса.',
            },
            'leonie': {
                'enabled': False,
                'visual_override_enabled': False,
            },
        }
        cards = {
            'ingrid': {'name': 'Ингрид'},
            'leonie': {'name': 'Леони'},
        }
        patched, report = rewrite_native_context(native, baselines=baselines, cards=cards)
        self.assertEqual(report.visual_replaced_actors, ['ingrid'])
        self.assertEqual(report.stripped_opinion_tags_count, 2)
        self.assertNotIn('школьной форме академии', patched)
        self.assertIn('(Faction: Фаэргус)', patched)
        self.assertIn('(Health: 92/100)', patched)
        self.assertIn('Personality: Native old personality.', patched)
        # Leonie keeps her native visual because visual_override_enabled=False
        self.assertIn('Рыжая девушка в шортах.', patched)
        self.assertNotIn('Opinion of you', patched)

    def test_prompt_v2_image_prompt_and_director_use_wardrobe_and_appearance(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'campaign.json').write_text(
                '{"id":"f","title":"F","protagonist":{"id":"aiden","name":"Айден"}}',
                encoding='utf-8',
            )
            camp = load_campaign(root)
            db = open_store(root / 'neon.sqlite3', create=True, shared=True)
            try:
                pipe = TurnPipeline(db, camp, PresetStore(root / 'presets.json'), llm_caller=lambda *a: {})

                def seed(state):
                    ps = state['characters']['protagonist_sheet']
                    ps['appearance'] = {'text': 'Длинные чёрные волосы.', 'scene_visible': True}
                    ps['wardrobe'] = [
                        {'id': 'pc_arm', 'name': 'Походный доспех', 'tag': 'combat', 'text': 'Кожаная кираса и плащ.'}
                    ]
                    ps['active_outfit_id'] = 'pc_arm'
                    state['characters']['baselines']['ingrid'] = {
                        'enabled': True,
                        'visual_override_enabled': True,
                        'character': 'Честная рыцарка.',
                        'appearance': 'Светлая коса, бирюзовые глаза.',
                        'wardrobe': [
                            {'id': 'ing_arm', 'name': 'Латы пегаса', 'tag': 'combat', 'text': 'Серебристый нагрудник Галатеи.'}
                        ],
                        'active_outfit_id': 'ing_arm',
                    }
                    state['characters']['baselines']['leonie'] = {
                        'visual_override_enabled': True,
                        'appearance': 'Рыжий боб.',
                        'wardrobe': [
                            {'id': 'leo_arm', 'name': 'Броня всадницы', 'tag': 'combat', 'text': 'Укреплённый кожаный жилет.'}
                        ],
                        'active_outfit_id': 'leo_arm',
                    }

                write_commit(db, pipe.tree, seed)
                state = pipe.view.state(active_commit(db))
                cards = {
                    'ingrid': {'name': 'Ингрид'},
                    'leonie': {'name': 'Леони'},
                }
                pkt = ScenePacket('s1', 'Плац', ['ingrid', 'leonie'], [], 'Подготовка к вылазке')
                out = PromptV2(camp).build(
                    state=state, cards=cards, events=[], packet=pkt,
                    player_action='Проверяю ремни.', history=[], current_day='1180-06-02',
                )
                self.assertIn('- Одежда (Походный доспех): Кожаная кираса и плащ.', out.stable_block)
                self.assertIn('* Внешность: Светлая коса, бирюзовые глаза.', out.stable_block)
                self.assertIn('* Текущий наряд (Латы пегаса): Серебристый нагрудник Галатеи.', out.stable_block)
                self.assertIn('Броня всадницы', out.stable_block)

                # Image prompt includes Ingrid's appearance+wardrobe even with EMPTY npc_states,
                # and marks scene clothing override cleanly when npc_state.clothing exists.
                img_req = {
                    'messages': [{
                        'role': 'user',
                        'content': 'Passage: Ингрид и Леони стоят на плацу.\nWrite an English image prompt for an anime illustration.',
                    }]
                }
                patched_img = prepare_image_prompt_request(
                    img_req,
                    state=state,
                    cards=cards,
                    campaign=camp,
                    npc_states={'leonie': {'clothing': 'Плащ накинут сверху в дождь'}},
                    present_actors=['ingrid', 'leonie'],
                    clock_info={'date': '1180-06-02', 'time': '10:00'},
                    place_key='Плац',
                )
                uc = patched_img['messages'][-1]['content']
                self.assertIn('Походный доспех — Кожаная кираса и плащ.', uc)
                self.assertIn('Appearance (AUTHORITATIVE): Светлая коса, бирюзовые глаза.', uc)
                self.assertIn('Wardrobe outfit (Латы пегаса, AUTHORITATIVE): Серебристый нагрудник Галатеи.', uc)
                self.assertIn('Current scene clothing override: Плащ накинут сверху в дождь', uc)

                # Director context includes appearance & outfit
                dctx = context_for_scene(
                    pipe, state=state, cards=cards, events=[], actors=['ingrid'],
                    place='Плац', day='1180-06-02', turns=[], brief={'marks': []}, prompt='',
                )
                ing_obj = dctx['present'][0]
                self.assertIn('Светлая коса', ing_obj['appearance'])
                self.assertIn('Латы пегаса', ing_obj['outfit'])
            finally:
                db.close()

    def test_panel_api_wardrobe_crud_switch_batch_and_extract_air(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'campaign.json').write_text(
                '{"id":"f","title":"F","protagonist":{"id":"aiden","name":"Айден"}}',
                encoding='utf-8',
            )
            db = open_store(root / 'neon.sqlite3', create=True, shared=True)
            try:
                def fake_llm(role, route, body):
                    self.assertEqual(role, 'utility')
                    return {
                        'choices': [{
                            'message': {
                                'content': json.dumps({
                                    'appearance': 'Светлые волосы в косе, бирюзовые глаза.',
                                    'outfit_name': 'Парадный мундир',
                                    'outfit_tag': 'study',
                                    'outfit_text': 'Чёрный мундир с золотым кантом.',
                                }, ensure_ascii=False)
                            }
                        }]
                    }

                pipe = TurnPipeline(db, load_campaign(root), PresetStore(root / 'presets.json'), llm_caller=fake_llm)
                api = PanelApi(pipe, None)

                # Seed a card + one adapted AIR call containing `[Ингрид details: ...]`
                req_blob = {
                    'messages': [{
                        'role': 'user',
                        'content': json.dumps({
                            'scenario_context': (
                                '[Ингрид details: Светлые волосы в косе, бирюзовые глаза. '
                                'Чёрный мундир с золотым кантом. (Opinion of you: positive) (Health: 100/100)]'
                            )
                        }, ensure_ascii=False),
                    }]
                }

                def after_seed(cid):
                    db.execute(
                        "INSERT INTO calls(id, seq, commit_id, adapted, status, request_node, created_at) "
                        "VALUES('c_air', 1, ?, 1, 'ok', ?, '2026-12-22T00:00:00Z')",
                        (cid, node_text(pipe.tree.put(req_blob))),
                    )

                def seed(state):
                    state['characters']['sheets']['ingrid'] = {'name': 'Ингрид'}
                    state['characters']['baselines']['ingrid'] = {'enabled': True, 'character': 'Честная.'}

                write_commit(db, pipe.tree, seed, after=after_seed, lock=pipe.db_lock)

                # 1. Extract & split from AIR
                code, extracted = api._character_extract_air_visual({'actor_id': 'ingrid'})
                self.assertEqual(code, 200)
                self.assertEqual(extracted['appearance'], 'Светлые волосы в косе, бирюзовые глаза.')
                self.assertEqual(extracted['outfit']['name'], 'Парадный мундир')
                self.assertEqual(extracted['outfit']['tag'], 'study')

                # 2. Save visual for Ingrid WITHOUT clobbering baseline enabled/character!
                code, _ = api._character_save_visual({
                    'actor_id': 'ingrid',
                    'visual_override_enabled': True,
                    'appearance': extracted['appearance'],
                    'wardrobe': [
                        {'id': 'ing_study', 'name': 'Мундир', 'tag': 'study', 'text': 'Мундир академии.'},
                        {'id': 'ing_combat', 'name': 'Доспех пегаса', 'tag': 'combat', 'text': 'Лёгкие латы.'},
                    ],
                    'active_outfit_id': 'ing_study',
                })
                self.assertEqual(code, 200)
                bl = pipe.view.state(active_commit(db))['characters']['baselines']['ingrid']
                self.assertTrue(bl['enabled'])
                self.assertEqual(bl['character'], 'Честная.')
                self.assertEqual(bl['active_outfit_id'], 'ing_study')

                # 3. Save protagonist wardrobe -> syncs `outfit.text`
                code, _ = api._protagonist_save_wardrobe({
                    'wardrobe': [
                        {'id': 'pc_study', 'name': 'Учительский', 'tag': 'study', 'text': 'Белая рубаха и жилет.'},
                        {'id': 'pc_combat', 'name': 'Боевой', 'tag': 'combat', 'text': 'Чёрный колет и кираса.'},
                    ],
                    'active_outfit_id': 'pc_study',
                })
                self.assertEqual(code, 200)
                pc_info = api._get_protagonist()
                self.assertEqual(pc_info['status']['outfit']['text'], 'Белая рубаха и жилет.')

                # 4. Batch-switch scene to `combat`
                code, res_batch = api._wardrobe_batch_tag({
                    'tag': 'combat',
                    'actor_ids': ['ingrid', 'unknown_npc'],
                    'include_protagonist': True,
                })
                self.assertEqual(code, 200)
                switched_ids = {x['actor_id'] for x in res_batch['switched']}
                self.assertEqual(switched_ids, {'aiden', 'ingrid'})
                self.assertEqual(res_batch['skipped'], ['unknown_npc'])
                self.assertEqual(api._get_protagonist()['status']['outfit']['text'], 'Чёрный колет и кираса.')
                self.assertEqual(
                    pipe.view.state(active_commit(db))['characters']['baselines']['ingrid']['active_outfit_id'],
                    'ing_combat',
                )

                # 5. Individual switch back to `study`
                code, sw = api._wardrobe_switch({'actor_id': 'ingrid', 'outfit_id': 'ing_study'})
                self.assertEqual(code, 200)
                self.assertEqual(sw['outfit_name'], 'Мундир')
                self.assertEqual(
                    pipe.view.state(active_commit(db))['characters']['baselines']['ingrid']['active_outfit_id'],
                    'ing_study',
                )
            finally:
                db.close()

    def test_image_prompt_undressed_guard_avoids_false_positives(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'campaign.json').write_text(
                '{"id":"f","title":"F","protagonist":{"id":"aiden","name":"Айден"}}',
                encoding='utf-8',
            )
            camp = load_campaign(root)
            base_state = {
                'characters': {
                    'protagonist_sheet': {
                        'outfit': {'text': 'В белой рубахе и штанах.'},
                    },
                    'baselines': {},
                }
            }
            # False positive words in Passage: снаряжение, красная, обнажённая щиколотка
            req_fp = {
                'messages': [{
                    'role': 'user',
                    'content': (
                        'Passage: Айден проверяет снаряжение, а Байлет поправляет красная лента и в разрезе видна обнажённая щиколотка.\n'
                        'Write an English image prompt for an anime illustration.'
                    ),
                }]
            }
            out_fp = prepare_image_prompt_request(
                req_fp, state=base_state, cards={}, campaign=camp,
                clock_info={'date': '1180-06-02', 'time': '13:00'}, place_key='Салон',
            )
            self.assertNotIn('currently undressed', out_fp['messages'][-1]['content'])

            # True positive: bathhouse / explicit undressed outfit
            req_tp = {
                'messages': [{
                    'role': 'user',
                    'content': (
                        'Passage: Айден отдыхает в парной.\n'
                        'Write an English image prompt for an anime illustration.'
                    ),
                }]
            }
            out_tp = prepare_image_prompt_request(
                req_tp, state=base_state, cards={}, campaign=camp,
                clock_info={'date': '1180-06-02', 'time': '20:00'}, place_key='Парная',
            )
            self.assertIn('currently undressed', out_tp['messages'][-1]['content'])

            undressed_state = {
                'characters': {
                    'protagonist_sheet': {
                        'outfit': {'text': 'Пижама в полоску.'},
                    },
                    'baselines': {},
                }
            }
            out_tp2 = prepare_image_prompt_request(
                req_fp, state=undressed_state, cards={}, campaign=camp,
                clock_info={'date': '1180-06-02', 'time': '22:00'}, place_key='Комната',
            )
            self.assertIn('currently undressed', out_tp2['messages'][-1]['content'])

    def test_gear_pipeline_strip_hidden_rules_and_batch_presets(self):
        from connector_neon.air.baseline_filter import strip_native_equipped_items

        native = (
            'Your currently equipped items: Полуторник "Клык", Цепь Золотых Волков.\n\n'
            'Current datetime: 1180-06-02 10:00\n'
            '[Current location: Courtyard]\n'
            '[Characters in this location: Ingrid]'
        )
        cleaned, cnt = strip_native_equipped_items(native)
        self.assertEqual(cnt, 1)
        self.assertNotIn('Your currently equipped items:', cleaned)
        self.assertIn('Current datetime: 1180-06-02 10:00', cleaned)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'campaign.json').write_text(
                '{"id":"f","title":"F","protagonist":{"id":"aiden","name":"Айден"}}',
                encoding='utf-8',
            )
            camp = load_campaign(root)
            db = open_store(root / 'neon.sqlite3', create=True, shared=True)
            try:
                seen: dict[str, str] = {}

                def fake_llm(role, route, body):
                    seen[role] = body['messages'][-1]['content']
                    if role == 'arbiter':
                        return {'choices': [{'message': {'content': json.dumps({'plausibility': 'trivial', 'reason': 'ok'})}}]}
                    if role == 'writer':
                        return {'choices': [{'message': {'content': 'Ингрид кивнула.'}}]}
                    return {'choices': [{'message': {'content': json.dumps({
                        'story': 'Ингрид кивнула.',
                        'resolution': {'plausibility': 'trivial'},
                        'api': {},
                        'meta': {'time_passed': '1 minute'},
                    })}}]}

                pipe = TurnPipeline(db, camp, PresetStore(root / 'presets.json'), llm_caller=fake_llm)
                api = PanelApi(pipe, None)

                # Save protagonist gear & hide native `Your currently equipped items:` from Writer
                code, _ = api._protagonist_save_gear({
                    'gear_replace_native': True,
                    'gear': [
                        {'id': 'g_sword', 'name': 'Клык', 'text': 'На поясе', 'tags': ['combat'], 'hidden': False, 'equipped': True},
                        {'id': 'g_dagger', 'name': 'Коготь', 'text': 'В голенище', 'tags': ['combat', 'stealth'], 'hidden': True, 'equipped': True},
                        {'id': 'g_cloak', 'name': 'Волчий плащ', 'text': 'На плечах', 'tags': ['travel'], 'hidden': False, 'equipped': False},
                        {'id': 'g_bracelet', 'name': 'Агатовый браслет', 'text': 'На запястье', 'tags': ['everyday'], 'hidden': False, 'equipped': True},
                    ],
                })
                self.assertEqual(code, 200)

                # Save NPC gear (even without visual_override_enabled!)
                code, _ = api._character_save_gear({
                    'actor_id': 'ingrid',
                    'gear': [
                        {'id': 'i_spear', 'name': 'Боевое копьё', 'text': 'За спиной', 'tags': ['combat'], 'hidden': False, 'equipped': True},
                        {'id': 'i_train', 'name': 'Учебное копьё', 'text': 'В руке', 'tags': ['training'], 'hidden': False, 'equipped': False},
                    ],
                })
                self.assertEqual(code, 200)

                # End-to-end turn: Arbiter sees native line, Writer does NOT, both see Neon gear
                pipe.complete({'messages': [{'role': 'user', 'content': json.dumps({
                    'scenario_context': native,
                    'conversation_history': [],
                    'player_input': 'Осматриваю плац.',
                })}]})
                arb_p = json.loads(seen['arbiter'])
                wr_sc = json.loads(seen['writer'])['scenario_context']
                self.assertIn('Your currently equipped items:', arb_p['native_state_excerpt'])
                self.assertIn('[СНАРЯЖЕНИЕ И ОРУЖИЕ (Айден) СЕЙЧАС]', arb_p['scene_excerpt'])
                self.assertNotIn('Your currently equipped items:', wr_sc)
                self.assertIn('Клык (На поясе)', wr_sc)
                self.assertIn('Коготь (В голенище) [скрыто под одеждой]', wr_sc)
                self.assertNotIn('Волчий плащ', wr_sc)
                self.assertIn('Боевое копьё (За спиной)', wr_sc)

                # Image prompt: visible gear included, hidden dagger EXCLUDED!
                state_now = pipe.view.state(active_commit(db))
                img_out = prepare_image_prompt_request(
                    {'messages': [{'role': 'user', 'content': 'Passage: Айден и Ингрид стоят на плацу.\nWrite an English image prompt for an anime illustration.'}]},
                    state=state_now,
                    cards={'ingrid': {'name': 'Ингрид'}},
                    campaign=camp,
                    present_actors=['ingrid'],
                    clock_info={'date': '1180-06-02', 'time': '10:00'},
                    place_key='Плац',
                )
                img_txt = img_out['messages'][-1]['content']
                self.assertIn('Клык (На поясе)', img_txt)
                self.assertNotIn('Коготь', img_txt)
                self.assertIn('Боевое копьё (За спиной)', img_txt)

                # Batch presets: travel adds cloak without stripping sword
                api._gear_batch_preset({'mode': 'travel', 'actor_ids': ['ingrid'], 'include_protagonist': True})
                pc_g = {g['id']: g['equipped'] for g in api._get_protagonist()['status']['gear']}
                self.assertTrue(pc_g['g_cloak'])
                self.assertTrue(pc_g['g_sword'])

                # training enables Ingrid's training spear and disables combat weapons (keeps everyday & cloak)
                api._gear_batch_preset({'mode': 'training', 'actor_ids': ['ingrid'], 'include_protagonist': True})
                pc_g = {g['id']: g['equipped'] for g in api._get_protagonist()['status']['gear']}
                ing_g = {g['id']: g['equipped'] for g in pipe.view.state(active_commit(db))['characters']['baselines']['ingrid']['gear']}
                self.assertFalse(pc_g['g_sword'])
                self.assertTrue(pc_g['g_bracelet'])
                self.assertTrue(pc_g['g_cloak'])
                self.assertTrue(ing_g['i_train'])
                self.assertFalse(ing_g['i_spear'])

                # stealth turns on hidden dagger and turns off training/combat
                api._gear_batch_preset({'mode': 'stealth', 'actor_ids': ['ingrid'], 'include_protagonist': True})
                pc_g = {g['id']: g['equipped'] for g in api._get_protagonist()['status']['gear']}
                ing_g = {g['id']: g['equipped'] for g in pipe.view.state(active_commit(db))['characters']['baselines']['ingrid']['gear']}
                self.assertTrue(pc_g['g_dagger'])
                self.assertFalse(pc_g['g_sword'])
                self.assertFalse(ing_g['i_train'])

                # unarm keeps ONLY `everyday` items
                api._gear_batch_preset({'mode': 'unarm', 'actor_ids': ['ingrid'], 'include_protagonist': True})
                pc_g = {g['id']: g['equipped'] for g in api._get_protagonist()['status']['gear']}
                ing_g = {g['id']: g['equipped'] for g in pipe.view.state(active_commit(db))['characters']['baselines']['ingrid']['gear']}
                self.assertEqual(pc_g, {'g_sword': False, 'g_dagger': False, 'g_cloak': False, 'g_bracelet': True})
                self.assertEqual(ing_g, {'i_spear': False, 'i_train': False})

                # Image prompt with ALL Ingrid gear off -> explicit NONE
                state_unarm = pipe.view.state(active_commit(db))
                img_unarm = prepare_image_prompt_request(
                    {'messages': [{'role': 'user', 'content': 'Passage: Ингрид стоит в холле.\nWrite an English image prompt for an anime illustration.'}]},
                    state=state_unarm,
                    cards={'ingrid': {'name': 'Ингрид'}},
                    campaign=camp,
                    present_actors=['ingrid'],
                    clock_info={'date': '1180-06-02', 'time': '12:00'},
                    place_key='Холл',
                )
                self.assertIn('NONE (unarmed, no visible weapons/armor)', img_unarm['messages'][-1]['content'])

                # Toggle single item back on
                code, tog = api._gear_toggle({'actor_id': 'aiden', 'item_id': 'g_sword', 'equipped': True})
                self.assertEqual(code, 200)
                self.assertTrue(tog['equipped'])
                self.assertEqual(tog['item_name'], 'Клык')
            finally:
                db.close()


if __name__ == '__main__':
    unittest.main()
