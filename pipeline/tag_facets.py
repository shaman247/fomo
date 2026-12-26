"""Facet semantics for event tags: topic ancestry versus authoritative Format.

Format membership (the Format root, its six categories and the 30 exclusive
type leaves) comes only from `events.event_type`. Topic ancestry and keyword
inference never reach those nodes. The ten shared names in
`event_types.FORMAT_TOPIC_NAMES` are also topics. Concert, Sports, Conference and
Storytime keep the union (BL23): `event_type` adds the leaf, and a leaf added only
because of `event_type` derives no topic parents. The other six are content-only topic
chips: `event_type` never adds them, so their members (and parents) come from
source evidence alone (a kids' craft Workshop is not thereby Education).
An event without any topic takes the one its type names (`TYPE_TOPIC`, 2026-12-26).
See .claude/notes/backlog-bl15-tags-20261007.md.
"""
from collections import defaultdict
import re

import event_types as et

FORMAT_ROOT = et.FORMAT_ROOT_TAG
FORMAT_CATEGORIES = frozenset(name for name, _ in et.CATEGORY_TAG.values())
SHARED_LEAVES = et.FORMAT_TOPIC_NAMES
# Shared names whose topic chip keeps format-only members (same concept).
UNION_LEAVES = frozenset({'Concert', 'Sports', 'Conference', 'Storytime'})
# Shared names whose topic chip is content-only (BL23 decision 2).
CONTENT_ONLY_LEAVES = SHARED_LEAVES - UNION_LEAVES
FORMAT_EXCLUSIVE = frozenset({FORMAT_ROOT} | FORMAT_CATEGORIES
                             | (set(et.EVENT_TYPES) - SHARED_LEAVES))
# Names that may belong to the Format family at all (exclusive + shared leaves).
FORMAT_FAMILY = FORMAT_EXCLUSIVE | SHARED_LEAVES

# Top-level facets that say who may come, what it costs, when or how: an event
# holding only these has no topic yet.
NON_TOPIC_ROOTS = frozenset({'Accessibility', 'Age', 'Free', 'Occasion', 'Virtual'})
OTHER_TAG = 'Other'
# The topic a type states by itself (user-approved 2026-12-26). It is a fallback
# for an event without any topic, not a second source of topics: a Theater Show
# tagged Dance (a ballet) or a Concert tagged Film keeps what its source said.
TYPE_TOPIC = {'Concert': 'Music', 'Comedy Show': 'Comedy', 'Theater Show': 'Theater',
              'Screening': 'Film', 'Reading': 'Literature', 'Club Night': 'Nightlife',
              'Tasting': 'Food', 'Discussion Group': 'Community', 'Civic Meeting': 'Community',
              'Community Celebration': 'Community'}

# BL23: eligibility/skill tags say who MAY attend (they sit under Age, and
# Beginner Friendly under Education). Family is intent: programming designed
# for children or families, shown by a Family-descendant tag (Kids,
# Storytime, Family Film ...) or by the source naming that audience.
ELIGIBILITY = ('All Ages', 'Young Adults', 'Beginner Friendly', '18+', '21+')
FAMILY_TAG = 'Family'
_FAMILY_AUDIENCE_RE = re.compile(
    r"\b(?:kids?|kiddos?|child(?:ren)?(?:'s)?|famil(?:y|ies)|toddlers?|preschool(?:ers?)?|"
    r"bab(?:y|ies)|infants?|parents?|caregivers?|grown-?ups?|teens?|tweens?|youth|"
    r"storytimes?|ages?\s+\d+)\b", re.IGNORECASE)


def eligibility_only_family(names, family_intent=(), text=''):
    """True when Family stands only beside an eligibility tag.

    The extractor often emits Family next to AllAges/BeginnerFriendly for an
    all-ages show, a skate night or a sewing class (2026-10-21: 23 events).
    Such a Family is dropped unless a Family-intent tag (`family_intent`: the
    event's tags that have Family as an ancestor) or the event's own name or
    description (`text`) names children or families as the audience.
    """
    names = set(names)
    if FAMILY_TAG not in names or not names & set(ELIGIBILITY):
        return False
    if set(family_intent) - set(ELIGIBILITY) - {FAMILY_TAG}:
        return False
    return not _FAMILY_AUDIENCE_RE.search(text or '')


