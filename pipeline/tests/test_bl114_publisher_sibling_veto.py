"""BL114 (a), BL25 (a)/(f), BL122 (a): merger guards added 2026-12-04.

1. `_sibling_listing_veto` reads a third name shape, P: a similar pair whose
   titles differ by a word, refused when the same pass lists the candidate
   under its own title, no slot is shared, and the incoming publisher's
   permalinks are disjoint. U is read for the incoming listing's publisher,
   not the candidate's owner (18002 is a GrowNYC row holding Prospect Park's
   greenmarket pages).
2. The sub-event kind is also read past a presenter head ("Park Avenue Chamber
   Symphony: Beethoven (Family Concert)" vs w2175's bare "Beethoven").
3. `same_capture_venue_conflict`: one capture lists one title at two pages,
   two venues and different dates (Trivia AD, Gilmore Girls Trivia).
4. `_match_by_page_in_area`: same page + exact title + shared slot across a
   big park's grain (NYRR roles at Central Park vs Naumburg Bandshell).
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import merger
from location_containment import LocationContainment

PP = 171      # Prospect Park Alliance, publisher of the incoming listings
GROWNYC = 386
MENORAH = 'Grand Army Plaza Menorah Lighting'
MENORAH_URL = 'prospectpark.org/event/grand-army-plaza-menorah-lighting-3/2026-12-04'
GREENMARKET = 'Grand Army Plaza Greenmarket'
GM_SIBLING = 'Greenmarket at Grand Army Plaza'
GM_URLS = {f'prospectpark.org/event/greenmarket-at-grand-army-plaza-2/2026-11-{d}' for d in (14, 28)}
GROWNYC_URL = 'grownyc.org/locations/grand-army-plaza-greenmarket'


def veto(name, url_key, website_id, slots, candidate, cand_slots, roster, event_url_keys,
         capture_claims=(), publisher_keys=None, listing=(), counts=None,
         incoming_run=False, candidate_run=False):
    return merger._sibling_listing_veto(
        name, url_key, website_id, slots, 1, candidate, cand_slots, roster,
        set(listing), counts or {}, event_url_keys,
        capture_claims=capture_claims, publisher_keys=publisher_keys,
        incoming_run=incoming_run, candidate_run=candidate_run)


class TestPlainSimilarShape(unittest.TestCase):
    """BL114 (a): the plain similar-name tier now runs T + U + strict S."""

    MENORAH_SLOTS = {('2026-12-04', '3:30pm'), ('2026-12-05', '7:15pm')}
    GM_SLOTS = {('2026-12-05', '8am'), ('2026-12-12', '8am')}

    def _greenmarket(self, **overrides):
        kwargs = dict(
            name=MENORAH, url_key=MENORAH_URL, website_id=PP, slots=self.MENORAH_SLOTS,
            candidate={'id': 18002, 'name': GREENMARKET, 'website_id': GROWNYC},
            cand_slots=self.GM_SLOTS,
            roster=[(1, MENORAH), (2, GM_SIBLING)],
            event_url_keys={18002: GM_URLS | {GROWNYC_URL}},
            publisher_keys=lambda event_id: set(GM_URLS))
        kwargs.update(overrides)
        return veto(**kwargs)

    def test_names_are_similar_but_neither_containment_nor_kind(self):
        self.assertTrue(merger.are_names_similar(MENORAH, GREENMARKET))
        self.assertFalse(merger._is_containment_match(MENORAH, GREENMARKET))
        self.assertIsNone(merger._kind_extension_on_core(MENORAH, GREENMARKET))

    def test_menorah_lighting_skips_the_greenmarket_of_another_owner(self):
        self.assertTrue(self._greenmarket())

    def test_owner_rule_alone_would_not_have_fired(self):
        # Without the publisher's permalinks the candidate (a GrowNYC row) has
        # nothing of w171's to compare: U fails, as it did on 12-03.
        self.assertFalse(self._greenmarket(publisher_keys=lambda event_id: set()))

    def test_shared_slot_keeps_the_match(self):
        self.assertFalse(self._greenmarket(slots=self.MENORAH_SLOTS | {('2026-12-05', '8am')}))

    def test_needs_the_candidate_title_in_the_same_pass(self):
        self.assertFalse(self._greenmarket(roster=[(1, MENORAH), (3, 'Holiday Lights Walk')]))

    def test_a_sibling_with_the_incoming_title_is_no_witness(self):
        # Two cards of one series under one title name nothing else.
        self.assertFalse(self._greenmarket(roster=[(1, MENORAH), (3, MENORAH)]))

    def test_incoming_page_already_on_the_candidate_keeps_it(self):
        self.assertFalse(self._greenmarket(
            event_url_keys={18002: GM_URLS | {GROWNYC_URL, MENORAH_URL}}))

    def test_a_stale_source_link_does_not_withdraw_the_difference(self):
        # A source once merged onto the row (event_urls no longer hold its
        # page) is history, not a claim on the page (Whitney 119705).
        self.assertTrue(self._greenmarket(
            publisher_keys=lambda event_id: GM_URLS | {MENORAH_URL}))

    def test_capture_claims_count_as_publisher_permalinks(self):
        claims = [(2, GM_SIBLING, 'prospectpark.org/event/greenmarket-at-grand-army-plaza-2/2026-12-05')]
        self.assertTrue(self._greenmarket(publisher_keys=lambda event_id: set(),
                                          capture_claims=claims))

    def test_listing_url_is_no_permalink(self):
        self.assertFalse(self._greenmarket(listing=[(PP, MENORAH_URL)]))

    def _telenovela(self, incoming_run):
        karaoke = 'Telenovela Karaoke Night Hosted by Mistress Wanda'
        return veto(
            'Telenovela', 'as-coa.org/exhibitions/telenovela', 1077,
            {('2026-09-09', '')},
            {'id': 305051, 'name': karaoke, 'website_id': 1077},
            {('2027-01-22', '6pm')},
            [(1, 'Telenovela'), (2, karaoke)],
            {305051: {'as-coa.org/events/telenovela-karaoke-night-hosted-mistress-wanda'}},
            incoming_run=incoming_run)

    def test_telenovela_exhibition_skips_the_karaoke_night(self):
        self.assertTrue(self._telenovela(incoming_run=True))

    def test_bare_head_needs_a_run_against_a_single_occasion(self):
        # "Telenovela" opens the karaoke title: without the run/occasion
        # difference it is the fuller-title shape and stays a match.
        self.assertFalse(self._telenovela(incoming_run=False))

    def test_timed_tour_reaching_a_row_with_a_span_stays(self):
        # Whitney cr 150082: the tour row once absorbed a span; the incoming
        # tour is timed, so the run/occasion gate does not open P.
        tour = 'Exhibition Tour: “Untitled” (America)'
        self.assertFalse(veto(
            tour + ' (Free Second Sundays)', 'whitney.org/events/untitled-america-exb-tour-fss',
            134, {('2026-12-13', '12pm')},
            {'id': 122376, 'name': tour, 'website_id': 134}, {('2026-12-12', '3pm')},
            [(1, tour + ' (Free Second Sundays)'), (2, tour)],
            {122376: {'whitney.org/events/untitled-america-exh-tour-2026'}},
            incoming_run=False, candidate_run=True))

    def test_second_session_under_the_bare_head_stays(self):
        # BL88 w6058: the bare card is the 11:45am session of the titled program.
        titled = 'Drama with your Mama: Broadway Babies'
        self.assertFalse(veto(
            'Drama With Your Mama', 'library.example/event?id=372152', 6058,
            {('2026-12-03', '11:45am')},
            {'id': 300618, 'name': titled, 'website_id': 6058},
            {('2026-12-03', '10:30am')},
            [(1, titled), (2, 'Drama With Your Mama')],
            {300618: {'library.example/event?id=372151'}}))

    def test_krasner_exhibition_skips_the_school_break_program(self):
        program = 'School Break Program—Krasner and Pollock'
        self.assertTrue(veto(
            'Krasner and Pollock: Past Continuous',
            'metmuseum.org/exhibitions/krasner-and-pollock-past-continuous', 114,
            {('2026-12-02', '')},
            {'id': 337977, 'name': program, 'website_id': 114},
            {('2026-12-29', '1pm')},
            [(1, 'Krasner and Pollock: Past Continuous'), (2, program)],
            {337977: {'engage.metmuseum.org/events/school-break-program-krasner-and-pollock'}}))

    def test_respelled_title_is_not_a_distinct_listing(self):
        self.assertFalse(merger._distinct_listing_titles('Story Time', 'Storytime'))
        self.assertFalse(merger._distinct_listing_titles("Women's Circle", 'Womens Circle'))
        self.assertFalse(veto(
            'Story Time', 'lib.org/event/2', 9, {('2026-12-12', '10am')},
            {'id': 5, 'name': 'Storytime', 'website_id': 9}, {('2026-12-05', '10am')},
            [(1, 'Story Time'), (2, 'Storytime')], {5: {'lib.org/event/1'}}))

    def test_rees_information_sessions_no_longer_match(self):
        # BL114's other 11-25 case: the names alone stopped matching.
        self.assertFalse(merger.are_names_similar(
            'HSE/GED Information Session', 'Virtual REES Information Session'))


class TestKindPastPresenterHead(unittest.TestCase):
    """BL25 (a): w2175's bare "Beethoven" vs w2263's family-concert row."""

    FAMILY = 'Park Avenue Chamber Symphony: Beethoven (Family Concert)'
    FAMILY_KEY = 'chambersymphony.com/events-calendar/2027/2/6/beethoven-family-concert'
    EVENING_KEY = 'chambersymphony.com/events-calendar/2027/2/6/beethoven-family-concert-sde3r'

    def _veto(self, **overrides):
        kwargs = dict(
            name='Beethoven', url_key=self.EVENING_KEY, website_id=2175,
            slots={('2027-02-06', '5pm')},
            candidate={'id': 333919, 'name': self.FAMILY, 'website_id': 2263},
            cand_slots={('2027-02-06', '2pm')},
            roster=[(1, 'Beethoven'), (2, 'Beethoven (Family Concert)')],
            event_url_keys={333919: {'mmc.band/calendar-details?recordid=recicjftmzsjnge1c'}},
            capture_claims=[(2, 'Beethoven (Family Concert)', self.FAMILY_KEY)],
            publisher_keys=lambda event_id: set())
        kwargs.update(overrides)
        return veto(**kwargs)

    def test_kind_is_read_past_the_presenter_head(self):
        self.assertIsNone(merger._subevent_kind_extension('Beethoven', self.FAMILY))
        self.assertEqual(merger._kind_extension_on_core('Beethoven', self.FAMILY),
                         'family concert')

    def test_a_head_holding_the_kind_is_not_dropped(self):
        self.assertEqual(merger._kind_extension_on_core(
            'LIC Morphology', 'Opening Reception: LIC Morphology'), 'opening reception')
        self.assertIsNone(merger._kind_extension_on_core(
            'Opening Reception: LIC Morphology', 'Closing Reception: LIC Morphology'))

    def test_evening_concert_skips_the_family_row_after_its_sibling_claimed_it(self):
        self.assertTrue(self._veto())

    def test_evening_concert_skips_the_family_row_in_either_order(self):
        # No claim yet: S reads the sibling titled like the row's core title.
        self.assertTrue(self._veto(capture_claims=()))

    def test_shared_slot_keeps_one_concert(self):
        self.assertFalse(self._veto(slots={('2027-02-06', '2pm')}))

    def test_no_witness_no_veto(self):
        self.assertFalse(self._veto(capture_claims=(), roster=[(1, 'Beethoven')]))


class TestSameCaptureVenueConflict(unittest.TestCase):
    """BL25 (f): Trivia AD w6526, cr 147900."""

    E1 = 'eventbrite.com/e/gilmore-girls-trivia-tickets-2002979290978'
    E2 = 'eventbrite.com/e/gilmore-girls-trivia-tickets-2004712438870'
    SLATTERYS = {('2026-12-07', '7pm'), ('2027-01-12', '7pm')}

    def _conflict(self, **overrides):
        kwargs = dict(
            name='Gilmore Girls Trivia', url_key=self.E2, website_id=6526,
            incoming_slots={('2026-11-30', '7pm')},
            siblings=[(10, 'Gilmore Girls Trivia', self.E1)],
            listing_url_keys=set(), url_key_name_counts={},
            sibling_slots=lambda sid: self.SLATTERYS,
            sibling_at_event_venue=lambda sid: True,
            incoming_elsewhere=True)
        kwargs.update(overrides)
        name = kwargs.pop('name')
        url_key = kwargs.pop('url_key')
        website_id = kwargs.pop('website_id')
        slots = kwargs.pop('incoming_slots')
        siblings = kwargs.pop('siblings')
        return merger.same_capture_venue_conflict(
            name, url_key, website_id, slots, siblings,
            kwargs.pop('listing_url_keys'), kwargs.pop('url_key_name_counts'), **kwargs)

    def test_lovesick_listing_skips_the_slatterys_row(self):
        self.assertEqual(self._conflict(), 'Gilmore Girls Trivia')

    def test_same_place_is_no_conflict(self):
        self.assertIsNone(self._conflict(incoming_elsewhere=False))

    def test_shared_slot_is_one_occurrence_printed_twice(self):
        self.assertIsNone(self._conflict(incoming_slots={('2026-12-07', '7pm')}))

    def test_same_page_is_no_conflict(self):
        self.assertIsNone(self._conflict(url_key=self.E1))

    def test_sibling_elsewhere_reserves_nothing(self):
        self.assertIsNone(self._conflict(sibling_at_event_venue=lambda sid: False))

    def test_listing_page_is_no_witness(self):
        self.assertIsNone(self._conflict(listing_url_keys={(6526, self.E1)}))


class TestPaintingMedium(unittest.TestCase):
    """BL25 (e): w6356's oil / watercolor / acrylic beginner classes."""

    OIL = 'Beginners Oil Painting Class (in-Person/ W. 72 Nyc Art Studio)'
    WATER = 'Beginners Watercolor Painting Class (in-Person/ W. 72 Nyc Art Studio)'
    ACRYLIC = 'Acrylic Painting Class for Total Beginners (in-Person/ W. 72 Nyc Art Studio)'

    def test_media_differ(self):
        for a, b in ((self.OIL, self.WATER), (self.WATER, self.ACRYLIC), (self.OIL, self.ACRYLIC)):
            with self.subTest(a=a, b=b):
                self.assertTrue(merger._painting_media_differ(a, b))
                self.assertTrue(merger.is_false_positive(a, b))
                self.assertFalse(merger.are_names_similar(a, b))
                self.assertFalse(merger.same_capture_names_related(a, b))

    def test_fuller_or_medium_less_titles_still_match(self):
        self.assertFalse(merger._painting_media_differ('Oil & Acrylic Painting', 'Oil Painting'))
        self.assertFalse(merger._painting_media_differ('Paint and Sip', 'Watercolor Paint and Sip'))
        self.assertTrue(merger.are_names_similar('Paint and Sip', 'Watercolor Paint and Sip'))

    def test_medium_needs_an_art_making_title(self):
        self.assertFalse(merger._painting_media_differ('Olive Oil Tasting', 'Watercolor Tasting'))

    def test_oil_pastel_is_its_own_medium(self):
        self.assertTrue(merger._painting_media_differ('Oil Pastel Workshop', 'Oil Painting Workshop'))


