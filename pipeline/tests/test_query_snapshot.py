import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from query_snapshot import write_query_snapshot
import uploader
from local_server import LocalServer


class QuerySnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'pipeline').mkdir()
        (self.root / 'scripts').mkdir()
        self.server = LocalServer(self.root)
        self.data = self.root / 'src/data'
        self.data.mkdir(parents=True)
        records = {'manifest.json': {'days': ['2026-09-09'], 'remainderChunks': [], 'exportedAt': '2026-09-09T00:00:00Z'},
                   'tag_hierarchy.json': {'tags': []}, 'organizers.json': {},
                   'events.day0.json': [], 'events.day0.desc.json': {}, 'locations.day0.json': []}
        for name, value in records.items():
            (self.data / name).write_text(json.dumps(value))

    def test_inventory_changes_with_data_and_excludes_stale_chunks(self):
        (self.data / 'events.stale.json').write_text('[]')
        first = write_query_snapshot(self.data, 'fixture')
        self.assertNotIn('events.stale.json', first['files'])
        self.assertEqual(first['sourceExportedAt'], '2026-09-09T00:00:00Z')
        self.assertEqual(first['revision'], write_query_snapshot(self.data, 'fixture')['revision'])
        (self.data / 'events.day0.json').write_text('[{"id":42}]')
        self.assertNotEqual(first['revision'], write_query_snapshot(self.data, 'fixture')['revision'])
        self.assertTrue((self.data / 'query.schema.json').exists())

    def test_missing_companion_does_not_replace_last_manifest(self):
        write_query_snapshot(self.data, 'fixture')
        original = (self.data / 'query-manifest.json').read_bytes()
        (self.data / 'events.day0.desc.json').unlink()
        with self.assertRaises(FileNotFoundError):
            write_query_snapshot(self.data, 'fixture')
        self.assertEqual((self.data / 'query-manifest.json').read_bytes(), original)

    def upload(self, **options):
        output = io.StringIO()
        self.server.live.clear()
        with patch.object(uploader, 'SCRIPT_DIR', str(self.root / 'pipeline')), \
                patch.object(uploader.ssh_publish, 'connect', lambda: self.server), \
                patch.object(uploader, 'load_dotenv'), \
                patch.dict(os.environ, {'FOMO_CITY': 'fixture'}), \
                contextlib.redirect_stdout(output):
            success = uploader.upload(**options)
        self.output = output.getvalue()
        return success, [path.removeprefix('data/') for path in self.server.live]

    def test_manifests_go_live_last_and_only_changes_are_sent_again(self):
        success, uploaded = self.upload()
        self.assertTrue(success)
        self.assertEqual(uploaded[-2:], ['manifest.json', 'query-manifest.json'])
        self.assertEqual(sorted(uploaded), sorted(p.name for p in self.data.iterdir()))
        (self.data / 'events.day0.desc.json').write_text('{"1": "new"}')
        success, uploaded = self.upload()
        self.assertTrue(success)
        self.assertEqual(uploaded, ['events.day0.desc.json', 'query-manifest.json'])
        self.assertEqual(len(self.upload(force=True)[1]), len(list(self.data.iterdir())))

    def test_failed_payload_changes_nothing_on_the_server(self):
        self.upload()
        before = self.server.files()
        for path in self.data.iterdir():
            if path.name != 'query.schema.json':
                path.write_text(path.read_text() + ' ')

        self.server.replace_tool('tar', 'tar "$@"; printf cut > files/data/organizers.json')
        self.assertEqual(self.upload(), (False, []))
        self.assertIn('organizers.json: FAILED', self.output)
        self.assertEqual(self.server.files(), before)
        self.server.restore_tools()
        self.assertTrue(self.upload()[0])

    def test_state_is_shared_with_the_site_uploader(self):
        self.upload()
        state = self.root / 'scripts/upload_state.json'
        files = json.loads(state.read_text())
        self.assertIn('data/events.day0.json', files)
        state.write_text(json.dumps({**files, 'data/organizers.json': 'sent by the site uploader', 'index.html': 'x'}))
        self.assertIn('organizers.json', self.upload()[1])
        self.assertEqual(json.loads(state.read_text())['index.html'], 'x')

    def write_events(self, dates, day='2027-01-04'):
        events = [{'id': i, 'occurrences': [[date, None, None, None]]} for i, date in enumerate(dates)]
        (self.data / 'events.day0.json').write_text(json.dumps(events))
        (self.data / 'manifest.json').write_text(json.dumps({'days': [day], 'remainderChunks': []}))

    def test_collapsed_export_is_refused_until_allowed(self):
        self.write_events(['2027-01-05'] * 100)
        self.assertTrue(self.upload()[0])
        self.write_events(['2027-01-05'] * 74)
        success, uploaded = self.upload()
        self.assertEqual((success, uploaded), (False, []))
        self.assertIn('26% fewer', self.output)
        # Refusing once must not make the small export the new normal.
        self.assertFalse(self.upload()[0])
        self.assertTrue(self.upload(allow_event_drop=True)[0])
        self.write_events(['2027-01-05'] * 60)
        self.assertTrue(self.upload()[0])

    def test_events_that_have_ended_since_the_last_publish_are_not_missing(self):
        self.write_events(['2027-01-05'] * 90 + ['2027-02-05'] * 10)
        self.upload()
        self.write_events(['2027-02-05'] * 10, day='2027-02-01')
        self.assertTrue(self.upload()[0])
        self.write_events(['2027-02-05'] * 7, day='2027-02-01')
        self.assertFalse(self.upload()[0])

    def test_public_dataset_keeps_its_stable_names_and_the_newest_snapshots(self):
        exports = self.root / 'exports'
        exports.mkdir()
        for name in ('events-past.ndjson', 'manifest.json'):
            (exports / name).write_text(name)
        with patch.object(uploader.ssh_publish, 'connect', lambda: self.server), \
                contextlib.redirect_stdout(io.StringIO()):
            for day in ('01', '08', '15'):
                snapshot = exports / f'events-upcoming-2027-01-{day}.ndjson'
                snapshot.write_text(day)
                self.assertTrue(uploader.upload_public_dataset(
                    snapshot, exports / 'events-past.ndjson', exports / 'manifest.json', retention=2))
            self.assertFalse(uploader.upload_public_dataset(exports / 'missing.ndjson'))
        self.assertEqual(self.server.live[-1], 'exports/manifest.json')
        self.assertEqual(self.server.files('exports'), {
            'events-past.ndjson': 'events-past.ndjson', 'manifest.json': 'manifest.json', 'events-upcoming.ndjson': '15',
            'events-upcoming-2027-01-08.ndjson': '08', 'events-upcoming-2027-01-15.ndjson': '15'})


if __name__ == '__main__':
    unittest.main()
