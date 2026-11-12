"""Reworded or truncated copies of one listing must not become per-date sections."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from session_details import preserve_session_details, render_session_details


def row(description, start_date, url='https://example.org/e/1', sublocation=''):
    return dict(name='Class', description=description, start_date=start_date,
                start_time='10:30am', end_date='', end_time='11:15am', url=url,
                sublocation=sublocation, location='Library', location_id=1)


def preserve(rows):
    event = dict(description=rows[0]['description'])
    preserve_session_details(event, rows)
    return event


class FoldingTests(unittest.TestCase):
    def test_paraphrases_fold_to_longest_text(self):
        # e221022: two BPL permalinks for one Shape Up NYC series.
        short = ('A Shape Up NYC bodyweight circuit class combining cardio, strength '
                 'and core movements, instructed by Jasmine Alexander; all fitness levels welcome.')
        long = ('A bodyweight circuit class combining cardio, strength, and core-focused '
                'movements for a full-body workout, open to all fitness levels. Provided by '
                'Shape Up NYC and instructed by Jasmine Alexander.')
        event = preserve([row(short, '2026-10-24'), row(short, '2026-10-31'),
                          row(long, '2027-01-09', url='https://example.org/e/2')])
        self.assertEqual(event['description'], long)
        self.assertEqual(len(event['session_details']), 2)

    def test_truncated_teaser_folds_into_full_text(self):
        # e185355: a listing teaser cut mid-word at 200 characters.
        full = ('Join the Macon Library and Shape Up NYC for Bodyweight Circuit Training, '
                'an energetic yet low impact exercise class! This mix of cardio and body '
                'weight strength exercises gives a full body workout.')
        for teaser in (full[:150], full[:120] + '…', full[:120] + '...'):
            with self.subTest(teaser=teaser[-12:]):
                event = preserve([row(full, '2026-10-03'), row(teaser, '2026-10-10')])
                self.assertEqual(event['description'], full)

    def test_complete_text_beats_longer_cut_off_teaser(self):
        complete = 'Join the Macon Library for Bodyweight Circuit Training, an energetic class!'
        cut = complete + ' This mix of cardio and body weight strength exerc'
        for ordered in ([complete, cut], [cut, complete]):
            event = preserve([row(ordered[0], '2026-10-03'), row(ordered[1], '2026-10-10')])
            self.assertEqual(event['description'], complete)

    def test_description_never_carries_session_dates(self):
        # Lineups, fees, rooms: whatever differs, dates stay in the occurrences.
        base = 'Start your Saturday night off swinging. No cover.'
        cases = [
            [row(base + ' Featuring Kaushik Viswanath, voice.', '2030-10-10'),
             row(base + ' Featuring William Humphrey, sax.', '2030-10-17'),
             row(base, '2030-10-31')],
            [row('There is a $42 fee.', '2030-10-01'), row('There is a $32 fee.', '2030-10-08')],
            [row('Adults only.', '2030-10-01', sublocation='Mainstage'),
             row('All ages welcome.', '2030-10-08', sublocation='LAB')],
            [row('No description available.', '2030-11-07', sublocation='Mainstage'),
             row('No description available.', '2030-12-19', sublocation='LAB')],
        ]
        for rows in cases:
            with self.subTest(first=rows[0]['description']):
                event = preserve(rows)
                self.assertNotRegex(event['description'], r'20\d\d-\d\d-\d\d|10:30am')
                self.assertNotIn('\n\n', event['description'])
                self.assertEqual(len(event['session_details']), len(rows))

    def test_text_most_sessions_share_wins(self):
        # e164161 Weekend Organ Meditations: one date's page adds that week's
        # program; the other twelve Saturdays share the series text.
        series = ('Weekend Organ Meditations on The Bicentennial Organ, 4–4:45 pm on '
                  'Saturdays during the program year. The 2026–2027 season continues '
                  'through May 29, 2027.')
        extra = series + ' The 14 November program includes works by Sweelinck.'
        rows = [row(extra, '2030-11-14')] + [
            row(series, f'2030-11-{d}', url=f'https://example.org/e/{d}') for d in (21, 28)]
        self.assertEqual(preserve(rows)['description'], series)

    def test_blank_room_variant_does_not_split_the_room(self):
        # e123252 Creation Station: the first date names its room and adds a
        # line; five later dates give neither.
        short = 'For all ages. Drop by to color, create, or craft.'
        rows = [row(short + " Children's event for members; free of charge.", '2030-11-14',
                    sublocation="Children's Library")]
        rows += [row(short, f'2030-11-{d}') for d in (15, 21, 22)]
        event = preserve(rows)
        self.assertEqual(event['description'], short)
        self.assertNotIn('sublocation', event)

    def test_tie_goes_to_next_upcoming_session(self):
        # A monthly book club: each date its own title, one session apiece.
        rows = [row('Book club discussion of Munich.', '2030-10-08'),
                row('Book club discussion of River of Doubt.', '2030-12-10'),
                row('Book club discussion of Middlemarch.', '2030-11-12')]
        event = dict(description=rows[0]['description'])
        preserve_session_details(event, rows)
        self.assertEqual(event['description'], 'Book club discussion of Munich.')
        render_session_details(event, event['session_details'], today='2030-10-20')
        self.assertEqual(event['description'], 'Book club discussion of Middlemarch.')

    def test_undated_overview_wins_over_dated_sessions(self):
        overview = 'Teen poetry workshop series listed Sep 2 - Dec 16.'
        undated = dict(row(overview, ''), start_time='', end_time='')
        rows = [row('Tonight: Jane Doe leads a workshop on the sonnet.', '2030-10-21'),
                row('Tonight: Kim Lee on the ghazal.', '2030-10-28'), undated]
        self.assertEqual(preserve(rows)['description'], overview)

    def test_rooms_that_differ_become_a_room_list(self):
        text = 'Learn to play the trading card game Magic: The Gathering.'
        event = preserve([row(text, '2030-10-01', sublocation='Room A'),
                          row(text, '2030-10-15', sublocation='Room B'),
                          row(text + ' ', '2030-10-08', sublocation='Room B')])
        self.assertEqual(event['description'], text)
        self.assertEqual(event['sublocation'], 'Room B / Room A')
        many = preserve([row(text, f'2030-10-0{i}', sublocation=f'Room {i}') for i in range(1, 5)])
        self.assertEqual(many['sublocation'], 'Varies by session')

    def test_typographic_variants_fold(self):
        a = 'A free drop-in program for kids ages 6–12 on Mondays.'
        b = 'A free drop-in program for kids ages 6-12 on Mondays.'
        event = preserve([row(a, '2030-10-01'), row(b, '2030-10-08', url='https://example.org/e/2')])
        self.assertEqual(event['description'], a)


if __name__ == '__main__':
    unittest.main()
