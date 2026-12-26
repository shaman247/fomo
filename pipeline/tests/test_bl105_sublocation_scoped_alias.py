#!/usr/bin/env python
"""BL105: a website-scoped alias that equals the SUBLOCATION routes the listing.

Park Avenue Synagogue (w6202) writes location_name "Park Avenue Synagogue"
with sublocation "89th Street" for programs in its Eli M. Black Lifelong
Learning Center (13050, 11 E 89th St). w6202 curates the alias "89th Street" ->
13050, but no search key was the bare sublocation, so every such listing landed
on the sanctuary row 12595 (events 332982 / 332990 needed venue overrides).

Step 1c routes to the alias target when the location_name exactly names one of
the website's own linked venues, the sublocation is not a delivery label, and
the target sits within 400 m of the parent or is named/addressed as its child.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import processor


class _StubCursor:
    """Feeds build_locations_map a fixed corpus instead of the live DB."""

    def __init__(self, locations, alternates, website_locations):
        self._locations = [(*row, None, 0) for row in locations]
        self._alternates = [(*row, 1) for row in alternates]
        self._website_locations = website_locations
        self._rows = []

    def execute(self, sql, *args):
        if 'FROM locations' in sql and 'website_locations' not in sql:
            self._rows = self._locations
        elif 'FROM location_alternate_names' in sql:
            self._rows = self._alternates
        elif 'website_locations' in sql:
            self._rows = self._website_locations
        elif 'roving_organizer' in sql:
            self._rows = []
        elif 'FROM websites' in sql:
            self._rows = []
        elif 'FROM event_venue_overrides' in sql:
            self._rows = []
        else:  # pragma: no cover - build_locations_map grew a new query
            raise AssertionError('unexpected query: %s' % sql)

    def fetchall(self):
        return self._rows


# id, name, short_name, address, lat, lng, emoji (coordinates as stored)
_LOCATIONS = [
    (12595, 'Park Avenue Synagogue', None,
     '50 E 87th St, New York, NY 10128', 40.781304, -73.958278, '🕍'),
    (13050, 'Eli M. Black Lifelong Learning Center', 'Eli M. Black Center',
     '11 E 89th St, New York, NY 10128, USA', 40.783179, -73.958013, '📚'),
    # A venue the site merely lists, near a co-tenant the site aliased by its
    # street address: the NYC Parks "Old Stone House" + "Washington Park" shape.
    (629, 'Old Stone House', None,
     '336 3rd St, Brooklyn, NY 11215, USA', 40.673195, -73.984547, '🏛'),
    (426, 'J.J. Byrne Playground', None,
     '5th Ave, Brooklyn, NY 11215, USA', 40.673, -73.9853, '🛝'),
    # The organizer's own room alias, far from another linked venue.
    (7001, 'Far Branch Library', None,
     '1 Main St, Yonkers, NY 10701, USA', 40.9312, -73.8988, '📚'),
    # BL123(k): a library program meeting off site, 1.4 km away.
    (10046, 'Hicksville Public Library', None,
     '169 Jerusalem Ave, Hicksville, NY 11801', 40.762234, -73.523057, '📖'),
    (12561, 'Broadway Commons', None,
     '358 N Broadway, Hicksville, NY 11801, USA', 40.772708, -73.531437, '🛍️'),
    # Another of the library's own linked buildings, 1.4 km away.
    (7002, 'Hicksville Library Annex', None,
     '1 Annex Rd, Hicksville, NY 11801, USA', 40.772708, -73.531437, '📚'),
    # An off-site venue 4.4 km away (beyond the off-site radius).
    (7003, 'Bethpage Hall', None,
     '1 Far Rd, Bethpage, NY 11714, USA', 40.7442, -73.4797, '🏛'),
]

# location_id, alternate_name, website_id
_ALTERNATES = [
    (13050, '89th Street', 6202),
    (426, 'Washington Park', 2),
    (12595, 'Online only', 6202),
    (7001, 'Main Hall', 6202),
    (12561, 'Broadway Mall', 5244),
    (7002, 'Annex', 5244),
    (7003, 'Far Hall', 5244),
]

# website_id, location_id, name, lat, lng, emoji
_WEBSITE_LOCATIONS = [
    (6202, 12595, 'Park Avenue Synagogue', 40.781304, -73.958278, '🕍'),
    (5244, 10046, 'Hicksville Public Library', 40.762234, -73.523057, '📖'),
    (5244, 7002, 'Hicksville Library Annex', 40.772708, -73.531437, '📚'),
]


class SublocationScopedAliasTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lm = processor.build_locations_map(
            _StubCursor(_LOCATIONS, _ALTERNATES, _WEBSITE_LOCATIONS))

    def resolve(self, location_name, sublocation=None, website_id=6202):
        got = processor.get_location_id(
            location_name, sublocation, None, None, self.lm, website_id=website_id)
        return got and (got['id'], got['step'])

    def test_sublocation_alias_routes_to_the_learning_center(self):
        self.assertEqual((13050, 'website_alt_sublocation'),
                         self.resolve('Park Avenue Synagogue', '89th Street'))

    def test_without_the_sublocation_the_sanctuary_answers(self):
        self.assertEqual(12595, self.resolve('Park Avenue Synagogue')[0])

    def test_bare_alias_as_location_name_still_resolves(self):
        self.assertEqual(13050, self.resolve('89th Street')[0])

    def test_alias_of_another_website_does_not_fire(self):
        got = self.resolve('Park Avenue Synagogue', '89th Street', website_id=999)
        self.assertEqual(12595, got[0])

    def test_parent_not_linked_to_the_website_does_not_route(self):
        """w2 lists the Old Stone House but is not linked to it; its
        'Washington Park' alias names the surrounding park, not a feature."""
        self.assertEqual(629, self.resolve('Old Stone House', 'Washington Park',
                                           website_id=2)[0])

    def test_delivery_only_sublocation_never_moves_the_listing(self):
        got = self.resolve('Park Avenue Synagogue', 'Online only')
        self.assertEqual(12595, got[0])
        self.assertNotEqual('website_alt_sublocation', got[1])

    def test_far_alias_target_is_refused(self):
        """A site-wide room alias 20 km away is not a room of this parent."""
        got = self.resolve('Park Avenue Synagogue', 'Main Hall')
        self.assertEqual(12595, got[0])

    def test_unknown_location_name_is_not_a_parent(self):
        got = self.resolve('Some Other Synagogue', '89th Street')
        self.assertNotEqual('website_alt_sublocation', got and got[1])


    # BL123(k): off-site meeting places within 3 km.
    def test_offsite_sublocation_alias_routes_within_offsite_radius(self):
        """Hicksville Walk & Talk: the library names Broadway Mall (its own
        alias for Broadway Commons, 1.4 km away) as the meeting place."""
        self.assertEqual((12561, 'website_alt_sublocation'),
                         self.resolve('Hicksville Public Library', 'Broadway Mall',
                                      website_id=5244))

    def test_own_linked_building_beyond_annex_radius_is_refused(self):
        """A room-style alias to another of the site's own buildings keeps
        the 400 m annex radius."""
        got = self.resolve('Hicksville Public Library', 'Annex', website_id=5244)
        self.assertNotEqual('website_alt_sublocation', got and got[1])

    def test_offsite_alias_beyond_offsite_radius_is_refused(self):
        got = self.resolve('Hicksville Public Library', 'Far Hall', website_id=5244)
        self.assertNotEqual('website_alt_sublocation', got and got[1])


if __name__ == '__main__':
    unittest.main()
