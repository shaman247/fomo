"""
Event export module.

Exports events from the database to JSON files for the website.
"""

import json
import os
import re
import sys
from datetime import date as date_type, datetime, timedelta

import city_config
import db
import occurrence_provenance
from publishability import PUBLISHABLE_WEBSITE_GATE as _PUBLISHABLE_WEBSITE_GATE
from event_types import EVENT_TYPES_BY_CATEGORY, EVENT_TYPES, FORMER_CATEGORIES, TYPE_LABELS, separate_format_topics
from tag_canonicalization import stored_tag_mapping
from export_chunks import remove_unlisted_chunks, write_json, write_remainder_chunks, write_text
from event_icon_assignments import load_assignments, export_icon, export_contexts
from icon_catalog import resolve_icon
from link_checks import load_broken_links, visitor_links
from link_sessions import load_link_sessions, page_key
from constants import get_active_date_window
from overnight_occurrences import _clock_minutes
from delivery import canonical_location_label
from processor import sublocation_redundant_with_address
from short_titles import series_heads, short_titles

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

# Number of single-day chunks to emit (today, +1, +2, +3). Everything else
# goes into the "remainder" chunk. Frontend loads the chunk matching its
# current date in Phase 1 and the rest in Phase 2.
NUM_DAY_CHUNKS = 4
# Minutes after midnight: a night lasts until 5am, and what starts from 9pm without a listed
# end counts as on for three hours (EARLY_MORNING_CUTOFF_HOUR, ASSUMED_LENGTH_MS in constants.js).
NIGHT_ENDS, LATE_START = 5 * 60, 21 * 60


AUTOMATIC_SECTIONS = ('Events', 'Ongoing')


def event_section(occurrences):
    """'Ongoing' for a run over 14 days or more than 4 dates over more than 21 days,
    else 'Events'. occurrences: (start_date, end_date) pairs ordered by start_date."""
    if any(start and end and (end - start).days > 14 for start, end in occurrences):
        return 'Ongoing'
    if len(occurrences) > 4:
        first, last = occurrences[0][0], occurrences[-1][0]
        if first and last and (last - first).days > 21:
            return 'Ongoing'
    return 'Events'


def _chosen_sections(cursor):
    """{event_id: section} set by hand: the newest recorded edit of the field.

    The classifier and the span-repair scripts write no edit row, so a recorded value is
    a decision (a course whose sessions are listed one by one, for example). Clearing the
    field to NULL, recorded or not, hands the event back to the rule."""
    cursor.execute("""
        SELECT record_id, new_value FROM edits
        WHERE table_name = 'events' AND field_name = 'section'
        ORDER BY id
    """)
    return dict(cursor.fetchall())


def classify_event_sections(cursor, connection):
    """Set every active event's section (Events/Ongoing) from its current dates.

    Runs before each export, because a later crawl can turn two dates into a weekly
    series, or the reverse. All stored dates count, past ones included: a weekly series
    stays Ongoing when its source lists only the next two dates. Left alone: a value
    chosen by hand (_chosen_sections) and any value other than Events/Ongoing.
    """
    chosen = _chosen_sections(cursor)
    cursor.execute("""
        SELECT e.id, e.section, eo.start_date, eo.end_date
        FROM events e
        JOIN event_occurrences eo ON eo.event_id = e.id
        WHERE e.archived = FALSE
          AND e.suppressed = FALSE
        ORDER BY e.id, eo.start_date
    """)
    stored, occurrences = {}, {}
    for event_id, section, start_date, end_date in cursor.fetchall():
        stored[event_id] = section
        occurrences.setdefault(event_id, []).append((start_date, end_date))

    changes = {}
    for event_id, section in stored.items():
        if section is not None and (section not in AUTOMATIC_SECTIONS or chosen.get(event_id) == section):
            continue
        current = event_section(occurrences[event_id])
        if current != section:
            changes.setdefault(current, []).append(event_id)

    for section, event_ids in changes.items():
        for i in range(0, len(event_ids), 1000):
            chunk = event_ids[i:i + 1000]
            # A derived label is not an edit of the event: keep updated_at, which the
            # span-repair scripts read as "touched by the latest run".
            cursor.execute(f"""
                UPDATE events SET section = %s, updated_at = updated_at
                WHERE id IN ({','.join(['%s'] * len(chunk))})
            """, (section, *chunk))

    connection.commit()
    cursor.execute("SELECT COUNT(*) FROM events WHERE section = 'Ongoing' AND archived = FALSE AND suppressed = FALSE")
    ongoing_count = cursor.fetchone()[0]
    print(f"  Classified {sum(map(len, changes.values()))} events ({ongoing_count} ongoing)")


def _alias_key(text):
    """Case/whitespace-insensitive comparison key for alias dedup."""
    return ' '.join((text or '').lower().split())


def select_location_aliases(name, short_name, alternate_names):
    """Pick the alternate names worth shipping for frontend search.

    The frontend matches by substring over the location's name + short_name,
    so an alias already contained in either (or in another kept alias) adds
    nothing and is dropped. Order and spelling of the first occurrence win.
    """
    covered = [_alias_key(name), _alias_key(short_name)]
    kept = []
    for alt in alternate_names or []:
        key = _alias_key(alt)
        if not key or any(key in c for c in covered if c):
            continue
        # A longer alias that contains an already-kept shorter one supersedes it.
        kept = [k for k in kept if _alias_key(k) not in key]
        kept.append(alt.strip())
        covered.append(key)
    return kept


def get_active_locations(events, all_locations):
    """Export only the venues referenced by this chunk's events.

    Coordinates identify a point, not a venue: unrelated tenants and generic
    building fallbacks can share the same geocode. Events export their canonical
    location_id as place_id, so membership must use that foreign key.
    """
    active_ids = {event['place_id'] for event in events if event.get('place_id') is not None}
    return [loc for loc in all_locations if loc['id'] in active_ids]


# Day-precision dates embedded in an event URL. Recurring programs on Tribe,
# Squarespace and their kin publish one dated permalink per occurrence
# (`/event/chair-yoga/2026-08-11/`), and the merger pools them all onto the one
# event — so the URL list carries a mix of past and upcoming links.
#
# A bare year is NOT a date: `/long-play-2026`, `/summer-2026` and
# `/member-mornings-iris-van-herpen-2026` are slugs, and reading them as
# January 1st would rank a live URL as expired. Both patterns therefore require
# day precision. (`MM-DD-YYYY` is matched second so `2026-08-15` can't be read
# as a month.)
#
# The separator must be the SAME on both sides, or Brooklyn Museum's
# `…/member-mornings-iris-van-herpen-2026/08-15-2026` reads its slug's year
# together with the US date's month and day ("2026/08-15") and lands on the
# wrong year whenever the two disagree.
_URL_DATE_PATTERNS = (
    re.compile(r'(?<!\d)(20\d{2})([-/])(\d{1,2})\2(\d{1,2})(?!\d)'),   # YYYY-MM-DD
    re.compile(r'(?<!\d)(\d{1,2})([-/])(\d{1,2})\2(20\d{2})(?!\d)'),   # MM-DD-YYYY
)


def _url_host(url):
    """Lowercased hostname without `www.`, or '' when it cannot be parsed."""
    match = re.match(r'^https?://([^/?#]+)', (url or '').strip(), re.I)
    if not match:
        return ''
    host = match.group(1).split('@')[-1].split(':')[0].lower()
    return host[4:] if host.startswith('www.') else host


def url_embedded_date(url):
    """The day-precision date a URL names, or None when it names no date."""
    for index, pattern in enumerate(_URL_DATE_PATTERNS):
        match = pattern.search(url or '')
        if not match:
            continue
        try:
            if index == 0:
                year, month, day = (int(match.group(1)), int(match.group(3)),
                                    int(match.group(4)))
            else:
                month, day, year = (int(match.group(1)), int(match.group(3)),
                                    int(match.group(4)))
            return datetime(year, month, day).date()
        except ValueError:
            return None
    return None


