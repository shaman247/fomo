"""BL126 (e), 2026-12-12: four non-event shapes that reached the merge in run1211.

1. "POSTPONED …" instance notices (the cancelled family's twin). A title that
   carries its NEW day is the event on that day and survives.
2. Untimed pre-recorded video releases ("YouTube - <title>", "<title>
   (YouTube)"). A timed on-demand stream or a title that merely mentions the
   platform survives.
3. Daily attraction opening-hours rows (Bryant Park "Ice Skating" 8am-11:59pm,
   "Le Carrousel" 9am-10pm, every day for weeks, no description).
4. LibraryCalendar room-reservation cards (`node--type-lc-reservation`) that
   carry a booking signal and invite nobody.

The positive and negative name lists are the 2026-12-12 corpus audit
(.scratch/fix1212/engine-proc/RESULT.md); do not loosen a rule without
re-running it.
"""
import json
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import db
import processor
from processor import (daily_operating_hours_rows, is_prerecorded_video_listing,
                       librarycalendar_reservation_urls, which_junk_rule)


class PostponedNoticeTests(unittest.TestCase):

    def test_postponed_notices_are_junk(self):
        for name in [
            'POSTPONED – In Conversation with Chef Anna Voloshyna',   # Ukrainian Institute 326413
            'POSTPONED: In Person Small Group: The Art of Forgiving',
            'POSTPONED Online Small Group: The Art of Forgiving',
            'Salon d’Ayiti: A Living Tribute to René Depestre (Postponed)',
            'Gaymer Pride 2026–Postponed',
            '[POSTPONED] Harlem Monuments of Black Americans: A Walking Tour w/ David Felsen',
            '[Postponed] Techno Yoga',
            '**POSTPONED**Unplug and Play (Parents too!) Kids of 2024 Playdate 10/24 @10:30am',
            'Faetooth *Postponed*',
            '(POSTPONED + SOLD OUT) Flying High with the Birds',
            'Art class by David Reuss postponed',
            'December 5th lecture POSTPONED',
            'Monotype party postponed during summer',
            'EVENT POSTPONED : The Paris School of Jewish Thought',
            'Event Postponed : Free to Obey',
            'POSTPONED EVENT: Something Else',
            '112th: POSTPONED Marilyn Hacker for Transitions with Megan Fernandes',
            'Postponed Date Tbd- Concerto Maestro Turini',
            'Postponed The Bronx County Historical Society: The History of Tremont Avenue',
            'Cosplay Random Play Dance [New York, NY] - Postponed!',
            'POSTPONED to 2027: Family Remembrance Day',
            'On Tap Opera: Postponed to September. Date TBD',
            'Ranjit Bawa Live in Concert – Postponed – New Date Tba',
            '[Postponed Due to Rain - Make Up Date Tba] Taste the Rainbow Artist Showcase',
            'POSTPONED: NEW DATE TBD Recycled Papermaking for Teens',
            'Postponed: Belinda Carlisle',
            'Picnic (rain date 9/27) - POSTPONED',
        ]:
            with self.subTest(name=name):
                self.assertEqual(which_junk_rule(name), 'postponed_notice')

    def test_new_date_conditional_and_plain_word_survive(self):
        for name in [
            'Drink and Draw with Peter Leeds – POSTPONED – NEW DATE August 27',
            'POSTPONED EVENT: Story Adventures - NEW DATE: Wednesday, December 23rd @ 4:30pm',
            'POSTPONED EVENT: Banned Book Party! - New Date: Thursday, November 12th @ 4:30pm.',
            "POSTPONED (New Date 12/9) Surviving October 7: A Great Neck Native's Fight",
            '[Postponed to July 25th] Future Heads',
            '*POSTPONED to 11/18* Dads Trivia Night @ Sound & Fury',
            'POSTPONED TO 11/4 Teen Makers Challenge Club: DIY Escape Room (Gr 6-9)',
            'Earth Day Community Event (Postponed to May 3rd)',
            'Puppy Pals Live! The Action-Packed Comedic Stunt Dog Show Postponed to October 25',
            'The East Village in Music, Art, & Words [POSTPONED UNTIL TUES. OCT. 27]',
            'Hispanic Heritage Month; Latin American Film- Postponed to October 15th',
            'Postponed until the 25th of July: Jazz',
            'Sunday June 14 | May Be Postponed',
            'Spring Gala (postponed from March 3)',
            'LIVE MUSIC: Mojo & The Mayhem | No cover charge postpone for rsvps',
            'Book Talk: The Postponed Life',
        ]:
            with self.subTest(name=name):
                self.assertIsNone(which_junk_rule(name))

    def test_a_row_on_the_new_day_its_description_gives_survives(self):
        for day, description in [
            ('2026-11-28', 'Due to a storm, the parade has been postponed to Saturday, November 28th.'),  # ce 1841237
            ('2026-09-16', 'This program has been rescheduled for September 16. In this lecture, ...'),   # ce 1418273
            ('2026-09-23', 'UPDATE: this event has moved to the rain date of September 23, 2026, due to weather.'),
            ('2026-10-16', 'If you purchased a ticket, it will be valid for our new date: Friday, October 16th.'),
            ('2026-11-07', 'POSTPONED: Rain date: Saturday, November 7, 2026 (Originally September 26).'),
            ('2026-10-03', 'POSTPONED: New date: Saturday, October 3, 2026. Spend the day with your family.'),
            ('2026-11-12', 'Has been postponed and will now be held on Thursday, November 12th @ 4:30pm.'),
            ('2026-10-04', 'Moved from Saturday, Sept. 26 to Sunday, Oct. 4.'),
            ('2026-07-25', 'Postponed until Saturday the 25th of July.'),
            ('2027-01-09', 'The make-up date is 1/9/27.'),
        ]:
            with self.subTest(description=description):
                self.assertIsNone(which_junk_rule('Fall Walk - Postponed', description, start_date=day))
                for other in ('2026-10-08', '', None):  # still on the old day, or undated
                    self.assertEqual(which_junk_rule('Fall Walk - Postponed', description, start_date=other), 'postponed_notice')
        self.assertEqual(which_junk_rule('Fall Walk - Postponed', 'New date: October 3, 2026.', start_date='2027-10-03'),
                         'postponed_notice')

    def test_a_description_without_a_new_day_does_not_save_the_notice(self):
        day = '2026-10-08'
        for description in [
            None,
            'No description available.',
            'This event has been postponed.',
            'Originally scheduled for October 8, 7pm. A new date will be announced.',
            'This workshop is postponed to a new date to be announced and will not take place on October 8.',
            'The talk on October 8 has been postponed until 2027.',
            'Postponed from October 8 to Thursday, October 15.',
            'The walk was postponed on October 8 because of rain.',
            'New date: October 80.',
        ]:
            with self.subTest(description=description):
                self.assertEqual(which_junk_rule('POSTPONED: Fall Walk', description, start_date=day), 'postponed_notice')


