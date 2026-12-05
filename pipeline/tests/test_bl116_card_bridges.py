"""A card's date block stays with its title across chunk cuts (BL116, 2026-12-04).

Center for Jewish History (cr148013) prints `Sun, Dec 13` / `11:00AM ET` / `walking
tour` / `#### [Title](…)`; Salmagundi (cr148032) prints `[](…)` / `Class` / `Jan 5` /
image / `[Title](… "Title")`; Union County (cr145205) prints `November 28–29` /
`Sat. at 8 pm | Sun. at 2 pm` / `THEATRE` / `##### Title`. None of the three learned
a card shape before, so chunk cuts fell between the date block and the title. The
fixtures are trimmed real captures (`fixtures/bl116_card_bridges.json`).
"""
from collections import Counter
import json
from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import extractor as ex
from extractor import carry_boundary_context, chunk_for_extraction

FIXTURES = json.loads((Path(__file__).parent / 'fixtures' / 'bl116_card_bridges.json')
                      .read_text(encoding='utf-8'))

CASES = {
    'cjh_cr148013': (re.compile(r'^#### \['), ('h', 4, True)),
    'salmagundi_cr148032': (re.compile(r'^\[[^\]]+\]\(https'), ('l',)),
    'union_county_cr145205': (re.compile(r'^##### '), ('h', 5, False)),
}


def titled_dates(key):
    """(title line index, nearest date line index above it) for every card."""
    lines = FIXTURES[key].split('\n')
    pattern = CASES[key][0]
    out = []
    for i, line in enumerate(lines):
        if pattern.match(line):
            for j in range(i - 1, max(-1, i - 7), -1):
                if ex._is_boundary_date_line(lines[j]):
                    out.append((i, j))
                    break
    return lines, out


def separated(key, cap):
    """Titles whose chunk does not carry their date line in the 7 lines above them."""
    lines, cards = titled_dates(key)
    chunks, _ = chunk_for_extraction(FIXTURES[key], max_chars=cap)
    split = [c.split('\n') for c in chunks]
    bad = []
    for i, j in cards:
        title = lines[i]
        occurrence = lines[:i].count(title)
        seen = 0
        for rows in split:
            hits = [k for k, row in enumerate(rows) if row == title]
            if seen + len(hits) > occurrence:
                k = hits[occurrence - seen]
                if lines[j].strip() not in [r.strip() for r in rows[max(0, k - 7):k]]:
                    bad.append(title[:60])
                break
            seen += len(hits)
    return bad, len(cards)


class RealCaptureTests(unittest.TestCase):
    def test_pages_learn_their_card_shape(self):
        for key, (_, card) in CASES.items():
            with self.subTest(key):
                self.assertEqual(ex._leadin_card_signature(FIXTURES[key].split('\n')), card)

    def test_every_title_keeps_its_date_block(self):
        # Before the change these caps cut 3/9, 14/96 and 3/9 (at 2,500) and
        # 4/9, 6/96 and 2/9 (at 4,000) cards away from their dates.
        for key in CASES:
            for cap in (2500, 4000):
                with self.subTest(key=key, cap=cap):
                    bad, total = separated(key, cap)
                    self.assertGreater(total, 8)
                    self.assertEqual(bad, [])

    def test_no_content_lost_no_title_duplicated_and_cap_respected(self):
        for key in CASES:
            for cap in (2500, 4000):
                with self.subTest(key=key, cap=cap):
                    content = FIXTURES[key]
                    chunks, _ = chunk_for_extraction(content, max_chars=cap)
                    self.assertTrue(all(len(c) <= cap for c in chunks))
                    # A line longer than a chunk is split by _split_long_line.
                    source = Counter(l.strip() for l in content.split('\n')
                                     if l.strip() and len(l) < 1500)
                    out = Counter(l.strip() for c in chunks for l in c.split('\n') if l.strip())
                    self.assertEqual(source - out, Counter(), 'source lines lost')
                    long_lines = [l for l in content.split('\n') if len(l) >= 1500]
                    extra = [l for l in out - source if not any(l in x for x in long_lines)]
                    self.assertTrue(all(ex._is_leadin_line(l) for l in extra), extra)

    def test_cjh_walking_tour_opens_on_its_date_block(self):
        chunks, _ = chunk_for_extraction(FIXTURES['cjh_cr148013'], max_chars=4000)
        chunk = next(c for c in chunks if '#### [Yiddish Theater Walking Tour' in c)
        head = chunk[:chunk.index('#### [Yiddish Theater Walking Tour')]
        self.assertIn('Sun, Dec 13\n11:00AM ET', head)
        self.assertIn('walking tour', head)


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
        line = ('[![A drawing](https://cdn.test/a.jpg)](https://salmagundi.org/x/ '
                '"Seth Harris Art \\(4\\)")')
        self.assertEqual(ex._boundary_text(line), '')
        self.assertTrue(ex._is_link_only(line))
        self.assertEqual(ex._boundary_text('[](Javascript:%20void\\(0\\); "Share")'), '')


class GuardTests(unittest.TestCase):
    def test_a_strip_of_day_links_casts_no_vote(self):
        # NYBG cr148966: `Nov. 30` / `Tuesday` / `Dec. 1` / `Wednesday` ... above
        # a heading is a calendar strip, not a card's date block.
        lines = ['Nov. 30', 'Tuesday', 'Dec. 1', 'Wednesday', 'Dec. 2', 'Thursday',
                 '## Events on Monday, November 30, 2026', '### [Show](https://x.test/1)']
        self.assertEqual(ex._opening_signatures(lines, 1), [])
        self.assertEqual(ex._opening_signatures(['Dec. 2', 'Thursday', '### [Show](https://x.test/1)'], 1),
                         [('h', 3, True)])

    def test_call_to_action_links_are_not_card_titles(self):
        # Safe Harbors w2451: every date leads `[Event Details](…)`.
        page = '\n'.join(f'**Show {i}**\nNov {i + 1}, 2026\n7:00 pm - 8:00 pm\n'
                         f'[Event Details](https://x.test/{i})\nA show.\n' for i in range(8))
        self.assertIsNone(ex._leadin_card_signature(page.split('\n')))

    def test_link_titles_need_dates_on_most_of_them(self):
        # NYBG cr148966: two dated links in a mini calendar, hundreds of undated
        # instructor links in the course list.
        dated = '\n'.join(f'Dec {i + 1}\n[Talk {i}](https://x.test/t{i})' for i in range(2))
        undated = '\n'.join(f'### Course {i}\nAbout it.\n[Teacher {i}](https://x.test/p{i})'
                            for i in range(20))
        self.assertIsNone(ex._leadin_card_signature((dated + '\n' + undated).split('\n')))
        many = '\n'.join(f'Dec {i + 1}\nClass\n![](https://x.test/{i}.jpg)\n'
                         f'[Talk {i}](https://x.test/t{i} "Talk {i}")\nRoom A' for i in range(10))
        self.assertEqual(ex._leadin_card_signature(many.split('\n')), ('l',))

    def test_unreadable_nearer_date_blocks_the_governing_header(self):
        # Union County cr145205: `November 22` led an earlier card; the card cut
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
