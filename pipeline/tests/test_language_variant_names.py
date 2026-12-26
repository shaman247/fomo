"""One program offered in two languages must stay two listings.

Regression 2026-09-29: "Saturday Guided Tours in English Language" met "... in
Mandarin Chinese Language" through the asymmetric-containment tier and folded
into one event, losing the English tour's own slot.
"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from event_name_guards import language_variant_mismatch
from merge_harness import MergeTestCase
import merger

ENGLISH = 'Saturday Guided Tours in English Language'
MANDARIN = 'Saturday Guided Tours in Mandarin Chinese Language'


class LanguageVariantNames(unittest.TestCase):
    def test_different_languages_do_not_match_either_order(self):
        for a, b in [
                (MANDARIN, ENGLISH),
                ('Closing Doors, Please (Chinese Language)', 'Closing Doors, Please (Spanish Language)'),
                ('In Person English Conversation Hour', 'En Español: In Person Conversation Hour'),
                ('Museum Tour in Mandarin', 'Museum Tour in Cantonese'),
                ('Museum Tour in ASL', 'Museum Tour in English'),
                ('Museum Tour in English (ASL interpreted)', 'Museum Tour in Spanish (ASL interpreted)')]:
            for left, right in ((a, b), (b, a)):
                with self.subTest(left=left, right=right):
                    self.assertTrue(merger.is_false_positive(left, right))
                    self.assertFalse(merger.are_names_similar(left, right))
                    self.assertFalse(merger.same_capture_names_related(left, right))

    def test_overlapping_unstated_and_subtitle_languages_stay_compatible(self):
        for a, b in [
                ('Guided Tour in Mandarin Chinese', 'Guided Tour in Chinese'),
                ('Guided Tour in Mandarin', 'Guided Tour in Chinese'),
                ('Parasite (Korean w/ English subtitles)', 'Parasite (Korean)'),
                ('Parasite (English Subtitles)', 'Parasite (Korean)'),
                ('Parasite [Open Cap/Eng Sub]', 'Parasite (Korean)'),
                ('Story Time in Spanish', 'Bilingual Story Time (English/Spanish)'),
                ('Saturday Guided Tours', ENGLISH),
                ('Cuentos en Español', 'Cuentos en Espanol (Spanish)'),
                ('', ENGLISH)]:
            with self.subTest(a=a, b=b):
                self.assertFalse(language_variant_mismatch(a, b))
                self.assertFalse(language_variant_mismatch(b, a))
        self.assertTrue(merger.are_names_similar(ENGLISH, 'Saturday Guided Tours in English'))


class LanguageVariantMerge(MergeTestCase):
    def test_the_second_language_gets_its_own_event(self):
        world = self.world
        house, day = world.location('Old House'), world.day(6)
        site = world.website('Old House', 'https://house.test/events', locations=[house])
        for name, start, page in ((ENGLISH, '11am', 'saturday'), (MANDARIN, '12pm', 'chinese')) * 2:
            world.listing(world.crawl(site), name, [(day, start)], location_id=house,
                          location_name='Old House', url=f'https://house.test/e/{page}')
            world.merge()
        self.assertEqual([(e['name'], e['slots'], len(e['sources'])) for e in world.events()],
                         [(ENGLISH, [(day, '11am')], 2), (MANDARIN, [(day, '12pm')], 2)])


if __name__ == '__main__':
    unittest.main()
