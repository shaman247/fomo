#!/usr/bin/env python
"""BL103: kits titled only "<Month> <Name> Kit" whose body says to collect the
kit at a desk are distributions, not gatherings (Oceanside Library w5247,
events 315432 / 315478 "January/February Alphabits Kit (3 - 5 years)").

Measured 2026-11-24: over the 696 events with "kit" in the name the second arm
fires on 6 net-new rows (the Alphabits kits, Sep-Feb) and loses none; over 651
crawl_events from 60 days, 12 net-new rows with 4 distinct names, all Alphabits.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import processor

ALPHABITS = ('Pick up your January Alphabits kit at the Youth Services Desk this '
             'week. Registration is required to reserve a kit for your child.')


class KitTitleDeskPickupTest(unittest.TestCase):
    def test_alphabits_kits_are_filtered(self):
        self.assertTrue(processor._is_take_home_kit(
            'January Alphabits Kit (3 - 5 years)', ALPHABITS))
        self.assertTrue(processor._is_take_home_kit(
            'February Alphabits Kit (3 - 5 years)',
            ALPHABITS.replace('January', 'February')))
        self.assertEqual('take_home_kit', processor.which_junk_rule(
            'January Alphabits Kit (3 - 5 years)', ALPHABITS))

    def test_kits_available_for_pickup_counts(self):
        self.assertTrue(processor._is_take_home_kit(
            'Winter Reading Kit', 'Kits are available for pickup at the circulation desk.'))

    def test_kit_title_without_pickup_body_is_kept(self):
        self.assertFalse(processor._is_take_home_kit(
            'Gallery Kit', "Visitors are invited to explore the museum's work "
                           'through art-making activities.'))

    def test_kit_program_that_meets_is_kept(self):
        """The hard veto still applies to the new arm."""
        self.assertFalse(processor._is_take_home_kit(
            'Microbiology STEAM Kit',
            'Pick up your kit at the front desk, then join the hands-on workshop '
            'with our instructor.'))

    def test_kit_not_last_word_is_not_this_arm(self):
        self.assertFalse(processor._is_take_home_kit(
            'Kit Making Night', 'Pick up your kit at the front desk.'))

    def test_desk_pickup_of_something_else_is_kept(self):
        self.assertFalse(processor._is_take_home_kit(
            'Robotics Club Kit', 'Pick up your ticket at the front desk and meet in Room B.'))


if __name__ == '__main__':
    unittest.main()
