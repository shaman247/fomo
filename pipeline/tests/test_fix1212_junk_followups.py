"""Junk-filter follow-ups from the fix1212 verification re-crawl (2026-12-12).

Reviewers skipped two shapes by hand that the filter let through:
  * AMC Empire 25 lists "Private Theatre Rental" screenings in its public
    showtime grid (corpus: 1 event + 4 crawl_events, all rentals);
  * BCCLS "Drop-in Mahjong CANCELLED" -- an upper-case suffix marker with only a
    space before it (corpus: 1 event + 3 crawl_events, all notices).
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from processor import is_obvious_non_event  # noqa: E402


class TestPrivateTheatreRental(unittest.TestCase):

    def test_rentals_drop(self):
        for name in ('Private Theatre Rental',
                     'Spider-Man: Brand New Day: Private Theatre Rental',
                     'Forgotten Island: Private Theater Rental',
                     'Private Screening Booking'):
            with self.subTest(name=name):
                self.assertTrue(is_obvious_non_event(name, ''))

    def test_public_screenings_survive(self):
        for name in ('Private Lives', 'The Private Theatre of Ingmar Bergman',
                     'Avengers: Doomsday', 'Screening: Rental Family'):
            with self.subTest(name=name):
                self.assertFalse(is_obvious_non_event(name, 'A film screening.'))


class TestCancelledCapsSuffix(unittest.TestCase):

    def test_caps_suffix_notices_drop(self):
        for name in ('Drop-in Mahjong CANCELLED', 'Halloween + The Keep CANCELLED',
                     'Little Lemon Productions Sings: Childhood Dream Roles CANCELLED',
                     'Story Time CANCELED!'):
            with self.subTest(name=name):
                self.assertTrue(is_obvious_non_event(name, 'Weekly drop-in game.'))

    def test_title_case_and_bare_word_survive(self):
        for name in ('Plans Cancelled', 'Get Canceled', 'CANCELLED',
                     'The Cancelled Comedy Hour'):
            with self.subTest(name=name):
                self.assertFalse(is_obvious_non_event(name, 'A comedy show.'))


if __name__ == '__main__':
    unittest.main()
