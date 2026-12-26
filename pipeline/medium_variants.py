"""Cross-medium genre tags resolve to a medium variant per event (2026-11-20).

A genre such as Horror, Mystery or Sci-fi is used for films, plays and books.
Hanging it under one medium root (Horror -> Literature, Sci-fi -> Film +
Literature) put Literature on horror screenings and Film on sci-fi book clubs.
Such a tag is split into variants named "<Tag> / <Root>" (Horror / Film,
Horror / Literature, Horror / Theater), each under its media root, exactly like
the older Drama / Musical / Biography splits. The families and their roots are
listed in the city config's `tag_hierarchy.medium_splits`.

Which variant an event carries is decided in this order:
  1. the event's own `event_type` (Screening -> Film, Theater Show -> Theater,
     Reading and Storytime -> Literature). A media type without a variant in the family
     gets the bare tag, never another medium's variant; so does a type listed
     as the bare tag's own home (`medium_split_home_types`: Comedy Show);
  2. otherwise, a co-tag that implies exactly one of the family's roots
     (Cinema -> Film, Book Club -> Literature). Media roots themselves and
     family members are not evidence;
  3. otherwise the bare tag: a search keyword, or a curated chip when it has
     a non-media parent (Opera under Music, Disney under Family).

`event_type` is assigned on merged events by /classify-event-types, after
extraction, so extraction (`tag_disambiguations`, co-tag rules plus the bare
fallback) cannot apply step 1. This module applies it at event level:
  * `gate_event_tags` where the merge writes a typed event's voted tags; it
    also rewrites the merged crawl_event's history rows to the same name, so
    the tag vote never splits one genre across bare / variant spellings;
  * `sweep` once per merge and after classification, for every typed event
    that carries a family member (and the history rows of its sources).
Untyped events (between their first merge and classification) are left as
extraction tagged them. Ancestors of a replaced tag that no remaining tag
implies are dropped (never a media root nothing implies), blocks are honoured,
and a second run changes nothing.

Preview / repair: `./venv/bin/python pipeline/medium_variants.py [--apply]`
(dry run by default; --apply takes the shared write lock).
"""
import sys
from collections import Counter

from tag_canonicalization import normalize_tag_key as _key

MEDIUM_ROOT_BY_TYPE = {'Screening': 'Film', 'Theater Show': 'Theater', 'Reading': 'Literature',
                       'Storytime': 'Literature'}
MEDIA_ROOTS = ('Film', 'Theater', 'Literature')


def variant_name(base, root):
    return f'{base} / {root}'


class Family(dict):
    """{media root: variant name} for one family.

    `home_types` are event types that are the bare tag's own non-media home
    (Comedy Show for Comedy): such an event keeps the bare tag and never takes
    a variant from co-tags (a stand-up night at a cinema is not a film)."""
    home_types = frozenset()


def _has_curated_home(base, config):
    """True when the bare tag keeps a curated non-media place: a filter root
    (Comedy) or a reviewed non-media parent (Opera -> Music)."""
    roots = ((config.get('frontend') or {}).get('filter_roots') or {}).get('tag') or []
    parents = (((config.get('tag_hierarchy') or {}).get('parents') or {}).get('event') or {}).get(base) or []
    return (base in roots and base not in MEDIA_ROOTS) or any(p not in MEDIA_ROOTS for p in parents)


def families(config=None):
    """{base name: Family {media root: variant name}} from tag_hierarchy.medium_splits.

    A family needs two homes: two media roots, or one media root when the bare
    tag keeps a curated non-media home (2026-11-27: Comedy = live comedy, with
    Comedy / Film for screenings)."""
    if config is None:
        import city_config
        config = city_config.get_config()
    hierarchy = config.get('tag_hierarchy') or {}
    policy = hierarchy.get('medium_splits') or {}
    home_types = hierarchy.get('medium_split_home_types') or {}
    result = {}
    for base, roots in policy.items():
        roots = list(roots or [])
        bad = [r for r in roots if r not in MEDIA_ROOTS]
        homes = len(roots) + (1 if _has_curated_home(base, config) else 0)
        if bad or not roots or homes < 2:
            raise ValueError(f'medium_splits.{base}: need >= 2 roots from {MEDIA_ROOTS} '
                             f'(or 1 when the bare tag has a curated non-media home), got {roots}')
        family = Family((r, variant_name(base, r)) for r in roots)
        family.home_types = frozenset(home_types.get(base) or ())
        if family.home_types & set(MEDIUM_ROOT_BY_TYPE):
            raise ValueError(f'medium_split_home_types.{base}: a media type cannot be a bare home')
        result[base] = family
    unknown = set(home_types) - set(result)
    if unknown:
        raise ValueError(f'medium_split_home_types: not a medium_splits family: {sorted(unknown)}')
    return result


