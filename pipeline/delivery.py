"""Delivery labels are source evidence, independent of physical organizer pins."""
import re

# Delivery-method detection from the raw source `location` string (stored as
# `events.location_name`). Per `.claude/rules/tag-system.md` §Virtual, virtual
# events are still pinned to their organizer's venue, so `location_name` — not
# `locations.name` — is the only reliable signal, and the `Virtual` tag is what
# lets users filter them. Ordered: first match wins for the leaf; the `Virtual`
# root is always added on top of it.
# Patterns are regexes matched against the lowercased location string.
VIRTUAL_LOCATION_PATTERNS = [
    (r'\bzoom\b(?!\s*room)', 'Zoom'),          # "Zoom", "Via Zoom Platform"; not the "Zoom Room" gyms
    (r'\bwebinars?\b', 'Webinar'),
    (r'live\s*stream|livestream|streaming', 'Live Stream'),
    (r'\bvirtual\s+tour\b', 'Virtual Tour'),
    (r'\bonline\b|microsoft\s+teams|\bms\s+teams\b|google\s+meet|\bwebex\b|google\s+hangouts?',
     'Online'),
    (r'\bvirtual\b|\bremote(?:ly)?\b', None),  # root only — no platform named
]


def virtual_tags_for_location(location_str):
    """Returns the Virtual-family tags implied by a raw source location string.

    Returns [] when the string names no online delivery, else ['Virtual'] plus
    at most one platform/format leaf. Hybrids ("Online & In-Person") are
    intentionally included: they *are* attendable online, and the `Virtual` tag
    is a delivery filter, not an exclusivity claim.
    """
    loc = (location_str or '').lower()
    if not loc:
        return []
    for pattern, leaf in VIRTUAL_LOCATION_PATTERNS:
        if re.search(pattern, loc):
            return ['Virtual', leaf] if leaf else ['Virtual']
    return []


# Words that say an event is attended online, and words that say it is (also) attended in person.
_ONLINE_RE = re.compile(r'\b(?:online|virtual(?:ly)?|webinars?|zoom)\b', re.IGNORECASE)
_IN_PERSON_RE = re.compile(
    r'\bhybrid\b|\bblended\b|\bin[\s-]*person\b|\bon[\s-]?site\b|\bsimulcast|\blive[\s-]?stream|\bstream(?:s|ed|ing)?\b'
    r'|\b(?:also|and|or|&|\+|/)\s*(?:(?:on|via|by|over|live|held|offered|available)\s+)*(?:online|virtual(?:ly)?|zoom)\b'
    r'|\b(?:online|virtual(?:ly)?|zoom)\s*(?:and|or|&|\+)\s*(?:at|in|on)\b', re.IGNORECASE)
_NOT_IN_PERSON_RE = re.compile(r'\b(?:not|no|than)\s+(?:held\s+|offered\s+)?in[\s-]*person\b', re.IGNORECASE)


def is_online_only(name, labels, description):
    """True when the listing says it is online and nothing in it hints at a place to go to.

    For events that carry the Virtual tag, which also covers hybrid ones and those with a
    livestream. Unclear ones are False: a page then keeps the address. `labels` are the
    source's location and room. Read 2026-12-26 on 1,330 tagged events: of 160 it called
    online only, one was hybrid and one unclear.
    """
    text = _NOT_IN_PERSON_RE.sub(' ', ' \n '.join([name or '', description or '', *(label or '' for label in labels)]))
    if _IN_PERSON_RE.search(re.sub(r'(?i)\bvirtual\s*/\s*online\b', 'online', text)):
        return False
    return any(virtual_tags_for_location(label) for label in labels) or bool(_ONLINE_RE.search(f"{name or ''} \n {description or ''}"))


def canonical_location_label(source_label, venue_label):
    """Keep explicit online/hybrid attendance text on a new mapped event."""
    return source_label if virtual_tags_for_location(source_label) else venue_label or source_label
