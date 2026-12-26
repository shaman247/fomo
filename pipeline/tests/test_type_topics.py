"""A show without a topic takes the one its event type names (2026-12-26).

311 upcoming concerts, comedy shows and plays carried the keyword `Other`; 265
of them no topic at all, so they were missing from Music, Comedy and Theater.
"""
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
for folder in (ROOT / 'pipeline', ROOT / 'scripts', Path(__file__).resolve().parent):
    sys.path.insert(0, str(folder))
import db
import event_types
import tag_facets as tf
from merge_harness import MergeTestCase


class TypeTopicPolicyTests(unittest.TestCase):
    def test_types_and_topics_exist(self):
        import city_config
        roots = city_config.get_config()['frontend']['filter_roots']['tag']
        self.assertLessEqual(set(tf.TYPE_TOPIC), set(event_types.EVENT_TYPES))
        self.assertLessEqual(set(tf.TYPE_TOPIC.values()), set(roots))
        self.assertFalse(set(tf.TYPE_TOPIC.values()) & tf.NON_TOPIC_ROOTS)

    def test_media_types_agree_with_the_medium_rule(self):
        from medium_variants import MEDIUM_ROOT_BY_TYPE
        for event_type in set(tf.TYPE_TOPIC) & set(MEDIUM_ROOT_BY_TYPE):
            self.assertEqual(tf.TYPE_TOPIC[event_type], MEDIUM_ROOT_BY_TYPE[event_type])


class TypeTopicDatabaseTests(MergeTestCase):
    def setUp(self):
        super().setUp()
        world = self.world
        self.tags = {name: world.tag(name) for name in ('Music', 'Comedy', 'Dance', 'Occasion', 'Free')}
        self.tags['Holiday'] = world.tag('Holiday', parent=self.tags['Occasion'])
        self.tags['Other'] = world.tag('Other', type='keyword')

    def show(self, event_type, *tags, **columns):
        event = self.world.event('Show', [(self.world.day(3), '8pm')], event_type=event_type, **columns)
        for tag in tags:
            self.world.insert('event_tags', event_id=event, tag_id=self.tags[tag])
        return event

    def held(self):
        return {e['id']: e['tags'] for e in self.world.events()}

    def test_sweep_fills_only_shows_without_a_topic(self):
        world = self.world
        plain = self.show('Concert', 'Other', 'Free')
        holiday = self.show('Comedy Show', 'Holiday', 'Occasion')
        ballet = self.show('Concert', 'Dance', 'Other')
        talk = self.show('Talk', 'Other')
        untyped = self.show(None, 'Other')
        archived = self.show('Concert', 'Other', archived=1)
        blocked = self.show('Concert', 'Other')
        world.insert('event_tag_blocks', event_id=blocked, tag_id=self.tags['Music'], reason='judged')

        preview = db.sync_type_topics(world.cur, apply=False)
        self.assertEqual(preview, ([(plain, 'Music'), (holiday, 'Comedy')], [ballet]))
        db.sync_type_topics(world.cur)
        world.conn.commit()
        self.assertEqual(self.held(), {
            plain: ['Free', 'Music'], holiday: ['Comedy', 'Holiday', 'Occasion'], ballet: ['Dance'],
            talk: ['Other'], untyped: ['Other'], archived: ['Other'], blocked: ['Other']})
        self.assertEqual(db.sync_type_topics(world.cur), ([], []))

    def test_sweep_can_be_scoped(self):
        first, second = self.show('Concert', 'Other'), self.show('Concert', 'Other')
        self.assertEqual(db.sync_type_topics(self.world.cur, [second]), ([(second, 'Music')], [second]))
        self.world.conn.commit()
        self.assertEqual(self.held(), {first: ['Other'], second: ['Music']})
        self.assertEqual(db.sync_type_topics(self.world.cur, []), ([], []))

    def test_a_later_merge_keeps_the_topic(self):
        world = self.world
        hall, site = world.location('Hall'), world.website('Hall', 'https://hall.test/events')
        day = world.day(10)
        for days_ago in (7, 0):
            crawl = world.crawl(site, days_ago)
            world.listing(crawl, 'Tom Leaf', [(day, '8pm')], tags=['Other', 'Free'], location_id=hall,
                          url='https://hall.test/e/1')
            world.merge()
            world.execute("UPDATE events SET event_type = 'Concert'")
        [event] = world.events()
        self.assertEqual(event['tags'], ['Free', 'Music'])


if __name__ == '__main__':
    unittest.main()
