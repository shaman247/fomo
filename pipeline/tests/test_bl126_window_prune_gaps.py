"""BL126 (d): far-future chunks the beyond-window pruner kept in run1211.

Each shape is trimmed from a run1211 packet: a TicketWeb record's `onsaleDate`
(Brownstone Jazz cr-152017), a Posh plugin card dated only by a plain-text ISO
datetime (cr-152056), and MoMA tour cards (cr-152171) whose photo alt text
carries a "36 1/2" canvas size and a past photo-credit date.
"""
from datetime import date
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import extractor as ex

TODAY = date(2026, 12, 11)  # horizon = today + 90 + 30 = 2027-04-10


def ticketweb(start, onsale='2026-11-05T21:30:00Z'):
    return (
        '### [BrownstoneJAZZ FEST CONCERT SERIES](https://www.ticketweb.com/event/x/14423374)\n\n'
        'Local date/time in America/New_York: {"startDate": "%sT19:30:00-04:00", '
        '"endDate": "%sT20:45:00-04:00"}\n\nOfficial venue calendar record:\n'
        '{"title": "BrownstoneJAZZ FEST CONCERT SERIES", "dates": {"dateDisplay": "showDateTime", '
        '"startDate": "%sT23:30:00Z", "onsaleDate": "%s", "spanMultipleDays": false}}\n\n'
        % (start, start, start, onsale))


def posh(start):
    return ('  * ### [Weekly Party at the Bar | 18+](https://posh.vip/e/weekly-party-%s-22-0)\n'
            '**start: %sT22:00:00.000Z** (timezone: America/New_York)\n'
            'venue: Some Bar\naddress: 113 Example St, New York, NY 10002, USA\n' % (start, start))


def moma(day, credit='July 5, 2026', size='27 × 36 1/2&#34;'):
    return ('  * ##  %s \n    * [ Before-Hours Tours  \nwith an Art Historian 9:30–10:30 a.m. '
            'MoMA, Floor 5 Gallery experience ![A MoMA gallery tour. Photo: A. Photographer. '
            'Still Life with Apples. Oil on canvas, %s \\(68.6 × 92.7 cm\\). The Museum of '
            'Modern Art, New York, %s](https://www.moma.org/d/assets/W1s/tour.jpg?sha=45d5) ]'
            '(https://www.moma.org/calendar/events/10165)\n' % (day, size, credit))


class OnsaleStampTests(unittest.TestCase):
    def test_onsale_date_does_not_hold_a_far_future_chunk(self):
        chunk = ''.join(ticketweb(d) for d in ('2027-05-01', '2027-05-08', '2027-05-23'))
        self.assertTrue(ex.chunk_is_beyond_window(chunk, TODAY))

    def test_in_window_show_still_keeps(self):
        chunk = ''.join(ticketweb(d) for d in ('2027-05-01', '2027-01-08', '2027-05-23'))
        self.assertFalse(ex.chunk_is_beyond_window(chunk, TODAY))

    def test_sale_keys_are_bookkeeping_not_schedule(self):
        for key in ('onsaleDate', 'presaleStartDate', 'offsaleDate', 'announceDate'):
            self.assertTrue(ex._JSON_BOOKKEEPING_KEY_RE.search(key), key)
        for key in ('startDate', 'endDate', 'start_time', 'doorsTime'):
            self.assertFalse(ex._JSON_BOOKKEEPING_KEY_RE.search(key), key)

    def test_onsale_only_json_is_not_a_schedule_date(self):
        self.assertEqual(ex._json_dates('{"onsaleDate": "2026-11-05T21:30:00Z"}'), [])


class IsoDatetimeTextTests(unittest.TestCase):
    def test_posh_far_future_cards_prune(self):
        chunk = ''.join(posh(d) for d in ('2027-04-20', '2027-04-27', '2027-05-04'))
        self.assertTrue(ex.chunk_is_beyond_window(chunk, TODAY))

    def test_posh_in_window_card_keeps(self):
        chunk = ''.join(posh(d) for d in ('2027-04-20', '2026-12-26', '2027-05-04'))
        self.assertFalse(ex.chunk_is_beyond_window(chunk, TODAY))

    def test_posh_cards_inside_the_buffer_keep(self):
        chunk = ''.join(posh(d) for d in ('2027-03-19', '2027-03-26', '2027-04-08'))
        self.assertFalse(ex.chunk_is_beyond_window(chunk, TODAY))


class ImageAltNoiseTests(unittest.TestCase):
    def test_canvas_size_and_photo_credit_do_not_hold_far_future_tours(self):
        chunk = ''.join(moma(d) for d in ('Sun, May 16, 2027', 'Sat, May 22, 2027',
                                          'Sat, Jun 5, 2027'))
        self.assertTrue(ex.chunk_is_beyond_window(chunk, TODAY))

    def test_in_window_tour_still_keeps(self):
        chunk = ''.join(moma(d) for d in ('Sun, May 16, 2027', 'Sat, Jan 9, 2027',
                                          'Sat, Jun 5, 2027'))
        self.assertFalse(ex.chunk_is_beyond_window(chunk, TODAY))

    def test_a_past_date_in_page_text_still_keeps(self):
        # Outside alt text a recent past date may open a run that is still going.
        chunk = ''.join(moma(d) for d in ('Sun, May 16, 2027', 'Sat, May 22, 2027',
                                          'Sat, Jun 5, 2027'))
        chunk += 'On view since October 4, 2026 in the lobby.\n'
        self.assertFalse(ex.chunk_is_beyond_window(chunk, TODAY))

    def test_a_future_in_window_date_in_alt_text_still_keeps(self):
        chunk = ''.join(moma(d, credit='January 9, 2027') for d in (
            'Sun, May 16, 2027', 'Sat, May 22, 2027', 'Sat, Jun 5, 2027'))
        self.assertFalse(ex.chunk_is_beyond_window(chunk, TODAY))

    def test_fraction_is_not_a_date_but_a_slash_date_is(self):
        far = ''.join(moma(d, credit='June 1, 2027') for d in (
            'Sun, May 16, 2027', 'Sat, May 22, 2027', 'Sat, Jun 5, 2027'))
        self.assertTrue(ex.chunk_is_beyond_window(far, TODAY))
        self.assertFalse(ex.chunk_is_beyond_window(far + 'Holiday hours on 1/2 only.\n', TODAY))


if __name__ == '__main__':
    unittest.main()
