"""A partitioned public export keeps every event, and an edit stays in its own chunk."""
from datetime import date, timedelta
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from export_chunks import assign_chunks, remove_unlisted_chunks, write_json, write_remainder_chunks

MONDAY = date(2027, 1, 4)


def event(number, start=0, end=None, more=(), name='Event'):
    """Dates are days after MONDAY; `more` adds one-day occurrences."""
    def day(offset):
        return (MONDAY + timedelta(days=offset)).isoformat()
    occurrences = [[day(start), None, None if end is None else day(end), None]]
    return {'id': number, 'name': name, 'occurrences': occurrences + [[day(d), None, None, None] for d in more]}


class AssignmentTests(unittest.TestCase):
    def setUp(self):
        self.events = [event(i, start=i % 60, end=i % 60 + (20 if i % 3 else 0), name=f'🎵 音楽 {i}')
                       for i in range(1000, 5000, 7)]
        self.descriptions = {str(e['id']): '長い説明' * 20 for e in self.events}

    def chunks(self, events, max_bytes=20000):
        return assign_chunks(events, self.descriptions, max_bytes)

    def changed(self, events):
        before, after = self.chunks(self.events), self.chunks(events)
        return {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}

    def test_every_event_is_in_exactly_one_bounded_chunk(self):
        chunks = self.chunks(self.events)
        self.assertGreater(len(chunks), 10)
        self.assertEqual(sorted(e['id'] for c in chunks.values() for e in c), [e['id'] for e in self.events])
        for name, chunk in chunks.items():
            # Published bundles and the query gateway accept only these names.
            self.assertRegex(name, r'^remainder\d+$')
            self.assertEqual(chunk, sorted(chunk, key=lambda e: e['id']))
            size = sum(len(json.dumps([e, self.descriptions[str(e['id'])]], ensure_ascii=False,
                                      separators=(',', ':')).encode()) + 1 for e in chunk)
            self.assertLessEqual(size, 20000)

    def test_input_order_does_not_matter(self):
        self.assertEqual(self.chunks(self.events[::-1]), self.chunks(self.events))

    def test_an_edited_event_changes_one_chunk(self):
        for index in (0, 200, len(self.events) - 1):
            events = list(self.events)
            events[index] = dict(events[index], name='edited')
            self.assertEqual(len(self.changed(events)), 1)

    def test_a_new_event_changes_only_the_last_chunk_of_its_period(self):
        new = event(4999, start=1)
        self.assertEqual(self.changed([*self.events, new]),
                         {name for name, chunk in self.chunks([*self.events, new]).items() if new in chunk})
        self.assertEqual(len(self.changed([*self.events, new])), 1)

    def test_a_removed_event_changes_one_chunk(self):
        self.assertEqual(len(self.changed(self.events[1:])), 1)

    def test_tomorrow_only_the_chunks_with_running_series_change(self):
        # A weekly series loses a past date from the export; single dates do not move.
        series = [event(i, 0, None, (7, 14, 21, 28)) for i in range(9000, 9100)]
        single = [event(i, i % 50) for i in range(9100, 9600)]
        later = [dict(e, occurrences=e['occurrences'][1:]) for e in series]
        before, after = self.chunks(series + single), self.chunks(later + single)
        changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
        self.assertTrue(changed)
        self.assertTrue(all(e['id'] < 9100 for name in changed for e in before.get(name, []) + after.get(name, [])))

    def test_one_period_events_are_kept_apart_from_longer_ones(self):
        inside, across, next_period = event(1, 0, 13), event(2, 13, 14), event(3, 14)
        weekly = event(4, 1, None, (8, 15))
        chunks = list(assign_chunks([inside, across, next_period, weekly], {}).values())
        self.assertEqual(chunks, [[across, weekly], [inside], [next_period]])

    def test_oversized_event_is_never_dropped_or_split(self):
        events = [event(1, name='x' * 1000), event(2, name='small'), event(4294967295)]
        chunks = assign_chunks(events, {}, max_bytes=100)
        self.assertEqual(sorted((c for c in chunks.values()), key=lambda c: c[0]['id']), [[e] for e in events])
        self.assertEqual(assign_chunks([], {}), {})


class FileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)

    def read(self, name):
        return json.loads((self.directory / name).read_text())

    def test_companions_reconstruct_the_export_and_dates_find_every_event(self):
        events = [event(i, start=i % 40, end=i % 40 + i % 5) for i in range(300)]
        descriptions = {i: 'description' * 2000 for i in range(0, 300, 2)}
        write_json(self.directory / 'events.remainder.json', events)
        fields = write_remainder_chunks(self.directory, events, descriptions)
        loaded, desc = {}, {}
        for name in fields['remainderChunks']:
            chunk = self.read(f'events.{name}.json')
            loaded.update({e['id']: e for e in chunk})
            desc.update(self.read(f'events.{name}.desc.json'))
            self.assertFalse((self.directory / f'locations.{name}.json').exists())
        self.assertEqual(loaded, {e['id']: e for e in events})
        self.assertEqual(desc, {str(k): v for k, v in descriptions.items()})
        self.assertEqual(self.read('events.remainder.json'), events)  # the legacy file stays
        self.assertEqual(set(fields['chunkDates']), set(fields['remainderChunks']))
        for offset in range(45):
            day = (MONDAY + timedelta(days=offset)).isoformat()
            on_day = {e['id'] for e in events if e['occurrences'][0][0] <= day <= e['occurrences'][0][2]}
            needed = [n for n, (first, last) in fields['chunkDates'].items() if first <= day <= last]
            self.assertLessEqual(on_day, {e['id'] for n in needed for e in self.read(f'events.{n}.json')})

    def test_unlisted_chunks_are_removed_and_nothing_else(self):
        keep = ['events.remainder.json', 'events.remainder.desc.json', 'locations.remainder.json', 'events.day0.json',
                'events.remainder12.json', 'events.remainder12.desc.json', 'manifest.json']
        for name in [*keep, 'events.remainder54.json', 'events.remainder54.desc.json']:
            (self.directory / name).write_text('[]')
        self.assertEqual(remove_unlisted_chunks(self.directory, ['remainder12']), 2)
        self.assertEqual(sorted(p.name for p in self.directory.iterdir()), sorted(keep))

    def test_interrupted_write_leaves_the_previous_file(self):
        path = self.directory / 'events.day0.json'
        write_json(path, [1])
        with self.assertRaises(TypeError):
            write_json(path, [object()])
        self.assertEqual(self.read('events.day0.json'), [1])
        write_json(path, ['é'])
        self.assertEqual(path.read_text(encoding='utf-8'), '["é"]')
        self.assertEqual([p.name for p in self.directory.iterdir()], ['events.day0.json'])

    def test_command_line_repartitions_an_export(self):
        events = [event(i) for i in range(3)]
        write_json(self.directory / 'events.remainder.json', events)
        write_json(self.directory / 'events.remainder.desc.json', {'1': 'text'})
        write_json(self.directory / 'manifest.json', {'days': ['2027-01-04'], 'remainderChunks': ['remainder0']})
        write_json(self.directory / 'events.remainder0.json', events)
        script = Path(__file__).resolve().parents[1] / 'export_chunks.py'
        subprocess.run([sys.executable, script, self.directory], check=True, capture_output=True)
        manifest = self.read('manifest.json')
        self.assertEqual(manifest['days'], ['2027-01-04'])
        [name] = manifest['remainderChunks']
        self.assertTrue(re.fullmatch(r'remainder\d+', name))
        self.assertEqual(self.read(f'events.{name}.json'), events)
        self.assertFalse((self.directory / 'events.remainder0.json').exists())


if __name__ == '__main__':
    unittest.main()
