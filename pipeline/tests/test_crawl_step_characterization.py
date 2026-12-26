"""What the Step 2 crawl does, pinned before `_run_pipeline` and
`_crawl_website_in_context` were split up (CODE-4). These tests use no seam that
belongs to one layout of the code: they drive `crawler.crawl_website` and
`main._run_pipeline` from outside.
"""
import asyncio
import contextlib
import io
import sys
import tempfile
import time
import unittest
from contextlib import nullcontext
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent_extraction
import agent_run
import crawler
import main

BIG = 'A listing line about an event on Friday.\n' * 30


def page(body=BIG, status=200, error=None, html='<body>x</body>'):
    return SimpleNamespace(success=error is None, status_code=status, error_message=error, html=html,
                           response_headers={}, markdown=SimpleNamespace(fit_markdown=body, raw_markdown=body))


class CrawlOutcomes(unittest.TestCase):
    """Every way one website's crawl can end: the stored message, and the order of writes."""

    def crawl(self, pages, urls=None, recovered=None, **site):
        crawler.reset_host_circuits()
        self.addCleanup(crawler.reset_host_circuits)
        database = MagicMock()
        database.create_crawl_result.return_value = 77
        urls = urls or list(pages)

        async def arun(url, config):
            result = pages[url]
            if isinstance(result, Exception):
                raise result
            return [result]
        with patch.object(crawler, 'db', database), \
             patch.object(crawler, '_refetch_past_challenge', AsyncMock(return_value=recovered)), \
             patch.object(crawler.site_profiles, 'custom_fetch_profile', return_value=None), \
             patch.object(crawler.site_profiles, 'inject_js_for', return_value=''), \
             contextlib.redirect_stdout(io.StringIO()):
            result = asyncio.run(crawler.crawl_website(
                SimpleNamespace(arun=arun), dict(id=5, name='Site', urls=urls, **site), 'cur', 'conn', 1))
        self.assertEqual(database.create_crawl_result.call_args.args, ('cur', 'conn', 1, 5, 'site.md'))
        return result, [(c[0], *c[1][2:]) for c in database.method_calls[1:]]

    def assert_failed(self, outcome, message):
        self.assertEqual(outcome, (None, [('update_crawl_result_failed', 77, message),
                                          ('update_website_last_crawled', 5)]))

    def test_success_stores_url_and_body_in_row_order(self):
        outcome = self.crawl({'https://a.test/1': page(), 'https://a.test/2': page('Short second page.')})
        self.assertEqual(outcome, (77, [
            ('update_crawl_result_crawled', 77,
             f'https://a.test/1\n{BIG}\n\nhttps://a.test/2\nShort second page.\n\n'),
            ('update_website_last_crawled', 5)]))

    def test_one_failed_url_of_two(self):
        self.assert_failed(
            self.crawl({'https://a.test/1': page(), 'https://a.test/2': page('Oops', 500)}),
            'Incomplete crawl: fetched 1 of 2 URLs; 1 failed or skipped (0 circuit-skipped, 0 unresolved challenges)')

    def test_nothing_fetched_names_the_last_error(self):
        self.assert_failed(self.crawl({'https://a.test/1': page('', None, 'net::ERR_CONNECTION_RESET')}),
                           'All 1 URL(s) failed to fetch (last error: net::ERR_CONNECTION_RESET)')

    def test_soft_404_wins_over_other_diagnoses(self):
        gone = "Sorry, the group you're looking for doesn't exist."
        self.assert_failed(
            self.crawl({'https://a.test/1': page(gone), 'https://a.test/2': page('Just a moment...')}),
            'Soft 404 - page no longer exists (1 URL(s)): https://a.test/1')

    def test_challenge_not_cleared_and_cleared(self):
        blocked = {'https://a.test/1': page('Just a moment...')}
        self.assert_failed(self.crawl(blocked),
                           'Bot challenge / origin error page not cleared after retries (1 URL(s))')
        self.assertEqual(self.crawl(blocked, recovered=BIG),
                         (77, [('update_crawl_result_crawled', 77, f'https://a.test/1\n{BIG}'),
                               ('update_website_last_crawled', 5)]))

    def test_script_reports_an_incomplete_capture(self):
        self.assert_failed(
            self.crawl({'https://a.test/1': page('# FOMO-CRAWL-INCOMPLETE\n\npage 2: HTTP 403')}),
            'js_code capture incomplete after retries (1 URL(s)): page 2: HTTP 403 [https://a.test/1]')

    def test_too_small(self):
        self.assert_failed(self.crawl({'https://a.test/1': page('tiny')}),
                           'Crawled content too small (23 bytes < 500 minimum) - likely failed to load page content')

    def test_exception_in_a_fetch(self):
        self.assert_failed(self.crawl({'https://a.test/1': RuntimeError('Page.goto failed')}), 'Page.goto failed')

    def test_timeout_never_stores_a_fragment(self):
        async def slow(url, config):
            if url.endswith('2'):
                await asyncio.sleep(5)
            return [page()]
        database = MagicMock()
        database.create_crawl_result.return_value = 77
        with patch.object(crawler, 'db', database), contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(crawler.crawl_website(SimpleNamespace(arun=slow), dict(
                id=5, name='Site', urls=['https://a.test/1', 'https://a.test/2'], crawl_timeout=.3), 'cur', 'conn', 1))
        self.assertEqual([(c[0], *c[1][2:]) for c in database.method_calls[1:]], [
            ('update_crawl_result_failed', 77, 'Crawl timed out after 0.3 seconds; incomplete crawl: '
             'fetched 1 of 2 URLs (2 attempted, 0 circuit-skipped)'),
            ('update_website_last_crawled', 5)])


