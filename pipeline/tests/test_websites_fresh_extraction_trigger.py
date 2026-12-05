"""Editing a post-crawl extraction setting forces a fresh extraction (D11 / old A13).

db.find_prior_crawl_with_same_content copies a prior extraction when the crawled
text is byte-identical, and the hash cannot see settings that act after the
crawl. Until this trigger, a notes or exclusion edit did nothing until someone
set websites.fresh_extraction_after by hand (NECS w2573, 2026-12-02).

Runs the real migration file against the real `websites` definition from
schema.sql in a throwaway database (triggers cannot be created on TEMPORARY
tables), then checks extractor.fingerprint_invalidated end to end.
"""

import os
import re
import sys
import unittest
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MIGRATION = os.path.join(ROOT, 'database', 'migrations', '20261204_websites_fresh_extraction_trigger.sql')
SCHEMA = os.path.join(ROOT, 'database', 'schema.sql')
TRIGGER = 'websites_extraction_settings_fresh'

WATCHED = {
    'notes': "'Skip the members-only previews.'",
    'process_images': '1',
    'excluded_title_patterns': "'^Happy Hour$'",
    'force_chunked': '1',
    'max_records_per_chunk': '30',
    'blocked_location_names': "'Philadelphia'",
    'roving_organizer': '1',
}
UNWATCHED = {
    'last_crawled_at': 'NOW()',
    'crawl_frequency': '14',
    'crawl_frequency_locked': '1',
    'max_batches': '9',
    'max_content_chars': '400000',
    'disabled': '1',
    'crawl_after': "'2027-01-01'",
    'strict_name_match': '1',
    'skip_reenrichment': '1',
}


def _statements(sql):
    """Split like database/setup.py: drop full-line comments, split on ';'."""
    body = '\n'.join(line for line in sql.split('\n') if not line.strip().startswith('--'))
    return [s.strip() for s in body.split(';') if s.strip()]


def _websites_ddl():
    with open(SCHEMA) as f:
        schema = f.read()
    match = re.search(r'CREATE TABLE IF NOT EXISTS websites \(.*?\) ENGINE=[^;]*;', schema, re.S)
    return match.group(0)


def _trigger_statement(sql):
    return next(s for s in _statements(sql) if s.upper().startswith('CREATE TRIGGER'))


class TestTriggerText(unittest.TestCase):
    def test_schema_and_migration_define_the_same_trigger(self):
        with open(MIGRATION) as f:
            migration = f.read()
        with open(SCHEMA) as f:
            schema = f.read()
        self.assertEqual(_trigger_statement(schema), _trigger_statement(migration))

    def test_trigger_survives_setup_py_comment_stripping(self):
        # setup.py also cuts every line at an inline '--'.
        with open(SCHEMA) as f:
            self.assertNotIn('--', _trigger_statement(f.read()))


@unittest.skipUnless(os.environ.get('FOMO_TEST_TEMP_DB') == '1', 'Opt in to isolated MariaDB fixtures')
class TestFreshExtractionTrigger(unittest.TestCase):
    def setUp(self):
        config = dict(db.get_db_config())
        config.pop('database', None)
        name = 'fomo_fresh_trigger_test_' + uuid.uuid4().hex
        admin = db.mysql.connector.connect(**config, autocommit=True)
        self.addCleanup(admin.close)
        with admin.cursor() as cursor:
            cursor.execute(f'CREATE DATABASE `{name}`')

        def cleanup():
            with admin.cursor() as cursor:
                cursor.execute(f'DROP DATABASE `{name}`')
        self.addCleanup(cleanup)
        self.conn = db.mysql.connector.connect(**config, database=name, autocommit=True)
        self.addCleanup(self.conn.close)
        self.cur = self.conn.cursor(buffered=True)
        self.cur.execute(_websites_ddl())
        self._migrate()
        self.cur.execute("INSERT INTO websites (id, name) VALUES (1, 'Site')")

    def _migrate(self):
        with open(MIGRATION) as f:
            for statement in _statements(f.read()):
                self.cur.execute(statement)

    def _set(self, column, value, extra=''):
        self.cur.execute(f'UPDATE websites SET {column} = {value}{extra} WHERE id = 1')

    def _fresh(self):
        self.cur.execute('SELECT fresh_extraction_after, fresh_extraction_after >= NOW() - INTERVAL 5 SECOND '
                         'FROM websites WHERE id = 1')
        return self.cur.fetchone()

    def _reset(self, value='NULL'):
        self.cur.execute(f'UPDATE websites SET fresh_extraction_after = {value} WHERE id = 1')

    def test_only_the_new_trigger_exists_on_websites(self):
        self.cur.execute('SELECT TRIGGER_NAME, ACTION_TIMING, EVENT_MANIPULATION FROM information_schema.TRIGGERS '
                         "WHERE TRIGGER_SCHEMA = DATABASE() AND EVENT_OBJECT_TABLE = 'websites'")
        self.assertEqual(self.cur.fetchall(), [(TRIGGER, 'BEFORE', 'UPDATE')])

    def test_each_watched_setting_stamps_now(self):
        for column, value in WATCHED.items():
            with self.subTest(column=column):
                self._reset()
                self._set(column, value)
                stamp, recent = self._fresh()
                self.assertIsNotNone(stamp)
                self.assertEqual(recent, 1)

    def test_clearing_a_setting_also_stamps(self):
        self._set('notes', WATCHED['notes'])
        self._reset()
        self._set('notes', 'NULL')
        self.assertIsNotNone(self._fresh()[0])

    def test_unwatched_columns_leave_it_alone(self):
        self._reset("'2026-01-01 00:00:00'")
        for column, value in UNWATCHED.items():
            with self.subTest(column=column):
                self._set(column, value)
                self.assertEqual(str(self._fresh()[0]), '2026-01-01 00:00:00')

    def test_rewriting_the_same_value_is_not_a_change(self):
        self._set('notes', WATCHED['notes'])
        self._reset()
        self._set('notes', WATCHED['notes'])
        self._set('force_chunked', '0')  # NOT NULL DEFAULT 0: unchanged
        self.assertIsNone(self._fresh()[0])

    def test_manual_stamp_still_works_and_a_watched_edit_wins(self):
        self._reset("'2026-01-01 00:00:00'")
        self.assertEqual(str(self._fresh()[0]), '2026-01-01 00:00:00')
        self._set('notes', WATCHED['notes'], ", fresh_extraction_after = NULL")
        self.assertEqual(self._fresh()[1], 1)

    def test_migration_is_rerunnable(self):
        self._migrate()
        self.test_only_the_new_trigger_exists_on_websites()

    def test_fingerprint_copy_is_refused_after_a_notes_edit(self):
        import extractor
        self.cur.execute('CREATE TABLE crawl_results (id INT PRIMARY KEY, website_id INT, '
                         'crawled_at DATETIME, extracted_at DATETIME)')
        self.cur.execute('INSERT INTO crawl_results VALUES (10, 1, NOW() - INTERVAL 2 HOUR, '
                         'NOW() - INTERVAL 1 HOUR)')
        self.assertFalse(extractor.fingerprint_invalidated(self.cur, 10))
        self._set('crawl_frequency', '3')
        self.assertFalse(extractor.fingerprint_invalidated(self.cur, 10))
        self._set('notes', WATCHED['notes'])
        self.assertTrue(extractor.fingerprint_invalidated(self.cur, 10))


if __name__ == '__main__':
    unittest.main()
