"""A throwaway MariaDB database, built from database/schema.sql, for tests that
run the real merge.

Mock cursors tie a test to the text of each query, so they break on a refactor
and miss behaviour. Here a test states what the sites listed, runs
`merger.merge_crawl_events`, and reads the rows that came out:

    class MyTests(MergeTestCase):
        def test_something(self):
            hall = self.world.location('Harbor Hall')
            site = self.world.website('Harbor', 'https://harbor.test/events')
            crawl = self.world.crawl(site)
            self.world.listing(crawl, 'Moonlight Concert', [(self.world.day(10), '7pm')],
                               url='https://harbor.test/e/1', location_id=hall)
            self.world.merge()
            [event] = self.world.events()

Everything is real: foreign keys and their cascades, collations, REGEXP, the
duplicate cleanup and the archival tail. The database lives as long as the test
process and never touches `fomo`. Opt in with FOMO_TEST_TEMP_DB=1
(scripts/run_tests.py sets it when the server is up).
"""
import atexit
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
import io
import json
import os
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'pipeline'))
import db  # noqa: E402
import merger  # noqa: E402
from db import create_connection  # noqa: E402

SCHEMA = ROOT / 'database' / 'schema.sql'
_SQL_TOKEN_RE = re.compile(
    r"""'(?:[^'\\]|\\.|'')*'|"(?:[^"\\]|\\.)*"|`[^`]*`|--[^\n]*|/\*.*?\*/|;|[^'"`;/-]+|.""", re.S)

_database = None  # (connection, name), one per process


def schema_statements(sql):
    """Statements of a SQL script; quotes and comments may hold semicolons."""
    statements, current = [], []
    for token in _SQL_TOKEN_RE.findall(sql):
        if token == ';':
            statements.append(''.join(current).strip())
            current = []
        elif not token.startswith(('--', '/*')):
            current.append(token)
    statements.append(''.join(current).strip())
    return [s for s in statements if s]


def open_database():
    """The process's scratch database as a live connection, built on first use."""
    global _database
    if _database is None:
        conn = create_connection()
        if conn is None:
            raise RuntimeError('MariaDB is not running')
        name = f'fomo_test_merge_{os.getpid()}'
        cursor = conn.cursor()
        cursor.execute(f'DROP DATABASE IF EXISTS `{name}`')
        cursor.execute(f'CREATE DATABASE `{name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci')
        _database = (conn, name)
        atexit.register(_drop_database)
        cursor.execute(f'USE `{name}`')
        for statement in schema_statements(SCHEMA.read_text(encoding='utf-8')):
            if not re.match(r'CREATE DATABASE\b|USE\b', statement, re.I):
                cursor.execute(statement)
        conn.commit()
    conn, name = _database
    conn.rollback()
    return conn, name


def _drop_database():
    conn, name = _database
    try:
        conn.rollback()
        conn.cursor().execute(f'DROP DATABASE IF EXISTS `{name}`')
    finally:
        conn.close()


