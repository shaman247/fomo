"""Keep date-specific room and eligibility evidence when grouping a series."""
import json
import re
from datetime import date

# Words whose presence flips meaning ("Adults only" vs "All ages", "No
# registration" vs "Registration required"); texts must agree on them to fold.
_POLARITY_WORDS = frozenset(('no', 'not', 'only', 'free', 'cancelled', 'canceled',
                             'postponed', 'rescheduled', 'sold', 'waitlist'))
_TRUNCATION_MARK = re.compile(r'\s*(?:…|\.\.\.)\s*$')


def _placeholder_description(description):
    normalized = ' '.join((description or '').split()).casefold()
    return normalized in ('', 'no description available.')


# Typographic variants an extraction swaps freely ("ages 6–12" / "6-12").
_TYPOGRAPHY = str.maketrans({'‐': '-', '‑': '-', '–': '-', '—': '-', '’': "'",
                             '‘': "'", '“': '"', '”': '"'})


def _words(text):
    return re.findall(r'\w+', text.casefold())


def _specifics(text):
    """Numbers and mid-sentence capitalized words: names, prices, ages, dates."""
    text = text.translate(_TYPOGRAPHY)
    found = set()
    for sentence in re.split(r'(?<=[.!?;:])\s+|\n+', text):
        for i, word in enumerate(re.findall(r"[\w$][\w'’$.-]*", sentence)):
            word = word.rstrip('.')
            if any(ch.isdigit() for ch in word) or (i and word[:1].isupper()):
                found.add(word.casefold())
    return found


def _truncated_prefix(short, full):
    """`short` is a listing teaser cut from `full` (mid-word or with an ellipsis)."""
    if not _cut_off(short):
        return False
    head, body = _words(_TRUNCATION_MARK.sub('', short)), _words(full)
    if len(head) >= len(body) or not head:
        return False
    # The last word may be cut mid-word ("exerc" of "exercises").
    return head[:-1] == body[:len(head) - 1] and body[len(head) - 1].startswith(head[-1])


def _same_text(a, b):
    """Two extractions of one listing: a paraphrase or a truncated teaser.

    Rewording is fine; a difference in names, numbers or polarity words (one
    night's lineup, a second session's fee, an age band) is session evidence.
    """
    if _truncated_prefix(a, b) or _truncated_prefix(b, a):
        return True
    return (_specifics(a) == _specifics(b)
            and _POLARITY_WORDS & set(_words(a)) == _POLARITY_WORDS & set(_words(b)))


def _display_variants(details):
    """Fold variants that say the same thing so the description shows only real
    per-session differences; `session_details` itself keeps every variant."""
    substantive = [v for v in details if not _placeholder_description(v['description'])]
    rooms = {v['sublocation'] for v in substantive}
    folded = []
    for variant in details:
        stub = _placeholder_description(variant['description'])
        # A stub only says where its sessions were; keep that when no text does.
        if stub and (not variant['sublocation'] or variant['sublocation'] in rooms):
            continue
        home = next((f for f in folded if f['sublocation'] == variant['sublocation']
                     and _placeholder_description(f['description']) == stub
                     and (stub or _same_text(f['description'], variant['description']))),
                    None)
        if home is None:
            folded.append({**variant, 'sessions': list(variant['sessions'])})
            continue
        home['sessions'] += [s for s in variant['sessions'] if s not in home['sessions']]
        if _better_text(variant['description'], home['description']):
            home['description'] = variant['description']
    if not substantive and len(folded) < 2:
        # All stubs, at most one named room: one placeholder the detail crawl can fill.
        stub = max(details, key=lambda v: len(v['description']))
        return [{**(folded[0] if folded else stub), 'description': stub['description']}]
    return folded


def _cut_off(text):
    return not re.search(r'[.!?)"”]\s*$', text) or bool(_TRUNCATION_MARK.search(text))


def _better_text(new, old):
    """Longer wins, except that a complete text beats one cut off mid-sentence."""
    if _cut_off(new) != _cut_off(old):
        return _cut_off(old)
    return len(new) > len(old)


def _description_session_key(row):
    """Require the same identified, timed session before discarding a stub."""
    fields = tuple((row.get(k) or '').strip() for k in
                   ('url', 'start_date', 'start_time', 'end_date', 'end_time',
                    'sublocation', 'location'))
    if not all(fields[:3]):
        return None
    return fields + (row.get('location_id'),)


