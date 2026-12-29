"""Tests for processor.py text utilities."""

import unittest
from unittest.mock import patch
import sys
import os
from datetime import date

# Add parent directory to path for imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from processor import (
    create_short_name,
    filter_by_date,
    group_event_occurrences,
    normalize_event_name_caps,
    unescape_event_name,
    strip_leading_emoji,
    is_obvious_non_event,
    is_cancelled_by_url,
    _normalize_location_name,
    _is_initialism_of,
    _extract_street_address,
    _extract_street_address_loose,
    _flatten_house_number,
    sublocation_redundant_with_address,
    _parse_city_state,
    _region_conflict,
    _extract_parenthetical_parent,
    _extract_intersection,
    _bare_street_name,
    _extract_street_block,
    _street_range_sides,
    sublocation_looks_like_address,
    apply_crawled_details,
    get_location_id,
    build_locations_map,
    _is_brand_family_key,
    _venue_type_swap_names,
)
import processor

# Test cases: (input, expected_output, description)
SHORT_NAME_TEST_CASES = [
    # Preserve times without am/pm that are part of the event name
    ("In Bed by 1:00 - New Years Eve 2026 at Caveat", "In Bed by 1:00"),

    # Remove trailing times with am/pm
    ("Event Name 7pm", "Event Name"),
    ("Show Name 10:30 PM", "Show Name"),

    # Remove trailing dates
    ("Museum Tour January 15th", "Museum Tour"),
    ("Gallery Opening Oct 5th 6:00pm", "Gallery Opening"),
    ("Park closes 1:00pm December 24", "Park closes"),

    # Preserve meaningful content like session numbers
    ("Everybody Can Sing - Session 2 - Wed 7:30 PM", "Everybody Can Sing - Session 2"),

    # Remove day + time suffixes
    ("Crochet for Beginners - Wed - 6:30PM - Jan", "Crochet for Beginners"),

    # Remove inline dates but preserve middle content
    ("New York Sign Museum December 28th Tour 3:00pm", "New York Sign Museum Tour"),

    # Short titles without metadata stay unchanged
    ("Film Night: The Great Movie", "Film Night: The Great Movie"),

    # Remove venue suffixes
    ("Concert at Madison Square Garden", "Concert"),

    # Short names that fit on the map label aren't over-shortened
    ("Java with Jo Anne", "Java with Jo Anne"),
    ("Coffee w/ Sarah", "Coffee w/ Sarah"),
    ("Talk at MoMA", "Talk at MoMA"),

    # Long titles with colons extract subtitle
    ("A Very Long Exhibition Title That Exceeds Forty Characters: The Actual Show Name", "The Actual Show Name"),

    # Time colons don't trigger subtitle extraction (original bug)
    ("New York Sign Museum December 28th Tour 3:00pm", "New York Sign Museum Tour"),

    # Common prefixes removed
    ("Exhibition: Art of the Century", "Art of the Century"),
    ("Screening: Classic Film", "Classic Film"),

    # Empty input
    ("", ""),
]


class TestCreateShortName(unittest.TestCase):
    """Tests for the create_short_name function."""

    def test_short_name_cases(self):
        """Test all short name transformation cases."""
        for input_str, expected in SHORT_NAME_TEST_CASES:
            with self.subTest(input=input_str):
                self.assertEqual(create_short_name(input_str), expected)

    def test_none_input(self):
        """None input should return None."""
        self.assertIsNone(create_short_name(None))


# Test cases: (input, expected_output)
NORMALIZE_CAPS_TEST_CASES = [
    # Apostrophe possessives lowercased
    ("EDGAR A. POE'S SMASHED VALENTINE", "Edgar A. Poe's Smashed Valentine"),

    # Middle initials preserved (A. not lowercased to a.)
    ("MARY J. BLIGE TRIBUTE NIGHT", "Mary J. Blige Tribute Night"),

    # Connecting words lowercased (except at start)
    ("NIGHT OF THE LIVING DEAD", "Night of the Living Dead"),
    ("A TALE OF TWO CITIES", "A Tale of Two Cities"),

    # Roman numerals uppercased
    ("STAR WARS EPISODE III SCREENING", "Star Wars Episode III Screening"),

    # Ordinals lowercased
    ("THE 5TH ANNUAL COMEDY SHOW", "The 5th Annual Comedy Show"),

    # w/ prefix lowercased
    ("JAZZ NIGHT W/ THE QUARTET", "Jazz Night w/ the Quartet"),

    # Film sizes
    ("CLASSIC 35MM FILM FESTIVAL", "Classic 35mm Film Festival"),

    # Two-letter acronyms preserved
    ("DJ NIGHT AT THE CLUB", "DJ Night at the Club"),

    # Already mixed case (<=50% upper) — unchanged
    ("Edgar A. Poe's Smashed Valentine", "Edgar A. Poe's Smashed Valentine"),

    # Short names (<=5 chars) — unchanged
    ("HELLO", "HELLO"),

    # Empty string — unchanged
    ("", ""),
]


# Test cases: (input, expected_output)
STRIP_EMOJI_TEST_CASES = [
    # Leading emoji stripped, trailing preserved
    ("\U0001f5a4\U0001f56f\ufe0f Edgar A. Poe's Smashed Valentine \U0001f494\U0001f377",
     "Edgar A. Poe's Smashed Valentine \U0001f494\U0001f377"),

    # Multiple leading emoji with spaces
    ("\U0001f389 \U0001f38a Party Time", "Party Time"),

    # No leading emoji — unchanged
    ("Event Name", "Event Name"),

    # Leading digits not stripped (digits are \p{Emoji} but not \p{Emoji_Presentation})
    ("3 Blind Mice", "3 Blind Mice"),

    # Text-default emoji without variation selector (e.g. dove 🕊 U+1F54A) — should still be stripped
    ("\U0001f54a Upper West Side Girl Club Coffee Walk", "Upper West Side Girl Club Coffee Walk"),

    # Empty string
    ("", ""),
]


class TestNormalizeEventNameCaps(unittest.TestCase):
    """Tests for the normalize_event_name_caps function."""

    def test_normalize_caps_cases(self):
        for input_str, expected in NORMALIZE_CAPS_TEST_CASES:
            with self.subTest(input=input_str):
                self.assertEqual(normalize_event_name_caps(input_str), expected)


class TestStripLeadingEmoji(unittest.TestCase):
    """Tests for the strip_leading_emoji function."""

    def test_strip_emoji_cases(self):
        for input_str, expected in STRIP_EMOJI_TEST_CASES:
            with self.subTest(input=input_str):
                self.assertEqual(strip_leading_emoji(input_str), expected)

    def test_none_input(self):
        self.assertIsNone(strip_leading_emoji(None))


class TestNormalizeLocationName(unittest.TestCase):
    """Tests for _normalize_location_name borough/state stripping."""

    def test_generic_token_keeps_borough(self):
        # A venue whose name collapses to a bare generic token must NOT be
        # stripped, or it exact-matches any unrelated event located in a
        # "Gallery" / "Loft" / etc. (regression: Ace Hotel "Gallery" sublocation
        # was mapping to the "Gallery Brooklyn" venue in Red Hook).
        cases = [
            ("Gallery Brooklyn", "gallery brooklyn"),
            ("Dance Manhattan", "dance manhattan"),
            ("GYM NYC", "gym nyc"),
            ("The Loft New York", "loft new york"),
            ("The Table New York", "table new york"),
            ("Basement NY", "basement ny"),
        ]
        for input_str, expected in cases:
            with self.subTest(input=input_str):
                self.assertEqual(_normalize_location_name(input_str), expected)

    def test_distinctive_token_still_strips(self):
        # Distinctive proper-noun names should still strip the borough/state so
        # an aggregator's bare "Fotografiska" resolves to "Fotografiska New York".
        # Directional/area words also still strip — "Midtown Manhattan" -> "midtown"
        # is intended neighborhood resolution, not a venue collision.
        cases = [
            ("Aurora Brooklyn", "aurora"),
            ("Fotografiska New York", "fotografiska"),
            ("Isola Brooklyn", "isola"),
            ("The Bell House Brooklyn", "bell house"),
            ("Williamsburg, Brooklyn", "williamsburg"),
            ("Midtown Manhattan", "midtown"),
            ("Downtown Brooklyn", "downtown"),
        ]
        for input_str, expected in cases:
            with self.subTest(input=input_str):
                self.assertEqual(_normalize_location_name(input_str), expected)


class TestExtractStreetAddress(unittest.TestCase):
    """Tests for _extract_street_address house-number requirement."""

    def test_real_addresses(self):
        cases = [
            ("347 Davis Ave, Staten Island, NY 10310, USA", "347 davis ave"),
            ("100 Hinsdale St, NY", "100 hinsdale st"),
            ("5-25 46th Ave, Queens, NY", "5-25 46th ave"),
        ]
        for input_str, expected in cases:
            with self.subTest(input=input_str):
                self.assertEqual(_extract_street_address(input_str), expected)

    def test_non_addresses_rejected(self):
        # A value with no leading house number is not a street address. Without
        # this guard, "Harbor" (a venue whose address is literally
        # "Harbor, Frankfort, NY") or a bare park name pollutes the address tier
        # and collides with unrelated queries.
        for input_str in [
            "Harbor, Frankfort, NY 13340, USA",
            "Bryant Park, New York, NY 10018, USA",
            "Central Park, New York, NY, USA",
            "New York, NY 10004",
        ]:
            with self.subTest(input=input_str):
                self.assertIsNone(_extract_street_address(input_str))


class TestHouseNumberUnitLetter(unittest.TestCase):
    """"112 A Mont Sec Avenue" is "112A Mont Sec Ave" (run1125 address scan).

    A lone unit letter after the house number joins it, in the strict key, the
    loose key and the sublocation-redundancy check. Compass points, lettered
    streets ("1 A St") and "Avenue A" keep their meaning."""

    def test_spaced_and_hyphenated_letter_match_the_joined_form(self):
        for form in ("112 A Mont Sec Avenue", "112-A Mont Sec Ave", "112A Mont Sec Ave"):
            with self.subTest(form=form):
                self.assertEqual(_extract_street_address(form + ", Pocantico Hills, NY"),
                                 "112a mont sec ave")
                self.assertEqual(_extract_street_address_loose(form), "112 mont sec ave")
        self.assertTrue(sublocation_redundant_with_address(
            "112 A Mont Sec Avenue", "112A Mont Sec Ave, Pocantico Hills, NY 10591"))
        self.assertTrue(sublocation_redundant_with_address(
            "112-A Mont Sec Ave", "112 A Mont Sec Avenue, Pocantico Hills, NY 10591"))

    def test_unit_letter_still_separates_strict_keys(self):
        # The strict key keeps the letter: 112A and 112 are not merged by it.
        self.assertNotEqual(_extract_street_address("112 A Mont Sec Ave"),
                            _extract_street_address("112 Mont Sec Ave"))

    def test_letters_that_name_the_street_are_untouched(self):
        cases = [
            ("5 E 22nd St", "5 e 22nd st"),        # East, not unit E
            ("12 W 4th Street", "12 w 4th st"),
            ("100 N Main St", "100 n main st"),
            ("1 A St", "1 a st"),                  # lettered street
            ("40 I Street", "40 i st"),
            ("112 Avenue A", "112 ave a"),
            ("8 P T Barnum Square", "8 p t barnum square"),  # initials (loc 7074)
        ]
        for input_str, expected in cases:
            with self.subTest(input=input_str):
                self.assertEqual(_extract_street_address(input_str), expected)
        self.assertEqual(_extract_street_address_loose("112 Avenue A"), "112 ave a")
        self.assertFalse(sublocation_redundant_with_address(
            "112 Avenue A", "112A Mont Sec Ave, Pocantico Hills, NY 10591"))
        self.assertFalse(sublocation_redundant_with_address(
            "1 A St", "1 Main St, New York, NY"))


class TestParseCityState(unittest.TestCase):
    def test_parses_city_state_tail(self):
        cases = [
            ("9003 Bergenline Ave, North Bergen, NJ 07047, USA", ("north bergen", "NJ")),
            ("Central Park, New York, NY, USA", ("new york", "NY")),
            ("Columbus Park, Mulberry St & Baxter St, New York, NY 10013, USA", ("new york", "NY")),
            ("47 Strickland Rd, Cos Cob, CT 06804", ("cos cob", "CT")),
        ]
        for addr, expected in cases:
            with self.subTest(addr=addr):
                self.assertEqual(_parse_city_state(addr), expected)

    def test_no_recognizable_tail(self):
        for addr in ["", None, "Some Venue", "Prospect Park", "123 Main St"]:
            with self.subTest(addr=addr):
                self.assertEqual(_parse_city_state(addr), (None, None))


class TestRegionConflict(unittest.TestCase):
    # city -> single state, as learned from DB addresses
    CITY_STATES = {
        "hoboken": {"NJ"}, "hackensack": {"NJ"}, "union city": {"NJ"},
        "jersey city": {"NJ"}, "new york": {"NY"}, "brooklyn": {"NY"},
        "greenwich": {"CT"},
    }
    NY = {"address": "X, New York, NY 10013, USA"}
    NJ = {"address": "X, Hoboken, NJ 07030, USA"}

    def _conf(self, raw, cand):
        return _region_conflict(raw, cand, self.CITY_STATES)

    def test_flags_cross_state_address_tail(self):
        # A "Columbus Park ... Hoboken" event must not match a Manhattan candidate.
        self.assertTrue(self._conf("Columbus Park, 10th St and Clinton St, Hoboken", self.NY))
        self.assertTrue(self._conf("Columbus Park, 199 W Franklin St, Hackensack, NJ", self.NY))
        self.assertTrue(self._conf("Washington Park, Union City/Jersey City", self.NY))

    def test_allows_same_state(self):
        # Same-state (incl. cross-borough) is fine — the guard only blocks states.
        self.assertFalse(self._conf("Columbus Park, ..., Hoboken", self.NJ))
        self.assertFalse(self._conf("Foo, Brooklyn, NY", self.NY))

    def test_ignores_city_word_in_venue_name_or_street(self):
        # City words embedded in a venue name or street must NOT trigger.
        self.assertFalse(self._conf("Elizabeth Catlett Art Space", self.NY))  # no comma
        self.assertFalse(self._conf("Fairfield Inn, 330 W 40th St, New York, NY", self.NY))
        self.assertFalse(self._conf("Greenwich House Theater", self.NY))  # no comma
        self.assertFalse(self._conf("Foo, 50 Madison Ave, New York, NY", self.NY))

    def test_no_candidate_state_is_safe(self):
        self.assertFalse(self._conf("Foo, Hoboken", {"address": "Online"}))


class TestIsObviousNonEvent(unittest.TestCase):
    """Junk filter: fundraising campaigns, submission-call contests, info
    booths, childcare amenities.

    Positive fixtures are the real name+description of events 157587, 157914,
    and 158129 (extracted 2026-06-10, hand-suppressed as UNKNOWN), plus
    childcare-amenity events 159310, 363, 20105, and 108296 (church nursery
    care during worship, hand-suppressed 2026-06-10/11)."""

    # --- positive fixtures: must be dropped ---

    def test_festival_info_booth_listing(self):
        # e157587 — marketing booth inside a festival program (note the curly
        # apostrophe from the source page).
        self.assertTrue(is_obvious_non_event(
            "L’Alliance Booths",
            "L’Alliance New York is the center for French language and "
            "francophone cultures. Visit one of our info booths to learn more "
            "about our French classes for kids and adults, membership, "
            "upcoming film screenings, performances, library, and more, with "
            "a special Bastille Day deal!"))

    def test_donation_match_campaign(self):
        # e157914 — 89-day donation-match fundraising campaign.
        self.assertTrue(is_obvious_non_event(
            "Give Where Your Heart Lives Match Campaign",
            "A match campaign to support and empower the local community."))

    def test_submission_call_art_contest(self):
        # e158129 — call-for-submissions design contest.
        self.assertTrue(is_obvious_non_event(
            "Children's Library Card Art Contest (PreK-Grade 5)",
            "Community members are invited to participate in a library card "
            "design contest. Winning submissions will be printed for National "
            "Library Week."))

    def test_giving_day_and_anchored_campaigns(self):
        # Name-only fundraising patterns work without a description.
        self.assertTrue(is_obvious_non_event("North Fork Giving Day", ""))
        self.assertTrue(is_obvious_non_event(
            "Annual Fundraising Campaign 2026", None))

    def test_nursery_care_during_worship(self):
        # e159310 (Wiggin House) — childcare amenity during worship services,
        # not an attendable event.
        self.assertTrue(is_obvious_non_event(
            "Nursery-Preschool Care",
            "Our nursery provides a safe, nurturing environment for children "
            "ages 6 months to 5 years during worship services."))

    def test_nursery_childcare_during_the_service(self):
        # e363 (All Souls) — "during the worship service" framing.
        self.assertTrue(is_obvious_non_event(
            "Nursery and Childcare",
            "Nursery care provided by professional sitters is available for "
            "children ages 1-3 during the worship service. Check in at the "
            "front desk when you arrive for the service."))

    def test_nursery_care_while_parents_attend(self):
        # e20105 — "Parents can attend worship while their children are
        # supervised" framing.
        self.assertTrue(is_obvious_non_event(
            "Nursery Care",
            "Safe and professional nursery care provided for infants and "
            "toddlers during Sunday morning services. Parents can attend "
            "worship while their children are supervised in a welcoming "
            "environment."))

    def test_child_care_supporting_families_attending(self):
        # e108296 — "to support families attending" framing.
        self.assertTrue(is_obvious_non_event(
            "Child Care",
            "Child care services are provided weekly on Sunday mornings to "
            "support families attending church activities."))

    def test_school_early_dismissal_dropped(self):
        # e170643 — school-calendar early-dismissal marker (name-only).
        self.assertTrue(is_obvious_non_event(
            "Fair Lawn Schools Early Dismissal", None))

    def test_holiday_closure_observance_dropped(self):
        # e84293 — a community-board office's holiday-closure notice.
        self.assertTrue(is_obvious_non_event(
            "Memorial Day",
            "The office is closed in observance of the holiday."))

    def test_campus_closure_notice_dropped(self):
        # e139324 — Duke Farms' recurring weekly closure notice, captured as an
        # event 13 times before this rule existed.
        self.assertTrue(is_obvious_non_event(
            "Campus Closed",
            "The Duke Farms campus is closed every Sunday & Monday."))

    def test_estate_venue_closure_nouns_dropped(self):
        for name in ("Grounds Closed", "Trails Closed for Maintenance",
                     "Farm Closes Early", "Cafe Closed", "Preserve Closure"):
            with self.subTest(name=name):
                self.assertTrue(is_obvious_non_event(name, "Notice."))

    def test_closure_noun_words_in_real_events_kept(self):
        # The noun must sit immediately before the closure word — real events
        # that merely mention these places must survive.
        for name in ("Campus Tour", "Farm to Table Dinner",
                     "Trails & Ales Group Hike", "Closing Reception: New Work",
                     "Trail Closure Workshop", "Campus Closure Community Meeting",
                     "Cafe Concert Series", "Behind the Scenes at the Preserve"):
            with self.subTest(name=name):
                self.assertFalse(is_obvious_non_event(name, "A real event."))

    def test_drink_month_promotion_dropped(self):
        # e170885 — a bar's month-long drink-special marketing period.
        self.assertTrue(is_obvious_non_event(
            "Martini Month",
            "Celebrate Martini Month throughout June with special Tanqueray "
            "martinis at Medusa Bar."))

    def test_retail_spend_and_get_promotion_dropped(self):
        # e170900 — a vendor's spend-and-get purchase incentive.
        self.assertTrue(is_obvious_non_event(
            "Blackbird Special World Cup Promotion",
            "Spend $40 with Blackbird at the brewery to receive a free KCBC "
            "beer 4-pack to go, while supplies last."))

    def test_venue_reopening_announcement_dropped(self):
        # e170899 — a museum's reopening status notice.
        self.assertTrue(is_obvious_non_event(
            "Museum Reopening",
            "The Neue Galerie, including galleries, shops, and cafés, reopens "
            "in Autumn 2026 following summer restoration enhancements. Visitors "
            "are welcomed back to see iconic works of Gustav Klimt."))

    def test_registration_open_suffix_dropped(self):
        # e171536 — registration-window announcement where the notice is a
        # suffix, not the start of the name. The start-anchored rule misses it.
        self.assertTrue(is_obvious_non_event(
            "Read a Palooza Registration Open",
            "Registration is now open for our summer reading program."))
        self.assertTrue(is_obvious_non_event(
            "Summer Camp Registration Now Open", ""))

    def test_non_library_program_placeholder_dropped(self):
        # e171539 — library room-booking placeholder ("Non Library Program").
        self.assertTrue(is_obvious_non_event("Non Library Program", ""))
        self.assertTrue(is_obvious_non_event("Non-Library Program", None))

    def test_bare_generic_name_no_description_dropped(self):
        # e171547 — a bare generic one-word name with no description is a
        # placeholder row the extractor should never have emitted.
        self.assertTrue(is_obvious_non_event("Music", ""))
        self.assertTrue(is_obvious_non_event("Program", None))
        self.assertTrue(is_obvious_non_event("TBD", ""))
        self.assertTrue(is_obvious_non_event("Untitled", "   "))

    def test_cinema_format_badge_chips_dropped(self):
        # e173472-e173476 — AMC premium-format / accessibility badge chips that
        # leak from theater calendars as standalone "events". The whole name is
        # just the format descriptor. Name-only match (description irrelevant).
        self.assertTrue(is_obvious_non_event("Dolby Cinema at AMC", None))
        self.assertTrue(is_obvious_non_event("RealD 3D", ""))
        self.assertTrue(is_obvious_non_event("Laser at AMC", None))
        self.assertTrue(is_obvious_non_event("70mm", ""))
        self.assertTrue(is_obvious_non_event(
            "Open Caption (On-screen Subtitles)", None))
        self.assertTrue(is_obvious_non_event("IMAX at AMC", ""))
        self.assertTrue(is_obvious_non_event("Audio Description", None))

    # --- negative fixtures: real events that must NOT be dropped ---

    def test_holiday_celebration_kept(self):
        # e41561 — a bar's Memorial Day celebration shares the bare holiday
        # name but reads as an attendable event.
        self.assertFalse(is_obvious_non_event(
            "Memorial Day",
            "Come celebrate the long weekend with us at Rosa's At Park! A "
            "great way to kick off the summer season with friends."))

    def test_registration_mid_name_kept(self):
        # "Registration" mid-name (not the start, not a window-open suffix) is a
        # real attendable event — only bare announcements are dropped.
        self.assertFalse(is_obvious_non_event(
            "Open Registration Soccer Tournament",
            "Sign up your team and compete in our all-day tournament."))
        self.assertFalse(is_obvious_non_event(
            "Voter Registration Drive",
            "Help neighbors register to vote at our community table."))

    def test_bare_generic_name_with_description_kept(self):
        # A generic one-word title is fine when there is a real description —
        # the bare-name rule only fires on an empty description.
        self.assertFalse(is_obvious_non_event(
            "Music",
            "An evening of live jazz with the Julia Danielle Quartet."))
        self.assertFalse(is_obvious_non_event(
            "Performance",
            "Object Collection presents a live-film performance piece."))

    def test_generic_word_in_longer_name_kept(self):
        # The bare-name rule requires a full-string match, so multi-word names
        # containing a generic word survive even without a description.
        self.assertFalse(is_obvious_non_event("Music in the Park", ""))
        self.assertFalse(is_obvious_non_event("Family Program", None))

    def test_real_screening_with_format_suffix_kept(self):
        # The cinema-badge rule anchors to the whole name, so a real film that
        # merely carries a format/accessibility tag survives.
        self.assertFalse(is_obvious_non_event(
            "Wicked (Open Caption)",
            "An open-caption screening of the film."))
        self.assertFalse(is_obvious_non_event("Oppenheimer in 70mm", ""))
        self.assertFalse(is_obvious_non_event("Avatar: RealD 3D", None))
        # "Prime" / "Big D" only fire with the AMC qualifier, never bare.
        self.assertFalse(is_obvious_non_event(
            "Prime", "A late-night party at the rooftop bar."))

    def test_juneteenth_workshop_kept(self):
        # e87101 — bare "Juneteenth" name, but the body is an art workshop.
        self.assertFalse(is_obvious_non_event(
            "Juneteenth",
            "Celebrate Juneteenth by creating collaborative art projects that "
            "honor the holiday."))

    def test_drink_week_tasting_kept(self):
        # A "<drink> Week" tasting event is attendable — the veto fires.
        self.assertFalse(is_obvious_non_event(
            "Negroni Week Tasting",
            "Join us for a guided tasting of featured Negroni variations all "
            "week long."))

    def test_band_named_promotion_kept(self):
        # e82823 — "...Pawn Promotion" is a band in a live-music lineup, not a
        # retail promo; the description gate keeps it.
        self.assertFalse(is_obvious_non_event(
            "Roseblud / Cestari / Cfra / Pawn Promotion",
            "A live music event featuring performances by Roseblud, Cestari, "
            "Cfra, and Pawn Promotion. Strictly for attendees 21 and older."))

    def test_grand_reopening_party_kept(self):
        # An attendable reopening celebration survives via the name veto.
        self.assertFalse(is_obvious_non_event(
            "Grand Reopening Party",
            "Celebrate our reopening after renovation with live music and "
            "drinks all night."))

    def test_attendable_trivia_contest_kept(self):
        self.assertFalse(is_obvious_non_event(
            "Trivia Contest Tuesdays",
            "Compete in our weekly pub trivia contest. Winners take home a "
            "bar tab!"))

    def test_attendable_pie_eating_contest_kept(self):
        self.assertFalse(is_obvious_non_event(
            "Pie-Eating Contest",
            "Watch contestants race to finish a whole pie. Sign up at the "
            "fairgrounds tent."))

    def test_live_art_contest_without_submission_framing_kept(self):
        # "Art Contest" name alone is not enough — call-for-entries language
        # in the description is required.
        self.assertFalse(is_obvious_non_event(
            "Live Art Contest",
            "Watch ten artists paint head-to-head while the audience votes "
            "for the winner."))

    def test_contest_awards_ceremony_kept(self):
        # Attendable-occasion words in the name veto the contest rule even
        # when the description mentions submissions.
        self.assertFalse(is_obvious_non_event(
            "Library Card Art Contest Awards Ceremony",
            "Celebrate the winning submissions with the young artists and "
            "their families."))

    def test_rental_prefix_kept(self):
        # A bare "RENTAL:" prefix is NOT junk — venues use it as an internal
        # booking label on public events.
        self.assertFalse(is_obvious_non_event(
            "RENTAL: Bachata Social Dance Party",
            "An open-to-all social dance with beginner lesson at 8pm."))

    def test_charity_benefit_kept(self):
        # An attendable benefit is not a donation campaign.
        self.assertFalse(is_obvious_non_event(
            "Benefit Concert for CAST North Fork",
            "An evening of live music raising funds for local families. All "
            "donations matched by a generous sponsor."))

    def test_campaign_kickoff_event_kept(self):
        # Campaign patterns are anchored to the end of the name, so the
        # attendable kickoff for a fundraising campaign survives.
        self.assertFalse(is_obvious_non_event(
            "Capital Campaign Kickoff Celebration",
            "Join us to celebrate the launch of our capital campaign."))

    def test_festival_with_booths_mid_name_kept(self):
        # "booths" mid-name (not name-final) never triggers the booth rule.
        self.assertFalse(is_obvious_non_event(
            "Harvest Festival: Food Booths, Games & Live Music",
            "Stop by the food booths and enjoy live music all afternoon."))

    def test_parent_child_classes_kept(self):
        # Parent-child programs are attendable events — any non-amenity word
        # in the name vetoes the childcare rule.
        self.assertFalse(is_obvious_non_event(
            "Toddler Storytime",
            "Songs, rhymes, and stories for toddlers and their caregivers."))
        self.assertFalse(is_obvious_non_event(
            "Caregiver & Me",
            "Music and movement for babies while caregivers participate."))

    def test_childcare_workshops_kept(self):
        # Childcare-themed trainings/classes are real events.
        self.assertFalse(is_obvious_non_event(
            "Childcare CPR Training",
            "Learn infant and child CPR. Certification provided during the "
            "session for parents, babysitters, and childcare providers."))
        # e21737 — real fixture.
        self.assertFalse(is_obvious_non_event(
            "Babysitting 101 Training Course",
            "A comprehensive course designed to help teens develop the "
            "essential skills and responsibility needed to be a successful "
            "babysitter."))
        self.assertFalse(is_obvious_non_event(
            "Infant Care Class for New Parents",
            "Hands-on infant care basics for expecting and new parents."))

    def test_preschool_open_house_kept(self):
        self.assertFalse(is_obvious_non_event(
            "Preschool Open House",
            "Tour our nursery school classrooms and meet teachers who care "
            "for children ages 2-5 during the school year."))

    def test_dropoff_program_kept(self):
        # A drop-off program that is itself the event — "while parents enjoy"
        # is not during-another-activity-here framing, and the name has
        # non-amenity words anyway.
        self.assertFalse(is_obvious_non_event(
            "Kids' Night Out Drop-Off Party",
            "Drop the kids off for pizza, games, and a movie while parents "
            "enjoy a night out."))

    def test_public_records_nursery_club_series_kept(self):
        # e90185 etc. — "The Nursery" is a club stage at Public Records; the
        # leading "The" and artist names veto the name gate.
        self.assertFalse(is_obvious_non_event(
            "The Nursery: HAAi All Day Long",
            "Nursery Sundays returns for the season with an all-day set from "
            "London-based producer and DJ HAAi."))

    def test_bare_nursery_care_title_dropped_without_during_framing(self):
        # e53674 (Grace Church) — no during-another-activity signal, but
        # a title of nothing except nursery/childcare words is the amenity on
        # its own (BL26 tail 2026-10-16: 300 of 300 such crawl rows were
        # amenity listings). Was fail-open before.
        self.assertTrue(is_obvious_non_event(
            "Nursery Care",
            "Childcare services provided for families during the morning."))

    def test_two_signal_rules_require_description(self):
        # Without a corroborating description the ambiguous categories are
        # kept (conservative: a false drop silently loses a real event).
        self.assertFalse(is_obvious_non_event(
            "Children's Library Card Art Contest (PreK-Grade 5)", None))
        self.assertFalse(is_obvious_non_event("L’Alliance Booths", ""))
        # Childcare amenities are the exception since 2026-10-16 (BL26): a
        # bare "Nursery Care" / "Child Care" listing usually has no body.
        self.assertTrue(is_obvious_non_event("Nursery-Preschool Care", None))
        self.assertTrue(is_obvious_non_event("Nursery Care", ""))

    def test_casting_call_dropped(self):
        # e165536 — a casting/recruitment call, not an attendable public event.
        self.assertTrue(is_obvious_non_event("Fashion Week Queens Casting Call"))
        self.assertTrue(is_obvious_non_event("Open Casting Call for Short Film"))
        self.assertTrue(is_obvious_non_event("Models Wanted"))
        self.assertTrue(is_obvious_non_event("Dancers Needed for Music Video"))
        self.assertTrue(is_obvious_non_event("Vocalists Sought for New Choir"))

    def test_casting_adjacent_real_events_kept(self):
        # "Wanted" / "casting" in other contexts must not over-match.
        self.assertFalse(is_obvious_non_event(
            "Wanted: Dead or Alive Screening",
            "A 35mm screening of the 1987 action film."))
        self.assertFalse(is_obvious_non_event(
            "The Casting Couch: A Comedy Show",
            "Stand-up comedy about Hollywood auditions."))

    def test_election_day_marker_dropped(self):
        # e165769 — bare civic date markers leak from gov/library calendars.
        self.assertTrue(is_obvious_non_event("Primary Election Day"))
        self.assertTrue(is_obvious_non_event("Election Day"))
        self.assertTrue(is_obvious_non_event("General Election Day 2026"))
        self.assertTrue(is_obvious_non_event("Presidential Primary Day"))
        self.assertTrue(is_obvious_non_event("Primary Day"))

    def test_election_night_events_kept(self):
        # Attendable election-night occasions must survive (end-anchored marker).
        self.assertFalse(is_obvious_non_event(
            "Election Day Watch Party",
            "Join us to watch the returns come in with drinks and snacks."))
        self.assertFalse(is_obvious_non_event(
            "Election Night Returns Social",
            "Gather to follow the results together."))
        self.assertFalse(is_obvious_non_event(
            "Voter Registration Drive",
            "Get registered to vote before the deadline."))

    def test_attraction_admission_dropped(self):
        # e166200 — a zoo's dated general-admission ticket, not a scheduled
        # event. Name-only (works without a description).
        self.assertTrue(is_obvious_non_event(
            "Bergen County Zoo Admission 2026",
            "Purchase tickets for admission to the Bergen County Zoo, located "
            "in Van Saun County Park in Paramus."))
        self.assertTrue(is_obvious_non_event("Bronx Zoo Admission"))
        self.assertTrue(is_obvious_non_event("Botanical Garden Admission 2026"))

    def test_general_admission_ticket_tier_kept(self):
        # A show's "General Admission" ticket tier is not attraction admission.
        self.assertFalse(is_obvious_non_event(
            "Summer Jazz Series - General Admission",
            "General admission tickets to the rooftop concert."))
        self.assertFalse(is_obvious_non_event(
            "Museum Late: After Hours Party (Admission Included)",
            "An evening party with DJ, drinks, and gallery access."))

    def test_rewards_membership_marketing_dropped(self):
        # e166229 — retail loyalty marketing leaked from a store calendar.
        self.assertTrue(is_obvious_non_event(
            "Premium & Rewards Members Online Exclusive Bonus $10 Reward on "
            "Our Biggest Books", None))

    def test_member_occasion_kept(self):
        # A real member occasion carries an occasion word and no marketing combo.
        self.assertFalse(is_obvious_non_event(
            "Rewards Members Holiday Party",
            "Celebrate the season with fellow members."))
        self.assertFalse(is_obvious_non_event(
            "Member Appreciation Night",
            "An evening of thanks for our members with light bites."))

    def test_test_placeholder_rows_dropped(self):
        # e166445 — an obvious test/placeholder row.
        self.assertTrue(is_obvious_non_event("Do not buy tickets test test"))
        self.assertTrue(is_obvious_non_event("test test"))

    def test_test_word_in_real_event_kept(self):
        # A lone "test" in a real name must not over-match.
        self.assertFalse(is_obvious_non_event(
            "Test Kitchen Cooking Class",
            "A hands-on cooking class in our test kitchen."))
        self.assertFalse(is_obvious_non_event(
            "SAT Test Prep Workshop", "Free practice test and strategy session."))

    def test_standing_attraction_dropped(self):
        # e166689 / e166201 — a carousel and a water-park splash attraction:
        # things you ride/visit whenever the venue is open, not scheduled events.
        self.assertTrue(is_obvious_non_event(
            "Le Carrousel",
            "Take a whirl at Le Carrousel in Bryant Park with 14 delightful "
            "creatures to ride. This carousel is an homage to both European and "
            "American carousel traditions, revolving to French cabaret music."))
        self.assertTrue(is_obvious_non_event(
            "The Splash Zone at The Lakes at Darlington County Park",
            "Bergen County's newest water attraction. Hop around and climb on "
            "this obstacle course on the water."))

    def test_attraction_requires_both_signals(self):
        # Visit-it framing without an attraction noun (and vice versa) is kept.
        self.assertFalse(is_obvious_non_event(
            "Swing Dance Social",
            "Take a whirl on the dance floor with a live band all night."))
        self.assertFalse(is_obvious_non_event(
            "Le Carrousel", None))

    def test_attraction_event_at_attraction_kept(self):
        # A real scheduled event AT a carousel/splash venue keeps (name veto).
        self.assertFalse(is_obvious_non_event(
            "Carousel Sing-Along Concert",
            "Ride the carousel then enjoy live show tunes. Creatures to ride "
            "for all ages."))
        self.assertFalse(is_obvious_non_event(
            "Splash Zone Family Story Hour",
            "Stories by the water attraction; kids can hop around after."))

    def test_name_only_signature_still_works(self):
        # Pre-existing single-argument call style remains valid.
        self.assertTrue(is_obvious_non_event("Open Call for Artists"))
        self.assertFalse(is_obvious_non_event("Jazz Night at the Park"))


