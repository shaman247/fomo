"""Narrow, provenance-aware reconciliation of explicit rescheduling notices."""
import re
from datetime import date, datetime

from occurrence_times import standardize_time
from schedule_change_evidence import changes as explicit_schedule_changes, identity_name
from source_rows import ORDER_COLUMNS, in_source_order, placeholders, source_ce_ids

# A standalone statement keeps a sibling's or historical anecdote's reschedule
# out of scope. Deliberately do not infer cancellations from omitted dates.
MONTHS = {m.casefold(): i for i, m in enumerate(
    ('January', 'February', 'March', 'April', 'May', 'June', 'July',
     'August', 'September', 'October', 'November', 'December'), 1)}
_DATE = r'(?:\d{4}-\d{2}-\d{2}|(?:' + '|'.join(MONTHS) + r')\s+\d{1,2}(?:,?\s+\d{4})?)'
_NOTICE = re.compile(r'(?:this (?:event|program|session) (?:was|is|has been) )?'
                     r'rescheduled from (' + _DATE + r')(?: to (' + _DATE + r'))?', re.I)


def has_reschedule_notice(text):
    return bool(re.search(r'\b(?:rescheduled(?:\s+date)?|moved)\s+from\b|\bcomplete\s+revised\s+schedule\b', text or '', re.I))


def _name(value):
    return identity_name(value)


def _day(value):
    return date.fromisoformat(str(value)) if value else None


def _slot(row):
    start = _day(row[0])
    return (start, standardize_time(row[1]), _day(row[2]) or start,
            standardize_time(row[3]))


def _timestamp(value):
    try:
        return datetime.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def _notice_day(text, replacement):
    try:
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
            return date.fromisoformat(text)
        words = text.replace(',', '').split()
        # A yearless notice is bounded to 60 days of the replacement, including
        # year rollover. It must resolve to exactly one date, never today's year.
        years = [int(words[2])] if len(words) == 3 else range(replacement.year - 1, replacement.year + 2)
        candidates = []
        for year in years:
            try:
                value = date(year, MONTHS[words[0].casefold()], int(words[1]))
            except ValueError:
                continue
            if len(words) == 3 or abs((value - replacement).days) <= 60:
                candidates.append(value)
        return candidates[0] if len(candidates) == 1 else None
    except (ValueError, KeyError, IndexError):
        return None


def explicit_reschedule(source):
    """Return (old day, exact replacement slot), or decline ambiguous text.

    Only one single-day replacement slot is supported. Grouped notices, spans,
    multiple showtimes, cancellation text and arbitrary prose need review.
    """
    text = source.get('description') or ''
    if re.search(r'\bcancell?ed\b', text + ' ' + (source.get('name') or ''), re.I):
        return None
    slots = {_slot(r) for r in source.get('occurrences', [])}
    if len(slots) != 1:
        return None
    replacement = next(iter(slots))
    if not replacement[0] or replacement[0] != replacement[2]:
        return None
    statements = []
    for sentence in re.split(r'[!?\n]+|(?<=\.)\s+', text):
        match = _NOTICE.fullmatch(sentence.strip().strip('.*() '))
        if match:
            old = _notice_day(match[1], replacement[0])
            stated_new = _notice_day(match[2], replacement[0]) if match[2] else replacement[0]
            if (old and old != replacement[0] and stated_new == replacement[0]
                    and abs((old - replacement[0]).days) <= 60):
                statements.append((old, replacement))
    return statements[0] if len(statements) == 1 else None


def _notice_superseded_by_complete_window(source, previous, notice, change, fresh):
    """A newer complete declaration can retire its publisher's older notice.

    A different replacement remains a conflict unless the newer declaration
    explicitly covers every previous replacement date. Ordinary from/to
    notices do not claim that broader authority. Independent publishers,
    unknown/equal chronology and different program/venue identities stay vetoes.
    """
    window = change.get('window')
    timestamp = _timestamp(source.get('crawled_at'))
    if (not window or not timestamp or timestamp >= fresh
            or source.get('website_id') != notice.get('website_id')
            or source.get('location_id') != notice.get('location_id')
            or _name(source.get('name')) != _name(notice.get('name'))):
        return False
    start, end = window
    return bool(previous['replacement']) and all(
        start <= slot[0] <= slot[2] <= end for slot in previous['replacement'])


