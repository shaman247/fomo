"""Tests for the BL116 promotion-only rules (`deal_week_umbrella`,
`offer_bundle`, `purchase_donation_promo`).

Raised by the 2026-11-28 run: the nyc.gov calendar's citywide deal weeks (NYC
Broadway Week, NYC Must-See Week, NYC Hotel Week, NYC Winter Outing) and a
mall's "25% of your purchases will be donated" window reached the type and
hide passes and were suppressed by hand. Nothing is programmed on those dates;
the row is an offer.

Precision over recall: a bare "2-for-1" is in 57 rows, 40 of them karaoke
nights, comedy shows and parties; "N% of (all) sales/proceeds" is in 60 rows
that are benefit concerts, markets and sip-and-shop evenings. Restaurant Week
is deliberately not a deal week here (data1114 ruling: keep one official row).

Run: ./venv/bin/python pipeline/tests/test_junk_filter_promotion_only.py
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from processor import is_obvious_non_event, which_junk_rule


class TestDealWeekUmbrella(unittest.TestCase):

    def test_run1128_rows(self):
        for name, desc in (
            # e341162, e341163, e341154 -- w1 nyc.gov calendar.
            ('NYC Broadway Week', '2-for-1 tickets from January 19 - February 11.'),
            ('NYC Must-See Week',
             "Access New York City's not-to-be missed experiences with 2-for-1 "
             'tickets January 19 - February 11.'),
            ('NYC Hotel Week',
             'Start your new year off right by enjoying an extended New York '
             'City winter vacation.'),
        ):
            with self.subTest(name=name):
                self.assertEqual('deal_week_umbrella', which_junk_rule(name, desc))

    def test_name_variants(self):
        for name in ('NYC Broadway Week℠', 'NYC Off-Broadway Week',
                     'Broadway Week', 'NYC Must See Week 2027',
                     'NYC Hotel Week Winter 2027', ' NYC Broadway Week '):
            with self.subTest(name=name):
                self.assertEqual('deal_week_umbrella', which_junk_rule(name, None))

    def test_programmed_occasions_inside_a_deal_week_survive(self):
        for name, desc in (
            # e336329 -- live.
            ('Must-See Week 2027: Art Chantry Sneak Peek',
             'A special Must-See Week preview of the upcoming exhibition The '
             "Definition of Art Chantry: Seattle's Visual Voice."),
            # e10189.
            ('NYC Must-See Week 2026: Behind the Scenes Archives Tour',
             "An intimate, limited-capacity tour of the museum's archives and "
             'conservation lower level.'),
            # e15612 -- a venue's own row stays editorial (hide step).
            ('Must-See Week at Jazz at Lincoln Center',
             'Enjoy world-class jazz performances at Frederick P. Rose Hall '
             'with special 2-for-1 ticket offers during the annual NYC '
             'Must-See Week.'),
            ("Kids' Night on Broadway", 'Kids go free with a full-paying adult.'),
            ('Fashion Week Kickoff at the Ace Hotel', None),
        ):
            with self.subTest(name=name):
                self.assertFalse(is_obvious_non_event(name, desc))

    def test_restaurant_week_is_not_a_deal_week(self):
        # data1114 ruling: one official row per citywide occasion is kept
        # (e328144); duplicates are the dedupe/hide steps' work.
        for name, desc in (
            ('NYC Restaurant Week Winter 2027',
             'From January 19 to February 11, explore the five boroughs '
             'through specially priced prix-fixe menus.'),
            ('NYC Restaurant Week', None),
        ):
            with self.subTest(name=name):
                self.assertFalse(is_obvious_non_event(name, desc))


class TestOfferBundle(unittest.TestCase):

    def test_winter_outing(self):
        # e341165.
        self.assertEqual('offer_bundle', which_junk_rule(
            'NYC Winter Outing',
            'A bundle of offers to get you off the couch and living it up. '
            'Start planning your NYC staycation or getaway today.'))

    def test_two_for_one_alone_is_not_a_signal(self):
        for name, desc in (
            # e102966.
            ('Karaoke Tuesday with the Fabulous LaMaria',
             'Join the Fabulous LaMaria for an evening of karaoke in Brooklyn. '
             'Enjoy the weekly happy hour with 2-for-1 drink specials all '
             'night long.'),
            # e319556.
            ('Date Night Comedy Show x2 (Two for One Tickets)',
             'Stand-up comedy show at St. Marks Comedy Club; doors 10:00 PM, '
             'show 10:30 PM; tickets $20.'),
            # e113841.
            ('S1: Reclaiming Black Spaces + Moores',
             'A special 2-for-1 combination tour in celebration of Juneteenth!'),
        ):
            with self.subTest(name=name):
                self.assertFalse(is_obvious_non_event(name, desc))

    def test_bundle_with_programming_survives(self):
        self.assertFalse(is_obvious_non_event(
            'Winter Kickoff Party',
            'Live music and a bundle of offers from neighborhood shops.'))


class TestPurchaseDonationPromo(unittest.TestCase):

    def test_champions_for_charity(self):
        # e341692 -- w1950.
        self.assertEqual('purchase_donation_promo', which_junk_rule(
            'Champions for Charity at Americana Manhasset',
            'Shop Americana Manhasset from Dec 3 - Dec 5 and 25% of your full '
            'price, pre-tax purchases will be donated to HMTC. Register to get '
            'your Champion Number and select HMTC.'))

    def test_dine_to_donate(self):
        # e91843.
        self.assertEqual('purchase_donation_promo', which_junk_rule(
            "Give Back Night at Miller's Ale House",
            'Support the Holocaust Memorial and Tolerance Center of Nassau '
            "County by dining at Miller's Ale House in Levittown. Present the "
            'event flyer during your dine-in meal to have 20% of your '
            'qualifying food sales donated to the organization.'))

    def test_benefits_markets_and_shopping_evenings_survive(self):
        for name, desc in (
            # e337674 -- live.
            ('Sip & Shop Fundraiser at J. McLaughlin',
             'Find holiday gifts and support Macculloch Hall Historical Museum '
             "at J. McLaughlin's Sip & Shop: 10% of all sales will benefit "
             'programming at the Museum.'),
            # e331680 -- live.
            ('Shop at LoveShackFancy in Manhasset',
             'A special shopping event in support of The Holocaust Memorial '
             'and Tolerance Center at LoveShackFancy Manhasset; 25% of event '
             'proceeds will be donated to HMTC.'),
            # e329942 -- live.
            ('5th Annual Apex Holiday Market',
             'Shop holiday gifts from 40+ AAPI-owned brands. 15% of sales '
             'directly support Apex for Youth; RSVP required.'),
            # e193793.
            ('Música For Venezuela: Benefit Concert Supporting Venezuela',
             'A one-night Latin music benefit concert. 100% of ticket proceeds '
             'will be donated to support relief and recovery.'),
            # e324104 -- live.
            ('The Gift of Art',
             'The annual holiday exhibition offers handmade ornaments and '
             'prints. Thirty percent of each purchase benefits Rehabilitation '
             'Through the Arts; an opening reception takes place December 1.'),
        ):
            with self.subTest(name=name):
                self.assertFalse(is_obvious_non_event(name, desc))

    def test_programming_vetoes_a_second_person_offer(self):
        self.assertFalse(is_obvious_non_event(
            'Holiday Shopping Night',
            'Live music and a raffle all evening; 20% of your purchases will '
            'be donated to the food bank.'))


if __name__ == '__main__':
    unittest.main()