class PrerecordedVideoTests(unittest.TestCase):

    def test_untimed_video_releases_are_junk(self):
        for name in [
            'YouTube - Building an Empire with Ron Brown - John D. Rockefeller',   # 354943
            "YouTube - Reading with Bernadette - Best Books We're Looking Forward To 2027 Part 1",
            'Building an Empire with Ron Brown - DeWitt Clinton (YouTube)',        # 268297
            'Interview Like a Rockstar (YouTube)',
            'Reading with Bernadette - Best Horror Novels 2026 - YouTube',
            'Reading with Bernadette - Best Holiday Reads 2026 - (YouTube)',
            'Goal Setting (YouTube)',
            'Estate Planning Basics (pre-recorded)',
            '[Pre-Recorded] Estate Planning Basics',
            'On-demand video: Knitting for Beginners',
            'ON DEMAND | A Doll\'s House presented by School of Drama',
        ]:
            with self.subTest(name=name):
                self.assertTrue(is_prerecorded_video_listing(name, ''))
                self.assertTrue(is_prerecorded_video_listing(name, None))

    def test_timed_streams_and_mentions_survive(self):
        self.assertFalse(is_prerecorded_video_listing('On Demand | Unsupervised and Unruly', '4pm'))
        self.assertFalse(is_prerecorded_video_listing('YouTube - Building an Empire', '7pm'))
        for name in [
            'YouTube Class (Spanish/English)',
            "Online: Let's Make: A YouTube Thumbnail in Canva",
            'YouTube in the round',
            "Andrea McArdle's Broadway On Demand",
            'Youtube Night; Unlisted',
            "YouTube's Fave | The Brooke Ashley - We Don't Have A Minute To Spare!",
            'Windows Video Editing and YouTube - Dix Hills',
            'Four Voices, Four Worlds - In-Person Concert & Live on YouTube',
            'Folksbiene! LIVE On-Demand',
            'YouTube premiere performance of Paraphrasen, Book II',
            'New Episode of Play-in Games | Game Night! on YouTube',
            'Concert - Livestream (YouTube)',
        ]:
            with self.subTest(name=name):
                self.assertFalse(is_prerecorded_video_listing(name, ''))


def _daily(name, days, start='8am', end='11:59pm', first=date(2026, 12, 11),
           description='No description available.', location='Bryant Park', skip=()):
    return [dict(name=name, location=location, description=description,
                 start_date=(first + timedelta(days=i)).isoformat(), start_time=start,
                 end_date='', end_time=end)
            for i in range(days) if i not in skip]


