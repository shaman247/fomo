"""Dated occasion tags expire with their season (2026-11-18).

Tags are event-level, but an occasion such as Halloween belongs to particular
dates. A recurring series that absorbs one themed edition keeps the edition's
occasion tag on every later date: "Baby + Me: Costume Storytime" (Oct 30)
merged into Baby & Me Storytime, Candela Fridays' Halloween costume party, a
library's "Teen Movie" listing crawled in October. On 2026-11-18, 34 visible
events wore Halloween with no remaining date before December. The tag vote
cannot catch this: the themed edition was the current curated source when it
merged (exempt from the vote), and a long-promoted edition supplies many of
the series' crawls.

An occasion tag listed in the city config's `tag_hierarchy.occasion_seasons`
stays on an event only while one of these holds:
  * the event's own title names the occasion ("Winter Chiller: a Very Late
    Halloween Event", "Teen Halloween Cosplay Ball" on Nov 6);
  * a remaining date (today or later) falls inside the season window;
  * the event has no remaining date at all (a past event keeps its history,
    an undated one has no schedule to judge).
Otherwise the occasion is dropped, with any tag under it and any of its
ancestors (Occasion) that no remaining tag implies; an event left without a
root tag gets the usual `Other` fallback (as merger.compute_voted_tags does).

Enforced where the merge writes an event's tags (merger) and by a once-per-
merge sweep, because an expired series may not be re-merged for weeks.
Standalone preview / repair: `./venv/bin/python pipeline/occasion_tags.py
[--apply]` (dry run by default; --apply takes the shared write lock).
"""
import re
import sys
from collections import namedtuple
from datetime import date

from tag_canonicalization import normalize_tag_key as _key

Season = namedtuple('Season', 'name start end terms')


def _month_day(value, label):
    match = re.fullmatch(r'(\d{2})-(\d{2})', str(value or '').strip())
    if not match:
        raise ValueError(f'occasion_seasons.{label}: expected MM-DD, got {value!r}')
    month, day = int(match.group(1)), int(match.group(2))
    date(2000, month, day)  # 2000 is a leap year: validates the day, allows 02-29
    return month, day


def seasons(config=None):
    """{normalized tag key: Season} from tag_hierarchy.occasion_seasons."""
    if config is None:
        import city_config
        config = city_config.get_config()
    policy = (config.get('tag_hierarchy') or {}).get('occasion_seasons') or {}
    result = {}
    for name, spec in policy.items():
        spec = spec or {}
        terms = tuple(_title_key(t) for t in (spec.get('title_terms') or [name]) if t)
        result[_key(name)] = Season(name, _month_day(spec.get('start'), f'{name}.start'),
                                    _month_day(spec.get('end'), f'{name}.end'), terms)
    return result


def _title_key(text):
    # "Hallowe'en" and "Halloween’s" read as the plain word.
    return re.sub(r"['’]", '', (text or '').casefold())


def title_names(event_name, season):
    """The event's own title names the occasion (word match, any case)."""
    title = _title_key(event_name)
    return any(re.search(rf'(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])', title)
               for term in season.terms)


def _as_date(value):
    if value is None or isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _md_date(year, month_day):
    month, day = month_day
    if (month, day) == (2, 29) and not (year % 4 == 0 and (year % 100 or year % 400 == 0)):
        day = 28
    return date(year, month, day)


def _windows(season, first_year, last_year):
    for year in range(first_year, last_year + 1):
        start = _md_date(year, season.start)
        end_year = year if season.end >= season.start else year + 1  # 12-20..01-05 wraps
        yield start, _md_date(end_year, season.end)


def in_season(occurrences, season, today):
    """True/False: a remaining date falls inside the season; None: no remaining date.

    `occurrences` are (start_date, end_date) pairs (end may be None). A span
    counts from today onward: a run that covered October but continues into
    December is out of season in November.
    """
    remaining = []
    for start, end in occurrences:
        start = _as_date(start)
        end = _as_date(end) or start
        if start is None or end < today:
            continue
        remaining.append((max(start, today), end))
    if not remaining:
        return None
    for start, end in remaining:
        for window_start, window_end in _windows(season, start.year - 1, end.year):
            if window_start <= end and start <= window_end:
                return True
    return False


def held_occasions(tag_names, config_seasons):
    """The configured occasions among `tag_names` ({key: Season})."""
    keys = {_key(t) for t in tag_names if t}
    return {k: s for k, s in config_seasons.items() if k in keys}


def expired_occasions(tag_names, event_name, occurrences, today, config_seasons):
    """Names (as configured) of the held occasions this schedule has outlived."""
    expired = set()
    for season in held_occasions(tag_names, config_seasons).values():
        if title_names(event_name, season):
            continue
        if in_season(occurrences, season, today) is False:
            expired.add(season.name)
    return expired


def drop_expired(tags, expired, ancestor_map, root_tags=None):
    """`tags` without the expired occasions, their descendants and orphaned ancestors.

    ancestor_map / root_tags are db.build_tag_ancestor_map's (normalized keys).
    An ancestor is kept when a remaining tag still implies it. With root_tags
    given, an event left without any root gets `Other`, as in the tag vote.
    """
    if not expired:
        return list(tags)
    gone = {_key(o) for o in expired}
    kept = [t for t in tags if t and _key(t) not in gone
            and not any(_key(a) in gone for a in ancestor_map.get(_key(t), ()))]
    implied = {_key(a) for t in kept for a in ancestor_map.get(_key(t), ())}
    orphans = {_key(a) for o in expired for a in ancestor_map.get(_key(o), ())} - implied
    kept = [t for t in kept if _key(t) not in orphans]
    keys = {_key(t) for t in kept}
    if root_tags is not None and not keys & set(root_tags) and 'other' not in keys:
        kept.append('Other')
    return kept