def preserve_session_details(event, rows):
    substantive_sessions = {
        key for row in rows
        if not _placeholder_description(row.get('description'))
        if (key := _description_session_key(row)) is not None
    }
    description_rows = [
        row for row in rows
        if not (_placeholder_description(row.get('description'))
                and _description_session_key(row) in substantive_sessions)
    ]
    variants = {}
    for row in description_rows:
        description = (row.get('description') or '').strip()
        room = (row.get('sublocation') or '').strip()
        key = (description, room)
        variant = variants.setdefault(key, {'description': description, 'sublocation': room,
                                             'sessions': []})
        session = {k: row.get(k) or '' for k in
                   ('start_date', 'start_time', 'end_date', 'end_time', 'url')}
        if session not in variant['sessions']:
            variant['sessions'].append(session)
    if len(variants) < 2:
        if variants and len(description_rows) < len(rows):
            # The first row may have seeded the group's placeholder text.
            event['description'] = next(iter(variants.values()))['description']
        return
    details = list(variants.values())
    event['session_details'] = details
    render_session_details(event, details)


def shared_session_tags(rows):
    """Tags most of a fused group's sessions carry; None when there is nothing to decide.

    A group is seeded from its first row, so a series fused from sessions
    with different content wore the first session's tags under another
    session's description: "20s & 30s Book Club" carried Halloween and Horror
    (October's The Amityville Horror) beside November's text, and "Coffee and
    Conversations" Halloween and Folklore beside "Gratitude" (2026-11-18). A
    tag stays when more than half of the sessions carry it, so two sessions
    keep what both share. Ancestors need no special case: every row already
    lists its own, and one only the minority session has is dropped with it.
    Returns None for a group whose sessions agree, or share nothing (the
    first row's tags then stand, as before).
    """
    sessions = {}
    for row in rows:
        tags = row.get('tags')
        if not isinstance(tags, list):
            continue
        slot = tuple(row.get(k) or '' for k in
                     ('start_date', 'start_time', 'end_date', 'end_time'))
        sessions.setdefault(slot, {}).update(dict.fromkeys(t for t in tags if t))
    if len(sessions) < 2:
        return None
    carried = [set(tags) for tags in sessions.values()]
    if all(tags == carried[0] for tags in carried):
        return None
    order = list(dict.fromkeys(t for tags in sessions.values() for t in tags))
    shared = [t for t in order if 2 * sum(t in tags for tags in carried) > len(carried)]
    return shared or None


def shared_session_emoji(event, rows):
    """The emoji of the sessions whose text became the description, else None.

    Same seeding problem as the tags: a pumpkin from the first session over a
    description taken from another.
    """
    chosen = (event.get('description') or '').strip()
    emoji = [row['emoji'] for row in rows
             if row.get('emoji') and (row.get('description') or '').strip() == chosen]
    return max(emoji, key=emoji.count) if emoji else None


# Shown when sessions name more distinct rooms than fit in one label.
MANY_ROOMS = 'Varies by session'
_MAX_LISTED_ROOMS = 3
# events.sublocation / crawl_events.sublocation are VARCHAR(255). A joined room
# label longer than that (three long room lists, e.g. Pace's SBCC listing on
# 2026-11-25) aborted the whole merge tail with MySQL error 1406.
SUBLOCATION_MAX_CHARS = 255


def _fit_room_label(label):
    """A joined room label that would overflow the column reads MANY_ROOMS."""
    if label and len(label) > SUBLOCATION_MAX_CHARS:
        return MANY_ROOMS
    return label


def _variant_rank(variant, today):
    """Sort key: the text most sessions share, then the next upcoming session.

    An undated variant is the series overview and leads. A tie in session
    count goes to the variant whose next date comes first (the one a visitor
    is about to attend), then to the better text.
    """
    dates = sorted(s['start_date'] for s in variant['sessions'] if s['start_date'])
    upcoming = [d for d in dates if d >= today]
    first = (upcoming or dates or [''])[0]
    return (bool(dates), -len(variant['sessions']), not upcoming, first,
            _cut_off(variant['description']), -len(variant['description']))


def render_session_details(event, details, today=None):
    """Set the event's description (and mixed-room sublocation) from its variants.

    Dates and times live in the occurrences, never in the description: when
    sessions carry different text, the description is the one text that best
    stands for the series (`_variant_rank`). Every variant stays in
    `session_details` for routing and provenance.
    """
    shown = _display_variants(details)
    today = today or date.today().isoformat()
    substantive = [v for v in shown if not _placeholder_description(v['description'])]
    event['description'] = min(substantive or shown,
                                key=lambda v: _variant_rank(v, today))['description']
    rooms = []
    for variant in sorted(shown, key=lambda v: -len(v['sessions'])):
        if variant['sublocation'] and variant['sublocation'] not in rooms:
            rooms.append(variant['sublocation'])
    if len(rooms) > 1:
        event['sublocation'] = _fit_room_label(
            ' / '.join(rooms) if len(rooms) <= _MAX_LISTED_ROOMS else MANY_ROOMS)


