"""What a merge leaves behind, run end to end against a scratch database.

Audit 2026-12-23 (DATA-1 to DATA-5, DATA-7, DATA-12). See merge_harness.
"""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mysql.connector
from merge_harness import MergeTestCase, schema_statements
import db
import merger

NO_DESCRIPTION = merger.NO_DESCRIPTION


class SchemaTests(unittest.TestCase):
    def test_semicolons_in_comments_and_quotes_do_not_split(self):
        self.assertEqual(
            schema_statements("-- a; b\nCREATE TABLE t (x INT COMMENT 'one; two'); /* c; */ DROP TABLE t;"),
            ["CREATE TABLE t (x INT COMMENT 'one; two')", 'DROP TABLE t'])


class BasicTests(MergeTestCase):
    def test_a_relisted_event_is_one_row(self):
        hall = self.world.location('Harbor Hall')
        site = self.world.website('Harbor', 'https://harbor.test/events', locations=[hall])
        slots = [(self.world.day(10), '7pm')]
        first = self.world.listing(self.world.crawl(site, days_ago=1), 'Moonlight Concert', slots,
                                   url='https://harbor.test/e/1', location_id=hall)
        self.assertEqual(self.world.merge(), (1, 0))
        second = self.world.listing(self.world.crawl(site), 'Moonlight Concert', slots,
                                    url='https://harbor.test/e/1', location_id=hall)
        self.assertEqual(self.world.merge(), (0, 1))
        [event] = self.world.events()
        self.assertEqual(event['sources'], [first, second])
        self.assertEqual(event['urls'], ['https://harbor.test/e/1'])
        self.assertEqual(event['slots'], [(self.world.day(10), '7pm')])


class HarborCase(MergeTestCase):
    """One venue, its own site, and a city guide that also lists its events."""
    LISTING = 'https://harbor.test/events'
    PAGE = 'https://harbor.test/e/moonlight'

    def setUp(self):
        super().setUp()
        world = self.world
        self.hall = world.location('Harbor Hall')
        self.harbor = world.website('Harbor Hall', self.LISTING, locations=[self.hall])
        self.guide = world.website('City Guide', 'https://guide.test/list')
        self.show = [(world.day(5), '8pm')]

    def list_event(self, site=None, name='Moonlight Jazz Orchestra', slots=None, **columns):
        columns.setdefault('location_id', self.hall)
        columns.setdefault('location_name', 'Harbor Hall')
        columns.setdefault('description', 'A big band plays under the stars.')
        return self.world.listing(self.world.crawl(site or self.harbor), name,
                                  slots or self.show, **columns)

    def only_event(self):
        events = self.world.events()
        self.assertEqual(len(events), 1, events)
        return events[0]


