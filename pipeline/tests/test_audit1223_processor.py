"""Processor and extractor fixes from the 2026-12-23 audit.

- Same-named rows with no venue and different links: the fallback group key was
  reused, so row 1 stood alone and rows 2..n were filed together (DATA-6). In 30
  days of crawls every such case was ONE run listed once per date, so rows whose
  links read as one series now group from the first, and the rest stay apart.
- Encoded markup was stripped before it was decoded, so "&lt;img onerror=..."
  was stored as a live tag; detail-page text was not cleaned at all (WEB-5).
- A detail page that gave no description and no tags replaced the listing's tags
  with nothing (DATA-9); a stray comma blocked every location (DATA-10).
- An image was dropped because its HOST contained "logo" or "icon" (PIPE-17).
"""
import json
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import db
import extractor
import processor
from processor import (apply_crawled_details, group_event_occurrences, sanitize_text,
                       unescape_event_name)

LISTING = 'https://hall.example/calendar'


def row(name, slug, day, clock='7pm', **extra):
    return {'name': name, 'url': slug if slug.startswith('http') else f'{LISTING}/{slug}',
            'location': '', 'start_date': f'2027-01-{day:02d}', 'start_time': clock,
            'end_date': '', 'end_time': '', 'tags': ['Theater'], 'description': '', **extra}


def grouped(rows):
    return [[o[0][-2:] for o in e['occurrences']]
            for e in group_event_occurrences([dict(r) for r in rows], LISTING)]


class UnplacedSessionsGroupByTheirLinks(unittest.TestCase):
    def test_different_pages_stay_apart_whatever_the_row_count(self):
        rows = [row('Grief Support Group', slug, day) for slug, day in
                (('spring-garden', 5), ('oak-street', 6), ('riverside', 7), ('hilltop', 8))]
        self.assertEqual(grouped(rows), [['05'], ['06'], ['07'], ['08']])

    def test_a_row_still_joins_the_group_that_has_its_link(self):
        rows = [row('Grief Support Group', slug, day) for slug, day in
                (('spring-garden', 5), ('oak-street', 6), ('riverside', 7),
                 ('oak-street', 13), ('riverside', 14))]
        self.assertEqual(grouped(rows), [['05'], ['06', '13'], ['07', '14']])

    def test_copies_of_one_page_are_one_run_including_the_first(self):
        # Squarespace: each performance is a duplicate of an earlier page.
        rows = [row('Winter Tale', slug, day) for slug, day in
                (('winter-tale', 1), ('winter-tale-zbwt8', 2), ('winter-tale-6m5p7', 3),
                 ('winter-tale-zbwt8-hw8ya', 4), ('winter-tale-6m5p7-knegf', 5))]
        self.assertEqual(grouped(rows), [['01', '02', '03', '04', '05']])

    def test_numbered_pages_of_one_series_are_one_run_including_the_first(self):
        rows = [row('Guild Meeting', f'https://groups.example/guild/events/3170682{n}/', day)
                for n, day in ((33, 3), (37, 7), (38, 14))]
        self.assertEqual(grouped(rows), [['03', '07', '14']])

    def test_word_suffixes_are_not_page_copies(self):
        rows = [row('Story Time', slug, day) for slug, day in
                (('story-time-north', 5), ('story-time-south', 6), ('story-time-river', 7))]
        self.assertEqual(grouped(rows), [['05'], ['06'], ['07']])

    def test_a_placed_row_is_not_pulled_in_by_a_series_link(self):
        rows = [row('Story Time', 'story-time-1', 5, location='Oak Branch', location_id=1),
                row('Story Time', 'story-time-2', 6)]
        self.assertEqual(grouped(rows), [['05'], ['06']])


