"""Instance records do not vote on their series' tags (2026-11-18).

One crawl can hold the series and a single instance of it as separate
records of one event: Regal lists "Victorian Psycho" (7 days) beside
"Victorian Psycho (Open Cap/Eng Sub)" (2 days), and the film's whole run
carried Open Captions because the instance is re-crawled as often as the run.

Run: ./venv/bin/python pipeline/tests/test_instance_records.py
"""
import os
import sys
import unittest
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import merger
from merger import compute_voted_tags, instance_records, instance_source_ids


def days(first, count, step=1):
    start = date.fromisoformat(first)
    return [(start + timedelta(days=i * step), None) for i in range(count)]


RUN, CAPTIONED = 'Victorian Psycho', 'Victorian Psycho (Open Cap/Eng Sub)'


class InstanceRecordsTests(unittest.TestCase):
    def test_captioned_showtimes_beside_the_run(self):
        records = [(1, 500, RUN, days('2026-11-12', 7)),
                   (2, 500, CAPTIONED, days('2026-11-14', 2, step=3))]
        self.assertEqual(instance_records(records), {2})

    def test_themed_week_beside_the_weekly_series(self):
        records = [(1, 500, 'Candela Fridays', days('2026-10-23', 6, step=7)),
                   (2, 500, 'Candela Fridays: Halloween Costume Party', days('2026-10-30', 1))]
        self.assertEqual(instance_records(records), {2})

    def test_half_of_the_days_is_not_a_minority(self):
        records = [(1, 500, RUN, days('2026-11-12', 8)), (2, 500, CAPTIONED, days('2026-11-12', 4))]
        self.assertEqual(instance_records(records), set())

    def test_one_page_per_session_has_no_series_record(self):
        # Sixteen nightly cards, each its own record: nobody speaks for the series.
        records = [(i, 500, f'Times Square Comedy: Night {i}',
                    [(date(2026, 11, 1) + timedelta(days=i), None)]) for i in range(16)]
        self.assertEqual(instance_records(records), set())

    def test_two_session_pages_next_one_and_the_rest(self):
        # BPL: the puppet session's page beside the page holding the later two.
        records = [(1, 500, 'Kids Create: Paper Bag Monster Puppets', days('2026-10-27', 1)),
                   (2, 500, 'Kids Create', days('2026-11-10', 2, step=28))]
        self.assertEqual(instance_records(records), {1})

    def test_same_title_minority_record_is_the_series_seen_through_one_date(self):
        # A listing row for the season beside the next meeting's detail page.
        records = [(1, 500, 'CB 16 Public Meeting', days('2026-11-24', 4, step=28)),
                   (2, 500, 'CB 16 Public Meeting', days('2026-11-24', 1))]
        self.assertEqual(instance_records(records), set())

    def test_shorter_or_misspelt_title_is_not_an_instance(self):
        series = days('2026-11-20', 6, step=7)
        for name, series_name in (('Toddlers Tango', 'Toddlers Tango (16-36 months)'),
                                  ('Burrata Making', 'Infused Burrata Making'),
                                  ('Silver Satcking Rings', 'Silver Stacking Rings'),
                                  ('The Kiki', 'the kiki')):
            records = [(1, 500, series_name, series), (2, 500, name, days('2026-11-20', 1))]
            self.assertEqual(instance_records(records), set(), name)

    def test_title_must_add_to_every_series_record(self):
        # Two series-level records; the one-date page matches one of them.
        records = [(1, 500, 'Open Game Time', days('2026-11-20', 6, step=7)),
                   (2, 500, 'Friday Night Open Game Time', days('2026-11-20', 6, step=7)),
                   (3, 500, 'Friday Night Open Game Time', days('2026-11-20', 1))]
        self.assertEqual(instance_records(records), set())

    def test_records_from_different_captures_never_compare(self):
        records = [(1, 500, RUN, days('2026-11-12', 7)), (2, 501, CAPTIONED, days('2026-11-14', 1))]
        self.assertEqual(instance_records(records), set())

    def test_reception_night_beside_the_exhibition_span(self):
        records = [(1, 500, 'Haunted by Light', [(date(2026, 10, 26), date(2026, 12, 20))]),
                   (2, 500, 'Haunted by Light: Opening Reception', [(date(2026, 10, 27), None)])]
        self.assertEqual(instance_records(records), {2})

    def test_long_span_is_capped(self):
        records = [(1, 500, RUN, [(date(2026, 1, 1), date(2031, 1, 1))]),
                   (2, 500, CAPTIONED, days('2026-11-14', 1))]
        self.assertEqual(instance_records(records), {2})

    def test_undated_record_is_not_an_instance(self):
        records = [(1, 500, RUN, days('2026-11-12', 7)), (2, 500, CAPTIONED, [])]
        self.assertEqual(instance_records(records), set())