def _containment():
    locations = [
        (192, 'Central Park', 'Central Park, New York, NY, USA', 40.782550, -73.965580, 1),
        (1536, 'Naumburg Bandshell', 'Terrace Dr. Near, W 72nd St, New York, NY 10019, USA',
         40.772680, -73.971030, 0),
        (8916, 'North Meadow, Central Park', 'North Meadow, 102nd St Crossing, New York, NY 10029',
         40.792136, -73.958285, 0),
        (7977, 'The Ritz-Carlton New York, Central Park', '50 Central Park S, New York, NY 10019',
         40.765000, -73.976000, 0),
        (4211, "Slattery's Midtown Pub", '8 E 36th St, New York, NY 10016, USA',
         40.749000, -73.982000, 0),
        (493, 'Lincoln Center for the Performing Arts', '10 Lincoln Center Plaza',
         40.772500, -73.983600, 0),
        (9001, 'Hall at Lincoln Center', '1 Far Away St', 40.790000, -73.983600, 0),
    ]
    aliases = [(1536, 'Naumberg Bandshell, Central Park')]
    return LocationContainment(locations, aliases)


class TestVenueLabels(unittest.TestCase):
    def test_online_labels_name_no_venue(self):
        for label in ('Virtual via Discord', 'Online (Zoom)', 'Livestream', 'Google Meet'):
            with self.subTest(label=label):
                self.assertTrue(merger._ONLINE_VENUE_LABEL_RE.search(
                    merger.normalize_name_for_dedup(label)))
        self.assertIsNone(merger._ONLINE_VENUE_LABEL_RE.search('lovesick'))


