"""Which dates each stored page of an event is about (`link_sessions`), and the page
the export then leads with (`exporter.order_event_urls`)."""
import json
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from exporter import order_event_urls
from link_sessions import (PageSessions, _settle, add_card_sessions, card_pages,
                           load_link_sessions, page_key, page_sessions)

TODAY = date(2026, 12, 27)
CLASS = 'https://studio.example/class/'

CARD = """# Classes
### [Morning Flow](https://studio.example/class/1)
Location: Studio Example
Page of later dates:
  * 2027-01-03, 2027-01-10: https://studio.example/class/2
  * 2027-01-17 09:30 AM - 10:30 AM; https://studio.example/class/3
### [Evening Flow](https://studio.example/class/9)
Dates: 2027-01-03, 2027-01-10
- 2027-01-03 see https://studio.example/a and https://studio.example/b
"""


def days(*texts):
    return {(date.fromisoformat(t), date.fromisoformat(t)) for t in texts}


class PageKey(unittest.TestCase):
    def test_one_spelling_per_page_and_dates_are_kept(self):
        self.assertEqual(page_key('https://www.Studio.example/a/#top'), page_key('http://studio.example/a'))
        self.assertNotEqual(page_key('https://x.example/trivia/2026-11-04/'),
                            page_key('https://x.example/trivia/2026-11-11/'))


class CardPages(unittest.TestCase):
    def test_lines_that_name_a_date_and_its_page(self):
        self.assertEqual(card_pages(CARD), {'studio.example/class/1': [
            ('2027-01-03', '', CLASS + '2'), ('2027-01-10', '', CLASS + '2'),
            ('2027-01-17', '9:30am', CLASS + '3')]})

    def test_each_date_gets_its_own_page(self):
        event = {'urls': [CLASS + '1'], 'occurrences': [
            ['2026-12-27', '9:30am', '', ''], ['2027-01-03', '9:30am', '', ''],
            ['2027-01-17', '9:30am', '', '']]}
        other = {'urls': [CLASS + '9'], 'occurrences': [['2027-01-03', '7pm', '', '']]}
        add_card_sessions([event, other], CARD)
        self.assertEqual({url: [occ[0] for occ in rows] for url, rows in event['url_sessions'].items()},
                         {CLASS + '1': ['2026-12-27'], CLASS + '2': ['2027-01-03'], CLASS + '3': ['2027-01-17']})
        self.assertEqual(event['urls'], [CLASS + '1', CLASS + '2', CLASS + '3'])
        self.assertEqual(other, {'urls': [CLASS + '9'], 'occurrences': [['2027-01-03', '7pm', '', '']]})

    def test_a_class_at_another_hour_keeps_its_own_page(self):
        """Two classes a day: the 09:30 line says nothing about the 6pm one when both print a page."""
        card = ('### [Flow](https://studio.example/class/1)\n'
                '- 2027-01-03 09:30 AM; https://studio.example/class/2\n'
                '- 2027-01-03 06:00 PM; https://studio.example/class/3\n')
        event = {'urls': [CLASS + '1'], 'occurrences': [
            ['2027-01-03', '9:30am', '', ''], ['2027-01-03', '6pm', '', ''], ['2027-01-03', '8pm', '', '']]}
        add_card_sessions([event], card)
        self.assertEqual({url: [occ[1] for occ in rows] for url, rows in event['url_sessions'].items()},
                         {CLASS + '2': ['9:30am'], CLASS + '3': ['6pm'], CLASS + '1': ['8pm']})