class TestJunkFilterGaps20260719(unittest.TestCase):
    """Three non-event shapes that reached the event-type classifier on
    2026-07-19 because the junk filter had no rule for them.

    Fixtures are the real name+description of events 193783 (NYC Resistor
    "Busy"), 193866 (Kadampa "No Walk-In Class Today") and 193797 (The Gem
    Saloon "Lunch Specials")."""

    # --- (a) opaque calendar placeholders ---

    def test_busy_placeholder_dropped(self):
        # e193783 — NYC Resistor publishes bare "Busy" blocks routinely. The
        # merged row's description is the placeholder string, which must count
        # as blank for the bare-generic-name rule.
        self.assertTrue(is_obvious_non_event("Busy", "No description available."))
        self.assertTrue(is_obvious_non_event("Busy", ""))
        self.assertTrue(is_obvious_non_event("Busy", None))

    def test_other_opaque_availability_markers_dropped(self):
        for name in ("Reserved", "Blocked", "Booked", "On Hold", "Occupied",
                     "Unavailable", "Private", "Maintenance"):
            self.assertTrue(is_obvious_non_event(name, ""), name)

    def test_opaque_marker_with_real_description_kept(self):
        # The rule is gated on a blank description, so a genuine event that
        # happens to be titled "Busy" survives.
        self.assertFalse(is_obvious_non_event(
            "Busy",
            "An evening of improv from the Busy troupe, with a bar and a "
            "late-night set."))

    # --- (b) negation / cancellation titles ---

    def test_no_walk_in_class_today_dropped(self):
        # e193866 — the pre-existing "No <X> Today" rule used `[\w\s]*`, which
        # could not span the hyphen in "Walk-In", so this slipped through.
        self.assertTrue(is_obvious_non_event(
            "No Walk-In Class Today (Chelsea Center)", "No description available."))
        self.assertTrue(is_obvious_non_event("No Drop-In Open Gym This Week", ""))
        self.assertTrue(is_obvious_non_event("No Children's Story Time Today", ""))

    def test_cancellation_notices_dropped(self):
        self.assertTrue(is_obvious_non_event("CANCELLED: Yoga in the Park", "desc"))
        self.assertTrue(is_obvious_non_event("Canceled - Bird Walk", "desc"))
        self.assertTrue(is_obvious_non_event("Movie Night (CANCELLED)", "desc"))
        self.assertTrue(is_obvious_non_event("Book Club - Cancelled", "desc"))
        self.assertTrue(is_obvious_non_event("Class Cancelled", "desc"))
        self.assertTrue(is_obvious_non_event(
            "** CANCELED ** Center for Fiction | Andrew Miller on The Land in Winter", "desc"))
        self.assertTrue(is_obvious_non_event(
            "Tonight's Show Has Been Cancelled", "desc"))
        self.assertTrue(is_obvious_non_event("Closed Today", "desc"))
        self.assertTrue(is_obvious_non_event("Closed This Weekend", "desc"))

    def test_legitimate_no_prefixed_events_kept(self):
        # A leading "No" is common in real event names; the rule requires both
        # a program noun and a temporal marker precisely so these survive.
        self.assertFalse(is_obvious_non_event(
            "No Pants Subway Ride", "Ride the subway without pants."))
        self.assertFalse(is_obvious_non_event(
            "No Lights No Lycra", "A dance party in the dark, every Tuesday."))
        self.assertFalse(is_obvious_non_event(
            "No Sleep Till Brooklyn: A Beastie Boys Tribute", "Live tribute set."))

    def test_legitimate_cancel_words_kept(self):
        # "cancel" as subject matter, not as a status marker.
        self.assertFalse(is_obvious_non_event(
            "Cancel Culture in Context", "A panel discussion at NYU."))
        self.assertFalse(is_obvious_non_event(
            "Cancelled Plans: A Comedy Show", "Standup from local comics."))

    # --- (c) venue marketing / menu items ---

    def test_lunch_specials_dropped(self):
        # e193797 — The Gem Saloon's standing menu, not an occasion.
        self.assertTrue(is_obvious_non_event(
            "Lunch Specials",
            "Daily lunch specials are available Monday through Friday."))
        self.assertTrue(is_obvious_non_event(
            "Happy Hour Specials", "Happy hour specials daily from 4-7pm."))
        self.assertTrue(is_obvious_non_event(
            "Dinner Menu", "Our dinner menu is served Tuesday through Sunday."))

    def test_menu_special_needs_recurring_offer_description(self):
        # A one-night occasion described with the same words is not a menu.
        self.assertFalse(is_obvious_non_event(
            "Lunch Specials",
            "A one-off chef's lunch on July 22 with a live DJ and tasting."))

    def test_menu_special_name_must_be_the_whole_title(self):
        # Any real event built on the same words carries more in the name.
        self.assertFalse(is_obvious_non_event(
            "Lunch Specials Tasting Party",
            "Daily lunch specials, plus a party Monday through Friday."))
        self.assertFalse(is_obvious_non_event(
            "Prix Fixe Dinner with the Chef",
            "A four-course dinner served daily from our specials menu."))
        self.assertFalse(is_obvious_non_event(
            "Happy Hour Trivia",
            "Trivia every Monday with drink specials all week."))

    # --- regression guard ---

    def test_rental_prefix_still_not_junk(self):
        # Venues use "RENTAL:" as an internal booking label on public events.
        # None of the new rules may start dropping these.
        self.assertFalse(is_obvious_non_event(
            "RENTAL: Warehouse Dance Party", "A late-night party, doors at 10."))
        self.assertFalse(is_obvious_non_event("RENTAL: Comedy Showcase", ""))


class TestJunkFilterGaps20260720(unittest.TestCase):
    """Three non-event shapes that reached final classification on 2026-07-20
    and had to be suppressed by hand.

    Fixtures are the real name+description of events 194190 (Innisfree's
    venue-OPEN holiday notice), 194432 (a Saturday-swing series' summer-hiatus
    announcement) and 194509 (an Angelika placeholder screening row)."""

    # --- (a) venue-OPEN holiday notices (inverse of the closure rule) ---

    def test_open_for_holiday_notice_dropped(self):
        self.assertTrue(is_obvious_non_event(
            "Columbus Day/Indigenous Peoples’ Day | Innisfree Open for Holiday",
            "Innisfree is open in observance of Columbus Day/Indigenous "
            "Peoples’ Day. We invite you to spend the day in reflection on the "
            "layered histories of this land."))

    def test_other_open_holiday_phrasings_dropped(self):
        self.assertTrue(is_obvious_non_event(
            "Memorial Day - Garden Open on the Holiday",
            "The garden is open in observance of Memorial Day."))
        self.assertTrue(is_obvious_non_event(
            "Museum Open for Thanksgiving",
            "We are open in observance of Thanksgiving Day; no programs are "
            "scheduled."))

    def test_real_holiday_programming_kept(self):
        # The whole risk of an "Open"/"Holiday" rule is eating real holiday
        # events. Each of these must survive.
        self.assertFalse(is_obvious_non_event(
            "July 4th Concert on the Green",
            "Join us for a free concert and fireworks in observance of "
            "Independence Day."))
        self.assertFalse(is_obvious_non_event(
            "Open Studios",
            "Twenty artists open their studios to the public."))
        self.assertFalse(is_obvious_non_event(
            "Preschool Open House",
            "Tour the classrooms and meet the teachers."))
        self.assertFalse(is_obvious_non_event(
            "Memorial Day BBQ - We're Open for the Holiday!",
            "Come celebrate with us: live music, a cookout and drink specials "
            "all afternoon."))
        self.assertFalse(is_obvious_non_event(
            "Open House on Labor Day",
            "An open house with tours running all day."))

    def test_open_holiday_rule_needs_a_description(self):
        self.assertFalse(is_obvious_non_event(
            "Columbus Day | Innisfree Open for Holiday", None))

    # --- (b) hiatus / series-paused announcements ---

    def test_summer_hiatus_announcement_dropped(self):
        self.assertTrue(is_obvious_non_event(
            "Summer Hiatus ... Monthly Saturday Night Swings @ You Should Be "
            "Dancing...! Nyc (Returning in Sep)",
            "Monthly Saturday Night Swings features a pre-party intro swing "
            "lesson followed by a dance party with live band sets and DJ "
            "music."))

    def test_other_hiatus_phrasings_dropped(self):
        for name in ("Hiatus - Trivia Night Returns in October",
                     "Winter Hiatus: Sunday Sessions",
                     "Open Mic on Hiatus Until Fall"):
            self.assertTrue(is_obvious_non_event(name, "A description."), name)

    def test_events_that_merely_mention_a_break_kept(self):
        for name in ("Hiatus Kaiyote", "The Return of Sunday Sessions",
                     "Summer Series Kickoff", "Coffee Break Social"):
            self.assertFalse(is_obvious_non_event(name, "A description."), name)

    # --- (c) placeholder "Untitled <format>" screening rows ---

    def test_untitled_movie_placeholder_dropped(self):
        self.assertTrue(is_obvious_non_event(
            "Untitled Movie (Angelika SoHo)", "No description available."))
        self.assertTrue(is_obvious_non_event("Untitled Film", ""))
        self.assertTrue(is_obvious_non_event("Untitled Event (Village East)", None))

    def test_untitled_placeholder_with_description_kept(self):
        self.assertFalse(is_obvious_non_event(
            "Untitled Movie (Angelika SoHo)",
            "A secret preview screening of an unannounced feature, with a Q&A "
            "with the director to follow."))

    def test_real_films_containing_untitled_kept(self):
        for name in ('"Untitled" Movie', "An Untitled Horror Movie",
                     "Untitled Horror Movie", "Untitled: A Dance Work"):
            self.assertFalse(is_obvious_non_event(name, ""), name)


class TestSeoAffiliateListicleSpam(unittest.TestCase):
    """Insurance-affiliate SEO listicles injected into website 388's feed
    (RA / Resident Advisor GraphQL) on 2026-07-22.

    Nine rows cleared all three junk layers and got pinned to real NYC venues;
    five reached the map (196425-196433) and had to be suppressed by hand. The
    shape is title-only + year suffix + commercial how-to/bill-pay phrasing.
    Fixtures are the verbatim names and descriptions.
    """

    # --- the real spam, description == title ---

    def test_allstate_listicles_dropped(self):
        for name in (
            "Allstate Insurance Pay Without Login — No Credentials Needed 2026",
            "Allstate Insurance One-Time Payment — No Account Needed Guide 2026",
            "Allstate Insurance Near Me — Locations, Coverage, and Bill Pay 2026",
            "Allstate Insurance Quick Pay — Fastest Bill Pay Method Available 2026",
        ):
            self.assertTrue(is_obvious_non_event(name, name), name)

    def test_progressive_listicles_dropped(self):
        for name in (
            "Progressive Insurance Policy Number — Where to Find It and How to Pay 2026",
            "Progressive Insurance Grace Period — Days Before Cancellation by Policy Type 2026",
            "Progressive Insurance — The Definitive Consumer Guide 2026",
        ):
            self.assertTrue(is_obvious_non_event(name, name), name)

    # --- the same spam with the placeholder description (196429, 196430) ---

    def test_listicles_with_no_description_dropped(self):
        self.assertTrue(is_obvious_non_event(
            "Progressive Insurance AutoPay — Setup, Troubleshoot, and Cancel Guide 2026",
            "No description available."))
        self.assertTrue(is_obvious_non_event(
            "Progressive Insurance One-Time Payment — No Account Needed Guide 2026",
            None))

    # --- negative fixtures: real events that must NOT be dropped ---

    def test_real_how_to_apply_clinic_kept(self):
        # e13529 / e61055 / e90179 — the ONLY real events in the whole events
        # table that clear the year-suffix + commercial-marker gates. The
        # attendable-word veto ("clinic") is what saves them.
        for month in ("February", "April", "May"):
            name = ("Brooklyn Org Application Clinic: How to Apply For Funding "
                    f"From BKO ({month} 2026)")
            self.assertFalse(is_obvious_non_event(name, name), name)

    def test_year_suffix_alone_does_not_drop(self):
        for name in ("Winter Jazzfest 2026", "NYC Pride March 2026",
                     "Open Studios 2026"):
            self.assertFalse(is_obvious_non_event(name, None), name)

    def test_commercial_marker_alone_does_not_drop(self):
        # No trailing year -> not the listicle shape.
        self.assertFalse(is_obvious_non_event(
            "Insurance Literacy Night — Everything You Need to Know", None))

    def test_marker_plus_year_but_real_description_kept(self):
        # A genuine description that is not a copy of the title means the row
        # carries real content; the title-only gate must block the drop.
        self.assertFalse(is_obvious_non_event(
            "Progressive Insurance — The Definitive Consumer Guide 2026",
            "A two-hour evening session in our Bushwick space where a licensed "
            "broker walks through auto policies line by line. Doors at 7pm."))

    def test_attendable_words_veto_the_drop(self):
        for name in ("How to Pay Off Debt Workshop 2026",
                     "Credit Score Clinic 2026",
                     "Everything You Need to Know About Mortgage Rates: A Talk 2026"):
            self.assertFalse(is_obvious_non_event(name, name), name)


