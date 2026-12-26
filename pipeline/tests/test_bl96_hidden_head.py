"""BL96 follow-up: a titled lineup never joins a HIDDEN row titled with its bare head.

The Stand (w118) has 110105 "The Stand Presents", the generic head of every
lineup, suppressed + reviewed (archived 2026-11-20), but still in the merge's
event index because it keeps future dates from an old grouped source. On
2026-11-20 (cr 144856) all 21 of the week's main-club lineups ("The Stand
Presents: Oscar Aydin, TaTa Sherise, Luis Lopez, & More!" at its own show page)
were name-similar to it and shared its dates; the BL96 veto read only visible
rows, so every one landed on the hidden row and none reached the map.

`hidden_head_veto` keeps a performer lineup at an event-specific page off a
suppressed or archived row whose title is the lineup's head, in the name tiers
and in the relaxed URL tier. Rows with a merge redirect keep the BL14 route, a
reviewed source identity still wins, and untitled slots, hidden rows titled
with a lineup, taglines and session labels are untouched.

Replays use the fake-cursor pattern of test_bl96_grouped_slot_titles.
"""
import io
import json
import sys
import unittest
from contextlib import ExitStack, redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import merger

TODAY = date.today()
WEBSITE, VENUE, OTHER_VENUE = 118, 892, 10548
STAND = 'https://thestandnyc.com/shows/show/'
LISTING_URL = 'https://thestandnyc.com/shows/'
HEAD = 'The Stand Presents'
LINEUP = 'The Stand Presents: Oscar Aydin, TaTa Sherise, Luis Lopez, & More!'
LINEUP_B = 'The Stand Presents: Mike Vecchione, Sahib Singh, Aaron Berg, & More!'


def day(n):
    return TODAY + timedelta(days=n)


