"""BL117: a 404 on a `{{next_month}}` template row means "not published yet".

Puzzled Pint (w2604) is crawled as `/events/{{month}}-{{year}}/` plus
`/events/{{next_month}}-{{next_month_year}}/`. On 2026-12-01 the January page
did not exist yet, the row 404'd and the whole crawl was stored failed although
December fetched fine. Only a clear not-found on a look-ahead row is excused.
"""
import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import crawler

BODY = '# December puzzles\n' + 'Puzzle night at the pub, 7pm, all welcome.\n' * 30
NOT_FOUND = '# Page not found\nSorry, nothing here.\n'
THIS = 'https://pint.test/events/{{month}}-{{year}}/'
NEXT = 'https://pint.test/events/{{next_month}}-{{next_month_year}}/'


def page(body=BODY, *, success=True, status=200, error=None):
    return SimpleNamespace(success=success, status_code=status,
                           error_message=error, html='<body>' + body + '</body>',
                           markdown=SimpleNamespace(fit_markdown='', raw_markdown=body))


class UnpublishedNextMonthTests(unittest.TestCase):
    def setUp(self):
        crawler.reset_host_circuits()

    def tearDown(self):
        crawler.reset_host_circuits()

    def run_capture(self, replies, urls):
        database = MagicMock()
        database.create_crawl_result.return_value = 7
        replies = list(replies)

        async def fetch(**kwargs):
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        client = SimpleNamespace(arun=AsyncMock(side_effect=fetch))
        with patch.object(crawler, 'db', database), \
                patch.object(crawler, '_refetch_past_challenge', new=AsyncMock(return_value=None)):
            returned = asyncio.run(crawler.crawl_website(client,
                dict(id=2604, name='Puzzled Pint', urls=urls, crawl_timeout=10), None, None, 1))
        return returned, database

    def test_next_month_404_is_not_published_yet(self):
        returned, database = self.run_capture([[page()], [page(NOT_FOUND, status=404)]],
                                              [THIS, {'url': NEXT, 'js_code': None}])
        self.assertEqual(returned, 7)
        database.update_crawl_result_failed.assert_not_called()

    def test_month_offset_token_counts_as_look_ahead(self):
        ahead = 'https://pint.test/feed?m={{month_num+2}}&y={{month_year+2}}'
        returned, database = self.run_capture([[page()], [page(NOT_FOUND, status=404)]],
                                              [THIS, ahead])
        self.assertEqual(returned, 7)

    def test_current_month_404_still_fails(self):
        returned, database = self.run_capture([[page(NOT_FOUND, status=404)], [page()]],
                                              [THIS, NEXT])
        self.assertIsNone(returned)
        database.update_crawl_result_failed.assert_called_once()

    def test_next_month_server_error_still_fails(self):
        returned, database = self.run_capture([[page()], [page(status=500)]], [THIS, NEXT])
        self.assertIsNone(returned)

    def test_only_row_404_still_fails(self):
        returned, database = self.run_capture([[page(NOT_FOUND, status=404)]], [NEXT])
        self.assertIsNone(returned)


if __name__ == '__main__':
    unittest.main()
