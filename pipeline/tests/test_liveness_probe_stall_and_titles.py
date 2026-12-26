"""Liveness probe: a wedged browser must not hold the publish, and a title that
merely contains "404" or "not found" is not a tombstone."""
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import crawler
import liveness_probe as probe
import processor

BODY = 'Join us every Friday at 8pm for poetry and music. Tickets $10. ' * 20
URL = 'https://venue.test/events/a'


class NotFoundTitleTests(unittest.TestCase):
    def verdict(self, title, *names, status=200, body=BODY):
        kwargs = {'event_names': names} if names else {}
        return probe.classify(URL, status, title, body, URL, **kwargs)[0]

    def test_names_that_contain_a_marker_are_live_pages(self):
        for title in ('Studio 404 Open Mic', 'Gallery 404 | Winter Show',
                      'Lost and Not Found: A Comedy Hour',
                      'The World That Does Not Exist: exhibition',
                      'Holiday Mixer - Studio 404'):
            with self.subTest(title=title):
                self.assertEqual(self.verdict(title), 'alive')

    def test_marker_in_the_events_own_name_is_ignored(self):
        self.assertEqual(self.verdict('Lost Your Way', 'Lost Your Way'), 'alive')
        self.assertEqual(self.verdict('404', 'Room 404'), 'alive')
        self.assertEqual(self.verdict('Page not found - Venue', 'Room 404'), 'dead')

    def test_tombstone_titles_seen_in_production_stay_dead(self):
        for title, status in (
                ('Page not found - nyc.gov', 200), ('404 - Dumbo, Brooklyn', 302),
                ('Oops, lost your way? - New York State Parks & Historic Sites', 403),
                ('Ticketmaster US - 404: Page not found', 401),
                ('Page unavailable · feather.rsvp', 200), ('Not found', 200),
                ('404 Error: Page Not Found', 301), ('404 - Not Found', 302),
                ('404 Not Found\n– The Pottery Studio', 200),
                ('Riverside Church Page not found - Riverside Church', 200),
                ('Show not found | St. Marks Comedy Club', 200),
                ('Sorry, this event is no longer available', 200),
                ('This page doesn’t exist | Venue', 200)):
            with self.subTest(title=title):
                self.assertEqual(self.verdict(title, 'Open Mic', status=status, body='Gone.' * 20), 'dead')

    def test_run_passes_event_names_to_the_verdict(self):
        event = dict(event_id=1, name='404', website_id=7, next_occ=None, urls=[URL],
                     still_listed=False, listed_urls=[])
        control = 'https://venue.test/events/control'

        async def fetched(plan):
            return {URL: {'status': 200, 'title': '404', 'content': BODY},
                    control: {'status': 200, 'title': 'Control', 'content': BODY}}
        with patch.object(probe, '_read_probe_inputs', return_value=([event], [7], {}, {7: control})), \
                patch.object(probe, 'probe_urls', new=fetched):
            stats = probe.run(None, None, dry_run=True, verbose=False)
        self.assertEqual((stats['alive'], stats['dead']), (1, 0))


class WedgedBrowser:
    """A page that hangs below asyncio: cancelling the await does nothing, only
    killing the browser process makes it raise."""

    def __init__(self, hang):
        self.hang, self.killed, self.gave_up = hang, False, False

    async def arun(self, url, config):
        if url not in self.hang:
            return SimpleNamespace(
                markdown=SimpleNamespace(raw_markdown=BODY, fit_markdown=''),
                metadata={'title': 'Live'}, status_code=200, redirected_url=url,
                success=True, error_message=None)
        deadline = time.monotonic() + 3
        while not self.killed:
            if time.monotonic() > deadline:
                self.gave_up = True
                break
            try:
                await asyncio.sleep(0.01)
            except asyncio.CancelledError:
                pass
        raise RuntimeError('Target page, context or browser has been closed')


class ProbeWatchdogTests(unittest.TestCase):
    def probe(self, plan, hang):
        browser = WedgedBrowser(hang)

        @asynccontextmanager
        async def managed(config):
            yield browser

        def kill():
            browser.killed = True
        with patch.object(processor, 'managed_crawler', managed), \
                patch.object(processor, '_kill_crawl_browsers', kill), \
                patch.object(probe, 'FETCH_TIMEOUT', 0.02), \
                patch.object(probe, 'STALL_TIMEOUT', 0.1), \
                patch.object(crawler, 'WATCHDOG_POLL_SECONDS', 0.02):
            return browser, asyncio.run(probe.probe_urls(plan))

    def test_wedged_page_is_killed_and_reported_as_unknown(self):
        plan = {7: {'settings': {}, 'urls': ['https://a.test/live', 'https://a.test/stuck']}}
        browser, out = self.probe(plan, {'https://a.test/stuck'})
        self.assertFalse(browser.gave_up, 'nothing killed the wedged browser')
        self.assertIsNone(out['https://a.test/live']['error'])
        self.assertTrue(out['https://a.test/stuck']['error'])
        self.assertEqual(probe.classify('https://a.test/stuck', None, None, None, None,
                                        out['https://a.test/stuck']['error'])[0], 'unknown')

    def test_healthy_probe_is_not_killed(self):
        plan = {7: {'settings': {}, 'urls': [f'https://a.test/{i}' for i in range(20)]}}
        browser, out = self.probe(plan, set())
        self.assertFalse(browser.killed)
        self.assertEqual(len(out), 20)


if __name__ == '__main__':
    unittest.main()
