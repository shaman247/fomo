-- Event links that `scripts/check_main_links.py` opened and found unusable for a visitor.
-- Apply with: python database/apply_migration.py 20261227_broken_links.sql
-- Reversible: DROP TABLE broken_links (the export then needs the code before this change).
CREATE TABLE IF NOT EXISTS broken_links (
    url_hash CHAR(40) CHARACTER SET ascii COLLATE ascii_bin NOT NULL PRIMARY KEY COMMENT 'sha1 of link_sessions.page_key(url)',
    url VARCHAR(2000) NOT NULL,
    reason VARCHAR(200) NOT NULL COMMENT 'gone, over, sign-in, no such address, ...',
    checked_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_broken_links_checked (checked_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
