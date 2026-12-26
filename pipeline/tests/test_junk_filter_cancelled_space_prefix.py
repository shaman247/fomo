"""Cancellation notices whose "CANCELLED" marker has no delimiter (fix1204).

`^cancell?ed\\s*[:|-—]` needed a delimiter, so "Canceled Fiber Arts" (NYPL),
"CANCELLED Homeschool Hangout" (BCCLS) and Caveat's "Cancelled Chris Redd"
reached the merge, and an en dash ("Cancelled – Cannabis Licensing", CB2) was
not a delimiter either.

Corpus audit 2026-12-04 over every event and crawl_event name containing
"cancel" (390 rows): 97 verdicts change (17 events, 80 crawl_events), all
cancellation notices; the "Canceled Comedy" show brand (Chelsea Table + Stage,
New York Comedy Club; 2 events, 5 crawl_events) is the only space-prefixed
title kept.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from processor import is_obvious_non_event, which_junk_rule  # noqa: E402


class TestCancelledSpacePrefix(unittest.TestCase):

    def test_space_only_prefix_notices_drop(self):
        for name, desc in (
            ('Canceled Fiber Arts', 'Are you a knitter? Do you like to crochet?'),
            ('CANCELLED Homeschool Hangout', 'Ages 10-14, please register'),
            ('Cancelled Chris Redd', 'A performance by Chicago-based talent Chris Redd.'),
            ('Cancelled Girl Scouts', 'No description available.'),
            ('Cancelled Seniors Committee Meeting', 'Cancelled. THIS MEETING IS IN-PERSON ONLY!'),
            ('Cancelled Session: Zumba at Night! - Register Under 11/18 Date', ''),
            ('Canceled Due to Forecasted Cloudy Skies: Sungazing in the Park', None),
            ('cancelled the Legend of You', 'Comedy meets catharsis.'),
        ):
            with self.subTest(name=name):
                self.assertTrue(is_obvious_non_event(name, desc))

    def test_all_caps_marker_echoed_in_body_still_drops(self):
        name = 'CANCELLED NEW DATE AND TIME: "Understanding Toddler Behavior"'
        desc = 'CANCELLED NEW DATE AND TIME. Join guest speaker Victoria Dahms.'
        self.assertTrue(is_obvious_non_event(name, desc))

    def test_bracketed_prefix_drops(self):
        # Pioneer Works calendar 2026-12-07: "[Cancelled] Son Lux".
        self.assertTrue(is_obvious_non_event('[Cancelled] Son Lux', 'x'))
        self.assertTrue(is_obvious_non_event('[Cancelled] Press Play 2026', None))
        self.assertTrue(is_obvious_non_event('(Canceled) Toddler Time', ''))

    def test_en_dash_delimiter_drops(self):
        self.assertTrue(is_obvious_non_event('Cancelled – Cannabis Licensing', ''))
        self.assertTrue(is_obvious_non_event('CANCELLED – Italo Calvino and AI: Words and Jazz', 'x'))
        self.assertTrue(is_obvious_non_event(
            'Arts, Culture, Education & Schools Committee (ACES) – Canceled', ''))

    def test_canceled_comedy_brand_survives(self):
        """Chelsea Table + Stage / New York Comedy Club show brand, verified on
        both live pages 2026-12-04 ("Canceled Comedy delivers a high-energy show")."""
        self.assertFalse(is_obvious_non_event(
            'Canceled Comedy',
            'Canceled Comedy is a full comedy experience: a Happy Hour, a curated '
            'stand-up comedy show and an After Party.'))
        self.assertFalse(is_obvious_non_event(
            'Canceled Comedy ft: Keith Robinson, Matt Richards',
            'Canceled Comedy brings some of NYC’s funniest comedians to New York Comedy Club.'))

    def test_title_words_survive(self):
        self.assertFalse(is_obvious_non_event('Cancelled Plans: A Comedy Night',
                                              'Stand-up about flaky friends.'))
        self.assertFalse(is_obvious_non_event('Cancel Culture: A Panel', 'A discussion.'))

    def test_description_names_the_brand_without_a_notice(self):
        name = 'Cancelled Kings: A New Play'
        self.assertFalse(is_obvious_non_event(
            name, 'Cancelled Kings follows three monarchs who lose their thrones online.'))
        # The same body plus a cancellation sentence is a notice again.
        self.assertTrue(is_obvious_non_event(
            name, 'Cancelled Kings follows three monarchs. This performance has been cancelled.'))

    def test_rule_label(self):
        self.assertEqual(which_junk_rule('Canceled Teen Trivia', 'This event has been canceled.'),
                         'cancelled_space_prefix')

    def test_word_inside_title_untouched(self):
        self.assertFalse(is_obvious_non_event('The Cancelled Show Reunion', 'A reunion.'))
        self.assertFalse(is_obvious_non_event('Cancelled', ''))


if __name__ == '__main__':
    unittest.main()
