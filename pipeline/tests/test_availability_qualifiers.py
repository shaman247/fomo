"""Ticket-availability segments do not fork a listing off its own event page.

Single and the City (w6256) writes ticket state into titles: on 2026-11-19
"Speed Dating for Jewish Singles 48-64 I Women Sold Out" (ce 1795694) carried
323855's own Eventbrite page and its 7pm slot, but the strict URL tier wants the
exact title and the relaxed (retitle) tier read "Women" as a Men's/Women's split,
so it became a new row (331959, later dedupe-merged back). "Speed Date Walking
High Line & Hudson Yards (25-49) (Men Sold out)" did the same against 323858.

`strip_availability_qualifiers` drops whole delimited segments ("I Men Sold
Out", "(Men Sold out)", "| 5 Spots Left", trailing "Sold Out"); only the two URL
tiers (same publisher, same event page, shared slot) compare titles without
them. The name tiers keep the qualifier: stripping it everywhere was measured
and lost cross-promoter matches that leaned on the shared words.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import merger

W = 6256
URL = ('https://www.eventbrite.com/e/speed-dating-for-jewish-singles-48-64-i-women-sold-out-'
       'tickets-2003789640756')
WALK_URL = ('https://www.eventbrite.com/e/speed-date-walking-high-line-hudson-yards-25-49-'
            'men-sold-out-tickets-2004439371117')
SLOT = ('2026-11-19', '7pm')


def index(url, *events):
    key = (W, merger.normalize_url_for_identity(url))
    by_url = {key: [dict(e, slots=set(e['slots'])) for e in events]}
    names = {key: len({merger.normalize_name_for_dedup(e['name']) for e in events})}
    return by_url, names


class StripTests(unittest.TestCase):

    def test_stripped(self):
        strip = merger.strip_availability_qualifiers
        for name, bare in [
            ('Speed Dating for Jewish Singles 48-64 I Women Sold Out',
             'Speed Dating for Jewish Singles 48-64'),
            ('Speed Date Walking High Line & Hudson Yards (25-49) (Men Sold out)',
             'Speed Date Walking High Line & Hudson Yards (25-49)'),
            ('Speed Dating | 5 Spots Left I (Ages 35 to 50) I Men Sold Out',
             'Speed Dating I (Ages 35 to 50)'),
            ('In Person 30s/40s Speed Date (up to 15 dates) 5 Spots Left',
             'In Person 30s/40s Speed Date (up to 15 dates)'),
            ('In Person Speed Date (up to 15 dates) 30s/40s I (Men Sold Out)I NYC',
             'In Person Speed Date (up to 15 dates) 30s/40s I NYC'),
            ('Brooklyn Bridge Singles Sunset Date Walk (Sold Out For Men!)',
             'Brooklyn Bridge Singles Sunset Date Walk'),
            ('Hamilton - SOLD OUT', 'Hamilton'),
            ('Concert (Waitlist Only)', 'Concert'),
            ('Party - Tickets Selling Fast!', 'Party'),
        ]:
            with self.subTest(name=name):
                self.assertEqual(strip(name), bare)

    def test_kept(self):
        for name in ('Last Chance Saloon Comedy', 'The Sold Out Show', 'Sold Out',
                     'Monet: Last Chance', 'Speed Dating for Men that Love Black Women (28-42)',
                     'Millennial Speed Dating (28-43)', 'Women in Jazz', '',
                     # a roman numeral is not a leftover " I " separator (w1126 replay)
                     'Woodworking Foundations I', 'Foundations Intensive (I + II)'):
            with self.subTest(name=name):
                self.assertEqual(merger.strip_availability_qualifiers(name), name)

    def test_name_tiers_are_unchanged(self):
        # Only the URL tiers strip; the name keys and false-positive guard do not.
        self.assertEqual(merger.normalize_name_for_dedup('Party (Sold Out)'), 'party sold out')
        self.assertTrue(merger.is_false_positive(
            'Speed Dating for Jewish Singles 48-64 I Women Sold Out',
            'Speed Dating for Jewish Singles 48-64'))


class UrlTierTests(unittest.TestCase):

    def test_strict_tier_takes_the_suffixed_title(self):
        by_url, names = index(URL, {'id': 323855, 'name': 'Speed Dating for Jewish Singles 48-64',
                                    'location_id': 5759, 'slots': {SLOT}})
        hit = merger._match_by_url_identity(
            'Speed Dating for Jewish Singles 48-64 I Women Sold Out', URL, W, 5759, {SLOT},
            by_url, names, set(), {})
        self.assertEqual(hit, 323855)

    def test_strict_tier_still_needs_the_slot_and_the_page(self):
        by_url, names = index(URL, {'id': 323855, 'name': 'Speed Dating for Jewish Singles 48-64',
                                    'location_id': 5759, 'slots': {SLOT}})
        name = 'Speed Dating for Jewish Singles 48-64 I Women Sold Out'
        self.assertIsNone(merger._match_by_url_identity(
            name, URL, W, 5759, {('2026-11-26', '7pm')}, by_url, names, set(), {}))
        self.assertIsNone(merger._match_by_url_identity(
            name, URL.replace('2003789640756', '2003789640999'), W, 5759, {SLOT},
            by_url, names, set(), {}))
        # Another program at the same page and slot is still another title.
        self.assertIsNone(merger._match_by_url_identity(
            'Speed Dating for Gay Men 25+ I Men Sold Out', URL, W, 5759, {SLOT},
            by_url, names, set(), {}))

    def test_relaxed_tier_takes_a_retitle_with_a_suffix(self):
        slot = ('2026-11-21', '4pm')
        by_url, names = index(WALK_URL, {'id': 323858,
                                         'name': 'Speed Date Walk: High Line & Hudson Yards (25-49)',
                                         'location_id': 4769, 'slots': {slot}})
        name = 'Speed Date Walking High Line & Hudson Yards (25-49) (Men Sold out)'
        hit = merger._match_by_url_identity_relaxed(
            name, WALK_URL, W, 4769, {slot}, by_url, names, set(), {},
            capture_names={merger.normalize_name_for_dedup(name)})
        self.assertEqual(hit, 323858)


if __name__ == '__main__':
    unittest.main()
