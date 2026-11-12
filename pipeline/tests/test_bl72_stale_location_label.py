"""BL72 (b): a stale location label a source wrote at a venue the event has left.

`resolve_stale_location_name` never rewrote a label any source had written, so
a Middle Country PL w6058 program re-pinned to Selden 12083 kept "Middle
Country Public Library Centereach" because its first source resolved to
Centereach 12082 (64 rows by hand on 2026-10-17). Condition 1: the label's
writers are set aside when every one resolved to another venue and some source
resolved to the pin. Condition 2 (newest evidence wins, else
LOCNAME-PIN-DISPUTE) was measured on 2026-11-05 and not adopted; the SVA tests
pin that recency is not consulted. Pure tests plus one whole merge over a fake
cursor. No database.
"""
import io
import sys
import unittest
from contextlib import ExitStack, redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import merger

CENTEREACH, SELDEN = 12082, 12083
SVA, SVA_FLATIRON = 2050, 2452
CIAO, MURRAY = 2184, 11581
LOCATIONS = {
    CENTEREACH: 'Middle Country Public Library Centereach',
    SELDEN: 'Middle Country Public Library Selden',
    SVA: 'School of Visual Arts', SVA_FLATIRON: 'SVA Flatiron Gallery',
    CIAO: 'Ciao Evento', MURRAY: '75 Murray',
}


def resolve(stored, pin, sources):
    return merger.resolve_stale_location_name(stored, pin, LOCATIONS, None, None,
                                              sources=sources)


class ConditionOneTests(unittest.TestCase):

    def test_mcpl_selden_row_drops_the_centereach_label(self):
        # The 10-17 shape: the first source resolved to Centereach and wrote
        # its canonical name; later sources resolve to Selden.
        self.assertEqual(resolve(LOCATIONS[CENTEREACH], SELDEN,
                                 [(CENTEREACH, LOCATIONS[CENTEREACH]),
                                  (SELDEN, LOCATIONS[SELDEN])]),
                         LOCATIONS[SELDEN])

    def test_mcpl_label_written_at_selden_stands(self):
        # A source AT the pin wrote the label: it is that source's string.
        self.assertIsNone(resolve(LOCATIONS[CENTEREACH], SELDEN,
                                  [(SELDEN, LOCATIONS[CENTEREACH]),
                                   (SELDEN, LOCATIONS[SELDEN])]))

    def test_ciao_evento_pin_no_source_supports_keeps_its_label(self):
        # 280213: every source resolved to Ciao Evento 2184; the 75 Murray pin
        # is the suspect, not the label (dropped by Condition 1 on 10-23).
        self.assertIsNone(resolve('Ciao Evento', MURRAY,
                                  [(CIAO, 'Ciao Evento'), (CIAO, 'Ciao Evento')]))

    def test_ciao_evento_with_a_source_at_the_pin_follows_it(self):
        # 262862: the 10-17 capture resolved one listing to 75 Murray.
        self.assertEqual(resolve('Ciao Evento', MURRAY,
                                 [(CIAO, 'Ciao Evento'), (MURRAY, '75 Murray St')]),
                         '75 Murray')

    def test_sva_label_follows_the_pin_its_newer_sources_resolved_to(self):
        # 261923 / 261930: 09-21 source at SVA Flatiron Gallery; 10-14 and
        # 10-30 sources at School of Visual Arts.
        sources = [(SVA_FLATIRON, 'SVA Flatiron Gallery'), (SVA, 'School of Visual Arts'),
                   (SVA, 'School of Visual Arts')]
        self.assertEqual(resolve('SVA Flatiron Gallery', SVA, sources),
                         'School of Visual Arts')

    def test_sva_with_the_newer_source_at_the_gallery_is_not_a_dispute(self):
        # Condition 2 was measured and not adopted: source order (recency)
        # does not change the verdict, and nothing is logged as a dispute.
        sources = [(SVA, 'School of Visual Arts'), (SVA_FLATIRON, 'SVA Flatiron Gallery')]
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(resolve('SVA Flatiron Gallery', SVA, sources),
                             'School of Visual Arts')
            self.assertEqual(resolve('SVA Flatiron Gallery', SVA, sources[::-1]),
                             'School of Visual Arts')
        self.assertNotIn('LOCNAME-PIN-DISPUTE', out.getvalue())

    def test_unmapped_writer_keeps_the_label(self):
        # A writer with no venue may describe exactly where the event is.
        self.assertIsNone(resolve('SVA Flatiron Gallery', SVA,
                                  [(None, 'SVA Flatiron Gallery'),
                                   (SVA_FLATIRON, 'SVA Flatiron Gallery'),
                                   (SVA, 'School of Visual Arts')]))

    def test_label_matching_no_source_venue_is_never_ours(self):
        # Rule 2 still applies after the writers are set aside.
        self.assertIsNone(resolve('Ciao Evento', SELDEN,
                                  [(CENTEREACH, 'Ciao Evento'), (SELDEN, 'Selden')]))

    def test_no_writer_is_the_original_rule(self):
        self.assertEqual(resolve(LOCATIONS[CENTEREACH], SELDEN,
                                 [(CENTEREACH, 'Centereach'), (SELDEN, 'Selden')]),
                         LOCATIONS[SELDEN])

    def test_legacy_list_form_still_refuses_any_writer(self):
        self.assertIsNone(merger.resolve_stale_location_name(
            LOCATIONS[CENTEREACH], SELDEN, LOCATIONS, [CENTEREACH, SELDEN],
            [LOCATIONS[CENTEREACH], LOCATIONS[SELDEN]]))


