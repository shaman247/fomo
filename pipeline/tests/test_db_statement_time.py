"""Per-statement time limit on every pipeline DB connection (2026-11-05).

An orphaned scratch-replay SELECT ran 2h09m after its client died, because
MariaDB had no statement limit. `db.create_connection` now sets a session
`max_statement_time`; advisory-lock waits run with it lifted.

Unit tests run without a database. The live checks (FOMO_TEST_TEMP_DB=1) only
run SLEEP()/GET_LOCK on a unique lock name and never touch application rows.
"""

import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import MagicMock, patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import db
import dblock


class ResolveTests(unittest.TestCase):
    def test_default_when_env_unset(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(db.MAX_STATEMENT_TIME_ENV, None)
            self.assertEqual(db.resolve_max_statement_time(), db.DEFAULT_MAX_STATEMENT_TIME)

    def test_env_overrides_default(self):
        with patch.dict(os.environ, {db.MAX_STATEMENT_TIME_ENV: '42'}):
            self.assertEqual(db.resolve_max_statement_time(), 42.0)

    def test_explicit_value_beats_env(self):
        with patch.dict(os.environ, {db.MAX_STATEMENT_TIME_ENV: '42'}):
            self.assertEqual(db.resolve_max_statement_time(7), 7.0)

    def test_zero_or_negative_means_off(self):
        self.assertEqual(db.resolve_max_statement_time(0), 0)
        self.assertEqual(db.resolve_max_statement_time(-5), 0)
        with patch.dict(os.environ, {db.MAX_STATEMENT_TIME_ENV: '0'}):
            self.assertEqual(db.resolve_max_statement_time(), 0)

    def test_garbage_env_falls_back_to_default(self):
        with patch.dict(os.environ, {db.MAX_STATEMENT_TIME_ENV: 'soon'}):
            self.assertEqual(db.resolve_max_statement_time(), db.DEFAULT_MAX_STATEMENT_TIME)

    def test_lock_wait_outlives_default_limit(self):
        # The exemption matters: the shared lock waits 600s by default, and
        # main.py retries 3 × 600s.
        self.assertGreaterEqual(dblock.DEFAULT_TIMEOUT, 1)
        self.assertTrue(dblock.LOCK_WAIT_PREFIX.startswith('SET STATEMENT max_statement_time=0 FOR '))


class ApplyTests(unittest.TestCase):
    def test_sets_session_variable(self):
        conn = MagicMock()
        cur = conn.cursor.return_value
        self.assertEqual(db.apply_max_statement_time(conn, 30), 30.0)
        cur.execute.assert_called_once_with("SET SESSION max_statement_time = %s", (30.0,))

    def test_failure_never_breaks_the_connection(self):
        conn = MagicMock()
        conn.cursor.return_value.execute.side_effect = db.Error("unsupported")
        self.assertEqual(db.apply_max_statement_time(conn, 30), 30.0)

    def test_create_connection_applies_limit(self):
        fake = MagicMock()
        with patch.object(db.mysql.connector, 'connect', return_value=fake), \
                patch.object(db, 'apply_max_statement_time') as applied:
            self.assertIs(db.create_connection(max_statement_time=12), fake)
        applied.assert_called_once_with(fake, 12)

    def test_write_lock_wait_is_exempt(self):
        conn = MagicMock()
        cur = conn.cursor.return_value
        cur.fetchone.return_value = (1,)
        with patch.object(dblock, '_set_holder'), patch.object(dblock, '_release', create=True):
            try:
                with dblock.write_lock(conn, timeout=5, name='t'):
                    pass
            except Exception:
                pass
        first_sql = cur.execute.call_args_list[0][0][0]
        self.assertTrue(first_sql.startswith(dblock.LOCK_WAIT_PREFIX), first_sql)
        self.assertIn('GET_LOCK', first_sql)

    def test_main_raises_pipeline_default(self):
        # In a clean subprocess, so the import's env default doesn't leak into
        # the rest of this test process.
        import subprocess
        env = {k: v for k, v in os.environ.items() if k != db.MAX_STATEMENT_TIME_ENV}
        pipeline_dir = str(Path(__file__).resolve().parents[1])
        out = subprocess.run(
            [sys.executable, '-c',
             f"import os, main; print(os.environ.get({db.MAX_STATEMENT_TIME_ENV!r}))"],
            cwd=pipeline_dir, env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        self.assertEqual(out.stdout.strip().splitlines()[-1].split()[-1],
                         str(db.PIPELINE_MAX_STATEMENT_TIME))


@unittest.skipUnless(os.environ.get('FOMO_TEST_TEMP_DB') == '1',
                     'set FOMO_TEST_TEMP_DB=1 for MariaDB statement-limit checks')
class LiveTests(unittest.TestCase):
    def test_long_statement_is_interrupted(self):
        conn = db.create_connection(max_statement_time=1)
        self.assertIsNotNone(conn)
        try:
            cur = conn.cursor()
            cur.execute("SELECT @@SESSION.max_statement_time")
            self.assertEqual(float(cur.fetchone()[0]), 1.0)
            t0 = time.time()
            # MariaDB returns SLEEP()=1 when the sleep is interrupted by the limit
            # (some versions raise ER_STATEMENT_TIMEOUT instead); either way it
            # must stop near the limit, not after 5s.
            try:
                cur.execute("SELECT SLEEP(5)")
                cur.fetchall()
            except db.Error as e:
                self.assertIn('max_statement_time', str(e))
            self.assertLess(time.time() - t0, 3.5)
        finally:
            conn.close()

    def test_lock_wait_survives_short_limit(self):
        name = f"fomo_test_stmt_{uuid.uuid4().hex[:12]}"
        holder = db.create_connection(max_statement_time=0)
        waiter = db.create_connection(max_statement_time=1)
        try:
            hc = holder.cursor()
            hc.execute("SELECT GET_LOCK(%s, 5)", (name,))
            self.assertEqual(hc.fetchone()[0], 1)
            wc = waiter.cursor()
            t0 = time.time()
            wc.execute(dblock.LOCK_WAIT_PREFIX + "SELECT GET_LOCK(%s, %s)", (name, 3))
            got = wc.fetchone()[0]
            # Not interrupted at the 1s statement limit: GET_LOCK ran its own
            # 3s timeout and returned 0 (lock still held).
            self.assertEqual(got, 0)
            self.assertGreaterEqual(time.time() - t0, 2.5)
        finally:
            try:
                holder.cursor().execute("SELECT RELEASE_LOCK(%s)", (name,))
            except Exception:
                pass
            holder.close()
            waiter.close()


if __name__ == '__main__':
    unittest.main()
