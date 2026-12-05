"""BL25 / BL103 merger items of the 2026-11-24 backlog pass.

1. "<program> (Family Concert)" and "<program>" on one day at two hours are two
   ticketed performances, not two sessions of one program. mmc.band (w2263)
   listed PACS "Beethoven (Family Concert)" 2pm and "Beethoven" 5pm on
   2027-02-06 as two records (cr 144999, ce 1802914 / 1802915); the merge put
   both on 333919 (split by hand into 333976 on 11-20). "family concert" is now
   a sub-event kind phrase, so the K path of `_sibling_listing_veto` keeps them
   apart unless they share a (date, clock) slot.
2. The merge only added occurrences, so a span the publisher extended (Lisson
   312302 / 246813: 11/04-01/09 beside 11/04-01/23) or a day whose slots it
   moved (Watermill 264364) kept the old rows. `plan_superseded_spans` retires
   an extended span, bounded to the same website re-stating the event. Moved
   slots are not handled (measured unsafe, see the merger comment).
3. The same-run duplicate collapse folds a suppressed archived twin into the
   visible keeper only when it is a plain copy of the keeper's title (no other
   listings, no redirect elsewhere, no reviewed source identity).
"""
import io
import os
import sys
import unittest
from contextlib import redirect_stdout
from datetime import date
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import merger
from merger import are_names_similar


class TestFamilyConcertKind(unittest.TestCase):
    WEBSITE = 2263
    PROGRAM = 'Park Avenue Chamber Symphony: Beethoven'
    FAMILY = 'Park Avenue Chamber Symphony: Beethoven (Family Concert)'
    PROGRAM_URL = 'mmc.band/calendar-details?recordid=recffuovy9csiygvi'
    FAMILY_URL = 'mmc.band/calendar-details?recordid=recicjftmzsjnge1c'

    def _veto(self, name, url_key, slots, cand_name, cand_url, cand_slots):
        candidate = {'id': 333919, 'name': cand_name, 'website_id': self.WEBSITE,
                     'suppressed': 0}
        return merger._sibling_listing_veto(
            name, url_key, self.WEBSITE, slots, 1802915, candidate, cand_slots,
            [(1802914, self.FAMILY), (1802915, self.PROGRAM)],
            {(self.WEBSITE, 'mmc.band/calendar')},
            {(self.WEBSITE, self.PROGRAM_URL): 1, (self.WEBSITE, self.FAMILY_URL): 1},
            {333919: {cand_url}})

    def test_names_alone_match(self):
        self.assertTrue(are_names_similar(self.PROGRAM, self.FAMILY))

    def test_family_concert_is_a_kind(self):
        self.assertEqual(merger._subevent_kind_extension(self.PROGRAM, self.FAMILY),
                         'family concert')
        self.assertEqual(merger._subevent_kind_extension(
            'Romeo and Juliet', 'Romeo and Juliet (Family Concert)'), 'family concert')

    def test_other_audience_words_are_not_kinds(self):
        for short, long_name in (('Storytime', 'Family Storytime'),
                                 ('Crafternoon', 'Kids Crafternoon'),
                                 ('PAW Patrol: The Dino Movie', 'PAW Patrol: The Dino Movie (Sensory)'),
                                 ('Game Time', 'Family Game Time')):
            with self.subTest(long_name=long_name):
                self.assertIsNone(merger._subevent_kind_extension(short, long_name))

    def test_5pm_concert_skips_the_2pm_family_row(self):
        self.assertTrue(self._veto(
            self.PROGRAM, self.PROGRAM_URL, {('2027-02-06', '5pm')},
            self.FAMILY, self.FAMILY_URL, {('2027-02-06', '2pm')}))

    def test_family_concert_skips_the_concert_row(self):
        self.assertTrue(self._veto(
            self.FAMILY, self.FAMILY_URL, {('2027-02-06', '2pm')},
            self.PROGRAM, self.PROGRAM_URL, {('2027-02-06', '5pm')}))

    def test_shared_slot_keeps_one_listing_together(self):
        self.assertFalse(self._veto(
            self.FAMILY, self.FAMILY_URL, {('2027-02-06', '2pm')},
            self.PROGRAM, self.PROGRAM_URL, {('2027-02-06', '2pm')}))


D = date.fromisoformat


