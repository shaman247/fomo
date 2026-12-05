"""Dated occasion tags (Halloween) expire with their season (2026-11-18)."""
import sys
from datetime import date
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import occasion_tags as ot

CONFIG = {'tag_hierarchy': {'occasion_seasons': {
    'Halloween': {'start': '09-01', 'end': '11-02'},
    'New Years Eve': {'start': '12-20', 'end': '01-01', 'title_terms': ['NYE', "New Year's Eve"]},
}}}
SEASONS = ot.seasons(CONFIG)
HALLOWEEN = SEASONS['halloween']
NYE = SEASONS['newyearseve']
# db.build_tag_ancestor_map shape: normalized key -> ancestor names; roots as keys.
ANCESTORS = {'halloween': {'Occasion'}, 'halloweenparty': {'Halloween', 'Occasion'},
             'storytime': {'Family', 'Literature'}, 'kids': {'Family'}}
ROOTS = {'occasion', 'family', 'literature', 'games', 'nightlife'}
NOV_18 = date(2026, 11, 18)


class SeasonConfigTests(unittest.TestCase):
    def test_config_parses_and_defaults_title_term(self):
        self.assertEqual(HALLOWEEN.start, (9, 1))
        self.assertEqual(HALLOWEEN.end, (11, 2))
        self.assertEqual(HALLOWEEN.terms, ('halloween',))
        self.assertEqual(NYE.terms, ('nye', 'new years eve'))

    def test_bad_month_day_is_rejected(self):
        with self.assertRaises(ValueError):
            ot.seasons({'tag_hierarchy': {'occasion_seasons': {'X': {'start': '9-1', 'end': '11-02'}}}})
        with self.assertRaises(ValueError):
            ot.seasons({'tag_hierarchy': {'occasion_seasons': {'X': {'start': '02-30', 'end': '03-01'}}}})

    def test_no_policy_means_no_seasons(self):
        self.assertEqual(ot.seasons({}), {})

    def test_shipped_city_config_parses(self):
        self.assertIn('halloween', ot.seasons())


class InSeasonTests(unittest.TestCase):
    def test_remaining_dates_after_the_season_are_out(self):
        # Baby & Me Storytime: weekly to January, its costume edition was Oct 30.
        occ = [(date(2026, 10, 30), None), (date(2026, 11, 20), None), (date(2027, 1, 22), None)]
        self.assertIs(ot.in_season(occ, HALLOWEEN, NOV_18), False)

    def test_a_remaining_date_in_the_season_keeps_it(self):
        occ = [(date(2026, 10, 30), None), (date(2026, 12, 4), None)]
        self.assertIs(ot.in_season(occ, HALLOWEEN, date(2026, 10, 20)), True)
        self.assertIs(ot.in_season(occ, HALLOWEEN, date(2026, 10, 31)), False)

    def test_next_years_edition_counts(self):
        occ = [(date(2027, 10, 31), None)]
        self.assertIs(ot.in_season(occ, HALLOWEEN, NOV_18), True)

    def test_span_counts_only_from_today(self):
        run = [(date(2026, 10, 1), date(2027, 1, 31))]
        self.assertIs(ot.in_season(run, HALLOWEEN, date(2026, 10, 15)), True)
        self.assertIs(ot.in_season(run, HALLOWEEN, NOV_18), False)
        # A run that reaches into next year's season is still in it.
        self.assertIs(ot.in_season([(date(2026, 11, 1), date(2027, 9, 5))], HALLOWEEN, NOV_18), True)

    def test_no_remaining_date_has_no_verdict(self):
        self.assertIsNone(ot.in_season([(date(2026, 10, 31), None)], HALLOWEEN, NOV_18))
        self.assertIsNone(ot.in_season([], HALLOWEEN, NOV_18))

    def test_season_window_can_wrap_the_year(self):
        self.assertIs(ot.in_season([(date(2027, 1, 1), None)], NYE, date(2026, 12, 1)), True)
        self.assertIs(ot.in_season([(date(2026, 12, 31), None)], NYE, date(2026, 12, 1)), True)
        self.assertIs(ot.in_season([(date(2027, 1, 9), None)], NYE, date(2026, 12, 1)), False)

    def test_string_dates_are_accepted(self):
        self.assertIs(ot.in_season([('2026-10-31', '2026-10-31')], HALLOWEEN, date(2026, 10, 1)), True)