class Replay:
    """Fake-cursor merge of `listings` against `events` (hidden rows supported).

    events: [{'id', 'name', 'slots': [(day offset, clock)], 'urls': [...],
              'suppressed', 'archived', 'location_id'}]
    listings: [{'id', 'name', 'url', 'occurrences': [(day offset, clock)]}]
    redirects: {duplicate id: survivor id}
    """

    def __init__(self, listings, events, redirects=None, result=144856, dismissed=(),
                 sources=None):
        self.listings, self.events, self.result = listings, events, result
        self.redirects = redirects or {}
        self.dismissed = list(dismissed)        # [(event a, event b)]
        self.sources = sources or {}            # event id -> [(url, name, location_id)]
        self.by_id = {e['id']: e for e in events}
        self.names = {e['id']: e['name'] for e in events}
        self.created = {}

    def run(self):
        cursor = MagicMock(lastrowid=None)
        next_id = [900001]
        listings, events = self.listings, self.events

        def loc(eid):
            e = self.by_id.get(eid)
            return e.get('location_id', VENUE) if e else VENUE

        def execute(query, params=None):
            rows, one = [], None
            if 'SELECT ce.id, ce.name' in query:
                rows = [(l['id'], l['name'], None, 'Desc.', '🎤', l.get('location_name', 'The Stand'),
                         l.get('sublocation'), VENUE, l['url'], WEBSITE, None, None,
                         self.result) for l in listings]
            elif 'SELECT DISTINCT e.id, e.name, e.location_id' in query:
                rows = [(e['id'], e['name'], e.get('location_id', VENUE), None, None,
                         'The Stand', WEBSITE, int(bool(e.get('suppressed'))))
                        for e in events]
            elif 'SELECT event_id, start_date, start_time, end_date' in query:
                rows = [(e['id'], day(d), t, None) for e in events for d, t in e['slots']]
            elif 'SELECT ce.crawl_result_id, ce.id, ce.name, ce.url, es.event_id' in query:
                rows = [(self.result, l['id'], l['name'], l['url'], None) for l in listings]
            elif 'SELECT crawl_result_id, id, name FROM crawl_events' in query:
                rows = [(self.result, l['id'], l['name']) for l in listings]
            elif 'SELECT id, raw_data FROM crawl_events WHERE id IN' in query:
                rows = [(l['id'], json.dumps({'urls': [l['url']]})) for l in listings]
            elif 'SELECT website_id, url FROM website_urls' in query:
                rows = [(WEBSITE, LISTING_URL)]
            elif 'SELECT eu.event_id, eu.url, e.name, e.website_id' in query:
                rows = [(e['id'], u, e['name'], WEBSITE, e.get('location_id', VENUE),
                         int(bool(e.get('suppressed')))) for e in events for u in e['urls']]
            elif 'SELECT event_id_a, event_id_b FROM dedupe_dismissed_pairs' in query:
                rows = list(self.dismissed)
            elif query.startswith(merger.DISMISSED_HOME_SOURCES_SQL.split('{')[0]):
                ids = params[1:]
                rows = [(eid, u, n, l) for eid in ids for u, n, l in self.sources.get(eid, ())]
            elif 'FROM event_merge_redirects' in query and 'duplicate_id, survivor_id' in query:
                rows = [(d, s, '[]') for d, s in self.redirects.items()]
            elif 'SELECT id, name, emoji, lat, lng FROM locations' in query:
                rows = [(VENUE, 'The Stand', '🎤', None, None)]
            elif 'FROM crawl_event_occurrences' in query:
                rows = [(l['id'], day(d), t, None, None, 0)
                        for l in listings for d, t in l['occurrences']]
            elif 'INSERT INTO events (' in query:
                cursor.lastrowid = next_id[0]
                self.created[next_id[0]] = params[0]
                self.names[next_id[0]] = params[0]
                next_id[0] += 1
            elif 'SELECT archived FROM events WHERE id' in query:
                e = self.by_id.get(params[0])
                one = (int(bool(e and e.get('archived'))),)
            elif 'SELECT suppressed, archived, location_id, name' in query:
                e = self.by_id.get(params[0])
                one = ((int(bool(e.get('suppressed'))), int(bool(e.get('archived'))),
                        loc(params[0]), e['name']) if e else None)
            elif 'SELECT name FROM events WHERE id' in query:
                one = (self.names.get(params[0], ''),)
            elif 'SELECT location_id FROM events WHERE id' in query:
                one = (loc(params[0]),)
            elif 'SELECT location_name, location_id FROM events WHERE id' in query:
                e = self.by_id.get(params[0]) or {}
                one = (e.get('location_name', 'The Stand'), loc(params[0]))
            elif 'SELECT description, emoji, name, short_name, event_type' in query:
                one = ('Existing.', '🎤', self.names.get(params[0]), None, None)
            cursor.fetchall.return_value = rows
            cursor.fetchone.return_value = one

        cursor.execute.side_effect = execute
        out = io.StringIO()
        with ExitStack() as stack:
            stack.enter_context(redirect_stdout(out))
            stack.enter_context(patch.object(merger, 'EditLogger', None))
            stack.enter_context(patch.object(merger.reviewed_event_identity, 'load_index',
                                             return_value={}))
            stack.enter_context(patch.object(merger.venue_overrides, 'load_rules',
                                             return_value=[]))
            stack.enter_context(patch.object(merger, 'get_active_date_window',
                                             return_value=(TODAY, TODAY + timedelta(days=90))))
            stack.enter_context(patch.object(merger, '_empty_latest_archival_websites',
                                             return_value={}))
            database = stack.enter_context(patch.object(merger, 'db'))
            database.build_tag_ancestor_map.return_value = ({}, set())
            for fn in ('archive_dead_source_events', 'prune_superseded_dates',
                       'prune_superseded_times', 'archive_sourceless_events',
                       'archive_outdated_events'):
                getattr(database, fn).return_value = (0, [])
            # The stored schedule is not modelled: the indexes keep their seeded dates.
            stack.enter_context(patch.object(merger.MergeIndex, 'refresh_occurrences'))
            stack.enter_context(patch.object(merger, '_merge_occurrences_into_event',
                                             return_value=None))
            for helper in ('_merge_grouped_event_urls', 'refresh_source_metadata',
                           'refresh_source_session_details', 'report_dead_keepers'):
                stack.enter_context(patch.object(merger, helper, return_value=[]))
            merger.merge_crawl_events(cursor, MagicMock(), website_ids=[WEBSITE])
        links = {}
        self.calls = cursor.execute.call_args_list
        for c in cursor.execute.call_args_list:
            if 'INSERT IGNORE INTO event_sources' in c.args[0]:
                eid, ce = c.args[1][0], c.args[1][1]
                links.setdefault(ce, f'NEW:{self.created[eid]}' if eid in self.created else eid)
        return links, out.getvalue()


def head_row(eid=110105, *, suppressed=True, archived=False, urls=(), location_id=VENUE,
             name=HEAD):
    # The hidden aggregate: the bare head with this week's dates on it.
    return {'id': eid, 'name': name, 'suppressed': suppressed, 'archived': archived,
            'location_id': location_id,
            'slots': [(1, '7pm'), (1, '8pm'), (2, '9pm'), (3, '7pm')], 'urls': list(urls)}


