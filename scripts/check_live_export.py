#!/usr/bin/env python3
"""Warn when the live site's data is old: one read-only request for the public manifest.

    ./venv/bin/python scripts/check_live_export.py [--max-hours 36]

Exit code 0: fresh. 1: older than --max-hours. 2: could not tell (site unreachable, or a
manifest without an export time).
"""
import argparse
import gzip
import json
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'pipeline'))
from city_config import get_config


def fetch_manifest(url):
    # The server refuses data requests that do not accept compression.
    request = urllib.request.Request(url, headers={'Accept-Encoding': 'gzip', 'Cache-Control': 'no-cache',
                                                   'User-Agent': 'fomo-export-check'})
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read()
        if response.headers.get('Content-Encoding') == 'gzip':
            body = gzip.decompress(body)
    return json.loads(body)


def report(manifest, now, max_hours):
    """(exit code, message) for a manifest."""
    try:
        exported = datetime.fromisoformat(manifest['exportedAt'])
    except (KeyError, TypeError, ValueError):
        return 2, 'The live manifest has no export time.'
    hours = (now - exported).total_seconds() / 3600
    message = f'Live data was exported {exported:%Y-%m-%d %H:%M} ({hours / 24:.1f} days ago)'
    if hours > max_hours:
        return 1, f'{message}, over the {max_hours:g}-hour limit. Run the pipeline.'
    return 0, f'{message}.'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--max-hours', type=float, default=36)
    parser.add_argument('--url', help='Default: https://<frontend.domain>/data/manifest.json')
    args = parser.parse_args(argv)
    url = args.url or f"https://{get_config()['frontend']['domain']}/data/manifest.json"
    try:
        manifest = fetch_manifest(url)
    except (OSError, ValueError) as error:
        print(f'Could not read {url}: {error}')
        return 2
    code, message = report(manifest, datetime.now(timezone.utc), args.max_hours)
    print(message)
    return code


if __name__ == '__main__':
    raise SystemExit(main())
