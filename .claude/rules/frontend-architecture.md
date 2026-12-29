---
paths:
  - "src/js/**"
  - "src/css/**"
  - "src/index.html"
  - "src/about.html"
---

# Frontend Architecture

## Stack

- MapLibre GL JS v6.16.0 (self-hosted in `vendor/`) with Protomaps vector tiles. 6.x is ESM-only: an inline `<script type="module">` in `index.html` imports `vendor/maplibre-gl.mjs`, points it at `vendor/maplibre-gl-worker.mjs`, prewarms the worker and sets `window.maplibregl`. Module scripts run before `DOMContentLoaded`, so the IIFE bundle may reference `maplibregl` only from `App.init()` onward, never at evaluation time.
- Vanilla JS with IIFE module pattern (no framework, no bundler)
- CSS with `@import` chain (no preprocessor)

## Browser support

**The oldest browser that must work is iOS 16** (Safari 16.6, the last version it gets; every browser on an iPhone uses that engine). The app may look plainer there than in a current browser, but it must load and stay usable.

- **Nothing is converted for old browsers.** `build.js` lowers JS syntax to es2020, but not new methods, selectors or any CSS. An unknown selector in `matches()` / `querySelector()` throws: `:popover-open` stopped the whole app from starting on iOS 16 (BL97, 2026-11-13).
- So a feature newer than Safari 16.6 needs a check or a fallback. `js/core/popoverSupport.js` is the example. In CSS, put the plain value first or use `@supports`. An unknown name in a selector list drops the whole rule.
- `scripts/frontend_smoke.py` has a `no-popover` case. It takes away the Popover API only; it is not Safari 16.
- `color-scheme` follows the theme in `variables.css`, `about.html` and `privacy.html`, so what the browser draws itself (select lists, scrollbars, input buttons) is dark too. A new page with its own colors needs it as well.

### Looking up a Modern Web Guidance guide

Google's [Modern Web Guidance](https://github.com/GoogleChrome/modern-web-guidance) has ~200 short guides on current HTML, CSS and JS, each with its browser support. Look one up before using a browser feature that is new to this codebase or before building a new kind of control; small edits don't need it. Read it at a fixed release, which installs nothing, runs nothing and sends no telemetry:

```bash
# Find a guide (path contains the topic)
gh api 'repos/GoogleChrome/modern-web-guidance/git/trees/v1.0.5?recursive=1' --jq '.tree[].path' | grep 'guides/.*dialog'
# Read it
gh api 'repos/GoogleChrome/modern-web-guidance/contents/skills/modern-web-guidance/guides/ui-components/dialog.md?ref=v1.0.5' -H 'Accept: application/vnd.github.raw'
```

- **Its idea of "safe" is too new for us.** "Baseline Widely available" includes features that need Safari 17.5, such as `light-dark()`. Ignore that label and read the Safari version in the "Supported by" line; above 16.6, use the guide's fallback.
- This file and the existing interface win over a guide. Don't rewrite working code only because a guide prefers a newer way.
- **Don't install the plugin or the `npx` tool** (reviewed 2026-12-26): it tells agents to run its newest version before every frontend task, and it reports searches to Google unless `DISABLE_TELEMETRY=1` is set.

## City config (`window.__CITY__`)

City-specific frontend values are NOT hardcoded — `build.js` injects them from `config/<FOMO_CITY>.yaml` as a `window.__CITY__` global (prepended to the bundle) + `{{TOKEN}}` branding replacement in `index.html` (see `.claude/rules/build-system.md`). Readers:
- `script.js` `App.config`: `MAP_INITIAL_VIEW`/`MAP_INITIAL_ZOOM` come from `window.__CITY__.map`.
- `utils.js`: `getTodayInZone()` / `parseDateInZone()` / `getZoneOffset()` use `window.__CITY__.timezone` (generic `Intl` offset — any IANA zone, not just US DST).

## Module Load Order

Defined by `<script>` tags in `src/index.html`:
core (constants, utils, formatColors, schedule, historyManager, urlParams) → data → tags → UI → map → script.js (App)

## The look

Since December 2026 the app looks like a printed poster: flat colors, dark ink on paper, no gradients, shadows or borders where a color does the job. Keep to it when adding something:

