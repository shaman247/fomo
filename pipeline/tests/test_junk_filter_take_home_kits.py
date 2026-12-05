"""Tests for the take-home-kit and program-deadline rules in is_obvious_non_event.

Libraries publish "Grab & Go" / "Take-Home" kit rows (patrons pick up a craft
kit and do it at home) and "<program> Ends!" submit-your-logs reminders as
calendar events. Nobody attends either. Three kit rows (219397, 219412,
219497) and one deadline row (219452) reached `events` from w3530 (BCCLS) on
2026-08-14 and were only caught downstream by the event-type classifier.

Verified over all 188,480 events: the kit rule fires 105 times, every one a
genuine kit distribution, 0 false positives; the deadline rule fires exactly
once (219452 itself). A third pattern from the same batch — names ending in
"Room <n>" for library room-booking rows — was REJECTED; see
TestRoomSuffixStaysUnfiltered.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from processor import is_obvious_non_event


class TestTakeHomeKitDistributions(unittest.TestCase):
    def test_teen_grab_and_go_craft(self):
        # e219397 — the row that motivated the rule.
        self.assertTrue(is_obvious_non_event(
            'TEEN Grab & Go: Books Paint by Numbers',
            'Beat the summer heat with an easy paint by numbers craft to the '
            'theme of the library with cute books designs! Due to limited '
            'supplies please register for this craft! We only hold kits for a '
            'week.'))

    def test_adult_take_home_craft(self):
        # e219412.
        self.assertTrue(is_obvious_non_event(
            'Adult Take-Home Craft',
            'Relax and have fun with a craft kit provided by your pals at the '
            'library! Registration required.'))

    def test_take_home_kit_pickup(self):
        # e219497.
        self.assertTrue(is_obvious_non_event(
            'J Summer Take Home Kit #4: Bead Bracelet',
            'Stop by the Youth Services Desk to pick up a kit while supplies '
            'last.'))

    def test_grab_and_go_spelling_variants(self):
        for name in ('Grab and Go Crafts', 'Kids Create: Grab n Go',
                     'Grab & Go: Origami Stars'):
            with self.subTest(name=name):
                self.assertTrue(is_obvious_non_event(
                    name, 'Pick up a craft kit at the desk, available while '
                          'supplies last.'))

    def test_real_class_that_sends_plants_home_survives(self):
        """The veto spares in-person programming that ends with a takeaway.

        e69813 "Indoor Spring: Learn Grow and Take Home Plants" is a real
        4-session class; `session` / `join us` veto the drop.
        """
        self.assertFalse(is_obvious_non_event(
            'Indoor Spring: Learn Grow and Take Home Plants',
            'To celebrate the arrival of spring, we invite you to join us for '
            'this 4-session series on houseplant care. Take home a plant kit '
            'at the final session.'))

    def test_object_word_alone_now_corroborates(self):
        """The two corroboration gates are an OR since 2026-09-15.

        e90567 "Grab & Go: Blackout Poetry Kits" was the documented "known safe
        miss" of the AND version — the name names the object, the body is just
        the activity blurb. It is a genuine kit pickup and now fires.
        """
        self.assertTrue(is_obvious_non_event(
            'Grab & Go: Blackout Poetry Kits',
            'Celebrate National Poetry Month by composing a poem of your own!'))

    def test_pickup_language_alone_now_corroborates(self):
        """The other half of the same OR: no kit/craft word, but a real pickup.

        e44157 / e177718 "Crestwood Month Long Puzzle Grab & Go" — you collect a
        jigsaw from the branch and take it home; nobody attends anything.
        """
        self.assertTrue(is_obvious_non_event(
            'Crestwood Month Long Puzzle Grab & Go',
            'Visit the Crestwood Library anytime during March to pick up a '
            'jigsaw or word puzzle.'))

    def test_neither_gate_still_falls_through(self):
        """An idiomatic name with a body that names neither object nor pickup."""
        self.assertFalse(is_obvious_non_event(
            'Grab & Go: Polar Bear Day',
            'Celebrate International Polar Bear Day with us at the branch.'))

    def test_needs_a_description(self):
        self.assertFalse(is_obvious_non_event('Adult Take-Home Craft', ''))


class TestTakeHomeKitWidening20260817(unittest.TestCase):
    """The 2026-08-16 classification pass found e221467 "Take-n-Make!" (w3,
    Roosevelt Island Library) slipping the arm two different ways.

    (a) The name idiom list could not match a HYPHENATED separator, so the whole
        "Take-n-Make" / "Grab-and-Go" / "Grab 'n Go" family fell through, as did
        "Take & Make" / "Take & Create" — the same libraries' other house style.
    (b) `join us` was an absolute veto, and e221467's body opens with the
        branch's stock invitation before describing a plain kit pickup.

    Re-measured over all 191,070 events + 134,254 crawl_events (21d): 14 net-new
    events (1 live, a correct kill), 4 net-new crawl_events, every one a library
    kit pickup. 0 false positives, 0 reviewed-and-kept. Nothing the previous arm
    caught is lost.
    """

    def test_take_n_make_the_row_that_motivated_the_widening(self):
        # e221467.
        self.assertTrue(is_obvious_non_event(
            'Take-n-Make!',
            'Join us at the Roosevelt Island Library World Cup Celebration to '
            'pick up some fun craft materials to take home while supplies '
            'last!'))

    def test_hyphenated_and_take_verb_name_variants(self):
        cases = [
            'Take-n-Make!',
            'Take & Make: Mini Plushie',
            'Take and Make: Seashell Tic Tac Toe',
            'Take n Make: Adult Craft',
            'Take & Create: D.I.Y. Postcard Kits',
            "Grab 'n Go: Edible Olympic Torches",
            'Grab-and-Go Craft: 3-D Paper Frogs',
            'Kids Create Grab-and-Go: Sticker by Number',
        ]
        for name in cases:
            with self.subTest(name=name):
                self.assertTrue(is_obvious_non_event(
                    name, 'Pick up a craft kit at the desk while supplies '
                          'last.'))

    def test_join_us_is_only_a_soft_veto(self):
        """`join us` alone no longer rescues a plain pickup..."""
        self.assertTrue(is_obvious_non_event(
            'Take & Make Craft Kit',
            'Join us! Pick up a craft kit at the Reference Desk, first come '
            'first served.'))

    def test_join_us_still_vetoes_without_distribution_language(self):
        """...but it still does when the body names no distribution phrase."""
        self.assertFalse(is_obvious_non_event(
            'Take Home a Craft',
            'Join us for an afternoon of crafting; each attendee gets a kit.'))

    def test_hard_veto_still_absolute(self):
        """The 4-session class the arm was originally tuned around survives even
        though its body now also says "pick up a kit"."""
        self.assertFalse(is_obvious_non_event(
            'Indoor Spring: Learn Grow and Take Home Plants',
            'To celebrate the arrival of spring, we invite you to join us for '
            'this 4-session series on houseplant care. Pick up a plant kit at '
            'the final session while supplies last.'))

    def test_take_verb_family_does_not_overreach(self):
        """The take-<verb> alternation must not match unrelated titles."""
        for name, desc in (
            ('Take Note: Make Music Together',
             'Pick up an instrument and join the community band.'),
            ('Takeout Tuesday',
             'Pick up a craft kit while supplies last.'),
        ):
            with self.subTest(name=name):
                self.assertFalse(is_obvious_non_event(name, desc))


class TestTakeHomeKitWidening20260915(unittest.TestCase):
    """The 2026-09-15 classification pass had to suppress three kit rows by hand.

    All three carried an unmistakable NAME idiom and were lost to the AND
    between the two corroboration gates (see the comment block above
    `_TAKE_HOME_KIT_NAME_RE` in processor.py). The gates are now an OR, the
    object list gained `projects/supplies/materials`, and the DESCRIPTION gate
    also accepts the unambiguous distribution phrases.

    Because an OR lets the loose `take home` idiom leak into real titles, that
    one form is now QUALIFIED — it must sit next to a kit/craft noun. Measured
    over all 223,966 events: 141 -> 211 fires, 70 net-new, 0 lost, every net-new
    row a library kit/giveaway pickup; 40 live in-person craft classes fire 0.
    """

    def test_take_and_make_snail_paper_holder(self):
        # e255947 — fails the object gate, passes on "first come, first serve".
        self.assertTrue(is_obvious_non_event(
            'Take & Make: Snail Paper Holder',
            'This cute snail can keep your papers in order. Just in time for '
            'back to school! Available first come, first serve.'))

    def test_grab_and_create_take_home_craft(self):
        # e256046 — passes the object gate on its own name, body says nothing.
        self.assertTrue(is_obvious_non_event(
            'Grab and Create - Take Home Craft: Bottle Top Castanets',
            'Grab & Create bottle top castanets. For children of all ages.'))

    def test_building_blocks_grab_and_go(self):
        # e256047 — "Projects"/"building blocks", not kit/craft.
        self.assertTrue(is_obvious_non_event(
            'Kids Mini Animal Building Blocks Grab & Go',
            'Choose an animal to create out of building blocks (similar to '
            'LEGO blocks). Projects are available for pick up starting at '
            '10AM and the last day to pick up is October 4.'))

    def test_widened_object_words(self):
        for body in (
            'Pick up your project at the desk.',
            'All supplies will be provided at the branch desk.',
            'Come grab some materials while they last.',
        ):
            with self.subTest(body=body):
                self.assertTrue(is_obvious_non_event('Teens Grab & Go', body))

    def test_unqualified_take_home_is_a_verb_phrase_not_the_idiom(self):
        """The qualification is what spares these three LIVE/real rows.

        e222900 + e251249 are a real in-person build class (a "paint and sip but
        with robots"); e182315 is a real community swap. All three were killed
        by the unqualified `take[\\s-]?home` idiom once the gates were OR'd.
        """
        self.assertFalse(is_obvious_non_event(
            'Build a happy little robot that draws (and take home)',
            "No robot or technical experience needed! It's a paint and sip but "
            'with robots. You will be given all parts and motors and use '
            'popsicle sticks, motors, tape, and good vibes to make a little '
            'robot. At the end of the night you can take home your creation.'))
        self.assertFalse(is_obvious_non_event(
            'Build a Happy Little Robot That Draws (and Take Home)',
            'Participants build a small drawing robot using popsicle sticks, '
            'motors, tape, and other provided materials, then take it home.'))
        self.assertFalse(is_obvious_non_event(
            'Gratis Grove Presents - a Free Community Swap Where You Can '
            'Donate, Browse, and Take Home Clothing, Household Good, and More.',
            'A free community swap where you can donate, browse, and take home '
            'clothing, household goods, and more. It is open to everyone.'))

    def test_qualified_take_home_still_fires(self):
        for name in ('May Take Home Craft',
                     'STEAM Take Home Kit: A Message To The Future',
                     'Take Home Craft: Earth Day Daisies',
                     'Take and Make - Refrigerator Pickles'):
            with self.subTest(name=name):
                self.assertTrue(is_obvious_non_event(
                    name, 'Pick up a bag of supplies at the desk while they '
                          'last.'))

    def test_drop_in_for_vetoes_but_drop_in_and_pick_up_does_not(self):
        """"Drop in FOR" is an attendance invitation (e195171, spared)..."""
        self.assertFalse(is_obvious_non_event(
            'Teen DIY: Grab & Go Craft Bag',
            'Calling all teens! Drop in for a fun craft with us here at '
            'Jamaica Bay where we will be giving out grab and go craft bags '
            "filled with all the supplies you'll need."))
        # ...while "drop in AND pick up" is pickup language (e155311, filtered).
        self.assertTrue(is_obvious_non_event(
            'Teen DIY: Summer Reading Grab & Go Ceramic Magnet Kit',
            'Calling all teens! Drop in and pick up a grab-and-go kit '
            'containing a summer-themed ceramic magnet to paint at home.'))

    def test_a_description_is_still_required(self):
        self.assertFalse(is_obvious_non_event('Take Home Craft Kit', ''))


class TestProgramDeadlineNotices(unittest.TestCase):
    def test_summer_reading_logs_deadline(self):
        # e219452 — the row that motivated the rule.
        self.assertTrue(is_obvious_non_event(
            'Kids Summer Reading Ends!',
            "Thank you to all that participated in our 2026 Youth Summer "
            "Reading Program! If you haven't already: Please SUBMIT all "
            "Summer Reading logs by AUGUST 17! (even if they aren't fully "
            "completed)."))

    def test_a_film_titled_it_ends_survives(self):
        """The program-noun name gate is load-bearing: `ends$` alone matched
        the film "It Ends" seven times over the events table."""
        self.assertFalse(is_obvious_non_event(
            'It Ends',
            'A group of recent grads head out on a late night drive for grub. '
            'Submit to the terror. Last day to catch it on the big screen.'))

    def test_end_of_program_party_survives(self):
        self.assertFalse(is_obvious_non_event(
            'Summer Reading Ends!',
            'Celebrate the end of summer reading! Join us for an ice cream '
            'party — submit your logs at the door and prizes awarded.'))

    def test_echo_description_now_fires(self):
        """REVERSED 2026-08-15 by the room-booking batch (block 5).

        This assertion used to pin e214118 "Summer Reading Ends!" / "SUMMER
        READING ENDS!" as an accepted miss, on the grounds that an echoed body
        carries no deadline signal. The room-booking work re-measured the name
        gate over all 188,480 events and found only 2 rows where it matches and
        the body adds nothing — e214118 and e211149, both w3530, both junk — so
        `_description_adds_nothing` was added as a second corroboration path
        alongside the deadline-language gate.
        """
        self.assertTrue(is_obvious_non_event(
            'Summer Reading Ends!', 'SUMMER READING ENDS!'))
        self.assertTrue(is_obvious_non_event(
            'Summer Reading Ends', 'No description available.'))


class TestRoomSuffixStaysUnfiltered(unittest.TestCase):
    """Room-booking rows named after the room were considered and REJECTED.

    e219431 "Historical Society Room II" (a w3530 room booking) motivated a
    "name ends in Room <n>" pattern. Audited over all 188,480 events: 248 name
    matches, overwhelmingly REAL events — "... in the Listening Room"
    performances, "Rosa Perreo at The Onyx Room" (blank description, would
    have fired), "Marvin's Room" (film), escape rooms. Bare-org-name bookings
    ("Historial Society") are shapeless. Both stay manual suppressions; these
    tests pin the rejection so a future change has to confront it.
    """

    def test_real_events_ending_in_room_pass_through(self):
        cases = [
            ('Rosa Perreo At The Onyx Room',
             'An intimate reggaeton and perreo party inside the Onyx Room.'),
            ('Live Operator Hours: Featuring Laraaji in the Listening Room',
             'Musician and mystic Laraaji activates the immersive sound '
             'installation.'),
            ('Rosa Perreo at The Onyx Room', ''),
            ('Teen Escape Room',
             'Work together with other teens to solve puzzles and unlock '
             'clues.'),
        ]
        for name, desc in cases:
            with self.subTest(name=name):
                self.assertFalse(is_obvious_non_event(name, desc))

    def test_the_actual_room_booking_rows_also_pass_through(self):
        """Documents the accepted miss: these ARE junk but stay unfiltered."""
        self.assertFalse(is_obvious_non_event(
            'Historical Society Room II', 'Historical Society Room II'))
        self.assertFalse(is_obvious_non_event(
            'Historial Society', 'No description available.'))


class TestUnqualifiedIdiomNeedsNoCorroboration(unittest.TestCase):
    """2026-11-27: grab-&-go / take-&-make names fire on any real body.

    NENPL (w6015) LibraryCalendar cards carry only an eligibility line as the
    body, and two Queens rows only restate the craft; none says kit or pickup.
    """

    def test_nenpl_take_and_make_eligibility_body(self):
        # e340809 / e340812.
        for name, desc in (
                ('Suncatcher Wind Chime - Take and Make',
                 'Teens in Grades 6-12. NENPL cardholders only.'),
                ('Reverse Painted Sunset - Take and Make',
                 'Teens in Grades 6-12. Open to NENPL cardholders only.')):
            with self.subTest(name=name):
                self.assertTrue(is_obvious_non_event(name, desc))

    def test_grab_and_go_craft_restated_in_body(self):
        # e233001 / e315943.
        self.assertTrue(is_obvious_non_event(
            'Grab & Go No Sew Yarn Ghosts',
            'Make grab & go no-sew yarn ghosts. No registration required.'))
        self.assertTrue(is_obvious_non_event(
            'Take & Make: Snowman Bottlecap Picture',
            'Create a snowman using bottlecaps and embellishments on recycled '
            'cardboard.'))

    def test_session_veto_still_spares_an_in_library_program(self):
        # e284540: a Fun Fridays session, not a pickup.
        self.assertFalse(is_obvious_non_event(
            'Fun Fridays: Grab & Go Craft',
            "Grab & Go Craft session of Glen Oaks Library's Fun Fridays "
            "children's program. Open to all ages."))

    def test_bare_idiom_without_a_body_stays_out(self):
        self.assertFalse(is_obvious_non_event(
            'Unicorn Bank - Take and Make', 'No description available.'))

    def test_loose_take_home_verb_phrase_still_needs_its_noun(self):
        self.assertFalse(is_obvious_non_event(
            'Build a happy little robot that draws (and take home)',
            'A paint-and-sip style build night.'))


class TestGrabAndGrowSeedKits(unittest.TestCase):
    """BL113(h) 2026-12-04: BPL's spring seed-kit giveaway is "Grab & GROW".

    e98273 / e115694 / e118551 / e102246 / e143788 (w4, all archived) slipped
    through because the grab-& family only knew `go`. `grow|create` were added
    to the corroborated name gate only, so the body must still name a kit or
    say how to pick it up.
    """

    def test_grab_and_grow_kits_fire(self):
        cases = (
            ('Grab & GROW: Free Wildflower Pollinator Kits!',
             'Stop by Midwood Library and, while supplies last, get a free '
             'pollinator grow kit with seeds and pots.'),
            ('Grab & GROW: Wildflower Kits',
             'Celebrate spring by picking up free wildflower seeds while '
             'supplies last at the Dyker Library.'),
            ('Grab & GrOw Kits: Grow Your Own Plants at Home',
             'Come grab a kit from Brower Park Library to grow your own seeds '
             'at home. All materials and instructions provided in the kits.'),
            ('Grab and Grow: Grow Your Own Plant at Home',
             "It's time for our first of the month grab & go at Rugby Library; "
             'available while supplies last.'),
        )
        for name, desc in cases:
            with self.subTest(name=name):
                self.assertTrue(is_obvious_non_event(name, desc))

    def test_grab_and_create_fires_without_take_home_in_name(self):
        self.assertTrue(is_obvious_non_event(
            'Grab & Create: Paper Plate Snowman',
            'Pick up a craft kit at the children\'s desk while supplies last.'))

    def test_grab_and_grow_needs_body_corroboration(self):
        # Unlike grab-&-go, grow/create are not in the uncorroborated idiom arm.
        self.assertFalse(is_obvious_non_event(
            'Grab & Grow',
            'A spring gardening afternoon in the courtyard.'))

    def test_grab_and_grow_workshop_is_vetoed(self):
        self.assertFalse(is_obvious_non_event(
            'Grab & Grow Seed Starting Workshop',
            'Learn how to start seeds indoors; every attendee takes home a '
            'seed kit.'))


if __name__ == '__main__':
    unittest.main()
