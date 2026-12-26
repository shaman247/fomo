"""Dates whose texts disagree on a price, age band or class count are separate
events (user ruling 2026-11-11); reworded copies of one text stay one event."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from merger import edition_conflict, edition_key_of
from processor import group_event_occurrences
from session_details import edition_numbers, split_editions


def row(description, start_date, url=None, **changes):
    r = dict(name='Orange River', location='Painting Lounge', location_id=7,
             sublocation='', description=description, start_date=start_date,
             start_time='7pm', end_date='', end_time='9pm',
             url=url or f'https://example.org/e/{start_date}', tags=['Painting'])
    r.update(changes)
    return r


PRICE_35 = "A 2-hour painting class at Painting Lounge's Midtown studio. Tickets are $35.00."
PRICE_40 = "A 2-hour painting class at Painting Lounge's Midtown studio. Tickets are $40.00."


class EditionNumberTests(unittest.TestCase):
    def test_own_dates_times_and_volatile_counts_are_not_numbers(self):
        for text in ('Spots left: 3.', 'Only 4 seats left!', 'Sneak previews on November 18 and 19.',
                     'Classes Sept 1st, 15th, 22nd & 29th at 9:30am.', 'Doors 7pm, show 8:30 pm.',
                     'Saturday 11/14/26.', 'The 2026-2027 season.', 'Over 130 comics.',
                     'Meets at studio40.', 'Sessions run every 10 minutes, about 1 hour 40 minutes each.', 'A 2.5-hour class.', '3 attendees.', 'The classic 70s sound.', "The '70s and 1970s.", '12 going', '(1 remaining session shown)', 'The 14 November program.', 'No description available.'):
            with self.subTest(text=text):
                self.assertEqual(edition_numbers(text), frozenset())

    def test_series_position_and_day_ordinals_are_not_numbers(self):
        # Review 2026-11-12: a meeting's place in a course split one series per date.
        for text, expected in (('Week 3 of 8: wheel class. $40.', {'8', '40'}),
                               ('Session 2 of 6.', {'6'}), ('Part 1: the basics.', set()),
                               ('Join us on the 14th.', set()), ('Only 2 left!', set()),
                               ('10 amazing artists.', {'10'}),
                               ('Kids under 5 may attend.', {'5'}), ('Opens 5 May 2027.', set())):
            with self.subTest(text=text):
                self.assertEqual(edition_numbers(text), frozenset(expected))

    def test_weekly_course_rows_are_one_edition(self):
        rows = [row(f'Week {n} of 8: wheel class. $40.', f'2030-11-{n + 10:02d}') for n in range(1, 5)]
        editions = split_editions(rows)
        self.assertTrue(editions is None or len(editions) == 1, editions)

    def test_prices_ages_and_counts_are_numbers(self):
        self.assertEqual(edition_numbers('Tickets are $35.00.'), {'35'})
        self.assertEqual(edition_numbers('Ages 6–12; $1,500 for 9 classes.'), {'6', '12', '1500', '9'})


class SplitEditionsTests(unittest.TestCase):
    def test_conflicting_prices_split(self):
        rows = [row(PRICE_35, '2030-11-14'), row(PRICE_40, '2030-11-21'), row(PRICE_35, '2030-11-28')]
        editions = split_editions(rows)
        self.assertEqual([(k, [r['start_date'] for r in rs]) for k, rs in editions],
                         [('35', ['2030-11-14', '2030-11-28']), ('40', ['2030-11-21'])])

    def test_rewording_and_added_sentences_do_not_split(self):
        # e164161 Weekend Organ Meditations; e123252 Creation Station.
        series = 'Organ meditations, 4-4:45 pm on Saturdays. The season runs through May 29, 2027.'
        for rows in (
                [row(series + ' The 14 November program includes works by Sweelinck.', '2030-11-14'),
                 row(series, '2030-11-21'), row(series, '2030-11-28')],
                [row('For all ages. Drop by to color, create, or craft.', '2030-11-15'),
                 row("For all ages. Drop by to craft. Children's event for members.", '2030-11-14')],
                [row('A social, easy run of about 4 miles.', '2030-10-19'),
                 row('Meet at the garden for an easy run (~4 mi) open to anyone.', '2030-10-26')]):
            with self.subTest(first=rows[0]['description'][:30]):
                self.assertIsNone(split_editions(rows))

    def test_texts_sharing_a_date_stay_together(self):
        # e215174 Hjordys: two blurbs for the same 7pm and 8:30pm shows.
        rows = [row('Shows at 7:00 PM & 8:30 PM; $35 at the door.', '2030-12-01'),
                row('Award-winning singer performs jazz standards. $40 reserved.', '2030-12-01',
                    start_time='8:30pm')]
        self.assertIsNone(split_editions(rows))

    def test_editions_mixed_by_a_shared_date_do_not_split(self):
        # e294204 Chess Buddies: kids and teen volunteers share both dates.
        kids, teens = 'Kids ages 8-12 play chess.', 'Teens ages 13-17 volunteer.'
        rows = [row(kids, '2030-11-07'), row(teens, '2030-11-07', start_time='7:30pm'),
                row(teens, '2030-12-07'), row(kids, '2030-12-07', start_time='7:30pm')]
        self.assertIsNone(split_editions(rows))

    def test_text_without_numbers_joins_the_largest_edition(self):
        rows = [row('Painting class.', '2030-11-01'), row(PRICE_35, '2030-11-14'),
                row(PRICE_35, '2030-11-15'), row(PRICE_40, '2030-11-21')]
        editions = split_editions(rows)
        self.assertEqual([len(rs) for _, rs in editions], [3, 1])

    def test_season_blocks_split(self):
        fall = 'Instructor Cathy Adamo Fridays, September 4, 11, 18 | 2 PM Cost: $63 (9 classes)'
        winter = 'Yoga with Cathy Adamo. Fridays, November 6, 13, 20 | 2 PM. Cost: $49 (7 classes).'
        editions = split_editions([row(fall, '2030-10-30'), row(winter, '2030-11-06'),
                                   row(winter, '2030-11-13')])
        self.assertEqual([k for k, _ in editions], ['9 63', '7 49'])


class GroupingTests(unittest.TestCase):
    def test_grouper_emits_one_event_per_edition(self):
        rows = [row(PRICE_35, '2030-11-14'), row(PRICE_40, '2030-11-21'), row(PRICE_35, '2030-11-28')]
        events = group_event_occurrences(rows)
        self.assertEqual(len(events), 2)
        by_key = {e['edition_key']: e for e in events}
        self.assertEqual(by_key['35']['description'], PRICE_35)
        self.assertEqual([o[0] for o in by_key['35']['occurrences']], ['2030-11-14', '2030-11-28'])
        self.assertEqual([o[0] for o in by_key['40']['occurrences']], ['2030-11-21'])
        self.assertEqual(by_key['40']['urls'], ['https://example.org/e/2030-11-21'])
        self.assertEqual({e['name'] for e in events}, {'Orange River'})
        self.assertTrue(all('session_details' not in e for e in events))

    def test_single_text_series_is_unchanged(self):
        events = group_event_occurrences([row(PRICE_35, '2030-11-14'), row(PRICE_35, '2030-11-21')])
        self.assertEqual(len(events), 1)
        self.assertNotIn('edition_key', events[0])


class MergerEditionTests(unittest.TestCase):
    def test_edition_key_of(self):
        self.assertEqual(edition_key_of(json.dumps({'edition_key': '35'})), '35')
        self.assertEqual(edition_key_of({'edition_key': ''}), '')
        for raw in (None, 'bad', '{}', json.dumps({'edition_key': 35}), '[]'):
            self.assertIsNone(edition_key_of(raw))

    def test_edition_conflict(self):
        self.assertFalse(edition_conflict(None, {'35'}))      # unsplit listing
        self.assertFalse(edition_conflict('40', set()))       # event with no edition yet
        self.assertFalse(edition_conflict('40', {'35', '40'}))
        self.assertTrue(edition_conflict('40', {'35'}))
        # A re-extraction that adds or drops an incidental number is the same edition.
        self.assertFalse(edition_conflict('47', {'47 329'}))
        self.assertFalse(edition_conflict('47 329', {'47'}))
        self.assertTrue(edition_conflict('52', {'47 329'}))
        self.assertFalse(edition_conflict('', {'35'}))



# ── Full merge (mocked DB, harness as in test_bl52_fused_session_routing) ──
import io  # noqa: E402
from contextlib import ExitStack, redirect_stdout  # noqa: E402
from datetime import date, timedelta  # noqa: E402
from unittest.mock import MagicMock, patch  # noqa: E402

import merger  # noqa: E402

WEB, LOC, RESULT = 1190, 3300, 777001
TODAY = date.today()


def day(n):
    return TODAY + timedelta(days=n)


def run_edition_merge(sources, events):
    """`sources` = [(ce_id, url, description, raw, [day offsets])] from ONE
    capture; `events` = [(id, [day offsets], held_raw)], held_raw = raw_data
    of a same-site source already linked to it (or None). Returns links and
    the new-event insert count."""
    cursor = MagicMock(lastrowid=900001)
    linked = {eid: [held] for eid, _, held in events if held is not None}
    raws = {ce: raw for ce, _, _, raw, _ in sources}

    def execute(query, params=None):
        rows, one = [], None
        if 'INSERT IGNORE INTO event_sources' in query:
            linked.setdefault(params[0], []).append(raws[params[1]])
        elif 'SELECT ce.id, ce.name' in query:
            rows = [(ce, 'Orange River', None, desc, '🎨', 'Painting Lounge', None, LOC, url,
                     WEB, None, None, RESULT) for ce, url, desc, _, _ in sources]
        elif 'SELECT DISTINCT e.id, e.name, e.location_id' in query:
            rows = [(eid, 'Orange River', LOC, None, None, 'Painting Lounge', WEB, 0)
                    for eid, _, _ in events]
        elif 'SELECT event_id, start_date, start_time, end_date' in query:
            rows = [(eid, day(n), '7pm', None) for eid, days, _ in events for n in days]
        elif 'SELECT id, raw_data FROM crawl_events' in query:
            rows = [(ce, json.dumps(raw)) for ce, raw in raws.items()]
        elif 'SELECT ce.raw_data FROM event_sources es' in query:
            rows = [(json.dumps(r),) for r in linked.get(params[0], [])]
        elif 'SELECT id, name, emoji, lat, lng FROM locations' in query:
            rows = [(LOC, 'Painting Lounge', '🎨', None, None)]
        elif 'FROM crawl_event_occurrences' in query:
            rows = [(ce, day(n), '7pm', None, '9pm', i)
                    for ce, _, _, _, days in sources for i, n in enumerate(days)]
        elif 'SELECT name FROM events WHERE id' in query:
            one = ('Orange River',)
        elif 'SELECT location_id FROM events WHERE id' in query:
            one = (LOC,)
        elif 'SELECT location_name, location_id FROM events WHERE id' in query:
            one = ('Painting Lounge', LOC)
        elif 'SELECT description, emoji, name, short_name, event_type' in query:
            one = ('Existing.', '🎨', 'Orange River', None, None)
        cursor.fetchall.return_value = rows
        cursor.fetchone.return_value = one

    cursor.execute.side_effect = execute
    with ExitStack() as stack:
        stack.enter_context(redirect_stdout(io.StringIO()))
        stack.enter_context(patch.object(merger, 'EditLogger', None))
        stack.enter_context(patch.object(merger.reviewed_event_identity, 'load_index', return_value={}))
        stack.enter_context(patch.object(merger.venue_overrides, 'load_rules', return_value=[]))
        stack.enter_context(patch.object(merger, 'get_active_date_window',
                                         return_value=(TODAY, TODAY + timedelta(days=90))))
        database = stack.enter_context(patch.object(merger, 'db'))
        database.build_tag_ancestor_map.return_value = ({}, set())
        for name in ('archive_dead_source_events', 'prune_superseded_dates',
                     'prune_superseded_times', 'archive_sourceless_events'):
            getattr(database, name).return_value = (0, [])
        # The stored schedule is not modelled: the indexes keep their seeded dates.
        stack.enter_context(patch.object(merger.MergeIndex, 'refresh_occurrences'))
        stack.enter_context(patch.object(merger, '_merge_occurrences_into_event', return_value=None))
        stack.enter_context(patch.object(merger, '_merge_grouped_event_urls'))
        stack.enter_context(patch.object(merger, 'compute_voted_tags', return_value=[]))
        for helper in ('refresh_source_metadata', 'refresh_source_session_details'):
            stack.enter_context(patch.object(merger, helper))
        merger.merge_crawl_events(cursor, MagicMock(), website_ids=[WEB])
    calls = cursor.execute.call_args_list
    links = sorted(tuple(c.args[1]) for c in calls if 'INSERT IGNORE INTO event_sources' in c.args[0])
    created = sum(1 for c in calls if c.args[0].lstrip().startswith('INSERT INTO events'))
    return links, created


A = (5001, 'https://lounge.example/e/14', PRICE_35, {'edition_key': '35'}, [3, 17])
B = (5002, 'https://lounge.example/e/21', PRICE_40, {'edition_key': '40'}, [10])


class EditionMergeTests(unittest.TestCase):
    def test_second_edition_of_a_fused_event_splits_off(self):
        links, created = run_edition_merge([A, B], [(41, [3, 10, 17], None)])
        self.assertIn((41, 5001), links)
        self.assertNotIn((41, 5002), links)
        self.assertEqual(created, 1)

    def test_split_events_keep_their_editions_on_the_next_crawl(self):
        # Next crawl, sources listed in the other order: each edition goes
        # back to its own event, whatever the event holds date-wise.
        links, created = run_edition_merge(
            [B, A], [(41, [3, 10, 17], {'edition_key': '35'}),
                     (42, [10], {'edition_key': '40'})])
        self.assertEqual(sorted(links), [(41, 5001), (42, 5002)])
        self.assertEqual(created, 0)

    def test_unsplit_listing_still_joins(self):
        plain = (5003, 'https://lounge.example/e/14', PRICE_35, {}, [3])
        links, created = run_edition_merge([plain], [(41, [3], {'edition_key': '40'})])
        self.assertEqual(links, [(41, 5003)])
        self.assertEqual(created, 0)


if __name__ == '__main__':
    unittest.main()
