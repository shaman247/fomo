"""BL91: a small capture from a custom fetcher that reported events extracts;
a tiny ordinary capture still fails the size guard."""
import asyncio
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import crawler
import extractor

PLUGIN_URL = 'https://plugin.test/events'
ONE_EVENT = (PLUGIN_URL + '\n\n# Lodge Open House\n'
             '**Date**: 2026-12-05\n**Start**: 2:00 PM\n'
             '**Venue**: Astoria Lodge, 21-50 Steinway St\n'
             'EVENT DETAIL URL: https://plugin.test/events/open-house\n')


class MarkerTest(unittest.TestCase):
    def test_small_capture_with_events_is_marked_and_round_trips(self):
        marked = crawler.mark_small_plugin_capture(ONE_EVENT, 1)
        self.assertIn(crawler.PLUGIN_CAPTURE_MARKER, marked)
        self.assertTrue(marked.startswith(PLUGIN_URL + '\n'))  # source-URL line intact
        body, events = crawler.split_plugin_capture_marker(marked)
        self.assertEqual(events, 1)
        self.assertEqual(body, ONE_EVENT.rstrip())

    def test_not_marked_without_events_or_when_large(self):
        self.assertEqual(crawler.mark_small_plugin_capture(ONE_EVENT, 0), ONE_EVENT)
        self.assertEqual(crawler.mark_small_plugin_capture(ONE_EVENT, None), ONE_EVENT)
        big = ONE_EVENT + 'x' * 600
        self.assertEqual(crawler.mark_small_plugin_capture(big, 3), big)

    def test_marker_must_end_the_capture(self):
        text = '<!-- FOMO-PLUGIN-CAPTURE events=2 -->\nmore page text'
        self.assertEqual(crawler.split_plugin_capture_marker(text), (text, 0))


class PrepareExtractionSizeGuardTest(unittest.TestCase):
    def _prepare(self, content, plugin_site=True):
        class FakeDb:
            @staticmethod
            def get_crawled_content(cursor, crid):
                return content

            @staticmethod
            def find_prior_crawl_with_same_content(cursor, crid):
                return None

            @staticmethod
            def get_existing_upcoming_events(cursor, website_id):
                return []

        class FakeCursor:
            def execute(self, sql, params=None):
                pass

            def fetchone(self):
                return (583, None, None, 0, None, None)

            def fetchall(self):
                return []

        def fake_profile(urls):
            return object() if plugin_site and list(urls) == [PLUGIN_URL] else None

        with mock.patch.object(extractor, 'db', FakeDb), \
             mock.patch.object(extractor, '_profile_candidate_urls',
                               lambda cursor, crid, base_url: [PLUGIN_URL]), \
             mock.patch.object(extractor.site_profiles, 'custom_fetch_profile', fake_profile):
            return asyncio.run(extractor.prepare_extraction(FakeCursor(), 1, 'Astoria Masons'))

    def test_marked_one_event_plugin_capture_extracts(self):
        content = crawler.mark_small_plugin_capture(ONE_EVENT, 1)
        self.assertLess(len(content), extractor.MIN_CONTENT_SIZE)
        prep = self._prepare(content)
        self.assertIsNone(prep.error)
        self.assertEqual(prep.extraction_type, 'single')
        self.assertIn('Lodge Open House', prep.content)
        self.assertNotIn(crawler.PLUGIN_CAPTURE_MARKER, prep.content)

    def test_unmarked_tiny_capture_still_fails(self):
        prep = self._prepare('https://venue.test/events\n\nLoading...\n')
        self.assertIn('too small', prep.error)

    def test_marker_on_a_non_plugin_site_is_not_trusted(self):
        content = crawler.mark_small_plugin_capture(ONE_EVENT, 1)
        prep = self._prepare(content, plugin_site=False)
        self.assertIn('too small', prep.error)

    def test_explicit_empty_json_still_resolves(self):
        prep = self._prepare(PLUGIN_URL + '\n{"events": [], "total": 0}')
        self.assertIsNone(prep.error)
        self.assertEqual(prep.resolved_result, '{"events": []}')


if __name__ == '__main__':
    unittest.main()