def _load_source_sites(cursor):
    """event_id -> set of website_ids that sourced it (merged events carry
    several). Used to attribute multiple organizer chips per event."""
    source_sites_by_event = {}
    cursor.execute("""
        SELECT es.event_id, cr.website_id
        FROM event_sources es
        JOIN crawl_events ce ON es.crawl_event_id = ce.id
        JOIN crawl_results cr ON ce.crawl_result_id = cr.id
        WHERE cr.website_id IS NOT NULL
    """)
    for ev_id, src_wid in cursor.fetchall():
        source_sites_by_event.setdefault(ev_id, set()).add(src_wid)
    return source_sites_by_event


# `/event/chair-yoga/2026-08-11/` (or `…/2026-08-11/2/`) is the page of that one
# occurrence, whatever other dates its listing gave. A date in the middle of the path
# is not: nypl.org's `/2027/01/03/crafty-sundays` serves every Sunday of the month.
_OCCURRENCE_PAGE_RE = re.compile(r'/20\d{2}-\d{2}-\d{2}(?:/\d{1,2})?/?$')


def _link_dates(url, sessions):
    """((first day, last day) spans, exact) of the dates a page is about.

    The page of one occurrence says so itself. Otherwise the crawl's page-to-date
    record is the best evidence, then a date in the address, then the dates of the
    listing that linked the page.
    """
    if _OCCURRENCE_PAGE_RE.search(url) and url_embedded_date(url):
        return {(url_embedded_date(url),) * 2}, True
    if sessions and sessions.exact:
        return sessions.spans, True
    named = url_embedded_date(url)
    if named:
        return {(named, named)}, False
    return (sessions.spans if sessions else set()), False


def _next_link_day(spans, current_date):
    """The next day of `spans`, or None when all of them are over."""
    return min((max(first, current_date) for first, last in spans if last >= current_date),
               default=None)


def order_event_urls(urls, current_date, page_sessions=None, broken=frozenset()):
    """Return `urls` with, for each site, the page of the next coming date first.

    A visitor gets one link per site, the first of that site's links here, and the
    very first one as the main link. `event_urls.sort_order` alone does not pick it:
    ties are common (116 live events held more than one `sort_order = 0` row on
    2026-08-17) and the primary goes stale on its own, since the page of the next
    occurrence is the page of a finished one a week later. On 2026-12-27, two weeks
    after the last crawl, 1,700 of 22,898 live events led with the page of a
    finished session ("This class has already passed") while a page of a coming one
    was stored behind it.

    `page_sessions` is this event's `link_sessions.load_link_sessions` entry. A
    site's first link moves only when it is demonstrably over, or when the crawl
    itself gave it a later date than another page; the page of the earliest coming
    date then takes its place, pages of the site's newest crawl before ones it no
    longer lists. Everything else keeps the incoming order.

    Links that lead a visitor nowhere (`link_checks`; `broken` holds the pages found
    not to open) are left out first, unless the event has nothing else. Where a site's
    page was found not to open, its pages of finished dates go too: sites that remove
    or close the page of a past session do so for all of them.

    Only pages of the same host trade places. That is the over-merge guard: e139847
    held an expired `nypl.org` Chair Yoga link beside an upcoming *NYC Parks* one,
    a different program at a different organization.
    """
    page_sessions = page_sessions or {}

    def is_over(url):
        spans, _exact = _link_dates(url, page_sessions.get(page_key(url)))
        return bool(spans) and _next_link_day(spans, current_date) is None

    urls = list(urls)
    usable, failed = visitor_links(urls, broken)
    if failed:
        closed = set(map(_url_host, failed))
        usable = [u for u in usable if _url_host(u) not in closed or not is_over(u)]
    urls = usable or urls
    for host in dict.fromkeys(map(_url_host, urls)):
        places = [i for i, url in enumerate(urls) if _url_host(url) == host]
        if len(places) < 2:
            continue
        found = {i: page_sessions.get(page_key(urls[i])) for i in places}
        spans, head_exact = _link_dates(urls[places[0]], found[places[0]])
        if not spans:
            continue
        head_day = _next_link_day(spans, current_date)
        coming = []
        for i in places[1:]:
            spans, exact = _link_dates(urls[i], found[i])
            day = _next_link_day(spans, current_date)
            if day and (head_day is None or (head_exact and exact and day < head_day)):
                coming.append((not (found[i] and found[i].listed), day, i))
        if coming:
            urls.insert(places[0], urls.pop(min(coming)[2]))
    return urls


def _load_link_sessions(cursor, urls_by_id):
    """`load_link_sessions` for the events where a site gives a choice of pages."""
    return load_link_sessions(cursor, [
        event_id for event_id, urls in urls_by_id.items()
        if len(urls) > len({_url_host(url) for url in urls})])


def drop_start_only_twins(occurrences):
    """Drop a start-only occurrence when another row has the same start date and
    time plus an end.

    The merge only adds dates, so a source that prints just the start (the Posh
    group feed's recurring instances, 2026-10-27) leaves `Oct 31 10pm` beside
    the `Oct 31 10pm → Nov 1 3am` row another crawl stored, and the popup lists
    the date twice. Untimed rows are left alone: a date-only row beside a
    multi-day run starting that day is a different listing, not a twin.

    occurrences: sequences starting (start_date, start_time, end_date, end_time),
    either the export lists or the public dataset's tuples. Order is kept.
    """
    ended = {(o[0], o[1]) for o in occurrences if o[1] and (o[2] or o[3])}
    if not ended:
        return occurrences
    return [o for o in occurrences
            if o[2] or o[3] or not o[1] or (o[0], o[1]) not in ended]


# A run whose sessions are never further apart than this is the envelope of those
# sessions. Four days covers a show that plays Thursday to Sunday, but not a weekly
# tour inside an exhibition.
MAX_SESSION_GAP_DAYS = 4
# Up to this length, a run with every day listed is a residency or a festival: its days
# say more. A longer one is an exhibition, which reads better as "through Jan 10".
SHORT_RUN_DAYS = 7


def drop_repeated_dates(occurrences, today):
    """Drop the dates of an event that say again what another of its dates says.

    The merge only adds dates, so a show's run ("Dec 10 - Jan 3", from a season page)
    stays beside its performances, and an exhibition's run beside its opening days or
    beside the same run read with another start. The popup then lists the same days
    twice. Only repeats go; dates that disagree (two closing dates) are left for a
    check at the source. The database keeps every row for matching.

    - Of several runs with the same end and hours, the one with the earliest
      published start stays.
    - An untimed run is dropped when timed sessions fill what is left of it, and a
      short one also when each of its days is listed.
    - A plain day (no time) is dropped inside an untimed run that stays.

    occurrences: export lists [start_date, start_time, end_date, end_time, precision?]
    with ISO dates. Order is kept.
    """
    runs = [o for o in occurrences if o[2] and o[2] > o[0]]
    if not runs or len(occurrences) < 2:
        return occurrences

    kept = {}
    for run in sorted(runs, key=lambda o: ('start' in (o[4] if len(o) > 4 else {}), o[0])):
        kept.setdefault((run[1] or '', run[2], run[3] or ''), run)
    dropped = {id(run) for run in runs} - {id(run) for run in kept.values()}

    untimed_runs = []
    for run in kept.values():
        if run[1] or run[3]:
            continue
        opens, first, last = (date_type.fromisoformat(day).toordinal()
                              for day in (run[0], max(run[0], today.isoformat()), run[2]))
        sessions = [(date_type.fromisoformat(o[0]).toordinal(), o[1]) for o in occurrences
                    if run[0] <= o[0] <= run[2] and o not in runs]
        timed_days = sorted({day for day, time in sessions if time and day >= first})
        is_filled = len(timed_days) > 1 and all(
            after - before <= MAX_SESSION_GAP_DAYS
            for before, after in zip([first, *timed_days], [*timed_days, last]))
        is_listed = last - opens < SHORT_RUN_DAYS and {day for day, _ in sessions}.issuperset(range(first, last + 1))
        if is_filled or is_listed:
            dropped.add(id(run))
        else:
            untimed_runs.append(run)

    return [o for o in occurrences if id(o) not in dropped and not (
        not o[1] and not o[3] and (not o[2] or o[2] == o[0])
        and any(run[0] <= o[0] <= run[2] for run in untimed_runs))]


