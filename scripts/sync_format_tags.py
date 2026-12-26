#!/usr/bin/env python3
"""
Mirror events.event_type into the curated tag hierarchy as a "Format" root family
so event types filter/search exactly like any other tag.

Two phases (run both by default):

  --build   Ensure the tag nodes + hierarchy edges exist:
              Format (root)
                └─ Performance / Participatory / Browsable / Social / Gathering / Excursions
                     └─ the 40 event-type leaves
            Promotes keyword tags to curated (type='tag'), fills missing emojis,
            and wires edges. Idempotent.

  --sync    Rebuild event_tags membership for the Format family from event_type
            (authoritative). For every active event, its event_type leaf +
            category + Format root are (re)applied; stale Format-axis rows are
            cleared first so reclassifications are reflected. A Concert, Comedy
            Show, Theater Show, Screening or Reading without any topic then takes
            the one its type names (db.sync_type_topics).

Authoritative vs shared: 30 of the 40 leaves are Format-only nodes — their
membership becomes EXACTLY event_type. The other 10 (Concert, Sports, Conference,
Storytime, Reading, Workshop, Fitness, Volunteer, Party, Festival) also exist as
content-genre nodes with their own subtrees, so they are multi-parented (kept
under their genre root AND added under Format) and their content-applied instances
are preserved (additive, not wiped) to avoid orphaning the genre subtrees. Only
Concert, Sports, Conference and Storytime are added from event_type (union); the
other six topic chips are content-only (BL23), so sync adds just their category +
Format root.

The canonical taxonomy + emojis + category names live in pipeline/event_types.py.
"""
import argparse
import sys

sys.path.insert(0, "pipeline")
from db import create_connection, sync_type_topics  # noqa: E402
import event_types as et  # noqa: E402
from tag_facets import format_membership  # noqa: E402

# Leaves that double as established content-genre nodes (they have content
# subtrees). Multi-parented and additive — never wiped — so the genre subtrees
# and the ancestor invariant stay intact.
GENRE_HOMONYMS = et.FORMAT_TOPIC_NAMES


def _tag_id(cur, name):
    cur.execute("SELECT id FROM tags WHERE name=%s AND scope='event'", (name,))
    r = cur.fetchone()
    return r[0] if r else None


def _ensure_tag(cur, name, emoji):
    """Ensure a curated tag exists. Promote keyword->tag; fill emoji only if empty
    (never overwrite an existing curated emoji). Returns tag id."""
    cur.execute("SELECT id, type, emoji FROM tags WHERE name=%s AND scope='event'", (name,))
    r = cur.fetchone()
    if r:
        tid, typ, em = r
        if typ != "tag" or not (em or "").strip():
            cur.execute(
                "UPDATE tags SET type='tag', emoji=COALESCE(NULLIF(emoji,''),%s) WHERE id=%s",
                (emoji, tid),
            )
        return tid
    cur.execute("INSERT INTO tags (name, type, emoji) VALUES (%s,'tag',%s)", (name, emoji))
    return cur.lastrowid


def _ensure_edge(cur, parent_id, child_id):
    cur.execute(
        "SELECT 1 FROM tag_hierarchy WHERE parent_tag_id=%s AND child_tag_id=%s",
        (parent_id, child_id),
    )
    if not cur.fetchone():
        cur.execute(
            "INSERT INTO tag_hierarchy (parent_tag_id, child_tag_id) VALUES (%s,%s)",
            (parent_id, child_id),
        )


def build_family(cur, conn):
    root = _ensure_tag(cur, et.FORMAT_ROOT_TAG, et.FORMAT_ROOT_EMOJI)
    cat_id = {}
    for cat, (tag_name, emoji) in et.CATEGORY_TAG.items():
        cid = _ensure_tag(cur, tag_name, emoji)
        _ensure_edge(cur, root, cid)
        cat_id[cat] = cid

    moved, multiparented, created = [], [], []
    for cat, types in et.EVENT_TYPES_BY_CATEGORY.items():
        cid = cat_id[cat]
        for t in types:
            existed = _tag_id(cur, t) is not None
            tid = _ensure_tag(cur, t, et.TYPE_EMOJI[t])
            _ensure_edge(cur, cid, tid)
            if t in GENRE_HOMONYMS:
                multiparented.append(t)  # keep genre parent(s) too
            else:
                # Move fully into Format: drop any non-Format parent edges.
                cur.execute(
                    "DELETE FROM tag_hierarchy WHERE child_tag_id=%s AND parent_tag_id<>%s",
                    (tid, cid),
                )
                (moved if existed else created).append(t)
    from db import get_tag_hierarchy_for_export
    from tag_hierarchy_policy import validate_hierarchy
    try:
        validate_hierarchy(get_tag_hierarchy_for_export(cur))
    except Exception:
        conn.rollback()
        raise
    conn.commit()
    print(f"  build: root+{len(cat_id)} categories ensured")
    print(f"  moved into Format (sole parent): {len(moved)} -> {sorted(moved)}")
    print(f"  multi-parented genre homonyms:   {len(multiparented)} -> {sorted(multiparented)}")
    print(f"  newly created leaves:            {len(created)} -> {sorted(created)}")