class TitleTests(unittest.TestCase):
    def test_title_naming_the_occasion(self):
        self.assertTrue(ot.title_names('Winter Chiller: a Very Late Halloween Event', HALLOWEEN))
        self.assertTrue(ot.title_names("HALLOWE'EN Bash", HALLOWEEN))
        self.assertTrue(ot.title_names("NYE Countdown", NYE))
        self.assertTrue(ot.title_names("New Year’s Eve Gala", NYE))

    def test_other_words_do_not_count(self):
        self.assertFalse(ot.title_names('Baby & Me Storytime', HALLOWEEN))
        self.assertFalse(ot.title_names('Halloweenie Hot Dogs', HALLOWEEN))
        self.assertFalse(ot.title_names('Spooky Caliente', HALLOWEEN))


class ExpiryTests(unittest.TestCase):
    def test_expired_series_loses_occasion_and_orphaned_parent(self):
        tags = ['Family', 'Kids', 'Storytime', 'Literature', 'Halloween', 'Occasion']
        occ = [(date(2026, 11, 20), None)]
        expired = ot.expired_occasions(tags, 'Baby & Me Storytime', occ, NOV_18, SEASONS)
        self.assertEqual(expired, {'Halloween'})
        self.assertEqual(ot.drop_expired(tags, expired, ANCESTORS, ROOTS),
                         ['Family', 'Kids', 'Storytime', 'Literature'])

    def test_descendant_keywords_go_with_it(self):
        tags = ['Halloween Party', 'Halloween', 'Occasion', 'Nightlife']
        self.assertEqual(ot.drop_expired(tags, {'Halloween'}, ANCESTORS, ROOTS), ['Nightlife'])

    def test_other_fallback_when_no_root_remains(self):
        self.assertEqual(ot.drop_expired(['Halloween', 'Occasion', 'Costume'], {'Halloween'},
                                         ANCESTORS, ROOTS), ['Costume', 'Other'])
        # Without root_tags (no fallback requested) nothing is added.
        self.assertEqual(ot.drop_expired(['Halloween', 'Occasion'], {'Halloween'}, ANCESTORS), [])

    def test_titled_event_keeps_it(self):
        tags = ['Halloween', 'Occasion', 'Nightlife']
        self.assertEqual(ot.expired_occasions(
            tags, 'Winter Chiller: a Very Late Halloween Event',
            [(date(2026, 12, 5), None)], NOV_18, SEASONS), set())

    def test_past_and_undated_events_keep_it(self):
        tags = ['Halloween', 'Occasion']
        self.assertEqual(ot.expired_occasions(tags, 'Costume Party', [(date(2026, 10, 31), None)],
                                              NOV_18, SEASONS), set())
        self.assertEqual(ot.expired_occasions(tags, 'Costume Party', [], NOV_18, SEASONS), set())

    def test_in_season_event_keeps_it(self):
        tags = ['Halloween', 'Occasion', 'Games']
        occ = [(date(2026, 10, 29), None), (date(2026, 11, 5), None)]
        self.assertEqual(ot.expired_occasions(tags, 'Thursday Trivia', occ,
                                              date(2026, 10, 28), SEASONS), set())

    def test_untagged_event_is_untouched(self):
        self.assertEqual(ot.held_occasions(['Games', 'Trivia'], SEASONS), {})
        self.assertEqual(ot.drop_expired(['Games'], set(), ANCESTORS, ROOTS), ['Games'])