# *New* and **ONLINE**: asterisks around whole words. Not the one in "Sh*w", nor a
# footnote mark after a word ("Bring Your Grandparent* to Storytime").
_EMPHASIS = re.compile(r'(?<![\w*])(\*{1,3})(?!\*)\s*(\S(?:[^*]*\S)?)\s*\1(?![\w*])')
_LEADING_MARK = re.compile(r'^\*+\s*(?=\w)')
_INNER_MARK = re.compile(r'\s+\*+\s*(?=\w)')


def display_name(name):
    """An event name without the asterisks sites use as formatting.

    "*In-Person: Open Lab" and "*Best of* Maude Night" lose them; a single one before a
    note ("Game Time *JANUARY - Registration Required") becomes a dash. Only for
    display: the database keeps the source's spelling, which matching depends on.
    """
    if not name or '*' not in name:
        return name
    name = _EMPHASIS.sub(r'\2', name)
    return _INNER_MARK.sub(' – ', _LEADING_MARK.sub('', name))


def _occurrence_dates(occurrences):
    """Yield (start_date, end_date) for each occurrence in an exported event.

    Mirrors the export shape: occurrence is a list [start_str, start_time, end_str, end_time].
    Skips entries with unparseable dates.
    """
    for occ in occurrences:
        start_str = occ[0]
        end_str = occ[2] if len(occ) > 2 else None
        if not start_str:
            continue
        try:
            start = datetime.strptime(start_str, '%Y-%m-%d').date()
        except (ValueError, TypeError):
            continue
        end = start
        if end_str:
            try:
                end = datetime.strptime(end_str, '%Y-%m-%d').date()
            except (ValueError, TypeError):
                end = start
        yield start, end


def _event_covers_day(event, day):
    """True if any occurrence of the event spans `day` or belongs to its night.

    A night belongs to the day it began on (Utils.daysOf in the frontend): Friday's file
    has the film at 12:30am on Saturday. The page opened at 12:30am starts with Saturday's
    file, which therefore has Friday's late starts too, when nothing says they are over.
    """
    for start, end in _occurrence_dates(event.get('occurrences', [])):
        if start <= day <= end:
            return True
    for occurrence in event.get('occurrences', []):
        for start, _ in _occurrence_dates([occurrence]):
            away = (start - day).days
            begins = _clock_minutes(occurrence[1]) if away in (1, -1) else None
            if begins is None:
                continue
            if away == 1 and begins < NIGHT_ENDS:
                return True
            ends = _clock_minutes(occurrence[3])
            if away == -1 and (begins >= LATE_START if ends is None else ends < begins):
                return True
    return False


def _event_extends_past(event, day):
    """True if any occurrence of the event ends after `day`."""
    for _, end in _occurrence_dates(event.get('occurrences', [])):
        if end > day:
            return True
    return False


def _load_parent_map(cursor):
    """Map of {child_website_id: parent_website_id} for organizer attribution.

    `websites.parent_website_id` points at the organizer root a site belongs to
    (e.g. each nycgovparks.org park page -> the NYC Parks root site).
    """
    cursor.execute("SELECT id, parent_website_id FROM websites WHERE parent_website_id IS NOT NULL")
    return {row[0]: row[1] for row in cursor.fetchall()}


def _resolve_root(website_id, parent_map):
    """Resolve a website to its organizer root (parent chain, else itself).

    The hierarchy is single-level by convention (enforced by
    scripts/backfill_parent_websites.py --audit), but chains are followed
    defensively with a depth cap and cycle guard so bad data can never make
    the export loop or crash — on a cycle the original id is returned as-is.
    """
    seen = set()
    current = website_id
    for _ in range(10):
        parent = parent_map.get(current)
        if parent is None:
            return current
        if parent in seen:
            return website_id  # cycle — audit will flag it
        seen.add(current)
        current = parent
    return current


def _load_series_heads(cursor):
    """{website_id: words the site puts before many titles}, from all its events, past ones too."""
    cursor.execute("SELECT DISTINCT website_id, name FROM events")
    return series_heads((website_id, display_name(name)) for website_id, name in cursor.fetchall())


def _short_titles(name, website_id, series, location_name, address, *venue_names):
    """Shorter versions of an event's title at its venue, for map labels and search results."""
    venue = ' '.join(filter(None, (*venue_names, location_name)))
    return short_titles(display_name(name), venue, address or '', series.get(website_id, frozenset()))


def _load_single_venues(cursor, parent_map):
    """{organizer root: location_id} for organizers whose sites link exactly one venue."""
    cursor.execute("SELECT website_id, location_id FROM website_locations")
    venues = {}
    for website_id, location_id in cursor.fetchall():
        venues.setdefault(_resolve_root(website_id, parent_map), set()).add(location_id)
    return {root: next(iter(ids)) for root, ids in venues.items() if len(ids) == 1}


# Crawl_events processed before this date predate the processor's synthesized-
# endpoint markers (occurrence_provenance.endpoints, shipped 2026-10-07); for
# them the synthesized dates are recognised by arithmetic, as the merger does.
ENDPOINT_MARKERS_SINCE = date_type(2026, 10, 8)


def load_endpoint_precision(cursor, current_date, future_limit_date):
    """{(event_id, start_iso, end_iso): precision} for synthesized span endpoints.

    The processor gives an end-only run ("Through Nov 8") today's date as its
    start and a start-only open run today + OPEN_RUN_HORIZON_DAYS as its end.
    Neither date is published, so the export marks them per occurrence as the
    optional 5th element of the occurrence array: {"start": "as_of"} or
    {"end": "open"} (absent = exact). A stored untimed span is marked only when
    every linked source carrying that exact span synthesized the endpoint;
    one source publishing it keeps it exact.
    """
    cursor.execute("""
        SELECT eo.event_id, eo.start_date, eo.end_date,
               DATE(cr.crawled_at), DATE(cr.processed_at),
               CASE WHEN ce.raw_data LIKE '%%"endpoints"%%' THEN ce.raw_data END
        FROM event_sources es
        JOIN event_occurrences eo ON eo.event_id = es.event_id
        JOIN crawl_event_occurrences co ON co.crawl_event_id = es.crawl_event_id
             AND co.start_date = eo.start_date AND co.end_date = eo.end_date
             AND COALESCE(co.start_time, '') = '' AND COALESCE(co.end_time, '') = ''
        JOIN crawl_events ce ON ce.id = es.crawl_event_id
        JOIN crawl_results cr ON cr.id = ce.crawl_result_id
        WHERE COALESCE(eo.start_time, '') = '' AND COALESCE(eo.end_time, '') = ''
          AND eo.end_date > eo.start_date
          AND eo.end_date >= %s AND eo.start_date <= %s
    """, (current_date, future_limit_date))
    owners = {}
    for event_id, sd, ed, crawled, processed, raw in cursor.fetchall():
        key = (str(sd), str(ed))
        sidecar = occurrence_provenance.sidecar_from_raw(raw) if raw else None
        start_mark = key in occurrence_provenance.endpoint_slots(
            sidecar, occurrence_provenance.START_AS_OF_CRAWL)
        end_mark = key in occurrence_provenance.endpoint_slots(
            sidecar, occurrence_provenance.END_OPEN_RUN_HORIZON)
        if (processed or crawled) and (processed or crawled) < ENDPOINT_MARKERS_SINCE:
            dates = [d for d in (crawled, processed) if d]
            start_mark = start_mark or sd in dates
            end_mark = end_mark or any(
                (ed - d).days == occurrence_provenance.OPEN_RUN_HORIZON_DAYS for d in dates)
        owners.setdefault((event_id,) + key, []).append((start_mark, end_mark))
    precision = {}
    for key, marks in owners.items():
        mark = {}
        if all(s for s, _ in marks):
            mark['start'] = 'as_of'
        if all(e for _, e in marks):
            mark['end'] = 'open'
        if mark:
            precision[key] = mark
    return precision


