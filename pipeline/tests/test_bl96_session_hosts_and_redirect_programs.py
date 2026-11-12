"""BL96 follow-ups: an untitled multi-host group, and a redirect onto another program.

1. Harlem Pilates (w6438, crawl_result 141700) lists each class per instructor
   ("Signature (Mat/Tower/Reformer): Piper O.") and, further out, the same
   class with mixed instructors as ONE untitled crawl_event whose
   `session_details` variants each name their instructor. The untitled group
   joined Piper O.'s row 325273 (ce 1756441) and a row holding "…: Adia E."
   at 129th (ce 1756447); both were split by hand on 2026-11-12.
   `session_host_veto` keeps such a group off a row titled for one host that
   leads only some of its sessions.

2. Brooklyn Museum (w295): "Manga Mornings" (6 Saturdays 10am) followed the
   dedupe redirect 240848 -> 219048 "Member Mornings: Art of Manga" because
   the survivor ran every one of its slots (`redirect_survivor_covers` waives
   the same-capture veto), although a sibling listing of the survivor's own
   title held 219048. `redirect_cover_is_own_program` limits the waiver to a
   single night or a title that starts like the survivor's.

The session_details texts are the stored ones, trimmed.
"""
import sys
import unittest
from contextlib import ExitStack
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import merger
import test_bl96_grouped_slot_titles as bl96
import test_redirect_loser_release as redirect_release

SIGNATURE = 'Signature (Mat/Tower/Reformer)'
CLASS = ('An all-levels class integrates mat, tower, and reformer exercises at a deliberate '
         'pace. Grip socks are required. Instructor: {}; $40; no course enrollment or '
         'membership required.')


def group_raw(*hosts, text=CLASS):
    return {'session_details': [
        {'description': text.format(host), 'sublocation': '',
         'sessions': [{'start_date': '2027-01-16', 'start_time': '1pm', 'url': f'm.com/s/{i}'}]}
        for i, host in enumerate(hosts)]}


# ce 1756441: five variants, Piper O. leads one of them.
HARLEM_117 = group_raw('Skylar S.', 'Taylor C.', 'Adia E.', 'Piper O.', 'Shannen M.')


class SessionHostVetoTests(unittest.TestCase):

    def test_group_stays_off_a_row_for_one_of_its_hosts(self):
        veto = merger.session_host_veto
        self.assertEqual(veto(SIGNATURE, f'{SIGNATURE}: Piper O.', HARLEM_117), 'session-host')
        # 129th: the group joined the row already holding "…: Adia E." under
        # another class head ("Flow …"); the host evidence is the same.
        self.assertEqual(veto(SIGNATURE, 'Flow (Mat/Tower/Reformer): Adia E.',
                              group_raw('Jessie H.', 'Corrie N.', 'Adia E.')), 'session-host')
        # Stored JSON string, co-hosts before the host.
        raw = group_raw('Ana B., Piper O.', 'Skylar S.')
        self.assertEqual(veto(SIGNATURE, f'{SIGNATURE}: Piper O.', merger.json.dumps(raw)),
                         'session-host')
        # Saturday Night Swings (w1248): one month with George Gee, one band TBA.
        swing = {'session_details': [
            {'description': 'Monthly swing dance hosted by Prohibition Productions & YSBD with '
                            'George Gee Swing All Stars; free lesson at 7:15pm.'},
            {'description': 'Monthly swing dance hosted by Prohibition Productions & YSBD with '
                            'live swing bands (December band TBA); free lesson at 7:15pm.'}]}
        self.assertEqual(veto('Saturday Night Swings!', 'Sat. Night Swings at YSBD: George Gee',
                              swing), 'session-host')

    def test_without_per_session_host_evidence_nothing_changes(self):
        veto = merger.session_host_veto
        cases = [
            # The row's host leads none, or all, of the group's sessions.
            (SIGNATURE, f'{SIGNATURE}: Or R.', HARLEM_117),
            (SIGNATURE, f'{SIGNATURE}: Piper O.', group_raw('Piper O.', 'Piper O. ')),
            # One variant only; no session_details at all.
            (SIGNATURE, f'{SIGNATURE}: Piper O.', group_raw('Piper O.')),
            (SIGNATURE, f'{SIGNATURE}: Piper O.', {'url_sessions': {}}),
            (SIGNATURE, f'{SIGNATURE}: Piper O.', None),
            # The incoming listing is titled itself (forward shape, BL96 titled-slot).
            (f'{SIGNATURE}: Skylar S.', f'{SIGNATURE}: Piper O.', HARLEM_117),
            # Session labels and lower-case taglines are not hosts.
            (SIGNATURE, f'{SIGNATURE} - Session 2', HARLEM_117),
            (SIGNATURE, f'{SIGNATURE}: a weekly class', HARLEM_117),
        ]
        for name, candidate, raw in cases:
            with self.subTest(candidate=candidate, raw=str(raw)[:60]):
                self.assertIsNone(veto(name, candidate, raw))

    def test_topic_suffixes_without_a_host_cue_are_left_alone(self):
        # 2026-11-12 scan: book, film, talk and place suffixes in groups whose
        # variants name them without a host cue.
        books = {'session_details': [
            {'description': "Join Lisa, Readers' Services Librarian, for a discussion of the "
                            'novel My Friends by Fredrik Backman.'},
            {'description': 'Join Jenn, Media Engagement Librarian, for a discussion of the '
                            "novel The Marriage Portrait by Maggie O'Farrell."}]}
        self.assertIsNone(merger.session_host_veto(
            'Afternoon Book Discussion', 'Afternoon Book Discussion: The Marriage Portrait', books))
        park = {'session_details': [
            {'description': 'Join the West Harlem Art Fund at St.'},
            {'description': 'Join the West Harlem Art Fund at St. Nicholas Park for solar viewing.'}]}
        self.assertIsNone(merger.session_host_veto(
            'Sungazing with West Harlem Art Fund', 'Solar Observing: St. Nicholas Park', park))
        run = {'session_details': [{'description': 'Free weekly group run focused on speed work.'},
                                   {'description': 'No description available.'}]}
        self.assertIsNone(merger.session_host_veto(
            'Tuesdays 6am | Central Park', 'New York Flyers: Speed Work', run))


