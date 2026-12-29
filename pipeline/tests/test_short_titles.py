"""Shorter titles for map labels: each version has to say what the event is, without the full name beside it."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import short_titles as module
from short_titles import LONGEST_LABEL, NEVER_CUT, series_heads, short_titles

VENUE, ADDRESS = 'Harbor Hall', '12 Quay St, Eastport, ZZ 10101'


class ShortTitlesTestCase(unittest.TestCase):
    def setUp(self):
        # The rules hold for any city: these places are made up.
        for name, value in (('_areas', {'eastport', 'old mill'}), ('_city_words', {'port', 'city', 'pc'})):
            patcher = patch.object(module, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def check(self, cases, series=frozenset()):
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(short_titles(name, VENUE, ADDRESS, series), expected)


class ColonTests(ShortTitlesTestCase):
    def test_a_title_keeps_what_stands_before_its_subtitle(self):
        self.check({
            'Mara Lindqvist: From Paper Moons to Glass Oceans': ['Mara Lindqvist'],
            'Letters from the Lighthouse: A Family Keeps Its Secrets': ['Letters from the Lighthouse'],
            'Shelter in the Pines – The Art of Small Cabins': ['Shelter in the Pines'],
        })

    def test_a_series_gives_way_to_what_is_on_this_time(self):
        self.check({
            'Horror and Dark Literature Book Club: Chlorine': ['Chlorine'],
            'Monday Night Movie with the Avon Society: "The Glass Key"': ['"The Glass Key"'],
            'Countdown Jazz Festival X: The Otis Vale Quintet': ['The Otis Vale Quintet'],
            '25th Anniversary Exhibition: Masterworks on Paper': ['Masterworks on Paper'],
            'Gallery Experience | Astrology in the Attic': ['Astrology in the Attic'],
            'Family Program - Puppet Pirates Ahoy': ['Puppet Pirates Ahoy'],
            'NIGHT 2, SHOW 1 - Bobby Marsh Special Taping': ['Bobby Marsh Special Taping'],
        })

    def test_a_heading_of_place_and_time_says_nothing(self):
        self.check({
            'Eastport, ZZ: Pickleball Ladder League': ['Pickleball Ladder League'],
            'Harbor Hall Sundays 1pm-3pm: Handbuilding with Clay': ['Handbuilding with Clay'],
        })

    def test_one_word_before_a_colon_does_not_stand_alone(self):
        self.check({
            'Obsessions: Writing Toward (and Through) What Haunts You': ['Obsessions: Writing Toward What Haunts You'],
            'PACE: People with Arthritis Can Exercise': [],
        })

    def test_what_follows_a_dash_is_a_detail(self):
        self.check({
            'Beginner Salsa Classes Shines - Eastport': ['Beginner Salsa Classes Shines'],
            "New Year's Eve - Late Bar Entry at Harbor Hall": ["New Year's Eve - Late Bar Entry", "New Year's Eve"],
            'Trivia at Harbor Hall — Old Mill': ['Trivia — Old Mill'],
            'Flashing Fingers Club 2026 - 2027': [],
        })

    def test_the_past_events_of_a_site_show_its_series(self):
        title = 'Parent Toolkit: Make Your Own Soap'
        self.check({title.replace('Toolkit', 'Corner'): ['Parent Corner']})
        rows = [(7, f'Parent Corner: {topic}') for topic in ('Lunches', 'Naps', 'Lunches')]
        self.assertEqual(series_heads(rows), {})
        rows.append((7, 'Parent Corner | Screen Time'))
        self.assertEqual(series_heads(rows), {7: {'parent corner'}})
        self.check({'Parent Corner: Make Your Own Soap': ['Make Your Own Soap'],
                    'Parent Corner: Saturday January 30th': ['Parent Corner']}, series_heads(rows)[7])
        self.assertNotIn(8, series_heads(rows), 'another site may use the words for one event')

    def test_editions_of_a_series_count_as_one(self):
        rows = [(7, f'Tide Songs {n}: {who}') for n, who in ((1, 'Ada'), (2, 'Bo'), ('III', 'Cy'))]
        self.assertEqual(series_heads(rows), {7: {'tide songs'}})


class CutTests(ShortTitlesTestCase):
    def test_who_is_named_only_goes_when_the_rest_stands_alone(self):
        self.check({
            'NYE with the Sharon Crane Band': [],
            'Author Talk with Jefferson Kinsey': [],
            'Dungeon Bagwork with Ontario Karim': ['Dungeon Bagwork'],
            'Letterpress Basics w/ Nadia Holm': ['Letterpress Basics'],
        })

    def test_only_the_events_own_venue_is_left_out(self):
        self.check({
            'Trivia Night at the Harbor Hall!': ['Trivia Night'],
            'Cameron Frost at Carnival Hall Live': [],
            'Eastport College Basketball at Baxter': [],
            'Saturday 7:15am @ Harbor Hall (7v7, 90 min)': ['Saturday 7:15am @ Harbor Hall', 'Saturday @ Harbor Hall'],
        })

    def test_brackets_go_whole(self):
        self.check({
            'Eastport Volleyball vs Ramsey (host: Drewry (North))': ['Eastport Volleyball vs Ramsey'],
            '[EOL]. End of Life Conversations': ['End of Life Conversations'],
            'Otto Klein Vintage + Fashion + (1926 - 2026)': ['Otto Klein Vintage + Fashion'],
            'Open Studio for Families of Children Ages 9+ (Free)': ['Open Studio for Families of Children Ages 9+'],
        })

    def test_dates_and_times_go(self):
        self.check({
            'Port Sign Museum January 3rd Tour 3:00pm': ['Port Sign Museum Tour'],
            'Color Printing Group 1/9/27, 10AM - 1PM': ['Color Printing Group'],
            'Lantern Walk Along the Canal, Fri Jan 8th 6:30 pm': ['Lantern Walk Along the Canal'],
            'July 4th Fireworks on the River': [],
        })

    def test_every_version_is_shorter_and_whole(self):
        name = ('Harbor Hall Film Society: The Long, Long Way Home (Restored) (1962) with Live Score '
                'by Nadia Holm and the Pier Quartet at Harbor Hall, January 9th 7pm')
        versions = short_titles(name, VENUE, ADDRESS)
        self.assertEqual(versions[-1], 'The Long, Long Way Home')
        lengths = [len(version) for version in versions]
        self.assertEqual(lengths, sorted(set(lengths), reverse=True))
        self.assertLessEqual(max(lengths), LONGEST_LABEL)

    def test_names_that_always_fit_and_names_nothing_can_be_taken_from(self):
        self.assertLessEqual(len('Java with Jo Anne (18+)'), NEVER_CUT)
        self.check({'Java with Jo Anne (18+)': [], '': [], 'Long Walks Through the Wet Meadows of Spring': []})
        self.assertEqual(short_titles(None), [])

    def test_a_long_title_is_kept_for_the_map_to_cut(self):
        whole = 'New Teams, Old Tricks, Borrowed Costumes and One Extremely Patient Stage Manager'
        self.check({f'{whole} (Free)': [whole]})


if __name__ == '__main__':
    unittest.main()
