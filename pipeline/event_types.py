"""
Canonical event-type taxonomy — single source of truth for the labels.

The *prose* taxonomy (definitions + decision rules) lives in
`.claude/commands/classify-event-types.md`. This module is the machine-readable
counterpart: the exact set of valid storage strings, their grouping into the
eleven categories people browse by, and helpers for validation. Anything that reads or
writes `events.event_type` (classifier, pipeline integration, exporter,
audit/QA tooling) should import from here rather than hard-coding strings, so
the taxonomy can never silently drift between consumers.

When adding a type: add it to EVENT_TYPES_BY_CATEGORY here AND document it (with
its decision rules and boundaries vs. neighbouring types) in the command doc.
Keep the two in sync.
"""

# The groups of the site's event filter, in the order of its menu. User ruling
# 2026-12-29 (decisions.md "Event categories"): each has one plain name a visitor
# would look under, true of everything in it. A group that seems to need an
# "A & B" name is two groups. Each has its own color, by the same name
# (src/js/core/formatColors.js and --paper-* in src/css/variables.css).
#
# A type says what the attendee does, orthogonal to the content, venue and
# neighborhood tags. Moving a type to another group changes nothing that is stored.
# The order is the one of the menu; the groups with a single type come last (user, 2026-12-29).
EVENT_TYPES_BY_CATEGORY = {
    # You watch a billed showing
    "Shows": [
        "Concert",
        "Theater Show",
        "Comedy Show",
        "Screening",
    ],
    # Somebody teaches or leads you
    "Classes": [
        "Class",
        "Workshop",
        "Fitness",
        "Camp",
    ],
    # You come and take part
    "Activities": [
        "Open Practice",
        "Game",
        # A leader reads aloud to children, usually with songs, rhymes or
        # movement: storytime, toddler time, baby lapsit, bilingual storytime,
        # Drag Story Hour, books-and-babies. An author event is `Reading`; adult
        # storytelling is `Reading` or `Theater Show`.
        "Storytime",
        "Volunteer",
        "Tasting",
        "Outing",
        # No gathering to attend: you participate on your own time across a
        # published window, with the venue supplying the prompt, log or
        # materials (reading challenges, film challenges, decorate-and-return
        # contests, Inktober drop-ins). An entry-by-submission open call with
        # no venue-side participation is NOT this -- it is not an event at all
        # and `processor.is_obvious_non_event` filters it upstream.
        "Self-Paced Challenge",
        "Drop-In Service",
        # A scheduled sitting where the attendee is formally assessed: SAT/PSAT/
        # ACT practice exams, certification/licensing exam sessions. Instruction
        # ABOUT a test ("Citizenship Exam Prep") is a Class, not an Exam.
        "Exam",
        # In-person voting at a designated poll site -- early-voting days and
        # Election Day poll hours. A genuine dated civic occurrence with posted
        # hours; distinct from `Civic Meeting` (no agenda, no convening) and
        # from `Drop-In Service` (a civic transaction, not a service you receive).
        "Voting",
    ],
    # You look around at your own pace
    "Exhibits": [
        "Exhibition",
        "Immersive Experience",
        "Open House",
    ],
    # You go from table to table
    "Markets": [
        "Market",
        "Fair",
        "Pop-Up",
    ],
    # You celebrate in public
    "Festivals": [
        "Festival",
        "Community Celebration",
    ],
    # You go out to be among people
    "Parties": [
        "Party",
        "Club Night",
        "Mixer",
        "Watch Party",
        "Benefit",
    ],
    # You listen to a speaker
    "Talks": [
        "Talk",
        "Reading",
        # Multi-speaker professional/academic convening with a registered,
        # programmed agenda: conference, summit, symposium, convention. Usually
        # half-day or longer. A single lecture or panel stays `Talk`; an
        # exhibitor floor you browse is `Fair`.
        "Conference",
    ],
    # A group convenes
    "Meetings": [
        "Discussion Group",
        "Civic Meeting",
        "Service",
        "Ceremony",
    ],
    # You are shown a place
    "Tours": [
        "Tour",
    ],
    # You watch a game
    "Sports": [
        "Sports",
    ],
}

# The six groups until 2026-12-29. Their names were tags as well, so they are still
# in old links (?tags=Browsable) and in what crawls stored: tag_facets keeps them
# off events. The exporter publishes them as `formats`, which app bundles from
# before that day read; newer ones read `format_groups`.
FORMER_CATEGORIES = {
    "Performance": ["Concert", "Theater Show", "Comedy Show", "Screening", "Sports", "Reading", "Storytime"],
    "Participatory": ["Class", "Workshop", "Tasting", "Camp", "Fitness", "Game", "Open Practice", "Volunteer",
                      "Drop-In Service", "Exam", "Self-Paced Challenge", "Voting"],
    "Browsable": ["Exhibition", "Open House", "Market", "Fair", "Pop-Up", "Immersive Experience"],
    "Social": ["Club Night", "Party", "Mixer", "Benefit", "Watch Party", "Festival", "Community Celebration"],
    "Gathering": ["Talk", "Conference", "Service", "Ceremony", "Civic Meeting", "Discussion Group"],
    "Outing": ["Tour", "Outing"],
}
# "Outing" is a type too, so its group's tag was the plural.
FORMER_CATEGORY_TAGS = frozenset(set(FORMER_CATEGORIES) - {"Outing"} | {"Outings"})

