"""
Event Processing Pipeline

Orchestrates the complete event processing workflow:

1. Crawl - Query websites table, crawl due sites, store in crawl_results
2. Extract - Queue source packets for the running agent; validate its structured results
3. Process - Parse responses, enrich with location data, store in crawl_events
4. Detail Crawl - Crawl individual event URLs for missing descriptions
5. Merge - Deduplicate crawl_events into final events table
6. Export - Generate JSON files from events table for website
7. Upload - Send the changed JSON files to the web server over SSH

Usage:
    python main.py                     # Process all websites due for crawling
    python main.py --ids 941           # Process specific website ID(s)
    python main.py --ids 941,942,943   # Process multiple website IDs
    python main.py --limit 5           # Only crawl first 5 websites due
"""

import argparse
import asyncio
import os
import sys
import time
from datetime import datetime

# Force unbuffered stdout so pipeline progress is visible in real time,
# even when output is redirected to a file (line_buffering alone only works for TTYs)
if not os.environ.get('PYTHONUNBUFFERED'):
    sys.stdout.reconfigure(write_through=True)
    sys.stderr.reconfigure(write_through=True)

import logging_utils
logging_utils.install()  # Prefix every log line with a timestamp for profiling

import db
# Pipeline sessions (and the helpers/subprocesses they spawn) get a looser
# per-statement limit than ad-hoc scripts; an explicit env value still wins.
os.environ.setdefault(db.MAX_STATEMENT_TIME_ENV, str(db.PIPELINE_MAX_STATEMENT_TIME))
import crawler
import site_profiles
from crawler import get_browser_key
import extractor
import agent_extraction
import agent_run
from pathlib import Path
import shlex
import processor
import merger
import exporter
import page_data
import uploader
import frequency_analyzer
import dblock
from preflight import run_disk_preflight

# Number of concurrent workers for crawling, extraction, and detail crawling
NUM_WORKERS = 10

# Publish-lock acquisition: each attempt blocks up to dblock.DEFAULT_TIMEOUT
# (600s); retry a few times before giving up so a busy-but-progressing
# concurrent session doesn't strand this run's merge.
PUBLISH_LOCK_ATTEMPTS = 3

# Custom-fetch plugins run in threads (crawler.run_custom_fetcher)
# and never touch the browser, so a long one (queens_complete ~6
# min) with every other worker finished is not a wedge. While ONLY
# plugin fetches are in flight the Step 2 watchdog waits longer before
# aborting — still bounded, since a hung plugin would otherwise
# hang the run.
PLUGIN_STALL_TIMEOUT = 1800


def crawl_idle_seconds(last_site_finished, now=None):
    """Seconds since the Step 2 crawl last made progress.

    Progress is a site finishing OR any browser fetch returning
    (crawler.last_crawl_progress): a slow many-URL site is not a wedge, while a
    wedged browser stops both clocks.
    """
    now = time.monotonic() if now is None else now
    return now - max(last_site_finished, crawler.last_crawl_progress())


def reconcile_stale_pending_crawls(cursor, connection, exclude_ids=(),
                                   hours=db.STALE_PENDING_CRAWL_HOURS):
    """Step 0: fail crawl_results a dead process left 'pending'; return the count.

    A watchdog cancel is recorded by crawler._mark_crawl_cancelled, but a
    SIGKILLed or crashed run runs no exception path, and get_incomplete_crawl_results
    never retries 'pending', so such rows sat in limbo forever. Safe against a
    live run: this executes inside agent_run.singleton(), so no other local
    crawl/resume is in flight, and the age gate (re-checked by the UPDATE) leaves
    any attempt younger than `hours` alone. A paused agent run never binds a
    'pending' row (its run.json lists only crawled/extracted/processed ids), and
    on --resume the run's own ids are excluded outright. Housekeeping only: a
    lock timeout or DB error is reported and the run continues.
    """
    try:
        stale = db.find_stale_pending_crawl_results(cursor, hours, exclude_ids)
        if not stale:
            return 0
        with dblock.write_lock(connection, label='stale_pending_crawls'):
            changed = db.fail_stale_pending_crawl_results(
                cursor, connection, [row[0] for row in stale], hours)
    except Exception as exc:
        print(f"  ! Could not reconcile stale pending crawl results ({type(exc).__name__}: {exc})")
        return 0
    sites = sorted({row[1] for row in stale if row[1] is not None})
    print(f"  - Marked {changed} abandoned crawl result(s) failed (pending > {hours}h): "
          f"cr {', '.join(str(row[0]) for row in stale[:10])}"
          f"{' ...' if len(stale) > 10 else ''} (websites {', '.join(map(str, sites[:10]))}"
          f"{' ...' if len(sites) > 10 else ''})")
    return changed


def acquire_publish_lock(connection, attempts=PUBLISH_LOCK_ATTEMPTS,
                         timeout=dblock.DEFAULT_TIMEOUT):
    """Acquire the advisory write lock for the merge→export→upload tail.

    Blocks up to `timeout` seconds per attempt, `attempts` times, printing who
    holds the lock between attempts. The lock is MySQL-connection-scoped, so
    closing `connection` releases it on every exit path. Returns True/False.
    """
    for attempt in range(1, attempts + 1):
        if dblock.acquire(connection, timeout, label="run_pipeline"):
            return True
        holder = dblock.acquired_by(connection)
        more = "; retrying..." if attempt < attempts else ""
        print(f"  Write lock busy (held by {holder or 'another session'}) — "
              f"attempt {attempt}/{attempts} timed out after {timeout}s{more}")
    return False