class TestSublocationRedundantWithAddress(unittest.TestCase):
    """Normalization gaps found on 2026-07-19 — both would have silently
    dropped a location from future address scans.

    Fixtures are locations 2078 (Empire Stores) and 507 (Mabou Mines)."""

    def test_terrace_abbreviation_matches_spelled_out(self):
        # loc 4080 — Google writes Battery Park City's address as "6 River
        # Ter.", the listing writes "6 River Terrace". Same address.
        self.assertTrue(sublocation_redundant_with_address(
            "6 River Terrace", "6 River Ter., New York, NY 10282, USA"))
        self.assertTrue(sublocation_redundant_with_address(
            "6 River Ter", "6 River Terrace, New York, NY 10282"))
        # Different house number on the same terrace is still not redundant.
        self.assertFalse(sublocation_redundant_with_address(
            "41 River Terrace", "6 River Ter., New York, NY 10282, USA"))

    def test_junior_abbreviation_matches_spelled_out(self):
        # loc 3584 Harlem Nights Bar (run1208 address scan) — Google writes
        # "Adam Clayton Powell Jr Blvd", the simpletix listing writes "Adam
        # Clayton Powell Junior Boulevard". Same address.
        self.assertTrue(sublocation_redundant_with_address(
            "2361 Adam Clayton Powell Junior Boulevard, New York, NY 10030",
            "2361 Adam Clayton Powell Jr Blvd, New York, NY 10030, USA"))
        self.assertTrue(sublocation_redundant_with_address(
            "2361 Adam Clayton Powell Jr. Blvd", "2361 Adam Clayton Powell Junior Boulevard"))
        # A different house number on the same boulevard is still a mismatch.
        self.assertFalse(sublocation_redundant_with_address(
            "2300 Adam Clayton Powell Junior Boulevard",
            "2361 Adam Clayton Powell Jr Blvd, New York, NY 10030, USA"))

    def test_house_number_inside_building_range(self):
        # loc 2078 — DB "53-83 Water St" is one building; a listing citing
        # "55 Water Street" is the same address, not a sub-venue.
        self.assertTrue(sublocation_redundant_with_address(
            "55 Water Street", "53-83 Water St"))
        self.assertTrue(sublocation_redundant_with_address(
            "81 Water St", "53-83 Water St"))

    def test_range_endpoints_still_match(self):
        self.assertTrue(sublocation_redundant_with_address(
            "12 Vestry St", "12-16 Vestry St"))
        self.assertTrue(sublocation_redundant_with_address(
            "16 Vestry St", "12-16 Vestry St"))
        self.assertTrue(sublocation_redundant_with_address(
            "14 Vestry St", "12-16 Vestry St"))

    def test_range_check_is_symmetric(self):
        self.assertTrue(sublocation_redundant_with_address(
            "53-83 Water St", "55 Water St"))

    def test_number_outside_range_not_redundant(self):
        self.assertFalse(sublocation_redundant_with_address(
            "91 Water St", "53-83 Water St"))
        self.assertFalse(sublocation_redundant_with_address(
            "45 Water St", "53-83 Water St"))

    def test_parity_mismatch_not_redundant(self):
        # A building range runs down one side of the street, so an even number
        # is not inside an odd range even though it is numerically between.
        self.assertFalse(sublocation_redundant_with_address(
            "54 Water St", "53-83 Water St"))

    def test_queens_hyphenated_address_not_treated_as_range(self):
        # "5-52 47th Ave" is a Queens house number, not a 5-through-52 range.
        # Unequal digit lengths and mismatched parity both veto it.
        self.assertFalse(sublocation_redundant_with_address(
            "30 47th Ave", "5-52 47th Ave"))

    def test_different_street_never_redundant(self):
        self.assertFalse(sublocation_redundant_with_address(
            "55 Main St", "53-83 Water St"))

    def test_leading_room_code_and_ordinal_word(self):
        # loc 507 — DB "150 1st Ave Second Floor" vs sublocation
        # "122 CC 150 First Avenue" (room 122CC). Needs both the leading
        # room-code strip and the First -> 1st ordinal-word normalization.
        self.assertTrue(sublocation_redundant_with_address(
            "122 CC 150 First Avenue", "150 1st Ave Second Floor"))
        self.assertTrue(sublocation_redundant_with_address(
            "150 First Avenue", "150 1st Ave"))

    def test_room_code_strip_does_not_eat_directional(self):
        # "150 W 42nd St" must keep its house number — W is a compass
        # directional, not a room code.
        self.assertEqual(
            _extract_street_address_loose("150 W 42nd St"), "150 w 42 st")
        self.assertFalse(sublocation_redundant_with_address(
            "150 W 42nd St", "42 W 150th St"))

    def test_real_sub_venue_values_preserved(self):
        for sub in ("Studio B", "5th Floor", "The Great Hall", "Suite 630"):
            self.assertFalse(
                sublocation_redundant_with_address(sub, "150 1st Ave"), sub)

    def test_room_code_strip_does_not_eat_real_house_numbers(self):
        # A long word after the number is a venue name, not a room code.
        self.assertEqual(
            _extract_street_address_loose("122 Community Center Dr"),
            "122 community center dr")
        self.assertEqual(
            _extract_street_address_loose("45 East 20th St"), "45 e 20 st")
        self.assertFalse(sublocation_redundant_with_address(
            "45 East 20th St", "150 1st Ave"))


class TestStreetNameSingleTypo(unittest.TestCase):
    """Luma listings for Studio 111 Brooklyn (loc 7707) spell the street
    "Conselya St" while the DB has the correct "Conselyea St", so 10 events
    exported the venue's own address as a sublocation. Tolerate a one-letter
    misspelling of a LONG street name when the house number and street type
    match exactly.

    Verified against all 11,033 distinct (sublocation, address) pairs in the
    DB: 3 newly redundant (all loc 7707), 0 previously-redundant pairs lost --
    the rule only ever adds a match."""

    def test_dropped_letter_in_long_street_name_is_redundant(self):
        for sub in ("111 Conselya St Fl 2, Brooklyn",
                    "111 Conselya St Floor 2, Brooklyn",
                    "111 Conselya St, Brooklyn"):
            self.assertTrue(sublocation_redundant_with_address(
                sub, "111 Conselyea St, 2nd Floor, Brooklyn, NY 11211, USA"),
                sub)

    def test_short_street_names_one_letter_apart_are_not_merged(self):
        # Real distinct streets can sit a single edit apart, so the rule
        # refuses anything under 6 characters.
        self.assertFalse(sublocation_redundant_with_address(
            "26 Bond St, Brooklyn", "26 Pond St, Brooklyn"))

    def test_different_house_number_on_same_street_still_differs(self):
        self.assertFalse(sublocation_redundant_with_address(
            "319 Columbia Street", "315 Columbia St, Brooklyn, NY 11231, USA"))

    def test_different_street_type_is_not_a_typo(self):
        self.assertFalse(sublocation_redundant_with_address(
            "50 Bedford Ave, Brooklyn", "50 Bedford St, New York"))

    def test_directional_suffix_swap_is_not_a_typo(self):
        self.assertFalse(sublocation_redundant_with_address(
            "100 Prospect Park West, Brooklyn",
            "100 Prospect Park East, Brooklyn"))


class TestCrossStreetSuffixAddresses(unittest.TestCase):
    """Galleries and theaters address themselves by cross street ("980 Madison
    at 76th Street" — loc 333 Gagosian, event 97417). The cross street's own
    type token closed the address regex, so the key came out "980 madison at 76
    st" and never matched the DB form "980 madison ave"; the sublocation then
    exported redundantly beside the venue address.

    Verified against all 31,465 (sublocation, address) pairs in the DB: 5 newly
    redundant, 0 previously-redundant pairs lost."""

    def test_gagosian_cross_street_sublocation_is_redundant(self):
        self.assertTrue(sublocation_redundant_with_address(
            "980 Madison at 76th Street",
            "980 Madison Ave, New York, NY 10075, USA"))

    def test_cross_street_clause_is_stripped(self):
        self.assertIsNone(_extract_street_address_loose("980 Madison at 76th Street"))

    def test_typeless_house_address_matches_typed_db_form(self):
        # e93485 / e174275 / e187065 — sublocation drops the street type.
        self.assertTrue(sublocation_redundant_with_address(
            "55 Chrystie", "55 Chrystie St, New York, NY 10002, USA"))

    def test_queens_hyphenated_db_form_still_matches(self):
        # e129834 — DB "5-85 Woodward Ave" glues to "585 woodward ave".
        self.assertTrue(sublocation_redundant_with_address(
            "585 Woodward", "5-85 Woodward Ave, Ridgewood, NY 11385, USA"))

    # --- the strip must not eat addresses that legitimately contain " at " ---

    def test_address_after_the_preposition_is_preserved(self):
        # The house address comes AFTER " at ", so nothing may be stripped.
        self.assertEqual(
            _extract_street_address_loose("Studio B at 150 W 42nd St"),
            "150 w 42 st")
        self.assertTrue(sublocation_redundant_with_address(
            "Studio B at 150 W 42nd St", "150 W 42nd St, New York, NY"))

    def test_sub_venue_named_with_at_is_not_an_address(self):
        for sub, addr in (
            ("The Loft at Prince Street", "177 Prince St, New York, NY 10012, USA"),
            ("Audubon Center at the Boathouse", "101 East Dr, Brooklyn, NY 11225, USA"),
            ("Pier 55 at Hudson River Park",
             "Little Island, Pier 55 at Hudson River Park, New York, NY 10014, USA"),
            ("East Drive at Center Drive", "171 East Dr, Brooklyn, NY 11215"),
        ):
            self.assertFalse(sublocation_redundant_with_address(sub, addr), sub)

    def test_typed_address_before_the_cross_street_is_unchanged(self):
        # e76977 — already matched before the fix; must still match.
        self.assertTrue(sublocation_redundant_with_address(
            "509 Atlantic Avenue at 3rd Avenue, Downtown Brooklyn",
            "509 Atlantic Ave, Brooklyn, NY 11217, USA"))

    def test_typeless_match_requires_the_same_number_and_street(self):
        self.assertFalse(sublocation_redundant_with_address(
            "982 Madison at 76th Street",
            "980 Madison Ave, New York, NY 10075, USA"))
        self.assertFalse(sublocation_redundant_with_address(
            "980 Lexington at 76th Street",
            "980 Madison Ave, New York, NY 10075, USA"))

    def test_room_and_floor_sublocations_still_preserved(self):
        for sub in ("Studio B", "5th Floor", "Suite 630", "Room 4 at the rear"):
            self.assertFalse(
                sublocation_redundant_with_address(sub, "150 1st Ave"), sub)


class TestIntersectionAddresses(unittest.TestCase):
    """Greenmarkets and park entrances are addressed by cross street, not house
    number, so `_extract_street_address_loose` returned None for BOTH sides and
    the redundant sublocation printed anyway.

    Fixtures are locations 798 (Stuyvesant Town Greenmarket) and 82 (Bay Ridge
    Greenmarket, whose DB address carries the intersection AND a parking-lot
    house number)."""

    def test_stuyvesant_town_intersection(self):
        self.assertTrue(sublocation_redundant_with_address(
            "14th Street Loop & Avenue A",
            "14th St Loop & Avenue A, New York, NY 10009, USA"))

    def test_bay_ridge_intersection_behind_a_house_number(self):
        self.assertTrue(sublocation_redundant_with_address(
            "3rd Avenue & 95th Street",
            "3rd Avenue & 95th Street, Walgreen's Parking, "
            "lot 9408 3rd Ave, Brooklyn, NY 11209, USA"))

    def test_order_insensitive(self):
        self.assertTrue(sublocation_redundant_with_address(
            "Avenue A & 14th St Loop", "14th St Loop & Avenue A, New York, NY"))

    def test_and_and_at_separators(self):
        self.assertTrue(sublocation_redundant_with_address(
            "3rd Avenue and 95th Street", "3rd Ave & 95th St, Brooklyn, NY"))
        self.assertTrue(sublocation_redundant_with_address(
            "3rd Avenue at 95th Street", "3rd Ave & 95th St, Brooklyn, NY"))

    def test_standalone_street_names(self):
        self.assertTrue(sublocation_redundant_with_address(
            "Broadway & 176th Street", "Broadway and W 176th St, New York, NY"))

    def test_different_intersection_not_redundant(self):
        self.assertFalse(sublocation_redundant_with_address(
            "3rd Avenue & 96th Street", "3rd Ave & 95th St, Brooklyn, NY"))
        self.assertFalse(sublocation_redundant_with_address(
            "5th Avenue & 95th Street", "3rd Ave & 95th St, Brooklyn, NY"))

    def test_non_street_ampersand_is_not_an_intersection(self):
        # Both sides must actually name a street; "Arts & Crafts Room" doesn't.
        for sub in ("Arts & Crafts Room", "Bar & Lounge", "Ping Pong & Pool"):
            self.assertFalse(
                sublocation_redundant_with_address(
                    sub, "3rd Ave & 95th St, Brooklyn, NY"), sub)

    def test_intersection_does_not_match_a_house_address(self):
        self.assertFalse(sublocation_redundant_with_address(
            "3rd Avenue & 95th Street", "150 1st Ave, New York, NY"))
        self.assertFalse(sublocation_redundant_with_address(
            "Studio B", "3rd Ave & 95th St, Brooklyn, NY"))


class TestBareStreetNames(unittest.TestCase):
    """A sublocation that names only the street the venue is already on says
    strictly less than the venue's address, but neither side parsed as a house
    address so the text survived to the map and inflated every run of the
    /fix-address-mismatches scan.

    Fixtures are locations 1470 (Gowanus Dredgers Bunker, "19th St." vs
    "2 19th St") and 8842 (Central Rock Gym Chelsea, "27th Street" vs
    "537 W 27th St")."""

    def test_bare_street_against_house_address(self):
        self.assertTrue(sublocation_redundant_with_address(
            "19th St.", "2 19th St, Brooklyn, NY 11232, USA"))
        self.assertTrue(sublocation_redundant_with_address(
            "27th Street", "537 W 27th St, New York, NY 10001"))

    def test_directional_is_ignored_on_either_side(self):
        self.assertTrue(sublocation_redundant_with_address(
            "West 21st Street", "522 W 21st St, New York, NY 10011, USA"))
        self.assertTrue(sublocation_redundant_with_address(
            "12th St", "Highlawn Ave & W 12th St, Brooklyn, NY 11223, USA"))

    def test_street_only_db_address(self):
        # loc 5305 — an Open Street's address is the corridor itself.
        self.assertTrue(sublocation_redundant_with_address(
            "34th Avenue, Jackson Heights", "34th Ave, Queens, NY 11372, USA"))

    def test_named_street_and_standalone_street(self):
        self.assertTrue(sublocation_redundant_with_address(
            "Water Grant Street", "71 Water Grant St, Yonkers, NY 10701, USA"))
        self.assertTrue(sublocation_redundant_with_address(
            "Rose St", "Gotham Park, 1 Rose St, New York, NY 10038, USA"))

    # --- a house number is never a bare street name ---

    def test_house_numbers_are_not_bare_street_names(self):
        for addr in ("112 W 34th St", "34-12 36th Ave", "626B 10th Ave"):
            self.assertIsNone(_bare_street_name(addr), addr)

    def test_queens_hyphenated_address_survives(self):
        # "34-12 36th Ave" must still parse as a house address, and must not
        # collapse onto every other event on 36th Ave.
        self.assertEqual(
            _extract_street_address_loose("34-12 36th Ave"), "3412 36 ave")
        self.assertFalse(sublocation_redundant_with_address(
            "34-12 36th Ave", "5-11 36th Ave, Queens, NY 11106"))
        self.assertTrue(sublocation_redundant_with_address(
            "34-12 36th Ave", "34-12 36th Ave, Astoria, NY 11106, USA"))

    def test_apartment_letter_house_number_survives(self):
        self.assertEqual(
            _extract_street_address_loose("626B 10th Ave"), "626 10 ave")
        self.assertFalse(sublocation_redundant_with_address(
            "626B 10th Ave", "800 10th Ave, New York, NY 10019"))

    def test_directional_house_address_is_not_a_street_name(self):
        self.assertFalse(sublocation_redundant_with_address(
            "112 W 34th St", "300 W 34th St, New York, NY 10001"))

    # --- true negatives: real detail that must keep publishing ---

    def test_sub_venue_qualifiers_are_preserved(self):
        for sub in ("40th Street Plaza", "14th Street corridor",
                    "71st Street Soccer Field", "87th Street Lawn",
                    "95th Street Compost Compound"):
            self.assertIsNone(_bare_street_name(sub), sub)

    def test_room_after_the_comma_is_preserved(self):
        # The comma tail must be a place qualifier, not content.
        self.assertIsNone(_bare_street_name("Adams Street, Multipurpose Room"))
        self.assertFalse(sublocation_redundant_with_address(
            "Adams Street, Multipurpose Room", "9 Adams St, Brooklyn, NY 11201, USA"))
        self.assertIsNone(_bare_street_name(
            "Centre Street, Domino Park, Rockefeller Center, Buffalo"))

    def test_different_street_is_not_redundant(self):
        # loc 1957 Shoelace Park — the sublocation names a cross street the
        # venue's address does not.
        self.assertFalse(sublocation_redundant_with_address(
            "227th Street",
            "Shoelace Park, East 233rd St. &, Bronx Riv Pkwy, Bronx, NY 10467, USA"))
        self.assertFalse(sublocation_redundant_with_address(
            "9th St.", "200 4th Ave, Brooklyn, NY 11217, USA"))


class TestLetteredAvenues(unittest.TestCase):
    """Brooklyn's lettered avenues run C through Z, but the loose extractor's
    explicit lettered-avenue case only covered Manhattan's Avenue A-D, so every
    "<num> Ave <letter>" address past D parsed as None on BOTH sides and the
    redundancy check reported a false mismatch.

    Fixture is location 4508 (Marine Park Coffee): DB "3411 Ave S" vs the
    listing's "3411 Ave. S, Brooklyn, NY 11234, USA" — the same address, and
    Google's own canonical spelling carries the period."""

    def test_letter_past_d_normalizes(self):
        self.assertEqual(
            _extract_street_address_loose("3411 Ave. S, Brooklyn, NY 11234, USA"),
            "3411 ave s")
        self.assertEqual(
            _extract_street_address_loose("3411 Ave S, Brooklyn, NY 11234"),
            "3411 ave s")
        self.assertEqual(
            _extract_street_address_loose("2900 Avenue H, Brooklyn, NY 11210, USA"),
            "2900 ave h")

    def test_redundant_across_period_spelling(self):
        self.assertTrue(sublocation_redundant_with_address(
            "3411 Ave. S, Brooklyn, NY 11234, USA", "3411 Ave S, Brooklyn, NY 11234"))
        self.assertTrue(sublocation_redundant_with_address(
            "3301 Avenue U", "3301 Ave U, Brooklyn, NY 11234, USA"))

    def test_avenue_a_through_d_still_work(self):
        self.assertEqual(
            _extract_street_address_loose("85 Avenue A, New York, NY 10009, USA"),
            "85 ave a")
        self.assertTrue(sublocation_redundant_with_address(
            "101 Avenue D", "101 Avenue D, New York, NY 10009, USA"))

    def test_different_lettered_avenue_is_not_redundant(self):
        self.assertFalse(sublocation_redundant_with_address(
            "3411 Ave. T, Brooklyn, NY 11234", "3411 Ave S, Brooklyn, NY 11234"))

    def test_named_avenue_with_trailing_directional_is_untouched(self):
        # "Park Avenue South" / "5th Ave N" are street names, not lettered
        # avenues: the house number never sits immediately before "ave".
        self.assertEqual(
            _extract_street_address_loose("100 Park Ave S, New York, NY 10017"),
            "100 park ave")
        self.assertFalse(sublocation_redundant_with_address(
            "100 Park Ave S", "100 Ave S, Brooklyn, NY 11234"))


class TestQueensHyphenatedHouseNumbers(unittest.TestCase):
    """Queens/Bronx block-lot addresses ("180-04 State Rd") lose their zero pad
    freely in source text. Before 2026-08-23 the key was built by deleting the
    hyphen, so "180-04" -> 18004 but "180-4" -> 1804 and the redundancy check
    reported a false mismatch on loc 10077 (Roxbury 9/11 Memorial)."""

    def test_missing_zero_pad_normalizes_to_the_padded_form(self):
        self.assertEqual(_flatten_house_number('180-4'), '18004')
        self.assertEqual(_flatten_house_number('180-04'), '18004')

    def test_unpadded_and_padded_addresses_share_a_key(self):
        for unpadded, padded in (
            ('180-4 State Road', '180-04 State Rd'),
            ('1-2 Astoria Boulevard', '1-02 Astoria Blvd'),
        ):
            self.assertEqual(
                _extract_street_address_loose(unpadded),
                _extract_street_address_loose(padded),
                unpadded)

    def test_roxbury_sublocation_is_redundant_with_its_address(self):
        # The exact 2026-08-23 finding.
        self.assertTrue(sublocation_redundant_with_address(
            '180-4 State Road', '180-04 State Rd, Queens, NY 11412, USA'))

    def test_two_digit_lots_keep_their_existing_key(self):
        # Already-conventional forms must not shift, or every stored key moves.
        for num, expected in (
            ('45-50', '4550'),
            ('31-10', '3110'),
            ('5-11', '511'),
            ('180-04', '18004'),
        ):
            self.assertEqual(_flatten_house_number(num), expected, num)

    def test_plain_house_numbers_are_untouched(self):
        for num in ('150', '1', '9', '1600'):
            self.assertEqual(_flatten_house_number(num), num)


class TestStreetBlockAndRangeForms(unittest.TestCase):
    """GrowNYC addresses every greenmarket as a block ("2nd Avenue between 90th
    & 91st Streets") while the DB carries the corner ("90th St & 2nd Ave"), and
    Jackson Heights' corridor locations are addressed at a mid-block
    intersection while the sublocation restates the whole range.

    Fixtures: locations 727, 494, 111, 428, 669 (greenmarkets), 8884 (17th St
    Open Street), 8936 (E 100th St Open Street), 8345 / 8547 (Jackson Heights
    corridors)."""

    def test_greenmarket_block_forms(self):
        for sub, addr in (
            ("2nd Avenue between 90th & 91st Streets",
             "90th Street &, 2nd Ave, New York, NY 10128, USA"),
            ("149th Street between Park & Morris Avenues",
             "149th St &, Park Ave, Bronx, NY 10451, USA"),
            ("14th Avenue between 49th & 50th Streets",
             "14th Ave &, 50th St, Brooklyn, NY 11219, USA"),
            ("79th Street between 34th Ave & Northern Boulevard",
             "34th Ave & 79th Street &, 80th St, Jackson Heights, NY 11372, USA"),
            ("192nd Street between Grand Concourse & Valentine Avenue",
             "192nd St &, Grand Concourse, Bronx, NY 10458, USA"),
        ):
            self.assertTrue(sublocation_redundant_with_address(sub, addr), sub)

    def test_shared_plural_street_type_is_distributed(self):
        # "49th & 50th Streets" — the type applies to both sides.
        self.assertEqual(
            _extract_street_block("14th Avenue between 49th & 50th Streets"),
            ("14 ave", ["49 st", "50 st"]))
        self.assertEqual(
            _extract_street_block("149th Street between Park & Morris Avenues"),
            ("149 st", ["park ave", "morris ave"]))

    def test_parenthesised_and_and_separated_blocks(self):
        self.assertTrue(sublocation_redundant_with_address(
            "100th St. (between Lexington & 3rd Aves)",
            "Lexington Ave & E 100th St, New York, NY 10029, USA"))
        self.assertTrue(sublocation_redundant_with_address(
            "17th Street between 5th Ave. and 6th Ave.",
            "5th Ave & 17th St, Brooklyn, NY 11215, USA"))
        self.assertTrue(sublocation_redundant_with_address(
            "Decatur Street btw Howard Ave and Saratoga Ave, Brooklyn",
            "Howard Ave & Decatur St, Brooklyn, NY 11233"))

    def test_block_must_share_the_main_street(self):
        # Right block shape, wrong corridor.
        self.assertFalse(sublocation_redundant_with_address(
            "5th Avenue between 90th & 91st Streets",
            "90th Street &, 2nd Ave, New York, NY 10128, USA"))
        # Right corridor, neither cross street matches.
        self.assertFalse(sublocation_redundant_with_address(
            "2nd Avenue between 40th & 41st Streets",
            "90th Street &, 2nd Ave, New York, NY 10128, USA"))

    def test_db_address_written_in_the_same_block_form(self):
        # loc 15 (82nd Street Greenmarket): Google formatted the DB address as
        # the block itself, with a comma right after the "&" that used to cut
        # the second cross street off, and dropped the "82nd" ordinal so the
        # main street read as a house number.
        self.assertTrue(sublocation_redundant_with_address(
            "82nd Street between 1st & York Avenues",
            "82 St between 1st Ave &, York Ave, New York, NY 10128, USA"))
        self.assertTrue(sublocation_redundant_with_address(
            "Cortelyou Road btw Argyle Road & Rugby Rd",
            "Cortelyou Road btw Argyle Road &, Rugby Rd, Brooklyn, NY 11226, USA"))
        # Same shape, different corridor / different cross streets.
        self.assertFalse(sublocation_redundant_with_address(
            "79th Street between 1st & York Avenues",
            "82 St between 1st Ave &, York Ave, New York, NY 10128, USA"))
        self.assertFalse(sublocation_redundant_with_address(
            "82nd Street between 1st & York Avenues",
            "Union Square W &, E 17th St, New York, NY 10003, USA"))

    def test_block_does_not_fire_against_a_house_address(self):
        self.assertFalse(sublocation_redundant_with_address(
            "8th St. between Aves C and D",
            "Green Oasis, 370 E 8th St, New York, NY 10009, USA"))

    def test_corridor_range_covers_the_addressed_corner(self):
        self.assertTrue(sublocation_redundant_with_address(
            "69th Street to 89th Street", "37th Ave & 79th St, Queens, NY 11372, USA"))
        self.assertTrue(sublocation_redundant_with_address(
            "69th Street to 89th Street", "79th St & Northern Blvd, Queens, NY 11372, USA"))

    def test_range_outside_the_address_is_not_redundant(self):
        self.assertFalse(sublocation_redundant_with_address(
            "69th Street to 89th Street", "37th Ave & 95th St, Queens, NY 11372, USA"))

    def test_range_requires_matching_street_types(self):
        # "5th Ave to 9th Ave" must not match an intersection at 7th *Street*.
        self.assertFalse(sublocation_redundant_with_address(
            "5th Avenue to 9th Avenue", "Berry St & 7th St, Brooklyn, NY 11211"))

    def test_hyphen_is_not_a_range_separator(self):
        # Queens house numbers use the same punctuation.
        self.assertIsNone(_street_range_sides("34-12 36th Ave"))
        self.assertIsNone(_street_range_sides("5-52 47th Ave"))


class TestSublocationLooksLikeAddress(unittest.TestCase):
    """The /fix-address-mismatches scan's candidate filter. Text that merely
    starts with a number and mentions a street type is not necessarily an
    address — "65th Street Entrance" and "14TH ST. Mainstage" name a door and a
    room, and no address fix can ever resolve them, so they sat in the
    candidate list run after run."""

    def test_entrance_and_room_labels_are_not_addresses(self):
        for sub in ("65th Street Entrance", "42nd Street Entrance",
                    "24th floor terrace", "14TH ST. Mainstage",
                    "14TH ST. Upstairs", "1st floor (39th Ave entrance)",
                    "40th Street Plaza", "95th Street Compost Compound",
                    "68th Street Campus", "86th Street Side of Neue Galerie"):
            self.assertFalse(sublocation_looks_like_address(sub), sub)

    def test_house_addresses_are_always_addresses(self):
        for sub in ("112 W 34th St", "34-12 36th Ave", "626B 10th Ave",
                    "6 River Terrace", "1514 Townsend Ave, Bronx",
                    "529 5th Ave, Floor 2", "8 W 38th St 3rd Floor, Warhol Room"):
            self.assertTrue(sublocation_looks_like_address(sub), sub)

    def test_street_forms_without_a_house_number_still_count(self):
        for sub in ("19th St.", "27th Street", "116th Street and Riverside Drive",
                    "69th Street to 89th Street",
                    "2nd Avenue between 90th & 91st Streets"):
            self.assertTrue(sublocation_looks_like_address(sub), sub)

    def test_plain_sub_venues_are_not_addresses(self):
        for sub in ("Studio B", "5th Floor", "The Great Hall", "Suite 630", ""):
            self.assertFalse(sublocation_looks_like_address(sub), sub)


