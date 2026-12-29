"""Tests for db.get_detail_crawl_candidates' staleness guards.

Ground truth comes from the 2026-08-05 /run-pipeline, which found that Step 5
was spending its detail-crawl budget on SUPERSEDED crawl_events.

`crawl_results` rows are UPDATEd in place, so a re-crawl does not remove the
previous run's `crawl_events` — they keep pointing at the same `crawl_result`
with an older `created_at`. Without a guard the candidate query cannot tell them
apart from the fresh extraction, and the merger never reads the stale ones, so
every fetch spent on them is wasted.

Measured that day across the live candidate pool: **98 of 1533 candidates (6.4%)
were superseded** — Park Avenue Armory 18, Museum of the Moving Image
18, NYPL 12. On the Armory's re-crawl all 28 fresh rows came out at
`detail_crawl_attempts = 0` while 17 superseded ones had already burned 1.

These tests run the real MySQL query text against SQLite via the same shim
`test_archival.py` uses, so the guard is exercised as written rather than mocked.
"""

import os
import sqlite3
import sys
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db as pipeline_db
from tests.test_archival import _ShimCursor

SCHEMA = """
CREATE TABLE websites (
    id INTEGER PRIMARY KEY, name TEXT, skip_reenrichment INTEGER DEFAULT 0);
CREATE TABLE crawl_results (
    id INTEGER PRIMARY KEY, website_id INTEGER, crawled_at TEXT);
CREATE TABLE crawl_events (
    id INTEGER PRIMARY KEY, crawl_result_id INTEGER, name TEXT, url TEXT,
    location_name TEXT, location_id INTEGER, description TEXT, detail_crawl_attempts INTEGER DEFAULT 0,
    created_at TEXT);
CREATE TABLE crawl_event_occurrences (
    id INTEGER PRIMARY KEY, crawl_event_id INTEGER, start_date TEXT, start_time TEXT,
    end_date TEXT, end_time TEXT);
CREATE TABLE event_sources (id INTEGER PRIMARY KEY, event_id INTEGER, crawl_event_id INTEGER);
CREATE TABLE website_urls (id INTEGER PRIMARY KEY, website_id INTEGER, url TEXT);
CREATE TABLE location_alternate_names (
    id INTEGER PRIMARY KEY, location_id INTEGER, alternate_name TEXT, website_id INTEGER);
CREATE TABLE events (
    id INTEGER PRIMARY KEY, name TEXT, archived INTEGER DEFAULT 0, suppressed INTEGER DEFAULT 0,
    location_id INTEGER, description TEXT, event_type TEXT);
CREATE TABLE event_urls (id INTEGER PRIMARY KEY, event_id INTEGER, url TEXT);
CREATE TABLE event_occurrences (
    id INTEGER PRIMARY KEY, event_id INTEGER, start_date TEXT, start_time TEXT,
    end_date TEXT, end_time TEXT);
"""

# The crawl_result was re-crawled at this moment; anything created before it is
# a leftover from the PREVIOUS extraction of the same row.
#
# These MUST be relative to now, not literals. `get_detail_crawl_candidates`
# also filters `cr.crawled_at >= DATE_SUB(NOW(), INTERVAL 14 DAY)`, so a
# hardcoded fixture date silently ages out of the candidate window and every
# test that expects a row starts failing — while the one test that expects an
# EMPTY set keeps passing, so the suite looks merely "partly broken" rather
# than stale. That is exactly what happened: the previous literals were
# 2026-08-05, which fell out of the window on 2026-08-19 and took 4 tests with
# it. Anchoring to now keeps the fixture inside the window forever.
_RECRAWL_DT = datetime.now() - timedelta(days=1)
_FMT = "%Y-%m-%d %H:%M:%S"

RECRAWL_AT = _RECRAWL_DT.strftime(_FMT)
STALE_AT = (_RECRAWL_DT - timedelta(minutes=22)).strftime(_FMT)   # previous run's crawl_events
FRESH_AT = (_RECRAWL_DT + timedelta(minutes=1)).strftime(_FMT)    # this run's crawl_events


