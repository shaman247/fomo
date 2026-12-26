"""
Data upload: event and location JSON after an export, and the public dataset.

Everything goes over SSH; the settings (.env) are in ssh_publish.py.

    ./venv/bin/python pipeline/uploader.py [--force] [--allow-event-drop]
"""

import json
import os
import re
import sys
from collections import Counter

from dotenv import load_dotenv

import ssh_publish
from export_chunks import event_dates, write_json
from page_data import page_files
from query_snapshot import write_query_snapshot

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
# Files that name the other data files: they go live after them, in this order.
DATA_POINTERS = ('manifest.json', 'query-manifest.json')
# An export missing more than this share of the live events is not published.
MAX_EVENT_DROP = 0.25


def _data_dir():
    return os.path.join(SCRIPT_DIR, '..', 'src', 'data')


def upload_state():
    """What the server holds. Shared with scripts/upload_public_html.py."""
    return ssh_publish.UploadState(os.path.join(SCRIPT_DIR, '..', 'scripts', 'upload_state.json'))


def _published_path():
    return os.path.join(SCRIPT_DIR, '..', 'scripts', 'published_events.json')


def _read(directory, name):
    with open(os.path.join(directory, name), encoding='utf-8') as stream:
        return json.load(stream)


def _last_dates(data_dir):
    """{last date: number of unique events} of an export."""
    manifest = _read(data_dir, 'manifest.json')
    chunks = [f'day{i}' for i in range(len(manifest['days']))] + manifest.get('remainderChunks', ['remainder'])
    last = {event['id']: event_dates(event)[1]
            for chunk in chunks for event in _read(data_dir, f'events.{chunk}.json')}
    return dict(sorted(Counter(last.values()).items()))


def record_published(data_dir=None):
    """Remember the export that just went live, for event_drop_problem()."""
    data_dir = data_dir or _data_dir()
    write_json(_published_path(), {'exportedAt': _read(data_dir, 'manifest.json').get('exportedAt'),
                                   'eventsByLastDate': _last_dates(data_dir)})


def event_drop_problem(data_dir=None):
    """Why the export in `data_dir` must not replace the live one, or None.

    A bad archival or a broken publish filter would otherwise empty the map unnoticed.
    Events of the live export that have ended by now are not expected back: after a
    three-week pause that is almost half of them.
    """
    data_dir = data_dir or _data_dir()
    try:
        with open(_published_path(), encoding='utf-8') as stream:
            published = json.load(stream)['eventsByLastDate']
    except (OSError, ValueError, KeyError):
        return None  # nothing published from this checkout yet
    today = _read(data_dir, 'manifest.json')['days'][0]
    expected = sum(count for last, count in published.items() if last >= today)
    found = sum(_last_dates(data_dir).values())
    if found >= expected * (1 - MAX_EVENT_DROP):
        return None
    return (f'the new export has {found:,} events, but {expected:,} of the published ones have not ended yet '
            f'({1 - found / expected:.0%} fewer; limit {MAX_EVENT_DROP:.0%})')


def upload(allow_event_drop=False, force=False):
    """
    Upload the exported data files that changed since the last upload.

    Args:
        allow_event_drop: Publish an export that lost many events (event_drop_problem)
        force: Upload every file, changed or not

    Returns:
        bool: True if everything is live, False otherwise
    """
    load_dotenv()  # FOMO_CITY names the city in the inventory
    data_dir = _data_dir()
    if not os.path.isdir(data_dir):
        print(f"Error: Local directory '{data_dir}' does not exist.")
        return False

    try:
        problem = event_drop_problem(data_dir)
        if problem and not allow_event_drop:
            print(f'\nNot uploaded: {problem}.')
            print('Find out why. If the drop is right, publish it with --allow-event-drop.')
            return False

        # Catalog, inventory and events belong to one snapshot. The inventory lists every
        # file except itself and the query schema.
        inventory = write_query_snapshot(data_dir)
        names = [name for name in [*inventory['files'], 'query.schema.json'] if name not in DATA_POINTERS]
        if os.path.exists(os.path.join(data_dir, 'retired_tags.json')):  # absent from older exports
            names.append('retired_tags.json')
        files = [(f'data/{name}', os.path.join(data_dir, name)) for name in [*page_files(data_dir), *names, *DATA_POINTERS]]

        print('Uploading the changed data files over SSH')
        uploaded, skipped = ssh_publish.publish_files(ssh_publish.connect(), files, upload_state(), force=force)
        print(f'\nUploaded {uploaded} files, skipped {skipped} unchanged ({len(files)} total)')
        record_published(data_dir)
        return True
    except Exception as e:
        print(f'\nUpload failed: {type(e).__name__}: {e}')
        return False


def upload_public_dataset(upcoming_path, past_path=None, manifest_path=None, retention=8):
    """Upload public NDJSON dataset snapshots to the site's exports/ directory.

    Stores the dated upcoming snapshot under its own name, refreshes the stable
    `events-upcoming.ndjson` alias, `events-past.ndjson`, and `manifest.json`,
    then prunes dated snapshots beyond `retention`.

    Returns True on success.
    """
    if not os.path.exists(upcoming_path):
        print(f"Error: dataset file '{upcoming_path}' does not exist.")
        return False

    try:
        server = ssh_publish.connect()
        files = [(f'exports/{name}', path)
                 for name, path in [(os.path.basename(upcoming_path), upcoming_path), ('events-upcoming.ndjson', upcoming_path),
                                    ('events-past.ndjson', past_path), ('manifest.json', manifest_path)]
                 if path and os.path.exists(path)]
        server.put(files)
        for name, _ in files:
            print(f'  - Uploaded {name}')

        # Prune dated snapshots beyond retention (newest kept — the dated
        # filename format sorts chronologically).
        try:
            dated_re = re.compile(r'^events-upcoming-\d{4}-\d{2}-\d{2}\.ndjson$')
            dated = sorted(name for name in server.names('exports') if dated_re.match(name))
            old = dated[:-retention] if retention else []
            if old:
                server.delete([f'exports/{name}' for name in old])
                print(f"  - Pruned {', '.join(old)}")
        except ssh_publish.PublishError as e:
            print(f'  - Warning: could not prune old snapshots: {e}')
        return True

    except Exception as e:
        print(f"\nPublic dataset upload failed: {type(e).__name__}: {e}")
        return False


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description='Upload the exported data files that changed')
    parser.add_argument('--force', action='store_true', help='Upload every file, changed or not')
    parser.add_argument('--allow-event-drop', action='store_true',
                        help='Publish an export that lost more events than expected')
    args = parser.parse_args()
    sys.exit(0 if upload(force=args.force, allow_event_drop=args.allow_event_drop) else 1)
