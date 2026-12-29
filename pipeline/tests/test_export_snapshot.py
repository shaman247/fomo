"""The site export end to end on a small SQLite database: sections, organizers, order, tag ids."""
import contextlib
from datetime import date, timedelta
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import exporter

TODAY = date(2027, 1, 4)
SCHEMA = """
CREATE TABLE events (id INTEGER PRIMARY KEY, name, short_name, description, emoji, location_name, sublocation,
    website_id, location_id, event_type, section, archived DEFAULT 0, suppressed DEFAULT 0, updated_at DEFAULT 'before');
CREATE TABLE event_occurrences (id INTEGER PRIMARY KEY, event_id, start_date DAY, start_time, end_date DAY, end_time);
CREATE TABLE event_urls (id INTEGER PRIMARY KEY, event_id, url, sort_order DEFAULT 0);
CREATE TABLE broken_links (url_hash, url, reason, checked_at);
CREATE TABLE event_tags (event_id, tag_id);
CREATE TABLE tags (id INTEGER PRIMARY KEY, name, type, scope);
CREATE TABLE locations (id INTEGER PRIMARY KEY, name, lat DEFAULT 40.0, lng DEFAULT -73.0, emoji, alt_emoji, address,
    short_name, very_short_name, description);
CREATE TABLE location_tags (location_id, tag_id);
CREATE TABLE location_alternate_names (id INTEGER PRIMARY KEY, location_id, alternate_name);
CREATE TABLE websites (id INTEGER PRIMARY KEY, name, base_url, disabled DEFAULT 0, source_type DEFAULT 'primary',
    parent_website_id);
CREATE TABLE website_locations (id INTEGER PRIMARY KEY, website_id, location_id, url, is_primary DEFAULT 1);
CREATE TABLE event_sources (event_id, crawl_event_id);
CREATE TABLE crawl_events (id INTEGER PRIMARY KEY, crawl_result_id);
CREATE TABLE crawl_results (id INTEGER PRIMARY KEY, website_id);
CREATE TABLE edits (id INTEGER PRIMARY KEY, table_name, record_id, field_name, old_value, new_value);
"""
sqlite3.register_converter('DAY', lambda value: date.fromisoformat(value.decode()))


class Cursor:
    """MySQL spelling on SQLite."""
    def __init__(self, connection):
        self.cursor = connection.cursor()

    def execute(self, sql, args=()):
        self.cursor.execute(sql.replace('%s', '?'), [a.isoformat() if isinstance(a, date) else a for a in args])

    def fetchall(self):
        return self.cursor.fetchall()

    def fetchone(self):
        return self.cursor.fetchone()


class ExportTestCase(unittest.TestCase):
    def setUp(self):
        self.connection = sqlite3.connect(':memory:', detect_types=sqlite3.PARSE_DECLTYPES)
        self.addCleanup(self.connection.close)
        self.connection.executescript(SCHEMA)
        # Rows without a full ORDER BY come back in another order, as after a plan change.
        self.connection.execute('PRAGMA reverse_unordered_selects = ON')
        self.cursor = Cursor(self.connection)

    def insert(self, table, **row):
        self.connection.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                                list(row.values()))

    def event(self, number, days=(0,), spans=(), website=None, location=1, **row):
        self.insert('events', **{'id': number, 'name': f'Event {number}', 'location_id': location, 'website_id': website,
                                 'event_type': 'Class', **row})
        self.insert('event_urls', event_id=number, url=f'https://example.test/{number}')
        for start, end in [*((d, None) for d in days), *spans]:
            self.insert('event_occurrences', event_id=number, start_date=(TODAY + timedelta(start)).isoformat(),
                        end_date=None if end is None else (TODAY + timedelta(end)).isoformat())


