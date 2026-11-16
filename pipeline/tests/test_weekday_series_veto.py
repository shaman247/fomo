"""Weekday-sibling party series must not fuse (mtsproductions w4947, 2026-11-12/16)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import merger


class WeekdaySeriesVetoTests(unittest.TestCase):

    def test_disjoint_weekday_titles_are_different_events(self):
        for a, b in [
            ('Friday Nights @ PETITE NYC – Friday Night Party',
             'Saturday Nights @ PETITE NYC – Saturday Night Party'),
            ("Loosie's Saturday NYC", "Loosie's Sunday Service NYC"),
            ('The Cafe Wha? House Band | Friday Set 2 | 11:45 pm',
             'The Cafe Wha? House Band | Saturday Set 2 | 11:45 pm'),
        ]:
            with self.subTest(a=a):
                self.assertTrue(merger._weekday_series_differ(a, b))
                self.assertTrue(merger.is_false_positive(a, b))
                self.assertFalse(merger.are_names_similar(a, b))

    def test_shared_day_ranges_abbreviations_and_one_sided_days_still_match(self):
        for a, b in [
            ('Fri & Sat Live Jazz', 'Friday Live Jazz'),            # abbreviations ignored
            ('Friday & Saturday Nights @ X', 'Saturday Nights @ X'),
            ('Thursday-Saturday Brunch', 'Friday Brunch'),           # range covers Friday
            ('Saturday through Monday Market', 'Sunday Market'),     # wraps the week
            ('Salsa Night', 'Friday Salsa Night'),                   # one side only
            ('Sat Nam Kundalini Yoga', 'Sunday Kundalini Yoga'),
            ('Saturdays at the Studio', 'Saturday at the Studio'),   # plural
        ]:
            with self.subTest(a=a):
                self.assertFalse(merger._weekday_series_differ(a, b))

    def test_named_weekdays(self):
        self.assertEqual(merger._named_weekdays('Thursday–Saturday Brunch'),
                         {'thursday', 'friday', 'saturday'})
        self.assertEqual(merger._named_weekdays('Sunday to Monday'), {'sunday', 'monday'})
        self.assertEqual(merger._named_weekdays('Sundays & Wednesdays'), {'sunday', 'wednesday'})
        self.assertEqual(merger._named_weekdays(None), set())


if __name__ == '__main__':
    unittest.main()
