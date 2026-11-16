"""Step 5c (cross_site_alt) must not lend a descriptor alias or contradict an address.

Battery Park City (website 16) scopes "Community Center" to its community
center at Stuyvesant HS (loc 12046). BPL's "Community Center, 127 Pennsylvania
Avenue" (the NYPD Community Center in East New York) reached Step 5c, matched
that alias exactly and pinned EYALP 319285 to Lower Manhattan (2026-11-11).
"""
import unittest
from unittest.mock import patch

import processor

BPC, BPL, OTHER = 16, 4, 20


def place(loc_id, name, address='', scoped=None):
    return dict(id=loc_id, name=name, short_name='', address=address, lat=40., lng=-74.,
                emoji='X', alternate_names=[], website_scoped_names=scoped or {})


def make_map(extra=()):
    locations = [
        place(1, 'Community Center at Stuyvesant High School',
              '345 Chambers St, New York, NY 10282', {BPC: ['Community Center']}),
        place(2, 'Picnic House', '40 West Dr, Brooklyn, NY 11215',
              {2704: ['Prospect Park Picnic House']}),
    ] + list(extra)
    with patch.object(processor.db, 'get_all_locations', return_value=locations), \
         patch.object(processor.db, 'get_website_locations_map', return_value={}), \
         patch.object(processor.db, 'get_website_names', return_value={}), \
         patch.object(processor.db, 'get_roving_organizer_websites', return_value=set()):
        return processor.build_locations_map(None)


def resolve(m, site, name):
    result = processor.get_location_id(name, None, 'source', 'Some Event', m, website_id=site)
    return result and result['id']


# Eleven other community centers make "community center" a descriptor.
CENTERS = [place(100 + i, f'{borough} Community Center')
           for i, borough in enumerate(('Ingersoll', 'Kips Bay', 'Hamilton', 'Sunset',
                                        'Red Hook', 'Melrose', 'Hudson Guild', 'Riis',
                                        'Lenox', 'Lincoln', 'Grand Street'))]


class CrossSiteAliasGuardTests(unittest.TestCase):

    def test_scoped_alias_still_resolves_for_its_own_website(self):
        self.assertEqual(resolve(make_map(CENTERS), BPC, 'Community Center'), 1)

    def test_descriptor_alias_is_not_lent_to_other_websites(self):
        m = make_map(CENTERS)
        self.assertIsNone(resolve(m, BPL, 'Community Center'))
        self.assertIsNone(resolve(m, OTHER, 'Community Center'))

    def test_address_the_venue_is_not_at_declines(self):
        # Without the descriptor spread, the printed address alone refuses it.
        self.assertEqual(resolve(make_map(), BPL, 'Community Center'), 1)
        self.assertIsNone(resolve(make_map(), BPL, 'Community Center, 127 Pennsylvania Avenue'))
        self.assertEqual(resolve(make_map(), BPL, 'Community Center, 345 Chambers Street'), 1)

    def test_distinctive_alias_is_still_portable(self):
        """The regression Step 5c exists for (website 464, 2026)."""
        self.assertEqual(resolve(make_map(CENTERS), 464, 'Prospect Park Picnic House'), 2)

    def test_spread_and_address_helpers(self):
        m = make_map(CENTERS)
        self.assertEqual(processor._key_name_spread('community center', m, 1), 11)
        self.assertEqual(processor._key_name_spread('prospect park picnic house', m, 2), 0)
        self.assertEqual(processor._key_name_spread('', m), 0)
        info = {'address': '345 Chambers St, New York, NY 10282'}
        self.assertTrue(processor._raw_address_conflicts(('X, 127 Pennsylvania Ave',), info))
        self.assertFalse(processor._raw_address_conflicts(('X, 345 Chambers Street',), info))
        self.assertFalse(processor._raw_address_conflicts(('Community Center', None), info))
        self.assertFalse(processor._raw_address_conflicts(('X, 127 Pennsylvania Ave',), {}))


if __name__ == '__main__':
    unittest.main()
