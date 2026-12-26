"""The committed city config agrees with itself: browse topics, parents and holiday windows."""
import sys
import unittest
from datetime import date
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'pipeline'))
import extractor
import occasion_tags as ot

CONFIG = yaml.safe_load((ROOT / 'config' / 'nyc.yaml').read_text())
POLICY = CONFIG['tag_hierarchy']
PARENTS = POLICY['parents']['event']
ROOTS = CONFIG['frontend']['filter_roots']
FACETS = {'Accessibility', 'Age', 'Free', 'Occasion', 'Virtual'}
# Dates a season window must hold, first and last over 2026-2030.
HOLIDAYS = {
    'Easter': [date(2027, 3, 28), date(2027, 5, 2), date(2029, 4, 1), date(2030, 4, 21)],
    'Hanukkah': [date(2026, 12, 4), date(2027, 12, 25), date(2028, 1, 1), date(2029, 12, 1)],
    'Diwali': [date(2026, 11, 8), date(2028, 10, 17), date(2030, 10, 26)],
    'Kwanzaa': [date(2026, 12, 26), date(2027, 1, 1)],
    'Thanksgiving': [date(2026, 11, 26), date(2030, 11, 28)],
    'Mothers Day': [date(2027, 5, 9), date(2028, 5, 14)],
    'Fathers Day': [date(2026, 6, 21), date(2027, 6, 20)],
    'Memorial Day': [date(2027, 5, 31), date(2028, 5, 29)],
    'Labor Day': [date(2026, 9, 7), date(2027, 9, 6)],
}


class ShippedTagConfigTests(unittest.TestCase):
    def test_browse_topics(self):
        self.assertLessEqual({'Accessibility', 'Food', 'Nature', 'Occasion'}, set(ROOTS['tag']))
        self.assertIn('Arena', ROOTS['venue'])

    def test_a_browse_topic_has_no_parent(self):
        self.assertEqual({n: p for n, p in PARENTS.items() if n in ROOTS['tag'] and p}, {})
        venue = CONFIG['venue_taxonomy']['parents']
        self.assertEqual({n: p for n, p in venue.items() if n in ROOTS['venue'] and p}, {})

    def test_topics_that_are_not_true_of_every_member_stay_cut(self):
        for child, topic in (('Holiday', 'Community'), ('New Years Eve', 'Nightlife'), ('Sing Along', 'Family'),
                             ('Scavenger Hunt', 'Family'), ('Professional Development', 'Community')):
            self.assertNotIn(topic, PARENTS[child], child)

    def test_dated_occasions_reach_occasion(self):
        for name in POLICY['occasion_seasons']:
            seen, stack = set(), [name]
            while stack:
                for parent in PARENTS.get(stack.pop(), []):
                    if parent not in seen:
                        seen.add(parent)
                        stack.append(parent)
            # Holiday sits under Occasion in the database; the pins name one or the other.
            self.assertTrue(seen & {'Holiday', 'Occasion'}, name)

    def test_season_windows_hold_the_real_dates(self):
        seasons = {s.name: s for s in ot.seasons(CONFIG).values()}
        for name, days in HOLIDAYS.items():
            for day in days:
                self.assertTrue(ot.in_season([(day, day)], seasons[name], day), f'{name} {day}')

    def test_extraction_prompts_offer_the_city_topics(self):
        topics = ', '.join(t for t in ROOTS['tag'] if t not in FACETS)
        self.assertIn(f'({topics})', extractor.HASHTAGS_FIELD_DESCRIPTION)
        templates = extractor.prompt_templates()
        for name in ('VISION_INSTRUCTIONS_TEMPLATE', 'ENRICHMENT_PROMPT_TEMPLATE', 'SINGLE_PROMPT_TEMPLATE'):
            self.assertIn(f'({topics})', templates[name], name)
        self.assertFalse([n for n, text in templates.items() if '<<' in text])


if __name__ == '__main__':
    unittest.main()
