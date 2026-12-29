"""Conservative reconciliation of untimed date envelopes and daily sessions."""
from datetime import date, timedelta
from occurrence_times import standardize_time
from occurrence_provenance import entry_slots, sidecar_from_raw
from source_rows import ORDER_COLUMNS, in_source_order, placeholders, source_ce_ids

# These formats describe scheduled attendance. Exhibitions, markets, festivals,
# camps and unknown types can contain sessions without replacing their span.
SESSION_TYPES = frozenset({'Talk', 'Reading', 'Storytime', 'Workshop', 'Class', 'Concert',
                          'Theater Show', 'Comedy Show', 'Screening', 'Service'})


def occurrence(row):
    def day(value):
        if not value:
            return None
        return date.fromisoformat(str(value))
    return (day(row[0]), standardize_time(row[1]), day(row[2]), standardize_time(row[3]))


def envelope(row):
    sd, st, ed, et = occurrence(row)
    return bool(sd and ed and 1 <= (ed - sd).days <= 30 and not st and not et)


def _clock(value):
    import re
    match = re.fullmatch(r'(\d{1,2})(?::(\d{2}))?(am|pm)', value or '')
    if not match:
        return None
    hour, minute, meridiem = match.groups()
    return (int(hour) % 12 + (12 if meridiem == 'pm' else 0)) * 60 + int(minute or 0)


def redundant_envelopes(event, rows, sources):
    """Return exact untimed ranges safely covered by one independent source.

    Sources contain id, website_id, source_type, location_id and occurrences.
    Do not assemble completeness from different crawls, extrapolate cadence,
    trust canonical event ownership, or reinterpret an unknown location. A
    conflicting dated source or canonical session vetoes automatic removal.
    """
    if event.get('event_type') not in SESSION_TYPES or not event.get('location_id'):
        return set()
    rows = [occurrence(r) for r in rows]
    sources = [dict(s, occurrences=[occurrence(r) for r in s['occurrences']]) for s in sources]
    redundant = set()
    for span in set(r for r in rows if envelope(r)):
        sd, _, ed, _ = span
        owners = [s for s in sources if span in s['occurrences']]
        if not owners:
            continue  # No provenance for a legacy canonical range.
        days = {sd + timedelta(days=i) for i in range((ed - sd).days + 1)}
        relevant = [s for s in sources if any(r[0] and r[0] <= ed and (r[2] or r[0]) >= sd
                                             for r in s['occurrences'])]
        if any(s.get('location_id') != event['location_id'] or not s.get('website_id')
               for s in relevant):
            continue
        for source in relevant:
            if source.get('source_type') != 'primary':
                continue
            if any(s['website_id'] == source['website_id'] for s in owners):
                continue  # Same publisher may deliberately offer both shapes.
            schedule = [r for r in source['occurrences'] if r[0] in days]
            if not schedule or any(r[2] not in (None, r[0]) or _clock(r[1]) is None
                                   or _clock(r[3]) is None or _clock(r[3]) <= _clock(r[1])
                                   for r in schedule):
                continue
            if {r[0] for r in schedule} != days:
                continue
            # Never erase a date envelope when another source or the canonical
            # event describes different hours, an overlapping span or a session
            # outside this range that runs into it.
            evidence = rows + [r for s in relevant for r in s['occurrences']]
            conflict = False
            for r in evidence:
                if r == span or not r[0] or r[0] > ed or (r[2] or r[0]) < sd:
                    continue
                if r[0] not in days or r[2] not in (None, r[0]):
                    conflict = True
                    break
                if not any(p[0] == r[0] and (not r[1] or p[1] == r[1])
                           and (not r[3] or p[3] == r[3]) for p in schedule):
                    conflict = True
                    break
            if not conflict:
                redundant.add(span)
                break
    return redundant


def _page(url):
    return (url or '').strip().rstrip('/')


