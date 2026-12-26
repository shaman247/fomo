---
paths:
  - "pipeline/**"
  - "scripts/**"
---

# Database Schema & Queries

## Key Tables

We use junction tables for fields with multiple values (e.g., event dates/times, tags).
- `location_alternate_names` - Alternate names for locations (location_id, alternate_name, website_id)
  - `website_id = NULL` means the name applies globally across all websites
  - `website_id = <id>` scopes the alternate name to a specific website
- `websites` - Sites to crawl, with frequency and selectors. `base_url` is the main site URL.
  - `parent_website_id` points at the organizer ROOT website this site belongs to (e.g. each nycgovparks.org park page → the NYC Parks root, w2). Organizer = root (parent if set, else self); the exporter resolves all `organizer_ids` to roots, so sibling sites collapse into one organizer chip. Single-level by convention (`scripts/backfill_parent_websites.py --audit` enforces); may cross domains (a venue's Instagram/posh.vip row → the venue's main site). Never point a parent at a platform host (Instagram, Meetup, Eventbrite, …) or an aggregator.
  - `fresh_extraction_after`: content-fingerprint copies older than this are refused (see `pipeline.md` "Forcing a fresh extraction"). The `BEFORE UPDATE` trigger `websites_extraction_settings_fresh` stamps it `NOW()` when `notes`, `process_images`, `excluded_title_patterns`, `force_chunked`, `max_records_per_chunk`, `blocked_location_names` or `roving_organizer` changes (NULL-safe; rewriting the same value doesn't stamp). Not watched: `max_batches`/`max_content_chars` (they no longer limit anything), crawl-side settings and `website_urls.js_code` (they move the content hash), merge-time columns (read live). `database/migrate_schema.py` does not create triggers but lists missing ones (`setup.py` creates them on a new database): apply `database/migrations/20261204_websites_fresh_extraction_trigger.sql` by hand (re-runnable). A bulk `notes` backfill forces every touched site to re-extract.
- `website_urls` - Specific URLs to crawl for each website (website_id, url, sort_order). `js_code` runs in-browser before scraping (e.g., to trim historical content).
- `event_merge_redirects` - Explicit duplicate decisions captured by `scripts/find_duplicate_events.merge_pair`; key `duplicate_id`, target `survivor_id`, expected survivor name, and JSON source identities bounded by publisher/name/URL/known venue/date-time-end-date slots. A suppressed row alone is never a redirect. Apply `database/migrations/20260923_event_merge_redirects.sql` before running the updated merger. Renamed, relocated, archived or suppressed targets, dismissed pairs, missing dates, and ambiguous targets fail closed. Existing future dates must still cover the incoming slots. Historical decisions are backfilled only after review.
- `event_source_identities` - Explicit positive source ownership reviews, keyed by `(event_id,crawl_event_id)`, with JSON publisher/title/URL/venue/full-slot/target-state/delivery bounds and a review reason. Preserves editorial suppression independently of duplicate redirects; changed or ambiguous evidence leaves the incoming source pending review and holds archival for its website. Apply `database/migrations/20261001_reviewed_source_identities.sql` before running the updated merger.
- `tags` - Tags (name, scope, emoji, type), unique by `(name, scope)`. `scope` is `event` or `venue`; names alone are not identities. `type` is either `'tag'` (curated, shown in filters) or `'keyword'` (search-only)
- `event_tags` - Links events to tags. Stores **all ancestor tags explicitly** so filtering is a flat set intersection — no tree traversal at query time.
- `crawl_results` - Stores crawled_content and extracted_content per crawl. Lifecycle timestamps: `crawled_at` → `extracted_at` → `processed_at` → `merged_at` (`status='processed' AND merged_at IS NULL` = never merged, held for an identity review, or interrupted before archival; the next merge that covers the site resumes the last kind; recover with `main.py --merge-only`)
- `crawl_events` → `events` - Raw extracted events are deduplicated into final events

## Query Patterns

Connect via `pipeline/db.py` — the `sys.path` snippet and the `name`-not-`title` note live in the root `CLAUDE.md`.