class _RecordingCursor:
    """Minimal cursor stub that records executed SQL for assertions."""

    def __init__(self):
        self.statements = []

    def execute(self, sql, params=None):
        self.statements.append((sql, params))

    def fetchone(self):
        if 'ce.location_name' in self.statements[-1][0]:
            return (1, 464, None, None, None, 'Listing event')
        return (0,)


class _NoopConnection:
    def commit(self):
        pass


class TestApplyCrawledDetailsEmoji(unittest.TestCase):
    """The detail crawl must not wipe an existing emoji with an empty result.

    Single-event extraction frequently returns no emoji; writing that NULL over
    the crawl_event left the merged event blank on the map (e.g. "Poetry Night
    at Barzakh Café"). The UPDATE should only touch emoji when one was found.
    """

    _TAG_CONTEXT = ({}, {}, set(), [])  # tag_rules, ancestor_map, root_tags, disambig

    def _run(self, emoji):
        cursor = _RecordingCursor()
        apply_crawled_details(
            cursor, _NoopConnection(), 123,
            {'description': 'A real description.', 'hashtags': [], 'emoji': emoji},
            self._TAG_CONTEXT,
        )
        # The crawl_events UPDATE is the statement that sets description.
        update = next(s for s in cursor.statements
                      if s[0].startswith("UPDATE crawl_events SET"))
        return update

    def test_empty_emoji_does_not_overwrite(self):
        sql, params = self._run('')
        self.assertNotIn("emoji = %s", sql)
        self.assertEqual(params, ['A real description.', 123])

    def test_missing_description_leaves_the_stored_one_alone(self):
        # extract_single_event omits `description` when the page yielded only a
        # placeholder; the venue/dates it DID find must still land, and the
        # stored description must not be overwritten with nothing.
        cursor = _RecordingCursor()
        apply_crawled_details(
            cursor, _NoopConnection(), 123,
            {'hashtags': [], 'emoji': '', 'location': 'NYC-DSA Office',
             'sublocation': '14 Jefferson St, New York, NY 10002'},
            self._TAG_CONTEXT,
        )
        sql, params = next(s for s in cursor.statements if s[0].startswith("UPDATE crawl_events SET"))
        self.assertNotIn("description = %s", sql)
        self.assertIn("location_name = %s", sql)
        self.assertIn("sublocation = %s", sql)
        self.assertEqual(params[:2], ['NYC-DSA Office', '14 Jefferson St, New York, NY 10002'])

    def test_blocked_emoji_does_not_overwrite(self):
        sql, _ = self._run('⬛')
        self.assertNotIn("emoji = %s", sql)

    def test_real_emoji_is_written(self):
        sql, params = self._run('🎤')
        self.assertIn("emoji = %s", sql)
        self.assertEqual(params, ['A real description.', '🎤', 123])

    def test_unseen_detail_emoji_is_preserved_and_queued_with_event_context(self):
        from unittest.mock import patch
        cursor = _RecordingCursor()
        with patch('icon_catalog.unknown_emoji', return_value=True):
            apply_crawled_details(cursor, _NoopConnection(), 123,
                {'description': 'A real description.', 'hashtags': [], 'emoji': '🎤', 'name': 'Open mic'},
                self._TAG_CONTEXT)
        queued = next(params for sql, params in cursor.statements if 'INSERT INTO icon_review_queue' in sql)
        self.assertEqual(queued[1:], ('🎤', 'crawl_events', 123, 'Open mic'))
        update = next(params for sql, params in cursor.statements if sql.startswith('UPDATE crawl_events SET'))
        self.assertIn('🎤', update)


def _make_locations_map(entries, website_scoped=None, alternate_names=None,
                        short_names=None):
    """Build a minimal locations_map for get_location_id from (name, id) pairs."""
    names = {}
    for name, lid in entries:
        names[_normalize_location_name(name)] = {'id': lid, 'emoji': 'X', 'name': name}
    scoped = {}
    for wid, alts in (website_scoped or {}).items():
        scoped[wid] = {
            _normalize_location_name(n): {'id': lid, 'emoji': 'X', 'name': n}
            for n, lid in alts
        }

    def _tier(pairs):
        return {
            _normalize_location_name(n): {'id': lid, 'emoji': 'X', 'name': n}
            for n, lid in (pairs or [])
        }

    return {
        'names': names, 'alternate_names': _tier(alternate_names),
        'short_names': _tier(short_names), 'addresses': {},
        'website_scoped': scoped, 'website_linked': {}, 'city_states': {},
    }


class TestShortNormalizedNamesReachExactTiers(unittest.TestCase):
    """A venue whose normalized name is <= 3 chars must still be reachable by
    an EXACT match on its own name.

    The `> 3` floor guards prefix/fuzzy matching, but applied to key-building it
    meant no search keys were built at all, so Steps 1-2 never ran: 7 locations
    (OS NYC, d.b.a., Q.E.D., …) and 46 curated alternate names ('P.I.T.',
    'JCC Manhattan', …) were unreachable by name and their events went NULL on
    every crawl. Found 2026-08-27; measured 86 short keys live, 0 ambiguous.
    Short keys stay OUT of prefix/fuzzy matching.
    """

    def _id(self, loc, locmap, website_id=None):
        res = get_location_id(loc, None, 'site', 'Some Event', locmap,
                              website_id=website_id)
        return (res or {}).get('id')

    def test_short_name_matches_names_tier(self):
        m = _make_locations_map([('d.b.a.', 2423)])
        self.assertEqual(self._id('d.b.a.', m), 2423)

    def test_short_name_after_area_strip_matches(self):
        # "JCC Manhattan" -> "jcc": the area qualifier is stripped, leaving a
        # 3-char key that the old floor rejected.
        m = _make_locations_map([], alternate_names=[('JCC Manhattan', 3351)])
        self.assertEqual(self._id('JCC Manhattan', m), 3351)

    def test_short_key_matches_short_names_tier(self):
        m = _make_locations_map([], short_names=[('P.I.T.', 883)])
        self.assertEqual(self._id('P.I.T.', m), 883)

    def test_unknown_short_name_still_unmapped(self):
        m = _make_locations_map([('Brooklyn Bowl', 42)])
        self.assertIsNone(self._id('zz', m))
        self.assertIsNone(self._id('q', m))

    def test_short_key_does_not_prefix_match_a_longer_venue(self):
        # 'os' must NOT reach "Osteria Brooklyn" — short keys are exact-only.
        m = _make_locations_map([('Osteria Brooklyn', 77)])
        self.assertIsNone(self._id('OS NYC', m))

    # ------------------------------------------------------------------
    # Index side (fixed 2026-09-02). Everything above builds the map by hand
    # via `_make_locations_map`, which is exactly why it kept passing while the
    # bug survived: `build_locations_map` applied the SAME `>= 3` floor at four
    # sites (normalized_main, normalized_alt, normalized_short, website-scoped
    # alt), so a name normalizing to 1-2 chars was indexed NOWHERE. The query
    # side built the key 'os' and the index had nothing under it, so #2986
    # "OS NYC" stayed unreachable and its events went NULL every crawl.
    #
    # These tests therefore go through the REAL build_locations_map. A hand-built
    # map cannot detect an index-side floor.
    # ------------------------------------------------------------------

    def _real_map(self, locations, website_linked=None, roving=None):
        """Build a real locations_map from (id, name, short_name, alts) tuples."""
        rows = []
        for lid, name, short_name, alts in locations:
            rows.append({'id': lid, 'name': name, 'short_name': short_name,
                         'address': '', 'lat': 1.0, 'lng': 1.0, 'emoji': 'X',
                         'alternate_names': list(alts or []),
                         'website_scoped_names': {}})
        real_all = processor.db.get_all_locations
        real_wl = processor.db.get_website_locations_map
        real_rv = processor.db.get_roving_organizer_websites
        processor.db.get_all_locations = lambda cursor: rows
        processor.db.get_website_locations_map = lambda cursor: dict(website_linked or {})
        processor.db.get_roving_organizer_websites = lambda cursor: set(roving or ())
        processor.db.get_website_names = lambda cursor: {}
        try:
            return build_locations_map(None)
        finally:
            processor.db.get_all_locations = real_all
            processor.db.get_website_locations_map = real_wl
            processor.db.get_roving_organizer_websites = real_rv

    def test_two_char_normalized_name_is_indexed(self):
        # The reported case: "OS NYC" -> 'os', two chars, under the old floor.
        m = self._real_map([(2986, 'OS NYC', None, [])])
        self.assertIn('os', m['names'])
        self.assertEqual(self._id('OS NYC', m), 2986)

    def test_two_char_normalized_name_matches_both_directions(self):
        # Stored "OS NYC" and incoming "OS NYC" must both reduce to 'os'...
        m = self._real_map([(2986, 'OS NYC', None, [])])
        self.assertEqual(self._id('OS NYC', m), 2986)
        # ...and the bare / differently-qualified forms reach it too.
        self.assertEqual(self._id('OS', m), 2986)
        self.assertEqual(self._id('OS New York', m), 2986)

    def test_two_char_normalized_alternate_name_is_indexed(self):
        m = self._real_map([(2986, 'Some Longer Venue', None, ['OS NYC'])])
        self.assertEqual(self._id('OS NYC', m), 2986)

    def test_two_char_normalized_short_name_is_indexed(self):
        m = self._real_map([(2986, 'Some Longer Venue', 'OS NYC', [])])
        self.assertEqual(self._id('OS NYC', m), 2986)

    def test_incoming_area_qualifier_still_matches_a_plain_stored_name(self):
        # The pre-existing behavior the suffix-strip exists FOR, which the fix
        # must not break: a listing says "Foo NYC", the location row is "Foo".
        # Multi-word so it clears every length floor on both sides.
        m = self._real_map([(501, 'Hart Bar', None, [])])
        self.assertEqual(self._id('Hart Bar NYC', m), 501)
        self.assertEqual(self._id('Hart Bar Brooklyn', m), 501)
        # ...and the reverse: stored "<name> NYC", incoming plain.
        m2 = self._real_map([(502, 'Pocket Bar NYC', None, [])])
        self.assertEqual(self._id('Pocket Bar NYC', m2), 502)
        self.assertEqual(self._id('Pocket Bar', m2), 502)

    def test_short_index_key_is_exact_only_never_prefix_or_fuzzy(self):
        # Widening the index must not widen Steps 4/5, which scan every key in a
        # tier. A 2-char key is tracked in `short_index_keys` and skipped there,
        # so no LONGER source name may start resolving to it.
        m = self._real_map([(2986, 'OS NYC', None, [])])
        self.assertEqual(m['short_index_keys'], {'os'})
        for unrelated in ('Oswego Community Center', 'Osteria Brooklyn',
                          'OSA Gallery', 'Ossining Public Library'):
            self.assertIsNone(self._id(unrelated, m), unrelated)


class TestExactKeyBeatsHeuristicVariant(unittest.TestCase):
    """A heuristic suffix-strip/-completion variant must never outrank the key
    the source actually gave us, in ANY tier.

    Regression: `get_location_id` looped tiers outermost, so the stripped
    "park slope" variant of "Park Slope Library" matched names["park slope"] —
    the neighborhood GENERIC — before alternate_names["park slope library"] —
    the real branch — was consulted. Branches were reachable only when their
    PRIMARY name was literally "<Neighborhood> Library"; every alt-reachable
    branch silently dumped its events onto the neighborhood pin. On the
    2026-07-27 BPL crawl this sent 6 of 6 "Park Slope Library" events to the
    generic.
    """

    def _id(self, loc, locmap, website_id=None, sub=None, event_name='Some Event'):
        res = get_location_id(loc, sub, 'site', event_name, locmap, website_id=website_id)
        return (res or {}).get('id')

    def test_branch_alt_beats_stripped_neighborhood_generic(self):
        m = _make_locations_map(
            [('Park Slope', 2505)],                       # neighborhood generic
            alternate_names=[('Park Slope Library', 117)])  # the actual branch
        self.assertEqual(self._id('Park Slope Library', m), 117)

    def test_branch_short_name_also_beats_generic(self):
        m = _make_locations_map(
            [('Park Slope', 2505)],
            short_names=[('Park Slope Library', 117)])
        self.assertEqual(self._id('Park Slope Library', m), 117)

    def test_renamed_branch_still_wins_via_names_tier(self):
        # The proven Flatbush fix (rename the branch) must keep working.
        m = _make_locations_map([('Flatbush', 2425), ('Flatbush Library', 297)])
        self.assertEqual(self._id('Flatbush Library', m), 297)

    def test_stripped_variant_still_used_when_nothing_exact_matches(self):
        # The heuristic is demoted, NOT removed: with no "X Library" row
        # anywhere, stripping to the bare name must still resolve.
        m = _make_locations_map([('Pleasant Village', 640)])
        self.assertEqual(self._id('Pleasant Village Community Garden', m), 640)

    def test_room_completion_variant_still_resolves(self):
        # "Branch, Room" completion (the ' library' suffix ADD) still works.
        m = _make_locations_map([('Highlawn Library', 388)])
        self.assertEqual(self._id('Highlawn, Meeting Room', m), 388)

    def test_exact_location_beats_event_name_match(self):
        # Group order also keeps the event name last, as before.
        m = _make_locations_map([('Bryant Park', 700), ('Winter Village', 800)])
        self.assertEqual(
            self._id('Bryant Park', m, event_name='Winter Village'), 700)


class TestLocationTripwireGuard(unittest.TestCase):
    """The fuzzy token-overlap tripwire must not fuse two unrelated venues that
    share only a generic phrase ("X Training Center", "Pier N at Hudson River
    Park") but differ in a distinctive token. Regression for "Babes!" mapping to
    DEP Training Center via "BCC training center"."""

    def _id(self, loc, locmap, website_id=None, sub=None, event_name='Some Event'):
        res = get_location_id(loc, sub, 'site', event_name, locmap, website_id=website_id)
        return (res or {}).get('id')

    def test_acronym_swap_rejected(self):
        m = _make_locations_map([('DEP Training Center', 1927)])
        self.assertIsNone(self._id('BCC training center', m))

    def test_distinct_streetname_rejected(self):
        m = _make_locations_map([('Maple Street Community Garden', 525)])
        self.assertIsNone(self._id('Java Street Community Garden', m))

    def test_distinct_number_rejected(self):
        m = _make_locations_map([('55 Washington Street', 5757)])
        self.assertIsNone(self._id('100 Washington Street', m))

    def test_distinct_pier_number_rejected(self):
        m = _make_locations_map([('Pier 66 at Hudson River Park', 4867)])
        self.assertIsNone(self._id('Pier 25 at Hudson River Park', m))

    def test_typo_still_matches(self):
        # The tripwire's original purpose — single-char typo recovery.
        m = _make_locations_map([('Le Petit Versailles', 500)])
        self.assertEqual(self._id('La Petit Versailles', m), 500)

    def test_saint_abbreviation_still_matches(self):
        m = _make_locations_map([('St. Nicholas Park', 782)])
        self.assertEqual(self._id('Saint Nicholas Park', m), 782)

    def test_corporate_suffix_still_matches(self):
        m = _make_locations_map([('Urbani Truffles USA Corp', 5788)])
        self.assertEqual(self._id('Urbani Truffles USA Inc', m), 5788)

    def test_hyphen_join_still_matches(self):
        # "Mid Hudson" vs "Mid-Hudson": normalization joins the hyphen, so the
        # leftover tokens differ on token count — the guard must reconcile them
        # via containment ("hudson" ⊂ "midhudson") rather than reject.
        m = _make_locations_map([('Mid-Hudson Discovery Museum', 4951)])
        self.assertEqual(self._id('Mid Hudson Discovery Museum', m), 4951)

    def test_website_scoped_alt_resolves_bcc(self):
        # With the curated per-website alt, the same input now resolves to BCC.
        m = _make_locations_map(
            [('DEP Training Center', 1927), ('Brooklyn Comedy Collective', 143)],
            website_scoped={60: [('BCC training center', 143)]})
        self.assertEqual(self._id('BCC training center', m, website_id=60), 143)


class TestVenueTypeWordSwap(unittest.TestCase):
    """Two names that are token-identical apart from one venue-TYPE word each
    name different KINDS of place, so they must not fuse — however close the
    Levenshtein ratio gets.

    Regression: with the prefix tier correctly rejecting the ambiguous key
    "brooklyn public library" (18 BPL branches), the bare string "Brooklyn
    Public Library" resolved to loc 4195 "Brooklyn Public House" — a bar at 247
    Dekalb Ave. The significant-leftover tripwire could not see it: one of the
    two differing tokens ("library") is a generic venue word, so `sig_v and
    sig_k` is never both-true.

    The veto is deliberately narrow — it compares the SOURCE name against the
    candidate key, and nothing else. A/B over all 60,644 crawl_event location
    triples: as shipped it changes exactly one resolution (a genuine mis-pin);
    extending it to the tripwire's stripped/completed variants took out 8 venues
    that were resolving correctly, because venue types nest ("Betsy Head Pool"
    is IN Betsy Head Park, the Book Festival's "Brooklyn Borough Plaza" is at
    Borough Hall). Those co-location cases are pinned below.
    """

    def _id(self, loc, locmap, website_id=None, sub=None, event_name='Some Event'):
        res = get_location_id(loc, sub, 'site', event_name, locmap, website_id=website_id)
        return (res or {}).get('id')

    # --- the reported case: Library vs House ---------------------------------
    def test_library_vs_house_rejected(self):
        # Reaches the candidate through the PREFIX tier: the generic-stripped
        # variant "brooklyn public" covers 15/21 = 0.71 of "brooklyn public
        # house" and re-completes with a different venue type.
        m = _make_locations_map([('Brooklyn Public House', 4195)])
        self.assertIsNone(self._id('Brooklyn Public Library', m))

    def test_library_still_resolves_when_the_branch_exists(self):
        # The guard rejects the bar, not the library.
        m = _make_locations_map([('Brooklyn Public House', 4195)],
                                alternate_names=[('Brooklyn Public Library', 151)])
        self.assertEqual(self._id('Brooklyn Public Library', m), 151)

    def test_other_venue_type_swaps_rejected(self):
        # "The Cornerstone Center" (a Harlem writing-workshop venue) resolved to
        # "Cornerstone Bar" in MINEOLA — the one resolution this change moves
        # across the whole crawl_events corpus.
        self.assertIsNone(
            self._id('The Cornerstone Center', _make_locations_map([('Cornerstone Bar', 4100)])))
    def test_swap_rejected_at_the_fuzzy_tier(self):
        # Same shape reached through the FUZZY tier, where the location name +
        # sublocation is what scores against the key: "… Thrift Cafe" is not the
        # "… Thrift Shop" however close the ratio.
        m = _make_locations_map([('Housing Works Chelsea Thrift Shop', 6475)])
        self.assertIsNone(self._id('Housing Works', m, sub='Chelsea thrift cafe'))
        # ...and the same input naming the SAME type still resolves.
        self.assertEqual(self._id('Housing Works', m, sub='Chelsea thrift shop'), 6475)

    # --- venue types that NEST must still resolve ----------------------------
    def test_facility_inside_its_park_still_resolves(self):
        # A pool/pier/plaza sits INSIDE the park it is named after and we have
        # no row of its own for it, so the park pin is the correct answer.
        m = _make_locations_map([('Betsy Head Park', 1354)])
        self.assertEqual(self._id('Betsy Head Pool', m), 1354)
        m = _make_locations_map([('Saxon Woods Park', 6650)])
        self.assertEqual(
            self._id('Saxon Woods Pool', m,
                     sub='1800 Mamaroneck Avenue, White Plains, NY'), 6650)

    def test_plaza_at_the_hall_still_resolves(self):
        m = _make_locations_map([('Brooklyn Borough Hall', 136)])
        self.assertEqual(
            self._id('Brooklyn Borough Plaza', m, sub='Makers and Creators Area'), 136)

    def test_shop_store_synonym_still_resolves(self):
        m = _make_locations_map([('Housing Works Chelsea Thrift Shop', 6475)])
        self.assertEqual(self._id('Housing Works', m, sub='Chelsea thrift store'), 6475)

    # --- same venue type must still match ------------------------------------
    def test_same_generic_word_still_matches(self):
        # Identical venue type, one distinctive token differing by a typo: the
        # tripwire's original purpose, untouched.
        m = _make_locations_map([('Bushwick Community Center', 900)])
        self.assertEqual(self._id('Bushwik Community Center', m), 900)

    def test_spelling_variant_of_the_same_type_still_matches(self):
        # "theater"/"theatre" and "harbor"/"harbour" are the SAME venue type.
        m = _make_locations_map([('Brooklyn Center Theatre', 901)])
        self.assertEqual(self._id('Brooklyn Center Theater', m), 901)

    def test_singular_plural_type_still_matches(self):
        m = _make_locations_map([('Mana Contemporary Studios', 902)])
        self.assertEqual(self._id('Mana Contemporary Studio', m), 902)

    def test_pure_subset_is_not_a_swap(self):
        # One side having NO leftover is a prefix/suffix relationship, which the
        # prefix tier is entitled to resolve.
        m = _make_locations_map([('Pleasant Village', 640)])
        self.assertEqual(self._id('Pleasant Village Community Garden', m), 640)

    # --- a genuinely significant leftover keeps the OLD behaviour ------------
    def test_significant_leftover_still_rejected(self):
        m = _make_locations_map([('DEP Training Center', 1927)])
        self.assertIsNone(self._id('BCC training center', m))

    def test_significant_leftover_against_generic_swap_unchanged(self):
        # "meeting"/"room" vs "library": one leftover is distinctive, so this is
        # NOT a venue-type swap — the existing suffix-completion behaviour that
        # resolves "Highlawn, Meeting Room" -> Highlawn Library must survive.
        m = _make_locations_map([('Highlawn Library', 388)])
        self.assertEqual(self._id('Highlawn, Meeting Room', m), 388)

    # --- the predicate itself ------------------------------------------------
    def test_predicate(self):
        self.assertTrue(_venue_type_swap_names('brooklyn public library',
                                               'brooklyn public house'))
        self.assertTrue(_venue_type_swap_names('east river park', 'east river bar'))
        # same word, spelling variants, subset, distinctive leftovers
        self.assertFalse(_venue_type_swap_names('east river park', 'east river park'))
        self.assertFalse(_venue_type_swap_names('brooklyn center theater',
                                                'brooklyn center theatre'))
        self.assertFalse(_venue_type_swap_names('picnic house',
                                                'prospect park picnic house'))
        self.assertFalse(_venue_type_swap_names('java street community garden',
                                                'maple street community garden'))
        self.assertFalse(_venue_type_swap_names('', 'east river bar'))


class TestCrossWebsiteScopedAltFallback(unittest.TestCase):
    """An EXACT match on a curated website-scoped alternate name is real venue
    knowledge. When nothing else in the cascade matched, honoring it for a
    different website beats returning NULL (which spawns a duplicate event).

    Regression: "Prospect Park Picnic House" (location 6434) had that exact
    alternate-name row scoped to website 2704, so the same string arriving from
    website 464 resolved to nothing at all.
    """

    def _id(self, loc, locmap, website_id=None, sub=None, event_name='Some Event'):
        res = get_location_id(loc, sub, 'site', event_name, locmap, website_id=website_id)
        return (res or {}).get('id')

    def test_scoped_alt_resolves_for_other_website(self):
        m = _make_locations_map(
            [('Picnic House', 6434), ('Prospect Park', 682)],
            website_scoped={2704: [('Prospect Park Picnic House', 6434)]})
        self.assertEqual(
            self._id('Prospect Park Picnic House', m, website_id=464), 6434)

    def test_scoped_alt_resolves_with_no_website_id(self):
        m = _make_locations_map(
            [('Picnic House', 6434)],
            website_scoped={2704: [('Prospect Park Picnic House', 6434)]})
        self.assertEqual(self._id('Prospect Park Picnic House', m), 6434)

    def test_owning_website_still_wins(self):
        m = _make_locations_map(
            [('Picnic House', 6434)],
            website_scoped={2704: [('Prospect Park Picnic House', 6434)]})
        self.assertEqual(
            self._id('Prospect Park Picnic House', m, website_id=2704), 6434)

    def test_conflicting_scoped_alts_stay_unmatched(self):
        # The whole point of scoping is disambiguation: if two websites map the
        # same string to DIFFERENT venues, a cross-website guess is a coin flip.
        m = _make_locations_map(
            [('Aardvark Hall', 100), ('Bumblebee Lodge', 200)],
            website_scoped={10: [('The Annex', 100)],
                            20: [('The Annex', 200)]})
        self.assertIsNone(self._id('The Annex', m, website_id=30))

    def test_scoped_alt_does_not_override_exact_global_name(self):
        # Ordering guard: the new tier runs last, so an exact primary-name match
        # for a different venue must still win.
        m = _make_locations_map(
            [('Picnic House', 6434)],
            website_scoped={2704: [('Picnic House', 9999)]})
        self.assertEqual(self._id('Picnic House', m, website_id=464), 6434)

    def test_scoped_alt_requires_exact_match(self):
        # No partial/prefix credit — an unrelated longer string must not latch on.
        m = _make_locations_map(
            [('Somewhere Else', 1)],
            website_scoped={2704: [('Prospect Park Picnic House', 6434)]})
        self.assertIsNone(self._id('Prospect Park Bandshell Lawn', m, website_id=464))


