"""BL94 open engine items and the BL88 Mehanata routing miss (2026-11-20).

(a) An archived redirect survivor without an overlapping date declined a
    listing of its own title, so the new date stayed on the hidden loser
    (Bronx River 298150 -> 291207, Nov 19; the NYC Parks copy came in on the
    generic pin l2211 "Manhattan (exact location unspecified)").
(b) `same_capture_reserving` let same-titled listings at OTHER venues reserve
    an event (NYC Parks "Cardio Sculpt" at three parks held 97638 at Torsney).
BL88: an edition key carried onto a row by a listing whose dates were shared
    out over several rows (title-holder weekday routing) vetoed that row's own
    listing (Mehanata 276875, ce 1762076 left on hidden 156307 on 11-12).
"""
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import merger

DUP, SURVIVOR = 298150, 291207
TITLE = 'Friends of Bronx River Forest Meeting'
GENERIC, FOREST, ELSEWHERE = 2211, 6027, 503


def _decide(name, *, archived=True, in_window=False, overlap=False, dateless=False,
            location_id=FOREST, dup_location=FOREST, incoming_generic=False,
            survivor_name=TITLE):
    states = {
        SURVIVOR: {'suppressed': False, 'archived': archived, 'location_id': FOREST,
                   'in_window': in_window, 'name': survivor_name},
        DUP: {'suppressed': True, 'archived': False, 'location_id': dup_location,
              'in_window': True, 'name': TITLE},
    }
    return merger.redirect_route_decision(
        DUP, {DUP: SURVIVOR}, states.get, set(), set(), location_id,
        lambda a, b: a == b, dateless=dateless, dates_overlap=lambda eid: overlap,
        website_id=2, name=name, incoming_generic=incoming_generic)


class ArchivedSurvivorExactTitleTest(unittest.TestCase):

    def test_exact_title_revives_the_archived_survivor(self):
        self.assertEqual(_decide(TITLE), (SURVIVOR, None))
        self.assertEqual(_decide('FRIENDS of Bronx River Forest Meeting!'), (SURVIVOR, None))

    def test_other_title_or_dateless_still_declines(self):
        self.assertEqual(_decide('Friends of Bronx River Forest Volunteer Day'),
                         (None, 'archived'))
        self.assertEqual(_decide(TITLE, dateless=True), (None, 'archived'))

    def test_overlap_rule_unchanged(self):
        self.assertEqual(_decide('Other title', in_window=True, overlap=True), (SURVIVOR, None))

    def test_generic_pin_of_the_duplicate_passes_the_venue_check(self):
        self.assertEqual(_decide(TITLE, location_id=GENERIC, dup_location=GENERIC,
                                 incoming_generic=True), (SURVIVOR, None))

    def test_specific_or_unrelated_pin_stays_cross_venue(self):
        # Not a generic pin.
        self.assertEqual(_decide(TITLE, location_id=ELSEWHERE, dup_location=ELSEWHERE),
                         (None, 'cross_venue'))
        # Generic, but not the pin the reviewed duplicate sat on.
        self.assertEqual(_decide(TITLE, location_id=GENERIC, dup_location=ELSEWHERE,
                                 incoming_generic=True), (None, 'cross_venue'))
        # Generic and the duplicate's pin, but another title.
        self.assertEqual(_decide('Other title', archived=False, location_id=GENERIC,
                                 dup_location=GENERIC, incoming_generic=True),
                         (None, 'cross_venue'))


class ReservationVenueTest(unittest.TestCase):
    INCOMING = 'Interval Walking Sessions'
    HEAD = 'Cardio Sculpt'

    def rows(self):
        return [(i, self.HEAD, merger.normalize_name_for_dedup(self.HEAD), f'parks/{i}')
                for i in (11, 12, 13)]

    def test_same_title_elsewhere_does_not_reserve(self):
        self.assertEqual(len(merger.same_capture_reserving(self.INCOMING, self.HEAD, self.rows())), 3)
        self.assertEqual(merger.same_capture_reserving(
            self.INCOMING, self.HEAD, self.rows(), elsewhere=lambda sid: True), [])

    def test_same_venue_sibling_still_reserves(self):
        reserved = merger.same_capture_reserving(
            self.INCOMING, self.HEAD, self.rows(), elsewhere=lambda sid: sid != 12)
        self.assertEqual([r[0] for r in reserved], [12])


class EditionHoldingsTest(unittest.TestCase):
    """EDITION_HOLDINGS_SQL on an in-memory copy of the three tables."""

    def query(self, links):
        db = sqlite3.connect(':memory:')
        db.executescript(
            "CREATE TABLE crawl_results (id INTEGER, website_id INTEGER);"
            "CREATE TABLE crawl_events (id INTEGER, crawl_result_id INTEGER, raw_data TEXT);"
            "CREATE TABLE event_sources (id INTEGER PRIMARY KEY, event_id INTEGER,"
            " crawl_event_id INTEGER);")
        db.execute("INSERT INTO crawl_results VALUES (142080, 388)")
        db.executemany("INSERT INTO crawl_events VALUES (?, 142080, ?)", [
            (1762075, '{"edition_key": "18"}'), (1762076, '{"edition_key": "21"}'),
            (1700000, '{"edition_key": "21"}')])
        db.executemany("INSERT INTO event_sources (event_id, crawl_event_id) VALUES (?, ?)", links)
        sql = merger.EDITION_HOLDINGS_SQL.replace('%s', '?')
        rows = db.execute(sql, (276875, 388, 1762076, '%"edition_key"%')).fetchall()
        return {merger.edition_key_of(raw) for (raw,) in rows}

    def test_shared_listing_claims_no_edition(self):
        # 11-12: the 18+ Friday listing gave its Saturday to 276875 and its
        # Fridays to 210496.
        held = self.query([(210496, 1762075), (276875, 1762075)])
        self.assertEqual(held, set())
        self.assertFalse(merger.edition_conflict('21', held))

    def test_listing_of_one_event_still_claims_it(self):
        self.assertEqual(self.query([(276875, 1762075)]), {'18'})
        self.assertTrue(merger.edition_conflict('21', {'18'}))
        self.assertEqual(self.query([(276875, 1700000), (210496, 1762075), (276875, 1762075)]),
                         {'21'})


if __name__ == '__main__':
    unittest.main()