class FakeCursor:
    """Scripted cursor: answers by SQL prefix, records writes."""

    def __init__(self, event_tags, names, occurrences, blocks=()):
        self.event_tags = {e: dict(t) for e, t in event_tags.items()}
        self.names, self.occurrences, self.blocks = names, occurrences, set(blocks)
        self.writes, self._rows = [], []

    def execute(self, sql, params=()):
        sql = ' '.join(sql.split())
        params = list(params)
        if sql.startswith('SELECT id FROM tags WHERE scope = \'event\' AND name IN'):
            ids = {n: i for t in self.event_tags.values() for n, i in t.items()}
            self._rows = [(ids[n],) for n in params if n in ids]
        elif sql.startswith('SELECT DISTINCT event_id FROM event_tags'):
            self._rows = [(e,) for e, t in sorted(self.event_tags.items())
                          if set(t.values()) & set(params)]
        elif sql.startswith('SELECT t.id, t.name FROM event_tags'):
            self._rows = [(i, n) for n, i in self.event_tags[params[0]].items()]
        elif sql.startswith('SELECT name FROM events'):
            self._rows = [(self.names[params[0]],)]
        elif sql.startswith('SELECT start_date, end_date FROM event_occurrences'):
            self._rows = list(self.occurrences[params[0]])
        elif sql.startswith("SELECT id FROM tags WHERE scope = 'event' AND name = 'Other'"):
            self._rows = [(1,)]
        elif sql.startswith('SELECT 1 FROM event_tag_blocks'):
            self._rows = [(1,)] if tuple(params) in self.blocks else []
        elif sql.startswith(('DELETE', 'INSERT')):
            self.writes.append((sql.split()[0], params))
            self._rows = []
        else:
            raise AssertionError(f'unexpected SQL: {sql}')

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class SweepTests(unittest.TestCase):
    def cursor(self):
        return FakeCursor(
            event_tags={
                10: {'Storytime': 5, 'Family': 6, 'Halloween': 34508, 'Occasion': 83206},
                11: {'Halloween': 34508, 'Occasion': 83206},
                12: {'Halloween': 34508, 'Occasion': 83206, 'Nightlife': 7},
                13: {'Halloween': 34508, 'Occasion': 83206},
            },
            names={10: 'Baby & Me Storytime', 11: 'Zombie Makeup Demonstration',
                   12: 'Winter Chiller: a Very Late Halloween Event', 13: 'Costume Ball'},
            occurrences={10: [(date(2026, 11, 20), None)], 11: [(date(2026, 12, 5), None)],
                         12: [(date(2026, 12, 5), None)], 13: [(date(2026, 10, 31), None)]})

    def test_preview_writes_nothing(self):
        cur = self.cursor()
        changes = ot.sweep_expired(cur, ANCESTORS, ROOTS, NOV_18, SEASONS, apply=False)
        self.assertEqual([(c[0], c[2], c[3]) for c in changes],
                         [(10, ['Halloween', 'Occasion'], False),
                          (11, ['Halloween', 'Occasion'], True)])
        self.assertEqual(cur.writes, [])

    def test_apply_deletes_by_id_and_adds_other(self):
        cur = self.cursor()
        ot.sweep_expired(cur, ANCESTORS, ROOTS, NOV_18, SEASONS)
        self.assertEqual(cur.writes, [
            ('DELETE', [10, 34508, 83206]),
            ('DELETE', [11, 34508, 83206]),
            ('INSERT', [11, 1]),
        ])

    def test_blocked_other_is_not_added(self):
        cur = self.cursor()
        cur.blocks = {(11, 1)}
        ot.sweep_expired(cur, ANCESTORS, ROOTS, NOV_18, SEASONS)
        self.assertNotIn(('INSERT', [11, 1]), cur.writes)

    def test_gate_skips_queries_without_an_occasion(self):
        cur = self.cursor()
        self.assertEqual(ot.gate_event_tags(cur, 10, ['Storytime', 'Family'], ANCESTORS, ROOTS,
                                            NOV_18, SEASONS), ['Storytime', 'Family'])
        self.assertEqual(ot.gate_event_tags(cur, 10, ['Storytime', 'Family', 'Halloween', 'Occasion'],
                                            ANCESTORS, ROOTS, NOV_18, SEASONS),
                         ['Storytime', 'Family'])


if __name__ == '__main__':
    unittest.main()