def export_events(cursor):
    """
    Export events from the events table to JSON files for the website.

    Splits events into per-day chunks for fast frontend startup:
    - events.day0.json … events.day{NUM_DAY_CHUNKS-1}.json — events occurring on
      that calendar day or in its night (an event with multiple occurrences appears in every
      chunk it touches; the frontend dedupes by id)
    - events.remainder.json — events with at least one occurrence past the last
      day chunk (within the 90-day future window)
    - locations.{chunk}.json — locations referenced by events in that chunk
    - events.remainderN.json + .desc.json — bounded event/description partitions
      (export_chunks); all share locations.remainder.json. Legacy remainder files
      remain available.
    - manifest.json — { days: ["YYYY-MM-DD", …], remainderChunks: ["remainder<digits>", …],
      chunkDates: {chunk: [first date, last date]}, eventCount, exportedAt } so the
      frontend can prioritize the requested day and load the tail in parts
    """
    from tag_hierarchy_policy import validate_hierarchy
    validate_hierarchy(db.get_tag_hierarchy_for_export(cursor))

    output_dir = os.path.join(SCRIPT_DIR, '..', 'src', 'data')
    os.makedirs(output_dir, exist_ok=True)

    current_date, future_limit_date = get_active_date_window(city_config.get_config()['frontend']['timezone'])
    day_dates = [current_date + timedelta(days=i) for i in range(NUM_DAY_CHUNKS)]
    last_day = day_dates[-1]

    # Organizer roots: a website with parent_website_id set belongs to that
    # parent organizer (e.g. 133 nycgovparks.org park pages -> one NYC Parks
    # root). All organizer attribution below works on resolved roots.
    parent_map = _load_parent_map(cursor)
    single_venues = _load_single_venues(cursor, parent_map)
    series = _load_series_heads(cursor)

    # Get all events with their occurrences (exclude archived and suppressed events)
    # Events must have a location with coordinates to be exported.
    #
    # Aggregator trust gate: enabled aggregators (RA, Eventbrite, Partiful, …) are
    # trusted discovery feeds — keep their events.
    cursor.execute(f"""
        SELECT e.id, e.name, l.short_name, e.description, e.emoji,
               e.location_name, e.sublocation,
               l.name as matched_location_name,
               l.lat, l.lng, e.section, e.website_id, e.location_id,
               l.address, e.event_type
        FROM events e
        JOIN locations l ON e.location_id = l.id
        LEFT JOIN websites w ON e.website_id = w.id
        WHERE l.lat IS NOT NULL AND l.lng IS NOT NULL
          AND e.archived = FALSE
          AND e.suppressed = FALSE
          AND ({_PUBLISHABLE_WEBSITE_GATE})
        ORDER BY e.id
    """)

    event_rows = cursor.fetchall()
    icon_assignments = load_assignments(cursor)
    reviewed_icon_contexts = export_contexts(cursor, icon_assignments)

    # Prefetch the distinct source websites for every event (merged events can
    # carry several). Used to attribute multiple organizer chips per event. The
    # event's own website_id (the merger's primary) is added first below.
    source_sites_by_event = _load_source_sites(cursor)

    # Prefetch tags, URLs and occurrences for the exported events in chunked
    # IN(...) queries. Each ORDER BY is a total order per event, so the rows
    # never depend on the query plan (the frontend surfaces the order of
    # occurrences with the same start: occurrences[0].end after a stable sort).
    event_ids = [r[0] for r in event_rows]
    tags_by_id = {}
    keywords_by_id = {}
    urls_by_id = {}
    occurrences_by_id = {}
    for i in range(0, len(event_ids), 1000):
        chunk = event_ids[i:i + 1000]
        placeholders = ','.join(['%s'] * len(chunk))
        cursor.execute(f"""
            SELECT event_id, start_date, start_time, end_date, end_time
            FROM event_occurrences
            WHERE event_id IN ({placeholders})
            ORDER BY event_id, start_date, start_time, id
        """, tuple(chunk))
        for eid, *occ in cursor.fetchall():
            occurrences_by_id.setdefault(eid, []).append(occ)
        cursor.execute(f"""
            SELECT et.event_id, t.name, t.type FROM event_tags et
            JOIN tags t ON et.tag_id = t.id
            WHERE t.scope='event' AND et.event_id IN ({placeholders})
            ORDER BY et.event_id, et.tag_id
        """, tuple(chunk))
        for r in cursor.fetchall():
            (tags_by_id if r[2] == 'tag' else keywords_by_id).setdefault(r[0], []).append(r[1])
        cursor.execute(f"""
            SELECT event_id, url FROM event_urls
            WHERE event_id IN ({placeholders})
            ORDER BY event_id, sort_order, id
        """, tuple(chunk))
        for eid, url in cursor.fetchall():
            urls_by_id.setdefault(eid, []).append(url)

    endpoint_precision = load_endpoint_precision(cursor, current_date, future_limit_date)
    link_sessions = _load_link_sessions(cursor, urls_by_id)
    broken_links = load_broken_links(cursor)

    all_events = []
    descriptions_by_id = {}  # event_id -> description; shipped as desc companions
    referenced_organizer_ids = set()  # organizer roots emitted on any exported event
    for row in event_rows:
        event_id = row[0]

        occurrences = []
        for occ in occurrences_by_id.get(event_id, []):
            start_date = occ[0]
            end_date = occ[2] if occ[2] else start_date
            # Only include occurrences within the active date range
            if start_date and start_date <= future_limit_date and end_date >= current_date:
                occurrences.append([
                    str(occ[0]) if occ[0] else None,
                    occ[1],
                    str(occ[2]) if occ[2] else None,
                    occ[3]
                ])
                # Optional 5th element: synthesized endpoint precision.
                precision = (not occ[1] and not occ[3] and occ[2]
                             and endpoint_precision.get((event_id, str(occ[0]), str(occ[2]))))
                if precision:
                    occurrences[-1].append(precision)
        occurrences = drop_repeated_dates(drop_start_only_twins(occurrences), current_date)

        if not occurrences:
            continue

        # Get URLs (prefetched above, ordered by sort_order then id) — events
        # without any URL are not shown on fomo.nyc. `order_event_urls` puts the
        # page of the next coming date first.
        urls = order_event_urls(urls_by_id.get(event_id, []), current_date,
                                link_sessions.get(event_id), broken_links)
        if not urls:
            continue

        # Get tags (prefetched above into tags_by_id)
        tags = tags_by_id.get(event_id, [])
        keywords = keywords_by_id.get(event_id, [])

        # Use location coordinates (events no longer have their own coordinates)
        lat = float(row[8]) if row[8] is not None else None
        lng = float(row[9]) if row[9] is not None else None

        # Skip events without coordinates (shouldn't happen due to JOIN, but safety check)
        if lat is None or lng is None:
            continue

        event = {
            'id': event_id,
            'event_type': row[14] or 'Other',
            'place_id': row[12],
            'name': display_name(row[1]),
            'location': canonical_location_label(row[5], row[7]),
            'emoji': row[4],
            'tags': tags,
            'lat': lat,
            'lng': lng,
            'occurrences': occurrences,
            'urls': urls,
        }
        icon_id = export_icon(reviewed_icon_contexts.get(event_id,
            {'name': row[1], 'description': row[3], 'tags': tags + keywords}),
                              icon_assignments.get(event_id))
        event['icon_id'] = resolve_icon(event.get('emoji'), icon_id)
        if keywords:
            event['keywords'] = keywords
        # description is shipped in a companion events.<chunk>.desc.json (loaded
        # after the markers render) — see _write_chunk_files. display_tags
        # (leaf-only tags for popups) is now derived client-side from the tag
        # hierarchy the frontend already loads, so neither is emitted inline.
        if row[3]:
            descriptions_by_id[event_id] = row[3]
        shorter = _short_titles(row[1], row[11], series, row[5], row[13], row[7], row[2])
        if shorter:
            event['short_titles'] = shorter

        sublocation = row[6]
        if sublocation and not sublocation_redundant_with_address(sublocation, row[13]):
            event['sublocation'] = sublocation

        section = row[10]
        if section and section != 'Events':
            event['section'] = section

        # Organizer attribution: a merged event can come from several sources.
        # Each source website resolves to its organizer ROOT (parent_website_id
        # chain, else itself), so sibling sites of one org (e.g. several BPCA
        # park pages) collapse into a single organizer id. Primary's root
        # first. The frontend renders one chip per organizer that resolves in
        # organizers.json — aggregators and unknown sources are dropped there.
        #
        # An organizer whose only venue is the one the event is at IS that venue:
        # its chip would repeat the place, so it is left out. An organizer with
        # several venues (a library system, a cinema chain) stays at each of
        # them, because its chip is how people reach the others.
        website_id = row[11]
        organizer_ids = []
        for source_id in [website_id, *sorted(source_sites_by_event.get(event_id, set()))]:
            root = _resolve_root(source_id, parent_map) if source_id else None
            if root and root not in organizer_ids and single_venues.get(root) != row[12]:
                organizer_ids.append(root)
        if organizer_ids:
            event['organizer_ids'] = organizer_ids
            referenced_organizer_ids.update(organizer_ids)

        all_events.append(event)

    # Sort by first occurrence date (then by id, the query's order)
    all_events.sort(key=lambda e: e.get('occurrences', [[None]])[0][0] or '9999-99-99')

    # Split events into per-day chunks plus a remainder. Events with multiple
    # occurrences spanning several days appear in each matching chunk so the
    # frontend can load just one chunk and have everything for that day.
    day_event_chunks = [[] for _ in range(NUM_DAY_CHUNKS)]
    remainder_events = []

    for event in all_events:
        for i, day in enumerate(day_dates):
            if _event_covers_day(event, day):
                day_event_chunks[i].append(event)
        if _event_extends_past(event, last_day):
            remainder_events.append(event)

    # Load locations from database
    cursor.execute("""
        SELECT id, name, lat, lng, emoji, alt_emoji, address, short_name, very_short_name, description
        FROM locations
        WHERE lat IS NOT NULL AND lng IS NOT NULL
        ORDER BY id
    """)
    location_rows = cursor.fetchall()

    # Prefetch tags and website URLs for all locations in two bulk queries (was
    # two per-location queries inside the loop). Cursors are unbuffered, so each
    # result set is fully drained before the next execute. ORDER BY reproduces
    # the original per-location ordering: location tags by (location_id, tag_id);
    # website URLs by (location_id, is_primary DESC, wl.id) so the existing
    # seen_urls dedup picks the identical survivor per location.
    loc_tags_by_id = {}
    loc_keywords_by_id = {}
    cursor.execute("""
        SELECT lt.location_id, t.name, t.type FROM location_tags lt
        JOIN tags t ON lt.tag_id = t.id
        WHERE t.scope='venue'
        ORDER BY lt.location_id, lt.tag_id
    """)
    for r in cursor.fetchall():
        if r[2] == 'tag':
            loc_tags_by_id.setdefault(r[0], []).append('venue:' + r[1])
        else:
            loc_keywords_by_id.setdefault(r[0], []).append(r[1])

    loc_alt_names_by_id = {}
    cursor.execute("""
        SELECT location_id, alternate_name FROM location_alternate_names
        ORDER BY location_id, id
    """)
    for r in cursor.fetchall():
        loc_alt_names_by_id.setdefault(r[0], []).append(r[1])

    loc_urls_by_id = {}
    cursor.execute("""
        SELECT wl.location_id, COALESCE(wl.url, w.base_url) as url FROM website_locations wl
        JOIN websites w ON wl.website_id = w.id
        ORDER BY wl.location_id, wl.is_primary DESC, wl.id
    """)
    for r in cursor.fetchall():
        loc_urls_by_id.setdefault(r[0], []).append(r[1])

    all_locations = []
    for row in location_rows:
        location_id = row[0]

        # Get tags for this location (prefetched above into loc_tags_by_id)
        tags = loc_tags_by_id.get(location_id, [])

        # Get website URLs for this location (primary first, then secondaries).
        # Multiple URLs are exported as an array — locations can have e.g. both
        # an official directory page and a venue's own website.
        # (prefetched above into loc_urls_by_id)
        website_urls = []
        seen_urls = set()
        for url in loc_urls_by_id.get(location_id, []):
            if url and url not in seen_urls:
                website_urls.append(url)
                seen_urls.add(url)

        loc = {
            'id': location_id,
            'name': row[1],
            'lat': float(row[2]),
            'lng': float(row[3]),
        }
        if loc_keywords_by_id.get(location_id):
            loc['keywords'] = loc_keywords_by_id[location_id]
        if tags:
            loc['tags'] = tags  # display_tags derived client-side from the hierarchy
        if row[4]:
            loc['emoji'] = row[4]
        loc['icon_id'] = resolve_icon(row[4])
        # alt_emoji is only a Windows fallback for flag emoji (which render as
        # letter boxes there) — pointless to ship otherwise.
        if row[5] and db.is_country_flag_emoji(row[4]):
            loc['alt_emoji'] = row[5]
        if row[6]:
            loc['address'] = row[6]
        if row[7]:
            loc['short_name'] = row[7]
        if row[8]:
            loc['very_short_name'] = row[8]
        if row[9]:
            loc['description'] = row[9]
        # Alternate names ("Red Room" for KGB Bar) so the omni-search can find a
        # venue by the name people actually use; search-only, never displayed.
        aliases = select_location_aliases(row[1], row[7], loc_alt_names_by_id.get(location_id))
        if aliases:
            loc['aliases'] = aliases
        if website_urls:
            # Keep website_url as the primary for backwards-compat; full list in website_urls.
            loc['website_url'] = website_urls[0]
            if len(website_urls) > 1:
                loc['website_urls'] = website_urls
        all_locations.append(loc)

    # Locations per chunk include all venues referenced by that chunk's events.
    # Recurring venues will appear in multiple files; the frontend dedupes by
    # lat/lng key on merge.
    day_location_chunks = [get_active_locations(events, all_locations) for events in day_event_chunks]
    remainder_locations = get_active_locations(remainder_events, all_locations)

    # Remove old init/full files left over from the previous export scheme so
    # downstream steps (upload tracking) don't keep shipping stale data.
    for stale in ('events.init.json', 'events.full.json',
                  'locations.init.json', 'locations.full.json'):
        stale_path = os.path.join(output_dir, stale)
        if os.path.exists(stale_path):
            os.remove(stale_path)

    # Description companion for a chunk: {event_id: description} for that chunk's
    # events. Loaded by the frontend AFTER the markers render (descriptions are
    # the single largest, worst-compressing field and aren't needed for the map
    # or the initial paint), then merged into events + the search index.
    def _desc_map(events):
        return {e['id']: descriptions_by_id[e['id']]
                for e in events if e['id'] in descriptions_by_id}

    files_to_write = []
    for i in range(NUM_DAY_CHUNKS):
        files_to_write.append((f'events.day{i}.json', day_event_chunks[i]))
        files_to_write.append((f'events.day{i}.desc.json', _desc_map(day_event_chunks[i])))
        files_to_write.append((f'locations.day{i}.json', day_location_chunks[i]))
    files_to_write.append(('events.remainder.json', remainder_events))
    files_to_write.append(('events.remainder.desc.json', _desc_map(remainder_events)))
    files_to_write.append(('locations.remainder.json', remainder_locations))
    unique_event_count = len({e['id'] for e in all_events})
    remainder_fields = write_remainder_chunks(output_dir, remainder_events, descriptions_by_id)
    files_to_write.append(('manifest.json', {
        'days': [d.isoformat() for d in day_dates], **remainder_fields,
        'eventCount': unique_event_count,
        'exportedAt': datetime.now().astimezone().isoformat(),
    }))

    for filename, data in files_to_write:
        write_json(os.path.join(output_dir, filename), data)
    remove_unlisted_chunks(output_dir, remainder_fields['remainderChunks'])

    total_event_placements = sum(len(c) for c in day_event_chunks) + len(remainder_events)
    print(f"  Exported {unique_event_count} unique events across {NUM_DAY_CHUNKS} day chunks + remainder")
    for i, day in enumerate(day_dates):
        print(f"    day{i} ({day.isoformat()}): {len(day_event_chunks[i])} events, {len(day_location_chunks[i])} locations")
    print(f"    remainder: {len(remainder_events)} events, {len(remainder_locations)} locations")
    print(f"    placements (sum across chunks, with overlap): {total_event_placements}")

    return {
        'unique_events': unique_event_count,
        'placements': total_event_placements,
        'day_event_counts': [len(c) for c in day_event_chunks],
        'remainder_events': len(remainder_events),
        'organizer_root_ids': referenced_organizer_ids,
    }


