"""fix1204 (2026-12-04): volunteer roles and online/in-person siblings in the merge.

1. NYRR w6094 lists one row per volunteer job, "<race> - Volunteers: <role>".
   From cr 147067 the containment tiers put roles on the bare race ("NYRR
   Midnight Run" took Bag Check, Post-Race Amenities, ... with their 10pm shift
   times) and the website fallback put Gridiron's Bag Check, Course Marshal and
   Fluid Station on its Ambassador row. `_volunteer_roles_differ` makes a role
   title unlike a title without a volunteer word and unlike another role.

2. NYPL South Beach's in-person "The Day Readers Book Club: Amity" (11:15am) and
   online "The Night Readers Book Club: Amity" (5pm) merged into 343769.
   `delivery_conflict` keeps a listing off a candidate whose sources are all of
   the other delivery when they share no slot; same-slot pairs (one session,
   two ways to attend) still merge.

3. "Symphony Superstars at Emanu-El Downtown" (mozartformunchkins) joined the
   PJ Library's "Emanu-El Downtown: Musical Candle Lighting with Tkiya" (347182):
   the core-title tier read the venue head inside the other title's "at <venue>"
   clause. `_head_only_as_venue_tail` hands such pairs to the word tiers.

Merge replays reuse the fake-cursor harness of test_bl96_hidden_head.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import merger
import test_bl96_hidden_head as harness

day = harness.day


class Replay(harness.Replay):
    """The BL96 harness plus listing tags/locations and candidate source rows.

    listings may carry 'tags' and 'location_name'; `delivery_sources` maps an
    event id to [(crawl_event id, name, location_name, description, [tags])].
    """

    def __init__(self, listings, events, delivery_sources=None, **kwargs):
        super().__init__(listings, events, **kwargs)
        self.delivery_sources = delivery_sources or {}

    def run(self):
        replay = self
        # Wrap the harness's execute side effect once it is installed.
        real_merge = merger.merge_crawl_events

        def merge(cursor, connection, **kwargs):
            inner = cursor.execute.side_effect

            def execute(query, params=None):
                if 'SELECT crawl_event_id, tag FROM crawl_event_tags' in query and \
                        'ORDER BY crawl_event_id, id' in query:
                    rows = [(l['id'], t) for l in replay.listings for t in l.get('tags', ())]
                    cursor.fetchall.return_value = rows
                    return
                if 'ce.location_name, ce.description' in query and 'FROM event_sources es' in query:
                    rows = [(s[0], s[1], s[2], s[3])
                            for s in replay.delivery_sources.get(params[0], ())]
                    cursor.fetchall.return_value = rows
                    return
                if 'SELECT crawl_event_id, tag FROM crawl_event_tags' in query:
                    wanted = set(params)
                    rows = [(s[0], t) for srcs in replay.delivery_sources.values()
                            for s in srcs if s[0] in wanted for t in s[4]]
                    cursor.fetchall.return_value = rows
                    return
                inner(query, params)
                if 'SELECT ce.id, ce.name' in query and 'FROM crawl_events ce' in query:
                    rows = cursor.fetchall.return_value
                    by_id = {l['id']: l for l in replay.listings}
                    cursor.fetchall.return_value = [
                        r[:5] + (by_id.get(r[0], {}).get('location_name', r[5]),) + r[6:]
                        for r in rows]

            cursor.execute.side_effect = execute
            return real_merge(cursor, connection, **kwargs)

        merger.merge_crawl_events = merge
        try:
            # The tag vote reads source history this harness does not model.
            with harness.patch.object(merger, 'compute_voted_tags', return_value=[]):
                return super().run()
        finally:
            merger.merge_crawl_events = real_merge


def row(eid, name, slots, urls=()):
    return {'id': eid, 'name': name, 'suppressed': False, 'archived': False,
            'slots': list(slots), 'urls': list(urls)}


def listing(ce_id, name, page, occurrences, **extra):
    return dict({'id': ce_id, 'name': name, 'url': f'https://example.org/events/{page}',
                 'occurrences': list(occurrences)}, **extra)


RACE = 'NYRR Midnight Run'
ROLE = 'NYRR Midnight Run - Volunteers: Bag Check'
GRID = 'NYRR Gridiron 4M Presented by The FLAG Art Foundation - Volunteers: '


class VolunteerRoleNameTests(unittest.TestCase):

    def test_role_differs_from_its_race_and_other_roles(self):
        for a, b in [
            (ROLE, RACE),
            ('NYRR Fred Lebow Half Marathon - Volunteers: Bag Check', 'NYRR Fred Lebow Half'),
            ('NYRR BK 5K - Volunteers: Ambassador', 'Nyrr BK 5K'),
            (GRID + 'Bag Check', GRID + 'Ambassador'),
            ('NYRR Midnight Run - Volunteers: Course Marshal South',
             'NYRR Midnight Run - Volunteers: Course Marshal North'),
            (GRID + 'Course Marshal', GRID + 'Course Marshal North'),
            ('Teen Volunteer: Art Buddies', 'Teen Volunteer: Teen Buddy Training'),
            ('Teen Volunteer: Art Buddies', 'Art Buddies'),
            ('NYRR Open Run Volunteers — Astoria Park', 'NYRR Open Run: Astoria Park'),
        ]:
            with self.subTest(a=a, b=b):
                self.assertTrue(merger.is_false_positive(a, b))
                self.assertTrue(merger.is_false_positive(b, a))
                self.assertFalse(merger.are_names_similar(a, b))

    def test_same_role_and_role_less_volunteer_titles_still_match(self):
        for a, b in [
            (ROLE, ROLE),
            (ROLE, 'NYRR Midnight Run – Volunteer: Bag check'),
            ('X 10K - Volunteers: Leaders in Training (NO +1)', 'X 10K - Volunteers: Leaders in Training'),
            ('Sachem Teen Volunteers : Patio Planners - Night Market Decor',
             'Sachem Teen Volunteers: Patio Planners'),
            ('Winterfest Volunteers - Dix Hills', 'Winterfest Volunteers'),
            ('Volunteer Day: Leaf No Trace', 'Leaf No Trace'),
            ('Gleaning Project, Erev Christmas - Volunteers Needed!', 'Gleaning Project, Erev Christmas'),
        ]:
            with self.subTest(a=a, b=b):
                self.assertFalse(merger._volunteer_roles_differ(a, b))
                self.assertTrue(merger.are_names_similar(a, b))

    def test_role_parse(self):
        self.assertEqual(merger.volunteer_role(ROLE), 'bag check')
        self.assertEqual(merger.volunteer_role(GRID + 'Medical Volunteers (Must be licensed)'),
                         'medical volunteers')
        self.assertIsNone(merger.volunteer_role('Winterfest Volunteers'))
        self.assertIsNone(merger.volunteer_role(RACE))


class VolunteerRoleMergeTests(unittest.TestCase):

    def test_role_does_not_join_the_bare_race(self):
        race = row(321580, RACE, [(27, '11:59pm')])
        links, _ = Replay([listing(1, ROLE, 'midnight-run-volunteers', [(27, '10pm')])],
                          [race]).run()
        self.assertEqual(links, {1: f'NEW:{ROLE}'})

    def test_role_joins_its_own_row_not_the_race(self):
        race = row(321580, RACE, [(27, '11:59pm')])
        role = row(321578, ROLE, [(27, '10pm')])
        links, _ = Replay([listing(1, ROLE, 'midnight-run-volunteers', [(27, '10pm')])],
                          [race, role]).run()
        self.assertEqual(links, {1: 321578})

    def test_role_does_not_join_a_sibling_role(self):
        ambassador = row(322092, GRID + 'Ambassador', [(65, '7am')])
        links, _ = Replay([listing(1, GRID + 'Bag Check', 'gridiron-volunteers', [(65, '7am')])],
                          [ambassador]).run()
        self.assertEqual(links, {1: f'NEW:{GRID}Bag Check'})

    def test_race_listing_still_joins_the_race(self):
        race = row(321580, RACE, [(27, '11:59pm')])
        links, _ = Replay([listing(1, RACE, 'midnight-run', [(27, '11:59pm')])], [race]).run()
        self.assertEqual(links, {1: 321580})


DAY = 'The Day Readers Book Club: Amity by Nathan Harris'
NIGHT = 'The Night Readers Book Club: Amity by Nathan Harris'
IN_PERSON_SOURCE = (701, DAY, 'South Beach Library',
                    "Join staff for an in-person discussion of 'Amity'.", ['Book Club'])


class DeliveryUnitTests(unittest.TestCase):

    def test_listing_delivery(self):
        d = merger.listing_delivery
        self.assertEqual(d(NIGHT, 'South Beach Library', 'an online discussion', ['Virtual']),
                         'online')
        self.assertEqual(d(DAY, 'South Beach Library', 'an in-person discussion', []),
                         'in person')
        self.assertEqual(d('What Is A Doula? - Online', 'Online', '', []), 'online')
        self.assertEqual(d('[in-person] What is a Doula?', 'Clinic', '', ['Virtual']),
                         'in person')
        self.assertEqual(d('*Online: Intro to Google Sheets', 'Library', '', []), 'online')
        self.assertEqual(d('Chair Yoga', 'Zoom', '', []), 'online')
        self.assertIsNone(d('Yoga', 'Studio', 'Join us in person or on Zoom', ['Virtual']))
        self.assertIsNone(d('Book Club (Hybrid)', 'Library', '', []))
        # "Virtual Reality" names a subject, not an attendance label.
        self.assertEqual(d('Virtual Reality Lab', 'Library', '', ['Technology']), 'in person')

    def test_conflict_needs_one_other_delivery_and_no_shared_slot(self):
        c = merger.delivery_conflict
        online, early = {('2027-02-24', '5pm')}, {('2027-02-24', '11:15am')}
        self.assertTrue(c('online', {'in person'}, online, early))
        self.assertFalse(c('online', {'in person'}, online, online))            # same session
        self.assertFalse(c('online', {'in person'}, online, {('2027-02-24', '')}))  # untimed
        self.assertFalse(c('online', {'online'}, online, early))
        self.assertFalse(c('online', {'in person', 'online'}, online, early))   # already both
        self.assertFalse(c('online', {None}, online, early))                    # hybrid row
        self.assertFalse(c('online', set(), online, early))                     # no sources
        self.assertFalse(c(None, {'in person'}, online, early))


class DeliveryMergeTests(unittest.TestCase):

    def test_online_night_club_does_not_join_in_person_day_club(self):
        day_row = row(343769, DAY, [(82, '11:15am')])
        night = listing(1, NIGHT, 'night-readers', [(82, '5pm')], tags=['Virtual', 'Book Club'])
        links, out = Replay([night], [day_row],
                            delivery_sources={343769: [IN_PERSON_SOURCE]}).run()
        self.assertEqual(links, {1: f'NEW:{NIGHT}'})
        self.assertIn('Delivery veto', out)

    def test_same_slot_online_listing_joins_the_in_person_row(self):
        name = 'JM Journeys: Sacred Splendor'
        tour = row(282199, name, [(5, '2pm')])
        virtual = listing(1, 'Virtual JM Journeys: Sacred Splendor', 'virtual-jm', [(5, '2pm')],
                          tags=['Virtual', 'Tour'])
        links, out = Replay([virtual], [tour], delivery_sources={
            282199: [(702, name, 'The Jewish Museum', 'A gallery tour.', ['Tour'])]}).run()
        self.assertEqual(links, {1: 282199})
        self.assertNotIn('Delivery veto', out)

    def test_same_delivery_at_another_time_still_merges(self):
        day_row = row(343769, DAY, [(82, '11:15am')])
        again = listing(1, DAY, 'day-readers', [(82, '11:30am')], tags=['Book Club'])
        links, out = Replay([again], [day_row],
                            delivery_sources={343769: [IN_PERSON_SOURCE]}).run()
        self.assertEqual(links, {1: 343769})
        self.assertNotIn('Delivery veto', out)


class VenueTailTests(unittest.TestCase):

    def test_shared_venue_is_not_a_shared_program(self):
        self.assertFalse(merger.are_names_similar(
            'Symphony Superstars at Emanu-El Downtown',
            'Emanu-El Downtown: Musical Candle Lighting with Tkiya'))

    def test_same_program_with_venue_prefix_or_suffix_still_matches(self):
        tkiya = 'Emanu-El Downtown: Musical Candle Lighting with Tkiya'
        for other in ('Musical Candle Lighting with Tkiya',
                      'Musical Candle Lighting with Tkiya at Emanu-El Downtown',
                      'Hanukkah Candle Lighting at Emanu-El Downtown'):
            with self.subTest(other=other):
                self.assertTrue(merger.are_names_similar(other, tkiya))
        self.assertTrue(merger.are_names_similar(
            'Hanukkah Party at Brooklyn Museum', 'Brooklyn Museum: First Saturday Hanukkah Party'))
        self.assertTrue(merger.are_names_similar('The Monsters', 'The Monsters: a Sibling Love Story'))


if __name__ == '__main__':
    unittest.main()
