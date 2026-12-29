"""Links a visitor should not be sent to (`link_checks`, `scripts/check_main_links.py`)."""
import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'pipeline'), str(ROOT / 'scripts')]

import check_main_links as check
from exporter import order_event_urls
from link_checks import not_a_page, url_hash, visitor_address, visitor_links
from link_sessions import PageSessions, page_key

TODAY = date(2026, 12, 27)
SITE = 'https://venue.example/'


class Addresses(unittest.TestCase):
    def test_what_is_no_page_for_a_visitor(self):
        for url in ('https://venue.example/uploads/flyer.JPG?ssl=1', 'https://venue.example/a/agenda.pdf',
                    'https://calendar.google.com/calendar/event?eid=x', 'https://us02web.zoom.us/j/123?pwd=y',
                    'https://meet.google.com/abc-defg-hij', 'https://clients.mindbodyonline.com/ws.asp?studioid=1'):
            self.assertTrue(not_a_page(url), url)
        for url in ('https://venue.example/events/', 'https://org.zoom.us/webinar/register/WN_x',
                    'https://calendar.google.com/calendar/u/0/appointments/schedules/x',
                    'https://venue.example/show?poster=flyer.jpg', 'https://venue.example/pdf-workshop', '', None):
            self.assertIsNone(not_a_page(url), url)

    def test_the_address_a_visitor_should_get(self):
        for stored, wanted in (
                ('https://www.google.com/url?q=https://tickets.example/e/1&sa=D', 'https://tickets.example/e/1'),
                ('https://docs.google.com/forms/u/4/d/1WzK-b/edit?usp=forms_home', 'https://docs.google.com/forms/d/1WzK-b/viewform'),
                ('https://docs.google.com/forms/d/1rW9/viewform?pli=1&edit_requested=true', 'https://docs.google.com/forms/d/1rW9/viewform'),
                (SITE + '?post_type=show&p=12&preview=true', SITE + '?post_type=show&p=12')):
            self.assertEqual(visitor_address(stored), wanted)
        for url in ('https://docs.google.com/forms/d/e/1FAI/viewform?usp=header', 'https://www.google.com/maps?q=x',
                    'https://www.google.com/url?q=/relative', SITE + 'preview=true/night'):
            self.assertEqual(visitor_address(url), url)


class Export(unittest.TestCase):
    def test_a_broken_page_is_left_out_while_another_link_exists(self):
        broken = {url_hash(SITE + 'a')}
        self.assertEqual(order_event_urls([SITE + 'a', SITE + 'events'], TODAY, None, broken), [SITE + 'events'])
        self.assertEqual(order_event_urls([SITE + 'a'], TODAY, None, broken), [SITE + 'a'])
        self.assertEqual(visitor_links(['http://www.venue.example/a/', SITE + 'b'], broken),
                         ([SITE + 'b'], ['http://www.venue.example/a/']))

    def test_pages_of_other_finished_dates_go_with_it(self):
        def on(day):
            return PageSessions({(date.fromisoformat(day),) * 2}, True, True)
        sessions = {page_key(SITE + 'a'): on('2026-12-20'), page_key(SITE + 'b'): on('2026-12-13'),
                    page_key(SITE + 'c'): on('2027-01-03'), 'tickets.example/b': on('2026-12-13')}
        urls = [SITE + 'a', SITE + 'b', SITE + 'c', 'https://tickets.example/b']
        self.assertEqual(order_event_urls(urls, TODAY, sessions, {url_hash(SITE + 'a')}),
                         [SITE + 'c', 'https://tickets.example/b'])


class Judge(unittest.TestCase):
    def judge(self, url=SITE + 'events/quiz-night', text='Quiz night. ' * 60, **page):
        return check.judge(url, {'status': 200, 'url': url, 'type': 'text/html', 'title': 'Quiz night',
                                 'text': text, **page}, {page_key(SITE + 'calendar')})

    def test_verdicts(self):
        self.assertEqual(self.judge(), 'fine')
        self.assertEqual(self.judge(status=404), 'gone')
        self.assertEqual(self.judge(status=400, text='Event not found.'), 'gone')
        self.assertEqual(self.judge(title='Page not found - Venue'), 'gone')
        self.assertEqual(self.judge(text='x' * 900, status=500), 'server error')
        self.assertIn('server error', check.NOT_STORED)
        self.assertEqual(self.judge(text='« All Events This event has passed. Quiz night ' + 'x' * 900), 'over')
        self.assertEqual(self.judge(type='application/pdf'), 'not a page')
        self.assertEqual(self.judge(error='ClientConnectorDNSError: Cannot connect to host'), 'no such address')
        self.assertEqual(self.judge(error='Page.goto: net::ERR_CERT_COMMON_NAME_INVALID'), 'certificate warning')

    def test_a_redirect_to_the_events_page_or_a_sign_in(self):
        start = SITE + 'events/quiz-night'
        for final, title, verdict in ((SITE, 'Venue', 'gone'), (SITE + 'calendar/', 'Calendar', 'gone'),
                                      (SITE + 'events/quiz-night-2', 'Quiz night', 'fine'),
                                      ('https://auth.venue.example/login?next=x', 'Welcome', 'sign-in'),
                                      ('https://tickets.example/e/1', 'Quiz night', 'fine')):
            page = {'status': 200, 'url': final, 'type': 'text/html', 'title': title, 'text': 'x' * 900}
            self.assertEqual(check.judge(start, page, {page_key(SITE + 'calendar')}), verdict, final)

    def test_nothing_is_concluded_from_a_wall_or_a_timeout(self):
        self.assertEqual(self.judge(status=403, text='Access denied'), 'unclear')
        self.assertEqual(self.judge(status=429, text=''), 'unclear')
        self.assertEqual(self.judge(error='Page.goto: Timeout 25000ms exceeded.'), 'unclear')
        self.assertEqual(self.judge(title='Just a moment...', text='Verifying you are human. Performing security verification'),
                         'unclear')

    def test_the_same_words_about_other_things(self):
        self.assertEqual(self.judge(text='Join us if a class you like is sold out. Past events. ' + 'x' * 900), 'fine')
        self.assertEqual(self.judge(text='x' * 3000 + ' This event has passed'), 'fine')
        self.assertEqual(self.judge(text='You can paint at home after the class is over. ' * 20), 'fine')
        self.assertEqual(self.judge(text='Early bird $20. Sales ended Dec 25. General $30. ' * 20), 'fine')
        self.assertEqual(self.judge(text='If a cruise is cancelled due to weather, you get a refund. ' * 20), 'fine')


if __name__ == '__main__':
    unittest.main()
