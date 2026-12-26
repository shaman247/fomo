#!/usr/bin/env python3
"""Back up the database and the project files that git does not hold.

    ./venv/bin/python scripts/backup_database.py                     # dump + files
    ./venv/bin/python scripts/backup_database.py --copy-to /Volumes/X # and copy both there
    ./venv/bin/python scripts/backup_database.py --check             # age of the newest dump

Writes to database/backups/ (gitignored):
  fomo_backup_YYYYMMDD_HHMM.sql.zst   consistent dump (one InnoDB snapshot), with triggers
  fomo_files_YYYYMMDD_HHMM.tar.zst    working tree minus regenerable folders. It contains
                                      .env and signing keys, so keep copies private.

Each file is written under a .partial name and renamed only after it has been
read back and checked, so a finished name always means a complete backup.
Nothing is ever deleted; old backups are listed so they can be removed by hand.

Restore:  zstd -dc FILE.sql.zst | mysql -u root fomo
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKUPS = ROOT / 'database' / 'backups'
DUMP_CANDIDATES = ('/Applications/XAMPP/xamppfiles/bin/mysqldump', 'mysqldump', 'mariadb-dump')
MAX_AGE_DAYS = 7
# Regenerable, or too large to be worth keeping: anything under these is left out.
SKIP_DIRS = ('.git/', '.scratch/', '.claude/worktrees/', '.playwright-mcp/', 'node_modules/',
             'venv/', 'dist/', 'dist-', 'exports/', 'database/backups/', 'src/data/')
SKIP_PARTS = {'__pycache__', 'node_modules', 'build', '.gradle', 'DerivedData', '.DS_Store'}
SKIP_SUFFIXES = ('.hprof', '.pyc')


def _tool(candidates):
    for name in candidates:
        found = shutil.which(name)
        if found:
            return found
    sys.exit(f'Not found: {" or ".join(candidates)}')


def _db_config():
    sys.path.insert(0, str(ROOT / 'pipeline'))
    from db import get_db_config
    return get_db_config()


def _finish(partial, target):
    subprocess.run([_tool(('zstd',)), '-tq', str(partial)], check=True)
    partial.rename(target)
    print(f'  {target.relative_to(ROOT)}  {target.stat().st_size / 1e6:,.0f} MB')
    return target


def dump_database(stamp, threads):
    config = _db_config()
    target = BACKUPS / f'fomo_backup_{stamp}.sql.zst'
    partial = target.with_name(target.name + '.partial')
    # A defaults file keeps the password out of the process list.
    with tempfile.NamedTemporaryFile('w', suffix='.cnf') as cnf:
        os.chmod(cnf.name, 0o600)
        cnf.write('[client]\nhost={host}\nuser={user}\npassword="{password}"\n'.format(**config))
        cnf.flush()
        with open(partial, 'wb') as out:
            dump = subprocess.Popen(
                [_tool(DUMP_CANDIDATES), f'--defaults-extra-file={cnf.name}', '--single-transaction',
                 '--quick', '--routines', '--triggers', '--events', '--hex-blob',
                 '--default-character-set=utf8mb4', config['database']], stdout=subprocess.PIPE)
            pack = subprocess.Popen([_tool(('zstd',)), '-q', '-9', f'-T{threads}', '-c'],
                                    stdin=dump.stdout, stdout=out)
            dump.stdout.close()
            pack_code, dump_code = pack.wait(), dump.wait()
    if dump_code or pack_code:
        sys.exit(f'Dump failed (mysqldump {dump_code}, zstd {pack_code}); left {partial}')
    # mysqldump writes this line last, so its absence means a truncated dump.
    tail = subprocess.run(f'"{_tool(("zstd",))}" -dc "{partial}" | tail -c 400', shell=True,
                          capture_output=True, check=True).stdout
    if b'-- Dump completed' not in tail:
        sys.exit(f'Dump has no completion line; left {partial}')
    return _finish(partial, target)


def project_files():
    """Tracked, untracked and ignored files, minus what can be rebuilt."""
    names = subprocess.run(['git', 'ls-files', '-z', '-c', '-o'], cwd=ROOT, check=True,
                           capture_output=True).stdout.decode().split('\0')
    return sorted({n for n in names if n and not n.startswith(SKIP_DIRS)
                   and not n.endswith(SKIP_SUFFIXES)
                   and not SKIP_PARTS.intersection(n.split('/')) and (ROOT / n).is_file()})


def archive_files(stamp, threads):
    target = BACKUPS / f'fomo_files_{stamp}.tar.zst'
    partial = target.with_name(target.name + '.partial')
    names = project_files()
    with tempfile.NamedTemporaryFile('w', suffix='.txt') as listing:
        listing.write('\n'.join(names))
        listing.flush()
        with open(partial, 'wb') as out:
            tar = subprocess.Popen(['tar', '-cf', '-', '-C', str(ROOT), '-T', listing.name],
                                   stdout=subprocess.PIPE)
            pack = subprocess.Popen([_tool(('zstd',)), '-q', '-9', f'-T{threads}', '-c'],
                                    stdin=tar.stdout, stdout=out)
            tar.stdout.close()
            pack_code, tar_code = pack.wait(), tar.wait()
    if tar_code or pack_code:
        sys.exit(f'File archive failed (tar {tar_code}, zstd {pack_code}); left {partial}')
    print(f'  {len(names):,} project files')
    os.chmod(partial, 0o600)
    return _finish(partial, target)


def newest_dump():
    dumps = [*BACKUPS.glob('fomo_backup_*.sql'), *BACKUPS.glob('fomo_backup_*.sql.zst')]
    return max(dumps, key=lambda p: p.stat().st_mtime, default=None)


def check():
    newest = newest_dump()
    if newest is None:
        print('No database backup found')
        return 1
    age = (time.time() - newest.stat().st_mtime) / 86400
    print(f'Newest backup: {newest.name}, {age:.1f} days old')
    return 1 if age > MAX_AGE_DAYS else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--copy-to', type=Path, help='also copy the new files to this folder')
    parser.add_argument('--no-files', action='store_true', help='database only')
    parser.add_argument('--threads', type=int, default=4)
    parser.add_argument('--check', action='store_true', help=f'exit 1 if the newest dump is over {MAX_AGE_DAYS} days old')
    args = parser.parse_args()
    if args.check:
        sys.exit(check())
    if args.copy_to and not args.copy_to.is_dir():
        sys.exit(f'{args.copy_to} is not a folder')
    BACKUPS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d_%H%M')
    print('Backing up')
    made = [dump_database(stamp, args.threads)]
    if not args.no_files:
        made.append(archive_files(stamp, args.threads))
    for path in made if args.copy_to else ():
        shutil.copy2(path, args.copy_to / path.name)
        if (args.copy_to / path.name).stat().st_size != path.stat().st_size:
            sys.exit(f'Copy of {path.name} is incomplete')
        print(f'  copied to {args.copy_to}')
    if not args.copy_to:
        print('  These are on the same disk as the database. Use --copy-to for a second copy.')
    older = sorted(p.name for p in BACKUPS.glob('fomo_*') if p not in made)
    if older:
        print('  Older backups: ' + ', '.join(older))


if __name__ == '__main__':
    main()