- **One paper color for each of the eleven groups of formats, and one for Other** (`FormatColors.PAPERS`, the same as `--paper-<group>` in `variables.css`; tests compare them and keep any two of them apart). The papers named after a color (`--paper-coral`) are for the filters, one each, and for interests. The teal of buttons (`--accent-color`) is a paper too, the same in both themes; as text it is `--accent-text`, much darker in the light one. An interest can have any of the twelve in `InterestLook.COLORS`. Text on paper is always `--ink`. Color means a format or a choice; everything else is quiet. The dots beside the names in the Format menu are the legend for the dots on the map.
- **The light theme is paper too**: warm whites, not grays. What lies on a surface is a step darker (`--tertiary-bg`), what drops down over it a step lighter (`--menu-bg`). `about.html` and `privacy.html` have a copy of the ground color.
- **Never black on white in the dark theme, nor white on black in the light one.** Menus and dialogs are one solid surface (`--menu-bg`, `--secondary-bg`).
- **The headline says what the map shows**, and each of its words opens its filter. A new filter needs its words in `HeadlineText`.
- **One saves an event, and follows a place or a topic**: a star keeps one event; an interest keeps tags, words, formats, areas and places under a name, and favors the events that fit it best instead of asking how its parts go together. The places one follows are such an interest, "My places". One row below the headline switches between everything, the saved events and each interest. There are no "Favorites" any more, and no star on a place. Rules for each are in `src/js/ui/CLAUDE.md`.
- **The map comes first.** What lies on it has no ground unless it is a filter or a button, phones give it one row at the top and a second one that is only a `+` until something is saved, and no swipe covers it by accident.
- Pills are tight: 3–5px above and below the text, 7–8px beside it. No text in a card is below 14.5px.
- **An animation shows where something came from.** What opens over the page (popup, menu, calendar, dialog, message) comes in the same way, in `--arrive`; the list slides from its edge, the next card from its side, the map travels. What changes in place, and what closes, changes at once. The rule is in `js/ui/motion.js`; use it instead of a new animation.
- **Filters, search and date answer alike**: a lighter ground while hovered or open, a ring only for who uses Tab (`UIManager.watchPointer`). Menus begin at the left edge of their button, moved in only where the window ends.
- What is hovered or open on the map has the color of its event, as in the list and on the card.
- Icons are at full strength. Text that lies over one has an outline in the color of its block.
- Dates are written in full ("Saturday, Jan 3"), ranges with "to". What is on says "Now until 6pm" or "Now since 1pm". An address ends before the country (`Utils.formatAddress`, `short_address` on the pages).
- **An event looks the same wherever it is listed**: the row of `ListView`, also for search results; the saved events and the card use the same words (`EventTimes`). More of a list is behind "Show N more", a quiet button.
- Every arrow is the one drawn in `layout.css` (`.open-arrow`), every ✕ the same SVG: the app font has neither.
- Dialogs, messages, event pages, About and Privacy follow all of this too.

## Data Files (`src/data/`)

