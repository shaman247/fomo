"""BL125: "<series>: <named run>" beside its weekly series (2026-12-26).

A jazz club lists its Monday residency (twelve single dates) and the
residency's anniversary week (one run, Feb 2-7) under one shared ticket page.
Grouping joined them, because one title contains the other and the page is the
same, and the run-end cleanup then blanked the week's closing date: the week
was stored as one more single date of the residency.

Run: ./venv/bin/python pipeline/tests/test_bl125_named_run_beside_series.py
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from event_name_guards import named_run_beside_series
from merge_harness import MergeTestCase
from processor import group_event_occurrences

TICKETS = 'https://tickets.example/artists'
SERIES = 'Harbor Jazz Orchestra'
WEEK = 'Harbor Jazz Orchestra: 61st Anniversary Week'
MONDAYS = ['2026-12-14', '2026-12-21', '2026-12-28', '2027-01-11', '2027-01-18', '2027-01-25',
           '2027-02-01', '2027-02-08', '2027-02-15', '2027-02-22', '2027-03-01', '2027-03-08']


def row(name, start, end='', time='', url=TICKETS):
    return {'name': name, 'location': 'Harbor Club', 'location_id': 7, 'url': url, 'tags': ['Jazz'],
            'start_date': start, 'start_time': time, 'end_date': end, 'end_time': ''}


def grouped(rows):
    return {e['name']: [(o[0], o[2]) for o in e['occurrences']]
            for e in group_event_occurrences(rows, 'https://club.example/')}


class GroupingTests(unittest.TestCase):
    def test_the_anniversary_week_is_its_own_event_in_any_order(self):
        rows = [row(SERIES, day) for day in MONDAYS]
        week = row(WEEK, '2027-02-02', '2027-02-07')
        for listing in (rows + [week], [week] + rows, rows[:5] + [week] + rows[5:]):
            self.assertEqual(grouped(listing), {
                SERIES: [(day, '') for day in MONDAYS], WEEK: [('2027-02-02', '2027-02-07')]})

    def test_one_series_date_outside_the_run_is_enough(self):
        self.assertEqual(len(grouped([row(SERIES, '2027-01-11'),
                                      row(WEEK, '2027-02-02', '2027-02-07')])), 2)

    def test_one_engagement_listed_twice_still_groups(self):
        # Every bare date lies inside the run: the show and its performances.
        rows = [row('Harbor Lights', d) for d in ('2027-02-02', '2027-02-04', '2027-02-06')]
        rows.append(row('Harbor Lights: A New Musical', '2027-02-02', '2027-02-07'))
        self.assertEqual(list(grouped(rows)), ['Harbor Lights'])

    def test_a_subtitled_single_date_still_groups(self):
        rows = [row(SERIES, day) for day in MONDAYS]
        rows.append(row('Harbor Jazz Orchestra: Late Set', '2027-03-15'))
        self.assertEqual(list(grouped(rows)), [SERIES])

    def test_an_exhibition_and_its_reception_are_not_judged_here(self):
        self.assertFalse(named_run_beside_series(
            'Small Works', [('2027-02-02', '', '2027-02-20', '')],
            'Small Works: Evening', [('2027-02-25', '6pm', '', '')]))

    def test_dashes_and_nights_past_midnight(self):
        series = [('2027-01-11', '', '', '')]
        self.assertTrue(named_run_beside_series(
            'Pup Night - Harbor', series, 'Pup Night - Harbor – Winter Run',
            [('2027-02-02', '', '2027-02-07', '')]))
        # 10pm to the next day is one night, not a run.
        self.assertFalse(named_run_beside_series(
            'Pup Night', series, 'Pup Night: Raptor', [('2027-02-02', '10pm', '2027-02-03', '')]))
        self.assertFalse(named_run_beside_series(
            'Harbor Jazz', series, WEEK, [('2027-02-02', '', '2027-02-07', '')]))
        self.assertFalse(named_run_beside_series('Harbor', [(None, '', None, '')], 'Harbor: Run', []))


class RunEndTests(unittest.TestCase):
    """The cleanup that clears a season's closing date from each show."""

    def test_a_run_among_other_dates_keeps_its_end(self):
        days = ['2027-01-04', '2027-01-11', '2027-01-18', '2027-02-22']
        rows = [row('Sewing 101', d) for d in days] + [row('Sewing 101', '2027-02-06', '2027-02-07')]
        self.assertIn(('2027-02-06', '2027-02-07'), grouped(rows)['Sewing 101'])

    def test_a_season_end_over_listed_shows_is_still_cleared(self):
        days = ['2027-02-03', '2027-02-04', '2027-02-05', '2027-02-10']
        one = [row('Shifting', '2027-02-02', '2027-02-28')] + [row('Shifting', d) for d in days]
        every = [row('Shifting', d, '2027-02-28') for d in days]
        for rows in (one, every):
            self.assertEqual({end for _start, end in grouped(rows)['Shifting']}, {''})

    def test_one_night_past_midnight_is_still_cleared(self):
        days = ['2027-02-09', '2027-02-16', '2027-02-23']
        rows = [row('Jam', '2027-02-02', '2027-02-03', '11:55pm')] + [
            row('Jam', d, time='11:55pm') for d in days]
        self.assertEqual({end for _start, end in grouped(rows)['Jam']}, {''})


class MergeTests(MergeTestCase):
    def test_the_week_gets_its_own_event_beside_the_live_residency(self):
        club = self.world.location('Harbor Club')
        site = self.world.website('Harbor Club', 'https://club.example/')
        mondays = [(self.world.day(3 + 7 * week), None) for week in range(12)]
        run = (self.world.day(40), None, self.world.day(43))

        def crawl(days_ago, *names):
            result = self.world.crawl(site, days_ago=days_ago)
            for name in names:
                self.world.listing(result, name, mondays if name == SERIES else [run],
                                   url=TICKETS, location_id=club)
            self.world.merge()

        crawl(3, SERIES)
        crawl(2, SERIES, WEEK)
        crawl(1, WEEK, SERIES)
        self.assertEqual([(e['name'], len(e['slots'])) for e in self.world.events()],
                         [(SERIES, 12), (WEEK, 1)])
        self.assertEqual(self.world.rows(
            'SELECT o.start_date, o.end_date FROM event_occurrences o '
            'JOIN events e ON e.id = o.event_id WHERE e.name = %s', (WEEK,)), [(run[0], run[2])])


if __name__ == '__main__':
    unittest.main()
