"""Open-ended copies of timed slots collapse at grouping (2026-11-12).

Art Studio NY (w6356) listings print "1pm" on the card and "1pm - 3pm" in the
detail block, so one crawl_event carried [d, 1pm, '', ''] beside
[d, 1pm, '', '3pm']. The merger's (date, start, end_date) dedupe collapses
that for an existing event, but a new event stored both rows.

Run: ./venv/bin/python pipeline/tests/test_open_ended_slot_copies.py
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from processor import group_event_occurrences, drop_open_ended_copies

NAME = 'Fear-Free Beginners Drawing Class (in-Person/ W. 72 Nyc Art Studio)'
URL = 'https://theartstudiony.com/class/beginners-drawing'


def _row(date, start, end):
    return {'name': NAME, 'location': 'The Art Studio NY', 'location_id': 1, 'url': URL,
            'start_date': date, 'start_time': start, 'end_date': '', 'end_time': end}


class TestDropOpenEndedCopies(unittest.TestCase):
    def test_open_ended_copy_dropped(self):
        occ = [['2026-11-16', '1pm', '', ''], ['2026-11-16', '1pm', '', '3pm']]
        self.assertEqual(drop_open_ended_copies(occ), [['2026-11-16', '1pm', '', '3pm']])

    def test_lone_open_ended_slot_kept(self):
        occ = [['2026-11-16', '1pm', '', ''], ['2026-11-17', '11am', '', '12:30pm']]
        self.assertEqual(drop_open_ended_copies(occ), occ)

    def test_untimed_and_other_start_kept(self):
        occ = [['2026-11-16', '', '', ''], ['2026-11-16', '2pm', '', ''],
               ['2026-11-16', '1pm', '', '3pm']]
        self.assertEqual(drop_open_ended_copies(occ), occ)

    def test_different_end_date_kept(self):
        occ = [['2026-11-16', '1pm', '2026-11-18', ''], ['2026-11-16', '1pm', '', '3pm']]
        self.assertEqual(drop_open_ended_copies(occ), occ)


class TestGrouping(unittest.TestCase):
    def test_grouped_event_has_timed_slots_only(self):
        rows = [_row('2026-11-16', '1pm', ''), _row('2026-11-17', '11am', ''),
                _row('2026-11-16', '1pm', '3pm'), _row('2026-11-17', '11am', '12:30pm')]
        grouped = group_event_occurrences(rows, source_url=URL)
        self.assertEqual(len(grouped), 1)
        self.assertEqual(sorted(map(tuple, grouped[0]['occurrences'])),
                         [('2026-11-16', '1pm', '', '3pm'), ('2026-11-17', '11am', '', '12:30pm')])


if __name__ == '__main__':
    unittest.main()
