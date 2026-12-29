"""Explicit exhibition runs must not be mistaken for malformed long sessions."""
import json
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import db
import processor
from occurrence_provenance import END_OPEN_RUN_HORIZON, open_range_starts
from processor import _parse_json_events, filter_by_date, group_event_occurrences


class LongExhibitionDatesTests(unittest.TestCase):
    TODAY = date(2026, 9, 20)
    LIMIT = TODAY + timedelta(days=90)

    def row(self, **overrides):
        row = {'name': 'An exhibition', 'start_date': '2025-03-07',
               'end_date': '2026-10-12', 'start_time': '', 'end_time': '',
               'hashtags': ['Art', 'Exhibition']}
        row.update(overrides)
        return row

    def check(self, row, expected=(True, None)):
        self.assertEqual(filter_by_date(row, self.TODAY, self.LIMIT), expected)

    def test_explicit_long_exhibition_keeps_both_dates(self):
        row = self.row()
        original = dict(row)
        self.check(row)
        self.assertEqual(row, original)

    def test_exhibition_tag_variants_and_processed_tags(self):
        for field in ('hashtags', 'tags'):
            for tags in (['Exhibition'], [' Exhibits '], 'Art, exhibition', ['EXHIBITIONS']):
                with self.subTest(field=field, tags=tags):
                    row = self.row(hashtags=[])
                    row[field] = tags
                    self.check(row)

    def test_broad_art_and_gallery_tags_do_not_exempt_long_sessions(self):
        for tags in ([], ['Art'], ['Gallery'], ['Installation'], ['Concert']):
            self.check(self.row(hashtags=tags), (False, 'duration_too_long'))

    def test_timed_exhibition_sessions_keep_duration_guard(self):
        for field in ('start_time', 'end_time'):
            self.check(self.row(**{field: '2pm'}), (False, 'duration_too_long'))

    def test_closing_only_does_not_turn_synthetic_opening_into_explicit_span(self):
        for opening in (None, '', '  '):
            self.check(self.row(start_date=opening, end_date='2035-04-25'),
                       (False, 'duration_too_long'))

    def test_opening_only_keeps_stale_date_guard(self):
        self.check(self.row(end_date=None), (False, 'duration_too_long'))

    def test_opening_only_passes_when_the_page_prints_it_as_ongoing(self):
        # BL12: "Mar 7, 2025–ongoing" plus the 60-day horizon is over 400 days.
        row = self.row(end_date=None)
        self.assertEqual(
            filter_by_date(row, self.TODAY, self.LIMIT, open_ranges={'2025-03-07'}), (True, None))
        self.assertEqual(row['end_date'], '2026-11-19')
        self.assertEqual(row[processor.SYNTHESIZED_ENDPOINT_KEY], END_OPEN_RUN_HORIZON)

    def test_open_range_exempts_only_its_own_open_run(self):
        def check(expected, ranges, **changes):
            slots = changes.pop('dated_slots', 1)
            self.assertEqual(filter_by_date(self.row(**changes), self.TODAY, self.LIMIT,
                                            dated_slots=slots, open_ranges=ranges), expected)

        ranges = {'2025-03-07', '2016-09-01'}
        # Another start on the page says nothing about this one, and wording in
        # the extracted text is not the page's statement.
        check((False, 'duration_too_long'), {'2024-01-05'}, end_date=None,
              description='Currently on view. An ongoing exhibition.')
        # Not a run: no exhibition tag, a clock, or several listed dates.
        check((False, 'end_in_past'), ranges, end_date=None, hashtags=['Concert'])
        check((False, 'end_in_past'), ranges, end_date=None, start_time='7pm')
        check((False, 'end_in_past'), ranges, end_date=None, dated_slots=3)
        # A supplied end keeps the ordinary rules, and decades stay out.
        check((False, 'duration_too_long'), ranges, hashtags=['Gallery'])
        check((False, 'placeholder_span'), ranges, end_date=None, start_date='2016-09-01')

    def test_open_range_starts_reads_the_page(self):
        for text, start in (('Mar 8, 2025–ongoing', '2025-03-08'),
                            ('### [Atrium Mural 06.01.22 – Ongoing](/x)', '2022-06-01'),
                            ('February 14, 2025 - Ongoing', '2025-02-14'),
                            ('8 March 2025 — ongoing', '2025-03-08'),
                            ('Sept. 3rd, 2025 to ongoing', '2025-09-03'),
                            ('2025-03-08 – ongoing', '2025-03-08'),
                            ('June 2025–ongoing', '2025-06-01')):
            with self.subTest(text=text):
                self.assertIn(start, open_range_starts(text))
        for text in ('Oct 17, 2024–December 19, 2025', 'Mar 8, 2025. Ongoing support by',
                     'March 32, 2025 – ongoing', 'Room 2025 – ongoing', 'ongoing', '', None):
            with self.subTest(text=text):
                self.assertEqual(open_range_starts(text), frozenset())

    def test_page_text_reaches_the_filter(self):
        opened = date.today() - timedelta(days=600)
        extracted = json.dumps({'events': [
            {'name': name, 'location': 'Museum', 'description': 'A mural.', 'url': '',
             'hashtags': ['Art', 'Exhibition'], 'occurrences': [{'start_date': start.isoformat()}]}
            for name, start in (('Atrium Mural', opened), ('Old Show', opened - timedelta(days=9)))]})
        page = f'Atrium Mural\n{opened:%b} {opened.day}, {opened.year}–ongoing\nOld Show'
        with mock.patch.object(db, 'get_extracted_content', return_value=(extracted, 7)), \
                mock.patch.object(db, 'get_crawled_content', return_value=page), \
                mock.patch.object(db, 'update_crawl_result_processed'), \
                mock.patch.object(processor, 'log_rejection') as rejected, \
                mock.patch('icon_catalog.record_unknown'):
            cursor = mock.MagicMock(lastrowid=1)
            cursor.fetchone.return_value = None
            cursor.fetchall.return_value = []
            processor.process_events(cursor, mock.Mock(), 1, 'Site', '20270101', locations_map={},
                                     websites_map={}, tag_context=({}, {}, set(), []))
        stored = [c.args[1][1] for c in cursor.execute.call_args_list
                  if 'INSERT INTO crawl_events (' in ' '.join(c.args[0].split())]
        self.assertEqual(stored, ['Atrium Mural'])
        self.assertEqual([c.kwargs.get('event_name') for c in rejected.call_args_list], ['Old Show'])

    def test_closed_exhibitions_stay_rejected(self):
        self.check(self.row(end_date='2026-09-19'), (False, 'end_in_past'))

    def test_future_openings_outside_window_stay_rejected(self):
        self.check(self.row(start_date='2027-01-01', end_date='2029-01-01'),
                   (False, 'start_too_future'))

    def test_invalid_explicit_dates_stay_rejected(self):
        for field in ('start_date', 'end_date'):
            self.check(self.row(**{field: '2026-02-30'}), (False, 'invalid_date'))

    def test_duration_boundary_unchanged_for_other_events(self):
        for days, expected in ((400, (True, None)), (401, (False, 'duration_too_long'))):
            self.check(self.row(start_date=(self.TODAY - timedelta(days=days)).isoformat(),
                                end_date=self.TODAY.isoformat(), hashtags=['Festival']), expected)

    def test_parser_and_grouping_preserve_source_confirmed_span(self):
        source = {'events': [{'name': 'Renée Green: The Equator Has Moved',
                             'location': 'Museum', 'hashtags': ['Art', 'Exhibition'],
                             'url': 'https://example.org/exhibition/renee-green',
                             'occurrences': [{'start_date': '2025-03-07',
                                              'end_date': '2026-10-12'}]}]}
        rows = _parse_json_events(json.dumps(source))
        self.check(rows[0])
        rows[0]['tags'] = rows[0].pop('hashtags')
        grouped = group_event_occurrences(rows, source['events'][0]['url'])
        self.assertEqual(len(grouped), 1)
        self.assertEqual(grouped[0]['occurrences'],
                         [['2025-03-07', '', '2026-10-12', '']])


    def test_placeholder_permanent_spans_are_rejected(self):
        # MoMI publishes permanent galleries with invented bounds.
        for start, end in (('1988-09-10', '2030-09-10'),   # opened decades ago
                           ('2023-11-24', '2043-11-24'),   # closes decades out
                           ('2016-09-01', '2027-01-01')):  # just past the 10-year bound
            with self.subTest(start=start, end=end):
                self.check(self.row(start_date=start, end_date=end),
                           (False, 'placeholder_span'))

    def test_real_multiyear_exhibitions_stay_inside_placeholder_bounds(self):
        for start, end in (('2017-07-22', '2027-07-22'),
                           ('2024-05-01', '2031-09-01')):
            with self.subTest(start=start, end=end):
                self.check(self.row(start_date=start, end_date=end))

if __name__ == '__main__':
    unittest.main()