def _family_keys(fams):
    keys = {}
    for base, variants in fams.items():
        keys[_key(base)] = base
        for name in variants.values():
            keys[_key(name)] = base
    return keys


def choose(base, variants, names, event_type, ancestor_map, member_keys, blocked_keys=()):
    """The family member this event should carry (None when every candidate is blocked)."""
    medium = MEDIUM_ROOT_BY_TYPE.get(event_type)
    if event_type in getattr(variants, 'home_types', ()):
        target = base
    elif medium:
        target = variants.get(medium, base)
    else:
        ctx = set()
        for name in names:
            k = _key(name)
            if k in member_keys or name in MEDIA_ROOTS:
                continue
            for a in set(ancestor_map.get(k, ())) | {name}:
                if a in variants:
                    ctx.add(a)
        target = variants[ctx.pop()] if len(ctx) == 1 else base
    if _key(target) in blocked_keys:
        target = base if _key(base) not in blocked_keys else None
    return target


def resolve(tags, event_type, fams, ancestor_map, root_tags=None, blocked=(), untyped='keep'):
    """Tag names after medium resolution, and {removed, added} for logging.

    `tags` is an event's (ancestor-expanded) tag name list. With untyped='keep'
    an event without event_type is returned unchanged; untyped='cotags' (the
    one-off migration) resolves it from co-tags like a non-media type.
    """
    names = list(dict.fromkeys(t for t in tags if t))
    if event_type is None and untyped == 'keep':
        return names, {'removed': [], 'added': []}
    member_keys = _family_keys(fams)
    blocked_keys = {_key(b) for b in blocked}
    present_keys = {_key(n) for n in names}
    removed, targets = [], []
    for base, variants in fams.items():
        fam = {_key(base)} | {_key(v) for v in variants.values()}
        present = [n for n in names if _key(n) in fam]
        if not present:
            continue
        target = choose(base, variants, names, event_type, ancestor_map, member_keys, blocked_keys)
        # A bare curated base (Opera) stays as the target variant's own ancestor.
        keep = set() if target is None else {_key(target)} | {_key(a) for a in ancestor_map.get(_key(target), ())}
        removed += [n for n in present if _key(n) not in keep]
        if target is not None:
            targets.append(target)
    gone = {_key(n) for n in removed}
    kept = [n for n in names if _key(n) not in gone]
    have = {_key(n) for n in kept}
    for n in targets:
        for a in [n, *sorted(ancestor_map.get(_key(n), ()))]:
            if _key(a) not in have and _key(a) not in blocked_keys:
                kept.append(a)
                have.add(_key(a))
    if not removed and have == present_keys:
        return names, {'removed': [], 'added': []}
    implied = {_key(a) for n in kept for a in ancestor_map.get(_key(n), ())}
    orphans = ({_key(a) for n in removed for a in ancestor_map.get(_key(n), ())} - implied - gone
               - {_key(t) for t in targets})
    # The event's own medium root (Theater on a Theater Show) is never an orphan.
    if MEDIUM_ROOT_BY_TYPE.get(event_type):
        orphans.discard(_key(MEDIUM_ROOT_BY_TYPE[event_type]))
    kept = [n for n in kept if _key(n) not in orphans]
    have = {_key(n) for n in kept}
    if root_tags is not None and not have & set(root_tags) and 'other' not in have:
        kept.append('Other')
    final_keys = {_key(n) for n in kept}
    return kept, {'removed': sorted(n for n in names if _key(n) not in final_keys),
                  'added': sorted(n for n in kept if _key(n) not in present_keys)}


CHILD_CONFLICT_REASON = 'medium_variant_child_conflict'