def superseded_slots(event, rows, sources):
    """Return exact old slots whose own publisher explicitly replaces them.

    Identity must already have been matched by the merger. Require exact names,
    a known shared venue and older same-publisher attribution for EVERY removed
    slot. An independently published old date, newer contradictory crawl, unknown
    provenance or multiple old showtimes vetoes removal. Original source rows
    are never changed, and also prevent stale replays restoring superseded dates.
    """
    if event.get('suppressed') or not event.get('location_id'):
        return set()
    rows = {_slot(r) for r in rows}
    sources = [dict(s, slots={_slot(r) for r in s.get('occurrences', [])}) for s in sources]
    result = set()
    old_days = {r[0] for r in rows}
    for source in sources:
        old_days.update(r[0] for r in source['slots'])
    for source in sources:
        source['changes'] = explicit_schedule_changes(source, old_days=old_days)
    for notice in sources:
        if (not notice.get('website_id') or notice.get('location_id') != event['location_id']
                or _name(notice.get('name')) != _name(event.get('name'))):
            continue
        fresh = _timestamp(notice.get('crawled_at'))
        if not fresh:
            continue
        for change in notice['changes']:
            replacement = change['replacement']
            if not replacement <= rows:
                continue
            for old_day in change['old_days']:
                old = {r for r in rows if r[0] == old_day}
                if len(old) != 1 or any(r[2] != old_day for r in old):
                    continue
                old_slot = next(iter(old))
                owners = [s for s in sources if old_slot in s['slots']]
                if not owners:
                    continue
                relevant = [s for s in sources if any(
                    r[0] and r[0] <= old_day <= r[2] for r in s['slots'])]
                conflict = False
                for source in relevant:
                    timestamp = _timestamp(source.get('crawled_at'))
                    if (source.get('website_id') != notice['website_id']
                            or source.get('location_id') != event['location_id']
                            or _name(source.get('name')) != _name(event.get('name'))
                            or not timestamp or timestamp >= fresh
                            or any(r != old_slot for r in source['slots']
                                   if r[0] and r[0] <= old_day <= r[2])):
                        conflict = True
                        break
                replacement_days = {r[0] for r in replacement}
                for source in sources:
                    if any(old_day in other['old_days'] and other['replacement'] != replacement
                           and not _notice_superseded_by_complete_window(
                               source, other, notice, change, fresh)
                           for other in source['changes']):
                        conflict = True
                    if any(r not in replacement for r in source['slots']
                           if any(r[0] and r[0] <= day <= r[2] for day in replacement_days)):
                        conflict = True
                if any(r not in replacement for r in rows
                       if any(r[0] and r[0] <= day <= r[2] for day in replacement_days)):
                    conflict = True
                if not conflict:
                    result.add(old_slot)
    return result


def reconcile_reschedules(cursor, event_id, crawl_event_id, existing, incoming):
    """Apply exact canonical deletions inside the caller's transaction/write lock."""
    cursor.execute('SELECT name,location_id,suppressed FROM events WHERE id=%s', (event_id,))
    row = cursor.fetchone()
    if not row:
        return existing, incoming
    event = dict(zip(('name', 'location_id', 'suppressed'), row))
    # Source ids first, then a primary-key IN list (see source_rows: the one-statement
    # `ce.id=%s OR ce.id IN (SELECT ...)` scanned every crawl_event, 2-3 s a call).
    source_ids = source_ce_ids(cursor, event_id, crawl_event_id)
    cursor.execute(f'''SELECT {ORDER_COLUMNS}, ce.id,ce.name,ce.description,ce.location_id,
        cr.website_id,cr.crawled_at,co.start_date,co.start_time,co.end_date,co.end_time
        FROM crawl_events ce JOIN crawl_results cr ON cr.id=ce.crawl_result_id
        JOIN crawl_event_occurrences co ON co.crawl_event_id=ce.id
        WHERE ce.id IN ({placeholders(source_ids)})''', tuple(source_ids))
    sources = {}
    for source_id, name, description, location, website, crawled, *occ in in_source_order(cursor.fetchall()):
        source = sources.setdefault(source_id, dict(id=source_id, name=name,
            description=description, location_id=location, website_id=website,
            crawled_at=crawled, occurrences=[]))
        source['occurrences'].append(occ)
    removed = superseded_slots(event, list(existing) + list(incoming), list(sources.values()))
    for row in existing:
        if _slot(row) in removed:
            cursor.execute('''DELETE FROM event_occurrences WHERE event_id=%s
                AND start_date=%s AND COALESCE(start_time,'')=%s
                AND (end_date IS NULL OR end_date=start_date)
                AND COALESCE(end_time,'')=%s''',
                           (event_id, row[0], row[1] or '', row[3] or ''))
    return ([r for r in existing if _slot(r) not in removed],
            [r for r in incoming if _slot(r) not in removed])