class SourceCursor:
    """Answers instance_source_ids' two queries; records the SQL."""

    def __init__(self, sources, occurrences):
        self.sources, self.occurrences = sources, occurrences
        self.sql, self.result = [], []

    def execute(self, sql, params=()):
        self.sql.append(' '.join(sql.split()))
        if 'FROM event_sources' in sql:
            self.result = list(self.sources)
        elif 'FROM crawl_event_occurrences' in sql:
            self.result = [(ce, s, e) for ce in params for s, e in self.occurrences.get(ce, [])]
        else:
            raise AssertionError(sql)

    def fetchall(self):
        return self.result


class InstanceSourceIdsTests(unittest.TestCase):
    OCC = {1: days('2026-11-12', 7), 2: days('2026-11-14', 2), 3: days('2026-11-16', 4)}

    def test_single_record_captures_cost_one_query(self):
        cursor = SourceCursor([(1, 500, RUN), (3, 501, RUN)], self.OCC)
        self.assertEqual(instance_source_ids(cursor, 9), set())
        self.assertEqual(len(cursor.sql), 1)

    def test_linked_instance_is_found(self):
        cursor = SourceCursor([(1, 500, RUN), (2, 500, CAPTIONED), (3, 501, RUN)], self.OCC)
        self.assertEqual(instance_source_ids(cursor, 9), {2})

    def test_incoming_source_joins_its_capture(self):
        # The run is linked; the captioned record of the same crawl is arriving.
        cursor = SourceCursor([(1, 500, RUN)], self.OCC)
        self.assertEqual(instance_source_ids(cursor, 9, (2, 500, CAPTIONED)), {2})
        # The instance was linked first; the run arriving exposes it.
        cursor = SourceCursor([(2, 500, CAPTIONED)], self.OCC)
        self.assertEqual(instance_source_ids(cursor, 9, (1, 500, RUN)), {2})


class ExcludingVoteCursor:
    """compute_voted_tags' queries over (crawl_event_id, tags) described sources."""

    def __init__(self, sources, held=()):
        self.sources, self.held, self.result = sources, held, None

    def execute(self, sql, params=()):
        params = list(params)
        excluded = set(params[2:]) if 'NOT IN (%s' in sql.replace("('', %s)", '') else set()
        rows = [(ce, tags) for ce, tags in self.sources if ce not in excluded]
        if 'SELECT EXISTS' in sql:
            self.result = [(int(bool(rows)),)]
        elif 'GROUP BY cet.tag' in sql:
            counts = {}
            for _, tags in rows:
                for tag in set(tags):
                    counts[tag] = counts.get(tag, 0) + 1
            self.result = list(counts.items())
        elif 'FROM event_tags' in sql:
            self.result = [(name,) for name in self.held]
        else:
            self.result = [(len(rows),)]

    def fetchall(self):
        return self.result

    def fetchone(self):
        return self.result[0]


class ExcludedSourcesVoteTests(unittest.TestCase):
    CURATED = {'Film', 'Cinema', 'Open Captions'}
    # Four crawls, each with the run's record and the captioned showtimes' record.
    SOURCES = [(i, ['Film', 'Cinema'] + (['Open Captions'] if i % 2 else [])) for i in range(8)]
    INSTANCES = {1, 3, 5, 7}

    def vote(self, exclude):
        cursor = ExcludingVoteCursor(self.SOURCES, held=('Film', 'Cinema', 'Open Captions'))
        return set(compute_voted_tags(cursor, 9, ['Film', 'Cinema'], self.CURATED, {}, {'film'},
                                      current_described=True, exclude_sources=exclude))

    def test_instance_records_outvoted_the_series(self):
        self.assertIn('Open Captions', self.vote(()))

    def test_excluded_instances_do_not_vote(self):
        self.assertEqual(self.vote(self.INSTANCES), {'Film', 'Cinema'})

    def test_no_exclusion_leaves_the_sql_alone(self):
        seen = []

        class Recording(ExcludingVoteCursor):
            def execute(self, sql, params=()):
                seen.append(sql)
                super().execute(sql, params)

        compute_voted_tags(Recording(self.SOURCES), 9, ['Film'], self.CURATED, {}, {'film'},
                           current_described=True)
        self.assertFalse(any('NOT IN (%s' in sql.replace("('', %s)", '') for sql in seen))


if __name__ == '__main__':
    unittest.main()
