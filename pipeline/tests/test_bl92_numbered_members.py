"""BL102 symbol-graded levels in the merger, and the BL92 numbered-member finding.

BL102: Everyone Yoga (w6454) grades "Rebuild Class (Mat Pilates 🔥)" by the
number of flames; every name normalizer drops the emoji, so the merger read
the three levels as one title (event 325590 holds all three).

BL92 (measured 2026-11-20, not landed): The PIT's "New York Musical Comedy
Festival Show 1" … "Show 8" fused because a trailing member number never
separates two listings of one capture. A rule that did so was replayed over
30 days (97,019 crawl_events): 68 links changed and nearly all were numbered
performances, slots, sessions or episodes of ONE program ("La Cocina
Performance #4" vs "La Cocina", "Open Pottery Wheel: Slot 1/2", "Video
Vortex: Mystery Transmission 042"). The festival's shows carried the same
description as the festival page, so nothing in the capture tells them apart
from a theatre run. These tests pin the current behaviour.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import merger
from test_bl25_same_capture_partition import run_merge


class NumberedPerformancesStayOneProgramTest(unittest.TestCase):

    def test_numbered_performances_of_a_run_stay_related(self):
        self.assertTrue(merger.same_capture_names_related('La Cocina Performance #4', 'La Cocina'))
        self.assertTrue(merger.same_capture_names_related(
            'La Cocina Performance #4', 'La Cocina Performance #5'))
        self.assertTrue(merger.same_capture_names_related(
            'Open Pottery Wheel: Slot 1', 'Open Pottery Wheel: Slot 2', 'Open Pottery Wheel'))


class SymbolLevelMergerTest(unittest.TestCase):
    LEVELS = ('Rebuild Class (Mat Pilates 🔥)', 'Rebuild Class (Mat Pilates 🔥🔥)',
              'Rebuild Class (Mat Pilates 🔥🔥🔥)')

    def test_levels_are_not_similar(self):
        for a in self.LEVELS:
            for b in self.LEVELS:
                if a != b:
                    self.assertTrue(merger.is_false_positive(a, b))
                    self.assertFalse(merger.are_names_similar(a, b))
                    self.assertFalse(merger.same_capture_names_related(a, b))

    def test_decoration_still_matches(self):
        self.assertTrue(merger.are_names_similar('🎄 Holiday Market', 'Holiday Market'))
        self.assertTrue(merger.same_capture_names_related('🎄 Holiday Market', 'Holiday Market'))
        self.assertFalse(merger.is_false_positive('🔥 Hot Night 🔥', '🔥 Hot Night'))

    def test_url_tier_does_not_hand_a_level_to_the_fused_row(self):
        # 325590 "…🔥" holds every level's Momence page after the 11-19 fusion.
        url = 'https://momence.com/s/143078989'
        key = (6454, merger.normalize_url_for_identity(url))
        holder = {'id': 325590, 'name': self.LEVELS[0], 'slots': {('2026-12-02', '7pm')},
                  'location_id': 1, 'suppressed': False}
        args = (url, 6454, 1, {('2026-12-02', '7pm')}, {key: [holder]}, {key: 1}, set(), {})
        self.assertIsNone(merger._match_by_url_identity(self.LEVELS[1], *args))
        self.assertEqual(merger._match_by_url_identity(self.LEVELS[0], *args), 325590)

    def test_levels_get_their_own_events(self):
        momence = 'https://momence.com/s/'
        links, created = run_merge([(1, self.LEVELS[0], momence + '1'),
                                    (2, self.LEVELS[1], momence + '2'),
                                    (3, self.LEVELS[2], momence + '3')])
        self.assertEqual(len(created), 3, created)

    def test_levels_leave_the_fused_row(self):
        momence = 'https://momence.com/s/'
        links, created = run_merge([(2, self.LEVELS[1], momence + '2'),
                                    (3, self.LEVELS[2], momence + '3')],
                                   events=[(325590, self.LEVELS[0])])
        self.assertNotIn(325590, links.values())
        self.assertEqual(len(created), 2, created)


if __name__ == '__main__':
    unittest.main()