class VirtualTime:
    """Runs a coroutine with time.monotonic() and every sleep on a fake clock."""

    def __init__(self):
        self.now = 1000.0

    def select(self, timeout=None):
        if timeout:
            self.now += timeout
        return self._inner.select(0 if timeout else timeout)

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def run(self, coro):
        loop = asyncio.new_event_loop()
        self._inner, loop._selector = loop._selector, self
        try:
            with patch.object(time, 'monotonic', lambda: self.now):
                return loop.run_until_complete(coro)
        finally:
            loop.close()


class Step2Batches(unittest.TestCase):
    def run_step2(self, sites, crawl_website, in_flight=lambda: 0, connections=None):
        """Drive _run_pipeline until extraction asks for the agent; returns (clock, stdout, saved ids, kill)."""
        clock, out, kill = VirtualTime(), io.StringIO(), Mock()
        rows = {}

        async def crawl(web, website, cur, conn, run_id):
            result = await crawl_website(website, kill)
            if result:
                rows[result] = dict(crawl_result_id=result, website_id=website['id'], crawl_run_id=3, notes='',
                                    name=website['name'], run_date=date(2026, 9, 15), status='crawled',
                                    source_hash='h')
            return result
        pending = agent_extraction.AgentExtractionPending('job', 'request.json')
        queue = agent_extraction.work_dir()
        self.addCleanup(agent_extraction.configure, queue)
        with tempfile.TemporaryDirectory() as root, contextlib.ExitStack() as stack:
            work = Path(root) / 'run'
            for target, name, value in (
                    (main.db, 'create_connection', connections or Mock(side_effect=lambda: Mock())),
                    (main.db, 'get_stranded_merge_summary', Mock(return_value=[])),
                    (main.db, 'find_stale_pending_crawl_results', Mock(return_value=[])),
                    (main.db, 'get_incomplete_crawl_results', Mock(return_value=[])),
                    (main.db, 'get_websites_due_for_crawling', Mock(return_value=sites)),
                    (main.db, 'get_or_create_crawl_run', Mock(return_value=3)),
                    (main.dblock, 'write_lock', lambda *a, **k: nullcontext()),
                    (main.site_profiles, 'all_skip', lambda urls: None),
                    (main.crawler, 'get_browser_config', Mock()),
                    (main.crawler, 'crawl_website', crawl),
                    (main.crawler, 'custom_fetches_in_flight', in_flight),
                    (main.crawler, '_last_crawl_progress', 0.0),
                    (main.processor, 'managed_crawler', lambda config: nullcontext('web')),
                    (main.processor, '_kill_crawl_browsers', kill),
                    (main.extractor, 'extract_events', AsyncMock(side_effect=pending)),
                    (agent_run, 'read_results', lambda cursor, ids: [dict(rows[i]) for i in ids])):
                stack.enter_context(patch.object(target, name, value))
            with contextlib.redirect_stdout(out):
                clock.run(main._run_pipeline(work_dir=work))
            saved = agent_run.json.loads((work / 'run.json').read_text())['crawl_result_ids']
        return clock, out.getvalue(), saved, kill

    @staticmethod
    def site(i, **settings):
        return dict(id=i, name=f'Site {i}', urls=[f'https://s{i}.test/'], **settings)

    def test_stall_kills_the_browser_and_keeps_finished_crawls_and_later_batches(self):
        async def crawl(website, kill):
            if website['id'] == 2:
                while not kill.called:      # a wedged page ignores the cancel until its browser dies
                    with contextlib.suppress(asyncio.CancelledError):
                        await asyncio.sleep(1)
                raise RuntimeError('Target closed')
            return website['id'] + 100
        clock, out, saved, kill = self.run_step2(
            [self.site(1), self.site(2), self.site(3, use_stealth=1)], crawl)
        self.assertEqual(saved, [101, 103])
        kill.assert_called_once_with()
        self.assertIn('WATCHDOG: crawl stalled — no progress for 330s (1/2 done)', out)
        self.assertIn('Crawl batch aborted; continuing with remaining batches.', out)
        self.assertIn('Crawled 2 website(s)', out)

    def test_plugin_only_work_gets_the_longer_limit(self):
        async def crawl(website, kill):
            await asyncio.sleep(1500)
            return 101
        for in_flight, killed, saved_ids in ((1, 0, [101]), (0, 1, [])):
            with self.subTest(plugin_fetches=in_flight):
                _, _, saved, kill = self.run_step2([self.site(1)], crawl, in_flight=lambda: in_flight)
                self.assertEqual((kill.call_count, saved), (killed, saved_ids))

    def test_one_site_raising_does_not_stop_the_others(self):
        async def crawl(website, kill):
            if website['id'] == 1:
                raise RuntimeError('boom')
            return 102
        _, out, saved, kill = self.run_step2([self.site(1), self.site(2)], crawl)
        self.assertEqual(saved, [102])
        self.assertIn('Error crawling Site 1: boom', out)
        kill.assert_not_called()