class SessionHostMergeTests(unittest.TestCase):
    """The veto in `merge_crawl_events` (BL96 replay harness, one venue)."""

    def merge(self):
        row = {'id': 700, 'name': f'{SIGNATURE}: Piper O.',
               'slots': [['2026-11-14', '11am'], ['2026-11-21', '11am']],
               'urls': ['https://momence.com/s/1', 'https://momence.com/s/2'],
               'sources': [{'raw_data': {'urls': ['https://momence.com/s/1']}}]}
        listing = {'id': 1, 'name': SIGNATURE, 'url': 'https://momence.com/s/9',
                   'occurrences': [['2026-11-21', '1pm'], ['2026-11-22', '5:15pm']],
                   'raw_data': HARLEM_117}
        return bl96.Replay([listing], [row]).run()

    def test_untitled_group_gets_its_own_row(self):
        links, out = self.merge()
        self.assertEqual(links, {1: f'NEW:{SIGNATURE}'})
        self.assertIn('Grouped-slot veto (session-host)', out)

    def test_without_the_veto_it_joined_the_host_row(self):
        with patch.object(merger, 'session_host_veto', return_value=None):
            links, _ = self.merge()
        self.assertEqual(links, {1: 700})


class RedirectOwnProgramTests(unittest.TestCase):
    SATURDAYS = [(date(2026, 11, 21) + timedelta(days=7 * i), '10am') for i in range(6)]

    def test_waived_routes_in_the_run_logs(self):
        own = merger.redirect_cover_is_own_program
        # The four own-program routes of the last 30 days keep the waiver.
        for name, survivor in [
                ('Safaera Saturdays', "Safaera Saturdays @ The Delancey's Lower Level"),
                ('Loco Carnaval: TBA', 'Loco Carnaval Sundays'),
                ('Jazz and Draw: featuring the Sohei Narita Band',
                 'Jazz & Draw with the Sohei Narita Band'),
                ('Sunday Skate Club feat. Sissies of Mercy - Club Flush: SIDESTREETS (skate)',
                 'Sunday Skate Club')]:
            with self.subTest(name=name):
                self.assertTrue(own(name, survivor, self.SATURDAYS))
        # A single night of any title keeps it (Y2K Thanksgiving Saturday,
        # "LOCAL LEGENDS: …" / "La Gasolina … Thanksgiving Weekend").
        self.assertTrue(own('The Y2K Thanksgiving Parrty at the Legendary Mehanata Bar',
                            'The 2000s Forever Parrty by THE Y2K Parrty - Saturdays at Mehanata NYC',
                            self.SATURDAYS[:1]))
        # Another program in the same weekly slot does not.
        self.assertFalse(own('Manga Mornings', 'Member Mornings: Art of Manga', self.SATURDAYS))
        self.assertTrue(own('Manga Mornings', 'Member Mornings: Art of Manga', self.SATURDAYS[:1]))

    def test_merge_releases_another_program_despite_covering_slots(self):
        """Same harness as the 11-08 covers test: the survivor runs the slot."""
        harness = redirect_release.SameCaptureOnSurvivorMergeTests('test_without_the_veto_the_survivor_takes_it_as_before')
        with ExitStack() as stack:
            stack.enter_context(patch.object(merger, 'redirect_cover_is_own_program',
                                             return_value=False))
            links, result = harness.run_merge(survivor_days=0)
        self.assertNotIn((redirect_release.SURVIVOR, redirect_release.CE), links)
        self.assertNotIn((redirect_release.DUP, redirect_release.CE), links)
        self.assertEqual(result, (1, 0))  # a visible event of its own


if __name__ == '__main__':
    unittest.main()
