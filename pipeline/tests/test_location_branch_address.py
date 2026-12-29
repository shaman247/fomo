"""An explicit address disambiguates branches without substituting co-tenants."""
import sys
from pathlib import Path
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import processor

class BranchAddressTests(unittest.TestCase):
    def build(self, places):
        for p in places:p.update(short_name='',lat=40.,lng=-74.,emoji='X',alternate_names=[],website_scoped_names={})
        with patch.object(processor.db,'get_all_locations',return_value=places),patch.object(processor.db,'get_website_locations_map',return_value={}),patch.object(processor.db,'get_website_names',return_value={}),patch.object(processor.db,'get_roving_organizer_websites',return_value=set()):
            return processor.build_locations_map(None)
    def mapping(self, shared=False, scoped=False):
        places=[dict(id=1,name='Running Co.',address='222 Grand St, Brooklyn, NY 11211'),
                dict(id=2,name='Running Co. (Park Slope)',address='480 Bergen St, Brooklyn, NY 11217'),
                dict(id=3,name='Another Venue',address=('480 Bergen St, Brooklyn, NY 11217' if shared else '50 Main St, Brooklyn, NY 11201'))]
        for p in places:p.update(short_name='',lat=40.,lng=-74.,emoji='X',alternate_names=[],website_scoped_names={})
        if scoped:places[0]['website_scoped_names']={77:['Running Co.']}
        with patch.object(processor.db,'get_all_locations',return_value=places),patch.object(processor.db,'get_website_locations_map',return_value={}),patch.object(processor.db,'get_website_names',return_value={}),patch.object(processor.db,'get_roving_organizer_websites',return_value=set()):
            return processor.build_locations_map(None)
    def resolve(self,address,shared=False,name='Running Co.'):
        return processor.get_location_id(name,address,'','Workshop',self.mapping(shared))
    def test_bare_brand_uses_unique_branch_address(self):
        result=self.resolve('480 Bergen Street, Brooklyn, NY 11217')
        self.assertEqual(result['id'],2)
        self.assertEqual(result['step'],'branch_address')
    def test_shared_building_picks_the_one_family_member(self):
        # BL120 (2026-12-04): a non-family co-owner of the address (Chama Mama
        # Greenpoint at Threes Greenpoint's 113 Franklin St) does not make the
        # branch undecidable; only two FAMILY members at one address do.
        result=self.resolve('480 Bergen St, Brooklyn, NY 11217',shared=True)
        self.assertEqual((result['id'],result['step']),(2,'branch_address'))
    def test_two_family_members_at_one_address_do_not_guess(self):
        places=[dict(id=1,name='Running Co.',address='222 Grand St, Brooklyn, NY 11211'),
                dict(id=2,name='Running Co. (Park Slope)',address='480 Bergen St, Brooklyn, NY 11217'),
                dict(id=4,name='Running Co. Annex',address='480 Bergen St, Brooklyn, NY 11217')]
        result=processor.get_location_id('Running Co.','480 Bergen St, Brooklyn, NY 11217','','Workshop',self.build(places))
        self.assertNotEqual(result and result.get('step'),'branch_address')
    def test_unrelated_address_does_not_override_name(self):
        self.assertEqual(self.resolve('50 Main St, Brooklyn, NY 11201')['id'],1)
    def test_explicit_branch_name_is_preserved(self):
        self.assertEqual(self.resolve('222 Grand St, Brooklyn, NY 11211',name='Running Co. (Park Slope)')['id'],2)
    def test_branch_address_beats_bare_brand_scoped_alias(self):
        # BL87: one site's scoped "ShopRite" -> Greenway Plaza must not override a
        # listing whose own address is the Tuckahoe Rd branch.
        result=processor.get_location_id('Running Co.','480 Bergen St, Brooklyn, NY 11217','','Workshop',self.mapping(scoped=True),website_id=77)
        self.assertEqual((result['id'],result['step']),(2,'branch_address'))
    def test_scoped_alias_still_answers_without_an_address(self):
        result=processor.get_location_id('Running Co.','','','Workshop',self.mapping(scoped=True),website_id=77)
        self.assertEqual((result['id'],result['step']),(1,'website_alt'))
    def test_room_is_not_an_address(self):
        self.assertEqual(self.resolve('Second floor')['id'],1)