class MarkupIsDecodedThenStripped(unittest.TestCase):
    LIVE = [
        '<img src=x onerror=alert(1)>',
        '&lt;img src=x onerror=alert(1)&gt;',
        '&amp;lt;img src=x onerror=alert(1)&amp;gt;',
        '&#60;img src=x onerror=alert(1)&#62;',
        '&#x3C;svg/onload=alert(1)&#x3E;',
        '&LT;img src=x onerror=alert(1)&GT;',
        '<\u200bimg src=x onerror=alert(1)>',
        '&lt;&#8203;img src=x onerror=alert(1)&gt;',
        '<heart onclick=alert(1)>',
        '<img src=x onerror=alert(1) ',
        '&lt;x-card onmouseover=alert(1) ',
        '<img title=">" src=x onerror=alert(1)>',
        '<<b>img src=x onerror=alert(1)>',
        '<!-- note --><b>', '<BR>', '<br />', '</font>',
    ]

    def test_no_tag_survives(self):
        for clean in (sanitize_text, lambda t: unescape_event_name(sanitize_text(t))):
            for text in self.LIVE:
                with self.subTest(text=text):
                    self.assertNotRegex(clean(f'Jazz {text} night'), r'<[A-Za-z/!]')
                    self.assertTrue(clean(f'Jazz {text}').startswith('Jazz'))

    def test_the_name_decoder_strips_what_only_it_decodes(self):
        self.assertEqual(unescape_event_name('Jazz &ltimg src=x onerror=alert(1)&gt; Night'),
                         'Jazz Night')

    def test_text_around_a_tag_is_kept(self):
        self.assertEqual(sanitize_text('Late &lt;b&gt;Jazz&lt;/b&gt; &amp; Blues<br>8pm'),
                         'Late Jazz & Blues 8pm')

    def test_text_that_only_looks_like_markup_is_kept(self):
        for text in ('I <3 NY', 'We <3 you > ever', '</3 Breakup Party </3', 'I <heart> NY',
                     'Ages < 5', 'Ages <5 and >2', 'S<per Tuesday', '<> Community <>',
                     'NY <-> LA', 'US Tour <TWO DECADES>. Doors 6pm', '<Body Language>',
                     '<NYC> Meetup', 'a < b > c', '&'):
            with self.subTest(text=text):
                self.assertEqual(sanitize_text(text), text)
                self.assertEqual(unescape_event_name(text), text)

    def test_entities_that_are_not_entities_are_kept(self):
        self.assertEqual(sanitize_text('Q&A; R&B; caf&eacute; &amp; more'),
                         'Q&A; R&B; café & more')


class _Cursor:
    def __init__(self, blocked=None):
        self.statements, self.lastrowid, self.rowcount, self.row = [], 0, 0, None
        self.blocked = blocked

    def execute(self, sql, params=None):
        self.statements.append((' '.join(sql.split()), params))
        self.row = None
        if 'ce.location_name' in sql:
            self.row = (1, 7, 'Old Hall', None, None, 'Listing event')
        elif 'SELECT blocked_location_names' in sql:
            self.row = (self.blocked,)
        elif 'COUNT(*)' in sql:
            self.row = (0,)
        if sql.lstrip().startswith('INSERT INTO crawl_events'):
            self.lastrowid += 1

    def executemany(self, sql, rows):
        self.statements.append((' '.join(sql.split()), rows))

    def fetchone(self):
        return self.row

    def sent(self, prefix):
        return [params for sql, params in self.statements if sql.startswith(prefix)]


