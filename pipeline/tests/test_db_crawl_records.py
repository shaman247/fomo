"""What db.py reads from and writes to the crawl tables (audit 2026-12-23)."""
from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mysql.connector
from merge_harness import MergeTestCase
import db


class CrawlOccurrenceWrites(MergeTestCase):
    """DATA-11: a malformed row is skipped, a database failure is not."""

    def setUp(self):
        super().setUp()
        self.good = (self.world.day(3), '7pm', None, '')
        self.listing = self.world.listing(
            self.world.crawl(self.world.website('Harbor')), 'Moonlight Concert')

    def insert(self, crawl_event_id, rows):
        self.out = io.StringIO()
        with redirect_stdout(self.out):
            return db.insert_crawl_event_occurrences(self.world.cur, crawl_event_id, rows)

    def test_a_malformed_date_costs_only_its_row(self):
        for bad in ('2026-02-31', 'soon', None):
            with self.subTest(bad=bad):
                self.assertEqual(self.insert(self.listing, [(bad, '7pm', None, ''), self.good]), 1)
                self.assertIn('failed to insert occurrence', self.out.getvalue())

    def test_a_missing_listing_or_lost_connection_raises(self):
        with self.assertRaises(mysql.connector.IntegrityError):
            self.insert(self.listing + 1, [self.good])

        class Dead:
            def execute(self, *args):
                raise mysql.connector.OperationalError('Lost connection', errno=2013)
        with self.assertRaises(mysql.connector.OperationalError):
            db.insert_crawl_event_occurrences(Dead(), self.listing, [self.good])


class CrawlSettings(MergeTestCase):
    def test_an_unset_click_count_stays_unset(self):
        """PIPE-15: the crawler reads NULL as "no clicks"; it used to arrive as 2."""
        for name, clicks in (('A', None), ('B', 0), ('C', 3)):
            self.world.website(name, f'https://{name}.test', selector='.more', num_clicks=clicks)
        sites = db.get_websites_due_for_crawling(self.world.cur)
        self.assertEqual({s['name']: s['num_clicks'] for s in sites}, {'A': None, 'B': 0, 'C': 3})


if __name__ == '__main__':
    unittest.main()
