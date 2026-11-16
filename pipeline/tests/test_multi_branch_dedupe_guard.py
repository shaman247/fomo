"""Dedupe must not merge one publisher's sessions at two of its own branches.

2026-11-16: the momence plugin briefly resolved Drawing Room's Midtown rooms
(loc 265) to Williamsburg (266). The mis-resolved crawl gave the Williamsburg
row a Midtown session's page, the cross-location tier saw the shared URL, and
four Midtown sessions were merged into their Williamsburg namesakes.
`find_duplicate_events.multi_branch_conflict` now refuses such pairs (and
merge_pair raises), while a mis-pin to a non-branch venue still merges.

Run with FOMO_TEST_TEMP_DB=1 (connection-local TEMPORARY tables).
"""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import test_duplicate_merge_occurrences as fixtures
from find_duplicate_events import merge_pair, multi_branch_conflict

MIDTOWN, WBURG, OFFSITE, SITE = 265, 266, 900, 462
PAGE_M, PAGE_W = 'https://momence.test/s/469', 'https://momence.test/s/583'


@unittest.skipUnless(os.environ.get('FOMO_TEST_TEMP_DB') == '1',
                     'Requires isolated temporary MariaDB tables')
class MultiBranchGuardTests(unittest.TestCase):

    def setUp(self):
        fixtures.DuplicateMergeOccurrenceTests.setUp(self)
        cur = self.cur
        cur.execute('ALTER TABLE crawl_results ADD COLUMN crawled_at DATETIME')
        cur.execute('CREATE TEMPORARY TABLE locations (id INT PRIMARY KEY, name VARCHAR(200), '
                    'address VARCHAR(200), lat DECIMAL(9,6), lng DECIMAL(9,6), '
                    'generic_location INT DEFAULT 0)')
        cur.execute('CREATE TEMPORARY TABLE location_alternate_names '
                    '(location_id INT, alternate_name VARCHAR(200), website_id INT)')
        cur.execute('CREATE TEMPORARY TABLE website_locations (website_id INT, location_id INT)')
        cur.execute("INSERT INTO locations VALUES "
                    "(265,'Drawing Room Midtown','1 W 36th St, New York, NY',40.75,-73.98,0),"
                    "(266,'Drawing Room Williamsburg','2 Grand St, Brooklyn, NY',40.71,-73.96,0),"
                    "(900,'Some Cafe','3 Main St, Brooklyn, NY',40.68,-73.99,0)")
        cur.execute(f'INSERT INTO website_locations VALUES ({SITE},{MIDTOWN}),({SITE},{WBURG})')
        cur.execute(f"UPDATE events SET name='Claydate: Winter Village', website_id={SITE}, "
                    f"location_id=IF(id=1,{MIDTOWN},{WBURG})")
        cur.execute('DELETE FROM event_sources')
        cur.execute("INSERT INTO crawl_results VALUES (1,462,'2026-10-26 03:55'),"
                    "(2,462,'2026-11-16 06:28')")
        # 10-26: each branch lists its own session page.
        cur.execute(f"INSERT INTO crawl_events VALUES (11,'Claydate','{PAGE_M}',{MIDTOWN},1),"
                    f"(12,'Claydate','{PAGE_W}',{WBURG},1),"
                    # 11-16: the Midtown page mis-resolved to Williamsburg, fused sessions.
                    f"(13,'Claydate','{PAGE_M}',{WBURG},2)")
        cur.execute("INSERT INTO crawl_event_occurrences VALUES (11,'2026-11-19','6:30pm',NULL),"
                    "(12,'2026-11-23','6:30pm',NULL),(13,'2026-11-19','6:30pm',NULL),"
                    "(13,'2026-11-23','6:30pm',NULL)")
        cur.execute('INSERT INTO event_sources VALUES (1,11),(2,12),(2,13)')

    def conflict(self):
        return multi_branch_conflict(self.cur, 1, 2)

    def test_sessions_at_two_own_branches_are_refused(self):
        self.assertIn('two of its own branches', self.conflict())
        with self.assertRaisesRegex(ValueError, 'Multi-branch pair'):
            merge_pair(self.cur, 2, 1)
        self.cur.execute('SELECT suppressed FROM events WHERE id=1')
        self.assertEqual(self.cur.fetchone()[0], 0)

    def test_explicit_override_still_merges(self):
        with patch('event_icon_assignments.merge_assignments'):
            merge_pair(self.cur, 2, 1, allow_multi_branch=True)
        self.cur.execute('SELECT suppressed FROM events WHERE id=1')
        self.assertEqual(self.cur.fetchone()[0], 1)

    def test_a_shared_session_is_left_to_review(self):
        self.cur.execute("INSERT INTO crawl_event_occurrences VALUES (12,'2026-11-19','6:30pm',NULL)")
        self.assertIsNone(self.conflict())

    def test_a_row_without_its_own_page_is_ordinary_scatter(self):
        # Williamsburg only holds the mis-resolved Midtown page: a mis-pin.
        self.cur.execute('DELETE FROM event_sources WHERE crawl_event_id=12')
        self.assertIsNone(self.conflict())

    def test_off_site_venue_is_not_a_branch(self):
        self.cur.execute(f'UPDATE events SET location_id={OFFSITE} WHERE id=2')
        self.cur.execute(f'UPDATE crawl_events SET location_id={OFFSITE} WHERE id IN (12,13)')
        self.assertIsNone(self.conflict())

    def test_other_websites_and_same_venue_are_untouched(self):
        self.cur.execute('UPDATE events SET website_id=7 WHERE id=2')
        self.assertIsNone(self.conflict())
        self.cur.execute(f'UPDATE events SET website_id={SITE}, location_id={MIDTOWN}')
        self.assertIsNone(self.conflict())


if __name__ == '__main__':
    unittest.main()
