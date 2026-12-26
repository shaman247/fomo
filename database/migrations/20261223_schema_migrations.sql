-- Record which files in this folder have been run (audit 2026-12-23, DB-3).
-- Apply with: python database/apply_migration.py 20261223_schema_migrations.sql
--
-- The INSERT marks every earlier migration as run. That is true for the main database (its structure
-- matched schema.sql on 2026-12-23). For any other database, first check that
-- `python database/migrate_schema.py --dry-run` reports nothing missing.
-- Reversible: DROP TABLE schema_migrations.
CREATE TABLE IF NOT EXISTS schema_migrations (
    filename VARCHAR(255) NOT NULL PRIMARY KEY,
    applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    note VARCHAR(255) DEFAULT NULL COMMENT 'Set when the file was recorded without being run by apply_migration.py'
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

INSERT IGNORE INTO schema_migrations (filename, note) VALUES
    ('20260908_agent_event_icons.sql', 'ran before this record existed'),
    ('20260908_event_icons.sql', 'ran before this record existed'),
    ('20260908_icon_review_queue.sql', 'ran before this record existed'),
    ('20260908_tag_icons.sql', 'ran before this record existed'),
    ('20260910_event_liveness_probes.sql', 'ran before this record existed'),
    ('20260922_event_venue_overrides.sql', 'ran before this record existed'),
    ('20260922_location_alias_portability.sql', 'ran before this record existed'),
    ('20260923_event_merge_redirects.sql', 'ran before this record existed'),
    ('20261001_event_url_exclusions.sql', 'ran before this record existed'),
    ('20261001_reviewed_source_identities.sql', 'ran before this record existed'),
    ('20261001_unknown_venue_overrides.sql', 'ran before this record existed'),
    ('20261012_websites_excluded_title_patterns.sql', 'ran before this record existed'),
    ('20261012_websites_fresh_extraction_after.sql', 'ran before this record existed'),
    ('20261016_location_closed_match_policy.sql', 'ran before this record existed'),
    ('20261120_drop_websites_js_code.sql', 'ran before this record existed'),
    ('20261204_websites_fresh_extraction_trigger.sql', 'ran before this record existed');