class DuplicateCleanupKeepsTheBetterRow(HarborCase):
    """DATA-1: the older row stays, and takes what only the newer one knows."""

    def unresolved_then_resolved(self, first_url, second_url):
        self.list_event(url=first_url, location_id=None, location_name='Pier 9 stage',
                        description=NO_DESCRIPTION)
        self.world.merge()
        self.list_event(url=second_url, emoji='🎷')
        self.world.merge()
        return self.only_event()

    def test_the_venue_link_and_text_reach_the_kept_row(self):
        for first, second in [(self.LISTING, self.PAGE), (None, self.PAGE),
                              (self.PAGE + '-1', self.PAGE + '-2')]:
            with self.subTest(first=first, second=second):
                self.setUp()
                event = self.unresolved_then_resolved(first, second)
                self.assertEqual(event['location_id'], self.hall)
                self.assertEqual(event['urls'][0], second)
                self.assertNotIn(self.LISTING, event['urls'])
                self.assertEqual(event['description'], 'A big band plays under the stars.')
                self.assertEqual(event['emoji'], '🎷')

    def test_a_listing_page_is_only_the_last_resort_link(self):
        event = self.unresolved_then_resolved(self.PAGE, self.LISTING)
        self.assertEqual(event['location_id'], self.hall)
        self.assertEqual(event['urls'], [self.PAGE])
        self.setUp()
        self.assertEqual(self.unresolved_then_resolved(None, self.LISTING)['urls'], [self.LISTING])

    def pair(self, keeper=None, newer=None, keeper_urls=(), newer_urls=()):
        """Two rows of one event, the newer one created by this merge."""
        common = dict(name='Moonlight Jazz Orchestra', website_id=self.harbor)
        kept = self.world.event(slots=self.show, urls=keeper_urls, **{
            **common, 'location_name': 'Pier 9 stage', 'description': 'The kept text.',
            'emoji': '🎺', **(keeper or {})})
        gone = self.world.event(slots=self.show, urls=newer_urls, **{
            **common, 'location_id': self.hall, 'location_name': 'Harbor Hall',
            'description': 'The newer text.', 'emoji': '🎷', **(newer or {})})
        return kept, gone

    def cleanup(self, edit_logger=None):
        with redirect_stdout(io.StringIO()):
            return merger._deduplicate_same_name_events(
                self.world.cur, self.world.conn, self.world.today, edit_logger)

    def test_only_gaps_are_filled(self):
        annex = self.world.location('Harbor Annex')
        kept, _ = self.pair(keeper={'location_id': annex}, newer={'location_id': None},
                            keeper_urls=[self.PAGE])
        self.assertEqual(self.cleanup(), 1)
        event = self.only_event()
        self.assertEqual((event['id'], event['location_id']), (kept, annex))
        self.assertEqual((event['description'], event['emoji']), ('The kept text.', '🎺'))
        self.assertEqual(event['urls'], [self.PAGE])

    def test_one_link_stays_primary(self):
        self.pair(keeper_urls=[self.PAGE], newer_urls=[self.PAGE + '-2', self.PAGE + '-3'])
        self.cleanup()
        orders = self.world.rows('SELECT url, sort_order FROM event_urls ORDER BY sort_order')
        self.assertEqual(orders, [(self.PAGE + '-2', 0), (self.PAGE, 1), (self.PAGE + '-3', 2)])

    def test_a_placeholder_label_follows_the_venue(self):
        self.pair(keeper={'location_name': 'TBA'}, newer={'sublocation': 'Main Room'})
        self.cleanup()
        event = self.only_event()
        self.assertEqual((event['location_name'], event['sublocation']), ('Harbor Hall', 'Main Room'))

    def test_a_reviewed_unknown_venue_is_not_filled(self):
        self.world.insert('event_venue_overrides', website_id=self.harbor,
                          event_name='Moonlight Jazz Orchestra', source_url=self.PAGE,
                          valid_from=self.world.day(-30), valid_until=self.world.day(60),
                          location_id=None, location_name='Venue shared with ticket holders',
                          evidence_url=self.PAGE, reason='The page withholds the venue')
        self.pair(keeper_urls=[self.PAGE], newer_urls=[self.PAGE + '-2'])
        self.cleanup()
        self.assertIsNone(self.only_event()['location_id'])

    def test_an_excluded_link_is_not_moved(self):
        kept, _ = self.pair(keeper={'location_id': self.hall}, keeper_urls=[self.PAGE],
                            newer_urls=[self.PAGE + '-dead'])
        self.world.execute('INSERT INTO event_urls (event_id, url, sort_order) VALUES (%s, %s, 1)',
                           (kept, self.PAGE + '-dead'))
        merger.canonical_url_identity.record_url_exclusion(self.world.cur, kept, self.PAGE + '-dead', self.PAGE,
                                       'The page answers 404')
        self.world.execute('DELETE FROM event_urls WHERE event_id = %s AND url = %s',
                           (kept, self.PAGE + '-dead'))
        self.cleanup()
        self.assertEqual(self.only_event()['urls'], [self.PAGE])

    def test_a_reviewed_source_identity_moves_with_its_source(self):
        kept, gone = self.pair()
        ce = self.list_event(url=self.PAGE)
        self.world.link(gone, ce)
        self.world.insert('event_source_identities', event_id=gone, crawl_event_id=ce,
                          identity='{}', review_reason='Reviewed owner')
        self.cleanup()
        self.assertEqual(self.world.rows('SELECT event_id, crawl_event_id FROM event_source_identities'),
                         [(kept, ce)])

    def test_a_filled_venue_keeps_a_third_row_elsewhere_apart(self):
        annex = self.world.location('Harbor Annex')
        later = (self.world.day(12), '8pm')
        kept, _ = self.pair()
        self.world.insert('event_occurrences', event_id=kept, start_date=later[0], start_time=later[1])
        self.world.event('Moonlight Jazz Orchestra', [later], website_id=self.harbor, location_id=annex)
        self.assertEqual(self.cleanup(), 1)
        self.assertEqual([e['location_id'] for e in self.world.events()], [self.hall, annex])

    def test_an_archived_twin_lends_nothing(self):
        self.pair(newer={'archived': 1}, newer_urls=[self.PAGE])
        self.assertEqual(self.cleanup(), 1)
        event = self.only_event()
        self.assertEqual((event['location_id'], event['urls']), (None, []))

    def test_the_delete_record_names_the_kept_row(self):
        kept, gone = self.pair()
        self.cleanup(merger._merge_edit_logger(self.world.cur, self.world.conn, {'merge_id': 'm'}))
        [(old, info)] = self.world.rows(
            "SELECT old_value, editor_info FROM edits WHERE action = 'DELETE' AND record_id = %s", (gone,))
        self.assertEqual(json.loads(old)['merged_into'], kept)
        self.assertEqual(json.loads(info), {'merge_id': 'm'})
        updates = dict(self.world.rows(
            "SELECT field_name, new_value FROM edits WHERE action = 'UPDATE' AND record_id = %s", (kept,)))
        self.assertEqual(updates['location_id'], str(self.hall))