class SectionTests(ExportTestCase):
    def classify(self):
        with contextlib.redirect_stdout(io.StringIO()):
            exporter.classify_event_sections(self.cursor, self.connection)
        return dict(self.connection.execute('SELECT id, section FROM events').fetchall())

    def test_section_follows_the_current_dates(self):
        weekly, two = range(0, 42, 7), (0, 7)
        self.event(1, weekly)
        self.event(2, weekly, section='Events')   # first listed with two dates
        self.event(3, two, section='Ongoing')     # its span was repaired
        self.event(4, (), [(-10, 5)], section='Events')
        self.event(5, two, section='Events')
        self.event(6, (-30, -23, -16, -9, 5), section='Events')  # past dates count
        self.assertEqual(self.classify(), {1: 'Ongoing', 2: 'Ongoing', 3: 'Events', 4: 'Ongoing',
                                           5: 'Events', 6: 'Ongoing'})
        stamps = {row[0] for row in self.connection.execute('SELECT updated_at FROM events')}
        self.assertEqual(stamps, {'before'})

    def test_recorded_choices_and_custom_sections_stay(self):
        weekly = range(0, 42, 7)
        for number, section, edits in [
                (1, 'Events', [('Ongoing', 'Events')]),                       # chosen by hand
                (2, 'Events', [('Events', 'Ongoing'), ('Ongoing', None)]),    # choice withdrawn
                (3, 'Exhibits', []),                                          # no automatic value
                (4, None, [('Ongoing', 'Events')])]:                          # reset by a repair script
            self.event(number, weekly, section=section)
            for old, new in edits:
                self.insert('edits', table_name='events', record_id=number, field_name='section',
                            old_value=old, new_value=new)
        self.assertEqual(self.classify(), {1: 'Events', 2: 'Ongoing', 3: 'Exhibits', 4: 'Ongoing'})

    def test_archived_and_undated_events_are_left_alone(self):
        self.event(1, range(0, 42, 7), section='Events', archived=1)
        self.event(2, ())
        self.assertEqual(self.classify(), {1: 'Events', 2: None})


