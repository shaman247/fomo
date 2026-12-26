# Triage Pipeline Issues Command

Diagnose **both** crawl failures and upcoming-events-archived warnings from a pipeline run, apply durable fixes, and verify via re-crawl. Designed to be invoked by `/run-pipeline` after the pipeline log is written, or stand-alone after any pipeline run.

## When to use

The pipeline emits two kinds of post-run signals worth investigating:

1. **Crawl failures / timeouts** — `crawl_results.status` is `failed`, `timeout`, or `ERR_ABORTED`, and recent crawls produced zero or tiny content. Distinct from in-run cap warnings (which are extraction issues, not crawl issues).
2. **Archival warnings** — `⚠️ WARNING: N upcoming event(s) archived` lines. The merger archived events that still have future occurrences. Could be legitimate (event genuinely off the page) or a regression (extractor/crawler/merger bug).
3. **Partial-crawl / collapse warnings** — `⚠️ WARNING: N website(s) lost most of their events vs. the previous crawl (possible partial crawl)`, emitted from `db.py` in the run's FINAL SUMMARY. The line names the site and both deltas, e.g. `w1970 Long Island Arts Alliance Events: 23 → 0 events (-100%), content 22,485 → 7,776 chars (-65%)`. **These sites are `status='processed'`, so they appear in NEITHER arm above** — this is the only signal that catches a source whose calendar MIGRATED PLATFORMS and is quietly decaying to zero.

Both share the same diagnostic loop: pull recent crawl history, read js_code / max_batches / notes, WebFetch the source, classify, apply allowed fix, verify. So one sub-agent handles both.

## How to invoke

Spawn a single `general-purpose` sub-agent with a self-contained brief — it does not have access to the parent conversation. Pass:

- Path to the pipeline log (`/tmp/pipeline_run.log` by default).
- The "Allowed durable fixes" allow-list (below) and the explicit deny-list.
- Empirical priors below so the agent doesn't waste cycles re-validating them.

## Empirical priors

Findings from previous /triage-pipeline-issues runs that should shape the agent's behavior:

- **A site can decay to zero while every crawl reads `processed`.** Measured 2026-09-01: w1970's content fell ~36K → 22K → 7,776 chars and 23 → 0 events across three crawls, all `processed`, because its calendar had moved to a Timely iframe. The collapse warning DID name it in the run summary; it was missed because the log grep did not include that pattern. Never treat "not in the failure list and not in the archival warnings" as "healthy".
- **Single-event archival warnings have a ~43% regression rate on fetchable sources** (audited 2026-05-16 on 18 sites). Do not skip the long tail. Only sites whose own crawl failed in the same run, or whose source URL returns 403 / Cloudflare / login, are unverifiable.
- **Squarespace `?format=json` js_code injection sometimes silently fails** (intermittent fetch error). When this happens, the native eventlist markdown is still in the crawl content — the extractor *should* pick those up, but Gemini variance sometimes drops events. Un-archive false positives; no code fix.
- **Tribe Events API js_code is a common regression source.** Slug regexes assume `/events/category/<slug>/` URLs and fail open (returning ALL events) when the page URL differs. Hardcode the category slug, looking it up via `/wp-json/tribe/events/v1/categories`.
- **Extractor's geographic rule was a silent filter** (fixed 2026-05-16, but watch for regression). If a metro-edge venue (Hudson Valley, Long Island, North *or Central* NJ, Fairfield CT) suddenly drops to 1-2 events extracted from a healthy-sized page, check `pipeline/extractor.py` `get_prompt()` for "NYC area" instead of the full metro list. That prose now lives in `config/nyc.yaml` as `extraction.region_rule`, and it must stay in sync with the `coverage:` block in the same file — a county in `coverage:` but missing from `region_rule` is a silent coverage loss.
- **Multi-venue parent-and-child clusters are duplicate-of-parent** (e.g. BPCA child sites whose events all live under the parent Battery Park City crawl). Archival warnings on the children are usually noise; the events stay active under the parent's website_id. Don't unarchive the child events — confirm the parent has them, then leave them archived.
- **Merger recurring-event duplicates were fixed 2026-05-16** via `allow_no_date_overlap=True` on the location_id tier. If a same-name same-location duplicate still appears post-fix, location_name drift is the cause (AI mis-extracted the venue) — handle via `merge_pair` not by reverting the merger change.
- **Cap warnings include the website name** (since 2026-05-18). The log line format is `WARNING: [<website name>] N events would need M batches, capping at X`. Match on `[<name>]` to attribute, look up the `website_id` via `SELECT id FROM websites WHERE name = ?`, and apply the allow-list bump.