class ReusedCrawlsKeepTheirTags(HarborCase):
    """DATA-2: an unchanged page copies the earlier extraction, tags included."""

    def setUp(self):
        super().setUp()
        self.world.tag('Other')
        self.world.tag('Stand Up', parent=self.world.tag('Comedy'))

    def test_a_title_only_event_keeps_its_tags(self):
        crawl = self.world.crawl(self.harbor, days_ago=1)
        self.world.listing(crawl, 'Tuesday Laughs', self.show, ['Comedy', 'Stand Up'], url=self.PAGE,
                           location_id=self.hall, description=NO_DESCRIPTION)
        self.world.merge()
        copy = self.world.crawl(self.harbor)
        self.assertEqual(db.copy_crawl_events(self.world.cur, self.world.conn, crawl, copy), 1)
        self.assertEqual(self.world.rows(
            'SELECT tag FROM crawl_event_tags t JOIN crawl_events ce ON ce.id = t.crawl_event_id '
            'WHERE ce.crawl_result_id = %s ORDER BY t.id', (copy,)), [('Comedy',), ('Stand Up',)])
        self.assertEqual(self.world.merge(), (0, 1))
        self.assertEqual(self.only_event()['tags'], ['Comedy', 'Stand Up'])


class ChangesAreSeenByTheRestOfTheMerge(HarborCase):
    """DATA-3 and DATA-4: one merge gives what two separate merges would."""

    def test_a_date_added_in_this_merge_is_matched(self):
        self.world.event('Moonlight Jazz Orchestra', self.show, [self.PAGE], website_id=self.harbor,
                         location_id=self.hall, location_name='Harbor Hall')
        later = (self.world.day(40), '8pm')
        self.list_event(url=self.PAGE, slots=[*self.show, later])
        self.list_event(self.guide, 'Moonlight Jazz Orchestra Live', [later],
                        url='https://guide.test/x/123')
        self.assertEqual(self.world.merge(), (0, 2))
        self.assertEqual(self.only_event()['slots'], [*self.show, later])

    def test_a_siblings_new_date_is_no_match_within_one_crawl(self):
        title, new_slot = 'Moonlight Jazz Matinee', (self.world.day(40), '2pm')
        event = self.world.event(title, self.show, [self.PAGE], website_id=self.harbor,
                                 location_id=self.hall, location_name='Harbor Hall')
        crawl = self.world.crawl(self.harbor)
        for name, page in ((title, self.PAGE), (f'Virtual {title}', 'https://harbor.test/e/virtual')):
            self.world.listing(crawl, name, [new_slot], url=page, location_id=self.hall)
        self.assertEqual(self.world.merge(), (1, 1))
        kept, virtual = self.world.events()
        self.assertEqual((kept['id'], kept['slots']), (event, [*self.show, new_slot]))
        self.assertEqual((virtual['name'], virtual['slots']), (f'Virtual {title}', [new_slot]))

    def test_a_link_added_in_this_merge_is_matched(self):
        self.world.event('Moonlight Jazz Orchestra', self.show, ['https://harbor.test/old-page'],
                         website_id=self.harbor, location_id=self.hall, location_name='Harbor Hall')
        self.list_event(url=self.PAGE)
        self.list_event(name='Moonlight Jazz: The Orchestra Returns to Harbor', url=self.PAGE,
                        location_id=None, location_name='Main room')
        self.assertEqual(self.world.merge(), (0, 2))
        self.only_event()

    def test_a_page_the_guide_gave_in_this_merge_is_its_page(self):
        page, title = 'https://guide.test/x/123', 'Moonlight Jazz Orchestra'
        event = self.world.event(title, self.show, [page], website_id=self.harbor,
                                 location_id=self.hall, location_name='Harbor Hall')
        # Looks up the pages the guide gave the event, before it gave any.
        self.list_event(self.guide, 'Quilting Circle', location_id=None, location_name='Room 4', url=page)
        self.list_event(self.guide, title, url=page)
        again = self.list_event(self.guide, title, location_id=None, location_name='Room 9', url=page)
        self.world.merge()
        [linked] = self.world.rows('SELECT event_id FROM event_sources WHERE crawl_event_id = %s', (again,))
        self.assertEqual(linked, (event,))

    def test_a_series_that_gets_its_next_date_is_matched_by_its_old_link(self):
        self.world.event('Moonlight Jazz Orchestra', [(self.world.day(-3), '8pm')], [self.PAGE],
                         website_id=self.harbor, location_id=self.hall, location_name='Harbor Hall')
        self.list_event()
        self.list_event(name='Moonlight Jazz: The Orchestra Returns to Harbor', url=self.PAGE,
                        location_id=None, location_name='Main room')
        self.assertEqual(self.world.merge(), (0, 2))
        self.only_event()