class DailyOperatingHoursTests(unittest.TestCase):

    def test_bryant_park_attractions(self):
        rows = _daily('Ice Skating', 24) + _daily('Le Carrousel', 21, '9am', '10pm')
        found = daily_operating_hours_rows(rows)
        self.assertEqual(set(found), set(range(len(rows))))

    def test_rows_of_one_name_from_several_records_are_grouped(self):
        rows = _daily('Ice Skating', 7) + _daily('Ice Skating', 10, first=date(2026, 12, 18))
        self.assertEqual(len(daily_operating_hours_rows(rows)), 17)

    def test_shapes_that_survive(self):
        cases = {
            'short run': _daily('Ice Skating', 13),
            'festival showroom week': _daily('Florim', 7, '10am', '6pm'),
            'a day missing': _daily('Ice Skating', 20, skip=(5,)),
            'short window': _daily('Ice Skating', 20, '6pm', '10pm'),
            'described': _daily('Ice Skating', 20, description='Skate with a DJ and hot cocoa.'),
            'program word': _daily('Winter Skating Party', 20),
            'market': _daily('Holiday Shops', 20, '11am', '8pm'),
            'long name': _daily('Toddler Time April Weekend', 20),
            'digits': _daily('Pier 17', 20),
        }
        for label, rows in cases.items():
            with self.subTest(label):
                self.assertEqual(daily_operating_hours_rows(rows), {})

    def test_one_untimed_row_spares_the_group(self):
        rows = _daily('Ice Skating', 20)
        rows[3]['start_time'] = ''
        self.assertEqual(daily_operating_hours_rows(rows), {})


LC_CAPTURE = """https://www.example-library.org/events/upcoming

# Complete LibraryCalendar event window

### [Makerspace Appointment Hold](https://www.example-library.org/event/makerspace-appointment-hold-1)
room: Room: Makerspace
description: Makerspace Appointment Hold
status: node--type-lc-reservation; public-event
- 2026-12-12; 10:00am–1:00pm Makerspace;  [Makerspace Appointment Hold](https://www.example-library.org/event/makerspace-appointment-hold-1)
- 2026-12-13; 10:00am–1:00pm Makerspace;  [Makerspace Appointment Hold](https://www.example-library.org/event/makerspace-appointment-hold-2)

### [Girl Scout Troop 327 Meeting](https://www.example-library.org/event/girl-scout-troop-327-meeting-3)
description: Troop meeting
status: node--type-lc-reservation; public-event
- 2026-12-14; 6:00pm–7:00pm;  [Girl Scout Troop 327 Meeting](https://www.example-library.org/event/girl-scout-troop-327-meeting-3)

### [Open Play Mahjong - Fern](https://www.example-library.org/event/open-play-mahjong-fern-4)
description: Open Play Mahjong
status: node--type-lc-reservation; public-event
- 2026-12-15; 1:00pm–4:00pm;  [Open Play Mahjong - Fern](https://www.example-library.org/event/open-play-mahjong-fern-4)

### [Book Fair (Pat Smith)](https://www.example-library.org/event/book-fair-pat-smith-5)
status: node--type-lc-reservation; all-day; public-event
- 2027-01-19; All Day
        1/19–1/29 Meeting Room;  [Book Fair (Pat Smith)](https://www.example-library.org/event/book-fair-pat-smith-5)

### [Pinnacle Speakers Toastmasters Club](https://www.example-library.org/event/pinnacle-speakers-toastmasters-club-6)
description: Training on public speaking and leadership skills.
status: node--type-lc-reservation; public-event
- 2026-12-16; 7:00pm–9:00pm;  [Pinnacle Speakers Toastmasters Club](https://www.example-library.org/event/pinnacle-speakers-toastmasters-club-6)

### [Social Security Benefits](https://www.example-library.org/event/social-security-benefits-7)
description: Free financial literacy classes that are open to the public.
status: node--type-lc-reservation; public-event
- 2026-12-17; 7:00pm–8:00pm;  [Social Security Benefits](https://www.example-library.org/event/social-security-benefits-7)

### [Scout Open House](https://www.example-library.org/event/scout-open-house-8)
description: Families interested in scouting, all are welcome.
status: node--type-lc-reservation; public-event
- 2026-12-18; 7:00pm–8:00pm;  [Scout Open House](https://www.example-library.org/event/scout-open-house-8)

### [Holiday Rehearsal Concert](https://www.example-library.org/event/holiday-concert-9)
description: Rehearsal
status: node--type-lc-event; moderation-state--published
- 2026-12-19; 7:00pm–8:00pm;  [Holiday Rehearsal Concert](https://www.example-library.org/event/holiday-concert-9)
https://www.example-library.org/event/holiday-concert-detail-link
"""