class DetailAnswers(unittest.TestCase):
    TAGS = ({}, {}, set(), [])

    def _apply(self, data):
        cursor = _Cursor()
        apply_crawled_details(cursor, mock.Mock(), 5, data, self.TAGS)
        return cursor

    def test_an_answer_without_evidence_keeps_the_listing_tags(self):
        cursor = self._apply({'hashtags': [], 'emoji': '', 'location': 'New Hall'})
        self.assertEqual(cursor.sent('DELETE FROM crawl_event_tags'), [])
        self.assertEqual(cursor.sent('INSERT INTO crawl_event_tags'), [])

    def test_a_described_event_without_tags_still_replaces_them(self):
        # Ruling 2026-10-09: [] is a valid answer once the event is described.
        cursor = self._apply({'hashtags': [], 'emoji': '', 'description': 'A new book.'})
        self.assertEqual(len(cursor.sent('DELETE FROM crawl_event_tags')), 1)

    def test_tags_from_a_page_without_prose_still_replace(self):
        cursor = self._apply({'hashtags': ['Comedy'], 'emoji': '', 'location': 'New Hall'})
        self.assertEqual(len(cursor.sent('DELETE FROM crawl_event_tags')), 1)
        self.assertEqual(cursor.sent('INSERT INTO crawl_event_tags'), [[(5, 'Comedy')]])

    def test_detail_text_is_cleaned_like_listing_text(self):
        cursor = self._apply({
            'hashtags': [], 'emoji': '',
            'description': 'A show.\n\n&lt;img src=x onerror=alert(1)&gt; Doors 7pm.',
            'location': 'New <b>Hall</b>', 'sublocation': 'Room &lt;i&gt;2&lt;/i&gt;'})
        params = cursor.sent('UPDATE crawl_events SET')[0]
        self.assertEqual(params[:3], ['A show. Doors 7pm.', 'New Hall', 'Room 2'])


class BlockedLocations(unittest.TestCase):
    def _names(self, blocked):
        today = date.today()
        extracted = json.dumps({'events': [
            {'name': f'Show in {place}', 'location': place, 'description': 'A concert.',
             'url': '', 'occurrences': [{'start_date': (today + timedelta(days=9)).isoformat()}]}
            for place in ('Long Beach', 'River Hall')]})
        cursor = _Cursor(blocked)
        with mock.patch.object(db, 'get_extracted_content', return_value=(extracted, 7)), \
                mock.patch.object(db, 'get_crawled_content', return_value=''), \
                mock.patch.object(db, 'update_crawl_result_processed'), \
                mock.patch.object(processor, 'log_rejection'), \
                mock.patch('icon_catalog.record_unknown'):
            processor.process_events(cursor, mock.Mock(), 1, 'Site', '20270101', locations_map={},
                                     websites_map={}, tag_context=({}, {}, set(), []))
        return [params[1] for params in cursor.sent('INSERT INTO crawl_events (')]

    def test_a_stray_comma_blocks_nothing(self):
        for blocked in ('Long Beach, ,', ',Long Beach', 'Long Beach,'):
            with self.subTest(blocked=blocked):
                self.assertEqual(self._names(blocked), ['Show in River Hall'])
        self.assertEqual(self._names(' , '), ['Show in Long Beach', 'Show in River Hall'])


class ImageFilter(unittest.TestCase):
    def _kept(self, *urls):
        return extractor.extract_image_urls(' '.join(f'![]({u})' for u in urls))

    def test_the_host_does_not_decide(self):
        flyers = ['https://www.logosbooks.example/img/flyer.jpg',
                  'https://siliconbrewing.example/dec-flyer.png',
                  'https://buttonfactory.example/uploads/show.jpg',
                  'https://venue.example/uploads/lexicon-reading-flyer.jpg',
                  'https://gallery.example/works/tide-acryliconcanvas-24x36.jpg']
        self.assertEqual(self._kept(*flyers), flyers)

    def test_page_furniture_is_still_dropped(self):
        self.assertEqual(self._kept(
            'https://v.example/img/schoolLogo.png', 'https://v.example/img/sponsorlogo-2.jpg',
            'https://v.example/icons/facebook.png', 'https://v.example/a/SocialIcon.png',
            'https://v.example/a/IconRound.png', 'https://v.example/a/favicon.png',
            'https://v.example/a/buybutton1.png', 'https://v.example/a/White%20Logo.png',
            'https://cdn.example/crop?url=https%3A%2F%2Fv.example%2Flogos%2Fa.png&w=64'), [])


if __name__ == '__main__':
    unittest.main()