class InterruptedArchivalResumes(HarborCase):
    """DATA-5: links saved, then the run died before archival."""

    def interrupted_merge(self):
        with patch.object(merger, '_run_archival_tail', side_effect=RuntimeError('killed')):
            with self.assertRaises(RuntimeError):
                self.world.merge()
        self.world.conn.rollback()

    def test_the_next_merge_finishes_the_tail(self):
        self.list_event(url=self.PAGE)
        self.interrupted_merge()
        self.assertEqual(len(self.world.events()), 1)
        stranded = db.get_stranded_merge_summary(self.world.cur)
        self.assertEqual([(row[1], row[4]) for row in stranded], [(self.harbor, 0)])
        with patch.object(merger, '_run_archival_tail') as tail:
            self.assertEqual(self.world.merge(), (0, 0))
        self.assertEqual(tail.call_args.args[2], [self.harbor])
        self.assertIsNotNone(self.world.value('SELECT merged_at FROM crawl_results'))
        self.assertEqual(db.get_stranded_merge_summary(self.world.cur), [])
        with patch.object(merger, '_run_archival_tail') as tail:
            self.world.merge()
        tail.assert_not_called()

    def test_scope_and_newer_crawls_are_respected(self):
        self.list_event(url=self.PAGE)
        self.interrupted_merge()
        with patch.object(merger, '_run_archival_tail') as tail:
            self.world.merge(website_ids=[self.guide])
        tail.assert_not_called()
        self.assertIsNone(self.world.value('SELECT merged_at FROM crawl_results'))

    def test_a_held_listing_keeps_its_site_held_after_its_dates_pass(self):
        crawl = self.world.crawl(self.harbor, days_ago=9)
        linked = self.world.listing(crawl, 'Moonlight Jazz Orchestra', self.show, location_id=self.hall)
        event = self.world.event('Moonlight Jazz Orchestra', self.show, website_id=self.harbor)
        self.world.link(event, linked)
        held = self.world.listing(crawl, 'Quilting Circle', [(self.world.day(-2), '2pm')])
        with patch.object(merger, '_run_archival_tail') as tail:
            self.world.merge()
        tail.assert_not_called()
        self.assertIsNone(self.world.value('SELECT merged_at FROM crawl_results'))
        self.world.execute('DELETE FROM crawl_events WHERE id = %s', (held,))
        with patch.object(merger, '_run_archival_tail') as tail:
            self.world.merge()
        self.assertEqual(tail.call_args.args[2], [self.harbor])


