"""A Google Calendar page is where a date was read, never the link visitors get."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import merger
from merge_harness import MergeTestCase
from merger import ListingUrlSet, is_google_calendar_url, visitor_link
from test_grouped_event_urls import GroupedEventURLTests

ENTRY = 'https://www.google.com/calendar/event?eid=YWJjXzIwMjcwMTA5VDAwMDAwMFogeEBn'
NEXT_ENTRY = 'https://www.google.com/calendar/event?eid=YWJjXzIwMjcwMTE2VDAwMDAwMFogeEBn'
EMBED = 'https://calendar.google.com/calendar/embed?src=venue%40group.calendar.google.com'
LISTING = 'https://venue.example/calendar'
PAGE = 'https://tickets.example/e/show-1'


def raw(*urls):
    return json.dumps({'urls': list(urls)})


class IsGoogleCalendarUrl(unittest.TestCase):
    def test_entries_forms_and_calendars(self):
        for url in (ENTRY, EMBED, 'https://google.com/calendar/event?eid=x&ctz=America/New_York',
                    'http://calendar.google.com/calendar/u/0/r/eventedit?text=Show',
                    'https://calendar.google.com/calendar/render?action=TEMPLATE',
                    'https://calendar.google.com/event?action=TEMPLATE', 'https://calendar.google.com/calendar?cid=x'):
            self.assertTrue(is_google_calendar_url(url), url)

    def test_other_pages(self):
        for url in (None, '', LISTING, PAGE, 'https://docs.google.com/forms/d/1/viewform',
                    'https://www.google.com/maps/place/Venue', 'https://www.google.com/calendars-of-art',
                    'https://notgoogle.com/calendar/event?eid=x',
                    'https://calendar.google.com/calendar/u/0/appointments/schedules/abc',
                    'https://venue.example/?next=https://calendar.google.com/calendar/embed'):
            self.assertFalse(is_google_calendar_url(url), url)


class VisitorLink(unittest.TestCase):
    listing = ListingUrlSet([LISTING])

    def test_any_other_link_is_untouched(self):
        for url in (PAGE, LISTING, '', None):
            self.assertEqual(visitor_link(url, raw(PAGE, LISTING), self.listing), url)

    def test_the_listings_own_page_wins(self):
        self.assertEqual(visitor_link(ENTRY, raw(ENTRY, LISTING, PAGE), self.listing), PAGE)

    def test_else_the_crawled_page(self):
        self.assertEqual(visitor_link(ENTRY, raw(ENTRY, LISTING, NEXT_ENTRY), self.listing), LISTING)

    def test_a_site_crawled_from_a_bare_calendar_gives_its_homepage(self):
        class Cursor:
            def execute(self, sql, params):
                self.rows = [('https://venue.example/',)] if 'base_url' in sql else [(EMBED,)]

            def fetchall(self):
                return self.rows

            def fetchone(self):
                return self.rows[0]
        listing = merger.source_url_listing_set(Cursor(), {}, 7)
        self.assertEqual(visitor_link(EMBED, raw(EMBED), listing), 'https://venue.example/')
        self.assertIn('https://venue.example', listing)  # so it never displaces an event's own page

    def test_malformed_raw_data(self):
        self.assertIsNone(visitor_link(ENTRY, 'not json', self.listing))


class StoredLinks(GroupedEventURLTests):
    """The two writes of the merge path, on the grouped-link tests' database."""

    def store(self, url, raw_data):
        listing = ListingUrlSet([self.LISTING])
        merger._store_event_url(self.cur, 1, visitor_link(url, raw_data, listing), listing,
                                keeps_primary=lambda incumbent: False)
        merger._merge_grouped_event_urls(self.cur, 1, raw_data, listing)
        return [url for _, url, _ in self.rows()]

    def test_calendar_only_listing_stores_the_crawled_page_once(self):
        for entry in (ENTRY, NEXT_ENTRY):
            self.assertEqual(self.store(entry, raw(entry, self.LISTING)), [self.LISTING])

    def test_an_events_own_page_stays_when_the_calendar_names_none(self):
        self.seed(self.FIRST)
        self.assertEqual(self.store(ENTRY, raw(ENTRY, self.LISTING)), [self.FIRST])

    def test_a_series_keeps_its_pages_and_no_calendar_entry(self):
        urls = raw(ENTRY, self.LISTING, self.FIRST, NEXT_ENTRY, self.SECOND)
        self.assertEqual(self.store(ENTRY, urls), [self.FIRST, self.SECOND])