class TestNamesPlace(unittest.TestCase):
    def test_labels(self):
        lc = _containment()
        self.assertTrue(lc.names_place(4211, "Slattery's"))
        self.assertTrue(lc.names_place(4211, "Slattery's Midtown Pub"))
        self.assertTrue(lc.names_place(4211, '8 E 36th St'))
        self.assertTrue(lc.names_place(4211, ''))
        self.assertFalse(lc.names_place(4211, 'Lovesick'))


class TestAreaPageTier(unittest.TestCase):
    """BL122 (a): NYRR Manhattan 10K roles, 2026-12-04."""

    NAME = 'NYRR Manhattan 10K - Volunteers: Ambassador'
    URL = 'https://www.nyrr.org/races-and-events/2027/nyrr-manhattan-10k-volunteers'
    SLOT = ('2027-01-24', '7am')

    def _index(self, loc=1536, name=None, slots=None, suppressed=False, event_id=321599):
        key = merger.normalize_url_for_identity(self.URL)
        return {(6094, key): [{'id': event_id, 'name': name or self.NAME, 'location_id': loc,
                               'slots': slots or {self.SLOT}, 'suppressed': suppressed}]}

    def _match(self, index=None, location_id=192, listing=(), name=None, slots=None):
        return merger._match_by_page_in_area(
            name or self.NAME, self.URL, 6094, location_id, slots or {self.SLOT},
            index if index is not None else self._index(), set(listing), _containment())

    def test_gate_and_wide_gate(self):
        lc = _containment()
        self.assertFalse(lc.contains(192, 1536))   # 1.19 km, past the campus gate
        self.assertTrue(lc.contains_wide(192, 1536))
        self.assertTrue(lc.contains_wide(192, 8916))
        self.assertFalse(lc.contains_wide(493, 9001))  # not a generic area row

    def test_park_listing_joins_the_bandshell_row(self):
        self.assertEqual(self._match(), 321599)

    def test_either_grain_direction(self):
        self.assertEqual(self._match(index=self._index(loc=192), location_id=8916), 321599)

    def test_needs_exact_title(self):
        self.assertIsNone(self._match(name='NYRR Manhattan 10K - Volunteers: Bag Check'))

    def test_needs_a_shared_slot(self):
        self.assertIsNone(self._match(slots={('2027-01-25', '7am')}))

    def test_not_on_a_crawl_url(self):
        key = merger.normalize_url_for_identity(self.URL)
        self.assertIsNone(self._match(listing=[(6094, key)]))

    def test_unrelated_venue_never_joins(self):
        self.assertIsNone(self._match(index=self._index(loc=4211)))

    def test_wide_gate_is_no_containment_signal_on_its_own(self):
        # A hotel named after the park passes the wide gate, which is why only
        # this tier (same page + exact title + shared slot) reads it.
        lc = _containment()
        self.assertTrue(lc.contains_wide(192, 7977))
        self.assertFalse(lc.contains(192, 7977))
        self.assertFalse(merger.same_place(192, 7977, lc))

    def test_visible_row_wins(self):
        key = merger.normalize_url_for_identity(self.URL)
        index = {(6094, key): self._index(suppressed=True, event_id=1)[(6094, key)]
                 + self._index(event_id=2)[(6094, key)]}
        self.assertEqual(self._match(index=index), 2)