# Genuine event but no taxonomy fit — flag for review. Not a category member.
OTHER = "Other"
# Not an event at all (closures, submissions, marketing) — upstream junk.
UNKNOWN = "UNKNOWN"

# Flat ordered list of the real structural types (no Other/UNKNOWN).
EVENT_TYPES = [t for types in EVENT_TYPES_BY_CATEGORY.values() for t in types]

# Every string that may legally appear in events.event_type.
VALID_EVENT_TYPES = frozenset(EVENT_TYPES) | {OTHER, UNKNOWN}

# Reverse lookup: type label -> category name (Other/UNKNOWN are uncategorized).
CATEGORY_BY_TYPE = {
    t: category
    for category, types in EVENT_TYPES_BY_CATEGORY.items()
    for t in types
}


# --- Tag-system presentation ---------------------------------------------------
# event_type is mirrored into the curated tag hierarchy as a "Format" root family
# (Format -> type) for pipeline compatibility. The public exporter separates
# formats from topic browsing; the selector uses event_type directly. The groups
# are not tags: Sports is a topic, and the other names are search keywords.
# See scripts/sync_format_tags.py.

FORMAT_ROOT_TAG = "Format"
FORMAT_ROOT_EMOJI = "🎫"

# Per-type emoji for the Format leaf tags (curated tags must carry an emoji).
TYPE_EMOJI = {
    "Concert": "🎤", "Theater Show": "🎭", "Comedy Show": "😂", "Screening": "🎬",
    "Sports": "🏟️", "Reading": "📖", "Storytime": "🧸",
    "Class": "🎓", "Workshop": "🛠️", "Tasting": "🍷", "Camp": "🏕️", "Fitness": "🏋️", "Game": "🎲",
    "Open Practice": "🔄", "Volunteer": "🤝", "Drop-In Service": "🩺", "Exam": "📝",
    "Self-Paced Challenge": "🎯", "Voting": "🗳️",
    "Exhibition": "🖼️", "Open House": "🚪", "Market": "🛍️", "Fair": "🪧",
    "Pop-Up": "✨", "Immersive Experience": "🌌",
    "Club Night": "🪩", "Party": "🎉", "Mixer": "🫂", "Benefit": "🎗️", "Watch Party": "📺",
    "Festival": "🎡", "Community Celebration": "🎊",
    "Talk": "🗣️", "Conference": "🪪", "Service": "🙏", "Ceremony": "🎖️", "Civic Meeting": "🏛️",
    "Discussion Group": "💬",
    "Tour": "🧭", "Outing": "🥾",
}

# What people read for a type whose stored name misleads on its own ("Service" is
# worship, "Drop-In Service" is help you receive). Only the shown name changes:
# events.event_type, links, saved filters and the exports keep the stored label.
# The exporter publishes this as `format_labels` in tag_hierarchy.json.
TYPE_LABELS = {
    "Open Practice": "Drop-In Activity",
    "Service": "Worship Service",
    "Drop-In Service": "Walk-In Help",
}


def is_valid_event_type(value):
    """True if value is a storable event_type string (incl. Other/UNKNOWN)."""
    return value in VALID_EVENT_TYPES


def category_for(event_type):
    """Return the group a type is browsed in, or None for Other/UNKNOWN."""
    return CATEGORY_BY_TYPE.get(event_type)

# Existing topic identities that also name an event format. Sports is a topic
# root, so it cannot be detected just by looking for non-Format parents.
# tag_facets splits them: Concert/Sports/Conference/Storytime chips keep format-only
# members (union), the other six are content-only topic chips (BL23). Conference was
# an Education topic tag before it became a type (2026-10-22), Storytime a Family one
# (2026-12-25).
FORMAT_TOPIC_NAMES = frozenset({
    'Concert', 'Sports', 'Conference', 'Storytime', 'Reading', 'Workshop', 'Fitness',
    'Volunteer', 'Party', 'Festival',
})


def separate_format_topics(tags):
    """Return the topic browse graph and format-only names, leaving DB IDs intact."""
    format_only = {FORMAT_ROOT_TAG} | FORMER_CATEGORY_TAGS | (set(EVENT_TYPES) - FORMAT_TOPIC_NAMES)
    topics = [{**tag, 'parents': [p for p in tag.get('parents', []) if p not in format_only]}
              for tag in tags if tag['name'] not in format_only]
    return topics, format_only
