"""The scripts in database/: setup.py, migrate_schema.py and apply_migration.py.

setup.py's old splitter cut statements at semicolons inside column COMMENTs, so 8 of 45
tables were never created while the script still printed success.
"""
import contextlib
import io
import os
import re
import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'database'))

import apply_migration  # noqa: E402
import migrate_schema  # noqa: E402
import setup  # noqa: E402


class SplitterTests(unittest.TestCase):
    def test_semicolons_quotes_and_dashes_inside_strings_are_kept(self):
        sql = """-- a comment; with 'quotes
CREATE TABLE a (x INT COMMENT 'one; two -- three', y INT COMMENT 'it''s; "fine"'); # tail; comment
/* block; comment */ INSERT INTO `a;b` VALUES ("x\\"; y", '\\'; z');
SELECT 1"""
        self.assertEqual(setup.split_statements(sql), [
            """CREATE TABLE a (x INT COMMENT 'one; two -- three', y INT COMMENT 'it''s; "fine"')""",
            """INSERT INTO `a;b` VALUES ("x\\"; y", '\\'; z')""",
            'SELECT 1'])

    def test_delimiter_lines_keep_trigger_bodies_whole(self):
        sql = 'SELECT 1;\nDELIMITER $$\nCREATE TRIGGER t BEGIN SET @a=1; END$$\nDELIMITER ;\nSELECT 2;'
        self.assertEqual(setup.split_statements(sql),
                         ['SELECT 1', 'CREATE TRIGGER t BEGIN SET @a=1; END', 'SELECT 2'])

    def test_every_table_in_schema_sql_is_one_whole_statement(self):
        text = (ROOT / 'database' / 'schema.sql').read_text(encoding='utf-8')
        declared = re.findall(r'^CREATE TABLE IF NOT EXISTS (\w+)', text, re.M)
        self.assertGreater(len(declared), 40)
        self.assertEqual(setup.schema_tables(), declared)
        for statement in setup.schema_statements():
            if statement.startswith('CREATE TABLE'):
                self.assertRegex(statement, r'(?s)\)\s*ENGINE=[^)]*$')


