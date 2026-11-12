"""BL12: nested same-end "as of" spans collapse for every event type.

An end-only run ("Through Apr 18") gets the crawl date as its start, so each
re-crawl of a non-Exhibition event used to store one more nested span with the
same end (ArtTable 138879: ~35). Only spans whose every source synthesized the
start collapse, into the earliest same-end span; a published start is a
separate run and stays.

Pure tests run everywhere. The merge tests use connection-local TEMPORARY
tables and only run with FOMO_TEST_TEMP_DB=1; no production rows are touched.
"""
import json
import os
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import merger  # noqa: E402
import occurrence_provenance as op  # noqa: E402

END = date(2027, 4, 18)


class PlanTests(unittest.TestCase):
    def test_later_as_of_copies_go_and_anchor_stays(self):
        owners = {'2026-06-01': [(1, True)], '2026-07-01': [(2, True)],
                  '2026-11-05': [(9, True)]}
        skip, drop = merger.plan_same_end_as_of_collapse(
            date(2026, 11, 5), [date(2026, 6, 1), date(2026, 7, 1)], owners, 9)
        self.assertTrue(skip)
        self.assertEqual(drop, [date(2026, 7, 1)])

    def test_published_start_is_a_separate_run(self):
        owners = {'2026-06-01': [(1, True)], '2026-09-10': [(2, False)],
                  '2026-11-05': [(9, False)]}
        skip, drop = merger.plan_same_end_as_of_collapse(
            date(2026, 11, 5), [date(2026, 6, 1), date(2026, 9, 10)], owners, 9)
        self.assertFalse(skip)
        self.assertEqual(drop, [])

    def test_one_publishing_source_keeps_the_span(self):
        owners = {'2026-06-01': [(1, True)], '2026-07-01': [(2, True), (3, False)]}
        _skip, drop = merger.plan_same_end_as_of_collapse(
            date(2026, 6, 1), [date(2026, 7, 1)], owners, 1)
        self.assertEqual(drop, [])

    def test_unsourced_span_stays(self):
        _skip, drop = merger.plan_same_end_as_of_collapse(
            date(2026, 6, 1), [date(2026, 7, 1)], {'2026-06-01': [(1, True)]}, 1)
        self.assertEqual(drop, [])

    def test_incoming_anchor_is_never_skipped(self):
        owners = {'2026-06-01': [(9, True)], '2026-07-01': [(2, True)]}
        skip, drop = merger.plan_same_end_as_of_collapse(
            date(2026, 6, 1), [date(2026, 7, 1)], owners, 9)
        self.assertFalse(skip)
        self.assertEqual(drop, [date(2026, 7, 1)])

    def test_incoming_skip_reads_only_its_own_crawl_event(self):
        # A linked source also synthesized this start, but the incoming
        # crawl_event published it: keep the incoming span.
        owners = {'2026-06-01': [(1, True)], '2026-11-05': [(2, True), (9, False)]}
        skip, _drop = merger.plan_same_end_as_of_collapse(
            date(2026, 11, 5), [date(2026, 6, 1)], owners, 9)
        self.assertFalse(skip)


@unittest.skipUnless(os.environ.get('FOMO_TEST_TEMP_DB') == '1',
                     'Opt in to connection-local MariaDB tables with FOMO_TEST_TEMP_DB=1')
