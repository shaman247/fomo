"""One untimed upcoming day gets its own page fetched for the clock (D12 / old A14).

Bruce Museum w4759 (2026-11): the calendar prints each program's date but not
its time; each program's own page does ("Sunday, December 20, 2026, 2-4pm").
The rows carry a date and a venue and, through the URL's live event, a
description, so the known-complete skip kept 29 of 31 rows of one crawl from
ever being fetched. 273682 "Museum Movers" (Dec 19) and 310976 "Night at the
Museum Minerals Rock" (Jan 22) stayed untimed on the map.

db._untimed_single_day_ids selects a row whose whole schedule is one untimed
day from today on, when the URL's visible events are classified, not a
clockless format, and hold no timed occurrence that day. A page already fetched
for the same untimed day without a clock coming back is not fetched again.
SQLite shim, real query text.
"""

import os
import sqlite3
import sys
import unittest
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db as pipeline_db
from tests.test_archival import _ShimCursor
from tests.test_detail_crawl_candidates import SCHEMA, FRESH_AT, RECRAWL_AT, STALE_AT

URL = 'https://brucemuseum.org/events/museum-movers-dec-2026/'
NAME = 'Museum Movers'
# Relative to today: the arm only wants upcoming days, and a literal ages out.
DAY = (date.today() + timedelta(days=15)).isoformat()
OTHER_DAY = (date.today() + timedelta(days=45)).isoformat()
PAST_DAY = (date.today() - timedelta(days=3)).isoformat()
UNTIMED = (DAY, '', None, '')