class Sessions(unittest.TestCase):
    def test_read_from_either_map_of_a_fused_listing(self):
        new = {'url_sessions': {CLASS + '2': [['2027-01-03', '9am', '', ''], ['2027-01-10', '9am', '', '']]}}
        old = {'session_details': [{'sessions': [{'url': CLASS + '2', 'start_date': '2027-01-03'}]}]}
        self.assertEqual(page_sessions(json.dumps(new)), {'studio.example/class/2': days('2027-01-03', '2027-01-10')})
        self.assertEqual(page_sessions(old), {'studio.example/class/2': days('2027-01-03')})
        self.assertEqual(page_sessions('not json'), {})

    def test_a_later_series_listing_does_not_widen_an_exact_date(self):
        versions = {(10, True): days('2026-12-13'), (20, False): days('2026-12-13', '2027-01-03')}
        self.assertEqual(_settle(versions, {20}), PageSessions(days('2026-12-13'), True, True))

    def test_a_reused_page_follows_the_newest_crawl(self):
        versions = {(10, True): days('2026-11-01'), (20, True): days('2027-01-03')}
        self.assertEqual(_settle(versions, {20}), PageSessions(days('2027-01-03'), True, True))
        self.assertFalse(_settle({(10, True): days('2026-11-01')}, {20}).listed)

    def test_loaded_from_every_crawl_of_the_event(self):
        class Cursor:
            def execute(self, sql, params=()):
                raw = json.dumps({'url_sessions': {CLASS + '1': [['2026-12-13', '', '', '']],
                                                   CLASS + '2': [['2027-01-03', '', '', '']]}})
                self.rows = ([(20,)] if 'MAX(id)' in sql else
                             [(7, 71, 10, CLASS + '1', None), (7, 72, 20, CLASS + '1', raw)] if 'raw_data' in sql else
                             [(71, date(2026, 12, 6), None), (72, date(2026, 12, 13), None),
                              (72, date(2027, 1, 3), None)])

            def fetchall(self):
                return self.rows

        self.assertEqual(load_link_sessions(Cursor(), [7]), {7: {
            'studio.example/class/1': PageSessions(days('2026-12-13'), True, True),
            'studio.example/class/2': PageSessions(days('2027-01-03'), True, True)}})
        self.assertEqual(load_link_sessions(Cursor(), []), {})


class LeadingPage(unittest.TestCase):
    def order(self, urls, sessions, **more):
        return order_event_urls(urls, TODAY, {page_key(u): s for u, s in sessions.items()}, **more)

    def test_the_page_of_the_next_date_leads(self):
        urls = [CLASS + '1', CLASS + '2', CLASS + '3']
        self.assertEqual(self.order(urls, {
            CLASS + '1': PageSessions(days('2026-12-20'), True, True),
            CLASS + '2': PageSessions(days('2027-01-10'), True, True),
            CLASS + '3': PageSessions(days('2027-01-03'), True, True)}), [CLASS + '3', CLASS + '1', CLASS + '2'])

    def test_a_page_the_site_still_lists_beats_an_earlier_date_it_dropped(self):
        urls = [CLASS + '1', CLASS + '2', CLASS + '3']
        self.assertEqual(self.order(urls, {
            CLASS + '1': PageSessions(days('2026-12-20'), True, True),
            CLASS + '2': PageSessions(days('2027-01-03'), True, False),
            CLASS + '3': PageSessions(days('2027-01-10'), True, True)})[0], CLASS + '3')

    def test_a_series_page_still_running_stays(self):
        """Its dates come from a listing, so they do not say another page is nearer."""
        urls = [CLASS + 'series', CLASS + '2']
        self.assertEqual(self.order(urls, {
            CLASS + 'series': PageSessions(days('2026-12-20', '2027-01-10'), False, True),
            CLASS + '2': PageSessions(days('2027-01-03'), True, True)}), urls)

    def test_each_site_leads_with_its_own_coming_page_and_sites_keep_their_place(self):
        ticket = 'https://tickets.example/e/'
        urls = [CLASS + '1', ticket + '1', CLASS + '2', ticket + '2']
        over, coming = (PageSessions(days(d), True, True) for d in ('2026-12-20', '2027-01-03'))
        self.assertEqual(self.order(urls, {CLASS + '1': over, ticket + '1': over, CLASS + '2': coming, ticket + '2': coming}),
                         [CLASS + '2', CLASS + '1', ticket + '2', ticket + '1'])


if __name__ == '__main__':
    unittest.main()
