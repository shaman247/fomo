import sys
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import sync_format_tags as sync


class TargetedFormatSyncTests(unittest.TestCase):
    def setUp(self):
        # Topics from the type have their own tests (test_type_topics.py).
        self.topics = patch.object(sync, 'sync_type_topics', return_value=([], [])).start()
        self.addCleanup(patch.stopall)

    def test_targeted_sync_stays_inside_callers_transaction(self):
        cur, conn = MagicMock(), MagicMock()
        cur.fetchall.return_value = [(17, 'Talk')]
        with patch.object(sync, '_tag_id', return_value=1):
            sync.sync_event_tags(cur, conn, event_ids=[17], commit=False)
        calls = cur.execute.call_args_list
        self.assertIn('AND event_id IN (%s)', calls[0].args[0])
        self.assertEqual(calls[0].args[1][-1], 17)
        self.assertIn('AND id IN (%s)', calls[1].args[0])
        self.assertEqual(calls[1].args[1][-1], 17)
        self.assertEqual({row[0] for row in cur.executemany.call_args.args[1]}, {17})
        self.topics.assert_called_once_with(cur, [17])
        conn.commit.assert_not_called()

    def test_content_only_shared_leaf_is_not_added_from_event_type(self):
        cur, conn = MagicMock(), MagicMock()
        cur.fetchall.side_effect = [[(1, 'Workshop'), (2, 'Concert')], []]
        ids = {'Workshop': 10, 'Concert': 11, 'Format': 30, 'Performance': 21}
        with patch.object(sync, '_tag_id', side_effect=lambda cur, name: ids.get(name, 99)):
            sync.sync_event_tags(cur, conn, event_ids=[1, 2], commit=False)
        rows = set(cur.executemany.call_args.args[1])
        # BL23: the Workshop topic chip is content-only; Concert keeps the union.
        self.assertEqual(rows, {(1, 30), (2, 11), (2, 30)})
        # The tags of the former groups are taken off and never put back.
        self.assertIn(21, cur.execute.call_args_list[0].args[1])

    def test_build_hangs_the_types_on_the_root_and_retires_the_former_groups(self):
        cur, conn = MagicMock(), MagicMock()
        ids = {name: i for i, name in enumerate(['Format', *sync.et.EVENT_TYPES, *sorted(sync.et.FORMER_CATEGORY_TAGS)], 1)}
        cur.fetchone.return_value = None
        with patch.object(sync, '_tag_id', side_effect=lambda cur, name: ids.get(name)), \
                patch.object(sync, '_ensure_tag', side_effect=lambda cur, name, emoji: ids[name]), \
                patch('db.get_tag_hierarchy_for_export', return_value=[]), \
                patch('tag_hierarchy_policy.validate_hierarchy'):
            sync.build_family(cur, conn)
        sent = [(call.args[0], call.args[1]) for call in cur.execute.call_args_list]
        former = [ids[name] for name in sorted(sync.et.FORMER_CATEGORY_TAGS)]
        self.assertEqual([args for sql, args in sent if "type='keyword'" in sql], [former])
        self.assertEqual({args for sql, args in sent if 'INSERT INTO tag_hierarchy' in sql},
                         {(1, ids[t]) for t in sync.et.EVENT_TYPES})

    def test_empty_scope_is_noop(self):
        cur, conn = MagicMock(), MagicMock()
        sync.sync_event_tags(cur, conn, event_ids=[])
        cur.execute.assert_not_called()
        conn.commit.assert_not_called()


if __name__ == '__main__':
    unittest.main()
