"""The merge tail's "current/upcoming event(s) archived" warning skips suppressed rows.

run1125 listed suppressed dedupe loser E289781 under "may indicate crawl
failure". A suppressed row is hidden from the map either way, so it is noise
in a warning meant to surface visible events a crawl may have lost. Only the
warning is filtered: what the archival helpers archive is unchanged.

The suppressed lookup runs through test_archival's SQLite shim; the db archival
helpers are stubbed so the test pins the tail's reporting, not their SQL.
"""
import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import MagicMock, patch

from test_archival import ArchivalTestBase
import merger


class ArchivalWarningSuppressedTests(ArchivalTestBase):
    def setUp(self):
        super().setUp()
        self.connection.execute('ALTER TABLE events ADD COLUMN suppressed INTEGER DEFAULT 0')
        self.connection.execute("INSERT INTO websites (id, name) VALUES (1, 'Site One')")
        for event_id, suppressed in ((100, 0), (101, 1), (102, None), (200, 1), (201, 0)):
            self.connection.execute(
                'INSERT INTO events (id, name, website_id, archived, suppressed) '
                'VALUES (?, ?, 1, 0, ?)', (event_id, f'Event {event_id}', suppressed))

    def test_helper_drops_only_suppressed_rows(self):
        rows = [(100, 'Event 100', '2026-12-01'), (101, 'Event 101', '2026-12-02'),
                (102, 'Event 102', '2026-12-03')]
        self.assertEqual(merger._unsuppressed_warnings(self.cursor, rows),
                         [rows[0], rows[2]])

    def test_helper_skips_the_query_for_an_empty_list(self):
        cursor = MagicMock()
        self.assertEqual(merger._unsuppressed_warnings(cursor, []), [])
        cursor.execute.assert_not_called()

    def run_tail(self):
        out = io.StringIO()
        with patch.object(merger, 'db') as database, \
                patch.object(merger, '_merge_edit_logger', return_value=None), \
                patch.object(merger, 'hide_covered_umbrellas'), \
                redirect_stdout(out):
            database.prune_superseded_dates.return_value = (0, [])
            database.prune_superseded_times.return_value = (0, [])
            database.archive_outdated_events.return_value = (
                3, [(100, 'Event 100', '2026-12-01'), (101, 'Event 101', '2026-12-02')])
            database.archive_dead_source_events.return_value = (
                2, [(200, 'Event 200', '2026-12-05'), (201, 'Event 201', '2026-12-06')])
            database.archive_sourceless_events.return_value = (0, [])
            merger._run_archival_tail(self.cursor, MagicMock(), [1], {})
        return out.getvalue()

    def test_suppressed_rows_are_neither_listed_nor_counted(self):
        log = self.run_tail()
        self.assertIn('WARNING: 1 current/upcoming event(s) archived', log)
        self.assertIn('Event 100: Event 100', log)
        self.assertNotIn('Event 101', log)
        self.assertIn('WARNING: 1 current/upcoming event(s) among them', log)
        self.assertIn('Event 201: Event 201', log)
        self.assertNotIn('Event 200', log)
        self.assertIn('Total current/upcoming events archived: 2', log)

    def test_archived_counts_still_include_suppressed_rows(self):
        log = self.run_tail()
        self.assertIn('Archived 3 outdated event(s) from Site One', log)
        self.assertIn("Archived 2 event(s) whose source websites are all disabled", log)
        self.assertIn('Total archived: 5', log)

    def test_all_suppressed_prints_no_warning(self):
        self.connection.execute('UPDATE events SET suppressed = 1')
        log = self.run_tail()
        self.assertNotIn('WARNING', log)
        self.assertNotIn('Total current/upcoming', log)
        self.assertIn('Total archived: 5', log)


if __name__ == '__main__':
    unittest.main()
