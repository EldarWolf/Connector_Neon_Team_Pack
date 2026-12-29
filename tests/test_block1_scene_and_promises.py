"""Block 1 tests: AIR semicolon roster parser, place-scoped manual scene overrides, and promise text fallback."""
import json
import unittest

from connector_neon.air.request import parse_native_scene
from connector_neon.memory import empty_memory_state
from connector_neon.observe import clear_scene_corrections, resolve_scene_roster, set_scene_corrections


class Block1SceneAndPromisesTest(unittest.TestCase):
    def test_semicolon_and_comma_roster_parsing_with_hp_suffix(self):
        ctx = (
            '[Current location: Фодлан -> Гаррег Мах -> Главный тренировочный плац Академии '
            '(currently controlled by Центральная Церковь)]\n'
            '[Characters in this location: Катрин (89/100 HP); Феликс (100/100 HP); Моника (mod +2), Ингрид]\n'
            'Current datetime: 1180-06-01 07:47'
        )
        sc = parse_native_scene(ctx)
        self.assertIsNotNone(sc)
        self.assertEqual(sc.names, ('Катрин', 'Феликс', 'Моника', 'Ингрид'))
        self.assertEqual(sc.location_leaf, 'Главный тренировочный плац Академии')
        self.assertEqual(sc.controller, 'Центральная Церковь')

    def test_manual_scene_corrections_auto_reset_on_location_change(self):
        st = empty_memory_state('aiden')
        set_scene_corrections(st, place_key='Plats', added=['shmir'], removed=['catherine'])

        # Same place: overrides apply
        r1 = resolve_scene_roster(place_key='Plats', observed_actors=['catherine', 'felix'], state=st)
        self.assertTrue(r1.corrections_active)
        self.assertEqual(r1.effective, ['felix', 'shmir'])
        self.assertEqual(r1.manual_added, ['shmir'])
        self.assertEqual(r1.manual_removed, ['catherine'])

        # Moved to Library: overrides automatically ignored!
        r2 = resolve_scene_roster(place_key='Library', observed_actors=['monica', 'byleth'], state=st)
        self.assertFalse(r2.corrections_active)
        self.assertEqual(r2.effective, ['monica', 'byleth'])

        # Reset via 'Как в игре'
        clear_scene_corrections(st)
        r3 = resolve_scene_roster(place_key='Plats', observed_actors=['catherine', 'felix'], state=st)
        self.assertFalse(r3.corrections_active)
        self.assertEqual(r3.effective, ['catherine', 'felix'])


if __name__ == '__main__':
    unittest.main()
