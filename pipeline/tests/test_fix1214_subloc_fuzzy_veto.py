#!/usr/bin/env python
"""fix1214: the fuzzy tier's sublocation-containment path and the token
tripwire must not carry a different venue past the threshold on a shared room
or place phrase.

- "Midland Park Library" + "Children's Room" scored 0.928 against the global
  alias "Seward Park Library, Children's Room" (a New Jersey library event
  pinned to Manhattan); "Umpire Rock" + "Central Park" scored 0.917 against
  "Summit Rock, Central Park". The key was reached ONLY because it contains the
  sublocation, and nothing compared the venue words. The path now takes the
  tripwire's distinctive-leftover veto.
- "Park Ridge Library" (+ "Community Center") reached "Bay Ridge Library", and
  "Glen Ridge Public Library" reached "Park Ridge Public Library", through the
  token tripwire: "park" is a venue-type word, so it was dropped from the
  leftovers and the town name had nothing to conflict with. A venue-type word
  that OPENS a name is now a place word for that veto.

The corpus is a fixture (no DB), so the website-scoped aliases curated for
w3530/w3504 on 2026-12-14 play no part: this tests the engine.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import processor


class _StubCursor:
    """Feeds build_locations_map a fixed corpus instead of the live DB."""

    def __init__(self, locations, alternates, website_locations=()):
        self._locations = [(*row, None, 0) for row in locations]
        self._alternates = [(*row, 1) for row in alternates]
        self._website_locations = list(website_locations)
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


# id, name, short_name, address, lat, lng, emoji (as stored 2026-12-14)
_LOCATIONS = [
    (739, 'Seward Park Library', None,
     '192 E Broadway, New York, NY 10002, USA', 40.714470, -73.988490, '📚'),
    (83, 'Bay Ridge Library', None,
     '7223 Ridge Blvd, Brooklyn, NY 11209, USA', 40.6335, -74.0290, '📚'),
    (8786, 'Summit Rock', None,
     'Summit Rock, Central Prk W, New York, NY 10024, USA', 40.783195, -73.970039, '🪨'),
    (192, 'Central Park', None,
     'Central Park, New York, NY, USA', 40.7829, -73.9654, '🌳'),
    (6244, 'Park Ridge Public Library', 'Park Ridge Lib',
     '51 Park Ave, Park Ridge, NJ 07656, USA', 41.0376, -74.0407, '📚'),
    (1001, 'St Nicholas Park', None,
     'St Nicholas Ave, New York, NY 10031, USA', 40.8179, -73.9466, '🌳'),
]

# location_id, alternate_name, website_id (global aliases only)
_ALTERNATES = [
    (739, "Seward Park Library, Children's Room", None),
    (8786, 'Summit Rock, Central Park', None),
]


class SublocationFuzzyVetoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lm = processor.build_locations_map(_StubCursor(_LOCATIONS, _ALTERNATES))

    def resolve(self, location_name, sublocation=None, website_id=None):
        got = processor.get_location_id(
            location_name, sublocation, None, None, self.lm, website_id=website_id)
        return got and got['id']

    # --- the bad pins -----------------------------------------------------

    def test_midland_park_childrens_room_is_not_seward_park(self):
        self.assertNotEqual(739, self.resolve('Midland Park Library', "Children's Room"))

    def test_midland_park_from_its_website_is_not_seward_park(self):
        self.assertNotEqual(739, self.resolve('Midland Park Library', "Children's Room",
                                              website_id=3530))

    def test_umpire_rock_central_park_is_not_summit_rock(self):
        self.assertNotEqual(8786, self.resolve('Umpire Rock', 'Central Park', website_id=3504))

    def test_park_ridge_community_center_is_not_bay_ridge(self):
        self.assertNotEqual(83, self.resolve('Park Ridge Library', 'Community Center'))

    def test_park_ridge_library_is_not_bay_ridge(self):
        self.assertNotEqual(83, self.resolve('Park Ridge Library'))

    def test_glen_ridge_is_not_park_ridge(self):
        self.assertNotEqual(6244, self.resolve('Glen Ridge Public Library', 'Meeting Room'))

    # --- positive controls ------------------------------------------------

    def test_seward_park_childrens_room_still_resolves(self):
        self.assertEqual(739, self.resolve('Seward Park Library', "Children's Room"))

    def test_seward_park_typo_via_sublocation_still_resolves(self):
        """A typo in the venue part reconciles; only a different name vetoes."""
        self.assertEqual(739, self.resolve('Sewerd Park Library', "Children's Room"))

    def test_summit_rock_central_park_still_resolves(self):
        self.assertEqual(8786, self.resolve('Summit Rock', 'Central Park'))

    def test_bay_ridge_with_room_still_resolves(self):
        self.assertEqual(83, self.resolve('Bay Ridge Library', 'Community Center'))

    def test_tripwire_abbreviation_still_resolves(self):
        """The tripwire's own purpose (Saint/St) survives; a trailing 'Park'
        is the venue type, not a place word."""
        self.assertEqual(1001, self.resolve('Saint Nicholas Park'))

    def test_leading_place_word_helper(self):
        self.assertEqual({'park'}, processor._leading_place_word('park ridge library', set()))
        self.assertEqual(set(), processor._leading_place_word('park ridge library', {'park'}))
        self.assertEqual(set(), processor._leading_place_word('crotona park', set()))
        self.assertEqual(set(), processor._leading_place_word('park', set()))


if __name__ == '__main__':
    unittest.main()
