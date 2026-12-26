"""scripts/add_websites.php and add_locations.php: each entry is saved whole or refused, out loud.

A copy of the real script runs with a filled-in array against a temporary database.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PHP = shutil.which('php') or next((p for p in ('/Applications/XAMPP/bin/php',) if os.path.exists(p)), None)
TABLES = ('websites', 'website_urls', 'website_locations', 'website_tags', 'locations', 'location_tags',
          'location_alternate_names', 'tag_hierarchy', 'tags')
CONFIG = """coverage:
  # comment
  bbox:
    min_lat: 39.50    # south
    max_lat: 42.30

    min_lng: -74.90
    max_lng: -71.75
other: 1
"""


@unittest.skipUnless(PHP and os.environ.get('FOMO_TEST_TEMP_DB') == '1',
                     'set FOMO_TEST_TEMP_DB=1 (and install PHP) to use a temporary database')
class AddHelperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import mysql.connector
        cls.name = f'fomo_test_add_{uuid.uuid4().hex[:10]}'
        cls.connection = mysql.connector.connect(host='localhost', user='root', password='', autocommit=True)
        cls.addClassCleanup(cls.connection.close)
        cls.sql(f'CREATE DATABASE {cls.name} CHARACTER SET utf8mb4')
        cls.addClassCleanup(cls.sql, f'DROP DATABASE {cls.name}')
        cls.sql(f'USE {cls.name}')
        cls.sql('SET FOREIGN_KEY_CHECKS = 0')
        schema = (ROOT / 'database' / 'schema.sql').read_text()
        for table in TABLES:
            cls.sql(re.search(rf'CREATE TABLE IF NOT EXISTS {table} \(.*?\n\) ENGINE[^;]*', schema, re.S).group(0))
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.folder = Path(temp.name)
        (cls.folder / 'scripts').mkdir()
        (cls.folder / 'config').mkdir()
        (cls.folder / 'config' / 'testville.yaml').write_text(CONFIG)
        if (ROOT / 'scripts' / 'city_box.php').exists():
            shutil.copy(ROOT / 'scripts' / 'city_box.php', cls.folder / 'scripts')

    @classmethod
    def sql(cls, statement):
        cursor = cls.connection.cursor()
        cursor.execute(statement)
        return cursor.fetchall() if cursor.with_rows else None

    def setUp(self):
        for table in TABLES:
            self.sql(f'DELETE FROM {table}')

    def run_helper(self, kind, *entries, args=()):
        source = (ROOT / 'scripts' / f'add_{kind}.php').read_text()
        source = source.replace("'dbname' => 'fomo'", f"'dbname' => '{self.name}'")
        empty = f'$new_{kind} = [\n];'
        self.assertIn(empty, source)
        payload = f"$new_{kind} = json_decode(file_get_contents(__DIR__ . '/entries.json'), true);"
        (self.folder / 'scripts' / f'add_{kind}.php').write_text(source.replace(empty, payload))
        (self.folder / 'scripts' / 'entries.json').write_text(json.dumps(entries))
        result = subprocess.run([PHP, str(self.folder / 'scripts' / f'add_{kind}.php'), *args], capture_output=True,
                                text=True, env=os.environ | {'FOMO_CITY': 'testville'})
        return result.returncode, result.stdout

    def counts(self, *tables):
        return [self.sql(f'SELECT COUNT(*) FROM {table}')[0][0] for table in tables]

    SITE = {'name': 'Hall', 'base_url': 'https://hall.test/', 'urls': ['https://hall.test/a', 'https://hall.test/b'],
            'tags': ['Jazz']}
    PLACE = {'name': 'Hall', 'description': 'A hall.', 'address': '1 Main St', 'lat': 40.7, 'lng': -74.0, 'emoji': 'H',
             'tags': ['Music'], 'alternate_names': ['The Hall']}

    def test_a_website_that_fails_halfway_leaves_nothing_and_can_be_retried(self):
        status, output = self.run_helper('websites', self.SITE | {'tags': ['Jazz', 'Jazz']},
                                         {'name': 'Other', 'base_url': 'https://other.test/'})
        self.assertEqual(status, 1, output)
        self.assertIn('ERROR: Hall not added', output)
        self.assertNotIn('ADD: Hall', output)
        self.assertEqual(self.sql('SELECT name FROM websites'), [('Other',)])
        self.assertEqual(self.counts('website_urls', 'website_tags'), [0, 0])
        status, output = self.run_helper('websites', self.SITE)
        self.assertEqual(status, 0, output)
        self.assertEqual(self.counts('websites', 'website_urls', 'website_tags'), [2, 2, 1])

    def test_js_code_is_stored_with_each_crawl_url(self):
        status, output = self.run_helper('websites', self.SITE | {
            'js_code': 'site()', 'urls': ['https://hall.test/a', {'url': 'https://hall.test/b', 'js_code': 'own()'}]})
        self.assertEqual(status, 0, output)
        self.assertEqual(self.sql('SELECT url, js_code, sort_order FROM website_urls ORDER BY sort_order'),
                         [('https://hall.test/a', 'site()', 0), ('https://hall.test/b', 'own()', 1)])

    def test_unknown_keys_and_unusable_urls_are_refused_before_anything_is_written(self):
        for entry, message in ((self.SITE | {'process_images': 1}, 'unknown key(s): process_images'),
                               (self.SITE | {'urls': [{'link': 'https://hall.test/a'}]}, "each of 'urls' must be"),
                               ({'name': 'Hall', 'base_url': 'https://hall.test/', 'js_code': 'x()'}, "'js_code' needs 'urls'")):
            status, output = self.run_helper('websites', entry)
            self.assertEqual(status, 1, output)
            self.assertIn(message, output)
        self.assertEqual(self.counts('websites'), [0])

    def test_a_missing_location_or_parent_refuses_the_website(self):
        for key in ('location', 'parent'):
            for args in ((), ('--dry-run',)):
                status, output = self.run_helper('websites', self.SITE | {key: 'Nowhere'}, args=args)
                self.assertEqual(status, 1, output)
                self.assertIn("'Nowhere' not found", output)
        self.assertEqual(self.counts('websites'), [0])

    def test_a_location_that_fails_halfway_leaves_nothing(self):
        status, output = self.run_helper('locations', self.PLACE | {'tags': ['Music', 'Music']})
        self.assertEqual(status, 1, output)
        self.assertEqual(self.counts('locations', 'tags', 'location_tags', 'location_alternate_names'), [0, 0, 0, 0])
        status, output = self.run_helper('locations', self.PLACE)
        self.assertEqual(status, 0, output)
        self.assertEqual(output.count('WARNING'), 1, output)
        self.assertIn('no venue type', output)
        self.assertEqual(self.counts('locations', 'tags', 'location_tags', 'location_alternate_names'), [1, 1, 1, 1])
        status, output = self.run_helper('locations', self.PLACE)
        self.assertEqual((status, 'SKIP: Hall' in output), (0, True), output)

    def test_a_location_gets_every_curated_parent_of_its_tags(self):
        names = ('Jazz Club', 'Music Venue', 'Performance Space', 'Greenwich Village', 'Manhattan', 'Neighborhood')
        for number, name in enumerate(names, 1):
            self.sql(f"INSERT INTO tags (id, name, type, scope) VALUES ({number}, '{name}', 'tag', 'venue')")
        # The same name under events is another tag, and a keyword parent is not a filter.
        self.sql("INSERT INTO tags (id, name, type, scope) VALUES (7, 'Music Venue', 'tag', 'event'), (8, 'Old', 'keyword', 'venue')")
        for parent, child in ((2, 1), (3, 2), (5, 4), (6, 5), (8, 1)):
            self.sql(f'INSERT INTO tag_hierarchy (parent_tag_id, child_tag_id) VALUES ({parent}, {child})')
        status, output = self.run_helper('locations', self.PLACE | {'tags': ['Jazz Club', 'Greenwich Village', 'Music Venue']})
        self.assertEqual(status, 0, output)
        self.assertIn('Tags (parents added): ', output)
        self.assertNotIn('WARNING', output)
        self.assertEqual(sorted(self.sql('SELECT tag_id FROM location_tags')), [(1,), (2,), (3,), (4,), (5,)])

    def test_an_area_tag_never_brings_in_a_contradicting_region(self):
        for number, name in enumerate(('Neighborhood', 'New Jersey', 'Westchester', 'Passaic County', 'Hawthorne', 'Bar'), 1):
            self.sql(f"INSERT INTO tags (id, name, type, scope) VALUES ({number}, '{name}', 'tag', 'venue')")
        for parent, child in ((1, 2), (1, 3), (2, 4), (4, 5)):
            self.sql(f'INSERT INTO tag_hierarchy (parent_tag_id, child_tag_id) VALUES ({parent}, {child})')
        self.sql("INSERT INTO locations (id, name, address, lat, lng) VALUES (900, 'Diner', '2 Elm St, Hawthorne, NJ 07506', 40.7, -74.0)")
        self.sql('INSERT INTO location_tags (location_id, tag_id) VALUES (900, 2)')
        cases = (('9 Elm Ave, Hawthorne, NJ 07506', [], [(2,), (4,), (5,), (6,)], None),
                 ('9 Elm Ave, Hawthorne, NY 10532', [], [(5,), (6,)], 'contradicts the address'),
                 ('9 Elm Ave', ['Westchester'], [(3,), (5,), (6,)], 'contradicts the region you gave'))
        for number, (address, extra, expected, warning) in enumerate(cases):
            with self.subTest(address=address, extra=extra):
                name = f'Tavern {number}'
                status, output = self.run_helper('locations', self.PLACE | {
                    'name': name, 'address': address, 'alternate_names': [], 'tags': ['Hawthorne', 'Bar', *extra]})
                self.assertEqual(status, 0, output)
                rows = self.sql(f"SELECT tag_id FROM location_tags JOIN locations l ON l.id = location_id WHERE l.name = '{name}'")
                self.assertEqual(sorted(rows), expected, output)
                self.assertIn(warning, output) if warning else self.assertNotIn('WARNING', output)

    def test_a_location_needs_a_description_and_tags(self):
        status, output = self.run_helper('locations', {k: v for k, v in self.PLACE.items()
                                                       if k not in ('description', 'tags', 'address', 'alternate_names')})
        self.assertEqual(status, 1, output)
        for message in ("'description' is required", "'tags' is required", "no 'address'", "no 'alternate_names'"):
            self.assertIn(message, output)

    def test_coordinates_outside_the_region_are_refused_unless_marked(self):
        for lat, lng, message in ((-74.0, 40.7, 'look swapped'), (0, 0, 'outside the region'), (51.5, -0.1, 'outside_region')):
            status, output = self.run_helper('locations', self.PLACE | {'lat': lat, 'lng': lng})
            self.assertEqual(status, 1, output)
            self.assertIn(message, output)
        self.assertEqual(self.counts('locations'), [0])
        status, output = self.run_helper('locations', self.PLACE | {'lat': 51.5, 'lng': -0.1, 'outside_region': True})
        self.assertEqual(status, 0, output)

    def test_a_dry_run_writes_nothing(self):
        for kind, entry in (('websites', self.SITE), ('locations', self.PLACE)):
            status, output = self.run_helper(kind, entry, args=('--dry-run',))
            self.assertEqual(status, 0, output)
            self.assertIn('[DRY RUN] Would add: Hall', output)
        self.assertEqual(self.counts('websites', 'locations', 'tags'), [0, 0, 0])


if __name__ == '__main__':
    unittest.main()