class TestUntimedDayCandidates(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.conn.executescript(SCHEMA)
        self.conn.execute("INSERT INTO websites (id, name, skip_reenrichment) VALUES (4759,'Bruce Museum',0)")
        self.conn.execute('INSERT INTO crawl_results (id, website_id, crawled_at) VALUES (1, 4759, ?)',
                          (RECRAWL_AT,))
        self.conn.commit()
        self.cur = _ShimCursor(self.conn)
        self._old_cap = os.environ.get('DETAIL_CRAWL_SITE_CAP')

    def tearDown(self):
        if self._old_cap is None:
            os.environ.pop('DETAIL_CRAWL_SITE_CAP', None)
        else:
            os.environ['DETAIL_CRAWL_SITE_CAP'] = self._old_cap

    def _add(self, ce_id, url=URL, rows=(UNTIMED,), name=NAME, attempts=0, created_at=FRESH_AT,
             description='No description available.'):
        # Listing placeholder description at the real venue: the known-complete
        # skip applies because the URL's live event is described and located.
        self.conn.execute(
            "INSERT INTO crawl_events (id, crawl_result_id, name, url, location_name, location_id,"
            " description, detail_crawl_attempts, created_at)"
            " VALUES (?, 1, ?, ?, 'Bruce Museum', 6823, ?, ?, ?)",
            (ce_id, name, url, description, attempts, created_at))
        for row in rows:
            self.conn.execute(
                'INSERT INTO crawl_event_occurrences (crawl_event_id, start_date, start_time, end_date, end_time)'
                ' VALUES (?,?,?,?,?)', (ce_id, *row))
        self.conn.commit()

    def _event(self, event_id=273682, url=URL, event_type='Fitness', rows=(UNTIMED,), name=NAME):
        self.conn.execute(
            'INSERT INTO events (id, name, location_id, description, event_type) VALUES (?,?,6823,?,?)',
            (event_id, name, 'Family movement class in the galleries.', event_type))
        self.conn.execute('INSERT INTO event_urls (event_id, url) VALUES (?,?)', (event_id, url))
        for row in rows:
            self.conn.execute(
                'INSERT INTO event_occurrences (event_id, start_date, start_time, end_date, end_time)'
                ' VALUES (?,?,?,?,?)', (event_id, *row))
        self.conn.commit()

    def _ids(self, **kwargs):
        return {row[0] for row in pipeline_db.get_detail_crawl_candidates(self.cur, **kwargs)}

    def test_bruce_untimed_day_overrides_the_known_complete_skip(self):
        # 273682: timed on earlier months, untimed on this month's day.
        self._add(1)
        self._event(rows=((OTHER_DAY, '11am', None, '12pm'), UNTIMED))
        skipped = []
        self.assertEqual(self._ids(known_complete_skips=skipped), {1})
        self.assertEqual(skipped, [])

    def test_non_session_formats_qualify(self):
        # 310976 is an Immersive Experience; a single evening still has a clock.
        self._add(1)
        self._event(event_type='Immersive Experience')
        self.assertEqual(self._ids(), {1})

    def test_timed_listing_keeps_the_skip(self):
        self._add(1, rows=((DAY, '11am', None, '12pm'),))
        self._event(rows=((DAY, '11am', None, '12pm'),))
        self.assertEqual(self._ids(), set())

    def test_canonical_already_timed_that_day_is_not_refetched(self):
        # Another source (or an earlier fetch) already gave the day its clock.
        self._add(1)
        self._event(rows=((DAY, '11am', None, '12pm'),))
        skipped = []
        self.assertEqual(self._ids(known_complete_skips=skipped), set())
        self.assertEqual(skipped, [1])

    def test_past_day_is_not_fetched(self):
        self._add(1, rows=((PAST_DAY, '', None, ''),))
        self._event(rows=((PAST_DAY, '', None, ''),))
        self.assertEqual(self._ids(), set())

    def test_end_date_on_the_same_day_counts_as_one_day(self):
        self._add(1, rows=((DAY, '', DAY, ''),))
        self._event()
        self.assertEqual(self._ids(), {1})

    def test_clockless_formats_and_unclassified_events_are_left_alone(self):
        for event_type in ('Exhibition', 'Self-Paced Challenge', 'Voting', 'UNKNOWN', None):
            with self.subTest(event_type=event_type):
                self.setUp()
                self._add(1)
                self._event(event_type=event_type)
                self.assertEqual(self._ids(), set())

    def test_no_canonical_event_yet_waits(self):
        # Described by the listing, so no other arm fetches it either.
        self._add(1, description='Family movement class in the galleries.')
        self.assertEqual(self._ids(), set())

    def test_every_visible_event_on_the_url_must_qualify(self):
        self._add(1)
        self._event()
        self._event(event_id=2, event_type='Exhibition')
        self.assertEqual(self._ids(), set())

    def test_multi_row_schedule_is_not_fetched_for_clocks(self):
        # apply_crawled_details only replaces a schedule of at most one row.
        self._add(1, rows=(UNTIMED, (OTHER_DAY, '', None, '')))
        self._event()
        self.assertEqual(self._ids(), set())

    def test_page_already_fetched_for_the_same_day_is_not_refetched(self):
        self._add(1, attempts=1, created_at=STALE_AT)  # previous run: fetched, no clock came back
        self._add(2)
        self._event()
        self.assertEqual(self._ids(), set())

    def test_an_earlier_multi_row_fetch_does_not_exhaust_the_page(self):
        # Bruce ce 1729484: fetched on 11-06 holding two untimed rows, which
        # apply_crawled_details could not replace, so it proves nothing.
        self._add(1, rows=(UNTIMED, (PAST_DAY, '', None, '')), attempts=1, created_at=STALE_AT)
        self._add(2)
        self._event()
        self.assertEqual(self._ids(), {2})

    def test_a_changed_day_is_fetched_again(self):
        self._add(1, attempts=1, created_at=STALE_AT)
        self._add(2, rows=((OTHER_DAY, '', None, ''),))
        self._event(rows=((OTHER_DAY, '', None, ''),))
        self.assertEqual(self._ids(), {2})

    def test_own_retry_is_not_blocked_by_its_first_attempt(self):
        self._add(1, attempts=1)
        self._event()
        self.assertEqual(self._ids(), {1})

    def test_site_cap_still_applies(self):
        os.environ['DETAIL_CRAWL_SITE_CAP'] = '2'
        for i in range(1, 5):
            url = f'https://brucemuseum.org/events/e{i}/'
            self._add(i, url=url, name=f'Program {i}')
            self._event(event_id=100 + i, url=url, name=f'Program {i}')
        self.assertEqual(self._ids(), {1, 2})

    def test_revalidation_scope_is_respected(self):
        other = 'https://brucemuseum.org/events/other/'
        self._add(1)
        self._add(2, url=other, name='Other Program')
        self._event()
        self._event(event_id=2, url=other, name='Other Program')
        self.assertEqual(self._ids(crawl_event_ids=[2]), {2})


if __name__ == '__main__':
    unittest.main()
