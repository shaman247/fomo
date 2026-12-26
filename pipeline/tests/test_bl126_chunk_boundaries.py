"""BL126 (f): chunk cuts that separated a card from its date or its URL (run1211).

Count Basie (cr-151758) prints each card's date ABOVE its title with bullet
separators (`SUN • FEB 28 • 2PM`); the line read as no date, so the page learned
no card shape and the lead-in was never carried. GrowNYC (cr-152057) prints its
`EVENT DETAIL URL:` marker as the LAST line of each record; the size chunker
read it as a record start and carried it alone into the next chunk, so the 82nd
Street Greenmarket lost its URL.
"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import extractor as ex

MONTHS = ['JAN', 'FEB', 'MARCH', 'APRIL']
DAYS = ['SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT']


def basie_card(i):
    month = MONTHS[i % 4]
    date = (f'{DAYS[i % 7]} • {month} {i % 27 + 1} • 7:30PM' if i % 5
            else f'{month} {i % 27 + 1} & {i % 27 + 2} • 7:30PM')
    return (f'[ ![](https://venue.test/uploads/show-{i}-PREVIEW.jpg) ](https://venue.test/events/show-{i}/)\n'
            f'{date}\n'
            f'### [Show Number {i}](https://venue.test/events/show-{i}/)\n'
            f'[Buy Tickets](https://tickets.test/event/{i:06d}) {"x" * 120}\n')


def market(i):
    dates = '; '.join(f'Saturday, January {d}, 2027' for d in range(2, 30, 7))
    return (f'### Market {i} Greenmarket\nHours: 8:00 am - 2:00 pm\nSchedule: Year Round\n'
            f'Dates: {dates}\nMarket {i} Greenmarket, Manhattan, New York, NY (Active)\n'
            f'Coordinates: 40.{i:06d}, -73.9\n'
            f'EVENT DETAIL URL: https://markets.test/locations/market-{i}/')


class BulletDateLeadInTests(unittest.TestCase):
    def test_bullet_and_ampersand_dates_are_boundary_dates(self):
        for line in ('SUN • FEB 28 • 2PM', 'FRI • DEC 18 • 10PM', 'APRIL 7 & 8 • 7:30PM',
                     'MARCH 2 • 7:30PM', 'Jan 3 and 4'):
            self.assertTrue(ex._is_boundary_date_line(line), line)
        self.assertFalse(ex._is_boundary_date_line('May 5 and 6pm'))
        self.assertFalse(ex._is_boundary_date_line('Buy Tickets • Info'))

    def test_every_chunk_opens_with_its_first_card_date(self):
        content = ''.join(basie_card(i) for i in range(400))
        self.assertGreater(len(content), ex.MAX_CHUNK_CHARS * 2)
        self.assertEqual(ex._leadin_card_signature(content.split('\n')), ('h', 3, True))
        chunks, _ = ex.chunk_for_extraction(content)
        self.assertGreater(len(chunks), 2)
        for chunk in chunks[1:]:
            lines = [l for l in chunk.split('\n') if l.strip()]
            title = next(i for i, l in enumerate(lines) if l.startswith('### ['))
            self.assertTrue(any(ex._is_boundary_date_line(l) for l in lines[:title]),
                            lines[:title + 1])
        for chunk in chunks:
            self.assertLessEqual(len(chunk), ex.MAX_CHUNK_CHARS)
        titles = [l for c in chunks for l in c.split('\n') if l.startswith('### [')]
        self.assertEqual(len(titles), 400)


class MarkerLastRecordTests(unittest.TestCase):
    def test_trailing_marker_that_closes_a_record_stays_with_it(self):
        text = '\n'.join(market(i) for i in range(3))
        self.assertEqual(ex._split_trailing_record(text, 10000), (text, ''))

    def test_cut_after_the_last_closing_marker_carries_only_the_partial_record(self):
        # A learned card shape of another level (the page's events section)
        # leaves markers as the only record starts (cr-148974).
        text = '\n'.join(market(i) for i in range(3)) + '\n### Market 9 Greenmarket\nHours: 8:00 am'
        kept, carried = ex._split_trailing_record(text, 10000, card=('h', 2, False))
        self.assertTrue(kept.rstrip().endswith('/market-2/'))
        self.assertEqual(carried, '### Market 9 Greenmarket\nHours: 8:00 am')

    def test_marker_first_pages_still_carry_a_trailing_marker(self):
        text = ('EVENT DETAIL URL: https://feed.test/e/1\n### One\nMon, Jan 4\n'
                'EVENT DETAIL URL: https://feed.test/e/2\n### Two\nTue, Jan 5\n'
                'EVENT DETAIL URL: https://feed.test/e/3\n')
        kept, carried = ex._split_trailing_record(text, 10000)
        self.assertEqual(carried.strip(), 'EVENT DETAIL URL: https://feed.test/e/3')
        self.assertTrue(kept.rstrip().endswith('Tue, Jan 5'))

    def test_no_record_loses_its_marker(self):
        page = '\n'.join(market(i) for i in range(200)) + '\n\nhttps://markets.test/events/\n# Events\n' + 'Footer text.\n' * 50
        chunks = ex.chunk_content_by_size(page, ex.MAX_CHUNK_CHARS)
        self.assertGreater(len(chunks), 2)
        for chunk in chunks:
            self.assertFalse(chunk.lstrip().startswith('EVENT DETAIL URL'), chunk[:80])
            for i in range(200):
                if f'### Market {i} Greenmarket\n' in chunk:
                    self.assertIn(f'/market-{i}/', chunk)


if __name__ == '__main__':
    unittest.main()
