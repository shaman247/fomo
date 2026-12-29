"""A dateless "Ongoing" listing renews a stored open run (merger.extend_ongoing_open_run)."""

import os
import sys
import unittest
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import merger
import occurrence_provenance
import processor
from merge_harness import MergeTestCase
from merger import has_ongoing_run_signal, has_open_run_tag, plan_ongoing_run_extension

TODAY = date(2026, 11, 30)


def row(sd, ed=None, st='', et=''):
    return [(7, sd, st, ed, et)]


class SignalTests(unittest.TestCase):
    def test_explicit_signals(self):
        for text in ("Ongoing Art Lab where families create with recycled materials.",
                     "Now on view in the lobby", "Currently on display", "On-view through the garden",
                     "A permanent installation by Paula Hayes", "Long-term exhibition of the timeline"):
            self.assertTrue(has_ongoing_run_signal("Title", text), text)

    def test_no_signal(self):
        for text in ("No description available.", "A family art workshop.",
                     "The gallery is permanently closed.", "Ongoing until it closed in May",
                     "Past exhibitions: was on view in 2024", "", None):
            self.assertFalse(has_ongoing_run_signal("Title", text), text)

    def test_run_tags(self):
        self.assertTrue(has_open_run_tag(["Art", "Exhibition"]))
        self.assertTrue(has_open_run_tag(["On View"]))
        self.assertFalse(has_open_run_tag(["Art", "Family", "Kids"]))
        self.assertFalse(has_open_run_tag(None))
        self.assertIs(processor._OPEN_RUN_TAGS, occurrence_provenance.OPEN_RUN_TAGS)


class PlanTests(unittest.TestCase):
    def test_start_only_opening_gets_horizon(self):
        # Art Lab 246434: stored as its opening day, listing now says "Ongoing".
        self.assertEqual(
            plan_ongoing_run_extension(row(date(2026, 10, 19)), TODAY, TODAY),
            (7, date(2027, 1, 29)))
        self.assertEqual(
            plan_ongoing_run_extension(row(date(2026, 10, 19), date(2026, 10, 19)), TODAY, TODAY),
            (7, date(2027, 1, 29)))

    def test_synthesized_horizon_slides(self):
        self.assertEqual(
            plan_ongoing_run_extension(row(date(2026, 9, 1), date(2026, 12, 5)), TODAY, TODAY,
                                       end_owners=[True, True]),
            (7, date(2027, 1, 29)))

    def test_published_closing_date_is_never_moved(self):
        self.assertIsNone(
            plan_ongoing_run_extension(row(date(2026, 9, 1), date(2026, 12, 5)), TODAY, TODAY,
                                       end_owners=[True, False]))

    def test_unsourced_end_only_when_an_earlier_renewal(self):
        stored = row(date(2026, 10, 19), date(2027, 1, 19))  # 2026-11-20 + 60
        self.assertIsNone(plan_ongoing_run_extension(stored, TODAY, TODAY))
        self.assertIsNone(plan_ongoing_run_extension(
            stored, TODAY, TODAY, dateless_seen=[date(2026, 11, 1)]))
        self.assertEqual(
            plan_ongoing_run_extension(stored, TODAY, TODAY, dateless_seen=[date(2026, 11, 20)]),
            (7, date(2027, 1, 29)))

    def test_never_shortens_or_repeats(self):
        self.assertIsNone(plan_ongoing_run_extension(
            row(date(2026, 10, 19), date(2027, 1, 29)), TODAY, TODAY,
            dateless_seen=[TODAY]))

    def test_ordinary_events_untouched(self):
        # timed session, future opening, several rows, no rows, no observation date
        self.assertIsNone(plan_ongoing_run_extension(row(date(2026, 10, 19), st='7pm'), TODAY, TODAY))
        self.assertIsNone(plan_ongoing_run_extension(row(date(2026, 12, 19)), TODAY, TODAY))
        two = row(date(2026, 10, 19)) + row(date(2026, 10, 26))
        self.assertIsNone(plan_ongoing_run_extension(two, TODAY, TODAY))
        self.assertIsNone(plan_ongoing_run_extension([], TODAY, TODAY))
        self.assertIsNone(plan_ongoing_run_extension(row(date(2026, 10, 19)), None, TODAY))

    def test_stale_observation_does_not_revive(self):
        self.assertIsNone(plan_ongoing_run_extension(
            row(date(2026, 5, 1)), date(2026, 6, 1), TODAY))


class WiringTests(unittest.TestCase):
    def test_requires_signal_before_any_query(self):
        class NoQueries:
            def execute(self, *a, **k):
                raise AssertionError('queried without an ongoing signal')
        self.assertIsNone(merger.extend_ongoing_open_run(
            NoQueries(), 1, 2, 'Jazz Night', 'A concert.', TODAY))


class AlternatingListingTests(MergeTestCase):
    """BL12: a site prints "Mar 8, 2025–ongoing", and some crawls miss the date."""
    START = date(2025, 3, 8)

    def setUp(self):
        super().setUp()
        self.hall = self.world.location('Museum')
        self.site = self.world.website('Museum', 'https://museum.example/calendar')

    def crawl(self, days_ago, dated, end=None):
        crawl = self.world.crawl(self.site, days_ago=days_ago)
        horizon = self.world.day(60 - days_ago)
        raw = None
        if dated and end is None:
            raw = {occurrence_provenance.PROVENANCE_KEY: {
                'version': occurrence_provenance.VERSION, 'entries': [],
                'endpoints': [{'slot': [str(self.START), '', str(horizon), ''],
                               'kind': occurrence_provenance.END_OPEN_RUN_HORIZON}]}}
        self.world.listing(
            crawl, 'Atrium Mural', [(self.START, None, end or horizon)] if dated else [],
            tags=['Art', 'Exhibition'], raw=raw, url='https://museum.example/exhibitions/1',
            location_id=self.hall, description='Ongoing mural in the atrium.')
        self.world.merge()

    def spans(self):
        return self.world.rows('SELECT start_date, end_date FROM event_occurrences ORDER BY end_date')

    def test_a_dated_listing_replaces_the_renewed_end(self):
        self.crawl(8, True)
        self.crawl(6, False)
        self.assertEqual(self.spans(), [(self.START, self.world.day(54))])
        self.crawl(4, True)  # left the renewed end beside its own: two rows
        self.assertEqual(self.spans(), [(self.START, self.world.day(56))])
        self.crawl(2, False)  # and the renewal needs exactly one
        self.assertEqual(self.spans(), [(self.START, self.world.day(58))])
        self.assertEqual(len(self.world.events()), 1)

    def test_an_end_no_listing_explains_is_kept(self):
        self.crawl(8, True)
        self.crawl(6, False)
        reviewed = self.world.day(30)
        self.world.execute('UPDATE event_occurrences SET end_date = %s', (reviewed,))
        self.crawl(4, True)
        self.assertEqual(self.spans(), [(self.START, reviewed), (self.START, self.world.day(56))])

    def test_a_published_closing_date_is_kept(self):
        closing = self.world.day(54)  # also the horizon of the dateless crawl below
        self.crawl(8, True, end=closing)
        self.crawl(6, False)
        self.crawl(4, True)
        self.assertIn((self.START, closing), self.spans())


if __name__ == "__main__":
    unittest.main()
