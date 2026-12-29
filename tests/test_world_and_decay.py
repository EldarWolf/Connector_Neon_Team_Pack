"""Tests for calibrated 7/3-day temporal decay (55% important floor, 20% cold cutoff), calendar, and location canonicalization."""
import unittest

from connector_neon.assemble import COLD_LIMIT, IMPORTANT_FLOOR, event_warmth, rank_episodes
from connector_neon.campaign.schema import CalendarConfig
from connector_neon.world import LocationCatalog, agenda_lines, clock_summary, normalize_location_reply


class WorldAndDecayTest(unittest.TestCase):
    def test_temporal_decay_important_floor_and_cold_cutoff(self):
        # 1. Important memory after 100 days MUST NOT drop below 0.55!
        imp = {'id': 1, 'text': 'Клятва у ворот', 'date': '1180-01-01', 'important': True}
        self.assertEqual(event_warmth(imp, '1180-05-01', leap_years=False), IMPORTANT_FLOOR)

        # 2. Ordinary event after 17 days drops below COLD_LIMIT (0.20)
        old_normal = {'id': 2, 'text': 'Обычный завтрак в столовой', 'date': '1180-05-01'}
        w_old = event_warmth(old_normal, '1180-05-18', leap_years=False)
        self.assertLess(w_old, COLD_LIMIT)

        # 3. Completed commitment cools faster (3-day half-life -> below 0.20 after 7 days)
        settled = {'id': 3, 'kind': 'commitment', 'status': 'completed', 'text': 'Принести мел', 'date': '1180-05-10'}
        self.assertLess(event_warmth(settled, '1180-05-17', leap_years=False), COLD_LIMIT)

        # 4. Ranking drops cold unrelated event, keeps important (>=55%) and pinned
        pinned = {'id': 4, 'text': 'Архивный указ', 'date': '1180-01-01', 'pinned': True}
        ranked = rank_episodes(
            [imp, old_normal, settled, pinned],
            query='Осматриваю двор.',
            present_actors=set(),
            protagonist_id='aiden',
            current_day='1180-05-25',
            leap_years=False,
        )
        ids = [ev['id'] for _, ev in ranked]
        self.assertIn(4, ids)  # pinned
        self.assertIn(1, ids)  # important floor 55%
        self.assertNotIn(2, ids)  # cold & unrelated
        self.assertNotIn(3, ids)  # settled & cold

        # 5. Direct topic match rescues cold event via tied_to_topic!
        rescued = rank_episodes(
            [old_normal],
            query='Вспоминаю тот завтрак в столовой.',
            present_actors=set(),
            protagonist_id='aiden',
            current_day='1180-05-25',
            leap_years=False,
        )
        self.assertEqual([ev['id'] for _, ev in rescued], [2])

    def test_calendar_weekday_anchor_and_agenda(self):
        cal = CalendarConfig(
            epoch_year=1180,
            leap_years=False,
            month_names=(
                'Луна Хранителя', 'Луна Пегаса', 'Луна Одиночества', 'Великая Древесная Луна',
                'Луна Арфы', 'Луна Гирлянд', 'Синяя Морская Луна', 'Зелёная Луна',
                'Конская Луна', 'Луна Виверны', 'Луна Красного Волка', 'Призрачная Луна',
            ),
            default_date='1180-05-20',
        )
        anchor = {'date': '1180-05-20', 'weekday': 0}  # Monday
        info = clock_summary('1180-05-22 14:00', cal, anchor=anchor)
        self.assertEqual(info['weekday'], 'Среда')
        self.assertIn('22 Луна Арфы 1180', info['human'])
        self.assertEqual(info['yesterday'], '1180-05-21')
        self.assertEqual(info['tomorrow'], '1180-05-23')

        sched = {
            'week': anchor,
            'entries': {
                'b1': {'id': 'b1', 'kind': 'birthday', 'repeat': 'yearly', 'title': 'ДР Байлет', 'date': '05-24', 'notice': 3, 'status': 'active'},
                'far': {'id': 'far', 'kind': 'feast', 'repeat': 'once', 'title': 'Далёкий праздник', 'date': '1180-08-01', 'notice': 3, 'status': 'active'},
            },
        }
        lines = agenda_lines(sched, '1180-05-22', cal)
        self.assertEqual(len(lines), 1)
        self.assertIn('ДР Байлет', lines[0])
        self.assertIn('через 2 дн.', lines[0])

    def test_location_catalog_canonicalization_and_ambiguity_safety(self):
        cat = LocationCatalog({
            'id': 'gm',
            'world': 'Фодлан',
            'region': 'Гаррег Мах',
            'nodes': [
                {'id': 'lib', 'parent_id': None, 'name': 'Библиотека', 'aliases': ['главная библиотека'], 'status': 'existing'},
                {'id': 'c1', 'parent_id': None, 'name': 'Коридор', 'aliases': [], 'status': 'existing'},
                {'id': 'c2', 'parent_id': 'lib', 'name': 'Коридор', 'aliases': [], 'status': 'existing'},
            ],
        })
        # Ambiguous leaf name must NOT be guessed silently
        st, _ = cat.resolve('Коридор')
        self.assertEqual(st, 'ambiguous')

        # Alias resolves cleanly and rewrites Hierarchy:
        reply = 'Hierarchy: Фодлан -> Гаррег Мах -> Главная библиотека\nDirection: north\nDistance: 1'
        norm = normalize_location_reply(reply, cat)
        self.assertIn('Hierarchy: Фодлан -> Гаррег Мах -> Библиотека', norm)


if __name__ == '__main__':
    unittest.main()
