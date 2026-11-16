import sys
from pathlib import Path
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from event_name_guards import game_program_variant_mismatch
from processor import group_event_occurrences
from merger import are_names_similar


class GameProgramVariantTests(unittest.TestCase):
    def test_generic_and_named_sessions_stay_distinct_in_both_orders(self):
        for first, second in [('RPG SideQuest', 'RPG SideQuest | Business Wizards'),
                              ('MTG PreRelease | Reality Fracture', 'MTG PreRelease | Star Trek'),
                              ('Game Night | Trouble Brewing', 'Game Night | Bad Moon Rising'),
                              ('RPG Night | Black Dice: The Black Dinner', 'RPG Night | Black Dice: Red Red Wine')]:
            for names in ((first, second), (second, first)):
                with self.subTest(names=names):
                    self.assertFalse(are_names_similar(*names))
                    rows = [dict(name=n, location_id=1, location='Game Store', url='https://example.org/calendar',
                                 start_date=d, tags=['Games']) for n,d in zip(names,['2026-10-01','2026-10-08'])]
                    grouped = group_event_occurrences(rows,'https://example.org/calendar')
                    self.assertEqual(len(grouped),2)
                    self.assertEqual([len(x['occurrences']) for x in grouped],[1,1])

    def test_same_subject_punctuation_and_case_variants_match(self):
        for pair in [('RPG Night | Delta Green', 'RPG Night | DELTA GREEN'),
                     ('RPG Night | Café Games', 'RPG Night | Cafe Games'),
                     ('RPG Night | Black Dice: Red Red Wine', 'RPG Night | Black Dice - Red Red Wine')]:
            self.assertFalse(game_program_variant_mismatch(*pair))
            self.assertTrue(are_names_similar(*pair))

    def test_ordinary_title_and_venue_suffix_unaffected(self):
        self.assertFalse(game_program_variant_mismatch('Example Concert', 'Example Concert | Main Hall'))

    def test_repeated_same_named_game_groups_its_dates(self):
        rows=[dict(name='RPG Night | Delta Green',location_id=1,start_date=d) for d in ['2026-10-01','2026-10-08']]
        self.assertEqual(len(group_event_occurrences(rows)[0]['occurrences']),2)


    def test_qualified_head_named_session_stays_distinct(self):
        # Twenty Sided w1030 cr 142785: generic card and a "Spotlight" session
        # share one product URL; the named session must not fold into it.
        generic = '[Gallery Event] RPG SideQuest'
        spot = '[Gallery Event] RPG SideQuest Spotlight | Mindpaths w/ Smitha Nagar'
        for names in ((generic, spot), (spot, generic)):
            with self.subTest(names=names):
                self.assertTrue(game_program_variant_mismatch(*names))
                self.assertFalse(are_names_similar(*names))
                rows = [dict(name=n, location_id=1, location='Twenty Sided Store',
                             url='https://example.org/products/dnd-rpg-sidequest',
                             start_date=d, tags=['Games'])
                        for n, d in zip(names, ['2026-11-14', '2026-11-21'])]
                grouped = group_event_occurrences(rows, 'https://example.org/calendar')
                self.assertEqual(sorted(g['name'] for g in grouped), sorted(names))

    def test_qualified_head_same_subject_still_matches(self):
        self.assertFalse(game_program_variant_mismatch(
            'RPG SideQuest Spotlight | Mindpaths', 'RPG SideQuest | Mindpaths'))
        self.assertFalse(game_program_variant_mismatch(
            '[Gallery Event] RPG SideQuest Spotlight | Mindpaths w/ Smitha Nagar',
            '[Gallery Event] RPG SideQuest | Mindpaths'))
        self.assertTrue(game_program_variant_mismatch(
            'RPG SideQuest | Daggerheart w/ Channce Moffitt', 'RPG SideQuest | D&D Strixhaven w/ Channce Moffitt'))

    def test_head_prefix_needs_gaming_head_and_short_qualifier(self):
        self.assertFalse(game_program_variant_mismatch('Example Concert', 'Example Concert Series | Main Hall'))
        self.assertFalse(game_program_variant_mismatch(
            'RPG Night', 'RPG Night at the Big Old Store | Delta Green'))


if __name__=='__main__':unittest.main()
