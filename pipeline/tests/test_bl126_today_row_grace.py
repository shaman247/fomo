"""BL126 (c): a failed `{{date}}` showtime row late in the evening is "day over".

AMC theatres are crawled as `?date={{date}}` .. `?date={{date+38}}`. At 23:45 on
2026-12-11 the today page had no showtimes left, rendered no "no showtimes"
sentence, and its js_code reported an incomplete capture on every retry, so the
one row failed seven 39-row crawls. After TODAY_ROW_GRACE_HOUR such a row is
skipped; every other failure shape still fails the crawl as incomplete.
"""
import asyncio
import sys
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import crawler

BODY = '# Showtimes\n' + 'Film at 7:00pm in theatre 3.\n' * 30
UNHYDRATED = '# FOMO-CRAWL-INCOMPLETE\nAMC showtimes not hydrated for December 11, 2026\n'
BASE = 'https://cinema.test/theatre/showtimes?date='
LATE = datetime(2026, 12, 11, 23, 45)
AFTERNOON = datetime(2026, 12, 11, 15, 0)


def page(body=BODY, *, success=True, status=200, error=None):
    return SimpleNamespace(success=success, status_code=status,
                           error_message=error, html='<body>' + body + '</body>',
                           markdown=SimpleNamespace(fit_markdown='', raw_markdown=body))


def rows(*offsets):
    return [BASE + ('{{date}}' if n == 0 else f'{{{{date+{n}}}}}') for n in offsets]


class TodayRowGraceCrawlTests(unittest.TestCase):
    def setUp(self):
        crawler.reset_host_circuits()

    def tearDown(self):
        crawler.reset_host_circuits()

    def run_capture(self, replies, urls, *, now, recovery=None):
        database = MagicMock()
        database.create_crawl_result.return_value = 123
        replies = list(replies)

        async def fetch(**kwargs):
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        client = SimpleNamespace(arun=AsyncMock(side_effect=fetch))
        with patch.object(crawler, 'db', database), \
                patch.object(crawler, '_clock_now', return_value=now), \
                patch.object(crawler, '_refetch_past_challenge', new=AsyncMock(return_value=recovery)):
            returned = asyncio.run(crawler.crawl_website(client,
                dict(id=3441, name='Cinema', urls=urls, crawl_timeout=10), None, None, 1))
        return returned, database

    def assert_stored(self, replies, urls, **kwargs):
        returned, database = self.run_capture(replies, urls, **kwargs)
        self.assertEqual(returned, 123)
        database.update_crawl_result_failed.assert_not_called()
        return database.update_crawl_result_crawled.call_args[0][3]

    def assert_incomplete(self, replies, urls, **kwargs):
        returned, database = self.run_capture(replies, urls, **kwargs)
        self.assertIsNone(returned)
        database.update_crawl_result_crawled.assert_not_called()
        return str(database.update_crawl_result_failed.call_args)

    def test_unhydrated_today_row_late_in_the_evening_is_day_over(self):
        stored = self.assert_stored([[page(UNHYDRATED)], [page()], [page()]], rows(0, 1, 2), now=LATE)
        self.assertNotIn('FOMO-CRAWL-INCOMPLETE', stored)
        self.assertIn('Film at 7:00pm', stored)

    def test_challenged_today_row_late_in_the_evening_is_day_over(self):
        challenge = page('Just a moment... Please enable cookies.')
        self.assert_stored([[challenge], [page()], [page()]], rows(0, 1, 2), now=LATE)

    def test_recovered_today_row_is_kept(self):
        stored = self.assert_stored([[page(UNHYDRATED)], [page()]], rows(0, 1), now=LATE,
                                    recovery='# Late show 11:50pm\n' + 'x' * 600)
        self.assertIn('Late show 11:50pm', stored)

    def test_today_row_failure_in_the_afternoon_stays_incomplete(self):
        message = self.assert_incomplete([[page(UNHYDRATED)], [page()], [page()]],
                                         rows(0, 1, 2), now=AFTERNOON)
        self.assertIn('Incomplete crawl: fetched 2 of 3', message)

    def test_a_later_date_row_failure_stays_incomplete(self):
        self.assert_incomplete([[page()], [page(UNHYDRATED)], [page()]], rows(0, 1, 2), now=LATE)

    def test_today_row_alone_is_not_excused(self):
        self.assert_incomplete([[page(UNHYDRATED)], [page()]],
                               [BASE + '{{date}}', 'https://cinema.test/about'], now=LATE)

    def test_a_feed_that_reaches_past_today_is_not_a_today_row(self):
        urls = ['https://cinema.test/feed?start={{date}}&end={{date+90}}'] + rows(1)
        self.assert_incomplete([[page(UNHYDRATED)], [page()]], urls, now=LATE)


class TodayOnlyTemplateTests(unittest.TestCase):
    def test_shapes(self):
        self.assertTrue(crawler._is_today_only_template(BASE + '{{date}}'))
        self.assertTrue(crawler._is_today_only_template('https://x.test/?d={{mdy}}'))
        self.assertTrue(crawler._is_today_only_template('https://x.test/?d={{date+0}}'))
        self.assertFalse(crawler._is_today_only_template(BASE + '{{date+1}}'))
        self.assertFalse(crawler._is_today_only_template('https://x.test/?s={{date}}&e={{date+30}}'))
        self.assertFalse(crawler._is_today_only_template('https://x.test/{{next_month}}'))
        self.assertFalse(crawler._is_today_only_template('https://x.test/events'))


if __name__ == '__main__':
    unittest.main()