class WholeMerge(MergeTestCase):
    """The real merge on a scratch database."""

    def site(self, url, **columns):
        self.hall = self.world.location('Harbor Hall')
        return self.world.website('Harbor', url, locations=(self.hall,), **columns)

    def list(self, site, entry, day, *pages, name='Open Workshop', days_ago=0):
        return self.world.listing(
            self.world.crawl(site, days_ago=days_ago), name, [(self.world.day(day), '7pm')],
            url=entry, location_id=self.hall, raw={'name': name, 'urls': [entry, *pages]})

    def test_new_event_gets_the_crawled_page(self):
        self.list(self.site(LISTING), ENTRY, 9, LISTING)
        self.world.merge()
        [event] = self.world.events()
        self.assertEqual(event['urls'], [LISTING])

    def test_new_event_gets_its_own_page_first(self):
        self.list(self.site(LISTING), ENTRY, 9, LISTING, PAGE)
        self.world.merge()
        [event] = self.world.events()
        self.assertEqual(event['urls'], [PAGE])

    def test_next_date_joins_the_series_without_a_calendar_link(self):
        site = self.site(LISTING)
        self.list(site, ENTRY, 9, LISTING, days_ago=1)
        self.world.merge()
        self.list(site, NEXT_ENTRY, 16, LISTING)
        self.world.merge()
        [event] = self.world.events()
        self.assertEqual(event['urls'], [LISTING])
        self.assertEqual(len(event['sources']), 2)

    def test_entry_still_finds_its_event_at_a_new_meeting_point(self):
        site = self.site(LISTING)
        self.list(site, ENTRY, 9, LISTING, days_ago=1)
        self.world.merge()
        self.hall = self.world.location('Marlow Monument', lat=40.702)
        listing = self.list(site, ENTRY, 9, LISTING)
        self.world.merge()
        [event] = self.world.events()
        self.assertIn(listing, event['sources'])
        self.assertEqual(event['urls'], [LISTING])

    def test_another_entry_on_that_date_is_another_event(self):
        site = self.site(LISTING)
        self.list(site, ENTRY, 9, LISTING, name='Winter Lantern Walk', days_ago=1)
        self.world.merge()
        self.list(site, NEXT_ENTRY, 9, LISTING, name='Moonlight Stroll')
        self.world.merge()
        self.assertEqual([e['name'] for e in self.world.events()], ['Winter Lantern Walk', 'Moonlight Stroll'])

    def test_two_entries_of_a_site_crawled_from_a_calendar_stay_apart(self):
        site = self.site(EMBED, base_url='https://venue.example/')
        self.list(site, ENTRY, 9, name='Winter Lantern Walk')
        self.list(site, NEXT_ENTRY, 9, name='Moonlight Stroll')
        self.world.merge()
        self.assertEqual([(e['name'], e['urls']) for e in self.world.events()],
                         [('Winter Lantern Walk', ['https://venue.example/']),
                          ('Moonlight Stroll', ['https://venue.example/'])])

    def test_site_crawled_from_a_calendar_gets_its_homepage(self):
        self.list(self.site(EMBED, base_url='https://venue.example/'), ENTRY, 9)
        self.world.merge()
        [event] = self.world.events()
        self.assertEqual(event['urls'], ['https://venue.example/'])


del GroupedEventURLTests, MergeTestCase

if __name__ == '__main__':
    unittest.main()
