"""One browser context per website (BL121): site-keyed crawl4ai signatures.

crawl4ai keeps one BrowserContext per config signature. These tests drive the
shim with a stand-in BrowserManager that allocates contexts the same way, so no
browser is needed.
"""
import asyncio
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

import crawler


class FakeContext:
    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True


class FakeManager:
    """The slice of crawl4ai's BrowserManager the shim touches."""

    def __init__(self, managed=False):
        self.config = types.SimpleNamespace(use_managed_browser=managed)
        self.contexts_by_config = {}
        self._contexts_lock = asyncio.Lock()
        self._context_refcounts = {}
        self._context_last_used = {}
        self._page_to_sig = {}

    def _make_config_signature(self, run_config):
        return f'base-{run_config}'

    async def get_page(self, run_config):
        sig = self._make_config_signature(run_config)
        async with self._contexts_lock:
            if sig not in self.contexts_by_config:
                self.contexts_by_config[sig] = FakeContext()
                self._context_refcounts[sig] = 0
            self._context_last_used[sig] = 0.0
        page = object()
        self._page_to_sig[page] = sig
        return self.contexts_by_config[sig]


def fake_crawler(managed=False):
    manager = FakeManager(managed)
    return types.SimpleNamespace(
        crawler_strategy=types.SimpleNamespace(browser_manager=manager)), manager


class SiteBrowserContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_site_gets_its_own_context_and_it_is_closed(self):
        wc, manager = fake_crawler()
        async with crawler.site_browser_context(wc, 'w1'):
            first = await manager.get_page('cfg')
            # A site's later URLs, retries and pagination reuse its context.
            self.assertIs(await manager.get_page('cfg'), first)
            self.assertFalse(first.closed)
        self.assertTrue(first.closed)
        async with crawler.site_browser_context(wc, 'w2'):
            second = await manager.get_page('cfg')
            self.assertIsNot(second, first)
        self.assertTrue(second.closed)
        # Nothing is left behind for a 300-site run to accumulate.
        self.assertEqual(manager.contexts_by_config, {})
        self.assertEqual(manager._context_refcounts, {})
        self.assertEqual(manager._context_last_used, {})
        self.assertEqual(manager._page_to_sig, {})

    async def test_same_site_crawled_again_starts_fresh(self):
        wc, manager = fake_crawler()
        async with crawler.site_browser_context(wc, 'w1'):
            first = await manager.get_page('cfg')
        async with crawler.site_browser_context(wc, 'w1'):
            self.assertIsNot(await manager.get_page('cfg'), first)

    async def test_concurrent_sites_and_child_tasks_stay_separate(self):
        wc, manager = fake_crawler()
        seen = {}

        async def site(key):
            async with crawler.site_browser_context(wc, key):
                await asyncio.sleep(0)
                # arun_many fetches in child tasks; they must land in the
                # site's context too.
                child = await asyncio.create_task(manager.get_page('cfg'))
                await asyncio.sleep(0)
                seen[key] = (child, await manager.get_page('cfg'))

        await asyncio.gather(*(site(f'w{i}') for i in range(5)))
        self.assertEqual(len({id(pair[0]) for pair in seen.values()}), 5)
        for child, own in seen.values():
            self.assertIs(child, own)
        self.assertEqual(manager.contexts_by_config, {})

    async def test_without_a_site_key_the_signature_is_unchanged(self):
        wc, manager = fake_crawler()
        async with crawler.site_browser_context(wc, 'w1'):
            pass
        shared = await manager.get_page('cfg')
        self.assertEqual(list(manager.contexts_by_config), ['base-cfg'])
        async with crawler.site_browser_context(wc, 'w2'):
            await manager.get_page('cfg')
        # The un-keyed context is not this site's to close.
        self.assertFalse(shared.closed)
        self.assertEqual(list(manager.contexts_by_config), ['base-cfg'])

    async def test_close_failure_and_exceptions_still_clean_up(self):
        wc, manager = fake_crawler()

        async def boom():
            raise RuntimeError('browser is gone')

        with self.assertRaises(ValueError):
            async with crawler.site_browser_context(wc, 'w1'):
                context = await manager.get_page('cfg')
                context.close = boom
                raise ValueError('crawl failed')
        self.assertEqual(manager.contexts_by_config, {})
        self.assertIsNone(crawler._site_context_key.get())

    async def test_managed_browser_and_test_doubles_are_left_alone(self):
        wc, manager = fake_crawler(managed=True)
        original = manager._make_config_signature
        async with crawler.site_browser_context(wc, 'w1') as key:
            self.assertIsNone(key)
        self.assertEqual(manager._make_config_signature, original)
        async with crawler.site_browser_context(object(), 'w1') as key:
            self.assertIsNone(key)

    async def test_crawl_website_runs_inside_the_site_context(self):
        wc, manager = fake_crawler()
        calls = []

        async def inner(crawler_arg, website, cursor, connection, crawl_run_id):
            calls.append(crawler._site_context_key.get())
            await manager.get_page('cfg')
            return 7

        original = crawler._crawl_website_in_context
        crawler._crawl_website_in_context = inner
        try:
            result = await crawler.crawl_website(wc, {'id': 42, 'name': 'x'}, None, None, 1)
        finally:
            crawler._crawl_website_in_context = original
        self.assertEqual(result, 7)
        self.assertTrue(calls[0].startswith('w42-'))
        self.assertEqual(manager.contexts_by_config, {})


if __name__ == '__main__':
    unittest.main()
