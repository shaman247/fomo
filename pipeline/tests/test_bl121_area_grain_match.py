"""BL121 (2026-12-03): a shared AREA row is not a shared venue.

Comedy Village w6043's "New Years Eve Special" (l11882, global alias "Comedy
Village Times Square", 8pm/10pm) twice joined the ball-drop row 280531 "New
Year's Eve in Times Square" (l2693, a generic area row; 6pm/9pm; w1, w1757,
w3524) through the containment tier, and the campus-to-hall refinement then
moved 280531's pin into the comedy club.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import merger  # noqa: E402
from location_containment import LocationContainment  # noqa: E402

TIMES_SQUARE, COMEDY_CLUB, CAMPUS, HALL, FAR_CLUB = 2693, 11882, 493, 248, 7

LOCATIONS = [
    # id, name, address, lat, lng, generic_location
    (TIMES_SQUARE, 'Times Square', 'Times Square, New York, NY 10036', 40.757975, -73.985543, 1),
    (COMEDY_CLUB, 'Comedy Village', '352 W 44th St, New York, NY 10036', 40.759156, -73.991238, 0),
    (CAMPUS, 'Lincoln Center for the Performing Arts', '10 Lincoln Center Plaza', 40.7725, -73.9835, 0),
    (HALL, 'David Geffen Hall at Lincoln Center', '10 Lincoln Center Plaza', 40.7729, -73.9830, 0),
    (FAR_CLUB, 'Some Other Club', '1 Main St', 40.70, -73.90, 0),
]
ALIASES = [(COMEDY_CLUB, 'Comedy Village Times Square'), (CAMPUS, 'Lincoln Center')]
GENERIC = {TIMES_SQUARE}


def containment():
    return LocationContainment(LOCATIONS, ALIASES)


class AreaGrainPairTests(unittest.TestCase):

    def test_area_row_and_a_venue_inside_it_in_either_order(self):
        c = containment()
        self.assertTrue(c.contains(TIMES_SQUARE, COMEDY_CLUB))  # the premise
        self.assertTrue(merger.area_grain_pair(COMEDY_CLUB, TIMES_SQUARE, c, GENERIC))
        self.assertTrue(merger.area_grain_pair(TIMES_SQUARE, COMEDY_CLUB, c, GENERIC))

    def test_campus_and_hall_are_not_an_area_pair(self):
        c = containment()
        self.assertTrue(c.contains(CAMPUS, HALL))
        self.assertFalse(merger.area_grain_pair(HALL, CAMPUS, c, GENERIC))
        self.assertFalse(merger.area_grain_pair(CAMPUS, HALL, c, GENERIC))

    def test_same_unrelated_or_missing_locations(self):
        c = containment()
        self.assertFalse(merger.area_grain_pair(TIMES_SQUARE, TIMES_SQUARE, c, GENERIC))
        self.assertFalse(merger.area_grain_pair(TIMES_SQUARE, FAR_CLUB, c, GENERIC))
        self.assertFalse(merger.area_grain_pair(None, TIMES_SQUARE, c, GENERIC))
        self.assertFalse(merger.area_grain_pair(COMEDY_CLUB, None, c, GENERIC))


class AreaMatchCorroboratedTests(unittest.TestCase):

    def test_occasion_name_overlap_alone_is_not_enough(self):
        # The name tier does accept the pair; that is the bug's entry point.
        self.assertTrue(merger.are_names_similar(
            'New Years Eve Special', "New Year's Eve in Times Square"))
        self.assertFalse(merger.area_match_corroborated(
            'New Years Eve Special', "New Year's Eve in Times Square"))

    def test_equal_or_contained_title(self):
        self.assertTrue(merger.area_match_corroborated(
            'Hallowton Halloween Party at The Loft | NYC Halloween Party',
            'Hallowton Halloween Party at The Loft'))
        self.assertTrue(merger.area_match_corroborated(
            'Park Slope Open Streets: Music in the Air', 'Music in the Air'))
        self.assertTrue(merger.area_match_corroborated(
            "New Year's Eve in Times Square", 'New Year’s Eve in Times Square'))

    def test_shared_slot_or_same_publisher(self):
        self.assertTrue(merger.area_match_corroborated(
            'Greenpoint Summer Guest Series: Chi Ba Bakery',
            'Chi Ba Bakery @ Threes Brewing Greenpoint', shared_slot=True))
        self.assertTrue(merger.area_match_corroborated(
            'New Years Eve Special', "New Year's Eve in Times Square", same_publisher=True))

    def test_empty_titles_do_not_vouch_for_each_other(self):
        self.assertFalse(merger.area_match_corroborated('', ''))
        self.assertFalse(merger.area_match_corroborated(None, 'Trivia'))


class SlotsAgreeTests(unittest.TestCase):

    def test_the_two_new_years_eve_listings_disagree(self):
        comedy = {('2026-12-31', '8pm'), ('2026-12-31', '10pm')}
        ball_drop = {('2026-12-31', '6pm'), ('2026-12-31', '9pm')}
        self.assertFalse(merger.slots_agree(comedy, ball_drop))
        self.assertFalse(merger.slots_agree(ball_drop, comedy))

    def test_same_start_on_a_shared_date(self):
        self.assertTrue(merger.slots_agree(
            {('2026-12-05', '7pm')}, {('2026-11-28', '7pm'), ('2026-12-05', '7pm')}))

    def test_an_untimed_side_cannot_contradict(self):
        # Bartel-Pritchard Square Greenmarket 194144: untimed aggregator row.
        self.assertTrue(merger.slots_agree({('2026-09-23', '')}, {('2026-09-23', '8am')}))
        self.assertTrue(merger.slots_agree({('2026-09-23', '8am')}, {('2026-09-23', '')}))

    def test_other_dates_and_empty_sets(self):
        self.assertFalse(merger.slots_agree({('2026-09-23', '')}, {('2026-09-30', '')}))
        self.assertFalse(merger.slots_agree(set(), {('2026-09-30', '8am')}))
        self.assertFalse(merger.slots_agree({('2026-09-30', '8am')}, ()))


class AreaRefineRepinTests(unittest.TestCase):

    def test_uncorroborated_source_never_moves_an_area_pin_into_its_venue(self):
        # Linked venue or not: w6043 is linked to the club.
        for linked in (set(), {COMEDY_CLUB}):
            self.assertFalse(merger.should_repin_location(
                TIMES_SQUARE, COMEDY_CLUB, linked, containment(), area_refine_ok=False))

    def test_corroborated_source_still_refines_the_area_pin(self):
        self.assertTrue(merger.should_repin_location(
            TIMES_SQUARE, COMEDY_CLUB, set(), containment()))
        self.assertTrue(merger.should_repin_location(
            TIMES_SQUARE, COMEDY_CLUB, set(), containment(), area_refine_ok=True))

    def test_campus_to_hall_refinement_is_unchanged(self):
        self.assertTrue(merger.should_repin_location(CAMPUS, HALL, set(), containment()))

    def test_unpinned_event_still_takes_the_venue(self):
        self.assertTrue(merger.should_repin_location(
            None, COMEDY_CLUB, set(), containment(), area_refine_ok=False))


if __name__ == '__main__':
    unittest.main()