def sync_event_tags(cur, conn, event_ids=None, commit=True):
    # Targeted reviewed repairs can share one atomic transaction without
    # rebuilding unrelated events or committing the caller's partial work.
    if event_ids is not None:
        event_ids = sorted(set(event_ids))
        if not event_ids:
            return
    root = _tag_id(cur, et.FORMAT_ROOT_TAG)
    cat_id = {cat: _tag_id(cur, tn) for cat, (tn, _) in et.CATEGORY_TAG.items()}
    leaf_id = {t: _tag_id(cur, t) for t in et.EVENT_TYPES}
    type_cat = {t: et.category_for(t) for t in et.EVENT_TYPES}

    missing = [t for t, i in leaf_id.items() if i is None]
    if missing:
        sys.exit(f"ERROR: Format leaf tags missing (run --build first): {missing}")

    # 1) Wipe Format-axis-exclusive rows so reclassifications/category moves are
    #    reflected. Clean leaves + categories + root are wiped; genre-homonym
    #    leaves are left alone (their content membership is preserved).
    clean_leaf_ids = [leaf_id[t] for t in et.EVENT_TYPES if t not in GENRE_HOMONYMS]
    wipe_ids = clean_leaf_ids + list(cat_id.values()) + [root]
    fmt = ",".join(["%s"] * len(wipe_ids))
    scope_sql = (" AND event_id IN (" + ",".join(["%s"] * len(event_ids)) + ")"
                 if event_ids is not None else "")
    cur.execute(f"DELETE FROM event_tags WHERE tag_id IN ({fmt})" + scope_sql,
                wipe_ids + (event_ids or []))
    wiped = cur.rowcount

    # 2) Reapply leaf + category + root from event_type for every active event.
    fmt_t = ",".join(["%s"] * len(et.EVENT_TYPES))
    cur.execute(
        f"SELECT id, event_type FROM events "
        f"WHERE archived=0 AND suppressed=0 AND event_type IN ({fmt_t})" +
        scope_sql.replace('event_id', 'id'),
        list(et.EVENT_TYPES) + (event_ids or []),
    )
    rows = cur.fetchall()
    # Reviewed blocks bind here exactly as in db.upsert_event_tags, which
    # enforces the same per-event membership; otherwise the two writers would
    # undo each other on every merge/sync cycle.
    format_ids = list(dict.fromkeys(wipe_ids + [leaf_id[t] for t in et.EVENT_TYPES]))
    cur.execute(
        "SELECT event_id, tag_id FROM event_tag_blocks WHERE tag_id IN ("
        + ",".join(["%s"] * len(format_ids)) + ")" + scope_sql,
        format_ids + (event_ids or []),
    )
    blocked = set(cur.fetchall())
    ins = []
    implied = {t: [leaf_id[t], cat_id[type_cat[t]], root] if t in format_membership(t)
               else [cat_id[type_cat[t]], root] for t in et.EVENT_TYPES}
    for eid, etype in rows:
        for tid in implied[etype]:
            if (eid, tid) not in blocked:
                ins.append((eid, tid))
    # Insert in chunks. mysql-connector's executemany collapses the whole list
    # into ONE multi-row INSERT statement, so a single call scales with the
    # active-event count and eventually exceeds `max_allowed_packet` — which it
    # did on 2026-08-06 at ~26.5K active events (~79.6K tuples), aborting the
    # sync AFTER the wipe DELETE had run. The DELETE rolled back with the failed
    # transaction so no data was lost, but the sync silently did nothing.
    # Chunking keeps each statement small and bounded regardless of DB size.
    CHUNK = 5000
    for i in range(0, len(ins), CHUNK):
        cur.executemany(
            "INSERT IGNORE INTO event_tags (event_id, tag_id) VALUES (%s,%s)",
            ins[i:i + CHUNK],
        )
    filled, stale_other = sync_type_topics(cur, event_ids)
    if commit:
        conn.commit()
    print(f"  topics from the event type: {len(filled)} event(s) without a topic; "
          f"'Other' dropped beside a topic on {len(stale_other)}")
    print(f"  sync: wiped {wiped} stale Format rows; applied to {len(rows)} active events "
          f"({len(ins)} tag rows inserted in chunks of {CHUNK}, dupes ignored)")


def print_stats(cur):
    print("\n== Format family event counts (active) ==")
    cur.execute(
        """SELECT t.name, COUNT(DISTINCT et.event_id) c
           FROM tags t
           JOIN event_tags et ON et.tag_id=t.id
           JOIN events e ON e.id=et.event_id AND e.archived=0 AND e.suppressed=0
           WHERE t.name=%s OR t.name IN (%s) OR t.name IN (%s)
           GROUP BY t.name ORDER BY c DESC""" % (
            "%s",
            ",".join(["%s"] * len(et.CATEGORY_TAG)),
            ",".join(["%s"] * len(et.EVENT_TYPES)),
        ),
        [et.FORMAT_ROOT_TAG] + [tn for tn, _ in et.CATEGORY_TAG.values()] + list(et.EVENT_TYPES),
    )
    for name, c in cur.fetchall():
        print(f"  {c:>5}  {name}")


def main():
    ap = argparse.ArgumentParser(description="Mirror event_type into the Format tag family")
    ap.add_argument("--build", action="store_true", help="ensure tag nodes + edges only")
    ap.add_argument("--sync", action="store_true", help="rebuild event_tags membership only")
    ap.add_argument("--stats", action="store_true", help="print resulting counts")
    args = ap.parse_args()
    run_all = not (args.build or args.sync)

    conn = create_connection()
    from dblock import write_lock
    try:
        with write_lock(conn, timeout=45, label='sync_format_tags'):
            try:
                cur = conn.cursor()
                if run_all or args.build:
                    print("Building Format tag family...")
                    build_family(cur, conn)
                if run_all or args.sync:
                    print("Syncing event_tags from event_type...")
                    sync_event_tags(cur, conn)
                if args.stats or run_all:
                    print_stats(cur)
            except Exception:
                conn.rollback()
                raise
    finally:
        conn.close()



if __name__ == "__main__":
    main()