class ReconnectFailure(unittest.TestCase):
    def test_lost_database_before_step_4_stops_cleanly(self):
        """The old code replaced the connection with None and crashed closing it."""
        first = Mock()
        row = dict(crawl_result_id=11, website_id=7, crawl_run_id=3, name='Venue', notes='',
                   run_date=date(2026, 9, 15), status='crawled', source_hash='abc')
        queue = agent_extraction.work_dir()
        self.addCleanup(agent_extraction.configure, queue)
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as root:
            agent_run.save(root, dict(version=1, city=main.os.environ.get('FOMO_CITY', 'nyc'), phase='listing',
                                      reference_date='2026-09-15', website_ids=[7], crawl_run_id=3,
                                      crawl_result_ids=[11], source_hashes={'11': 'abc'}))
            with patch.object(main.db, 'create_connection', side_effect=[first, None]), \
                 patch.object(main.db, 'get_stranded_merge_summary', return_value=[]), \
                 patch.object(main.db, 'find_stale_pending_crawl_results', return_value=[]), \
                 patch.object(main.dblock, 'write_lock', side_effect=lambda *a, **k: nullcontext()), \
                 patch.object(agent_run, 'read_results', return_value=[row]), \
                 patch.object(main.extractor, 'extract_events', AsyncMock(return_value=True)), \
                 patch.object(main.processor, 'process_events') as process, contextlib.redirect_stdout(out):
                result = asyncio.run(main._run_pipeline(work_dir=root, resume=True))
        self.assertIs(result, False)
        self.assertIn('Failed to reconnect to database', out.getvalue())
        process.assert_not_called()


if __name__ == '__main__':
    unittest.main()