def published_tag_ids(identity_rows):
    """{tag name: database id} for the names structured search can look up.

    That is every curated tag (events and venues export no other kind as `tags`), plus
    the names used as areas: the configured neighborhood groups, and each venue-scoped
    tag without its `venue:` prefix, as src/js/query/queryCore.js reads them. Keywords
    are about 97% of the table and are never looked up, while this file loads before the
    first marker."""
    groups = (city_config.get_config().get('frontend') or {}).get('neighborhood_selector', {}).get('groups') or {}
    areas = {str(name) for parent, members in groups.items() for name in [parent, *members]}
    areas |= {r['name'].removeprefix('venue:') for r in identity_rows
              if r['type'] == 'tag' and r['scope'] == 'venue'}
    return {r['name']: r['id'] for r in identity_rows if r['type'] == 'tag' or r['name'] in areas}


def retired_tag_names(rows, redirects):
    """Id -> current name of tags that are search-only now, for links made while they were filters.

    An emoji is what tells a former filter from the other keywords. A merged tag gives the
    name it was merged into; the rest keep their own, which events carry as a keyword.
    """
    return {r['id']: redirects.get(r['name'], r['name']) for r in rows
            if r['scope'] == 'event' and r['type'] == 'keyword' and r['emoji']}


def export_tag_hierarchy(cursor):
    """Export tag hierarchy from database to JSON for frontend consumption.

    Creates src/data/tag_hierarchy.json with curated tags and their parent relationships.
    Keywords are NOT included — the frontend infers keyword status by checking whether
    an event's tag is in the curated set.
    """
    output_dir = os.path.join(SCRIPT_DIR, '..', 'src', 'data')
    os.makedirs(output_dir, exist_ok=True)

    tags_list = db.get_tag_hierarchy_for_export(cursor)
    from tag_hierarchy_policy import validate_hierarchy
    validate_hierarchy(tags_list)

    # Add aliases to each tag entry
    aliases_by_tag = db.get_tag_aliases_for_export(cursor)
    for tag_entry in tags_list:
        aliases = aliases_by_tag.get(tag_entry['name'])
        if aliases:
            tag_entry['aliases'] = aliases

    # Explicit saved associations for both curated tags and keywords. No parent
    # inheritance or name-based matching at export/render time.
    try:
        cursor.execute("SELECT IF(scope='venue',CONCAT('venue:',name),name),emoji,icon_id FROM tags WHERE emoji IS NOT NULL OR icon_id IS NOT NULL")
        tag_icons = {name: resolve_icon(emoji, icon_id) for name, emoji, icon_id in cursor.fetchall()}
    except Exception as exc:
        if getattr(exc, 'errno', None) != 1054:
            raise
        tag_icons = {t['name']: resolve_icon(t.get('emoji')) for t in tags_list if t.get('emoji')}
    for tag in tags_list:
        if tag['name'] in tag_icons:
            tag['icon_id'] = tag_icons[tag['name']]
    # Preserve the legacy DB mirror for pipeline compatibility, but publish formats
    # separately. A shared topic (e.g. Sports) keeps only its content parents.
    topics, format_only = separate_format_topics(tags_list)
    cursor.execute("SELECT id,IF(scope='venue',CONCAT('venue:',name),name),type,scope,emoji FROM tags")
    identity_rows = [{'id': r[0], 'name': r[1], 'type': r[2], 'scope': r[3], 'emoji': r[4]} for r in cursor.fetchall()]
    redirects = stored_tag_mapping([r for r in identity_rows if r['scope']=='event'], db.get_tag_aliases(cursor),
        set(db.get_tag_disambiguations(cursor)))
    curated_keys = {t['name'] for t in topics}
    redirects.update({t['display_name']: t['name'] for t in topics
                      if t.get('scope') == 'venue' and t['display_name'] not in curated_keys})
    output = {'tags': topics, 'icon_ids': tag_icons,
              'tag_ids': published_tag_ids(identity_rows),
              'format_groups': EVENT_TYPES_BY_CATEGORY, 'format_labels': TYPE_LABELS,
              'formats': FORMER_CATEGORIES,  # for apps from before 2026-12-29 and old links
              'format_only_tags': sorted(format_only),
              'tag_redirects': redirects}


    output_path = os.path.join(output_dir, 'tag_hierarchy.json')
    write_json(output_path, output)
    # A file of its own: only structured links read it, and tag_hierarchy.json loads first.
    write_json(os.path.join(output_dir, 'retired_tags.json'), retired_tag_names(identity_rows, redirects))

    print(f"  Exported {len(topics)} topic tags and {len(EVENT_TYPES)} formats to tag_hierarchy.json")


