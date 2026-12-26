"""Name matches that need a second witness (merger.weak_name_match_reason).

A meetup titled "South Park at Bryant Park's Winter Fest!" joined the season-long
"Winter Village in Bryant Park" (341136, 2026-12-14): three of its four words are
in the other title, two of them the park's own name.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import merger
from test_bl88_series_members import run_merge

MEETUP = "South Park at Bryant Park's Winter Fest!"
VILLAGE = 'Winter Village in Bryant Park'
PAGE = 'https://partiful.com/e/WKe4NlKqcqapi6sCoc7i'


class ReasonTests(unittest.TestCase):

    def reason(self, name1, name2, venue=''):
        words = merger.venue_name_words(venue)
        self.assertTrue(merger.are_names_similar(name1, name2), 'only similar names reach the rule')
        verdict = merger.weak_name_match_reason(name1, name2, words)
        self.assertEqual(verdict, merger.weak_name_match_reason(name2, name1, words))
        return verdict

    def test_names_that_need_a_witness(self):
        for name1, name2, venue, reason in [
            (MEETUP, VILLAGE, 'Bryant Park', 'venue words'),
            ('Storytime at Sunset Park Library', 'Toddler Time at Sunset Park Library',
             'Sunset Park Library', 'venue words'),
            # One title is only the venue.
            ('Dog Day at Inwood Greenmarket 2026', 'Inwood Greenmarket',
             'Inwood Greenmarket', 'venue words'),
            ("New Year's Day Sideshow", 'Coney Island Polar Bear Club New Year’s Day Plunge',
             'Coney Island USA', 'holiday words'),
            ('Christmas Eve Candlelight Service', 'Christmas Eve Family Service',
             'First Unitarian', 'holiday words'),
            ('Study Pals', 'Study Pals (Teen)', '', 'audience'),
            ('Cozy Reading Corner for Kids', 'Cozy Reading Corner for Tweens & Teens', '',
             'audience'),
            ('Story Studio with Brooke (Morning)', 'Story Studio with Brooke (Afternoon)', '',
             'part of day'),
            ('Bingo Buddies', 'Bingo Buddies Volunteers', '', 'volunteer'),
        ]:
            with self.subTest(name1=name1):
                self.assertEqual(self.reason(name1, name2, venue), reason)

    def test_names_that_stand_on_their_own(self):
        for name1, name2, venue in [
            ('Winter Village', VILLAGE, 'Bryant Park'),
            ('Bank of America Winter Village at Bryant Park', VILLAGE, 'Bryant Park'),
            # The rest is a weekday or a format word, not another program.
            ('Inwood Greenmarket Saturday', 'Inwood Greenmarket', 'Inwood Greenmarket'),
            ("New Year's Eve Concert", "New Year's Eve Concert for Peace", 'Cathedral'),
            # Only one publisher spells these audiences out.
            ('Citizenship Class', 'Citizenship Class for Adults', ''),
            ('Summer Reading Club', "Kids' Summer Reading Club", ''),
            ('Friday Jazz', 'Friday Evening Jazz', ''),
        ]:
            with self.subTest(name1=name1):
                self.assertIsNone(self.reason(name1, name2, venue))

    def test_equal_and_empty_names_are_not_judged(self):
        self.assertIsNone(merger.weak_name_match_reason(VILLAGE, VILLAGE.upper()))
        self.assertIsNone(merger.weak_name_match_reason('', VILLAGE))

    def test_weightless_words_only_matter_when_shared(self):
        words = merger.venue_name_words('Bryant Park')
        self.assertFalse(merger.are_names_similar(MEETUP, VILLAGE, weightless=words))
        self.assertTrue(merger.are_names_similar('Winter Village', VILLAGE, weightless=words))


class MergeTests(unittest.TestCase):
    """Through merge_crawl_events, at a venue named Bryant Park."""

    def merge(self, listing, event, **options):
        return run_merge([listing], [event], venue_name='Bryant Park', **options)

    def test_meetup_gets_its_own_event(self):
        links, out = self.merge((1, MEETUP, PAGE, [1], '2:30pm'),
                                (341136, VILLAGE, 0, [0, 1, 2], ''))
        self.assertEqual(links, {1: f'NEW:{MEETUP}'})
        self.assertIn('Weak-name veto (venue words): source 1', out)
        self.assertIn('Weak-name veto: 1 candidate(s) skipped', out)

    def test_a_shared_start_is_a_witness(self):
        links, _ = self.merge((1, MEETUP, PAGE, [1], '2:30pm'),
                              (341136, VILLAGE, 0, [0, 1], '2:30pm'))
        self.assertEqual(links, {1: 341136})

    def test_the_events_own_page_is_a_witness(self):
        links, _ = self.merge((1, MEETUP, PAGE, [1], '2:30pm'),
                              (341136, VILLAGE, 0, [1], ''), event_urls={341136: [PAGE]})
        self.assertEqual(links, {1: 341136})

    def test_a_listing_page_is_no_witness(self):
        links, _ = self.merge((1, MEETUP, PAGE, [1], '2:30pm'),
                              (341136, VILLAGE, 0, [1], ''), event_urls={341136: [PAGE]},
                              listing_urls=[PAGE])
        self.assertEqual(links, {1: f'NEW:{MEETUP}'})

    def test_the_exact_title_still_wins_without_a_witness(self):
        links, _ = run_merge(
            [(1, MEETUP, PAGE, [1], '2:30pm')],
            [(341136, VILLAGE, 0, [1], ''), (400000, MEETUP, 0, [1], '3pm')],
            venue_name='Bryant Park')
        self.assertEqual(links, {1: 400000})

    def test_volunteer_shift_beside_its_session(self):
        links, _ = self.merge((1, 'Bingo Buddies', 'https://x.org/event/2', [3], '11:15am'),
                              (300524, 'Bingo Buddies Volunteers', 0, [3], '11am'))
        self.assertEqual(links, {1: 'NEW:Bingo Buddies'})


if __name__ == '__main__':
    unittest.main()
