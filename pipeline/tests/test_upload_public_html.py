"""The site uploader: order of publication, shared state and the guards before it."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import upload_public_html as site
from local_server import LocalServer


class SiteFilesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dist = Path(temp.name)

    def write(self, *names):
        for name in names:
            path = self.dist / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name)

    def paths(self, *args, **options):
        return [path for path, _ in site.site_files(self.dist, *args, **options)]

    def test_nested_assets_come_before_the_files_that_point_at_them(self):
        self.write('app.1.js', 'index.html', 'vendor/library.js', 'data/similarity/abc/core.json',
                   'data/similarity/manifest.json')
        self.assertEqual(self.paths(), ['data/similarity/abc/core.json', 'data/similarity/manifest.json',
                                        'vendor/library.js', 'app.1.js', 'index.html'])
        self.assertEqual(self.paths('public')[-1], 'public/index.html')

    def test_data_manifests_follow_every_other_data_file(self):
        self.write('data/events.day0.json', 'data/manifest.json', 'data/organizers.json',
                   'data/query-manifest.json', 'data/query.schema.json', 'data/tags.json')
        self.assertEqual(self.paths()[-2:], ['data/manifest.json', 'data/query-manifest.json'])
        self.assertEqual(len(self.paths()), 6)

    def test_local_only_files_symlinks_and_excluded_directories_stay_out(self):
        self.write('index.html', 'README.md', '.DS_Store', '.htaccess', 'data/similarity/manifest.json')
        (self.dist / 'linked').symlink_to(self.dist / 'data')
        self.assertEqual(self.paths(exclude=[self.dist / 'data/similarity']), ['.htaccess', 'index.html'])


class PublishSiteTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.server = LocalServer(self.root)
        for directory in ('pipeline', 'scripts', 'src/data', 'dist/data/similarity'):
            (self.root / directory).mkdir(parents=True)
        self.export('src/data', 'today', 10)
        self.export('dist/data', 'today', 10)
        self.write('dist/app.aaa.js', 'dist/index.html', 'dist/data/similarity/manifest.json')

    def write(self, *names):
        for name in names:
            (self.root / name).write_text(name)

    def export(self, directory, exported_at, count):
        events = [{'id': i, 'occurrences': [['2027-01-05', None, None, None]]} for i in range(count)]
        for name, data in {'manifest.json': {'days': ['2027-01-04'], 'remainderChunks': [], 'exportedAt': exported_at},
                           'events.day0.json': events}.items():
            (self.root / directory / name).write_text(json.dumps(data))

    def publish(self, **options):
        output = io.StringIO()
        with patch.object(site, 'PROJECT_ROOT', str(self.root)), \
                patch.object(site.uploader, 'SCRIPT_DIR', str(self.root / 'pipeline')), \
                patch.object(site, 'load_dotenv'), \
                patch.object(site.ssh_publish, 'connect', lambda: self.server), contextlib.redirect_stdout(output):
            result = site.publish_site(skip_build=True, skip_frontend_checks=True, **options)
        self.output = output.getvalue()
        return result

    def state(self):
        return json.loads((self.root / 'scripts/upload_state.json').read_text())

    def test_publishes_once_and_then_only_changes(self):
        self.assertTrue(self.publish())
        self.assertEqual(self.server.live[-2:], ['app.aaa.js', 'index.html'])
        self.assertNotIn('data/similarity/manifest.json', self.server.files())
        self.server.live.clear()
        self.assertTrue(self.publish())
        self.assertEqual(self.server.live, [])

    def test_state_forgets_files_dist_no_longer_has_but_keeps_the_gated_model(self):
        self.publish()
        state = {**self.state(), 'data/similarity/manifest.json': 'published by its own tool'}
        (self.root / 'scripts/upload_state.json').write_text(json.dumps(state))
        (self.root / 'dist/app.aaa.js').unlink()
        self.write('dist/app.bbb.js')
        self.assertTrue(self.publish())
        self.assertIn('App bundle changed', self.output)
        self.assertNotIn('app.aaa.js', self.state())
        self.assertIn('data/similarity/manifest.json', self.state())
        self.assertTrue(self.publish())
        self.assertIn('App bundle unchanged', self.output)

    def test_failure_is_reported_and_retried(self):
        (self.server.root / 'index.html').mkdir()
        self.assertFalse(self.publish())
        self.assertIn('Upload failed: PublishError: index.html is a directory', self.output)
        self.assertNotIn('index.html', self.state())
        (self.server.root / 'index.html').rmdir()
        self.server.live.clear()
        self.assertTrue(self.publish())
        self.assertEqual(self.server.live, ['index.html'])

    def test_old_dist_never_rolls_back_newer_live_data(self):
        self.publish()
        (self.server.root / 'data/manifest.json').write_text('newer, sent by the data uploader')
        state = {**self.state(), 'data/manifest.json': 'newer'}
        (self.root / 'scripts/upload_state.json').write_text(json.dumps(state))
        self.export('src/data', 'tomorrow', 10)
        self.write('dist/new.css')
        self.assertTrue(self.publish())
        self.assertEqual(self.server.files()['data/manifest.json'], 'newer, sent by the data uploader')
        self.assertIn('new.css', self.server.files())
        self.assertEqual(self.state()['data/manifest.json'], 'newer')

    def test_collapsed_export_is_not_published(self):
        self.publish()
        for directory in ('src/data', 'dist/data'):
            self.export(directory, 'broken', 2)
        self.server.live.clear()
        self.assertFalse(self.publish())
        self.assertIn('--allow-event-drop', self.output)
        self.assertEqual(self.server.live, [])
        self.assertTrue(self.publish(allow_event_drop=True))

    def test_waits_for_no_one_while_a_pipeline_runs(self):
        with patch.object(site.agent_run, 'ROOT', self.root), patch.object(site, 'publish_site') as publish:
            with site.agent_run.singleton(), contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertFalse(site.main(skip_build=True))
            publish.assert_not_called()
            self.assertIn('Another pipeline', output.getvalue())
            site.main(skip_build=True)
            publish.assert_called_once_with(skip_build=True)


if __name__ == '__main__':
    unittest.main()