MCPL = 6058
URL = 'https://mcplibrary.events.mylibrary.digital/event?id=370337'
NAME = 'SNAP Enrollment'


def run_merge(prior_sources):
    """One Selden listing of a program already pinned to Selden but labelled
    with Centereach's name (the 10-17 state)."""
    today = date.today()
    day = today + timedelta(days=16)
    ce = 1634438
    cursor = MagicMock(lastrowid=900001)
    coords = (40.867521, -73.032663)

    def execute(query, params=None):
        rows, one = [], None
        if 'SELECT ce.id, ce.name' in query:
            rows = [(ce, NAME, None, 'Help.', '🍎', LOCATIONS[SELDEN], None, SELDEN, URL, MCPL,
                     *coords, 134979)]
        elif 'SELECT DISTINCT e.id, e.name, e.location_id' in query:
            rows = [(294274, NAME, SELDEN, *coords, LOCATIONS[CENTEREACH], MCPL, 0)]
        elif 'SELECT event_id, start_date, start_time, end_date' in query:
            rows = [(294274, day, '11am', None)]
        elif 'SELECT eu.event_id, eu.url, e.name' in query:
            rows = [(294274, URL, NAME, MCPL, SELDEN, 0)]
        elif 'SELECT crawl_result_id, id, name FROM crawl_events' in query:
            rows = [(134979, ce, NAME)]
        elif 'SELECT ce.crawl_result_id, ce.id, ce.name, ce.url, es.event_id' in query:
            rows = [(134979, ce, NAME, URL, None)]
        elif 'SELECT website_id, location_id FROM website_locations' in query:
            rows = [(MCPL, CENTEREACH), (MCPL, SELDEN)]
        elif 'SELECT id, name FROM websites' in query:
            rows = [(MCPL, 'Middle Country Public Library')]
        elif 'SELECT id, name, emoji, lat, lng FROM locations' in query:
            rows = [(lid, LOCATIONS[lid], '📚', *coords) for lid in (CENTEREACH, SELDEN)]
        elif 'FROM crawl_event_occurrences' in query:
            rows = [(ce, day, '11am', None, None, 0)]
        elif 'SELECT ce.location_id, ce.location_name' in query:
            rows = list(prior_sources)
        elif 'SELECT archived FROM events' in query:
            one = (0,)
        elif 'SELECT location_id FROM events WHERE id' in query:
            one = (SELDEN,)
        elif 'SELECT location_name, location_id FROM events WHERE id' in query:
            one = (LOCATIONS[CENTEREACH], SELDEN)
        elif 'SELECT name FROM events WHERE id' in query:
            one = (NAME,)
        elif 'SELECT description, emoji, name, short_name, event_type' in query:
            one = ('Help.', '🍎', NAME, None, None)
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
        for helper in ('archive_dead_source_events', 'prune_superseded_dates',
                       'prune_superseded_times', 'archive_sourceless_events'):
            getattr(database, helper).return_value = (0, [])
        for helper in ('_merge_occurrences_into_event', '_merge_grouped_event_urls',
                       'refresh_source_metadata', 'refresh_source_session_details'):
            stack.enter_context(patch.object(merger, helper))
        merger.merge_crawl_events(cursor, MagicMock(), website_ids=[MCPL])
    calls = cursor.execute.call_args_list
    return dict(
        links=[c.args[1] for c in calls if 'INSERT IGNORE INTO event_sources' in c.args[0]],
        labels=[c.args[1] for c in calls if c.args[0].startswith('UPDATE events SET location_name')],
        log=out.getvalue())


class StaleLabelMergeTests(unittest.TestCase):

    def test_selden_listing_rewrites_the_centereach_label(self):
        result = run_merge([(CENTEREACH, LOCATIONS[CENTEREACH])])
        self.assertEqual(result['links'], [(294274, 1634438)])
        self.assertEqual(result['labels'], [(LOCATIONS[SELDEN], 294274)])
        self.assertIn(f"LOCNAME-FOLLOWS-PIN e294274 l{SELDEN} '{LOCATIONS[CENTEREACH]}'",
                      result['log'])

    def test_label_a_selden_source_wrote_is_left_alone(self):
        result = run_merge([(SELDEN, LOCATIONS[CENTEREACH])])
        self.assertEqual(result['labels'], [])
        self.assertNotIn('LOCNAME-FOLLOWS-PIN', result['log'])


if __name__ == '__main__':
    unittest.main()