@unittest.skipUnless(os.environ.get('FOMO_TEST_TEMP_DB') == '1', 'needs MariaDB (FOMO_TEST_TEMP_DB=1)')
class BuildTests(unittest.TestCase):
    def setUp(self):
        self.name = f'fomo_test_setup_{uuid.uuid4().hex[:8]}'
        for config in (setup.DB_CONFIG['local'], migrate_schema.DB_CONFIG['local']):
            patcher = patch.dict(config, database=self.name)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.sql, f'DROP DATABASE IF EXISTS `{self.name}`')
        self.quiet(setup.create_database)

    def sql(self, statement):
        connection = setup.create_connection(with_database=False)
        cursor = connection.cursor()
        cursor.execute(statement)
        rows = cursor.fetchall() if cursor.with_rows else None
        connection.close()
        return rows

    def quiet(self, function, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            result = function(*args)
        self.output = out.getvalue()
        return result

    def tables(self):
        return {row[0] for row in self.sql(
            f"SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA = '{self.name}'")}

    def test_builds_every_table_twice_and_drops_them_all(self):
        connection = setup.create_connection()
        self.addCleanup(connection.close)
        self.assertTrue(self.quiet(setup.create_schema, connection), self.output)
        self.assertEqual(self.tables(), set(setup.schema_tables()))
        cursor = connection.cursor()
        cursor.execute("INSERT INTO tags (id, name, type, scope) VALUES (1, 'Jazz Club', 'keyword', 'venue')")
        with self.assertRaisesRegex(setup.Error, 'event_tags requires event tags'):
            cursor.execute('INSERT INTO event_tags (event_id, tag_id) VALUES (1, 1)')
        connection.rollback()
        cursor.close()
        self.assertTrue(self.quiet(setup.create_schema, connection), self.output)
        self.assertTrue(self.quiet(setup.drop_tables, connection), self.output)
        self.assertEqual(self.tables(), set())

    def test_a_failed_statement_is_reported_and_fails_the_run(self):
        connection = setup.create_connection()
        self.addCleanup(connection.close)
        with patch.object(setup, 'schema_statements',
                          return_value=['CREATE TABLE ok (id INT)', 'CREATE TABLE broken (id NOPE)']):
            self.assertFalse(self.quiet(setup.create_schema, connection))
        self.assertIn('CREATE TABLE broken', self.output)
        self.assertNotIn('successfully', self.output)

    def test_drift_report_names_every_kind_of_difference(self):
        connection = setup.create_connection()
        self.addCleanup(connection.close)
        self.assertTrue(self.quiet(setup.create_schema, connection), self.output)
        cursor = connection.cursor(buffered=True)
        self.assertEqual(migrate_schema.structure_differences(cursor, self.name), [])
        for statement in ('ALTER TABLE feedback MODIFY page_url VARCHAR(100)',
                          'DROP TRIGGER tags_scope_update',
                          'ALTER TABLE website_urls DROP FOREIGN KEY website_urls_ibfk_1',
                          'ALTER TABLE feedback ADD INDEX extra (page_url)',
                          'DROP TABLE event_scores',
                          'CREATE TABLE leftover (id INT)'):
            cursor.execute(statement)
        report = '\n'.join(migrate_schema.structure_differences(cursor, self.name))
        for expected in ('column feedback.page_url: is (varchar(100)', 'trigger tags.tags_scope_update: missing',
                         'foreign key website_urls.website_id: missing', 'index feedback.extra: not in schema.sql',
                         'table event_scores: missing', 'table leftover: not in schema.sql'):
            self.assertIn(expected, report)
        self.assertEqual(self.sql(f"SHOW DATABASES LIKE '{self.name}_schema_check%'"), [])

    def test_migrations_are_applied_once_and_recorded(self):
        connection = setup.create_connection()
        self.addCleanup(connection.close)
        self.assertTrue(setup.is_empty(connection))
        self.assertTrue(self.quiet(setup.create_schema, connection), self.output)
        self.assertFalse(setup.is_empty(connection))
        folder = ROOT / 'database' / 'migrations'
        name = '20261204_websites_fresh_extraction_trigger.sql'

        def run(*args):
            with patch.object(sys, 'argv', ['apply_migration.py', *args]):
                return self.quiet(apply_migration.main)
        self.assertEqual(run(name), 0, self.output)
        self.assertEqual(run(name), 1)
        self.assertIn('Already applied', self.output)
        self.assertEqual(run('../schema.sql'), 1)
        self.assertEqual(run(), 0)
        self.assertRegex(self.output, rf'\d{{4}}-\d\d-\d\d \S+ +{name}')
        self.assertIn('not recorded', self.output)
        setup.record_migrations(connection)
        self.assertEqual(run(), 0)
        self.assertNotIn('not recorded', self.output)
        self.assertEqual(self.sql(f'SELECT COUNT(*) FROM `{self.name}`.schema_migrations'),
                         [(len(list(folder.glob('*.sql'))),)])

    def test_the_record_migration_creates_its_table_on_an_older_database(self):
        connection = setup.create_connection()
        self.addCleanup(connection.close)
        cursor = connection.cursor()
        cursor.execute('CREATE TABLE feedback (id INT)')
        name = '20261223_schema_migrations.sql'
        with patch.object(sys, 'argv', ['apply_migration.py', name]):
            self.assertEqual(self.quiet(apply_migration.main), 0, self.output)
        rows = dict(self.sql(f'SELECT filename, note FROM `{self.name}`.schema_migrations'))
        self.assertIsNone(rows[name])
        self.assertEqual(set(rows), {p.name for p in (ROOT / 'database' / 'migrations').glob('*.sql')
                                     if p.name <= name})


if __name__ == '__main__':
    unittest.main()