class TestParentheticalParentVenue(unittest.TestCase):
    """NYC Parks names a sub-feature first and puts the park we actually have a
    row for in an "(in …)" parenthetical ("Main Pool (in Crotona Park)"). The
    full string clears neither the prefix-coverage nor the fuzzy threshold, so
    ~57 Parks sub-features re-orphaned to NULL on every crawl. The last-resort
    tier extracts the parenthetical parent — exact + unambiguous only.
    """

    def _id(self, loc, locmap, website_id=None, sub=None, event_name='Some Event'):
        res = get_location_id(loc, sub, 'site', event_name, locmap, website_id=website_id)
        return (res or {}).get('id')

    def test_extract_parent_helper(self):
        cases = [
            ('Main Pool (in Crotona Park)', 'crotona park'),
            ('Play Area (in Spuyten Duyvil Playground), Bronx', 'spuyten duyvil playground'),
            ("Dance Room (in St. John's Recreation Center), Brooklyn",
             'st johns recreation center'),
            # Not an "(in …)" container — a name qualifier. Must not fire.
            ('Devocion (Williamsburg)', ''),
            ('Somewhere Else', ''),
            ('', ''),
            (None, ''),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(_extract_parenthetical_parent(raw), expected)

    def test_pool_resolves_to_park(self):
        m = _make_locations_map([('Crotona Park', 238)])
        self.assertEqual(self._id('Main Pool (in Crotona Park), Bronx', m), 238)

    def test_pier_resolves_to_park(self):
        # "brooklyn bridge park" covers only 0.69 of the full string — just under
        # PREFIX_MATCH_COVERAGE, which is exactly why this used to go NULL.
        m = _make_locations_map([('Brooklyn Bridge Park', 140)])
        self.assertEqual(self._id('Pier 2 (in Brooklyn Bridge Park)', m), 140)

    def test_parent_from_sublocation(self):
        m = _make_locations_map([('Bryant Park', 163)])
        self.assertEqual(
            self._id('Le Carrousel', m, sub='Le Carrousel (in Bryant Park)'), 163)

    def test_curated_scoped_alt_still_wins(self):
        # Ordering guard: the tier runs last, so a curated website-scoped alt on
        # the full string (the way a sub-feature gets pinned to its own row when
        # the parent is the wrong answer) must still take precedence.
        m = _make_locations_map(
            [('Highland Park', 385)],
            website_scoped={2: [('Lower Highland Playground (in Highland Park)', 7777)]})
        self.assertEqual(
            self._id('Lower Highland Playground (in Highland Park), Queens', m,
                     website_id=2), 7777)

    def test_named_subfeature_falls_back_to_parent(self):
        # The convention the ~57 hand-remappings follow: an unresolvable
        # sub-feature maps to its containing park, not to NULL.
        m = _make_locations_map([('Highland Park', 385)])
        self.assertEqual(
            self._id('Lower Highland Playground (in Highland Park), Queens', m), 385)

    def test_ambiguous_parent_declines(self):
        # Two distinct venues share the name — a guess would be a coin flip.
        m = {
            'names': {'columbus park': [{'id': 11, 'emoji': 'X', 'name': 'Columbus Park'},
                                        {'id': 22, 'emoji': 'X', 'name': 'Columbus Park'}]},
            'alternate_names': {}, 'short_names': {}, 'addresses': {},
            'website_scoped': {}, 'website_linked': {}, 'city_states': {},
        }
        self.assertIsNone(self._id('Play Area (in Columbus Park)', m))

    def test_unknown_parent_stays_unmatched(self):
        # Exact only — no fuzzy/prefix credit, so a park we don't have must not
        # latch onto a similarly-named one.
        m = _make_locations_map([('Marine Park', 530)])
        self.assertIsNone(self._id('Playground 278 (in Maritime Park)', m))

    def test_generic_parenthetical_ignored(self):
        m = _make_locations_map([('The Gallery at Somewhere', 900)])
        self.assertIsNone(self._id('Front Room (in gallery)', m))


class _DetailCursor:
    """Cursor stub for apply_crawled_details that answers its lookup queries."""

    def __init__(self, website_id=464, location=None, sublocation=None, location_id=None):
        self.statements = []
        self._website_id = website_id
        self._location = (location, sublocation, location_id, 'Listing event')
        self._next = None

    def execute(self, sql, params=None):
        self.statements.append((sql, params))
        s = ' '.join(sql.split()).lower()
        if 'cr.website_id' in s:
            self._next = (1, self._website_id)
            if 'ce.location_name' in s:
                self._next += self._location
        elif s.startswith('select count(*)'):
            self._next = (0,)
        else:
            self._next = None

    def fetchone(self):
        return self._next


class TestApplyCrawledDetailsRelocation(unittest.TestCase):
    """The detail crawl rewrites location_name/sublocation but historically left
    location_id alone, so an event whose listing-page location was unmatchable
    stayed NULL even after the detail page supplied a name that resolves fine.

    Regression: crawl_event 1057326 got location_name "Pelham Fritz Recreation
    Center" + sublocation "Marcus Garvey Park" from the detail crawl and still
    exported with no location_id.
    """

    _TAG_CONTEXT = ({}, {}, set(), [])

    def _update(self, cursor):
        return next(s for s in cursor.statements
                    if s[0].startswith("UPDATE crawl_events SET"))

    def test_new_location_name_resolves_location_id(self):
        cursor = _DetailCursor()
        locmap = _make_locations_map([('Pelham Fritz Recreation Center', 1970)])
        apply_crawled_details(
            cursor, _NoopConnection(), 1057326,
            {'description': 'd', 'hashtags': [], 'emoji': '',
             'location': 'Pelham Fritz Recreation Center',
             'sublocation': 'Marcus Garvey Park'},
            self._TAG_CONTEXT, locations_map=locmap,
        )
        sql, params = self._update(cursor)
        self.assertIn("location_id = %s", sql)
        self.assertIn(1970, params)

    def test_unmatched_new_location_does_not_clobber_existing_id(self):
        cursor = _DetailCursor(location='Listing Venue', sublocation='Old room', location_id=99)
        locmap = _make_locations_map([('Somewhere Else', 1)])
        apply_crawled_details(
            cursor, _NoopConnection(), 1,
            {'description': 'd', 'hashtags': [], 'emoji': '',
             'location': 'A Venue We Do Not Know'},
            self._TAG_CONTEXT, locations_map=locmap,
        )
        sql, _ = self._update(cursor)
        self.assertNotIn("location_id = %s", sql)
        self.assertNotIn("location_name = %s", sql)
        self.assertNotIn("sublocation = %s", sql)
        rejection = next(params for sql, params in cursor.statements
                         if 'INSERT INTO extraction_rejections' in sql)
        self.assertEqual(rejection[2], 'detail_location_unresolved')
        self.assertIn('A Venue We Do Not Know', rejection[-1])
        self.assertIn('Listing Venue', rejection[-1])

    def test_sublocation_only_uses_stored_venue_for_resolution(self):
        cursor = _DetailCursor(location='Known Venue', location_id=99)
        with patch('processor.get_location_id', return_value={'id': 99}) as resolve:
            apply_crawled_details(cursor, _NoopConnection(), 1,
                {'hashtags': [], 'sublocation': 'New room'}, self._TAG_CONTEXT,
                locations_map={'names': {}})
        self.assertEqual(resolve.call_args.args[:2], ('Known Venue', 'New room'))
        self.assertIn('New room', self._update(cursor)[1])

    def test_new_venue_drops_old_venue_sublocation(self):
        cursor = _DetailCursor(location='Old Venue', sublocation='Old address', location_id=99)
        apply_crawled_details(cursor, _NoopConnection(), 1,
            {'hashtags': [], 'location': 'New Venue'}, self._TAG_CONTEXT,
            locations_map=_make_locations_map([('New Venue', 100)]))
        sql, params = self._update(cursor)
        self.assertIn('sublocation = %s', sql)
        self.assertIn(None, params)
        self.assertIn(100, params)
        self.assertNotIn('Old address', params)

    def test_unmapped_row_can_keep_unknown_detail_text(self):
        cursor = _DetailCursor(location='Old unknown venue', sublocation='Old room')
        warning = apply_crawled_details(cursor, _NoopConnection(), 1,
            {'hashtags': [], 'location': 'Unknown Venue'}, self._TAG_CONTEXT,
            locations_map=_make_locations_map([('Elsewhere', 1)]))
        self.assertFalse(warning)
        self.assertIn('Unknown Venue', self._update(cursor)[1])
        self.assertIn('sublocation = %s', self._update(cursor)[0])
        self.assertIn(None, self._update(cursor)[1])

    def test_missing_map_preserves_known_tuple_and_logs_candidate(self):
        cursor = _DetailCursor(location='Known Venue', location_id=99)
        warning = apply_crawled_details(cursor, _NoopConnection(), 1,
            {'hashtags': [], 'location': 'Unknown Venue'}, self._TAG_CONTEXT)
        self.assertTrue(warning)
        self.assertNotIn('location_name = %s', self._update(cursor)[0])

    def test_no_location_change_leaves_location_id_alone(self):
        cursor = _DetailCursor()
        locmap = _make_locations_map([('Pelham Fritz Recreation Center', 1970)])
        apply_crawled_details(
            cursor, _NoopConnection(), 1,
            {'description': 'd', 'hashtags': [], 'emoji': ''},
            self._TAG_CONTEXT, locations_map=locmap,
        )
        sql, _ = self._update(cursor)
        self.assertNotIn("location_id = %s", sql)

    def test_missing_locations_map_is_a_noop(self):
        cursor = _DetailCursor()
        apply_crawled_details(
            cursor, _NoopConnection(), 1,
            {'description': 'd', 'hashtags': [], 'emoji': '',
             'location': 'Pelham Fritz Recreation Center'},
            self._TAG_CONTEXT,
        )
        sql, _ = self._update(cursor)
        self.assertNotIn("location_id = %s", sql)


class TestIsCancelledByUrl(unittest.TestCase):
    """Venues signal a cancellation by re-slugging the URL while leaving the
    visible title clean, so the event otherwise lands looking perfectly live."""

    CANCELLED = [
        # Leading marker (NYC Parks, Carnegie Hall, Asia Society, Eventbrite…)
        'https://www.nycgovparks.org/events/2026/07/18/canceled-kids-in-motion-flynn-playground',
        'https://www.concert-hall.example/calendar/2026/03/27/cancelled-northeastern-native-arts-festival',
        'https://society.example/new-york/events/postponed-aapi-poets-power-and-presence',
        'https://www.eventbrite.com/e/cancelled-failure-a-work-in-progress-show-tickets-198797',
        # Relative URL (NYC Parks emits these on some listing pages)
        '/events/2026/07/03/canceled-low-impact-dance-fitness',
        # Trailing marker
        'https://parish-two.example/event/june-28-5pm-mass-canceled/',
        'https://factory-campus.example/event/a-taste-of-grand-bazaar-postponed/',
        'https://museum-three.example/events/between-us-dana-barnes-event-cancelled',
        # Marker mid-slug
        'https://art-club.example/2026-monotype-party-postponed-summer/',
    ]

    NOT_CANCELLED = [
        # A real panel ABOUT cancel culture — bare "cancel" must never match
        'https://events.college-two.example/event/382314-cancel-culture-context-gender-and-sexuality',
        # No delimiter after the word
        'https://www.basement.example/events/cancelledpitched-through-friends',
        'https://example.com/events/cancellation-policy-workshop',
        # Rescheduled events still happen, just on a new date
        'https://www.lib-seven.example/event/rescheduled-sing-along-storytime-tati-sabrina-112171',
        'https://www.eventbrite.com/e/rescheduled-field-meridians-kimjang-party-tickets-197843',
        # Marker only in the query string / fragment
        'https://example.com/e/my-show?aff=canceled-promo',
        'https://example.com/e/my-show#postponed',
        # Host containing the word must not count — only the path does
        'https://postponed.example.com/events/my-show',
        '',
    ]

    def test_cancelled_urls_detected(self):
        for url in self.CANCELLED:
            with self.subTest(url=url):
                self.assertTrue(is_cancelled_by_url(url))

    def test_live_urls_untouched(self):
        for url in self.NOT_CANCELLED:
            with self.subTest(url=url):
                self.assertFalse(is_cancelled_by_url(url))

    def test_none_is_safe(self):
        self.assertFalse(is_cancelled_by_url(None))


class _QueuedCursor:
    """Recording cursor that returns a scripted sequence of fetchone() rows."""

    def __init__(self, rows):
        self.statements = []
        self._rows = list(rows)

    def execute(self, sql, params=None):
        self.statements.append((sql, params))

    def executemany(self, sql, seq_of_params):
        # Recorded one statement per row so assertions see the same rows the
        # database would.
        for params in seq_of_params:
            self.statements.append((sql, params))

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None


class TestOpenEndedRunDates(unittest.TestCase):
    """Open-ended exhibition runs ("Through Aug 22") must survive.

    Gemini returns that shape as an occurrence with a real ``end_date`` and a
    null ``start_date``. Both date gates used to reject it — ``filter_by_date``
    threw on ``strptime('')`` and returned ``invalid_date`` (so no crawl_event
    row was ever created and ``archive_outdated_events`` archived the show as
    absent-from-crawl), and the detail-crawl occurrence loop skipped it with a
    bare ``if not start_date: continue``.

    Real regression: MoMA's Marcel Duchamp (event 66269), extracted as
    ``{"start_date": null, "end_date": "2026-08-22"}`` on crawls 105286 and
    106453 while museum-four.example/calendar/exhibitions/5820 was still serving
    "Through Aug 22".
    """

    TODAY = date(2026, 7, 26)
    FUTURE_LIMIT = date(2026, 10, 24)

    def _filter(self, start, end):
        row = {'name': 'Marcel Duchamp', 'start_date': start, 'end_date': end}
        ok, reason = filter_by_date(row, self.TODAY, self.FUTURE_LIMIT)
        return ok, reason, row

    # --- filter_by_date (listing extraction) ---

    def test_open_ended_run_passes_and_backfills_start(self):
        ok, reason, row = self._filter(None, '2026-08-22')
        self.assertTrue(ok, reason)
        self.assertIsNone(reason)
        self.assertEqual(row['start_date'], '2026-07-26')
        self.assertEqual(row['end_date'], '2026-08-22')

    def test_empty_string_start_is_treated_the_same(self):
        ok, _, row = self._filter('', '2026-08-22')
        self.assertTrue(ok)
        self.assertEqual(row['start_date'], '2026-07-26')

    def test_run_ending_today_still_passes(self):
        ok, _, row = self._filter('', '2026-07-26')
        self.assertTrue(ok)
        self.assertEqual(row['start_date'], '2026-07-26')

    def test_past_run_is_not_resurrected(self):
        ok, reason, row = self._filter('', '2026-07-25')
        self.assertFalse(ok)
        self.assertEqual(reason, 'end_in_past')
        self.assertFalse(row['start_date'])

    def test_both_dates_missing_stays_invalid(self):
        ok, reason, row = self._filter('', '')
        self.assertFalse(ok)
        self.assertEqual(reason, 'invalid_date')
        self.assertFalse(row['start_date'])

    def test_unparseable_end_date_stays_invalid(self):
        ok, reason, _ = self._filter(None, 'ongoing')
        self.assertFalse(ok)
        self.assertEqual(reason, 'invalid_date')

    def test_absurdly_long_open_run_still_rejected(self):
        ok, reason, _ = self._filter('', '2028-01-01')
        self.assertFalse(ok)
        self.assertEqual(reason, 'duration_too_long')

    def test_normal_rows_are_unchanged(self):
        ok, reason, row = self._filter('2026-08-01', '2026-08-03')
        self.assertTrue(ok, reason)
        self.assertEqual(row['start_date'], '2026-08-01')
        ok, reason, _ = self._filter('2026-06-01', '2026-06-02')
        self.assertFalse(ok)
        self.assertEqual(reason, 'end_in_past')
        ok, reason, _ = self._filter('2027-01-01', '')
        self.assertFalse(ok)
        self.assertEqual(reason, 'start_too_future')

    # --- apply_crawled_details (detail crawl) ---

    _TAG_CONTEXT = ({}, {}, set(), [])

    def _occurrence_inserts(self, occurrences):
        # fetchone() order in apply_crawled_details: existing-occurrence COUNT,
        # then the (crawl_result_id, website_id) lookup row.
        cursor = _QueuedCursor([(0,), (77, 62)])
        apply_crawled_details(
            cursor, _NoopConnection(), 456,
            {'description': 'An exhibition.', 'hashtags': [], 'emoji': '',
             'occurrences': occurrences},
            self._TAG_CONTEXT,
        )
        return [params for sql, params in cursor.statements
                if sql.startswith("INSERT INTO crawl_event_occurrences")]

    def test_detail_crawl_backfills_open_ended_start(self):
        inserts = self._occurrence_inserts(
            [{'start_date': None, 'end_date': '2126-08-22'}])
        self.assertEqual(len(inserts), 1)
        self.assertEqual(inserts[0][1], date.today().strftime('%Y-%m-%d'))
        self.assertEqual(inserts[0][3], '2126-08-22')

    def test_detail_crawl_drops_past_open_ended_run(self):
        self.assertEqual(
            self._occurrence_inserts([{'start_date': None, 'end_date': '2020-01-01'}]),
            [])

    def test_detail_crawl_drops_fully_dateless_occurrence(self):
        self.assertEqual(
            self._occurrence_inserts([{'start_date': None, 'end_date': None}]), [])
        self.assertEqual(
            self._occurrence_inserts([{'start_date': '', 'end_date': 'someday'}]), [])

    def test_detail_crawl_keeps_normal_occurrences(self):
        inserts = self._occurrence_inserts(
            [{'start_date': '2126-05-01', 'start_time': '7:00 PM',
              'end_date': None, 'end_time': '9:00 PM'}])
        self.assertEqual(len(inserts), 1)
        self.assertEqual(inserts[0][1], '2126-05-01')
        self.assertEqual(inserts[0][2], '7pm')
        self.assertIsNone(inserts[0][3])
        self.assertEqual(inserts[0][4], '9pm')


class TestOpenEndedRunNoCloseDate(unittest.TestCase):
    """A run listed only by its OPENING date must survive past day 8.

    The mirror image of TestOpenEndedRunDates. That case is "Through Aug 22" —
    a real end_date and a null start_date. This one is "Opened May 28, 2026" —
    a real start_date and no end_date at all, which the PAST_START_GRACE_DAYS
    branch rejected as 'end_in_past' on day 8. A rejected row never becomes a
    crawl_event, so archive_outdated_events then archived a show that was still
    on the wall.

    Real regression: "Figure/Ground: Landscapes from the Collection of the
    Renee & Chaim Gross Foundation" (event 202080), extracted correctly
    as {"start_date": "2026-05-28", "end_date": null} on crawls 109558, 112235,
    116068 and 118308 while rcgrossfoundation.org/exhibitions still said
    "Opened May 28, 2026" — six logged `end_in_past` rejections, zero events on
    the map. It sat on the map at all only because of an earlier Gemini
    hallucination that invented a 2026-08-28 end date.

    The gate is the row's own tags, not the dates: a concert from last month
    must keep being rejected.
    """

    TODAY = date(2026, 8, 28)
    FUTURE_LIMIT = date(2026, 11, 26)

    def _filter(self, start, end, **extra):
        row = {'name': 'Figure/Ground', 'start_date': start, 'end_date': end}
        row.update(extra)
        ok, reason = filter_by_date(row, self.TODAY, self.FUTURE_LIMIT)
        return ok, reason, row

    def test_open_run_past_start_survives_with_a_bounded_horizon(self):
        ok, reason, row = self._filter(
            '2026-05-28', None, hashtags=['Art', 'Exhibition', 'Landscape'])
        self.assertTrue(ok, reason)
        self.assertIsNone(reason)
        self.assertEqual(row['start_date'], '2026-05-28')
        # Horizon is anchored on TODAY, not on the opening date, so every crawl
        # slides it forward and a closed show still archives on absence.
        self.assertEqual(row['end_date'], '2026-10-27')

    def test_untagged_past_one_off_is_still_rejected(self):
        ok, reason, row = self._filter(
            '2026-05-28', None, hashtags=['Music', 'Concert'])
        self.assertFalse(ok)
        self.assertEqual(reason, 'end_in_past')
        self.assertIsNone(row['end_date'])

    def test_row_with_no_tags_at_all_is_still_rejected(self):
        ok, reason, _ = self._filter('2026-05-28', None)
        self.assertFalse(ok)
        self.assertEqual(reason, 'end_in_past')

    def test_within_grace_period_is_untouched(self):
        # Inside PAST_START_GRACE_DAYS nothing changes for anybody, tagged or not.
        for tags in (['Music'], ['Exhibition']):
            ok, reason, row = self._filter('2026-08-25', None, hashtags=tags)
            self.assertTrue(ok, reason)
            self.assertIsNone(row['end_date'])

    def test_explicit_past_end_date_still_rejected_for_exhibitions(self):
        # A show that told us when it closed is closed. The escape hatch only
        # covers rows with NO end_date.
        ok, reason, _ = self._filter(
            '2026-05-01', '2026-08-01', hashtags=['Exhibition'])
        self.assertFalse(ok)
        self.assertEqual(reason, 'end_in_past')

    def test_stale_run_beyond_the_duration_cap_is_rejected(self):
        # A years-old opening date is a scrape artifact, not a live show; the
        # existing 400-day duration guard catches it.
        ok, reason, _ = self._filter(
            '2019-01-01', None, hashtags=['Exhibition'])
        self.assertFalse(ok)
        self.assertEqual(reason, 'duration_too_long')

    def test_comma_separated_hashtag_string_is_accepted(self):
        # The TSV/CSV extraction path hands hashtags through as a string.
        ok, reason, row = self._filter(
            '2026-05-28', None, hashtags='Art, On View, Landscape')
        self.assertTrue(ok, reason)
        self.assertEqual(row['end_date'], '2026-10-27')

    def test_processed_tags_field_also_counts(self):
        # process_tags pops `hashtags` into `tags`; both spellings must work so
        # the detail-crawl path (which sees `tags`) behaves the same.
        ok, reason, row = self._filter(
            '2026-05-28', None, tags=['Art', 'Exhibition'])
        self.assertTrue(ok, reason)
        self.assertEqual(row['end_date'], '2026-10-27')

    def test_timed_start_only_slot_is_a_session_not_a_run(self):
        # An opening reception / open day has a clock; it is over, not on view.
        for extra in ({'start_time': '3pm'}, {'end_time': '5pm'},
                      {'start_time': '3pm', 'end_time': '5pm'}):
            ok, reason, row = self._filter(
                '2026-05-28', None, hashtags=['Exhibition'], **extra)
            self.assertFalse(ok)
            self.assertEqual(reason, 'end_in_past')
            self.assertIsNone(row['end_date'])

    def test_one_of_several_dated_slots_is_not_a_run(self):
        # e297825 Verdant Earth: six enumerated gallery days, each of which got
        # its own horizon and stacked into overlapping months-long spans.
        row = {'name': 'Verdant Earth', 'start_date': '2026-05-30',
               'end_date': None, 'hashtags': ['Exhibition']}
        ok, reason = filter_by_date(row, self.TODAY, self.FUTURE_LIMIT, dated_slots=6)
        self.assertFalse(ok)
        self.assertEqual(reason, 'end_in_past')
        self.assertIsNone(row['end_date'])

    def test_detail_crawl_enumerated_past_sessions_get_no_horizon(self):
        cursor = _QueuedCursor([(0,), (77, 62)])
        apply_crawled_details(
            cursor, _NoopConnection(), 456,
            {'description': 'A group show.', 'hashtags': ['Exhibition'], 'emoji': '',
             'occurrences': [
                 {'start_date': '2026-05-30', 'start_time': '2pm', 'end_time': '9pm'},
                 {'start_date': '2026-05-31', 'start_time': '12pm', 'end_time': '6pm'},
                 {'start_date': '2026-06-04'},
             ]},
            TestOpenEndedRunDates._TAG_CONTEXT,
        )
        self.assertEqual(
            [p for sql, p in cursor.statements
             if sql.startswith("INSERT INTO crawl_event_occurrences")], [])

    def test_through_date_path_is_unaffected(self):
        # TestOpenEndedRunDates' shape must keep behaving exactly as before.
        ok, reason, row = self._filter(None, '2026-09-22')
        self.assertTrue(ok, reason)
        self.assertEqual(row['start_date'], '2026-08-28')
        self.assertEqual(row['end_date'], '2026-09-22')


class TestDetailCrawlKeepsListingDatesWhenNothingSurvives(unittest.TestCase):
    """A detail crawl that yields only PAST dates must not wipe the listing date.

    ``apply_crawled_details`` used to ``DELETE FROM crawl_event_occurrences``
    unconditionally and only then filter the replacements for past dates. When
    every detail-page occurrence was past, the event was left with ZERO
    occurrences and the correct listing-derived date was destroyed.

    Real regressions (2026-07-27 run, ~48% of that run's undated events):
      * AMC ``/movies/<slug>`` detail pages return the film's RELEASE date
        rather than showtimes, so dated showings silently moved backwards
        (Chennai Love Story 7/27 -> 7/24, Bad Counselors 7/27 -> 7/22, ...).
      * The Bitter End's listing gave 2026-08-15..2026-09-25 but the detail
        crawl returned the same days as 2025, so all were rejected.

    The fix materialises the surviving rows first and only replaces when at
    least one survives.
    """

    _TAG_CONTEXT = ({}, {}, set(), [])

    def _statements(self, occurrences):
        # fetchone() order: existing-occurrence COUNT, then (crawl_result_id, website_id).
        cursor = _QueuedCursor([(0,), (77, 62)])
        apply_crawled_details(
            cursor, _NoopConnection(), 456,
            {'description': 'A film.', 'hashtags': [], 'emoji': '',
             'occurrences': occurrences},
            self._TAG_CONTEXT,
        )
        deletes = [p for sql, p in cursor.statements
                   if sql.startswith("DELETE FROM crawl_event_occurrences")]
        inserts = [p for sql, p in cursor.statements
                   if sql.startswith("INSERT INTO crawl_event_occurrences")]
        rejections = [p for sql, p in cursor.statements
                      if 'extraction_rejections' in sql]
        return deletes, inserts, rejections

    def test_all_past_occurrences_leave_existing_rows_untouched(self):
        deletes, inserts, _ = self._statements(
            [{'start_date': '2025-08-15', 'end_date': '2025-08-15'},
             {'start_date': '2025-09-25', 'end_date': '2025-09-25'}])
        self.assertEqual(deletes, [], "listing occurrences must not be deleted")
        self.assertEqual(inserts, [])

    def test_all_past_occurrences_are_still_logged_as_rejections(self):
        _, _, rejections = self._statements(
            [{'start_date': '2025-08-15', 'end_date': '2025-08-15'}])
        self.assertTrue(rejections, "dropped occurrences should still be logged")

    def test_single_surviving_occurrence_still_replaces(self):
        deletes, inserts, _ = self._statements(
            [{'start_date': '2020-01-01', 'end_date': '2020-01-01'},
             {'start_date': '2126-05-01', 'end_date': None}])
        self.assertEqual(len(deletes), 1, "a real replacement must still delete")
        self.assertEqual(len(inserts), 1)
        self.assertEqual(inserts[0][1], '2126-05-01')

    def test_replacement_sort_order_is_contiguous_from_zero(self):
        # The dropped past row must not leave a gap in sort_order.
        _, inserts, _ = self._statements(
            [{'start_date': '2020-01-01', 'end_date': '2020-01-01'},
             {'start_date': '2126-05-01', 'end_date': None},
             {'start_date': '2126-05-02', 'end_date': None}])
        self.assertEqual([p[5] for p in inserts], [0, 1])

    def test_fully_dateless_detail_result_does_not_delete(self):
        deletes, inserts, _ = self._statements(
            [{'start_date': None, 'end_date': None}])
        self.assertEqual(deletes, [])
        self.assertEqual(inserts, [])


class TestDatelessTwinDoesNotStarveExhibition(unittest.TestCase):
    """Art Students League lists each exhibition TWICE — once as a
    dateless teaser on /events and once with its real run on /exhibitions — so
    every crawl produces a `occurrences: null` row and a dated row under the
    same name. group_event_occurrences merges them; the dateless row must not
    displace the dated occurrence.

    Context: e75011 "Fairfield Porter: What Everyone Knows" starved from
    2026-06-04 to 2026-07-18 because the dated row was rejected as
    `end_in_past` (the extractor schema had no `end_date`, so an exhibition
    opening 2026-06-05 looked like a stale one-day event) and only the dateless
    twin survived, leaving the crawl_event with zero occurrences. The schema
    gap was fixed in 1dcd934; this locks in the grouping half.
    """

    def _group(self, rows):
        events = group_event_occurrences(rows, 'https://www.art-league.example/')
        return {e['name']: [o for o in e['occurrences'] if o[0]] for e in events}

    def test_dated_row_survives_its_dateless_twin(self):
        name = 'Fairfield Porter: What Everyone Knows'
        base = {'name': name, 'location': 'Art Students League',
                'location_id': 1234, 'url': ''}
        for order in ((0, 1), (1, 0)):
            rows = [
                dict(base, start_date='', start_time='', end_date='', end_time='',
                     missing_date=True),
                dict(base, start_date='2026-06-05', start_time='',
                     end_date='2026-08-18', end_time=''),
            ]
            rows = [rows[i] for i in order]
            grouped = self._group(rows)
            self.assertEqual(list(grouped), [name])
            self.assertEqual(grouped[name], [['2026-06-05', '', '2026-08-18', '']])


class TestHtmlEntityNamesUnescaped(unittest.TestCase):
    """Raw HTML entities in extracted names (`Gonz&aacute;lez`) must be decoded
    before grouping, so an entity-encoded name and its decoded twin collapse
    into one event instead of racing as duplicates (18 archived/suppressed rows
    DB-wide carried entity names as of 2026-08-27)."""

    def test_entity_name_collapses_with_decoded_twin(self):
        rows = [
            {'name': 'Gonz&aacute;lez Quartet', 'start_date': '2026-09-01',
             'start_time': '19:00', 'end_date': '', 'end_time': '', 'url': ''},
            {'name': 'González Quartet', 'start_date': '2026-09-02',
             'start_time': '19:00', 'end_date': '', 'end_time': '', 'url': ''},
        ]
        events = group_event_occurrences(rows)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['name'], 'González Quartet')

    def test_plain_ampersand_untouched(self):
        rows = [{'name': 'Arts & Crafts Fair', 'start_date': '2026-09-01',
                 'start_time': '', 'end_date': '', 'end_time': '', 'url': ''}]
        events = group_event_occurrences(rows)
        self.assertEqual(events[0]['name'], 'Arts & Crafts Fair')

    def test_all_caps_entities_decode(self):
        # Named entities are case-sensitive, but sources publish ALL CAPS
        # listings: `html.unescape` alone leaves `&EUML;` raw, and the
        # title-caser then bakes it into events.name (w30 Knitting Factory).
        self.assertEqual(unescape_event_name('SYT&EUML;, VON STEARNS'),
                         'SYTë, VON STEARNS')
        self.assertEqual(unescape_event_name('LA S&EACUTE;CURIT&EACUTE;, YUVEES'),
                         'LA SéCURITé, YUVEES')

    def test_bare_ampersand_words_untouched(self):
        for name in ('Arts & Crafts Fair', 'R&D Lab', 'Rock & Roll'):
            self.assertEqual(unescape_event_name(name), name)

    def test_numeric_entities_decode(self):
        self.assertEqual(unescape_event_name('Caf&#233; Night'), 'Café Night')

    def test_all_caps_entity_collapses_with_decoded_twin(self):
        rows = [
            {'name': 'SYT&EUML;, VON STEARNS', 'start_date': '2026-09-10',
             'start_time': '20:00', 'end_date': '', 'end_time': '', 'url': ''},
            {'name': 'SytË, Von Stearns', 'start_date': '2026-09-11',
             'start_time': '20:00', 'end_date': '', 'end_time': '', 'url': ''},
        ]
        events = group_event_occurrences(rows)
        self.assertEqual(len(events), 1)


