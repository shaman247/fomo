"""Tests for the public NDJSON dataset export (exporter.export_public_dataset).

Covers the pure helpers: occurrence window-filtering/dedupe (including the
legacy overlapping-span collapse), the weekly scheduling gate driven by dated
snapshot filenames, and NDJSON serialization.
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from exporter import (dedupe_past_occurrences, dedupe_public_occurrences,
                      display_name, drop_repeated_dates, drop_start_only_twins, should_export_public_dataset,
                      write_ndjson)


WINDOW = (date(2026, 8, 14), date(2026, 11, 12))


class TestDedupePublicOccurrences(unittest.TestCase):
    def test_window_filtering(self):
        rows = [
            (date(2026, 8, 1), None, None, None),     # past — dropped
            (date(2026, 8, 20), '7pm', None, None),   # in window
            (date(2026, 12, 1), None, None, None),    # beyond window — dropped
            (None, '7pm', None, None),                # no date — dropped
        ]
        out = dedupe_public_occurrences(rows, *WINDOW)
        self.assertEqual([o['start_date'] for o in out], ['2026-08-20'])

    def test_span_overlapping_window_edge_kept(self):
        # Ends inside the window though it started before it.
        rows = [(date(2026, 8, 1), None, date(2026, 9, 1), None)]
        out = dedupe_public_occurrences(rows, *WINDOW)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]['end_date'], '2026-09-01')

    def test_exact_duplicates_collapse(self):
        rows = [
            (date(2026, 8, 20), '7pm', None, '9pm'),
            (date(2026, 8, 20), '7pm', None, '9pm'),
        ]
        out = dedupe_public_occurrences(rows, *WINDOW)
        self.assertEqual(len(out), 1)

    def test_contained_span_collapses(self):
        # The legacy artifact: 08-20→10-05 alongside 08-24→10-05 (same times).
        rows = [
            (date(2026, 8, 20), None, date(2026, 10, 5), None),
            (date(2026, 8, 24), None, date(2026, 10, 5), None),
        ]
        out = dedupe_public_occurrences(rows, *WINDOW)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]['start_date'], '2026-08-20')
        self.assertEqual(out[0]['end_date'], '2026-10-05')

    def test_different_times_spans_not_collapsed(self):
        rows = [
            (date(2026, 8, 20), '10am', date(2026, 10, 5), '5pm'),
            (date(2026, 8, 24), '11am', date(2026, 10, 5), '5pm'),
        ]
        out = dedupe_public_occurrences(rows, *WINDOW)
        self.assertEqual(len(out), 2)

    def test_single_day_repeats_kept(self):
        # A weekly recurring event is NOT an overlapping span — all kept.
        rows = [(date(2026, 8, 20) + timedelta(days=7 * i), '7pm', None, None)
                for i in range(3)]
        out = dedupe_public_occurrences(rows, *WINDOW)
        self.assertEqual(len(out), 3)

    def test_sorted_by_start(self):
        rows = [
            (date(2026, 9, 1), None, None, None),
            (date(2026, 8, 20), '7pm', None, None),
        ]
        out = dedupe_public_occurrences(rows, *WINDOW)
        self.assertEqual([o['start_date'] for o in out],
                         ['2026-08-20', '2026-09-01'])

    def test_null_end_date_preserved(self):
        out = dedupe_public_occurrences([(date(2026, 8, 20), '7pm', None, None)], *WINDOW)
        self.assertIsNone(out[0]['end_date'])
        self.assertIsNone(out[0]['end_time'])

    def test_start_only_twin_of_ended_row_dropped(self):
        # PERREO GARDEN 2026-10-27: the Posh feed's start-only instance beside
        # the stored 10pm → 3am row.
        rows = [
            (date(2026, 10, 31), '10pm', date(2026, 11, 1), '3am'),
            (date(2026, 10, 31), '10pm', None, None),
        ]
        out = dedupe_public_occurrences(rows, *WINDOW)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]['end_time'], '3am')


class TestDropStartOnlyTwins(unittest.TestCase):
    def test_export_lists(self):
        occ = [['2026-10-31', '10pm', '2026-11-01', '3am'],
               ['2026-10-31', '10pm', None, ''],
               ['2026-11-07', '10pm', None, '']]
        self.assertEqual(drop_start_only_twins(occ),
                         [['2026-10-31', '10pm', '2026-11-01', '3am'],
                          ['2026-11-07', '10pm', None, '']])

    def test_end_time_only_counts_as_end(self):
        occ = [['2026-10-31', '7pm', None, '9pm'], ['2026-10-31', '7pm', None, None]]
        self.assertEqual(drop_start_only_twins(occ), [['2026-10-31', '7pm', None, '9pm']])

    def test_other_start_time_kept(self):
        occ = [['2026-10-31', '10pm', None, '4am'], ['2026-10-31', '6pm', None, '']]
        self.assertEqual(drop_start_only_twins(occ), occ)

    def test_untimed_row_beside_run_kept(self):
        occ = [['2026-10-31', None, '2026-11-30', None, {'end': 'open_run'}],
               ['2026-10-31', None, None, None]]
        self.assertEqual(drop_start_only_twins(occ), occ)

    def test_two_start_only_rows_both_kept(self):
        # Exact duplicates are a separate rule; nothing here has an end.
        occ = [['2026-10-31', '10pm', None, ''], ['2026-10-31', '10pm', None, '']]
        self.assertEqual(drop_start_only_twins(occ), occ)


class TestDropRepeatedDates(unittest.TestCase):
    TODAY = date(2026, 12, 24)

    def left(self, *occurrences):
        return drop_repeated_dates([list(o) for o in occurrences], self.TODAY)

    def test_run_filled_by_its_shows_is_dropped(self):
        run = ['2026-12-10', '', '2027-01-03', '']
        shows = [[f'2026-12-{day}', '7pm', None, ''] for day in (26, 27, 31)] + [['2027-01-03', '7pm', None, '']]
        self.assertEqual(self.left(run, *shows), shows)

    def test_run_with_a_few_events_inside_stays(self):
        run = ['2026-10-06', '', '2027-01-10', '']
        opening = ['2027-01-08', '5pm', None, '7pm']
        tours = [['2026-12-26', '2pm', None, ''], ['2027-01-02', '2pm', None, ''], ['2027-01-09', '2pm', None, '']]
        self.assertEqual(self.left(run, opening), [run, opening])
        self.assertEqual(self.left(run, *tours), [run, *tours])
        # The shows are listed for the first week only
        shows = [['2026-12-26', '7pm', None, ''], ['2026-12-27', '7pm', None, '']]
        self.assertEqual(self.left(run, *shows), [run, *shows])

    def test_plain_days_inside_a_long_run_are_dropped(self):
        run = ['2026-12-02', '', '2027-01-09', '']
        outside = ['2027-01-10', '', None, '']
        self.assertEqual(self.left(run, ['2026-12-24', '', None, ''], ['2026-12-26', None, '2026-12-26', None], outside),
                         [run, outside])

    def test_short_run_gives_way_to_its_days_when_all_are_listed(self):
        run = ['2026-12-22', '', '2026-12-27', '']
        days = [[f'2026-12-{day}', '', None, ''] for day in (24, 25, 26, 27)]
        self.assertEqual(self.left(run, *days), days)
        self.assertEqual(self.left(run, *days[:2]), [run])

    def test_same_run_with_two_starts_shows_once(self):
        stated = ['2026-11-28', '', '2027-04-04', '']
        self.assertEqual(self.left(['2026-10-30', '', '2027-04-04', '', {'start': 'as_of'}], stated), [stated])
        first = ['2026-05-08', '8pm', '2027-01-10', '7pm']
        self.assertEqual(self.left(first, ['2026-05-10', '8pm', '2027-01-10', '7pm']), [first])

    def test_dates_that_disagree_are_left(self):
        for other in (['2026-11-13', '', '2027-02-06', ''], ['2026-11-14', '12pm', '2027-01-16', '6pm']):
            occ = [['2026-11-13', '', '2027-01-16', ''], other]
            self.assertEqual(self.left(*occ), occ)

    def test_overnight_parties_are_not_runs(self):
        occ = [['2026-12-24', '10pm', '2026-12-25', '3am'], ['2026-12-25', '10pm', '2026-12-26', '3am'],
               ['2026-12-25', '', None, '']]
        self.assertEqual(self.left(*occ), occ)


class TestDisplayName(unittest.TestCase):
    def test_formatting_goes(self):
        for name, expected in {
            '*In-Person: Open Lab': 'In-Person: Open Lab',
            '*Best of* Maude Night: Reunion Tour': 'Best of Maude Night: Reunion Tour',
            'Brown Bag Book Club **ONLINE**': 'Brown Bag Book Club ONLINE',
            'Strong with Maria Ende * in-Person Only*': 'Strong with Maria Ende in-Person Only',
            'Game Time *JANUARY - Registration Required': 'Game Time – JANUARY - Registration Required',
        }.items():
            self.assertEqual(display_name(name), expected)

    def test_other_asterisks_stay(self):
        for name in ('The Friday Night Sh*w', 'F*ck! Marry! F*ck!', 'Zine* Together', None,
                     'Bring Your Grandparent* to Storytime (*or older grown-up you love!)', 'Plain'):
            self.assertEqual(display_name(name), name)


class TestDedupePastOccurrences(unittest.TestCase):
    TODAY = date(2026, 8, 14)

    def test_recently_ended_kept(self):
        rows = [
            (date(2026, 8, 13), '7pm', None, None),    # yesterday — kept
            (date(2026, 7, 20), None, None, None),     # 25 days ago — kept
        ]
        out = dedupe_past_occurrences(rows, self.TODAY)
        self.assertEqual(len(out), 2)

    def test_lookback_boundary(self):
        rows = [
            (date(2026, 7, 17), None, None, None),  # exactly 28 days ago — kept
            (date(2026, 7, 16), None, None, None),  # 29 days ago — dropped
        ]
        out = dedupe_past_occurrences(rows, self.TODAY)
        self.assertEqual([o['start_date'] for o in out], ['2026-07-17'])

    def test_today_and_future_excluded(self):
        rows = [
            (date(2026, 8, 14), '7pm', None, None),   # today — upcoming, not past
            (date(2026, 8, 20), '7pm', None, None),   # future — dropped
        ]
        self.assertEqual(dedupe_past_occurrences(rows, self.TODAY), [])

    def test_ongoing_span_excluded(self):
        # Started long ago but hasn't ended — belongs to upcoming, not past.
        rows = [(date(2025, 6, 11), None, date(2031, 4, 20), None)]
        self.assertEqual(dedupe_past_occurrences(rows, self.TODAY), [])

    def test_span_ended_last_week_kept_despite_old_start(self):
        rows = [(date(2026, 5, 1), None, date(2026, 8, 10), None)]
        out = dedupe_past_occurrences(rows, self.TODAY)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]['end_date'], '2026-08-10')


class TestShouldExportPublicDataset(unittest.TestCase):
    def _touch(self, dirname, filename):
        with open(os.path.join(dirname, filename), 'w') as f:
            f.write('')

    def test_no_dir_or_snapshots_means_due(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(should_export_public_dataset(
                today=date(2026, 8, 14), export_dir=os.path.join(d, 'missing')))
            self.assertTrue(should_export_public_dataset(
                today=date(2026, 8, 14), export_dir=d))

    def test_recent_snapshot_not_due(self):
        with tempfile.TemporaryDirectory() as d:
            self._touch(d, 'events-upcoming-2026-08-10.ndjson')
            self.assertFalse(should_export_public_dataset(
                today=date(2026, 8, 14), export_dir=d))

    def test_week_old_snapshot_due(self):
        with tempfile.TemporaryDirectory() as d:
            self._touch(d, 'events-upcoming-2026-08-07.ndjson')
            self.assertTrue(should_export_public_dataset(
                today=date(2026, 8, 14), export_dir=d))

    def test_newest_snapshot_governs(self):
        with tempfile.TemporaryDirectory() as d:
            self._touch(d, 'events-upcoming-2026-07-01.ndjson')
            self._touch(d, 'events-upcoming-2026-08-12.ndjson')
            self.assertFalse(should_export_public_dataset(
                today=date(2026, 8, 14), export_dir=d))

    def test_unrelated_files_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            self._touch(d, 'manifest.json')
            self._touch(d, 'events-upcoming.ndjson')  # stable alias — not dated
            self._touch(d, 'events-past.ndjson')
            self._touch(d, 'events-2026-08-14.ndjson')  # legacy naming — ignored
            self.assertTrue(should_export_public_dataset(
                today=date(2026, 8, 14), export_dir=d))


class TestWriteNdjson(unittest.TestCase):
    def test_round_trip_and_unicode(self):
        records = [
            {'event_id': 1, 'name': 'Café Concert', 'emoji': '🎸'},
            {'event_id': 2, 'name': 'Line\nBreak in name'},
        ]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'out.ndjson')
            write_ndjson(records, path)
            with open(path, encoding='utf-8') as f:
                lines = f.read().splitlines()
            self.assertEqual(len(lines), 2)
            parsed = [json.loads(line) for line in lines]
            self.assertEqual(parsed, records)
            # Emoji shipped raw (ensure_ascii=False), newlines escaped in-line
            self.assertIn('🎸', lines[0])


if __name__ == '__main__':
    unittest.main()


class TestSelectLocationAliases(unittest.TestCase):
    def test_none_or_empty(self):
        from exporter import select_location_aliases
        self.assertEqual(select_location_aliases('KGB Bar', None, None), [])
        self.assertEqual(select_location_aliases('KGB Bar', None, ['', '  ']), [])

    def test_drops_aliases_covered_by_name_or_short_name(self):
        from exporter import select_location_aliases
        alts = ['kgb', 'KGB BAR', 'The Bar', 'Red Room']
        self.assertEqual(select_location_aliases('KGB Bar', 'The Bar', alts), ['Red Room'])

    def test_longer_alias_supersedes_contained_shorter_one(self):
        from exporter import select_location_aliases
        alts = ['Red Room', 'The Red Room at KGB', "KGB Bar's Red Room", 'red room']
        self.assertEqual(select_location_aliases('KGB Bar', None, alts),
                         ['The Red Room at KGB', "KGB Bar's Red Room"])

    def test_shorter_alias_after_longer_is_dropped(self):
        from exporter import select_location_aliases
        self.assertEqual(select_location_aliases('X', None, ['The Red Room at KGB', 'Red Room']),
                         ['The Red Room at KGB'])