def child_conflicts(names, fams, ancestor_map, blocked=()):
    """Bare bases a resolved event lacks while one of its own tags still implies them.

    Comedy / Film sits under Film only, so a screening resolved to it drops bare
    Comedy, but a curated Comedy child it carries (Dark Comedy, Slapstick) still
    has Comedy as an ancestor. Left unblocked, the facet audit's ancestor repair
    re-adds Comedy and the next sweep removes it again. The 2026-11-27 ruling
    settles such an event with a block on the bare tag; this finds them."""
    have = {_key(n) for n in names if n}
    blocked_keys = {_key(b) for b in blocked}
    out = []
    for base, variants in fams.items():
        if _key(base) in have or _key(base) in blocked_keys:
            continue
        if not any(_key(v) in have for v in variants.values()):
            continue
        if any(base in ancestor_map.get(_key(n), ()) for n in names if n):
            out.append(base)
    return out


def _col(row, name, index):
    return row[name] if isinstance(row, dict) else row[index]


def _event_type_and_blocks(cursor, event_id):
    cursor.execute("SELECT event_type FROM events WHERE id = %s", (event_id,))
    row = cursor.fetchone()
    event_type = _col(row, 'event_type', 0) if row else None
    cursor.execute("SELECT t.name FROM event_tag_blocks b JOIN tags t ON t.id = b.tag_id "
                   "WHERE b.event_id = %s", (event_id,))
    return event_type, [_col(r, 'name', 0) for r in cursor.fetchall()]


def rewrite_history(cursor, crawl_event_id, event_type, fams, ancestor_map):
    """Give one crawl_event's stored tags the same family member as its event.

    History is what the merge vote reads; one spelling per genre keeps the
    vote from splitting bare and variant names. Returns (removed, added)."""
    cursor.execute("SELECT tag FROM crawl_event_tags WHERE crawl_event_id = %s", (crawl_event_id,))
    tags = [_col(r, 'tag', 0) for r in cursor.fetchall()]
    _, diff = resolve(tags, event_type, fams, ancestor_map)
    if diff['removed']:
        cursor.execute("DELETE FROM crawl_event_tags WHERE crawl_event_id = %s AND tag IN (%s)"
                       % ('%s', ','.join(['%s'] * len(diff['removed']))),
                       [crawl_event_id, *diff['removed']])
    for name in diff['added']:
        cursor.execute("INSERT INTO crawl_event_tags (crawl_event_id, tag) VALUES (%s, %s)",
                       (crawl_event_id, name))
    return diff['removed'], diff['added']


def gate_event_tags(cursor, event_id, tags, ancestor_map, root_tags, fams=None, crawl_event_id=None):
    """Resolve medium variants in tags about to be written for a stored event.

    Costs no query unless `tags` holds a family member. With crawl_event_id,
    that source's history rows are rewritten to the same member."""
    fams = families() if fams is None else fams
    member_keys = _family_keys(fams)
    tags = list(tags)
    current = []
    if crawl_event_id is not None and member_keys:
        cursor.execute("SELECT tag FROM crawl_event_tags WHERE crawl_event_id = %s", (crawl_event_id,))
        current = [_col(r, 'tag', 0) for r in cursor.fetchall()]
    if not any(_key(t) in member_keys for t in tags + current if t):
        return tags
    event_type, blocked = _event_type_and_blocks(cursor, event_id)
    if event_type is not None:
        # A genre the current source names survives the vote, as a curated tag
        # in the current source does: a bare spelling (no medium co-tag at
        # extraction) must not let the vote drop the event's resolved variant.
        held = {member_keys[_key(t)] for t in tags if t and _key(t) in member_keys}
        tags += sorted({member_keys[_key(t)] for t in current if _key(t) in member_keys} - held)
    kept, diff = resolve(tags, event_type, fams, ancestor_map, root_tags, blocked)
    if crawl_event_id is not None and event_type is not None:
        rewrite_history(cursor, crawl_event_id, event_type, fams, ancestor_map)
    if diff['removed'] or diff['added']:
        print(f"    MEDIUM-VARIANT event {event_id} ({event_type}): "
              f"-{', -'.join(diff['removed']) or '0'} +{', +'.join(diff['added']) or '0'}")
    return kept


