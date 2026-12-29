"""Stage 2 tests: two-layer npc_state, 3-job corrector with pin guard, and two-level initiative."""
import unittest

from connector_neon.director import (
    apply_corrector_mark,
    apply_npc_state_updates,
    decide_initiative,
    replay_npc_states,
)
from connector_neon.observe.ledger import story_keys


class DirectorV2Test(unittest.TestCase):
    def test_two_layer_npc_state_keeps_clothing_across_rooms_and_ttl_interest(self):
        s1 = apply_npc_state_updates(
            {},
            {'monica': {'clothing': 'синий плащ', 'condition': 'устала', 'items': 'папка', 'position': 'у окна', 'interest': 'хочет извиниться', 'talk_to': 'aiden'}},
        )
        # Next turn in same room: interest TTL decrements from 3 -> 2 (still alive!)
        s2 = apply_npc_state_updates(s1, {}, room_changed=False)
        self.assertEqual(s2['monica']['interest'], 'хочет извиниться')
        self.assertEqual(s2['monica']['interest_ttl'], 2)

        # Move to another room: position/activity/interest clear, clothing/condition/items SURVIVE!
        s3 = apply_npc_state_updates(s2, {}, room_changed=True)
        self.assertEqual(s3['monica']['clothing'], 'синий плащ')
        self.assertEqual(s3['monica']['condition'], 'устала')
        self.assertEqual(s3['monica']['items'], 'папка')
        self.assertEqual(s3['monica']['position'], '')
        self.assertEqual(s3['monica']['interest'], '')

    def test_corrector_quote_guard_pin_protection_and_undo_replay(self):
        brief = {
            'beats': [
                {'id': 'b1', 'text': 'Передать письмо', 'pinned': False, 'status': 'now'},
                {'id': 'b2', 'text': 'Важный поворот автора', 'pinned': True, 'status': 'next'},
                {'id': 'b3', 'text': 'Незакреплённый финал', 'pinned': False, 'status': 'next'},
            ],
            'marks': [],
        }
        story = 'Моника протянула запечатанный конверт и отступила к двери, сжимая край плаща.'
        updated = apply_corrector_mark(
            brief,
            call_id='c1',
            story=story,
            place_key='Hall',
            day='1180-06-12',
            raw_output={
                'beat_progress': {'status': 'done', 'quote': 'протянула запечатанный конверт'},
                'replan_future': [{'id': 'b3', 'text': 'Новый шаг после письма',
                                   'completion': 'Моника вышла.', 'quote': 'отступила к двери'}],
                'npc_state': {
                    'monica': {'position': 'у двери', 'clothing': 'тёмный плащ', 'quote': 'отступила к двери'},
                    'ghost': {'position': 'на крыше', 'quote': 'несуществующая цитата в тексте'},
                },
            },
        )
        # b1 marked done, b2 pinned and promoted, b3 revised in place.
        statuses = {b['id']: b['status'] for b in updated['beats']}
        self.assertEqual(statuses['b1'], 'done')
        self.assertEqual(statuses['b2'], 'now')
        self.assertEqual(statuses['b3'], 'next')
        self.assertEqual(updated['beats'][2]['completion'], 'Моника вышла.')
        self.assertTrue(any(b['text'] == 'Новый шаг после письма' for b in updated['beats']))

        # Replaying marks on active branch includes monica, ignores hallucinated ghost
        sh, _ = story_keys(story)
        replayed = replay_npc_states(updated['marks'], active_story_hashes={sh})
        self.assertEqual(replayed['monica']['position'], 'у двери')
        self.assertNotIn('ghost', replayed)

        # Undo in AIR (story hash gone) reverts npc_state cleanly!
        reverted = replay_npc_states(updated['marks'], active_story_hashes={'other_hash'})
        self.assertEqual(reverted, {})

    def test_two_level_initiative_breathing_and_npc_to_npc(self):
        hooks = [{'id': 'h1', 'actor_id': 'felix', 'actor_name': 'Феликс', 'title': 'Спарринг', 'text': 'Обсудить технику', 'kind': 'initiative'}]
        names = {'felix': 'Феликс', 'ingrid': 'Ингрид'}

        # Direct address to Ingrid blocks initiative slot, keeps background ensemble allowed
        d1 = decide_initiative(
            present_actors=['felix', 'ingrid'],
            name_map=names,
            scene_tags=[],
            player_action='Спрашиваю Ингрид про дозор.',
            eligible_hooks=hooks,
            turns_since_last=5,
        )
        self.assertTrue(d1.background_ensemble_allowed)
        self.assertFalse(d1.slot_active)
        self.assertEqual(d1.reason, 'direct_address:ingrid')

        # Breathing window blocks slot when turns_since_last < 2
        d2 = decide_initiative(
            present_actors=['felix', 'ingrid'],
            name_map=names,
            scene_tags=[],
            player_action='Осматриваю двор.',
            eligible_hooks=hooks,
            turns_since_last=1,
        )
        self.assertFalse(d2.slot_active)
        self.assertTrue(d2.reason.startswith('breathing_window'))

        # Calm turn after breathing window grants NPC-to-NPC dialogue slot!
        d3 = decide_initiative(
            present_actors=['felix', 'ingrid'],
            name_map=names,
            scene_tags=[],
            player_action='Осматриваю двор.',
            eligible_hooks=hooks,
            turns_since_last=3,
        )
        self.assertTrue(d3.slot_active)
        self.assertEqual(d3.target_mode, 'npc_to_npc')
        self.assertEqual(d3.actor_id, 'felix')
        self.assertEqual(d3.partner_id, 'ingrid')

        # Regression: hook targeted strictly at protagonist (e.g. Shez -> Aiden) must NEVER drift onto Hubert!
        shez_hook = [{
            'id': 'h_shez',
            'actor_id': 'shez',
            'actor_name': 'Шез',
            'title': 'Шез хочет реванш на боевой стали',
            'text': 'Шез просила реванш против Айдена.',
            'target_ids': ['aiden'],
            'invite_private': True,
            'kind': 'topic',
        }]
        d4 = decide_initiative(
            present_actors=['hubert', 'shez'],
            name_map={'hubert': 'Хьюберт', 'shez': 'Шез'},
            scene_tags=[],
            player_action='Пью чай.',
            eligible_hooks=shez_hook,
            turns_since_last=5,
            protagonist_id='aiden',
            protagonist_name='Айден',
        )
        self.assertTrue(d4.slot_active)
        self.assertEqual(d4.target_mode, 'to_protagonist')
        self.assertEqual(d4.partner_id, '')

        # Explicit NPC-to-NPC target_ids routes to the exact target NPC, and blocks if target is absent
        from connector_neon.memory.hooks import is_hook_eligible
        eiri_hook = {'id': 'h_eiri', 'actor_id': 'eiri', 'target_ids': ['byleth'], 'title': 'Назвать стаей', 'text': 'Обратиться к Байлет'}
        ok_abs, reason_abs = is_hook_eligible(eiri_hook, present_actors=['eiri', 'hubert'], turn_seq=10, protagonist_id='aiden')
        self.assertFalse(ok_abs)
        self.assertEqual(reason_abs, 'target_absent')
        ok_pres, _ = is_hook_eligible(eiri_hook, present_actors=['eiri', 'byleth', 'hubert'], turn_seq=10, protagonist_id='aiden')
        self.assertTrue(ok_pres)
        d5 = decide_initiative(
            present_actors=['hubert', 'eiri', 'byleth'],
            name_map={'hubert': 'Хьюберт', 'eiri': 'Эйри', 'byleth': 'Байлет'},
            scene_tags=[],
            player_action='Смотрю в окно.',
            eligible_hooks=[{**eiri_hook, 'actor_name': 'Эйри'}],
            turns_since_last=5,
            protagonist_id='aiden',
            protagonist_name='Айден',
        )
        self.assertEqual(d5.target_mode, 'npc_to_npc')
        self.assertEqual(d5.partner_id, 'byleth')


if __name__ == '__main__':
    unittest.main()
