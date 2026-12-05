"""Placeholder location labels are refreshed by the next source that names a place.

The merge refreshed `events.location_name` only when it was NULL, '' or exactly
'Not specified', so Council 262775 (pinned to NYC City Hall) kept the label
"Location not specified" that an old w415 source wrote, while later sources said
"NYC City Hall". "TBA", "TBD", "Location to be announced" … are the same kind of
label. Online / virtual / Zoom labels are never placeholders: `location_name` is
the delivery ground truth (tag-system.md, Virtual). An incoming placeholder never
overwrites anything but an empty label.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import merger
from test_bl96_hidden_head import Replay, VENUE

LISTING = {'id': 1, 'name': 'NYC City Council Stated Meeting',
           'url': 'https://legistar.council.nyc.gov/MeetingDetail.aspx?ID=1',
           'occurrences': [(2, '1:30pm')]}


def row(label):
    return {'id': 262775, 'name': 'NYC City Council Stated Meeting', 'suppressed': False,
            'archived': False, 'location_id': VENUE, 'location_name': label,
            'slots': [(2, '1:30pm')], 'urls': []}


def label_updates(replay):
    return [c.args[1][0] for c in replay.calls
            if c.args[0].lstrip().startswith('UPDATE events SET location_name')]


class PlaceholderLabelTests(unittest.TestCase):

    def test_placeholders(self):
        for label in ('', None, 'Not specified', 'Location not specified', 'TBA', 'tbd',
                      'Location: TBA', 'Location TBD.', 'To be announced', 'To Be Determined',
                      'Location to be announced', 'Location to be determined'):
            with self.subTest(label=label):
                self.assertTrue(merger.is_placeholder_location_label(label))
        for label in ('Online', 'Virtual', 'Zoom', 'Online (via Zoom)', 'NYC City Hall',
                      'TBA Brewing', 'Location will be announced in the Friday Newsletter',
                      'Off-site', 'Manhattan (exact location unspecified)', 'Various'):
            with self.subTest(label=label):
                self.assertFalse(merger.is_placeholder_location_label(label))

    def test_placeholder_label_takes_a_named_place(self):
        for stored in ('Location not specified', 'TBA', 'Not specified', ''):
            with self.subTest(stored=stored):
                replay = Replay([dict(LISTING, location_name='NYC City Hall')], [row(stored)])
                links, _ = replay.run()
                self.assertEqual(links, {1: 262775})
                self.assertEqual(label_updates(replay), ['NYC City Hall'])

    def test_incoming_placeholder_never_overwrites(self):
        for stored, incoming in (('Location not specified', 'TBA'), ('NYC City Hall', 'TBA'),
                                 ('TBD', 'Not specified'), ('Online', 'TBA')):
            with self.subTest(stored=stored, incoming=incoming):
                replay = Replay([dict(LISTING, location_name=incoming)], [row(stored)])
                replay.run()
                self.assertEqual(label_updates(replay), [])

    def test_empty_label_still_takes_a_placeholder(self):
        replay = Replay([dict(LISTING, location_name='TBA')], [row('')])
        replay.run()
        self.assertEqual(label_updates(replay), ['TBA'])

    def test_online_label_is_kept(self):
        replay = Replay([dict(LISTING, location_name='NYC City Hall')], [row('Online')])
        replay.run()
        self.assertEqual(label_updates(replay), [])


if __name__ == '__main__':
    unittest.main()