def _schedule(cursor, event_id):
    cursor.execute("SELECT name FROM events WHERE id = %s", (event_id,))
    row = cursor.fetchone()
    name = (row['name'] if isinstance(row, dict) else row[0]) if row else ''
    cursor.execute("SELECT start_date, end_date FROM event_occurrences WHERE event_id = %s",
                   (event_id,))
    occurrences = [(r['start_date'], r['end_date']) if isinstance(r, dict) else (r[0], r[1])
                   for r in cursor.fetchall()]
    return name, occurrences


def gate_event_tags(cursor, event_id, tags, ancestor_map, root_tags, today,
                    config_seasons=None):
    """Apply the season gate to tags about to be written for a stored event.

    Reads the event's stored name and occurrences, so call it after the merge
    has written this source's dates. Costs no query unless `tags` holds a
    configured occasion.
    """
    config_seasons = seasons() if config_seasons is None else config_seasons
    if not held_occasions(tags, config_seasons):
        return list(tags)
    name, occurrences = _schedule(cursor, event_id)
    expired = expired_occasions(tags, name, occurrences, today, config_seasons)
    if expired:
        print(f"    OCCASION-EXPIRED event {event_id} '{(name or '')[:60]}': "
              f"not tagging {', '.join(sorted(expired))}")
    return drop_expired(tags, expired, ancestor_map, root_tags)


def sweep_expired(cursor, ancestor_map, root_tags, today, config_seasons=None, apply=True):
    """Remove expired occasion tags from every event that holds one.

    Returns [(event_id, name, [removed tag names], added_other)]. Writes only
    with apply=True; the caller commits (and holds the write lock).
    """
    config_seasons = seasons() if config_seasons is None else config_seasons
    if not config_seasons:
        return []
    names = sorted(s.name for s in config_seasons.values())
    cursor.execute("SELECT id FROM tags WHERE scope = 'event' AND name IN (%s)"
                   % ','.join(['%s'] * len(names)), names)
    occasion_ids = [_col(r, 'id', 0) for r in cursor.fetchall()]
    if not occasion_ids:
        return []
    cursor.execute("SELECT DISTINCT event_id FROM event_tags WHERE tag_id IN (%s) ORDER BY event_id"
                   % ','.join(['%s'] * len(occasion_ids)), occasion_ids)
    event_ids = [_col(r, 'event_id', 0) for r in cursor.fetchall()]
    other_id = None
    changes = []
    for event_id in event_ids:
        cursor.execute("SELECT t.id, t.name FROM event_tags et JOIN tags t ON t.id = et.tag_id "
                       "WHERE et.event_id = %s", (event_id,))
        held = {_col(r, 'name', 1): _col(r, 'id', 0) for r in cursor.fetchall()}
        name, occurrences = _schedule(cursor, event_id)
        expired = expired_occasions(list(held), name, occurrences, today, config_seasons)
        if not expired:
            continue
        kept = drop_expired(list(held), expired, ancestor_map, root_tags)
        removed = sorted(set(held) - set(kept))
        add_other = 'Other' in kept and 'Other' not in held
        changes.append((event_id, name, removed, add_other))
        if not apply:
            continue
        ids = sorted(held[n] for n in removed)
        cursor.execute("DELETE FROM event_tags WHERE event_id = %s AND tag_id IN (%s)"
                       % ('%s', ','.join(['%s'] * len(ids))), [event_id, *ids])
        if add_other:
            if other_id is None:
                cursor.execute("SELECT id FROM tags WHERE scope = 'event' AND name = 'Other'")
                row = cursor.fetchone()
                other_id = _col(row, 'id', 0) if row else 0
            if other_id:
                cursor.execute("SELECT 1 FROM event_tag_blocks WHERE event_id = %s AND tag_id = %s",
                               (event_id, other_id))
                if not cursor.fetchone():
                    cursor.execute("INSERT IGNORE INTO event_tags (event_id, tag_id) "
                                   "VALUES (%s, %s)", (event_id, other_id))
    return changes


def _col(row, name, index):
    return row[name] if isinstance(row, dict) else row[index]


def main(argv=None):
    import argparse
    import db
    from constants import get_active_date_window
    from dblock import write_lock

    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--apply', action='store_true',
                        help='remove the expired tags (default: preview only)')
    args = parser.parse_args(argv)
    today, _ = get_active_date_window()
    conn = db.create_connection()
    cursor = conn.cursor()
    try:
        ancestor_map, root_tags = db.build_tag_ancestor_map(cursor)
        if args.apply:
            with write_lock(conn, label='occasion_tags sweep'):
                changes = sweep_expired(cursor, ancestor_map, root_tags, today)
                conn.commit()
        else:
            changes = sweep_expired(cursor, ancestor_map, root_tags, today, apply=False)
    finally:
        cursor.close()
        conn.close()
    verb = 'Removed' if args.apply else 'Would remove'
    for event_id, name, removed, add_other in changes:
        print(f"  {event_id}  {(name or '')[:60]:60}  -{', -'.join(removed)}"
              + ('  +Other' if add_other else ''))
    print(f"{verb} expired occasion tags from {len(changes)} event(s) (as of {today}).")
    return 0


if __name__ == '__main__':
    sys.exit(main())