## Allowed durable fixes (apply without confirmation)

| Symptom | Durable fix |
|---|---|
| `Timeout` with `scan_full_page = 1` following many subpages | `UPDATE websites SET scan_full_page = 0 WHERE id = X` |
| `ERR_ABORTED` with 4+ consecutive failures on a single URL | Check `website_urls.url`; if the page returns 404/410 to WebFetch, propose a replacement URL but report rather than apply |
| Tribe API js_code returning leaked events (regex doesn't match URL → `catParam = ''`) | Hardcode the category slug after verifying via `/wp-json/tribe/events/v1/categories` |
| Squarespace `?format=json` js_code injection silently failed this run, source still has events in markdown | Un-archive false-positive archivals; no code fix |
| Events still listed on the source page, extractor missed them this run (Gemini variance, content size healthy, prompt rules look correct) | `UPDATE events SET archived = 0 WHERE id IN (...)`, then `extractor.mark_fresh_extraction_needed(cursor, website_id)` so the next byte-identical crawl re-extracts instead of replaying the cached miss (BL28) |
| Same-name recurring event re-extracted as duplicate, but with a *different* location_name (AI venue drift) | Manual `merge_pair(cur, keep_id, delete_id)` from `scripts/find_duplicate_events.py` |
| Source page exists at a different path than crawled (`/our-events` vs `/events`) | Verify the new path returns events via WebFetch, then `UPDATE website_urls SET url = '<new>' WHERE id = X`. Re-crawl to confirm |
| Multi-venue parent-and-child cluster archival | Confirm parent has the same events active under its `website_id`. Leave the child events archived. No action |
| Touring / regional venue drops to 1-2 of N extracted events on a healthy-sized page | Check `pipeline/extractor.py` `get_prompt()` for over-narrow geographic filter; broaden the rule with the full metro region |

## NOT allowed without user confirmation

- Disabling a website (`UPDATE websites SET disabled = 1`)
- Deleting rows of any kind
- Force-pushing or amending commits
- Modifying merger.py / extractor.py logic beyond clearly-localized prompt strings or the existing `allow_no_date_overlap` pattern. Bigger changes should be discussed first.
- Touching authentication / Cloudflare / stealth-mode flags (`stealth`, `text_mode`, `light_mode`, `user_agent`) — defer to `/optimize-crawls`

## Sub-agent brief (paste this verbatim when invoking)

```
You are triaging post-run signals from a fomo.nyc pipeline run. Both crawl failures and upcoming-events-archived warnings are in scope. The pipeline already completed; log is at /tmp/pipeline_run.log. Apply durable fixes from the allow-list in .claude/commands/triage-pipeline-issues.md and verify via re-crawl. Report findings.

WORKING DIRECTORY: /Applications/XAMPP/xamppfiles/htdocs/fomo
PYTHON: ./venv/bin/python
DB connect: `import sys; sys.path.insert(0, 'pipeline'); from db import create_connection`

## Step 1 — Build the issue list

A) Crawl failures from this run. **Window on `created_at`, never `crawled_at`** — a `failed`/`timeout`
row has `crawled_at IS NULL`, so a `crawled_at` window silently returns zero failures on every run
(found 2026-09-12: 5 real failures were invisible to this query).
```
./venv/bin/python <<'EOF'
import sys; sys.path.insert(0, 'pipeline')
from db import create_connection
conn = create_connection(); cur = conn.cursor()
cur.execute("""
  SELECT cr.website_id, w.name, cr.status, LENGTH(cr.crawled_content) AS sz,
         cr.event_count, SUBSTRING(cr.error_message,1,120)
  FROM crawl_results cr JOIN websites w ON cr.website_id = w.id
  WHERE cr.created_at >= (NOW() - INTERVAL 12 HOUR)
    AND (cr.status IN ('failed','timeout') OR cr.event_count = 0)
  ORDER BY cr.website_id
""")
for r in cur.fetchall():
    print(f"  w={r[0]:5} status={r[2]:8} sz={r[3] or 0:>7} events={r[4]:>3} | {r[1][:40]:40} | {r[5] or ''}")
cur.close(); conn.close()
EOF
```

B2) Partial-crawl / collapse warnings from the log (these sites are `processed`, so query (A) will NOT surface them):
```
grep -A3 "lost most of their events" /tmp/pipeline_run.log
```
For each site named: pull its `crawl_results` history and compare `CHAR_LENGTH(crawled_content)` across the last ~6 crawls. Use the warning's own discriminator — **content collapsed too → partial crawl or a platform migration; content unchanged → extraction issue or a season that genuinely ended.** If content collapsed, WebFetch the crawl URL and check whether the listing still exists there at all; a landing page that now points at an embedded third-party calendar (Timely, LibCal, Tockify, a Squarespace/Wix widget) means the source MOVED and needs a new crawl target, not a retry. Before concluding "the API broke", note that a well-formed `total: 0` from the old endpoint under a browser UA means the feed is genuinely EMPTY — that is a migration, not the multisite wrong-REST-path shape.

B) Archival warnings from the log:
```
./venv/bin/python <<'EOF'
import re
with open('/tmp/pipeline_run.log') as f: log = f.read()
# Line-based, not one multi-line regex: crawl4ai's own [FETCH]/[SCRAPE] lines (no "[HH:MM:SS]"
# prefix) can land INSIDE a warning block and split it (ISHTA 321643, run1203 log 9067-9781).
# Only main.py lines carry the timestamp, so un-timestamped lines are skipped, and every
# "- Event N:" line belongs to the latest WARNING header until the next "Archived" line.
# The site printed is the PRECEDING "Archived ... from <site>" line; confirm by events.website_id.
TS = re.compile(r'^\[\d\d:\d\d:\d\d\]\s*')
ARCHIVED = re.compile(r'Archived (\d+) outdated event\(s\) from (.+)$')
WARN = re.compile(r'⚠️\s+WARNING:\s+(\d+) (?:current/)?upcoming event\(s\) archived')
EVENT = re.compile(r'^\s*- Event (\d+):')
blocks, site, cur = [], None, None
for line in log.splitlines():
    if not TS.match(line):
        continue
    body = TS.sub('', line)
    if (m := ARCHIVED.search(body)):
        site, cur = m.group(2).strip(), None
    elif (m := WARN.search(body)):
        cur = dict(site=site, upcoming=int(m.group(1)), eids=[]); blocks.append(cur)
    elif (m := EVENT.match(body)) and cur is not None:
        cur['eids'].append(m.group(1))
for b in blocks:
    flag = '' if len(b['eids']) == b['upcoming'] else '  (event lines != count: read the log)'
    print(f"  upcoming={b['upcoming']:3}  {b['site']}  events={b['eids']}{flag}")
print(len(blocks), 'blocks,', sum(len(b['eids']) for b in blocks), 'events')
EOF
```

## Step 2 — Filter out unverifiable cases

Skip up front:
- Sites where the latest crawl_result has `status` `failed`/`timeout` AND `event_count = 0` AND the issue list shows them under crawl failures. Those are crawl failures (handled in Step 4), not archival regressions — diagnose once, not twice.
- Sites whose URL returns 403 / Cloudflare challenge / login wall to WebFetch. Note them in the report but don't try to verify.

**Before declaring any URL 404 / broken / "needs replacement", you MUST `SELECT url FROM website_urls WHERE website_id = ?` and WebFetch that exact URL.** Never infer the crawl URL from the website's name or `base_url` — they often differ from the actual `website_urls.url` (e.g. `/weekly-meditation-classes-this-month` rather than `/weekly-meditation-classes`). A "URL is 404" finding is invalid if you didn't fetch the actual DB URL.

## Step 3 — Per-issue diagnosis (parallelize if 5+ issues)

For each site:

1. **Pull state:**
```sql
SELECT w.id, w.name, w.max_batches, w.crawl_timeout, w.scan_full_page, w.notes,
       w.disabled, w.skip_reenrichment
FROM websites w WHERE w.id = ?;

SELECT id, url, js_code FROM website_urls WHERE website_id = ?;

SELECT id, crawled_at, status, LENGTH(crawled_content) AS sz, event_count,
       SUBSTRING(error_message,1,120)
FROM crawl_results WHERE website_id = ? ORDER BY id DESC LIMIT 5;
```

2. **For archival warnings**, also pull the archived events and check the source:
```sql
SELECT e.id, e.name, e.location_id, e.location_name, MIN(eo.start_date)
FROM events e JOIN event_occurrences eo ON e.id = eo.event_id
WHERE e.website_id = ? AND e.archived = 1
GROUP BY e.id HAVING MIN(eo.start_date) >= CURDATE() LIMIT 30;
```
Then `WebFetch` the crawl URL and look for the archived events' names. Recurring events may have slight date drift — accept the next instance.
A listed name is not enough: **before un-archiving, check the card's own status markers** — a LibraryCalendar "Cancelled" state or badge (`moderation-state--cancelled`), a "CANCELLED"/"CANCELED"/"POSTPONED" title prefix, or a struck-through card. A cancelled or postponed card means the archival is correct; leave it archived (2026-12-12: run1211 triage un-archived Sachem 268400 from a card marked cancelled).

3. **Check for duplicate-of-parent pattern:**
```sql
SELECT e2.id, w2.name, e2.archived FROM events e2
JOIN websites w2 ON e2.website_id = w2.id
WHERE e2.name IN (...archived names...) AND e2.archived = 0;
```
If a parent website has the same events active, do not unarchive on the child.

**Never un-archive a `suppressed = 1` row as if it restored visibility.** `suppressed` beats
`archived`, so flipping `archived` on a suppressed event changes nothing on the map (2026-09-06: 66 of
76 reported "un-archivals" were suppressed rows). Filter un-archive candidates with `AND suppressed = 0`.
If a suppressed event looks like it should be visible, that is an editorial decision, not a triage fix:
test its LOCATION against `config/nyc.yaml` coverage first (the 66 were out-of-area NJ branches hidden on
purpose) and report it as a finding instead of clearing `suppressed`.

4. **Classify** the issue and pick an action from the allow-list in `triage-pipeline-issues.md`. If no allowed fix applies, mark as a finding for the user.

## Step 4 — Apply and verify

Apply allowed fixes. For every site you touched js_code or extractor logic on, re-crawl:
```
./venv/bin/python pipeline/main.py --ids <id1>,<id2>
```

Then confirm:
- The new crawl extracted a sensible event count (compare to neighboring sites or older successful crawls).
- The previously-archived events did not get re-archived (`SELECT id, archived FROM events WHERE id IN (...)`).

If a fix causes re-archival or no improvement, REVERT it and report.

## Step 5 — Re-export + upload

If anything changed in the DB, re-export + upload:
```python
import sys; sys.path.insert(0, 'pipeline')
from db import create_connection
from exporter import export_events
conn = create_connection(); cur = conn.cursor(buffered=True)
export_events(cur); cur.close(); conn.close()
```
Then `./venv/bin/python scripts/upload_public_html.py`.

## Step 6 — Report (under 400 words)

```
## Triage Summary
- Crawl failures investigated: N
- Archival warnings investigated: M
- Durable fixes applied: K
- Un-archivals applied: J events (count `archived = 0 AND suppressed = 0` rows AFTER the update by query — not UPDATE statements issued)
- Findings requiring user approval: F

## Per-site outcomes
- <Website>: <type> — <classification> — <action taken | finding>

## Findings requiring user approval
(if any) <site>: <description of needed change>
```

DO NOT apply fixes outside the allowed list. Err on the side of un-archiving and reporting rather than touching code.
```
