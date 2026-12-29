"""A placeholder venue label ("TBA", "TBD", "Location to be announced") is a
missing location for the detail-crawl filter (fix1204r2).

archny listings print "TBA" where the venue goes; the event pages name it. The
filter only knew '' and 'Not specified', so six dated, described rows skipped
their detail fetch and landed unmapped (347166, 347495-347499, 2026-12-04).
The label set is merger.is_placeholder_location_label's, shared with the
merge's placeholder-relabel rule.
"""

import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db as pipeline_db
from tests.test_archival import _ShimCursor
from tests.test_detail_crawl_candidates import SCHEMA, RECRAWL_AT, FRESH_AT


class TestPlaceholderLocationIsCandidate(unittest.TestCase):

    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.conn.executescript(SCHEMA)
        self.conn.execute(
            "INSERT INTO websites (id, name, skip_reenrichment) VALUES (6144,'archny',0)")
        self.conn.execute(
            "INSERT INTO crawl_results (id, website_id, crawled_at) VALUES (1, 6144, ?)",
            (RECRAWL_AT,))
        rows = (
            (1, 'Congreso de Hombres', 'TBA'),
            (2, 'Marriage Retreat', 'Location TBD'),
            (3, 'Caritas Concert', 'Location to be announced.'),
            (4, 'Advent Lessons and Carols', 'Church of St. Ignatius Loyola'),
            (5, 'Online Bible Study', 'Online'),
        )
        for ce_id, name, loc in rows:
            self.conn.execute(
                "INSERT INTO crawl_events (id, crawl_result_id, name, url, location_name,"
                " description, detail_crawl_attempts, created_at)"
                " VALUES (?, 1, ?, ?, ?, 'A real description.', 0, ?)",
                (ce_id, name, f'https://www.diocese.example/events/e{ce_id}', loc, FRESH_AT))
            self.conn.execute(
                "INSERT INTO crawl_event_occurrences (crawl_event_id) VALUES (?)", (ce_id,))
        self.conn.commit()
        self.cur = _ShimCursor(self.conn)

    def test_placeholders_are_candidates_named_venues_are_not(self):
        ids = {row[0] for row in pipeline_db.get_detail_crawl_candidates(self.cur)}
        self.assertEqual(ids, {1, 2, 3})


if __name__ == '__main__':
    unittest.main()
