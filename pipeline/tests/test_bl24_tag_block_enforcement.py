"""BL24: a tag block binds even when the event already holds the tag.

Blocks copied onto a merge keeper (INSERT IGNORE) used to leave the keeper's
own row for that tag in place, so event_tags ∩ event_tag_blocks was non-empty
after merge-heavy runs. The database tests run on a scratch database or on
connection-local TEMPORARY tables (FOMO_TEST_TEMP_DB=1); no production rows are
read or changed.
"""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'pipeline'))
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import db
import merger
from merge_harness import MergeTestCase
from test_tag_facets import FakeTagCursor, reset_tag_caches

BLOCKED, OTHER = 20, 10


class WriterEnforcesBlocksTests(unittest.TestCase):
    def setUp(self):
        reset_tag_caches(self)

    def test_additive_upsert_strips_a_blocked_tag_the_event_already_holds(self):
        cur = FakeTagCursor('Talk', rows={'Music', 'Talk', 'Gathering', 'Format'}, blocks={'Music'})
        db.upsert_event_tags(cur, 1, ['Sports'])
        self.assertEqual(cur.tags(), {'Sports', 'Talk', 'Gathering', 'Format'})

    def test_additive_upsert_without_blocks_keeps_existing_rows(self):
        cur = FakeTagCursor('Talk', rows={'Music', 'Talk', 'Gathering', 'Format'})
        db.upsert_event_tags(cur, 1, ['Sports'])
        self.assertIn('Music', cur.tags())


class TempTablesMixin:
    SCHEMAS = {}

    def setUp(self):
        from db import create_connection
        self.conn = create_connection()
        self.assertIsNotNone(self.conn)
        self.addCleanup(self.conn.close)
        self.cur = self.conn.cursor()
        for table, schema in self.SCHEMAS.items():
            self.cur.execute(f'CREATE TEMPORARY TABLE {table} ({schema})')
        icons = patch('event_icon_assignments.merge_assignments')
        icons.start()
        self.addCleanup(icons.stop)

    def keeper_state(self, keep_id):
        self.cur.execute('SELECT tag_id FROM event_tags WHERE event_id=%s ORDER BY 1', (keep_id,))
        tags = [r[0] for r in self.cur.fetchall()]
        self.cur.execute('SELECT tag_id FROM event_tag_blocks WHERE event_id=%s ORDER BY 1', (keep_id,))
        return tags, [r[0] for r in self.cur.fetchall()]


class SameNameMergeBlockTests(MergeTestCase):
    def test_block_copied_onto_keeper_removes_keepers_tag(self):
        world = self.world
        hall, site = world.location('Centro'), world.website('Centro')
        kept_tag, blocked = world.tag('Other'), world.tag('Blocked')
        keeper, twin = (world.event('Lunch Hour Talk', [(world.day(3), '1pm', None, '2pm')],
                                    website_id=site, location_id=hall, location_name='Centro')
                        for _ in range(2))
        # Keeper (lower id) holds the tag; the twin carries the judged block.
        for event, tag in ((keeper, kept_tag), (keeper, blocked), (twin, kept_tag)):
            world.insert('event_tags', event_id=event, tag_id=tag)
        world.insert('event_tag_blocks', event_id=twin, tag_id=blocked, reason='judged')
        self.assertEqual(merger._deduplicate_same_name_events(
            world.cur, world.conn, world.today, website_ids=[site]), 1)
        [event] = world.events()
        self.assertEqual((event['id'], event['tags']), (keeper, ['Other']))
        self.assertEqual(world.rows('SELECT event_id, tag_id FROM event_tag_blocks'), [(keeper, blocked)])


@unittest.skipUnless(os.environ.get('FOMO_TEST_TEMP_DB') == '1',
                     'Opt in to connection-local MariaDB tests with FOMO_TEST_TEMP_DB=1')
class ReviewedMergePairBlockTests(TempTablesMixin, unittest.TestCase):
    SCHEMAS = {
        'events': ("id INT PRIMARY KEY, name VARCHAR(500) DEFAULT '', website_id INT, location_id INT, "
                   'archived INT DEFAULT 0, suppressed INT DEFAULT 0, reviewed INT DEFAULT 0'),
        'event_occurrences': ('id INT AUTO_INCREMENT PRIMARY KEY, event_id INT, '
                              'start_date DATE, start_time VARCHAR(20), end_date DATE, '
                              'end_time VARCHAR(20), sort_order INT DEFAULT 0'),
        'event_urls': 'event_id INT, url VARCHAR(255), sort_order INT DEFAULT 0, UNIQUE(event_id,url)',
        'event_merge_redirects': ('duplicate_id INT PRIMARY KEY, survivor_id INT, '
                                  'survivor_name VARCHAR(500), source_identities JSON'),
        'dedupe_dismissed_pairs': 'event_id_a INT, event_id_b INT',
        'crawl_events': 'id INT, name VARCHAR(500), url VARCHAR(500), location_id INT, crawl_result_id INT',
        'crawl_results': 'id INT, website_id INT',
        'crawl_event_occurrences': 'crawl_event_id INT, start_date DATE, start_time VARCHAR(20), end_date DATE',
        'website_urls': 'website_id INT, url VARCHAR(500)',
        'event_tags': 'event_id INT, tag_id INT, UNIQUE(event_id,tag_id)',
        'event_sources': 'event_id INT, crawl_event_id INT, UNIQUE(event_id,crawl_event_id)',
        'event_tag_blocks': 'event_id INT, tag_id INT, reason TEXT, UNIQUE(event_id,tag_id)',
        'edits': ('id INT AUTO_INCREMENT PRIMARY KEY, edit_uuid CHAR(36), table_name VARCHAR(50), record_id INT, '
                  'field_name VARCHAR(100), action VARCHAR(10), old_value TEXT, new_value TEXT, source VARCHAR(10), '
                  'user_id INT, editor_ip VARCHAR(45), editor_user_agent VARCHAR(500), editor_info VARCHAR(255), '
                  'applied_at DATETIME'),
    }

    def test_block_copied_onto_keeper_removes_keepers_tag(self):
        from find_duplicate_events import merge_pair
        self.cur.execute('INSERT INTO events(id) VALUES (1),(2)')
        self.cur.execute('INSERT INTO event_tags VALUES (1,%s),(1,%s),(2,%s)', (BLOCKED, OTHER, OTHER))
        self.cur.execute("INSERT INTO event_tag_blocks VALUES (2,%s,'judged')", (BLOCKED,))
        merge_pair(self.cur, 1, 2)
        self.assertEqual(self.keeper_state(1), ([OTHER], [BLOCKED]))


if __name__ == '__main__':
    unittest.main()
