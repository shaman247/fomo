"""Bound public event payloads without dropping occurrences or descriptions.

A chunk's name and members follow from event ids and dates alone, so an edited, added or
removed event changes its own chunk and leaves the others byte-identical. (Cutting a
date-sorted list by size shifted every later cut: a re-publish that changed a few events
rewrote about 100 of 108 files, and every returning visitor downloaded them again.)
"""
from bisect import bisect_left
from datetime import date
import json
import os
from pathlib import Path
import re

# Events plus descriptions of one chunk. Halving id ranges fills chunks to about two
# thirds, so this cap gives about as many requests as 512 KB chunks filled to the brim.
MAX_CHUNK_BYTES = 640 * 1024
# Events that begin and end inside one fixed two-week period (Monday to Sunday) are kept
# apart from longer-running ones, so a page showing one date can skip the other periods.
PERIOD_DAYS = 14
# events.id is INT UNSIGNED. The id ranges are halves of this span, never of the current
# maximum, or a new event could move every boundary.
ID_SPAN = 1 << 32

_CHUNK_FILE = re.compile(r'^events\.(remainder\d+)(\.desc)?\.json$')


def write_text(path, parts):
    """Replace `path` with the joined parts; a reader never sees a half-written file."""
    path = Path(path)
    temporary = path.with_name(f'.{path.name}.tmp')
    with temporary.open('w', encoding='utf-8') as stream:
        stream.writelines(parts)
    os.replace(temporary, path)


def write_json(path, data):
    write_text(path, [json.dumps(data, ensure_ascii=False, separators=(',', ':'))])


def event_dates(event):
    """(earliest start, latest end) of an exported event, as ISO dates."""
    occurrences = event['occurrences']
    return (min(o[0] for o in occurrences),
            max(max(o[0], o[2] or o[0]) for o in occurrences))


def _description(event, descriptions):
    return descriptions.get(str(event['id']), descriptions.get(event['id']))


def _period(event):
    first, last = ((date.fromisoformat(d).toordinal() - 1) // PERIOD_DAYS for d in event_dates(event))
    return first if first == last else 0


def _halve(events, ids, sizes, low, span, max_bytes):
    """Yield (low id, events) for the smallest halvings of the id span that fit."""
    if not events:
        return
    if span == 1 or sum(sizes) <= max_bytes:
        yield low, events
        return
    span //= 2
    cut = bisect_left(ids, low + span)
    yield from _halve(events[:cut], ids[:cut], sizes[:cut], low, span, max_bytes)
    yield from _halve(events[cut:], ids[cut:], sizes[cut:], low + span, span, max_bytes)


def assign_chunks(events, descriptions, max_bytes=MAX_CHUNK_BYTES):
    """{chunk name: events sorted by id}. Each event stays whole, so a single unusually
    large event may exceed the cap.

    Names are `remainder<period><lowest id of the range>`, period 0 being the events that
    run across periods. They come first (almost any date needs them), then the periods by
    date. Every published bundle accepts any `remainder<digits>`.
    """
    groups = {}
    for event in sorted(events, key=lambda e: e['id']):
        groups.setdefault(_period(event), []).append(event)
    chunks = {}
    for period, members in sorted(groups.items()):
        sizes = [len(json.dumps([e, _description(e, descriptions) or ''], ensure_ascii=False,
                                separators=(',', ':')).encode('utf-8')) + 1 for e in members]
        for low, part in _halve(members, [e['id'] for e in members], sizes, 0, ID_SPAN, max_bytes):
            chunks[f'remainder{period}{low:07d}'] = part
    return chunks


def write_remainder_chunks(output_dir, events, descriptions):
    """Write the chunks and their descriptions; return their manifest fields."""
    output = Path(output_dir)
    chunks = assign_chunks(events, descriptions)
    for name, chunk in chunks.items():
        desc = {e['id']: _description(e, descriptions) for e in chunk
                if _description(e, descriptions) is not None}
        write_json(output / f'events.{name}.json', chunk)
        write_json(output / f'events.{name}.desc.json', desc)
    # Keep legacy remainder files: cached older app bundles still request them.
    dates = {name: [event_dates(e) for e in chunk] for name, chunk in chunks.items()}
    return {'remainderChunks': list(chunks),
            'chunkDates': {name: [min(d[0] for d in part), max(d[1] for d in part)]
                           for name, part in dates.items()}}


def remove_unlisted_chunks(output_dir, names):
    """Delete chunk files of earlier exports. Call it once the manifest no longer lists them."""
    removed = 0
    for path in Path(output_dir).iterdir():
        match = _CHUNK_FILE.match(path.name)
        if match and match.group(1) not in names:
            path.unlink()
            removed += 1
    return removed


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Partition an existing public export without DB access')
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    def read(name):
        return json.loads((args.directory / name).read_text(encoding='utf-8'))
    manifest = read('manifest.json')
    manifest.update(write_remainder_chunks(
        args.directory, read('events.remainder.json'), read('events.remainder.desc.json')))
    write_json(args.directory / 'manifest.json', manifest)
    remove_unlisted_chunks(args.directory, manifest['remainderChunks'])
    print(f"Wrote {len(manifest['remainderChunks'])} remainder chunks")