class TestJunkFilterGaps20260727(unittest.TestCase):
    """Non-events that reached the event-type classifier as UNKNOWN on
    2026-07-27 and had to be suppressed by hand.

    Fixtures are the real names of events 200503 (a film-crew booking notice at
    La Plaza Cultural), 200728 (a bar's food-holiday promo) and 201030 (a
    recruitment ad for an ongoing training program).
    """

    # --- (a) production / location-shoot booking notices (ADDED) ---

    def test_film_shoot_booking_notice_dropped(self):
        self.assertTrue(is_obvious_non_event("Film Shooting – Happy Accidents"))

    def test_shoot_notice_variants_dropped(self):
        for name in ("Photo Shoot: Vogue Editorial",
                     "Video Shoot - Music Video",
                     "Film Shoot",
                     "Commercial Shoot | Nike"):
            self.assertTrue(is_obvious_non_event(name), name)

    def test_private_rental_dropped(self):
        self.assertTrue(is_obvious_non_event("Private Rental"))
        self.assertTrue(is_obvious_non_event("Garden Private Booking"))

    def test_real_shoot_classes_survive(self):
        """The separator requirement is what protects these — a photography
        class is a genuine event and must not be dropped."""
        for name in ("Photo Shoot Workshop",
                     "Video Shoot Basics for Beginners",
                     "Film Shooting Techniques Class"):
            self.assertFalse(is_obvious_non_event(name), name)

    def test_film_screenings_unaffected(self):
        for name in ("Film Screening: Happy Accidents",
                     "Film Screening – Nosferatu"):
            self.assertFalse(is_obvious_non_event(name), name)

    def test_bare_rental_prefix_still_editorial(self):
        """Pre-existing deliberate carve-out: venues use a bare "RENTAL:" prefix
        on genuinely public events, so it stays an editorial-review case."""
        self.assertFalse(is_obvious_non_event("RENTAL: Warehouse Dance Party"))

    # --- (b) shapes deliberately NOT added, with the reason ---

    def test_interrogative_recruitment_deliberately_not_dropped(self):
        """201030 "Are You Interested In Becoming A Tailor..." is junk, but a
        title-case question is also how libraries and community orgs headline
        REAL free programs ("Want to Learn Guitar? Free Class"). One instance
        does not justify a rule with that false-positive surface; it was
        suppressed editorially instead."""
        self.assertFalse(is_obvious_non_event(
            "Are You Interested In Becoming A Tailor Or Fashion Designer?"))
        self.assertFalse(is_obvious_non_event("Want to Learn Guitar? Free Class"))

    def test_national_food_day_deliberately_not_dropped(self):
        """200728 "National Chicken Wing Day" was a bar promo with no program,
        but venues also host genuine themed nights on the same food holidays
        ("National Margarita Day Party"). Dropping the bare marker would be a
        coin flip on intent, so this stays editorial.

        Still true on the NAME alone. A two-signal descendant of this idea did
        ship on 2026-08-17 (see test_junk_filter_food_holiday_promos): it
        requires the body to read as dining marketing, which is the signal this
        refutation says the bare name lacks. 200728's body — "Come grab some
        wings on National Chicken Wing Day on July 29th!" — has it."""
        self.assertFalse(is_obvious_non_event("National Chicken Wing Day"))
        self.assertFalse(is_obvious_non_event("National Margarita Day Party"))
        self.assertFalse(is_obvious_non_event(
            "National Margarita Day Party",
            "Come grab a margarita with us and celebrate!"))
        self.assertTrue(is_obvious_non_event(
            "National Chicken Wing Day",
            "Come grab some wings on National Chicken Wing Day on July 29th!"))


class TestJunkFilterGaps20260726(unittest.TestCase):
    """Four non-events that reached the event-type classifier as UNKNOWN on
    2026-07-26 and had to be suppressed by hand.

    Fixtures are the real names/descriptions of events 199661 (PlayCo
    residency-exchange open call), 199675 (Public Art Fund program
    announcement), 199703 (a private Javits Center booking) and 200267 (Bethel
    Woods museum operating hours).
    """

    # --- (a) "Announcing ..." open calls / application windows ---

    def test_announcing_open_call_dropped(self):
        self.assertTrue(is_obvious_non_event(
            "Announcing PlayCo & Švanda Theatre Residency Exchange",
            "PlayCo and Švanda Theatre are launching a residency exchange for "
            "playwrights. Applications are open through September 30."))

    def test_accepting_applications_description_dropped(self):
        self.assertTrue(is_obvious_non_event(
            "2027 Artist Residency",
            "We are now accepting applications for the 2027 cycle."))

    def test_open_call_in_description_is_deliberately_not_enough(self):
        """Backed off: galleries describe REAL exhibitions by how the work was
        solicited. A bare "open call" in the body matched 5 live events on
        2026-07-26 (e111902, e180673, e180675, e189495, e194641), so only the
        pre-existing name-level `open call` rule fires."""
        self.assertFalse(is_obvious_non_event(
            "New Voices: Design",
            "New Voices: Design is an annual open call exhibition showcasing "
            "the work of eight emerging artists."))
        self.assertFalse(is_obvious_non_event(
            "fotofoto gallery Summer Jam Exhibition",
            "fotofoto gallery presents an Open Call: SUMMER JAM – a Non-Juried "
            "Exhibition of Photography, Fine Art, Sculpture and more."))

    def test_real_events_that_mention_applying_kept(self):
        for name, desc in (
            ("Announcing the Winners: Awards Ceremony",
             "Join us as we announce this year's winners at a ceremony and reception."),
            ("Residency Info Session",
             "Learn how the residency works and how to apply. Refreshments served."),
            ("Grant Writing Workshop",
             "A hands-on workshop on writing a strong application."),
        ):
            self.assertFalse(is_obvious_non_event(name, desc), name)

    # --- (b) private / not-open-to-the-public bookings ---

    def test_private_event_notice_dropped(self):
        self.assertTrue(is_obvious_non_event(
            "FAB5 @ The Jacob Javits Center",
            "Private event, not open to the public."))
        self.assertTrue(is_obvious_non_event(
            "Corporate Holiday Party",
            "This is a private event and is not open to the public."))

    def test_public_event_mentioning_private_hire_kept(self):
        for name, desc in (
            ("Friday Night Jazz",
             "Live jazz every Friday. The back room is also available for "
             "private events — email us for details."),
            ("Holiday Market",
             "Open to the public all weekend; private shopping appointments "
             "can be booked in advance."),
            ("Members Preview",
             "A private view for members ahead of the public opening."),
        ):
            self.assertFalse(is_obvious_non_event(name, desc), name)

    # --- (c) venue operating-hours rows ---

    def test_venue_hours_titles_dropped(self):
        for name in ("Museum Open Daily",
                     "Open Daily",
                     "Gallery Hours",
                     "Open Daily, April – December",
                     "Open Daily, April - December",
                     "Museum Hours"):
            self.assertTrue(is_obvious_non_event(name, "A description."), name)

    def test_real_events_with_hours_words_kept(self):
        for name in ("Gallery Hours Happy Hour",
                     "Open Daily Meditation Practice",
                     "Happy Hour at the Museum",
                     "Open Studio Hours with the Artist",
                     "After Hours at the Museum",
                     "The Hours",
                     # e81745: a real exhibition listed under its viewing hours.
                     "Gallery Hours - New Jersey Birds X New Jersey Artists",
                     "Museum Hours: A Film by Jem Cohen"):
            self.assertFalse(is_obvious_non_event(name, "A description."), name)

    def test_schedule_tails_on_hours_titles_still_dropped(self):
        for name in ("Open Daily, 10 AM - 5 PM",
                     "Museum Open Daily — year-round",
                     "Gallery Hours: Tuesday through Sunday"):
            self.assertTrue(is_obvious_non_event(name, "A description."), name)

    # --- (d) program announcements / save-the-dates ---

    def test_upcoming_year_program_announcement_dropped(self):
        self.assertTrue(is_obvious_non_event(
            "Upcoming 2026 Exhibitions",
            "Public Art Fund is pleased to announce its 2026 season of "
            "exhibitions across New York City."))
        self.assertTrue(is_obvious_non_event("Upcoming 2027 Programs", ""))

    def test_save_the_date_rule_was_rejected(self):
        """Backed off: "Save the Date" is a marketing prefix on real, fully
        scheduled events. A start-anchored rule matched 7 of 7 live events on
        2026-07-26, so no rule was added."""
        for name, desc in (
            ("Save the Date: Randalls Island Full Moon and Picnic Ride",
             "A Brompton-only full moon ride to Randalls Island with a moonlit "
             "picnic."),
            ("Save the Date: Mid-Autumn Family Festival",
             "Mooncakes, lanterns, and sweet reunions abound at MOCA's "
             "Mid-Autumn Family Festival."),
            ("SAVE THE DATE: A Weekend with Demo Rinpoche",
             "We are delighted to welcome Demo Rinpoche back to Tibet House."),
        ):
            self.assertFalse(is_obvious_non_event(name, desc), name)

    def test_real_events_with_upcoming_or_date_words_kept(self):
        for name in ("Upcoming Exhibition Opening Reception",
                     "2026 Exhibitions Curator Talk",
                     "Date Night Painting Class",
                     "Speed Dating",
                     "Save the Whales Beach Cleanup"):
            self.assertFalse(is_obvious_non_event(name, "A description."), name)

    # --- guard: RENTAL:-prefixed rows are NOT junk (per prior review) ---

    def test_rental_prefixed_rows_still_kept(self):
        for name in ("RENTAL: Brooklyn Comedy Showcase",
                     "RENTAL: Private Dance Party"):
            self.assertFalse(is_obvious_non_event(
                name, "Doors at 8pm, show at 9pm. Tickets at the door."), name)


class TestPrefixTierAmbiguity(unittest.TestCase):
    """The prefix tier accepts `loc_key.startswith(key + ' ')` at >=70% coverage
    and used to take the FIRST match in dict order. When a bare name prefixes
    two different venues that is a coin flip that silently pins events to the
    wrong county — "first reformed church" covers exactly 0.700 of "first
    reformed church of nyack" (Rockland) while Brooklyn and Hastings-on-Hudson
    twins also exist. Ambiguous keys must be rejected, not guessed.
    """

    def _id(self, loc, locmap, website_id=None, sub=None, event_name='Some Event'):
        res = get_location_id(loc, sub, 'site', event_name, locmap, website_id=website_id)
        return (res or {}).get('id')

    def _map(self, names=(), alts=(), **kw):
        m = _make_locations_map(list(names), **kw)
        m['alternate_names'] = {
            _normalize_location_name(n): {'id': lid, 'emoji': 'X', 'name': n}
            for n, lid in alts
        }
        return m

    def test_unambiguous_prefix_still_matches(self):
        # The tier's reason for existing must survive: one candidate -> match.
        m = self._map([('First Reformed Church of Nyack', 3678)])
        self.assertEqual(self._id('First Reformed Church', m), 3678)

    def test_ambiguous_prefix_rejected(self):
        m = self._map([('First Reformed Church Nyack', 3678),
                       ('First Reformed Church Zephyr', 4459)])
        self.assertIsNone(self._id('First Reformed Church', m))

    def test_ambiguous_alt_name_prefix_rejected(self):
        m = self._map(alts=[('First Reformed Church Nyack', 3678),
                            ('First Reformed Church Zephyr', 4459)])
        self.assertIsNone(self._id('First Reformed Church', m))

    def test_ambiguity_in_names_does_not_fall_through_to_alts(self):
        # If the primary-name tier is a coin flip, an alternate-name hit on the
        # SAME ambiguous key is just as arbitrary — don't quietly accept it.
        m = self._map([('First Reformed Church Nyack', 3678),
                       ('First Reformed Church Zephyr', 4459)],
                      alts=[('First Reformed Church Vesper', 9001)])
        self.assertIsNone(self._id('First Reformed Church', m))

    def test_same_location_via_two_keys_is_not_ambiguous(self):
        # One venue reachable through two keys in the same tier is a single
        # candidate, not a conflict.
        m = self._map([('First Reformed Church Nyack', 3678),
                       ('First Reformed Church Zephyr', 3678)])
        self.assertEqual(self._id('First Reformed Church', m), 3678)

    def test_duplicate_name_rows_are_ambiguous(self):
        # build_locations_map stores same-name duplicates as a LIST; taking the
        # first was the same coin flip.
        m = _make_locations_map([('Fizzbuzz Meeting Hall', 111)])
        key = _normalize_location_name('Fizzbuzz Meeting Hall')
        m['names'][key] = [{'id': 111, 'emoji': 'X', 'name': 'Fizzbuzz Meeting Hall'},
                           {'id': 222, 'emoji': 'X', 'name': 'Fizzbuzz Meeting Hall'}]
        self.assertIsNone(self._id('Fizzbuzz Meeting', m))

    def test_short_bare_name_does_not_reach_branch_outposts(self):
        # Unchanged behaviour worth pinning: "Devocion" covers only 38% of
        # "devocion williamsburg", so the coverage floor already keeps a short
        # bare name from picking an arbitrary outpost. The ambiguity rejection
        # is not what makes this None, and must not change it.
        m = self._map([('Devocion (Williamsburg)', 801),
                       ('Devocion (Flatiron)', 802)])
        self.assertIsNone(self._id('Devocion', m))

    def test_paren_key_is_exempt_from_ambiguity_rejection(self):
        # The `key + '('` branch has no coverage requirement and is the
        # deliberate "bare name -> branch" path. Keep it first-wins so the
        # rejection can't newly-NULL it.
        m = _make_locations_map([('Zzyzx Coffee', 900)])
        for raw, lid in (('zzyzx(williamsburg)', 801), ('zzyzx(flatiron)', 802)):
            m['names'][raw] = {'id': lid, 'emoji': 'X', 'name': raw}
        self.assertIn(self._id('Zzyzx', m), (801, 802))

    def test_region_conflict_leaves_one_survivor(self):
        # Two candidates, one filtered out by the state guard, is not ambiguous.
        m = self._map([('Fizzbuzz Community Center Alpha', 3678),
                       ('Fizzbuzz Community Center Gamma', 4459)])
        m['city_states'] = {'hoboken': {'NJ'}, 'new york': {'NY'}}
        m['names'][_normalize_location_name('Fizzbuzz Community Center Alpha')]['address'] = \
            'X, Hoboken, NJ 07030, USA'
        m['names'][_normalize_location_name('Fizzbuzz Community Center Gamma')]['address'] = \
            'X, New York, NY 10013, USA'
        self.assertEqual(
            self._id('Fizzbuzz Community Center, Hoboken', m), 3678)


class TestIntersectionJoinerComma(unittest.TestCase):
    """Google's canonical intersection format puts the comma AFTER the joiner
    ("7th Ave &, 44th St, Brooklyn, NY"). `_extract_intersection` split on
    commas first, so that segment became the one-sided "7th Ave &" and was
    skipped — losing the intersection entirely. Regression: loc 14 (7th Ave
    Sunset Park Greenmarket) and loc 177 (Carnegie Hall) exported a sublocation
    that was literally their own DB address rewritten.
    """

    def test_ampersand_followed_by_comma(self):
        self.assertEqual(_extract_intersection('7th Ave &, 44th St, Brooklyn, NY 11232, USA'),
                         frozenset({'7 ave', '44 st'}))

    def test_and_followed_by_comma(self):
        self.assertEqual(_extract_intersection('57th Street and, 7th Ave, New York, NY, USA'),
                         frozenset({'57 st', '7 ave'}))

    def test_at_followed_by_comma(self):
        self.assertEqual(_extract_intersection('Broadway at, W 42nd St, New York, NY'),
                         frozenset({'broadway', '42 st'}))

    # --- regression guards: the ordinary shapes must be unchanged ---

    def test_plain_intersection_still_parses(self):
        self.assertEqual(_extract_intersection('14th St Loop & Avenue A'),
                         frozenset({'14 st loop', 'ave a'}))

    def test_order_is_insensitive(self):
        self.assertEqual(_extract_intersection('Avenue A & 14th St Loop'),
                         _extract_intersection('14th St Loop & Avenue A'))

    def test_intersection_in_first_segment_of_longer_address(self):
        self.assertEqual(
            _extract_intersection("3rd Avenue & 95th Street, Walgreen's Parking, lot 9408 3rd Ave"),
            frozenset({'3 ave', '95 st'}))

    def test_house_address_still_none(self):
        self.assertIsNone(_extract_intersection('541 W 24th St, New York, NY'))
        self.assertIsNone(_extract_intersection('8 Wyckoff Ave, Brooklyn, NY'))

    def test_room_label_still_none(self):
        self.assertIsNone(_extract_intersection('Studio B'))

    def test_empty_still_none(self):
        self.assertIsNone(_extract_intersection(''))
        self.assertIsNone(_extract_intersection(None))


class TestContainmentGroupingRespectsEventUrls(unittest.TestCase):
    """Cinema chains list a film's advance/format screenings as SEPARATE
    ticketed detail pages whose titles contain the base title. Before
    2026-07-31 `group_event_occurrences`' substring-containment branch fused
    them at the same venue, kept the SHORTER name and the FIRST url, and
    unioned the dates — so every Regal site published the regular run's
    showtimes pointing at the "Early Access" ticket page (e193986,
    HO00022109 vs the run's HO00021331).

    Containment now additionally requires URL agreement. Exact-name grouping is
    untouched, so a series listed once per date with per-date URLs still
    collapses into one event.
    """

    SRC = 'https://www.regmovies.com/theatres/regal-ronkonkoma-0632'
    BASE = 'https://www.regmovies.com/events/regal-ronkonkoma-0632-'

    def _group(self, rows):
        events = group_event_occurrences(rows, self.SRC)
        return {e['name']: e for e in events}

    def _row(self, name, url, date):
        return {'name': name, 'location': 'Regal Ronkonkoma', 'location_id': 5940,
                'url': url, 'start_date': date, 'start_time': '',
                'end_date': '', 'end_time': ''}

    def test_early_access_stays_separate_from_the_regular_run(self):
        rows = [
            self._row('PAW Patrol: The Dino Movie-Early Access', self.BASE + 'HO00022109', '2026-08-08'),
            self._row('PAW Patrol: The Dino Movie', self.BASE + 'HO00021331', '2026-08-13'),
            self._row('PAW Patrol: The Dino Movie', self.BASE + 'HO00021331', '2026-08-14'),
        ]
        grouped = self._group(rows)
        self.assertEqual(sorted(grouped), [
            'PAW Patrol: The Dino Movie', 'PAW Patrol: The Dino Movie-Early Access'])
        run = grouped['PAW Patrol: The Dino Movie']
        self.assertEqual(run['urls'][0], self.BASE + 'HO00021331')
        self.assertEqual([o[0] for o in run['occurrences']], ['2026-08-13', '2026-08-14'])
        early = grouped['PAW Patrol: The Dino Movie-Early Access']
        self.assertEqual(early['urls'][0], self.BASE + 'HO00022109')
        self.assertEqual([o[0] for o in early['occurrences']], ['2026-08-08'])

    def test_fan_event_sibling_keeps_its_own_url(self):
        rows = [
            self._row('Legend of the White Dragon Fan Event', self.BASE + 'HO00022001', '2026-08-28'),
            self._row('Legend of the White Dragon', self.BASE + 'HO00021938', '2026-08-29'),
        ]
        grouped = self._group(rows)
        self.assertEqual(len(grouped), 2)
        self.assertEqual(grouped['Legend of the White Dragon']['urls'][0],
                         self.BASE + 'HO00021938')

    def test_same_name_with_per_date_urls_still_groups(self):
        """The Boat Yard links each week of a weekly series to its own
        dated detail page. Names are identical, so containment never runs."""
        rows = [
            {'name': 'Family Night', 'location': 'The Boat Yard', 'location_id': 9050,
             'url': 'https://the-boatyard.example/event/family-night-2026-08-04/',
             'start_date': '2026-08-04', 'start_time': '4pm', 'end_date': '', 'end_time': ''},
            {'name': 'Family Night', 'location': 'The Boat Yard', 'location_id': 9050,
             'url': 'https://the-boatyard.example/event/family-night-2026-08-11/',
             'start_date': '2026-08-11', 'start_time': '4pm', 'end_date': '', 'end_time': ''},
        ]
        grouped = self._group(rows)
        self.assertEqual(list(grouped), ['Family Night'])
        self.assertEqual(len(grouped['Family Night']['occurrences']), 2)

    def test_containment_without_urls_still_groups(self):
        """A dateless teaser row with no url must still merge into its dated
        twin (TestDatelessTwinDoesNotStarveExhibition's shape)."""
        rows = [
            {'name': 'Fairfield Porter', 'location': 'Art Students League',
             'location_id': 1234, 'url': '', 'start_date': '', 'start_time': '',
             'end_date': '', 'end_time': ''},
            {'name': 'Fairfield Porter: What Everyone Knows', 'location': 'Art Students League',
             'location_id': 1234, 'url': '', 'start_date': '2026-06-05', 'start_time': '',
             'end_date': '2026-08-18', 'end_time': ''},
        ]
        self.assertEqual(len(self._group(rows)), 1)


