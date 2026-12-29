"""BL102: repeated-symbol level markers keep class levels apart in grouping."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import processor
from symbol_levels import symbol_level_mismatch, symbol_runs


class SymbolLevelMismatchTest(unittest.TestCase):
    def test_fire_levels_differ(self):
        one = 'Rebuild Class (Mat Pilates 🔥)'
        two = 'Rebuild Class (Mat Pilates 🔥🔥)'
        three = 'Rebuild Class (Mat Pilates 🔥🔥🔥)'
        self.assertTrue(symbol_level_mismatch(one, two))
        self.assertTrue(symbol_level_mismatch(two, three))
        self.assertTrue(symbol_level_mismatch(one, three))
        self.assertFalse(symbol_level_mismatch(two, two))

    def test_price_and_star_levels(self):
        self.assertTrue(symbol_level_mismatch('Wine Tasting $', 'Wine Tasting $$$'))
        self.assertTrue(symbol_level_mismatch('Hike ★★', 'Hike ★ ★ ★'))

    def test_presentation_selector_and_tone_are_ignored(self):
        self.assertEqual(symbol_runs('Love ❤️❤️'), {'❤': 2})
        self.assertFalse(symbol_level_mismatch('Love ❤️', 'Love ❤'))
        self.assertFalse(symbol_level_mismatch('Yoga 💪🏽', 'Yoga 💪'))

    def test_decoration_does_not_fire(self):
        # Symbol on one side only.
        self.assertFalse(symbol_level_mismatch('🎄 Holiday Market', 'Holiday Market'))
        # Bookends: the longest run is 1 on both sides.
        self.assertFalse(symbol_level_mismatch('🔥 Hot Night 🔥', '🔥 Hot Night'))
        # Different symbols.
        self.assertFalse(symbol_level_mismatch('Repower 🍑', 'Repower 🔥🔥'))
        # Punctuation is not a level marker.
        self.assertFalse(symbol_level_mismatch('Party!', 'Party!!!'))
        self.assertFalse(symbol_level_mismatch('Show*', 'Show**'))


def _row(name, date, url):
    return {'name': name, 'start_date': date, 'start_time': '7:00 PM',
            'end_date': '', 'end_time': '', 'url': url,
            'location': 'Everyone Yoga NYC', 'location_id': 1,
            'description': 'Mat pilates.', 'tags': ['Pilates']}


class GroupingKeepsLevelsTest(unittest.TestCase):
    def test_levels_stay_separate_groups(self):
        rows = [
            _row('Rebuild Class (Mat Pilates 🔥)', '2026-12-01', 'https://momence.com/s/1'),
            _row('Rebuild Class (Mat Pilates 🔥🔥)', '2026-12-02', 'https://momence.com/s/2'),
            _row('Rebuild Class (Mat Pilates 🔥🔥)', '2026-12-09', 'https://momence.com/s/2'),
            _row('Rebuild Class (Mat Pilates 🔥🔥🔥)', '2026-12-03', 'https://momence.com/s/3'),
        ]
        events = processor.group_event_occurrences(rows, 'https://momence.com/x')
        by_name = {e['name']: len(e['occurrences']) for e in events}
        self.assertEqual(by_name, {
            'Rebuild Class (Mat Pilates 🔥)': 1,
            'Rebuild Class (Mat Pilates 🔥🔥)': 2,
            'Rebuild Class (Mat Pilates 🔥🔥🔥)': 1,
        })

    def test_decorated_twin_still_groups(self):
        rows = [
            _row('🎄 Holiday Market', '2026-12-01', 'https://example.org/m'),
            _row('Holiday Market', '2026-12-02', 'https://example.org/m'),
        ]
        events = processor.group_event_occurrences(rows, 'https://example.org/')
        self.assertEqual(len(events), 1)
        self.assertEqual(len(events[0]['occurrences']), 2)


if __name__ == '__main__':
    unittest.main()
