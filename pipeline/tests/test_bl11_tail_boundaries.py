"""A weekday beside a wrongly printed year says which year is meant (BL11)."""
from datetime import date
from pathlib import Path
import sys
import unittest

PIPELINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPELINE))
import extractor as ex
from extractor import chunk_is_beyond_window

class WeekdayContradictedYearTests(unittest.TestCase):
    def test_cards_are_read_in_the_year_their_weekday_names(self):
        # September 28 is a Monday in 2026, not in 2027.
        cards = '\n'.join(f'### [Show {i}](https://example.test/{i})\n#### Monday, September 28, 2027\n7pm'
                          for i in range(4))
        self.assertFalse(chunk_is_beyond_window(cards, date(2026, 9, 28)))
        real = cards.replace('Monday, September 28', 'Tuesday, September 28')
        self.assertTrue(chunk_is_beyond_window(real, date(2026, 9, 28)))

    def test_a_weekday_typo_does_not_move_the_year(self):
        # March 6, 2027 is a Saturday; no adjacent
        # year makes March 6 a Sunday, so the printed year stands.
        self.assertEqual(ex._weekday_year_corrections('SUN, MAR 6, 2027 at 2PM'), [])
        self.assertEqual(ex._weekday_year_corrections('Monday, September 28, 2027'),
                         [(date(2027, 9, 28), date(2026, 9, 28))])


if __name__ == '__main__':
    unittest.main()