class TestPublisherHeldUrl(unittest.TestCase):
    """BL114 follow-up: the 12-04 verify crawl minted 347520 for Prospect Park's
    menorah listing although NYC Tourism's 273578 held its page and slots."""

    NAME = 'Grand Army Plaza Menorah Lighting'
    URL = 'https://www.prospectpark.org/event/grand-army-plaza-menorah-lighting-3/2026-12-04/'
    SLOTS = {('2026-12-04', '3:30pm'), ('2026-12-05', '7:15pm')}
    COORDS = {357: (40.6741, -73.9701), 683: (40.6730, -73.9700), 5400: (40.8713, -73.4257)}

    def _key(self):
        return merger.normalize_url_for_identity(self.URL)

    def _entry(self, event_id=273578, website_id=3524, loc=357, slots=None, suppressed=False,
               name='Lighting Hanukkah Menorahs'):
        return {'id': event_id, 'name': name, 'location_id': loc,
                'slots': slots if slots is not None else set(self.SLOTS),
                'suppressed': suppressed, 'website_id': website_id}

    def _match(self, entries=None, titles=None, website_id=171, location_id=357,
               slots=None, listing=(), name=None):
        key = self._key()
        index = {key: entries if entries is not None else [self._entry()]}
        titles = titles if titles is not None else {
            273578: {key: {merger.normalize_name_for_dedup(self.NAME)}}}
        return merger._match_by_publisher_held_url(
            name or self.NAME, self.URL, website_id, location_id,
            slots if slots is not None else {('2026-12-04', '3:30pm')},
            index, set(listing), self.COORDS, lambda eid: titles.get(eid, {}))

    def test_joins_the_foreign_row_holding_the_page(self):
        self.assertEqual(self._match(), 273578)

    def test_needs_the_publishers_own_title_there(self):
        self.assertIsNone(self._match(titles={273578: {self._key(): {'lighting hanukkah menorahs'}}}))
        self.assertIsNone(self._match(titles={}))

    def test_title_from_another_page_does_not_count(self):
        other = merger.normalize_url_for_identity(self.URL.replace('menorah-lighting', 'greenmarket'))
        self.assertIsNone(self._match(titles={273578: {other: {
            merger.normalize_name_for_dedup(self.NAME)}}}))

    def test_needs_a_shared_slot(self):
        self.assertIsNone(self._match(slots={('2026-12-12', '6pm')}))

    def test_far_venue_refused(self):
        self.assertIsNone(self._match(location_id=5400))

    def test_own_rows_are_the_url_tiers(self):
        self.assertIsNone(self._match(entries=[self._entry(website_id=171)]))

    def test_not_on_a_crawl_url(self):
        self.assertIsNone(self._match(listing=[(171, self._key())]))

    def test_greenmarket_without_the_page_never_qualifies(self):
        # 18002 holds greenmarket pages, not the menorah page: not in the index.
        self.assertIsNone(self._match(entries=[]))

    def test_two_visible_holders_is_ambiguous(self):
        key = self._key()
        title = {key: {merger.normalize_name_for_dedup(self.NAME)}}
        entries = [self._entry(), self._entry(event_id=18002, website_id=386, loc=683)]
        self.assertIsNone(self._match(entries=entries, titles={273578: title, 18002: title}))

    def test_visible_beats_suppressed(self):
        key = self._key()
        title = {key: {merger.normalize_name_for_dedup(self.NAME)}}
        entries = [self._entry(), self._entry(event_id=226000, suppressed=True)]
        self.assertEqual(self._match(entries=entries, titles={273578: title, 226000: title}),
                         273578)

    def test_page_with_many_titles_refused(self):
        key = self._key()
        many = {f'title {i}' for i in range(merger.URL_IDENTITY_MAX_DISTINCT_NAMES)}
        many.add(merger.normalize_name_for_dedup(self.NAME))
        self.assertIsNone(self._match(titles={273578: {key: many}}))