class PrimaryLinkTests(HarborCase):
    """DATA-7: a listings guide never takes the link from the venue's own page."""
    GUIDE_PAGE = 'https://guide.test/x/123'

    def test_a_guide_page_goes_behind_the_owners_page(self):
        self.list_event(url=self.PAGE)
        self.list_event(self.guide, url=self.GUIDE_PAGE)
        self.world.merge()
        self.assertEqual(self.only_event()['urls'], [self.PAGE, self.GUIDE_PAGE])
        self.list_event(self.guide, url=self.GUIDE_PAGE)
        self.world.merge()
        self.assertEqual(self.only_event()['urls'], [self.PAGE, self.GUIDE_PAGE])

    def test_the_venues_page_takes_over_from_the_guide_that_found_it_first(self):
        self.list_event(self.guide, url=self.GUIDE_PAGE)
        self.world.merge()
        self.list_event(url=self.PAGE)
        self.world.merge()
        self.assertEqual(self.only_event()['urls'], [self.PAGE, self.GUIDE_PAGE])
        self.list_event(self.guide, url=self.GUIDE_PAGE)
        self.world.merge()
        self.assertEqual(self.only_event()['urls'], [self.PAGE, self.GUIDE_PAGE])

    def test_the_owner_can_still_change_its_own_page(self):
        self.list_event(url=self.PAGE)
        self.world.merge()
        self.list_event(url=self.PAGE + '-2')
        self.world.merge()
        self.assertEqual(self.only_event()['urls'], [self.PAGE + '-2', self.PAGE])

    def test_an_aggregator_that_was_first_is_no_owner(self):
        clubs = self.world.website('Club Directory', 'https://clubs.test/list', source_type='aggregator')
        self.world.execute('DELETE FROM website_locations')
        self.list_event(clubs, url='https://clubs.test/club/9')
        self.world.merge()
        self.list_event(url=self.PAGE)
        self.world.merge()
        self.assertEqual(self.only_event()['urls'], [self.PAGE, 'https://clubs.test/club/9'])

    def test_the_kept_link_is_the_only_primary_one(self):
        self.list_event(url=self.PAGE)
        self.world.merge()
        other = 'https://harbor.test/e/tickets'
        self.world.insert('event_urls', event_id=self.only_event()['id'], url=other, sort_order=0)
        self.list_event(self.guide, url=self.GUIDE_PAGE)
        self.world.merge()
        self.assertEqual(self.world.rows('SELECT url, sort_order FROM event_urls ORDER BY sort_order'),
                         [(self.PAGE, 0), (other, 1), (self.GUIDE_PAGE, 2)])

    def test_a_page_its_own_site_dropped_gives_way(self):
        self.list_event(url=self.PAGE)
        self.list_event(self.guide, url=self.GUIDE_PAGE)
        self.world.merge()
        self.world.listing(self.world.crawl(self.harbor), 'Pottery Fair', self.show, url=self.LISTING,
                           location_id=self.hall)
        self.list_event(self.guide, url=self.GUIDE_PAGE)
        self.world.merge()
        self.assertEqual(self.world.events()[0]['urls'], [self.GUIDE_PAGE, self.PAGE])

    def test_a_sites_overview_page_gives_way(self):
        overview = 'https://harbor.test/shows'
        crawl = self.world.crawl(self.harbor)
        for name in ('Moonlight Jazz Orchestra', 'Quilting Circle', 'Chess Night', 'Poetry Slam', 'Swing Class'):
            self.world.listing(crawl, name, self.show, url=overview, location_id=self.hall)
        self.world.merge()
        self.list_event(self.guide, url=self.GUIDE_PAGE)
        self.world.merge()
        [event] = [e for e in self.world.events() if e['name'] == 'Moonlight Jazz Orchestra']
        self.assertEqual(event['urls'], [self.GUIDE_PAGE, overview])

    def test_a_guide_still_replaces_a_guide(self):
        other = self.world.website('Night Guide', 'https://night.test/list')
        self.world.execute('DELETE FROM website_locations')
        self.world.event('Moonlight Jazz Orchestra', self.show, website_id=self.harbor,
                         location_id=self.hall)
        self.list_event(self.guide, url=self.GUIDE_PAGE)
        self.world.merge()
        self.list_event(other, url='https://night.test/e/9')
        self.world.merge()
        self.assertEqual(self.only_event()['urls'], ['https://night.test/e/9', self.GUIDE_PAGE])