class LibraryCalendarReservationTests(unittest.TestCase):
    base = 'https://www.example-library.org/event/'

    def test_private_booking_cards_are_collected_with_every_dated_url(self):
        urls = librarycalendar_reservation_urls(LC_CAPTURE)
        self.assertEqual(urls, {self.base + slug for slug in (
            'makerspace-appointment-hold-1', 'makerspace-appointment-hold-2',
            'girl-scout-troop-327-meeting-3', 'open-play-mahjong-fern-4', 'book-fair-pat-smith-5')})

    def test_public_reservations_and_library_programs_survive(self):
        urls = librarycalendar_reservation_urls(LC_CAPTURE)
        for slug in ('pinnacle-speakers-toastmasters-club-6', 'social-security-benefits-7',
                     'scout-open-house-8', 'holiday-concert-9', 'holiday-concert-detail-link'):
            self.assertNotIn(self.base + slug, urls)

    def test_captures_without_reservation_nodes(self):
        self.assertEqual(librarycalendar_reservation_urls(''), set())
        self.assertEqual(librarycalendar_reservation_urls(None), set())
        self.assertEqual(librarycalendar_reservation_urls('### [Troop 5](https://x.test/e/1)\n- 2026-12-12'),
                         set())


class ProcessEventsWiringTests(unittest.TestCase):
    """The three capture-level rules run inside process_events and log a rejection."""

    def run_process(self, events, content):
        cursor = mock.Mock(lastrowid=1, rowcount=0)
        cursor.fetchone.return_value = None
        cursor.fetchall.return_value = []
        extracted = json.dumps({'events': events})
        with mock.patch.object(db, 'get_extracted_content', return_value=(extracted, 42)), \
                mock.patch.object(db, 'get_crawled_content', return_value=content), \
                mock.patch.object(db, 'update_crawl_result_processed'), \
                mock.patch.object(db, 'insert_crawl_event_occurrences'), \
                mock.patch.object(processor, 'log_rejection') as rejection, \
                mock.patch.object(processor, 'get_location_id', return_value={'id': 123}), \
                mock.patch.object(processor, 'get_active_date_window',
                                  return_value=(date(2026, 12, 10), date(2027, 3, 10))):
            count = processor.process_events(
                cursor, mock.Mock(), 456, 'Example Library', '20261212',
                locations_map={}, websites_map={}, tag_context=({}, {}, set(), []))
        details = sorted(call.kwargs['details'].split(': ')[1]
                         for call in rejection.call_args_list)
        return count, details

    def test_rejections(self):
        base = 'https://www.example-library.org/event/'
        skating = [dict(start_date=(date(2026, 12, 11) + timedelta(days=i)).isoformat(),
                        start_time='8am', end_date=None, end_time='11:59pm') for i in range(20)]
        events = [
            dict(name='Ice Skating', location='Bryant Park', description='No description available.',
                 url=base + 'makerspace-appointment-hold-1', occurrences=skating),
            dict(name='YouTube - Building an Empire', location='Example Library',
                 description='A video presented online via YouTube.', url=base + 'holiday-concert-9',
                 occurrences=[dict(start_date='2026-12-20', start_time='', end_date=None, end_time='')]),
            dict(name='Girl Scout Troop 327 Meeting', location='Example Library', description='Troop meeting',
                 url=base + 'girl-scout-troop-327-meeting-3',
                 occurrences=[dict(start_date='2026-12-14', start_time='6pm', end_date=None, end_time='7pm')]),
            dict(name='POSTPONED: Holiday Rehearsal Concert', location='Example Library',
                 description='Postponed.', url=base + 'holiday-concert-9',
                 occurrences=[dict(start_date='2026-12-19', start_time='7pm', end_date=None, end_time='8pm')]),
            dict(name='Pinnacle Speakers Toastmasters Club', location='Example Library',
                 description='Training on public speaking and leadership skills.',
                 url=base + 'pinnacle-speakers-toastmasters-club-6',
                 occurrences=[dict(start_date='2026-12-16', start_time='7pm', end_date=None, end_time='9pm')]),
        ]
        count, details = self.run_process(events, LC_CAPTURE)
        self.assertEqual(count, 1)
        self.assertEqual(details.count('daily_operating_hours'), 20)
        self.assertIn('library_room_reservation', details)
        self.assertIn('prerecorded_video', details)
        self.assertIn('postponed_notice', details)

    def test_a_postponed_event_keeps_only_its_new_day(self):
        days = [dict(start_date=day, start_time='8:30am', end_date=None, end_time='') for day in ('2026-12-17', '2026-12-19')]
        count, details = self.run_process([
            dict(name='Holiday Parade - Postponed', location='Example Library', url='https://www.example-library.org/parade',
                 description='Due to a storm, the parade has been postponed to Saturday, December 19th.', occurrences=days),
        ], '')
        self.assertEqual((count, details), (1, ['postponed_notice']))


if __name__ == '__main__':
    unittest.main()
