"""BL110: a crawl-interval ceiling for sources whose listings are mostly
multi-week spans (gallery and museum exhibitions, theatre runs).

An exhibition that opened before the crawl has start_date < crawl date, so it
gives the analyzer no lead time, no horizon, no "new event" and no "upcoming";
the site scored "No new events" on every crawl and walked to 90 days
(Gagosian w268, Hauser & Wirth w989, Howard Greenberg w3601 on 2026-11-24).

The SQL test uses connection-local TEMPORARY tables and only runs with
FOMO_TEST_TEMP_DB=1; no production rows are touched.
"""
import os
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import frequency_analyzer as fa  # noqa: E402


def _no_new(total):
    crawls = [{'crawled_at': None, 'event_count': 1, 'new_events': 0} for _ in range(total)]
    return {'total_crawls': total, 'crawls_with_new_events': 0, 'rate': 0.0, 'crawls': crawls}


def _recommend(current, span_profile, lead=(), horizons=(), new=None, upcoming=False):
    new = new or _no_new(5)
    return fa._recommend_frequency(list(lead), list(horizons), new, fa._compute_stability(new),
                                   upcoming, current, span_profile=span_profile)


GALLERY = {'dated_names': 9, 'span_names': 9}      # Gagosian w268 over its window
ONE_SHOW = {'dated_names': 1, 'span_names': 1}     # a one-show gallery page
MIXED = {'dated_names': 26, 'span_names': 12}      # MoMA PS1: programs + exhibitions
ONE_OF_TWO = {'dated_names': 2, 'span_names': 1}   # one long run beside a one-night event


class IsSpanSourceTest(unittest.TestCase):
    def test_all_spans_qualify_even_with_one_listing(self):
        self.assertTrue(fa._is_span_source(GALLERY))
        self.assertTrue(fa._is_span_source(ONE_SHOW))

    def test_half_or_more_with_two_spans_qualifies(self):
        self.assertTrue(fa._is_span_source({'dated_names': 4, 'span_names': 2}))
        self.assertTrue(fa._is_span_source({'dated_names': 86, 'span_names': 45}))

    def test_minority_of_spans_does_not(self):
        self.assertFalse(fa._is_span_source(MIXED))
        self.assertFalse(fa._is_span_source({'dated_names': 40, 'span_names': 19}))

    def test_single_span_among_two_does_not(self):
        self.assertFalse(fa._is_span_source(ONE_OF_TWO))

    def test_no_dated_listings_does_not(self):
        self.assertFalse(fa._is_span_source(None))
        self.assertFalse(fa._is_span_source({}))
        self.assertFalse(fa._is_span_source({'dated_names': 0, 'span_names': 0}))
        self.assertFalse(fa._is_span_source({'dated_names': 3, 'span_names': 0}))


class CeilingTest(unittest.TestCase):
    def test_stale_gallery_is_held_at_ceiling(self):
        # Without the rule: "No new events" x1.5, stale x1.5, clamped to 2x.
        base = _recommend(14, None)
        self.assertEqual(base['frequency'], 28)
        rule = _recommend(14, GALLERY)
        self.assertEqual(rule['frequency'], fa.SPAN_SOURCE_MAX_FREQUENCY)
        self.assertFalse(rule['changed'])
        self.assertIn('Span source (9/9', rule['reason'])
        self.assertTrue(rule['metrics']['span_source'])

    def test_ceiling_bypasses_the_2x_decrease_clamp(self):
        # A gallery already backed off to 90d comes straight back, not 90 -> 45 -> 22 -> 14.
        rule = _recommend(90, GALLERY)
        self.assertEqual(rule['frequency'], fa.SPAN_SOURCE_MAX_FREQUENCY)
        self.assertTrue(rule['changed'])

    def test_insufficient_data_answer_is_capped_too(self):
        # Rate > 0 but no lead time and no horizon: the base keeps the current value.
        new = {'total_crawls': 4, 'crawls_with_new_events': 1, 'rate': 0.25,
               'crawls': [{'new_events': 1}, {'new_events': 0}, {'new_events': 0}, {'new_events': 0}]}
        self.assertEqual(_recommend(66, None, new=new)['reason'], 'Insufficient data')
        rule = _recommend(66, GALLERY, new=new)
        self.assertEqual(rule['frequency'], fa.SPAN_SOURCE_MAX_FREQUENCY)
        self.assertTrue(rule['changed'])

    def test_ceiling_never_raises_a_faster_answer(self):
        # Short-lead span source (Amos Eno w1869 shape): the analyzer's 9d stands.
        new = {'total_crawls': 4, 'crawls_with_new_events': 4, 'rate': 1.0,
               'crawls': [{'new_events': 1}] * 4}
        base = _recommend(9, None, lead=[9, 9, 12, 20], horizons=[30, 40], new=new, upcoming=True)
        rule = _recommend(9, GALLERY, lead=[9, 9, 12, 20], horizons=[30, 40], new=new, upcoming=True)
        self.assertEqual(base['frequency'], 9)
        self.assertEqual(rule, base)

    def test_non_span_source_is_unchanged(self):
        for profile in (MIXED, ONE_OF_TWO, None):
            self.assertEqual(_recommend(60, profile), _recommend(60, None))

    def test_steady_state_with_no_new_crawls_is_the_ceiling(self):
        f = 14
        for _ in range(10):
            f = _recommend(f, GALLERY)['frequency']
        self.assertEqual(f, fa.SPAN_SOURCE_MAX_FREQUENCY)
        g = 14
        for _ in range(10):
            g = _recommend(g, None)['frequency']
        self.assertEqual(g, fa.MAX_FREQUENCY)


