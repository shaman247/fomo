"""Tests for the fix1214 discount-offer junk rules.

Raised by the 2026-12-14 type classification: two discount promotions reached
the events table and were suppressed by hand —
e355794 "Date Night at the Banksy Museum" (a buy-one-get-one admission offer
behind a "Friday Date Night:" label) and e356331 "15% Discount: Masterpieces:
A Virtual Experience of the Museo del Prado" (an Untapped New York member
discount).

Two changes in processor.py:
  * `bogo_offer` tolerates a short "<label>:" lead-in and a "a complimentary
    <item> and" sweetener before the offer, and now vetoes on programming words
    in the NAME (a comedy show whose body opens with its drink BOGO).
  * `discount_offer_listing` (new): the name opens with the offer, the body's
    first sentence is about the offer, and no programming / weekday / food-drink
    word appears.

Measured over all 322,899 events: 2 net-new rows (e356331, e15569), 0 real
events; 10 more hits were already `retail_sale_window` rows.

Run: ./venv/bin/python pipeline/tests/test_fix1214_discount_promos.py
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from processor import is_obvious_non_event, which_junk_rule


class TestDiscountOfferListings(unittest.TestCase):

    def test_run1214_member_discount(self):
        """e356331 — Untapped New York member perk titled by the discount."""
        self.assertEqual(which_junk_rule(
            '15% Discount: Masterpieces: A Virtual Experience of the Museo del Prado',
            'Member discount (15% off) on the in-person immersive experience '
            'Masterpieces: A Virtual Experience of the Museo del Prado, running '
            'multiple dates and times through Dec 20.'),
            'discount_offer_listing')

    def test_other_offer_rows(self):
        for name, desc in (
            # e15569 w1166
            ('2 for 1 Tickets | NYC Must See Week',
             'Take advantage of a special 2-for-1 adult ticket offer for the '
             'SUBMERGE: Beyond the Render exhibition during NYC Must See Week. '
             'Use promo code MUSTSEE.'),
            # crawl_event, Untapped New York
            ('Discount: "The Scout" at New York\'s Film Forum',
             'Discounted tickets to a new film that goes behind the scenes of '
             "NYC's television industry. $14 for members ($18 for non-members)."),
            ('BOGO: Immersive Van Gogh',
             'Buy one ticket, get one free with promo code VINCENT.'),
            ('Promo Code: 20% Off Admission',
             'Use code FALL20 for 20% off general admission.'),
            ('Member Discount - Holiday Lights Experience',
             'Members save 25% off tickets with discount code LIGHTS25.'),
        ):
            with self.subTest(name=name):
                self.assertTrue(is_obvious_non_event(name, desc))

    def test_real_events_with_offer_prefix_survive(self):
        """The prefix alone is refuted: these are real, programmed events."""
        for name, desc in (
            # Murray's Cheese w221: a real tasting with a price promo in the title.
            ('$20 OFF Spanish Cheese & Wine Tasting',
             "Take a journey across Spain as you sample an array of Spanish "
             "wines expertly selected to pair with Murray's favorite Spanish "
             "cheeses."),
            ('BUY ONE GET ONE! Pasta Making & Cheese Tasting',
             'An interactive in-person class combining pasta making with '
             "cheese tasting, led by a Murray's expert."),
            # e273485 — a comedy show.
            ('Two for one TICKETS comedy night with Alexis Carabaño (HBO Max) and friends!',
             'Two-for-one tickets comedy night with Alexis Carabaño (HBO Max) '
             'and friends. Lineup: Michael Fleming, Daniela Mora.'),
            # e246456 — an enrollment event.
            ('50% OFF OMNY (Metro) Cards with Fair Fares',
             'Hello everyone, the Kings Highway Literacy Zone Team is hosting a '
             'Fair Fares OMNY Card Enrollment Event with the Department of '
             'Social Services.'),
            # e113173 — a party.
            ('Two for One Drinks en San Juan - Puerto Rican Reggaeton & Latin Party NYC',
             'New Series in the spirit of PR! 2 for 1 drinks all Sunday!'),
        ):
            with self.subTest(name=name):
                self.assertFalse(is_obvious_non_event(name, desc))

    def test_titles_that_merely_mention_a_discount_survive(self):
        for name, desc in (
            ('Discount Tuesday Comedy Show',
             'Discounted tickets every Tuesday for a lineup of rising comics.'),
            ('Discount Philosophy (Live Comedy)',
             'A discount on wisdom: stand-up about the big questions.'),
            ('Happy hour',
             'Half-price drinks and a discount on bar snacks from 5 to 7pm.'),
            ('Half-price wine night',
             'Enjoy half-price bottles of wine with friends.'),
            ('Half-Price Wine Night',
             '50% off all bottles of wine all night.'),
        ):
            with self.subTest(name=name):
                self.assertNotEqual(which_junk_rule(name, desc), 'discount_offer_listing')
                self.assertFalse(is_obvious_non_event(name, desc))

    def test_weekday_food_specials_stay_human_review(self):
        """TestWeekdayFoodSpecialsStayUnfiltered precedent: not this rule's call."""
        self.assertNotEqual(which_junk_rule(
            '50% Off Mondays',
            '50% Off Mondays Are Back! Join us every Monday starting at 4 PM to '
            'enjoy selected food items for half off.'),
            'discount_offer_listing')

    def test_needs_a_body_about_the_offer(self):
        self.assertFalse(is_obvious_non_event('15% Discount: Museum Admission', ''))
        self.assertFalse(is_obvious_non_event(
            '15% Discount: Masterpieces of the Prado',
            'An immersive look at the Prado collection. Members save 15%.'))


class TestLabelledBogoOffer(unittest.TestCase):

    def test_run1214_banksy_date_night(self):
        """e355794 — label lead-in + complimentary sweetener, then the offer."""
        self.assertEqual(which_junk_rule(
            'Date Night at the Banksy Museum',
            'Friday Date Night: a complimentary glass of wine and buy one, get '
            'one 50% off museum admission.'),
            'bogo_offer')

    def test_original_anchor_still_fires(self):
        self.assertEqual(which_junk_rule(
            'Best Friend Promo!',
            'Buy one ticket and get one 50% off using code BESTIE50.'),
            'bogo_offer')

    def test_programmed_name_vetoes(self):
        """A comedy show whose body opens with its drink deal is a show."""
        self.assertFalse(is_obvious_non_event(
            'Comedy Mob Mondays', 'Buy one drink get one drink free no minimums.'))

    def test_labelled_offer_inside_a_real_writeup_survives(self):
        for name, desc in (
            ('Date Night Comedy',
             'Date Night: buy one ticket, get one free. Six comics, hosted by '
             'Sam Lee.'),
            ('Valentine Screening',
             'Valentine special: buy one get one free for the screening of '
             'Casablanca.'),
            ('Wine Night',
             'A night of natural wines from small producers. Buy one glass, get '
             'one half off before 7pm.'),
        ):
            with self.subTest(name=name):
                self.assertFalse(is_obvious_non_event(name, desc))


if __name__ == '__main__':
    unittest.main()