class MergeWriteTests(unittest.TestCase):
    def setUp(self):
        from db import create_connection
        self.conn = create_connection()
        self.assertIsNotNone(self.conn)
        self.addCleanup(self.conn.close)
        self.q = self.conn.cursor()
        schemas = {
            'events': 'id INT, event_type VARCHAR(40), location_id INT, suppressed INT DEFAULT 0',
            'event_occurrences': ('id INT AUTO_INCREMENT PRIMARY KEY, event_id INT, start_date DATE, '
                                  'start_time VARCHAR(20), end_date DATE, end_time VARCHAR(20), '
                                  'sort_order INT DEFAULT 0'),
            'crawl_events': 'id INT, crawl_result_id INT, location_id INT, url VARCHAR(255), raw_data TEXT',
            'crawl_results': 'id INT, website_id INT, crawled_at DATETIME, processed_at DATETIME',
            'event_sources': 'event_id INT, crawl_event_id INT',
            'crawl_event_occurrences': ('crawl_event_id INT, start_date DATE, start_time VARCHAR(20), '
                                        'end_date DATE, end_time VARCHAR(20)'),
        }
        for name, schema in schemas.items():
            self.q.execute(f'CREATE TEMPORARY TABLE {name} ({schema})')
        self.q.execute("CREATE TEMPORARY TABLE websites AS SELECT 2083 AS id, 'primary' AS source_type")
        self.q.execute("INSERT INTO events VALUES (1, 'Talk', 5, 0)")

    def source(self, ce, start, marked, crawled=None, end=END, link=True):
        """A crawl_event carrying untimed (start, end); crawled on `crawled` (default start)."""
        crawled = crawled or start
        raw = None
        if marked:
            raw = json.dumps({op.PROVENANCE_KEY: {'version': 1, 'entries': [], 'endpoints': [
                {'slot': [str(start), '', str(end), ''], 'kind': op.START_AS_OF_CRAWL}]}})
        self.q.execute('INSERT INTO crawl_results VALUES (%s, 2083, %s, %s)', (ce, crawled, crawled))
        self.q.execute('INSERT INTO crawl_events VALUES (%s, %s, 5, %s, %s)',
                       (ce, ce, 'https://arttable.example/events/rewilding', raw))
        self.q.execute("INSERT INTO crawl_event_occurrences VALUES (%s, %s, '', %s, '')",
                       (ce, start, end))
        if link:
            self.q.execute('INSERT INTO event_sources VALUES (1, %s)', (ce,))

    def store(self, *starts, end=END):
        for sd in starts:
            self.q.execute("INSERT INTO event_occurrences (event_id, start_date, start_time, "
                           "end_date, end_time) VALUES (1, %s, '', %s, '')", (sd, end))

    def merge(self, ce, start, end=END):
        merger._merge_occurrences_into_event(self.q, 1, [(start, '', end, '')], crawl_event_id=ce)

    def starts(self, end=END):
        self.q.execute('SELECT start_date FROM event_occurrences WHERE event_id = 1 '
                       'AND end_date = %s ORDER BY start_date', (end,))
        return [r[0] for r in self.q.fetchall()]

    def test_arttable_recrawl_collapses_to_the_earliest_span(self):
        # Legacy (unmarked, pre-2026-10-08) as-of spans and one marked one.
        self.source(11, date(2026, 6, 1), marked=False)
        self.source(12, date(2026, 7, 13), marked=False)
        self.source(13, date(2026, 10, 19), marked=True)
        self.store(date(2026, 6, 1), date(2026, 7, 13), date(2026, 10, 19))
        self.source(14, date(2026, 11, 5), marked=True, link=False)
        self.merge(14, date(2026, 11, 5))
        self.assertEqual(self.starts(), [date(2026, 6, 1)])
        # Replaying an older crawl does not bring a copy back.
        self.q.execute('INSERT INTO event_sources VALUES (1, 14)')
        self.merge(12, date(2026, 7, 13))
        self.assertEqual(self.starts(), [date(2026, 6, 1)])

    def test_published_later_start_is_kept(self):
        self.source(11, date(2026, 6, 1), marked=True)
        # Published opening Sep 10 (a second run), crawled Sep 2.
        self.source(12, date(2026, 9, 10), marked=False, crawled=date(2026, 9, 2))
        self.store(date(2026, 6, 1), date(2026, 9, 10))
        self.source(13, date(2026, 11, 5), marked=True, link=False)
        self.merge(13, date(2026, 11, 5))
        self.assertEqual(self.starts(), [date(2026, 6, 1), date(2026, 9, 10)])

    def test_marked_crawl_is_not_guessed_from_its_date(self):
        # After the marker date, a start equal to the crawl date with no
        # marker is a published opening, not an as-of copy.
        self.source(11, date(2026, 6, 1), marked=False)
        self.source(12, date(2026, 10, 20), marked=False)
        self.store(date(2026, 6, 1), date(2026, 10, 20))
        self.source(13, date(2026, 11, 5), marked=True, link=False)
        self.merge(13, date(2026, 11, 5))
        self.assertEqual(self.starts(), [date(2026, 6, 1), date(2026, 10, 20)])

    def test_unsourced_stored_span_stays(self):
        self.source(11, date(2026, 6, 1), marked=False)
        self.store(date(2026, 6, 1), date(2026, 7, 13))
        self.source(13, date(2026, 11, 5), marked=True, link=False)
        self.merge(13, date(2026, 11, 5))
        self.assertEqual(self.starts(), [date(2026, 6, 1), date(2026, 7, 13)])

    def test_published_incoming_nested_span_is_stored(self):
        self.source(11, date(2026, 6, 1), marked=True)
        self.store(date(2026, 6, 1))
        self.source(13, date(2026, 12, 1), marked=False, crawled=date(2026, 11, 5), link=False)
        self.merge(13, date(2026, 12, 1))
        self.assertEqual(self.starts(), [date(2026, 6, 1), date(2026, 12, 1)])

    def test_other_ends_and_timed_rows_are_untouched(self):
        other_end = date(2027, 1, 3)
        self.source(11, date(2026, 6, 1), marked=True)
        self.source(12, date(2026, 7, 1), marked=True, end=other_end)
        self.store(date(2026, 6, 1))
        self.store(date(2026, 7, 1), end=other_end)
        self.q.execute("INSERT INTO event_occurrences (event_id, start_date, start_time, "
                       "end_date, end_time) VALUES (1, '2026-06-16', '12:30pm', NULL, '1:30pm')")
        self.source(13, date(2026, 11, 5), marked=True, link=False)
        self.merge(13, date(2026, 11, 5))
        self.assertEqual(self.starts(), [date(2026, 6, 1)])
        self.assertEqual(self.starts(other_end), [date(2026, 7, 1)])
        self.q.execute("SELECT COUNT(*) FROM event_occurrences WHERE start_time = '12:30pm'")
        self.assertEqual(self.q.fetchone()[0], 1)

    def test_exhibition_rule_is_unchanged(self):
        self.q.execute("UPDATE events SET event_type = 'Exhibition'")
        # Exhibition keeps its earliest span even when the later one is published.
        self.source(11, date(2026, 6, 1), marked=False, crawled=date(2026, 5, 20))
        self.store(date(2026, 9, 10))
        self.source(12, date(2026, 9, 10), marked=False, crawled=date(2026, 9, 2))
        self.merge(11, date(2026, 6, 1))
        self.assertEqual(self.starts(), [date(2026, 6, 1)])


if __name__ == '__main__':
    unittest.main()
