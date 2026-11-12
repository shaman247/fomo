"""Keep ISO-datetime session continuations when a large calendar is chunked."""
from datetime import date, datetime, timedelta
from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import extractor


class IsoScheduleCoverageTests(unittest.TestCase):
    def test_plain_iso_session_continuation_is_not_navigation(self):
        chunk = (
            '- 2027-02-02T07:15:00-05:00 – 2027-02-02T08:00:00-05:00; '
            'session 12345; https://example.org/s/12345; teacher: Teacher A; '
            'room: Studio One; membership required: False\n'
            '- 2027-02-03T09:00:00-05:00 – 2027-02-03T10:00:00-05:00; '
            'session 12346; https://example.org/s/12346'
        )
        kept, pruned = extractor.prune_chunks([chunk], date(2026, 11, 11))
        self.assertEqual(kept, [chunk])
        self.assertEqual(pruned, [])

    def test_large_single_series_retains_every_session_after_chunking(self):
        first = datetime(2026, 11, 11, 8)
        rows = ['### [Reformer class](https://example.org/s/0)', 'Venue: Studio One']
        for session in range(400):
            start = first + timedelta(hours=session * 3)
            end = start + timedelta(hours=1)
            rows.append(
                f'- {start.isoformat()}-05:00 – {end.isoformat()}-05:00; '
                f'session {session}; https://example.org/s/{session}; '
                'teacher: Teacher A; room: Studio One; '
                'price: 40 USD; course enrollment: False; membership required: False'
            )
        raw = '\n'.join(rows)
        chunks, _ = extractor.chunk_for_extraction(raw)
        self.assertGreater(len(chunks), 1)
        kept, _ = extractor.prune_chunks(chunks, date(2026, 11, 11))
        self.assertEqual(set(re.findall(r'session (\d+)', '\n'.join(kept))),
                         {str(i) for i in range(400)})

    def test_bookkeeping_timestamp_remains_navigation(self):
        self.assertTrue(extractor.chunk_is_chrome_only(
            '{"title":"Gift Card","created_at":"2026-11-11T08:00:00-05:00"}'
        ))
        self.assertTrue(extractor.chunk_is_chrome_only('Menu\nAbout\nDonate'))


if __name__ == '__main__':
    unittest.main()
