-- BL10 / BL103 (2026-11-20): drop the site-level script column.
-- In-page scripts live on website_urls.js_code (one per crawl URL). The crawler never
-- selected websites.js_code (db._WEBSITES_DUE_SELECT), its dead fallback read was removed
-- on 2026-11-20, and every row was NULL when this ran (6,379 websites, 0 non-null).
ALTER TABLE websites
    DROP COLUMN IF EXISTS js_code;
