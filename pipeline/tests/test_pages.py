"""Event and venue pages, their data, and the calendar of saved events (src/pages, api/calendar.php, page_data.py).

Runs the real files under PHP's built-in server with the site's own rewrite rules, on a
small export made here. ?now= sets the clock; PHP accepts it from this server only.
"""
import asyncio
import gzip
import html
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'pipeline'))
sys.path.insert(0, str(ROOT / 'pipeline/tests'))

import page_data
from test_php_endpoints import PHP, PhpServer

LOOKS = {'icons': {'jazz': 'jazz.abc.svg', 'star': 'star.abc.svg'}, 'emoji': {'🎷': 'jazz'}, 'fallback': 'star',
         'colors': {'Performance': ['#ff0000', '#990000'], 'Other': ['#aaaaaa', '#555555']}}
CONFIG = {'frontend': {'site_name': 'Test City', 'domain': 'events.test', 'timezone': 'America/New_York', 'description': 'A map.', 'currency': 'USD',
                       'list_pages': {'region': 'the test area', 'areas': {'the Bronx': ['Bronx'], 'Big Town': ['Bronx', 'Hills']},
                                      'topics': {'music': {'name': 'Music', 'phrase': 'live music', 'types': ['Concert']},
                                                 'science': {'name': 'Science', 'tags': ['Science']}}}},
          'geotags': ['Bronx', 'Hills', 'Mott Haven']}
FACTS = {1: ['2027-03-04', 2, '2027-03-01'], 2: ['2027-03-03', 1, '2027-02-20'], 3: ['2027-01-02', 1, '2027-01-02']}
HIERARCHY = {'tags': [{'name': 'Music', 'parents': []}, {'name': 'Jazz', 'parents': ['Music']}],
             'format_only_tags': [], 'formats': {'Performance': ['Concert']}}
NOW = '?now=2027-03-05T20:30'  # a Friday


def event(id, name, occurrences, place=7, **more):
    return {'id': id, 'name': name, 'occurrences': occurrences, 'place_id': place, 'lat': 40.7, 'lng': -74.0, 'emoji': '🎷',
            'event_type': 'Concert', 'tags': ['Music', 'Jazz'], 'urls': [f'https://venue.test/{id}'], 'organizer_ids': [1]} | more


EVENTS = [
    event(1, 'Trio & "Friends" <b>', [['2027-03-05', '8pm', None, ''], ['2027-03-12', '8pm', None, '10pm']]),
    event(2, 'Late Set', [['2027-03-05', '11pm', None, '1am']]),
    event(3, 'Photographs', [['2027-02-01', '', '2027-04-30', '']]),
    event(4, 'Over', [['2027-03-04', '7pm', None, '']]),
    event(5, 'Elsewhere', [['2027-03-06', '7:30pm', None, '9pm']], place=8, tags=['Free']),
    event(300, '*Summer* Party', [['2027-07-01', '6pm', None, '']], place=8),
]
VENUES = [{'id': 7, 'name': 'Blue Room', 'address': '1 Main St, New York, NY', 'lat': 40.7, 'lng': -74.0, 'emoji': '🎷',
           'tags': ['venue:Bronx', 'venue:Mott Haven', 'venue:Bar']},
          {'id': 8, 'name': 'Green Room', 'address': '', 'lat': 40.71, 'lng': -74.01, 'tags': ['venue:Hills']}]


def write_export(folder):
    folder.mkdir(parents=True)
    texts = {'1': 'Three players. </script><script>alert(1)</script>', '2': 'No description available.'}
    for name, content in {'manifest.json': {'days': ['2027-03-04'], 'remainderChunks': ['remainder']},
                          'events.day0.json': EVENTS[:4], 'events.remainder.json': EVENTS[2:],
                          'events.day0.desc.json': texts, 'events.remainder.desc.json': {}, 'locations.day0.json': VENUES[:1],
                          'locations.remainder.json': VENUES, 'organizers.json': {'1': {'name': 'Blue Room'}},
                          'tag_hierarchy.json': HIERARCHY}.items():
        (folder / name).write_text(json.dumps(content))


class PageDataTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name) / 'data'
        write_export(self.data)
        self.files, self.icons = page_data.records(self.data, LOOKS, CONFIG, {90: 1, 91: 12345, 2: 1}, FACTS)

    def test_events_are_split_by_id_and_listed_once(self):
        self.assertEqual(self.files['events/44.json'][300]['name'], 'Summer Party')  # 300 % 256
        self.assertEqual([e['id'] for e in self.files['venues/7.json'][7]['events']], [1, 2, 3, 4])
        self.assertEqual(self.icons, {'jazz.abc.svg', 'star.abc.svg'})

    def test_records_leave_out_what_the_page_says_already(self):
        record = self.files['events/1.json'][1]
        self.assertEqual((record['tags'], record['by'], record['slug']), (['Jazz'], [], 'trio-friends-b'))
        self.assertEqual(self.files['events/2.json'][2]['text'], '')

    def test_online_only_needs_the_tag_and_the_words(self):
        with mock.patch.dict(EVENTS[1], tags=['Virtual'], location='Online'), mock.patch.dict(EVENTS[4], location='Zoom'):
            shutil.rmtree(self.data)
            write_export(self.data)
        files, _ = page_data.records(self.data, LOOKS, CONFIG, {}, FACTS)
        found = {id: (event['online'], event['onlineOnly']) for name, file in files.items() if name.startswith('events/') for id, event in file.items()}
        self.assertEqual((found[2], found[5], found[1]), ((True, True), (False, False), (False, False)))

    def test_icons_are_drawn_outside_the_event_loop_of_a_pipeline_run(self):
        loops = []  # Playwright's sync API refuses to start where one is running
        with mock.patch.object(page_data, '_draw_missing_icons', lambda *_: loops.append(asyncio._get_running_loop())):
            async def publish():
                return page_data.draw_icons({'jazz.abc.svg'}, self.data / 'icons')
            self.assertEqual(asyncio.run(publish()), 1)
        self.assertEqual(loops, [None])

    def test_only_useful_redirects_are_kept(self):
        self.assertEqual(self.files['redirects.json'], {90: 1})  # 12345 is not exported, 2 still is

    def test_chains_of_merges_lead_to_the_last_event(self):
        class Cursor:
            def execute(self, _): pass
            def fetchall(self): return [(1, 2), (2, 3), (8, 9), (9, 8)]
        redirects = page_data.load_redirects(Cursor())
        self.assertEqual((redirects[1], redirects[2]), (3, 3))

    def test_slug(self):
        self.assertEqual(page_data.slug("Sh*t & Champagne’s Café — 'Night'"), 'sh-t-champagnes-cafe-night')
        self.assertEqual(page_data.slug('漢字'), '')
        self.assertEqual(page_data.slug('word ' * 20), '-'.join(['word'] * 12))

    def test_sitemap_lists_every_page(self):
        self.assertIn('<loc>https://events.test/event/300-summer-party</loc>', self.files['sitemap-events.xml'])
        self.assertIn('<loc>https://events.test/venue/7-blue-room</loc>', self.files['sitemap-venues.xml'])
        self.assertIn('/event/1-trio-friends-b</loc><lastmod>2027-03-01</lastmod>', self.files['sitemap-events.xml'])

    # ---- Lists ----

    def day(self, day):
        file = self.files[f'days/{date.fromisoformat(day).toordinal() % page_data.DAY_FILES}.json']
        self.assertEqual(file['day'], day)
        return file['rows']

    def test_a_day_holds_what_starts_on_it(self):
        self.assertEqual({row['id'] for row in self.day('2027-03-05')}, {1, 2})  # not the exhibition, which is a run
        self.assertEqual([row['id'] for row in self.files['runs.json']['rows']], [3])
        self.assertEqual(self.day('2027-03-12')[0]['dates'][0][0], '2027-03-12')

    def test_an_overnight_event_is_not_a_run(self):
        self.assertFalse(page_data._is_run(['2027-03-05', '10pm', '2027-03-06', '4am']))
        self.assertTrue(page_data._is_run(['2027-03-05', '10am', '2027-03-06', '4pm']))
        self.assertTrue(page_data._is_run(['2027-03-05', '', '2027-03-06', '']))

    def test_areas_and_topics_come_from_the_config(self):
        row = next(row for row in self.day('2027-03-05') if row['id'] == 1)
        self.assertEqual((row['areas'], row['topics']), (['bronx', 'big-town', 'mott-haven'], ['music']))
        self.assertEqual(self.files['lists.json']['areas']['bronx'], {'name': 'the Bronx', 'main': True, 'week': 3})
        self.assertEqual(self.files['lists.json']['checked'], '2027-03-04')

    def test_what_was_not_seen_for_long_comes_last(self):
        record = self.files['events/1.json'][1]
        self.assertGreater(page_data._score(record, 1, '2027-03-04'), page_data._score(record | {'checked': '2027-01-02'}, 1, '2027-03-04'))
        self.assertGreater(page_data._score(record, 1, '2027-03-04'), page_data._score(record, 30, '2027-03-04'))

    def test_search_engines_get_only_lists_with_enough_in_them(self):
        self.assertEqual(self.files['sitemap-lists.xml'].count('<loc>'), 1)  # /events itself
        self.assertIn('sitemap-lists.xml', self.files['sitemap.xml'])

    def test_an_area_with_nearly_all_of_a_topic_is_not_offered_too(self):
        with mock.patch.multiple(page_data, SITEMAP_MINIMUM=1, NEAR_COPY=0.8):
            files, _ = page_data.records(self.data, LOOKS, CONFIG, {}, FACTS)
        paths = re.findall('<loc>https://events.test(.*?)</loc>', files['sitemap-lists.xml'])
        self.assertIn('/events/music', paths)
        self.assertNotIn('/events/big-town/music', paths)       # all 4
        self.assertIn('/events/bronx/music', paths)             # 3 of the 4
        self.assertLessEqual({'/events/big-town', '/events/big-town/free'}, set(paths))  # only topics have such twins

    def test_the_export_day_is_the_citys_and_lasts_until_4am(self):
        import constants
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None): return cls.moment.astimezone(tz) if tz else cls.moment.replace(tzinfo=None)
        for utc, day in (('2027-03-06T01:00', 5), ('2027-03-06T08:30', 5), ('2027-03-06T09:30', 6)):  # 8pm, 3:30am, 4:30am
            Clock.moment = datetime.fromisoformat(utc + '+00:00')
            with mock.patch.object(constants, 'datetime', Clock):
                self.assertEqual(constants.get_active_date_window('America/New_York')[0], date(2027, 3, day), utc)
                self.assertEqual(constants.get_active_date_window()[0], date(2027, 3, 6), utc)

    def test_lists_are_uploaded_after_the_events_they_name(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ('days/1.json.gz', 'events/1.json.gz', 'lists.json.gz', 'venues/2.json.gz', 'runs.json.gz'):
                (Path(folder) / 'pages' / name).parent.mkdir(parents=True, exist_ok=True)
                (Path(folder) / 'pages' / name).touch()
            self.assertEqual(page_data.page_files(folder)[:2], ['pages/events/1.json.gz', 'pages/venues/2.json.gz'])

    def test_without_settings_there_are_no_lists(self):
        files, _ = page_data.records(self.data, LOOKS, {'frontend': {k: v for k, v in CONFIG['frontend'].items() if k != 'list_pages'}})
        self.assertEqual((files['lists.json']['areas'], files['sitemap-lists.xml'].count('<loc>')), ({}, 0))


@unittest.skipUnless(PHP, 'PHP is not installed')
class PagesTests(unittest.TestCase):
    request = PhpServer.request

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.temp.cleanup)
        root = Path(cls.temp.name)
        web = cls.web = root / 'web'
        shutil.copytree(ROOT / 'src/pages', web / 'pages')
        shutil.copytree(ROOT / 'src/api', web / 'api')
        shutil.copy(ROOT / 'src/.htaccess', web)
        write_export(web / 'data')
        files, _ = page_data.records(web / 'data', LOOKS, CONFIG, {90: 1}, FACTS)
        for name, content in files.items():
            path = web / 'data/pages' / f'{name}.gz'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(gzip.compress((content if isinstance(content, str) else json.dumps(content)).encode()))
        cls.calendars = root / 'calendars'
        (root / 'client.php').write_text(
            "<?php if (isset($_SERVER['HTTP_X_TEST_CLIENT'])) $_SERVER['REMOTE_ADDR'] = $_SERVER['HTTP_X_TEST_CLIENT'];")
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            cls.port = probe.getsockname()[1]
        cls.log_path = root / 'server.log'
        cls.log = open(cls.log_path, 'wb')
        cls.addClassCleanup(cls.log.close)
        cls.server = subprocess.Popen(
            [PHP, '-d', f'auto_prepend_file={root}/client.php', '-d', 'log_errors=1', '-d', 'display_errors=1', '-d', 'error_reporting=-1',
             '-S', f'127.0.0.1:{cls.port}', '-t', str(web), str(ROOT / 'pipeline/tests/pages_router.php')],
            stdout=cls.log, stderr=cls.log, env=os.environ | {'FOMO_CALENDAR_DIR': str(cls.calendars)})
        cls.addClassCleanup(lambda: (cls.server.terminate(), cls.server.wait()))
        for _ in range(100):
            try:
                socket.create_connection(('127.0.0.1', cls.port), 0.2).close()
                return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError('php -S did not start')

    def setUp(self):
        shutil.rmtree(self.calendars, ignore_errors=True)

    def tearDown(self):
        self.assertNotRegex(self.log_path.read_text(), 'PHP (Warning|Fatal|Deprecated|Notice)')

    def page(self, path, status=200):
        got, text = self.request('GET', path)
        self.assertEqual(got, status, text[:300])
        return text

    def post(self, body, client='198.51.100.1', **headers):
        status, text = self.request('POST', '/api/calendar.php', body, client, **({'Content_Type': 'application/json'} | headers))
        return status, json.loads(text) if text.startswith('{') else text

    # ---- Pages ----

    def test_addresses_and_tags_are_worded_as_in_the_app(self):
        code = f"require '{ROOT}/src/pages/lib.php'; echo json_encode([short_address('33 E 17th St, New York, NY 10003, USA'), short_address('USA Hall'), tag_name('Storytelling / Theater'), tag_name('Jazz')]);"
        out = subprocess.run([PHP, '-r', code], capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(out), ['33 E 17th St, New York, NY 10003', 'USA Hall', 'Storytelling', 'Jazz'])

    def test_a_picture_is_no_page_unless_it_is_all_there_is(self):
        code = (f"require '{ROOT}/src/pages/lib.php'; require '{ROOT}/src/pages/lists.php'; $links = fn(...$urls) => web_links(['urls' => $urls]);"
                "echo json_encode([$links('https://a.test/flyer.JPG?w=2', 'https://a.test/show', 'mailto:x@a.test'), $links('https://a.test/flyer.png')]);")
        out = subprocess.run([PHP, '-r', code], capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(out), [['https://a.test/show'], ['https://a.test/flyer.png']])

    def test_event_page_shows_the_next_date_and_escapes_everything(self):
        text = self.page('/event/1-trio-friends-b' + NOW)
        self.assertIn('Trio &amp; &quot;Friends&quot; &lt;b&gt;', text)
        self.assertIn('Fri, Mar 12: 8pm to 10pm', text)
        self.assertNotIn('<script>alert(1)', text)
        data = json.loads(re.search(r'ld\+json">(.*?)</script>', text, re.S)[1])
        source, trail = data.pop(), data.pop()
        self.assertEqual((source['lastReviewed'], source['isBasedOn']), ('2027-03-04', ['https://venue.test/1']))
        self.assertIn('Last checked Mar 4, listed on 2 sites.', text)
        self.assertEqual([entry['startDate'] for entry in data], ['2027-03-05T20:00:00-05:00', '2027-03-12T20:00:00-05:00'])
        self.assertEqual(data[0]['location']['address'], {'@type': 'PostalAddress', 'streetAddress': '1 Main St', 'addressLocality': 'New York', 'addressRegion': 'NY'})
        self.assertEqual([(step['name'], step.get('item')) for step in trail['itemListElement']], [('Events', 'http://localhost/events'), ('Trio & "Friends" <b>', None)])
        self.assertFalse({'offers', 'eventAttendanceMode'} & set(data[0]))
        self.assertIn('<link rel="canonical" href="http://localhost/event/1-trio-friends-b">', text)

    @contextmanager
    def edited(self, name, change):
        """A file of data/pages with some values changed for one test."""
        file = self.web / 'data/pages' / f'{name}.json.gz'
        before = file.read_bytes()
        content = json.loads(gzip.decompress(before))
        change(content)
        file.write_bytes(gzip.compress(json.dumps(content).encode()))
        try:
            yield
        finally:
            file.write_bytes(before)

    def data(self, path):
        text = self.page(path + NOW)
        return text, json.loads(re.search(r'ld\+json">(.*?)</script>', text, re.S)[1])

    def test_an_online_event_is_not_at_its_organizers_address(self):
        with self.edited('events/1', lambda events: events['1'].update(online=True, onlineOnly=True)):
            text, data = self.data('/event/1-trio-friends-b')
            self.assertEqual((data[0]['location'], data[0]['eventAttendanceMode']),
                             ({'@type': 'VirtualLocation', 'url': 'https://venue.test/1'}, 'https://schema.org/OnlineEventAttendanceMode'))
            self.assertIn('<b>Online</b></p><p>Hosted by <a href="/venue/7-blue-room', text)
            self.assertIn('&lt;b&gt; (online) · ', text)  # the title
            for gone in ('1 Main St', '>Directions<', '&lt;b&gt; at Blue Room'):
                self.assertNotIn(gone, text)
            self.assertIn('LOCATION:Online\r\n', self.page('/event/1-trio-friends-b.ics' + NOW))
            self.assertIn('Online, Blue Room', self.page('/events/today' + NOW))

    def test_an_event_that_is_also_online_keeps_its_address(self):
        with self.edited('events/1', lambda events: events['1'].update(online=True, onlineOnly=False)):
            text, data = self.data('/event/1-trio-friends-b')
            self.assertEqual([place['@type'] for place in data[0]['location']], ['Place', 'VirtualLocation'])
            self.assertEqual(data[0]['eventAttendanceMode'], 'https://schema.org/MixedEventAttendanceMode')
            self.assertIn('Also listed as online.', text)
            self.assertIn('1 Main St', text)

    def test_a_free_event_has_a_price_of_zero(self):
        event = self.data('/event/5-elsewhere')[1][0]
        self.assertEqual((event['offers'], event['isAccessibleForFree']), ({'@type': 'Offer', 'price': '0', 'priceCurrency': 'USD'}, True))
        self.assertNotIn('address', event['location'])  # its venue has none

    def test_the_line_above_a_page_names_the_lists_around_it(self):
        def grow(lists):
            for area in lists['areas'].values():
                area['week'] = 400 if area['main'] else 50
            lists['areas']['big-town']['week'] = 900
        with self.edited('lists', grow):
            for path, name in (('/event/1-trio-friends-b', 'Trio & "Friends" <b>'), ('/venue/7-blue-room', 'Blue Room')):
                text, data = self.data(path)
                line = re.search(r'<nav class="trail".*?</nav>', text, re.S)[0]
                shown = re.findall(r'href="([^"?]*)[^"]*">([^<]*)<', line)
                self.assertEqual(shown, [('/events', 'Events'), ('/events/bronx', 'The Bronx'), ('/events/mott-haven', 'Mott Haven')])
                steps = next(entry for entry in data if entry['@type'] == 'BreadcrumbList')['itemListElement']
                self.assertEqual([step['position'] for step in steps], [1, 2, 3, 4])
                self.assertEqual([(step.get('item', '').removeprefix('http://localhost'), step['name']) for step in steps], [*shown, ('', name)])

    def test_addresses_are_taken_apart_only_when_that_is_safe(self):
        cases = {'33 E 17th St, New York, NY 10003, USA': ['33 E 17th St', 'New York', 'NY', '10003', 'US'],
                 '10 Main St, Suite 5, White Plains, NY 10601': ['10 Main St, Suite 5', 'White Plains', 'NY', '10601', 'US'],
                 'Central Park, New York, NY, USA': ['Central Park', 'New York', 'NY', None, 'US'],
                 'Brooklyn, NY': [None, 'Brooklyn', 'NY', None, None],
                 '10 Rue de Rivoli, 75004 Paris, France': ['10 Rue de Rivoli, 75004 Paris, France', None, None, None, None],
                 '1 Front St W, Toronto, ON M5J 2X5, Canada': ['1 Front St W, Toronto, ON M5J 2X5, Canada', None, None, None, None]}
        script = f"require {json.dumps(str(ROOT / 'src/pages/lib.php'))}; echo json_encode(array_map('postal_address', json_decode($argv[1], true)));"
        made = json.loads(subprocess.run([PHP, '-r', script, json.dumps(list(cases))], capture_output=True, text=True, check=True).stdout)
        for (address, parts), entry in zip(cases.items(), made):
            self.assertEqual([entry.get(key) for key in ('streetAddress', 'addressLocality', 'addressRegion', 'postalCode', 'addressCountry')], parts, address)

    def test_other_words_in_the_address_lead_to_the_right_one(self):
        for path in ('/event/1', '/event/1-old-name'):
            self.assertEqual(self.request('GET', path)[0], 301)
        self.assertEqual(self.request('GET', '/event/90-merged')[0], 301)

    def test_events_that_are_over_or_unknown(self):
        self.assertIn('This event is over', self.page('/event/4-over' + NOW))
        self.assertIn('noindex', self.page('/event/4-over' + NOW))
        for path in ('/event/99999', '/venue/99999', '/event/99999.png'):
            self.assertIn(self.request('GET', path)[0], (302, 404))
        self.assertIn('There is no such page', self.page('/event/1/more', 404))

    def test_venue_page_lists_what_is_coming(self):
        text = self.page('/venue/7-blue-room' + NOW)
        self.assertIn('3 upcoming events', text)
        self.assertLess(text.index('Late Set'), text.index('Photographs'))  # a run comes after the dated ones
        self.assertNotIn('/event/4-', text)

    def test_an_event_its_site_no_longer_shows_says_so(self):
        self.assertIn('Not seen on its site since Jan 2', self.page('/event/3-photographs' + NOW))
        self.assertNotIn('Last checked', self.page('/event/5-elsewhere' + NOW))  # nothing is known

    # ---- Lists ----

    def listed(self, path, now=NOW):
        data = json.loads(self.page(path + '.json' + now))
        return [event['id'] for event in data['events']], [event['id'] for event in data.get('ongoing', [])]

    def test_lists_by_time(self):  # it is Friday, 8:30pm
        self.assertEqual(self.listed('/events/today'), ([1, 2], [3]))
        self.assertEqual(self.listed('/events/tonight'), ([1, 2], [3]))
        self.assertEqual(self.listed('/events/tomorrow'), ([5], [3]))
        self.assertEqual(self.listed('/events/this-weekend'), ([1, 2, 5], [3]))
        self.assertEqual(self.listed('/events'), ([1, 2, 5], [3]))
        self.assertEqual(self.listed('/events/2027-03-12')[0], [1])

    def test_a_night_ends_in_the_morning(self):
        self.assertEqual(self.listed('/events/tonight', '?now=2027-03-06T00:30')[0], [2])  # Friday's, on until 1am
        self.assertEqual(self.listed('/events/tonight', '?now=2027-03-06T09:00')[0], [5])

    def test_the_weekend_is_this_one_until_it_is_over(self):
        self.assertEqual(self.listed('/events/this-weekend', '?now=2027-03-03T12:00')[0], [1, 2, 5])
        self.assertEqual(self.listed('/events/this-weekend', '?now=2027-03-06T01:30')[0], [5])
        self.assertEqual(self.listed('/events/this-weekend', '?now=2027-03-08T00:30')[0], [1])  # the next one

    def test_lists_by_area_price_and_topic(self):
        self.assertEqual(self.listed('/events/bronx')[0], [1, 2])
        self.assertEqual(self.listed('/events/big-town/free')[0], [5])
        self.assertEqual(self.listed('/events/music/tomorrow')[0], [5])
        self.assertEqual(self.listed('/events/science'), ([], []))

    def test_list_page(self):
        text = self.page('/events/bronx/music' + NOW)
        self.assertIn('<h1>Live music in the Bronx this week</h1>', text)
        self.assertIn('Trio &amp; &quot;Friends&quot; &lt;b&gt;', text)
        self.assertIn('<a href="https://venue.test/1" rel="noopener nofollow">venue.test</a>, last checked Mar 4', text)
        self.assertNotIn('<script>alert(1)', text)
        self.assertIn('noindex', text)  # not in the sitemap
        self.assertNotIn('noindex', self.page('/events' + NOW))
        self.assertIn('noindex', self.page('/events' + NOW + '&page=2'))
        self.assertIn('<link rel="canonical" href="http://localhost/events/bronx/music">', text)
        self.assertIn('Nothing is listed', self.page('/events/science' + NOW))

    def test_a_run_whose_start_is_not_known_has_none(self):
        code = f"require '{self.web}/pages/lib.php'; require '{self.web}/pages/lists.php';"
        for precision, keys in (("['start' => 'as_of']", ['when', 'end']), ("['end' => 'open']", ['when', 'start']), ('[]', ['when', 'start', 'end'])):
            result = subprocess.run([PHP, '-r', code + f"echo json_encode(array_keys(occurrence_json(['day' => '2027-01-01', 'lastDay' => '2027-02-01',"
                                     f" 'start' => new DateTimeImmutable('2027-01-01'), 'end' => null, 'isTimed' => false, 'isRun' => true, 'precision' => {precision}])));"],
                                    capture_output=True, text=True, cwd=ROOT)
            self.assertIn(json.dumps(keys, separators=(',', ':')), result.stdout, result.stdout + result.stderr)

    def test_one_address_for_each_list(self):
        for path in ('/events/music/bronx', '/events/', '/events/bronx/'):
            self.assertEqual(self.request('GET', path + NOW)[0], 301, path)
        for path in ('/events/nowhere', '/events/bronx/bronx', '/events/bronx/big-town', '/events/2027-02-30', '/events/2027-03-01', '/events/2099-01-01',
                     '/events/today/tonight', '/events/../lib'):
            self.assertIn(self.request('GET', path + NOW)[0], (400, 404), path)
        self.assertIn('bronx', json.loads(self.page('/events/nowhere.json' + NOW, 404))['areas'])
        self.assertEqual(self.request('POST', '/events')[0], 405)
        for query in ('&page=2', '&page=-1', '&page[]=3', '&page=99999999999999999999'):
            self.page('/events' + NOW + query)

    def test_a_list_leaves_out_an_event_whose_file_is_not_there_yet(self):  # in the middle of an upload
        file = next(path for path in self.web.glob('data/pages/events/*.json.gz') if '1' in json.loads(gzip.decompress(path.read_bytes())))
        before = file.read_bytes()
        file.write_bytes(gzip.compress(json.dumps({k: v for k, v in json.loads(gzip.decompress(before)).items() if k != '1'}).encode()))
        try:
            self.assertNotIn('/event/1-trio', self.page('/events/today' + NOW))
            self.assertEqual(self.listed('/events/today')[0], [2])
        finally:
            file.write_bytes(before)

    def test_a_slash_at_the_end_redirects(self):
        for path in ('/event/1-trio-friends-b/', '/venue/7-blue-room/'):
            self.assertEqual(self.request('GET', path + NOW)[0], 301, path)

    def test_no_link_to_a_list_redirects(self):
        for path in ('/events', '/events/bronx/free/music/tomorrow', '/event/1-trio-friends-b'):
            links = {html.unescape(link) for link in re.findall(r'href="(/events[^"]*)"', self.page(path + NOW))}
            self.assertGreater(len(links), 2, path)
            for link in links:
                self.assertEqual(self.request('GET', link)[0], 200, link)

    def test_json_says_what_is_known_and_where_it_is_from(self):
        first, _, third = json.loads(self.page('/events.json' + NOW))['events']
        self.assertEqual((first['start'], first['source_url'], first['last_checked'], first['venue']),
                         ('2027-03-05T20:00:00-05:00', 'https://venue.test/1', '2027-03-04', 'Blue Room'))
        self.assertNotIn('free', first)  # not stated is not the same as not free
        self.assertIs(third['free'], True)

    def test_preview_picture(self):
        connection = __import__('http.client').client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        connection.request('GET', '/event/1-trio-friends-b.png')
        response = connection.getresponse()
        self.assertEqual((response.status, response.read(4)), (200, b'\x89PNG'))

    def test_sitemap_and_closed_folders(self):
        self.assertIn('sitemap-events.xml', self.page('/sitemap.xml'))
        for now, left in (('2027-03-04T23:00', [1, 2, 3, 4, 5, 300]), ('2027-03-05T20:30', [1, 2, 3, 5, 300]), ('2027-05-01T00:30', [300])):
            text = self.page(f'/sitemap-events.xml?now={now}')
            self.assertEqual([int(id) for id in re.findall(r'/event/(\d+)', text)], left, now)  # what is over is not offered
            self.assertEqual((text.count('<url>'), text.count('</url>\n'), '<!--' in text), (len(left), len(left), False))
        for path in ('/data/pages/city.json.gz', '/pages/lib.php', '/pages/page.php', '/pages/calendar_store.php'):
            self.assertEqual(self.request('GET', path)[0], 403, path)

    # ---- Calendar files ----

    def test_event_file(self):
        text = self.page('/event/2-late-set.ics' + NOW)
        self.assertIn('DTSTART;TZID=America/New_York:20270305T230000\r\nDTEND;TZID=America/New_York:20270306T010000', text)
        self.assertTrue(all(len(line.encode()) <= 75 for line in text.split('\r\n')))
        self.request('GET', '/event/4-over.ics' + NOW)
        self.assertEqual(self.request('GET', '/event/4-over.ics' + NOW)[0], 404)

    def test_calendar_from_start_to_end(self):
        status, made = self.post({'action': 'save', 'events': [90, 3], 'places': [8], 'withPlaces': False, 'alert': 60})
        self.assertEqual(status, 200)
        feed = f"/calendar/{made['token']}.ics{NOW}"
        text = self.page(feed)
        self.assertEqual(text.count('BEGIN:VEVENT'), 3)  # both dates of the event 90 became, and the exhibition's last day
        self.assertIn('SUMMARY:Photographs (last day)', text)
        self.assertIn('TRIGGER:-PT60M', text)
        self.assertNotIn('Elsewhere', text)

        name = next(self.calendars.glob('*.json'), None) and [p.name for p in self.calendars.glob('*.json') if p.name != 'ratelimit.json'][0]
        self.assertNotIn(made['token'], name)
        kept = json.loads((self.calendars / name).read_text())
        self.assertEqual(set(kept), {'key', 'events', 'places', 'withPlaces', 'alert'})
        self.assertNotEqual(kept['key'], made['key'])

        change = {'action': 'save', 'token': made['token'], 'events': [], 'places': [8], 'withPlaces': True}
        self.assertEqual(self.post(change | {'key': 'wrong'})[0], 403)
        self.assertEqual(self.post(change | {'key': made['key']})[1]['token'], made['token'])
        self.assertIn('Elsewhere', self.page(feed))
        self.assertNotIn('Summer Party', self.page(feed))  # more than 30 days ahead

        self.assertEqual(self.post({'action': 'delete', 'token': made['token'], 'key': 'wrong'})[0], 403)
        self.assertEqual(self.post({'action': 'delete', 'token': made['token'], 'key': made['key']}), (200, {}))
        self.assertEqual(self.request('GET', feed)[0], 404)
        self.assertEqual(self.post(change | {'key': made['key']})[0], 404)

    def test_calendar_refuses_what_it_should(self):
        self.assertEqual(self.request('GET', '/api/calendar.php')[0], 405)
        self.assertEqual(self.post({'action': 'save'}, Origin='https://evil.test')[0], 403)
        self.assertEqual(self.post({'action': 'save'}, Content_Type='text/plain')[0], 415)
        self.assertEqual(self.post({'action': 'other'})[0], 400)
        self.assertEqual(self.post({'action': 'save', 'events': list(range(20000))})[0], 413)
        self.assertEqual(self.post({'action': 'save', 'token': '../../../etc/passwd'})[0], 404)
        self.assertEqual(self.request('GET', f"/calendar/{'a' * 32}.ics")[0], 404)

    def test_one_client_cannot_fill_the_disk(self):
        answers = [self.post({'action': 'save'}, client='198.51.100.9')[0] for _ in range(105)]
        self.assertEqual((answers[0], answers[-1]), (200, 429))
        self.assertEqual(self.post({'action': 'save'}, client='198.51.100.10')[0], 200)

    def test_odd_values_are_dropped(self):
        _, made = self.post({'action': 'save', 'events': [3, 3, '1', -4, 2.5, None], 'places': 'x', 'withPlaces': 'yes', 'alert': 7})
        path = next(p for p in self.calendars.glob('*.json') if p.name != 'ratelimit.json')
        kept = json.loads(path.read_text())
        self.assertEqual((kept['events'], kept['places'], kept['withPlaces'], kept['alert']), ([3], [], False, None))
        self.assertEqual(made['total'], 1)


if __name__ == '__main__':
    unittest.main()
