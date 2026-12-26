"""BL96: an untitled per-slot group must not absorb the slots that later get titles.

The Stand (w118) lists its "The Stand Presents" slots before their lineups are
posted. The extractor groups them into one crawl_event (one primary page, every
per-slot show page in `raw_data.urls` / `url_sessions`), which became event
308989 holding every slot and every slot page. When a lineup was posted, the
titled listing ("The Stand Presents: Erica Nicole Clark, …") at its own slot
page was name-similar to 308989 and shared its slot, so every name tier put it
on the catch-all, and no veto fired (a lineup subtitle is not a BL88 series
member). Six lineups were absorbed by 2026-11-12, and dedupe then merged two
correct per-lineup rows into it (repair: .scratch/run1112/fix-events/catchall/).

`grouped_slot_veto` keeps a lineup listing (`<group title>: <lineup>`) off a
row whose grouped sources list its page as one slot of several, and keeps two
lineups of one night at two pages and hours apart (14169 9pm / 14170 10pm were
fused into 322108). `release_grouped_slot` then takes the titled slot and its
page off the group row, so the map does not show the slot twice. Wider shapes
(taglines, branch labels, an untitled group onto a titled row) are left alone:
see the block comment in merger.py.

The replay drives `merge_crawl_events` over a fake cursor (the
`test_bl88_series_members` pattern) seeded from the stored rows: 308989's three
sources before crawl_result 141295 (2026-11-11) merged, and that capture's six
titled lineups, its 37-slot TBA group and its single TBA card
(fixtures/bl96_stand_tba_lineups.json, dates shifted to today).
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

FIXTURE = json.loads((Path(__file__).parent / 'fixtures' / 'bl96_stand_tba_lineups.json')
                     .read_text())
TODAY = date.today()
SHIFT = TODAY - date.fromisoformat(FIXTURE['anchor_date'])
WEBSITE = FIXTURE['website_id']
VENUE = FIXTURE['location_id']
GROUP_ID = FIXTURE['event']['id']
STAND = 'https://thestandnyc.com/shows/show/'


def shifted(day):
    return date.fromisoformat(day) + SHIFT


def shift_raw(raw):
    """raw_data with its url_sessions dates moved by SHIFT."""
    raw = dict(raw)
    if isinstance(raw.get('url_sessions'), dict):
        raw['url_sessions'] = {
            page: [[str(shifted(o[0])), *o[1:]] for o in occs]
            for page, occs in raw['url_sessions'].items()}
    return raw


class Replay:
    """Fake-cursor merge of `listings` against `events` at one venue."""

    def __init__(self, listings, events, *, result=FIXTURE['capture']['crawl_result_id']):
        # listings: [{'id', 'name', 'url', 'occurrences': [[date, clock]], 'raw_data'}]
        # events: [{'id', 'name', 'slots': [[date, clock]], 'urls': [...], 'sources': [raw]}]
        self.listings, self.events, self.result = listings, events, result
        self.names = {e['id']: e['name'] for e in events}
        self.rooms = {e['id']: e.get('sublocation') for e in events}
        self.occ = {e['id']: [[1000 * e['id'] + i, shifted(d), t, None]
                        for i, (d, t) in enumerate(e['slots'])]
                    for e in events}
        self.urls = {e['id']: [[1000 * e['id'] + i, u] for i, u in enumerate(e['urls'])]
                     for e in events}
        self.created = {}
        self.deleted_occurrences = []
        self.deleted_urls = []

    def run(self):
        cursor = MagicMock(lastrowid=None)
        next_id = [900001]
        listings, events = self.listings, self.events

        def execute(query, params=None):
            rows, one = [], None
            if 'SELECT ce.id, ce.name' in query:
                rows = [(l['id'], l['name'], None, 'Desc.', '🎤', 'The Stand',
                         l.get('sublocation'), VENUE, l['url'], WEBSITE, None, None,
                         self.result) for l in listings]
            elif 'SELECT DISTINCT e.id, e.name, e.location_id' in query:
                rows = [(e['id'], e['name'], VENUE, None, None, 'The Stand', WEBSITE, 0)
                        for e in events]
            elif 'SELECT event_id, start_date, start_time, end_date' in query:
                rows = [(eid, sd, t, ed) for eid, occ in self.occ.items()
                        for _i, sd, t, ed in occ]
            elif 'SELECT ce.crawl_result_id, ce.id, ce.name, ce.url, es.event_id' in query:
                rows = [(self.result, l['id'], l['name'], l['url'], None) for l in listings]
            elif 'SELECT crawl_result_id, id, name FROM crawl_events' in query:
                rows = [(self.result, l['id'], l['name']) for l in listings]
            elif 'SELECT id, raw_data FROM crawl_events WHERE id IN' in query:
                rows = [(l['id'], json.dumps(shift_raw(l['raw_data']))) for l in listings]
            elif 'SELECT website_id, url FROM website_urls' in query:
                rows = [(WEBSITE, u) for u in FIXTURE['listing_urls']]
            elif 'SELECT eu.event_id, eu.url, e.name, e.website_id' in query:
                rows = [(eid, u, self.names[eid], WEBSITE, VENUE, 0)
                        for eid, urls in self.urls.items() for _i, u in urls]
            elif query == merger.GROUPED_SLOT_SOURCES_SQL:
                event = next((e for e in events if e['id'] == params[0]), None)
                rows = [(json.dumps(shift_raw(s['raw_data'])),)
                        for s in (event or {}).get('sources', ())]
            elif query == merger.GROUPED_SLOT_OCCURRENCES_SQL:
                rows = [tuple(o) for o in self.occ.get(params[0], ())]
            elif query == merger.GROUPED_SLOT_ROOM_SQL:
                one = (self.rooms.get(params[0]),)
            elif query == merger.GROUPED_SLOT_URLS_SQL:
                rows = [tuple(u) for u in self.urls.get(params[0], ())]
            elif query.startswith('DELETE FROM event_occurrences WHERE id IN'):
                for eid in self.occ:
                    gone = [o for o in self.occ[eid] if o[0] in params]
                    self.deleted_occurrences += [(eid, str(o[1]), o[2]) for o in gone]
                    self.occ[eid] = [o for o in self.occ[eid] if o[0] not in params]
            elif query.startswith('DELETE FROM event_urls WHERE id IN'):
                for eid in self.urls:
                    gone = [u for u in self.urls[eid] if u[0] in params]
                    self.deleted_urls += [(eid, u[1]) for u in gone]
                    self.urls[eid] = [u for u in self.urls[eid] if u[0] not in params]
            elif 'SELECT id, name, emoji, lat, lng FROM locations' in query:
                rows = [(VENUE, 'The Stand', '🎤', None, None)]
            elif 'FROM crawl_event_occurrences' in query:
                rows = [(l['id'], shifted(d), t, None, None, 0)
                        for l in listings for d, t in l['occurrences']]
            elif 'INSERT INTO events (' in query:
                cursor.lastrowid = next_id[0]
                self.created[next_id[0]] = params[0]
                self.names[next_id[0]] = params[0]
                self.rooms[next_id[0]] = params[6]
                next_id[0] += 1
            elif 'SELECT archived FROM events WHERE id' in query:
                one = (0,)
            elif 'SELECT name FROM events WHERE id' in query:
                one = (self.names.get(params[0], ''),)
            elif 'SELECT location_id FROM events WHERE id' in query:
                one = (VENUE,)
            elif 'SELECT location_name, location_id FROM events WHERE id' in query:
                one = ('The Stand', VENUE)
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
                           'refresh_source_session_details'):
                stack.enter_context(patch.object(merger, helper))
            merger.merge_crawl_events(cursor, MagicMock(), website_ids=[WEBSITE])
        links = {}
        for c in cursor.execute.call_args_list:
            if 'INSERT IGNORE INTO event_sources' in c.args[0]:
                eid, ce = c.args[1][0], c.args[1][1]
                links[ce] = f'NEW:{self.created[eid]}' if eid in self.created else eid
        return links, out.getvalue()


def stand_replay():
    return Replay(FIXTURE['capture']['listings'], [FIXTURE['event']])


TITLED = {l['id']: l for l in FIXTURE['capture']['listings'] if ':' in l['name']}
TBA_GROUP, TBA_SINGLE = 1751974, 1751980


class StandReplayTests(unittest.TestCase):
    """Stored crawl rows of w118 / event 308989, merged as on 2026-11-11."""

    @classmethod
    def setUpClass(cls):
        cls.replay = stand_replay()
        cls.links, cls.out = cls.replay.run()

    def test_titled_lineups_get_their_own_events(self):
        self.assertEqual(len(TITLED), 6)
        for ce_id, listing in TITLED.items():
            with self.subTest(ce=ce_id):
                self.assertEqual(self.links[ce_id], f"NEW:{listing['name']}")
        self.assertIn('Grouped-slot veto', self.out)

    def test_tba_listings_stay_on_the_group_row(self):
        self.assertEqual(self.links[TBA_GROUP], GROUP_ID)
        self.assertEqual(self.links[TBA_SINGLE], GROUP_ID)

    def test_group_row_releases_each_titled_slot_and_page(self):
        released = {(d, t) for eid, d, t in self.replay.deleted_occurrences if eid == GROUP_ID}
        expected = {(str(shifted(d)), t) for l in TITLED.values() for d, t in l['occurrences']}
        self.assertEqual(released, expected)
        released_pages = {merger.normalize_url_for_identity(u)
                          for eid, u in self.replay.deleted_urls if eid == GROUP_ID}
        self.assertEqual(released_pages,
                         {merger.normalize_url_for_identity(l['url']) for l in TITLED.values()})
        # Nothing else left the group row, and nothing left any other row.
        self.assertEqual({eid for eid, *_ in self.replay.deleted_occurrences}, {GROUP_ID})
        self.assertTrue(self.replay.occ[GROUP_ID])


LINEUP_A = 'Comedy Night: Ana Diaz, Bo Lee, & More!'
LINEUP_B = 'Comedy Night: Cy Young, Di Fox, & More!'


class GroupedSlotUnitTests(unittest.TestCase):

    def test_subtitle(self):
        sub = merger.grouped_slot_subtitle
        self.assertEqual(sub('The Stand Presents: Erica Nicole Clark, Max Manticof, & More!',
                             'The Stand Present'),
                         'Erica Nicole Clark, Max Manticof, & More!')
        self.assertEqual(sub('Signature (Mat/Tower/Reformer): Piper O.',
                             'Signature (Mat/Tower/Reformer)'), 'Piper O.')
        self.assertEqual(sub('Jazz Night - The Joe Doe Trio', 'Jazz Night'), 'The Joe Doe Trio')
        for name, generic in [
            ('The Stand Presents', 'The Stand Presents'),          # same title
            ('Jazz Jam Session - 10:00pm', 'Jazz Jam Session'),     # clock label
            ('Storytime: Afternoon Session', 'Storytime'),          # session label
            ('Other Bodies - Opening Night', 'Other Bodies'),       # performance label
            ('Member Mornings: Art of Manga', 'Manga Mornings'),    # another head
            ('Free Member Mornings: Art of Manga', 'Member Mornings: Art of Manga'),
            ('The Stand Presents: Erica Clark', 'The Stand Presents: Max Manticof'),
        ]:
            with self.subTest(name=name):
                self.assertIsNone(sub(name, generic))

    def test_veto_titled_slot(self):
        pages = {'x.com/show/1': {('2026-11-13', '7pm')}, 'x.com/show/2': {('2026-11-13', '9pm')}}
        veto = merger.grouped_slot_veto
        titled = LINEUP_A
        self.assertEqual(veto(titled, 'x.com/show/1', 'Comedy Night', pages, ()), 'titled-slot')
        # A page the group does not list, an untitled listing, no group.
        self.assertIsNone(veto(titled, 'x.com/show/9', 'Comedy Night', pages, ()))
        self.assertIsNone(veto('Comedy Night', 'x.com/show/1', 'Comedy Night', pages, ()))
        self.assertIsNone(veto(titled, 'x.com/show/1', 'Comedy Night', {}, ()))
        # Only a lineup: a host, tagline, branch, topic or placeholder subtitle
        # is one program under two titles (2026-11-12 impact scan).
        for name in ('Comedy Night - Hosted by Robert Punchur', 'Comedy Night: Williamsburg',
                     'Comedy Night: TBD', 'Comedy Night: a weekly writing meet up',
                     'Comedy Night: Create, Explore, Express!',  # Saturday Arts Lab w2439
                     'Comedy Night: Bastard out of Carolina by Dorothy Allison'):
            with self.subTest(name=name):
                self.assertIsNone(veto(name, 'x.com/show/1', 'Comedy Night', pages, ()))

    def test_veto_lineup_sibling(self):
        veto = merger.grouped_slot_veto
        a = 'The Stand Present: Jourdain Fisher, Olivia Carter, Josh Ocean Thomas, & More!'
        b = 'The Stand Presents: Josh Ocean Thomas, Olivia Carter, Sherrod Small, & More!'
        night = {('2026-11-14', '9pm')}
        # 14170 Main room 10pm vs 14169 Upstairs 9pm (the room is read lazily).
        self.assertEqual(veto(b, 'x.com/show/14170', a, {}, {'x.com/show/14169'},
                              incoming_slots={('2026-11-14', '10pm')}, candidate_slots=night,
                              incoming_room='Main room', candidate_room=lambda: 'Upstairs'),
                         'lineup-sibling')
        # Without two different known rooms the two lineups may be one bill's
        # early and late show (Stand West 314214: the 7pm and 9pm titles name
        # different top three comics, both pages list the same four).
        early = 'The Stand West Presents: Jamie Wolf, Jourdain Fisher, Adrienne Iapalucci, & More!'
        late = 'The Stand West Presents: Jourdain Fisher, Adrienne Iapalucci, Nataly Aukar, & More!'
        for rooms in [(None, None), ('Main room', None), ('Upstairs', 'Upstairs'),
                      ('Upstairs', 'Upstairs / Main room')]:
            with self.subTest(rooms=rooms):
                self.assertIsNone(veto(b, 'x.com/show/14170', a, {}, {'x.com/show/14169'},
                                       incoming_slots={('2026-11-14', '10pm')},
                                       candidate_slots=night, incoming_room=rooms[0],
                                       candidate_room=rooms[1]))
                self.assertIsNone(veto(late, 'x.com/show/14266', early, {}, {'x.com/show/14265'},
                                       incoming_slots={('2026-11-28', '9pm')},
                                       candidate_slots={('2026-11-28', '7pm')},
                                       incoming_room=rooms[0], candidate_room=rooms[1]))
        for url_key, held, slots in [
            ('x.com/show/14169', {'x.com/show/14169'}, {('2026-11-14', '10pm')}),  # same page
            ('x.com/show/14170', {'x.com/show/14169'}, {('2026-11-14', '9:00 PM')}),  # same slot
            ('x.com/show/14170', {'x.com/show/14169'}, {('2026-11-21', '10pm')}),  # another night
            ('x.com/show/14170', {'ra.co/events/1'}, {('2026-11-14', '10pm')}),  # another site
        ]:
            with self.subTest(url_key=url_key, held=held, slots=slots):
                self.assertIsNone(veto(b, url_key, a, {}, held, incoming_slots=slots,
                                       candidate_slots=night))
        # The same bill re-ordered (Stand West 314204: an early and a late show
        # of one lineup) or extended ("98dots" / "Jek b2b 98dots") stays one row.
        for other in ('The Stand Presents: Olivia Carter, Josh Ocean Thomas, Jourdain Fisher, '
                      '& More!',
                      'The Stand Presents: Jourdain Fisher, Olivia Carter, Jek b2b Josh Ocean '
                      'Thomas, & More!'):
            with self.subTest(other=other):
                self.assertIsNone(veto(other, 'x.com/show/14170', a, {}, {'x.com/show/14169'},
                                       incoming_slots={('2026-11-14', '10pm')},
                                       candidate_slots=night))
        # A weekly page's tagline that reads like a list is not a lineup sibling
        # on another date (Glizzy Sundays, w4462).
        self.assertIsNone(veto('Glizzy Sundays NYC Bar - Hotdogs & Happy Hour & DJ',
                               'x.com/e/2', 'Glizzy Sundays NYC Bar - Free Hotdogs & Happy Hour & DJ',
                               {}, {'x.com/e/1'}, incoming_slots={('2026-11-22', '4pm')},
                               candidate_slots={('2026-11-15', '4pm')}))

    def test_release_plan(self):
        plan = merger.plan_grouped_slot_release
        pages = {'p1': {('2026-11-13', '7pm')}, 'p2': {('2026-11-13', '9pm')},
                 'p3': {('2026-11-14', '7pm')}, 'p4': {('2026-11-14', '7pm')}}
        self.assertEqual(plan('p1', {'2026-11-13'}, pages), ({('2026-11-13', '7pm')}, True))
        # Another page lists the same slot (two rooms at 7pm): the slot stays.
        self.assertEqual(plan('p3', {'2026-11-14'}, pages), (set(), False))
        # The titled listing runs on another date: nothing to release.
        self.assertEqual(plan('p1', {'2026-11-20'}, pages), (set(), False))
        # Clock spellings compare normalized.
        self.assertEqual(plan('p1', {'2026-11-13'}, {'p1': {('2026-11-13', '7:00 PM')}}),
                         ({('2026-11-13', '7pm')}, True))


class GroupedSlotMergeShapes(unittest.TestCase):
    """Small synthetic shapes around the replay."""

    def group(self, pages, eid=500, name='Comedy Night', extra_sources=()):
        sessions = {STAND + p: [[d, t, '', '']] for p, d, t in pages}
        return {'id': eid, 'name': name, 'slots': [[d, t] for _p, d, t in pages],
                'urls': [STAND + p for p, *_ in pages],
                'sources': [{'raw_data': {'urls': list(sessions), 'url_sessions': sessions}},
                            *extra_sources]}

    def listing(self, ce_id, name, page, day, clock, raw=None):
        return {'id': ce_id, 'name': name, 'url': STAND + page,
                'occurrences': [[day, clock]],
                'raw_data': raw or {'urls': [STAND + page]}}

    def test_single_slot_retitle_still_merges(self):
        # A one-show row retitled with its lineup is the same record.
        row = {'id': 600, 'name': 'Comedy Night', 'slots': [['2026-11-13', '7pm']],
               'urls': [STAND + '1'], 'sources': [{'raw_data': {'urls': [STAND + '1']}}]}
        links, _ = Replay([self.listing(1, LINEUP_A, '1',
                                        '2026-11-13', '7pm')],
                          [row]).run()
        self.assertEqual(links, {1: 600})

    def test_page_outside_the_group_still_merges(self):
        # The group never listed this page, so its sources say nothing about it.
        group = self.group([('1', '2026-11-13', '7pm'), ('2', '2026-11-13', '9pm')])
        replay = Replay([self.listing(1, LINEUP_A, '9',
                                      '2026-11-13', '7pm')], [group])
        links, _ = replay.run()
        self.assertEqual(links, {1: 500})
        self.assertEqual(replay.deleted_occurrences, [])

    def test_session_label_stays_on_the_group(self):
        for title in ('Comedy Night - 10:00pm', 'Comedy Night: Sensory-Friendly'):
            with self.subTest(title=title):
                group = self.group([('1', '2026-11-13', '7pm'), ('2', '2026-11-13', '9pm')])
                replay = Replay([self.listing(1, title, '1', '2026-11-13', '7pm')], [group])
                links, _ = replay.run()
                self.assertEqual(links, {1: 500})
                self.assertEqual(replay.deleted_occurrences, [])

    def test_existing_titled_row_takes_the_listing(self):
        group = self.group([('1', '2026-11-13', '7pm'), ('2', '2026-11-13', '9pm')])
        titled = {'id': 700, 'name': LINEUP_A,
                  'slots': [['2026-11-13', '7pm']], 'urls': [STAND + '1'], 'sources': []}
        replay = Replay([self.listing(1, LINEUP_A, '1',
                                      '2026-11-13', '7pm')],
                        [group, titled])
        links, _ = replay.run()
        self.assertEqual(links, {1: 700})
        self.assertEqual(replay.deleted_occurrences,
                         [(500, str(shifted('2026-11-13')), '7pm')])

    def test_last_slot_is_never_released(self):
        # Every slot of the group got a title: the row keeps its last date for
        # archival to judge, rather than being emptied by the merge.
        group = self.group([('1', '2026-11-13', '7pm'), ('2', '2026-11-13', '9pm')])
        replay = Replay([self.listing(1, LINEUP_A, '1', '2026-11-13', '7pm'),
                         self.listing(2, LINEUP_B, '2', '2026-11-13', '9pm')], [group])
        links, _ = replay.run()
        self.assertEqual(links, {1: f'NEW:{LINEUP_A}', 2: f'NEW:{LINEUP_B}'})
        self.assertEqual(len(replay.occ[500]), 1)

    def test_host_subtitle_stays_on_the_group(self):
        # "The Gong Show - Hosted by …" on a per-date group is the same show.
        group = self.group([('1', '2026-11-13', '7pm'), ('2', '2026-11-20', '7pm')])
        replay = Replay([self.listing(1, 'Comedy Night - Hosted by Robert Punchur', '1',
                                      '2026-11-13', '7pm')], [group])
        links, _ = replay.run()
        self.assertEqual(links, {1: 500})
        self.assertEqual(replay.deleted_occurrences, [])

if __name__ == '__main__':
    unittest.main()