def refresh_source_session_details(cursor, event_id, crawl_event_id, raw_data):
    """Refresh grouped details only when the canonical text has source provenance.

    A manual description or another publisher's text is not overwritten. The
    stored raw marker is produced by the processor, not the extraction schema.
    """
    try:
        data = json.loads(raw_data) if isinstance(raw_data, str) else raw_data
    except (TypeError, ValueError):
        return False
    if not isinstance(data, dict) or not isinstance(data.get('session_details'), list):
        return False
    if len(data['session_details']) < 2 or not data.get('description'):
        return False
    cursor.execute('''SELECT e.description FROM events e WHERE e.id=%s AND (
        e.description IS NULL OR e.description='' OR e.description='No description available.'
        OR EXISTS (SELECT 1 FROM event_sources es
          JOIN crawl_events prior ON prior.id=es.crawl_event_id
          JOIN crawl_results pr ON pr.id=prior.crawl_result_id
          JOIN crawl_events incoming ON incoming.id=%s
          JOIN crawl_results ir ON ir.id=incoming.crawl_result_id
          WHERE es.event_id=e.id AND pr.website_id=ir.website_id
            AND prior.description=e.description))''', (event_id, crawl_event_id))
    if cursor.fetchone() is None:
        return False
    cursor.execute('UPDATE events SET description=%s,sublocation=%s WHERE id=%s',
                   (data['description'], _fit_room_label(data.get('sublocation')) or None,
                    event_id))
    return True


# ── Editions (2026-11-11 user ruling) ──────────────────────────────────────
# Dates whose text disagrees on a price, age band, class count or similar
# number are separate events, not one series with several descriptions
# (Painting Lounge $35 vs $40 nights; a fall and a winter class block). Only
# numbers decide: names and wording vary with every extraction, and a
# different book, film or lineup is named apart by the extractor instead
# (SCHEDULE_EXCEPTIONS_RULE "DISTINCT EDITIONS").
_MONTH_NAMES = ('january|february|march|april|may|june|july|august|september|'
                'october|november|december|jan|feb|mar|apr|jun|jul|aug|sept|sep|'
                'oct|nov|dec')
_SCHEDULE_NOISE = re.compile(
    r'\b\d{4}-\d{2}-\d{2}\b'                                   # ISO dates
    r'|\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b'                       # 11/14, 11/14/26
    r'|\b\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.|noon)(?![a-z])'  # clock times
    r'|\b\d{1,2}:\d{2}\b'                                      # 18:30
    # Nov 14, Sept 1st, 15th & 22nd, November 18 and 19, Oct 2-9
    r'|\b(?:' + _MONTH_NAMES + r')\.?\s+\d{1,2}(?:st|nd|rd|th)?\b'
    r'(?:\s*(?:,|&|and|-|through|to)\s*\d{1,2}(?:st|nd|rd|th)?\b(?!\s*(?:am|pm|:)))*'
    # 14 November. "May" only before a year or punctuation: "under 5 may attend".
    r'|\b\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:'
    + _MONTH_NAMES.replace('may|', '') + r'|may(?=\s*(?:\d|[,.;]|$)))\b'
    r'|\b(?:19|20)\d{2}s?\b|(?<![\w$])\'?\d0s\b'                # years, decades ('70s)
    # A meeting's own place in a series ("Week 2 of 8", "Session 3", "Part 1")
    # and a bare day ordinal ("on the 14th") differ per date, not per edition;
    # the "of 8" class count is left to compare.
    r'|\b(?:week|session|class|part|day|lesson|meeting|module|unit|chapter|night)\s*#?\s*\d+\b'
    r'|\bthe\s+\d{1,2}(?:st|nd|rd|th)\b'
    # Volatile or approximate counts: "Spots left: 3", "only 4 seats left",
    # "Only 2 left!", "over 130 comics". One qualifier may sit between the
    # number and the noun: "5 public seats remaining" (Abigail's Kitchen
    # w6451), "3 spaces remaining" (Pearl Studios) split one class by its live
    # seat count (BL25, 2026-11-17). A price is never a count: "$20 physical
    # tickets available".
    r'|\b(?:spots?|seats?|tickets?|places?|spaces?|openings?|slots?)\s+'
    r'(?:left|remaining|available)\W*\d+'
    r'|(?<![$£€])\b\d+\s+(?:[a-z]+\s+)?(?:spots?|seats?|tickets?|places?|spaces?|openings?|slots?)\s+'
    r'(?:left|remaining|available)\b'
    r'|\bonly\s+\d+\s+left\b'
    # Durations and intervals: "1 hour 40 minutes", "every 10 minutes", "2.5-hour".
    r'|\b\d+(?:\.\d+)?\s*-?\s*(?:minutes?|mins?|hours?|hrs?|hr)\b'
    # Live sign-up tallies: "3 attendees", "12 going", "(1 remaining session shown)".
    r'|\b\d+\s+(?:attendees?|going|rsvps?|interested|registered|signed\s+up|waitlisted'
    r'|remaining\s+sessions?)\b'
    r'|\b(?:over|more\s+than|nearly|almost)\s*\d+(?:[.,]\d+)*\+?',
    re.IGNORECASE)