def refined_envelopes(event, rows, sources):
    """Return {range: session days} for untimed ranges their own page itemized.

    A listing often summarizes a run ("Oct 14–18") that the event's own page
    lists as timed performances (Park Avenue Armory 196536: Wed–Sat 7pm, Sun
    3pm). The detail crawl replaces the listing range on that crawl event, but
    the publisher's earlier extractions still carry it, so without this the
    canonical event keeps the range beside its sessions.

    Unlike redundant_envelopes this is the same publisher, so it asks for the
    same page rather than independence: every source carrying the range shares
    one (website, URL), and another extraction of that page, without the range,
    holds timed single-day sessions at the event's venue whose first and last
    days are the range's edges. A page that prints both shapes keeps both. The
    page's own schedule is authoritative for which days inside it are dark, so
    end clocks and full day coverage are not required. Any other multi-day row
    over these days (another publisher's run, a timed span) vetoes.
    """
    if event.get('event_type') not in SESSION_TYPES or not event.get('location_id'):
        return {}
    rows = [occurrence(r) for r in rows]
    sources = [dict(s, occurrences=[occurrence(r) for r in s['occurrences']]) for s in sources]
    refined = {}
    for span in set(r for r in rows if envelope(r)):
        sd, _, ed, _ = span
        owners = [s for s in sources if span in s['occurrences']]
        pages = {(s.get('website_id'), _page(s.get('url'))) for s in owners}
        if len(pages) != 1:
            continue  # No provenance, or several publishers/pages claim it.
        website, page = next(iter(pages))
        if not website or not page:
            continue
        relevant = [s for s in sources if any(r[0] and r[0] <= ed and (r[2] or r[0]) >= sd
                                             for r in s['occurrences'])]
        if any(s.get('location_id') != event['location_id'] for s in relevant):
            continue
        evidence = rows + [r for s in relevant for r in s['occurrences']]
        if any(r != span and r[0] and r[2] and r[2] != r[0] and r[0] <= ed and r[2] >= sd
               for r in evidence):
            continue
        for source in relevant:
            if (source.get('website_id'), _page(source.get('url'))) != (website, page):
                continue
            if span in source['occurrences']:
                continue
            schedule = [r for r in source['occurrences'] if r[0] and sd <= r[0] <= ed]
            if any(r[2] not in (None, r[0]) or _clock(r[1]) is None for r in schedule):
                continue
            days = {r[0] for r in schedule}
            if days and min(days) == sd and max(days) == ed:
                refined[span] = days
                break
    return refined


def reconcile_envelopes(cursor, event_id, crawl_event_id, existing, incoming):
    """Apply only canonical removals inside the caller's transaction/write lock.

    Original crawl evidence remains untouched. Called only when a match has a
    candidate range; either incoming ranges are ignored or old ranges removed.
    """
    cursor.execute('SELECT event_type,location_id FROM events WHERE id=%s', (event_id,))
    row = cursor.fetchone()
    if not row or row[0] not in SESSION_TYPES or not row[1]:
        return existing, incoming
    event = dict(event_type=row[0], location_id=row[1])
    # Source ids first, then a primary-key IN list (see source_rows: the one-statement
    # `ce.id=%s OR ce.id IN (SELECT ...)` scanned every crawl_event, 2-3 s a call).
    source_ids = source_ce_ids(cursor, event_id, crawl_event_id)
    cursor.execute(f'''SELECT {ORDER_COLUMNS}, ce.id,cr.website_id,w.source_type,ce.location_id,ce.url,ce.raw_data,
        co.start_date,co.start_time,co.end_date,co.end_time
        FROM crawl_events ce JOIN crawl_results cr ON cr.id=ce.crawl_result_id
        JOIN websites w ON w.id=cr.website_id
        JOIN crawl_event_occurrences co ON co.crawl_event_id=ce.id
        WHERE ce.id IN ({placeholders(source_ids)})''', tuple(source_ids))
    sources = {}
    all_day_spans = set()
    for ce, website, source_type, location, url, raw, *occ in in_source_order(cursor.fetchall()):
        if ce not in sources:
            all_day_spans |= entry_slots(sidecar_from_raw(raw), True)
        source = sources.setdefault(ce, dict(id=ce, website_id=website,
            source_type=source_type, location_id=location, url=url, occurrences=[]))
        source['occurrences'].append(occ)
    merged = list(existing) + list(incoming)
    redundant = redundant_envelopes(event, merged, list(sources.values()))
    refined = refined_envelopes(event, merged, list(sources.values()))
    # A source schedule must also be represented by this merge's actual rows;
    # a stale source link alone cannot remove the only publishable date range.
    timed_days = {r[0] for r in map(occurrence, merged) if r[0] and r[1] and r[2] in (None, r[0])}
    for span in list(redundant):
        sd, _, ed, _ = span
        if len({d for d in timed_days if sd <= d <= ed}) != (ed - sd).days + 1:
            redundant.remove(span)
    redundant |= {span for span, days in refined.items() if days <= timed_days}
    # A publisher's bound all_day=true span is the event's own shape, not a
    # generic missing-time envelope (occurrence_provenance).
    redundant = {span for span in redundant
                 if (str(span[0]), str(span[2]) if span[2] and span[2] != span[0] else None)
                 not in all_day_spans}
    for span in redundant:
        if any(occurrence(r) == span for r in existing):
            cursor.execute('''DELETE FROM event_occurrences WHERE event_id=%s
                AND start_date=%s AND end_date=%s
                AND COALESCE(start_time,'')='' AND COALESCE(end_time,'')='' ''',
                           (event_id, span[0], span[2]))
    return ([r for r in existing if occurrence(r) not in redundant],
            [r for r in incoming if occurrence(r) not in redundant])