def sweep(cursor, ancestor_map, root_tags, fams=None, apply=True):
    """Resolve every live typed event carrying a family member; a changed event's
    sources get the same name in their history rows.

    A resolved event whose own curated child still implies the bare base it
    dropped (`child_conflicts`) gets that base blocked, so the facet audit does
    not re-add it (Counter key `blocks_added`).

    Returns [(event_id, name, event_type, removed, added)] for changed events
    plus a Counter of history rows. Writes only with apply=True; the caller
    commits (and holds the write lock)."""
    import db
    fams = families() if fams is None else fams
    names = sorted(set(fams) | {v for vs in fams.values() for v in vs.values()})
    if not names:
        return [], Counter()
    cursor.execute("SELECT id FROM tags WHERE scope = 'event' AND name IN (%s)"
                   % ','.join(['%s'] * len(names)), names)
    ids = [_col(r, 'id', 0) for r in cursor.fetchall()]
    if not ids:
        return [], Counter()
    cursor.execute("SELECT DISTINCT e.id, e.name, e.event_type FROM events e "
                   "JOIN event_tags et ON et.event_id = e.id "
                   "WHERE e.archived = 0 AND e.event_type IS NOT NULL AND et.tag_id IN (%s) "
                   "ORDER BY e.id" % ','.join(['%s'] * len(ids)), ids)
    events = [(_col(r, 'id', 0), _col(r, 'name', 1), _col(r, 'event_type', 2)) for r in cursor.fetchall()]
    changes, history = [], Counter()
    for event_id, name, event_type in events:
        cursor.execute("SELECT t.name FROM event_tags et JOIN tags t ON t.id = et.tag_id "
                       "WHERE et.event_id = %s", (event_id,))
        held = [_col(r, 'name', 0) for r in cursor.fetchall()]
        _, blocked = _event_type_and_blocks(cursor, event_id)
        kept, diff = resolve(held, event_type, fams, ancestor_map, root_tags, blocked)
        for base in child_conflicts(kept, fams, ancestor_map, blocked):
            history['blocks_added'] += 1
            print(f"    MEDIUM-VARIANT event {event_id} ({event_type}): block {base} "
                  f"(implied by a child it keeps)")
            if apply:
                cursor.execute("INSERT IGNORE INTO event_tag_blocks (event_id, tag_id, reason) "
                               "SELECT %s, id, %s FROM tags WHERE scope = 'event' AND name = %s",
                               (event_id, CHILD_CONFLICT_REASON, base))
        if not (diff['removed'] or diff['added']):
            continue
        changes.append((event_id, name, event_type, diff['removed'], diff['added']))
        if apply:
            db.upsert_event_tags(cursor, event_id, kept, replace=True)
        cursor.execute("SELECT crawl_event_id FROM event_sources WHERE event_id = %s", (event_id,))
        sources = [_col(r, 'crawl_event_id', 0) for r in cursor.fetchall()]
        for ce_id in sources:
            if apply:
                removed, added = rewrite_history(cursor, ce_id, event_type, fams, ancestor_map)
            else:
                cursor.execute("SELECT tag FROM crawl_event_tags WHERE crawl_event_id = %s", (ce_id,))
                _, d = resolve([_col(r, 'tag', 0) for r in cursor.fetchall()], event_type, fams, ancestor_map)
                removed, added = d['removed'], d['added']
            history['rows_removed'] += len(removed)
            history['rows_added'] += len(added)
    return changes, history


def main(argv=None):
    import argparse
    import db
    from dblock import write_lock

    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--apply', action='store_true', help='write the changes (default: preview only)')
    args = parser.parse_args(argv)
    conn = db.create_connection()
    cursor = conn.cursor()
    try:
        ancestor_map, root_tags = db.build_tag_ancestor_map(cursor)
        if args.apply:
            with write_lock(conn, label='medium_variants sweep'):
                changes, history = sweep(cursor, ancestor_map, root_tags)
                conn.commit()
        else:
            changes, history = sweep(cursor, ancestor_map, root_tags, apply=False)
            conn.rollback()
    finally:
        cursor.close()
        conn.close()
    for event_id, name, event_type, removed, added in changes:
        print(f"  {event_id}  {(name or '')[:55]:55}  {event_type or '-':13} "
              f"-{', -'.join(removed) or '0'}  +{', +'.join(added) or '0'}")
    verb = 'Changed' if args.apply else 'Would change'
    print(f"{verb} {len(changes)} event(s); history rows -{history['rows_removed']} +{history['rows_added']}; "
          f"child-conflict blocks +{history['blocks_added']}.")
    return 0


if __name__ == '__main__':
    sys.exit(main())