class DatelessListings(HarborCase):
    """A listing without dates may confirm an event; it never creates one."""

    def list_dateless(self, **columns):
        columns.setdefault('location_id', self.hall)
        return self.world.listing(self.world.crawl(self.harbor), 'Quilts of the Harbor',
                                  url=self.PAGE, **columns)

    def test_no_match_creates_nothing(self):
        self.list_dateless()
        self.assertEqual(self.world.merge(), (0, 0))
        self.assertEqual(self.world.events(), [])

    def test_a_match_at_another_venue_creates_nothing(self):
        annex = self.world.location('Harbor Annex', lat=41.2, lng=-73.5)
        self.world.event('Quilts of the Harbor', self.show, [self.PAGE], website_id=self.harbor,
                         location_id=annex, location_name='Harbor Annex')
        self.list_dateless(location_name='Harbor Annex')
        self.world.merge()
        self.assertEqual(self.only_event()['sources'], [])

    def test_ongoing_renews_an_open_run_and_other_listings_do_not(self):
        opening = self.world.day(-5)
        for description, end in ((NO_DESCRIPTION, None),
                                 ('An ongoing display of quilts.', self.world.day(60))):
            with self.subTest(description=description):
                self.setUp()
                self.world.event('Quilts of the Harbor', [(opening, '')], website_id=self.harbor,
                                 location_id=self.hall, event_type='Exhibition')
                ce = self.list_dateless(description=description)
                self.world.merge()
                self.assertEqual(self.only_event()['sources'], [ce])
                self.assertEqual(self.world.rows('SELECT start_date, end_date FROM event_occurrences'),
                                 [(opening, end)])


