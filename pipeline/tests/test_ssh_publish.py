"""A publish is all or nothing for visitors, and the state file always tells the truth."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ssh_publish
from ssh_publish import STAGED, ConnectionLost, PublishError, Server, UploadState, file_hash, publish_files
from local_server import LocalServer


class PublishFilesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.local = Path(temp.name) / 'data'
        self.local.mkdir()
        self.state_path = Path(temp.name) / 'state.json'
        self.server = LocalServer(temp.name)
        self.write(a='old a', b='old b', manifest='old manifest')
        self.publish()
        self.server.live.clear()
        self.server.steps.clear()

    def write(self, **files):
        for name, text in files.items():
            (self.local / name).write_text(text)

    def publish(self, **options):
        files = [(f'data/{name}', self.local / name) for name in ('a', 'b', 'manifest')]
        return publish_files(self.server, files, UploadState(self.state_path), log=lambda _: None, **options)

    def saved(self):
        return json.loads(self.state_path.read_text())

    def test_everything_is_on_the_server_before_the_first_live_file_changes(self):
        self.write(a='new a', b='new b', manifest='new manifest')
        before = self.server.files('data')

        def watch():
            self.assertEqual(self.server.files('data'), before)
            stage, = self.server.leftovers
            staged = self.server.home / stage / 'files/data'
            self.assertEqual({p.name: p.read_text() for p in staged.iterdir()},
                             {'a': 'new a', 'b': 'new b', 'manifest': 'new manifest'})
            self.assertEqual(self.saved(), {stage: STAGED})
        self.server.before_switch = watch
        self.assertEqual(self.publish(), (3, 0))
        self.assertEqual(self.server.live, ['data/a', 'data/b', 'data/manifest'])
        self.assertEqual(self.server.files('data'), {'a': 'new a', 'b': 'new b', 'manifest': 'new manifest'})
        self.assertEqual(self.server.leftovers, [])
        self.assertEqual(self.saved(), {f'data/{name}': file_hash(self.local / name) for name in ('a', 'b', 'manifest')})

    def test_unchanged_files_are_skipped_unless_forced(self):
        self.write(b='new b')
        self.assertEqual(self.publish(), (1, 2))
        self.assertEqual(self.server.live, ['data/b'])
        self.server.lose = ('all',)
        self.assertEqual(self.publish(), (0, 3))  # nothing to send needs no connection
        self.server.lose = ()
        self.assertEqual(self.publish(force=True), (3, 0))

    def test_failed_transfer_leaves_the_live_site_and_the_state_alone(self):
        self.write(a='new a', b='new b', manifest='new manifest')
        before, saved = self.server.files(), self.saved()
        for tar, message in [('head -c 600 > /dev/null; echo "disk quota exceeded" >&2; exit 2', 'disk quota exceeded'),
                             ('tar "$@"; printf x >> files/data/b', 'data/b: FAILED'),
                             ('tar "$@"; rm files/data/a', 'data/a')]:
            self.server.replace_tool('tar', tar)
            with self.assertRaisesRegex(PublishError, message):
                self.publish()
            self.assertEqual((self.server.files(), self.saved(), self.server.leftovers), (before, saved, []))
        self.assertEqual(self.server.live, [])
        self.assertNotIn('switch', self.server.steps)
        self.server.restore_tools()
        self.assertEqual(self.publish(), (3, 0))

    def test_manifest_never_goes_live_after_a_failed_move(self):
        self.write(a='new a', b='new b', manifest='new manifest')
        (self.server.root / 'data/b').unlink()
        (self.server.root / 'data/b').mkdir()
        with self.assertRaisesRegex(PublishError, 'data/b is a directory'):
            self.publish()
        self.assertEqual(self.server.files('data'), {'a': 'new a', 'manifest': 'old manifest'})
        self.assertEqual(self.server.leftovers, [])
        # Only the file known to be live is recorded: going back to 'old a' must upload it.
        self.assertEqual(list(self.saved()), ['data/a'])
        (self.server.root / 'data/b').rmdir()
        self.write(a='old a', b='old b', manifest='old manifest')
        self.assertEqual(self.publish(), (3, 0))
        self.assertEqual(self.server.files('data'), {'a': 'old a', 'b': 'old b', 'manifest': 'old manifest'})

    def test_leftovers_of_a_lost_connection_are_removed_by_the_next_publish(self):
        self.write(a='new a', b='new b', manifest='new manifest')
        self.server.lose = ('stage',)
        with self.assertRaises(ConnectionLost):
            self.publish()
        self.assertEqual(len(self.server.leftovers), 1)
        self.assertEqual([k for k, v in self.saved().items() if v == STAGED], self.server.leftovers)
        self.assertEqual(self.server.files('data')['a'], 'old a')
        self.server.lose = ()
        self.assertEqual(self.publish(), (3, 0))
        self.assertEqual(self.server.leftovers, [])
        self.assertNotIn(STAGED, self.saved().values())

    def test_unheard_switch_keeps_its_files_and_is_repeated(self):
        """The server may still be moving files when the connection goes: don't delete them under it."""
        self.write(a='new a', b='new b', manifest='new manifest')
        self.server.lose = ('switch',)
        with patch.object(self.server, 'discard') as discard, self.assertRaises(ConnectionLost):
            self.publish()
        discard.assert_not_called()
        self.assertEqual(list(self.saved().values()), [STAGED])
        self.server.lose = ()
        self.assertEqual(self.publish(), (3, 0))
        self.assertNotIn(STAGED, self.saved().values())


class ServerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.server = LocalServer(temp.name)

    def test_put_creates_directories_and_keeps_odd_names_apart_from_the_shell(self):
        names = ['deep/er/a', '.htaccess', '-rf', 'it\'s "a" $(touch hacked) `b`; c', 'ümläut *.json']
        self.server.put([(name, name.encode()) for name in names])
        self.assertEqual(self.server.files(), {name: name for name in names})
        self.assertEqual({(self.server.root / name).stat().st_mode & 0o777 for name in names}, {0o644})
        self.assertEqual((self.server.root / 'deep').stat().st_mode & 0o777, 0o755)
        self.assertEqual(self.server.leftovers, [])
        self.assertEqual(sorted(self.server.names('.')), sorted({name.split('/')[0] for name in names}))
        self.server.delete(['-rf', 'never there'])
        self.assertNotIn('-rf', self.server.files())

    def test_only_paths_inside_the_site_are_accepted(self):
        for name in ('/etc/passwd', '../up', 'a/../../up', 'a//b', './a', 'two\nlines', 'back\\slash', ''):
            with self.assertRaisesRegex(PublishError, 'not a site path'):
                self.server.put([(name, b'')])
        self.assertEqual(self.server.files(), {})

    def test_only_staging_directories_can_be_discarded(self):
        (self.server.home / 'mail').mkdir()
        for name in ('mail', 'public_html', '..', '.public_html-publish-', '.public_html-publish-0123456789ab/..'):
            self.assertFalse(self.server.discard(name))
        self.assertEqual(self.server.leftovers, ['mail'])
        self.assertTrue(self.server.root.is_dir())

    def test_a_missing_web_root_is_not_created(self):
        server = Server(self.server.command, 'other_site')
        with self.assertRaisesRegex(PublishError, 'other_site: no such directory'):
            server.put([('a', b'a')])
        self.assertEqual(self.server.leftovers, [])

    def test_a_switch_finishes_when_nobody_listens_any_more(self):
        files = [(f'{i}.json', b'new', file_hash(b'new')) for i in range(40)]
        stage = self.server.new_stage()
        self.server.stage(stage, files)
        with patch.object(self.server, 'run', return_value='') as run:
            Server.switch(self.server, stage)
        process = subprocess.Popen([*self.server.command, f'exec sh -c {shlex.quote(run.call_args.args[0])}'],
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        process.stdout.close()
        self.assertEqual(process.wait(), 0)
        self.assertEqual(len(self.server.files()), 40)
        self.assertEqual(self.server.leftovers, [])

    def test_no_answer_and_a_refusal_are_told_apart(self):
        with self.assertRaises(ConnectionLost):
            Server(['sh', '-c', 'exit 255']).run('true')
        with self.assertRaisesRegex(PublishError, 'exit code 3'):
            Server(['sh', '-c', 'exit 3']).run('true')
        with self.assertRaisesRegex(PublishError, 'so far') as caught:
            Server(['sh', '-c', 'echo so far; exit 3']).run('true')
        self.assertNotIsInstance(caught.exception, ConnectionLost)
        self.assertEqual(caught.exception.output, 'so far\n')


class ConnectTests(unittest.TestCase):
    def connect(self, **settings):
        environment = {'SSH_HOST': 'fixture.invalid', 'SSH_USER': 'someone', **settings}
        with patch.object(ssh_publish, 'load_dotenv'), patch.dict(os.environ, environment, clear=True):
            return ssh_publish.connect()

    def test_settings_and_their_defaults(self):
        server = self.connect()
        self.assertEqual((server.command[0], server.command[-1]), ('ssh', 'someone@fixture.invalid'))
        self.assertEqual(server.command[server.command.index('-p') + 1], '22')
        self.assertNotIn('-i', server.command)
        self.assertEqual(str(server.site), 'public_html')
        server = self.connect(SSH_PORT='2222', SSH_KEY='scripts/key', SSH_SITE_DIR='/var/www/site')
        self.assertEqual(server.command[server.command.index('-p') + 1], '2222')
        self.assertEqual(server.command[server.command.index('-i') + 1], str(ssh_publish.ROOT / 'scripts/key'))
        self.assertEqual(str(server.site), '/var/www/site')

    def test_never_asks_and_gives_up_on_a_silent_server(self):
        options = self.connect().command
        for option in ('BatchMode=yes', 'ConnectTimeout=20', 'ServerAliveInterval=15'):
            self.assertIn(option, options)

    def test_missing_settings_are_named(self):
        with self.assertRaisesRegex(PublishError, 'SSH_HOST'):
            self.connect(SSH_HOST='')


if __name__ == '__main__':
    unittest.main()
