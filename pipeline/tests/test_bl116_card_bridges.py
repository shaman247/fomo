"""A card's date block stays with its title across chunk cuts (BL116, 2026-12-04)."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import extractor as ex
from extractor import carry_boundary_context

class DateLineShapes(unittest.TestCase):
    def test_new_date_and_time_shapes(self):
        for text in ('11:00AM ET', '7 pm EST', '7:00 pm - 8:30 pm ET'):
            with self.subTest(text):
                self.assertTrue(ex._is_leadin_line(text))
        for text in ('November 28–29', 'November 27, 28, 29', 'Jan 5 - Jan 22',
                     'Oct 14 to Nov 4, 2026', '  * Wed  9 ', 'Sat 10', 'Sun, Dec 13'):
            with self.subTest(text):
                self.assertTrue(ex._is_boundary_date_line(text))
        for text in ('Monster 5', 'Friends 2', '7pm etc', 'Room 2026'):
            with self.subTest(text):
                self.assertFalse(ex._is_boundary_date_line(text))

    def test_escaped_parentheses_in_a_link_title_leave_no_text(self):
        line = ('[![A drawing](https://cdn.test/a.jpg)](https://art-club.example/x/ '
                '"Seth Harris Art \\(4\\)")')
        self.assertEqual(ex._boundary_text(line), '')
        self.assertTrue(ex._is_link_only(line))
        self.assertEqual(ex._boundary_text('[](Javascript:%20void\\(0\\); "Share")'), '')


class GuardTests(unittest.TestCase):
    def test_a_strip_of_day_links_casts_no_vote(self):
        # NYBG: `Nov. 30` / `Tuesday` / `Dec. 1` / `Wednesday` ... above
        # a heading is a calendar strip, not a card's date block.
        lines = ['Nov. 30', 'Tuesday', 'Dec. 1', 'Wednesday', 'Dec. 2', 'Thursday',
                 '## Events on Monday, November 30, 2026', '### [Show](https://x.test/1)']
        self.assertEqual(ex._opening_signatures(lines, 1), [])
        self.assertEqual(ex._opening_signatures(['Dec. 2', 'Thursday', '### [Show](https://x.test/1)'], 1),
                         [('h', 3, True)])

    def test_call_to_action_links_are_not_card_titles(self):
        # Safe Harbors: every date leads `[Event Details](…)`.
        page = '\n'.join(f'**Show {i}**\nNov {i + 1}, 2026\n7:00 pm - 8:00 pm\n'
                         f'[Event Details](https://x.test/{i})\nA show.\n' for i in range(8))
        self.assertIsNone(ex._leadin_card_signature(page.split('\n')))

    def test_link_titles_need_dates_on_most_of_them(self):
        # NYBG: two dated links in a mini calendar, hundreds of undated
        # instructor links in the course list.
        dated = '\n'.join(f'Dec {i + 1}\n[Talk {i}](https://x.test/t{i})' for i in range(2))
        undated = '\n'.join(f'### Course {i}\nAbout it.\n[Teacher {i}](https://x.test/p{i})'
                            for i in range(20))
        self.assertIsNone(ex._leadin_card_signature((dated + '\n' + undated).split('\n')))
        many = '\n'.join(f'Dec {i + 1}\nClass\n![](https://x.test/{i}.jpg)\n'
                         f'[Talk {i}](https://x.test/t{i} "Talk {i}")\nRoom A' for i in range(10))
        self.assertEqual(ex._leadin_card_signature(many.split('\n')), ('l',))

    def test_unreadable_nearer_date_blocks_the_governing_header(self):
        # Union County: `November 22` led an earlier card; the card cut
        # off at the boundary has its own date block in a form the module cannot
        # read, so `November 22` must not be copied onto it.
        cards = '\n'.join(f'November {20 + i}\n6 pm\nCONCERT\n##### Concert {i}\nA concert.\n'
                          for i in range(3))
        prev = cards + '\nThru Dec 20 and Jan 3\n7 pm Fri/Sat\nTHEATRE'
        nxt = '##### The Play\nA play.\nThe Theatre\n'
        out = carry_boundary_context([prev, nxt])
        self.assertEqual(out[1], nxt)
        # With a readable date the block itself is copied.
        prev2 = cards + '\nNovember 28–29\nTHEATRE'
        self.assertTrue(carry_boundary_context([prev2, nxt])[1].startswith('November 28–29\n##### The Play'))


if __name__ == '__main__':
    unittest.main()