def occ(sd, st='', ed=None, et=''):
    return (D(sd), st, D(ed) if ed else None, et)


def row(sd, st='', ed=None, et='', so=0):
    return (D(sd), st, D(ed) if ed else None, et, so)


class TestSupersededSpan(unittest.TestCase):
    """Lisson 246813 Yu Hong: 11/02 said 11/04-01/09, 11/06 on says 01/23."""

    OLD = ('2026-11-04', '', '2027-01-09')
    NEW = ('2026-11-04', '', '2027-01-23')

    def plan(self, sources, incoming_site=3473, incoming=1729855, existing=None, **kw):
        existing = existing or [row(*self.OLD), row(*self.NEW)]
        return merger.plan_superseded_spans(
            (incoming, incoming_site, [occ(*self.NEW)]), sources, existing, **kw)

    def test_extension_by_the_same_site_drops_the_old_span(self):
        self.assertEqual(self.plan([(1702184, 3473, [occ(*self.OLD)])]),
                         {(D('2026-11-04'), '', D('2027-01-09'))})

    def test_old_span_also_from_another_site_stays(self):
        self.assertEqual(self.plan([(1702184, 3473, [occ(*self.OLD)]),
                                    (1702190, 2283, [occ(*self.OLD)])]), set())

    def test_unsourced_old_span_stays(self):
        self.assertEqual(self.plan([]), set())

    def test_old_span_restated_later_stays(self):
        """A carrier newer than the incoming listing (a replay of an old crawl)."""
        self.assertEqual(self.plan([(1785238, 3473, [occ(*self.OLD)])]), set())

    def test_shortening_is_not_handled(self):
        self.assertEqual(merger.plan_superseded_spans(
            (1729855, 3473, [occ(*self.OLD)]), [(1702184, 3473, [occ(*self.NEW)])],
            [row(*self.OLD), row(*self.NEW)]), set())

    def test_session_spans_are_not_erased_by_an_envelope(self):
        """Weaving 102 240263: two weekend sessions, then one 11/21-12/06 span."""
        first, second = ('2026-11-21', '', '2026-11-22'), ('2026-12-05', '', '2026-12-06')
        envelope = ('2026-11-21', '', '2026-12-06')
        self.assertEqual(merger.plan_superseded_spans(
            (1763361, 4545, [occ(*envelope)]),
            [(1514318, 4545, [occ(*first), occ(*second)])],
            [row(*first), row(*second), row(*envelope)]), set())

    def test_timed_rows_are_untouched(self):
        self.assertEqual(self.plan([(1702184, 3473, [occ(*self.OLD)])],
                                   existing=[row('2026-11-04', '7pm', '2027-01-09'),
                                             row(*self.NEW)]), set())

    def test_open_run_horizon_end_is_not_an_extension(self):
        self.assertEqual(self.plan([(1702184, 3473, [occ(*self.OLD)])],
                                   horizon_spans={('2026-11-04', '2027-01-23')}), set())


@unittest.skipUnless(os.environ.get('FOMO_TEST_TEMP_DB') == '1',
                     'Opt in to connection-local MariaDB tests with FOMO_TEST_TEMP_DB=1')
