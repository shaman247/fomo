"""Tests for the "Open Hours" listing rule in is_obvious_non_event (2026-12-06).

A venue's own drop-in opening hours reached the map as dated rows: JCFPL's
"Open Hours 10AM-4PM", NYC Parks' "Old Stone House: Open Hours" (342005),
Brooklyn Bridge Park's "Open Hours at the Environmental Education Center"
(198342 / 208034), Shirley Chisholm State Park's "Learning Center Open Hours"
(345105) and Ocean County Library's "<branch> Sensory Space Open Hours". Hide
passes suppressed some and kept others. The extraction prompt already says
opening hours are not events; this makes the filter say it too.

The audit (2026-12-06, every distinct event name containing "hours", 665 names)
is frozen below: each positive is an hours listing, each negative is a real
program, exhibition, audience session or title that only contains the words.
Do not loosen the rule without re-running it.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from processor import is_obvious_non_event, which_junk_rule, _is_open_hours_listing


class TestOpenHoursListingsAreJunk(unittest.TestCase):

    def test_rows_that_reached_the_map(self):
        cases = [
            ('Old Stone House: Open Hours',
             'Visit the Old Stone House during its public Open Hours, with contemporary '
             'art exhibits in the upstairs Great Room. Suggested donation $3.'),
            ('Open Hours at the Environmental Education Center',
             'The Environmental Education Center is open for free, drop-in hours at 99 '
             'Plymouth Street. A 250 gallon aquarium, crafts, a reading corner, and more.'),
            ('Open Hours at the Environmental Education Center (Weekends)', ''),
            ('Learning Center Open Hours',
             'Stop by the Penn and Fountain Learning Centers any time during open hours.'),
            ('Jackson Sensory Space Open Hours',
             'Visit the Sensory Space on the 2nd floor of the Jackson Branch.'),
        ]
        for name, desc in cases:
            with self.subTest(name=name):
                self.assertTrue(is_obvious_non_event(name, desc))
                self.assertEqual(which_junk_rule(name, desc), 'open_hours_listing')

    def test_jcfpl_clock_time_titles(self):
        for name in ('Open Hours 10AM-4PM', 'Open Hours 1PM-5PM', 'Open Hours 10am - 4pm',
                     'Open Hours', 'Open Hours Canceled'):
            with self.subTest(name=name):
                self.assertTrue(_is_open_hours_listing(
                    name, 'Creative Arts Center open hours: use the space to read, write, '
                          'and create. Bring your own supplies.'))

    def test_qualified_and_dated_variants(self):
        for name in ('Thursday Open Hours', 'Thursday Open Hours – August 13',
                     'Public Open Hours (Thursday)', 'General Visiting Hours',
                     'Open Hours at the Environmental Education Center – April 10',
                     'Open Hours at the Environmental Education Center (Weekends) - March 8',
                     'Lefferts Historic House Open Hours', 'Farm Open Hours',
                     "Ma's House Open Hours"):
            with self.subTest(name=name):
                self.assertTrue(_is_open_hours_listing(name))


class TestRealProgrammingIsSpared(unittest.TestCase):

    def test_program_named_after_the_banner(self):
        for name in ('Open Hours: Kumihimo Workshop w/ Ryu Shu Kan',
                     'Open Hours: Andrea Cote Artist Workshop',
                     'Open Hours: Soft Launch', 'Open Hours with Dan Rico',
                     'Open Hours & Turbine Building Workshop',
                     'WTFNB Bike Repair Workshop & Open Hours'):
            with self.subTest(name=name):
                self.assertFalse(_is_open_hours_listing(name))

    def test_exhibitions_listed_by_their_hours(self):
        for name in ('OPEN HOURS | The Disappearance of Landscape: Oakleyville',
                     'Open Hours – Enduring Ecologies (April 18)',
                     'Daniel Hauben – Emergence – Exhibition Open Hours',
                     '2027 Annual Art Exhibition Viewing Hours',
                     'THERE THERE Multi-Screen Installation — General Viewing Hours'):
            with self.subTest(name=name):
                self.assertFalse(_is_open_hours_listing(name))

    def test_audience_and_activity_sessions(self):
        for name in ('Teen Open Hours', 'Teen Center Open Hours', 'Family Open Hours',
                     'Sustainable Gift Wrapping Open Hours',
                     "Sparks's Lab Open Hours - Maker Monday",
                     'Headquarters Makerspace Open Hours', 'Teen 3D Printer Open Hours',
                     'Storytime Stretches at Urban Farm Open Hours',
                     'Fireworks & Fun - Urban Farm Open Hours',
                     'Saturday Open Hours: Meet our Animal Ambassadors',
                     'Saturday Open Hours- World Lemur Celebration',
                     'Open House New York: Hangar B Open Hours',
                     'Upstate Art Weekend: Open Hours',
                     'CCP (College and Career Pathways) Open Hours'):
            with self.subTest(name=name):
                self.assertFalse(_is_open_hours_listing(name))

    def test_a_described_program_under_the_banner(self):
        self.assertFalse(_is_open_hours_listing(
            'Saturday Open Hours',
            'Come visit the center during our public open hours and join us for a '
            'Turbine Building Workshop at 2pm.'))
        self.assertFalse(_is_open_hours_listing(
            'Summer Open Hours',
            'Monthly career support sessions providing resume and cover letter feedback.'))
        self.assertFalse(_is_open_hours_listing(
            'Ponderosa Community Garden Open Hours',
            "Join the Solar One's Youth Advisory Council for a day of fun building up "
            'the garden.'))

    def test_titles_that_merely_contain_hours(self):
        for name in ('Visiting Hours', 'The Hours', 'After Hours at Flop House',
                     'Office Hours Holiday Soirée', 'Friendly Hours at Long Island Children’s Museum',
                     'Evening Hours at the Mansion', 'Studio Hours: Collage',
                     'Open Studio Hours: Podcasting: On The Record!',
                     'Kingsland Wildflowers Open Hours'):
            with self.subTest(name=name):
                self.assertFalse(_is_open_hours_listing(name))


if __name__ == '__main__':
    unittest.main()
