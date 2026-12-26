"""BL75: a dormant catalog row must not take a section's own listing by bare name.

Clay Space w5293 publishes each course twice: the studio's semester catalog
(clayspacebk.com, undated after its semester span lapsed: 240669-240674) and
one Sawyer activity-set page per weekly section (274511-274526, each holding
its own `/schedules/activity-set/<id>` URL). A human ruled every catalog row
and its section rows distinct (dedupe_dismissed_pairs 54440-54455).

Twice (10-25, 11-02) an extraction titled a section with the bare course name
("Handbuilding Tableware" instead of "Handbuilding Tableware (Tuesdays
6:30pm-9:30pm)"). The dismissed-pair veto then read the catalog row's two
September sources ("Handbuilding Tableware" at the studio) as the listing's
home, skipped the section row that holds the listing's own page, and the
dormant handoff un-archived the catalog row with the section's dates and URL
(11-02: 240669, 240671, 240673; fixed by hand both times).

`_dismissed_home_veto` now keeps a candidate that holds the dated listing's
event-specific page when every home it would hand the listing to is dormant
and none of the home's evidence carries that page
(`permalink_holder_keeps_listing`). Pure tests plus whole merges over a fake
cursor (`test_bl72_url_venue_move` pattern). No database.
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

CLAY = 5293
STUDIO = 10495
CATALOG, SECTION, OTHER_SECTION = 240673, 274518, 274517
SAWYER = 'https://www.hisawyer.com/clay-space-llc/schedules/activity-set/'
SECTION_URL = SAWYER + '1974654'
OTHER_URL = SAWYER + '1974643'
SECTION_KEY = merger.normalize_url_for_identity(SECTION_URL)
CATALOG_PAGE = 'https://www.clayspacebk.com/semester-classes'
REGISTER_PAGE = 'https://www.clayspacebk.com/adult-class-register'
COURSE = 'Handbuilding Tableware'
SECTION_NAME = 'Handbuilding Tableware (Tuesdays 6:30pm-9:30pm)'
NORM = merger.normalize_name_for_dedup(COURSE)

# Catalog row's September sources: bare course name, the studio, listing pages.
CATALOG_SOURCES = [(merger.normalize_url_for_identity(CATALOG_PAGE), NORM, STUDIO),
                   (merger.normalize_url_for_identity(REGISTER_PAGE), NORM, STUDIO)]
SECTION_SOURCES = [(SECTION_KEY, merger.normalize_name_for_dedup(SECTION_NAME), STUDIO)]


def keeps(candidate_id=SECTION, homes=(CATALOG,), url_key=SECTION_KEY,
          candidate_keys=frozenset({SECTION_KEY}), sources=None, dormant=(CATALOG,)):
    group = sources if sources is not None else {CATALOG: CATALOG_SOURCES,
                                                 SECTION: SECTION_SOURCES}
    return merger.permalink_holder_keeps_listing(
        candidate_id, homes, url_key, candidate_keys, group,
        is_dormant=lambda eid: eid in dormant)


class PermalinkHolderTests(unittest.TestCase):

    def test_section_holding_the_page_keeps_it_from_a_dormant_catalog_row(self):
        self.assertTrue(keeps())

    def test_candidate_without_the_page_is_still_vetoed(self):
        # A sibling section (Tuesday Center & Throw) matched by name does not
        # hold this listing's page: the ordinary veto applies.
        self.assertFalse(keeps(candidate_id=OTHER_SECTION,
                               candidate_keys=frozenset({merger.normalize_url_for_identity(
                                   OTHER_URL)})))

    def test_live_home_keeps_the_ordinary_veto(self):
        # A home in the dedup window is a live listing a human placed; the
        # name-bound identity still decides (unchanged behaviour).
        self.assertFalse(keeps(dormant=()))

    def test_home_whose_own_source_carried_the_page_keeps_the_veto(self):
        sources = {CATALOG: CATALOG_SOURCES + [(SECTION_KEY, NORM, STUDIO)],
                   SECTION: SECTION_SOURCES}
        self.assertFalse(keeps(sources=sources))

    def test_listing_or_missing_url_key_never_counts(self):
        self.assertFalse(keeps(url_key=''))

    def test_one_live_home_among_dormant_ones_keeps_the_veto(self):
        self.assertFalse(keeps(homes=(CATALOG, 240669), dormant=(CATALOG,)))


class DismissedHomeVetoTests(unittest.TestCase):
    """The pure veto still names the catalog row as the home; the merge's
    closure is where the permalink holder is spared (see below)."""

    def test_name_bound_identity_names_the_catalog_row(self):
        verdict = merger._dismissed_home_veto(
            SECTION, {CATALOG}, {CATALOG: CATALOG_SOURCES, SECTION: SECTION_SOURCES},
            SECTION_KEY, NORM, STUDIO, lambda eid: SECTION_NAME if eid == SECTION else COURSE)
        self.assertEqual(verdict, (CATALOG,))


def run_merge(*, ce_name=COURSE, ce_url=SECTION_URL, catalog_dormant=True,
              section_urls=((SECTION, SECTION_URL),), raw_data=None):
    """One Clay Space capture listing a Tuesday section under its bare course name."""
    today = date.today()
    tuesdays = [today + timedelta(days=7 * k + ((1 - today.weekday()) % 7 or 7))
                for k in range(3)]
    ce = 1704998
    cursor = MagicMock(lastrowid=900001)
    events = {SECTION: SECTION_NAME, CATALOG: COURSE}

    def execute(query, params=None):
        rows, one = [], None
        if 'SELECT ce.id, ce.name' in query:
            rows = [(ce, ce_name, COURSE, 'A 12-week class.', '🏺', 'Clay Space Ceramic Center',
                     None, STUDIO, ce_url, CLAY, 40.68, -73.98, 138342)]
        elif 'SELECT DISTINCT e.id, e.name, e.location_id' in query:
            rows = [(SECTION, SECTION_NAME, STUDIO, 40.68, -73.98,
                     'Clay Space Ceramic Center', CLAY, 0)]
            if not catalog_dormant:
                rows.append((CATALOG, COURSE, STUDIO, 40.68, -73.98,
                             'Clay Space Ceramic Center', CLAY, 0))
        elif 'SELECT event_id, start_date, start_time, end_date' in query:
            rows = [(SECTION, d, '6:30pm', None) for d in tuesdays]
            if not catalog_dormant:
                rows += [(CATALOG, d, '6:30pm', None) for d in tuesdays]
        elif 'SELECT eu.event_id, eu.url, e.name' in query:
            rows = [(eid, url, events[eid], CLAY, STUDIO, 0) for eid, url in section_urls]
        elif 'SELECT event_id_a, event_id_b FROM dedupe_dismissed_pairs' in query:
            rows = [(CATALOG, SECTION)]
        elif 'SELECT es.event_id, ce.url, ce.name, ce.location_id FROM event_sources' in query:
            rows = [(CATALOG, CATALOG_PAGE, COURSE, STUDIO), (CATALOG, REGISTER_PAGE, COURSE, STUDIO),
                    (SECTION, SECTION_URL, SECTION_NAME, STUDIO)]
        elif 'SELECT crawl_result_id, id, name FROM crawl_events' in query:
            rows = [(138342, ce, ce_name)]
        elif 'SELECT ce.crawl_result_id, ce.id, ce.name, ce.url, es.event_id' in query:
            rows = [(138342, ce, ce_name, ce_url, None)]
        elif 'SELECT website_id, location_id FROM website_locations' in query:
            rows = [(CLAY, STUDIO)]
        elif 'SELECT website_id, url FROM website_urls' in query:
            rows = [(CLAY, CATALOG_PAGE), (CLAY, REGISTER_PAGE)]
        elif 'SELECT id, name FROM websites' in query:
            rows = [(CLAY, 'Clay Space')]
        elif 'SELECT id, name, emoji, lat, lng FROM locations' in query:
            rows = [(STUDIO, 'Clay Space Ceramic Center', '🏺', 40.68, -73.98)]
        elif 'FROM crawl_event_occurrences' in query:
            rows = [(ce, d, '6:30pm', None, '9:30pm', 0) for d in tuesdays]
        elif 'raw_data' in query and 'crawl_events' in query:
            rows = [(ce, json.dumps(raw_data))] if raw_data is not None else []
        elif 'SELECT e.suppressed, e.location_id' in query:
            one = (0, STUDIO, 0)  # the dormant catalog row: visible, at the studio
        elif 'SELECT archived FROM events' in query:
            one = (0,)
        elif 'SELECT 1 FROM event_sources es' in query:
            one = None
        elif 'SELECT location_id FROM events WHERE id' in query:
            one = (STUDIO,)
        elif 'SELECT location_name, location_id FROM events WHERE id' in query:
            one = ('Clay Space Ceramic Center', STUDIO)
        elif 'SELECT name FROM events WHERE id' in query:
            one = (events.get(params[0], ''),)
        elif 'SELECT description, emoji, name, short_name, event_type' in query:
            one = ('A 12-week class.', '🏺', events.get(params[0], ''), COURSE, 'Class')
        cursor.fetchall.return_value = rows
        cursor.fetchone.return_value = one

    cursor.execute.side_effect = execute
    out = io.StringIO()
    with ExitStack() as stack:
        stack.enter_context(redirect_stdout(out))
        stack.enter_context(patch.object(merger, 'EditLogger', None))
        stack.enter_context(patch.object(merger.reviewed_event_identity, 'load_index', return_value={}))
        stack.enter_context(patch.object(merger.venue_overrides, 'load_rules', return_value=[]))
        stack.enter_context(patch.object(merger, 'get_active_date_window',
                                         return_value=(today, today + timedelta(days=90))))
        database = stack.enter_context(patch.object(merger, 'db'))
        database.build_tag_ancestor_map.return_value = ({}, set())
        database.archive_dead_source_events.return_value = (0, [])
        database.prune_superseded_dates.return_value = (0, [])
        database.prune_superseded_times.return_value = (0, [])
        database.archive_sourceless_events.return_value = (0, [])
        for helper in ('_merge_occurrences_into_event', '_merge_grouped_event_urls',
                       'refresh_source_metadata', 'refresh_source_session_details'):
            stack.enter_context(patch.object(merger, helper))
        merger.merge_crawl_events(cursor, MagicMock(), website_ids=[CLAY])
    calls = cursor.execute.call_args_list
    return dict(
        links=[c.args[1] for c in calls if 'INSERT IGNORE INTO event_sources' in c.args[0]],
        unarchived=[c.args[1] for c in calls
                    if c.args[0].startswith('UPDATE events SET archived = FALSE')],
        created=any('INSERT INTO events (' in c.args[0] for c in calls),
        log=out.getvalue())


class ClaySpaceMergeTests(unittest.TestCase):

    def test_bare_named_section_listing_stays_on_its_section_row(self):
        result = run_merge()
        self.assertEqual(result['links'], [(SECTION, 1704998)], result['log'])
        self.assertFalse(result['created'])
        self.assertNotIn(f'Dismissed-pair handoff: source 1704998 ({COURSE}) -> {CATALOG}',
                         result['log'])
        self.assertIn(f'BL75 permalink holder: source 1704998 ({COURSE}) stays on {SECTION}',
                      result['log'])

    def test_listing_without_the_sections_page_still_goes_to_the_catalog_row(self):
        # The catalog's own page (a listing URL): the name identity rules as before.
        result = run_merge(ce_url=CATALOG_PAGE)
        self.assertNotIn('BL75 permalink holder', result['log'])
        self.assertNotIn((SECTION, 1704998), result['links'])

    def test_live_catalog_row_is_out_of_scope(self):
        # A catalog row in the dedup window with these dates is an exact-name
        # match the name tiers make before any veto; BL75 does not change it.
        result = run_merge(catalog_dormant=False)
        self.assertNotIn('BL75 permalink holder', result['log'])
        self.assertEqual(result['links'], [(CATALOG, 1704998)])

    def test_section_row_without_its_page_is_vetoed_as_before(self):
        # The section row holds no event URL: the dormant catalog row takes it.
        result = run_merge(section_urls=())
        self.assertNotIn('BL75 permalink holder', result['log'])
        self.assertIn(f'Dismissed-pair handoff: source 1704998 ({COURSE}) -> {CATALOG}',
                      result['log'])


# ── Fused-sections harness (cr 138342 / ce 1704995) ──
FUSED_CATALOG = 240669
SAW = SAWYER
_today = date.today()
def wk(wd):  # next 4 dates on weekday wd
    first = _today + timedelta(days=(wd - _today.weekday()) % 7 or 7)
    return [first + timedelta(days=7 * k) for k in range(4)]
SECTIONS = {  # id: (name, page, weekday, time)
    274511: ('Center & Throw (Sundays 10am-1pm)', '1974642', 6, '10am'),
    274515: ('Center & Throw (Mondays 6:30pm-9:30pm)', '1974641', 0, '6:30pm'),
    274517: ('Center & Throw (Tuesdays 6:30pm-9:30pm)', '1974643', 1, '6:30pm'),
    274522: ('Center & Throw (Thursdays 6:30pm-9:30pm)', '1974640', 3, '6:30pm'),
    274525: ('Center & Throw (Saturdays 10am-1pm)', '1974655', 5, '10am'),
    274526: ('Center & Throw (Saturdays 2pm-5pm)', '1974651', 5, '2pm'),
}
FUSED_CE, CR = 1704995, 138342
ce_url = SAW + '1974642'
occs = [(d, t) for _n, _p, wd, t in SECTIONS.values() for d in wk(wd)]
raw = {'url_sessions': {SAW + p: [[str(d), t] for d in wk(wd)] for _n, p, wd, t in SECTIONS.values()}}

def run_fused_merge(guard=True):
    cursor = MagicMock(lastrowid=900001)
    names = {eid: v[0] for eid, v in SECTIONS.items()}; names[FUSED_CATALOG] = 'Center & Throw'
    def execute(q, params=None):
        rows, one = [], None
        if 'SELECT ce.id, ce.name' in q:
            rows = [(FUSED_CE, 'Center & Throw', 'Center & Throw', 'x', '🏺', 'Clay Space Ceramic Center',
                     None, STUDIO, ce_url, CLAY, 40.68, -73.98, CR)]
        elif 'SELECT DISTINCT e.id, e.name, e.location_id' in q:
            rows = [(eid, v[0], STUDIO, 40.68, -73.98, 'Clay Space Ceramic Center', CLAY, 0)
                    for eid, v in SECTIONS.items()]
        elif 'SELECT event_id, start_date, start_time, end_date' in q:
            rows = [(eid, d, v[3], None) for eid, v in SECTIONS.items() for d in wk(v[2])]
        elif 'SELECT eu.event_id, eu.url, e.name' in q:
            rows = [(eid, SAW + v[1], v[0], CLAY, STUDIO, 0) for eid, v in SECTIONS.items()]
        elif 'FROM event_urls eu JOIN events e' in q:   # DISMISSED_SESSION_OWNERS_SQL
            rows = [(eid, SAW + v[1]) for eid, v in SECTIONS.items() if eid in params]
        elif 'SELECT DISTINCT event_id, start_date FROM event_occurrences' in q:
            rows = [(eid, d) for eid, v in SECTIONS.items() if eid in params for d in wk(v[2])]
        elif 'FROM dedupe_dismissed_pairs' in q:
            rows = [(FUSED_CATALOG, eid) for eid in SECTIONS]
        elif 'SELECT es.event_id, ce.url, ce.name, ce.location_id FROM event_sources' in q:
            rows = [(FUSED_CATALOG, 'https://www.clayspacebk.com/semester-classes', 'Center & Throw', STUDIO),
                    (FUSED_CATALOG, 'https://www.clayspacebk.com/adult-class-register', 'Center & Throw', STUDIO)]
            rows += [(eid, SAW + v[1], v[0], STUDIO) for eid, v in SECTIONS.items()]
            rows = [r for r in rows if r[0] in params[1:]]
        elif 'SELECT crawl_result_id, id, name FROM crawl_events' in q:
            rows = [(CR, FUSED_CE, 'Center & Throw')]
        elif 'SELECT ce.crawl_result_id, ce.id, ce.name, ce.url, es.event_id' in q:
            rows = [(CR, FUSED_CE, 'Center & Throw', ce_url, None)]
        elif 'SELECT website_id, location_id FROM website_locations' in q:
            rows = [(CLAY, STUDIO)]
        elif 'SELECT website_id, url FROM website_urls' in q:
            rows = [(CLAY, 'https://www.clayspacebk.com/semester-classes'),
                    (CLAY, 'https://www.clayspacebk.com/adult-class-register')]
        elif 'SELECT id, name FROM websites' in q:
            rows = [(CLAY, 'Clay Space')]
        elif 'SELECT id, name, emoji, lat, lng FROM locations' in q:
            rows = [(STUDIO, 'Clay Space Ceramic Center', '🏺', 40.68, -73.98)]
        elif 'FROM crawl_event_occurrences' in q:
            rows = [(FUSED_CE, d, t, None, None, i) for i, (d, t) in enumerate(occs)]
        elif 'SELECT id, raw_data FROM crawl_events' in q:
            rows = [(FUSED_CE, json.dumps(raw))]
        elif 'SELECT e.suppressed, e.location_id' in q:
            one = (0, STUDIO, 0)
        elif 'SELECT archived FROM events' in q:
            one = (0,)
        elif 'SELECT location_id FROM events WHERE id' in q:
            one = (STUDIO,)
        elif 'SELECT location_name, location_id FROM events WHERE id' in q:
            one = ('Clay Space Ceramic Center', STUDIO)
        elif 'SELECT name FROM events WHERE id' in q:
            one = (names.get(params[0], ''),)
        elif 'SELECT description, emoji, name, short_name, event_type' in q:
            one = ('x', '🏺', names.get(params[0], ''), 'Center & Throw', 'Class')
        cursor.fetchall.return_value = rows
        cursor.fetchone.return_value = one
    cursor.execute.side_effect = execute
    out = io.StringIO()
    merged = {}
    def fake_merge_occ(cur, eid, occ_list, crawl_event_id=None):
        merged.setdefault(eid, []).extend(occ_list)
    with ExitStack() as st:
        st.enter_context(redirect_stdout(out))
        st.enter_context(patch.object(merger, 'EditLogger', None))
        st.enter_context(patch.object(merger.reviewed_event_identity, 'load_index', return_value={}))
        st.enter_context(patch.object(merger.venue_overrides, 'load_rules', return_value=[]))
        st.enter_context(patch.object(merger, 'get_active_date_window', return_value=(_today, _today + timedelta(days=90))))
        db = st.enter_context(patch.object(merger, 'db'))
        db.build_tag_ancestor_map.return_value = ({}, set())
        for f in ('archive_dead_source_events', 'prune_superseded_dates', 'prune_superseded_times', 'archive_sourceless_events'):
            getattr(db, f).return_value = (0, [])
        st.enter_context(patch.object(merger, '_merge_occurrences_into_event', side_effect=fake_merge_occ))
        # The stored schedule is not modelled: the indexes keep their seeded dates.
        st.enter_context(patch.object(merger.MergeIndex, 'refresh_occurrences'))
        for h in ('_merge_grouped_event_urls', 'refresh_source_metadata', 'refresh_source_session_details'):
            st.enter_context(patch.object(merger, h))
        if not guard:
            st.enter_context(patch.object(merger, 'permalink_holder_keeps_listing', return_value=False))
        merger.merge_crawl_events(cursor, MagicMock(), website_ids=[CLAY])
    links = [c.args[1] for c in cursor.execute.call_args_list if 'INSERT IGNORE INTO event_sources' in c.args[0]]
    return links, {e: sorted(v) for e, v in merged.items()}, out.getvalue()


class FusedSectionsMergeTests(unittest.TestCase):
    """cr 138342's fused 'Center & Throw': one activity-set URL (the Sunday
    section's), six sections' dates, `url_sessions` per page. Before BL75 the
    veto skipped every section for the dormant catalog row 240669, which kept
    the two Saturday sections' dates (same day, 10am and 2pm)."""

    def test_each_section_gets_its_own_dates_and_the_catalog_row_none(self):
        links, dates, log = run_fused_merge()
        self.assertNotIn(FUSED_CATALOG, dates, log)
        self.assertNotIn((FUSED_CATALOG, FUSED_CE), links)
        self.assertEqual(sorted(e for e, _ce in links), sorted(SECTIONS))
        for eid, (_name, _page, weekday, clock) in SECTIONS.items():
            with self.subTest(section=eid):
                self.assertEqual([o[:2] for o in dates[eid]],
                                 sorted((d, clock) for d in wk(weekday)))

    def test_without_the_guard_the_catalog_row_takes_the_saturdays(self):
        links, dates, _log = run_fused_merge(guard=False)
        self.assertIn((FUSED_CATALOG, FUSED_CE), links)
        self.assertEqual(len(dates[FUSED_CATALOG]), 8)


class SlotRoutingTests(unittest.TestCase):

    def test_same_day_sections_split_by_start_time(self):
        a, b = SAWYER + '1974655', SAWYER + '1974651'
        ka, kb = (merger.normalize_url_for_identity(u) for u in (a, b))
        slots = merger.source_url_slots(
            {'url_sessions': {a: [['2026-11-07', '10am']], b: [['2026-11-07', '2pm']]}},
            lambda key: False)
        self.assertEqual(slots, {ka: {('2026-11-07', '10am')}, kb: {('2026-11-07', '2pm')}})
        routed = merger.route_sessions_by_slot(274511, slots, {ka: {274525}, kb: {274526}})
        self.assertEqual(routed, {('2026-11-07', '10am'): 274525,
                                  ('2026-11-07', '2pm'): 274526})

    def test_slot_listed_by_two_pages_or_owned_by_the_target_stays(self):
        ka, kb = 'x.com/a/1', 'x.com/a/2'
        slots = {ka: {('2026-11-07', '10am')}, kb: {('2026-11-07', '10am'), ('2026-11-08', '1pm')}}
        self.assertEqual(merger.route_sessions_by_slot(1, slots, {ka: {2}, kb: {1}}), {})


if __name__ == '__main__':
    unittest.main()