class AnalyzeFrequenciesWiringTest(unittest.TestCase):
    """The span profile flows from _load_metrics into the recommendation and
    the ceiling is written as an ordinary frequency UPDATE."""

    def test_gallery_at_90_is_updated_to_ceiling(self):
        today = date.today()
        wid = 268
        site = {'id': wid, 'name': 'Gagosian', 'crawl_frequency': 90, 'locked': False,
                'crawl_after': None, 'updated_at': datetime(2026, 1, 1)}
        history = [(today - timedelta(days=d), 3) for d in (120, 90, 60, 30, 1)]
        cursor, conn = Mock(), Mock()
        with patch.object(fa, '_load_websites', lambda c, ids=None: [site]), \
                patch.object(fa, '_load_crawl_histories', lambda c, ids: {wid: history}), \
                patch.object(fa, '_load_latest_evidence', lambda c, ids: {wid: datetime.now()}), \
                patch.object(fa, '_load_lead_times', lambda c, ids, w: {}), \
                patch.object(fa, '_load_event_horizons', lambda c, ids, w: {}), \
                patch.object(fa, '_load_new_event_rates', lambda c, ids, w: {wid: _no_new(4)}), \
                patch.object(fa, '_load_content_staleness', lambda c, ids, w: {}), \
                patch.object(fa, '_load_span_profiles', lambda c, ids, w: {wid: dict(GALLERY)}), \
                patch.object(fa, '_load_has_upcoming', lambda c, ids: set()):
            results = fa.analyze_frequencies(cursor, conn, website_ids=[wid])
        detail = results['details'][0]
        self.assertEqual((detail['old_frequency'], detail['new_frequency']), (90, 14))
        updates = [c.args for c in cursor.execute.call_args_list
                   if c.args[0].startswith('UPDATE websites SET crawl_frequency')]
        self.assertEqual(updates, [("UPDATE websites SET crawl_frequency = %s WHERE id = %s", (14, wid))])

    def test_locked_span_source_is_still_skipped(self):
        cursor, conn = Mock(), Mock()
        cursor.fetchall.return_value = [(268, 'Gagosian', 14, 1, None, None)]
        results = fa.analyze_frequencies(cursor, conn, website_ids=[268])
        self.assertEqual((results['skipped'], results['analyzed']), (1, 0))


@unittest.skipUnless(os.environ.get('FOMO_TEST_TEMP_DB') == '1',
                     'Opt in to connection-local MariaDB tables with FOMO_TEST_TEMP_DB=1')
class LoadSpanProfilesSqlTest(unittest.TestCase):
    def setUp(self):
        from db import create_connection
        self.conn = create_connection()
        self.assertIsNotNone(self.conn)
        self.addCleanup(self.conn.close)
        self.q = self.conn.cursor()
        for name, schema in {
            'crawl_results': 'id INT, website_id INT, status VARCHAR(20), crawled_at DATETIME',
            'crawl_events': 'id INT, crawl_result_id INT, name VARCHAR(255)',
            'crawl_event_occurrences': 'crawl_event_id INT, start_date DATE, end_date DATE',
        }.items():
            self.q.execute(f'CREATE TEMPORARY TABLE {name} ({schema})')

    def test_distinct_names_and_span_share(self):
        now = datetime.now()
        old = now - timedelta(days=200)
        self.q.executemany('INSERT INTO crawl_results VALUES (%s,%s,%s,%s)', [
            (1, 10, 'processed', now - timedelta(days=30)),
            (2, 10, 'processed', now - timedelta(days=1)),
            (3, 10, 'failed', now),               # not processed: ignored
            (4, 10, 'processed', old),            # outside the window: ignored
            (5, 20, 'processed', now),
        ])
        self.q.executemany('INSERT INTO crawl_events VALUES (%s,%s,%s)', [
            (11, 1, 'Show A'), (21, 2, 'Show A'),  # same show on two crawls: one name
            (22, 2, 'Show B'),                     # 13-day run: not a span
            (23, 2, 'Talk'),                       # one night, no end date
            (24, 2, 'Undated'),                    # no occurrence: not a dated name
            (31, 3, 'Failed crawl show'), (41, 4, 'Ancient show'),
            (51, 5, 'Run'),
        ])
        self.q.executemany('INSERT INTO crawl_event_occurrences VALUES (%s,%s,%s)', [
            (11, '2026-10-01', '2026-11-30'), (21, '2026-10-01', '2026-11-30'),
            (22, '2026-11-01', '2026-11-14'),
            (23, '2026-11-20', None),
            (31, '2026-10-01', '2026-12-30'), (41, '2026-01-01', '2026-03-30'),
            (51, '2026-11-01', '2026-11-15'),
        ])
        profiles = fa._load_span_profiles(self.q, [10, 20, 30], 90)
        self.assertEqual(profiles[10], {'dated_names': 3, 'span_names': 1})
        self.assertEqual(profiles[20], {'dated_names': 1, 'span_names': 1})
        self.assertNotIn(30, profiles)
        self.assertFalse(fa._is_span_source(profiles[10]))
        self.assertTrue(fa._is_span_source(profiles[20]))


if __name__ == '__main__':
    unittest.main()