class TestBareGenericTokenBlocklist(unittest.TestCase):
    """`playground` must block a BARE token from prefix-matching a specific
    venue, without becoming a non-distinctive token in the fuzzy tripwire.

    Regression: a bare "Playground" prefix-matched loc 8914 "Playground One"
    (Lower East Side) at 10/13 = 0.77 coverage, dragging NYC Parks "Kids In
    Motion" programs for St. John's Park, Schmul, Elmhurst, Rosemary's and Phil
    "Scooter" Rizzuto Park onto one unrelated pin. Putting it in
    GENERIC_LOCATION_WORDS outright fixed that but BROKE "Matthews Muliner
    Playground" -> 7487, because the tripwire then treated `playground` as a
    non-significant leftover. Hence two sets.
    """

    def _id(self, loc, locmap, website_id=None, sub=None, event_name='Some Event'):
        res = get_location_id(loc, sub, 'site', event_name, locmap, website_id=website_id)
        return (res or {}).get('id')

    def test_playground_is_bare_only_not_fully_generic(self):
        import processor
        self.assertIn('playground', processor.BARE_ONLY_GENERIC_WORDS)
        self.assertNotIn('playground', processor.GENERIC_LOCATION_WORDS)

    def test_bare_playground_does_not_prefix_match_a_named_playground(self):
        m = _make_locations_map([('Playground One', 8914)])
        self.assertIsNone(self._id('Playground', m))

    def test_named_playground_still_resolves(self):
        # The token must stay DISTINCTIVE for name-vs-name comparison.
        m = _make_locations_map([('Matthews Muliner Playground', 7487)])
        self.assertEqual(self._id('Matthews Muliner Playground', m), 7487)

    def test_two_different_named_playgrounds_do_not_fuse(self):
        m = _make_locations_map([('Rosemary\'s Playground', 100),
                                 ('Schmul Playground', 200)])
        self.assertEqual(self._id("Rosemary's Playground", m), 100)
        self.assertEqual(self._id('Schmul Playground', m), 200)

    def test_existing_bare_generics_unaffected(self):
        m = _make_locations_map([('Gallery MC', 300)])
        self.assertIsNone(self._id('Gallery', m))


class TestSelfAbbreviatingVenue(unittest.TestCase):
    """A single-venue site that calls itself by its initials must resolve to its
    own venue, not to an unrelated location that owns that acronym as a name.

    Regression: secretrisoclub.com emits "SRC" as the location name. "src" is
    3 chars, so it never enters `location_keys` and Step 2 (exact) skips it —
    but Step 5's fuzzy scan compares `key == normalized_loc` against every tier
    key with no length floor, re-admitting the very match Step 2 excluded. That
    handed 6 Bushwick events to a DUMBO art space also named "SRC", 3 miles
    away. Neither the substring nor the Levenshtein test in the single-venue
    authority step relates "src" to "secret riso club", so the acronym relation
    has to be spelled out.
    """

    def _map(self, entries, linked=None):
        m = _make_locations_map(entries)
        for wid, (name, lid) in (linked or {}).items():
            m['website_linked'][wid] = [{'id': lid, 'emoji': 'X', 'name': name}]
        return m

    def _id(self, loc, locmap, website_id=None, event_name='Some Event'):
        res = get_location_id(loc, None, 'site', event_name, locmap, website_id=website_id)
        return (res or {}).get('id')

    def test_acronym_resolves_to_own_venue_not_namesake(self):
        m = self._map([('SRC', 6501), ('Secret Riso Club', 1566)],
                      linked={548: ('Secret Riso Club', 1566)})
        self.assertEqual(self._id('SRC', m, website_id=548), 1566)

    def test_namesake_still_wins_for_its_own_website(self):
        m = self._map([('SRC', 6501), ('Secret Riso Club', 1566)],
                      linked={4694: ('SRC', 6501)})
        self.assertEqual(self._id('SRC', m, website_id=4694), 6501)

    def test_unrelated_website_keeps_the_namesake(self):
        m = self._map([('SRC', 6501), ('Secret Riso Club', 1566)],
                      linked={999: ('Somewhere Else', 42)})
        self.assertEqual(self._id('SRC', m, website_id=999), 6501)

    def test_different_venue_named_in_full_still_wins(self):
        """The guard must not swallow a genuine off-site event."""
        m = self._map([('SRC', 6501), ('Secret Riso Club', 1566), ('Alphaville', 2578)],
                      linked={548: ('Secret Riso Club', 1566)})
        self.assertEqual(self._id('Alphaville', m, website_id=548), 2578)

    def test_multi_venue_website_is_not_redirected(self):
        m = _make_locations_map([('SRC', 6501), ('Secret Riso Club', 1566)])
        m['website_linked'][548] = [
            {'id': 1566, 'emoji': 'X', 'name': 'Secret Riso Club'},
            {'id': 7000, 'emoji': 'X', 'name': 'Secret Riso Club Annex'},
        ]
        self.assertEqual(self._id('SRC', m, website_id=548), 6501)

    def test_initialism_helper_skips_stopwords(self):
        self.assertTrue(_is_initialism_of('mmi', 'Museum of the Moving Image'))
        self.assertTrue(_is_initialism_of('src', 'Secret Riso Club'))

    def test_initialism_helper_rejects_non_acronyms(self):
        # A single-word name has no initialism to speak of.
        self.assertFalse(_is_initialism_of('src', 'SRC'))
        # Too long to be acronym-shaped.
        self.assertFalse(_is_initialism_of('secretriso', 'Secret Riso Club'))
        # Not the actual initials.
        self.assertFalse(_is_initialism_of('bam', 'Secret Riso Club'))
        self.assertFalse(_is_initialism_of('', 'Secret Riso Club'))



class TestBrandFamilyKeyGuard(unittest.TestCase):
    """A DERIVED bare key that names a family of venues must not pick a member.

    Regression (memory `location_bare_shortname_collision`): three
    "Smorgasburg <somewhere>" rows exist and one of them carries the bare
    `short_name` "Smorgasburg", so every event whose source only said
    "Smorgasburg" landed on that one. The same shape appears with no
    `short_name` at all, because `_normalize_location_name` strips the borough:
    "Alamo Drafthouse Staten Island" is indexed under the bare brand and
    captured Downtown Brooklyn's listings. A data fix cannot reach either — the
    name just falls through to prefix/fuzzy and lands somewhere else — so the
    exact-match tier now declines and returns None, which
    /fix-unmapped-events surfaces.
    """

    def _map(self, locations, website_linked=None, website_names=None):
        """Build a real locations_map from (id, name, short_name, alts) tuples."""
        self._website_names = website_names
        rows = []
        for lid, name, short_name, alts in locations:
            rows.append({'id': lid, 'name': name, 'short_name': short_name,
                         'address': '', 'lat': 1.0, 'lng': 1.0, 'emoji': 'X',
                         'alternate_names': list(alts or []),
                         'website_scoped_names': {}})
        real_all, real_wl = processor.db.get_all_locations, processor.db.get_website_locations_map
        processor.db.get_all_locations = lambda cursor: rows
        processor.db.get_website_locations_map = lambda cursor: dict(website_linked or {})
        real_rv = processor.db.get_roving_organizer_websites
        processor.db.get_roving_organizer_websites = lambda cursor: set()
        processor.db.get_website_names = lambda cursor: dict(getattr(self, '_website_names', None) or {})
        try:
            return build_locations_map(None)
        finally:
            processor.db.get_all_locations = real_all
            processor.db.get_website_locations_map = real_wl
            processor.db.get_roving_organizer_websites = real_rv

    def _id(self, loc, locmap, website_id=None, sub=None, event_name='Some Event'):
        res = get_location_id(loc, sub, 'site', event_name, locmap, website_id=website_id)
        return (res or {}).get('id')

    def test_bare_short_name_no_longer_wins_the_exact_tier(self):
        m = self._map([
            (2977, 'Smorgasburg Williamsburg', 'Smorgasburg', []),
            (3016, 'Smorgasburg World Trade Center', None, []),
            (3017, 'Smorgasburg Prospect Park', None, []),
        ])
        self.assertTrue(_is_brand_family_key(m, 'smorgasburg', 2977))
        # The fully-qualified names still resolve.
        self.assertEqual(self._id('Smorgasburg World Trade Center', m), 3016)

    def _scoped_map(self, locations, website_linked=None):
        """Like _map, but (id, name, short_name, alts, {website_id: [scoped alts]})."""
        rows = []
        for lid, name, short_name, alts, scoped in locations:
            rows.append({'id': lid, 'name': name, 'short_name': short_name,
                         'address': '', 'lat': 1.0, 'lng': 1.0, 'emoji': 'X',
                         'alternate_names': list(alts or []),
                         'website_scoped_names': dict(scoped or {})})
        real_all, real_wl = processor.db.get_all_locations, processor.db.get_website_locations_map
        processor.db.get_all_locations = lambda cursor: rows
        processor.db.get_website_locations_map = lambda cursor: dict(website_linked or {})
        real_rv = processor.db.get_roving_organizer_websites
        processor.db.get_roving_organizer_websites = lambda cursor: set()
        processor.db.get_website_names = lambda cursor: dict(getattr(self, '_website_names', None) or {})
        try:
            return build_locations_map(None)
        finally:
            processor.db.get_all_locations = real_all
            processor.db.get_website_locations_map = real_wl
            processor.db.get_roving_organizer_websites = real_rv

    def test_cross_site_alt_declines_a_brand_family_key(self):
        # 2026-09-09: a Meetup group's scoped alias "McDonald's" -> Penn Station
        # branch was reused by Step 5c for EVERY other website, pinning BPL's
        # bookmobile stops (several different McDonald's) to Penn Station.
        m = self._scoped_map([
            (7708, "McDonald's Penn Station", None, [], {4920: ["McDonald's"]}),
            (8318, "McDonald's Canarsie", None, [], {}),
            (10582, "McDonald's Flatlands", None, [], {}),
        ])
        # The owning website still resolves its own shorthand (Step 1).
        self.assertEqual(self._id("McDonald's", m, website_id=4920), 7708)
        # Everyone else gets the honest answer: unmapped.
        self.assertIsNone(self._id("McDonald's", m, website_id=4))
        self.assertIsNone(self._id("McDonald's", m))

    def test_cross_site_alt_still_ports_a_single_venue_alias(self):
        # The guard is scoped to FAMILY keys; a scoped alias that names the only
        # venue of its kind stays portable (the Prospect Park Picnic House case).
        m = self._scoped_map([
            (6434, 'Prospect Park Picnic House', None, [], {2704: ['Picnic House Prospect Park']}),
            (1, 'Prospect Park', None, [], {}),
        ])
        self.assertEqual(self._id('Picnic House Prospect Park', m, website_id=464), 6434)

    def test_single_venue_loose_arm_prefers_the_unique_extending_venue(self):
        # 2026-09-09: "Dai Bosatsu Zendo" from New York Zendo's site (linked
        # only to New York Zendo) scored Levenshtein 0.71 against the home venue
        # and was pinned there, although we hold the zendo the string names.
        m = self._map([
            (4732, 'New York Zendo', None, []),
            (6844, 'Dai Bosatsu Zendo Kongo-ji', None, []),
        ], website_linked={3484: [{'id': 4732, 'name': 'New York Zendo', 'emoji': 'X'}]})
        res = get_location_id('Dai Bosatsu Zendo', None, 'new york zendo', 'Sesshin', m, website_id=3484)
        self.assertEqual((res or {}).get('id'), 6844)
        self.assertEqual(res.get('step'), 'name_extends_unique')

    def test_single_venue_loose_arm_keeps_the_home_venue_without_an_extender(self):
        # Nothing else starts with the string: the home venue still wins.
        m = self._map([
            (4732, 'New York Zendo', None, []),
            (99, 'Unrelated Gallery', None, []),
        ], website_linked={3484: [{'id': 4732, 'name': 'New York Zendo', 'emoji': 'X'}]})
        res = get_location_id('New Yorker Zendo', None, 'new york zendo', 'Sesshin', m, website_id=3484)
        self.assertEqual((res or {}).get('id'), 4732)

    def test_single_venue_loose_arm_placeholder_still_falls_back_to_home(self):
        # "New York City" extends "New York City Center" uniquely, but it is a
        # venue-less placeholder, so the organizer fallback policy holds.
        m = self._map([
            (2, 'New York Botanical Garden', None, []),
            (3, 'New York City Center', None, []),
        ], website_linked={105: [{'id': 2, 'name': 'New York Botanical Garden', 'emoji': 'X'}]})
        res = get_location_id('New York City', None, 'nybg', 'Garden walk', m, website_id=105)
        self.assertEqual((res or {}).get('id'), 2)

    def test_single_venue_site_placeholder_maps_to_home_venue(self):
        # Policy: virtual / venue-less events map to the organizer's physical
        # location. "Online (Zoom)" normalizes to "online zoom" (non-empty), so
        # Step 7 never saw it and 297 rows in 60 days went unmapped.
        m = self._map([
            (3626, 'EFA Robert Blackburn Printmaking Workshop', None, []),
            (5, 'Some Other Venue', None, []),
        ], website_linked={3576: [{'id': 3626, 'name': 'EFA Robert Blackburn Printmaking Workshop',
                                   'emoji': 'X'}]})
        for placeholder in ('Online (Zoom)', 'Virtual Event', 'Online event', 'Zoom Virtual Meeting'):
            res = get_location_id(placeholder, None, 'efa rbpmw', 'Woodblock class', m, website_id=3576)
            self.assertEqual((res or {}).get('id'), 3626, placeholder)
        # A multi-venue website gets no such fallback (that is the Step 7 gap
        # tracked separately in the backlog).
        m2 = self._map([
            (3626, 'EFA Robert Blackburn Printmaking Workshop', None, []),
            (5, 'Some Other Venue', None, []),
        ], website_linked={9: [{'id': 3626, 'name': 'EFA Robert Blackburn Printmaking Workshop', 'emoji': 'X'},
                               {'id': 5, 'name': 'Some Other Venue', 'emoji': 'X'}]})
        self.assertIsNone((get_location_id('Online (Zoom)', None, 'x', 'E', m2, website_id=9) or {}).get('id'))

    def test_sublocation_address_matches_on_the_loose_key(self):
        # 2026-09-07 backlog: "NYC" + "412 Eighth Ave, 4th flr" never met the row
        # stored as "412 8th Ave 4th Floor" (word ordinal + floor suffix), so the
        # event fell to the organizer pin and every hand re-pin was undone.
        rows = [{'id': 10626, 'name': 'Ballroom Hub', 'short_name': None,
                 'address': '412 8th Ave 4th Floor, New York, NY 10001, USA', 'lat': 1.0, 'lng': 1.0,
                 'emoji': 'X', 'alternate_names': [], 'website_scoped_names': {}},
                {'id': 3071, 'name': 'Dance Manhattan', 'short_name': None,
                 'address': '39 W 14th St #305, New York, NY 10011, USA', 'lat': 1.0, 'lng': 1.0,
                 'emoji': 'X', 'alternate_names': [], 'website_scoped_names': {}}]
        real_all, real_wl = processor.db.get_all_locations, processor.db.get_website_locations_map
        real_rv = processor.db.get_roving_organizer_websites
        processor.db.get_all_locations = lambda cursor: rows
        processor.db.get_website_locations_map = lambda cursor: {}
        processor.db.get_roving_organizer_websites = lambda cursor: set()
        processor.db.get_website_names = lambda cursor: dict(getattr(self, '_website_names', None) or {})
        try:
            m = build_locations_map(None)
        finally:
            processor.db.get_all_locations = real_all
            processor.db.get_website_locations_map = real_wl
            processor.db.get_roving_organizer_websites = real_rv
        res = get_location_id('NYC', '412 Eighth Ave, 4th flr, NYC (between W30/31st Streets)',
                              'dance manhattan', 'Simply Hustle', m, website_id=1248)
        self.assertEqual((res or {}).get('id'), 10626)
        self.assertEqual(res.get('step'), 'sublocation_address_loose')

    def test_sublocation_loose_address_declines_a_shared_building(self):
        # Two venues at one street address differ only by floor: the loose key
        # collapses them, so it must decline rather than coin-flip.
        rows = [{'id': 1, 'name': 'Venue A', 'short_name': None,
                 'address': '412 8th Ave 4th Floor, New York, NY 10001', 'lat': 1.0, 'lng': 1.0,
                 'emoji': 'X', 'alternate_names': [], 'website_scoped_names': {}},
                {'id': 2, 'name': 'Venue B', 'short_name': None,
                 'address': '412 8th Ave 2nd Floor, New York, NY 10001', 'lat': 1.0, 'lng': 1.0,
                 'emoji': 'X', 'alternate_names': [], 'website_scoped_names': {}}]
        real_all, real_wl = processor.db.get_all_locations, processor.db.get_website_locations_map
        real_rv = processor.db.get_roving_organizer_websites
        processor.db.get_all_locations = lambda cursor: rows
        processor.db.get_website_locations_map = lambda cursor: {}
        processor.db.get_roving_organizer_websites = lambda cursor: set()
        processor.db.get_website_names = lambda cursor: dict(getattr(self, '_website_names', None) or {})
        try:
            m = build_locations_map(None)
        finally:
            processor.db.get_all_locations = real_all
            processor.db.get_website_locations_map = real_wl
            processor.db.get_roving_organizer_websites = real_rv
        res = get_location_id('NYC', '412 Eighth Ave', 'x', 'E', m, website_id=None)
        self.assertIsNone((res or {}).get('id'))

    def test_borough_stripped_name_is_a_family_key_too(self):
        # "Alamo Drafthouse Staten Island" normalizes to the bare brand, so the
        # Staten Island row used to answer for the whole chain. Now the
        # branch's own single-venue site claims it instead (Step 3.5).
        m = self._map([
            (2624, 'Alamo Drafthouse Staten Island', None, []),
            (4561, 'Alamo Drafthouse Cinema Brooklyn', None, []),
        ], website_linked={3253: [{'id': 4561, 'name': 'Alamo Drafthouse Cinema Brooklyn',
                                   'emoji': 'X'}]})
        self.assertTrue(_is_brand_family_key(m, 'alamo drafthouse', 2624))
        self.assertEqual(self._id('Alamo Drafthouse', m, website_id=3253), 4561)

    def test_curated_alias_still_wins_over_the_family(self):
        # An explicit alias spelling the key out is human knowledge, not a
        # derived key, so it is never refused.
        m = self._map([
            (5307, 'Columbus Park (Chinatown)', None, ['Columbus Park']),
            (7210, 'Columbus Park (Hackensack)', 'Columbus Park', []),
        ])
        self.assertEqual(self._id('Columbus Park', m), 5307)

    def test_leading_article_collapse_is_not_a_family_key(self):
        # "The Conference House" -> "conference house" only drops an article;
        # it still names one venue. 65 rows regressed to the wrong pin when
        # this counted as a derived bare key.
        m = self._map([
            (226, 'Conference House Park', None, []),
            (1479, 'Conference House Museum', None, ['The Conference House']),
        ])
        self.assertEqual(self._id('The Conference House', m), 1479)

    def test_distinctive_short_name_that_merely_prefixes_others_still_resolves(self):
        # `short_name` "Montague" belongs to a venue that is not a "Montague …"
        # venue at all, so the key labels no family and must keep resolving.
        m = self._map([
            (109, 'Books Are Magic (Montague St)', 'Montague', []),
            (3863, 'Montague Street Bar', None, []),
            (5090, 'Montague Diner', None, []),
        ])
        self.assertEqual(self._id('Montague', m), 109)

    def test_single_venue_site_cannot_fuzzy_claim_a_family_name(self):
        # Levenshtein("books are magic", "brooklyn book bodega") is 0.69, so
        # Step 3.5 would hand the bookstore's readings to the other shop.
        m = self._map([
            (109, 'Books Are Magic (Montague St)', None, []),
            (110, 'Books Are Magic (Smith St)', 'Books Are Magic', []),
            (2200, 'Brooklyn Book Bodega', None, []),
        ], website_linked={701: [{'id': 2200, 'name': 'Brooklyn Book Bodega', 'emoji': 'X'}]})
        self.assertNotEqual(self._id('Books Are Magic', m, website_id=701), 2200)


class TestPeriodWithoutSpaceNormalization(unittest.TestCase):
    """A separator period with no space after it must not fuse two words.

    "St.Albans Library" normalized to "stalbans library" and matched nothing,
    while both "St. Albans Library" and the bare "St.Albans" resolved fine.
    The same shape recurs for any St./Mt./Ft. venue whose feed omits the space.
    """

    def test_period_between_words_becomes_a_space(self):
        self.assertEqual(_normalize_location_name('St.Albans Library'),
                         _normalize_location_name('St. Albans Library'))
        self.assertEqual(_normalize_location_name('Mt.Vernon Library'),
                         'mt vernon library')
        self.assertEqual(_normalize_location_name('Sisters of St.Joseph'),
                         'sisters of st joseph')

    def test_initialisms_and_numbers_are_untouched(self):
        # Single letters on either side keep collapsing the way they always did.
        self.assertEqual(_normalize_location_name('P.S. 321'), 'ps 321')
        self.assertEqual(_normalize_location_name('A.R.T./New York'), 'artnew york')
        self.assertEqual(_normalize_location_name('Pier 9.5 Studio'), 'pier 95 studio')



