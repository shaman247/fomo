#!/usr/bin/env python3
"""
Run a file from database/migrations/ and record that it ran.

Usage:
    python apply_migration.py                 # list migrations and which have run
    python apply_migration.py FILE            # run FILE, then record it
    python apply_migration.py --record FILE   # record a migration that was run by hand

Stop the pipeline first: ALTER TABLE waits for, and blocks, every other session.
"""

import argparse
import sys

from setup import MIGRATIONS_DIR, Error, create_connection, split_statements


def applied_migrations(cursor):
    """{filename: applied_at}, or None when the schema_migrations table does not exist."""
    cursor.execute("SHOW TABLES LIKE 'schema_migrations'")
    if not cursor.fetchall():
        return None
    cursor.execute("SELECT filename, applied_at FROM schema_migrations")
    return dict(cursor.fetchall())


def main():
    parser = argparse.ArgumentParser(description='Apply and record schema migrations')
    parser.add_argument('file', nargs='?', help='file name in database/migrations/')
    parser.add_argument('--record', action='store_true', help='record FILE without running it')
    args = parser.parse_args()
    if args.record and not args.file:
        parser.error('--record needs FILE')

    connection = create_connection()
    if not connection:
        return 1
    cursor = connection.cursor()
    applied = applied_migrations(cursor)

    if not args.file:
        if applied is None:
            print("No record yet: the schema_migrations table does not exist.")
        for path in sorted(MIGRATIONS_DIR.glob('*.sql')):
            print(f"  {str((applied or {}).get(path.name) or 'not recorded'):<20} {path.name}")
        return 0

    path = MIGRATIONS_DIR / args.file
    if path.parent != MIGRATIONS_DIR or path.suffix != '.sql' or not path.is_file():
        print(f"Error: no such migration: {args.file}")
        return 1
    if args.file in (applied or {}):
        print(f"Already applied {applied[args.file]}: {args.file}")
        return 1
    try:
        if not args.record:
            for statement in split_statements(path.read_text(encoding='utf-8')):
                print(f"  {statement.splitlines()[0][:100]}")
                cursor.execute(statement)
                if cursor.with_rows:
                    cursor.fetchall()
        cursor.execute("INSERT IGNORE INTO schema_migrations (filename, note) VALUES (%s, %s)",
                       (args.file, 'recorded by hand' if args.record else None))
        connection.commit()
    except Error as e:
        # MariaDB commits each ALTER/CREATE as it runs, so earlier statements stay applied.
        print(f"Error: {e}\nNot recorded. Statements above the last one listed did run.")
        return 1
    print(f"Recorded: {args.file}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