def format_membership(event_type):
    """Exact Format-family names implied by an event_type (empty for Other/None).

    A content-only shared leaf (Workshop, Reading, ...) is not implied: the
    Format selector filters on event_type, and the topic chip needs evidence.
    """
    category = et.category_for(event_type)
    if not category:
        return frozenset()
    leaf = set() if event_type in CONTENT_ONLY_LEAVES else {event_type}
    return frozenset(leaf | {et.CATEGORY_TAG[category][0], FORMAT_ROOT})


def topic_edges(edges):
    """Drop parent->child edges that touch a Format-exclusive node."""
    return [(p, c) for p, c in edges if p not in FORMAT_EXCLUSIVE and c not in FORMAT_EXCLUSIVE]


def parent_map(edges):
    parents = defaultdict(set)
    for parent, child in edges:
        parents[child].add(parent)
    return parents


def ancestors(name, parents):
    found, queue = set(), list(parents.get(name, ()))
    while queue:
        parent = queue.pop()
        if parent not in found:
            found.add(parent)
            queue.extend(parents.get(parent, ()))
    return found


def topic_closure(names, parents, event_type=None):
    """Names plus topic ancestors; a format-implied union leaf adds no parents.

    A content-only leaf is never format-implied, so it always derives parents.
    """
    result = set(names)
    for name in names:
        if name in UNION_LEAVES and name == event_type:
            continue
        result |= ancestors(name, parents)
    return result


def type_topic(names, event_type, topics, blocked=()):
    """The topic `event_type` supplies to an event that holds none, else None.

    `topics` are the topic roots (db.topic_roots: no facets, no Format).
    """
    topic = TYPE_TOPIC.get(event_type)
    if topic is None or topic not in topics or topic in blocked or set(names) & set(topics):
        return None
    return topic


def derive_event_tags(direct, event_type, parents, roots, blocked=()):
    """Idempotent membership: topic closure + authoritative Format − blocks.

    `parents` must already exclude Format-exclusive edges (see topic_edges).
    Without a topic the event takes its type's one (type_topic), else the
    keyword `Other`, matching process_tags and the writer. Blocks are binding,
    as in db.upsert_event_tags.
    """
    names = {n for n in direct if n not in FORMAT_EXCLUSIVE}
    names = topic_closure(names, parents, event_type) | format_membership(event_type)
    topics = set(roots) - NON_TOPIC_ROOTS
    topic = type_topic(names, event_type, topics, blocked)
    if topic:
        names.add(topic)
    if names & topics:
        names.discard(OTHER_TAG)
    elif not names & set(roots):
        names.add(OTHER_TAG)
    return names - set(blocked)


def missing_topic_ancestors(names, event_type, parents, blocked=()):
    """Topic ancestors that closure requires but the membership lacks."""
    names = set(names)
    return topic_closure(names - FORMAT_EXCLUSIVE, parents, event_type) - names - set(blocked)


def format_drift(names, event_type, blocked=()):
    """(extra, missing) Format-exclusive names relative to event_type."""
    want = format_membership(event_type) - set(blocked)
    have = set(names) & FORMAT_EXCLUSIVE
    return have - want, {n for n in want - set(names) if n in FORMAT_FAMILY}


def shadowing_aliases(aliases, curated):
    """Alias rows whose key names a *different* curated tag.

    `aliases`: iterable of (alias, target); `curated`: curated event tag names.
    Returns (alias, target, shadowed, rewrites_topic_into_format) tuples.
    """
    from tag_canonicalization import normalize_tag_key
    bykey = {normalize_tag_key(n): n for n in curated}
    found = []
    for alias, target in aliases:
        shadowed = bykey.get(normalize_tag_key(alias))
        if shadowed and shadowed != target:
            found.append((alias, target, shadowed,
                          shadowed not in FORMAT_EXCLUSIVE and target in FORMAT_EXCLUSIVE))
    return sorted(found)
