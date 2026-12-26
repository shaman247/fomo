"""
Database operations for the event processing pipeline.

Handles all database connections and CRUD operations for:
- Crawl runs and results
- Websites and their crawl status
- Crawl events (raw extracted data)
"""

import contextlib
import hashlib
import json
import os
import re
import sys

try:
    import mysql.connector
    from mysql.connector import Error
except ImportError as e:
    # Print the REAL failure. A stale `.scratch/inspect.py` once shadowed the
    # stdlib `inspect` module for every script run out of `.scratch/`, which
    # made `import mysql.connector` fail deep inside the connector — and this
    # guard swallowed that into a wrong install instruction while the venv
    # was fine the whole time (2026-09-05).
    print(f"Error: importing mysql.connector failed: {e!r}")
    if 'mysql' in str(e):
        print("Install it with: pip install mysql-connector-python")
    else:
        print("The connector is probably installed; something else broke the import "
              "(a scratch file shadowing a stdlib module, e.g. .scratch/inspect.py?).")
    sys.exit(1)

from occurrence_times import standardize_time
from tag_canonicalization import normalize_tag_key, canonical_names, resolve_aliases, TagResolutionError
from constants import (MAX_PAGES_DEFAULT, FUTURE_WINDOW_DAYS,
                       FINGERPRINT_MAX_REUSE_DAYS, FINGERPRINT_COPY_MARKER,
                       CRAWL_EVENT_PASS_WINDOW_SECONDS)


def compute_content_hash(content):
    """SHA-256 hash of crawled content for change detection."""
    if content is None:
        return None
    if isinstance(content, str):
        content = content.encode('utf-8')
    return hashlib.sha256(content).hexdigest()


def _col(row, key, index):
    """Read a column from either a dict cursor row (by key) or a tuple row (by index)."""
    return row[key] if isinstance(row, dict) else row[index]


# Database Configuration
DB_CONFIG = {
    'local': {
        'host': 'localhost',
        'database': 'fomo',
        'user': 'root',
        'password': ''
    },
}


def get_db_config():
    """Get database config based on environment."""
    env = os.environ.get('FOMO_ENV', 'local')
    if env not in DB_CONFIG:
        env = 'local'
    return DB_CONFIG[env]


# Per-statement server-side time limit (seconds) applied to every connection.
# MariaDB keeps executing a statement after its client dies (it only notices on
# the next write to the socket), so a killed/timed-out script's query can burn a
# core for hours: 2026-11-05, an orphaned scratch-replay SELECT ran 2h09m. The
# limit aborts any single statement past N seconds ("Query execution was
# interrupted (max_statement_time exceeded)"); InnoDB rolls back only that
# statement. `FOMO_MAX_STATEMENT_TIME` overrides (0 = no limit); main.py raises
# its own default to PIPELINE_MAX_STATEMENT_TIME. Advisory-lock waits are exempt
# (`dblock.LOCK_WAIT_PREFIX`), so GET_LOCK can still block its full timeout.
DEFAULT_MAX_STATEMENT_TIME = 900
PIPELINE_MAX_STATEMENT_TIME = 3600
MAX_STATEMENT_TIME_ENV = 'FOMO_MAX_STATEMENT_TIME'


def resolve_max_statement_time(value=None):
    """Seconds for `max_statement_time`: explicit value > env > default; 0 = off."""
    if value is None:
        raw = os.environ.get(MAX_STATEMENT_TIME_ENV, '').strip()
        if not raw:
            return DEFAULT_MAX_STATEMENT_TIME
        try:
            value = float(raw)
        except ValueError:
            print(f"Warning: ignoring non-numeric {MAX_STATEMENT_TIME_ENV}={raw!r}; "
                  f"using {DEFAULT_MAX_STATEMENT_TIME}s")
            return DEFAULT_MAX_STATEMENT_TIME
    value = float(value)
    return 0 if value <= 0 else value


def apply_max_statement_time(conn, value=None):
    """Set the session statement limit on `conn`; never fails the connection."""
    seconds = resolve_max_statement_time(value)
    try:
        cur = conn.cursor()
        cur.execute("SET SESSION max_statement_time = %s", (seconds,))
        cur.close()
    except Error as e:
        print(f"Warning: could not set max_statement_time ({e}); continuing without a limit")
    return seconds


def create_connection(max_statement_time=None):
    """Create database connection.

    Every session gets a per-statement time limit (see
    DEFAULT_MAX_STATEMENT_TIME); pass `max_statement_time=0` for none.
    """
    config = get_db_config()
    try:
        conn = mysql.connector.connect(
            host=config['host'],
            database=config['database'],
            user=config['user'],
            password=config['password'],
            # Bound the connect phase so an unreachable/hung DB fails fast
            # instead of blocking a worker indefinitely (default is unbounded).
            connection_timeout=30,
        )
    except Error as e:
        print(f"Error connecting to database: {e}")
        return None
    apply_max_statement_time(conn, max_statement_time)
    return conn


@contextlib.contextmanager
def cursor_scope(buffered=True):
    """Open a connection and cursor for one block, closing both on exit.

    Yields ``(cursor, conn)``. Raises ConnectionError when the database is
    unreachable (``create_connection`` returned None) so a caller fails with a
    clear message rather than an AttributeError on ``None.cursor``.
    """
    conn = create_connection()
    if conn is None:
        raise ConnectionError("Could not connect to the database")
    cursor = conn.cursor(buffered=buffered)
    try:
        yield cursor, conn
    finally:
        cursor.close()
        conn.close()


def _parse_url_data(url_string):
    """Read priority:::url:::js entries, accepting older url:::js snapshots."""
    urls = []
    for item in url_string.split('|||'):
        parts = item.split(':::', 1)
        priority = None
        if len(parts) == 2 and re.fullmatch(r'-?\d+', parts[0]):
            priority = int(parts[0])
            parts = parts[1].split(':::', 1)
        url = parts[0]
        js_code = parts[1] if len(parts) > 1 and parts[1] else None
        entry = {'url': url, 'js_code': js_code}
        if priority is not None:
            entry['sort_order'] = priority
        urls.append(entry)
    return urls


# In-page scripts belong on `website_urls.js_code` (the `urls` column below).
# There is no site-level script column: `websites.js_code` was never selected
# here, the crawler's fallback read was removed 2026-11-20 (BL10), and the
# column itself was dropped the same day
# (database/migrations/20261120_drop_websites_js_code.sql).
_WEBSITES_DUE_SELECT = """
    SELECT w.id, w.name, w.crawl_frequency, w.selector, w.num_clicks,
           w.keywords, w.max_pages, w.max_batches, w.notes,
           w.delay_before_return_html, w.content_filter_threshold, w.scan_full_page,
           w.remove_overlay_elements, w.javascript_enabled, w.text_mode, w.light_mode,
           w.use_stealth, w.headed, w.user_agent, w.scroll_delay, w.crawl_timeout, w.process_images, w.base_url,
           GROUP_CONCAT(CONCAT(COALESCE(wu.sort_order, 0), ':::', wu.url, ':::', IFNULL(wu.js_code, '')) ORDER BY wu.sort_order, wu.id SEPARATOR '|||') as urls
    FROM websites w
    LEFT JOIN website_urls wu ON w.id = wu.website_id
"""


def get_websites_due_for_crawling(cursor, website_ids=None):
    """
    Get websites that are due for crawling based on crawl_frequency.

    Args:
        cursor: Database cursor
        website_ids: Optional list of website IDs to filter by. If provided,
                     only these websites are returned (ignoring crawl_frequency).

    Returns websites where:
    - disabled = FALSE
    - crawl_after is NULL or in the past
    - last_crawled_at is NULL, OR
    - NOW() - last_crawled_at > crawl_frequency days
    """
    if website_ids:
        # When specific IDs are provided, ignore crawl_frequency
        placeholders = ','.join(['%s'] * len(website_ids))
        cursor.execute(_WEBSITES_DUE_SELECT + f"""
            WHERE w.id IN ({placeholders})
            GROUP BY w.id
            HAVING urls IS NOT NULL
            ORDER BY w.id ASC
        """, website_ids)
    else:
        cursor.execute(_WEBSITES_DUE_SELECT + """
            WHERE w.disabled = FALSE
              AND (w.crawl_after IS NULL OR w.crawl_after <= CURDATE())
              AND (w.force_crawl = TRUE
                   OR w.last_crawled_at IS NULL
                   OR DATEDIFF(NOW(), w.last_crawled_at) >= COALESCE(w.crawl_frequency, 7))
            GROUP BY w.id
            HAVING urls IS NOT NULL
            ORDER BY w.force_crawl DESC, w.last_crawled_at ASC
        """)

    websites = []
    for row in cursor.fetchall():
        website = {
            'id': row[0],
            'name': row[1],
            'crawl_frequency': row[2] or 7,
            'selector': row[3],
            'num_clicks': row[4],
            'keywords': row[5],
            'max_pages': row[6] or MAX_PAGES_DEFAULT,
            'max_batches': row[7],
            'notes': row[8],
            'delay_before_return_html': row[9],
            'content_filter_threshold': row[10],
            'scan_full_page': row[11],
            'remove_overlay_elements': row[12],
            'javascript_enabled': row[13],
            'text_mode': row[14],
            'light_mode': row[15],
            'use_stealth': row[16],
            'headed': row[17],
            'user_agent': row[18],
            'scroll_delay': float(row[19]) if row[19] is not None else None,
            'crawl_timeout': row[20],
            'process_images': row[21],
            'base_url': row[22],
            'urls': _parse_url_data(row[23]) if row[23] else []
        }
        websites.append(website)

    return websites


def get_or_create_crawl_run(cursor, connection, run_date):
    """Get or create a crawl run for the given date."""
    cursor.execute("SELECT id FROM crawl_runs WHERE run_date = %s", (run_date,))
    result = cursor.fetchone()
    if result:
        return result[0]

    cursor.execute(
        "INSERT INTO crawl_runs (run_date, status, started_at) VALUES (%s, 'running', NOW())",
        (run_date,)
    )
    connection.commit()
    return cursor.lastrowid


# A retry keeps the original surface filename, with this generated suffix before
# the extension. Normalize ONLY that suffix; independently stamped imports (for
# example picnob_<handle>_<timestamp>.md) remain independent source surfaces.
_CRAWL_RETRY_SUFFIX_RE = r'_w[0-9]+(_retry[0-9]+)?(_[0-9]+)?(?=[.][^.]+$|$)'


def _picnob_surface_sql(alias):
    """SQL truth value: is crawl_results row `alias` an Instagram-mirror ingest?

    A website can be crawled by two surfaces: the ordinary site crawl (filename =
    safe website name, plus any retry suffix) and the out-of-band Picnob ingest,
    whose rows are always `picnob_<handle>_<ts>.md` (scripts/picnob_to_pipeline.py).
    instagram.com URLs are CrawlMode.SKIP, so neither surface ever sees the
    other's content. `crawl_results` has no source column, so this filename
    prefix is the only partition key. Shared by get_coverage_drop_report and the
    archival snapshot so both draw the line in the same place.
    """
    return f"(SUBSTR(COALESCE({alias}.filename, ''), 1, 7) = 'picnob_')"


def create_crawl_result(cursor, connection, crawl_run_id, website_id, filename):
    """Create a crawl attempt, reusing only a pending or failed attempt.

    `filename` comes from `crawler.create_safe_filename(website['name'])`, and the
    table's only uniqueness is `unique_run_file (crawl_run_id, filename)`. Reusing a
    completed row would erase its status before a replacement fetch succeeds.
    Preserve completed snapshots on same-day recrawls, including their source
    links, and give the new attempt a unique filename. Two DIFFERENT websites
    can also share a NAME, and 28 such pairs
    exist among enabled crawlable sites (w180/w3501 "Caveat", w116/w4474 "The DL",
    w818/w4483 "Cafe Erzulie", …). When both were due in the same run, the second
    one's `ON DUPLICATE KEY UPDATE` handed it the FIRST website's row: its crawl
    content overwrote the other site's, attributed to the wrong `website_id`, while
    the loser got a `last_crawled_at` stamp with no crawl_result of its own —
    suppressing its scheduling and starving its events of sources. So resolve by
    (run, website) FIRST, and disambiguate filenames whenever a preserved
    snapshot or another website already owns the requested name.
    """
    cursor.execute(
        "SELECT id, status FROM crawl_results WHERE crawl_run_id = %s AND website_id = %s"
        f" AND (filename = %s OR REGEXP_REPLACE(filename, '{_CRAWL_RETRY_SUFFIX_RE}', '') = %s)"
        " ORDER BY id DESC LIMIT 1",
        (crawl_run_id, website_id, filename, filename)
    )
    row = cursor.fetchone()
    if row and row[1] in ('pending', 'failed'):
        # created_at restarts with the attempt: fail_stale_pending_crawl_results
        # ages 'pending' rows by it, and a same-day retry of a row first created
        # hours earlier must not look abandoned while its fetch is in flight.
        # The failed attempt's error_message describes the OLD fetch: a retry
        # that succeeds would otherwise carry it as a 'crawled'/'processed' row
        # (2026-11-05: HRMM, Fort Tryon and Weeksville kept this morning's
        # "no capture" / Tribe 403 messages on good content), which the
        # empty-latest archival pass and triage both read as a failure.
        cursor.execute(
            "UPDATE crawl_results SET status = 'pending', created_at = NOW(), "
            "error_message = NULL WHERE id = %s",
            (row[0],)
        )
        connection.commit()
        return row[0]

    previous_id = row[0] if row else None
    base, dot, ext = filename.rpartition('.')
    if not dot:
        base, ext = filename, ''
    suffix = f'_w{website_id}' + (f'_retry{previous_id}' if previous_id else '')
    candidate = f'{base}{suffix}{dot}{ext}' if previous_id else filename
    collision = 0
    while True:
        cursor.execute(
            "SELECT website_id FROM crawl_results WHERE crawl_run_id = %s AND filename = %s",
            (crawl_run_id, candidate)
        )
        if not cursor.fetchone():
            filename = candidate
            break
        extra = f'_{collision}' if collision else ''
        candidate = f'{base}{suffix}{extra}{dot}{ext}'
        collision += 1

    cursor.execute(
        """INSERT INTO crawl_results (crawl_run_id, website_id, filename, status, created_at)
           VALUES (%s, %s, %s, 'pending', NOW())""",
        (crawl_run_id, website_id, filename)
    )
    connection.commit()

    cursor.execute(
        "SELECT id FROM crawl_results WHERE crawl_run_id = %s AND filename = %s",
        (crawl_run_id, filename)
    )
    return cursor.fetchone()[0]