def refresh_detail_skips(cursor, state, work_dir):
    """Reopen only saved canonical-completeness skips whose evidence changed.

    Completed detail responses are never reapplied, and a changed environment
    cap cannot expand the original deferred tail. The same check runs again
    under the publishing lock to close the last read/write race.
    """
    if 'detail_candidates' in state and 'detail_known_complete_skips' not in state:
        raise ValueError(
            'Saved detail plan predates canonical identity revalidation and has no skip '
            'provenance; start a fresh run. Original candidates and extraction responses '
            'are preserved; the old capped tail cannot safely reconstruct those skips.')
    existing = {row[0] for row in state.get('detail_candidates', [])}
    skipped = [ce_id for ce_id in state.get('detail_known_complete_skips', [])
               if ce_id not in existing]
    if not skipped:
        return False
    current = db.get_detail_crawl_candidates(
        cursor, website_ids=state['website_ids'], crawl_event_ids=skipped)
    additions = [row for row in current if row[0] not in existing]
    if not additions:
        return False
    if state.get('details_complete'):
        state['detail_completed_ids'] = sorted(existing)
    state['detail_candidates'].extend(additions)
    state['details_complete'] = False
    state['phase'] = 'details'
    agent_run.save(work_dir, state)
    print(f"  Reopened {len(additions)} detail fetches after canonical identity changed")
    return True


def run_public_dataset_export(cursor, force=False):
    """Public NDJSON dataset export → upload to public_html/exports/.

    The automatic weekly run was disabled 2026-09-12: the publish tail no
    longer calls this. It is only reached via `main.py --export-dataset`
    (force=True). The 7-day gate on the newest local dated snapshot in
    exports/ is kept for a future re-enable.
    """
    if not force and not exporter.should_export_public_dataset():
        return True

    print("  Weekly public dataset export is due — generating NDJSON snapshots...")
    stats = exporter.export_public_datasets(cursor)
    success = uploader.upload_public_dataset(
        stats['upcoming']['path'], stats['past']['path'], stats['manifest_path'])
    if success:
        print(f"\n✓ Public datasets uploaded ({stats['upcoming']['events']} upcoming, "
              f"{stats['past']['events']} past events)\n")
    else:
        # The dated upcoming snapshot is the scheduling state — discard it so
        # the gate stays open and the next pipeline run retries.
        os.remove(stats['upcoming']['path'])
        print("\n✗ Public dataset upload failed — snapshot discarded; "
              "will retry on the next pipeline run\n")
    return success


def run_export_dataset_only():
    """Standalone forced public dataset export (main.py --export-dataset)."""
    if not run_disk_preflight():
        return False
    connection = db.create_connection()
    if not connection:
        print("Failed to connect to database")
        return False
    cursor = connection.cursor(buffered=True)
    try:
        return run_public_dataset_export(cursor, force=True)
    finally:
        cursor.close()
        connection.close()


def resume_command(work_dir):
    return f"./venv/bin/python pipeline/main.py --resume {shlex.quote(str(work_dir))}"


def report_agent_pending(work_dir):
    print("\nPIPELINE WAITING FOR AGENT EXTRACTION (exit 2)")
    print(f"Review pending packets: ./venv/bin/python pipeline/agent_extraction.py status --work-dir {shlex.quote(str(work_dir))}")
    print(f"After submitting complete responses, continue: {resume_command(work_dir)}")
    print("Processing/publication will continue only after required responses validate.")
    return None


def retire_ineligible_retries(work_dir, state, results):
    """Retire legacy failed fetches after verifying the saved source snapshot.

    Keep their IDs/reasons for run reporting and leave DB content/status intact.
    These are crawl failures, never accepted zero-event extractions.
    """
    rejected = [row for row in results if row.get('retry_exclusion_reason')]
    if not rejected:
        return results
    kept = [row for row in results if not row.get('retry_exclusion_reason')]
    retired = state.setdefault('retired_retries', [])
    for row in rejected:
        record = {key: row[key] for key in ('crawl_result_id', 'website_id', 'name',
                                            'source_hash', 'retry_exclusion_reason')}
        retired.append(record)
        print(f"  Retiring failed retry cr{row['crawl_result_id']} ({row['name']}): "
              f"{row['retry_exclusion_reason']}; original failure preserved")
    state['crawl_result_ids'] = [row['crawl_result_id'] for row in kept]
    state['source_hashes'] = {str(row['crawl_result_id']): row['source_hash'] for row in kept}
    state['website_ids'] = sorted({row['website_id'] for row in kept})
    agent_run.save(work_dir, state)
    return kept


def isolate_failed_extractions(cursor, work_dir, state, failed, saved_results):
    """Drop websites with a FAILED extraction, and all their crawl results, from the run.

    `extractor.extract_events` returning False has already stored the row as
    status='failed' with its content intact (retried by a later run). Before
    2026-10-06 one such row stopped processing and publication for every site
    in the run (w6019's empty Luma feed blocked 21 other IG sites). Now only
    that WEBSITE leaves this run's scope: none of its crawl results is
    processed, merged, archived against or detail-crawled here, so the failure
    stays fail-closed for it (a failed row never enters _ws_latest, and as the
    newest attempt in `db.build_archival_temps`' _ws_crawl_state it holds the
    site's future events in other runs' archival too). Its sibling rows from
    this run (e.g. a Picnob bundle) keep their DB status and are picked up as
    incomplete results by the next run that includes the site. Exceptions
    (invalid agent responses, changed sources, DB errors) are NOT isolated —
    they still stop the run.

    Returns (remaining website_ids, ids of the websites removed).
    """
    failed_sites = {row['website_id'] for row in failed}
    failed_ids = {row['crawl_result_id'] for row in saved_results
                  if row['website_id'] in failed_sites}
    failed_ids |= {row['crawl_result_id'] for row in failed}
    records = state.setdefault('isolated_extraction_failures', [])
    for row in failed:
        cursor.execute("SELECT error_message FROM crawl_results WHERE id = %s",
                       (row['crawl_result_id'],))
        found = cursor.fetchone()
        records.append({'crawl_result_id': row['crawl_result_id'],
                        'website_id': row['website_id'], 'name': row['name'],
                        'error': (found[0] if found else None) or 'extraction failed'})
    state['crawl_result_ids'] = [i for i in state['crawl_result_ids'] if i not in failed_ids]
    state['source_hashes'] = {k: v for k, v in state['source_hashes'].items()
                              if int(k) not in failed_ids}
    state['website_ids'] = [w for w in state['website_ids'] if w not in failed_sites]
    agent_run.save(work_dir, state)
    return state['website_ids'], failed_sites


