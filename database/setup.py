#!/usr/bin/env python3
"""
Database Setup Script for fomo.nyc

Creates the database schema. Run this once when initially setting up the project.
For existing data, restore from a backup instead (see README.md).

Usage:
    python setup.py [--drop-tables]

Options:
    --drop-tables      Drop existing tables before creating (WARNING: deletes data)
"""

import argparse
import os
import re
import sys
from pathlib import Path

try:
    import mysql.connector
    from mysql.connector import Error
except ImportError:
    print("Error: mysql-connector-python is required.")
    print("Install it with: pip install mysql-connector-python")
    sys.exit(1)


# Configuration - matches src/api/config.php
DB_CONFIG = {
    'local': {
        'host': 'localhost',
        'database': 'fomo',
        'user': 'root',
        'password': ''
    },
}

# Paths
SCRIPT_DIR = Path(__file__).parent
SCHEMA_FILES = [SCRIPT_DIR / 'schema.sql', SCRIPT_DIR / 'schema_triggers.sql']
MIGRATIONS_DIR = SCRIPT_DIR / 'migrations'

# Quoted text is kept whole and comments are dropped, so only a bare delimiter ends a statement:
# column COMMENTs in schema.sql contain semicolons, "--" and apostrophes.
_SQL_TOKEN = (r"""(?P<quoted>'(?:[^'\\]|\\.|'')*'|"(?:[^"\\]|\\.|"")*"|`[^`]*`)"""
              r"""|(?P<comment>--(?=\s|\Z)[^\n]*|\#[^\n]*|/\*.*?\*/)""")


def split_statements(sql):
    """Split a SQL script into statements, without comments. Honors DELIMITER lines, as `mysql` does."""
    statements = []
    first, *sections = re.split(r'(?im)^DELIMITER[ \t]+(\S+)[ \t]*$', sql)
    for delimiter, text in [(';', first), *zip(sections[::2], sections[1::2])]:
        current, position = [], 0
        for token in re.finditer(f'{_SQL_TOKEN}|(?P<end>{re.escape(delimiter)})', text, re.S):
            current.append(text[position:token.start()])
            position = token.end()
            if token.lastgroup == 'quoted':
                current.append(token.group())
            elif token.lastgroup == 'end':
                statements.append(''.join(current))
                current = []
        statements.append(''.join(current) + text[position:])
    return [s.strip() for s in statements if s.strip()]


def schema_statements():
    """The schema files' statements, minus the ones that pick the database (main() already has)."""
    return [s for path in SCHEMA_FILES for s in split_statements(path.read_text(encoding='utf-8'))
            if not re.match(r'(CREATE\s+DATABASE|USE)\b', s, re.I)]


def schema_tables():
    """Names of the tables schema.sql creates."""
    names = (re.match(r'CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?`?(\w+)', s, re.I)
             for s in schema_statements())
    return [m.group(1) for m in names if m]


def get_db_config():
    """Get database config based on environment."""
    env = os.environ.get('FOMO_ENV', 'local')
    if env not in DB_CONFIG:
        print(f"Warning: Unknown environment '{env}', using 'local'")
        env = 'local'
    return DB_CONFIG[env]


def create_connection(with_database=True):
    """Create database connection."""
    config = get_db_config()
    conn_params = {
        'host': config['host'],
        'user': config['user'],
        'password': config['password']
    }
    if with_database:
        conn_params['database'] = config['database']

    try:
        connection = mysql.connector.connect(**conn_params)
        return connection
    except Error as e:
        print(f"Error connecting to database: {e}")
        return None


def create_database():
    """Create database if it doesn't exist."""
    config = get_db_config()
    connection = create_connection(with_database=False)
    if not connection:
        return False

    try:
        cursor = connection.cursor()
        cursor.execute(
            f"CREATE DATABASE IF NOT EXISTS {config['database']} "
            "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
        )
        print(f"Database '{config['database']}' ready.")
        return True
    except Error as e:
        print(f"Error creating database: {e}")
        return False
    finally:
        cursor.close()
        connection.close()


def drop_tables(connection):
    """Drop every table schema.sql creates."""
    cursor = connection.cursor()
    try:
        cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
        for table in schema_tables():
            cursor.execute(f"DROP TABLE IF EXISTS {table}")
            print(f"  Dropped table: {table}")
        cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
        connection.commit()
        return True
    except Error as e:
        print(f"Error dropping tables: {e}")
        return False
    finally:
        cursor.close()


def create_schema(connection):
    """Create everything in the schema files. False if any statement failed."""
    cursor = connection.cursor()
    failed = 0
    try:
        for statement in schema_statements():
            try:
                cursor.execute(statement)
            except Error as e:
                failed += 1
                print(f"Error: {e}\n  in: {statement[:80].splitlines()[0]}")
        connection.commit()
    finally:
        cursor.close()
    if failed:
        print(f"Schema NOT created: {failed} statement(s) failed.")
        return False
    print("Schema created successfully.")
    return True


def is_empty(connection):
    """True if the database has none of the schema's tables yet."""
    cursor = connection.cursor()
    cursor.execute("SHOW TABLES")
    existing = {row[0] for row in cursor.fetchall()}
    cursor.close()
    return not existing & set(schema_tables())


def record_migrations(connection):
    """Mark every migration as applied: a database built from the schema files already has them."""
    cursor = connection.cursor()
    cursor.executemany("INSERT IGNORE INTO schema_migrations (filename, note) VALUES (%s, 'in schema.sql at setup')",
                       [(path.name,) for path in sorted(MIGRATIONS_DIR.glob('*.sql'))])
    connection.commit()
    cursor.close()


def show_stats(connection):
    """Show database statistics."""
    cursor = connection.cursor()
    try:
        tables = [
            ('locations', 'Locations'),
            ('websites', 'Websites'),
            ('events', 'Events'),
            ('tags', 'Unique tags'),
            ('crawl_runs', 'Crawl runs'),
            ('crawl_results', 'Crawl results'),
        ]

        print("\n--- Database Statistics ---")
        for table, label in tables:
            try:
                cursor.execute(f"SELECT COUNT(*) FROM {table}")
                count = cursor.fetchone()[0]
                print(f"{label}: {count}")
            except Error:
                pass  # Table might not exist

    except Error as e:
        print(f"Error getting stats: {e}")
    finally:
        cursor.close()


def main():
    parser = argparse.ArgumentParser(description='Setup fomo.nyc database schema')
    parser.add_argument('--drop-tables', action='store_true',
                        help='Drop existing tables before creating (WARNING: deletes data)')
    args = parser.parse_args()

    print("fomo.nyc Database Setup")
    print("=" * 40)

    # Create database if needed
    if not create_database():
        sys.exit(1)

    # Connect to database
    connection = create_connection()
    if not connection:
        sys.exit(1)

    try:
        # Drop tables if requested
        if args.drop_tables:
            name = get_db_config()['database']
            if input(f"\nThis deletes all data in '{name}'. Type the database name to continue: ") != name:
                print("Nothing dropped.")
                sys.exit(1)
            print("\nDropping existing tables...")
            if not drop_tables(connection):
                sys.exit(1)

        # Create schema
        print("\nCreating schema...")
        new = is_empty(connection)
        if not create_schema(connection):
            sys.exit(1)
        if new:
            record_migrations(connection)

        # Show stats
        show_stats(connection)

        print("\nSetup complete!")
        print("\nTo populate the database, restore from a backup:")
        print("  mysql -u root fomo < database/backups/fomo_backup_YYYYMMDD.sql")

    finally:
        connection.close()


if __name__ == '__main__':
    main()
