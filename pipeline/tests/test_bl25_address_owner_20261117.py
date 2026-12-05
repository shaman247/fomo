"""BL25 (2026-11-17): an address-only venue string resolved to a generic campus.

NYU Events (w590) printed the venue "105 East 17th Street". Two things sent it
to the generic NYU row (70 Washington Sq S) instead of NYU Wagner, whose own
address is "105 E 17th St":
* w590-scoped aliases "105 East 17th Street" / "105 East 17th St" on the NYU
  row won Step 1 before the address tier was consulted;
* the address key is owned by three rows (Wagner plus two of its event rooms),
  so the strict address tier declined as AMBIGUOUS.
East/E and Street/St were already normalized; that was not the gap.
"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import processor


def loc(id, name, address='', alternate_names=(), scoped=None):
    return dict(id=id, name=name, short_name='', address=address,
                lat=40.7, lng=-73.9, emoji='X',
                alternate_names=list(alternate_names),
                website_scoped_names=scoped or {},
                nonportable_scoped_names={}, ambiguous_bare_names=[])


def build(locations, linked=None):
    with patch.object(processor.db, 'get_all_locations', return_value=locations), \
         patch.object(processor.db, 'get_website_locations_map', return_value=linked or {}), \
         patch.object(processor.db, 'get_website_names', return_value={}), \
         patch.object(processor.db, 'get_roving_organizer_websites', return_value=set()):
        return processor.build_locations_map(None)


def resolve(m, name, sub='', website=None, event='Urban Research Seminar'):
    result = processor.get_location_id(name, sub, 'nyu events', event, m, website_id=website)
    return result and result['id']


NYU = 1954
WAGNER = 2437
ROOM_E17 = 5080
ROOM_A270 = 5081
W = 590


def nyu_rows(campus_aliases=('105 East 17th Street', '105 East 17th St', '60 Fifth Avenue')):
    return [
        loc(NYU, 'New York University (NYU)', '70 Washington Square S, New York, NY 10012, USA',
            scoped={W: list(campus_aliases)}),
        loc(WAGNER, 'NYU Wagner', '105 E 17th St, New York, NY 10003, USA'),
        loc(ROOM_E17, 'NYU Student Event Space (E 17th)', '105 E 17th St, New York, NY 10003'),
        loc(ROOM_A270, 'NYU Student Event Space A-270', '105 E 17th St, New York, NY 10003'),
    ]


def linked_rows():
    return {W: [dict(id=NYU, name='New York University (NYU)'),
                dict(id=WAGNER, name='NYU Wagner')]}


class AddressAliasYieldsToAddressOwner(unittest.TestCase):
    def setUp(self):
        self.m = build(nyu_rows(), linked_rows())

    def test_nyu_wagner_address_resolves_to_wagner(self):
        for text in ['105 East 17th Street', '105 East 17th St', '105 E 17th St',
                     '105 East 17th Street, New York, NY']:
            with self.subTest(text=text):
                self.assertEqual(resolve(self.m, text, 'Student Event Space A, Room 270',
                                         website=W), WAGNER)

    def test_address_alias_with_no_owner_still_applies(self):
        # No row owns 60 Fifth Ave, so the curated alias still answers.
        self.assertEqual(resolve(self.m, '60 Fifth Avenue', website=W), NYU)

    def test_alias_onto_an_owner_of_the_address_still_applies(self):
        hall = 9001
        m = build(nyu_rows(campus_aliases=()) + [
            loc(hall, 'Some Hall', '105 E 17th St, New York, NY 10003',
                scoped={W: ['105 East 17th Street']})], linked_rows())
        # The alias's target is AT the address: curation picks among its owners.
        self.assertEqual(resolve(m, '105 East 17th Street', website=W), hall)


    def test_alias_stays_when_the_address_tier_cannot_pick_one_owner(self):
        # Brooklyn CB3 (w412) meets at 1368 Fulton St, which three rows own and
        # none of which w412 links: the curated alias is better than unmapped.
        cb3, site = 2135, 412
        m = build([
            loc(cb3, 'Brooklyn Community Board 3', '1360 Fulton St, Brooklyn, NY 11216, USA',
                scoped={site: ['1368 Fulton St']}),
            loc(99, 'Billie Holiday Theatre', '1368 Fulton St, Brooklyn, NY 11216, USA'),
            loc(6071, 'Restoration Plaza', '1368 Fulton St, Brooklyn, NY 11216, USA'),
        ], {site: [dict(id=cb3, name='Brooklyn Community Board 3')]})
        self.assertEqual(resolve(m, '1368 Fulton St', website=site,
                                 event='CB3 Regular Monthly Meeting'), cb3)


class AmbiguousAddressPick(unittest.TestCase):
    def setUp(self):
        self.m = build(nyu_rows(campus_aliases=()), linked_rows())

    def test_linked_owner_breaks_the_tie(self):
        self.assertEqual(resolve(self.m, '105 East 17th Street', website=W), WAGNER)

    def test_named_owner_breaks_the_tie(self):
        self.assertEqual(resolve(self.m, '105 East 17th Street',
                                 'NYU Student Event Space A-270', website=W), ROOM_A270)

    def test_unlinked_unnamed_shared_address_stays_unresolved(self):
        self.assertIsNone(resolve(self.m, '105 East 17th Street', website=9999))


if __name__ == '__main__':
    unittest.main()