class MergeWorld:
    """What the sites listed, and what the merge made of it."""

    def __init__(self):
        self.conn, self.database = open_database()
        self.cur = self.conn.cursor(buffered=True)
        self.log = ''
        self._files = 0
        self.today = date.today()
        self._empty()

    def _empty(self):
        self.cur.execute('SELECT DATABASE()')
        if self.cur.fetchone()[0] != self.database:
            raise RuntimeError('Refusing to empty a database this harness did not create')
        self.cur.execute('SET FOREIGN_KEY_CHECKS = 0')
        self.cur.execute('SHOW TABLES')
        for (table,) in self.cur.fetchall():
            self.cur.execute(f'DELETE FROM `{table}`')
        self.cur.execute('SET FOREIGN_KEY_CHECKS = 1')
        self.conn.commit()
        self.forget_tags()

    @staticmethod
    def forget_tags():
        """Tag ids db.py keeps for the process belong to one world only."""
        db._format_tag_id_cache = db._topic_root_cache = db._other_tag_id_cache = None

    # ── Plain SQL ──
    def rows(self, sql, params=()):
        self.cur.execute(sql, params)
        return self.cur.fetchall()

    def value(self, sql, params=()):
        rows = self.rows(sql, params)
        return rows[0][0] if rows else None

    def insert(self, table, **columns):
        self.cur.execute(
            f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join(['%s'] * len(columns))})",
            tuple(columns.values()))
        self.conn.commit()
        return self.cur.lastrowid

    def execute(self, sql, params=()):
        self.cur.execute(sql, params)
        self.conn.commit()

    def day(self, offset):
        return self.today + timedelta(days=offset)

    # ── The world the merge reads ──
    def location(self, name, lat=40.7, lng=-74.0, **columns):
        return self.insert('locations', name=name, lat=lat, lng=lng, **columns)

    def website(self, name, *urls, locations=(), **columns):
        site = self.insert('websites', name=name, **columns)
        for url in urls:
            self.insert('website_urls', website_id=site, url=url)
        for location in locations:
            self.insert('website_locations', website_id=site, location_id=location)
        return site

    def tag(self, name, parent=None, type='tag', scope='event'):
        tag_id = self.insert('tags', name=name, type=type, scope=scope)
        if parent is not None:
            self.insert('tag_hierarchy', parent_tag_id=parent, child_tag_id=tag_id)
        self.forget_tags()
        return tag_id

    def crawl(self, website_id, days_ago=0, **columns):
        when = datetime.now().replace(microsecond=0) - timedelta(days=days_ago)
        run = self.value('SELECT id FROM crawl_runs WHERE run_date = %s', (when.date(),))
        if run is None:
            run = self.insert('crawl_runs', run_date=when.date())
        self._files += 1
        columns = {'status': 'processed', 'crawled_at': when, 'processed_at': when, **columns}
        return self.insert('crawl_results', crawl_run_id=run, website_id=website_id,
                           filename=f'crawl_{self._files}.json', **columns)

    def listing(self, crawl, name, slots=(), tags=(), raw=None, **columns):
        """One extracted record. A slot is (date, time[, end date[, end time]])."""
        ce = self.insert('crawl_events', crawl_result_id=crawl, name=name,
                         raw_data=json.dumps(raw) if raw is not None else None, **columns)
        for order, slot in enumerate(slots):
            start, start_time, end, end_time = (*slot, None, None, None)[:4]
            self.insert('crawl_event_occurrences', crawl_event_id=ce, start_date=start,
                        start_time=start_time, end_date=end, end_time=end_time, sort_order=order)
        for tag in tags:
            self.insert('crawl_event_tags', crawl_event_id=ce, tag=tag)
        return ce

    def event(self, name, slots=(), urls=(), **columns):
        """An event already in the database."""
        event = self.insert('events', name=name, **columns)
        for order, slot in enumerate(slots):
            start, start_time, end, end_time = (*slot, None, None, None)[:4]
            self.insert('event_occurrences', event_id=event, start_date=start,
                        start_time=start_time or '', end_date=end, end_time=end_time or '',
                        sort_order=order)
        for order, url in enumerate(urls):
            self.insert('event_urls', event_id=event, url=url, sort_order=order)
        return event

    def link(self, event, crawl_event):
        self.insert('event_sources', event_id=event, crawl_event_id=crawl_event)

    # ── Running it, and what came out ──
    def merge(self, website_ids=None):
        """Run the real merge; (new events, merged listings). Output in `self.log`."""
        out = io.StringIO()
        try:
            with redirect_stdout(out):
                return merger.merge_crawl_events(self.cur, self.conn, website_ids=website_ids)
        finally:
            self.log = out.getvalue()

    def events(self):
        """Every event, oldest first, as a dict with its slots, links, tags and sources."""
        self.cur.execute('SELECT id, name, description, emoji, location_id, location_name, '
                         'sublocation, website_id, archived, suppressed, event_type '
                         'FROM events ORDER BY id')
        names = [d[0] for d in self.cur.description]
        found = [dict(zip(names, row)) for row in self.cur.fetchall()]
        for event in found:
            of = (event['id'],)
            event['slots'] = [(start, time or '') for start, time in self.rows(
                'SELECT start_date, start_time FROM event_occurrences WHERE event_id = %s '
                'ORDER BY start_date, start_time', of)]
            event['urls'] = [url for (url,) in self.rows(
                'SELECT url FROM event_urls WHERE event_id = %s ORDER BY sort_order, id', of)]
            event['tags'] = sorted(tag for (tag,) in self.rows(
                'SELECT t.name FROM event_tags et JOIN tags t ON t.id = et.tag_id '
                'WHERE et.event_id = %s', of))
            event['sources'] = [ce for (ce,) in self.rows(
                'SELECT crawl_event_id FROM event_sources WHERE event_id = %s '
                'ORDER BY crawl_event_id', of)]
        return found


@unittest.skipUnless(os.environ.get('FOMO_TEST_TEMP_DB') == '1',
                     'Opt in to scratch-database merge tests with FOMO_TEST_TEMP_DB=1')
class MergeTestCase(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.world = MergeWorld()
