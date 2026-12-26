#!/usr/bin/env python3
"""Run the Python and JavaScript test suites in parallel and report skips.

    ./venv/bin/python scripts/run_tests.py                # everything
    ./venv/bin/python scripts/run_tests.py merger dblock  # Python files whose name contains a word
    ./venv/bin/python scripts/run_tests.py --js           # JavaScript only

Tests that need MariaDB build their own temporary databases. They run when the
server is up and are counted as a warning when it is not, so a passing run
never hides them.
"""
import argparse
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / 'pipeline' / 'tests'
TEMP_DB = 'FOMO_TEST_TEMP_DB'


def database_up():
    probe = ("import sys; sys.path.insert(0, 'pipeline'); from db import create_connection; "
             "sys.exit(create_connection() is None)")
    return subprocess.run([sys.executable, '-c', probe], cwd=ROOT, capture_output=True).returncode == 0


def python_files(words):
    files = [p for p in TESTS.rglob('test_*.py') if '__pycache__' not in p.parts]
    return sorted(p for p in files if not words or any(w in p.stem for w in words))


def shards(files, count):
    """Largest files first into the lightest shard, so shards finish together."""
    buckets = [[0, []] for _ in range(count)]
    for path in sorted(files, key=lambda p: p.stat().st_size, reverse=True):
        lightest = min(buckets, key=lambda b: b[0])
        lightest[0] += path.stat().st_size
        lightest[1].append(path)
    return [b[1] for b in buckets if b[1]]


def run_python(files, env):
    # Each directory of tests is its own import root, as `unittest discover` treats it.
    names = sorted(p.stem for p in files)
    path = os.pathsep.join(dict.fromkeys([str(ROOT), *(str(p.parent) for p in files), str(TESTS)]))
    result = subprocess.run([sys.executable, '-m', 'unittest', *names], cwd=ROOT, text=True,
                            capture_output=True, env={**env, 'PYTHONPATH': path})
    ran = re.search(r'^Ran (\d+) tests?', result.stderr, re.M)
    skipped = re.search(r'skipped=(\d+)', result.stderr.rsplit('\n\n', 1)[-1])
    return (result.returncode, int(ran.group(1)) if ran else 0,
            int(skipped.group(1)) if skipped else 0, result.stderr)


def run_js():
    files = sorted(str(p.relative_to(ROOT)) for p in (ROOT / 'src/js/tests').glob('*.test.cjs'))
    result = subprocess.run(['node', '--test', *files], cwd=ROOT, text=True, capture_output=True)
    count = lambda word: int((re.search(rf'^\S+ {word} (\d+)', result.stdout, re.M) or [0, 0])[1])
    return result.returncode, count('tests'), count('skipped'), result.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('words', nargs='*', help='only Python test files whose name contains one of these')
    parser.add_argument('--js', action='store_true', help='JavaScript tests only')
    parser.add_argument('--py', action='store_true', help='Python tests only')
    parser.add_argument('--jobs', type=int, default=6)
    args = parser.parse_args()

    env = dict(os.environ)
    do_js, do_py = not args.py and not args.words, not args.js
    if do_py and TEMP_DB not in env and database_up():
        env[TEMP_DB] = '1'
    failed, total, skipped = [], 0, 0
    with ThreadPoolExecutor(args.jobs + 1) as pool:
        jobs = []
        if do_py:
            files = python_files(args.words)
            if not files:
                sys.exit('No test file matches')
            # Plugin tests read the real plugin registry, which some core tests replace,
            # so a process never mixes the two folders.
            folders = {p.parent for p in files}
            for folder in folders:
                group = [p for p in files if p.parent == folder]
                share = max(1, round(args.jobs * len(group) / len(files)))
                jobs += [('python', pool.submit(run_python, shard, env)) for shard in shards(group, share)]
        if do_js:
            jobs.append(('javascript', pool.submit(run_js)))
        for kind, job in jobs:
            code, ran, skips, log = job.result()
            total, skipped = total + ran, skipped + skips
            if code or not ran:
                failed.append(kind)
                print(f'--- {kind} failure ---\n{log[-6000:]}\n')
    print(f'{total:,} tests ran, {skipped} skipped, {len(failed)} group(s) failed')
    if do_py and env.get(TEMP_DB) != '1':
        print(f'WARNING: MariaDB is not running, so the database tests were skipped. Start it or set {TEMP_DB}=1.')
    sys.exit(bool(failed))


if __name__ == '__main__':
    main()
