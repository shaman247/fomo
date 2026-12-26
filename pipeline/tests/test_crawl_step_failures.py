"""Crawl-step failures that used to be silent or repeat every run."""
import asyncio
from contextlib import nullcontext, redirect_stdout
import io
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import crawler
import dblock
import frequency_analyzer
import main
import test_agent_run
from site_profiles import CrawlMode, SiteProfile


def crawl(website, arun, custom=None):
    """Run crawl_website against a mocked database; return (id, database)."""
    database = MagicMock()
    database.create_crawl_result.return_value = 555
    with patch.object(crawler, 'db', database), \
            patch.object(crawler.site_profiles, 'custom_fetch_profile', side_effect=custom or (lambda urls: None)), \
            patch.object(crawler.site_profiles, 'inject_js_for', return_value=''):
        result = asyncio.run(crawler.crawl_website(SimpleNamespace(arun=arun), website, None, None, 1))
    return result, database


class DeepCrawlPageBudgetTests(unittest.TestCase):
    """crawl4ai's strategy never resets its page counter, so one shared by a
    site's URLs returned nothing after the first URL used up max_pages."""

    class Links:
        """Every start page links to six event pages."""
        async def arun_many(self, urls, config):
            async def pages():
                for url in urls:
                    links = [] if '/event-' in url else [{'href': f'{url}/event-{i}'} for i in range(6)]
                    yield SimpleNamespace(
                        url=url, success=True, error_message=None, status_code=200, metadata={},
                        links={'internal': links, 'external': []}, html='<body>x</body>',
                        markdown=SimpleNamespace(fit_markdown=f'Page {url}\n' + 'e' * 600, raw_markdown=''))
            return pages()

    async def arun(self, url, config):
        return [page async for page in
                config.deep_crawl_strategy._arun_best_first(url, self.Links(), config)]

    SITE = dict(id=1, name='Two calendars', keywords='event', max_pages=5,
                urls=['https://a.example', 'https://b.example'])

    def test_every_url_gets_its_own_page_budget(self):
        result, database = crawl(self.SITE, self.arun)
        self.assertEqual(result, 555)
        stored = database.update_crawl_result_crawled.call_args.args[3]
        self.assertEqual(stored.count('Page https://a.example'), 5)
        self.assertEqual(stored.count('Page https://b.example'), 5)

    def test_challenge_retry_does_not_inherit_the_spent_budget(self):
        fetches = []

        async def arun(url, config):
            pages = await self.arun(url, config)
            fetches.append(len(pages))
            if len(fetches) == 1:
                pages[-1].markdown.fit_markdown = 'Just a moment...'
                pages[-1].markdown.raw_markdown = 'Just a moment...'
                pages[-1].success, pages[-1].error_message = False, 'HTTP 403'
            return pages

        class Browser:
            def __init__(self, config):
                self.arun = arun
                self.crawler_strategy = SimpleNamespace()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False
        crawler.reset_host_circuits()
        self.addCleanup(crawler.reset_host_circuits)
        with patch.object(crawler, 'AsyncWebCrawler', Browser), \
                patch.object(crawler.asyncio, 'sleep', AsyncMock()), \
                patch.object(crawler, 'install_safe_iframe_processing'):
            result, _ = crawl(dict(self.SITE, urls=['https://a.example']), arun)
        self.assertEqual(fetches, [5, 5])
        self.assertEqual(result, 555)


class PluginFailureTests(unittest.TestCase):
    """A failing plugin site stayed due and led every run's --limit budget."""

    def run_plugin(self, fetcher):
        profile = SiteProfile('p', re.compile('plugin.example'), crawl_mode=CrawlMode.CUSTOM, fetcher=fetcher)
        return crawl(dict(id=42, name='Plugin site', urls=['https://plugin.example/api']),
                     AsyncMock(), custom=lambda urls: profile)

    def test_failed_and_empty_fetches_are_recorded_as_a_crawl(self):
        def broken():
            raise ValueError('HTTP 503')
        for fetcher, message in ((broken, 'p: HTTP 503'), (lambda: ('', 0), 'p returned 0 events')):
            with self.subTest(message=message):
                result, database = self.run_plugin(fetcher)
                self.assertIsNone(result)
                self.assertEqual(database.update_crawl_result_failed.call_args.args[2:], (555, message))
                database.update_website_last_crawled.assert_called_once_with(None, None, 42)


class DroppedSiteTests(unittest.TestCase):
    setUp = test_agent_run.AgentRunTests.setUp
    mocked_run = test_agent_run.AgentRunTests.mocked_run

    def test_site_without_a_database_connection_is_named(self):
        conn, _, _, due, incomplete, *_ = self.mocked_run()
        due.return_value = [dict(id=7, name='Quiet Venue', urls=['https://example.org/'])]
        incomplete.return_value = []
        printed = io.StringIO()
        with patch.object(main.db, 'create_connection', side_effect=[conn, None]), \
                patch.object(main.db, 'get_or_create_crawl_run', return_value=3), \
                patch.object(main.crawler, 'get_browser_config'), \
                patch.object(main.processor, 'managed_crawler', side_effect=lambda _: nullcontext(Mock())), \
                patch.object(main.crawler, 'crawl_website', new=AsyncMock()) as crawl_website, \
                patch.object(main.agent_run, 'read_results', return_value=[]), \
                redirect_stdout(printed):
            self.assertFalse(asyncio.run(main._run_pipeline(work_dir=self.root / 'fresh')))
        crawl_website.assert_not_awaited()
        self.assertIn('Quiet Venue (w7) not crawled: no database connection', printed.getvalue())