- `events.day0.json` … `events.day3.json` — events occurring on each of the next 4 calendar days or in that day's night, until 5am (an event with multi-day occurrences appears in every chunk it touches; frontend dedupes by backend `id`)
- `events.remainder.json` — events with at least one occurrence past day 3 (within the 90-day future window)
- `events.day0.desc.json` … `events.day3.desc.json` / `events.remainder.desc.json` — per-chunk `{id: description}` companion files (descriptions are split out so the main event chunks stay small; loaded lazily/separately by `src/js/data/dataLoader.js`)
- `locations.day0.json` … `locations.day3.json` / `locations.remainder.json` — venues referenced by events in each chunk
- `organizers.json` — `{id: {name, url, emoji, description}}` map of event organizers (aggregators/unknown sources dropped, and an organizer whose only venue is the event's venue)
- `manifest.json` — `{ days: ["YYYY-MM-DD", …], remainderChunks, chunkDates, eventCount, exportedAt }` (`chunkDates`: `[first, last]` date of the events in each remainder chunk; missing in exports before January 2027); the frontend picks the chunk matching today's date in the configured timezone (`window.__CITY__.timezone`, via `Utils.getTodayInZone()`) for Phase 1, and if today isn't in the manifest it renders the first two tail chunks and fills in; with `chunkDates` it asks only for chunks that can hold the date, without it stops at the first chunk that starts later
- `tag_hierarchy.json` — exported tag DAG for filter panel
- `tags.json` — geotags list (generated by `build.js` from `config/<FOMO_CITY>.yaml`; gitignored)
- `map-style-light.json` / `map-style-dark.json` — MapLibre styles

## Event and venue pages (`src/pages/`, PHP)

`.htaccess` sends `/event/<id>…`, `/venue/<id>…`, `/events…`, `/mcp`, `/calendar/<token>.ics` and the sitemaps to `pages/index.php`, which reads the address itself: a page, a preview picture (`.png`), a calendar file (`.ics`), a redirect to the right name or to the event a merged one became, or a 404. Pages never touch the database: `pipeline/page_data.py` writes `src/data/pages/` (gzipped JSON split by id, icons as PNG, sitemaps) after every export, and `uploader.py` sends it with the data. Everything else in `pages/` and all of `data/pages/` is refused by `.htaccess`.

- `URLParams.eventSlug` and `page_data.slug` must give the same words; both tests use the same examples.
- `frame.php` holds what every page starts and ends with; `lists.php` the choosing of events, shared by `list.php` and `mcp.php`.
- **Lists** (`list.php`): `/events[/area][/free][/topic][/when]`, `.json` at the end for data. `when` is `today`, `tonight`, `tomorrow`, `this-weekend` or a date; none is the next 7 days. Another order of the parts redirects. Areas and topics are `frontend.list_pages` in the city config; every geotag is an area too. The server works out the time words, from `data/pages/days/` (one file for each of the next 100 days, best first) and `runs.json.gz` (exhibitions), so a page is right between exports.
- **Which 40 of 1,400:** `page_data._score` (one-off before regular, described before bare, not seen for 30 days last; `TYPE_SCORES` by format), then `mixed()` lets one venue have 2 and one format 7 places on the first page.
- **Search engines** get few of the possible lists: `SITEMAP_MINIMUM` events a week, two parts at most, neighborhoods alone, and no area's topic that holds `NEAR_COPY` of all the topic's events in four weeks (New York City has 91 % of all comedy). `index.php` leaves ended events out of `sitemap-events.xml` as it is asked for, so it stays right between exports. A list that is not in the sitemap says `noindex`, so the answer does not change during the week.
- **Structured data** (schema.org, `frame.php` prints it) follows Google's Event, Breadcrumb and site-name pages, read 2026-12-26. Event pages: one `Event` per date, address in parts (`postal_address`; an address it can't take apart safely stays whole), a price of 0 only for events marked free, no organizer (we often know only who listed it). Event and venue pages: the line above the card (`area_trail`) and the same steps as `BreadcrumbList`. The home page: `WebSite` with the name. Left out on purpose: LocalBusiness on venue pages, Dataset, and Carousel, which has no events. Everything in it must also be visible on the page.
- **Online events:** `onlineOnly` in the event files (`delivery.is_online_only`) makes the page, its preview picture and calendar file say "Online" and only name the host; Google does not take those as events. Hybrid and unclear ones keep the address, with "Also listed as online".
- **`/mcp`** (`mcp.php`): the same data as read-only tools for AI assistants, no login, nothing kept. `scripts/bot_report.py` counts who uses it and the pages, from the server's access log.
- **"Last checked"** is the last crawl that found the event on a site (`page_data.load_facts`), not the last crawl of the site. `free` is true or missing, never false: most sites don't say.
- `index.html` has a `<noscript>` with links to the lists. Without it, a reader without JavaScript finds no events at all.
- The pages have the app's look: the name on the paper of its format (`--paper` on `body`), flat pills, the chosen filter in its color (`data-kind` on the `nav`). Times are worded by `hours`, `date_line` and `live_text` in `lib.php`, which `/mcp` and the preview pictures use too.
- `page.css` imports the app's `variables.css`; `build.js` `buildPages()` puts them together and versions the font.
- Links in the app shell are relative, so the shell must never be served under `/event/`: offline, `sw.js` redirects those addresses to the root.
- Run it locally: `php -S localhost:8000 -t dist pipeline/tests/pages_router.php` (applies the rules of `dist/.htaccess`; `?now=2027-03-05T20:30` sets the clock there).
- `SavedCalendar` (`js/ui/savedCalendar.js`) sends nothing until the visitor turns it on. Its counts come from the server's answer, because the app's own data may still hold repeated dates.