def export_organizers(cursor, organizer_ids=None):
    """Export organizers (root websites) referenced by exported events to JSON.

    Creates src/data/organizers.json as a map of {id: {name, url, emoji, description}}.
    `organizer_ids` is the `organizer_root_ids` set returned by export_events()
    — exactly the organizer roots emitted on exported events, so the map can't
    miss secondary-source-only organizers and doesn't depend on the disabled
    flag. When None (ad-hoc callers), the set is recomputed from active events.
    """
    output_dir = os.path.join(SCRIPT_DIR, '..', 'src', 'data')
    os.makedirs(output_dir, exist_ok=True)

    if organizer_ids is None:
        # Recompute roots from active events' primary + source websites.
        parent_map = _load_parent_map(cursor)
        organizer_ids = set()
        cursor.execute("""
            SELECT DISTINCT e.website_id FROM events e
            WHERE e.website_id IS NOT NULL
              AND e.archived = FALSE AND e.suppressed = FALSE
        """)
        wids = [row[0] for row in cursor.fetchall()]
        cursor.execute("""
            SELECT DISTINCT cr.website_id
            FROM event_sources es
            JOIN crawl_events ce ON es.crawl_event_id = ce.id
            JOIN crawl_results cr ON ce.crawl_result_id = cr.id
            JOIN events e ON es.event_id = e.id
            WHERE cr.website_id IS NOT NULL
              AND e.archived = FALSE AND e.suppressed = FALSE
        """)
        wids += [row[0] for row in cursor.fetchall()]
        organizer_ids = {_resolve_root(w, parent_map) for w in wids}

    if not organizer_ids:
        organizers = {}
        output_path = os.path.join(output_dir, 'organizers.json')
        write_json(output_path, organizers)
        print("  Exported 0 organizers to organizers.json")
        return

    # Aggregator sources (platforms / re-listers like Eventbrite, Partiful, RA)
    # are NOT real organizers, so they're excluded here — that hides their
    # organizer chip and makes them non-filterable on the frontend (the
    # isKnownOrganizerTag guard suppresses any organizer not in this map).
    placeholders = ','.join(['%s'] * len(organizer_ids))
    cursor.execute(f"""
        SELECT w.id, w.name, w.base_url, w.description, w.emoji
        FROM websites w
        WHERE w.source_type <> 'aggregator'
          AND w.id IN ({placeholders})
        ORDER BY w.name
    """, tuple(organizer_ids))

    organizers = {}
    for row in cursor.fetchall():
        org = {'name': row[1]}
        if row[2]:
            org['url'] = row[2]
        if row[3]:
            org['description'] = row[3]
        if row[4]:
            org['emoji'] = row[4]
        org['icon_id'] = resolve_icon(row[4])
        organizers[str(row[0])] = org

    output_path = os.path.join(output_dir, 'organizers.json')
    write_json(output_path, organizers)

    print(f"  Exported {len(organizers)} organizers to organizers.json")