class TestSameNameGroupingRespectsUnresolvedVenues(unittest.TestCase):
    """A same-named event running at MANY venues must not lose the venues whose
    location string failed to resolve to a `location_id`.

    Measured 2026-09-01 on DSNY: "Community Recycling" is
    listed at nine sites on nine dates and "SAFE Disposal Events" at five. Five
    of the fourteen rows did not resolve to a location_id, and every one of
    those five was absorbed into the first same-named group that HAD resolved —
    14 extracted events became 9 `crawl_events`. Five real venues (Midland
    Beach, Elk Lodge #878, Howard Beach Library, Pearl Street Triangle, Breezy
    Point) disappeared on every run, and Breezy Point's distinctive 9am-12pm
    slot was published on the Andrew Freedman Home event.

    Cause: `locations_compatible` answers True for an id-vs-name pair because it
    cannot compare them, and the exact-name branch carried no URL gate (that
    gate was scoped to substring-containment only). So the location verdict was
    inconclusive and the name alone decided the merge.

    The exact-name branch now also requires URL agreement WHEN the location
    comparison was inconclusive. Rows resolving to the same location id are
    unaffected, so a series listed once per date with per-date URLs still
    collapses — see the three collapse tests below, which are the behaviours
    that make the permissive default correct in the first place.
    """

    SRC = 'https://www.nyc.gov/dsny'
    CAL = 'https://www.ecology.example/calendar/'

    def _row(self, name, loc, loc_id, slug, date, start='10:00 AM', end='2:00 PM'):
        return {'name': name, 'location': loc, 'location_id': loc_id,
                'url': (self.CAL + slug) if slug else None,
                'start_date': date, 'start_time': start,
                'end_date': '', 'end_time': end}

    def test_unresolved_venues_stay_separate_events(self):
        rows = [
            self._row('Community Recycling', 'Andrew Freedman Home', 4687,
                      'the-concourse-andrew-freedman-home/', '2026-09-12'),
            self._row('Community Recycling', 'Elk Lodge #878', None,
                      'elmhurst-elks-lodge/', '2026-09-19'),
            self._row('Community Recycling', 'Breezy Point Athletic Field', None,
                      'breezy-point/', '2026-09-26', start='9:00 AM', end='12:00 PM'),
        ]
        events = group_event_occurrences(rows, self.SRC)
        self.assertEqual(len(events), 3)
        self.assertEqual(
            sorted(e['location'] for e in events),
            ['Andrew Freedman Home', 'Breezy Point Athletic Field', 'Elk Lodge #878'])

    def test_breezy_points_time_does_not_land_on_another_venue(self):
        """The user-visible symptom: a wrong-venue occurrence on a live event."""
        rows = [
            self._row('Community Recycling', 'Andrew Freedman Home', 4687,
                      'the-concourse-andrew-freedman-home/', '2026-09-12'),
            self._row('Community Recycling', 'Breezy Point Athletic Field', None,
                      'breezy-point/', '2026-09-26', start='9:00 AM', end='12:00 PM'),
        ]
        by_loc = {e['location']: e for e in group_event_occurrences(rows, self.SRC)}
        freedman = by_loc['Andrew Freedman Home']
        self.assertEqual([o[0] for o in freedman['occurrences']], ['2026-09-12'])
        self.assertEqual(freedman['urls'][0],
                         self.CAL + 'the-concourse-andrew-freedman-home/')
        breezy = by_loc['Breezy Point Athletic Field']
        self.assertEqual([o[0] for o in breezy['occurrences']], ['2026-09-26'])
        self.assertEqual(breezy['urls'][0], self.CAL + 'breezy-point/')

    def test_same_resolved_venue_with_per_date_urls_still_collapses(self):
        """The behaviour the permissive default exists for: one venue, one
        series, a distinct URL per date."""
        rows = [
            {'name': 'Family Night', 'location': 'The Boat Yard', 'location_id': 777,
             'url': 'https://boatyard.example/event/family-night-2026-09-05/',
             'start_date': '2026-09-05', 'start_time': '6:00 PM',
             'end_date': '', 'end_time': '9:00 PM'},
            {'name': 'Family Night', 'location': 'The Boat Yard', 'location_id': 777,
             'url': 'https://boatyard.example/event/family-night-2026-09-12/',
             'start_date': '2026-09-12', 'start_time': '6:00 PM',
             'end_date': '', 'end_time': '9:00 PM'},
        ]
        events = group_event_occurrences(rows, 'https://boatyard.example/events')
        self.assertEqual(len(events), 1)
        self.assertEqual([o[0] for o in events[0]['occurrences']],
                         ['2026-09-05', '2026-09-12'])

    def test_same_unresolved_venue_name_with_per_date_urls_still_collapses(self):
        """Both sides unresolved but naming the SAME venue is a CONCLUSIVE
        name-vs-name comparison, so the URL gate never engages."""
        rows = [
            {'name': 'Family Night', 'location': 'The Boat Yard', 'location_id': None,
             'url': 'https://boatyard.example/event/family-night-2026-09-05/',
             'start_date': '2026-09-05', 'start_time': '6:00 PM',
             'end_date': '', 'end_time': '9:00 PM'},
            {'name': 'Family Night', 'location': 'The Boat Yard', 'location_id': None,
             'url': 'https://boatyard.example/event/family-night-2026-09-12/',
             'start_date': '2026-09-12', 'start_time': '6:00 PM',
             'end_date': '', 'end_time': '9:00 PM'},
        ]
        events = group_event_occurrences(rows, 'https://boatyard.example/events')
        self.assertEqual(len(events), 1)
        self.assertEqual(len(events[0]['occurrences']), 2)

    SAFE = ('https://www.nyc.gov/assets/dsny/site/services/'
            'harmful-products/safe-disposal-events.page')

    def _safe_row(self, loc, loc_id, date):
        return {'name': 'SAFE Disposal Events', 'location': loc,
                'location_id': loc_id, 'url': self.SAFE, 'start_date': date,
                'start_time': '10:00 AM', 'end_date': '', 'end_time': '4:00 PM'}

    def test_shared_listing_url_still_splits_on_venue_name(self):
        """The harder half of the same bug. All five "SAFE Disposal Event" rows
        point at ONE listing URL, so the URL gate cannot separate them; only the
        venue name can. Midland Beach Parking Lot 8 is the one of the five that
        does not resolve to a location_id, and it was being absorbed by Union
        Square Park."""
        rows = [
            self._safe_row('Union Square Park, North Plaza', 938, '2026-09-20'),
            self._safe_row('Cunningham Park', 242, '2026-09-26'),
            self._safe_row('Floyd Bennett Field', 1491, '2026-10-11'),
            self._safe_row('Midland Beach Parking Lot 8', None, '2026-10-17'),
            self._safe_row('Orchard Beach', 6488, '2026-10-24'),
        ]
        events = group_event_occurrences(rows, self.SRC)
        self.assertEqual(len(events), 5)
        self.assertIn('Midland Beach Parking Lot 8',
                      [e['location'] for e in events])
        midland = next(e for e in events
                       if e['location'] == 'Midland Beach Parking Lot 8')
        self.assertEqual([o[0] for o in midland['occurrences']], ['2026-10-17'])

    def test_venue_alias_variants_still_collapse(self):
        """Containment is tolerated so an alias of the SAME venue still groups —
        this is what keeps the name comparison from over-splitting."""
        rows = [
            self._safe_row('Union Square Park', 938, '2026-09-20'),
            self._safe_row('Union Square Park, North Plaza', None, '2026-10-17'),
        ]
        events = group_event_occurrences(rows, self.SRC)
        self.assertEqual(len(events), 1)
        self.assertEqual(len(events[0]['occurrences']), 2)

    def test_rows_with_no_location_at_all_still_collapse(self):
        rows = [
            {'name': 'Open Mic', 'location': None, 'location_id': None,
             'url': None, 'start_date': '2026-09-05', 'start_time': '7:00 PM',
             'end_date': '', 'end_time': '9:00 PM'},
            {'name': 'Open Mic', 'location': None, 'location_id': None,
             'url': None, 'start_date': '2026-09-12', 'start_time': '7:00 PM',
             'end_date': '', 'end_time': '9:00 PM'},
        ]
        events = group_event_occurrences(rows, self.SRC)
        self.assertEqual(len(events), 1)
        self.assertEqual(len(events[0]['occurrences']), 2)

    def test_missing_urls_still_group_across_an_unresolved_venue(self):
        """`urls_compatible` stays permissive when a URL is absent, so a source
        with no per-event URLs behaves exactly as before this change."""
        rows = [
            self._row('Story Time', 'Main Library', 55, None, '2026-09-05'),
            self._row('Story Time', 'Main Library Branch', None, None, '2026-09-12'),
        ]
        events = group_event_occurrences(rows, 'https://lib.org/events')
        self.assertEqual(len(events), 1)
        self.assertEqual(len(events[0]['occurrences']), 2)


class TestAreaQualifierRespectsFieldBoundary(unittest.TestCase):
    """`location_name` and `sublocation` are separate source fields, and the
    boundary between them is load-bearing for the borough guard.

    `_area_qualifier_conflict` reads the TRAILING qualifier of each `[,/]`
    segment. The caller used to hand it the two fields SPACE-joined, so a city
    token stopped being trailing the moment a sublocation followed it:
    "Ace Hotel New York" + "Lobby" became one segment ending in "Lobby" and the
    guard saw no qualifier at all. Measured 2026-09-01 — the bare name resolved
    correctly to the Manhattan row while the same name with ANY sublocation
    fell through to Ace Hotel BROOKLYN. The same defect was silently sending
    "Downtown Manhattan" and "Downtown New York" to the Downtown BROOKLYN
    geotag, which is the exact fusion this guard exists to prevent.
    """

    def _conflict(self, raw, classes=frozenset({'brooklyn'}), cid=2256,
                  name='Ace Hotel Brooklyn'):
        return processor._area_qualifier_conflict(
            raw, {'id': cid, 'name': name}, {cid: set(classes)})

    def test_bare_city_wide_name_conflicts_with_a_borough_row(self):
        self.assertTrue(self._conflict('Ace Hotel New York'))

    def test_city_qualifier_is_still_seen_when_a_sublocation_follows(self):
        """The fix: comma-joined fields keep the qualifier trailing."""
        self.assertTrue(self._conflict('Ace Hotel New York, Lobby'))
        self.assertTrue(self._conflict(
            'Ace Hotel New York, 20 W 29th St, New York, NY 10001, USA'))

    def test_space_joining_the_fields_hides_the_qualifier(self):
        """Documents the ORIGINAL defect, so the join is never reverted: with
        the fields run together the guard cannot see "New York" at all."""
        self.assertFalse(self._conflict('Ace Hotel New York Lobby'))

    def test_agreement_on_a_bare_borough_segment_wins(self):
        """A source often names the brand city-wide and pins the branch in
        another field. "Holland Bikes NYC" + "131 Concord Street, Brooklyn" is
        the exact-address match for the Brooklyn branch, so the bare "Brooklyn"
        segment must outweigh the vaguer city-wide one — otherwise it lands on
        the Central Park branch (measured 2026-09-01)."""
        self.assertFalse(self._conflict(
            'Holland Bikes NYC, 131 Concord Street, Brooklyn',
            classes={'brooklyn'}, cid=8839, name='Holland Bikes Brooklyn'))

    def test_a_borough_source_still_rejects_a_different_borough(self):
        self.assertTrue(self._conflict('Downtown Manhattan, City Hall Park',
                                       classes={'brooklyn'}, cid=2701,
                                       name='Downtown Brooklyn'))
        self.assertTrue(self._conflict(
            'Downtown New York, Wall Street to Newspaper Row',
            classes={'brooklyn'}, cid=2701, name='Downtown Brooklyn'))

    def test_candidate_with_no_curated_area_never_conflicts(self):
        self.assertFalse(self._conflict('Ace Hotel New York, Lobby',
                                        classes=set()))

    def test_city_wide_candidate_accepts_a_borough_source(self):
        """A row only ever called "<Name> New York" claims the whole city, so a
        source naming a borough inside it adds specificity, not contradiction."""
        self.assertFalse(self._conflict(
            'The Meadows Brooklyn, Back Room',
            classes={processor._CITY_WIDE_CLASS}, cid=869,
            name='The Meadows New York'))

    def test_address_segment_is_not_read_as_a_qualifier(self):
        """A segment carrying a house number is a postal tail, not a venue
        qualifier, so it must not create a conflict on its own."""
        self.assertFalse(self._conflict('Kings Theatre, 1027 Flatbush Ave',
                                        classes={'brooklyn'}, cid=1,
                                        name='Kings Theatre Brooklyn'))


if __name__ == "__main__":
    unittest.main()



class TestRovingOrganizerGuard(unittest.TestCase):
    """`websites.roving_organizer` turns off the Levenshtein arm of Step 3.5.

    Regression 2026-09-04: Lit Society (linked only to Temple Bar) resolved
    "Penrose Bar" to Temple Bar; CycleBar NYC (linked to the NoHo studio)
    pinned every other branch to NoHo; NYC DSA turned "Brandworkers Office"
    into the DSA office. The flag is hand-set (see the `roving_candidates`
    block comment for why a heuristic was measured and rejected).
    """

    TEMPLE = {'id': 6447, 'name': 'Temple Bar', 'lat': 40.72, 'lng': -73.99, 'emoji': 'X'}

    def _map(self, roving=()):
        rows = [{'id': 6447, 'name': 'Temple Bar', 'short_name': None, 'address': '',
                 'lat': 40.72, 'lng': -73.99, 'emoji': 'X', 'alternate_names': [],
                 'website_scoped_names': {}}]
        real = (processor.db.get_all_locations, processor.db.get_website_locations_map,
                processor.db.get_roving_organizer_websites)
        processor.db.get_all_locations = lambda cursor: rows
        processor.db.get_website_locations_map = lambda cursor: {4682: [dict(self.TEMPLE)]}
        processor.db.get_roving_organizer_websites = lambda cursor: set(roving)
        try:
            return build_locations_map(None)
        finally:
            (processor.db.get_all_locations, processor.db.get_website_locations_map,
             processor.db.get_roving_organizer_websites) = real

    def _id(self, loc, m):
        res = get_location_id(loc, None, 'Lit Society', 'Salon', m, website_id=4682)
        return (res or {}).get('id')

    def test_unflagged_site_keeps_the_loose_match(self):
        # The pre-existing behavior: single-venue authority absorbs a near-miss.
        self.assertEqual(self._id('Penrose Bar', self._map()), 6447)

    def test_flagged_site_refuses_a_venue_that_merely_resembles_home(self):
        self.assertIsNone(self._id('Penrose Bar', self._map(roving={4682})))

    def test_flagged_site_still_lands_placeholders_on_the_organizer(self):
        m = self._map(roving={4682})
        for placeholder in ('Not specified', 'Location TBA', 'Various venues',
                            'Online', 'Virtual (Zoom)', 'New York City'):
            with self.subTest(placeholder=placeholder):
                self.assertEqual(self._id(placeholder, m), 6447)

    def test_flagged_site_keeps_the_substring_arm(self):
        # A string that describes the home venue itself still resolves to it;
        # only the loose Levenshtein arm is switched off.
        self.assertEqual(self._id('Temple', self._map(roving={4682})), 6447)


class TestMultiVenueHomeVenueFallback(unittest.TestCase):
    """A venue-less string from a MULTI-venue organizer maps to the organizer's
    own venue (policy `virtual_events_map_to_organizer_location`), and to nothing
    at all for an aggregator. Before this, Step 7 required len(linked) == 1, so
    every such row got location_id NULL and - because export_events INNER JOINs
    locations - silently never reached the map. Regression for Harlem One
    Stop ("Virtual Parlor Chat", five linked venues) and for the bare-brand
    catch-all it must not become (NYU Events -> "NYU Brooklyn").
    """

    _map = TestBrandFamilyKeyGuard._map

    def _id(self, loc, m, website_id):
        res = get_location_id(loc, None, 'site', 'Some Event', m, website_id=website_id)
        return (res or {}).get('id')

    def test_organizers_own_venue_wins_among_five_linked(self):
        m = self._map(
            [(2369, 'Harlem One Stop', None, []), (320, 'Fort Washington Park', None, []),
             (374, 'Harlem River Park', None, []), (2322, 'Lt. Joseph P. Kennedy Community Center', None, []),
             (2215, 'The Bollinger Forum (Columbia University)', None, [])],
            website_linked={748: [{'id': 2369, 'name': 'Harlem One Stop', 'emoji': 'X', 'is_primary': True},
                                  {'id': 320, 'name': 'Fort Washington Park', 'emoji': 'X', 'is_primary': True},
                                  {'id': 374, 'name': 'Harlem River Park', 'emoji': 'X', 'is_primary': True},
                                  {'id': 2322, 'name': 'Lt. Joseph P. Kennedy Community Center', 'emoji': 'X', 'is_primary': True},
                                  {'id': 2215, 'name': 'The Bollinger Forum (Columbia University)', 'emoji': 'X', 'is_primary': False}]},
            website_names={748: 'Harlem One Stop'})
        self.assertEqual(self._id('Online Talks Webinars', m, 748), 2369)
        self.assertEqual(self._id('Not specified', m, 748), 2369)
        self.assertEqual(self._id('', m, 748), 2369)

    def test_trailing_parenthetical_still_names_the_organizer(self):
        m = self._map(
            [(1986, 'Long Island University (LIU)', None, []), (5421, 'LIU Post Campus', None, [])],
            website_linked={1971: [{'id': 1986, 'name': 'Long Island University (LIU)', 'emoji': 'X'},
                                   {'id': 5421, 'name': 'LIU Post Campus', 'emoji': 'X'}]},
            website_names={1971: 'Long Island University'})
        self.assertEqual(self._id('Virtual Event', m, 1971), 1986)

    def test_area_qualifier_is_not_the_organizers_name(self):
        m = self._map(
            [(1914, 'NYU Brooklyn', None, []), (1954, 'New York University (NYU)', None, []),
             (2437, 'NYU Wagner', None, [])],
            website_linked={590: [{'id': 1914, 'name': 'NYU Brooklyn', 'emoji': 'X'},
                                  {'id': 1954, 'name': 'New York University (NYU)', 'emoji': 'X', 'is_primary': True},
                                  {'id': 2437, 'name': 'NYU Wagner', 'emoji': 'X', 'is_primary': True}]},
            website_names={590: 'NYU Events'})
        self.assertIsNone(self._id('Virtual', m, 590))

    def test_aggregator_with_many_venues_gets_nothing(self):
        linked = [{'id': 1000 + i, 'name': '%dth Street Greenmarket' % (i + 60), 'emoji': 'X',
                   'is_primary': i == 0} for i in range(12)]
        m = self._map([(l['id'], l['name'], None, []) for l in linked],
                      website_linked={386: linked}, website_names={386: 'GrowNYC'})
        self.assertIsNone(self._id('Virtual', m, 386))
        self.assertIsNone(self._id('Various locations', m, 386))

    def test_two_matching_venues_is_ambiguous_not_a_guess(self):
        m = self._map(
            [(1, 'The Fortune Society - Bronx', None, []), (2, 'The Fortune Society - Harlem', None, [])],
            website_linked={2538: [{'id': 1, 'name': 'The Fortune Society - Bronx', 'emoji': 'X', 'is_primary': True},
                                   {'id': 2, 'name': 'The Fortune Society - Harlem', 'emoji': 'X', 'is_primary': True}]},
            website_names={2538: 'The Fortune Society'})
        self.assertIsNone(self._id('Not specified', m, 2538))

    def test_single_venue_site_is_unchanged(self):
        m = self._map([(10, 'MoMath', None, [])],
                      website_linked={77: [{'id': 10, 'name': 'MoMath', 'emoji': 'X'}]},
                      website_names={77: 'National Museum of Mathematics'})
        self.assertEqual(self._id('Online', m, 77), 10)


class TestMixedVenueFusionIsVenueShapeAware(unittest.TestCase):
    """A resolved row and an unresolved one fuse only when the unresolved string
    is NOT a rival venue (backlog 2026-09-07; measured over 2,271 crawl_results
    2026-09-09: rooms/placeholders were splitting into unmapped duplicates)."""

    REFS = {2969: ['New Jersey Performing Arts Center', 'NJPAC', '1 Center St'],
            7121: ['Bloomingdale Playground', None, 'W 105th St']}

    def _group(self, rows, refs=None):
        return group_event_occurrences(rows, 'https://example.org/events',
                                       location_refs=refs or self.REFS)

    def _row(self, loc, loc_id, date, url='https://example.org/e/1'):
        return {'name': 'Program', 'location': loc, 'location_id': loc_id,
                'url': url, 'start_date': date, 'start_time': '19:30',
                'end_date': '', 'end_time': ''}

    def test_unresolved_rival_venue_still_splits(self):
        events = self._group([self._row('NJPAC', 2969, '2026-10-24'),
                              self._row('Richardson Auditorium in Princeton', None, '2026-10-23')])
        self.assertEqual(len(events), 2)

    def test_room_of_the_resolved_venue_fuses(self):
        events = self._group([self._row('Bloomingdale Playground', 7121, '2026-09-10'),
                              self._row('Play Area', None, '2026-09-12')])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['location_id'], 7121)

    def test_per_date_url_does_not_keep_the_room_out(self):
        events = self._group([self._row('Bloomingdale Playground', 7121, '2026-09-10',
                                        'https://nyc.gov/e?id=1208976'),
                              self._row('Play Area', None, '2026-09-12',
                                        'https://nyc.gov/e?id=1209036')])
        self.assertEqual(len(events), 1)

    def test_extractor_placeholders_fuse(self):
        for ph in ('Venue not specified in page content',
                   'Unknown (venue index not provided)',
                   'Offsite- please see description', 'Via Zoom', 'In-Person',
                   'No Location', 'Brooklyn', 'Newark'):
            events = self._group([self._row('NJPAC', 2969, '2026-10-24'),
                                  self._row(ph, None, '2026-10-25')])
            self.assertEqual(len(events), 1, ph)

    def test_address_and_entrance_shapes_fuse(self):
        for st in ('Entrance\u2014Parkside & Ocean Avenues',
                   'Bella Abzug Park - between West 34th and West 35th Streets'):
            self.assertEqual(len(self._group([self._row('NJPAC', 2969, '2026-10-24'),
                                              self._row(st, None, '2026-10-25')])), 1, st)

    def test_saint_named_venue_is_not_an_address(self):
        events = self._group([self._row('Alice Tully Hall', 3356, '2026-10-24'),
                              self._row('St. Cecilia Music Center', None, '2026-10-25')],
                             refs={3356: ['Alice Tully Hall', None, '1941 Broadway']})
        self.assertEqual(len(events), 2)

    def test_neighbourhood_pin_vs_other_neighbourhood_splits(self):
        events = self._group([self._row('Tribeca', 9001, '2026-09-10'),
                              self._row('Flatiron District', None, '2026-09-17')],
                             refs={9001: ['Tribeca', None, None]})
        self.assertEqual(len(events), 2)


class TestWebsiteDefaultTags(unittest.TestCase):
    """website_tags reach every record of their site, whatever text it was read from."""

    _TAG_CONTEXT = ({}, {'freecomedy': {'Free'}}, set(), [])
    _COURSE = {'name': 'Smart Driver Course', 'description': 'Classroom course. Fee: $25.'}

    def _tags(self, hashtags, extra=('Library', 'Free'), **row):
        return processor.process_tags(
            dict(row, hashtags=hashtags), {}, extra_tags=list(extra),
            ancestor_map=self._TAG_CONTEXT[1], root_tags=set(), disambiguation_rules={})['tags']

    def _process(self, crawled_content):
        """Tags process_events inserts for one event of website 42."""
        import json
        from datetime import date, timedelta
        from unittest import mock
        event = dict(name='Chess Club', description='Weekly games for all levels.',
                     location='Main Library', hashtags=['Chess'], emoji='♟️',
                     url='https://example.org/e/1',
                     occurrences=[dict(start_date='2026-10-01', start_time='2pm')])
        cursor = mock.Mock(lastrowid=1, rowcount=0)
        cursor.fetchone.return_value = None
        cursor.fetchall.return_value = []
        today = date(2026, 9, 26)
        with patch.object(processor.db, 'get_extracted_content',
                          return_value=(json.dumps({'events': [event]}), 42)), \
                patch.object(processor.db, 'get_crawled_content', return_value=crawled_content), \
                patch.object(processor.db, 'update_crawl_result_processed'), \
                patch.object(processor.db, 'insert_crawl_event_occurrences'), \
                patch.object(processor, 'get_location_id', return_value={'id': 123}), \
                patch.object(processor, 'get_active_date_window',
                             return_value=(today, today + timedelta(days=90))):
            count = processor.process_events(
                cursor, mock.Mock(), 456, 'Main Library', '20260926', locations_map={},
                websites_map={42: ['Library', 'Free'], 43: ['Museum']},
                tag_context=self._TAG_CONTEXT)
        self.assertEqual(count, 1)
        return [tag for call in cursor.executemany.call_args_list
                if 'INSERT INTO crawl_event_tags' in call.args[0] for _, tag in call.args[1]]

    def _detail(self, data, listing_description='', event_name='Chess Club'):
        """Tags a detail crawl writes in place of the listing's."""
        class Cursor(_RecordingCursor):
            def executemany(self, sql, rows):
                self.statements.append((sql, rows))

            def fetchone(self):
                if self.statements[-1][0].startswith('SELECT description FROM crawl_events'):
                    return (listing_description,)
                return super().fetchone()

        cursor = Cursor()
        apply_crawled_details(cursor, _NoopConnection(), 123, dict(data, emoji=''),
                              self._TAG_CONTEXT, event_name=event_name,
                              default_tags=['Library', 'Free'])
        return [tag for sql, rows in cursor.statements
                if 'INSERT INTO crawl_event_tags' in sql for _, tag in rows]

    def test_map_is_keyed_by_website(self):
        from unittest.mock import Mock
        cursor = Mock()
        cursor.fetchall.return_value = [(7, 'Library'), (7, 'Free'), (9, 'Museum')]
        self.assertEqual(processor.build_websites_map(cursor),
                         {7: ['Library', 'Free'], 9: ['Museum']})

    def test_defaults_do_not_depend_on_a_url_line_in_the_crawl(self):
        for content in ('# Events\n\nChess Club', 'https://example.org/other?page=2\n\nChess Club', ''):
            tags = self._process(content)
            self.assertEqual(tags[:3], ['Library', 'Free', 'Chess'], repr(content))
            self.assertNotIn('Museum', tags)

    def test_defaults_survive_a_detail_crawl(self):
        tags = self._detail({'description': 'Weekly games.', 'hashtags': ['Chess']})
        self.assertEqual(tags[:3], ['Library', 'Free', 'Chess'])

    def test_priced_course_loses_the_default_free_only(self):
        self.assertEqual(self._tags(['Driving'], **self._COURSE), ['Library', 'Driving', 'Other'])
        # What the extractor read from the page stays, directly or through a child tag.
        self.assertIn('Free', self._tags(['Driving', 'Free'], **self._COURSE))
        self.assertIn('Free', self._tags(['FreeComedy'], **self._COURSE))

    def test_detail_crawl_checks_both_descriptions_for_a_price(self):
        self.assertNotIn('Free', self._detail({'description': 'Fee: $25.', 'hashtags': ['Driving']}))
        listing = 'Materials fee applies.'
        for data in ({'hashtags': ['Craft']}, {'description': 'Make a wreath.', 'hashtags': ['Craft']}):
            tags = self._detail(data, listing_description=listing)
            self.assertIn('Library', tags)
            self.assertNotIn('Free', tags)
            self.assertIn('Free', self._detail(dict(data, hashtags=['Craft', 'Free']),
                                               listing_description=listing))

    def test_price_wording(self):
        for text in ('Win a $20 gift card giveaway', 'Tickets $12.50', 'Friends of the Library Book Sale',
                     'Suggested donation at the door', 'Free with museum admission',
                     'Two-drink minimum', 'AARP Safe Driving', 'A non-refundable fee is due'):
            self.assertNotIn('Free', self._tags(['Talk'], name='Talk', description=text), text)
            self.assertNotIn('Free', self._tags(['Talk'], name=text), text)
        for text in ('', 'All materials provided.', 'How a $600 million stadium was built',
                     'The $97,000 question', 'Free tickets at the desk', 'No registration required',
                     'Learn to budget and avoid bank fees'):
            self.assertIn('Free', self._tags(['Talk'], name='Talk', description=text), text)
