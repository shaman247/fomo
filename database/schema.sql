-- fomo.nyc Database Schema
-- Event venues, websites, and events data

-- Create database if not exists (for local development)
CREATE DATABASE IF NOT EXISTS fomo CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

USE fomo;

-- Tables are not declared in strict dependency order (some FOREIGN KEYs reference
-- tables defined later), so defer FK validation until every table exists. Re-enabled
-- at the end of the file.
SET FOREIGN_KEY_CHECKS = 0;

-- ============================================================================
-- LOCATIONS
-- ============================================================================

-- Locations table - stores venue/location information
CREATE TABLE IF NOT EXISTS locations (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    short_name VARCHAR(100) DEFAULT NULL COMMENT 'Display name for map labels and buttons',
    very_short_name VARCHAR(50) DEFAULT NULL COMMENT 'Abbreviated name when space is limited',
    address VARCHAR(500),
    description TEXT DEFAULT NULL,
    lat DECIMAL(10, 6),
    lng DECIMAL(10, 6),
    emoji VARCHAR(10),
    alt_emoji VARCHAR(10) COMMENT 'Fallback shown on Windows when emoji is a country flag (the system emoji font has no flag glyphs)',
    generic_location TINYINT(1) NOT NULL DEFAULT 0 COMMENT 'If true, the row names a whole outdoor public open space or street corridor (park, plaza, beach, greenway, boardwalk, neighborhood) rather than a bounded venue. Review-tooling only: the exporter never selects it and no frontend code reads it. NOT an emoji rule - generic rows keep their own emoji (parks stay tree/beach/ferry); the pushpin convention applies to NEIGHBORHOOD rows specifically.',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,

    INDEX idx_name (name),
    INDEX idx_short_name (short_name),
    INDEX idx_coords (lat, lng)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Reviewed name-matching policy; absence preserves normal matching.
CREATE TABLE IF NOT EXISTS location_match_policies (
    location_id INT UNSIGNED NOT NULL PRIMARY KEY,
    ambiguous_bare_names JSON NOT NULL COMMENT 'Reviewed source spellings that must not prefix/fuzzy match a branch',
    closed TINYINT(1) NOT NULL DEFAULT 0 COMMENT 'Venue permanently closed: new crawl_events never resolve to it by address, name, alias, short name, prefix or fuzzy match. Website-scoped alternate names, website links and event_venue_overrides still apply',
    FOREIGN KEY (location_id) REFERENCES locations(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Location alternate names
CREATE TABLE IF NOT EXISTS location_alternate_names (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    location_id INT UNSIGNED NOT NULL,
    alternate_name VARCHAR(255) NOT NULL,
    website_id INT UNSIGNED DEFAULT NULL COMMENT 'Scope to specific website (NULL = global)',
    portable TINYINT(1) NOT NULL DEFAULT 1 COMMENT 'Allow exact fallback from other websites; disable for branch-specific shorthand',

    INDEX idx_location (location_id),
    INDEX idx_alt_name (alternate_name),
    INDEX idx_website_id (website_id),
    FOREIGN KEY (location_id) REFERENCES locations(id) ON DELETE CASCADE,
    FOREIGN KEY (website_id) REFERENCES websites(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- WEBSITES
-- ============================================================================

-- Websites table - stores event source websites for crawling
CREATE TABLE IF NOT EXISTS websites (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    description TEXT DEFAULT NULL,
    base_url VARCHAR(500) DEFAULT NULL COMMENT 'Main website URL (informational, not crawled)',
    crawl_frequency INT UNSIGNED DEFAULT NULL COMMENT 'Days between crawls',
    selector VARCHAR(500) DEFAULT NULL COMMENT 'CSS selector for click-to-load',
    num_clicks INT UNSIGNED DEFAULT NULL COMMENT 'Number of clicks for pagination',
    keywords VARCHAR(255) DEFAULT NULL COMMENT 'URL filter keywords',
    max_pages INT UNSIGNED DEFAULT 30 COMMENT 'Max pages for deep crawl',
    notes TEXT DEFAULT NULL,
    disabled BOOLEAN DEFAULT FALSE COMMENT 'If true, skip this website during crawling',
    crawl_after DATE DEFAULT NULL COMMENT 'Do not crawl until this date (for seasonal events)',
    force_crawl BOOLEAN DEFAULT FALSE COMMENT 'If true, crawl this website on next run regardless of frequency',
    last_crawled_at TIMESTAMP NULL COMMENT 'When this website was last crawled',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    delay_before_return_html INT UNSIGNED DEFAULT NULL COMMENT 'Seconds to wait for JS to render (default: 5)',
    content_filter_threshold DECIMAL(3,2) DEFAULT NULL COMMENT 'Pruning filter threshold 0-1 (NULL disables filter)',
    scan_full_page TINYINT(1) DEFAULT NULL COMMENT 'Scroll full page before capture (default: true)',
    remove_overlay_elements TINYINT(1) DEFAULT NULL COMMENT 'Remove popup/overlay elements (default: true)',
    javascript_enabled TINYINT(1) DEFAULT NULL COMMENT 'Enable JavaScript execution (default: true)',
    text_mode TINYINT(1) DEFAULT NULL COMMENT 'Disable images for text-only crawl (default: false)',
    light_mode TINYINT(1) DEFAULT NULL COMMENT 'Use minimal browser features (default: true)',
    use_stealth TINYINT(1) DEFAULT NULL COMMENT 'Use stealth mode to avoid detection',
    headed TINYINT(1) DEFAULT NULL COMMENT 'Run browser in headed (visible window) mode (default: false). Stealth always runs headed regardless.',
    scroll_delay DECIMAL(3,2) DEFAULT NULL COMMENT 'Seconds to pause between scroll steps (default: 0.2)',
    crawl_timeout INT UNSIGNED DEFAULT NULL COMMENT 'Timeout in seconds for entire crawl operation (default: 120)',
    crawl_frequency_locked BOOLEAN DEFAULT FALSE COMMENT 'If true, auto-frequency adjustment is disabled',
    strict_name_match TINYINT(1) NOT NULL DEFAULT 0 COMMENT 'If true, merger only fuses a crawl_event into an existing event on an EXACT name match, or a fuzzy match confirmed by a shared occurrence slot (prevents different recurring programs at a shared generic venue from collapsing; e.g. daily.nyc run clubs)',
    max_batches INT DEFAULT NULL COMMENT 'Override default per-website extraction batch limit (default 3 = 90 events)',
    force_chunked TINYINT(1) NOT NULL DEFAULT 0 COMMENT 'Force chunked (two-pass) extraction regardless of the single-vs-chunked heuristic. For sites whose real event count sits just under LARGE_PAGE_THRESHOLD on content just under 2x MAX_CHUNK_CHARS, where a single call''s output budget cannot hold the page and the yield collapses non-deterministically. Per-site rationale: database/extraction_settings_rationale.md',
    max_records_per_chunk INT UNSIGNED DEFAULT NULL COMMENT 'Subdivide any extraction chunk holding more than N record headings (split only AT a heading). Opt-in: a chunk''s RESPONSE size scales with record COUNT, so a compact chunk of dense showtime cards overruns the output budget; a global cap was measured and rejected (+0.1% events for +83% chunks). Per-site rationale: database/extraction_settings_rationale.md',
    max_content_chars INT UNSIGNED DEFAULT NULL COMMENT 'Override extractor.MAX_CONTENT_CHARS (300000) for this site: content past the cap is never offered to Gemini, so a listing longer than the cap silently loses its tail. Raise it only after confirming the truncated tail really holds event cards (not archive/footer boilerplate or a duplicated payload), and raise max_batches to match; may also be set BELOW the default to stop paying for a self-duplicating payload',
    source_type ENUM('primary','aggregator') NOT NULL DEFAULT 'primary' COMMENT 'aggregator sites are cross-referenced manually, not crawled on a regular schedule',
    process_images TINYINT(1) DEFAULT NULL COMMENT 'Run image/vision extraction for this site (e.g. Instagram)',
    user_agent VARCHAR(500) DEFAULT NULL COMMENT 'Per-site User-Agent override (default: constants.get_user_agent())',
    emoji VARCHAR(8) DEFAULT NULL COMMENT 'Organizer emoji shown in event popups',
    skip_reenrichment TINYINT(1) NOT NULL DEFAULT 0 COMMENT 'Skip detail-crawl re-enrichment (sites whose event URLs consistently fail, e.g. bot-protected ticketing)',
    rotating_listing TINYINT(1) NOT NULL DEFAULT 0 COMMENT 'Crawl target is a WINDOW onto a larger set (a ranked/rotating browse page), not a complete listing, so absence from the latest crawl is NOT evidence the event ended. Exempts the site''s events from archival while they still have a future occurrence, the same way Instagram-only sites are exempt implicitly. Only set after verifying that disappearing events are actually still live at the source.',
    roving_organizer TINYINT(1) NOT NULL DEFAULT 0 COMMENT 'The site is an organizer/promoter/lister whose one website_locations row is its office or home base, not where its events happen. Single-venue authority (processor Step 3.5) then refuses the loose Levenshtein match, so an unrecognised venue string stays unmapped instead of landing on the linked venue. Venue-less/virtual captions still fall back to the linked venue (Step 7). Set by hand after checking the crawl_events venue strings; never by heuristic.',
    blocked_location_names TEXT DEFAULT NULL COMMENT 'List of location names to drop (e.g. non-NYC venues from a multi-city feed)',
    fresh_extraction_after DATETIME DEFAULT NULL COMMENT 'A content-fingerprint match never copies an extraction older than this; set it to NOW() (extractor.mark_fresh_extraction_needed) when un-archiving an event the cached extraction missed, so the next crawl re-extracts. Self-clearing: the fresh extraction is newer, so later matches reuse it.',
    excluded_title_patterns TEXT DEFAULT NULL COMMENT 'One case-insensitive regex per line. Before chunking, the extractor drops every markdown heading record (heading to next heading) whose title matches, so cards the site always lists but never as events (recurring food/drink specials) never reach a packet. Anchor patterns (^...$) so a real event sharing a word survives. Rationale: database/extraction_settings_rationale.md',
    parent_website_id INT UNSIGNED DEFAULT NULL COMMENT 'Organizer root this site belongs to (e.g. park pages -> nycgovparks root). NULL = this site IS the organizer. Single-level by convention; exporter resolves chains defensively. May cross domains (a venue''s Instagram row -> the venue''s main site).',

    INDEX idx_name (name),
    INDEX idx_last_crawled (last_crawled_at),
    INDEX idx_disabled (disabled),
    INDEX idx_parent_website (parent_website_id),
    FOREIGN KEY (parent_website_id) REFERENCES websites(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Editing a post-crawl extraction setting forces a fresh extraction: a content-fingerprint match
-- (db.find_prior_crawl_with_same_content) never copies an extraction older than
-- fresh_extraction_after, and the page hash cannot see these columns. Rationale and the columns
-- left out: database/migrations/20261204_websites_fresh_extraction_trigger.sql.
DROP TRIGGER IF EXISTS websites_extraction_settings_fresh;
CREATE TRIGGER websites_extraction_settings_fresh
BEFORE UPDATE ON websites FOR EACH ROW
SET NEW.fresh_extraction_after = IF(
       NOT (NEW.notes <=> OLD.notes)
    OR NOT (NEW.process_images <=> OLD.process_images)
    OR NOT (NEW.excluded_title_patterns <=> OLD.excluded_title_patterns)
    OR NOT (NEW.force_chunked <=> OLD.force_chunked)
    OR NOT (NEW.max_records_per_chunk <=> OLD.max_records_per_chunk)
    OR NOT (NEW.blocked_location_names <=> OLD.blocked_location_names)
    OR NOT (NEW.roving_organizer <=> OLD.roving_organizer),
    NOW(), NEW.fresh_extraction_after);

-- Website URLs (one website can have multiple URLs to crawl)
CREATE TABLE IF NOT EXISTS website_urls (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    website_id INT UNSIGNED NOT NULL,
    url VARCHAR(2000) NOT NULL,
    js_code TEXT DEFAULT NULL COMMENT 'JavaScript code to execute for this specific URL',
    sort_order INT UNSIGNED DEFAULT 0,

    INDEX idx_website (website_id),
    FOREIGN KEY (website_id) REFERENCES websites(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Website-Location relationship (many-to-many)
CREATE TABLE IF NOT EXISTS website_locations (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    website_id INT UNSIGNED NOT NULL,
    location_id INT UNSIGNED NOT NULL,
    is_primary TINYINT(1) NOT NULL DEFAULT 0 COMMENT 'Primary venue for this website (default location when the extractor emits the org name)',
    url VARCHAR(500) DEFAULT NULL COMMENT 'Optional per-link URL for this website-location pairing',

    UNIQUE KEY unique_website_location (website_id, location_id),
    INDEX idx_website (website_id),
    INDEX idx_location (location_id),
    FOREIGN KEY (website_id) REFERENCES websites(id) ON DELETE CASCADE,
    FOREIGN KEY (location_id) REFERENCES locations(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Website extra tags (tags to apply to all events from this website)
CREATE TABLE IF NOT EXISTS website_tags (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    website_id INT UNSIGNED NOT NULL,
    tag VARCHAR(100) NOT NULL,

    UNIQUE KEY unique_website_tag (website_id, tag),
    INDEX idx_website (website_id),
    FOREIGN KEY (website_id) REFERENCES websites(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- INSTAGRAM
-- ============================================================================

-- Instagram accounts - stores Instagram handles for locations and websites
CREATE TABLE IF NOT EXISTS instagram_accounts (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    handle VARCHAR(100) NOT NULL,
    name VARCHAR(255) DEFAULT NULL,
    description VARCHAR(500) DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,

    UNIQUE KEY unique_handle (handle)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Location-Instagram relationship (many-to-many)
CREATE TABLE IF NOT EXISTS location_instagram (
    location_id INT UNSIGNED NOT NULL,
    instagram_id INT UNSIGNED NOT NULL,

    PRIMARY KEY (location_id, instagram_id),
    FOREIGN KEY (location_id) REFERENCES locations(id) ON DELETE CASCADE,
    FOREIGN KEY (instagram_id) REFERENCES instagram_accounts(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Website-Instagram relationship (many-to-many)
CREATE TABLE IF NOT EXISTS website_instagram (
    website_id INT UNSIGNED NOT NULL,
    instagram_id INT UNSIGNED NOT NULL,

    PRIMARY KEY (website_id, instagram_id),
    FOREIGN KEY (website_id) REFERENCES websites(id) ON DELETE CASCADE,
    FOREIGN KEY (instagram_id) REFERENCES instagram_accounts(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- EVENTS
-- ============================================================================

-- Events table - stores individual events
CREATE TABLE IF NOT EXISTS events (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(500) NOT NULL,
    short_name VARCHAR(255) DEFAULT NULL,
    description TEXT,
    emoji VARCHAR(10),
    location_id INT UNSIGNED DEFAULT NULL,
    location_name VARCHAR(255) DEFAULT NULL COMMENT 'Original location name from source',
    sublocation VARCHAR(255) DEFAULT NULL COMMENT 'Room, floor, etc.',
    website_id INT UNSIGNED DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    archived TINYINT(1) DEFAULT 0 COMMENT 'If true, event is archived (no future occurrences)',
    suppressed TINYINT(1) DEFAULT 0 COMMENT 'If true, event is hidden from display',
    reviewed TINYINT(1) DEFAULT 0 COMMENT 'If true, event has been reviewed for suppression',
    section VARCHAR(50) DEFAULT NULL COMMENT 'Display section grouping for the frontend (single-occasion vs ongoing, etc.)',
    event_type VARCHAR(40) DEFAULT NULL COMMENT 'Classified event_type (see pipeline/event_types.py); drives the Format tag family',

    INDEX idx_name (name(255)),
    INDEX idx_location (location_id),
    INDEX idx_website (website_id),
    INDEX idx_archived (archived),
    INDEX idx_reviewed (reviewed),
    INDEX idx_events_event_type (event_type),
    FOREIGN KEY (location_id) REFERENCES locations(id) ON DELETE SET NULL,
    FOREIGN KEY (website_id) REFERENCES websites(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Reviewed duplicate identities, bounded to source names/URLs/venues/slots.
CREATE TABLE IF NOT EXISTS event_merge_redirects (
    duplicate_id INT UNSIGNED NOT NULL PRIMARY KEY,
    survivor_id INT UNSIGNED NOT NULL,
    survivor_name VARCHAR(500) NOT NULL,
    source_identities JSON NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    CHECK (duplicate_id <> survivor_id),
    INDEX idx_survivor (survivor_id),
    FOREIGN KEY (duplicate_id) REFERENCES events(id) ON DELETE CASCADE,
    FOREIGN KEY (survivor_id) REFERENCES events(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Primary event pictograms and preserved manual decisions. NULL manual icon means fallback.
CREATE TABLE IF NOT EXISTS event_icon_assignments (
    event_id INT UNSIGNED NOT NULL PRIMARY KEY,
    icon_id VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin DEFAULT NULL,
    origin ENUM('rule','manual','agent') NOT NULL,
    rule_version VARCHAR(64) DEFAULT NULL,
    input_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    review_required TINYINT(1) NOT NULL DEFAULT 0,
    reason TEXT NOT NULL,
    evidence_json JSON NOT NULL,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    CONSTRAINT fk_event_icon_event FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Event occurrences (one event can have multiple dates/times)
CREATE TABLE IF NOT EXISTS event_occurrences (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    event_id INT UNSIGNED NOT NULL,
    start_date DATE NOT NULL,
    start_time VARCHAR(20) DEFAULT NULL COMMENT 'Time string (e.g., "7pm", "11am")',
    end_date DATE DEFAULT NULL,
    end_time VARCHAR(20) DEFAULT NULL,
    sort_order INT UNSIGNED DEFAULT 0,

    INDEX idx_event (event_id),
    INDEX idx_start_date (start_date),
    INDEX idx_date_range (start_date, end_date),
    FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Event URLs (one event can have multiple source URLs)
CREATE TABLE IF NOT EXISTS event_urls (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    event_id INT UNSIGNED NOT NULL,
    url VARCHAR(2000) NOT NULL,
    sort_order INT UNSIGNED DEFAULT 0,

    INDEX idx_event (event_id),
    FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Liveness probe verdicts (pipeline/liveness_probe.py) - one row per (event, url) fetch
-- made for an event the archival grace period is holding open. Read back to
-- rate-limit re-probes and to explain a fast-path archival in triage.
CREATE TABLE IF NOT EXISTS event_liveness_probes (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    event_id INT UNSIGNED NOT NULL,
    website_id INT DEFAULT NULL COMMENT 'Source website whose latest crawl dropped the event; its browser settings were used',
    url VARCHAR(2000) NOT NULL,
    verdict VARCHAR(16) NOT NULL COMMENT 'dead, alive, unknown',
    http_status INT DEFAULT NULL,
    page_title VARCHAR(500) DEFAULT NULL,
    reason VARCHAR(200) DEFAULT NULL,
    archived TINYINT(1) NOT NULL DEFAULT 0 COMMENT '1 when this probe archived the event',
    probed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,

    INDEX idx_probe_event (event_id, probed_at),
    INDEX idx_probe_time (probed_at),
    FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Event scores - per-event quality scores from the (optional) event scorer.
-- event_id has no FK (scorer rows may outlive an event); composite_score is generated.
CREATE TABLE IF NOT EXISTS event_scores (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    event_id INT NOT NULL,
    scorer_run_id VARCHAR(50) NOT NULL,
    scorer_model VARCHAR(100) NOT NULL,
    scored_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    specificity DECIMAL(3,1) NOT NULL DEFAULT 0.0,
    novelty DECIMAL(3,1) NOT NULL DEFAULT 0.0,
    openness DECIMAL(3,1) NOT NULL DEFAULT 0.0,
    prominence DECIMAL(3,1) NOT NULL DEFAULT 0.0,
    connection DECIMAL(3,1) NOT NULL DEFAULT 0.0,
    substance DECIMAL(3,1) NOT NULL DEFAULT 0.0,
    specificity_reason TEXT DEFAULT NULL,
    novelty_reason TEXT DEFAULT NULL,
    openness_reason TEXT DEFAULT NULL,
    prominence_reason TEXT DEFAULT NULL,
    connection_reason TEXT DEFAULT NULL,
    substance_reason TEXT DEFAULT NULL,
    composite_score DECIMAL(5,2) GENERATED ALWAYS AS (specificity + novelty + openness + prominence + connection + substance) STORED,

    UNIQUE KEY uq_event_run (event_id, scorer_run_id),
    INDEX idx_event_id (event_id),
    INDEX idx_composite (composite_score)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- Dedupe dismissed pairs - event pairs a human reviewer marked as NOT duplicates (so they won't re-surface)
CREATE TABLE IF NOT EXISTS dedupe_dismissed_pairs (
    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    event_id_a INT NOT NULL,
    event_id_b INT NOT NULL,
    reason VARCHAR(500) DEFAULT NULL,
    dismissed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,

    UNIQUE KEY unique_pair (event_id_a, event_id_b),
    INDEX idx_a (event_id_a),
    INDEX idx_b (event_id_b),
    CONSTRAINT chk_order CHECK (event_id_a < event_id_b)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Dedupe dismissed umbrellas - events a reviewer cleared as NOT a problematic
-- umbrella/envelope (e.g. concurrent exhibitions/committees/films sharing a venue
-- calendar), so /recheck-duplicates' umbrella detector won't keep re-flagging them.
CREATE TABLE IF NOT EXISTS dedupe_dismissed_umbrellas (
    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    umbrella_id INT NOT NULL,
    reason VARCHAR(500) DEFAULT NULL,
    dismissed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,

    UNIQUE KEY unique_umbrella (umbrella_id),
    INDEX idx_umbrella (umbrella_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- TAGS (Generic - used by locations and events)
-- ============================================================================

-- Tags are unique within owner scope. After schema setup run
-- scripts/separate_tag_scopes.py --apply --backup <new-path> to install the
-- cross-scope assignment/hierarchy/alias guards (also migrates legacy data).
CREATE TABLE IF NOT EXISTS tags (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    icon_id VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin DEFAULT NULL COMMENT 'Optional custom icon catalog ID; emoji remains the Unicode fallback',
    emoji VARCHAR(10) DEFAULT NULL,
    alt_emoji VARCHAR(10) DEFAULT NULL COMMENT 'Fallback shown on Windows when emoji is a country flag (the system emoji font has no flag glyphs)',
    is_quick_filter TINYINT(1) NOT NULL DEFAULT 0,
    display_order INT DEFAULT NULL,
    type ENUM('tag','keyword') NOT NULL DEFAULT 'keyword' COMMENT 'tag=curated (in hierarchy/filters), keyword=search-only. New AI tags default to keyword; promote explicitly within the owner scope',

    scope ENUM('event','venue') NOT NULL DEFAULT 'event' COMMENT 'Owner namespace; keywords are also scoped',
    UNIQUE KEY unique_tag_name_scope (name, scope),
    INDEX idx_name (name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Location tags (many-to-many)
CREATE TABLE IF NOT EXISTS location_tags (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    location_id INT UNSIGNED NOT NULL,
    tag_id INT UNSIGNED NOT NULL,

    UNIQUE KEY unique_location_tag (location_id, tag_id),
    INDEX idx_location (location_id),
    INDEX idx_tag (tag_id),
    FOREIGN KEY (location_id) REFERENCES locations(id) ON DELETE CASCADE,
    FOREIGN KEY (tag_id) REFERENCES tags(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Event tags (many-to-many)
CREATE TABLE IF NOT EXISTS event_tags (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    event_id INT UNSIGNED NOT NULL,
    tag_id INT UNSIGNED NOT NULL,

    UNIQUE KEY unique_event_tag (event_id, tag_id),
    INDEX idx_event (event_id),
    INDEX idx_tag (tag_id),
    FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE,
    FOREIGN KEY (tag_id) REFERENCES tags(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Event-tag blocks - (event, tag) pairs a judged audit removed as mis-applied.
-- Binding, like dedupe_dismissed_pairs: tag writers (db.upsert_event_tags,
-- backfill_category_tags) skip these so re-crawl tag votes can't re-apply them.
CREATE TABLE IF NOT EXISTS event_tag_blocks (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    event_id INT UNSIGNED NOT NULL,
    tag_id INT UNSIGNED NOT NULL,
    reason VARCHAR(500) DEFAULT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,

    UNIQUE KEY unique_event_tag_block (event_id, tag_id),
    INDEX idx_block_event (event_id),
    INDEX idx_block_tag (tag_id),
    FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE,
    FOREIGN KEY (tag_id) REFERENCES tags(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Tag hierarchy - DAG edges between curated tags (a tag may have multiple parents)
CREATE TABLE IF NOT EXISTS tag_hierarchy (
    parent_tag_id INT UNSIGNED NOT NULL,
    child_tag_id INT UNSIGNED NOT NULL,

    PRIMARY KEY (parent_tag_id, child_tag_id),
    INDEX idx_child (child_tag_id),
    FOREIGN KEY (parent_tag_id) REFERENCES tags(id) ON DELETE CASCADE,
    FOREIGN KEY (child_tag_id) REFERENCES tags(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Tag aliases - maps keyword/synonym aliases to a canonical curated tag (semantic equivalence)
CREATE TABLE IF NOT EXISTS tag_aliases (
    tag_id INT UNSIGNED NOT NULL,
    alias VARCHAR(100) NOT NULL,

    scope ENUM('event','venue') NOT NULL DEFAULT 'event',
    PRIMARY KEY (scope, alias),
    INDEX tag_id (tag_id),
    FOREIGN KEY (tag_id) REFERENCES tags(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Tag disambiguations - context rules picking the right homonym variant (e.g. Drama / Film)
CREATE TABLE IF NOT EXISTS tag_disambiguations (
    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    ambiguous_alias VARCHAR(100) NOT NULL COMMENT 'Normalized AI-emitted tag (e.g. drama)',
    context_tag_id INT UNSIGNED DEFAULT NULL COMMENT 'Rule fires if this tag (or a descendant) is a co-tag; NULL = unconditional fallback',
    target_tag_id INT UNSIGNED NOT NULL COMMENT 'Variant to use when the rule matches',
    priority INT NOT NULL DEFAULT 0 COMMENT 'Higher priority evaluated first; first match wins',

    INDEX idx_alias (ambiguous_alias),
    INDEX fk_dis_ctx (context_tag_id),
    INDEX fk_dis_tgt (target_tag_id),
    FOREIGN KEY (context_tag_id) REFERENCES tags(id) ON DELETE CASCADE,
    FOREIGN KEY (target_tag_id) REFERENCES tags(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- CRAWL DATA (Pipeline tracking)
-- ============================================================================

-- Crawl runs - represents a daily crawl batch (e.g., 20251203)
CREATE TABLE IF NOT EXISTS crawl_runs (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    run_date DATE NOT NULL COMMENT 'The date of the crawl run (YYYYMMDD folder)',
    status ENUM('running', 'completed', 'failed') DEFAULT 'running',
    started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMP NULL,
    notes TEXT DEFAULT NULL,

    UNIQUE KEY unique_run_date (run_date),
    INDEX idx_status (status),
    INDEX idx_run_date (run_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Crawl results - per-website crawl output within a run
CREATE TABLE IF NOT EXISTS crawl_results (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    crawl_run_id INT UNSIGNED NOT NULL,
    website_id INT UNSIGNED DEFAULT NULL COMMENT 'Matched website, if identified',
    filename VARCHAR(255) NOT NULL COMMENT 'Original filename (e.g., cocusocial.json)',
    event_count INT UNSIGNED DEFAULT 0 COMMENT 'Number of events extracted',
    status ENUM('pending', 'crawled', 'extracted', 'processed', 'failed') DEFAULT 'pending',
    crawled_content LONGTEXT DEFAULT NULL COMMENT 'Raw markdown from crawler',
    extracted_content LONGTEXT DEFAULT NULL COMMENT 'Markdown table from Gemini extraction',
    batch_job_name VARCHAR(255) DEFAULT NULL COMMENT 'Gemini batch job name, if extracted via the batch API',
    content_hash CHAR(64) DEFAULT NULL COMMENT 'Hash of crawled_content to detect unchanged pages',
    crawled_at TIMESTAMP NULL,
    extracted_at TIMESTAMP NULL,
    processed_at TIMESTAMP NULL,
    merged_at TIMESTAMP NULL COMMENT 'When this result''s crawl_events went through a merge pass; processed + merged_at IS NULL = stranded merge (interrupted run)',
    error_message TEXT DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

    UNIQUE KEY unique_run_file (crawl_run_id, filename),
    INDEX idx_crawl_run (crawl_run_id),
    INDEX idx_website (website_id),
    INDEX idx_status (status),
    INDEX idx_crawl_results_website_hash (website_id, content_hash, status),
    FOREIGN KEY (crawl_run_id) REFERENCES crawl_runs(id) ON DELETE CASCADE,
    FOREIGN KEY (website_id) REFERENCES websites(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Crawl events - individual events extracted from a crawl result (raw data)
CREATE TABLE IF NOT EXISTS crawl_events (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    crawl_result_id INT UNSIGNED NOT NULL,
    name VARCHAR(500) NOT NULL,
    short_name VARCHAR(255) DEFAULT NULL,
    description TEXT,
    emoji VARCHAR(10),
    location_name VARCHAR(255) DEFAULT NULL COMMENT 'Raw location name from crawl',
    sublocation VARCHAR(255) DEFAULT NULL,
    location_id INT UNSIGNED DEFAULT NULL COMMENT 'Matched location from database',
    url VARCHAR(2000) DEFAULT NULL COMMENT 'Primary event URL',
    raw_data JSON DEFAULT NULL COMMENT 'Full JSON object from crawl',
    content_hash CHAR(64) DEFAULT NULL COMMENT 'SHA-256 hash for deduplication',
    detail_crawl_attempts TINYINT UNSIGNED NOT NULL DEFAULT 0 COMMENT 'Number of detail-crawl re-enrichment attempts on this event URL',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

    INDEX idx_crawl_result (crawl_result_id),
    INDEX idx_name (name(255)),
    INDEX idx_content_hash (content_hash),
    INDEX idx_location_name (location_name),
    INDEX idx_location_id (location_id),
    FOREIGN KEY (crawl_result_id) REFERENCES crawl_results(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Crawl event occurrences - dates/times for crawl events
CREATE TABLE IF NOT EXISTS crawl_event_occurrences (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    crawl_event_id INT UNSIGNED NOT NULL,
    start_date DATE NOT NULL,
    start_time VARCHAR(20) DEFAULT NULL,
    end_date DATE DEFAULT NULL,
    end_time VARCHAR(20) DEFAULT NULL,
    sort_order INT UNSIGNED DEFAULT 0,

    INDEX idx_crawl_event (crawl_event_id),
    INDEX idx_start_date (start_date),
    FOREIGN KEY (crawl_event_id) REFERENCES crawl_events(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Crawl event tags - tags for crawl events
CREATE TABLE IF NOT EXISTS crawl_event_tags (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    crawl_event_id INT UNSIGNED NOT NULL,
    tag VARCHAR(100) NOT NULL COMMENT 'Raw tag string from crawl',

    INDEX idx_crawl_event (crawl_event_id),
    INDEX idx_tag (tag),
    FOREIGN KEY (crawl_event_id) REFERENCES crawl_events(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Event sources - links final events to the crawl events that contributed to them
CREATE TABLE IF NOT EXISTS event_sources (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    event_id INT UNSIGNED NOT NULL,
    crawl_event_id INT UNSIGNED NOT NULL,
    is_primary BOOLEAN DEFAULT FALSE COMMENT 'Is this the primary/first source for this event',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

    UNIQUE KEY unique_event_source (event_id, crawl_event_id),
    INDEX idx_event (event_id),
    INDEX idx_crawl_event (crawl_event_id),
    FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE,
    FOREIGN KEY (crawl_event_id) REFERENCES crawl_events(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Extraction rejections - audit trail of events dropped during extraction/processing
-- (e.g. out-of-window dates, non-events). No FKs so rows survive crawl_result cleanup.
CREATE TABLE IF NOT EXISTS extraction_rejections (
    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    crawl_result_id INT DEFAULT NULL,
    website_id INT DEFAULT NULL,
    rejection_type VARCHAR(50) NOT NULL COMMENT 'e.g. start_too_future, non_event, no_date',
    stage VARCHAR(32) NOT NULL COMMENT 'Pipeline stage that rejected the event',
    event_name VARCHAR(500) DEFAULT NULL,
    event_url VARCHAR(2000) DEFAULT NULL,
    extracted_start_date DATE DEFAULT NULL,
    extracted_end_date DATE DEFAULT NULL,
    details TEXT DEFAULT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,

    INDEX idx_crawl_result (crawl_result_id),
    INDEX idx_created (created_at),
    INDEX idx_type (rejection_type)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- TAG RULES
-- ============================================================================

-- Rules for processing tags extracted from events
CREATE TABLE IF NOT EXISTS tag_rules (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    rule_type ENUM('rewrite', 'exclude', 'remove') NOT NULL COMMENT 'rewrite=map to new tag, exclude=filter out, remove=skip entire event',
    pattern VARCHAR(100) NOT NULL COMMENT 'Tag pattern to match (lowercase)',
    replacement VARCHAR(100) DEFAULT NULL COMMENT 'Replacement tag (only for rewrite rules)',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

    UNIQUE KEY unique_rule (rule_type, pattern),
    INDEX idx_rule_type (rule_type),
    INDEX idx_pattern (pattern)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- USER FEEDBACK
-- ============================================================================

-- Feedback submitted by users via the website
CREATE TABLE IF NOT EXISTS feedback (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    message TEXT NOT NULL,
    user_agent VARCHAR(500) DEFAULT NULL,
    page_url VARCHAR(500) DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

    INDEX idx_created_at (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- USER ACCOUNTS (Optional authentication)
-- ============================================================================

-- Users table - optional accounts for tracking edits
CREATE TABLE IF NOT EXISTS users (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    email VARCHAR(255) NOT NULL,
    display_name VARCHAR(100) DEFAULT NULL,
    password_hash VARCHAR(255) NOT NULL,
    is_admin BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_login_at TIMESTAMP NULL,

    UNIQUE KEY unique_email (email),
    INDEX idx_email (email)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- EDIT HISTORY & SYNC
-- ============================================================================

-- Immutable edit log - tracks all changes to core tables
CREATE TABLE IF NOT EXISTS edits (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    edit_uuid CHAR(36) NOT NULL COMMENT 'UUID for global uniqueness across databases',
    table_name VARCHAR(50) NOT NULL COMMENT 'Table that was edited',
    record_id INT UNSIGNED NOT NULL COMMENT 'ID of the edited record',
    field_name VARCHAR(100) DEFAULT NULL COMMENT 'NULL for INSERT/DELETE, field name for UPDATE',
    action ENUM('INSERT', 'UPDATE', 'DELETE') NOT NULL,
    old_value TEXT DEFAULT NULL COMMENT 'Previous value (NULL for INSERT)',
    new_value TEXT DEFAULT NULL COMMENT 'New value (NULL for DELETE)',
    source ENUM('local', 'website', 'crawl') NOT NULL COMMENT 'Where edit originated',
    user_id INT UNSIGNED DEFAULT NULL COMMENT 'User who made the edit (NULL if anonymous)',
    editor_ip VARCHAR(45) DEFAULT NULL COMMENT 'IP address for anonymous edits',
    editor_user_agent VARCHAR(500) DEFAULT NULL COMMENT 'Browser user agent',
    editor_info VARCHAR(500) DEFAULT NULL COMMENT 'Additional context (e.g., crawl_run:123)',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    applied_at TIMESTAMP NULL COMMENT 'When edit was applied (NULL if pending)',

    UNIQUE KEY unique_edit_uuid (edit_uuid),
    INDEX idx_table_record (table_name, record_id),
    INDEX idx_source (source),
    INDEX idx_created (created_at),
    INDEX idx_user (user_id),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Sync state - tracks sync progress between local and production
CREATE TABLE IF NOT EXISTS sync_state (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    source ENUM('local', 'website') NOT NULL COMMENT 'Which database this tracks',
    last_synced_edit_id INT UNSIGNED DEFAULT NULL COMMENT 'Last edit ID synced FROM this source',
    last_sync_at TIMESTAMP NULL,

    UNIQUE KEY unique_source (source)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Conflicts - pending conflicts for manual review
CREATE TABLE IF NOT EXISTS conflicts (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    local_edit_id INT UNSIGNED NOT NULL,
    website_edit_id INT UNSIGNED NOT NULL,
    table_name VARCHAR(50) NOT NULL,
    record_id INT UNSIGNED NOT NULL,
    field_name VARCHAR(100) DEFAULT NULL,
    local_value TEXT DEFAULT NULL,
    website_value TEXT DEFAULT NULL,
    status ENUM('pending', 'resolved_local', 'resolved_website', 'resolved_merged') DEFAULT 'pending',
    resolved_value TEXT DEFAULT NULL,
    resolved_by INT UNSIGNED DEFAULT NULL COMMENT 'User who resolved the conflict',
    resolved_at TIMESTAMP NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

    INDEX idx_status (status),
    INDEX idx_table_record (table_name, record_id),
    INDEX idx_created (created_at),
    FOREIGN KEY (local_edit_id) REFERENCES edits(id) ON DELETE CASCADE,
    FOREIGN KEY (website_edit_id) REFERENCES edits(id) ON DELETE CASCADE,
    FOREIGN KEY (resolved_by) REFERENCES users(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- GRANTEES (NYSCA Grant Recipients)
-- ============================================================================

-- Grantees table - NYSCA grant recipients for potential website additions
CREATE TABLE IF NOT EXISTS grantees (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(255) NOT NULL COMMENT 'Organization name from NYSCA grant list',
    area VARCHAR(100) DEFAULT NULL COMMENT 'NY region (e.g., New York City, Long Island)',
    website_id INT UNSIGNED DEFAULT NULL COMMENT 'Linked website if added to our database',
    exclusion_reason VARCHAR(500) DEFAULT NULL COMMENT 'Why website was not added (if applicable)',
    notes TEXT DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,

    UNIQUE KEY unique_name (name),
    INDEX idx_area (area),
    INDEX idx_website (website_id),
    FOREIGN KEY (website_id) REFERENCES websites(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- INFRASTRUCTURE
-- ============================================================================

-- Files in database/migrations/ that have been run here (database/apply_migration.py).
CREATE TABLE IF NOT EXISTS schema_migrations (
    filename VARCHAR(255) NOT NULL PRIMARY KEY,
    applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    note VARCHAR(255) DEFAULT NULL COMMENT 'Set when the file was recorded without being run by apply_migration.py'
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Advisory write-lock holder - serializes bulk DB writes across concurrent sessions
-- (connection-scoped MySQL advisory lock; see pipeline/dblock.py).
CREATE TABLE IF NOT EXISTS db_write_lock_holder (
    lock_name VARCHAR(64) NOT NULL,
    holder VARCHAR(128) DEFAULT NULL COMMENT 'Identifier of the session currently holding the lock',
    taken_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,

    PRIMARY KEY (lock_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

SET FOREIGN_KEY_CHECKS = 1;
CREATE TABLE IF NOT EXISTS icon_review_queue (
    emoji_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    emoji VARCHAR(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    source_kind VARCHAR(32) NOT NULL,
    source_id INT DEFAULT NULL,
    source_name VARCHAR(500) DEFAULT NULL,
    observations INT UNSIGNED NOT NULL DEFAULT 1,
    first_seen TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_seen TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    status ENUM('pending','resolved','dismissed') NOT NULL DEFAULT 'pending',
    review_note TEXT DEFAULT NULL,
    INDEX idx_icon_review_status (status,last_seen)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Source-verified venue corrections, bounded to one event identity and date window.
CREATE TABLE IF NOT EXISTS event_venue_overrides (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    website_id INT UNSIGNED NOT NULL,
    event_name VARCHAR(500) NOT NULL,
    source_url VARCHAR(2048) NOT NULL,
    url_prefix TINYINT(1) NOT NULL DEFAULT 0,
    valid_from DATE NOT NULL,
    valid_until DATE NOT NULL,
    location_id INT UNSIGNED DEFAULT NULL COMMENT 'NULL explicitly preserves a reviewed unknown venue',
    location_name VARCHAR(255) NOT NULL,
    sublocation VARCHAR(500) DEFAULT NULL,
    evidence_url TEXT NOT NULL,
    reason TEXT NOT NULL,
    enabled TINYINT(1) NOT NULL DEFAULT 1,
    verified_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (valid_until >= valid_from),
    INDEX idx_website (website_id),
    FOREIGN KEY (website_id) REFERENCES websites(id) ON DELETE CASCADE,
    FOREIGN KEY (location_id) REFERENCES locations(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
-- Explicit positive source ownership; not a duplicate merge or suppression.
CREATE TABLE IF NOT EXISTS event_source_identities (
    event_id INT UNSIGNED NOT NULL,
    crawl_event_id INT UNSIGNED NOT NULL,
    identity JSON NOT NULL,
    review_reason TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (event_id, crawl_event_id),
    FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE,
    FOREIGN KEY (crawl_event_id) REFERENCES crawl_events(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
-- Apply before running the BL03 canonical URL replay guard.
-- Historical crawl_events/raw_data/cache URLs are deliberately preserved.
CREATE TABLE IF NOT EXISTS event_url_exclusions (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    event_id INT UNSIGNED NOT NULL,
    url_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    url VARCHAR(2000) NOT NULL,
    replacement_url VARCHAR(2000) NOT NULL,
    event_snapshot LONGTEXT NOT NULL COMMENT 'Exact reviewed name, venue and all sessions',
    evidence TEXT NOT NULL,
    reviewed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_event_url_exclusion (event_id,url_hash),
    FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Event links the link check opened and found unusable for a visitor (pipeline/link_checks.py)
CREATE TABLE IF NOT EXISTS broken_links (
    url_hash CHAR(40) CHARACTER SET ascii COLLATE ascii_bin NOT NULL PRIMARY KEY COMMENT 'sha1 of link_sessions.page_key(url)',
    url VARCHAR(2000) NOT NULL,
    reason VARCHAR(200) NOT NULL COMMENT 'gone, over, sign-in, no such address, ...',
    checked_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_broken_links_checked (checked_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