# ---------------------------------------------------------------------------
# Public dataset export (NDJSON)
#
# Weekly, consumer-facing snapshots served from /exports/ on the website (see
# uploader.upload_public_dataset): `events-upcoming.ndjson` (the active event
# window, same eligibility as the frontend export) and `events-past.ndjson`
# (a rolling window of recently-ended occurrences, archived events included).
# One JSON object per line, stable documented schema. Unlike the frontend
# chunks above, this format only changes additively — bump
# PUBLIC_EXPORT_SCHEMA_VERSION on any breaking change.
# ---------------------------------------------------------------------------

PUBLIC_EXPORT_SCHEMA_VERSION = 1
PUBLIC_EXPORT_DIR = os.path.join(SCRIPT_DIR, '..', 'exports')
# Dated upcoming snapshots kept, locally and on the server (8 ≈ two months).
PUBLIC_EXPORT_RETENTION = 8
PUBLIC_EXPORT_INTERVAL_DAYS = 7
# The past dataset covers occurrences that ended within this many days.
PUBLIC_EXPORT_PAST_DAYS = 28
# A longer name comes with a short_name of at most this many characters, when it has one.
PUBLIC_SHORT_NAME_LENGTH = 40

_DATED_EXPORT_RE = re.compile(r'^events-upcoming-(\d{4}-\d{2}-\d{2})\.ndjson$')


def _list_dated_exports(export_dir):
    """Sorted (date_str, filename) pairs for dated snapshots in export_dir."""
    if not os.path.isdir(export_dir):
        return []
    found = []
    for name in os.listdir(export_dir):
        m = _DATED_EXPORT_RE.match(name)
        if m:
            found.append((m.group(1), name))
    return sorted(found)


def should_export_public_dataset(today=None, export_dir=PUBLIC_EXPORT_DIR):
    """True when the newest local dated snapshot is missing or ≥ 7 days old.

    The local dated files ARE the scheduling state: a failed upload deletes the
    fresh snapshot (see main.py), so the next pipeline run retries.
    """
    today = today or datetime.now().date()
    dated = _list_dated_exports(export_dir)
    if not dated:
        return True
    try:
        newest = datetime.strptime(dated[-1][0], '%Y-%m-%d').date()
    except ValueError:
        return True
    return (today - newest).days >= PUBLIC_EXPORT_INTERVAL_DAYS


def _filter_dedupe_occurrences(rows, keep):
    """Filter occurrence rows with `keep(start_date, effective_end)` and
    collapse duplicates; returns dicts sorted by (start_date, start_time).

    rows: (start_date, start_time, end_date, end_time) tuples (dates as date
    objects, times as canonical strings or None).

    Three collapse rules:
    - exact duplicates (same four fields) are merged;
    - a start-only row with a same-start twin that has an end is dropped
      (drop_start_only_twins);
    - a multi-day span fully contained in another span with the same times is
      dropped (legacy artifact: exhibitions accumulate overlapping span rows,
      e.g. 06-01→07-05 alongside 06-04→07-05).
    """
    in_window = []
    seen = set()
    for sd, st, ed, et in rows:
        if not sd:
            continue
        effective_end = ed if ed else sd
        if not keep(sd, effective_end):
            continue
        key = (sd, st or None, ed, et or None)
        if key in seen:
            continue
        seen.add(key)
        in_window.append((sd, st or None, ed, et or None))
    in_window = drop_start_only_twins(in_window)

    # Containment collapse among multi-day spans sharing start/end times.
    spans = [(sd, st, ed, et) for (sd, st, ed, et) in in_window if ed and ed > sd]
    contained = set()
    for a in spans:
        for b in spans:
            if a is b or b in contained:
                continue
            if (a[1], a[3]) == (b[1], b[3]) and a[0] <= b[0] and b[2] <= a[2] \
                    and (a[0], a[2]) != (b[0], b[2]):
                contained.add(b)

    result = [
        {
            'start_date': sd.isoformat(),
            'start_time': st,
            'end_date': ed.isoformat() if ed else None,
            'end_time': et,
        }
        for (sd, st, ed, et) in in_window if (sd, st, ed, et) not in contained
    ]
    result.sort(key=lambda o: (o['start_date'], o['start_time'] or ''))
    return result


def dedupe_public_occurrences(rows, current_date, future_limit_date):
    """Occurrences overlapping the active window [current_date, future_limit_date]."""
    return _filter_dedupe_occurrences(
        rows, lambda sd, end: sd <= future_limit_date and end >= current_date)


def dedupe_past_occurrences(rows, current_date, lookback_days=PUBLIC_EXPORT_PAST_DAYS):
    """Occurrences that ENDED within the last `lookback_days` days.

    Strictly before `current_date` — an ongoing occurrence (end today or later)
    belongs to the upcoming dataset, not the past one.
    """
    earliest = current_date - timedelta(days=lookback_days)
    return _filter_dedupe_occurrences(
        rows, lambda sd, end: earliest <= end < current_date)


def write_ndjson(records, path):
    """Write records as UTF-8 NDJSON (one compact JSON object per line)."""
    write_text(path, (json.dumps(record, separators=(',', ':'), ensure_ascii=False) + '\n'
                      for record in records))


