"""BL102 follow-up: every name-keyed merge path keeps symbol-graded levels apart.

Everyone Yoga (w6454, cr 144896, 2026-11-20): "Rebuild Class (Mat Pilates 🔥🔥)" created
333016 and "… 🔥🔥🔥" then joined it with no log line. `normalize_name_for_dedup` drops
emoji, and two paths compared only that key:

- `find_best_match`'s exact-name, no-date-overlap bucket (a weekly program whose
  dates lapsed): the 🔥🔥🔥 Saturdays never overlap the 🔥🔥 Thursdays, so the
  just-created 🔥🔥 row was an "exact" match;
- the dismissed-pair home evidence (`_source_identity_counts`): 325590's "🔥" sources
  at the venue counted as the home of the 🔥🔥 and 🔥🔥🔥 listings, so they skipped
  their own level's rows ("its listing belongs to [325590]").

The title-holder route (BL88) now also skips a holder of another level.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_bl96_hidden_head import Replay, VENUE

L1 = 'Rebuild Class (Mat Pilates 🔥)'
L2 = 'Rebuild Class (Mat Pilates 🔥🔥)'
L3 = 'Rebuild Class (Mat Pilates 🔥🔥🔥)'
MOM = 'https://momence.com/s/'


def listing(ce, name, page, days, clock):
    return {'id': ce, 'name': name, 'url': f'{MOM}{page}', 'location_name': 'Everyone Yoga NYC',
            'occurrences': [(d, clock) for d in days]}


THU = (1, 8, 15)   # day offsets of the 🔥🔥 sessions
SAT = (3, 10, 17)  # 🔥🔥🔥 sessions, never on a 🔥🔥 date
WED = (6, 13)      # 🔥


class LevelPathTests(unittest.TestCase):

    def test_no_overlap_exact_bucket_keeps_levels_apart(self):
        # The 🔥🔥 row (as 333016 was once 1800724 created it) runs Thursdays; the
        # 🔥🔥🔥 listing runs Saturdays, so only the no-overlap bucket could reach it.
        lvl2 = {'id': 333016, 'name': L2, 'slots': [(d, '10am') for d in THU],
                'urls': [f'{MOM}143078989'], 'suppressed': False, 'archived': False}
        links, _ = Replay([listing(3, L3, 143079102, SAT, '8:45am')], [lvl2]).run()
        self.assertEqual(links, {3: f'NEW:{L3}'})

    def test_no_overlap_exact_bucket_still_takes_the_same_level(self):
        row = {'id': 500, 'name': L3, 'slots': [(24, '8:45am')], 'urls': [],
               'suppressed': False, 'archived': False}
        links, _ = Replay([listing(3, L3, 143079102, SAT, '8:45am')], [row]).run()
        self.assertEqual(links, {3: 500})

    def test_dismissed_home_ignores_another_levels_sources(self):
        # 325590 (🔥) is dismissed against the 🔥🔥🔥 row 325594; its sources are
        # titled "🔥" at the same venue. The 🔥🔥🔥 listing must reach 325594.
        lvl1 = {'id': 325590, 'name': f'{L1}: Caroline Sherwood', 'slots': [(d, '4pm') for d in WED],
                'urls': [f'{MOM}143075629'], 'suppressed': False, 'archived': False}
        lvl3 = {'id': 325594, 'name': f'{L3}: Amelia Heintzelman',
                'slots': [(d, '8:45am') for d in SAT], 'urls': [f'{MOM}143079101'],
                'suppressed': False, 'archived': False}
        replay = Replay([listing(3, L3, 143079102, SAT, '8:45am')], [lvl1, lvl3],
                        dismissed=[(325590, 325594)],
                        sources={325590: [(f'{MOM}143075629', L1, VENUE)],
                                 325594: [(f'{MOM}143079101', f'{L3}: Amelia Heintzelman',
                                           VENUE)]})
        links, out = replay.run()
        self.assertNotIn('Dismissed-pair veto', out)
        self.assertEqual(links, {3: 325594})

    def test_dismissed_home_same_level_still_vetoes(self):
        # Control: a home whose sources carry the listing's own level still vetoes.
        lvl3_home = {'id': 600, 'name': L3, 'slots': [(24, '8:45am')], 'urls': [],
                     'suppressed': False, 'archived': False}
        other = {'id': 601, 'name': f'{L3}: Amelia Heintzelman',
                 'slots': [(d, '8:45am') for d in SAT], 'urls': [],
                 'suppressed': False, 'archived': False}
        replay = Replay([listing(3, L3, 143079102, SAT, '8:45am')], [lvl3_home, other],
                        dismissed=[(600, 601)],
                        sources={600: [(f'{MOM}143079102', L3, VENUE)]})
        _links, out = replay.run()
        self.assertIn('Dismissed-pair veto', out)


if __name__ == '__main__':
    unittest.main()
