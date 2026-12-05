"""Call-site wiring for the 2026-11-20 backlog pass (audit follow-up).

Each helper below already has unit tests, but an audit mutation run
(.scratch/backlog-1120/audit/code/) found that removing the CALL that wires it
into the pipeline left the whole suite green. These tests drive the nearest
public entry point (merger.merge_crawl_events, crawler.crawl_website) and fail
when that one call is removed:

1. medium_variants.gate_event_tags at the matched-event tag write;
2. medium_variants.sweep in the end-of-merge tag sweep;
3. crawler.mark_small_plugin_capture on the whole-website custom-fetch path;
4. the BL88 title-holder route's symbol-level filter (BL102);
5. the venue predicate (`elsewhere=`) passed into same_capture_reserving (BL94 b).

Merges use the fake-cursor Replay of test_bl96_hidden_head, extended with a few
extra query answers; nothing touches a database.
"""
import asyncio
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import crawler
import merger
from site_profiles import CrawlMode, SiteProfile
from test_bl96_hidden_head import Replay, VENUE, OTHER_VENUE

PAGE = 'https://example.org/events/'


class ExtendedReplay(Replay):
    """Replay plus: crawl_event tags, per-listing venues, title-holder sources.

    listings may carry 'location_id' (default VENUE) and 'tags';
    holder_sources: {event id: [source title]} for SUPPRESSED_TITLE_HOLDERS_SQL.
    """

    def __init__(self, *args, holder_sources=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.holder_sources = holder_sources or {}

    def run(self):
        original = merger.merge_crawl_events
        replay = self

        def wrapped(cursor, *a, **k):
            inner = cursor.execute.side_effect

            def execute(query, params=None):
                inner(query, params)
                loc = {l['id']: l.get('location_id', VENUE) for l in replay.listings}
                if 'SELECT ce.id, ce.name' in query:
                    rows = cursor.fetchall.return_value
                    cursor.fetchall.return_value = [
                        r[:7] + (loc[r[0]],) + r[8:] for r in rows]
                elif 'SELECT ce.crawl_result_id, ce.id, ce.name, ce.url, es.event_id' in query:
                    cursor.fetchall.return_value = [
                        (replay.result, l['id'], l['name'], l['url'], None, loc[l['id']])
                        for l in replay.listings]
                elif 'FROM crawl_event_tags' in query:
                    cursor.fetchall.return_value = [
                        (l['id'], t) for l in replay.listings for t in l.get('tags', ())]
                elif query.startswith(merger.SUPPRESSED_TITLE_HOLDERS_SQL.split('{')[0]):
                    cursor.fetchall.return_value = [
                        (eid, n) for eid in params for n in replay.holder_sources.get(eid, ())]

            cursor.execute.side_effect = execute
            return original(cursor, *a, **k)

        with patch.object(merger, 'merge_crawl_events', wrapped):
            return super().run()


def row(eid, name, slots, *, suppressed=False, location_id=VENUE, urls=()):
    return {'id': eid, 'name': name, 'slots': list(slots), 'urls': list(urls),
            'suppressed': suppressed, 'archived': False, 'location_id': location_id}


def listing(ce, name, page, slots, **extra):
    return dict(id=ce, name=name, url=f'{PAGE}{page}', occurrences=list(slots), **extra)


class MediumVariantGateHookTest(unittest.TestCase):
    """1. A matched listing's voted tags pass through medium_variants.gate_event_tags."""

    def test_matched_merge_passes_voted_tags_through_the_gate(self):
        event = row(700, 'Night of the Living Dead', [(2, '8pm')])
        gate = MagicMock(side_effect=lambda cursor, eid, tags, *a, **k: ['Horror / Film'])
        with patch.object(merger, 'compute_voted_tags', return_value=['Horror']), \
                patch.object(merger, 'drop_eligibility_only_family',
                             side_effect=lambda c, e, tags, a: tags), \
                patch.object(merger.occasion_tags, 'gate_event_tags',
                             side_effect=lambda c, e, tags, *a, **k: tags), \
                patch.object(merger, 'instance_source_ids', return_value=set()), \
                patch.object(merger.medium_variants, 'gate_event_tags', gate):
            links, _ = ExtendedReplay(
                [listing(1, 'Night of the Living Dead', 'notld', [(2, '8pm')], tags=['Horror'])],
                [event]).run()
        self.assertEqual(links, {1: 700})
        gate.assert_called_once()
        self.assertEqual(gate.call_args.args[1], 700)
        self.assertEqual(gate.call_args.args[2], ['Horror'])
        self.assertEqual(gate.call_args.kwargs.get('crawl_event_id'), 1)


class MediumVariantSweepHookTest(unittest.TestCase):
    """2. Every merge ends with medium_variants.sweep (typed events re-resolved)."""

    def test_merge_runs_the_sweep_and_reports_it(self):
        sweep = MagicMock(return_value=([4242], {'rows_removed': 1, 'rows_added': 1}))
        with patch.object(merger.medium_variants, 'sweep', sweep):
            _, out = ExtendedReplay([listing(1, 'Some Talk', 't', [(2, '6pm')])], []).run()
        sweep.assert_called()
        self.assertIn('MEDIUM-VARIANT sweep re-resolved 1 event(s)', out)

    def test_sweep_failure_never_blocks_the_occasion_sweep(self):
        connection = MagicMock()
        boom = merger.mysql.connector.Error('lock wait')
        with patch.object(merger.medium_variants, 'sweep', side_effect=boom), \
                patch.object(merger.occasion_tags, 'sweep_expired', return_value=[]) as occ:
            merger._sweep_expired_occasions(MagicMock(), connection, {}, set(), None, None)
        connection.rollback.assert_called_once()
        occ.assert_called_once()


def _fetcher(fn, module):
    fn.__module__ = module
    return fn


class SmallPluginCaptureCrawlTest(unittest.TestCase):
    """3. crawl_website marks a small plugin capture that reported events."""

    def crawl(self, markdown, n_events):
        profile = SiteProfile('tiny', re.compile('tiny.example'), crawl_mode=CrawlMode.CUSTOM,
                              fetcher=_fetcher(lambda: (markdown, n_events), 'fake_tiny_plugin'))
        database = MagicMock()
        database.create_crawl_result.return_value = 555
        site = dict(id=583, name='Tiny Plugin Site', urls=['https://tiny.example/events'])
        browser = SimpleNamespace(arun=AsyncMock())
        with patch.object(crawler, 'db', database), \
                patch.object(crawler.site_profiles, 'custom_fetch_profile',
                             side_effect=lambda urls: profile
                             if all('tiny.example' in u for u in urls) else None), \
                patch.object(crawler.site_profiles, 'inject_js_for', return_value=''):
            result = asyncio.run(crawler.crawl_website(browser, site, None, None, 1))
        browser.arun.assert_not_called()
        stored = [c.args[3] for c in database.update_crawl_result_crawled.call_args_list]
        return result, stored

    def test_small_capture_with_events_is_stored_marked(self):
        card = '### Blood Drive\nDecember 19, 2026 10:00 AM\nhttps://tiny.example/e/1'
        result, stored = self.crawl(card, 1)
        self.assertEqual(result, 555)
        self.assertEqual(len(stored), 1)
        content, events = crawler.split_plugin_capture_marker(stored[0])
        self.assertEqual(events, 1)
        self.assertEqual(content.rstrip(), card)

    def test_large_capture_is_stored_byte_for_byte(self):
        card = '### Event\n' + 'x' * 600
        _, stored = self.crawl(card, 1)
        self.assertEqual(stored, [card])


L2 = 'Rebuild Class (Mat Pilates 🔥🔥)'
L3 = 'Rebuild Class (Mat Pilates 🔥🔥🔥)'
SAT = [(3, '8:45am'), (10, '8:45am')]


class TitleHolderLevelFilterTest(unittest.TestCase):
    """4. A visible row whose sources carry another symbol level is no title holder.

    The 🔥🔥🔥 listing matches its hidden exact-title row 900 (no redirect). The
    visible 🔥🔥 row 901 at the venue holds sources titled "🔥🔥", whose
    normalized title equals the listing's, and already runs the listing's slots,
    so without the level filter the BL88 route hands the 🔥🔥🔥 source to it."""

    def test_other_level_holder_does_not_take_the_source(self):
        hidden = row(900, L3, SAT, suppressed=True)
        other_level = row(901, L2, SAT)
        links, out = ExtendedReplay(
            [listing(3, L3, 'lvl3', SAT)], [hidden, other_level],
            holder_sources={901: [L2]}).run()
        self.assertNotIn('Title-holder handoff', out)
        self.assertEqual(links, {3: 900})

    def test_same_level_holder_still_takes_it(self):
        # Control: the route itself still works for a holder of the same level.
        hidden = row(900, L3, SAT, suppressed=True)
        # Titled unlike the listing, so only the title-holder route can reach it.
        holder = row(901, 'Saturday Morning Pilates', SAT)
        links, out = ExtendedReplay(
            [listing(3, L3, 'lvl3', SAT)], [hidden, holder],
            holder_sources={901: [L3]}).run()
        self.assertIn('Title-holder handoff', out)
        self.assertEqual(links, {3: 901})


class ReservationVenueWiringTest(unittest.TestCase):
    """5. A same-titled sibling at another venue does not reserve the event.

    One NYC Parks capture lists "Cardio Sculpt" at another park (sibling 2) and
    "Sculpt: Interval Walking" at Torsney (listing 1; name-similar to the event
    but not related to the sibling's title). Event 97638 "Cardio Sculpt" is at
    Torsney. Without the merge's venue predicate the sibling's exact title
    reserves 97638 against listing 1 (same-capture veto)."""

    INCOMING = 'Sculpt: Interval Walking'

    def replay(self, sibling_location):
        event = row(97638, 'Cardio Sculpt', [(2, '9am')])
        return ExtendedReplay(
            [listing(1, self.INCOMING, 'torsney', [(2, '9am')]),
             listing(2, 'Cardio Sculpt', 'chelsea', [(4, '10am')],
                     location_id=sibling_location)],
            [event]).run()

    def test_sibling_elsewhere_reserves_nothing(self):
        links, out = self.replay(OTHER_VENUE)
        self.assertNotIn('Same-capture veto: source 1', out)
        self.assertEqual(links.get(1), 97638)

    def test_sibling_at_the_same_venue_still_reserves(self):
        # Control: the reservation itself is intact.
        links, out = self.replay(VENUE)
        self.assertIn('Same-capture veto: source 1', out)
        self.assertEqual(links.get(1), f'NEW:{self.INCOMING}')


if __name__ == '__main__':
    unittest.main()
