"""Dates printed above their cards stay with those cards across chunk cuts (BL11)."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from extractor import carry_boundary_context, chunk_for_extraction

class TrailingDatePagesAreUntouched(unittest.TestCase):
    def test_card_own_date_under_its_title_is_not_carried(self):
        cards = '\n'.join(f'### [Show {i}](https://example.test/{i})\n'
                          f'Fri, September {i + 4}, 2026\n'
                          'A description of the show.\n' for i in range(6))
        chunks = [c for c in cards.split('\n\n')]
        self.assertEqual(carry_boundary_context(chunks), chunks)


class SyntheticLeadInTests(unittest.TestCase):
    def _cards(self, n):
        return '\n'.join(f'Sat, Oct {i + 1}, 2026\n![](https://img.test/{i}.jpg)\n'
                         f'### [Show {i}](https://example.test/{i})\n'
                         'Body text for this show. ' * 3 + '\n' for i in range(n))

    def test_section_header_reaches_mid_day_cards(self):
        # One day heading governs several cards (Roxy, GreenThumb, Grolier).
        content = '## Saturday, October 3, 2026\n' + '\n'.join(
            f'7:{i}0PM  [Buy](https://t.test/{i})\n### Film {i}\nA film. ' * 4 + '\n'
            for i in range(8)) + '\n## Sunday, October 4, 2026\n' + '\n'.join(
            f'8:{i}0PM  [Buy](https://t.test/s{i})\n### Late {i}\nA film. ' * 4 + '\n'
            for i in range(8))
        chunks, _ = chunk_for_extraction(content, max_chars=1500)
        self.assertGreater(len(chunks), 2)
        for chunk in chunks:
            first_title = next((l for l in chunk.split('\n') if l.startswith('### ')), None)
            if first_title is None:
                continue
            head = chunk[:chunk.index(first_title)]
            self.assertTrue('October 3' in head or 'October 4' in head, chunk[:200])

    def test_dangling_date_is_copied_only_onto_a_card(self):
        listing = self._cards(6)
        onto_card = [listing + 'Sat, Oct 20, 2026',
                     '### [Show 20](https://example.test/20)\nBody text.']
        self.assertTrue(carry_boundary_context(onto_card)[1].startswith('Sat, Oct 20, 2026\n'))
        # A footer heading has another shape (level 2, unlinked) than the cards.
        onto_footer = [listing + 'Sat, Oct 20, 2026',
                       '## Supported By\n[Sponsor](https://sponsor.test)']
        self.assertEqual(carry_boundary_context(onto_footer), onto_footer)

    def test_small_or_single_chunk_pages_are_unchanged(self):
        content = self._cards(2)
        self.assertEqual(chunk_for_extraction(content), ([content], 'single'))
        self.assertEqual(carry_boundary_context([content]), [content])


if __name__ == '__main__':
    unittest.main()