def listing(ce_id, name, page, offset=1, clock='7pm'):
    return {'id': ce_id, 'name': name, 'url': f'{STAND}{page}/x-the-stand-presents',
            'occurrences': [(offset, clock)]}


class HiddenHeadUnitTests(unittest.TestCase):

    def test_veto_shapes(self):
        veto = merger.hidden_head_veto
        page = 'thestandnyc.com/shows/show/14172/x'
        self.assertEqual(veto(LINEUP, page, HEAD), 'hidden-head')
        # "The Stand Present" (the site's own typo) is the same head, stemmed.
        self.assertEqual(veto('The Stand Present: Max Manticof, Onika McLean, Lukas McCrary, '
                              '& More!', page, HEAD), 'hidden-head')
        for name, candidate, key in [
            (LINEUP, HEAD, ''),                                   # no event page
            (HEAD, HEAD, page),                                   # untitled slot
            (LINEUP, LINEUP, page),                               # hidden lineup row
            (LINEUP, LINEUP_B, page),                             # another lineup's row
            ('The Stand Presents: Williamsburg', HEAD, page),     # branch, not a lineup
            ('The Stand Presents - 10:00pm', HEAD, page),         # session label
            ('The Stand Presents - Hosted by Robert Punchur', HEAD, page),  # host
            ('Frantic! Free Show: Ana Diaz, Bo Lee, & More!', HEAD, page),  # another head
        ]:
            with self.subTest(name=name, candidate=candidate, key=key):
                self.assertIsNone(veto(name, key, candidate))


class HiddenHeadMergeTests(unittest.TestCase):

    def test_suppressed_head_does_not_take_a_lineup(self):
        links, out = Replay([listing(1, LINEUP, 14172)], [head_row()]).run()
        self.assertEqual(links, {1: f'NEW:{LINEUP}'})
        self.assertIn('Grouped-slot veto (hidden-head)', out)

    def test_archived_head_does_not_take_a_lineup(self):
        links, _ = Replay([listing(1, LINEUP, 14172)],
                          [head_row(suppressed=False, archived=True)]).run()
        self.assertEqual(links, {1: f'NEW:{LINEUP}'})

    def test_two_lineups_of_the_week_get_two_rows(self):
        links, _ = Replay([listing(1, LINEUP, 14172, 1, '7pm'),
                           listing(2, LINEUP_B, 14173, 2, '9pm')], [head_row()]).run()
        self.assertEqual(links, {1: f'NEW:{LINEUP}', 2: f'NEW:{LINEUP_B}'})

    def test_hidden_head_holding_the_page_elsewhere_is_not_taken(self):
        # The hidden row already holds the listing's page (as 110105 did after
        # the 11-20 merge) and sits at another venue: no URL tier hands the
        # lineup to it (the strict tier needs the exact title; the relaxed one
        # passes the veto too).
        page = 14172
        row = head_row(urls=[f'{STAND}{page}/x-the-stand-presents'], location_id=OTHER_VENUE)
        links, _ = Replay([listing(1, LINEUP, page)], [row]).run()
        self.assertEqual(links, {1: f'NEW:{LINEUP}'})

    def test_untitled_slot_still_joins_the_hidden_head(self):
        links, _ = Replay([listing(1, HEAD, 14301)], [head_row()]).run()
        self.assertEqual(links, {1: 110105})

    def test_visible_head_keeps_the_ordinary_rules(self):
        # A visible one-show row retitled with its lineup is the same record
        # (test_bl96_grouped_slot_titles: test_single_slot_retitle_still_merges).
        row = head_row(suppressed=False)
        links, out = Replay([listing(1, LINEUP, 14172)], [row]).run()
        self.assertEqual(links, {1: 110105})
        self.assertNotIn('hidden-head', out)

    def test_hidden_lineup_row_still_takes_its_own_lineup(self):
        # A hidden row titled with the exact lineup (a dedupe loser) is not a
        # bare head; the ordinary hidden-row rules apply.
        row = head_row(name=LINEUP)
        links, out = Replay([listing(1, LINEUP, 14172)], [row]).run()
        self.assertEqual(links, {1: 110105})
        self.assertNotIn('hidden-head', out)

    def test_redirected_head_keeps_the_redirect_route(self):
        # A hidden head with a merge redirect is decided by BL14, not this veto.
        links, out = Replay([listing(1, LINEUP, 14172)], [head_row()],
                            redirects={110105: 999}).run()
        self.assertNotIn('hidden-head', out)


if __name__ == '__main__':
    unittest.main()
