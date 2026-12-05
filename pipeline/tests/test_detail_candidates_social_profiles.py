"""Instagram / picnob PROFILE URLs are not detail-crawl candidates (fix1204).

An IG-sourced crawl_event whose caption carried no post permalink stores the
account's profile URL. The 2026-12-04 picnob run fetched those grids as "detail
pages" and queued empty packets twice each: Rough Draft "Holiday Fun with
CLOTH" (instagram.com/roughdraftharlem/, ce 1803538 … 1864712) and ErF
"Solvent" (instagram.com/erf.nyc/, ce 1695918, 1864729). Measured over 60 days:
38 profile-URL rows had been detail-attempted. Post permalinks stay eligible.
"""

import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db as pipeline_db
from tests.test_archival import _ShimCursor
from tests.test_detail_crawl_candidates import SCHEMA, RECRAWL_AT, FRESH_AT


class TestIsSocialProfileUrl(unittest.TestCase):

    def test_profiles(self):
        for url in (
            'https://www.instagram.com/roughdraftharlem/',
            'https://instagram.com/erf.nyc?igsh=abc',
            'https://www.instagram.com/erf.nyc/reels/',
            'https://www.pixnoy.com/profile/erf.nyc/',
            'https://www.picnob.com/profile/erf.nyc',
            'https://www.instagram.com/p/',
        ):
            with self.subTest(url=url):
                self.assertTrue(pipeline_db.is_social_profile_url(url))

    def test_posts_and_other_hosts(self):
        for url in (
            'https://www.instagram.com/p/Dd37JAkjpXq/',
            'https://www.instagram.com/jasminecaribbeancuisine/p/DedRpWvRLbt/',
            'https://www.instagram.com/reel/DgLeXq0BcvI/',
            'https://www.instagram.com/tv/CxYz123/',
            'https://www.pixnoy.com/post/3456789/',
            'https://ra.co/events/2557134',
            'https://notinstagram.com/roughdraftharlem/',
            '',
            None,
        ):
            with self.subTest(url=url):
                self.assertFalse(pipeline_db.is_social_profile_url(url))


class TestProfileUrlsSkippedAsCandidates(unittest.TestCase):

    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.conn.executescript(SCHEMA)
        self.conn.execute(
            "INSERT INTO websites (id, name, skip_reenrichment) VALUES (3223,'Rough Draft',0)")
        self.conn.execute(
            "INSERT INTO crawl_results (id, website_id, crawled_at) VALUES (1, 3223, ?)",
            (RECRAWL_AT,))
        for ce_id, name, url in (
            (1, 'Holiday Fun with CLOTH', 'https://www.instagram.com/roughdraftharlem/'),
            (2, 'Jazz Brunch', 'https://www.instagram.com/p/Dd37JAkjpXq/'),
            (3, 'Book Swap', 'https://www.pixnoy.com/profile/roughdraftharlem/'),
        ):
            self.conn.execute(
                "INSERT INTO crawl_events (id, crawl_result_id, name, url, location_name,"
                " description, detail_crawl_attempts, created_at)"
                " VALUES (?, 1, ?, ?, NULL, 'No description available.', 0, ?)",
                (ce_id, name, url, FRESH_AT))
        self.conn.commit()
        self.cur = _ShimCursor(self.conn)

    def test_only_the_post_permalink_is_a_candidate(self):
        ids = {row[0] for row in pipeline_db.get_detail_crawl_candidates(self.cur)}
        self.assertEqual(ids, {2})


if __name__ == '__main__':
    unittest.main()