def _write_content_chunks(cursor, connection, crawl_result_id, column, content):
    """Stage large text atomically without SQL escaping exceeding the packet limit.

    The caller commits the content and its successful status together. Server-side
    string limits can also reject a concatenation; verify the complete value so
    warnings or NULL results cannot silently become successful crawl snapshots.
    """
    cursor.execute("SELECT @@max_allowed_packet AS packet_limit")
    packet_limit = int(_col(cursor.fetchone(), 'packet_limit', 0))
    if packet_limit <= 512:
        raise ValueError("max_allowed_packet is too small to store crawl content")
    # Up to four UTF-8 bytes per character, doubled by SQL parameter escaping.
    # Keep ample space for the UPDATE statement, row id, and protocol overhead.
    chunk_chars = max(1, min(131072, (packet_limit - 512) // 2) // 4)
    if not connection.in_transaction:
        connection.start_transaction()
    cursor.execute(
        f"UPDATE crawl_results SET {column} = '' WHERE id = %s",
        (crawl_result_id,),
    )
    for offset in range(0, len(content), chunk_chars):
        cursor.execute(
            f"UPDATE crawl_results SET {column} = CONCAT({column}, %s) WHERE id = %s",
            (content[offset:offset + chunk_chars], crawl_result_id),
        )
    cursor.execute(
        f"SELECT OCTET_LENGTH({column}) AS content_bytes, "
        f"SHA2({column}, 256) AS content_hash FROM crawl_results WHERE id = %s",
        (crawl_result_id,),
    )
    row = cursor.fetchone()
    if (row is None
            or _col(row, 'content_bytes', 0) != len(content.encode('utf-8'))
            or _col(row, 'content_hash', 1) != compute_content_hash(content)):
        raise ValueError(
            "Crawl content storage verification failed; the server may reject "
            "values larger than max_allowed_packet. No partial content was committed."
        )


def update_crawl_result(cursor, connection, crawl_result_id, status, **kwargs):
    """
    Generic update function for crawl results.

    Args:
        cursor: Database cursor
        connection: Database connection
        crawl_result_id: ID of the crawl result to update
        status: New status value
        **kwargs: Additional fields to update (content, event_count, error_message)
    """
    updates = ["status = %s"]
    params = [status]
    content = kwargs.get('content')
    chunked_column = None
    if (status in ('crawled', 'extracted') and isinstance(content, str)
            and len(content.encode('utf-8')) >= 65536):
        chunked_column = 'crawled_content' if status == 'crawled' else 'extracted_content'

    # Map status to timestamp field
    timestamp_map = {
        'crawled': 'crawled_at',
        'extracted': 'extracted_at',
        'processed': 'processed_at'
    }
    if status in timestamp_map:
        updates.append(f"{timestamp_map[status]} = NOW()")
    if status == 'crawled':
        # A fresh crawl reuses the same row within a crawl run (unique_run_file),
        # so the previous cycle's merge stamp no longer describes this content.
        updates.append("merged_at = NULL")

    # Handle optional fields
    if 'content' in kwargs:
        if status == 'crawled':
            if not chunked_column:
                updates.append("crawled_content = %s")
                params.append(kwargs['content'])
            updates.append("content_hash = %s")
            params.append(compute_content_hash(kwargs['content']))
        elif status == 'extracted':
            if not chunked_column:
                updates.append("extracted_content = %s")
                params.append(kwargs['content'])

    if 'event_count' in kwargs:
        updates.append("event_count = %s")
        params.append(kwargs['event_count'])

    if 'error_message' in kwargs:
        updates.append("error_message = %s")
        error_msg = kwargs['error_message']
        params.append(error_msg[:65535] if error_msg else None)

    params.append(crawl_result_id)

    try:
        if chunked_column:
            _write_content_chunks(cursor, connection, crawl_result_id, chunked_column, content)
        cursor.execute(
            f"UPDATE crawl_results SET {', '.join(updates)} WHERE id = %s",
            tuple(params)
        )
        connection.commit()
    except Exception:
        if chunked_column:
            connection.rollback()
        raise


def update_crawl_result_crawled(cursor, connection, crawl_result_id, content):
    """Update crawl result with crawled content."""
    update_crawl_result(cursor, connection, crawl_result_id, 'crawled', content=content)


def update_crawl_result_extracted(cursor, connection, crawl_result_id, content):
    """Update crawl result with extracted content."""
    update_crawl_result(cursor, connection, crawl_result_id, 'extracted', content=content)


def update_crawl_result_processed(cursor, connection, crawl_result_id, event_count):
    """Update crawl result as processed."""
    update_crawl_result(cursor, connection, crawl_result_id, 'processed', event_count=event_count)


def update_crawl_result_failed(cursor, connection, crawl_result_id, error_message):
    """Update crawl result as failed."""
    update_crawl_result(cursor, connection, crawl_result_id, 'failed', error_message=error_message)


# A 'pending' crawl_result is an attempt whose fetch is in flight. Every writer
# resolves it within one site crawl (minutes; the Step 2 watchdog aborts a wedged
# batch after STALL_TIMEOUT) or an ingest script's next statement, so a row still
# 'pending' after this long belongs to a process that died without running any
# exception path (SIGKILL, crash, laptop sleep + kill).
STALE_PENDING_CRAWL_HOURS = 6
STALE_PENDING_CRAWL_MESSAGE = (
    'Crawl abandoned: still pending after {hours}h (the crawling process exited '
    'without recording an outcome, e.g. SIGKILL or crash); marked failed by Step 0')


def find_stale_pending_crawl_results(cursor, hours=STALE_PENDING_CRAWL_HOURS, exclude_ids=()):
    """Return [(id, website_id, created_at)] of 'pending' rows older than `hours`.

    Age is measured DB-side against created_at, which create_crawl_result
    restarts whenever it reuses a row for a new attempt.
    """
    query = ("SELECT id, website_id, created_at FROM crawl_results "
             "WHERE status = 'pending' AND created_at < NOW() - INTERVAL %s HOUR")
    params = [int(hours)]
    exclude_ids = sorted(set(exclude_ids or ()))
    if exclude_ids:
        query += f" AND id NOT IN ({','.join(['%s'] * len(exclude_ids))})"
        params.extend(exclude_ids)
    cursor.execute(query + " ORDER BY id", params)
    return [tuple(row) for row in cursor.fetchall()]


def fail_stale_pending_crawl_results(cursor, connection, ids, hours=STALE_PENDING_CRAWL_HOURS):
    """Mark the given stale 'pending' rows failed; return the number changed.

    The UPDATE re-checks status and age, so a row that finished (or was reused
    for a new attempt) between the read and the write is left alone. The caller
    holds the write lock; this commits.
    """
    ids = sorted(set(ids or ()))
    if not ids:
        return 0
    cursor.execute(
        "UPDATE crawl_results SET status = 'failed', error_message = %s "
        f"WHERE id IN ({','.join(['%s'] * len(ids))}) AND status = 'pending' "
        "AND created_at < NOW() - INTERVAL %s HOUR",
        [STALE_PENDING_CRAWL_MESSAGE.format(hours=int(hours)), *ids, int(hours)])
    changed = cursor.rowcount
    connection.commit()
    return changed


def find_prior_crawl_with_same_content(cursor, crawl_result_id):
    """
    Find the most recent prior crawl_result for the same website that has the
    same content_hash and was successfully processed.

    Returns the prior crawl_result_id if found, otherwise None.

    Used to short-circuit extraction when a crawl produces identical content
    to a previous successful crawl — we copy its events instead of re-running
    the AI extractor.

    Two conditions bound the reuse, and they only work together:

    * the prior crawl must have been REALLY EXTRACTED, not itself a copy
      (`FINGERPRINT_COPY_MARKER`), and
    * that extraction must be newer than `FINGERPRINT_MAX_REUSE_DAYS`.

    The age bound alone is useless: every crawl writes a fresh row carrying the
    same content_hash, so the newest twin is always young and the chain refreshes
    itself forever. Skipping copies anchors the bound to the real extraction, so a
    byte-stable page genuinely re-reads once per cycle. That matters because the
    page may be frozen but the active date window is not — an event beyond
    FUTURE_WINDOW_DAYS when the hash was first cached was rejected as
    `start_too_future` and, without this, is never re-offered.
    """
    cursor.execute("""
        SELECT cr_prior.id
        FROM crawl_results cr_curr
        JOIN crawl_results cr_prior
          ON cr_prior.website_id = cr_curr.website_id
         AND cr_prior.content_hash = cr_curr.content_hash
         AND cr_prior.id < cr_curr.id
         AND cr_prior.status = 'processed'
         AND cr_prior.event_count IS NOT NULL
         AND cr_prior.crawled_at >= (NOW() - INTERVAL %s DAY)
         AND COALESCE(cr_prior.extracted_content, '') NOT LIKE %s
        WHERE cr_curr.id = %s AND cr_curr.content_hash IS NOT NULL
        ORDER BY cr_prior.id DESC
        LIMIT 1
    """, (FINGERPRINT_MAX_REUSE_DAYS,
          f'%{FINGERPRINT_COPY_MARKER}%',
          crawl_result_id))
    row = cursor.fetchone()
    if not row:
        return None
    return _col(row, 'id', 0)


def copy_crawl_events(cursor, connection, src_crawl_result_id, dst_crawl_result_id,
                      resolve_location=None):
    """
    Copy a crawl_result's crawl_events (and their occurrences) to another.

    Used when a fresh crawl produced identical content to a previous successful
    crawl — we reuse the prior extraction without re-calling Gemini.

    `resolve_location`, when given, is called as
    `resolve_location(location_name, sublocation, event_name) -> location_id|None`
    to re-resolve each copied row's pin against TODAY's locations table.

    The content being identical justifies reusing the extraction, but it says
    nothing about the `locations` table, which changes constantly — venues get
    added, aliases get corrected, a placeholder row gets split into real ones.
    Copying `location_id` verbatim froze the pin at whatever the map said the
    first time the content was seen, and no later pass ever revisited it: NYC-DSA
    events carried a correct `location_name` of "BAM" pinned to the DSA office
    row, and Industry City's sub-venues stayed pinned to the campus long after
    they had their own rows.

    **A NULL from the resolver is ignored and the stored pin kept.** Measured
    over the 118,892 crawl_events feeding live events on 2026-08-23: re-resolving
    unconditionally would move 1,311 rows to a different venue (all inspected
    samples correct — Barrow's Intense off the Industry City campus, the
    Delacorte off The Public Theater, CocuSocial classes onto their real hotels)
    and newly pin 1,190, but would also UNPIN 1,437 whose names today's map
    cannot resolve, dropping those events out of the export entirely. Keeping the
    stored id when the resolver comes back empty takes every win and no loss.

    Only the source's LATEST processing pass is copied. `processor.process_events`
    now replaces a crawl_result's rows instead of appending to them, so a source
    written after that fix always holds exactly one pass and this is a no-op. It
    matters for the ones written before it: `create_crawl_result` reuses the same
    `crawl_results` row when a website is re-crawled inside one crawl run, and the
    old insert loop stacked the second pass's events on top of the first's — 237
    crawl_results in the month before the fix, 223 of them with duplicated
    (name, url) pairs, and `FINGERPRINT_MAX_REUSE_DAYS` keeps them copyable for 30
    days. w1981 cr-113663 (17 rows at 06:53, 21 more at 09:24) was copied whole
    into cr-114811 on 2026-08-17, reproducing all 38.

    A pass boundary is a gap in `created_at`: one pass writes its rows in a single
    loop (1,033 rows for w3 took one second), a re-crawl is minutes or hours later.

    Deliberately NOT a duplicate-name check. Refusing the cache hit whenever the
    source holds a duplicated (name, url) would fire on 395 of 10,276 single-pass
    crawl_results (3.8%) — extractions that legitimately emit one record per date
    against a shared listing URL — and it would pay for a fresh extraction rather
    than use the good half of the cached one.

    Tags are copied too (2026-12-23). The merge reads a source without tags as
    "this listing says nothing", so a copied title-only listing replaced its
    event's tags with Other and a copied described one diluted the tag vote.

    Returns the number of crawl_events copied.
    """
    # Map old crawl_event ids → new ones so we can copy occurrences and tags
    cursor.execute("""
        SELECT id, name, short_name, description, emoji, location_name, sublocation,
               location_id, url, raw_data, content_hash
        FROM crawl_events
        WHERE crawl_result_id = %s
          AND created_at >= COALESCE((
                SELECT MAX(created_at) - INTERVAL %s SECOND
                FROM crawl_events WHERE crawl_result_id = %s
              ), '1970-01-01')
        ORDER BY id
    """, (src_crawl_result_id, CRAWL_EVENT_PASS_WINDOW_SECONDS, src_crawl_result_id))
    src_events = cursor.fetchall()

    if not src_events:
        return 0

    # The DESTINATION is replaced, not appended to — the same invariant
    # `processor.process_events` enforces on the extraction path.
    #
    # Limiting the SOURCE to its latest pass (above) is not enough on its own: the
    # destination row can already hold events too, because `create_crawl_result` is
    # `ON DUPLICATE KEY UPDATE` and re-crawling a website on a day it was already
    # crawled REUSES its `crawl_results` row. The fingerprint path returns early in
    # `process_events`, before that function's own replace, so nothing else clears
    # the destination.
    #
    # Observed 2026-08-17: w1981 cr-114811 held 21 rows from the 05:46 run, then a
    # targeted `--ids 1981` re-crawl at 09:35 fingerprint-matched and copied 21 more
    # in — 42 rows for an `event_count` of 21, reproducing the very doubling the
    # process_events fix had just removed.
    #
    # `event_sources.crawl_event_id` is ON DELETE CASCADE, so this drops the
    # superseded pass's source links; the merge that follows re-links every event the
    # copied pass still lists. Guarded by the `if not src_events` return above, so a
    # copy that would write nothing can never strip the destination bare.
    cursor.execute(
        "DELETE FROM crawl_events WHERE crawl_result_id = %s", (dst_crawl_result_id,)
    )
    superseded = cursor.rowcount or 0
    if superseded:
        print(f"    - Replaced {superseded} crawl_events on crawl_result "
              f"{dst_crawl_result_id} before copying")

    id_map = {}
    for row in src_events:
        # Support both tuple and dict cursors
        if isinstance(row, dict):
            (src_id, name, short_name, description, emoji, location_name,
             sublocation, location_id, url, raw_data, ce_content_hash) = (
                row['id'], row['name'], row['short_name'], row['description'],
                row['emoji'], row['location_name'], row['sublocation'],
                row['location_id'], row['url'], row['raw_data'], row['content_hash']
            )
        else:
            (src_id, name, short_name, description, emoji, location_name,
             sublocation, location_id, url, raw_data, ce_content_hash) = row

        # Re-pin against today's locations table; keep the stored id on a miss.
        if resolve_location is not None and location_name:
            try:
                refreshed = resolve_location(location_name, sublocation, name)
            except Exception as exc:  # never let a repin bug lose an extraction
                print(f"    ! location re-resolve failed for {location_name!r}: {exc}")
                refreshed = None
            if refreshed is not None:
                location_id = refreshed

        cursor.execute("""
            INSERT INTO crawl_events
                (crawl_result_id, name, short_name, description, emoji,
                 location_name, sublocation, location_id, url, raw_data,
                 content_hash, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
        """, (dst_crawl_result_id, name, short_name, description, emoji,
              location_name, sublocation, location_id, url, raw_data,
              ce_content_hash))
        id_map[src_id] = cursor.lastrowid

    # Copy occurrences
    if id_map:
        placeholders = ','.join(['%s'] * len(id_map))
        cursor.execute(f"""
            SELECT crawl_event_id, start_date, start_time, end_date, end_time, sort_order
            FROM crawl_event_occurrences
            WHERE crawl_event_id IN ({placeholders})
        """, tuple(id_map.keys()))
        occs = cursor.fetchall()

        rows_by_target = {}
        for occ in occs:
            if isinstance(occ, dict):
                src_event_id = occ['crawl_event_id']
                row = (occ['start_date'], occ['start_time'], occ['end_date'],
                       occ['end_time'], occ['sort_order'])
            else:
                src_event_id, start_date, start_time, end_date, end_time, sort_order = occ
                row = (start_date, start_time, end_date, end_time, sort_order)
            rows_by_target.setdefault(id_map[src_event_id], []).append(row)
        for target_id, rows in rows_by_target.items():
            insert_crawl_event_occurrences(cursor, target_id, rows)

        cursor.execute(f"""
            SELECT crawl_event_id, tag FROM crawl_event_tags
            WHERE crawl_event_id IN ({placeholders})
            ORDER BY id
        """, tuple(id_map.keys()))
        tag_rows = [(row['crawl_event_id'], row['tag']) if isinstance(row, dict) else row
                    for row in cursor.fetchall()]
        if tag_rows:
            cursor.executemany(
                "INSERT INTO crawl_event_tags (crawl_event_id, tag) VALUES (%s, %s)",
                [(id_map[src_event_id], tag) for src_event_id, tag in tag_rows])

    connection.commit()
    return len(src_events)


# ---------------------------------------------------------------------------
# Occurrence writes. These are THE write boundary for the two occurrence tables:
# both time columns are canonicalized here (occurrence_times.standardize_time),
# so a stored time is always a fixed point and readers never re-normalize.
# ---------------------------------------------------------------------------

def _occurrence_rows(rows):
    """Normalize caller rows to (start_date, start_time, end_date, end_time, sort_order).

    Accepts 4-tuples (sort_order assigned by position) or 5-tuples."""
    out = []
    for i, row in enumerate(rows):
        start_date, start_time, end_date, end_time = row[:4]
        sort_order = row[4] if len(row) > 4 else i
        out.append((start_date, standardize_time(start_time),
                    end_date or None, standardize_time(end_time), sort_order))
    return out


def insert_crawl_event_occurrences(cursor, crawl_event_id, rows):
    """Insert occurrence rows for one crawl_event, canonicalizing times.

    Rows are written one at a time so a single malformed row (a date MySQL
    rejects, say) is reported and skipped rather than failing the batch. Only
    the row's own content is forgiven: a lost connection or a deadlock is
    raised, or the event would be stored without its dates.
    Returns the number of rows written.
    """
    written = 0
    for start_date, start_time, end_date, end_time, sort_order in _occurrence_rows(rows):
        try:
            cursor.execute(
                """INSERT INTO crawl_event_occurrences
                   (crawl_event_id, start_date, start_time, end_date, end_time, sort_order)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (crawl_event_id, start_date, start_time, end_date, end_time, sort_order),
            )
            written += 1
        except mysql.connector.Error as e:
            if not (isinstance(e, mysql.connector.DataError)
                    or e.errno == mysql.connector.errorcode.ER_BAD_NULL_ERROR):
                raise
            print(f"    - Warning: failed to insert occurrence "
                  f"{(start_date, start_time, end_date, end_time)!r} "
                  f"for crawl_event {crawl_event_id}: {e}")
    return written


def insert_event_occurrences(cursor, event_id, rows, ignore=False):
    """Insert occurrence rows for one event, canonicalizing times.

    `ignore=True` uses INSERT IGNORE (the table has no unique index, so this
    only swallows constraint errors — it does NOT dedupe; callers own that).
    """
    verb = "INSERT IGNORE" if ignore else "INSERT"
    for start_date, start_time, end_date, end_time, sort_order in _occurrence_rows(rows):
        cursor.execute(
            f"{verb} INTO event_occurrences "
            "(event_id, start_date, start_time, end_date, end_time, sort_order) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (event_id, start_date, start_time, end_date, end_time, sort_order),
        )


def promote_event_occurrence_end_time(cursor, event_id, start_date, start_time,
                                      end_date, end_time):
    """Fill in end_time on the rows of one (start_date, start_time, end_date)
    key that have none. Times are canonicalized; `end_date=None` addresses the
    single-day rows."""
    start_time = standardize_time(start_time)
    end_time = standardize_time(end_time)
    if end_date is None:
        cursor.execute(
            "UPDATE event_occurrences SET end_time = %s "
            "WHERE event_id = %s AND start_date = %s "
            "AND COALESCE(start_time, '') = %s "
            "AND end_date IS NULL AND COALESCE(end_time, '') = ''",
            (end_time, event_id, start_date, start_time),
        )
    else:
        cursor.execute(
            "UPDATE event_occurrences SET end_time = %s "
            "WHERE event_id = %s AND start_date = %s "
            "AND COALESCE(start_time, '') = %s "
            "AND end_date = %s AND COALESCE(end_time, '') = ''",
            (end_time, event_id, start_date, start_time, end_date),
        )


def update_website_last_crawled(cursor, connection, website_id):
    """Update the last_crawled_at timestamp for a website and reset force_crawl flag."""
    cursor.execute(
        "UPDATE websites SET last_crawled_at = NOW(), force_crawl = FALSE WHERE id = %s",
        (website_id,)
    )
    connection.commit()


def complete_crawl_run(cursor, connection, crawl_run_id):
    """Mark a crawl run as completed."""
    cursor.execute(
        "UPDATE crawl_runs SET status = 'completed', completed_at = NOW() WHERE id = %s",
        (crawl_run_id,)
    )
    connection.commit()


# Keep this guard aligned with extractor.MIN_CONTENT_SIZE without importing the
# extractor here (its imports depend on db). Ordinary crawled rows still reach
# extraction's own diagnostics, even when tiny; only legacy failed retries skip.
MIN_FAILED_RETRY_CONTENT_CHARS = 500

# Shared by ordinary retry discovery and exact-ID agent-run resume inspection.
# A website can have independent surfaces (including Picnob), so a later success
# supersedes a failure only when its logical filename is the same. The generated
# recrawl suffix is not a new surface, and must not strand a failed retry after
# the next successful daily crawl.
FAILED_CRAWL_SUPERSEDED_SQL = f"""EXISTS (
    SELECT 1 FROM crawl_results newer
    WHERE newer.website_id = cr.website_id
      AND (newer.filename = cr.filename OR
           REGEXP_REPLACE(newer.filename, '{_CRAWL_RETRY_SUFFIX_RE}', '') =
           REGEXP_REPLACE(cr.filename, '{_CRAWL_RETRY_SUFFIX_RE}', ''))
      AND newer.status IN ('extracted', 'processed')
      AND (
          newer.crawled_at > cr.crawled_at
          OR ((newer.crawled_at <=> cr.crawled_at OR cr.crawled_at IS NULL)
              AND newer.id > cr.id)
      )
)"""


def failed_crawl_retry_reason(original_status, content_chars, superseded_by_success):
    """Return why a legacy failed crawl must not block a new crawl/resume."""
    if original_status != 'failed':
        return None
    if content_chars < MIN_FAILED_RETRY_CONTENT_CHARS:
        return 'content_too_small'
    if superseded_by_success:
        return 'superseded_by_success'
    return None


def get_incomplete_crawl_results(cursor, website_ids=None):
    """
    Get crawl results that need reprocessing.

    Returns results that are:
    - In 'crawled' status (need extraction)
    - In 'extracted' status (need processing)
    - In 'failed' status with at least 500 content characters and no newer
      successful result for the same website and exact filename

    Args:
        cursor: DB cursor
        website_ids: Optional list of website IDs to restrict to.
                     If None, returns results from any crawl run.
    """
    query = f"""
        SELECT cr.id, cr.status, cr.website_id, cr.crawl_run_id,
               w.name, w.notes, crun.run_date,
               CASE
                   WHEN cr.status = 'failed' AND cr.crawled_content IS NOT NULL
                        AND cr.extracted_content IS NULL THEN 'crawled'
                   WHEN cr.status = 'failed' AND cr.extracted_content IS NOT NULL THEN 'extracted'
                   ELSE cr.status
               END as effective_status,
               CHAR_LENGTH(COALESCE(cr.crawled_content, '')),
               {FAILED_CRAWL_SUPERSEDED_SQL}, cr.filename
        FROM crawl_results cr
        JOIN websites w ON cr.website_id = w.id
        JOIN crawl_runs crun ON cr.crawl_run_id = crun.id
        WHERE w.disabled = FALSE
          AND (
              cr.status IN ('crawled', 'extracted')
              OR (cr.status = 'failed' AND cr.crawled_content IS NOT NULL)
          )
    """
    params = []
    if website_ids:
        placeholders = ','.join(['%s'] * len(website_ids))
        query += f" AND cr.website_id IN ({placeholders})"
        params.extend(website_ids)
    query += " ORDER BY cr.status, crun.run_date DESC"
    cursor.execute(query, params)

    results = []
    for row in cursor.fetchall():
        if failed_crawl_retry_reason(row[1], row[8], bool(row[9])):
            continue
        results.append({
            'crawl_result_id': row[0],
            'status': row[7],  # Use effective_status for processing
            'original_status': row[1],
            'website_id': row[2],
            'crawl_run_id': row[3],
            'name': row[4],
            'notes': row[5],
            'run_date': row[6],
            'content_chars': row[8],
            'superseded_by_success': bool(row[9]),
            'filename': row[10],
        })

    return results


def get_stranded_merge_summary(cursor, website_ids=None):
    """Find recently-processed crawl_results whose crawl_events never merged.

    A row qualifies when the crawl_result is 'processed' but still has at least
    one crawl_event with no event_sources link and a present/future occurrence —
    i.e. extraction succeeded but the merge tail never ran for it (interrupted
    run or lost lock race). These are exactly the rows the next merge pass picks
    up; this just makes them visible (and lets --merge-only report its scope).

    A site's latest crawl_result that is linked but has no `merged_at` is
    reported with 0 unmerged events: its merge stopped before archival, which
    the next merge resumes (merger._interrupted_archival_results), or it holds a
    source pending identity review.

    Two deliberate scope bounds keep by-design skips out of the report:
    - last 7 days only (older unmerged residue would already have been retried
      by the nightly merges — it isn't "stranded", it's declined);
    - the occurrence window mirrors the merger's valid-occurrence filter
      (start within FUTURE_WINDOW_DAYS and start/end not entirely past) — CEs
      whose dates are all beyond the window are deferred by design and merge
      on their own once the dates approach.

    Returns a list of (crawl_result_id, website_id, website_name, processed_at,
    unmerged_event_count) tuples.
    """
    query = """
        SELECT cr.id, cr.website_id, w.name, cr.processed_at,
               COUNT(DISTINCT CASE WHEN es.id IS NULL AND EXISTS (
                   SELECT 1 FROM crawl_event_occurrences ceo
                   WHERE ceo.crawl_event_id = ce.id
                     AND ceo.start_date <= DATE_ADD(CURDATE(), INTERVAL %s DAY)
                     AND (ceo.start_date >= CURDATE()
                          OR (ceo.end_date IS NOT NULL AND ceo.end_date >= CURDATE()))
               ) THEN ce.id END) AS unmerged
        FROM crawl_results cr
        JOIN websites w ON cr.website_id = w.id
        JOIN crawl_events ce ON ce.crawl_result_id = cr.id
        LEFT JOIN event_sources es ON es.crawl_event_id = ce.id
        WHERE cr.status = 'processed'
          AND cr.processed_at >= DATE_SUB(NOW(), INTERVAL 7 DAY)
    """
    params = [FUTURE_WINDOW_DAYS]
    if website_ids:
        placeholders = ','.join(['%s'] * len(website_ids))
        query += f" AND cr.website_id IN ({placeholders})"
        params.extend(website_ids)
    query += """
        GROUP BY cr.id, cr.website_id, w.name, cr.processed_at
        HAVING unmerged > 0
            OR (MAX(cr.merged_at) IS NULL AND COUNT(es.id) > 0
                AND cr.id = (SELECT MAX(cr2.id) FROM crawl_results cr2
                             WHERE cr2.website_id = cr.website_id
                               AND cr2.status IN ('processed', 'extracted')))
        ORDER BY cr.processed_at"""
    cursor.execute(query, params)
    return cursor.fetchall()


# Relative-drop detector defaults. Tuned on a 90-day backtest (37,814 processed
# crawls, 91 runs) — see get_coverage_drop_report for the numbers.
COVERAGE_DROP_MAX_RATIO = 0.5
COVERAGE_DROP_MIN_ABSOLUTE = 15
COVERAGE_DROP_REPORT_LIMIT = 15


def get_coverage_drop_report(cursor, crawl_run_id=None, since_days=1,
                             max_ratio=COVERAGE_DROP_MAX_RATIO,
                             min_absolute_drop=COVERAGE_DROP_MIN_ABSOLUTE):
    """Find websites whose event_count collapsed against their previous crawl.

    A partial crawl that still returns HTTP 200 stores as `status='processed'`
    and nothing else notices. The motivating case (2026-08-24, w3 NYPL): the
    FIRST of nine URLs came back with 940 chars instead of ~1.1 MB — a
    cold-start/hydration race on the first request of the run — so the site
    stored 179 events instead of ~950 and looked perfectly healthy. Only the
    14-day detail-crawl grace kept ~770 events off the archival pile. Same shape
    as a Cloudflare challenge stored as a successful 0-event crawl, and as the
    Gemini outage that wrote 0-event crawls across 30 sites on 2026-06-14.

    The cheap general guard is a *relative* drop: compare each crawl against the
    previous processed crawl of the same website.

    THRESHOLD PROVENANCE — backtested over 90 days (37,814 processed crawls,
    91 runs) with "did the count recover on any of the next 3 crawls?" as the
    ground-truth proxy for a transient failure:

        rule                                hits   transient  sustained  precision
        ratio<0.3, prev>20  (task sketch)    177     130         36        78%
        ratio<0.5, prev>20                   263     188         58        76%
        ratio<0.5, drop>=15  (SHIPPED)       287     213         58        79%

    Precision is essentially flat across every threshold tried (73-81%), so
    tightening the ratio buys no accuracy — it only loses recall. The shipped
    rule therefore takes the *widest* net that stays quiet: median 2 lines per
    run, ~5 at the 90th percentile, and 63 on the day of the Gemini outage
    (which is the correct response to that day). `min_absolute_drop` — not the
    `prev.event_count > 20` floor of the sketch — is what suppresses small-site
    jitter, and it does so without blinding the check to a 20-event site that
    goes to zero.

    NOT a gate. Roughly a fifth of the hits are legitimate: seasons ending,
    calendars clearing ("CONCLUDED ON AUG. 21"). This reports; it never fails
    closed. Callers print it, they do not act on it.

    `crawled_content` length is returned as a triage hint rather than used as a
    filter — the backtest showed it is a bad *gate* (most transient drops are
    extraction-side, where content length is unchanged, so ANDing it in dropped
    more true positives than false ones) but an excellent *annotator*: a
    collapsed content size next to the drop means a partial crawl, while a
    full-size page with fewer events means the calendar really did empty.

    SURFACE-AWARE BASELINE. A website can be crawled by two different surfaces
    that produce different content shapes and therefore incomparable counts:
    the ordinary site crawl (one row per run, filename = safe website name,
    crawler.create_safe_filename) and the out-of-band Instagram mirror ingest
    (`picnob_<handle>_<ts>.md`, scripts/picnob_to_pipeline.py). instagram.com
    URLs are CrawlMode.SKIP, so a mixed website's site crawl never contains the
    IG posts and its picnob row never contains the calendar. Comparing across
    the two printed a bogus collapse — w4545 Textile Arts Center on 2026-09-09,
    "40 -> 6 events", where the 40 was the class calendar and the 6 was that
    week's IG posts. `crawl_results` has no website_url_id/source column, so
    the filename prefix is the only available partition key; the *prefix*, not
    the whole filename, because every picnob row is uniquely timestamped and
    keying on the full name would blind the check to every IG-sourced website
    (and lose the baseline on a rename).

    Args:
        cursor: Database cursor
        crawl_run_id: Restrict to one crawl run (what main.py passes). When
            None, falls back to crawls within the last `since_days` days.
        since_days: Lookback window when crawl_run_id is None.
        max_ratio: Flag when now < prev * max_ratio.
        min_absolute_drop: Flag only when at least this many events were lost.

    Returns:
        List of (website_id, website_name, now_count, prev_count, now_chars,
        prev_chars, crawl_result_id, prev_crawl_result_id) tuples, biggest
        absolute loss first.
    """
    scope = ("cr.crawl_run_id = %s" if crawl_run_id is not None
             else f"cr.crawled_at >= DATE_SUB(NOW(), INTERVAL {int(since_days)} DAY)")
    query = f"""
        SELECT cr.website_id, w.name, cr.event_count, prev.event_count,
               LENGTH(cr.crawled_content), LENGTH(prev.crawled_content),
               cr.id, prev.id
        FROM crawl_results cr
        JOIN websites w ON w.id = cr.website_id
        JOIN crawl_results prev
          ON prev.website_id = cr.website_id
         AND prev.id = (
             SELECT MAX(p2.id) FROM crawl_results p2
             WHERE p2.website_id = cr.website_id
               AND p2.id < cr.id
               AND p2.status = 'processed'
               AND {_picnob_surface_sql('p2')} = {_picnob_surface_sql('cr')}
         )
        WHERE cr.status = 'processed'
          AND {scope}
          AND prev.event_count > 0
          AND cr.event_count < prev.event_count * %s
          AND prev.event_count - cr.event_count >= %s
        ORDER BY (prev.event_count - cr.event_count) DESC
    """
    params = ([crawl_run_id] if crawl_run_id is not None else []) + \
             [max_ratio, min_absolute_drop]
    cursor.execute(query, tuple(params))
    return cursor.fetchall()


def format_coverage_drop_report(rows, limit=COVERAGE_DROP_REPORT_LIMIT):
    """Render get_coverage_drop_report rows as run-summary lines.

    Mirrors the merger's "⚠️  WARNING: N upcoming event(s) archived" style: a
    warning header, indented detail lines, truncated tail. Returns [] when there
    is nothing to say so callers can print unconditionally.
    """
    if not rows:
        return []

    def _pct(now, prev):
        if not prev:
            return "n/a"
        return f"{(now - prev) * 100.0 / prev:+.0f}%"

    lines = [f"  ⚠️  WARNING: {len(rows)} website(s) lost most of their events "
             f"vs. the previous crawl (possible partial crawl):"]
    for wid, name, now_c, prev_c, now_len, prev_len, _cr_id, _prev_id in rows[:limit]:
        now_len = now_len or 0
        prev_len = prev_len or 0
        lines.append(
            f"        - w{wid} {name}: {prev_c} → {now_c} events "
            f"({_pct(now_c, prev_c)}), content {prev_len:,} → {now_len:,} chars "
            f"({_pct(now_len, prev_len)})")
    if len(rows) > limit:
        lines.append(f"        ... and {len(rows) - limit} more")
    lines.append("      Content collapsed too → partial crawl. Content unchanged → "
                 "extraction issue or a season that genuinely ended.")
    return lines


def get_crawled_content(cursor, crawl_result_id):
    """Get crawled content for a crawl result."""
    cursor.execute(
        "SELECT crawled_content FROM crawl_results WHERE id = %s",
        (crawl_result_id,)
    )
    result = cursor.fetchone()
    return result[0] if result else None


def get_existing_upcoming_events(cursor, website_id):
    """
    Get existing upcoming events from a website for inclusion in extraction prompt.

    Returns active (non-archived) events with occurrences from today onwards,
    formatted as JSON-compatible dicts.
    """
    cursor.execute("""
        SELECT
            e.id, e.name, e.description,
            l.name as location, e.sublocation,
            GROUP_CONCAT(
                DISTINCT JSON_OBJECT(
                    'start_date', eo.start_date,
                    'start_time', eo.start_time,
                    'end_date', eo.end_date,
                    'end_time', eo.end_time
                )
                ORDER BY eo.start_date
            ) as occurrences_json,
            GROUP_CONCAT(DISTINCT eu.url ORDER BY eu.sort_order) as urls,
            GROUP_CONCAT(DISTINCT t.name ORDER BY t.name) as tags,
            e.emoji
        FROM events e
        LEFT JOIN locations l ON e.location_id = l.id
        LEFT JOIN event_occurrences eo ON e.id = eo.event_id
        LEFT JOIN event_urls eu ON e.id = eu.event_id
        LEFT JOIN event_tags et ON e.id = et.event_id
        LEFT JOIN tags t ON et.tag_id = t.id
        WHERE e.website_id = %s
          AND e.archived = FALSE
          AND eo.start_date >= CURDATE()
        GROUP BY e.id, e.name, e.description, l.name, e.sublocation, e.emoji
        ORDER BY MIN(eo.start_date)
    """, (website_id,))

    events = []
    for row in cursor.fetchall():
        event = {
            'id': row[0],
            'name': row[1],
            'description': row[2],
            'location': row[3],
            'sublocation': row[4],
            'occurrences': json.loads(f"[{row[5]}]") if row[5] else [],
            'urls': row[6].split(',') if row[6] else [],
            'hashtags': row[7].split(',') if row[7] else [],
            'emoji': row[8]
        }
        events.append(event)

    return events


# Source-horizon outlier trimming (see source_horizon / build_archival_temps).
# A crawl's horizon is the last date it genuinely COVERS, not the furthest date
# any extracted occurrence happens to name. BCCLS Libraries (w3530) fetches a
# 14-day LibCal window, but reviewers correctly kept a handful of Nov/Dec dates
# spelled out in listing prose; MAX(start_date) then put the horizon at +71d and
# 32 monthly programs whose next date fell just past the real window were
# archived as "absent" on 2026-10-04 (23 verified live). The trim fires only on
# a CLIFF: a small tail of occurrences (<= TAIL_MAX_FRAC of everything on/after
# the crawl date) that is far sparser than the week leading up to the cut.
# Calibrated on every enabled site's latest crawl (2026-10-05): far-listing
# sites with a natural taper or steady density (BAM, Carnegie Hall, City
# Winery, Lincoln Center Theater/Presents, Jazz at LC, RA) keep their MAX
# horizon; window-plus-outliers shapes (BCCLS, Yonkers/Great Neck/Monmouth
# libraries, NY Cares, Film at LC) are cut back to the window's edge.
# Trimming only ever shrinks the horizon, i.e. it can delay an archival, never
# cause one.
HORIZON_TRIM_MIN_OCCURRENCES = 20
HORIZON_TRIM_TAIL_MAX_FRAC = 0.05
HORIZON_TRIM_DENSITY_RATIO = 0.1
HORIZON_TRIM_LOCAL_WINDOW_DAYS = 7


def _as_date(value):
    """datetime/date/'YYYY-MM-DD...' string -> date (None passes through)."""
    from datetime import date as _date
    if value is None or type(value) is _date:
        return value
    if isinstance(value, _date):  # datetime is a date subclass
        return value.date()
    return _date.fromisoformat(str(value)[:10])


def source_horizon(crawl_date, date_counts):
    """Return the last start date a crawl genuinely covers, or None if it has none.

    `date_counts` is an iterable of (start_date, count) — count = distinct crawl
    events with an occurrence starting that day. Without a crawl date or with too
    few occurrences on/after it to judge density, this is the plain MAX(start).
    Otherwise it is the EARLIEST cut date d such that the occurrences after d are
    both a small share of the total (<= HORIZON_TRIM_TAIL_MAX_FRAC) and spread
    at <= HORIZON_TRIM_DENSITY_RATIO of the per-day density over the
    HORIZON_TRIM_LOCAL_WINDOW_DAYS ending at d. If no cut qualifies, MAX(start).
    """
    items = sorted((_as_date(d), c) for d, c in date_counts
                   if d is not None and c and c > 0)
    if not items:
        return None
    raw_max = items[-1][0]
    crawl_date = _as_date(crawl_date)
    if crawl_date is None:
        return raw_max
    future = [(d, c) for d, c in items if d >= crawl_date]
    total = sum(c for _, c in future)
    if total < HORIZON_TRIM_MIN_OCCURRENCES:
        return raw_max
    last = future[-1][0]
    window = HORIZON_TRIM_LOCAL_WINDOW_DAYS
    cum = 0
    for i, (d, c) in enumerate(future[:-1]):
        cum += c
        tail = total - cum
        if tail > HORIZON_TRIM_TAIL_MAX_FRAC * total:
            continue
        local = sum(cc for dd, cc in future[:i + 1] if (d - dd).days < window)
        local_density = local / min(window, (d - crawl_date).days + 1)
        tail_density = tail / (last - d).days
        if tail_density <= HORIZON_TRIM_DENSITY_RATIO * local_density:
            return d
    return raw_max


def _trim_source_horizons(cursor):
    """Replace _ws_crawl_state.last_start with source_horizon() of the same crawl.

    One row per (website, surface): each surface's latest attempt is trimmed on
    its own occurrences, never on the other surface's.

    The CREATE above seeds last_start with MAX(start_date); this narrows it for
    crawls whose far dates are a sparse outlier tail. Only ever lowers it.
    The crawl date is DATE(processed_at): the same timestamp the rest of the
    archival snapshot keys on, and always set for the finished crawls whose
    horizon matters (an unfinished latest attempt blocks archival on its own).
    """
    cursor.execute("""
        SELECT cr.website_id, cs.picnob,
               DATE(cr.processed_at) AS crawl_date,
               co.start_date, COUNT(DISTINCT ce.id)
        FROM crawl_results cr
        JOIN _ws_crawl_state cs ON cs.crawl_result_id = cr.id
        JOIN crawl_events ce ON ce.crawl_result_id = cr.id
        JOIN crawl_event_occurrences co ON co.crawl_event_id = ce.id
        WHERE cs.last_start IS NOT NULL
        GROUP BY cr.website_id, cs.picnob, crawl_date, co.start_date
    """)
    by_surface = {}
    for row in cursor.fetchall():
        if isinstance(row, dict):
            row = tuple(row.values())
        website_id, picnob, crawl_date, start_date, count = row
        surface = by_surface.setdefault((website_id, picnob), [crawl_date, []])
        surface[1].append((start_date, count))
    updates = []
    for (website_id, picnob), (crawl_date, date_counts) in by_surface.items():
        horizon = source_horizon(crawl_date, date_counts)
        starts = [_as_date(d) for d, _ in date_counts if d is not None]
        if horizon is not None and starts and horizon < max(starts):
            updates.append((horizon, website_id, picnob))
    for horizon, website_id, picnob in updates:
        cursor.execute(
            "UPDATE _ws_crawl_state SET last_start = %s "
            "WHERE website_id = %s AND picnob = %s",
            (horizon.isoformat(), website_id, picnob))
    return updates


def build_archival_temps(cursor):
    """Precompute shared crawl state and occurrence sets, ONCE per run.

    `archive_outdated_events` is called once per crawled website (hundreds per run).
    Two of its subqueries are identical across every website and, evaluated inline,
    dominate the cost: the per-website "latest processed crawl" (a nested
    MAX(processed_at) that full-scans crawl_results) and the "has a current/future
    occurrence" check (a full scan of event_occurrences). Materializing both into
    small indexed TEMPORARY tables once turns each per-website query from a ~35s
    scan into a ~1s indexed lookup (measured: 47min → ~5min for a full run).

    Also snapshot each enabled website's latest attempt and source date horizon,
    plus the sources whose rotating listings cannot establish disappearance.

    Correctness: these are exact equivalents of the inline subqueries they replace,
    and they are stable for the duration of Step 6 — the merge tail holds the
    advisory write lock and no crawls are added during archival, so a snapshot taken
    once is identical to re-deriving it per website. CURDATE() is likewise constant
    within a run.

    DISABLED websites are excluded from _ws_latest. `_ws_latest` exists to answer
    "is this event still listed by the crawl that most recently spoke for its
    source website?" — a question only an ENABLED website can keep answering. A
    disabled website is never crawled again, so its final crawl freezes as
    `latest` forever and the archival query's "no source website's latest crawl
    still references this event" condition can never be satisfied again: every
    event that website ever sourced becomes permanently unarchivable (measured:
    431 non-archived events across 25 disabled websites). Dropping disabled
    websites here changes nothing for enabled ones — their rows are identical —
    and only affects events that have a disabled website among their sources.
    The JOIN also drops crawl_results whose website row no longer exists, which
    is the same "no live website speaks for this" case.

    Events left with NO enabled source website at all are not reachable from this
    per-website pass (see archive_dead_source_events).

    SURFACE PARTITION. _ws_latest and _ws_crawl_state are keyed by (website,
    surface), where surface = _picnob_surface_sql: a Picnob Instagram ingest or
    the ordinary site crawl. A mixed website (w6019 No Booze Babes: IG base_url
    plus a Luma API row; w4545 Textile Arts Center: IG plus a class calendar) is
    crawled by both, and neither surface can see the other's content. Keyed per
    website, whichever surface finished last decided "still listed", the finished
    state and the source horizon for events only the OTHER surface ever carried,
    so a Luma crawl that never lists IG posts could archive an IG-sourced event,
    and a fresh Picnob bundle could pin or release a calendar event. archive_where
    joins each source crawl to the state of ITS OWN surface. A website crawled by
    one surface has one row, identical to the old per-website row.
    """
    cursor.execute("DROP TEMPORARY TABLE IF EXISTS _ws_latest")
    cursor.execute(f"""
        CREATE TEMPORARY TABLE _ws_latest (
            website_id INT UNSIGNED, picnob TINYINT, latest DATETIME(6),
            PRIMARY KEY (website_id, picnob))
        SELECT cr.website_id, {_picnob_surface_sql('cr')} AS picnob,
               MAX(cr.processed_at) AS latest
        FROM crawl_results cr
        JOIN websites w ON w.id = cr.website_id
        WHERE cr.status IN ('processed', 'extracted')
          AND cr.processed_at IS NOT NULL
          AND cr.website_id IS NOT NULL
          AND (w.disabled = FALSE OR w.disabled IS NULL)
        GROUP BY cr.website_id, picnob
    """)
    cursor.execute("DROP TEMPORARY TABLE IF EXISTS _evt_future")
    cursor.execute("""
        CREATE TEMPORARY TABLE _evt_future (event_id INT UNSIGNED PRIMARY KEY)
        SELECT DISTINCT event_id
        FROM event_occurrences
        WHERE start_date >= CURDATE()
           OR (end_date IS NOT NULL AND end_date >= CURDATE())
    """)
    # Negative evidence must come from a finished latest attempt, not an older
    # successful crawl hidden behind a new failed/pending/partial attempt.
    # Bound it by source occurrence STARTS, not canonical dates (which can
    # contain stale unions) or long exhibition ends. NULL last_start preserves
    # the existing complete-empty-calendar behavior; a known short horizon
    # cannot speak for an event whose next occurrence is beyond that horizon.
    cursor.execute("DROP TEMPORARY TABLE IF EXISTS _ws_crawl_state")
    cursor.execute(f"""
        CREATE TEMPORARY TABLE _ws_crawl_state (
            website_id INT UNSIGNED, picnob TINYINT, crawl_result_id INT UNSIGNED,
            status VARCHAR(16), processed_at DATETIME(6), last_start DATE,
            PRIMARY KEY (website_id, picnob))
        SELECT cr.website_id, latest.picnob, cr.id AS crawl_result_id,
               cr.status, cr.processed_at,
               MAX(co.start_date) AS last_start
        FROM crawl_results cr
        JOIN (SELECT website_id, {_picnob_surface_sql('crl')} AS picnob,
                     MAX(id) AS id
              FROM crawl_results crl
              WHERE website_id IS NOT NULL
              GROUP BY website_id, picnob) latest
          ON latest.id = cr.id
        JOIN websites w ON w.id = cr.website_id
        LEFT JOIN crawl_events ce ON ce.crawl_result_id = cr.id
        LEFT JOIN crawl_event_occurrences co ON co.crawl_event_id = ce.id
        WHERE w.disabled = FALSE OR w.disabled IS NULL
        GROUP BY cr.website_id, latest.picnob, cr.id, cr.status, cr.processed_at
    """)
    # MAX(start_date) lets a few far-dated outliers (dates spelled out in listing
    # prose) stretch a 14-day fetch window to months; cut those sparse tails so
    # the horizon is what the crawl actually covered. See source_horizon.
    _trim_source_horizons(cursor)
    # Websites whose absence-from-a-crawl carries NO evidence that an event ended.
    #
    # Two populations qualify. First, websites whose ONLY crawl source is
    # Instagram — the picnob-sourced venues.
    # A website that also carries a real calendar URL is deliberately excluded:
    # that URL yields a genuine "no longer listed" signal for what IT lists, so
    # normal archival applies to its site-crawl sources. Its Picnob sources carry
    # no such signal; archive_where treats any picnob_ source as no-evidence by
    # surface, independently of this website-level table (BL24).
    #
    # The crawl source is `website_urls` when the site has any rows there, and
    # `websites.base_url` when it has none. The base_url fallback is NOT cosmetic:
    # picnob resolves a handle to its website by base_url alone
    # (`picnob_to_pipeline.py`: WHERE base_url IN (.../handle/, .../handle)), so
    # an IG website never needs a website_urls row to be scraped, and 43 of the
    # 356 IG-only sites have none. Grouping over website_urls alone silently
    # dropped every one of them — a website with zero rows produces no group at
    # all, so it could never appear here. That is exactly how event 193156
    # "Atkinson Beach Club" (w3963 Ke-nee-go-keshek, zero website_urls rows) kept
    # re-archiving on 07-31 / 08-03 / 08-09 while the 313 sites the guard did
    # reach stopped churning entirely.
    #
    # The LEFT JOIN keeps one NULL-url row for a site with no website_urls, so
    # COALESCE falls through to base_url; COUNT(*) = SUM(... LIKE ...) demands
    # every source be Instagram, and a NULL base_url makes the LIKE NULL, which
    # SUM skips — so a site with neither a URL nor a base_url is excluded rather
    # than vacuously exempted.
    #
    # Instagram is not the only source with this shape. `websites.rotating_listing`
    # marks any other crawl target that is a WINDOW onto a larger set rather than a
    # complete listing, so absence from the latest crawl is not evidence either.
    # The first such site is w389 Eventbrite, whose `/d/ny--new-york/events/` browse
    # page is a ranked, rotating slice of a far larger catalogue: on 2026-09-03 it
    # held 73 live events against 1,465 archived, and 18 of the 20 archived-but-still-
    # upcoming events were verified live on Eventbrite itself (HTTP 200 + JSON-LD
    # `eventStatus: EventScheduled` with a matching startDate). Only set this flag
    # for a source whose disappearances have actually been checked and found alive —
    # it is a promise that the crawl cannot see the whole set, not a way to quiet a
    # site that is genuinely dropping events.
    cursor.execute("DROP TEMPORARY TABLE IF EXISTS _ws_no_absence_evidence")
    cursor.execute("""
        CREATE TEMPORARY TABLE _ws_no_absence_evidence (website_id INT UNSIGNED PRIMARY KEY)
        SELECT w.id AS website_id
        FROM websites w
        LEFT JOIN website_urls wu ON wu.website_id = w.id
        GROUP BY w.id
        HAVING COUNT(*) = SUM(COALESCE(wu.url, w.base_url) LIKE '%instagram.com%')
            OR MAX(w.rotating_listing) = 1
    """)


def drop_archival_temps(cursor):
    """Drop the archival helper temp tables built by build_archival_temps."""
    cursor.execute("DROP TEMPORARY TABLE IF EXISTS _ws_latest")
    cursor.execute("DROP TEMPORARY TABLE IF EXISTS _evt_future")
    cursor.execute("DROP TEMPORARY TABLE IF EXISTS _ws_crawl_state")
    cursor.execute("DROP TEMPORARY TABLE IF EXISTS _ws_no_absence_evidence")


def _archive_event_ids(cursor, ids, edit_logger=None):
    """Flip archived=TRUE for the given event ids; returns the rows changed.

    Chunks the IN-list to stay under max_allowed_packet on large candidate sets.
    IDs must be the active candidates selected under the caller's write lock.
    Audit entries share the update transaction; the caller commits both together.
    """
    archived_count = 0
    for start in range(0, len(ids), 1000):
        chunk = ids[start:start + 1000]
        placeholders = ','.join(['%s'] * len(chunk))
        cursor.execute(
            f"UPDATE events SET archived = TRUE WHERE id IN ({placeholders})",
            chunk
        )
        archived_count += cursor.rowcount
        if edit_logger is not None:
            for event_id in chunk:
                # Numeric values serialize to SQL-compatible '0'/'1' for sync.
                edit_logger.log_update('events', event_id, 'archived', 0, 1)
    return archived_count


def _mention_key(text):
    """Lowercase alphanumeric words joined by single spaces, padded for whole-word search."""
    return ' ' + ' '.join(re.findall(r'[0-9a-z]+', (text or '').lower())) + ' '


def archive_outdated_events(cursor, connection, website_id, temps_built=False,
                            edit_logger=None, dry_run=False, absence_content=None):
    """
    Archive events that are no longer found in recent crawls from ANY of their source websites.

    An event is archived only if:
    - For EVERY website that has ever referenced this event (via event_sources),
      the most recent crawl from that website does NOT include this event
    - At least one of those websites has been successfully crawled
    - For events with current/future occurrences, every enabled contributing
      website's latest attempt must be finished, and its known source horizon
      must reach at least one remaining occurrence's start. A complete empty
      calendar has no horizon and retains normal disappearance semantics.
    - Then these three guards must all pass:
      1. 14-day grace period — the event's most recent supporting crawl is older
         than 14 days. Prevents premature archiving on rotating calendars that
         don't always list events far in advance.
      2. Fresh-crawl count — this website has completed >= 2 successful crawls
         since the event was last seen. On frequently-crawled sites the 14-day
         grace already implies many misses, but on monthly/annual-cadence sites
         14 days can pass with a single fresh crawl — one extraction miss would
         archive a live event without this guard.
      3. No recent 'start_too_future' rejection matching the event's name from
         this website. When all of an event's occurrences sit beyond
         FUTURE_WINDOW_DAYS the processor rejects the extraction, so the event
         never gets a fresh event_sources link even though it IS still listed
         on the page — without this guard such events age past the grace period
         and get archived while still published (e.g. Storm King's September
         program each June).

    This ensures events referenced by multiple websites are only archived when
    ALL sources stop listing them, not just one.

    Returns current/upcoming events for the caller's archival warnings (which may
    indicate crawl failures or legitimate event changes).

    Args:
        cursor: Database cursor
        connection: Database connection
        website_id: ID of the website that was just crawled (used to find related events)
        edit_logger: Optional audit logger with the merge and archival-reason context

    Returns:
        (archived_count, upcoming_events), where each warning is
        (event_id, name, occurrence_start). The start is the earliest current or
        future occurrence's actual start; it can be in the past for an ongoing span.

    Note:
        Reads the shared archival temp tables. When called standalone
        (temps_built=False, the default) it builds and drops them itself. In the
        per-website archival loop the caller builds them once via
        build_archival_temps() and passes temps_built=True so the hundreds of
        calls share one snapshot.

        dry_run=True selects the same candidates and returns them as
        (len(candidates), all_candidates) without changing anything, for
        read-only replays.

        absence_content: the stored content of this website's latest crawl
        when that crawl extracted ZERO events (the BL13 empty-latest path).
        A candidate with a current/future date whose name the content still
        prints (whole words, case/punctuation-insensitive) is held: the page
        mentions it, so the empty result is an extraction miss rather than
        absence (Westchester County Historical Society w4793's homepage still
        prints "250th Anniversary History Hunt" while its last two crawls
        extracted nothing). Past-only candidates are unaffected.
    """
    if not temps_built:
        build_archival_temps(cursor)

    # Shared WHERE clause for identifying events to archive.
    # An event qualifies when:
    # 1. It has a source from the website we just crawled
    # 2. No source website's latest crawl still references it
    # 3. At least one source website has been successfully crawled
    # 4. Either has no future dates, or source completeness/coverage and the
    #    future-event guards pass (14-day grace, >=2 fresh crawls since last
    #    seen, no too-future rejection, meaningful listing absence)
    # Takes the website_id parameter FOUR times (in order).
    archive_where = f"""
        e.archived = FALSE
          AND EXISTS (
              SELECT 1
              FROM event_sources es
              JOIN crawl_events ce ON es.crawl_event_id = ce.id
              JOIN crawl_results cr ON ce.crawl_result_id = cr.id
              WHERE es.event_id = e.id
                AND cr.website_id = %s
          )
          AND NOT EXISTS (
              -- No source website's LATEST crawl still references this event.
              -- _ws_latest (built once per run) holds MAX(processed_at) per website
              -- over status IN ('processed','extracted') AND processed_at IS NOT NULL
              -- — the exact value the inline correlated MAX used to compute per row.
              SELECT 1
              FROM event_sources es
              JOIN crawl_events ce ON es.crawl_event_id = ce.id
              JOIN crawl_results cr ON ce.crawl_result_id = cr.id
              -- Keyed per surface (see build_archival_temps): a source crawl
              -- is compared only with the latest crawl of its own surface.
              JOIN _ws_latest wl ON wl.website_id = cr.website_id
                                AND wl.picnob = {_picnob_surface_sql('cr')}
              WHERE es.event_id = e.id
                AND cr.processed_at = wl.latest
          )
          AND EXISTS (
              SELECT 1
              FROM event_sources es
              JOIN crawl_events ce ON es.crawl_event_id = ce.id
              JOIN crawl_results cr ON ce.crawl_result_id = cr.id
              WHERE es.event_id = e.id
                AND cr.status IN ('processed', 'extracted')
                AND cr.processed_at IS NOT NULL
          )
          AND (
              -- No current/future occurrences: archive immediately (past events).
              -- "Current" includes an on-view exhibition whose opening date has
              -- already passed but whose closing date (end_date) is today or later
              -- — matching how the merge-load and existing-event queries define a
              -- live occurrence (start_date OR end_date >= cutoff). Without the
              -- end_date arm, a still-on-view exhibition with a past opening date
              -- falls into this branch and is archived immediately, skipping the
              -- 14-day grace that long-running shows depend on.
              -- _evt_future (built once per run) = event_ids with a current/future
              -- occurrence (start_date >= today OR end_date >= today) — the exact
              -- set the inline event_occurrences NOT EXISTS tested per event.
              NOT EXISTS (
                  SELECT 1 FROM _evt_future f WHERE f.event_id = e.id
              )
              OR
              (
                  -- Has current/future occurrences: only archive after 14-day grace
                  -- period (handles rotating calendars that don't always list far-out events)
                  NOT EXISTS (
                      SELECT 1
                      FROM event_sources es
                      JOIN crawl_events ce ON ce.id = es.crawl_event_id
                      JOIN crawl_results cr ON cr.id = ce.crawl_result_id
                      JOIN _ws_crawl_state cs ON cs.website_id = cr.website_id
                                             AND cs.picnob = {_picnob_surface_sql('cr')}
                      WHERE es.event_id = e.id
                        AND (
                            cs.status NOT IN ('processed', 'extracted')
                            OR cs.processed_at IS NULL
                            OR (cs.last_start IS NOT NULL AND NOT EXISTS (
                                SELECT 1 FROM event_occurrences eo
                                WHERE eo.event_id = e.id
                                  AND (eo.start_date >= CURDATE() OR eo.end_date >= CURDATE())
                                  AND eo.start_date <= cs.last_start
                            ))
                        )
                  )
                  AND
                  NOT EXISTS (
                      SELECT 1
                      FROM event_sources es
                      JOIN crawl_events ce ON es.crawl_event_id = ce.id
                      JOIN crawl_results cr ON ce.crawl_result_id = cr.id
                      WHERE es.event_id = e.id
                        AND cr.processed_at >= DATE_SUB(NOW(), INTERVAL 14 DAY)
                  )
                  -- ... AND this website has had >= 2 successful crawls since the
                  -- event was last seen (a wall-clock grace alone is zero-tolerance
                  -- on monthly-cadence sites: one missed extraction would archive),
                  -- counted on EACH surface of this website that sourced the event:
                  -- two site crawls say nothing about an IG post, nor vice versa.
                  AND NOT EXISTS (
                      SELECT 1
                      FROM (SELECT 0 AS picnob UNION ALL SELECT 1) sf
                      WHERE EXISTS (
                          SELECT 1
                          FROM event_sources es4
                          JOIN crawl_events ce4 ON es4.crawl_event_id = ce4.id
                          JOIN crawl_results cr4 ON ce4.crawl_result_id = cr4.id
                          WHERE es4.event_id = e.id
                            AND cr4.website_id = %s
                            AND {_picnob_surface_sql('cr4')} = sf.picnob
                      )
                      AND (
                          SELECT COUNT(*)
                          FROM crawl_results crn
                          WHERE crn.website_id = %s
                            AND {_picnob_surface_sql('crn')} = sf.picnob
                            AND crn.status IN ('processed', 'extracted')
                            AND crn.processed_at IS NOT NULL
                            AND crn.processed_at > COALESCE((
                                SELECT MAX(cr3.processed_at)
                                FROM event_sources es3
                                JOIN crawl_events ce3 ON es3.crawl_event_id = ce3.id
                                JOIN crawl_results cr3 ON ce3.crawl_result_id = cr3.id
                                WHERE es3.event_id = e.id
                                  AND cr3.processed_at IS NOT NULL
                            ), '1970-01-01')
                      ) < 2
                  )
                  -- ... AND the extractor didn't recently reject this event as
                  -- start_too_future (beyond FUTURE_WINDOW_DAYS = still on the page,
                  -- just too far out to re-link; treat as present, don't archive)
                  AND NOT EXISTS (
                      SELECT 1
                      FROM extraction_rejections er
                      WHERE er.website_id = %s
                        AND er.rejection_type = 'start_too_future'
                        AND er.created_at >= DATE_SUB(NOW(), INTERVAL 14 DAY)
                        AND er.event_name = e.name
                  )
                  -- ... AND the event is not sourced EXCLUSIVELY from feeds whose
                  -- absence carries no evidence (Instagram, plus any website flagged
                  -- `rotating_listing`; see _ws_no_absence_evidence). Instagram is
                  -- judged per source crawl as well as per website: a picnob_ crawl
                  -- of a MIXED website is the same 12-post grid as an IG-only one.
                  -- The guards above share one premise: that absence
                  -- from a source's latest crawl means the source stopped listing
                  -- the event. That premise does not hold for Instagram. A picnob
                  -- bundle is the FIRST PAGE of a handle's grid (12 posts), so an
                  -- announcement scrolls out of view purely because the venue kept
                  -- posting — the event is still on, the post just aged out. The
                  -- guards can't tell the difference and simply delay the wrong
                  -- answer: 191217 "Luna Pink Performance" and 189114 "Tonights
                  -- Special" were archived by this mechanism on 07-31, un-archived
                  -- by triage, then re-archived identically on 08-03 and 08-06 —
                  -- 191217 while its occurrence was TODAY.
                  --
                  -- The same holds for a `rotating_listing` site: Eventbrite's
                  -- city browse page is a ranked slice of a far larger catalogue,
                  -- so an event leaves it for the same reason an IG post scrolls
                  -- out of the 12-post grid — rank, not cancellation.
                  --
                  -- So for an event sourced only from such feeds with a future
                  -- occurrence,
                  -- absence is not evidence: hold it until its last occurrence has
                  -- passed, at which point the NOT EXISTS _evt_future branch above
                  -- archives it immediately on the next merge. An event that ALSO
                  -- has a non-Instagram source is untouched by this — that source's
                  -- silence is real evidence, so it archives on the normal rules.
                  --
                  -- The accepted cost: an IG series that genuinely ENDS lingers
                  -- until its last occurrence passes. That is bounded in practice
                  -- because IG occurrence tails are short — over the 300 live
                  -- IG-only events on 2026-08-09 the median last occurrence was
                  -- +14d, p90 +65d, max +138d, with no open-ended spans. It is
                  -- deliberately NOT bounded by "last confirmed within M days":
                  -- the post aging out of the 12-post window is the whole failure,
                  -- so a recency bound only re-delays the wrong answer, which the
                  -- 14-day grace above already demonstrated it does. Nor by "next
                  -- occurrence within N days", which would drop protection exactly
                  -- for one-offs announced months ahead (the events most certain to
                  -- scroll out of view) while never binding on a weekly series at
                  -- all. The escape hatch for a dead venue is to disable the
                  -- website: archive_dead_source_events carries no IG exemption and
                  -- reaps its events on the normal 14-day grace.
                  --
                  -- The exemption is additionally capped by a 180-day horizon so it
                  -- can never run away: it holds only while the event still has a
                  -- live occurrence inside that window, and past it normal archival
                  -- resumes. A no-op today at every horizon tested (90 / 180 / 365
                  -- each still cover all 300 live IG-only events) and comfortably
                  -- clear of FUTURE_WINDOW_DAYS = 90, the furthest out the processor
                  -- will accept a start date at all — so it cannot bite a
                  -- legitimately extracted event. It exists so a future extraction
                  -- bug synthesizing a multi-year IG span cannot mint a permanently
                  -- unarchivable event.
                  AND (
                      EXISTS (
                          SELECT 1
                          FROM event_sources es
                          JOIN crawl_events ce ON es.crawl_event_id = ce.id
                          JOIN crawl_results cr ON ce.crawl_result_id = cr.id
                          WHERE es.event_id = e.id
                            AND cr.website_id NOT IN (
                                SELECT website_id FROM _ws_no_absence_evidence
                            )
                            AND NOT {_picnob_surface_sql('cr')}
                      )
                      OR NOT EXISTS (
                          SELECT 1
                          FROM event_occurrences eo
                          WHERE eo.event_id = e.id
                            AND eo.start_date <= DATE_ADD(CURDATE(), INTERVAL 180 DAY)
                            AND (eo.start_date >= CURDATE()
                                 OR (eo.end_date IS NOT NULL AND eo.end_date >= CURDATE()))
                      )
                  )
              )
          )
    """
    archive_params = (website_id, website_id, website_id, website_id)

    # Include ongoing spans in warnings, using the same start/end eligibility as
    # _evt_future. Keep their real start rather than inventing an occurrence today.
    cursor.execute(f"""
        SELECT e.id, e.name,
               (SELECT MIN(eo.start_date)
                FROM event_occurrences eo
                WHERE eo.event_id = e.id
                  AND (eo.start_date >= CURDATE()
                       OR eo.end_date >= CURDATE())) as next_occurrence
        FROM events e
        WHERE {archive_where}
    """, archive_params)

    events_to_archive = cursor.fetchall()
    if absence_content is not None:
        page = _mention_key(absence_content)
        held = [row for row in events_to_archive
                if row[2] and _mention_key(row[1]).strip()
                and _mention_key(row[1]) in page]
        for event_id, name, next_occ in held:
            print(f"    Held {event_id} ({name}): the empty latest crawl still prints its name")
        held_ids = {row[0] for row in held}
        events_to_archive = [row for row in events_to_archive if row[0] not in held_ids]
    upcoming_events = [(event_id, name, next_occ) for event_id, name, next_occ in events_to_archive if next_occ]
    if dry_run:
        if not temps_built:
            drop_archival_temps(cursor)
        return len(events_to_archive), list(events_to_archive)

    # Perform the actual archiving by filtering on the id set the SELECT already
    # materialized, instead of re-evaluating the heavy correlated-subquery
    # archive_where a second time. This relies on the candidate set being stable
    # between the SELECT and the UPDATE: they run back-to-back on a single
    # connection with no intervening commit, and the merge tail holds the
    # advisory write_lock during archival (CLAUDE.md forbids concurrent
    # pipelines), so no concurrent writer can flip an event into or out of the
    # archive-qualifying set underneath us.
    try:
        archived_count = _archive_event_ids(
            cursor, [r[0] for r in events_to_archive], edit_logger=edit_logger)
        connection.commit()
    except Exception:
        connection.rollback()
        raise

    if not temps_built:
        drop_archival_temps(cursor)

    return archived_count, upcoming_events


def get_empty_latest_crawl_websites(cursor, website_ids=None):
    """Websites whose latest SITE crawl finished cleanly and listed nothing.

    The merge tail archives per website, and it used to reach a website only
    through the crawl_events this merge linked from its latest crawl. A crawl
    that legitimately lists ZERO events has no crawl_events, so that website
    was never reached and the events only its older crawls carried stayed on
    the map indefinitely (BL13: DUMBO Archway & Plaza w3966's 32 events, five
    AMC houses, Filthy Diamond). `archive_outdated_events` already treats a
    complete empty calendar as absence (NULL source horizon); this finds the
    websites to hand it, so the same guards decide (>= 2 finished site crawls
    since the event was last seen, 14-day grace, start_too_future, IG-only /
    rotating / picnob exemptions, latest attempt finished).

    Only clean empties qualify, because an empty crawl that is really a
    failure is exactly the archival hazard (memory: a Cloudflare challenge
    stored as a successful 0-event crawl). The website's latest site-surface
    attempt (MAX(id), any status) must be:
    - status 'processed' with processed_at set (failed / pending / extracted /
      incomplete captures never qualify; the crawler stores js_code
      FOMO-CRAWL-INCOMPLETE captures, partial multi-URL crawls and unbeaten
      challenges as 'failed', BL29);
    - free of any error_message (a processed row that carries one, e.g. a
      timed-out retry or "Bot challenge ... not cleared", is not clean);
    - holding zero crawl_events;
    and the website must be enabled and still source at least one
    non-archived event (otherwise there is nothing to evaluate; this keeps the
    ~930 empty-latest sites from each costing an archival query per merge).
    The caller additionally screens the stored content
    (`merger._clean_empty_capture`) for challenge, soft-404 and incomplete
    markers before using a row.

    `website_ids` restricts the scope (None = every enabled website). Picnob
    bundles are a different surface and never qualify here.

    Returns [(website_id, crawl_result_id, crawled_content)].
    """
    # Three narrow steps (one combined statement took ~50s; these take ~5s).
    scope = ''
    params = []
    if website_ids is not None:
        ids = sorted({w for w in website_ids if w is not None})
        if not ids:
            return []
        scope = f"AND crl.website_id IN ({','.join(['%s'] * len(ids))})"
        params = ids
    cursor.execute(f"""
        SELECT crl.website_id, MAX(crl.id)
        FROM crawl_results crl
        WHERE crl.website_id IS NOT NULL
          AND NOT {_picnob_surface_sql('crl')}
          {scope}
        GROUP BY crl.website_id
    """, params)
    latest_ids = [row[1] for row in cursor.fetchall()]
    empty = []
    for i in range(0, len(latest_ids), 1000):
        chunk = latest_ids[i:i + 1000]
        cursor.execute(f"""
            SELECT cr.website_id, cr.id
            FROM crawl_results cr
            JOIN websites w ON w.id = cr.website_id
            WHERE cr.id IN ({','.join(['%s'] * len(chunk))})
              AND (w.disabled = FALSE OR w.disabled IS NULL)
              AND cr.status = 'processed'
              AND cr.processed_at IS NOT NULL
              AND COALESCE(cr.error_message, '') = ''
              AND NOT EXISTS (SELECT 1 FROM crawl_events ce0
                              WHERE ce0.crawl_result_id = cr.id)
        """, chunk)
        empty.extend(cursor.fetchall())
    if not empty:
        return []
    result_by_site = dict(empty)
    sites = sorted(result_by_site)
    cursor.execute(f"""
        SELECT DISTINCT crs.website_id
        FROM crawl_results crs
        JOIN crawl_events ces ON ces.crawl_result_id = crs.id
        JOIN event_sources ess ON ess.crawl_event_id = ces.id
        JOIN events e ON e.id = ess.event_id
        WHERE crs.website_id IN ({','.join(['%s'] * len(sites))})
          AND e.archived = FALSE
    """, sites)
    live_sites = sorted(row[0] for row in cursor.fetchall())
    rows = []
    for website_id in live_sites:
        cursor.execute("SELECT crawled_content FROM crawl_results WHERE id = %s",
                       (result_by_site[website_id],))
        found = cursor.fetchone()
        rows.append((website_id, result_by_site[website_id], found[0] if found else None))
    return rows


def archive_dead_source_events(cursor, connection, temps_built=False, edit_logger=None):
    """Archive events whose every source website is disabled ("no live source").

    `archive_outdated_events` is driven by the website that was just crawled: its
    first condition is "this event has a source from website X". An event whose
    only sources are disabled websites therefore never becomes a candidate —
    disabled websites are never crawled, so no loop iteration ever runs for them.
    Excluding disabled websites from _ws_latest (see build_archival_temps) fixes
    the *multi-source* case (an enabled sibling website can now archive the
    event), but an event with no enabled source at all needs this sweep, which is
    keyed on the event rather than on a website.

    Semantics, deliberately conservative:
    - Requires >= 1 event_sources row backed by a successful crawl. Events with
      NO event_sources rows at all are a different population with their own
      rules; see archive_sourceless_events.
    - Keeps the 14-day grace for events with a current/future occurrence, using
      the most recent supporting crawl from ANY source (the same rule as
      archive_outdated_events). A website disabled today therefore keeps its
      upcoming events for two more weeks, which is what makes a temporary
      disable-then-re-enable safe: the merger un-archives on re-match anyway.
    - The other two future-event guards do not apply: the fresh-crawl count is
      defined relative to a website that is still being crawled, and a
      start_too_future rejection can only be recorded by a website that is still
      being extracted. Neither can ever occur for a dead source.

    Returns (archived_count, upcoming_events) like archive_outdated_events.
    An optional edit_logger records transitions in the same transaction.
    """
    if not temps_built:
        build_archival_temps(cursor)

    # Per-event source state, materialised once: how many of an event's source
    # websites are still enabled, whether any crawl actually succeeded, and when
    # it last saw the event. Restricted to non-archived events so this stays a
    # small scan rather than a walk of all event_sources ever written.
    cursor.execute("DROP TEMPORARY TABLE IF EXISTS _evt_src_state")
    cursor.execute("""
        CREATE TEMPORARY TABLE _evt_src_state (
            event_id INT UNSIGNED PRIMARY KEY,
            live_sources INT,
            supported INT,
            last_support DATETIME(6)
        )
        SELECT es.event_id,
               SUM(CASE WHEN (w.disabled = FALSE OR w.disabled IS NULL) THEN 1 ELSE 0 END) AS live_sources,
               SUM(CASE WHEN cr.status IN ('processed', 'extracted')
                         AND cr.processed_at IS NOT NULL THEN 1 ELSE 0 END) AS supported,
               MAX(cr.processed_at) AS last_support
        FROM event_sources es
        JOIN events e ON e.id = es.event_id AND e.archived = FALSE
        JOIN crawl_events ce ON ce.id = es.crawl_event_id
        JOIN crawl_results cr ON cr.id = ce.crawl_result_id
        JOIN websites w ON w.id = cr.website_id
        GROUP BY es.event_id
    """)

    cursor.execute("""
        SELECT e.id, e.name,
               (SELECT MIN(eo.start_date)
                FROM event_occurrences eo
                WHERE eo.event_id = e.id
                  AND (eo.start_date >= CURDATE()
                       OR eo.end_date >= CURDATE())) AS next_occurrence
        FROM events e
        JOIN _evt_src_state s ON s.event_id = e.id
        WHERE e.archived = FALSE
          AND s.live_sources = 0
          AND s.supported > 0
          AND (
              NOT EXISTS (SELECT 1 FROM _evt_future f WHERE f.event_id = e.id)
              OR s.last_support < DATE_SUB(NOW(), INTERVAL 14 DAY)
          )
    """)
    events_to_archive = cursor.fetchall()
    upcoming_events = [(event_id, name, next_occ)
                       for event_id, name, next_occ in events_to_archive if next_occ]

    try:
        archived_count = _archive_event_ids(
            cursor, [row[0] for row in events_to_archive], edit_logger=edit_logger)
        connection.commit()
    except Exception:
        connection.rollback()
        raise

    cursor.execute("DROP TEMPORARY TABLE IF EXISTS _evt_src_state")
    if not temps_built:
        drop_archival_temps(cursor)

    return archived_count, upcoming_events


def archive_sourceless_events(cursor, connection, website_ids=(), temps_built=False,
                              edit_logger=None):
    """Archive visible events that NO crawl speaks for (zero event_sources rows).

    Neither archival pass above can reach them: both start from an event's
    sources. They appear when a `crawl_events` purge cascades away every
    `event_sources` row of an event (CLAUDE.md "Crawler Debugging") or when a
    script writes events without sources. Film-Maker's Co-op E238043 kept an
    invented 2026-11-30 date live after its five bogus crawl_events were purged
    (2026-10-07) until it was archived by hand.

    Measured 2026-10-07: 1,268 non-archived sourceless events. 1,248 are
    `suppressed` dedupe losers whose sources moved to their survivor; the dedupe
    workflow owns those and they are never touched here. Of the 20 visible ones,
    19 had only past dates and 1 had future dates on a never-crawled website.

    Rules, deliberately conservative:
    - Suppressed events are skipped.
    - No current/future occurrence: archive now. Nothing is left to show,
      which is what the per-website pass does for a sourced past event.
    - Current/future occurrences: archive only when `events.website_id` is one
      of `website_ids` (the websites whose latest crawl this merge just linked)
      and that website's own evidence would archive a sourced event: its latest
      site-crawl attempt is finished and its source horizon reaches one of the
      event's remaining starts; it is neither an absence-free feed
      (`_ws_no_absence_evidence`) nor a mixed IG + web site (a sourceless row
      there may be an IG post, which the site crawl can never list, BL24); it
      has >= 2 finished site crawls since the event was CREATED; the event is
      older than the 14-day grace; and no recent start_too_future rejection
      carries its name. A sourceless event has no "last seen", so its creation
      time stands in for it. A website never crawled keeps its sourceless
      events until their dates pass.
    - The merger un-archives an archived event when a later crawl re-matches
      it, so a false archive here lasts one crawl.

    Returns (archived_count, upcoming_events) like archive_outdated_events.
    """
    if not temps_built:
        build_archival_temps(cursor)
    website_ids = sorted({w for w in (website_ids or ()) if w is not None})
    future_branch = "FALSE"
    params = []
    if website_ids:
        placeholders = ','.join(['%s'] * len(website_ids))
        future_branch = f"""(
                  e.website_id IN ({placeholders})
                  AND e.created_at < DATE_SUB(NOW(), INTERVAL 14 DAY)
                  AND EXISTS (
                      SELECT 1 FROM _ws_crawl_state cs
                      WHERE cs.website_id = e.website_id AND cs.picnob = 0
                        AND cs.status IN ('processed', 'extracted')
                        AND cs.processed_at IS NOT NULL
                        AND (cs.last_start IS NULL OR EXISTS (
                            SELECT 1 FROM event_occurrences eo
                            WHERE eo.event_id = e.id
                              AND (eo.start_date >= CURDATE() OR eo.end_date >= CURDATE())
                              AND eo.start_date <= cs.last_start
                        ))
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM _ws_crawl_state cs
                      WHERE cs.website_id = e.website_id AND cs.picnob = 1
                  )
                  AND e.website_id NOT IN (SELECT website_id FROM _ws_no_absence_evidence)
                  AND (
                      SELECT COUNT(*) FROM crawl_results crn
                      WHERE crn.website_id = e.website_id
                        AND NOT {_picnob_surface_sql('crn')}
                        AND crn.status IN ('processed', 'extracted')
                        AND crn.processed_at IS NOT NULL
                        AND crn.processed_at > e.created_at
                  ) >= 2
                  AND NOT EXISTS (
                      SELECT 1 FROM extraction_rejections er
                      WHERE er.website_id = e.website_id
                        AND er.rejection_type = 'start_too_future'
                        AND er.created_at >= DATE_SUB(NOW(), INTERVAL 14 DAY)
                        AND er.event_name = e.name
                  )
              )"""
        params = website_ids

    cursor.execute(f"""
        SELECT e.id, e.name,
               (SELECT MIN(eo.start_date)
                FROM event_occurrences eo
                WHERE eo.event_id = e.id
                  AND (eo.start_date >= CURDATE()
                       OR eo.end_date >= CURDATE())) AS next_occurrence
        FROM events e
        WHERE e.archived = FALSE
          AND COALESCE(e.suppressed, 0) = 0
          AND NOT EXISTS (SELECT 1 FROM event_sources es WHERE es.event_id = e.id)
          AND (
              NOT EXISTS (SELECT 1 FROM _evt_future f WHERE f.event_id = e.id)
              OR {future_branch}
          )
    """, params)
    events_to_archive = cursor.fetchall()
    upcoming_events = [(event_id, name, next_occ)
                       for event_id, name, next_occ in events_to_archive if next_occ]
    try:
        archived_count = _archive_event_ids(
            cursor, [row[0] for row in events_to_archive], edit_logger=edit_logger)
        connection.commit()
    except Exception:
        connection.rollback()
        raise

    if not temps_built:
        drop_archival_temps(cursor)
    return archived_count, upcoming_events


# Superseded source dates (see prune_superseded_dates). The merge only ever
# ADDS occurrences, so a date one source invented outlives the switch to a
# better source: Laugh Tour w1367's homepage synthesized weekly shows through
# Thanksgiving, Christmas and New Year's Day, and the Ticket Tailor feed that
# replaced it never listed them (16 dates removed by hand, 2026-10-07). Same
# grace and fresh-crawl count as event archival; the span floor stops a listing
# that prints only a run's first and last date (BRIC's class cohorts) from
# superseding the sessions between them.
SUPERSEDED_DATE_GRACE_DAYS = 14
SUPERSEDED_DATE_MIN_FRESH_CRAWLS = 2
SUPERSEDED_DATE_MIN_SPAN_DATES = 3


def _as_datetime(value):
    """datetime or 'YYYY-MM-DD HH:MM:SS' string -> datetime (None passes through)."""
    from datetime import datetime as _datetime
    if value is None or isinstance(value, _datetime):
        return value
    return _datetime.fromisoformat(str(value)[:19])


def prune_superseded_dates(cursor, connection, website_ids, temps_built=False,
                           edit_logger=None):
    """Delete future dates whose only support is a website's superseded crawls.

    A future single-day occurrence O of a visible event E is deleted only when:
    - every crawl_event of E that lists O's DATE (any time; a multi-day row
      covering it counts too) comes from ONE website W in `website_ids`, on its
      site-crawl surface. Dates with no crawl support at all (reviewed repairs,
      envelopes) or with support from a second website or from a Picnob bundle
      are kept, and so are W's dates when W carries no absence evidence
      (`_ws_no_absence_evidence`);
    - the newest of those supporting crawl_events is older than
      SUPERSEDED_DATE_GRACE_DAYS;
    - W's latest site-crawl attempt is finished, still lists E, and O lies
      within its source horizon;
    - at least SUPERSEDED_DATE_MIN_FRESH_CRAWLS of W's finished site crawls
      newer than that support (the latest among them) list E with a span that
      BRACKETS O: at least SUPERSEDED_DATE_MIN_SPAN_DATES distinct dates, the
      first on or before O and the last on or after it, and none on O. A
      listing that shows only an event's next date, or a run's first and last,
      therefore never supersedes a detail page's fuller schedule.

    Dates, not times: a listing that prints one start per day ("6:30pm" for
    Merchant's House ghost tours that leave every half hour, 6:30-9pm) would
    otherwise supersede every other real slot. Retimed duplicates on the same
    day are prune_superseded_times' job.

    E always keeps the dates its latest bracketing crawl lists, so this never
    empties an event; whole-event disappearance stays archival's job.
    Returns (deleted_count, [(event_id, name, start_date), ...]).
    """
    from datetime import datetime as _datetime, timedelta as _timedelta, date as _date
    website_ids = sorted({w for w in (website_ids or ()) if w is not None})
    if not website_ids:
        return 0, []
    if not temps_built:
        build_archival_temps(cursor)
    try:
        surface = _picnob_surface_sql('cr')
        placeholders = ','.join(['%s'] * len(website_ids))
        cursor.execute(f"""
            SELECT cs.website_id, cs.crawl_result_id, cs.last_start
            FROM _ws_crawl_state cs
            WHERE cs.picnob = 0
              AND cs.status IN ('processed', 'extracted')
              AND cs.processed_at IS NOT NULL
              AND cs.website_id IN ({placeholders})
              AND cs.website_id NOT IN (SELECT website_id FROM _ws_no_absence_evidence)
        """, website_ids)
        state = {w: (cr_id, _as_date(last)) for w, cr_id, last in cursor.fetchall()}
        if not state:
            return 0, []
        latest_ids = sorted({cr_id for cr_id, _ in state.values()})
        placeholders = ','.join(['%s'] * len(latest_ids))
        cursor.execute(f"""
            SELECT DISTINCT cr.website_id, es.event_id
            FROM crawl_results cr
            JOIN crawl_events ce ON ce.crawl_result_id = cr.id
            JOIN event_sources es ON es.crawl_event_id = ce.id
            JOIN events e ON e.id = es.event_id
            WHERE cr.id IN ({placeholders})
              AND e.archived = FALSE AND COALESCE(e.suppressed, 0) = 0
        """, latest_ids)
        listed = {}  # event_id -> websites whose latest site crawl lists it
        for w, event_id in cursor.fetchall():
            if w in state:
                listed.setdefault(event_id, set()).add(w)
        if not listed:
            return 0, []

        today = _date.today()
        grace_cutoff = _datetime.now() - _timedelta(days=SUPERSEDED_DATE_GRACE_DAYS)
        event_ids = sorted(listed)
        occurrences, sources, names = [], {}, {}
        for start in range(0, len(event_ids), 1000):
            chunk = event_ids[start:start + 1000]
            ph = ','.join(['%s'] * len(chunk))
            cursor.execute(f"""
                SELECT eo.id, eo.event_id, eo.start_date, e.name
                FROM event_occurrences eo
                JOIN events e ON e.id = eo.event_id
                WHERE eo.event_id IN ({ph})
                  AND eo.start_date >= CURDATE()
                  AND (eo.end_date IS NULL OR eo.end_date = eo.start_date)
            """, chunk)
            for occ_id, event_id, start_date, name in cursor.fetchall():
                occurrences.append((occ_id, event_id, _as_date(start_date)))
                names[event_id] = name
            cursor.execute(f"""
                SELECT es.event_id, ce.id, ce.created_at, cr.id, cr.website_id,
                       {surface}, cr.status, cr.processed_at
                FROM event_sources es
                JOIN crawl_events ce ON ce.id = es.crawl_event_id
                JOIN crawl_results cr ON cr.id = ce.crawl_result_id
                WHERE es.event_id IN ({ph})
            """, chunk)
            for event_id, ce_id, created, cr_id, w, picnob, status, processed in cursor.fetchall():
                sources.setdefault(event_id, []).append(
                    (ce_id, _as_datetime(created), cr_id, w, bool(picnob),
                     status in ('processed', 'extracted') and processed is not None))
        ce_ids = sorted({s[0] for rows in sources.values() for s in rows})
        ce_dates = {}  # crawl_event_id -> [(start, end)]
        for start in range(0, len(ce_ids), 5000):
            chunk = ce_ids[start:start + 5000]
            ph = ','.join(['%s'] * len(chunk))
            cursor.execute(
                f"SELECT crawl_event_id, start_date, end_date FROM crawl_event_occurrences "
                f"WHERE crawl_event_id IN ({ph})", chunk)
            for ce_id, sd, ed in cursor.fetchall():
                if sd is not None:
                    ce_dates.setdefault(ce_id, []).append((_as_date(sd), _as_date(ed)))

        def supports(ce_id, day):
            return any(sd == day or (ed and sd < day <= ed)
                       for sd, ed in ce_dates.get(ce_id, ()))

        def brackets(ce_id, day):
            starts = {sd for sd, _ in ce_dates.get(ce_id, ())}
            return (len(starts) >= SUPERSEDED_DATE_MIN_SPAN_DATES
                    and min(starts) <= day <= max(starts))

        doomed = []
        for occ_id, event_id, day in occurrences:
            rows = sources.get(event_id, [])
            support = [s for s in rows if supports(s[0], day)]
            if not support or any(s[4] for s in support):
                continue
            websites = {s[3] for s in support}
            if len(websites) != 1:
                continue
            (w,) = websites
            if w not in listed.get(event_id, ()):
                continue
            latest_cr, horizon = state[w]
            if horizon is not None and day > horizon:
                continue
            created = [s[1] for s in support if s[1] is not None]
            if not created or max(created) >= grace_cutoff:
                continue
            newest_support = max(created)
            fresh = {s[2] for s in rows
                     if s[3] == w and not s[4] and s[5] and s[1] is not None
                     and s[1] > newest_support and brackets(s[0], day)}
            if latest_cr in fresh and len(fresh) >= SUPERSEDED_DATE_MIN_FRESH_CRAWLS:
                doomed.append((occ_id, event_id, day))

        if not doomed:
            return 0, []
        try:
            for start in range(0, len(doomed), 1000):
                chunk = doomed[start:start + 1000]
                if edit_logger is not None:
                    ph = ','.join(['%s'] * len(chunk))
                    cursor.execute(
                        f"SELECT id, event_id, start_date, start_time, end_date, end_time "
                        f"FROM event_occurrences WHERE id IN ({ph})", [d[0] for d in chunk])
                    for occ_id, event_id, sd, st, ed, et in cursor.fetchall():
                        edit_logger.log_delete('event_occurrences', occ_id, {
                            'event_id': event_id, 'start_date': str(sd), 'start_time': st,
                            'end_date': str(ed) if ed else None, 'end_time': et})
                ph = ','.join(['%s'] * len(chunk))
                cursor.execute(f"DELETE FROM event_occurrences WHERE id IN ({ph})",
                               [d[0] for d in chunk])
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        return len(doomed), [(event_id, names.get(event_id), day)
                             for _, event_id, day in doomed]
    finally:
        if not temps_built:
            drop_archival_temps(cursor)


# Superseded same-day TIMES (see prune_superseded_times). The merge adds a
# re-timed slot beside the old one: Snug Harbor's Compost Processing Workday
# read 2pm, then 12:30pm, then 1pm, then 10am for the same Nov 15 session and
# kept all four. Same grace and fresh-crawl count as superseded dates.
_CANONICAL_TIME = re.compile(r'(1[0-2]|[1-9])(:[0-5]\d)?(am|pm)')


def _time_key(value):
    """Occurrence start_time -> canonical key ('7pm', '6:30pm'), '' when untimed,
    None when the string does not parse (the day is then left alone)."""
    key = standardize_time(value or '')
    if key == '':
        return ''
    return key if _CANONICAL_TIME.fullmatch(key) else None


def prune_superseded_times(cursor, connection, website_ids, temps_built=False,
                           edit_logger=None, dry_run=False):
    """Delete a future same-day slot whose time the same website has since replaced.

    For a visible event E and a future day D on which E carries single-day
    occurrences at two or more distinct start times, the slot at time T1 is
    deleted only when:
    - E has never been listed with more than one start time on any day: no
      crawl (any website, any date, past included) gave E two distinct times on
      one day. Multi-slot events are left alone, because a listing that prints
      one representative start per day (Merchant's House ghost tours, "every
      half hour, 6:30 to 9pm", shown as 6:30pm) is not evidence the other
      slots are gone;
    - every crawl_event listing E on D at T1 comes from ONE website W in
      `website_ids`, on its site-crawl surface, and W carries absence evidence.
      Times with no crawl support (reviewed repairs), second-website or Picnob
      support are kept;
    - the newest T1 support is older than SUPERSEDED_DATE_GRACE_DAYS;
    - W's latest site crawl is finished and lists E on D at exactly one other
      time T2, and at least SUPERSEDED_DATE_MIN_FRESH_CRAWLS of W's finished
      site crawls newer than the T1 support (the latest among them) list E on D
      at T2 and nothing else;
    - every occurrence row on D is a timed single-day row with a parseable
      time, and no crawl ever gave E a multi-day row covering D.

    T2 itself is never deleted, so D always keeps the slot the latest crawl
    lists. `dry_run` reports without deleting (read-only replays).
    Returns (deleted_count, [(event_id, name, start_date, start_time), ...]).
    """
    from datetime import datetime as _datetime, timedelta as _timedelta
    website_ids = sorted({w for w in (website_ids or ()) if w is not None})
    if not website_ids:
        return 0, []
    if not temps_built:
        build_archival_temps(cursor)
    try:
        surface = _picnob_surface_sql('cr')
        placeholders = ','.join(['%s'] * len(website_ids))
        cursor.execute(f"""
            SELECT cs.website_id, cs.crawl_result_id
            FROM _ws_crawl_state cs
            WHERE cs.picnob = 0
              AND cs.status IN ('processed', 'extracted')
              AND cs.processed_at IS NOT NULL
              AND cs.website_id IN ({placeholders})
              AND cs.website_id NOT IN (SELECT website_id FROM _ws_no_absence_evidence)
        """, website_ids)
        state = {w: cr_id for w, cr_id in cursor.fetchall()}
        if not state:
            return 0, []
        latest_ids = sorted(set(state.values()))
        placeholders = ','.join(['%s'] * len(latest_ids))
        cursor.execute(f"""
            SELECT DISTINCT cr.website_id, es.event_id
            FROM crawl_results cr
            JOIN crawl_events ce ON ce.crawl_result_id = cr.id
            JOIN event_sources es ON es.crawl_event_id = ce.id
            JOIN events e ON e.id = es.event_id
            WHERE cr.id IN ({placeholders})
              AND e.archived = FALSE AND COALESCE(e.suppressed, 0) = 0
        """, latest_ids)
        listed = {}  # event_id -> websites whose latest site crawl lists it
        for w, event_id in cursor.fetchall():
            if w in state:
                listed.setdefault(event_id, set()).add(w)
        if not listed:
            return 0, []

        grace_cutoff = _datetime.now() - _timedelta(days=SUPERSEDED_DATE_GRACE_DAYS)
        event_ids = sorted(listed)
        occurrences, sources, names = {}, {}, {}
        for start in range(0, len(event_ids), 1000):
            chunk = event_ids[start:start + 1000]
            ph = ','.join(['%s'] * len(chunk))
            cursor.execute(f"""
                SELECT eo.id, eo.event_id, eo.start_date, eo.start_time, eo.end_date, e.name
                FROM event_occurrences eo
                JOIN events e ON e.id = eo.event_id
                WHERE eo.event_id IN ({ph})
                  AND (eo.start_date >= CURDATE() OR eo.end_date >= CURDATE())
            """, chunk)
            for occ_id, event_id, sd, st, ed, name in cursor.fetchall():
                occurrences.setdefault(event_id, []).append(
                    (occ_id, _as_date(sd), st, _as_date(ed)))
                names[event_id] = name
            cursor.execute(f"""
                SELECT es.event_id, ce.id, ce.created_at, cr.id, cr.website_id,
                       {surface}, cr.status, cr.processed_at
                FROM event_sources es
                JOIN crawl_events ce ON ce.id = es.crawl_event_id
                JOIN crawl_results cr ON cr.id = ce.crawl_result_id
                WHERE es.event_id IN ({ph})
            """, chunk)
            for event_id, ce_id, created, cr_id, w, picnob, status, processed in cursor.fetchall():
                sources.setdefault(event_id, []).append(
                    (ce_id, _as_datetime(created), cr_id, w, bool(picnob),
                     status in ('processed', 'extracted') and processed is not None))
        ce_ids = sorted({s[0] for rows in sources.values() for s in rows})
        ce_rows = {}  # crawl_event_id -> [(start, start_time, end)]
        for start in range(0, len(ce_ids), 5000):
            chunk = ce_ids[start:start + 5000]
            ph = ','.join(['%s'] * len(chunk))
            cursor.execute(
                f"SELECT crawl_event_id, start_date, start_time, end_date "
                f"FROM crawl_event_occurrences WHERE crawl_event_id IN ({ph})", chunk)
            for ce_id, sd, st, ed in cursor.fetchall():
                if sd is not None:
                    ce_rows.setdefault(ce_id, []).append((_as_date(sd), st, _as_date(ed)))

        doomed = {}  # occurrence id -> (event_id, day, start_time)
        for event_id, websites in listed.items():
            rows = sources.get(event_id, [])
            # (crawl_result, day) -> time keys; spans -> days some crawl covers
            # with a multi-day row.
            crawl_day_times, span_rows = {}, []
            for ce_id, _, cr_id, _, _, _ in rows:
                for sd, st, ed in ce_rows.get(ce_id, ()):
                    if ed is not None and ed != sd:
                        span_rows.append((sd, ed))
                        continue
                    crawl_day_times.setdefault((cr_id, sd), set()).add(_time_key(st))
            if any(len(keys - {''}) > 1 for keys in crawl_day_times.values()):
                continue  # a multi-slot event: never retire one of its times
            by_day, occ_spans = {}, []
            for occ_id, sd, st, ed in occurrences.get(event_id, ()):
                if ed is not None and ed != sd:
                    occ_spans.append((sd, ed))
                else:
                    by_day.setdefault(sd, []).append((occ_id, _time_key(st), st))
            for day, slots in by_day.items():
                keys = {k for _, k, _ in slots}
                if None in keys or '' in keys or len(keys) < 2:
                    continue
                if any(sd <= day <= ed for sd, ed in span_rows + occ_spans):
                    continue
                for w in websites:
                    latest_cr = state[w]
                    current = crawl_day_times.get((latest_cr, day))
                    if not current or len(current) != 1:
                        continue
                    (t2,) = current
                    if not t2 or t2 not in keys:
                        continue
                    for t1 in keys - {t2}:
                        support = [s for s in rows
                                   if t1 in crawl_day_times.get((s[2], day), ())
                                   and any(sd == day and _time_key(st) == t1
                                           for sd, st, ed in ce_rows.get(s[0], ())
                                           if ed is None or ed == sd)]
                        if not support or any(s[4] or s[3] != w for s in support):
                            continue
                        created = [s[1] for s in support if s[1] is not None]
                        if len(created) != len(support) or max(created) >= grace_cutoff:
                            continue
                        newest_support = max(created)
                        fresh = {s[2] for s in rows
                                 if s[3] == w and not s[4] and s[5]
                                 and s[1] is not None and s[1] > newest_support
                                 and crawl_day_times.get((s[2], day)) == {t2}}
                        if latest_cr not in fresh or len(fresh) < SUPERSEDED_DATE_MIN_FRESH_CRAWLS:
                            continue
                        for occ_id, key, raw in slots:
                            if key == t1:
                                doomed[occ_id] = (event_id, day, raw)

        if not doomed:
            return 0, []
        report = [(event_id, names.get(event_id), day, raw)
                  for _, (event_id, day, raw) in sorted(doomed.items())]
        if dry_run:
            return len(doomed), report
        ids = sorted(doomed)
        try:
            for start in range(0, len(ids), 1000):
                chunk = ids[start:start + 1000]
                ph = ','.join(['%s'] * len(chunk))
                if edit_logger is not None:
                    cursor.execute(
                        f"SELECT id, event_id, start_date, start_time, end_date, end_time "
                        f"FROM event_occurrences WHERE id IN ({ph})", chunk)
                    for occ_id, event_id, sd, st, ed, et in cursor.fetchall():
                        edit_logger.log_delete('event_occurrences', occ_id, {
                            'event_id': event_id, 'start_date': str(sd), 'start_time': st,
                            'end_date': str(ed) if ed else None, 'end_time': et})
                cursor.execute(f"DELETE FROM event_occurrences WHERE id IN ({ph})", chunk)
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        return len(doomed), report
    finally:
        if not temps_built:
            drop_archival_temps(cursor)


def get_extracted_content(cursor, crawl_result_id):
    """Get extracted content and website_id for a crawl result."""
    cursor.execute(
        "SELECT extracted_content, website_id FROM crawl_results WHERE id = %s",
        (crawl_result_id,)
    )
    result = cursor.fetchone()
    return (result[0], result[1]) if result else (None, None)


def get_all_locations(cursor):
    """
    Get all locations with their alternate names for location matching.

    Returns a list of dicts with: id, name, short_name, address, lat, lng, emoji, alternate_names, website_scoped_names, closed, generic_location
    - alternate_names: list of global alternate names (no website_id)
    - closed: `location_match_policies.closed` (permanently closed venue)
    - website_scoped_names: dict mapping website_id -> list of alternate names
    """
    # Get all locations
    cursor.execute("""
        SELECT l.id, l.name, l.short_name, l.address, l.lat, l.lng, l.emoji, p.ambiguous_bare_names,
               COALESCE(p.closed, 0), COALESCE(l.generic_location, 0)
        FROM locations l
        LEFT JOIN location_match_policies p ON p.location_id = l.id
        WHERE l.lat IS NOT NULL AND l.lng IS NOT NULL
    """)

    locations = {}
    for row in cursor.fetchall():
        locations[row[0]] = {
            'id': row[0],
            'name': row[1],
            'short_name': row[2],
            'address': row[3],
            'lat': float(row[4]) if row[4] else None,
            'lng': float(row[5]) if row[5] else None,
            'emoji': row[6],
            'alternate_names': [],
            'website_scoped_names': {},
            'nonportable_scoped_names': {},
            'ambiguous_bare_names': json.loads(row[7]) if row[7] else [],
            # Permanently closed: only website-scoped aliases may still reach it.
            'closed': bool(row[8]),
            # Area placemarker (borough / neighbourhood pin); see
            # processor._area_pin, which answers "TBA - <area>" with it (BL56).
            # (len guard: 9-column row fixtures predate the column)
            'generic_location': len(row) > 9 and bool(row[9]),
        }

    # Get all alternate names (both global and website-scoped)
    cursor.execute("""
        SELECT location_id, alternate_name, website_id, portable
        FROM location_alternate_names
    """)

    for row in cursor.fetchall():
        location_id, alternate_name, website_id, portable = row
        if location_id in locations:
            if website_id is None:
                locations[location_id]['alternate_names'].append(alternate_name)
            else:
                locations[location_id]['website_scoped_names'].setdefault(website_id, []).append(alternate_name)
                if not portable:
                    locations[location_id]['nonportable_scoped_names'].setdefault(website_id, []).append(alternate_name)

    return list(locations.values())


def get_roving_organizer_websites(cursor):
    """Ids of websites flagged `roving_organizer = 1` (see the column comment).

    The flag is curated by hand; `processor.roving_candidates` prints the
    websites whose recent venue strings suggest it, for a person to confirm.
    """
    cursor.execute("SELECT id FROM websites WHERE roving_organizer = 1")
    return {row[0] for row in cursor.fetchall()}


def get_recent_venue_strings(cursor, days=60):
    """website_id -> {location_name: row_count} over the last `days` of crawl_events.

    Feeds `processor.roving_candidates`, the report that proposes websites for
    the hand-set `roving_organizer` flag: a source whose recent extractions name
    several venues foreign to the one venue it is linked to is an organizer /
    promoter / lister. Raw strings only — the normalization and the "foreign"
    test live in processor.py next to the tier the flag gates.
    """
    cursor.execute("""
        SELECT cr.website_id, ce.location_name, COUNT(*)
        FROM crawl_events ce
        JOIN crawl_results cr ON cr.id = ce.crawl_result_id
        WHERE cr.crawled_at > NOW() - INTERVAL %s DAY
          AND ce.location_name IS NOT NULL AND ce.location_name <> ''
        GROUP BY cr.website_id, ce.location_name
    """, (days,))
    result = {}
    for website_id, location_name, n in cursor.fetchall():
        result.setdefault(website_id, {})[location_name] = n
    return result


def get_website_locations_map(cursor):
    """
    Build a map of website_id -> [location_info] from website_locations table.

    Returns dict mapping website_id to list of location dicts with id, name, lat, lng, emoji.
    Only includes locations with valid coordinates.
    """
    cursor.execute("""
        SELECT wl.website_id, l.id, l.name, l.lat, l.lng, l.emoji, wl.is_primary
        FROM website_locations wl
        JOIN locations l ON wl.location_id = l.id
        WHERE l.lat IS NOT NULL AND l.lng IS NOT NULL
    """)

    result = {}
    for row in cursor.fetchall():
        website_id = row[0]
        loc_info = {
            'id': row[1],
            'name': row[2],
            'lat': float(row[3]) if row[3] else None,
            'lng': float(row[4]) if row[4] else None,
            'emoji': row[5],
            # Offline test fixtures feed 6-column rows through a fake cursor.
            'is_primary': bool(row[6]) if len(row) > 6 else False,
        }
        result.setdefault(website_id, []).append(loc_info)

    return result


# A location_name is "generic" when it is a bare place name (neighborhood,
# borough, city) rather than a venue. Sources routinely append a state or
# country, so "New York, NY" and "Midtown, New York" are just as unusable as
# the bare forms already in the list — but the check is exact string equality,
# so they slipped through. Measured 2026-08-31: 1,781 crawl_event rows carried
# a suffixed generic name that no alternate name could resolve, and never
# became detail-crawl candidates. The Moth (w199) lost every venue this way.
#
# The comma is REQUIRED. Without it "Coney Island USA" strips to "coney island"
# and a real venue (loc 3390, 1208 Surf Ave, 106 events) would be treated as a
# generic placeholder — 483 rows of pointless detail crawls.
_REGION_SUFFIX_RE = re.compile(
    r'^(.*?),\s*(n\.?y\.?|new york|n\.?j\.?|new jersey|c\.?t\.?|conn'
    r'|connecticut|u\.?s\.?a\.?|u\.?s\.?|united states)$',
    re.IGNORECASE,
)


def get_website_names(cursor):
    """website_id -> name. Used by the multi-venue home-venue fallback (processor
    Step 7b), which needs the organizer's own name to recognise its own venue."""
    cursor.execute("SELECT id, name FROM websites")
    return {row[0]: row[1] for row in cursor.fetchall()}


def _strip_region_suffix(name):
    """Strip trailing comma-separated state/country suffixes, repeatedly.

    "Central Park, New York, NY, US" -> "central park". Returns the lowercased
    name unchanged when nothing is stripped.
    """
    prev = None
    cur = (name or '').strip().lower().rstrip('.')
    while cur != prev:
        prev = cur
        m = _REGION_SUFFIX_RE.match(cur)
        if m:
            cur = m.group(1).strip().rstrip(',').strip()
    return cur


def _load_generic_location_names():
    """Geotag names as a set of generic location names (lowercased).

    These are neighborhood/borough/region names that are too vague to be useful
    as event locations — events with these as their only location info should be
    detail-crawled to find the specific venue. Sourced from the city config
    (config/<FOMO_CITY>.yaml: geotags + generic_location_names), the single home
    for the region's place names.
    """
    import city_config
    names = {name.lower() for name in city_config.geotags()}
    # Add common city-level names not in geotags (from city config).
    names.update(city_config.generic_location_names())
    return names


_NAME_MATCH_STOPWORDS = frozenset({
    'the', 'and', 'with', 'for', 'at', 'of', 'in', 'on', 'a', 'an', 'to', 'from',
    'presents', 'live', 'night', 'show', 'event', 'nyc', 'new', 'york',
})


def _significant_words(name):
    return {w for w in re.findall(r'[a-z0-9]+', (name or '').lower())
            if len(w) >= 3 and w not in _NAME_MATCH_STOPWORDS}


def _name_shares_significant_word(name, other_names):
    """True when `name` shares a significant word with any of `other_names`.

    A name with no significant words (e.g. "Duo") cannot be judged, so it is
    treated as matching rather than forcing a fetch.
    """
    words = _significant_words(name)
    if not words:
        return True
    return any(words & _significant_words(other) for other in other_names)


def _live_described_names_by_url(cursor, urls):
    """Map (url, venue) -> names of visible, described events at that venue.

    Keep name and venue evidence on the same canonical event.
    """
    names = {}
    urls = list(set(urls))
    for i in range(0, len(urls), 500):
        chunk = urls[i:i + 500]
        placeholders = ','.join(['%s'] * len(chunk))
        cursor.execute(f"""
            SELECT eu.url, e.name, e.location_id FROM event_urls eu JOIN events e ON e.id = eu.event_id
            WHERE eu.url IN ({placeholders}) AND e.archived = 0
              AND e.suppressed = 0
              AND e.location_id IS NOT NULL
              AND e.description IS NOT NULL AND e.description <> ''
              AND e.description <> 'No description available.'
        """, chunk)
        for url, name, location_id in cursor.fetchall():
            names.setdefault((url, location_id), []).append(name)
    return names


# Widest untimed listing run (in calendar days) that still reads as a handful of
# performances a detail page can itemize. Longer runs are exhibitions, seasons
# and open runs; their detail pages describe hours, not sessions.
UNTIMED_SPAN_MAX_DAYS = 14


def _untimed_short_spans(rows):
    """Return {span} when the schedule is one untimed 2–14-day range, else empty.

    Only a single-row schedule qualifies: processor.apply_crawled_details
    replaces listing occurrences with the detail page's only when the row holds
    at most one, so fetching a multi-row schedule could not add its clocks.
    """
    from schedule_envelopes import occurrence
    if len(rows) != 1:
        return set()
    span = occurrence(rows[0])
    sd, st, ed, et = span
    if st or et or not sd or not ed or not 2 <= (ed - sd).days + 1 <= UNTIMED_SPAN_MAX_DAYS:
        return set()
    return {span}


def _untimed_session_span_ids(cursor, rows):
    """Crawl_event IDs whose untimed short run needs its own page's sessions.

    A listing that summarizes a run as "Oct 14–18" carries the dates but not
    the per-performance clocks (Park Avenue Armory 196536: the page lists
    Wed–Sat 7pm and Sun 3pm). Such a row has dates, a description and a venue,
    so neither needs_detail_crawl nor the known-complete skip ever fetched it.

    `rows` are (ce_id, url) pairs. A row qualifies when its whole schedule is an
    untimed 2–14-day run and every visible event already on its URL has a
    session format (schedule_envelopes.SESSION_TYPES: not exhibitions,
    festivals or unclassified rows). A crawl_event with no canonical event yet
    has no type and waits one run.

    Rows whose canonical event already holds this page's sessions in place of
    the run (both edge days timed, the untimed range absent) are left out:
    the merger drops the repeated listing range against that same-page
    evidence (schedule_envelopes.refined_envelopes), so fetching again would
    only re-derive it. So are rows whose page an earlier crawl event already
    fetched for the same range without getting sessions back.
    """
    from schedule_envelopes import SESSION_TYPES, occurrence
    spans = {}
    ids = [ce_id for ce_id, _url in rows]
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        placeholders = ','.join(['%s'] * len(chunk))
        cursor.execute(f"""
            SELECT crawl_event_id, start_date, start_time, end_date, end_time
            FROM crawl_event_occurrences WHERE crawl_event_id IN ({placeholders})
        """, chunk)
        for ce_id, *occ in cursor.fetchall():
            spans.setdefault(ce_id, []).append(occ)
    spans = {ce_id: s for ce_id, s in
             ((ce_id, _untimed_short_spans(occ)) for ce_id, occ in spans.items()) if s}
    urls = {url for ce_id, url in rows if ce_id in spans}
    if not urls:
        return set()

    # An earlier extraction of the page already fetched that still holds the
    # same untimed range: the page does not itemize it (or the fetch was
    # walled), and every weekly listing crawl would fetch it again.
    exhausted = {}
    urls = list(urls)
    for i in range(0, len(urls), 500):
        chunk = urls[i:i + 500]
        placeholders = ','.join(['%s'] * len(chunk))
        cursor.execute(f"""
            SELECT ce.id, ce.url, ceo.start_date, ceo.start_time, ceo.end_date, ceo.end_time
            FROM crawl_events ce JOIN crawl_event_occurrences ceo ON ceo.crawl_event_id = ce.id
            WHERE ce.url IN ({placeholders}) AND ce.detail_crawl_attempts > 0
        """, chunk)
        tried = {}
        for ce_id, url, *occ in cursor.fetchall():
            tried.setdefault((ce_id, url), []).append(occ)
        for (ce_id, url), occ in tried.items():
            for span in _untimed_short_spans(occ):
                exhausted.setdefault((url, span), set()).add(ce_id)

    events_by_url = {}
    for i in range(0, len(urls), 500):
        chunk = urls[i:i + 500]
        placeholders = ','.join(['%s'] * len(chunk))
        cursor.execute(f"""
            SELECT eu.url, e.id, e.event_type FROM event_urls eu JOIN events e ON e.id = eu.event_id
            WHERE eu.url IN ({placeholders}) AND e.archived = 0 AND e.suppressed = 0
        """, chunk)
        for url, event_id, event_type in cursor.fetchall():
            events_by_url.setdefault(url, {})[event_id] = event_type

    canonical = {}
    event_ids = sorted({e for events in events_by_url.values() for e in events})
    for i in range(0, len(event_ids), 500):
        chunk = event_ids[i:i + 500]
        placeholders = ','.join(['%s'] * len(chunk))
        cursor.execute(f"""
            SELECT event_id, start_date, start_time, end_date, end_time
            FROM event_occurrences WHERE event_id IN ({placeholders})
        """, chunk)
        for event_id, *occ in cursor.fetchall():
            canonical.setdefault(event_id, set()).add(occurrence(occ))

    def refined(event_id, span):
        held = canonical.get(event_id, set())
        timed_days = {sd for sd, st, ed, _et in held if st and ed in (None, sd)}
        return span not in held and span[0] in timed_days and span[2] in timed_days

    selected = set()
    for ce_id, url in rows:
        events = events_by_url.get(url)
        if ce_id not in spans or not events:
            continue
        if any(event_type not in SESSION_TYPES for event_type in events.values()):
            continue
        if any(exhausted.get((url, span), set()) - {ce_id} for span in spans[ce_id]):
            continue
        if all(refined(event_id, span) for event_id in events for span in spans[ce_id]):
            continue
        selected.add(ce_id)
    return selected


# Formats whose single listed day is legitimately clockless (a gallery day, a
# self-paced challenge, an election day), plus unclassified rows. Their page
# would not add a time, so the untimed-day arm leaves them alone.
UNTIMED_DAY_SKIP_TYPES = frozenset({'Exhibition', 'Self-Paced Challenge', 'Voting', 'UNKNOWN'})


def _untimed_single_day(rows):
    """Return the day when the schedule is one untimed single day, else None.

    One row only, like _untimed_short_spans: processor.apply_crawled_details
    replaces listing occurrences with the detail page's only when the row
    holds at most one.
    """
    from schedule_envelopes import occurrence
    if len(rows) != 1:
        return None
    sd, st, ed, et = occurrence(rows[0])
    if st or et or not sd or ed not in (None, sd):
        return None
    return sd


def _untimed_single_day_ids(cursor, rows):
    """Crawl_event IDs whose one untimed upcoming day needs its own page's clock.

    Bruce Museum w4759 (2026-11): the calendar prints each program's date but
    not its time, and each program has its own page that does ("Sunday,
    December 20, 2026, 2–4pm"). The rows carry a date, a venue and, through the
    URL's live event, a description, so the known-complete skip kept 29 of 31
    rows of one crawl from ever being fetched and 273682 / 310976 stayed
    untimed.

    `rows` are (ce_id, url) pairs. A row qualifies when its whole schedule is
    one untimed day from today on, the URL has a visible event, none of the
    URL's visible events is an UNTIMED_DAY_SKIP_TYPES format or unclassified,
    and none of them already holds a timed occurrence on that day. Bounded like
    _untimed_session_span_ids: a row whose page an earlier crawl event already
    fetched for the same single untimed day, without getting a time back, is
    left out, so a page that never prints a time costs one fetch, not one per
    listing crawl.
    """
    from datetime import date as _date
    today = _date.today()
    days = {}
    ids = [ce_id for ce_id, _url in rows]
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        placeholders = ','.join(['%s'] * len(chunk))
        cursor.execute(f"""
            SELECT crawl_event_id, start_date, start_time, end_date, end_time
            FROM crawl_event_occurrences WHERE crawl_event_id IN ({placeholders})
        """, chunk)
        for ce_id, *occ in cursor.fetchall():
            days.setdefault(ce_id, []).append(occ)
    days = {ce_id: day for ce_id, day in
            ((ce_id, _untimed_single_day(occ)) for ce_id, occ in days.items())
            if day and day >= today}
    urls = sorted({url for ce_id, url in rows if ce_id in days})
    if not urls:
        return set()

    exhausted = {}
    for i in range(0, len(urls), 500):
        chunk = urls[i:i + 500]
        placeholders = ','.join(['%s'] * len(chunk))
        cursor.execute(f"""
            SELECT ce.id, ce.url, ceo.start_date, ceo.start_time, ceo.end_date, ceo.end_time
            FROM crawl_events ce JOIN crawl_event_occurrences ceo ON ceo.crawl_event_id = ce.id
            WHERE ce.url IN ({placeholders}) AND ce.detail_crawl_attempts > 0
        """, chunk)
        tried = {}
        for ce_id, url, *occ in cursor.fetchall():
            tried.setdefault((ce_id, url), []).append(occ)
        for (ce_id, url), occ in tried.items():
            day = _untimed_single_day(occ)
            if day:
                exhausted.setdefault((url, day), set()).add(ce_id)

    events_by_url = {}
    for i in range(0, len(urls), 500):
        chunk = urls[i:i + 500]
        placeholders = ','.join(['%s'] * len(chunk))
        cursor.execute(f"""
            SELECT eu.url, e.id, e.event_type FROM event_urls eu JOIN events e ON e.id = eu.event_id
            WHERE eu.url IN ({placeholders}) AND e.archived = 0 AND e.suppressed = 0
        """, chunk)
        for url, event_id, event_type in cursor.fetchall():
            events_by_url.setdefault(url, {})[event_id] = event_type

    timed_days = {}
    event_ids = sorted({e for events in events_by_url.values() for e in events})
    for i in range(0, len(event_ids), 500):
        chunk = event_ids[i:i + 500]
        placeholders = ','.join(['%s'] * len(chunk))
        cursor.execute(f"""
            SELECT event_id, start_date, start_time FROM event_occurrences
            WHERE event_id IN ({placeholders})
              AND start_time IS NOT NULL AND start_time <> ''
        """, chunk)
        for event_id, start_date, _start_time in cursor.fetchall():
            if start_date:
                timed_days.setdefault(event_id, set()).add(_date.fromisoformat(str(start_date)))

    selected = set()
    for ce_id, url in rows:
        events = events_by_url.get(url)
        day = days.get(ce_id)
        if not day or not events:
            continue
        if any(not event_type or event_type in UNTIMED_DAY_SKIP_TYPES
               for event_type in events.values()):
            continue
        if exhausted.get((url, day), set()) - {ce_id}:
            continue
        if any(day in timed_days.get(event_id, ()) for event_id in events):
            continue
        selected.add(ce_id)
    return selected


# Instagram and its read-only mirrors (picnob, renamed pixnoy.com 2026-08-15).
# An IG-sourced crawl_event whose caption gave no post permalink carries the
# account's PROFILE URL; a detail fetch of that grid never describes one event,
# and the fix1204 picnob run queued two empty packets for each of Rough Draft
# "Holiday Fun with CLOTH" (instagram.com/roughdraftharlem/) and ErF "Solvent".
# A post permalink (/p/<id>, /reel/<id>, /tv/<id>, picnob /post/<id>) stays
# eligible, including the /<handle>/p/<id> form.
_SOCIAL_PROFILE_HOST_RE = re.compile(
    r'^(?:www\.|m\.)?(?:instagram\.com|instagr\.am|picnob\.com|pixnoy\.com)$', re.I)
_SOCIAL_POST_SEGMENTS = frozenset({'p', 'reel', 'reels', 'tv', 'post'})


def is_social_profile_url(url):
    """True for an Instagram / picnob URL that is not a single post's permalink."""
    from urllib.parse import urlsplit
    try:
        parts = urlsplit((url or '').strip())
    except ValueError:
        return False
    host = (parts.hostname or '').lower()
    if not _SOCIAL_PROFILE_HOST_RE.match(host):
        return False
    segs = [seg for seg in parts.path.split('/') if seg]
    for seg in segs[:-1]:
        if seg.lower() in _SOCIAL_POST_SEGMENTS:
            return False
    return True


def get_detail_crawl_candidates(cursor, website_ids=None, *, known_complete_skips=None,
                               crawl_event_ids=None):
    """Find crawl_events needing a detail crawl, filtered to individual event URLs.

    Finds unmerged crawl_events with missing descriptions, locations, or only
    generic location names (neighborhoods/boroughs) that have an event URL,
    then filters out listing-page URLs (shared by multiple events or matching
    the website's source URLs).

    Args:
        cursor: DB cursor
        website_ids: Optional list of website IDs to restrict to. When given,
                     only the website filter changes — the same staleness guards
                     (detail_crawl_attempts < 2, crawled within 14 days) still
                     apply, so a manual `--ids` run does NOT re-crawl the entire
                     historical backlog of orphaned/exhausted crawl_events.

    `ce.created_at >= cr.crawled_at` drops SUPERSEDED rows. `crawl_results` are
    UPDATEd in place, so a re-crawl leaves the previous run's `crawl_events`
    still pointing at the same row with an older `created_at`; without this the
    step spends its budget enriching rows the merger will never read. Measured
    2026-08-05: 98 of 1533 candidates (6.4%) were superseded — w224 Park Avenue
    Armory 18, w369 Museum of the Moving Image 18, w3 NYPL 12. On the w224
    re-crawl that day all 28 fresh rows came out at `detail_crawl_attempts = 0`
    while 17 superseded ones got 1.

    Returns list of (ce_id, name, url, website_id) tuples, deduped so each
    distinct (website_id, url) is crawled at most once per run.

    ``known_complete_skips`` optionally collects the IDs skipped solely on
    current canonical evidence. Saved runs revalidate these before publishing;
    a venue correction during agent review must not freeze an obsolete skip.
    ``crawl_event_ids`` bounds that revalidation without admitting a deferred
    site-cap tail or another run's newly processed rows.
    """
    if crawl_event_ids is not None and not crawl_event_ids:
        return []
    from merger import is_placeholder_location_label  # merger imports db
    generic_locations = _load_generic_location_names()

    # Alternate names that already resolve a suffixed generic string, so the
    # new suffix arm below does not spend a fetch re-deriving what the matcher
    # already knows. Loaded before the main query so its fetchall() completes.
    cursor.execute(
        "SELECT website_id, LOWER(alternate_name) FROM location_alternate_names"
    )
    scoped_alt_names = set()
    global_alt_names = set()
    for _alt_website_id, _alt_name in cursor.fetchall():
        if _alt_website_id is None:
            global_alt_names.add(_alt_name)
        else:
            scoped_alt_names.add((_alt_website_id, _alt_name))

    # Query includes location_name so we can filter generic names in Python.
    # has_occurrences flag lets us detect events whose listing page provided
    # no date — those need a detail crawl too, not just events missing a description.
    # known_complete: this URL already belongs to a live event that carries a real
    # description AND the same resolved location, and is not suppressed. A hidden
    # twin at the listing's placeholder venue cannot vouch for completeness;
    # nor can a correctly located canonical at a different venue (NYC DSA).
    # An unresolved incoming venue must still fetch: the merge does not inherit
    # another row's pin merely because its URL is shared.
    # The merger keeps an existing real description
    # when the incoming one is the placeholder (merger.py, "No description
    # available." rule) and never replaces a resolved location with an
    # unresolved one, so when the listing also supplied dates (has_occurrences)
    # a detail fetch can only re-derive what the merge already inherits.
    # Measured 2026-09-18: 924 BPL + 547 Local Wine Events detail fetches per
    # run were exactly this shape -- the same pages every crawl.
    query = """
        SELECT ce.id, ce.name, ce.url, cr.website_id, ce.location_name, ce.description,
               EXISTS(SELECT 1 FROM crawl_event_occurrences ceo WHERE ceo.crawl_event_id = ce.id) AS has_occurrences,
               EXISTS(SELECT 1 FROM event_urls eu JOIN events e ON e.id = eu.event_id
                       WHERE eu.url = ce.url AND e.archived = 0 AND e.suppressed = 0
                         AND e.location_id IS NOT NULL
                         AND e.location_id = ce.location_id
                         AND e.description IS NOT NULL AND e.description <> ''
                         AND e.description <> 'No description available.') AS known_complete,
               ce.location_id
        FROM crawl_events ce
        JOIN crawl_results cr ON ce.crawl_result_id = cr.id
        JOIN websites w ON cr.website_id = w.id
        LEFT JOIN event_sources es ON ce.id = es.crawl_event_id
        WHERE ce.url IS NOT NULL AND ce.url != ''
        AND es.id IS NULL
        AND w.skip_reenrichment = 0
        AND ce.detail_crawl_attempts < 2
        AND cr.crawled_at >= DATE_SUB(NOW(), INTERVAL 14 DAY)
        AND ce.created_at >= cr.crawled_at
    """
    params = []
    if website_ids:
        placeholders = ','.join(['%s'] * len(website_ids))
        query += f" AND cr.website_id IN ({placeholders})"
        params = list(website_ids)
    if crawl_event_ids is not None:
        placeholders = ','.join(['%s'] * len(crawl_event_ids))
        query += f" AND ce.id IN ({placeholders})"
        params.extend(crawl_event_ids)
    query += ' ORDER BY ce.id'
    cursor.execute(query, params)
    rows = cursor.fetchall()

    # Filter to events that actually need detail crawling
    def needs_detail_crawl(location_name, description, has_occurrences, website_id, known_complete=False):
        if not has_occurrences:
            return True
        if known_complete:
            # Dated by the listing and merging into a row that already has the
            # description and location a detail page could supply.
            return False
        if description == 'No description available.':
            return True
        # "TBA"/"TBD"/"Location to be announced" say the listing has no venue;
        # the detail page usually names it (archny, 2026-12-04: six rows landed
        # unmapped because "TBA" read as a real venue and skipped the fetch).
        if is_placeholder_location_label(location_name):
            return True
        lowered = location_name.strip().lower()
        if lowered in generic_locations:
            return True
        # Same name carrying a state/country suffix ("New York, NY").
        #
        # This arm is guarded by the alternate-name check and the exact arm
        # above deliberately is NOT. Many sites map a bare neighborhood to
        # their one venue on purpose (the single-venue authority pattern), and
        # measured 2026-08-31, 19,589 of the 46,156 rows the exact arm already
        # catches have such an alt -- guarding it uniformly would silently drop
        # 42% of existing candidates. Guarding only the new arm keeps existing
        # behaviour byte-identical while avoiding 295 pointless fetches on
        # sites whose scoped alt already answers the suffixed form.
        stripped = _strip_region_suffix(lowered)
        if stripped != lowered and stripped in generic_locations:
            if (website_id, lowered) not in scoped_alt_names and lowered not in global_alt_names:
                return True
        return False

    # A known-complete URL only speaks for this row when the live event on it is
    # plausibly the same show. Sites reuse ticket slugs for new programs (The Moth,
    # 2026-09-25: /tickets/magic-18 now sells "Teenage Nightmares"), and the new
    # row would otherwise inherit the old event's "described and located" status,
    # never get its detail fetch, and land unmapped. Names sharing no significant
    # word are treated as unknown; merger naming variants ("Symphony Space X" vs
    # "X") still share words and keep the skip (measured: 75 of 8,048 flip).
    known_urls = [r[2] for r in rows if r[6] and r[7]]
    live_names = _live_described_names_by_url(cursor, known_urls)
    live_venues = {}
    for url, venue in live_names:
        live_venues.setdefault(url, set()).add(venue)

    screened = []
    for ce_id, name, url, website_id, location_name, description, has_occurrences, known_complete, location_id in rows:
        # Conflicting visible owners make a URL's venue ambiguous (e.g. an
        # old organizer-office aggregate plus a reviewed offsite edition).
        # Reuse the batched lookup rather than adding a correlated URL scan.
        if known_complete and live_venues.get(url) != {location_id}:
            known_complete = False
        if known_complete and not _name_shares_significant_word(name, live_names.get((url, location_id), ())):
            known_complete = False
        screened.append((ce_id, name, url, website_id, location_name, description,
                         has_occurrences, known_complete))

    # A dated row the arms above would skip still needs its page when the
    # listing gave only an untimed short run of a session format. This
    # overrides the known-complete skip: completeness there covers prose and
    # venue, never clocks.
    # The same holds for one untimed upcoming day whose URL's live event has no
    # clock on that day (Bruce Museum w4759; _untimed_single_day_ids).
    clockless = [
        (ce_id, url)
        for ce_id, _name, url, website_id, location_name, description, has_occurrences, known_complete in screened
        if has_occurrences and (known_complete or not needs_detail_crawl(
            location_name, description, has_occurrences, website_id))
    ]
    untimed_spans = (_untimed_session_span_ids(cursor, clockless)
                     | _untimed_single_day_ids(cursor, clockless))

    candidates = []
    skipped_known = 0
    for ce_id, name, url, website_id, location_name, description, has_occurrences, known_complete in screened:
        if ce_id in untimed_spans:
            candidates.append((ce_id, name, url, website_id))
            continue
        if has_occurrences and known_complete:
            skipped_known += 1
            if known_complete_skips is not None:
                known_complete_skips.append(ce_id)
            continue
        if needs_detail_crawl(location_name, description, has_occurrences, website_id, known_complete):
            candidates.append((ce_id, name, url, website_id))
    if skipped_known:
        print(f"  Skipped {skipped_known} dated events whose URL already has a described, located event")

    if not candidates:
        return []

    # Count distinct event names per (website_id, url) — true listing pages have
    # multiple distinct events sharing one URL. Same name across crawl runs is
    # just a recurring event, not a listing page. Strip trailing parenthetical
    # suffixes (e.g. "(postponed)", "(rescheduled)") so a renamed recurring
    # event isn't mistaken for a listing page.
    _suffix_re = re.compile(r'\s*\([^)]*\)\s*$')
    def _norm_name(n):
        n = (n or '').strip().lower()
        # Strip up to 2 trailing parenthetical suffixes
        for _ in range(2):
            stripped = _suffix_re.sub('', n)
            if stripped == n:
                break
            n = stripped
        return n

    url_name_sets = {}
    for _, name, url, website_id in candidates:
        key = (website_id, url.rstrip('/'))
        url_name_sets.setdefault(key, set()).add(_norm_name(name))

    # Cache source/listing URLs per website
    source_url_cache = {}

    events_to_enrich = []
    skipped_shared = 0
    skipped_dup_url = 0
    skipped_profile = 0
    skipped_social = 0
    # Crawl each distinct (website_id, url) at most once. After the listing-page
    # filter below, every remaining URL maps to a single event name, so any
    # duplicates here are the SAME recurring event captured across multiple crawl
    # runs (e.g. an exhibit re-extracted weekly that never merged). Fetching the
    # URL once and letting the merger collapse the duplicates avoids re-crawling
    # the same page N times — the backlog that made `--ids` runs crawl for hours.
    seen_urls = set()
    import site_profiles
    for ce_id, name, url, website_id in candidates:
        norm_url = url.rstrip('/')
        if site_profiles.skip_detail_url(url):
            skipped_profile += 1
            continue
        if is_social_profile_url(url):
            skipped_social += 1
            continue
        # Skip URLs that have multiple distinct event names (real listing pages)
        if len(url_name_sets.get((website_id, norm_url), set())) > 1:
            skipped_shared += 1
            continue
        # Skip URLs matching the website's source/listing URLs
        if website_id not in source_url_cache:
            cursor.execute(
                "SELECT url FROM website_urls WHERE website_id = %s",
                (website_id,),
            )
            source_url_cache[website_id] = {
                row[0].rstrip('/') for row in cursor.fetchall()
            }
        if norm_url in source_url_cache[website_id]:
            continue
        # Collapse same-URL duplicates to a single fetch per run.
        if (website_id, norm_url) in seen_urls:
            skipped_dup_url += 1
            continue
        seen_urls.add((website_id, norm_url))
        events_to_enrich.append((ce_id, name, url, website_id))

    if skipped_shared:
        print(f"  Skipped {skipped_shared} events with shared/listing URLs")
    if skipped_profile:
        print(f"  Skipped {skipped_profile} detail URLs excluded by source profiles")
    if skipped_dup_url:
        print(f"  Skipped {skipped_dup_url} duplicate same-URL events (one fetch per URL)")
    if skipped_social:
        print(f"  Skipped {skipped_social} Instagram/picnob profile URLs (not a post permalink)")

    # Per-site ceiling: one site's backlog must not monopolize the phase. Rows
    # left out are untouched (detail_crawl_attempts stays 0), so they are the
    # first candidates next run; candidates arrive in crawl_events.id order,
    # which is listing order (soonest first on most calendars).
    cap = detail_crawl_site_cap()
    if cap:
        per_site = {}
        capped = []
        dropped = {}
        for item in events_to_enrich:
            ws_id = item[3]
            if per_site.get(ws_id, 0) >= cap:
                dropped[ws_id] = dropped.get(ws_id, 0) + 1
                continue
            per_site[ws_id] = per_site.get(ws_id, 0) + 1
            capped.append(item)
        if dropped:
            detail = ', '.join(f"w{ws} -{n}" for ws, n in sorted(dropped.items(), key=lambda kv: -kv[1]))
            print(f"  Capped detail fetches at {cap} per site ({sum(dropped.values())} deferred to a later run: {detail})")
        events_to_enrich = capped

    return events_to_enrich


# Maximum detail-page fetches per website per run. Deferred rows keep
# detail_crawl_attempts = 0 and lead the next run's candidate list. 0 disables.
DETAIL_CRAWL_SITE_CAP_DEFAULT = 80


def detail_crawl_site_cap():
    import os
    raw = os.environ.get('DETAIL_CRAWL_SITE_CAP')
    if raw is None or raw == '':
        return DETAIL_CRAWL_SITE_CAP_DEFAULT
    try:
        return max(0, int(raw))
    except ValueError:
        return DETAIL_CRAWL_SITE_CAP_DEFAULT


def get_website_crawl_settings(cursor, website_ids):
    """Load crawl and browser settings for the given website IDs.

    Returns dict mapping website_id to settings dict with keys:
    delay_before_return_html, content_filter_threshold, scan_full_page,
    remove_overlay_elements, scroll_delay, text_mode, light_mode,
    use_stealth, headed, user_agent, notes.

    `notes` is `websites.notes` verbatim (directives still embedded); the
    detail crawl injects it into the single-event prompt the same way the
    listing extraction does.
    """
    if not website_ids:
        return {}

    placeholders = ','.join(['%s'] * len(website_ids))
    cursor.execute(f"""
        SELECT id, delay_before_return_html, content_filter_threshold,
               scan_full_page, remove_overlay_elements, scroll_delay,
               text_mode, light_mode, use_stealth, headed, user_agent, notes
        FROM websites WHERE id IN ({placeholders})
    """, list(website_ids))

    settings = {}
    for row in cursor.fetchall():
        settings[row[0]] = {
            'delay_before_return_html': row[1],
            'content_filter_threshold': row[2],
            'scan_full_page': row[3],
            'remove_overlay_elements': row[4],
            'scroll_delay': float(row[5]) if row[5] is not None else None,
            'text_mode': row[6] if row[6] is not None else True,
            'light_mode': row[7] if row[7] is not None else True,
            'use_stealth': row[8] if row[8] is not None else False,
            'headed': row[9] if row[9] is not None else False,
            'user_agent': row[10],
            'notes': row[11] or '',
        }

    return settings


def get_tag_rules(cursor):
    """
    Get tag processing rules from the database.

    Returns a dict with:
    - 'rewrite': dict mapping pattern -> replacement
    - 'exclude': list of patterns to filter out
    - 'remove': list of patterns that indicate event should be skipped
    - 'canonical': normalized keys to unambiguous known spellings
    """
    rules = {'rewrite': {}, 'exclude': [], 'remove': []}

    cursor.execute("""
        SELECT rule_type, pattern, replacement
        FROM tag_rules
        ORDER BY rule_type, pattern
    """)

    for row in cursor.fetchall():
        rule_type, pattern, replacement = row
        if rule_type == 'rewrite':
            rules['rewrite'][pattern] = replacement
        elif rule_type == 'exclude':
            rules['exclude'].append(pattern)
        elif rule_type == 'remove':
            rules['remove'].append(pattern)

    rules['canonical'] = get_canonical_tag_names(cursor)
    return rules


def get_websites_with_tags(cursor):
    """
    Get the default tags of every enabled website that has any.

    Returns a dict mapping website_id to list of tags. `website_tags` belong to
    the site, not to a crawl URL: keyed by URL they were lost whenever a crawl's
    text named no URL, or not the stored one (62 of 332 sites on 2026-12-25).
    """
    cursor.execute("""
        SELECT wt.website_id, wt.tag
        FROM website_tags wt
        JOIN websites w ON w.id = wt.website_id
        WHERE w.disabled = FALSE
        ORDER BY wt.website_id, wt.id
    """)

    websites_map = {}
    for website_id, tag in cursor.fetchall():
        websites_map.setdefault(website_id, []).append(tag)

    return websites_map


def get_canonical_tag_names(cursor):
    cursor.execute("SELECT name, type FROM tags WHERE scope='event'")
    return canonical_names([
        {'name': _col(row, 'name', 0), 'type': _col(row, 'type', 1)}
        for row in cursor.fetchall()
    ])


def build_tag_ancestor_map(cursor):
    """Build a complete map: normalized_tag_name -> set of ancestor tag names.

    Loads all tag_hierarchy rows and computes transitive closure via BFS.
    Returns (ancestor_map, root_tags) where:
      - ancestor_map: dict mapping normalized_tag_name -> set of ancestor tag names
      - root_tags: set of normalized names for root tags (no parents, excl. Free/Virtual)

    Topic ancestry only: edges touching a Format-exclusive node (Format root,
    categories, exclusive type leaves) are skipped, so Running never derives
    Performance/Format. Format membership comes from event_type alone
    (tag_facets, upsert_event_tags, scripts/sync_format_tags.py).
    """
    from tag_facets import FORMAT_EXCLUSIVE
    CROSS_CUTTING = {'free', 'virtual'}

    # Load all hierarchy edges with tag names
    cursor.execute("""
        SELECT p.name AS parent_name, c.name AS child_name
        FROM tag_hierarchy th
        JOIN tags p ON th.parent_tag_id = p.id
        JOIN tags c ON th.child_tag_id = c.id
        WHERE p.scope='event' AND c.scope='event'
    """)
    edges = [row for row in cursor.fetchall()
             if _col(row, 'parent_name', 0) not in FORMAT_EXCLUSIVE
             and _col(row, 'child_name', 1) not in FORMAT_EXCLUSIVE]

    # Build direct parent map: normalized_child -> set of parent names
    direct_parents = {}
    all_children = set()
    all_parents = set()
    for row in edges:
        parent_name = _col(row, 'parent_name', 0)
        child_name = _col(row, 'child_name', 1)
        child_key = normalize_tag_key(child_name)
        all_children.add(child_key)
        all_parents.add(normalize_tag_key(parent_name))
        if child_key not in direct_parents:
            direct_parents[child_key] = set()
        direct_parents[child_key].add(parent_name)

    # Compute transitive closure via BFS: for each tag, find ALL ancestors
    ancestor_map = {}
    for child_key in direct_parents:
        ancestors = set()
        queue = list(direct_parents[child_key])
        while queue:
            parent = queue.pop(0)
            if parent in ancestors:
                continue
            ancestors.add(parent)
            parent_key = normalize_tag_key(parent)
            for grandparent in direct_parents.get(parent_key, set()):
                if grandparent not in ancestors:
                    queue.append(grandparent)
        ancestor_map[child_key] = ancestors

    # Root tags: tags that are parents but never children (excl. cross-cutting)
    root_keys = all_parents - all_children
    root_tags = {k for k in root_keys if k not in CROSS_CUTTING and k != 'other'}

    return ancestor_map, root_tags


def get_tag_aliases(cursor):
    """Get tag aliases as a dict mapping normalized alias -> canonical tag name.

    Chains are resolved to their terminal tag. Conflicting normalized targets
    and cycles raise before processing can silently choose a destination.
    """
    cursor.execute("""
        SELECT ta.alias, t.name
        FROM tag_aliases ta
        JOIN tags t ON ta.tag_id = t.id
        WHERE ta.scope='event' AND t.scope='event'
    """)
    return resolve_aliases([
        (_col(row, 'alias', 0), _col(row, 'name', 1)) for row in cursor.fetchall()
    ])


def get_tag_aliases_for_export(cursor):
    """Get tag aliases grouped by canonical tag name.

    Returns dict mapping tag_name -> [alias1, alias2, ...] for tag hierarchy export.
    """
    from tag_scopes import public_tag_key
    cursor.execute("SELECT t.name, ta.alias, t.scope FROM tag_aliases ta JOIN tags t ON ta.tag_id=t.id WHERE ta.scope=t.scope ORDER BY t.name, ta.alias")
    rows = cursor.fetchall()
    aliases_by_tag = {}
    for scope in ('event', 'venue'):
        scoped = [r for r in rows if _col(r, 'scope', 2) == scope]
        resolved = resolve_aliases([(_col(r, 'alias', 1), _col(r, 'name', 0)) for r in scoped])
        for row in scoped:
            alias = _col(row, 'alias', 1)
            key = public_tag_key(resolved[normalize_tag_key(alias)], scope)
            aliases_by_tag.setdefault(key, []).append(alias)
    return aliases_by_tag


def upsert_tag_alias(cursor, alias, tag_id):
    """Validate normalized alias identity before writing; caller holds write_lock.

    Preserve human-readable aliases for frontend phrase search. Invalid cycles or
    conflicting normalized destinations fail before any mutation is performed.
    """
    alias = alias.strip()
    if not alias or len(alias) > 100:
        raise ValueError('Tag alias must contain 1–100 characters')
    cursor.execute('SELECT name, scope FROM tags WHERE id=%s', (tag_id,))
    row = cursor.fetchone()
    if not row:
        raise ValueError(f'Unknown tag id: {tag_id}')
    target = _col(row, 'name', 0)
    scope = _col(row, 'scope', 1)
    # An alias must not shadow a different curated identity: ingestion resolves
    # aliases first, so `musical theater -> Theater Show` erased the Musical
    # Theater genre into a format. Format-exclusive names (Game -> Games) may
    # still redirect to their topic counterpart.
    from tag_facets import FORMAT_EXCLUSIVE
    cursor.execute("SELECT name FROM tags WHERE scope=%s AND type='tag' AND REPLACE(LOWER(name),' ','')=%s",
                   (scope, normalize_tag_key(alias)))
    shadowed = [_col(r, 'name', 0) for r in cursor.fetchall()]
    shadowed = [n for n in shadowed if n != target and not (scope == 'event' and n in FORMAT_EXCLUSIVE)]
    if shadowed:
        raise TagResolutionError(f'Alias {alias!r} would shadow curated {scope} tag {shadowed[0]!r}')
    cursor.execute('SELECT a.alias, t.name FROM tag_aliases a JOIN tags t ON t.id=a.tag_id WHERE a.scope=%s', (scope,))
    pairs = [(_col(r, 'alias', 0), _col(r, 'name', 1)) for r in cursor.fetchall()
             if _col(r, 'alias', 0).casefold() != alias.casefold()]
    resolve_aliases([*pairs, (alias, target)])
    cursor.execute('INSERT INTO tag_aliases (alias,tag_id,scope) VALUES (%s,%s,%s) '
                   'ON DUPLICATE KEY UPDATE tag_id=VALUES(tag_id)', (alias, tag_id, scope))


def get_tag_disambiguations(cursor):
    """Load context-aware disambiguation rules for ambiguous tag names.

    Returns dict mapping normalized alias -> list of rules sorted by priority desc:
        {'avantgarde': [
            {'ctx_name': 'music', 'target_name': 'Avant Garde / Music', 'priority': 100},
            {'ctx_name': None,    'target_name': 'Avant Garde / Art',   'priority': 0},
        ], ...}
    ctx_name is normalized (lowercase, no spaces) for direct comparison against
    co-tag normalized forms / ancestor sets.
    """
    cursor.execute("""
        SELECT d.ambiguous_alias, ctx.name AS ctx_name, tgt.name AS target_name, d.priority
        FROM tag_disambiguations d
        LEFT JOIN tags ctx ON d.context_tag_id = ctx.id
        JOIN tags tgt ON d.target_tag_id = tgt.id
        WHERE tgt.scope='event' AND (ctx.id IS NULL OR ctx.scope='event')
        ORDER BY d.ambiguous_alias, d.priority DESC
    """)
    rules = {}
    for row in cursor.fetchall():
        alias = row[0]
        ctx_name = normalize_tag_key(row[1]) if row[1] else None
        target_name = row[2]
        priority = row[3]
        rules.setdefault(alias, []).append({
            'ctx_name': ctx_name,
            'target_name': target_name,
            'priority': priority,
        })
    return rules


def enforce_event_tag_blocks(cursor, event_id):
    """Delete the event's event_tags rows that its own event_tag_blocks forbid.

    Call after copying blocks onto an event (merge keeper): INSERT IGNORE of a
    block leaves a tag the keeper already held in place (BL24). Returns rows
    deleted."""
    cursor.execute("""
        DELETE et FROM event_tags et
        JOIN event_tag_blocks b ON b.event_id = et.event_id AND b.tag_id = et.tag_id
        WHERE et.event_id = %s
    """, (event_id,))
    return cursor.rowcount


def upsert_event_tags(cursor, event_id, tag_names, replace=False):
    """Set tags for an event. If replace=True, other existing tags are removed.

    Pairs in event_tag_blocks are never (re-)inserted — a judged audit removed
    them as mis-applied, and that decision is binding across re-crawls. A
    blocked pair the event already holds is deleted too (BL24: blocks copied
    onto a merge keeper used to leave its existing row in place).

    Only rows that change are written: a re-crawled event mostly keeps its tags."""
    cursor.execute("SELECT tag_id FROM event_tag_blocks WHERE event_id = %s", (event_id,))
    blocked = {row[0] for row in cursor.fetchall()}
    cursor.execute("SELECT tag_id FROM event_tags WHERE event_id = %s", (event_id,))
    current = {row[0] for row in cursor.fetchall()}
    wanted = set() if replace else set(current)
    for tag in tag_names:
        if not tag:
            continue
        cursor.execute("SELECT id FROM tags WHERE name = %s AND scope='event'", (tag[:100],))
        row = cursor.fetchone()
        tag_id = row[0] if row else None
        if not tag_id:
            # Novel AI-emitted tags are search-only keywords. They become
            # curated ('tag') only when explicitly promoted into the hierarchy
            # (see scripts/promote_tag.py and tag_hierarchy_policy.py).
            cursor.execute("INSERT INTO tags (name, type) VALUES (%s, 'keyword')", (tag[:100],))
            tag_id = cursor.lastrowid
        wanted.add(tag_id)
    _write_event_tags(cursor, event_id, current,
                      _with_format_tags(cursor, event_id, wanted - blocked, blocked))


def _write_event_tags(cursor, event_id, current, wanted):
    """Change an event's stored tag ids from `current` to `wanted`."""
    stale = sorted(current - wanted)
    if stale:
        cursor.execute("DELETE FROM event_tags WHERE event_id = %s AND tag_id IN (%s)"
                       % ('%s', ','.join(['%s'] * len(stale))), [event_id, *stale])
    for tag_id in sorted(wanted - current):
        cursor.execute(
            "INSERT IGNORE INTO event_tags (event_id, tag_id) VALUES (%s, %s)",
            (event_id, tag_id)
        )


_format_tag_id_cache = None


def _format_tag_ids(cursor):
    """name -> id for the Format family (exclusive nodes + shared leaves)."""
    global _format_tag_id_cache
    if _format_tag_id_cache is not None:
        return _format_tag_id_cache
    from tag_facets import FORMAT_FAMILY
    names = sorted(FORMAT_FAMILY)
    cursor.execute("SELECT name, id FROM tags WHERE scope='event' AND name IN (%s)"
                   % ','.join(['%s'] * len(names)), names)
    ids = {_col(r, 'name', 0): _col(r, 'id', 1) for r in cursor.fetchall()}
    if len(ids) == len(names):
        _format_tag_id_cache = ids
    return ids


_topic_root_cache = None


def topic_roots(cursor):
    """name -> id of the topic roots: curated event tags without a topic parent.

    Facets such as Free, Age and Occasion are left out (tag_facets.NON_TOPIC_ROOTS):
    an event that holds only those has no topic yet. Cached for the process."""
    global _topic_root_cache
    if _topic_root_cache is not None:
        return _topic_root_cache
    from tag_facets import FORMAT_EXCLUSIVE, NON_TOPIC_ROOTS, OTHER_TAG
    marks = ','.join(['%s'] * len(FORMAT_EXCLUSIVE))
    cursor.execute(f"""
        SELECT t.name, t.id FROM tags t
        WHERE t.scope = 'event' AND t.type = 'tag' AND t.name NOT IN ({marks})
          AND NOT EXISTS (SELECT 1 FROM tag_hierarchy th JOIN tags p ON p.id = th.parent_tag_id
                          WHERE th.child_tag_id = t.id AND p.name NOT IN ({marks}))
    """, sorted(FORMAT_EXCLUSIVE) * 2)
    roots = {_col(r, 'name', 0): _col(r, 'id', 1) for r in cursor.fetchall()}
    _topic_root_cache = {n: i for n, i in roots.items() if n not in NON_TOPIC_ROOTS | {OTHER_TAG}}
    return _topic_root_cache


_other_tag_id_cache = None


def _other_tag_id(cursor):
    """Id of the event keyword `Other`, or None."""
    global _other_tag_id_cache
    if _other_tag_id_cache is None:
        cursor.execute("SELECT id FROM tags WHERE name = 'Other' AND scope = 'event'")
        row = cursor.fetchone()
        _other_tag_id_cache = _col(row, 'id', 0) if row else None
    return _other_tag_id_cache


def _with_type_topic(cursor, event_type, tag_ids, blocked):
    """`tag_ids` where an event without a topic takes the one its type names
    (tag_facets.TYPE_TOPIC), and `Other` stands only on events without a topic."""
    from tag_facets import TYPE_TOPIC, type_topic
    other = _other_tag_id(cursor)
    if event_type not in TYPE_TOPIC and other not in tag_ids:
        return tag_ids
    roots = topic_roots(cursor)
    names = {i: n for n, i in roots.items()}
    topic = type_topic({names[i] for i in tag_ids if i in names}, event_type, roots,
                       {names[i] for i in blocked if i in names})
    if topic:
        tag_ids = tag_ids | {roots[topic]}
    return tag_ids - {other} if tag_ids & set(names) else tag_ids


def sync_type_topics(cursor, event_ids=None, apply=True):
    """Apply _with_type_topic to every active event, or to `event_ids`.

    Event types are assigned after the merge (/classify-event-types), so the
    writer cannot see the type of a new event; scripts/sync_format_tags.py runs
    this once types are in. Returns ([(event_id, topic)], [ids that lost a stale
    Other]). Caller holds the write lock and commits."""
    from tag_facets import TYPE_TOPIC
    roots, other = topic_roots(cursor), _other_tag_id(cursor)
    if not roots:
        return [], []
    scope, params = '', []
    if event_ids is not None:
        event_ids = sorted(set(event_ids))
        if not event_ids:
            return [], []
        scope, params = ' AND e.id IN (%s)' % ','.join(['%s'] * len(event_ids)), event_ids
    root_ids = sorted(roots.values())
    marks = ','.join(['%s'] * len(root_ids))
    held = ("EXISTS (SELECT 1 FROM event_tags et WHERE et.event_id = e.id "
            f"AND et.tag_id IN ({marks}))")
    filled = []
    for event_type, topic in TYPE_TOPIC.items():
        if topic not in roots:
            continue
        cursor.execute(
            "SELECT e.id FROM events e WHERE e.archived = 0 AND e.suppressed = 0 AND e.event_type = %s"
            f"{scope} AND NOT {held} AND NOT EXISTS (SELECT 1 FROM event_tag_blocks b "
            "WHERE b.event_id = e.id AND b.tag_id = %s) ORDER BY e.id",
            [event_type, *params, *root_ids, roots[topic]])
        filled += [(_col(r, 'id', 0), topic) for r in cursor.fetchall()]
    if apply and filled:
        cursor.executemany("INSERT IGNORE INTO event_tags (event_id, tag_id) VALUES (%s, %s)",
                           [(event_id, roots[topic]) for event_id, topic in filled])
    cursor.execute(
        "SELECT e.id FROM events e JOIN event_tags o ON o.event_id = e.id AND o.tag_id = %s "
        f"WHERE e.archived = 0 AND e.suppressed = 0{scope} AND {held} ORDER BY e.id",
        [other, *params, *root_ids])
    stale = [_col(r, 'id', 0) for r in cursor.fetchall()]
    if apply and stale:
        cursor.executemany("DELETE FROM event_tags WHERE event_id = %s AND tag_id = %s",
                           [(event_id, other) for event_id in stale])
    return filled, stale


def sync_event_format_tags(cursor, event_id, blocked=None):
    """Make one event's Format membership exactly what its event_type implies.

    Format-exclusive rows (root, categories, exclusive leaves) not implied by
    event_type are removed, wherever they came from (crawl history, topic
    edges); the implied leaf/category/root are added unless blocked. Shared
    leaves are never removed here (content membership); only the union leaves
    (tag_facets.UNION_LEAVES) are added for their type, while Workshop, Reading, ...
    topic chips stay content-only (BL23), matching scripts/sync_format_tags.py.
    An event without a topic also takes the one its type names (_with_type_topic).
    A merge therefore no longer drops or re-derives the Format mirror between
    pipeline syncs.
    """
    if blocked is None:
        cursor.execute("SELECT tag_id FROM event_tag_blocks WHERE event_id = %s", (event_id,))
        blocked = {_col(row, 'tag_id', 0) for row in cursor.fetchall()}
    cursor.execute("SELECT tag_id FROM event_tags WHERE event_id = %s", (event_id,))
    current = {_col(row, 'tag_id', 0) for row in cursor.fetchall()}
    _write_event_tags(cursor, event_id, current,
                      _with_format_tags(cursor, event_id, current, blocked))


def _with_format_tags(cursor, event_id, tag_ids, blocked):
    """`tag_ids` with the Format membership of sync_event_format_tags, and the
    topic of the event's type when it holds none (_with_type_topic)."""
    from tag_facets import FORMAT_EXCLUSIVE, format_membership
    ids = _format_tag_ids(cursor)
    if not ids:
        return tag_ids
    cursor.execute("SELECT event_type FROM events WHERE id = %s", (event_id,))
    row = cursor.fetchone()
    event_type = _col(row, 'event_type', 0) if row else None
    implied = {ids[n] for n in format_membership(event_type) if n in ids}
    exclusive = {ids[n] for n in FORMAT_EXCLUSIVE if n in ids}
    return _with_type_topic(cursor, event_type,
                            (tag_ids - exclusive) | (implied - set(blocked)), set(blocked))


def is_country_flag_emoji(s):
    """True if s is composed solely of regional-indicator symbols (U+1F1E6–
    U+1F1FF), i.e. a country-flag emoji. These have no glyphs in Windows' system
    emoji font, so the frontend swaps them for `alt_emoji` (Utils.resolveDisplayEmoji).
    Mirrors the JS `isCountryFlagEmoji`."""
    if not s or len(s) < 2:
        return False
    return all(0x1F1E6 <= ord(ch) <= 0x1F1FF for ch in s)


def get_tag_hierarchy_for_export(cursor):
    """Get tag hierarchy data formatted for JSON export.

    Returns (tags_list, keywords_list) where:
      - tags_list: list of dicts with name, parents, and optional emoji/quickFilter/order
      - keywords_list: list of keyword tag names
    """
    # Get all tags with type='tag' and their parents
    cursor.execute("""
        SELECT t.id, t.name, t.emoji, t.is_quick_filter, t.display_order, t.alt_emoji, t.scope
        FROM tags t
        WHERE t.type = 'tag'
        ORDER BY t.display_order IS NULL, t.display_order, t.name
    """)
    tag_rows = cursor.fetchall()

    # Get all hierarchy edges
    cursor.execute("""
        SELECT IF(p.scope='venue',CONCAT('venue:',p.name),p.name) AS parent_name, IF(c.scope='venue',CONCAT('venue:',c.name),c.name) AS child_name
        FROM tag_hierarchy th
        JOIN tags p ON th.parent_tag_id = p.id
        JOIN tags c ON th.child_tag_id = c.id
        WHERE p.scope=c.scope AND p.type='tag' AND c.type='tag'
    """)
    edges = cursor.fetchall()

    # Build parent map: tag_name -> [parent_names]
    parents_of = {}
    for row in edges:
        parent_name = _col(row, 'parent_name', 0)
        child_name = _col(row, 'child_name', 1)
        parents_of.setdefault(child_name, []).append(parent_name)

    from tag_scopes import public_tag_key

    # Build tags list
    tags_list = []
    for row in tag_rows:
        scope = _col(row, 'scope', 6)
        display_name = _col(row, 'name', 1)
        name = public_tag_key(display_name, scope)
        emoji = _col(row, 'emoji', 2)
        is_quick_filter = _col(row, 'is_quick_filter', 3)
        display_order = _col(row, 'display_order', 4)
        alt_emoji = _col(row, 'alt_emoji', 5)

        entry = {'name': name, 'display_name': display_name, 'scope': scope}
        parents = parents_of.get(name, [])
        entry['parents'] = sorted(parents)
        if emoji:
            entry['emoji'] = emoji
        # alt_emoji is only a Windows fallback for flag emoji (which render as
        # letter boxes there) — pointless to ship otherwise.
        if alt_emoji and is_country_flag_emoji(emoji):
            entry['alt_emoji'] = alt_emoji
        if is_quick_filter:
            entry['quickFilter'] = True
        if display_order is not None:
            entry['order'] = display_order
        tags_list.append(entry)

    return tags_list