class TestSupersededCrawlEventsExcluded(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.executescript(SCHEMA)
        self.conn.execute(
            "INSERT INTO websites (id, name, skip_reenrichment) VALUES (224,'Park Avenue Armory',0)")
        # One crawl_result, re-crawled — the shape that strands the old rows.
        self.conn.execute(
            "INSERT INTO crawl_results (id, website_id, crawled_at) VALUES (1, 224, ?)",
            (RECRAWL_AT,))
        self.conn.commit()
        self.cur = _ShimCursor(self.conn)

    def _add(self, ce_id, name, url, created_at, attempts=0):
        # description NULL + no occurrences => needs_detail_crawl() is True, so
        # the row's fate is decided purely by the SQL guards under test.
        self.conn.execute(
            "INSERT INTO crawl_events (id, crawl_result_id, name, url, location_name,"
            " description, detail_crawl_attempts, created_at)"
            " VALUES (?, 1, ?, ?, NULL, 'No description available.', ?, ?)",
            (ce_id, name, url, attempts, created_at))
        self.conn.commit()

    def _ids(self, website_ids=None):
        return {row[0] for row in
                pipeline_db.get_detail_crawl_candidates(self.cur, website_ids=website_ids)}

    def test_superseded_row_is_not_a_candidate(self):
        """The regression: a leftover from the previous extraction must be dropped."""
        self._add(1, 'Glorious Country', 'https://armory.example/e/glorious', STALE_AT)
        self.assertEqual(self._ids(), set())

    def test_fresh_row_is_a_candidate(self):
        self._add(2, 'Artist Talk: Steve Reich', 'https://armory.example/e/reich', FRESH_AT)
        self.assertEqual(self._ids(), {2})

    def test_only_the_fresh_twin_survives(self):
        """Both rows describe the same event; only the current extraction qualifies."""
        self._add(1, 'Pottier & Stymus', 'https://armory.example/e/pottier', STALE_AT)
        self._add(2, 'Pottier & Stymus', 'https://armory.example/e/pottier', FRESH_AT)
        self.assertEqual(self._ids(), {2})

    def test_guard_applies_to_the_website_ids_branch_too(self):
        """--ids runs go through a separate query string; it must guard identically."""
        self._add(1, 'Glorious Country', 'https://armory.example/e/glorious', STALE_AT)
        self._add(2, 'Under Construction', 'https://armory.example/e/under', FRESH_AT)
        self.assertEqual(self._ids(website_ids=[224]), {2})

    def test_row_created_exactly_at_crawled_at_is_kept(self):
        """Boundary: the guard is >=, so a same-instant row is fresh, not stale."""
        self._add(3, 'Recital Series', 'https://armory.example/e/recital', RECRAWL_AT)
        self.assertEqual(self._ids(), {3})

    def test_pre_existing_guards_still_apply(self):
        """The new predicate must not have displaced the attempts/merged guards."""
        self._add(4, 'Exhausted', 'https://armory.example/e/exhausted', FRESH_AT, attempts=2)
        self._add(5, 'Already Merged', 'https://armory.example/e/merged', FRESH_AT)
        self.conn.execute(
            "INSERT INTO event_sources (id, event_id, crawl_event_id) VALUES (1, 900, 5)")
        self.conn.commit()
        self.assertEqual(self._ids(), set())


class TestSuffixedGenericLocationNames(unittest.TestCase):
    """A generic place name carrying a state/country suffix must still count.

    `generic_locations` is matched by exact string equality, so "New York, NY"
    never matched the "new york" entry and the row never became a detail-crawl
    candidate. Measured 2026-08-31: 1,781 crawl_event rows were stranded this
    way. The Moth lost the venue on every event because its listing page
    emits the city-filter label "New York, NY".
    """

    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.executescript(SCHEMA)
        self.conn.execute(
            "INSERT INTO websites (id, name, skip_reenrichment) VALUES (199,'The Moth',0)")
        self.conn.execute(
            "INSERT INTO websites (id, name, skip_reenrichment) VALUES (763,'Big Reuse',0)")
        self.conn.execute(
            "INSERT INTO crawl_results (id, website_id, crawled_at) VALUES (1, 199, ?)",
            (RECRAWL_AT,))
        self.conn.execute(
            "INSERT INTO crawl_results (id, website_id, crawled_at) VALUES (2, 763, ?)",
            (RECRAWL_AT,))
        self.conn.commit()
        self.cur = _ShimCursor(self.conn)

    def _add(self, ce_id, location_name, crawl_result_id=1):
        # A real description and an occurrence, so the ONLY thing that can make
        # this row a candidate is the location_name test under examination.
        self.conn.execute(
            "INSERT INTO crawl_events (id, crawl_result_id, name, url, location_name,"
            " description, detail_crawl_attempts, created_at)"
            " VALUES (?, ?, ?, ?, ?, 'A real description.', 0, ?)",
            (ce_id, crawl_result_id, 'Event %d' % ce_id,
             'https://stories.example/tickets/e%d' % ce_id, location_name, FRESH_AT))
        self.conn.execute(
            "INSERT INTO crawl_event_occurrences (id, crawl_event_id) VALUES (?, ?)",
            (ce_id, ce_id))
        self.conn.commit()

    def _alt(self, alt_id, location_id, name, website_id):
        self.conn.execute(
            "INSERT INTO location_alternate_names (id, location_id, alternate_name, website_id)"
            " VALUES (?, ?, ?, ?)", (alt_id, location_id, name, website_id))
        self.conn.commit()

    def _ids(self):
        return {row[0] for row in pipeline_db.get_detail_crawl_candidates(self.cur)}

    def test_bare_generic_name_still_qualifies(self):
        """The pre-existing exact-match arm must be untouched."""
        self._add(1, 'New York')
        self.assertEqual(self._ids(), {1})

    def test_state_suffixed_generic_name_now_qualifies(self):
        """The regression this fix closes."""
        self._add(2, 'New York, NY')
        self.assertEqual(self._ids(), {2})

    def test_repeated_suffixes_are_stripped(self):
        self._add(3, 'Central Park, New York, NY, US')
        self.assertEqual(self._ids(), {3})

    def test_real_venue_ending_in_a_place_name_is_not_generic(self):
        """No comma, so no strip.

        "Coney Island USA" is a real venue (loc 3390, 1208 Surf Ave, 106 live
        events). Stripping a suffix without requiring a comma would have made it
        generic and burned 483 rows of pointless detail crawls. "Museum of the
        City of New York" is the same trap without any suffix token at all.
        """
        self._add(4, 'Coney Island USA')
        self._add(5, 'Museum of the City of New York')
        self.assertEqual(self._ids(), set())

    def test_website_scoped_alt_name_suppresses_the_new_arm(self):
        """A site that deliberately maps a suffixed place name to its one venue.

        Big Reuse's own site uses "Bronx, NY" to mean its Bronx location, so a
        detail crawl is wasted work -- the matcher already resolves it.
        """
        self._alt(1, 2331, 'bronx, ny', 763)
        self._add(6, 'Bronx, NY', crawl_result_id=2)
        self.assertEqual(self._ids(), set())

    def test_scoped_alt_for_a_different_website_does_not_suppress(self):
        """The guard is per-website; another site's fallback must not apply."""
        self._alt(1, 2331, 'bronx, ny', 763)
        self._add(7, 'Bronx, NY', crawl_result_id=1)   # the other crawl
        self.assertEqual(self._ids(), {7})

    def test_global_alt_name_suppresses_the_new_arm(self):
        self._alt(2, 2208, 'brooklyn, ny', None)
        self._add(8, 'Brooklyn, NY')
        self.assertEqual(self._ids(), set())

    def test_scoped_alt_does_not_suppress_the_pre_existing_exact_arm(self):
        """Deliberate asymmetry, and it was measured.

        19,589 of the 46,156 rows the exact arm already catches have a scoped
        alt. Guarding that arm too would silently drop 42% of existing
        candidates, so the guard is confined to the new suffix arm.
        """
        self._alt(3, 999, 'chelsea', 199)
        self._add(9, 'Chelsea')
        self.assertEqual(self._ids(), {9})

    def test_a_real_venue_name_is_never_a_candidate(self):
        self._add(10, 'The Bell House')
        self.assertEqual(self._ids(), set())


if __name__ == '__main__':
    unittest.main()


class TestKnownCompleteSkipAndSiteCap(unittest.TestCase):
    """Cost controls added 2026-09-19 after 924 BPL + 547 Local Wine Events detail
    fetches per run re-read pages whose events already carried a description
    and a location from a previous detail crawl."""

    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.executescript(SCHEMA)
        self.conn.execute("INSERT INTO %s (id, name, skip_reenrichment) VALUES (4,'BPL',0)" % 'websites')
        self.conn.execute("INSERT INTO crawl_results (id, website_id, crawled_at) VALUES (1, 4, ?)",
                          (RECRAWL_AT,))
        self.conn.commit()
        self.cur = _ShimCursor(self.conn)
        self._old_cap = os.environ.get('DETAIL_CRAWL_SITE_CAP')

    def tearDown(self):
        if self._old_cap is None:
            os.environ.pop('DETAIL_CRAWL_SITE_CAP', None)
        else:
            os.environ['DETAIL_CRAWL_SITE_CAP'] = self._old_cap

    def _add(self, ce_id, url, dated=True, description='No description available.', name=None):
        self.conn.execute(
            "INSERT INTO crawl_events (id, crawl_result_id, name, url, location_name,"
            " description, detail_crawl_attempts, created_at)"
            " VALUES (?, 1, ?, ?, 'Macon Library', ?, 0, ?)",
            (ce_id, name or f'Event {ce_id}', url, description, FRESH_AT))
        if dated:
            self.conn.execute("INSERT INTO crawl_event_occurrences (crawl_event_id) VALUES (?)", (ce_id,))
        self.conn.commit()

    def _known(self, event_id, url, description='Real prose about the event.', location_id=5, archived=0,
               name=None):
        self.conn.execute("INSERT INTO events (id, name, archived, location_id, description) VALUES (?,?,?,?,?)",
                          (event_id, name, archived, location_id, description))
        self.conn.execute("INSERT INTO event_urls (event_id, url) VALUES (?,?)", (event_id, url))
        self.conn.commit()

    def _ids(self):
        return {row[0] for row in pipeline_db.get_detail_crawl_candidates(self.cur)}

    def test_dated_event_whose_url_is_already_complete_is_skipped(self):
        self._add(1, 'https://city-library.example/node/1')
        self.conn.execute('UPDATE crawl_events SET location_id=5 WHERE id=1')
        self._known(100, 'https://city-library.example/node/1')
        self.assertEqual(self._ids(), set())

    def test_unresolved_venue_cannot_inherit_known_completeness(self):
        # The live DSA replay created an unmapped twin when Bronx River was
        # unresolved: the merger cannot inherit the known event's venue here.
        url = 'https://actionnetwork.org/events/bronx-river-ride'
        name = 'NYC-DSA Pedalers Union — Bronx River Ride'
        self._add(1, url, name=name)
        self.conn.execute("UPDATE crawl_events SET location_name='Bronx River' WHERE id=1")
        self._known(242736, url, location_id=7974, name=name)
        self.assertEqual(self._ids(), {1})

    def test_undated_event_is_still_fetched_even_when_url_is_known(self):
        self._add(2, 'https://city-library.example/node/2', dated=False)
        self._known(101, 'https://city-library.example/node/2')
        self.assertEqual(self._ids(), {2})

    def test_dsa_placeholder_venue_does_not_inherit_offsite_completeness(self):
        url = 'https://actionnetwork.org/events/trash-cleanup-in-greater-inwood'
        name = 'Trash Cleanup in Greater Inwood'
        self._add(1, url, name=name)
        self.conn.execute("UPDATE crawl_events SET location_id=1940, location_name='NYC-DSA' WHERE id=1")
        self._known(242737, url, location_id=415, name=name)
        self.assertEqual(self._ids(), {1})
        # A still-present hidden twin must not reinstate the unsafe skip.
        self._known(268903, url, location_id=1940, name=name)
        self.conn.execute('UPDATE events SET suppressed=1 WHERE id=268903')
        self.assertEqual(self._ids(), {1})
        # Enrichment resolves the venue, making the next skip safe.
        self.conn.execute('UPDATE crawl_events SET location_id=415 WHERE id=1')
        self.assertEqual(self._ids(), set())

    def test_matching_venue_preserves_known_complete_cost_control(self):
        self._add(1, 'https://city-library.example/node/1')
        self.conn.execute('UPDATE crawl_events SET location_id=5 WHERE id=1')
        self._known(100, 'https://city-library.example/node/1', location_id=5)
        self.assertEqual(self._ids(), set())

    def test_saved_known_skip_is_rechecked_without_admitting_cap_tail(self):
        url = 'https://actionnetwork.org/events/coffee'
        self._add(1, url, name='Coffee with Comrades')
        self.conn.execute('UPDATE crawl_events SET location_id=5 WHERE id=1')
        self._known(100, url, location_id=5, name='Coffee with Comrades')
        self._add(2, 'https://example.org/deferred')
        skipped = []
        rows = pipeline_db.get_detail_crawl_candidates(self.cur, known_complete_skips=skipped)
        self.assertEqual(skipped, [1])
        self.assertEqual([row[0] for row in rows], [2])
        self.conn.execute('UPDATE events SET location_id=6 WHERE id=100')
        rows = pipeline_db.get_detail_crawl_candidates(self.cur, crawl_event_ids=skipped)
        self.assertEqual([row[0] for row in rows], [1])
        self.assertEqual(pipeline_db.get_detail_crawl_candidates(self.cur, crawl_event_ids=[]), [])

    def test_conflicting_visible_venues_require_detail_evidence(self):
        # A coarse, multi-edition Socialism 101 owner at the organizer office
        # must not vouch for a URL also owned by the reviewed offsite event.
        url = 'https://actionnetwork.org/events/socialism-101-77'
        self._add(1, url, name='Socialism 101')
        self.conn.execute('UPDATE crawl_events SET location_id=1940 WHERE id=1')
        self._known(174069, url, location_id=1940, name='Socialism 101')
        self._known(255389, url, location_id=11039, name='Socialism 101 — CBK Office')
        self.assertEqual(self._ids(), {1})
        # Historical hidden/archived alternatives do not add ambiguity.
        self.conn.execute('UPDATE events SET suppressed=1 WHERE id=255389')
        self.assertEqual(self._ids(), set())
        self.conn.execute('UPDATE events SET suppressed=0, archived=1 WHERE id=255389')
        self.assertEqual(self._ids(), set())

    def test_hidden_only_event_cannot_supply_completeness(self):
        self._add(1, 'https://city-library.example/node/1')
        self._known(100, 'https://city-library.example/node/1')
        self.conn.execute('UPDATE events SET suppressed=1 WHERE id=100')
        self.assertEqual(self._ids(), {1})

    def test_name_and_venue_must_belong_to_the_same_visible_canonical(self):
        url = 'https://example.org/reused-event'
        self._add(1, url, name='Pottery Workshop')
        self.conn.execute('UPDATE crawl_events SET location_id=5 WHERE id=1')
        self._known(100, url, location_id=5, name='Bird Watching')
        self._known(101, url, location_id=6, name='Pottery Workshop')
        self.assertEqual(self._ids(), {1})

    def test_known_event_missing_location_or_description_does_not_count(self):
        self._add(3, 'https://city-library.example/node/3')
        self._known(102, 'https://city-library.example/node/3', location_id=None)
        self._add(4, 'https://city-library.example/node/4')
        self._known(103, 'https://city-library.example/node/4', description='No description available.')
        self._add(5, 'https://city-library.example/node/5')
        self._known(104, 'https://city-library.example/node/5', archived=1)
        self.assertEqual(self._ids(), {3, 4, 5})

    def test_reused_slug_for_a_different_show_is_fetched(self):
        # The Moth, 2026-09-25: /tickets/magic-18 was reused for "Teenage
        # Nightmares" while a live "Magic" event still carried the URL.
        self._add(6, 'https://stories.example/tickets/magic-18', name='Teenage Nightmares')
        self._known(105, 'https://stories.example/tickets/magic-18', name='Magic')
        self.assertEqual(self._ids(), {6})

    def test_merger_naming_variant_keeps_the_skip(self):
        self._add(7, 'https://stage.example/events/x', name='Eric Idle, Idle in Provence')
        self.conn.execute('UPDATE crawl_events SET location_id=5 WHERE id=7')
        self._known(106, 'https://stage.example/events/x', name='Symphony Space Eric Idle, Idle in Provence')
        self.assertEqual(self._ids(), set())

    def test_name_without_significant_words_keeps_the_skip(self):
        self._add(8, 'https://example.org/e/8', name='The Show')
        self.conn.execute('UPDATE crawl_events SET location_id=5 WHERE id=8')
        self._known(107, 'https://example.org/e/8', name='Pulverize the Sound')
        self.assertEqual(self._ids(), set())

    def test_site_cap_defers_the_tail_and_can_be_disabled(self):
        for i in range(10, 16):
            self._add(i, f'https://city-library.example/node/{i}')
        os.environ['DETAIL_CRAWL_SITE_CAP'] = '4'
        self.assertEqual(len(self._ids()), 4)
        os.environ['DETAIL_CRAWL_SITE_CAP'] = '0'
        self.assertEqual(len(self._ids()), 6)