# A number not glued to letters in front ("studio40", "Q3" are names).
_NUMBER = re.compile(r'(?<![A-Za-z\d])\d+(?:[.,]\d+)*')


def edition_numbers(text):
    """The numbers a description states, apart from its own dates and times."""
    if _placeholder_description(text):
        return frozenset()
    text = _SCHEDULE_NOISE.sub(' ', (text or '').translate(_TYPOGRAPHY))
    found = set()
    for token in _NUMBER.findall(text):
        token = token.replace(',', '')
        if '.' in token:
            token = token.rstrip('0').rstrip('.')
        found.add(token)
    return frozenset(found)


def _numbers_conflict(a, b):
    return bool(a - b) and bool(b - a)


def split_editions(rows):
    """[(edition_key, rows)] when the rows' texts are separate editions, else None.

    A text joins the first edition (most dates first) none of whose texts
    states a conflicting number: each side has a number the other lacks. A
    text sharing a date with an edition always joins it (two blurbs for one
    slot are one event), and a text without numbers joins the largest. The key
    is every number the edition's texts state; the merger compares keys by
    conflict (`editions_conflict`), not equality, so a later extraction that
    adds or drops an incidental number (a street address) stays the same edition.
    """
    variants = {}
    for index, row in enumerate(rows):
        text = (row.get('description') or '').strip()
        variant = variants.setdefault(text, dict(rows=[], dates=set(), first=index,
                                                 numbers=edition_numbers(text)))
        variant['rows'].append(row)
        if row.get('start_date'):
            variant['dates'].add(row['start_date'])
    if len(variants) < 2:
        return None
    editions = []
    for variant in sorted(variants.values(), key=lambda v: (-len(v['dates']), v['first'])):
        home = next((e for e in editions if e['dates'] & variant['dates']), None)
        if home is None and not variant['numbers'] and editions:
            home = editions[0]
        if home is None:
            home = next((e for e in editions if not any(
                _numbers_conflict(variant['numbers'], n) for n in e['numbers'])), None)
        if home is None:
            home = dict(rows=[], dates=set(), numbers=[], first=variant['first'])
            editions.append(home)
        home['rows'] += variant['rows']
        home['dates'] |= variant['dates']
        home['numbers'].append(variant['numbers'])
        home['first'] = min(home['first'], variant['first'])
    # A shared date can pull conflicting texts into one edition (two programs
    # in one slot). Editions whose stated numbers no longer conflict are one.
    merged = True
    while merged and len(editions) > 1:
        merged = False
        stated = [frozenset().union(*e['numbers']) for e in editions]
        for i in range(len(editions)):
            for j in range(i + 1, len(editions)):
                if not _numbers_conflict(stated[i], stated[j]):
                    editions[i]['rows'] += editions[j]['rows']
                    editions[i]['numbers'] += editions[j]['numbers']
                    editions[i]['first'] = min(editions[i]['first'], editions[j]['first'])
                    del editions[j]
                    merged = True
                    break
            if merged:
                break
    if len(editions) < 2:
        return None
    order = {id(row): i for i, row in enumerate(rows)}
    return [(edition_key(frozenset().union(*e['numbers'])),
             sorted(e['rows'], key=lambda r: order[id(r)]))
            for e in sorted(editions, key=lambda e: e['first'])]


def edition_key(numbers):
    return ' '.join(sorted(numbers, key=lambda n: (len(n), n)))


def editions_conflict(key_a, key_b):
    """Two edition keys name different editions: each states a number the other lacks."""
    return _numbers_conflict(frozenset(key_a.split()), frozenset(key_b.split()))