def report_isolated_failures(state):
    """Print the extraction failures isolated from this run; True if any."""
    isolated = state.get('isolated_extraction_failures') or []
    if not isolated:
        return False
    print(f"\n✗ {len(isolated)} crawl result(s) FAILED extraction and were excluded from "
          f"this run (their websites were not merged or archived):")
    for row in isolated:
        print(f"    cr{row['crawl_result_id']} w{row['website_id']} {row['name']}: {row['error']}")
    ids = ','.join(str(i) for i in sorted({row['website_id'] for row in isolated}))
    print(f"  Fix the cause, then rerun those sites: ./venv/bin/python pipeline/main.py "
          f"--work-dir .scratch/<run>/extraction --ids {ids}")
    return True


async def run_pipeline(website_ids=None, limit=None, *, work_dir=None, resume=False,
                       allow_event_drop=False):
    """Run one resumable phase. None means agent work is pending (CLI exit 2)."""
    if not run_disk_preflight():
        return False
    with agent_run.singleton():
        return await _run_pipeline(website_ids, limit, work_dir=work_dir, resume=resume,
                                   allow_event_drop=allow_event_drop)


def _start_run(work_dir, website_ids):
    """Create the durable state of a new run."""
    if (work_dir / 'run.json').exists():
        raise ValueError(f'Run already exists; use --resume {work_dir}')
    state = {'version': 1, 'city': os.environ.get('FOMO_CITY', 'nyc'),
             'reference_date': datetime.now().date().isoformat(),
             'prompt_snapshot': agent_extraction.snapshot_prompts(extractor.prompt_templates()),
             'phase': 'crawling', 'website_ids': website_ids}
    agent_run.save(work_dir, state)
    return state


def _print_incomplete_status(results, action_needed):
    """Print status summary for a list of incomplete results."""
    retry_count = sum(1 for r in results if r.get('original_status') == 'failed')
    incomplete_count = len(results) - retry_count
    status_parts = []
    if incomplete_count:
        status_parts.append(f"{incomplete_count} incomplete")
    if retry_count:
        status_parts.append(f"{retry_count} failed retries")
    print(f"  - {len(results)} need {action_needed} ({', '.join(status_parts)})")
    for r in results:
        suffix = " [retry]" if r.get('original_status') == 'failed' else ""
        print(f"      {r['name']} (run: {r['run_date']}){suffix}")


def _with_status(results, status):
    return [r for r in results if r['status'] == status]


def _report_unfinished_work(cursor, incomplete_results, website_ids):
    """Step 0: list stored results this run will pick up."""
    if incomplete_results:
        print(f"Found {len(incomplete_results)} crawl result(s) to process:")
        for status, action_needed in (('crawled', 'extraction'), ('extracted', 'processing')):
            results = _with_status(incomplete_results, status)
            if results:
                _print_incomplete_status(results, action_needed)
    else:
        print("No incomplete crawl results found.")

    # Stranded merges: extraction/processing succeeded in a prior run but the
    # merge tail never ran (interrupted run or lost lock race). This run's
    # merge picks them up automatically — surfacing them here so a sudden
    # batch of "old" events in the merge isn't a surprise.
    stranded = db.get_stranded_merge_summary(cursor, website_ids=website_ids)
    if stranded:
        total_unmerged = sum(r[4] for r in stranded)
        print(f"  - {len(stranded)} processed crawl result(s) from prior runs still have "
              f"{total_unmerged} unmerged event(s) — this run's merge will include them:")
        for cr_id, w_id, w_name, processed_at, n in stranded[:10]:
            print(f"      cr={cr_id} w={w_id} {w_name} (processed {processed_at}, {n} unmerged)")
        if len(stranded) > 10:
            print(f"      ... and {len(stranded) - 10} more")


def _crawled_here(website):
    """False when all of a site's URLs are handled out-of-band (Instagram via /picnob-scrape)."""
    return not site_profiles.all_skip([u['url'] if isinstance(u, dict) else u for u in website['urls']])


def _select_websites(cursor, website_ids, limit, incomplete_results):
    """Step 1: (websites to crawl, stored results that stay in this run's scope)."""
    websites = db.get_websites_due_for_crawling(cursor, website_ids)
    # Automatic runs finish stored crawls first. Explicit --ids retains its
    # force-recrawl contract (needed after a crawl/source fix); the new run
    # supersedes that site's old web captures in this extraction scope.
    # Separately ingested captures are independent of the web crawl.
    pending_website_ids = {r['website_id'] for r in incomplete_results}
    if not website_ids:
        websites = [w for w in websites if w['id'] not in pending_website_ids]
    if limit and len(websites) > limit:
        # Sites whose URLs are ALL handled out-of-band (Instagram via
        # /picnob-scrape) are skipped by the crawler anyway, so they must
        # not consume the bounded budget: on 2026-09-20 they took 136 of
        # 180 slots (2,478 enabled IG-only sites sort oldest-first) and
        # only 44 real sites were crawled. Explicit --ids is unaffected.
        crawlable = [w for w in websites if _crawled_here(w)]
        if len(crawlable) != len(websites):
            print(f"Found {len(websites)} website(s) due; {len(websites) - len(crawlable)} are "
                  f"out-of-band-only (Instagram) and excluded from the --limit budget")
        websites = crawlable
    if limit and len(websites) > limit:
        print(f"Found {len(websites)} website(s) due, limiting to {limit}")
        websites = websites[:limit]
    elif website_ids:
        print(f"Found {len(websites)} website(s) matching specified IDs")
    else:
        print(f"Found {len(websites)} website(s) due for crawling")
    if website_ids:
        # A site whose URLs are ALL handled out-of-band (Instagram via
        # /picnob-scrape) is never recrawled here, so its stored 'crawled'
        # rows must stay in scope: `--ids <ig sites>` is exactly how those
        # ingested rows get extracted. Dropping them left 20 of 22 picnob
        # bundles stranded as 'crawled' on 2026-09-17.
        recrawling = {w['id'] for w in websites if _crawled_here(w)}
        # Mixed web/Instagram sites are recrawled too, but the crawler
        # skips their Instagram URL. Keep imported Picnob bundles using
        # the same filename partition as the coverage-drop report.
        incomplete_results = [r for r in incomplete_results
                              if r['website_id'] not in recrawling
                              or (r.get('filename') or '').startswith('picnob_')]
    return websites, incomplete_results


