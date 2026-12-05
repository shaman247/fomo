#!/usr/bin/env python
"""BL103: ISO datetimes count toward the occurrence budget.

`_DATE_TOKEN_RE`'s ISO arm needs a word boundary after the day, and
"2026-11-20T09:30" has none, so the rollout / Momence plugins' session lines
counted 0 and `cap_occurrences_per_chunk` never split those pages.
Measured 2026-11-24 over 5,935 processed captures from 14 days: 264 carry ISO
datetimes and 8 (7 sites) now chunk differently, all with 274-508 dates in one
chunk (Humanitix, Harlem Pilates, HealHaus, Suryaside, Everyone Yoga, ...).
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import extractor


class IsoListedDatesTest(unittest.TestCase):
    def test_iso_datetime_counts_once(self):
        self.assertEqual(1, extractor.count_listed_dates('Starts 2026-11-20T09:30:00-05:00'))
        self.assertEqual(2, extractor.count_listed_dates(
            '"start":"2026-10-01T18:30" "end":"2026-10-08T18:30"'))

    def test_plain_iso_date_still_counts_once(self):
        self.assertEqual(1, extractor.count_listed_dates('On 2026-11-20 at 9:30am'))

    def test_iso_in_url_counts_once(self):
        text = 'See https://example.org/e?start=2026-11-20T09:30:00&end=2026-11-20T10:30:00'
        self.assertEqual(1, extractor.count_listed_dates(text))

    def test_shared_token_pattern_unchanged(self):
        """Paragraph dedupe, pruning and card learning keep their old count."""
        self.assertEqual(0, extractor.count_date_tokens('2026-11-20T09:30:00'))

    def test_budget_now_splits_an_iso_session_page(self):
        cards = []
        for n in range(6):
            sessions = '\n'.join(f'- 2026-12-{d:02d}T{h:02d}:00:00-05:00'
                                 for d in range(1, 29) for h in (9, 12))
            cards.append(f'## Class {n}\n{sessions}\n')
        page = '\n'.join(cards)
        self.assertGreater(extractor.count_listed_dates(page), extractor.OCCURRENCE_BUDGET_PER_CHUNK)
        pieces = extractor.cap_occurrences_per_chunk([page])
        self.assertGreater(len(pieces), 1)
        for piece in pieces:
            self.assertLessEqual(extractor.count_listed_dates(piece),
                                 extractor.OCCURRENCE_BUDGET_PER_CHUNK)


if __name__ == '__main__':
    unittest.main()
