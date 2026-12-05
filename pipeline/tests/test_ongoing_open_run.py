"""A dateless "Ongoing" listing renews a stored open run (merger.extend_ongoing_open_run)."""

import inspect
import os
import sys
import unittest
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import merger
import occurrence_provenance
import processor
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
    def test_only_the_dateless_link_path_calls_it(self):
        src = inspect.getsource(merger.merge_crawl_events)
        self.assertEqual(src.count('extend_ongoing_open_run('), 1)
        self.assertLess(src.index('extend_ongoing_open_run('),
                        src.index('_event_has_live_occurrence(cursor, matched_event_id'))

    def test_requires_signal_before_any_query(self):
        class NoQueries:
            def execute(self, *a, **k):
                raise AssertionError('queried without an ongoing signal')
        self.assertIsNone(merger.extend_ongoing_open_run(
            NoQueries(), 1, 2, 'Jazz Night', 'A concert.', TODAY))


if __name__ == "__main__":
    unittest.main()