async def crawl_websites(websites, crawl_run_id):
    """Step 2: crawl the websites; returns [(crawl_result_id, website)] for those stored."""
    # Group websites by browser settings so each group shares a browser instance
    website_batches = {}
    for website in websites:
        key = get_browser_key(website)
        website_batches.setdefault(key, []).append(website)

    crawl_results = []
    for (text_mode, light_mode, use_stealth, headed, user_agent), batch_websites in website_batches.items():
        if len(website_batches) > 1:
            stealth_str = ", stealth=True" if use_stealth else ""
            headed_str = ", headed=True" if headed and not use_stealth else ""
            ua_str = ", user_agent=..." if user_agent else ""
            print(f"\n  Batch: text_mode={text_mode}, light_mode={light_mode}{stealth_str}{headed_str}{ua_str} ({len(batch_websites)} sites)")

        browser_config = crawler.get_browser_config(text_mode=text_mode, light_mode=light_mode, use_stealth=use_stealth, headed=headed, user_agent=user_agent)
        crawl_results.extend(await _crawl_batch(browser_config, batch_websites, crawl_run_id))
    return crawl_results


async def _crawl_batch(browser_config, websites, crawl_run_id):
    """Crawl one browser-settings group with NUM_WORKERS concurrent workers.

    Stall protection: a single wedged site can hang Playwright's shared browser
    and poison it for every queued worker (see crawler.gather_with_watchdog).
    The watchdog kills the browser so the batch aborts instead of hanging the
    whole pipeline. Workers append to a shared list as they finish, so an abort
    keeps already-completed crawls.
    """
    heartbeat = {'last': time.monotonic(), 'active': 0}
    batch_results = []

    def stall_limit():
        plugin_only = (heartbeat['active'] > 0 and
                       crawler.custom_fetches_in_flight() >= heartbeat['active'])
        return PLUGIN_STALL_TIMEOUT if plugin_only else crawler.STALL_TIMEOUT

    def on_stall(idle):
        print(
            f"  ⚠️ WATCHDOG: crawl stalled — no progress for "
            f"{int(idle)}s ({len(batch_results)}/{len(websites)} done). "
            f"Killing wedged browser and aborting this batch."
        )
        processor._kill_crawl_browsers()

    try:
        async with processor.managed_crawler(browser_config) as web_crawler:
            # Worker pool pattern: maintain N concurrent crawlers at all times
            queue = asyncio.Queue()
            for website in websites:
                await queue.put(website)

            async def worker():
                """Worker that continuously pulls from queue until empty."""
                while True:
                    try:
                        website = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break

                    conn = db.create_connection()
                    if not conn:
                        print(f"    - {website['name']} (w{website['id']}) not crawled: "
                              f"no database connection. It stays due.")
                        queue.task_done()
                        continue
                    cur = conn.cursor(buffered=True)
                    heartbeat['active'] += 1
                    try:
                        result_id = await crawler.crawl_website(
                            web_crawler, website, cur, conn, crawl_run_id
                        )
                        if result_id:
                            batch_results.append((result_id, website))
                    except Exception as e:
                        print(f"    - Error crawling {website['name']}: {e}")
                    finally:
                        heartbeat['active'] -= 1
                        heartbeat['last'] = time.monotonic()
                        cur.close()
                        conn.close()
                        queue.task_done()

            try:
                await crawler.gather_with_watchdog(
                    [worker() for _ in range(NUM_WORKERS)],
                    idle_seconds=lambda: crawl_idle_seconds(heartbeat['last']),
                    on_stall=on_stall, stall_limit=stall_limit)
            except (crawler.CrawlStalled, asyncio.CancelledError):
                print("  Crawl batch aborted; continuing with remaining batches.")
    except Exception as e:
        # managed_crawler bounds startup/teardown (and SIGKILLs a wedged
        # browser); this catches a re-raised startup failure so remaining
        # batches still run.
        print(f"  Crawl batch error ({type(e).__name__}: {e}); continuing with remaining batches.")
    return batch_results


async def _extract_listings(cursor, connection, saved_results):
    """Step 3: prepare or apply extraction packets for every 'crawled' result.

    Returns (extracted, failed, pending, errors): results now extracted; results
    whose extraction failed (extract_events returned False: isolated, not fatal);
    AgentExtractionPending exceptions; and crawl-result ids that must stop the run.
    """
    extracted, failed, pending, errors = [], [], [], []
    # Extraction now does local file I/O and validation. Serialize DB mutation
    # while independently reviewable requests accumulate across all websites.
    for item in saved_results:
        if item['status'] != 'crawled':
            continue
        try:
            with dblock.write_lock(connection, label='agent_extraction'):
                connection.commit()
                current = agent_run.read_results(cursor, [item['crawl_result_id']])
                if current[0]['source_hash'] != item['source_hash']:
                    raise ValueError('Crawl source/context changed while preparing extraction')
                success = await extractor.extract_events(
                    cursor, connection, item['crawl_result_id'], item['name'], item['notes'],
                    use_vision=item.get('use_vision', False))
            (extracted if success else failed).append(item)
        except agent_extraction.AgentExtractionPending as exc:
            connection.rollback()
            pending.append(exc)
        except Exception as exc:
            connection.rollback()
            errors.append(item['crawl_result_id'])
            print(f"  Extraction error for {item['name']}: {exc}")
    return extracted, failed, pending, errors