class LocationLabels(HarborCase):
    def test_a_label_copied_from_another_venue_follows_the_pin(self):
        old = self.world.location('Harborside', lat=41.2, lng=-73.5)
        event = self.world.event('Moonlight Jazz Orchestra', self.show, website_id=self.harbor,
                                 location_id=self.hall, location_name='Harborside')
        self.world.link(event, self.world.listing(
            self.world.crawl(self.harbor, days_ago=3), 'Moonlight Jazz Orchestra', self.show,
            location_id=old, location_name='By the water'))
        self.list_event(location_name='The Hall at the Harbor')
        self.world.merge()
        self.assertEqual(self.only_event()['location_name'], 'Harbor Hall')


class SingleOccasions(HarborCase):
    """An opening reception takes neither the exhibition's run on creation nor on a re-crawl."""

    def test_both_write_paths_keep_to_the_day(self):
        run = (self.world.day(5), '', self.world.day(40))
        reception = (self.world.day(5), '6pm')
        for slots in ([run], [reception]):
            self.list_event(name='Opening Reception: Quilts of the Harbor', slots=slots, url=self.PAGE)
            self.world.merge()
        self.list_event(name='Opening Reception: Quilts of the Harbor', slots=[run, reception],
                        url=self.PAGE)
        self.world.merge()
        self.assertEqual(self.only_event()['slots'], [reception])
        self.assertEqual(self.world.rows('SELECT end_date FROM event_occurrences'), [(None,)])


class OneBadListing(HarborCase):
    """DATA-12: a listing that raises is logged and skipped, not the whole merge."""

    def test_the_rest_of_the_merge_survives(self):
        good = self.list_event(name='Moonlight Jazz Orchestra', url=self.PAGE)
        bad = self.list_event(name='Broken Listing', url='https://harbor.test/e/broken')
        after = self.list_event(name='Pottery Fair', url='https://harbor.test/e/pottery',
                                slots=[(self.world.day(6), '1pm')])
        real = db.insert_event_occurrences

        def insert(cursor, event_id, rows, **kwargs):
            written = real(cursor, event_id, rows, **kwargs)
            cursor.execute('SELECT name FROM events WHERE id = %s', (event_id,))
            if cursor.fetchone()[0] == 'Broken Listing':
                raise ValueError('a listing no one expected')
            return written

        with patch.object(db, 'insert_event_occurrences', insert):
            self.assertEqual(self.world.merge(), (2, 0))
        self.assertEqual([(e['name'], e['sources']) for e in self.world.events()],
                         [('Moonlight Jazz Orchestra', [good]), ('Pottery Fair', [after])])
        self.assertIn(f'crawl_event {bad}', self.world.log)
        # It is retried by the next merge, and holds its site's archival until then.
        self.assertIsNone(self.world.value(
            'SELECT cr.merged_at FROM crawl_results cr JOIN crawl_events ce '
            'ON ce.crawl_result_id = cr.id WHERE ce.id = %s', (bad,)))
        self.assertEqual(self.world.merge(), (1, 0))
        self.assertIsNotNone(self.world.value('SELECT MIN(merged_at) FROM crawl_results'))

    def test_a_defect_that_hits_every_listing_stops_the_merge(self):
        for n in range(merger.MAX_FAILED_LISTINGS + 1):
            self.list_event(name=f'Pottery Fair {n}', url=f'https://harbor.test/e/{n}')
        with patch.object(db, 'insert_event_occurrences', side_effect=TypeError('defect')):
            with self.assertRaises(TypeError):
                self.world.merge()
        self.world.conn.rollback()
        self.assertEqual(self.world.events(), [])

    def test_a_lost_transaction_is_not_a_bad_listing(self):
        """After a deadlock InnoDB has dropped the savepoint and everything before it."""
        self.list_event(url=self.PAGE)

        def deadlock(cursor, *args, **kwargs):
            cursor.execute('ROLLBACK')
            raise mysql.connector.errors.InternalError('Deadlock found', errno=1213)

        with patch.object(db, 'insert_event_occurrences', deadlock):
            with self.assertRaises(mysql.connector.errors.InternalError):
                self.world.merge()
        self.assertEqual(self.world.events(), [])


if __name__ == '__main__':
    unittest.main()