class LockStatusTests(unittest.TestCase):
    def test_status_with_the_database_down_is_one_line_and_exit_2(self):
        with tempfile.TemporaryDirectory() as stub:
            Path(stub, 'db.py').write_text('def create_connection():\n    return None\n')
            script = Path(dblock.__file__).read_text()
            Path(stub, 'dblock.py').write_text(script)
            run = subprocess.run([sys.executable, 'dblock.py', 'status'], cwd=stub,
                                 capture_output=True, text=True)
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertEqual(run.stderr, '')
        self.assertEqual(len(run.stdout.strip().splitlines()), 1)


class PublishLockTests(unittest.TestCase):
    def test_retries_then_reports_the_holder(self):
        with patch.object(dblock, 'acquire', side_effect=[False, True]) as acquire, \
                patch.object(dblock, 'acquired_by', return_value='other:1'), \
                redirect_stdout(io.StringIO()) as printed:
            self.assertTrue(main.acquire_publish_lock(Mock(), attempts=3, timeout=5))
        self.assertEqual(acquire.call_count, 2)
        self.assertEqual(acquire.call_args.kwargs['label'], 'run_pipeline')
        self.assertIn('held by other:1', printed.getvalue())
        with patch.object(dblock, 'acquire', return_value=False) as acquire, \
                patch.object(dblock, 'acquired_by', return_value=None), redirect_stdout(io.StringIO()):
            self.assertFalse(main.acquire_publish_lock(Mock(), attempts=3, timeout=5))
        self.assertEqual(acquire.call_count, 3)


class ContentStalenessTests(unittest.TestCase):
    def staleness(self, rows):
        cursor = Mock()
        cursor.fetchall.return_value = rows
        result = frequency_analyzer._load_content_staleness(cursor, [1, 2], 90)
        self.assertNotIn('crawled_content', cursor.execute.call_args.args[0])
        return result

    def test_counts_identical_hashes_back_from_the_newest(self):
        self.assertEqual(self.staleness([(1, 'a'), (1, 'a'), (1, 'a'), (1, 'b'), (1, 'a'), (2, 'x')]),
                         {1: 2, 2: 0})

    def test_missing_hashes_are_not_identical_pages(self):
        self.assertEqual(self.staleness([(1, None), (1, None), (2, 'a'), (2, None), (2, 'a')]),
                         {1: 0, 2: 0})


class EventDropGuardTests(unittest.TestCase):
    """An export that lost many events must not reach the site unnoticed."""

    def publish(self, problem, page_error=None, **kwargs):
        cursor = MagicMock()
        cursor.fetchone.return_value = (0,)
        with patch.object(main.merger, 'merge_crawl_events', return_value=(0, 0)), \
                patch.object(main, 'exporter') as exporter, \
                patch.object(main, 'uploader') as uploader, \
                patch.object(main, 'page_data') as self.page_data, \
                patch.dict(sys.modules, {
                    'liveness_probe': Mock(run=Mock(return_value={'archived': 0})),
                    'event_icon_review': Mock(), 'icon_catalog': Mock()}), \
                redirect_stdout(io.StringIO()) as printed:
            exporter.export_events.return_value = {'organizer_root_ids': set()}
            uploader.event_drop_problem.return_value = problem
            uploader.upload.return_value = True
            self.page_data.write_page_data.side_effect = page_error
            ok = main.run_publish_tail(cursor, MagicMock(), [7], Mock(), **kwargs)
        return ok, uploader, printed.getvalue()

    def test_collapsed_export_stops_before_the_upload(self):
        ok, uploader, printed = self.publish('12 of 100 events left')
        self.assertFalse(ok)
        uploader.upload.assert_not_called()
        self.assertIn('12 of 100 events left', printed)
        self.assertIn('--allow-event-drop', printed)

    def test_flag_overrides_and_reaches_the_uploader(self):
        ok, uploader, _ = self.publish('12 of 100 events left', allow_event_drop=True)
        self.assertTrue(ok)
        uploader.upload.assert_called_once_with(allow_event_drop=True)

    def test_ordinary_export_is_uploaded(self):
        ok, uploader, _ = self.publish(None)
        self.assertTrue(ok)
        uploader.upload.assert_called_once_with(allow_event_drop=False)
        self.page_data.write_page_data.assert_called_once_with(
            redirects=self.page_data.load_redirects.return_value, facts=self.page_data.load_facts.return_value)

    def test_event_pages_that_cannot_be_written_do_not_hold_back_the_map(self):
        ok, uploader, printed = self.publish(None, page_error=OSError('disk full'))
        self.assertTrue(ok)
        uploader.upload.assert_called_once_with(allow_event_drop=False)
        self.assertIn('PAGES-NOT-UPDATED', printed)


if __name__ == '__main__':
    unittest.main()