def _process_responses(cursor, connection, state, incomplete_extracted, extracted_results, run_date_str):
    """Step 4: turn extracted responses into crawl_events; returns the event count."""
    total_events = 0

    # Build the per-run processing context ONCE and thread it through every
    # process_events call — locations/websites/tag data are immutable during
    # Step 4, so this avoids rebuilding all of them per crawl_result.
    context = dict(locations_map=None, websites_map=None, tag_context=None)
    if incomplete_extracted or extracted_results:
        context = dict(locations_map=processor.build_locations_map(cursor),
                       websites_map=processor.build_websites_map(cursor),
                       tag_context=processor.load_tag_context(cursor))

    def process(result, result_run_date_str):
        nonlocal total_events
        event_count = processor.process_events(
            cursor, connection, result['crawl_result_id'], result['name'], result_run_date_str, **context)
        total_events += event_count
        print(f"    - {event_count} events processed")

    with dblock.write_lock(connection, label='agent_pipeline_process'):
        connection.commit()
        agent_run.verify_sources(state, agent_run.read_results(cursor, state['crawl_result_ids']))
        # First, process incomplete 'extracted' results from previous runs
        if incomplete_extracted:
            print(f"\n  Processing {len(incomplete_extracted)} incomplete 'extracted' result(s)...")
            for r in incomplete_extracted:
                print(f"  Processing {r['name']} (from {r['run_date']})...")
                # Use the run date from the original crawl
                process(r, r['run_date'].strftime('%Y%m%d'))

        # Then process newly extracted results
        for r in extracted_results:
            print(f"  Processing {r['name']}...")
            process(r, r['run_date'].strftime('%Y%m%d') if r.get('run_date') else run_date_str)

        processed_results = agent_run.read_results(cursor, state['crawl_result_ids'])
        if any(r['status'] != 'processed' for r in processed_results):
            raise ValueError('Processing did not finish every saved crawl result; publication stopped')
    return total_events


async def _crawl_details(cursor, connection, state, work_dir):
    """Step 5: detail-crawl individual event URLs for missing descriptions.

    Returns the number crawled. Raises AgentExtractionPending when packets
    still need review; the saved candidates and sources survive for a resume.
    """
    if 'detail_candidates' not in state:
        state['detail_known_complete_skips'] = []
        state['detail_candidates'] = (db.get_detail_crawl_candidates(
            cursor, website_ids=state['website_ids'],
            known_complete_skips=state['detail_known_complete_skips'])
                                      if state['website_ids'] else [])
        state['phase'] = 'details'
        agent_run.save(work_dir, state)
    connection.commit()  # See corrections committed while extraction was reviewed.
    refresh_detail_skips(cursor, state, work_dir)
    completed_details = set(state.get('detail_completed_ids', []))
    candidates = [row for row in state['detail_candidates'] if row[0] not in completed_details]
    if candidates and not state.get('details_complete'):
        detail_crawled = await processor.crawl_event_details(
            cursor, connection, candidates, NUM_WORKERS, extraction_dir=work_dir)
    else:
        print("  No pending detail extraction")
        detail_crawled = 0
    state['details_complete'] = True
    state['detail_completed_ids'] = sorted(row[0] for row in state['detail_candidates'])
    agent_run.save(work_dir, state)
    return detail_crawled


def _print_coverage_drops(cursor, crawl_run_id):
    """Relative-drop detector: a partial crawl (a cold-start/hydration race
    on the first URL, a CF challenge, an extraction outage) stores as
    'processed' and looks healthy — only the count against the previous
    crawl gives it away. REPORT ONLY: ~1 in 5 hits is a legitimate drop
    (season ended, calendar cleared), so this must never fail closed."""
    try:
        drops = db.get_coverage_drop_report(cursor, crawl_run_id=crawl_run_id)
        for line in db.format_coverage_drop_report(drops):
            print(line)
    except Exception as e:
        print(f"  (coverage-drop check skipped: {e})")


