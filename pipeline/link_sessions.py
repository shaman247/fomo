"""
Which dates each stored page of an event is about.

Many sources give every session of a series its own page (a ticket page per
night, a class page per week). The merger keeps all of them on the one event, so
its links mix pages of finished sessions with pages of coming ones, and most of
their addresses carry no date. The crawl does record which page listed which
date: `raw_data.url_sessions` where the processor fused several pages, else the
listing's own page and dates. The export reads that here to link the page of the
next coming date (`exporter.order_event_urls`).

Cards that print a page per date ("- 2027-01-03 10:00 AM ...; https://...") are
extracted as one listing with the card's own link, so `add_card_sessions` puts
the page of each date back from the crawled text.
"""

import json
import re
from collections import defaultdict
from datetime import date
from typing import NamedTuple

import site_profiles
from occurrence_times import standardize_time

CHUNK = 1000


_CARD_RE = re.compile(r'^#{2,4} \[[^\n]*\]\((https?://[^\s)]+)\)[ \t]*$', re.M)
_DATED_LINE_RE = re.compile(
    r'^[ \t]*[-*] (20\d\d-\d\d-\d\d(?:, 20\d\d-\d\d-\d\d)*)\b([^\n]*https?://[^\n]*)$', re.M)
_URL_RE = re.compile(r'https?://[^\s;)\]>"]+')
_CLOCK_RE = re.compile(r'^\s*(\d{1,2}(?::\d\d)?\s*[ap]m)\b', re.I)


class PageSessions(NamedTuple):
    """The dates a crawl gave for one page.

    `exact`: the crawl said which dates belong to the page. Otherwise the page is
    only the link of a listing with these dates, and a series often links the page
    of one of them. `listed`: the site's newest crawl still gives the page.
    """
    spans: set  # {(first day, last day)}
    exact: bool
    listed: bool


def page_key(url):
    """One spelling per page: no scheme, `www.`, fragment or trailing slash.

    Unlike `merger.normalize_url_for_identity` this keeps a trailing date: here
    `/trivia/2026-11-04/` and `/trivia/2026-11-11/` are two different pages.
    """
    cleaned = site_profiles.canonicalize_url((url or '').strip()).partition('#')[0]
    return re.sub(r'^https?://(www\.)?', '', cleaned, flags=re.I).rstrip('/').lower()


def _day(value):
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _span(start, end=None):
    """(first day, last day), or None without a start."""
    first = _day(start) if start else None
    last = _day(end) if end else None
    return (first, max(first, last or first)) if first else None


def page_sessions(raw_data):
    """{page_key: {(first day, last day)}} from a fused listing's own page map."""
    if isinstance(raw_data, (str, bytes)):
        try:
            raw_data = json.loads(raw_data)
        except ValueError:
            return {}
    if not isinstance(raw_data, dict):
        return {}
    pages = defaultdict(set)
    grouped = raw_data.get('url_sessions')
    for page, occurrences in (grouped.items() if isinstance(grouped, dict) else ()):
        for occ in occurrences if isinstance(occurrences, list) else ():
            span = _span(occ[0], occ[2] if len(occ) > 2 else None) if isinstance(occ, list) and occ else None
            if span:
                pages[page_key(page)].add(span)
    if not pages:
        variants = raw_data.get('session_details')
        for variant in variants if isinstance(variants, list) else ():
            for session in (variant.get('sessions') or []) if isinstance(variant, dict) else ():
                if isinstance(session, dict) and isinstance(session.get('url'), str):
                    span = _span(session.get('start_date'), session.get('end_date'))
                    if span:
                        pages[page_key(session['url'])].add(span)
    return dict(pages)


def card_pages(content):
    """{page_key of a card's link: [(date, start time or '', page URL)]} from the lines of
    a crawled card that name a date and that date's own page."""
    cards = defaultdict(list)
    heads = list(_CARD_RE.finditer(content or ''))
    for head, after in zip(heads, heads[1:] + [None]):
        body = content[head.end():after.start() if after else len(content)]
        body = re.split(r'^#{1,4} ', body, maxsplit=1, flags=re.M)[0]
        for line in _DATED_LINE_RE.finditer(body):
            links = set(_URL_RE.findall(line[2]))
            if len(links) == 1:
                clock = _CLOCK_RE.match(line[2])
                cards[page_key(head[1])] += [(day, standardize_time(clock[1]) if clock else '', *links)
                                             for day in line[1].split(', ')]
    return dict(cards)


