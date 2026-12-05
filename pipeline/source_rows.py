"""Read an event's source crawl_events by primary key, in a fixed order.

Several merge steps need "the crawl_events that speak for this event": its
linked sources plus the listing being merged, which is not linked yet. The
one-statement form

    WHERE ce.id = %s OR ce.id IN
        (SELECT crawl_event_id FROM event_sources WHERE event_id = %s)

cannot use an index on MariaDB 10.4. It walked every crawl_result and
crawl_event (1.65M rows, 0.7-3 s) to return a dozen rows, and six such reads
ran for each span-bearing merge: a one-day replay spent 103 of its 142 seconds
in them (2026-11-24). The ids are fetched first instead and the rows read with
`ce.id IN (<ids>)`, which is a primary-key range (about a millisecond).

Row order is part of the contract. The old plan returned rows by crawl
result's website, then crawl result, then crawl event, and each crawl event's
occurrences in the order the engine found them; some callers take the first
source that satisfies a test. `in_source_order` reproduces that order with a
stable sort. An SQL ORDER BY cannot: it has no key for a crawl event's own
occurrence rows in every schema the tests build, and MariaDB's sort is not
stable (two occurrences of one crawl event came back swapped).
"""


def source_ce_ids(cursor, event_id, crawl_event_id=None):
    """Sorted crawl_event ids for ``event_id``'s sources plus ``crawl_event_id``.

    Never empty: -1 matches no row, so the caller's IN list is always valid.
    """
    ids = set()
    if event_id is not None:
        cursor.execute("SELECT crawl_event_id FROM event_sources WHERE event_id = %s",
                       (event_id,))
        ids = {row[0] for row in cursor.fetchall()}
    if crawl_event_id is not None:
        ids.add(crawl_event_id)
    return sorted(ids) or [-1]


def placeholders(values):
    return ','.join(['%s'] * len(values))


# Select these first, then pass the fetched rows through `in_source_order`.
ORDER_COLUMNS = 'cr.website_id, cr.id, ce.id'


def in_source_order(rows):
    """Rows led by ORDER_COLUMNS -> the same rows in source order, key columns dropped.

    Sorted by website (NULL first, as the index had it), crawl result, crawl
    event. The sort is stable, so one crawl event's rows keep the order the
    engine returned them in.
    """
    def key(row):
        return (row[0] is not None, row[0] or 0, row[1], row[2])
    return [tuple(row[3:]) for row in sorted(rows, key=key)]