class TestLocationBridgeHolds(unittest.TestCase):
    """Huntington Financial Roundtable: 226771 (main library l5400) merged into
    283342 (Station branch l10052) under location_bridge_v1 on 10-31."""

    BRIDGES = {226771: {(5400, 10052): ({4080}, {'huntington financial roundtable'})}}
    SURVIVORS = {226771: 283342}

    def holds(self, event_id=283342, loc=5400, event_loc=10052, website_id=4080,
              name='Huntington Financial Roundtable'):
        return merger.location_bridge_holds(event_id, loc, event_loc, website_id, name,
                                            self.SURVIVORS, self.BRIDGES)

    def test_bridged_publisher(self):
        self.assertTrue(self.holds())

    def test_bridged_title_from_another_publisher(self):
        self.assertTrue(self.holds(website_id=9999))

    def test_other_title_other_publisher(self):
        self.assertFalse(self.holds(website_id=9999, name='Toddler Soccer'))

    def test_other_venue_pair(self):
        self.assertFalse(self.holds(loc=10052, event_loc=5400))
        self.assertFalse(self.holds(loc=5401))

    def test_other_survivor(self):
        self.assertFalse(self.holds(event_id=283343))

    def test_unknown_venue(self):
        self.assertFalse(self.holds(loc=None))

if __name__ == '__main__':
    unittest.main()