## Offline caching

Three layers, each owning one resource class (nothing double-cached):

- **Service worker** (`src/sw.js` template → `dist/sw.js`, see build-system.md): precaches the app shell (bundles, vendor, Inter fonts, map styles); runtime-caches protomaps tiles (cache-first, FIFO cap 400, 30-day max age) so visited areas render offline. Version queries (`?v=`) must match; another version is served only offline. Activation removes old app bundles from the runtime cache and caps it at 600 files. Passes `data/*.json` through untouched. Registered at the END of `App.init()` (never competes with the critical path), feature-detected (`CITY.swEnabled !== false`).
- **DataCache** (`src/js/data/dataCache.js`): IndexedDB (`fomo-data-cache`) holding each data file's UTF-8 response bytes (parsed on read; storing parsed JSON cost a ~165 ms structured clone per 3 MB chunk at 4× CPU) + a `snapshot` meta record (`complete`, `manifestDays`, `savedAt`, per-file SHA-256 `hashes`, `schemaVersion` 5). Version-4 snapshots (parsed-data records, FNV hashes) are still read in place and become byte records on their first background refresh; older bundles wipe a version-5 snapshot rather than misread it. `App.init()` decides the session's mode once: a complete + <14-day snapshot → render entirely from cache; otherwise network with write-through, stamped complete at the end of Phase 2 (`_markSnapshotComplete` in `dataLoader.js`). Any IDB failure flips a `broken` flag → silent network-only degradation.
- **Background refresh** (`dataLoader.js` `backgroundRefresh`; changed files are saved in one transaction, `DataCache.replaceSnapshot`): cache-mode sessions refresh 3 s after init and on `visibilitychange` at most hourly (5 s after the tab is visible, skipped if it is hidden again by then: a just-woken laptop's network isn't back yet), and reload outright when the date rolled over (the date pipeline is fixed at load). `_fetchFreshSnapshot` first reads `data/query-manifest.json`, the SHA-256 of every data file (written by `pipeline/query_snapshot.py` at upload and by `build.js`, published last), then the manifest. A file whose inventory hash equals the cached one is not downloaded; its bytes are read from IndexedDB only if another file changed. So an unchanged refresh costs the inventory, the manifest and `tags.json` (not in the inventory). The inventory is trusted only when its `manifest.json` hash matches the manifest just downloaded (every export rewrites `exportedAt`); otherwise, or on a 404, every file is downloaded as before. Downloads run 4 at a time, stop at the first failure, use `REFRESH_FETCH` (`no-cache`, because a same-day re-export changes the chunks under the same URLs, and low priority, so map tiles go first) and are `quiet`: a failed refresh only warns, so it never reaches the client error reporter. **Why the inventory:** WebKit never revalidates these fetches (0 of ~7,900 Safari/iOS data responses were a 304 in Dec 2026), so before it every refresh re-downloaded all ~135 files (~12.5 MB). Identical hashes → no-op (bodies matching the cached hash are not even parsed); otherwise a staged rebuild on a detached state object → `_swapRefreshedState` → re-render preserving filters/search/open popup, and only changed records are rewritten in IndexedDB. Tests: `src/js/tests/dataCache.test.cjs`.

**Swap gotcha**: FilterPanelUI/PopupContentBuilder/TagColorManager capture REFERENCES to `tagDescendantsOf`/`tagParentsOf`/`tagChildrenOf`/`tagEmojiMap`/`hierarchyTagsSet`/`structuralFormatTags`/`geotagsSet` at init — `_swapRefreshedState` (`dataLoader.js`) refills these in place; reassigning would strand the captured references (and `processTagHierarchy` refills `structuralFormatTags` in place for the same reason).

The native apps (`mobile/ios`, `mobile/android`) inherit all of this through their WebViews; iOS additionally needs `WKAppBoundDomains` + `limitsNavigationsToAppBoundDomains` for the SW half (IndexedDB works regardless). Android needs nothing.
