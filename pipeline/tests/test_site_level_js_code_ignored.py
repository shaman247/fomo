"""Regression (BL10, 2026-11-20): a site-level `websites.js_code` is never executed.

In-page scripts live on `website_urls.js_code`. The crawler's old fallback to
`website.get('js_code')` was dead (db._WEBSITES_DUE_SELECT never selected the
column) and was removed; this pins that a value in the website dict cannot run.
"""
import asyncio
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import crawler
import db as db_module

SITE_JS = "document.title='SITE-LEVEL-SCRIPT-RAN';"


def _crawl(website):
    result = SimpleNamespace(success=True, status_code=200, error_message=None,
        html='', markdown=SimpleNamespace(raw_markdown='{"entries":[]}', fit_markdown=None))
    client = SimpleNamespace(arun=mock.AsyncMock(return_value=[result]))
    database = mock.MagicMock()
    database.create_crawl_result.return_value = 99
    with mock.patch.object(crawler, 'db', database):
        asyncio.run(crawler.crawl_website(client, website, mock.Mock(), mock.Mock(), 1))
    return [call.kwargs['config'].js_code or '' for call in client.arun.await_args_list]


class SiteLevelJsCodeIgnoredTests(unittest.TestCase):
    def test_site_level_value_never_runs(self):
        scripts = _crawl(dict(id=42, name='Feed', js_code=SITE_JS,
                              urls=['https://example.org/feed']))
        self.assertTrue(scripts)
        for js in scripts:
            self.assertNotIn('SITE-LEVEL-SCRIPT-RAN', js)

    def test_url_level_value_still_runs_and_site_level_does_not(self):
        url_js = "document.title='URL-LEVEL-SCRIPT-RAN';"
        scripts = _crawl(dict(id=42, name='Feed', js_code=SITE_JS,
                              urls=[{'url': 'https://example.org/feed', 'js_code': url_js}]))
        self.assertTrue(any('URL-LEVEL-SCRIPT-RAN' in js for js in scripts))
        self.assertFalse(any('SITE-LEVEL-SCRIPT-RAN' in js for js in scripts))

    def test_click_script_survives_beside_a_site_level_value(self):
        scripts = _crawl(dict(id=42, name='Feed', js_code=SITE_JS, selector='.more',
                              num_clicks=2, urls=['https://example.org/feed']))
        self.assertTrue(any("querySelector('.more').click()" in js for js in scripts))
        self.assertFalse(any('SITE-LEVEL-SCRIPT-RAN' in js for js in scripts))

    def test_due_select_does_not_read_the_column(self):
        select = db_module._WEBSITES_DUE_SELECT
        self.assertNotIn('w.js_code', select)
        self.assertIn('wu.js_code', select)


if __name__ == '__main__':
    unittest.main()
