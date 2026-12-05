"""BL25 (2026-11-17 /fix-over-merged-events): four name and edition gaps.

1. A venue-named colon head ("Top of the Rock: The Traitors Turret on SKYLIFT")
   reduced to its head by `extract_core_title`, then contained in an unrelated
   no-colon program name ("Top of the Rock Holiday Experience").
2. Half-levels ("Salsa On2 Level 3.5" / "Level 2.5") were not levels at all,
   so different rungs of a dance ladder fused.
3. "(Show #N)" showing ordinals stayed in the stored name, so an event holding
   both showings of TV Eye's Winter Showcase was called "(Show #1)".
4. "5 public seats remaining" / "3 spaces remaining" were read as edition
   numbers, so one class split into rows differing only by the live seat count.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import merger
import processor
from session_details import edition_numbers, split_editions


class VenueHeadVsProgramName(unittest.TestCase):
    TRAITORS = 'Top of the Rock: The Traitors Turret on SKYLIFT'

    def test_unrelated_program_under_a_venue_head_does_not_match(self):
        for a, b in [('Top of the Rock Holiday Experience', self.TRAITORS),
                     (self.TRAITORS, 'Top of the Rock Holiday Experience')]:
            self.assertFalse(merger.are_names_similar(a, b))

    def test_head_at_venue_listing_still_matches(self):
        self.assertTrue(merger.are_names_similar(
            'Top of the Rock at Rockefeller Center', self.TRAITORS))

    def test_bare_head_still_matches(self):
        self.assertTrue(merger.are_names_similar('Top of the Rock', self.TRAITORS))

    def test_program_named_by_the_subtitle_still_matches(self):
        self.assertTrue(merger.are_names_similar(
            'Top of the Rock Traitors Turret', self.TRAITORS))
        self.assertTrue(merger.are_names_similar(
            'Early Literacy Lapsit Storytime for Babies',
            'Early Literacy: Lapsit Storytime'))


class HalfLevels(unittest.TestCase):
    def test_half_level_is_a_level(self):
        self.assertEqual(merger._explicit_numbered_level('Salsa “On2” Level 3.5'), 3.5)
        self.assertEqual(merger._explicit_numbered_level('Salsa Level 2.5 (Tuesdays)'), 2.5)

    def test_half_levels_differ_from_each_other_and_from_whole_levels(self):
        for a, b in [('Salsa “On2” Level 3.5', 'Salsa “On2” Level 2.5'),
                     ('Salsa “On2” Level 2.5', 'Salsa “On2” Level 2'),
                     ('Salsa “On2” Level 3.5', 'Salsa “On2” Level 1')]:
            with self.subTest(a=a, b=b):
                self.assertTrue(merger._numbered_levels_differ(a, b))
                self.assertFalse(merger.are_names_similar(a, b))

    def test_same_half_level_still_matches(self):
        self.assertTrue(merger.are_names_similar('Salsa “On2” Level 2.5',
                                                 'Salsa On2 Level 2.5'))

    def test_other_decimals_stay_ambiguous(self):
        for label in ['Level 1.25', 'Level 2.0.1', 'Level 2.5+', 'Level 2.5/3']:
            with self.subTest(label=label):
                self.assertIsNone(merger._explicit_numbered_level('Swing ' + label))


class ShowOrdinalSuffix(unittest.TestCase):
    def test_trailing_show_ordinal_is_stripped(self):
        for raw in ['Rising Stars Music School 2026 Winter Showcase (Show #1)',
                    'Rising Stars Music School 2026 Winter Showcase (Show #2)',
                    'Rising Stars Music School 2026 Winter Showcase (show 2)',
                    'Rising Stars Music School 2026 Winter Showcase [Show #3]']:
            with self.subTest(raw=raw):
                self.assertEqual(processor.strip_showing_ordinal(raw),
                                 'Rising Stars Music School 2026 Winter Showcase')

    def test_show_ordinal_with_only_date_and_time_is_stripped(self):
        self.assertEqual(processor.strip_showing_ordinal(
            "Columbia UnTapped: Jammin' (Show #2 - 11/22 - 6PM)"), "Columbia UnTapped: Jammin'")

    def test_episode_numbers_and_other_suffixes_stay(self):
        for name in ['Another Rap Show #19 @ Secret Pour', 'PSFC Performance Series: Show #19',
                     'Nutcracker Show 2', 'Oh, Kentucky! Workshop - Show 1',
                     'Rocky Horror Picture Show (Late Show 21+)',
                     'Showcase (Show #2: Jazz Ensemble)', '(Show #1)']:
            with self.subTest(name=name):
                self.assertEqual(processor.strip_showing_ordinal(name), name)

    def test_two_showings_group_under_one_name(self):
        base = dict(location='TV Eye', location_id=7, sublocation='', description='Showcase.',
                    start_time='7pm', end_date='', end_time='', tags=['Music'])
        rows = [dict(base, name=processor.strip_showing_ordinal(
                    f'Rising Stars Music School 2026 Winter Showcase (Show #{n})'),
                    start_date=f'2026-12-0{n}', url=f'https://example.org/show-{n}')
                for n in (1, 2)]
        grouped = processor.group_event_occurrences(rows)
        self.assertEqual(['Rising Stars Music School 2026 Winter Showcase'],
                         [g['name'] for g in grouped])


class SeatCountNoise(unittest.TestCase):
    def test_qualified_seat_and_space_counts_are_noise(self):
        for text in ['Cook with us. 5 public seats remaining.', '3 spaces remaining',
                     '2 openings left', '4 open spots available', '1 space left!',
                     'Only 6 seats remaining', '10 spots remaining']:
            with self.subTest(text=text):
                self.assertEqual(edition_numbers(text), frozenset())

    def test_real_edition_numbers_survive(self):
        self.assertEqual(edition_numbers('Tickets are $35. Ages 8-12. A 6-class series.'),
                         frozenset({'35', '8', '12', '6'}))
        self.assertEqual(edition_numbers('Vol. 2 of the mixtape series.'), frozenset({'2'}))
        self.assertEqual(edition_numbers('Limited to 12 students.'), frozenset({'12'}))
        self.assertEqual(edition_numbers('$20 physical tickets available.'), frozenset({'20'}))
        self.assertEqual(edition_numbers('Holds 40 seats; ages 21+.'), frozenset({'40', '21'}))

    def test_seat_count_variants_are_one_edition(self):
        def row(description, start_date):
            return dict(description=description, start_date=start_date)
        rows = [row('Pasta class. Tickets $95. 5 public seats remaining.', '2026-12-01'),
                row('Pasta class. Tickets $95. 2 public seats remaining.', '2026-12-08'),
                row('Pasta class. Tickets $95. 3 spaces remaining.', '2026-12-15')]
        self.assertIsNone(split_editions(rows))


if __name__ == '__main__':
    unittest.main()