def export_public_datasets(cursor, export_date=None, export_dir=PUBLIC_EXPORT_DIR):
    """Export the public NDJSON dataset snapshots (upcoming + past).

    Writes exports/events-upcoming-YYYY-MM-DD.ndjson (dated snapshot of the
    active window; local snapshots beyond PUBLIC_EXPORT_RETENTION are pruned),
    exports/events-past.ndjson (occurrences that ended within the last
    PUBLIC_EXPORT_PAST_DAYS days), and a manifest.json sidecar.

    Upcoming eligibility mirrors the frontend export: active window, not
    archived/suppressed, mapped to a location with coordinates, at least one
    URL, aggregator trust gate. The past dataset uses the same rules except
    archived events are INCLUDED — ended events get archived once their source
    stops listing them, and they are precisely the past dataset's subject. An
    event straddling today appears in both files, its occurrences split.

    Returns {'upcoming': {...}, 'past': {...}, 'manifest_path': ...}.
    """
    export_date = export_date or datetime.now().date()
    os.makedirs(export_dir, exist_ok=True)

    current_date, future_limit_date = get_active_date_window()
    past_earliest = current_date - timedelta(days=PUBLIC_EXPORT_PAST_DAYS)
    parent_map = _load_parent_map(cursor)
    series = _load_series_heads(cursor)

    cursor.execute(f"""
        SELECT e.id, e.name, l.short_name, e.description, e.emoji,
               e.event_type, e.location_name, e.sublocation, e.website_id,
               l.id, l.name, l.address, l.lat, l.lng, e.archived
        FROM events e
        JOIN locations l ON e.location_id = l.id
        LEFT JOIN websites w ON e.website_id = w.id
        WHERE l.lat IS NOT NULL AND l.lng IS NOT NULL
          AND e.suppressed = FALSE
          AND ({_PUBLISHABLE_WEBSITE_GATE})
    """)
    event_rows = cursor.fetchall()
    icon_assignments = load_assignments(cursor)
    reviewed_icon_contexts = export_contexts(cursor, icon_assignments)
    event_ids = [r[0] for r in event_rows]

    # Bulk prefetches (chunked IN(...)): occurrences, tags, urls. Row order
    # within an event doesn't need to match the frontend export — records are
    # re-sorted deterministically below.
    occurrences_by_id = {}
    tags_by_id = {}
    urls_by_id = {}
    for i in range(0, len(event_ids), 1000):
        chunk = event_ids[i:i + 1000]
        placeholders = ','.join(['%s'] * len(chunk))
        cursor.execute(f"""
            SELECT event_id, start_date, start_time, end_date, end_time
            FROM event_occurrences
            WHERE event_id IN ({placeholders})
            ORDER BY event_id, start_date, start_time
        """, tuple(chunk))
        for eid, sd, st, ed, et in cursor.fetchall():
            occurrences_by_id.setdefault(eid, []).append((sd, st, ed, et))
        cursor.execute(f"""
            SELECT et.event_id, t.name FROM event_tags et
            JOIN tags t ON et.tag_id = t.id
            WHERE et.event_id IN ({placeholders})
            ORDER BY et.event_id, et.tag_id
        """, tuple(chunk))
        for eid, tag in cursor.fetchall():
            tags_by_id.setdefault(eid, []).append(tag)
        cursor.execute(f"""
            SELECT event_id, url FROM event_urls
            WHERE event_id IN ({placeholders})
            ORDER BY event_id, sort_order, id
        """, tuple(chunk))
        for eid, url in cursor.fetchall():
            urls_by_id.setdefault(eid, []).append(url)

    # Source websites per event (merged events carry several), for organizer
    # attribution — same resolution as the frontend export.
    source_sites_by_event = _load_source_sites(cursor)
    endpoint_precision = load_endpoint_precision(cursor, current_date, future_limit_date)
    link_sessions = _load_link_sessions(cursor, urls_by_id)
    broken_links = load_broken_links(cursor)

    upcoming_records = []
    past_records = []
    referenced_roots = set()
    organizer_ids_by_event = {}
    for row in event_rows:
        (event_id, name, loc_short_name, description, emoji, event_type,
         location_name, sublocation, website_id,
         loc_id, loc_name, loc_address, lat, lng, archived) = row

        occ_rows = occurrences_by_id.get(event_id, [])
        # Archived events are excluded from the upcoming dataset (their source
        # no longer lists them) but are the past dataset's bread and butter.
        upcoming_occ = [] if archived else dedupe_public_occurrences(
            occ_rows, current_date, future_limit_date)
        for occ in upcoming_occ:  # additive: synthesized endpoint precision
            precision = (not occ['start_time'] and not occ['end_time'] and occ['end_date']
                         and endpoint_precision.get((event_id, occ['start_date'], occ['end_date'])))
            if precision:
                occ['precision'] = precision
        past_occ = dedupe_past_occurrences(occ_rows, current_date)
        if not upcoming_occ and not past_occ:
            continue

        urls = order_event_urls(urls_by_id.get(event_id, []), current_date,
                                link_sessions.get(event_id), broken_links)
        if not urls:
            continue  # events without any URL are not shown on the site

        location = {
            'location_id': loc_id,
            'name': canonical_location_label(location_name, loc_name),
            'lat': float(lat),
            'lng': float(lng),
        }
        if loc_address:
            location['address'] = loc_address
        if sublocation and not sublocation_redundant_with_address(sublocation, loc_address):
            location['sublocation'] = sublocation

        base = {
            'event_id': event_id,
            'name': name,
            'location': location,
            'urls': urls,
            'tags': tags_by_id.get(event_id, []),
        }
        if len(name) > PUBLIC_SHORT_NAME_LENGTH:
            shorter = _short_titles(name, website_id, series, location_name, loc_address, loc_name, loc_short_name)
            short_name = next((title for title in shorter if len(title) <= PUBLIC_SHORT_NAME_LENGTH), None)
            if short_name:
                base['short_name'] = short_name
        if event_type:
            base['event_type'] = event_type
        if emoji:
            base['emoji'] = emoji
        if description:
            base['description'] = description
        icon_id = export_icon(reviewed_icon_contexts.get(event_id, {'name': name, 'description': description,
                               'tags': tags_by_id.get(event_id, [])}), icon_assignments.get(event_id))
        base['icon_id'] = resolve_icon(emoji, icon_id)

        organizer_ids = []
        if website_id:
            organizer_ids.append(_resolve_root(website_id, parent_map))
        for src_wid in sorted(source_sites_by_event.get(event_id, set())):
            root = _resolve_root(src_wid, parent_map)
            if root not in organizer_ids:
                organizer_ids.append(root)
        organizer_ids_by_event[event_id] = organizer_ids
        referenced_roots.update(organizer_ids)

        if upcoming_occ:
            upcoming_records.append(dict(base, occurrences=upcoming_occ))
        if past_occ:
            past_records.append(dict(base, occurrences=past_occ))

    # Resolve organizer roots to names/urls; aggregators (Eventbrite, RA, …)
    # are platforms, not organizers, and are excluded — matching organizers.json.
    organizers_by_root = {}
    if referenced_roots:
        placeholders = ','.join(['%s'] * len(referenced_roots))
        cursor.execute(f"""
            SELECT w.id, w.name, w.base_url FROM websites w
            WHERE w.source_type <> 'aggregator' AND w.id IN ({placeholders})
        """, tuple(referenced_roots))
        for wid, wname, wurl in cursor.fetchall():
            org = {'name': wname}
            if wurl:
                org['url'] = wurl
            organizers_by_root[wid] = org

    for record in upcoming_records + past_records:
        organizers = [organizers_by_root[oid]
                      for oid in organizer_ids_by_event[record['event_id']]
                      if oid in organizers_by_root]
        if organizers:
            record['organizers'] = organizers

    for records in (upcoming_records, past_records):
        records.sort(key=lambda r: (r['occurrences'][0]['start_date'], r['event_id']))

    upcoming_filename = f"events-upcoming-{export_date.isoformat()}.ndjson"
    upcoming_path = os.path.join(export_dir, upcoming_filename)
    write_ndjson(upcoming_records, upcoming_path)

    past_filename = 'events-past.ndjson'
    past_path = os.path.join(export_dir, past_filename)
    write_ndjson(past_records, past_path)

    manifest = {
        'schema_version': PUBLIC_EXPORT_SCHEMA_VERSION,
        'generated_at': datetime.now().astimezone().isoformat(timespec='seconds'),
        'update_cadence': 'weekly',
        'attribution': 'Data from fomo.nyc',
        'datasets': {
            'upcoming': {
                'file': 'events-upcoming.ndjson',
                'latest_snapshot': upcoming_filename,
                'event_count': len(upcoming_records),
                'window': {'from': current_date.isoformat(),
                           'to': future_limit_date.isoformat()},
            },
            'past': {
                'file': past_filename,
                'event_count': len(past_records),
                'window': {'from': past_earliest.isoformat(),
                           'to': (current_date - timedelta(days=1)).isoformat()},
            },
        },
    }
    manifest_path = os.path.join(export_dir, 'manifest.json')
    write_text(manifest_path, [json.dumps(manifest, indent=2, ensure_ascii=False)])

    # Prune local dated snapshots beyond retention (newest kept).
    dated = _list_dated_exports(export_dir)
    for _, old_name in dated[:-PUBLIC_EXPORT_RETENTION]:
        os.remove(os.path.join(export_dir, old_name))

    print(f"  Exported {len(upcoming_records)} upcoming events to exports/{upcoming_filename}")
    print(f"  Exported {len(past_records)} past events to exports/{past_filename}")
    return {
        'upcoming': {'events': len(upcoming_records), 'filename': upcoming_filename,
                     'path': upcoming_path},
        'past': {'events': len(past_records), 'filename': past_filename,
                 'path': past_path},
        'manifest_path': manifest_path,
    }