async def _run_pipeline(website_ids=None, limit=None, *, work_dir=None, resume=False,
                        allow_event_drop=False):
    """Execute the complete event processing pipeline.

    Args:
        website_ids: Optional list of website IDs to process. If None, processes
                     all websites due for crawling based on crawl_frequency.
        limit: Optional maximum number of websites to crawl.
        work_dir: Durable agent requests, responses, and run scope.
        resume: Continue exact saved crawl IDs without crawling listing pages again.
        allow_event_drop: Publish even if the export lost many events (see run_publish_tail).
    """
    work_dir = Path(work_dir or agent_run.new_work_dir()).resolve()
    if resume:
        state = agent_run.load(work_dir)
        website_ids = state['website_ids']
        if state['phase'] == 'complete':
            print(f'Agent pipeline already completed: {work_dir}')
            report_isolated_failures(state)
            return True
    else:
        state = _start_run(work_dir, website_ids)
    agent_extraction.configure(work_dir)
    if resume and 'prompt_snapshot' not in state:
        print('Legacy run has no prompt snapshot; instruction edits may invalidate packets.')
    print(f'Agent extraction workspace: {work_dir}')
    timer = logging_utils.StepTimer()

    def print_elapsed():
        result = timer.stop()
        if result is not None:
            name, elapsed = result
            print(f"  {name} took {logging_utils.format_duration(elapsed)}")

    def step(title):
        """Print a step header, reporting how long the previous step took."""
        print_elapsed()
        print(f"\n{'='*60}")
        print(title)
        print(f"{'='*60}")
        timer.start(title)

    print(f"{'='*60}")
    print("EVENT PROCESSING PIPELINE")
    if website_ids:
        print(f"  Filtering to website IDs: {', '.join(map(str, website_ids))}")
    print(f"{'='*60}\n")

    # Connect to database
    connection = db.create_connection()
    if not connection:
        print("Failed to connect to database")
        return False

    cursor = connection.cursor(buffered=True)

    try:
        # Check for incomplete crawl results first
        step("STEP 0: Checking for Incomplete Crawl Results")

        reconcile_stale_pending_crawls(
            cursor, connection,
            exclude_ids=(state.get('crawl_result_ids') or ()) if resume else ())

        if resume:
            saved_results = agent_run.read_results(cursor, state['crawl_result_ids'])
            agent_run.verify_sources(state, saved_results)
            saved_results = retire_ineligible_retries(work_dir, state, saved_results)
            website_ids = state['website_ids']
            incomplete_results = [r for r in saved_results if r['status'] in ('crawled', 'extracted')]
            if any(r['status'] not in ('crawled', 'extracted', 'processed') for r in saved_results):
                raise ValueError('Saved crawl results are not ready for extraction')
        else:
            incomplete_results = db.get_incomplete_crawl_results(cursor, website_ids=website_ids)
        _report_unfinished_work(cursor, incomplete_results, website_ids)

        # STEP 1: Get websites due for crawling
        step("STEP 1: Finding Websites Due for Crawling")

        if resume:
            websites = []
            print(f"Found 0 website(s) {'matching specified IDs' if website_ids else 'due for crawling'}")
        else:
            websites, incomplete_results = _select_websites(cursor, website_ids, limit, incomplete_results)
        incomplete_crawled = _with_status(incomplete_results, 'crawled')
        incomplete_extracted = _with_status(incomplete_results, 'extracted')

        if not (resume or websites or incomplete_results):
            print("\nNo websites need crawling and no incomplete results to process.")
            print("Pipeline completed (no work to do).")
            state.update(phase='complete', crawl_result_ids=[], source_hashes={})
            agent_run.save(work_dir, state)
            return True

        for w in websites:
            print(f"  - {w['name']} ({len(w['urls'])} URL(s))")

        # Create crawl run
        run_date = datetime.fromisoformat(state['reference_date']).date()
        run_date_str = run_date.strftime('%Y%m%d')
        if resume:
            crawl_run_id = state['crawl_run_id']
        else:
            with dblock.write_lock(connection, label='agent_pipeline_start'):
                crawl_run_id = db.get_or_create_crawl_run(cursor, connection, run_date)
        print(f"\nCrawl run ID: {crawl_run_id} ({run_date_str})")

        # STEP 2: Crawl websites
        step("STEP 2: Crawling Websites")
        crawl_results = await crawl_websites(websites, crawl_run_id)
        print(f"\n✓ Crawled {len(crawl_results)} website(s)\n")

        # Freeze exact crawl scope before any agent work. Resumes never query all
        # incomplete results or recrawl a listing page.
        if not resume:
            result_ids = sorted({r['crawl_result_id'] for r in incomplete_results}
                                | {crid for crid, _ in crawl_results})
            connection.commit()  # Refresh the snapshot after crawler worker commits.
            saved_results = agent_run.read_results(cursor, result_ids)
            website_ids = sorted({r['website_id'] for r in saved_results})
            state.update(crawl_run_id=crawl_run_id, crawl_result_ids=result_ids,
                         website_ids=website_ids,
                         source_hashes={str(r['crawl_result_id']): r['source_hash'] for r in saved_results},
                         phase='listing')
            agent_run.save(work_dir, state)

        if not saved_results:
            print('No successful crawl results to extract; publication skipped.')
            state['phase'] = 'crawl_failed' if websites else 'complete'
            agent_run.save(work_dir, state)
            return not bool(websites)

        step("STEP 3: Preparing / Applying Agent Extraction")
        extracted_results, failed_extractions, pending, errors = await _extract_listings(
            cursor, connection, saved_results)
        if errors:
            print(f"Extraction failed for crawl results {errors}; processing and publication stopped.")
            print(f"Repair the responses/source, then resume: {resume_command(work_dir)}")
            return False
        if failed_extractions:
            website_ids, failed_sites = isolate_failed_extractions(
                cursor, work_dir, state, failed_extractions, saved_results)
            report_isolated_failures(state)
            extracted_results = [r for r in extracted_results if r['website_id'] not in failed_sites]
            incomplete_extracted = [r for r in incomplete_extracted
                                    if r['website_id'] not in failed_sites]
            if not website_ids:
                # Never fall through to an unscoped publish (an empty website_ids
                # means "every website" to the merge).
                print("No website in this run extracted cleanly; processing and publication skipped.")
                return False
        if pending:
            return report_agent_pending(work_dir)
        print(f"\n✓ Extracted events from {len(extracted_results)} website(s)\n")

        # STEP 4: Process responses
        step("STEP 4: Processing Responses")

        # Refresh connection to see data committed by extract workers
        cursor.close()
        connection.close()
        fresh_connection = db.create_connection()
        if not fresh_connection:
            print("Failed to reconnect to database")
            return False
        connection = fresh_connection
        cursor = connection.cursor(buffered=True)
        total_events = _process_responses(
            cursor, connection, state, incomplete_extracted, extracted_results, run_date_str)
        print(f"\n✓ Processed {total_events} total events\n")

        # STEP 5: Detail-crawl individual event URLs for missing descriptions
        step("STEP 5: Crawling Event Details")
        try:
            detail_crawled = await _crawl_details(cursor, connection, state, work_dir)
        except agent_extraction.AgentExtractionPending:
            return report_agent_pending(work_dir)
        print(f"\n✓ Detail-crawled {detail_crawled} events\n")

        # Serialize the mutate-and-publish tail (merge → export → upload → freq) so a
        # concurrent session can't write events / publish at the same time. The lock is
        # MySQL-connection-scoped, so the `finally: connection.close()` below releases it
        # on every exit path (success, error, abort). See pipeline/dblock.py.
        if not acquire_publish_lock(connection):
            print(f"\n✗ Could not acquire DB write lock after {PUBLISH_LOCK_ATTEMPTS} attempts "
                  f"(~{PUBLISH_LOCK_ATTEMPTS * dblock.DEFAULT_TIMEOUT // 60} min). Another session "
                  f"is publishing — aborting before merge to avoid a write conflict.\n"
                  f"  Crawled+extracted data is saved. Finish the merge/export/upload later with:\n"
                  f"    {resume_command(work_dir)}\n")
            return False

        # Validate crawl identity again under the publishing lock; another session
        # may have changed source rows while the agent reviewed its packets.
        connection.commit()
        agent_run.verify_sources(state, agent_run.read_results(cursor, state['crawl_result_ids']))
        if refresh_detail_skips(cursor, state, work_dir):
            print('Canonical identity changed before publication; details must finish first.')
            print(f'Resume: {resume_command(work_dir)}')
            return None
        state['phase'] = 'publishing'
        agent_run.save(work_dir, state)

        # STEPS 6-8: merge → classify → export → upload
        if not run_publish_tail(cursor, connection, website_ids,
                                banner=lambda i, title: step(f"STEP {6 + i}: {title}"),
                                crawl_run_id=crawl_run_id,
                                allow_event_drop=allow_event_drop):
            return False

        # STEP 9: Adjust crawl frequencies based on historical data
        step("STEP 9: Adjusting Crawl Frequencies")

        # Scoped to this run's websites: only they gained crawl evidence, and an
        # `--ids` run re-tuning every other site churned unrelated cadences
        # (BL39). The analyzer also skips any site with no crawl since its last
        # change, so a retry of this run is a no-op.
        freq_results = frequency_analyzer.analyze_frequencies(
            cursor, connection, website_ids=state['website_ids'])
        if freq_results['adjusted'] > 0:
            print(f"\n✓ Adjusted {freq_results['adjusted']} website frequency(s)\n")
        else:
            print("\nNo frequency adjustments needed\n")

        db.complete_crawl_run(cursor, connection, crawl_run_id)
        state['phase'] = 'complete'
        agent_run.save(work_dir, state)
        print_elapsed()

        print(f"\n{'='*60}")
        print("PIPELINE COMPLETED SUCCESSFULLY")
        print(f"{'='*60}\n")

        # Show summary
        print("Summary:")
        print(f"  - Websites crawled: {len(crawl_results)}")
        if incomplete_crawled:
            print(f"  - Resumed extractions: {len(incomplete_crawled)}")
        if incomplete_extracted:
            print(f"  - Resumed processing: {len(incomplete_extracted)}")
        print(f"  - Events extracted: {len(extracted_results)}")
        print(f"  - Total events processed: {total_events}")
        _print_coverage_drops(cursor, crawl_run_id)

        # Step timings (slowest first) to surface bottlenecks
        print("\nStep timings (slowest first):")
        for name, secs in sorted(timer.steps, key=lambda s: s[1], reverse=True):
            print(f"  {logging_utils.format_duration(secs):>8}  {name}")
        print(f"  {'-'*8}")
        print(f"  {logging_utils.format_duration(timer.total):>8}  TOTAL")

        # Isolated extraction failures still fail the run (exit 1) once the
        # other sites are published; a later --resume reports them and exits 0.
        return not report_isolated_failures(state)

    except KeyboardInterrupt:
        print("\n\nPipeline interrupted by user.")
        return False
    except Exception as e:
        print(f"\n\nPipeline Error: {e}")
        import traceback
        traceback.print_exc()
        return False
    finally:
        cursor.close()
        connection.close()


