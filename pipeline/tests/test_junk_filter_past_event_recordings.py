"""Tests for the past-event recording rule in is_obvious_non_event.

BPL republishes finished programs as "Virtual - <title>" rows whose body opens
"Watch a video of this prior event:" (319251, a recorded Sheepshead Bay
Astronomy Night, reached events as UNKNOWN on 2026-11-11). Live online
programs keep the "Virtual - " prefix without that phrase and must pass.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from processor import is_obvious_non_event, which_junk_rule


class TestPastEventRecordings(unittest.TestCase):
    def test_bpl_prior_event_video(self):
        name = ('Virtual - Discover the Wonders of the Night Sky: Astronomy Night '
                'at the Sheepshead Bay Library')
        desc = ('Watch a video of this prior event: Join the Sheepshead Bay Library '
                'and our partners, the NYC Urban Park Rangers, for an exciting evening.')
        self.assertEqual(which_junk_rule(name, desc), 'past_event_recording')

    def test_en_dash_prefix(self):
        self.assertTrue(is_obvious_non_event(
            'Virtual – Chess Masterclass',
            'View the recording of this past event below.'))

    def test_live_virtual_program_passes(self):
        self.assertFalse(is_obvious_non_event(
            'Virtual - Teen Book Club',
            'Join us on Zoom to discuss this month\'s pick. Register to get the link.'))

    def test_phrase_without_virtual_prefix_passes(self):
        self.assertFalse(is_obvious_non_event(
            'Astronomy Night',
            'Watch a video of this prior event, then join us in person this year!'))

    def test_missing_description_passes(self):
        self.assertFalse(is_obvious_non_event('Virtual - Astronomy Night', None))


if __name__ == '__main__':
    unittest.main()
