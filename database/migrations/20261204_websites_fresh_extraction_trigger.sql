-- D11 (old A13, BL103/BL119, 2026-12-04): editing a post-crawl extraction setting forces a fresh extraction.
--
-- db.find_prior_crawl_with_same_content copies a prior extraction whenever the crawled page text is
-- byte-identical. The hash covers crawled content only, so every setting that acts AFTER the crawl was
-- invisible until someone set websites.fresh_extraction_after by hand (w93, w50, w990, w6086 and nine
-- gallery rows on 11-24; NECS w2573 on 12-02). This trigger sets it whenever one of them changes:
--   notes                    the site's extraction instructions (listing and detail prompts)
--   process_images           whether flyer images reach the packet (agent_run)
--   excluded_title_patterns  records dropped before chunking (extractor.drop_excluded_records)
--   force_chunked, max_records_per_chunk   chunking (extractor.resolve_extraction_settings)
--   blocked_location_names   processor drop list; copied rows are not re-filtered
--   roving_organizer         venue fallback; a copy keeps its stored pin when the resolver refuses
-- Left out on purpose: max_batches and max_content_chars (no longer truncate agent work; the
-- extractor's max_batches auto-bump must not force re-extractions), crawl-side settings and
-- website_urls.js_code (they change the crawled text, so the hash already moves), merge/export-time
-- columns (strict_name_match, rotating_listing, parent_website_id: merge reads them live).
-- Self-clearing: the fresh extraction is newer than the timestamp. An UPDATE that changes a watched
-- column always ends with fresh_extraction_after = NOW(), whatever value it assigned.
-- One statement without BEGIN/END, so mysql < file, database/setup.py's ';' split and
-- mysql-connector all run it without DELIMITER. Reversible: DROP TRIGGER websites_extraction_settings_fresh.
-- Apply: /Applications/XAMPP/xamppfiles/bin/mysql -u root fomo < database/migrations/20261204_websites_fresh_extraction_trigger.sql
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