def run_publish_tail(cursor, connection, website_ids, banner, crawl_run_id=None,
                     allow_event_drop=False):
    """The publish tail shared by a full run and --merge-only:
    merge → classify sections → export JSON → upload.

    `banner(i, title)` prints the header for the i-th stage (merge, export,
    upload), so each caller keeps its own step-numbering/timing style. The
    caller must already hold the publish lock.

    Returns False when the run should stop: the upload failed, or the export
    lost so many events since the last upload that it looks broken
    (uploader.event_drop_problem) and `allow_event_drop` is not set.
    """
    banner(0, "Merging Crawl Events and Archiving Outdated Events")
    new_events, merged_events = merger.merge_crawl_events(
        cursor, connection, crawl_run_id=crawl_run_id, website_ids=website_ids)
    print(f"\n✓ Merged events ({new_events} new, {merged_events} merged)\n")

    # Fast-path archival for events the grace period is holding open whose own
    # detail pages are confirmed gone (site unpublished them mid-run). Runs after
    # the merge because its candidate set depends on the event_sources rows the
    # merge just wrote; never touches an event a listing still shows.
    print("  Probing dead links for grace-window events...")
    try:
        import liveness_probe
        probe_stats = liveness_probe.run(cursor, connection)
        if probe_stats['archived']:
            print(f"  ✓ Liveness probe archived {probe_stats['archived']} event(s) with dead links")
    except Exception as e:
        connection.rollback()
        print(f"  ⚠️ Liveness probe failed ({type(e).__name__}: {e}); continuing without it")

    print("\n  Classifying event sections...")
    exporter.classify_event_sections(cursor, connection)

    from event_icon_review import refresh_review_state
    print("  Event icon review state:", refresh_review_state(cursor, apply=True))
    print("  Final icon choices are made by run-pipeline's agent review step "
          "(pipeline/event_icon_review.py prepare); heuristics are suggestions only.")
    from icon_catalog import flag_metadata
    flag_metadata(cursor)
    cursor.execute("SELECT COUNT(*) FROM icon_review_queue WHERE status='pending'")
    pending_icons = cursor.fetchone()[0]
    if pending_icons:
        print(f"  Icon artwork review: {pending_icons} unseen/unsupported emoji pending "
              "(review with pipeline/icon_catalog.py)")
    connection.commit()

    banner(1, "Exporting Events to JSON")
    print("  Exporting events from database to JSON...")
    export_stats = exporter.export_events(cursor)
    exporter.export_tag_hierarchy(cursor)
    exporter.export_organizers(cursor, export_stats['organizer_root_ids'])
    print("\n✓ Event export completed\n")
    try:
        page_data.write_page_data(redirects=page_data.load_redirects(cursor), facts=page_data.load_facts(cursor))
    except Exception as e:  # the map does not need them, so it goes live without
        print(f"  ⚠️ PAGES-NOT-UPDATED: event and venue pages keep the previous export ({type(e).__name__}: {e})")

    problem = None if allow_event_drop else uploader.event_drop_problem()
    if problem:
        print(f"\n✗ Not uploading: {problem}\n"
              f"  Nothing was sent to the site. Find out why events are missing. If the drop is\n"
              f"  real, run --resume <work dir> (or --merge-only) with --allow-event-drop.\n")
        return False

    banner(2, "Uploading Data")
    if not uploader.upload(allow_event_drop=allow_event_drop):
        print("\n✗ Data upload failed\n")
        return False
    print("\n✓ Data upload completed\n")

    # The weekly public NDJSON dataset export is DISABLED (2026-09-12) — it no
    # longer runs automatically here. Run it by hand with --export-dataset.
    return True