class ExportTests(ExportTestCase):
    def export(self, sources=None):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name) / 'src/data'
        self.data.mkdir(parents=True)
        (self.data / 'events.remainder7.json').write_text('[]')  # an earlier, larger export
        with contextlib.ExitStack() as stack:
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stack.enter_context(patch.object(exporter, 'SCRIPT_DIR', str(Path(temp.name) / 'pipeline')))
            stack.enter_context(patch.object(exporter, 'get_active_date_window',
                                             return_value=(TODAY, TODAY + timedelta(days=90))))
            for name in ('load_assignments', 'export_contexts', 'load_endpoint_precision'):
                stack.enter_context(patch.object(exporter, name, return_value={}))
            stack.enter_context(patch.object(exporter, '_load_source_sites', return_value=sources or {}))
            stack.enter_context(patch.object(exporter.db, 'get_tag_hierarchy_for_export', return_value=[]))
            stack.enter_context(patch('tag_hierarchy_policy.validate_hierarchy'))
            self.stats = exporter.export_events(self.cursor)
        self.manifest = self.read('manifest.json')
        chunks = [f'day{i}' for i in range(4)] + self.manifest['remainderChunks']
        return {e['id']: e for chunk in chunks for e in self.read(f'events.{chunk}.json')}

    def read(self, name):
        return json.loads((self.data / name).read_text())

    def test_manifest_describes_the_files_and_old_chunks_are_gone(self):
        self.insert('locations', id=1, name='Venue')
        self.event(3, (0, 1, 30))
        self.event(1, (5,))
        self.event(2, (0,), [(6, 8)])
        self.assertEqual(sorted(self.export()), [1, 2, 3])
        self.assertEqual(self.manifest['eventCount'], 3)
        listed = {f'events.{c}.json' for c in self.manifest['remainderChunks']}
        self.assertEqual({p.name for p in self.data.glob('events.remainder[0-9]*.json')
                          if '.desc.' not in p.name}, listed)
        self.assertEqual([self.manifest['chunkDates'][c] for c in self.manifest['remainderChunks']],
                         [['2027-01-04', '2027-02-03'], ['2027-01-04', '2027-01-12']])
        self.assertEqual([p.name for p in self.data.iterdir() if p.name.startswith('.')], [])

    def test_ties_are_ordered_by_id_not_by_the_query_plan(self):
        self.insert('locations', id=1, name='Venue')
        for number in (9, 4, 7):
            self.event(number)
        for time, end in (('7pm', '9pm'), ('7pm', '8pm')):
            self.insert('event_occurrences', event_id=4, start_date=TODAY.isoformat(), start_time=time, end_time=end)
        events = self.export()
        self.assertEqual([e['id'] for e in self.read('events.day0.json')], [4, 7, 9])
        self.assertEqual([o[3] for o in events[4]['occurrences']], [None, '9pm', '8pm'])

    def test_a_day_file_has_the_whole_night(self):
        self.insert('locations', id=1, name='Venue')
        day = lambda n: (TODAY + timedelta(days=n)).isoformat()
        for number, dates in enumerate([
                (day(2), '12:30am', None, None),    # on the night of day 1
                (day(1), '11pm', None, None),       # on for hours, for all we know
                (day(1), '11pm', None, '6am'),      # its last day is missing
                (day(1), '11pm', day(2), '6am'),
                (day(1), '7pm', None, None),
                (day(2), '6am', None, None),
                (day(2), None, None, None)], start=1):
            self.event(number, ())
            self.insert('event_occurrences', event_id=number, **dict(zip(('start_date', 'start_time', 'end_date', 'end_time'), dates)))
        self.export()
        self.assertEqual([[e['id'] for e in self.read(f'events.day{i}.json')] for i in range(4)],
                         [[], [2, 3, 4, 5, 1], [2, 3, 4, 1, 6, 7], []])

    def test_shorter_titles_come_from_the_name_the_venue_and_the_sites_past_events(self):
        self.insert('locations', id=1, name='Harbor Library & Annex', short_name='Harbor')
        self.insert('websites', id=5, name='Library')
        for number, title in enumerate(('Paper Boats', 'Tin Whistles', 'Clay Pots'), start=10):
            self.event(number, (-400,), website=5, name=f'Rainy Hours: {title}', archived=1)
        self.event(1, website=5, name='Rainy Hours: Kites and Lanterns', short_name='An old name')
        self.event(2, website=5, name='*Glass Blowing* for Everyone at Harbor (Ages 9+)')
        self.event(3, website=5, name='Paper Boats')
        events = self.export()
        self.assertEqual({number: event.get('short_titles') for number, event in events.items()}, {
            1: ['Kites and Lanterns'],
            2: ['Glass Blowing for Everyone at Harbor', 'Glass Blowing for Everyone'],
            3: None})
        self.assertFalse(any('short_name' in event for event in events.values()))

    def test_a_venue_is_not_its_own_organizer(self):
        for number in (1, 2, 3):
            self.insert('locations', id=number, name=f'Venue {number}')
        for number, parent, venues in [(10, None, [1]),               # a venue's site
                                       (11, 10, [1]),                 # its Instagram
                                       (20, None, []), (21, 20, [2]), (22, 20, [3]),  # a library system
                                       (30, None, [])]:               # a promoter
            self.insert('websites', id=number, name=f'Site {number}', parent_website_id=parent)
            for venue in venues:
                self.insert('website_locations', website_id=number, location_id=venue)
        self.event(1, website=11, location=1)
        self.event(2, website=10, location=2)
        self.event(3, website=21, location=2)
        self.event(4, website=10, location=1)
        self.event(5, website=30, location=1)
        events = self.export({1: {10, 11}, 3: {21}, 4: {30, 10}, 5: {30}})
        organizers = {number: event.get('organizer_ids') for number, event in events.items()}
        self.assertEqual(organizers, {
            1: None,    # the venue's own event, listed by both of its sites
            2: [10],    # the same organizer away from home
            3: [20],    # one branch of several: the system stays reachable
            4: [30],    # a promoter also lists it
            5: [30]})
        self.assertEqual(self.stats['organizer_root_ids'], {10, 20, 30})


class TagIdTests(unittest.TestCase):
    def test_only_names_structured_search_can_look_up_are_published(self):
        rows = [dict(zip(('id', 'name', 'type', 'scope'), row)) for row in [
            (1, 'Jazz', 'tag', 'event'), (2, 'venue:Oldtown', 'tag', 'venue'),
            (3, 'Oldtown', 'keyword', 'event'),    # an area: looked up without the prefix
            (4, 'Riverside', 'keyword', 'event'),  # a configured area
            (5, 'jam session', 'keyword', 'event'), (6, 'venue:rooftop', 'keyword', 'venue')]]
        config = {'frontend': {'neighborhood_selector': {'groups': {'City': ['Riverside']}}}}
        with patch.object(exporter.city_config, 'get_config', return_value=config):
            self.assertEqual(exporter.published_tag_ids(rows),
                             {'Jazz': 1, 'venue:Oldtown': 2, 'Oldtown': 3, 'Riverside': 4})
        with patch.object(exporter.city_config, 'get_config', return_value={}):
            self.assertEqual(set(exporter.published_tag_ids(rows)), {'Jazz', 'venue:Oldtown', 'Oldtown'})


if __name__ == '__main__':
    unittest.main()