class BranchAddressInNameTailTests(unittest.TestCase):
    """BL120: "<brand>, <branch address>" in location_name, and an address a
    non-family venue also owns (Threes Greenpoint / Chama Mama, 113 Franklin St)."""
    def mapping(self, scoped=None):
        places=[dict(id=1044,name='Threes Brewing',address='333 Douglass St, Brooklyn, NY 11217, USA'),
                dict(id=4543,name='Threes Brewing Greenpoint',address='113 Franklin St, Brooklyn, NY 11222'),
                dict(id=9037,name='Threes Brewing Huntington',address='20 Clinton Ave, Huntington, NY 11743, USA'),
                dict(id=11542,name='Chama Mama Greenpoint',address='113 Franklin St, Brooklyn, NY 11222, USA')]
        for p in places:p.update(short_name='',lat=40.7,lng=-73.9,emoji='X',alternate_names=[],website_scoped_names={})
        if scoped:places[0]['website_scoped_names']={1393:[scoped]}
        with patch.object(processor.db,'get_all_locations',return_value=places),patch.object(processor.db,'get_website_locations_map',return_value={}),patch.object(processor.db,'get_website_names',return_value={}),patch.object(processor.db,'get_roving_organizer_websites',return_value=set()):
            return processor.build_locations_map(None)
    def resolve(self,name,sub=None,website_id=None,scoped=None):
        return processor.get_location_id(name,sub,'Partiful','Test Night',self.mapping(scoped),website_id=website_id)
    def test_franklin_st_in_name_tail_is_greenpoint(self):
        for name in ('Threes Brewing, 113 Franklin Street, Brooklyn',
                     'Threes Brewing, 113 Franklin St, Brooklyn, NY 11222'):
            with self.subTest(name=name):
                result=self.resolve(name,website_id=1393)
                self.assertEqual((result['id'],result['step']),(4543,'branch_address'))
    def test_franklin_st_in_sublocation_is_greenpoint(self):
        result=self.resolve('Threes Brewing','113 Franklin St, Brooklyn, NY 11222')
        self.assertEqual((result['id'],result['step']),(4543,'branch_address'))
    def test_douglass_st_stays_on_the_flagship(self):
        self.assertEqual(self.resolve('Threes Brewing','333 Douglass St')['id'],1044)
        self.assertEqual(self.resolve('Threes Brewing, 333 Douglass St, Brooklyn, NY 11217')['id'],1044)
    def test_branch_address_beats_a_scoped_bare_brand_alias(self):
        result=self.resolve('Threes Brewing, 113 Franklin Street, Brooklyn',website_id=1393,scoped='Threes Brewing')
        self.assertEqual(result['id'],4543)
    def test_non_family_name_with_shared_address_is_not_rerouted(self):
        # The co-tenant's own name still wins; the family gate keeps Step 0b out.
        self.assertEqual(self.resolve('Chama Mama Greenpoint, 113 Franklin St, Brooklyn')['id'],11542)
    def test_unrelated_address_in_tail_keeps_the_named_venue(self):
        self.assertEqual(self.resolve('Threes Brewing, 50 Main St, Brooklyn')['id'],1044)
    def test_tail_without_house_number_is_not_an_address(self):
        result=self.resolve('Threes Brewing, Greenpoint')
        self.assertNotEqual(result and result.get('step'),'branch_address')
    def test_park_address_does_not_route_to_a_thing_inside_the_park(self):
        # Replay 2026-12-04: Partiful "Domino Park, 15 River St, Brooklyn" went
        # to Domino Park Greenmarket (the row that owns 15 River St).
        places=[dict(id=259,name='Domino Park',address='300 Kent Ave, Brooklyn, NY 11249, USA',generic_location=True),
                dict(id=260,name='Domino Park Greenmarket',address='15 River St, Brooklyn, NY 11211, USA'),
                dict(id=261,name='Domino Park Taco Stand',address='1 Main St, Brooklyn, NY 11201')]
        for p in places:p.update(short_name='',lat=40.7,lng=-73.9,emoji='X',alternate_names=[],website_scoped_names={})
        with patch.object(processor.db,'get_all_locations',return_value=places),patch.object(processor.db,'get_website_locations_map',return_value={}),patch.object(processor.db,'get_website_names',return_value={}),patch.object(processor.db,'get_roving_organizer_websites',return_value=set()):
            m=processor.build_locations_map(None)
        result=processor.get_location_id('Domino Park, 15 River St, Brooklyn, NY 11249',None,'Partiful','Run',m)
        self.assertEqual(result['id'],259)

if __name__=='__main__':unittest.main()