def run_merge_only(website_ids=None, allow_event_drop=False):
    """Run ONLY the merge → classify → export → upload tail. No crawling, no AI.

    Recovery path for interrupted runs: picks up crawl_results that were
    processed but whose crawl_events never merged (killed run, lost lock race)
    without re-crawling or re-paying extraction. Safe to run anytime — with no
    pending unmerged events it just re-exports and re-uploads.

    Returns True on success.
    """
    if not run_disk_preflight():
        return False
    print(f"{'='*60}")
    print("EVENT PROCESSING PIPELINE — MERGE-ONLY MODE")
    if website_ids:
        print(f"  Filtering to website IDs: {', '.join(map(str, website_ids))}")
    print(f"{'='*60}\n")

    connection = db.create_connection()
    if not connection:
        print("Failed to connect to database")
        return False
    cursor = connection.cursor(buffered=True)

    try:
        stranded = db.get_stranded_merge_summary(cursor, website_ids=website_ids)
        if stranded:
            total_unmerged = sum(r[4] for r in stranded)
            print(f"Found {len(stranded)} crawl result(s) with {total_unmerged} unmerged event(s):")
            for cr_id, w_id, w_name, processed_at, n in stranded[:20]:
                print(f"  cr={cr_id} w={w_id} {w_name} (processed {processed_at}, {n} unmerged)")
            if len(stranded) > 20:
                print(f"  ... and {len(stranded) - 20} more")
        else:
            print("No unmerged crawl results pending — will still re-export and upload.")

        if not acquire_publish_lock(connection):
            print(f"\n✗ Could not acquire DB write lock after {PUBLISH_LOCK_ATTEMPTS} attempts. "
                  f"Another session is publishing — retry when it finishes "
                  f"(./venv/bin/python pipeline/dblock.py status).\n")
            return False

        if not run_publish_tail(
                cursor, connection, website_ids,
                banner=lambda i, title: print(f"\n{'='*60}\n{title}\n{'='*60}"),
                allow_event_drop=allow_event_drop):
            return False

        print(f"{'='*60}")
        print("MERGE-ONLY RUN COMPLETED SUCCESSFULLY")
        print(f"{'='*60}\n")
        return True

    except KeyboardInterrupt:
        print("\n\nMerge-only run interrupted by user.")
        return False
    except Exception as e:
        print(f"\n\nMerge-only Error: {e}")
        import traceback
        traceback.print_exc()
        return False
    finally:
        cursor.close()
        connection.close()


def parse_args():
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description='Event Processing Pipeline',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py                     # Crawl and prepare agent extraction packets
  python main.py --ids 941           # Specific website
  python main.py --resume DIR        # Apply agent responses and continue the saved run
  python main.py --limit 5           # Only crawl first 5 websites due
  python main.py --merge-only        # Just merge pending events + export + upload (no crawling)
        """
    )
    parser.add_argument(
        '--ids', '--website-ids',
        type=str,
        help='Comma-separated list of website IDs to process (ignores crawl_frequency)'
    )
    parser.add_argument(
        '--limit', '-n',
        type=int,
        help='Maximum number of websites to crawl'
    )
    parser.add_argument(
        '--merge-only',
        action='store_true',
        help='Skip crawl/extract/process; only merge pending crawl_events, then export + upload. '
             'Recovers interrupted runs without re-crawling.'
    )
    parser.add_argument(
        '--allow-event-drop',
        action='store_true',
        help='Upload even if the export has far fewer events than the last upload '
             '(the run stops before the upload otherwise).'
    )
    parser.add_argument(
        '--export-dataset',
        action='store_true',
        help='Force the public NDJSON dataset export + upload to public_html/exports/ '
             '(normally runs weekly as part of the pipeline tail), then exit.'
    )
    parser.add_argument('--work-dir', help='Directory for a new durable agent extraction run')
    parser.add_argument('--resume', metavar='DIR', help='Resume saved agent extraction without recrawling listings')
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()

    website_ids = None
    if args.ids:
        website_ids = [int(id.strip()) for id in args.ids.split(',')]

    if args.resume and (args.work_dir or args.ids or args.limit or args.merge_only or args.export_dataset):
        raise SystemExit('--resume uses its saved scope; do not combine it with other run modes or filters')
    if args.work_dir and (args.merge_only or args.export_dataset):
        raise SystemExit('--work-dir is only for a new crawl/extraction run')
    try:
        if args.export_dataset:
            with agent_run.singleton():
                success = run_export_dataset_only()
        elif args.merge_only:
            with agent_run.singleton():
                success = run_merge_only(website_ids, allow_event_drop=args.allow_event_drop)
        else:
            success = asyncio.run(run_pipeline(website_ids, args.limit,
                                               work_dir=args.resume or args.work_dir,
                                               resume=bool(args.resume),
                                               allow_event_drop=args.allow_event_drop))
    except (ValueError, RuntimeError, OSError) as exc:
        print(f'Pipeline could not start: {exc}')
        success = False
    sys.exit(2 if success is None else (0 if success else 1))