def add_card_sessions(events, content):
    """Give each processed event the pages its card prints per date.

    `events` are `processor.group_event_occurrences` records; `url_sessions` and
    `urls` gain the pages, and dates without a page of their own stay with the link
    they came with. An event whose card has no such lines is left alone.
    """
    cards = card_pages(content)
    for event in events if cards else ():
        known = event.get('url_sessions') or {
            url: event.get('occurrences') or [] for url in (event.get('urls') or [])
            if page_key(url) in cards}
        if not any(page_key(url) in cards for url in known):
            continue
        pages = {}
        for url, occurrences in known.items():
            lines = cards.get(page_key(url), [])
            for occ in occurrences:
                same_day = [line for line in lines if line[0] == str(occ[0])]
                timed = [line for line in same_day if line[1] and line[1] == (occ[1] or '')]
                own = {line[2] for line in timed or same_day}
                pages.setdefault(own.pop() if len(own) == 1 else url, []).append(list(occ))
        if len(pages) >= 2:
            event['url_sessions'] = pages
            stored = {page_key(url) for url in event['urls']}
            event['urls'] = event['urls'][:1] + [
                url for url in pages if page_key(url) not in stored] + event['urls'][1:]


def _settle(versions, newest_crawls):
    """One PageSessions from {(crawl_result_id, exact): spans} of a page."""
    newest = max(versions)
    spans, exact = versions[newest], newest[1]
    if not exact:
        for version in sorted(versions, reverse=True):
            if version[1] and versions[version] & spans:
                spans, exact = versions[version], True
                break
    return PageSessions(spans, exact, newest[0] in newest_crawls)


def load_link_sessions(cursor, event_ids):
    """{event_id: {page_key: PageSessions}} from every crawl that listed the event.

    The newest crawl with dates for a page speaks for it, with one exception: once
    a crawl said which date a page belongs to, a later listing that links the page
    for a whole series starting there does not widen it. The class site that gave a
    page per session one week and only the first session's page the next is the
    common case (221 events on 2026-12-27).
    """
    event_ids = list(event_ids)
    if not event_ids:
        return {}
    cursor.execute("SELECT MAX(id) FROM crawl_results WHERE status = 'processed' GROUP BY website_id")
    newest_crawls = {row[0] for row in cursor.fetchall()}
    found = defaultdict(lambda: defaultdict(dict))
    for i in range(0, len(event_ids), CHUNK):
        chunk = event_ids[i:i + CHUNK]
        slots = ','.join(['%s'] * len(chunk))
        cursor.execute(f"""
            SELECT es.event_id, ce.id, ce.crawl_result_id, ce.url,
                   IF(ce.raw_data LIKE '%%"url_sessions"%%' OR ce.raw_data LIKE '%%"session_details"%%',
                      ce.raw_data, NULL)
            FROM event_sources es JOIN crawl_events ce ON ce.id = es.crawl_event_id
            WHERE es.event_id IN ({slots})
        """, tuple(chunk))
        rows = cursor.fetchall()
        cursor.execute(f"""
            SELECT DISTINCT o.crawl_event_id, o.start_date, o.end_date
            FROM event_sources es JOIN crawl_event_occurrences o ON o.crawl_event_id = es.crawl_event_id
            WHERE es.event_id IN ({slots}) AND o.start_date IS NOT NULL
        """, tuple(chunk))
        listed = defaultdict(set)
        for crawl_event_id, start, end in cursor.fetchall():
            listed[crawl_event_id].add(_span(start, end))
        for event_id, crawl_event_id, crawl_result_id, url, raw_data in rows:
            pages = {page: (True, spans) for page, spans in page_sessions(raw_data).items()}
            if url and listed[crawl_event_id]:
                pages.setdefault(page_key(url), (not pages and len(listed[crawl_event_id]) == 1,
                                                 listed[crawl_event_id]))
            for page, (exact, spans) in pages.items():
                # Two listings of one crawl can share a page: it is about both.
                found[event_id][page].setdefault((crawl_result_id, exact), set()).update(spans)
    return {event_id: {page: _settle(versions, newest_crawls) for page, versions in pages.items()}
            for event_id, pages in found.items()}
