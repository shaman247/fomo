# Fomo Admin Dashboard

A single-page admin interface for managing the fomo.nyc event aggregation system.

## Overview

The admin dashboard provides a unified view of:
- **Websites** - Event sources with crawl status and history
- **Locations** - Venues with coordinates and linked websites
- **Events** - Aggregated events from all sources
- **Tags** - Event categorization and tag statistics

## Access

The admin has no login. It reads and writes the local database and answers only this machine, under `localhost` or
`127.0.0.1` (`db_config.php`). Open `http://localhost/<checkout>/src/admin/` while Apache and MariaDB run. It is not part of
the deployed site. Changes need the `X-Fomo-Admin: 1` header, which another website can't send, and are recorded in `edits`.

## Features

### Single-Page Navigation
All interactions (tab switching, sorting, filtering, pagination) happen via AJAX without page reloads. The URL remains static at `/admin/`.

### Detail Panel
Click any row to open a detail panel on the right showing comprehensive information. The panel supports:
- **Cross-entity navigation** - Click linked entities (locations, websites, tags, events) to navigate between them
- **History navigation** - Back/forward buttons (`<` `>`) and keyboard shortcuts
- **Persistent state** - Panel stays open when switching tabs or sorting

### Keyboard Shortcuts
| Key | Action |
|-----|--------|
| `Escape` | Close detail panel |
| `Alt + ←` | Navigate back in detail history |
| `Alt + →` | Navigate forward in detail history |

## File Structure

```
admin/
├── index.php            # Main SPA entry point
├── api.php              # Client-side data API (?type=websites|locations|events|tags)
├── admin.js             # Client-side JavaScript
├── admin.css            # Styles
├── db_config.php        # Access check, database connection and helpers
├── websites_detail.php  # Website detail fragment
├── locations_detail.php # Location detail fragment
├── events_detail.php    # Event detail fragment
└── tags_detail.php      # Tag detail fragment
```

## Architecture

### PHP Backend
- `index.php` is a thin shell page that loads its data client-side
- `api.php?type=<tab>` returns JSON datasets (`websites`, `locations`, `events`, `tags`); the JS renders tables/toolbars client-side
- Detail pages return HTML fragments loaded into the detail panel

### JavaScript Frontend
- `AdminData` caches fetched per-tab data for instant switching
- `State` tracks the current tab, sort, and filter state
- `detailHistory` maintains navigation history for back/forward
- Prefetching loads other tabs in background after initial load

### CSS
- Dark theme with CSS custom properties
- Hidden scrollbars (content still scrollable)
- Responsive detail panel (fixed 504px width)

## Database Tables Used

- `websites` - Crawl sources
- `locations` - Venue data
- `events` - Deduplicated events
- `event_occurrences` - Event dates/times
- `event_tags` / `tags` - Tag associations
- `crawl_runs` / `crawl_results` - Crawl history
- `website_locations` - Website-location links
- `edits` - Edit log; hiding or showing an event adds rows here