class TestHiddenTwinCollapse(unittest.TestCase):
    """3. The same-run collapse folded hidden 110105 "The Stand Presents" (21
    lineup sources) into visible 308989 and deleted it (2026-11-20 15:11)."""

    DAY = D('2026-11-25')
    SCHEMAS = {
        'events': ('id INT PRIMARY KEY, name VARCHAR(255), website_id INT, '
                   'location_id INT, location_name VARCHAR(255), '
                   'archived INT DEFAULT 0, suppressed INT DEFAULT 0'),
        'event_occurrences': ('id INT AUTO_INCREMENT PRIMARY KEY, event_id INT, '
                              'start_date DATE, start_time VARCHAR(20), end_date DATE, '
                              'end_time VARCHAR(20), sort_order INT DEFAULT 0'),
        'event_merge_redirects': 'duplicate_id INT PRIMARY KEY, survivor_id INT, survivor_name VARCHAR(500)',
        'event_source_identities': 'event_id INT, crawl_event_id INT',
        'event_sources': 'event_id INT, crawl_event_id INT, UNIQUE(event_id,crawl_event_id)',
        'crawl_events': 'id INT PRIMARY KEY, name VARCHAR(255)',
        'event_urls': 'event_id INT, url VARCHAR(255), UNIQUE(event_id,url)',
        'event_tags': 'event_id INT, tag_id INT, UNIQUE(event_id,tag_id)',
        'event_tag_blocks': 'event_id INT, tag_id INT, reason TEXT, UNIQUE(event_id,tag_id)',
        'website_urls': 'website_id INT, url VARCHAR(255)',
        'locations': 'id INT PRIMARY KEY, lat DOUBLE, lng DOUBLE',
        'dedupe_dismissed_pairs': ('event_id_a INT, event_id_b INT, reason VARCHAR(500), '
                                   'dismissed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, '
                                   'UNIQUE(event_id_a,event_id_b), CHECK(event_id_a < event_id_b)'),
    }

    def setUp(self):
        from db import create_connection
        self.conn = create_connection()
        self.addCleanup(self.conn.close)
        self.cur = self.conn.cursor()
        for table, schema in self.SCHEMAS.items():
            self.cur.execute(f'CREATE TEMPORARY TABLE {table} ({schema})')
        icons = patch('event_icon_assignments.merge_assignments')
        icons.start()
        self.addCleanup(icons.stop)
        self.cur.execute('INSERT INTO locations VALUES (10,40.7,-74)')
        for eid, archived, suppressed in ((308989, 0, 0), (110105, 1, 1)):
            self.cur.execute("INSERT INTO events VALUES (%s,'The Stand Presents',118,10,'The Stand',%s,%s)",
                             (eid, archived, suppressed))
            self.cur.execute("INSERT INTO event_occurrences(event_id,start_date,start_time) "
                             "VALUES (%s,%s,'9pm')", (eid, self.DAY))
        self.cur.execute("INSERT INTO crawl_events VALUES (1,'The Stand Presents'),"
                         "(2,'The Stand Presents: Oscar Aydin, TaTa Sherise, & More!'),"
                         "(3,'The Stand Presents')")
        self.cur.execute('INSERT INTO event_sources VALUES (308989,1),(110105,3)')

    def collapse(self):
        with redirect_stdout(io.StringIO()) as out:
            n = merger._deduplicate_same_name_events(self.cur, self.conn, self.DAY, website_ids=[118])
        return n, out.getvalue()

    def exists(self, eid):
        self.cur.execute('SELECT COUNT(*) FROM events WHERE id=%s', (eid,))
        return self.cur.fetchone()[0] == 1

    def test_plain_hidden_copy_is_still_folded(self):
        n, _ = self.collapse()
        self.assertEqual(n, 1)
        self.assertFalse(self.exists(110105))

    def test_hidden_row_holding_other_listings_is_kept(self):
        self.cur.execute('INSERT INTO event_sources VALUES (110105,2)')
        n, log = self.collapse()
        self.assertEqual(n, 0)
        self.assertTrue(self.exists(110105))
        self.assertIn('HIDDEN-TWIN-KEPT e110105', log)
        self.cur.execute('SELECT event_id FROM event_sources WHERE crawl_event_id=2')
        self.assertEqual(self.cur.fetchall(), [(110105,)])

    def test_hidden_row_redirected_elsewhere_is_kept(self):
        self.cur.execute("INSERT INTO events VALUES (5,'Other',118,10,'The Stand',0,0)")
        self.cur.execute("INSERT INTO event_merge_redirects VALUES (110105,5,'Other')")
        n, _ = self.collapse()
        self.assertEqual(n, 0)
        self.assertTrue(self.exists(110105))

    def test_hidden_row_redirected_to_the_keeper_is_folded(self):
        self.cur.execute("INSERT INTO event_merge_redirects VALUES (110105,308989,'The Stand Presents')")
        n, _ = self.collapse()
        self.assertEqual(n, 1)

    def test_hidden_row_with_reviewed_identity_is_kept(self):
        self.cur.execute('INSERT INTO event_source_identities VALUES (110105,3)')
        n, _ = self.collapse()
        self.assertEqual(n, 0)

    def test_visible_archived_twin_is_unaffected(self):
        self.cur.execute('UPDATE events SET suppressed=0 WHERE id=110105')
        self.cur.execute('INSERT INTO event_sources VALUES (110105,2)')
        n, _ = self.collapse()
        self.assertEqual(n, 1)


if __name__ == '__main__':
    unittest.main()
