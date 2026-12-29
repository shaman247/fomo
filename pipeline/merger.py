"""
Event deduplication and merging module.

Merges crawl_events into the final events table with deduplication.
Archives outdated events that are no longer found in recent crawls.
Logs all changes to the edits table for sync tracking.
"""

import difflib
import functools
import html
import json
import re
import sys
import time
import traceback
import unicodedata
import uuid
from collections import Counter
from datetime import date as date_type, datetime, timedelta
from math import ceil, cos, radians
from pathlib import Path
from urllib.parse import unquote, urlsplit

import mysql.connector

import db
import venue_overrides
import reviewed_event_identity
import reviewed_source_aliases
import canonical_url_identity
import site_profiles
import tag_facets as tf
import occasion_tags
import medium_variants
from location_containment import LocationContainment
from event_name_guards import class_show_identity_mismatch
from remaining_name_identity import (remaining_name_identity_mismatch,
                                     explicit_disjoint_age_band_mismatch,
                                     trailing_roman_ordinal_mismatch)
from festival_member_identity import (explicit_festival_member_mismatch,
                                      festival_sibling_program_mismatch)
from event_name_guards import conversation_subject_mismatch, game_program_variant_mismatch, language_variant_mismatch, library_program_variant_mismatch, named_sub_event_mismatch, participatory_program_variant_mismatch
from session_details import editions_conflict, refresh_source_session_details
from symbol_levels import symbol_level_mismatch
from source_metadata import refresh_source_metadata, tag_vote_survives
from delivery import canonical_location_label, virtual_tags_for_location
from link_checks import GOOGLE_CALENDAR_URL_RE
from schedule_envelopes import SESSION_TYPES, envelope, occurrence, reconcile_envelopes
import occurrence_provenance
from reschedules import has_reschedule_notice, reconcile_reschedules
from source_rows import (ORDER_COLUMNS as _SOURCE_ORDER_COLUMNS, in_source_order as _in_source_order,
                         placeholders as _in_placeholders, source_ce_ids as _source_ce_ids)
from festival_identity import numbered_member_pair, numbered_festival_span_mismatch
from program_identity import program_profile, conflicting_program_profiles, volunteer_program_mismatch
from companion_identity import companion_parent_side, exhibition_companion_mismatch
from overnight_occurrences import coalesce_overnight_occurrences, reconcile_overnights
from constants import get_active_date_window


from occurrence_times import standardize_time as _standardize_time

NO_DESCRIPTION = 'No description available.'

# Maximum retries for deadlock errors
DEADLOCK_MAX_RETRIES = 3
DEADLOCK_RETRY_DELAY = 2  # seconds

# How far back a DATELESS crawl_event (no occurrence rows at all) may be picked
# up by the merger. Dated crawl_events are unbounded — a future occurrence makes
# them self-limiting — but a dateless one carries no date to age out on, so the
# window plus the "website's latest crawl" test is the only thing keeping the
# historical backlog from replaying.
DATELESS_MERGE_WINDOW_DAYS = 14


def _retry_on_deadlock(func, *args, max_retries=DEADLOCK_MAX_RETRIES, **kwargs):
    """Retry a function on MySQL deadlock (error 1213).

    Deadlocks can occur when multiple pipeline processes run concurrently.
    InnoDB rolls back the deadlocked transaction. Callers must pass a complete
    retryable operation, not just its final statement or commit.
    """
    for attempt in range(max_retries + 1):
        try:
            return func(*args, **kwargs)
        except mysql.connector.errors.DatabaseError as e:
            if e.errno == 1213 and attempt < max_retries:
                print(f"    Deadlock detected, retrying ({attempt + 1}/{max_retries})...")
                time.sleep(DEADLOCK_RETRY_DELAY * (attempt + 1))
            else:
                raise

# Add database module to path for edit logger
sys.path.insert(0, str(Path(__file__).parent.parent / 'database'))

try:
    from edit_logger import EditLogger
except ImportError:
    EditLogger = None


# Cinema/screening format & accessibility tags. When a parenthetical group is
# made up ENTIRELY of these, it carries no event identity (it marks how a film
# is screened, not which film). Left in, the shared tokens inflate word-overlap
# and make DIFFERENT films match (e.g. "Pressure (Open Cap/Eng Sub)" ~
# "Star Wars … (Open Cap/Eng Sub)" via asymmetric-containment).
_FORMAT_TAGS = {
    'open', 'cap', 'caption', 'captioned', 'captions', 'oc',
    'eng', 'sub', 'subs', 'subbed', 'subtitle', 'subtitled', 'subtitles',
    'cc', 'ad', 'ov', 'omu', 'dub', 'dubbed', 'dubs',
    '2d', '3d', 'imax', 'dbox', '4dx', 'hd', 'ddh', 'das',
}


# A "Fan Event" / "Fan First Screening" is a SEPARATELY ticketed, separately dated
# showing that a cinema chain lists alongside the film's regular run under a nearly
# identical name ("Legend of the White Dragon Fan Event" on Aug 28, then "Legend of
# the White Dragon" Aug 29 - Sep 2). Without this guard the two fuse, the merger
# unions their occurrences, and the survivor ends up holding two sort_order = 0
# URLs — one of which points at the wrong ticket listing.
#
# Deliberately narrow: the marker word must be followed by a showing noun. A bare
# \bfan\b also matches "Cosi Fan Tutte", "When Sh*t Hits the Fan" and "World Cup
# Fan Village", which measurably broke legitimate merges. Screening-FORMAT variants
# of the same showing (3D, IMAX, "(Open Cap/Eng Sub)") carry no fan marker and are
# unaffected — they must keep merging.
_FAN_SHOWING_RE = re.compile(
    r'\bfan\s+(?:first\s+)?'
    r'(?:event|screening|preview|premiere|celebration|party|night)s?\b'
)


@functools.lru_cache(maxsize=131072)
def _screening_language_modes(name):
    """Read explicit film-version labels, never the word 'dub' in a title.

    Only format-only parentheticals/brackets qualify. A mixed dub/sub label
    describes both versions and cannot establish a conflicting single version.
    """
    modes = set()
    allowed = _FORMAT_TAGS | {'english', 'japanese', 'version'}
    for group in re.finditer(r'\(([^()]*)\)|\[([^\[\]]*)\]', name or ''):
        # An empty "()" leaves group[1] == '' and group[2] None: treat it as empty.
        tokens = set(re.findall(r'[a-z0-9]+', (group[1] or group[2] or '').lower()))
        if not tokens or not tokens <= allowed:
            continue
        if tokens & {'dub', 'dubs', 'dubbed'}:
            modes.add('dub')
        if tokens & {'sub', 'subs', 'subbed', 'subtitle', 'subtitled', 'subtitles'}:
            modes.add('sub')
    return frozenset(modes)


def _screening_versions_differ(name1, name2):
    left, right = _screening_language_modes(name1), _screening_language_modes(name2)
    return len(left) == len(right) == 1 and left != right


def _strip_format_parentheticals(name):
    """Drop ()/[] groups whose alpha tokens are all screening-format tags."""
    def repl(match):
        inner = match.group(1) if match.group(1) is not None else match.group(2)
        tokens = [t for t in re.split(r'[^a-z0-9]+', inner.lower()) if t]
        alpha = [t for t in tokens if not t.isdigit()]
        if alpha and all(t in _FORMAT_TAGS for t in alpha):
            return ' '
        return match.group(0)
    return re.sub(r'\(([^()]*)\)|\[([^\[\]]*)\]', repl, name)


# ── Availability qualifiers (2026-11-20) ─────────────────────────────────────
# Ticket state that a publisher writes into the title ("Speed Dating for Jewish
# Singles 48-64 I Women Sold Out", "… (Men Sold out)", "Speed Dating | 5 Spots
# Left I (Ages 35 to 50)") changes from one crawl to the next. Single and the
# City (w6256) forked rows this way on 2026-11-19: 331959 "… 48-64 I Women Sold
# Out" carried 323855's own Eventbrite page and slot, but the strict URL tier
# wants the exact title, and the relaxed (retitle) tier read the gender word
# as a Men's/Women's split (`is_false_positive`). Only the two URL tiers --
# same publisher, same event page, shared slot -- compare titles without the
# qualifier. Stripping it in `normalize_name_for_dedup` / `is_false_positive`
# for every tier was measured and not adopted: it also lost matches.
# A qualifier is dropped only as a whole delimited segment: after " I ",
# "|", a dash, inside its own parentheses, or (sold-out and "N spots left"
# only) as the trailing words of the title. A colon starts a subtitle, so it
# is not a separator here. "Last Chance Saloon", "Sold Out Run" and a title
# that is nothing but a qualifier are kept.
_AVAILABILITY_QUAL = (
    r"(?:(?:(?:wo)?men|males?|females?|guys|ladies|gals)(?:'s)?\s+)?"
    r"(?:(?:tickets?|seats?|spots?)\s+)?(?:are\s+)?(?:almost\s+|nearly\s+)?"
    r"(?:sold[\s-]*out(?:\s+for\s+(?:wo)?men)?|waitlist(?:\s+only)?)"
    r"|(?:only\s+)?\d+\s+(?:spots?|seats?|tickets?|places?)\s+(?:left|remaining)"
    r"|(?:few|limited)\s+(?:spots?|seats?|tickets?)(?:\s+(?:left|remaining))?"
    r"|last\s+chance|(?:tickets?\s+)?selling\s+fast")
_AVAILABILITY_SEP = r"(?:\s*(?:\||(?-i:\bI\b)|[-\u2013\u2014\u2022\u00b7])\s*)"
_AVAILABILITY_SEGMENT_RE = re.compile(
    r"(?:\(\s*(?:" + _AVAILABILITY_QUAL + r")\s*[!.]*\s*\)"
    r"|" + _AVAILABILITY_SEP + r"(?:" + _AVAILABILITY_QUAL + r")\s*[!.]*"
    r"(?=" + _AVAILABILITY_SEP + r"|\s*\(|\s*$))",
    re.IGNORECASE)
_TRAILING_SOLD_OUT_RE = re.compile(
    r"\s+(?:(?:(?:(?:wo)?men|males?|females?|guys|ladies|gals)(?:'s)?\s+)?sold[\s-]*out"
    r"|\d+\s+(?:spots?|seats?|tickets?)\s+left)\s*[!.]*\s*$",
    re.IGNORECASE)


@functools.lru_cache(maxsize=65536)
def strip_availability_qualifiers(name):
    """`name` without ticket-availability segments (see the block comment)."""
    if not name:
        return name
    stripped = _AVAILABILITY_SEGMENT_RE.sub(' ', name)
    stripped = _TRAILING_SOLD_OUT_RE.sub('', stripped)
    if stripped == name:
        return name  # nothing removed: leave separators and a roman "I" alone
    stripped = re.sub(r'(?-i:\bI\b)(?:\s*(?-i:\bI\b))+', 'I', stripped)  # "I (Men Sold Out)I"
    stripped = re.sub(r'\s+', ' ', stripped).strip(' |-\u2013\u2014')
    stripped = re.sub(r'(?:\s+(?-i:I))+$', '', stripped).strip()
    return stripped if re.search(r'\w', stripped) else name


def merged_screening_display_name(existing_name, incoming_name):
    """Remove a format claim when an unqualified listing joins the same film.

    Format variants intentionally share one event. A survivor first created from
    an open-captioned listing must not advertise every subsequently merged
    standard showtime as captioned. Preserve format-only runs and meaningful
    subtitles; only an unqualified version of the exact same title is evidence.
    """
    if not existing_name or not incoming_name:
        return None
    # A neutral title must not erase a dedicated language-version label and
    # let a later opposite version bypass the identity guard. Existing combined
    # accessibility labels (Open Cap/Eng Sub) retain their neutral-run policy.
    if _screening_versions_differ(existing_name, incoming_name):
        return None
    if any(re.fullmatch(
            r'(?:(?:eng(?:lish)?|japanese)\s+)?'
            r'(?:dubs?|dubbed|subs?|subbed|subtitled|subtitles?)(?:\s+version)?',
            (group[1] or group[2]).strip(), re.I)
           for group in re.finditer(r'\(([^()]*)\)|\[([^\[\]]*)\]', existing_name)):
        return None
    clean = re.sub(r'\s+', ' ', _strip_format_parentheticals(existing_name)).strip()
    incoming_clean = re.sub(r'\s+', ' ', _strip_format_parentheticals(incoming_name)).strip()
    if clean == existing_name.strip() or incoming_clean != incoming_name.strip():
        return None
    if normalize_name_for_dedup(clean) != normalize_name_for_dedup(incoming_name):
        return None
    return clean


@functools.lru_cache(maxsize=131072)
def normalize_name_for_dedup(name):
    """Remove accents, punctuation, underscores, and whitespace; convert to lowercase.

    Cached: the merge loop re-normalizes every candidate's stored name for
    every crawl_event it compares against (thousands of times per name).
    """
    name = _strip_format_parentheticals(name)
    # Normalize unicode to remove accents (é -> e, etc.)
    nfkd = unicodedata.normalize('NFKD', name)
    ascii_name = ''.join(c for c in nfkd if not unicodedata.combining(c))

    no_underscores = ascii_name.replace('_', '')

    # Apostrophes are DELETED, not spaced. The generic punctuation pass below turns
    # every mark into a space, which splits a possessive into two tokens and makes
    # "Women's" ("women s") a different key from "Womens" — so the same title from
    # two feeds, one of which drops the apostrophe, never matched. Sources disagree
    # about apostrophes constantly ("Hell's Kitchen"/"Hells Kitchen", "Joe Turner's
    # Come and Gone", "Kid's Crafternoon"), including curly vs straight within one
    # site. Measured over all 189,187 events: 11,476 names change key but only 33
    # groups newly fuse, and every one is a genuine possessive variant of the same
    # title. Contractions are unaffected either way ("Rock 'n' Roll" already matched
    # "Rock n Roll", and still does).
    no_apostrophes = re.sub(r"['‘’ʼ´`]", '', no_underscores)

    # Replace remaining punctuation with spaces (not just remove) to avoid word
    # concatenation, e.g. "Alice/Bob" should become "Alice Bob", not "AliceBob"
    no_punct = re.sub(r'[^\w\s]', ' ', no_apostrophes.strip().lower())
    normalized = re.sub(r'\s+', ' ', no_punct).strip()
    return normalized


def normalize_time_for_dedup(time_str):
    """Normalize a start_time string for dedup comparison.

    Source feeds (notably nyc.gov) emit the same time in inconsistent formats
    across crawls ("11:30 AM" vs "11:30am", "1:00 PM" vs "1pm"). Without
    normalization the same-name dedup safety net misses these as duplicates.

    '11:30 AM' / '11:30am' -> '1130am'
    '1:00 PM'  / '1pm'     -> '1pm'
    None / ''              -> ''
    """
    if not time_str:
        return ''
    s = time_str.strip().lower().replace(' ', '').replace('.', '')
    # Drop ':00' minute suffix before am/pm so '1:00pm' == '1pm'
    s = re.sub(r':00(am|pm)$', r'\1', s)
    return s


def stem_word(word):
    """Basic stemming to handle common suffix variations."""
    # First apply semantic equivalents (words that should match each other)
    semantic_equivalents = {
        'dinner': 'dine',
        'dining': 'dine',
        'diner': 'dine',
        # Day abbreviations -> full names
        'mon': 'monday',
        'tue': 'tuesday',
        'tues': 'tuesday',
        'wed': 'wednesday',
        'weds': 'wednesday',
        'thu': 'thursday',
        'thur': 'thursday',
        'thurs': 'thursday',
        'fri': 'friday',
        'sat': 'saturday',
        'sun': 'sunday',
        # Film-program abbreviation: Anthology lists "Pgm 2", other feeds
        # "Program 2" (the ordinal itself is compared by _ordinal_labels).
        'pgm': 'program',
    }
    if word in semantic_equivalents:
        return semantic_equivalents[word]

    suffixes = [
        ('ency', 'enc'),   # residency -> residenc
        ('ence', 'enc'),   # residence -> residenc
        ('ing', ''),       # running -> runn
        ('tion', 't'),     # creation -> creat
        ('sion', 's'),     # decision -> decis
        ('ies', 'y'),      # stories -> story
        ('es', ''),        # boxes -> box
        ('s', ''),         # cats -> cat
    ]
    for suffix, replacement in suffixes:
        if word.endswith(suffix) and len(word) > len(suffix) + 2:
            return word[:-len(suffix)] + replacement
    return word


# Stop words that don't contribute to event identity.
_STOP_WORDS = frozenset({'the', 'and', 'for', 'with', 'from', 'into', 'your'})


# Keywords that turn the SHORT token right after them into a cohort label rather
# than noise ("Class C", "Part II", "Grades K-2"). See `_significant_tokens`.
_COHORT_KEYWORDS = frozenset({
    'class', 'classes', 'section', 'sections', 'level', 'levels',
    'part', 'parts', 'grade', 'grades', 'group', 'groups', 'room', 'rooms',
    'unit', 'units', 'series', 'week', 'weeks', 'cohort', 'cohorts',
    'lesson', 'lessons',
})

# Short tokens that are connectors, never a cohort label, even directly after a
# cohort keyword: "SWING Classes w/Margaret Batiuchok", "Marvin's First Day x
# Brooklyn Book Bodega", "Levels 'n' Stuff". ("a" is deliberately NOT here —
# "Class A" and "Group A" are real labels.)
_NOT_COHORT_LABELS = frozenset({'w', 'x', 'n'})

_ROMAN_CHARS = frozenset('ivxlcdm')


def _is_cohort_label(word, prev_raw, next_raw):
    """Is this short token a cohort label ("Class C", "Part II", "Grades K-2")?

    `prev_raw`/`next_raw` are the RAW adjacent tokens, not the surviving
    significant ones: adjacency is the whole signal, and reading the previous
    *significant* token instead lets the test cascade down a run of short tokens
    ("Group S*x" -> "group s x": drop "s", and "x" then sees "group" as its
    predecessor and gets admitted in its place).
    """
    if prev_raw not in _COHORT_KEYWORDS or word in _NOT_COHORT_LABELS:
        return False
    if not (len(word) == 1 or all(c in _ROMAN_CHARS for c in word)):
        return False
    # A cohort label is ONE token. A run of two short letter tokens is mangled
    # text — a censored word split at its asterisk ("Navigating Group S*x"), or
    # an ampersand joining two installments ("Excel Part I & II") — not a label.
    return not (next_raw and len(next_raw) < 3 and next_raw.isalpha())


def _is_year(w):
    """Check if word is a 4-digit year (2000-2099)."""
    return len(w) == 4 and w.isdigit() and w.startswith('20')


def _coord_key(lat, lng):
    """Build the rounded (lat, lng) tuple used as a coordinate index key."""
    return (round(float(lat), 5), round(float(lng), 5))


def _significant_tokens(name):
    """Ordered significant tokens of `name` — the shared basis of every name tier.

    Tokens under 3 characters are dropped as noise, EXCEPT purely numeric ones,
    which are kept. A short number is almost never noise: it is usually the whole
    discriminator between two otherwise identical names. Under the blanket 3-char
    floor, "Rugby Clinic (Ages 3-6)" and "Rugby Clinic (Ages 7-12)" both reduced
    to {ages, clinic, rugby} — literally the same name to every word-based tier —
    and BPCA events 212806/215628 genuinely cross-merged (both rows ended up
    holding both cohorts' sources) and had to be repaired by hand. Same shape for
    "Week 1"/"Week 2", "Level 2"/"Level 5", "(Grades 3-5)"/"(Grades 6-8)",
    "Program 12"/"Program 14" and 2-digit room numbers — 3-digit numbers already
    cleared the floor, which is why "Meeting Room 201" vs "305" never had the bug.

    Two exceptions keep the exemption from firing on numbers that are NOT
    discriminators:

    - Years, as before. "Fall Festival 2025"/"2026" is a republication, and the
      schedule layers own that call.
    - A short number in the name's LEADING run of digits. On this corpus a
      leading bare number is an extraction artifact, not part of the title:
      Partiful's discover page prefixes an RSVP count ("39 ⁂ release party ⁂"
      and "47 ⁂ release party ⁂" are the same Partiful URL on the same date),
      and NYC DSA's canvass feed prefixes a per-day count ("4 Candidate
      Canvasses" / "119 Candidate Canvasses"). Making those significant split one
      event into one row per crawl. Only SHORT leading numbers are dropped, so
      this exception never removes a token the old rule kept.

    Measured with `_drop_shared_weak_tokens` over all 32,402 distinct (event,
    source crawl_event) name pairs reachable via event_sources — pairs of live
    events are a selection-bias trap, they are live precisely because they did
    NOT merge (.scratch/numtok_measure.py, 2026-08-16). 270 pairs stop matching,
    32,131 are unaffected, 1 newly matches (a correct one). Hand-labelled, the
    stops are 105 age/grade cohorts, 42 numbered weeks/sessions/classes, 36
    showtime or date variants, 20 numbered programs/episodes, 13 class levels and
    55 assorted — ~15 of the 270 are genuine same-event pairs and the rest are
    distinct events. The blanket exemption without the leading-run carve-out
    stopped 271 but 56 of its stop lines were the Partiful/DSA artifact shape,
    i.e. real regressions. A lost correct merge degrades to a duplicate event
    that /dedupe-events catches; a wrong merge writes another cohort's dates onto
    a live event, so the trade is deliberately biased toward blocking.

    A short LETTER is kept under the same reasoning, but only where the name
    itself says it is a cohort label: directly after a cohort keyword, and
    subject to `_is_cohort_label`. The letter version of the shape is identical —
    "... Learn to Swim Level 1 (Class C)" / "(Class D)" / "(Class E)" reduced to
    byte-identical token lists, so NYC Parks' swim classes fused across class
    letters, across programs (Children's vs Parent-and-Tots) and even across
    pools. Unlike a bare number, a bare letter really is noise almost everywhere,
    which is why the keyword, not the letter, is the trigger.

    Measured the same way over all 32,856 distinct differing pairs
    (.scratch/shorttok_measure.py, 2026-08-19): 39 pairs stop matching, 32,817
    are unaffected, 0 newly match. All 39 are distinct events — 36 NYC Parks
    swim-class cohorts, 2 grade bands ("Kerboom Kidz- Grades K-2" vs "Grades
    3-5") and "Layer the Walls Part I" vs "Part II" — with no regression left
    after the `_is_cohort_label` guards. The looser forms measured alongside are
    the reason for those guards: reading the previous *significant* token instead
    of the raw one split "HMU Academy: Navigating Group S*x" from its own
    uncensored crawl, and admitting any short token (not just a letter or roman
    numeral) after a keyword picks up "Day of", "Week of", "Series of".

    Note this does NOT by itself unfuse the tightest cases: "... Level 1 (Class
    C)" vs "(Class D)" still matches on a 0.85 Jaccard, where the letter is
    present but outvoted. The ratio tiers own that; this only guarantees the
    discriminator reaches them.

    Short MIXED alphanumerics ("3d", "1a", "5k") were measured as a third
    carve-out and NOT taken: 7 pairs change, and while 5 are genuinely distinct
    (including a Regal 3D showing that holds the 2D permalink), the change
    reverses the deliberate cinema policy that screening-FORMAT variants merge
    (`_FORMAT_TAGS`, `_FAN_SHOWING_RE`) and would make "Movie (3D)" — whose
    parenthetical `_strip_format_parentheticals` deletes outright — stop matching
    "Movie 3D". Too marginal, and it belongs in the format-tag layer where both
    spellings are handled together.
    """
    toks = normalize_name_for_dedup(name).split()
    lead = 0
    while lead < len(toks) and toks[lead].isdigit():
        lead += 1
    out = []
    for i, w in enumerate(toks):
        if w in _STOP_WORDS or _is_year(w):
            continue
        if w.isdigit():
            if len(w) < 3 and i < lead:
                continue
            # Zero-padding is a formatting choice, not a different number: the
            # same yacht party is listed as "... - August 8" and "... | Aug 08".
            out.append(w.lstrip('0') or '0')
        elif len(w) >= 3:
            out.append(w)
        elif _is_cohort_label(w, toks[i - 1] if i else '',
                              toks[i + 1] if i + 1 < len(toks) else ''):
            out.append(w)
    return out


def get_significant_words(name, stem=False):
    """Get significant words from a normalized name (see `_significant_tokens`)."""
    result = set(_significant_tokens(name))
    if stem:
        result = set(stem_word(w) for w in result)
    return result


def _subtitle_content_words(text):
    """Significant words of a subtitle, minus the short tokens that
    `_significant_tokens` newly admits (bare numbers, and cohort labels).

    Used by the two "does this subtitle carry real distinguishing content?"
    tests, which must stay at their pre-numeric-token behaviour. A subtitle that
    is only a date or an installment number ("Reading Rhythms Lower Manhattan:
    July 27") is a per-occurrence label, not a distinct sub-event, and the bare
    series name must still be able to absorb it — same reasoning as
    `_trailing_date_token`. Longer numbers are left in, because they are part of
    the title ("TechConnect: Podcasting 101 A&B" really is a different class from
    "TechConnect In-Person: Open Lab") and the old rule counted them.
    """
    return set(w for w in get_significant_words(text) if len(w) >= 3)


def _drop_shared_words(words1, words2, weightless):
    """Both word sets without the `weightless` words they share."""
    shared = words1 & words2 & weightless if weightless else None
    return (words1 - shared, words2 - shared) if shared else (words1, words2)


def _drop_shared_weak_tokens(words1, words2):
    """Remove short tokens the two word sets AGREE on, before the ratio tiers.

    Numbers and cohort labels are kept as significant tokens so that a
    *disagreement* can break a match (see `_significant_tokens`), but an
    *agreement* on one is weak evidence of same-eventness: a venue's calendar
    repeats the same times, dates, age bands and section letters across every
    listing it publishes. Left in the numerator, a shared number pushes unrelated
    siblings over the Jaccard / containment thresholds — "Sunday June 21 | the Alex Owen Quartet" vs "Sunday June 21 |
    DJ Dance" (two acts, one night) and "FRI 8 & 9:30 - Igor Lumpert w/Drew
    Gress, Jeff Miles, Tom Rainey" vs "...w/Drew Gress, Damion Reid" both cross
    0.75 containment on the shared "21" / "8" / "9" alone.

    Dropping shared short tokens from both sides makes the whole short-token
    change purely restrictive: every ratio is <= what it was before the change,
    so no pair that fails to match today starts matching. The subset tier
    upstream is deliberately left alone — it compares whole sets, so a shared
    number cannot manufacture a match there, while a one-sided number correctly
    breaks containment. Measured 2026-08-16: this removes all 19 name-tier merges
    the numeric exemption would otherwise have created, of which ~6 were wrong.
    Extended to cohort labels 2026-08-19, where it removes the only 2 merges the
    letter exemption would have created — both wrong ("Glass in Context Part II:
    The Rise of the Artist" and "Part II - From Venice to Industrialization" are
    two different lectures that a shared "ii" pushes over containment).
    """
    shared = set(w for w in (words1 & words2) if w.isdigit() or len(w) < 3)
    if not shared:
        return words1, words2
    return words1 - shared, words2 - shared


def _subset_match(words1, words2, name1, name2, stem=False):
    """Word-set subset test, guarded against one-word names swallowing longer ones.

    A name that reduces to a SINGLE significant word is a subset of every other
    name containing that word, so an unguarded subset test merges unrelated
    events that merely share a common noun: "Block by Block" (-> {block}, since
    "by" is a stop word and the set collapses the repeat) matched "Brooklyn
    Botanic Garden Block Party 2026" and dragged a May-Oct exhibition's date
    range onto a one-evening party.

    But the single-word case is genuinely load-bearing — it is how a bare
    headliner or title picks up its fuller listing ("Yoga" <- "Yoga with Nicole
    and ShapeUp NYC", "SYTE" <- "SYTE, Von Stearns", "QED" <- 40 crawl_events).
    Over every (event, source crawl_event) name pair on the live corpus, 21 such
    merges are correct and 16 are wrong, so refusing them all is worse than
    allowing them all.

    What separates the two is POSITION, not rarity (corpus frequency does not
    separate them: "yoga" appears in 128 live names and is right, "block"
    appears in 158 and is wrong). A real title match leads the longer name --
    "Yoga with Nicole...", "SYTE, Von Stearns", "QED: A conversation..." -- while
    a coincidental shared noun sits in the middle or at the end: "Brooklyn
    Botanic Garden [Block] Party", "Boy [Band] Brunch", "Graduating Student
    [Exhibition]". Requiring the lone word to be the longer name's first
    significant token keeps 17 of the 21 and blocks 12 of the 16. The 4 it costs
    (OLMO, BINI, Conspirare, "Outdoor Yoga...") degrade to a duplicate event,
    which /dedupe-events catches -- strictly milder than wrong dates on a live
    event.

    Equal word sets are always allowed: "The Moth" vs "Moth" differ only in stop
    words, and the substring branch upstream can't catch them (it needs 5+
    chars). Regression 2026-08-04.
    """
    if not (words1.issubset(words2) or words2.issubset(words1)):
        return False
    if words1 == words2 or min(len(words1), len(words2)) >= 2:
        return True

    # Exactly one significant word on the smaller side — demand it leads the
    # longer name.
    lone = next(iter(words1 if len(words1) < len(words2) else words2))
    longer = name2 if len(words1) < len(words2) else name1
    leading = _ordered_significant_words(longer)
    if stem:
        # A lone word that only matches after STEMMING ("It Ends" -> {end},
        # "Groups" -> {group}, "Op Ed Fridays" -> {friday}) is a plural or
        # inflection coinciding with the first word of a longer title, not a
        # bare headliner picking up its listing. Against a 3+ word title that
        # is always coincidence: "It Ends" fused with "The End of Oak Street"
        # (two films sharing an Alamo screen week), "Groups" with "Group Field
        # Trips", "Op Ed Fridays" with "Friday Night Movie". Two-word titles
        # keep the stemmed leniency ("Tournaments" <- "Tournament Play",
        # "Legos" <- "Lego Club"). Measured over all 35,075 distinct
        # (event, crawl_event) name pairs 2026-09-04: 8 pairs flip, 6 wrong
        # merges blocked, 2 correct lost ("Mathemagics!", "Crafternoons")
        # which degrade to duplicates /dedupe-events catches.
        if len(leading) >= 3:
            return False
        leading = [stem_word(w) for w in leading]
    return bool(leading) and leading[0] == lone


# ── URL identity ──────────────────────────────────────────────────────────────
# A crawl_event's URL is the one piece of identity the SOURCE controls: a venue
# publishing the same event twice publishes it at the same link. Everything else
# the merger matches on (location_id, coordinates, location_name) is our own
# inference and drifts run to run — a listing page yields "Greenwich Village"
# while the detail page yields "Father Demo Square", `processor.get_location_id`
# resolves them to different rows, the cross-location guard refuses the match,
# and a duplicate event row is created and then archived as an orphan. Measured
# on the live corpus: 861 currently-coexisting event pairs are that shape.
#
# Query strings are KEPT (minus tracking params) because on several platforms
# the query IS the identity (`?event=`, `?performanceId=`); stripping it would
# fuse distinct events behind one path.
_URL_TRACKING_PARAM_RE = re.compile(
    r'^(?:utm_[a-z_]+|fbclid|gclid|msclkid|mc_cid|mc_eid|_ga|igshid)$', re.I
)

# Guards on the URL-identity tier, all three calibrated against the live corpus
# (see the write-up in .claude/scheduled-tasks.md):
#  - a URL carrying more than this many distinct normalized event names is a
#    LISTING page, not an event page. Painting Lounge's rezclick root carries
#    190 names across two real branches; without the cap the tier fuses the
#    Harlem and Midtown studios' identically-named classes (80 bad pairs).
URL_IDENTITY_MAX_DISTINCT_NAMES = 2
#  - two venues further apart than this are different places even when the name,
#    website, URL and schedule all agree. A run club that meets in two parks
#    (w4860) and a cinema chain's two branches (Nitehawk Williamsburg vs
#    Prospect Park, 6.2 km) are the shapes this blocks; at 3 km the run clubs
#    come back.
URL_IDENTITY_MAX_KM = 2.0


# A trailing per-OCCURRENCE date segment on an event permalink
# (`/event/guided-brewery-tour-and-sake-tasting/2026-11-01/`). Tribe and several
# other calendars mint one of these per date of the SAME event, which split a
# recurring series into one event row per URL variant.
_URL_TRAILING_DATE_RE = re.compile(
    r'^(?P<head>.+/(?P<slug>[^/]*[a-z][^/]*))/'
    r'\d{4}-\d{2}-\d{2}(?:[t_-]\d{2}[:-]?\d{2})?$'
)
# ...but only when what precedes the date is an event SLUG. A per-day listing
# index (`/events/2026-08-23/`, `/calendar/2026-08-23/`) has the same shape and
# would collapse to a site-level key shared by every event on the site. The
# name-diversity guard downstream (`URL_IDENTITY_MAX_DISTINCT_NAMES`) would
# reject such a key anyway, but folding it here first is cheaper and keeps the
# key honest for the other callers of this function.
_URL_LISTING_SEGMENTS = frozenset({
    'e', 'ev', 'event', 'events', 'calendar', 'calendars', 'cal', 'schedule',
    'schedules', 'program', 'programs', 'programme', 'programmes', 'whats-on',
    'agenda', 'day', 'date', 'dates', 'listing', 'listings', 'search', 'p',
})


# A fragment that addresses one SHOWING on a shared listing page. Anthology
# Film Archives links every program to `calendar?view=list&month=M&year=Y
# #showing-NNNNN`; dropping the fragment gave every program that month ONE url
# key, so "Vika Kirchenbauer Pgm 1" and "Pgm 2" could re-fuse on URL alone
# (2026-10-06). Kept deliberately narrow: of the ~6,850 fragment-bearing
# event_urls, the only other numeric-id shapes (rezclick `#N`, nycopera `#eN`,
# ...) are unreviewed, and generic fragments (#tickets, #top, #schedule) are
# page anchors that must keep folding.
_URL_OCCURRENCE_FRAGMENT_RE = re.compile(r'showing-\d+', re.IGNORECASE)


def normalize_url_for_identity(url):
    """Canonicalize a URL for identity comparison.

    Drops the fragment (except a `#showing-N` occurrence id, see
    _URL_OCCURRENCE_FRAGMENT_RE) and tracking-only query params, the scheme, a leading
    `www.`, and the trailing slash; sorts the surviving query params so
    parameter order can't split one event in two. Returns '' for a falsy URL.

    A trailing `/YYYY-MM-DD/` segment is dropped as well: it addresses one
    OCCURRENCE of an event, not a different event, and keeping it split
    recurring series in two. Industry City's "Guided Brewery Tour and Sake
    Tasting" ran as two live rows — one holding the August dates, one the
    September/November ones — purely because the URL variants never met, and
    the differing location (Brooklyn Kura vs the campus row) then blocked every
    other tier. Measured over all 281,235 `event_urls` rows on 2026-08-23: 9,163
    keys change, forming 7,316 newly-shared pairs of which only **5 have both
    sides live**, and all 5 are genuine duplicates (two Industry City, plus
    Riverside Park, Downtown Brooklyn Partnership and Prospect Park). The rest
    are archived rows that were already the same event.

    Platform alias hosts that address the SAME page are folded to one spelling
    (`site_profiles.canonicalize_url`) — `lu.ma` 301s to `luma.com`, but the two
    strings made 3 of 10 Luma slug collisions invisible to this tier on
    2026-08-17. `processor.absolutize_url` now canonicalizes at ingest; this
    keeps the tier correct for the rows written before that and for any path
    that bypasses it.
    """
    if not url:
        return ''
    cleaned, _, fragment = site_profiles.canonicalize_url(url.strip()).partition('#')
    cleaned = re.sub(r'^https?://', '', cleaned, flags=re.I)
    cleaned = re.sub(r'^www\.', '', cleaned, flags=re.I)
    if '?' in cleaned:
        base, query = cleaned.split('?', 1)
        kept = sorted(
            p for p in query.split('&')
            if p and not _URL_TRACKING_PARAM_RE.match(p.split('=')[0])
        )
        cleaned = base + ('?' + '&'.join(kept) if kept else '')
    cleaned = cleaned.rstrip('/').lower()
    # Only on a bare path — a query string means the date may be doing real
    # routing work, and stripping it could fold two genuinely different pages.
    if '?' not in cleaned:
        m = _URL_TRAILING_DATE_RE.match(cleaned)
        if m and m.group('slug') not in _URL_LISTING_SEGMENTS:
            cleaned = m.group('head')
    if _URL_OCCURRENCE_FRAGMENT_RE.fullmatch(fragment):
        cleaned += '#' + fragment.lower()
    return cleaned


def same_place(loc_a, loc_b, containment):
    """True when two location_ids are one venue, or a campus and a venue inside it."""
    return (loc_a == loc_b or containment.contains(loc_a, loc_b)
            or containment.contains(loc_b, loc_a))


def area_grain_pair(loc_a, loc_b, containment, generic_location_ids):
    """True when one location is a generic AREA row (a neighbourhood, district
    or park: `locations.generic_location`) and the other a venue inside it."""
    if not loc_a or not loc_b or loc_a == loc_b:
        return False
    return ((loc_a in generic_location_ids and containment.contains(loc_a, loc_b))
            or (loc_b in generic_location_ids and containment.contains(loc_b, loc_a)))


def slots_agree(slots_a, slots_b):
    """True when two {(date, start_time)} sets share a date on which the start
    times are equal or one side states none (an untimed listing cannot
    contradict a timed one)."""
    times_b = {}
    for day, start in slots_b:
        times_b.setdefault(day, set()).add(start or '')
    for day, start in slots_a:
        others = times_b.get(day)
        if others and (not start or start in others or '' in others):
            return True
    return False


def area_match_corroborated(name, candidate_name, *, shared_slot=False, same_publisher=False):
    """Whether a listing and an event on the two sides of an `area_grain_pair`
    are one event (BL121, 2026-12-03).

    A campus and its hall are one place at two grains, but an area row holds
    dozens of unrelated venues ("Times Square" 2693 contains 32, "Long Island
    City" 49), so "same place" proves nothing there and the name tier's word
    overlap is all that is left. Comedy Village w6043's "New Years Eve
    Special" (8pm/10pm, l11882, alias "Comedy Village Times Square") twice
    joined the ball-drop row 280531 "New Year's Eve in Times Square" (w1,
    w1757, w3524 at l2693) on the occasion's name alone, and the campus-to-hall
    refinement then moved 280531's pin into the comedy club.

    Across an area pair one of these must hold:
      * the titles are equal, or one contains the other, after normalization;
      * the two share an occurrence slot (`slots_agree`: a date with the same
        start time, or with no time on one side);
      * the listing's publisher already has an earlier source on the event.
    """
    norm_a = normalize_name_for_dedup(name or '')
    norm_b = normalize_name_for_dedup(candidate_name or '')
    if norm_a and norm_a == norm_b:
        return True
    if len(norm_a) >= 5 and len(norm_b) >= 5 and (norm_a in norm_b or norm_b in norm_a):
        return True
    return bool(shared_slot or same_publisher)


def should_repin_location(current_loc_id, incoming_loc_id, linked_location_ids, containment,
                          *, incoming_is_fallback=False, area_refine_ok=True):
    """Whether a merged source's location replaces the event's current pin.

    Refine a campus/park/complex to a venue inside it. Otherwise the website's
    linked location wins (corrects stale fuzzy matches from earlier crawls)
    unless it is an umbrella containing the current, more specific venue.

    BL93 (2026-11-08): a pinned event never moves TO an organizer fallback
    (`incoming_is_fallback`, see is_organizer_fallback_location). A listing
    whose venue is "TBD" / "TBA" / "Online" is pinned to the publisher's own
    office by the processor; that says who publishes it, not where it is, so
    NYC-DSA w591 canvasses at the Financial District (306734), North Brooklyn
    (317476, 312064) and Flatbush (317491) were dragged onto the Midtown
    office 11582. Only the URL-relaxed path checked it before. An unpinned
    event still takes the fallback (better than no pin).

    BL121 (2026-12-03): `area_refine_ok=False` is a source that reached an
    event pinned on a generic area row without `area_match_corroborated`; it
    never moves the pin into its own venue, linked or not.
    """
    if not incoming_loc_id or incoming_loc_id == current_loc_id:
        return False
    if not current_loc_id:
        return True
    if incoming_is_fallback:
        return False
    if containment.contains(current_loc_id, incoming_loc_id):
        return area_refine_ok
    return (incoming_loc_id in linked_location_ids
            and not containment.contains(incoming_loc_id, current_loc_id))


def _locations_within(loc_a, loc_b, coords, max_km=URL_IDENTITY_MAX_KM):
    """True when two location_ids denote the same or a nearby place.

    Unknown on either side (NULL location, or a location row without
    coordinates) counts as compatible — that is the venue-mapping-drift case
    this exists to rescue. Distance is an equirectangular approximation, which
    is exact enough at metro scale and avoids a trig-heavy haversine in a
    per-crawl_event loop.
    """
    if loc_a is None or loc_b is None or loc_a == loc_b:
        return True
    a = coords.get(loc_a)
    b = coords.get(loc_b)
    if not a or not b or a[0] is None or b[0] is None:
        return True
    lat_a, lng_a = float(a[0]), float(a[1])
    lat_b, lng_b = float(b[0]), float(b[1])
    dy = (lat_a - lat_b) * 111.0
    dx = (lng_a - lng_b) * 111.0 * cos(radians((lat_a + lat_b) / 2))
    return (dx * dx + dy * dy) ** 0.5 < max_km


def strip_common_prefixes(name):
    """
    Strip common prefixes that don't change event identity.

    Handles:
    - Bracketed prefixes: [member-only], [free], [sold out], [virtual], etc.
    - Known event program prefixes: FIDO (Prospect Park dog events), etc.

    Examples:
    - "[member-only] Sewing Machines: Basic Use & Safety" -> "Sewing Machines: Basic Use & Safety"
    - "FIDO Coffee Bark" -> "Coffee Bark"
    - "[FREE] Jazz in the Park" -> "Jazz in the Park"
    """
    result = name.strip()

    # Remove bracketed prefixes at the start (e.g., [member-only], [free], [virtual])
    result = re.sub(r'^\s*\[[^\]]+\]\s*', '', result)

    # Known single-word prefixes that indicate event programs/series but not event identity
    # These are typically added by venues to categorize events
    known_prefixes = [
        'FIDO',      # Prospect Park "Friends In Dog Ownership" events
    ]

    for prefix in known_prefixes:
        # Match prefix followed by space at start of string (case-insensitive)
        pattern = rf'^{re.escape(prefix)}\s+'
        result = re.sub(pattern, '', result, flags=re.IGNORECASE)

    return result.strip()


# Heads that are a DELIVERY MODE or a generic category, never an event's identity.
# A "<head>: <subtitle>" name whose head is one of these must keep its subtitle:
# collapsing it hands the containment tiers downstream a high-collision core that
# matches every other listing sharing the same house prefix. This is not a
# theoretical risk — "In-Person:" / "Online:" is NYPL's and BPL's house prefix, so
# reducing "In-Person: Searching Bloomberg: One-on-One" to "In-Person" fused
# unrelated library programs into one event (regression 2026-08-17).
#
# Compared against BOTH the raw lowercase head and its normalized form, because
# the same head is punctuated differently across sources ("In-Person", "In Person",
# "IN PERSON!").
_GENERIC_CORE_TITLE_HEADS = {
    'online', 'virtual', 'zoom', 'free', 'webinar', 'workshop', 'class', 'live',
    'in person', 'inperson', 'hybrid', 'in library', 'in branch', 'remote',
}


def _is_generic_core_head(main_title):
    """True when a pre-colon head carries no event identity of its own."""
    lowered = main_title.strip().lower()
    if lowered in _GENERIC_CORE_TITLE_HEADS:
        return True
    return normalize_name_for_dedup(main_title) in _GENERIC_CORE_TITLE_HEADS


def extract_core_title(name):
    """
    Extract the core title by removing common presenter prefixes and subtitles.

    Examples:
    - "Manhattan Theatre Club Presents The Monsters" -> "The Monsters"
    - "The Monsters: a Sibling Love Story" -> "The Monsters"
    - "Lincoln Center Presents: Jazz at Midnight" -> "Jazz at Midnight"
    - "[member-only] Sewing Class" -> "Sewing Class"
    - "FIDO Coffee Bark" -> "Coffee Bark"
    """
    # First strip common prefixes
    result = strip_common_prefixes(name)

    # Common presenter patterns to remove
    # The \b after each marker is load-bearing: without it the pattern matches
    # INSIDE a longer word, so "Tax Preparation Presentation" lost everything up
    # to "Present" and returned the core "ation" — which the containment tier
    # then found inside "English Conversation Group" and merged two unrelated BPL
    # programs. Likewise "FOSSS Guided Music Production Session: Beginner" ->
    # "Session". Regression 2026-08-17.
    presenter_patterns = [
        r'^.+?\s+presents?\b\s*:?\s*',       # "X Presents: " or "X Present "
        r'^.+?\s+productions?\s*:\s*',       # "X Productions: " (colon required —
                                             # "Music Production Session" is a
                                             # title, not a presenter credit)
        r'^hosted\s+by\s+.+?:\s*',           # "Hosted by X: " (requires colon)
    ]

    for pattern in presenter_patterns:
        result = re.sub(pattern, '', result, flags=re.IGNORECASE)

    # Remove subtitles after colon (but keep if main title is too short or a
    # generic delivery/category word). "Online: <subtitle>" must not collapse
    # to "Online", because the substring check downstream would then match any
    # title containing the word "online".
    if ':' in result:
        parts = result.split(':', 1)
        main_title = parts[0].strip()
        if len(main_title) >= 5 and not _is_generic_core_head(main_title):
            result = main_title

    return result.strip()


# Lineup markers ("ft:", "feat:", etc.) introduce a per-occurrence cast rather
# than a distinct sub-event, so a colon right after one is NOT a subtitle break.
_LINEUP_MARKERS = {'ft', 'feat', 'featuring', 'w', 'with', 'presents', 'present'}


def _ordered_significant_words(name):
    """Like get_significant_words but preserves order (for prefix comparison)."""
    return _significant_tokens(name)


def _split_on_subtitle_colon(name):
    """Return (head, subtitle) split on a genuine "Head: Subtitle" colon, or None.

    Only a *clean top-level* colon counts. We skip colons that are:
    - inside parentheses/brackets/quotes (e.g. "(2hr:Harlem:Lenox)")
    - part of a clock time (digit:digit, e.g. "10:00am")
    - immediately preceded by a lineup marker (e.g. "ft:", "feat:")
    """
    depth = 0
    openers = {'(': ')', '[': ']', '{': '}'}
    closers = {')', ']', '}'}
    for i, ch in enumerate(name):
        if ch in openers:
            depth += 1
        elif ch in closers:
            depth = max(0, depth - 1)
        elif ch == ':' and depth == 0:
            prev_char = name[i - 1] if i > 0 else ''
            next_char = name[i + 1] if i + 1 < len(name) else ''
            # Clock time like 10:00 — digit on both immediate sides.
            if prev_char.isdigit() and next_char.isdigit():
                continue
            head, subtitle = name[:i].strip(), name[i + 1:].strip()
            if not head or not subtitle:
                return None
            last_word = re.sub(r'[^a-z]', '', head.split()[-1].lower()) if head.split() else ''
            if last_word in _LINEUP_MARKERS:
                continue
            return head, subtitle
    return None


def _bare_name_vs_distinct_subtitle(bare, specific):
    """Detect a bare/umbrella name being loosely matched against a more specific
    "Head: Subtitle" sibling that it should NOT merge with.

    Fires only when ALL of the following hold:
    - `specific` has a clean subtitle colon and `bare` has no such colon
    - `bare` matches the head LOOSELY (substring or word-subset) but NOT exactly
    - `bare` shares no significant words with the subtitle

    This blocks a short umbrella name (e.g. "DanceAfrica") from absorbing a
    distinct sub-event ("BAM DanceAfrica 2026: Visual Art | Sanaa Gateja") whose
    subtitle carries the distinguishing content. It deliberately leaves the
    common legitimate case intact — when the bare name EQUALS the head (e.g.
    "The Monsters" vs "The Monsters: a Sibling Love Story") it is the same event.
    """
    split = _split_on_subtitle_colon(specific)
    if split is None or _split_on_subtitle_colon(bare) is not None:
        return False
    head, subtitle = split

    # The subtitle must carry real distinguishing content (>=2 significant words)
    # to count as a distinct sub-event. A one-word tagline ("Constance: A
    # Confession") is just a fuller title of the same event, so don't split it —
    # that structure is otherwise indistinguishable from "<presenter> <core>:
    # <sub-event>" by name alone, and over-firing would create duplicate events.
    if len(_subtitle_content_words(subtitle)) < 2:
        return False

    nbare = normalize_name_for_dedup(bare)
    nhead = normalize_name_for_dedup(head)
    # Bare name equal to the head => same event, not a false positive.
    if nbare == nhead:
        return False

    # If the bare name is a leading prefix of the full specific name, the
    # specific name is just a longer/fuller title of the SAME event (e.g.
    # "MOCA TALKS with Madelyn Postman" vs "MOCA TALKS with Madelyn Postman
    # Staring into the Sun: Stories ..."), not an umbrella absorbing a distinct
    # sub-event. The umbrella case has the shared token embedded mid-name
    # ("DanceAfrica" inside "BAM DanceAfrica 2026: ...").
    bare_ordered = _ordered_significant_words(bare)
    specific_ordered = _ordered_significant_words(specific)
    if len(bare_ordered) >= 2 and specific_ordered[:len(bare_ordered)] == bare_ordered:
        return False

    bare_words = get_significant_words(bare)
    head_words = get_significant_words(head)
    loose_head_match = (
        (len(nbare) >= 5 and len(nhead) >= 5 and nbare in nhead)
        or (bare_words and head_words and bare_words.issubset(head_words))
    )
    if not loose_head_match:
        return False

    # If the bare name references the subtitle at all, it's plausibly the same
    # specific event described two ways — don't treat as a false positive.
    if bare_words & get_significant_words(subtitle):
        return False

    return True


# A private booking is never the public class it is booked on. Studios that take
# private parties publish them in the same feed with the class title appended
# ("Private Party - Ryan W. / NYU - Starry Night Over Empire State Building",
# w1190 Painting Lounge), so the public name is a literal SUBSTRING of the
# private one and every containment tier fuses them — putting a stranger's
# private booking's dates on a public class. The marker is the identity.
_PRIVATE_BOOKING_RE = re.compile(
    r'\b(?:private\s+(?:part(?:y|ies)|events?|bookings?|class(?:es)?|groups?|sessions?|lessons?)'
    r'|buyouts?|corporate\s+(?:events?|part(?:y|ies)|bookings?))\b'
)


# Spelled-out installment numbers, canonicalized to digits so "Session One" and
# "Session 1" stay the same session.
_SPELLED_NUMBERS = {
    'one': '1', 'two': '2', 'three': '3', 'four': '4', 'five': '5', 'six': '6',
    'seven': '7', 'eight': '8', 'nine': '9', 'ten': '10', 'eleven': '11', 'twelve': '12',
}


# Skill-level words. A class series published one row per level ("High Beginner
# Level English Conversation Classes: We Speak NYC" vs "Intermediate Level ...")
# differs by exactly ONE token out of seven, so every ratio tier — and the 75%
# asymmetric-containment tier in particular — reads the siblings as one event and
# fuses two different classes (regression 2026-08-17, NYPL/BPL "We Speak NYC").
# The level word IS the identity of such a listing, the same way "Men's"/"Women's"
# is for a sport.
_LEVEL_WORDS_RE = re.compile(
    r'\b(beginner|beginners|beginning|intermediate|advanced|novice|basics?|introductory|intro|expert)\b'
)
# Spelling variants of ONE level must canonicalize together, or the guard splits
# a listing from itself ("Computer Basics" vs BPL's "Computer Basic").
_LEVEL_CANONICAL = {
    'beginners': 'beginner', 'beginning': 'beginner',
    'basics': 'basic', 'introductory': 'intro',
}


def _level_words(norm):
    return set(_LEVEL_CANONICAL.get(w, w) for w in _LEVEL_WORDS_RE.findall(norm))


def _level_variant_mismatch(norm1, norm2):
    """Two names that each name a skill LEVEL, and name different ones.

    Requires a level word on BOTH sides: a bare "Excel Class" against "Excel
    Class: Advanced" is the ordinary fuller-title shape and must still merge.
    Subset relations are also allowed through ("Advanced Beginner Ballet" vs
    "Beginner Ballet" is one listing described twice), so only a genuine
    disagreement — beginner vs intermediate — blocks the match.
    """
    levels1 = _level_words(norm1)
    levels2 = _level_words(norm2)
    if not (levels1 and levels2):
        return False
    return not (levels1 <= levels2 or levels2 <= levels1)


# "Beginner III", "Intermediate 1", "Advanced Two": a number right after a skill
# word is a level as well (2026-12-26). All 12 events that held two of these held
# different courses, each with its own page (YIVO's Yiddish courses: "Beginner
# IV" on the "Beginner I" row). A Roman numeral must be uppercase, a count is not
# a level ("Beginner 6 Week Course") and neither is "Beginners One-on-One".
_SKILL_NUMBER_RE = re.compile(
    r'\b(?:beginners?|beginning|elementary|intermediate|advanced)\s+'
    r'((?-i:[IVX]{1,4})|[1-9]|' + '|'.join(_SPELLED_NUMBERS) + r")(?![\w:’'-]|\.\d"
    r'|\s*(?:weeks?|wks?|days?|sessions?|class(?:es)?|months?|hours?|hrs?|parts?|years?|yrs?|[ap]m|x|people)\b)',
    re.I)


@functools.lru_cache(maxsize=131072)
def _explicit_numbered_level(name):
    """One singular numeric level, without interpreting combined/range labels.

    Parse before punctuation normalization so Level 1/2 cannot become Level 1.
    Bare numbers, grades, floors, plural levels and open-ended levels are outside
    this rule. A missing label never establishes a conflicting skill level.
    Roman levels count too: MCPL's "English Class: Basic - Level II" vs
    "... Level I" (BL62, 2026-10-23). So do spelled-out levels one..twelve:
    Magnet's "Musical Improv Level One Class Show" fused into "Level Two" (BL82).
    Half-levels are rungs of their own: Piel Canela's (w6086) "Salsa On2 Level
    3.5" and "Level 2.5" fused into "Level 1" (BL25, 2026-11-17), so "N.5" is a
    level distinct from N and N+1. Any other decimal stays unparsed.
    A title without the word "level" may number its skill word instead
    (`_SKILL_NUMBER_RE`).
    """
    words = '|'.join(_SPELLED_NUMBERS)
    matches = list(re.finditer(r'\blevel\s*(\d{1,2}(?:\.5)?|[ivx]{1,5}|' + words + r')(?!\w|\.\d)',
                               name or '', re.I))
    if not matches and not re.search(r'\blevels?\b', name or '', re.I):
        matches = list(_SKILL_NUMBER_RE.finditer(name or ''))
    if len(matches) != 1 or re.search(r'\blevels\b', name or '', re.I):
        return None
    match = matches[0]
    tail = name[match.end():]
    if re.match(r'\s*[\[(]?\s*(?:\+|(?:[/&,–—-]|\b(?:and|or|to|through)\b)\s*'
                r'(?:(?:level\s*)?(?:\d|[ivxlcdm]+\b|(?:' + words + r')\b)|up\b|above\b|higher\b))',
                tail, re.I):
        return None
    if match[1].isdigit():
        return int(match[1])
    if match[1].endswith('.5'):
        return int(match[1][:-2]) + 0.5
    number = _ordinal_number(match[1].lower())
    return int(number) if number else None


# ── Graded skill programs (2026-11-08) ────────────────────────────────────────
# A court/studio calendar publishes one listing per skill tier, rating floor
# and format, all concurrent at one venue: "Intermediate Level 2 DUPR-Logged
# Open Play 3.25+", "Intermediate Level 1 DUPR-Logged Open Play 3.0+", "High
# Intermediate DUPR-Logged Open Play 3.5+", "Intermediate Open Play with Prizes
# 3.25+", "Developing Intermediate Open Play 2.75+", "Intermediate / Advanced
# Open Play". Every name tier and same_capture_names_related read them as one
# event: a rating floor normalizes to "3 25" and both halves are dropped as
# short tokens, `_level_variant_mismatch` lets a SUBSET of level words through
# ({intermediate} vs {intermediate, advanced}), and "Level N" is the only
# numbered level. The w5278 rows fused eight such series; the 11-08 repair
# split them (decisions.md "Velto series splits 2026-11-08"). Price tiers of
# one session ("$5 / $15 / $20 Beginner / Advanced Beginner Open Play") carry
# none of these marks and still fold.
_SKILL_RATING_RE = re.compile(r'(?<![\d.$])(\d\.\d{1,2})\s*\+')
_SKILL_TIER_RE = re.compile(
    r'\b(?:(developing|high|low|upper|lower|advanced)[\s-]+)?'
    r'(beginners?|beginning|intermediate|advanced|novice)\b')
# Grade modifiers that name another tier of the same base word. "Advanced
# Beginner" is deliberately not one: "Advanced Beginner Ballet" vs "Beginner
# Ballet" is one listing described twice (test_merger level cases).
_SKILL_GRADE_MODIFIERS = frozenset({'developing', 'high', 'low', 'upper', 'lower'})
# Session formats of a graded program: a rated (DUPR-logged) session, a prize
# night, a clinic, a coached session and a social are different sign-ups.
_SKILL_FORMAT_MARKERS = (
    ('prizes', re.compile(r'\bprizes?\b')),
    ('dupr', re.compile(r'\bdupr\b')),
    ('clinic', re.compile(r'\bclinics?\b')),
    ('coach', re.compile(r'\bcoach(?:ed|es|ing)?\b')),
    ('social', re.compile(r'\bsocials?\b')),
)
_SKILL_PERIOD_RE = re.compile(
    r'\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)s?\b'
    r'|\b(weekend|weekday|late[\s-]night)s?\b')


def _skill_profile(name):
    """(tiers {(grade modifier or '', base)}, ratings, formats, periods) of a name."""
    low = (name or '').lower()
    tiers = set()
    for modifier, base in _SKILL_TIER_RE.findall(low):
        base = 'beginner' if base.startswith('beginn') else base
        tiers.add((modifier if modifier in _SKILL_GRADE_MODIFIERS else '', base))
    ratings = {float(r) for r in _SKILL_RATING_RE.findall(low)}
    formats = {key for key, pattern in _SKILL_FORMAT_MARKERS if pattern.search(low)}
    periods = {(day or span).replace('-', ' ').replace('  ', ' ')
               for day, span in _SKILL_PERIOD_RE.findall(low)}
    return tiers, ratings, formats, periods


def _skill_tiers_differ(name1, name2, _norm1=None, _norm2=None):
    """Two listings of a graded skill program that name different sessions.

    Fires only when both names are graded (a skill tier or a decimal rating floor
    such as "3.25+" on each side, or the same session formats on both), and then when:
    - both carry a rating floor and the floors differ (3.0+ vs 3.25+);
    - their tier bases are disjoint-ish, compound-aware ("Beginner / Advanced
      Beginner" is a beginner listing, not an "advanced" one; neither base set
      contains the other);
    - a base both share is graded differently ("Developing Intermediate" /
      "High Intermediate" vs plain "Intermediate");
    - a session format (DUPR-logged, prizes, clinic, coached, social) is on
      one side only or they differ;
    - both name a weekday/weekend/late-night slot and the slots differ
      ("Weekend Social …" vs "Friday Night Social …").
    A slot or rating on ONE side only is a fuller title and stays a match.
    """
    tiers1, ratings1, formats1, periods1 = _skill_profile(name1)
    tiers2, ratings2, formats2, periods2 = _skill_profile(name2)
    # A format word makes a pair graded only when both sides carry the same
    # formats ("Weekend Social …" vs "Friday Night Social …" then split on
    # the slot). Otherwise "Youth Basketball Clinic" vs "… Clinic with Coach
    # Dan" or "Social Security Clinic" vs "… Info Session" would be vetoed.
    if not (((tiers1 or ratings1) and (tiers2 or ratings2))
            or (formats1 and formats1 == formats2)):
        return False
    if ratings1 and ratings2 and ratings1 != ratings2:
        return True
    bases1 = {base for _m, base in tiers1}
    bases2 = {base for _m, base in tiers2}
    if bases1 and bases2:
        if not (bases1 <= bases2 or bases2 <= bases1):
            return True
        # A rated single-tier session is not the mixed-tier one around it:
        # "Advanced Open Play 4.0+" vs "Intermediate / Advanced Open Play".
        if bases1 != bases2 and ((bases1 < bases2 and ratings1)
                                 or (bases2 < bases1 and ratings2)):
            return True
        for base in bases1 & bases2:
            if ({m for m, b in tiers1 if b == base} != {m for m, b in tiers2 if b == base}):
                return True
    if formats1 != formats2:
        return True
    return bool(periods1) and bool(periods2) and periods1 != periods2


def _numbered_levels_differ(name1, name2):
    left, right = _explicit_numbered_level(name1), _explicit_numbered_level(name2)
    return left is not None and right is not None and left != right


def _level_markers_differ(name1, name2):
    """A numbered level ("Level 2") or a symbol-graded level ("Mat Pilates 🔥🔥",
    BL102) differs: the exact-name and URL tiers compare normalized names, which
    drop both the emoji and nothing else that would tell the levels apart."""
    return _numbered_levels_differ(name1, name2) or symbol_level_mismatch(name1, name2)


def _series_enumeration_mismatch(norm1, norm2):
    """One normalized name carries an "N of M" series-member marker and the
    other does not.

    A bare umbrella name ("Schmigadoon") must not absorb an enumerated member
    ("Schmigadoon! Producer's Picks [3 of 4]") via loose substring matching —
    the enumeration is precisely the signal that the longer name is one item of
    a set, not a fuller title of the same event. Operates on already-normalized
    names, where "[3 of 4]" has become "3 of 4". Member-vs-member cases (both
    enumerated) are left to the existing numbered-sequence checks and to the
    schedule/dedup layers, so this only fires on the umbrella-vs-member shape.
    """
    of_re = r'\b\d+\s+of\s+\d+\b'
    return bool(re.search(of_re, norm1)) != bool(re.search(of_re, norm2))


# A trailing date/enumeration suffix ("Joonbug Dusk 08/02", "Ambient Music
# (2/3)") is the house style on Resident Advisor and posh.vip promoter feeds and
# on multi-session class listings: the SAME series name is republished once per
# date with the date appended. `get_significant_words` keeps only tokens of 3+
# chars, so "08/02" normalizes to "08 02" and BOTH halves are dropped — the
# suffix was invisible to every name rule, and two listings differing ONLY by it
# looked identical. That is how event 167515 ("Joonbug Dusk") swallowed 5 RA
# listings that already had rows 167517-167520 of their own.
#
# Slash and dot forms only, and the dot form must be zero-padded MM.DD:
#  - a hyphen range ("Ages 12-16", "Free Community Basketball ... Ages 11-14") is
#    far more often an age/level band than a date on this corpus,
#  - unpadded dots would read "Vol. 2.5" as February 5th.
_TRAILING_DATE_RE = re.compile(
    r'(?:^|[\s\-–—|,:(\[])'
    r'(?:'
    r'(?P<m1>\d{1,2})/(?P<d1>\d{1,2})'   # 8/16, 08/02, (2/3)
    r'|(?P<m2>\d{2})\.(?P<d2>\d{2})'     # 06.12
    r')'
    r'(?:[/.]\d{2,4})?'                  # optional /YY, /YYYY, .YY year tail
    r'\s*[)\]]?\s*$'
)


def _trailing_date_token(name):
    """Return a canonical 'MMDD' when `name` ENDS in a date-like suffix, else None.

    Deliberately anchored to the end of the name: a date embedded mid-name
    ("9/11 Memorial Tour") is part of the title, not a per-night discriminator.
    A name that is nothing but a date returns None — there is no series name to
    discriminate within.
    """
    if not name:
        return None
    stripped = name.strip()
    match = _TRAILING_DATE_RE.search(stripped)
    if not match:
        return None
    if match.group('m1') is not None:
        month, day = int(match.group('m1')), int(match.group('d1'))
    else:
        month, day = int(match.group('m2')), int(match.group('d2'))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    if not stripped[:match.start()].strip():
        return None
    return '%02d%02d' % (month, day)


# ---------------------------------------------------------------------------
# is_false_positive: an OR over three families of discriminators. Every rule
# answers "these two similar-looking names are DIFFERENT events"; none can veto
# another, so the families and rows are order-independent.
#
#  * VALUE discriminators extract a comparable value from each normalized name
#    and fire when BOTH names carry one and they differ ("Set 1" vs "Set 2").
#  * FLAG discriminators fire when exactly ONE name carries the marker
#    ("Women's" vs not, "Fan Event" vs the regular run).
#  * PAIR predicates are the bespoke rules that need both names at once.
# ---------------------------------------------------------------------------

def _regex_value(pattern, flags=0, group=0):
    """Extractor: the matched text (or capture `group`) of `pattern`, else None."""
    rx = re.compile(pattern, flags)

    def extract(norm):
        m = rx.search(norm)
        return m.group(group) if m else None
    return extract


def _numbered_value(keyword):
    """Extractor for "<keyword> N" where N may be spelled out ("Session Two").

    Libraries and studios write "Session One" / "Session Two" (BPL's "First
    Five Years: Story and Play", w4) while sports write "Rounds 1 & 2";
    digits-only left those siblings merging on the shared series name.
    """
    rx = re.compile(rf'\b{keyword}s?\.?\s*(\d+|{"|".join(_SPELLED_NUMBERS)})\b', re.IGNORECASE)

    def extract(norm):
        m = rx.search(norm)
        if not m:
            return None
        return _SPELLED_NUMBERS.get(m.group(1).lower(), m.group(1))
    return extract


# Ordinal siblings: "<Series> Pgm 1" / "<Series> Pgm 2", "Session I" / "Session
# II", "Climate Imaginarium (Day 1)" / "(Day 2)". The names are equal length and
# differ by ONE token, so the 0.75 asymmetric-containment tier fused them
# (Anthology 242643, Film at Lincoln Center 263821, Baldwin PL 274424/274458/
# 274474, OHNY 226662/226663 — all 2026-10-06). The ordinal attached to a
# series label IS the identity; spelling variants of the same label and value
# ("Pgm 2" / "Program 2", "Session 1" / "Session One" / "Session I" / "First
# Session") fold to one (label, number) pair so they still match.
_ORDINAL_LABELS = {
    'pgm': 'program', 'pgms': 'program', 'program': 'program', 'programs': 'program',
    'programme': 'program', 'programmes': 'program',
    'session': 'session', 'sessions': 'session', 'day': 'day', 'days': 'day',
    'part': 'part', 'parts': 'part', 'pt': 'part', 'vol': 'vol', 'vols': 'vol',
    'volume': 'vol', 'volumes': 'vol', 'week': 'week', 'weeks': 'week',
    'night': 'night', 'nights': 'night', 'round': 'round', 'rounds': 'round',
    'episode': 'episode', 'episodes': 'episode', 'ep': 'episode',
    'chapter': 'chapter', 'chapters': 'chapter',
}
_MORE_SPELLED_NUMBERS = {
    'thirteen': '13', 'fourteen': '14', 'fifteen': '15', 'sixteen': '16',
    'seventeen': '17', 'eighteen': '18', 'nineteen': '19', 'twenty': '20',
}
_ORDINAL_WORDS = {
    w: str(i) for i, w in enumerate((
        'first', 'second', 'third', 'fourth', 'fifth', 'sixth', 'seventh',
        'eighth', 'ninth', 'tenth', 'eleventh', 'twelfth', 'thirteenth',
        'fourteenth', 'fifteenth', 'sixteenth', 'seventeenth', 'eighteenth',
        'nineteenth', 'twentieth'), start=1)
}
_ROMAN_VALUES = {'i': 1, 'v': 5, 'x': 10}
_ORDINAL_LABEL_RX = '|'.join(sorted(_ORDINAL_LABELS, key=len, reverse=True))
# "<label> <value>": arabic (1-3 digits, so "Fashion Week 2026" is a year, not
# an ordinal), Roman I-XX, or a spelled number. Not followed by another number
# or a meridiem — "Days 1 3" is a range, "Field Day 10 am" a clock time.
_LABEL_THEN_VALUE_RE = re.compile(
    rf'\b({_ORDINAL_LABEL_RX})\s+'
    rf'(\d{{1,3}}|(?=[ivx])x{{0,2}}(?:ix|iv|v?i{{0,3}})|'
    rf'{"|".join(list(_SPELLED_NUMBERS) + list(_MORE_SPELLED_NUMBERS))})\b'
    r'(?!\s*(?:\d{2}\s*)?[ap]\s*m\b)(?!\s+\d)'
)
# "<ordinal> <label>": "First Session", "2nd Night".
_VALUE_THEN_LABEL_RE = re.compile(
    rf'\b({"|".join(_ORDINAL_WORDS)}|\d{{1,2}}(?:st|nd|rd|th))\s+({_ORDINAL_LABEL_RX})\b'
)


def _ordinal_number(token):
    """'2' / 'ii' / 'two' / 'second' / '2nd' -> '2'; None when not a number."""
    if token.isdigit():
        return str(int(token))
    if token in _SPELLED_NUMBERS:
        return _SPELLED_NUMBERS[token]
    if token in _MORE_SPELLED_NUMBERS:
        return _MORE_SPELLED_NUMBERS[token]
    if token in _ORDINAL_WORDS:
        return _ORDINAL_WORDS[token]
    m = re.fullmatch(r'(\d{1,2})(?:st|nd|rd|th)', token)
    if m:
        return str(int(m.group(1)))
    if token and re.fullmatch(r'x{0,2}(?:ix|iv|v?i{0,3})', token):
        total = 0
        for i, ch in enumerate(token):
            val = _ROMAN_VALUES[ch]
            nxt = _ROMAN_VALUES[token[i + 1]] if i + 1 < len(token) else 0
            total += -val if val < nxt else val
        return str(total)
    return None


def _ordinal_labels(norm):
    """{label: {numbers}} for every ordinal series label in a normalized name."""
    found = {}
    for label, value in _LABEL_THEN_VALUE_RE.findall(norm):
        num = _ordinal_number(value)
        if num:
            found.setdefault(_ORDINAL_LABELS[label], set()).add(num)
    for value, label in _VALUE_THEN_LABEL_RE.findall(norm):
        num = _ordinal_number(value)
        if num:
            found.setdefault(_ORDINAL_LABELS[label], set()).add(num)
    return found or None


def _ordinal_labels_differ(a, b):
    """Same series label on both sides, with no number in common."""
    return any(label in b and nums.isdisjoint(b[label]) for label, nums in a.items())


def _clock_times(norm):
    """Every clock time in the name, canonicalized so "8pm" == "8:00pm".

    Bare hours matter: comedy clubs list the same show name at several
    showtimes ("Friday: Primetime Comedy 8pm / 10pm / 12am"), which are
    distinct ticketed events. Returns None when the name carries no time.
    """
    return frozenset(
        f'{int(h)}:{mn or "00"}{ap.lower()}'
        for h, mn, ap in re.findall(r'\b(\d{1,2})(?:\s*(\d{2}))?\s*(am|pm)\b', norm, re.IGNORECASE)
    ) or None


def _times_with_minutes(norm):
    """Minute-bearing times anywhere in the name ("9 00 pm" after normalization)."""
    return frozenset(re.findall(r'\b(\d{1,2}\s*\d{2}\s*(?:am|pm))\b', norm, re.IGNORECASE)) or None


def _meridiem_label(norm):
    """Explicit AM/PM session labels, including normalized A.M./P.M.

    A mixed AM/PM listing or an unlabeled title cannot establish a conflict.
    This must veto before core-title and ratio matching: retaining the short
    tokens alone still lets long otherwise-identical class names match.
    """
    labels = set(re.findall(r'\b([ap])\s*m\b', norm))
    return next(iter(labels)) if len(labels) == 1 else None


def _sequence_numbers(norm):
    """Standalone numbers between pipe/dash separators ("| 1 |" vs "| 2 |")."""
    return re.findall(r'(?:^|\|)\s*#?\s*(\d+)\s*(?:\||$)', norm) or None


def _opponents_differ(a, b):
    """Sports opponents ("vs X"): different unless one is a prefix/suffix of the other."""
    return a != b and a not in b and b not in a


def _ne(a, b):
    return a != b


_VALUE_DISCRIMINATORS = (
    # After normalization "6:00 PM" is "600 pm": different showtimes at the end.
    (_regex_value(r'\d{3,4}\s*(?:am|pm)$', re.IGNORECASE), _ne),
    (_regex_value(r'night\s*(\d+)', group=1), _ne),
    (_regex_value(r'ep(?:isode)?\.?\s*(\d+)', re.IGNORECASE, group=1), _ne),
    *((_numbered_value(kw), _ne)
      for kw in ('set', 'part', 'vol', 'volume', 'chapter', 'session', 'round')),
    # Pgm/Program/Day/Week/... with arabic, Roman or spelled ordinals.
    (_ordinal_labels, _ordinal_labels_differ),
    (_sequence_numbers, _ne),
    (lambda n: (lambda m: m.group(1).strip() if m else None)(
        re.search(r'vs\.?\s+(.+?)(?:\s*-|$)', n, re.IGNORECASE)), _opponents_differ),
    (_times_with_minutes, _ne),
    (_clock_times, _ne),
    (_meridiem_label, _ne),
)

# Word boundaries so "documentary" does not match "men". The optional trailing
# s is required because normalization DELETES apostrophes, so "Men's" arrives
# as the single token "mens"; "womens" cannot satisfy \bmens?\b.
_FLAG_DISCRIMINATORS = (
    re.compile(r'\bmens?\b').search,
    re.compile(r'\bwomens?\b').search,
    # An explicitly separate beginner-registration cohort must not disappear
    # into the returning-visitor program sharing its venue and dates.
    re.compile(r'\bbeginning instruction\b').search,
    lambda n: 'early' in n,   # Early vs Late sets
    lambda n: 'late' in n,
    # A fan event / fan first screening vs the film's regular run — a distinct,
    # separately ticketed showing on its own date (see _FAN_SHOWING_RE).
    _FAN_SHOWING_RE.search,
    # A private booking vs the public class it names (see _PRIVATE_BOOKING_RE).
    # Two private parties named the same way are left to the other rules.
    # Regression 2026-08-17 (w1190).
    _PRIVATE_BOOKING_RE.search,
)


def _explicit_attendance_mode(name):
    """Read only a terminal attendance label, never a program's subject."""
    match = re.search(
        r"(?:\(|\[|,|\s[-–—]\s)\s*(online|virtual|in[ -]person)\s*[)\]]?\s*$",
        name or '', re.IGNORECASE,
    )
    if not match:
        return None
    return 'online' if match.group(1).lower() in ('online', 'virtual') else 'in person'


def _attendance_modes_differ(name1, name2, _norm1, _norm2):
    mode1, mode2 = _explicit_attendance_mode(name1), _explicit_attendance_mode(name2)
    return bool(mode1 and mode2 and mode1 != mode2)


# Online and in-person listings of one program are separate events when they
# run at different times (fix1204, 2026-12-04). NYPL South Beach publishes "The
# Day Readers Book Club: Amity" (in person, 11:15am) and "The Night Readers
# Book Club: Amity" (online, 5pm) as two pages of one capture; the name tier
# merged them into 343769, so the in-person row carried an online slot and the
# Virtual tag. The tag audit met the same shape four weeks running (What Is A
# Doula? 10am online vs 11am in person, 333219). Titles alone cannot tell these
# from an afternoon and an evening showing of one film (one event, two slots,
# by design), so the guard reads each listing's DELIVERY, not its name:
# online when its location label names online delivery, its title carries an
# online label, or it carries a Virtual-family tag; in person otherwise; no
# verdict when its title or description says hybrid or both. A listing whose
# delivery differs from that of every source the candidate holds, and which
# shares no slot with it (same date and start, or one side untimed:
# `slots_agree`), does not join it. Same-slot pairs are one session with two
# ways to attend and still merge (The Jewish Museum's "Virtual JM Journeys" vs
# "JM Journeys", Dou Yoga's livestreamed classes, Half Hollow Hills' Zoom
# fitness), as does a candidate already holding both deliveries.
_ONLINE_DELIVERY_TAGS = frozenset(
    t.casefold() for t in ('Virtual', 'Online', 'Zoom', 'Live Stream', 'Livestream', 'Webinar',
                           'Online Learning', 'Online Talk', 'Virtual Tour', 'Virtual Yoga'))
_LEADING_ATTENDANCE_RE = re.compile(
    r'^[\W_]*(online|virtual|in\s*-?\s*person)\s*(?:[:\]\)|*]|\s[-–—]\s)', re.IGNORECASE)
_HYBRID_DELIVERY_RE = re.compile(
    r'\bhybrid\b'
    r'|\bin[\s-]*person\b[^.;\n]{0,20}(?:\band\b|&|\bor\b|\+|/)\s*(?:(?:on|via|by)\s+)?'
    r'(?:online|virtual|zoom|live\s*stream)'
    r'|\b(?:online|virtual|zoom|live\s*stream)\b[^.;\n]{0,20}(?:\band\b|&|\bor\b|\+|/)\s*in[\s-]*person\b',
    re.IGNORECASE)


def _title_attendance_mode(name):
    """An attendance label at either end of a title ("[in-person] X", "X - Online")."""
    match = _LEADING_ATTENDANCE_RE.match(name or '')
    if match:
        return 'online' if match.group(1).lower() in ('online', 'virtual') else 'in person'
    return _explicit_attendance_mode(name)


def listing_delivery(name, location_name, description, tags):
    """'online', 'in person', or None (hybrid / both) for one listing."""
    if _HYBRID_DELIVERY_RE.search(f"{name or ''} {location_name or ''} {description or ''}"):
        return None
    titled = _title_attendance_mode(name)
    if titled:
        return titled
    if virtual_tags_for_location(location_name):
        return 'online'
    if any((tag or '').casefold() in _ONLINE_DELIVERY_TAGS for tag in tags or ()):
        return 'online'
    return 'in person'


def delivery_conflict(incoming, candidate_deliveries, incoming_slots, candidate_slots):
    """True when a listing must not join a candidate of the other delivery."""
    if incoming is None or not candidate_deliveries:
        return False
    if len(candidate_deliveries) != 1 or incoming in candidate_deliveries:
        return False
    if next(iter(candidate_deliveries)) is None:
        return False
    return not slots_agree(incoming_slots, candidate_slots)


def _trailing_dates_differ(name1, name2, norm1, norm2):
    """Two listings that differ only by a trailing date suffix are different
    nights of one series, never the same event. Fires only when BOTH names carry
    a suffix: a bare series name ("Joonbug Dusk") against a dated listing
    ("Joonbug Dusk 08/02") is the ordinary fuller-title shape and still merges —
    the merger requires an overlapping date there anyway, so a bare name can
    only absorb the night it actually shares dates with, while two dated
    siblings by construction name two different nights."""
    date1 = _trailing_date_token(name1)
    date2 = _trailing_date_token(name2)
    return bool(date1 and date2 and date1 != date2)


_PARENT_EVENT_MEETUP_RE = re.compile(
    r'\b(?:tour|concert|festival|convention)\s+meet\s*ups?\b'
)
_MEETUP_RE = re.compile(r'\bmeet\s*ups?\b')
_QUOTED_TITLE_WITH_SUFFIX_RE = re.compile(
    r'^\s*["“](.+?)["”]\s*(\([^()]+\))\s*$'
)


def _parent_event_meetup_differs(_name1, _name2, norm1, norm2):
    """A named event's meetup is not the event it is organized around.

    Keep this narrower than a general meetup/afterparty flag: "Crux Queer
    Femme" and "Crux Queer Femme Meetup" describe the same gathering. Require
    an explicit compound such as "Tour Meetup" on one side and no meetup
    label on the other. Two descriptions of the meetup may still match.
    """
    return bool(
        (_PARENT_EVENT_MEETUP_RE.search(norm1) and not _MEETUP_RE.search(norm2))
        or (_PARENT_EVENT_MEETUP_RE.search(norm2) and not _MEETUP_RE.search(norm1))
    )


def _quoted_titles_differ(name1, name2, _norm1, _norm2):
    """Identical parenthetical metadata must not outvote distinct quoted titles.

    Painting-class feeds put duration/branch metadata after the quoted subject.
    The metadata's colon can also fool core-title extraction. Only compare this
    exact shared-suffix shape; unquoted names and different suffixes retain the
    existing rules. A word-subset title is an abbreviation, not a disagreement.
    """
    left = _QUOTED_TITLE_WITH_SUFFIX_RE.fullmatch(name1)
    right = _QUOTED_TITLE_WITH_SUFFIX_RE.fullmatch(name2)
    if not left or not right:
        return False
    if normalize_name_for_dedup(left[2]) != normalize_name_for_dedup(right[2]):
        return False
    words1 = get_significant_words(left[1], stem=True)
    words2 = get_significant_words(right[1], stem=True)
    return bool(words1 - words2 and words2 - words1)


def _pipe_program_titles_differ(name1, name2, _norm1, _norm2):
    """A shared series suffix must not outweigh unrelated program titles.

    Only cover one pipe, with optional surrounding whitespace, and the same
    suffix on both sides. Multiple pipes commonly separate changing concert
    lineups; overlapping head words may be abbreviations or fuller titles.
    Leave both to the existing matcher.
    """
    left = re.fullmatch(r'([^|]+?)\s*\|\s*([^|]+)', name1)
    right = re.fullmatch(r'([^|]+?)\s*\|\s*([^|]+)', name2)
    if not left or not right:
        return False
    if normalize_name_for_dedup(left[2]) != normalize_name_for_dedup(right[2]):
        return False
    if len(get_significant_words(left[2])) < 2:
        return False
    # A possessive/presenter prefix can credit the same show differently:
    # "Kenneth Gartman's | Gotta Sing ..." / "Musical Theatre Pros | ...".
    if any(re.search(r"(?:['’]s|presents?|productions?)\s*:?\s*$|^\s*hosted\s+by\b",
                     head, re.IGNORECASE) for head in (left[1], right[1])):
        return False
    words1 = get_significant_words(left[1], stem=True)
    words2 = get_significant_words(right[1], stem=True)
    # Generic format labels can be alternate descriptions, not distinct titles
    # ("Lecture | ..." / "Talk | ..."). Ambiguity keeps the existing behavior.
    for labels in (
            ('talk', 'lecture', 'discussion', 'conversation', 'presentation',
             'panel', 'symposium', 'roundtable'),
            ('exhibit', 'exhibition', 'installation', 'display'),
            ('film', 'movie', 'screening'),
            ('opening', 'reception', 'preview')):
        stems = {stem_word(label) for label in labels}
        if words1 & stems and words2 & stems:
            return False
    return bool(words1 and words2 and words1.isdisjoint(words2))


def _festival_program_titles_differ(name1, name2, _norm1, _norm2):
    """Keep separately titled festival programs apart despite a shared suffix.

    Dash-separated text is often status, credit or format metadata. Only extend
    the pipe rule to an explicit shared festival suffix and one spaced dash;
    leave ambiguous multi-part names and status prefixes to existing matching.
    """
    parts = [re.split(r'\s+[-–—]\s+', name) for name in (name1, name2)]
    if any(len(p) != 2 or '|' in ''.join(p) for p in parts):
        return False
    if not all(re.search(r'\bfestival\b', p[1], re.IGNORECASE) for p in parts):
        return False
    if any(re.fullmatch(
            r'sold\s*out|new\s+date|rescheduled|postponed|cancell?ed|updated|'
            r'on\s+sale|tickets?(?:\s+available)?', p[0].strip(), re.IGNORECASE)
           for p in parts):
        return False
    return _pipe_program_titles_differ(
        ' | '.join(parts[0]), ' | '.join(parts[1]), '', '')


# A season listing names a TEAM and then its sport: "New York Giants Football"
# vs "New York Jets Football" share 3 of 4 words, which clears the 0.75
# asymmetric-containment tier, and both teams play at the same stadium over the
# same season envelope — so the Jets page merged into the Giants event
# (NYC Tourism w3524, ev252897, 2026-10-01). The one substituted token before
# the shared sport word IS the identity. Kept to a trailing sport noun on
# purpose: the general "one proper noun swapped before a shared suffix" shape
# flipped 67 existing event_sources pairs, half of them name variants of one
# event; this form flipped exactly 1 (the bug) of 39,342.
_TEAM_SPORT_SUFFIXES = frozenset({
    'football', 'basketball', 'baseball', 'hockey', 'soccer', 'softball',
    'lacrosse', 'volleyball', 'rugby', 'cricket',
})


def _team_names_differ(name1, name2, _norm1, _norm2):
    """'<Prefix> <Team A> <Sport>' vs '<Prefix> <Team B> <Sport>'."""
    words1 = _ordered_significant_words(name1)
    words2 = _ordered_significant_words(name2)
    if len(words1) != len(words2) or len(words1) < 2:
        return False
    if words1[-1] != words2[-1] or words1[-1] not in _TEAM_SPORT_SUFFIXES:
        return False
    if words1[:-2] != words2[:-2]:
        return False
    team1, team2 = words1[-2], words2[-2]
    if team1 == team2 or stem_word(team1) == stem_word(team2):
        return False
    from difflib import SequenceMatcher
    # A spelling variant of one team ("Metz"/"Mets") is not a different team.
    return SequenceMatcher(None, team1, team2).ratio() < 0.75


# A placeholder lineup tail names nobody: "+ Special Guests TBA", ": Special
# Guest", "w/ DJs TBA", "Lineup TBD". RA titles a night by its headliner plus
# that tail, so two different parties at one club ("Youngins: Special Guests
# TBA" 10/24, "señoritajuicy + Special Guests TBA" 10/25, distinct RA ids)
# shared three of four significant words and cleared the asymmetric
# containment tier (BL43b, Jupiter Disco 264934).
_PLACEHOLDER_LINEUP_TAIL_RE = re.compile(
    r'(?:\s*(?:[:+&|,/-]|\bw/|\bwith\b|\band\b|\bplus\b|\bfeat\b\.?|\bft\b\.?))*\s*'
    r'(?:(?:very\s+)?special\s+guests?(?:\s+(?:tba|tbd|to\s+be\s+announced))?'
    r'|(?:more\s+|guests?\s+|lineup\s+|line-up\s+|djs?\s+|artists?\s+)?'
    r'(?:tba|tbd|to\s+be\s+announced))'
    r'\s*[.!)\]]*\s*$',
    re.IGNORECASE)


def _strip_placeholder_lineup_tail(name):
    return _PLACEHOLDER_LINEUP_TAIL_RE.sub('', name or '').strip()


def _placeholder_lineup_differs(name1, name2, _norm1=None, _norm2=None):
    """Headliner names sharing nothing but a placeholder lineup tail.

    Fires only when at least one name carries the tail, both names keep a
    remainder once it is stripped, and the remainders share no significant
    (stemmed) word: "Youngins" vs "señoritajuicy" differ, "Youngins: Special
    Guests TBA" vs "Youngins" do not.
    """
    core1 = _strip_placeholder_lineup_tail(name1)
    core2 = _strip_placeholder_lineup_tail(name2)
    if core1 == (name1 or '').strip() and core2 == (name2 or '').strip():
        return False
    words1 = get_significant_words(core1, stem=True)
    words2 = get_significant_words(core2, stem=True)
    return bool(words1) and bool(words2) and not (words1 & words2)


# A venue that duplicates a calendar card for a new event and never renames it
# publishes "Copy of <original title>" (Gladys Books & Wine w994: "Copy of I DO
# the Bending Live Podcast Recording!" is an Oct 31 Halloween party, the
# original an Oct 30 podcast taping; BL47, e284959). The title is a placeholder,
# so name similarity says nothing; a different date says it is another event.
_COPIED_CARD_RE = re.compile(r'^\s*copy\s+of\s+\S', re.IGNORECASE)


def copied_card_differs(name1, name2, dates1, dates2):
    """Exactly one title is a "Copy of …" card and the two share no start date.

    `dates1` / `dates2` are the start dates (ISO strings or dates) of each side.
    Two "Copy of X" titles, or a copy listed on the original's own date, carry
    no verdict; nor does a side without dates.
    """
    if bool(_COPIED_CARD_RE.match(name1 or '')) == bool(_COPIED_CARD_RE.match(name2 or '')):
        return False
    starts1 = {str(d) for d in dates1 or () if d}
    starts2 = {str(d) for d in dates2 or () if d}
    return bool(starts1) and bool(starts2) and not (starts1 & starts2)


# ── Weekday-sibling series (2026-11-16) ──────────────────────────────────────
# Promoters run one party per night under weekday-named titles. "Friday Nights
# @ PETITE NYC" vs "Saturday Nights @ PETITE NYC" and "Loosie's Saturday NYC"
# vs "Loosie's Sunday Service NYC" (mtsproductions w4947) were similar enough
# to fuse once the sibling row was archived (ce 1759711 -> 326506, ce 1784600
# -> 330064). Two names that BOTH spell out weekdays, with no weekday in
# common, are different events. Full day names only ("Sat Nam" yoga, "Sun
# Ra"), a spelled-out range ("Thursday-Saturday") counts every day in it, and
# a name listing several days ("Friday & Saturday Nights") keeps matching each
# of them. Replay 2026-11-16 over 60 days of links (33,976 source titles that
# differ from their event's name): 10 pairs refused, all distinct series
# (Cafe Wha? Friday vs Saturday Set 2, Bartel-Pritchard Sunday vs Wednesday
# Greenmarket, Beer Garage Tuesday vs Thursday Trivia, w4947 party nights).
_WEEKDAY_NAMES = ('monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday',
                  'sunday')
_WEEKDAY_WORD = r'(monday|tuesday|wednesday|thursday|friday|saturday|sunday)s?'
_WEEKDAY_WORD_RE = re.compile(r'\b' + _WEEKDAY_WORD + r'\b')
_WEEKDAY_RANGE_RE = re.compile(r'\b' + _WEEKDAY_WORD + r'\s*(?:-|–|—|to|through|thru|till|until)\s*'
                               + _WEEKDAY_WORD + r'\b')


def _named_weekdays(name):
    """Weekdays a title spells out, ranges expanded ("Thursday-Saturday")."""
    low = (name or '').lower()
    days = set(_WEEKDAY_WORD_RE.findall(low))
    for first, last in _WEEKDAY_RANGE_RE.findall(low):
        i, j = _WEEKDAY_NAMES.index(first), _WEEKDAY_NAMES.index(last)
        for step in range((j - i) % 7 + 1):
            days.add(_WEEKDAY_NAMES[(i + step) % 7])
    return days


def _weekday_series_differ(name1, name2, _norm1=None, _norm2=None):
    """Both titles name weekdays and share none (see the block comment above)."""
    days1, days2 = _named_weekdays(name1), _named_weekdays(name2)
    return bool(days1) and bool(days2) and not (days1 & days2)


# A volunteer role is not the event it staffs, nor another role of it (fix1204,
# 2026-12-04). NYRR w6094 publishes one row per job, "<race> - Volunteers:
# <role>", on a page beside the race's own. The containment tiers read every
# role as the bare race ("NYRR Midnight Run" took Bag Check, Post-Race Amenities
# and three more, cr 147067 onward, carrying their 10pm shift times as race
# occurrences), and the website fallback put Gridiron's Bag Check, Course
# Marshal and Fluid Station on its Ambassador row 322092. A title whose
# "Volunteer(s)" label is followed by a separator and a role
# ("…Volunteers: Bag Check", "Teen Volunteer: Book Buddies", "Open Run
# Volunteers — Astoria Park") differs from a title with no volunteer word at
# all, and from another such title naming a different role. Volunteer wording
# without a role ("Winterfest Volunteers", "Volunteer Day: Leaf No Trace") is
# untouched.
_VOLUNTEER_ROLE_RE = re.compile(
    r'^(?P<head>.*?)\bvolunteers?\s*(?::|\s[-–—|]|[–—|])\s*(?P<role>\S.*)$', re.IGNORECASE)
_VOLUNTEER_WORD_RE = re.compile(r'\bvolunteer(?:s|ing|ed)?\b', re.IGNORECASE)


_ROLE_TAIL_RE = re.compile(r'\s+[-–—|]\s+|\s*[(:\[]')


def volunteer_role(name):
    """The normalized role a "<…> Volunteers: <role>" title names, else None.

    A tail after a further separator is the role's tagline, not another role
    ("Patio Planners - Night Market Decor", "Leaders in Training (NO +1)").
    "Course Marshal North" vs "Course Marshal" has no separator: two roles.
    """
    match = _VOLUNTEER_ROLE_RE.match(name or '')
    if match is None:
        return None
    role = match.group('role')
    cut = _ROLE_TAIL_RE.search(role)
    if cut is not None and cut.start() > 0:
        role = role[:cut.start()]
    return normalize_name_for_dedup(role) or None


def _volunteer_roles_differ(name1, name2, _norm1=None, _norm2=None):
    """See the block comment above."""
    role1, role2 = volunteer_role(name1), volunteer_role(name2)
    if role1 and role2:
        return role1 != role2
    if role1:
        return not _VOLUNTEER_WORD_RE.search(name2 or '')
    if role2:
        return not _VOLUNTEER_WORD_RE.search(name1 or '')
    return False


# ── Painting medium (BL25 (e), 2026-12-04) ───────────────────────────────────
# A studio's beginner classes differ only by the medium: w6356 lists "Beginners
# Oil Painting Class (…W. 72…)", "Beginners Watercolor Painting Class (…)" and
# "Acrylic Painting Class for Total Beginners (…)" as three ticketed series.
# Every ratio tier reads them as one title. Two names that each state a medium
# and share none name two classes; a name that adds a medium to the other's
# ("Oil & Acrylic Painting" vs "Oil Painting") is a fuller title and stays a
# match, and so does a name with no medium at all. The medium must sit in an
# art-making title (paint/draw/sketch/class/workshop …), so "Olive Oil
# Tasting" never reads as a medium.
_MEDIUM_PATTERNS = (
    ('oil pastel', re.compile(r'\boil\s+pastels?\b')),
    ('soft pastel', re.compile(r'\bsoft\s+pastels?\b')),
    ('watercolor', re.compile(r'\bwater\s*colou?rs?\b')),
    ('acrylic', re.compile(r'\bacrylics?\b')),
    ('gouache', re.compile(r'\bgouache\b')),
    ('encaustic', re.compile(r'\bencaustics?\b')),
    ('tempera', re.compile(r'\btempera\b')),
    ('charcoal', re.compile(r'\bcharcoal\b')),
    ('oil', re.compile(r'\boils?\b(?!\s+pastel)')),
    ('pastel', re.compile(r'(?<!oil )(?<!soft )\bpastels?\b')),
)
_ART_MAKING_RE = re.compile(
    r'\b(?:paint\w*|draw\w*|sketch\w*|class(?:es)?|workshops?|studio|lessons?|course|'
    r'portrait\w*|landscape\w*|still\s+life|plein\s+air)\b')


def _painting_media(norm):
    if not norm or not _ART_MAKING_RE.search(norm):
        return frozenset()
    return frozenset(label for label, pattern in _MEDIUM_PATTERNS if pattern.search(norm))


def _painting_media_differ(name1, name2, norm1=None, norm2=None):
    """True when both titles state a painting/drawing medium and share none."""
    norm1 = norm1 if norm1 is not None else normalize_name_for_dedup(name1 or '')
    norm2 = norm2 if norm2 is not None else normalize_name_for_dedup(name2 or '')
    media1, media2 = _painting_media(norm1), _painting_media(norm2)
    return bool(media1) and bool(media2) and not (media1 & media2)


_PAIR_DISCRIMINATORS = (
    _attendance_modes_differ,
    _trailing_dates_differ,
    _parent_event_meetup_differs,
    _quoted_titles_differ,
    _pipe_program_titles_differ,
    _festival_program_titles_differ,
    # Bare/umbrella name vs a distinct "Head: Subtitle" sibling (both orderings,
    # since the bare name may be either argument).
    lambda n1, n2, _a, _b: (_bare_name_vs_distinct_subtitle(n1, n2)
                            or _bare_name_vs_distinct_subtitle(n2, n1)),
    # Umbrella name vs an enumerated "N of M" series member (the colon-less
    # cousin of the bare/subtitle case): "Schmigadoon" vs "Schmigadoon!
    # Producer's Picks [3 of 4]". Regression 2026-06-24.
    lambda _1, _2, norm1, norm2: _series_enumeration_mismatch(norm1, norm2),
    # Sibling class listings that differ only by skill level. Regression
    # 2026-08-17 (NYPL/BPL "We Speak NYC" English conversation classes).
    lambda _1, _2, norm1, norm2: _level_variant_mismatch(norm1, norm2),
    # Same sport, different team. Regression 2026-10-01 (Giants/Jets).
    _team_names_differ,
    # Different headliners + one shared "Special Guests TBA". BL43b.
    _placeholder_lineup_differs,
    # Graded skill sessions: tier, rating floor, format or slot (2026-11-08).
    _skill_tiers_differ,
    # Weekday-sibling series: "Friday Nights @ X" vs "Saturday Nights @ X".
    _weekday_series_differ,
    # A volunteer role vs the event it staffs or another role (fix1204).
    _volunteer_roles_differ,
    # Oil vs watercolor vs acrylic classes of one studio (BL25 (e)).
    _painting_media_differ,
)


def is_false_positive(name1, name2):
    """
    Check if two "similar" names are actually different events.
    Returns True if they should NOT be merged.

    Catches cases where names share words but refer to distinct events:
    - Men's vs Women's sports
    - Different showtimes (6:00 PM vs 8:00 PM, anywhere in name)
    - Early vs Late sets
    - Different episode numbers
    - Different set/part/volume numbers (Set 1 vs Set 2)
    - Different trailing date suffixes ("... 08/02" vs "... 08/16")
    - A cinema "Fan Event" / "Fan First Screening" vs the film's regular run
    - Different sports opponents
    - A bare/umbrella name vs a more specific "Head: Subtitle" sibling

    The rules live in the three discriminator tables above.
    """
    if (_screening_versions_differ(name1, name2)
            or _numbered_levels_differ(name1, name2)
            or game_program_variant_mismatch(name1, name2)
            or library_program_variant_mismatch(name1, name2)
            or volunteer_program_mismatch(name1, name2)
            or named_sub_event_mismatch(name1, name2)
            or participatory_program_variant_mismatch(name1, name2)
            or class_show_identity_mismatch(name1, name2)
            or remaining_name_identity_mismatch(name1, name2)
            or explicit_festival_member_mismatch(name1, name2)
            or festival_sibling_program_mismatch(name1, name2)
            or conversation_subject_mismatch(name1, name2)
            or language_variant_mismatch(name1, name2)
            # Levels graded by a repeated symbol ("Mat Pilates 🔥" / "🔥🔥",
            # BL102): every normalizer drops the emoji.
            or symbol_level_mismatch(name1, name2)):
        return True
    norm1 = normalize_name_for_dedup(name1)
    norm2 = normalize_name_for_dedup(name2)

    for extract, differs in _VALUE_DISCRIMINATORS:
        a, b = extract(norm1), extract(norm2)
        if a and b and differs(a, b):
            return True

    for has in _FLAG_DISCRIMINATORS:
        if bool(has(norm1)) != bool(has(norm2)):
            return True

    for differs in _PAIR_DISCRIMINATORS:
        if differs(name1, name2, norm1, norm2):
            return True

    return False


# Where the run-on words after an umbrella head stop naming a program: a
# separator, a parenthetical, or a credit/venue tail ("with X", "at Y", "in Z").
_HEAD_EXTENSION_STOP_RE = re.compile(
    r'\s*[-–—|(\[,:/!&+]|\s(?:with|w/|w\.|by|at|@|in|on|featuring|feat\.?|ft\.?|presents?|'
    r'presented|hosted|for|from|of|and|x)\s', re.IGNORECASE)
# A subtitle that is the night's cast, not a program: "Frim Fram Jam: DJs TBA".
_CAST_SUBTITLE_RE = re.compile(
    r'^\s*(?:djs?|with|w/|feat\.?|featuring|ft\.?|hosted\s+by|music\s+by|live\s+music\s+by)\b',
    re.IGNORECASE)
# Words that say what KIND of listing the head is (its format, occasion or
# slot), not which other program it is: "Autumn Serenade Concert", "Urban
# Decay Opening Reception", "Salisha Thomas Livestream".
_HEAD_EXTENSION_GENERIC = frozenset(
    'concert concerts event events party parties show shows reception receptions '
    'opening closing night nights series edition livestream live stream streaming '
    'panel tour special annual official presentation performance performances '
    'screening screenings premiere celebration launch release preview previews '
    'recital program programs session sessions class classes workshop workshops '
    'lecture lectures talk talks reading readings meeting meetup gathering exhibition exhibit '
    'nyc ny new york weekly monthly daily season'.split())
_HEAD_EXTENSION_GENERIC |= frozenset(stem_word(w) for w in _HEAD_EXTENSION_GENERIC)


def _head_extension_words(head, long_name):
    """Content words that run on directly from `head` inside `long_name`.

    None when `long_name` does not spell the head as a run of its words.
    """
    head_tokens = re.findall(r'[^\W_]+', head)
    if not head_tokens:
        return None
    pattern = r'\b' + r'\W+'.join(re.escape(t) for t in head_tokens) + r'\b'
    match = re.search(pattern, long_name, re.IGNORECASE)
    if match is None:
        return None
    tail = long_name[match.end():]
    stop = _HEAD_EXTENSION_STOP_RE.search(tail)
    if stop is not None:
        tail = tail[:stop.start()]
    words = set()
    for word in get_significant_words(tail, stem=True):
        if (len(word) < 3 or word.isdigit() or word in _CORE_MONTHS
                or word in _CORE_WEEKDAYS or word.rstrip('s') in _CORE_WEEKDAYS
                or word in _HEAD_EXTENSION_GENERIC or word in _SESSION_LABEL_WORDS):
            continue
        words.add(word)
    return words


def _head_extension_fits_subtitle(short_split, long_name):
    """Does a no-colon name containing an umbrella HEAD speak for its subtitle?

    `short_split` is the (head, subtitle) of the colon name. "Top of the Rock
    Holiday Experience" runs the head straight on into two words of ANOTHER
    program, which "Top of the Rock: The Traitors Turret on SKYLIFT" does not
    share (BL25, 2026-11-17). Only that shape is refused:
    - the subtitle names a program, not the night's cast or slot ("Frim Fram
      Jam: DJs TBA", "…: Third Thursdays" keep matching);
    - at least two content words follow the head directly, before any
      separator or credit/venue tail ("<head> at <venue>", "<head> with
      <host>", "<head> (Online)", "<head> - Sold Out!"), not counting
      format/occasion/slot words ("Concert", "Opening Reception");
    - fewer than half of those words appear in the subtitle.
    Everything else keeps the old containment match. 30-day replay: 393 name
    pairs stop matching, hand-read as sibling programs of one series.
    """
    if (_CAST_SUBTITLE_RE.search(short_split[1]) or performer_lineup(short_split[1])
            or _session_label_subtitle(short_split[1])):
        return True
    extension = _head_extension_words(short_split[0], long_name)
    if not extension or len(extension) < 2:
        return True
    subtitle_words = get_significant_words(short_split[1], stem=True)
    return len(extension & subtitle_words) / len(extension) >= 0.5


# PJ Library and synagogue calendars title a program "<venue>: <program>"
# ("Emanu-El Downtown: Musical Candle Lighting with Tkiya"); a children's music
# series at the same place reads "<program> at <venue>" ("Symphony Superstars
# at Emanu-El Downtown"). The core-title containment tier saw the head inside
# the other title and merged the weekly 9:30am concerts into the one-off 4pm
# candle lighting (347182, fix1204). When the head occurs in the other title
# only as its closing "at/@ <venue>" clause and the rest of that title shares
# no word with the subtitle, the pair shares a place, not a program.
_VENUE_TAIL_LEAD_RE = re.compile(r'\s(?:at|@)\s+(?:the\s+)?$', re.IGNORECASE)


def _head_only_as_venue_tail(short_split, long_name):
    head_tokens = re.findall(r'[^\W_]+', short_split[0])
    if not head_tokens:
        return False
    pattern = r'\b' + r'\W+'.join(re.escape(t) for t in head_tokens) + r'\b'
    matches = list(re.finditer(pattern, long_name or '', re.IGNORECASE))
    if len(matches) != 1:
        return False
    match = matches[0]
    if long_name[match.end():].strip(' .!?)]-–—'):
        return False  # the head is not the title's closing clause
    lead = long_name[:match.start()]
    if not _VENUE_TAIL_LEAD_RE.search(lead):
        return False
    program = _VENUE_TAIL_LEAD_RE.sub('', lead)
    program_words = get_significant_words(program, stem=True)
    return bool(program_words) and not (
        program_words & get_significant_words(short_split[1], stem=True))


def are_names_similar(name1, name2, weightless=frozenset()):
    """
    Check if two event names are similar enough to be considered duplicates.

    Uses multiple strategies:
    1. Exact match after normalization (removing accents, punctuation, etc.)
    2. Match after stripping common prefixes (FIDO, [member-only], etc.)
    3. Substring matching for prefix/suffix variations
    4. Core title extraction (removing "X Presents" prefixes and subtitles)
    5. Word-based matching (subset or 70%+ Jaccard similarity)
    6. Stemmed word matching to handle variations like residency/residence

    Also checks for false positives (events that look similar but are distinct).

    `weightless` words count neither for nor against the pair in the ratio tiers
    when both names have them (see weak_name_match_reason).
    """
    # First check for false positives that should never match
    if is_false_positive(name1, name2):
        return False

    norm1 = normalize_name_for_dedup(name1)
    norm2 = normalize_name_for_dedup(name2)

    # Exact match after normalization
    if norm1 == norm2:
        return True

    # Check if names match after stripping common prefixes (e.g., FIDO, [member-only])
    stripped1 = normalize_name_for_dedup(strip_common_prefixes(name1))
    stripped2 = normalize_name_for_dedup(strip_common_prefixes(name2))
    if stripped1 == stripped2:
        return True

    # Check if one is a substring of the other (for prefix/suffix variations)
    if len(norm1) >= 5 and len(norm2) >= 5:
        if norm1 in norm2 or norm2 in norm1:
            return True

    # Also check substring after stripping prefixes
    if len(stripped1) >= 5 and len(stripped2) >= 5:
        if stripped1 in stripped2 or stripped2 in stripped1:
            return True

    # Try comparing core titles (removing presenter prefixes and subtitles)
    core1 = extract_core_title(name1)
    core2 = extract_core_title(name2)
    skip_core_title_match = False
    sibling_subtitles = False
    if core1 and core2:
        norm_core1 = normalize_name_for_dedup(core1)
        norm_core2 = normalize_name_for_dedup(core2)
        # If core titles match exactly or one contains the other
        if norm_core1 == norm_core2:
            # But if both have colons (series:episode format), the series name alone
            # isn't enough - require subtitles to be similar too
            # e.g., "Backstage Pass: Duran Duran" vs "Backstage Pass: Arctic Monkeys" should NOT match
            if ':' in name1 and ':' in name2:
                subtitle1 = name1.split(':', 1)[1].strip()
                subtitle2 = name2.split(':', 1)[1].strip()
                if subtitle1 and subtitle2:
                    norm_sub1 = normalize_name_for_dedup(subtitle1)
                    norm_sub2 = normalize_name_for_dedup(subtitle2)
                    # Subtitles must match or one contains the other
                    if norm_sub1 == norm_sub2 or norm_sub1 in norm_sub2 or norm_sub2 in norm_sub1:
                        return True
                    # Subtitles don't match - skip core title matching entirely
                    skip_core_title_match = True
                    # Sibling veto: an equal series HEAD with subtitles whose
                    # WORDS barely overlap means two sub-events of one program
                    # ("2026 Oscar Nominated Shorts: Animation" / ": Documentary",
                    # "Kids in Motion: <playground A>" / "<playground B>",
                    # "Author Talk with <X>" / "<Y>"). The shared head then
                    # outvotes the one distinguishing token in the containment
                    # tiers below (the dominant shape of the 2026-08-19 URL
                    # contamination, 21 of 37 wrong rows), so those tiers are
                    # switched off for this pair. Word-level corroboration keeps
                    # the legitimate variants the raw-substring test above is too
                    # strict for — an abbreviated lineup vs its full spelling
                    # ("Khraibani, Matuk, …" ⊂ "Sahar Khraibani, Farid Matuk, …"),
                    # a lineup that gained acts — by letting >= 0.75 of the
                    # smaller subtitle's stemmed words vouch for the pair, and the
                    # symmetric Jaccard tiers stay on either way (they judge whole
                    # names, so "&" vs "and" formatting twins still merge).
                    # Measured over all 33,829 distinct (event, crawl_event) name
                    # pairs (.scratch/nametier_measure.py, 2026-08-27): 498 pairs
                    # stop matching, 0 newly match. Hand-sampled ~150: dominated
                    # by genuinely distinct siblings (Oscar-shorts categories,
                    # library-festival sub-events, NYC Parks playground fleet,
                    # age cohorts); the losses are typo twins ("Carl Schruz") and
                    # TBD-vs-resolved World Cup placeholders, which degrade to
                    # duplicates /dedupe-events catches — the deliberate bias.
                    sub_words1 = get_significant_words(subtitle1, stem=True)
                    sub_words2 = get_significant_words(subtitle2, stem=True)
                    if sub_words1 and sub_words2:
                        smaller = min(len(sub_words1), len(sub_words2))
                        if len(sub_words1 & sub_words2) / smaller < 0.75:
                            sibling_subtitles = True
                else:
                    return True
            else:
                return True
        if not skip_core_title_match and len(norm_core1) >= 5 and len(norm_core2) >= 5:
            if norm_core1 in norm_core2 or norm_core2 in norm_core1:
                # Containment is only unsafe when the *contained* (shorter) core
                # is a generic umbrella HEAD left behind by stripping a distinct
                # subtitle (e.g. "Early Literacy: Lapsit Storytime ..." collapses
                # to the core "Early Literacy", which is then contained in "Early
                # Literacy Process Art ..." — two different programs). In that
                # case, mirror the equality-case rule: only treat them as the
                # same event when BOTH names carry subtitles AND those subtitles
                # corroborate. Distinct subtitles => distinct sub-events; a name
                # with no subtitle (a fuller title or "<core> at <venue>"
                # listing) still merges as before. Regression 2026-06-24.
                short_name = name1 if norm_core1 in norm_core2 else name2
                short_core = norm_core1 if norm_core1 in norm_core2 else norm_core2
                long_name = name2 if short_name is name1 else name1
                short_split = _split_on_subtitle_colon(short_name)
                umbrella_head = (
                    short_split is not None
                    and normalize_name_for_dedup(short_split[0]) == short_core
                    and len(_subtitle_content_words(short_split[1])) >= 2
                )
                long_split = _split_on_subtitle_colon(long_name)
                if umbrella_head and long_split is not None:
                    short_sub = normalize_name_for_dedup(short_split[1])
                    long_sub = normalize_name_for_dedup(long_split[1])
                    if short_sub == long_sub or short_sub in long_sub or long_sub in short_sub:
                        return True  # same sub-event, fuller prefix — merge
                    # else: distinct subtitles under a shared head — do not match
                elif umbrella_head and _head_only_as_venue_tail(short_split, long_name):
                    # "<venue>: <program>" vs "<other program> at <venue>":
                    # the shared core is the venue (fix1204). The word tiers
                    # below decide.
                    pass
                elif umbrella_head and not _head_extension_fits_subtitle(
                        short_split, long_name):
                    # A head followed by ANOTHER program's words is not a
                    # fuller title of this subtitle: "Top of the Rock Holiday
                    # Experience" vs "Top of the Rock: The Traitors Turret on
                    # SKYLIFT" (BL25, 2026-11-17). The word tiers below decide.
                    pass
                else:
                    return True

    # Word-based similarity with unstemmed words
    words1 = get_significant_words(name1)
    words2 = get_significant_words(name2)

    if words1 and words2:
        # If one set of words is a subset of the other
        if not sibling_subtitles and _subset_match(words1, words2, name1, name2):
            return True

        # Jaccard similarity >= 70%
        ratio1, ratio2 = _drop_shared_weak_tokens(words1, words2)
        ratio1, ratio2 = _drop_shared_words(ratio1, ratio2, weightless)
        intersection = ratio1 & ratio2
        union = ratio1 | ratio2
        if union and len(intersection) / len(union) >= 0.7:
            return True

    # Try with stemmed words to catch variations like residency/residence
    stemmed1 = get_significant_words(name1, stem=True)
    stemmed2 = get_significant_words(name2, stem=True)

    if stemmed1 and stemmed2:
        if not sibling_subtitles and _subset_match(stemmed1, stemmed2, name1, name2, stem=True):
            return True

        # Both ratio tiers below run on the sets stripped of shared short
        # tokens; a name that is nothing but numbers and cohort labels the other
        # side also has carries no evidence at all.
        stemmed1, stemmed2 = _drop_shared_weak_tokens(stemmed1, stemmed2)
        stemmed1, stemmed2 = _drop_shared_words(stemmed1, stemmed2, weightless)
        if not (stemmed1 and stemmed2):
            return False
        intersection = stemmed1 & stemmed2
        union = stemmed1 | stemmed2
        if len(intersection) / len(union) >= 0.7:
            return True

        # Asymmetric containment: if 75%+ of the shorter name's words appear in the longer
        # Handles cases like "Jam Session" matching "TUES 8pm Jam Session. House band: ..."
        if not sibling_subtitles:
            shorter, longer = (stemmed1, stemmed2) if len(stemmed1) <= len(stemmed2) else (stemmed2, stemmed1)
            if len(shorter) >= 2 and len(intersection) / len(shorter) >= 0.75:
                return True

    return False



# ── Name matches that need a second witness (2026-12-26) ─────────────────────
# Both names were already compared at one venue, so words that are the venue's
# own say nothing about the event. "South Park at Bryant Park's Winter Fest!"
# (a meetup) shares three of its four words with "Winter Village in Bryant
# Park"; two of the three are the park. It joined 341136 on 2026-12-14, gave it
# a wrong main link and put its own afternoon on a season-long market. The name
# of a holiday does the same on that day ("New Year's Day Sideshow" on the
# "Polar Bear Club New Year's Day Plunge"). And two titles that differ by the
# audience, the part of the day or the word "volunteer" are usually two sessions
# of one program ("Study Pals" / "Study Pals (Teen)", "Bingo Buddies" / "Bingo
# Buddies Volunteers", "… (Morning)" / "… (Evening)").
#
# Such a name match is not refused, it needs a second witness: a shared slot
# (same date, same clock) or the same event page. An untimed side is no
# witness: 341136 was untimed every day.
#
# Measured on every stored link (50,187 distinct pairs of event, source title and
# venue, 42,771 of them similar), reading witnesses only from the event's OTHER
# sources: 1,126 joined titles rest on one of these. 674 have a witness and stay
# (mostly one event under two titles: trivia nights, tree displays, library
# sessions), 445 have none. Of the 63 without one crawled since 11-28, about 60
# were two events, read by hand. A lost correct match makes a duplicate that
# /dedupe-events finds; a wrong one puts dates and links on the wrong event.
#
# Measured and left out: season words ("Fall Fest" / "Fall Festival" is one
# event), a title with an opponent beside one without (track meets list their
# host as "vs"), and an exception for one-off pairs with one untimed side (14 of
# 421).
_HOLIDAY_NAME_RE = re.compile(
    r"\bnew\s+year'?s?'?\s+(?:eve|day)\b|\bnye\b|\bchristmas(?:\s+(?:eve|day))?\b|\bhalloween\b"
    r"|\bthanksgiving(?:\s+(?:eve|day))?\b|\b(?:memorial|labor|independence|valentine'?s?|"
    r"mother'?s|father'?s)\s+day\b")
_AUDIENCE_RES = tuple((label, re.compile(pattern)) for label, pattern in (
    ('kids', r'\b(?:kids?|child(?:ren)?s?)\b'),
    ('tweens', r'\btweens?\b'),
    ('teens', r'\b(?:teens?|teenagers?)\b'),
    ('middle school', r'\bmiddle school(?:ers?)?\b'),
    ('high school', r'\bhigh school(?:ers?)?\b'),
    ('adults', r'\badults?\b')))
# A title that adds one of these to the other's is another session. "Kids" and
# "adults" are too often only spelled out by one publisher.
_NARROW_AUDIENCES = frozenset(('tweens', 'teens', 'middle school', 'high school'))
_DAY_PART_RES = tuple((label, re.compile(pattern)) for label, pattern in (
    ('morning', r'\bmornings?\b'),
    ('afternoon', r'\bafternoons?\b'),
    ('evening', r'\b(?:evenings?|nights?)\b')))
_APOSTROPHES_RE = re.compile('[\u2018\u2019\u02bc`]')
_CALENDAR_WORDS = frozenset(_WEEKDAY_NAMES) | frozenset(d + 's' for d in _WEEKDAY_NAMES)


def venue_name_words(*venue_names):
    """Significant words of a venue's names, with their stems."""
    words = set()
    for venue_name in venue_names:
        words.update(_significant_tokens(venue_name or ''))
    return frozenset(words | {stem_word(w) for w in words})


def _labels(patterns, text):
    return {label for label, pattern in patterns if pattern.search(text)}


def weak_name_match_reason(name1, name2, venue_words=frozenset()):
    """Why two similar, unequal names need a second witness, else None.

    `venue_words` are the words of the venue both are at (venue_name_words).
    See the block comment above. The caller has checked `are_names_similar`.
    """
    norm1, norm2 = normalize_name_for_dedup(name1 or ''), normalize_name_for_dedup(name2 or '')
    if not norm1 or not norm2 or norm1 == norm2:
        return None
    if bool(_VOLUNTEER_WORD_RE.search(norm1)) != bool(_VOLUNTEER_WORD_RE.search(norm2)):
        return 'volunteer'
    audiences1, audiences2 = _labels(_AUDIENCE_RES, norm1), _labels(_AUDIENCE_RES, norm2)
    if ((audiences1 and audiences2 and not audiences1 & audiences2)
            or (audiences1 ^ audiences2) & _NARROW_AUDIENCES):
        return 'audience'
    parts1, parts2 = _labels(_DAY_PART_RES, norm1), _labels(_DAY_PART_RES, norm2)
    if parts1 and parts2 and not parts1 & parts2:
        return 'part of day'

    words1, words2 = get_significant_words(name1), get_significant_words(name2)
    if words1 & words2 & venue_words:
        # One title is only the venue ("Inwood Greenmarket", "Bryant Park") and
        # the other names something there.
        rest1, rest2 = words1 - venue_words, words2 - venue_words
        if bool(rest1) != bool(rest2):
            if (rest1 or rest2) - _HEAD_EXTENSION_GENERIC - _CALENDAR_WORDS:
                return 'venue words'
            return None
        if not are_names_similar(name1, name2, weightless=venue_words):
            return 'venue words'
    low1, low2 = (_APOSTROPHES_RE.sub("'", (n or '').lower()) for n in (name1, name2))
    holidays = {m.group(0) for m in _HOLIDAY_NAME_RE.finditer(low1)}
    holidays &= {m.group(0) for m in _HOLIDAY_NAME_RE.finditer(low2)}
    if holidays and not are_names_similar(
            name1, name2, weightless=venue_words | venue_name_words(*holidays)):
        return 'holiday words'
    return None


def _match_dateless_crawl_event(name, location_id, lat, lng, location_name,
                                existing_by_location_id, existing_by_coords,
                                existing_by_location, website_id=None,
                                existing_by_website=None):
    """Match a crawl_event that carries NO dates at all to an existing event.

    Long-running exhibitions are published without dates ("Ongoing", or a
    "Through Aug 22" line Gemini returns as null/null). The processor keeps such
    a row (`missing_date`) so the detail crawl can date it later — but when the
    detail page is dateless too, the crawl_event ends up with zero
    crawl_event_occurrences rows. Those crawl_events used to be invisible to the
    merger: the loader required a future occurrence, so they never linked to
    anything, and archival read the show as absent-from-crawl and archived it
    while it was still on the page (MoMA's `Marcel Duchamp`, e66269 — 73 sources
    and archived; six such shows in one 2026-07-26 crawl alone).

    Matching here is deliberately much stricter than the dated path: an EXACT
    normalized name at the crawl_event's OWN venue, and nothing else. A dated
    crawl_event can afford fuzzy names and a same-website fallback because a
    shared occurrence corroborates the guess; a dateless one has no second
    signal, and a wrong link silently resurrects an unrelated event (two
    galleries can both run a show called "Marcel Duchamp").

    Returns an event id or None. Never creates anything.
    """
    norm_name = normalize_name_for_dedup(name)
    if not norm_name:
        return None

    def _exact(candidates, enforce_location_id=False):
        suppressed_id = None
        for existing in candidates:
            if enforce_location_id and location_id is not None:
                existing_loc_id = existing.get('location_id')
                if existing_loc_id is not None and existing_loc_id != location_id:
                    continue
            if (normalize_name_for_dedup(existing['name']) == norm_name
                    and not _screening_versions_differ(name, existing['name'])
                    and not _level_markers_differ(name, existing['name'])):
                if not existing.get('suppressed'):
                    return existing['id']
                if suppressed_id is None:
                    suppressed_id = existing['id']
        return suppressed_id

    if location_id is not None:
        matched = _exact(existing_by_location_id.get(location_id, []))
        if matched:
            return matched

    if lat is not None and lng is not None:
        matched = _exact(existing_by_coords.get(_coord_key(lat, lng), []))
        if matched:
            return matched

    venue_known = location_id is not None
    if location_name:
        loc_key = normalize_name_for_dedup(location_name)
        if loc_key and len(loc_key) >= 3:
            candidates = existing_by_location.get(loc_key, [])
            if candidates:
                venue_known = True
            matched = _exact(candidates, enforce_location_id=True)
            if matched:
                return matched

    # Last tier, only for a crawl_event with NO usable venue signal at all (no
    # location_id, and a location_name no existing event uses — e.g. MoMA's
    # "MoMA Design Store Soho", a satellite venue that isn't in `locations`).
    # Same website + exact name, and ONLY when that pair is unambiguous: if the
    # site runs two identically-named shows, a dateless row cannot say which one
    # it is, and guessing would silently merge two venues' events.
    if not venue_known and website_id is not None and existing_by_website:
        hits = {existing['id'] for existing in existing_by_website.get(website_id, [])
                if normalize_name_for_dedup(existing['name']) == norm_name
                and not _screening_versions_differ(name, existing['name'])
                and not _level_markers_differ(name, existing['name'])}
        if len(hits) == 1:
            return hits.pop()

    return None


_LEADING_COUNT_RE = re.compile(r'^\s*\d{1,3}\s+(?=[^\W\d_])')
_COUNT_TRAILING_DATE_RE = re.compile(
    r'\s*[(\[]?\s*(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}(?:/\d{2,4})?)\s*[)\]]?\s*$')


def _singular(word):
    if len(word) > 4 and word.endswith('sses'):
        return word[:-2]
    if len(word) > 4 and word.endswith(('xes', 'ches', 'shes', 'zes')):
        return word[:-2]
    if len(word) > 4 and word.endswith('ies'):
        return word[:-3] + 'y'
    if len(word) > 3 and word.endswith('s') and not word.endswith(('ss', 'us', 'is')):
        return word[:-1]
    return word


def leading_count_name_key(name):
    """(key, had_count) for comparing roll-up titles that differ only by a count (BL25).

    Roll-up listings print how many items sit behind one date-filter URL, and
    the count changes between crawls: NYC-DSA w591's
    `canvass.socialists.nyc/?date=[...]` rows went "1 Candidate Canvass
    (2026-10-22)" -> "2 Candidate Canvasses (2026-10-22)" and "1 Candidate
    Canvass (2026-10-31)" -> "3 Candidate Canvasses", forking a new event
    each time (merged by hand 2026-10-16: 268913->291358, 273944->291372).

    The key drops a leading count ("3 "), a trailing date suffix
    ("(2026-10-31)", "10/31") and plural endings, then normalizes. It is only
    used by the URL-identity tiers, which already demand the same website, the
    same event-specific URL and a shared date, and only when at least one of
    the two titles carries a leading count (see `leading_count_variants`).
    """
    if not name:
        return '', False
    text = name.strip()
    had_count = bool(_LEADING_COUNT_RE.match(text))
    if had_count:
        text = _LEADING_COUNT_RE.sub('', text, count=1)
    without_date = _COUNT_TRAILING_DATE_RE.sub('', text)
    if without_date.strip():
        text = without_date
    words = normalize_name_for_dedup(text).split()
    return ' '.join(_singular(w) for w in words), had_count


def leading_count_variants(name_a, name_b):
    """True when two different titles are the same roll-up apart from its count."""
    key_a, count_a = leading_count_name_key(name_a)
    key_b, count_b = leading_count_name_key(name_b)
    return bool(key_a) and key_a == key_b and (count_a or count_b)


def url_count_free_name_counts(url_key_names):
    """{(website, url_key): distinct titles once leading counts are folded}.

    `url_key_names` maps (website, url_key) -> set of normalized names. A
    titles set that only differs by count ("1 candidate canvass 2026 10 22",
    "2 candidate canvasses 2026 10 22") counts once, so a roll-up URL that has
    been retitled three times is still recognised as one event's URL.
    """
    counts = {}
    for key, names in url_key_names.items():
        counts[key] = len({leading_count_name_key(n)[0] or n for n in names})
    return counts


def _match_by_url_identity(name, url, website_id, location_id, crawl_event_slots,
                           existing_by_url, url_name_counts, listing_url_keys,
                           location_coords, count_free_name_counts=None):
    """Match a crawl_event to an existing event by SHARED URL — the tier that is
    deliberately exempt from the cross-location guard.

    Every other tier infers identity from a venue we resolved ourselves, so a
    listing page and a detail page describing the same event to different
    location rows never match, a duplicate is created, and the orphan is
    archived on the next run. The URL comes straight from the source and does
    not drift, so it can carry identity across a location disagreement.

    Because it bypasses the guard that stops the dominant over-merge (same
    program at many branches), every other signal is held at maximum strictness:

    - same website, and a URL that is NOT one of the website's crawl/listing
      URLs (those are shared by every event on the site),
    - the URL must carry at most URL_IDENTITY_MAX_DISTINCT_NAMES distinct
      normalized event names — more than that and it is a listing page we simply
      failed to recognise as one,
    - EXACT normalized name equality, never fuzzy similarity,
    - a shared occurrence SLOT (date + canonicalized start time), not merely an
      overlapping date range — two showtimes of one film on one day are distinct
      events and share a date but not a slot,
    - the two locations must be the same, unknown, or within
      URL_IDENTITY_MAX_KM of each other.

    Roll-up titles that differ only by a leading count ("1 Candidate Canvass
    (2026-10-22)" / "2 Candidate Canvasses (2026-10-22)", see
    `leading_count_name_key`) count as the same name here, with the distinct-
    name limit applied to the count-folded titles (`count_free_name_counts`).

    When several events qualify, a visible candidate wins over a suppressed
    twin. Within each group, one sitting at the crawl_event's OWN location
    wins over a merely-nearby one (a cinema whose two branch rows both ended up
    holding one branch's URL must not have the wrong branch picked), and ties
    break to the lowest id so the choice is deterministic and prefers the oldest
    row. Returns an event id, or None.
    """
    if not url or website_id is None or not crawl_event_slots:
        return None
    url_key = normalize_url_for_identity(url)
    if not url_key:
        return None
    index_key = (website_id, url_key)
    if index_key in listing_url_keys:
        return None
    exact_ok = url_name_counts.get(index_key, 0) <= URL_IDENTITY_MAX_DISTINCT_NAMES
    count_ok = (count_free_name_counts is not None
                and count_free_name_counts.get(index_key, 0) <= URL_IDENTITY_MAX_DISTINCT_NAMES)
    if not (exact_ok or count_ok):
        return None

    # Ticket-availability segments are not part of a title here (see
    # strip_availability_qualifiers): same page, same slot, same publisher.
    norm_name = normalize_name_for_dedup(strip_availability_qualifiers(name))
    if not norm_name:
        return None

    best = None  # (suppressed, 0 if same location_id else 1, event_id)
    for existing in existing_by_url.get(index_key, []):
        same_name = (normalize_name_for_dedup(strip_availability_qualifiers(existing['name']))
                     == norm_name)
        if not ((same_name and exact_ok)
                or (count_ok and leading_count_variants(name, existing['name']))):
            continue
        if (_screening_versions_differ(name, existing['name'])
                or _level_markers_differ(name, existing['name'])):
            continue
        if not (crawl_event_slots & existing['slots']):
            continue
        existing_loc_id = existing.get('location_id')
        if not _locations_within(location_id, existing_loc_id, location_coords):
            continue
        rank = (bool(existing.get('suppressed')),
                0 if (location_id is not None and existing_loc_id == location_id) else 1,
                existing['id'])
        if best is None or rank < best:
            best = rank
    return best[2] if best else None


def _match_by_publisher_held_url(name, url, website_id, location_id, crawl_event_slots,
                                events_by_url_key, listing_url_keys, location_coords,
                                publisher_titles):
    """Match a listing to ANOTHER website's row that already holds its page
    (BL114 follow-up, 2026-12-04).

    The URL index of `_match_by_url_identity` is keyed by the row's OWNER, so
    a page that one publisher gave a row another website created (Prospect
    Park's menorah page on NYC Tourism's 273578 "Lighting Hanukkah Menorahs")
    is invisible to that publisher's next listing of it, and the row's own
    title is not the listing's. The 12-04 verify crawl minted 347520 that way;
    before the sibling-listing veto the listing had reached 273578 only by a
    dismissed-pair handoff off Greenmarket 18002.

    Same strictness as the URL tier, with the publisher's own earlier listing
    standing in for the title: the row's event_urls hold this page (not one of
    the website's crawl URLs), one of the row's sources from THIS website is
    this page under the exact normalized title (`publisher_titles(event_id)`
    -> {url key: titles}; at most URL_IDENTITY_MAX_DISTINCT_NAMES titles
    there), a slot is shared, and the venues are the same, unknown or within
    URL_IDENTITY_MAX_KM. Rows the website owns are the URL tier's. Exactly one
    visible row must qualify (a suppressed one only when no visible one
    does). Returns an event id or None.
    """
    if not url or website_id is None or not crawl_event_slots:
        return None
    url_key = normalize_url_for_identity(url)
    if not url_key or (website_id, url_key) in listing_url_keys:
        return None
    norm_name = normalize_name_for_dedup(strip_availability_qualifiers(name))
    if not norm_name:
        return None
    visible, hidden = set(), set()
    for existing in events_by_url_key.get(url_key, ()):
        if existing.get('website_id') == website_id:
            continue
        if not (crawl_event_slots & existing['slots']):
            continue
        if not _locations_within(location_id, existing.get('location_id'), location_coords):
            continue
        titles = publisher_titles(existing['id']).get(url_key) or set()
        if norm_name not in titles or len(titles) > URL_IDENTITY_MAX_DISTINCT_NAMES:
            continue
        (hidden if existing.get('suppressed') else visible).add(existing['id'])
    pool = visible or hidden
    return next(iter(pool)) if len(pool) == 1 else None


def _match_by_page_in_area(name, url, website_id, location_id, crawl_event_slots,
                           existing_by_url, listing_url_keys, containment):
    """Match one publisher's re-listing of an event across a big park's grain.

    BL122 (a), 2026-12-04: NYRR w6094 listed 12 Manhattan 10K / Gridiron
    volunteer roles at "Central Park" (192) while their rows sat at Naumburg
    Bandshell 1536 and North Meadow 8916. Those venues name the park, but sit
    1.19 and 1.23 km from its centroid, past the 0.6 km campus gate, so every
    location tier and the cross-location guard read two places; the role page
    carries eight role names, so the URL tier refused it too, and all 12 forked.

    The evidence here is the publisher's: the SAME page of the same website,
    the EXACT normalized title, a SHARED (date, start) slot, and two venues of
    which one is a generic area row that the other names within
    `LARGE_AREA_MAX_KM` (`LocationContainment.contains_wide`). The page may be
    a multi-name page but not one of the website's own crawl URLs. Like the URL
    tier this runs after the cross-location guard and only rescues a listing
    that would otherwise create a row. Returns an event id, or None; a visible
    row wins over a suppressed twin, then the lowest id.
    """
    if not url or website_id is None or location_id is None or not crawl_event_slots:
        return None
    url_key = normalize_url_for_identity(url)
    if not url_key or (website_id, url_key) in listing_url_keys:
        return None
    norm_name = normalize_name_for_dedup(strip_availability_qualifiers(name))
    if not norm_name:
        return None
    best = None
    for existing in existing_by_url.get((website_id, url_key), ()):
        existing_loc = existing.get('location_id')
        if existing_loc is None or existing_loc == location_id:
            continue
        if normalize_name_for_dedup(strip_availability_qualifiers(existing['name'])) != norm_name:
            continue
        if (_screening_versions_differ(name, existing['name'])
                or _level_markers_differ(name, existing['name'])):
            continue
        if not (crawl_event_slots & existing['slots']):
            continue
        if not (containment.contains_wide(location_id, existing_loc)
                or containment.contains_wide(existing_loc, location_id)):
            continue
        rank = (bool(existing.get('suppressed')), existing['id'])
        if best is None or rank < best:
            best = rank
    return best[1] if best else None


def is_organizer_fallback_location(location_id, location_name, linked_location_ids,
                                   website_name):
    """True when a crawl_event's venue is only the publisher's own fallback.

    The processor pins a venue-less row ("", "Online", "TBA", or just the
    organizer's own name) to the website's linked/home venue (processor Step 7).
    That pin says who publishes the event, not where it happens: NYC-DSA w591's
    10-09 crawl lost the venue of 42 canvasses, which landed on the NYC-DSA
    Office (l1940) instead of the greenmarkets their earlier rows named.
    """
    if location_id is None or location_id not in (linked_location_ids or ()):
        return False
    label = normalize_name_for_dedup(location_name or '')
    if not label or label in _GENERIC_LOCATION_LABELS:
        return True
    return bool(website_name) and label == normalize_name_for_dedup(website_name)


_GENERIC_LOCATION_LABELS = frozenset({
    'online', 'virtual', 'zoom', 'tba', 'tbd', 'in person', 'various',
    'multiple locations', 'not specified', 'na', 'n a',
})


# Kind words that make a listing a different program from a title it shares
# words with: the exhibition vs its opening reception, a class vs its class
# show, a program vs its teen-volunteer shift.
_RETITLE_KIND_WORDS = frozenset({
    'reception', 'opening', 'show', 'class', 'workshop', 'talk', 'panel',
    'screening', 'tour', 'rehearsal', 'volunteer', 'volunteers', 'registration',
    'camp', 'party',
})
_QUOTED_SEGMENT_RE = re.compile(r'["“”]([^"“”]{2,})["“”]')


def retitle_names_compatible(new_name, old_name):
    """May `new_name` be a retitle of `old_name` (same URL, same slot)?

    Measured on 21 days of creations (`.scratch/merger-fixes/replay_relaxed.py`):
    the related-title test alone (`same_capture_names_related`) still let
    through two "Monday Night Movie: \"…\"" films, "Social Seniors: <topic>"
    programs, a class and its class show, and an exhibition and its artist
    reception, each sitting on a URL the older event had picked up by an
    earlier fusion. Those shapes are refused here.
    """
    if (not same_capture_names_related(new_name, old_name, program_affixes=False)
            or is_false_positive(new_name, old_name)):
        return False
    quoted_new = {normalize_name_for_dedup(q) for q in _QUOTED_SEGMENT_RE.findall(new_name or '')}
    quoted_old = {normalize_name_for_dedup(q) for q in _QUOTED_SEGMENT_RE.findall(old_name or '')}
    if quoted_new and quoted_old and not (quoted_new & quoted_old):
        return False
    split_new = _split_on_subtitle_colon(new_name or '')
    split_old = _split_on_subtitle_colon(old_name or '')
    if (split_new and split_old
            and normalize_name_for_dedup(split_new[0]) == normalize_name_for_dedup(split_old[0])
            and not (get_significant_words(split_new[1], stem=True)
                     & get_significant_words(split_old[1], stem=True))):
        return False
    kinds_new = set(normalize_name_for_dedup(new_name).split()) & _RETITLE_KIND_WORDS
    kinds_old = set(normalize_name_for_dedup(old_name).split()) & _RETITLE_KIND_WORDS
    return kinds_new == kinds_old


def _match_by_url_identity_relaxed(name, url, website_id, location_id, crawl_event_slots,
                                   existing_by_url, url_name_counts, listing_url_keys,
                                   location_coords, *, incoming_is_fallback=False,
                                   capture_names=frozenset(), count_free_name_counts=None):
    """The URL tier for a listing that lost a field the strict tier insists on (BL25).

    Same publisher and same event-specific URL as `_match_by_url_identity`,
    plus ONE of these relaxations, and only when exactly one visible event
    qualifies:

    - **venue**: the incoming venue is the organizer fallback
      (`is_organizer_fallback_location`), so the distance check is skipped;
    - **time**: an untimed incoming date matches the event's slot on that date
      (the NYC-DSA canvasses came back with neither venue nor time);
    - **title**: a renamed listing ("1 Candidate Canvass" -> "2 Candidate
      Canvasses", a Film Forum / Dance Manhattan / Green Room 42 retitle) keeps
      its URL and its exact date + time, and the old title is gone from the
      same capture (`capture_names`, normalized names of every listing of the
      incoming crawl_result): a title the page still prints is another
      listing, not a rename (an exhibition and its opening reception, two
      "Monday Night Movie" films on one series page). The URL must carry this
      one event's name only, the titles must share a significant word and
      pass `retitle_names_compatible`. A presenter page shared by
      several concerts (Carnegie "Oratorio Society of New York") carries
      several names, and a different concert has a different URL and slot, so
      neither can collect it.

    Returns an event id or None.
    """
    if not url or website_id is None or not crawl_event_slots:
        return None
    url_key = normalize_url_for_identity(url)
    if not url_key:
        return None
    index_key = (website_id, url_key)
    if index_key in listing_url_keys:
        return None
    names_at_url = url_name_counts.get(index_key, 0)
    exact_ok = names_at_url <= URL_IDENTITY_MAX_DISTINCT_NAMES
    count_ok = (count_free_name_counts is not None
                and count_free_name_counts.get(index_key, 0) <= URL_IDENTITY_MAX_DISTINCT_NAMES)
    if not (exact_ok or count_ok):
        return None
    # Titles compare without ticket-availability segments (see
    # strip_availability_qualifiers).
    bare_name = strip_availability_qualifiers(name)
    norm_name = normalize_name_for_dedup(bare_name)
    if not norm_name:
        return None
    untimed_dates = {d for d, t in crawl_event_slots if not t}
    words = get_significant_words(bare_name, stem=True)

    hits = set()
    for existing in existing_by_url.get(index_key, []):
        if existing.get('suppressed'):
            continue
        bare_existing = strip_availability_qualifiers(existing['name'])
        # A roll-up whose leading count changed is the same name (BL25).
        count_variant = count_ok and leading_count_variants(name, existing['name'])
        same_name = ((exact_ok and normalize_name_for_dedup(bare_existing) == norm_name)
                     or count_variant)
        if not same_name and not exact_ok:
            continue
        if (_screening_versions_differ(name, existing['name'])
                or _level_markers_differ(name, existing['name'])):
            continue
        full_slot = bool(crawl_event_slots & existing['slots'])
        date_slot = bool(untimed_dates & {d for d, _ in existing['slots']})
        near = _locations_within(location_id, existing.get('location_id'), location_coords)
        if same_name:
            if not (full_slot or date_slot) or not (near or incoming_is_fallback):
                continue
        else:
            if (not full_slot or names_at_url != 1
                    or normalize_name_for_dedup(existing['name']) in capture_names
                    or not (near or incoming_is_fallback)
                    or not (words & get_significant_words(bare_existing, stem=True))
                    or not retitle_names_compatible(bare_name, bare_existing)):
                continue
        hits.add(existing['id'])
    return hits.pop() if len(hits) == 1 else None


# BL72 (a), 2026-11-02: a record id the publisher's own system minted for ONE
# event, so the same key at two of the publisher's venues is the record moving,
# never two programs that happen to share a slug: `?id=370337` (MCPL BookIt),
# `?eid=1228`, `/event/17531322` (LibCal/LibNet), `/node/843069`,
# `/events/34018-frank-lacy-quartet`, `/event/soccer-shots-25560`
# (LibraryCalendar), a `#showing-N` fragment. Years and date stamps
# (`/2026/`, `-20260908`) are not ids; a slug or date path
# (nycgovparks `/events/2026/09/03/<slug>`, NYPL programs) carries none.
_URL_RECORD_ID_RE = re.compile(
    r'[?&][a-z_]*id=(\d{3,})(?=&|$)'
    r'|/(\d{4,})(?=[/?#-]|$)'
    r'|[a-z]-(\d{4,})(?=[/?#]|$)'
    r'|#showing-(\d+)$',
    re.IGNORECASE)
_URL_DATE_STAMP_RE = re.compile(
    r'(?:19|20)\d{2}(?:(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?:\d{2}){0,3})?')


def url_key_has_record_id(url_key):
    """True when a normalized URL key carries a publisher record id (BL72 (a))."""
    for match in _URL_RECORD_ID_RE.finditer(url_key or ''):
        digits = next(g for g in match.groups() if g)
        if match.group(4) or not _URL_DATE_STAMP_RE.fullmatch(digits):
            return True
    return False


def _match_url_venue_move(name, url, website_id, location_id, crawl_event_dates,
                          existing_by_url, url_name_counts, listing_url_keys,
                          location_coords, linked_location_ids, containment, *,
                          capture_names=frozenset(), capture_key_venues=None,
                          event_url_keys=None, dismissed_neighbors=None,
                          incoming_is_fallback=False, is_archived=None, has_source_at=None):
    """The URL tier for a publisher that moved its own event to another of its venues.

    BL72 (a). Middle Country PL w6058 is linked to two buildings 4 km apart
    (Centereach 12082, Selden 12083). A program first published at Centereach
    came back under Selden with the same BookIt `event?id=`; the URL tiers are
    bounded by URL_IDENTITY_MAX_KM, so the merger created a Selden twin and
    archived the original as "upcoming" (2026-10-23 and the 11-02 run: 7 pairs,
    294274..294292 -> 300608..300616). Called only after the strict and relaxed
    URL tiers found nothing; it waives the distance bound, and nothing else,
    when ALL of these hold:

    - the event's `website_id` is the source's website (the index is keyed by
      it) and the URL is event-specific (`_url_key_is_event_specific`) and
      carries a publisher record id (`url_key_has_record_id`);
    - the event's venue and the incoming venue are both the website's OWN
      linked venues (`linked_location_ids`), distinct places (not a campus and
      a hall inside it), further apart than URL_IDENTITY_MAX_KM, and
      `should_repin_location` moves the pin to the incoming one. The incoming
      venue is a named building, not the organizer fallback a venue-less
      listing ("Online", the publisher's own name) is pinned to;
    - the names are equal under `normalize_name_for_dedup`, or a retitle that
      passes `retitle_names_compatible` on a URL carrying only the old name,
      whose old title the capture no longer prints;
    - the two share a date;
    - the record is at ONE venue: every event holding the key sits at the
      one old venue, and the incoming capture lists the key at no other venue
      (`capture_key_venues`: url key -> venues, for the incoming capture).
      Queens Library mints one `/event/<id>` for a program run at several
      branches (`002424-0826` at Lefferts, East Flushing and Glen Oaks in one
      capture); that is a shared program page, not a move;
    - the whole event moves: every other record-id URL the event holds
      (`event_url_keys`) is listed by the incoming capture at the incoming
      venue only. MCPL "Nighttime Animals" 294278 holds id=380553 (Nov 18,
      moved to Selden) and id=380554 (Nov 20, still at Centereach); moving it
      would carry the Centereach session to Selden;
    - the event is not archived and no dismissed-pair partner of it holds the
      key (`dismissed_neighbors`); the caller adds the dismissed-home and
      same-capture vetoes;
    - it is the record's first move: the event holds no source from this
      website at the incoming venue (`has_source_at(event, website, venue)`).
      A publisher whose two feeds disagree about the venue would otherwise
      flip the pin on every merge; a move back creates a twin, as before.

    A visible candidate wins over a suppressed one; anything but exactly one
    candidate declines. Returns (event id, old location id) or None.
    """
    if (not url or website_id is None or location_id is None or not crawl_event_dates
            or incoming_is_fallback or location_id not in (linked_location_ids or ())):
        return None
    url_key = normalize_url_for_identity(url)
    if (not _url_key_is_event_specific(website_id, url_key, listing_url_keys, url_name_counts)
            or not url_key_has_record_id(url_key)):
        return None
    norm_name = normalize_name_for_dedup(name)
    capture_key_venues = capture_key_venues or {}
    if not norm_name or set(capture_key_venues.get(url_key, ())) - {location_id}:
        return None
    index_key = (website_id, url_key)
    holders = existing_by_url.get(index_key, [])
    holder_venues = {h.get('location_id') for h in holders} - {None}
    if len(holder_venues) != 1 or location_id in holder_venues:
        return None
    holder_ids = {h['id'] for h in holders}
    names_at_url = url_name_counts.get(index_key, 0)
    hits = []
    for existing in holders:
        old_loc = existing.get('location_id')
        if (old_loc is None or old_loc == location_id or old_loc not in linked_location_ids
                or (dismissed_neighbors or {}).get(existing['id'], set()) & holder_ids):
            continue
        if (_locations_within(location_id, old_loc, location_coords)
                or same_place(old_loc, location_id, containment)
                or not should_repin_location(old_loc, location_id, linked_location_ids,
                                             containment)):
            continue
        old_name = existing['name']
        if normalize_name_for_dedup(old_name) != norm_name and (
                names_at_url != 1
                or normalize_name_for_dedup(old_name) in capture_names
                or not retitle_names_compatible(name, old_name)):
            continue
        if (_screening_versions_differ(name, old_name)
                or _level_markers_differ(name, old_name)):
            continue
        if not (crawl_event_dates & {d for d, _t in existing['slots']}):
            continue
        if is_archived is not None and is_archived(existing['id']):
            continue
        other_keys = {k for k in (event_url_keys or {}).get(existing['id'], ())
                      if k != url_key and url_key_has_record_id(k)
                      and _url_key_is_event_specific(website_id, k, listing_url_keys,
                                                     url_name_counts)}
        if any(set(capture_key_venues.get(k, ())) != {location_id} for k in other_keys):
            continue
        if has_source_at is not None and has_source_at(existing['id'], website_id, location_id):
            continue
        hits.append(existing)
    pool = [h for h in hits if not h.get('suppressed')] or hits
    if len(pool) != 1:
        return None
    return pool[0]['id'], pool[0]['location_id']


def report_dead_keepers(cursor, landings, listing_url_keys, url_key_name_counts):
    """Log `DEAD-KEEPER` for sources this merge put on a keeper-less hidden row.

    BL13 tripwire (2026-10-23, no behavior change). A suppressed dedupe loser
    with no `event_merge_redirects` row keeps catching fresh sources once its
    visible keeper is archived (renamed, delisted or re-pinned): no visible
    candidate qualifies, so the suppressed fallback wins and a live program
    shows nowhere. BL19 found 34 such carriers; 12 were real public programs.

    `landings`: {suppressed event id: {'name', 'sources': [(ce_id, website_id)]}}
    for the sources linked to suppressed rows that have no redirect and are not
    a reviewed match or source-identity owner. A row is reported when it shares
    a crawl_event (event_sources) or an event-specific URL (event_urls, exact
    string; specific on one of the incoming websites) with an ARCHIVED,
    non-suppressed row -- the likely dead keeper. Read-only; batched so the
    unindexed `event_urls.url` is scanned once per merge.
    Returns [(event_id, [(partner_id, partner_name, kinds)])].
    """
    if not landings:
        return []
    ids = sorted(landings)
    partners = {}  # event id -> {partner id: [name, set(kinds)]}

    def _add(eid, pid, pname, kind):
        if pid != eid:
            partners.setdefault(eid, {}).setdefault(pid, [pname, set()])[1].add(kind)

    def _in(values):
        return ','.join(['%s'] * len(values))

    ce_owner = {}
    urls_by_event = {}
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        cursor.execute("SELECT event_id, crawl_event_id FROM event_sources "
                       f"WHERE event_id IN ({_in(chunk)})", chunk)
        for eid, ce in cursor.fetchall():
            ce_owner.setdefault(ce, set()).add(eid)
        cursor.execute(f"SELECT event_id, url FROM event_urls WHERE event_id IN ({_in(chunk)})",
                       chunk)
        for eid, url in cursor.fetchall():
            sites = {w for _ce, w in landings[eid]['sources'] if w is not None}
            key = normalize_url_for_identity(url) if url else ''
            if any(_url_key_is_event_specific(w, key, listing_url_keys, url_key_name_counts)
                   for w in sites):
                urls_by_event.setdefault(url, set()).add(eid)
    ce_ids = sorted(ce_owner)
    for i in range(0, len(ce_ids), 1000):
        chunk = ce_ids[i:i + 1000]
        cursor.execute("SELECT es.crawl_event_id, e.id, e.name FROM event_sources es "
                       "JOIN events e ON e.id = es.event_id "
                       "WHERE e.archived = 1 AND e.suppressed = 0 "
                       f"AND es.crawl_event_id IN ({_in(chunk)})", chunk)
        for ce, pid, pname in cursor.fetchall():
            for eid in ce_owner.get(ce, ()):
                _add(eid, pid, pname, 'source')
    # Every holder of a URL is read, so a URL that carries more distinct names
    # than an event page should (a library branch calendar shared by
    # unrelated programs) is judged a listing even when its other holders are
    # archived -- the merge's own name counts see only in-window rows.
    urls = sorted(urls_by_event)
    holders = {}
    for i in range(0, len(urls), 1000):
        chunk = urls[i:i + 1000]
        cursor.execute("SELECT eu.url, e.id, e.name, e.archived, e.suppressed "
                       "FROM event_urls eu JOIN events e ON e.id = eu.event_id "
                       f"WHERE eu.url IN ({_in(chunk)})", chunk)
        for row in cursor.fetchall():
            holders.setdefault(row[0], []).append(row[1:])
    for url, rows in holders.items():
        names = {normalize_name_for_dedup(pname or '') for _pid, pname, _a, _s in rows}
        if len(names) > URL_IDENTITY_MAX_DISTINCT_NAMES:
            continue
        for pid, pname, archived, suppressed in rows:
            if archived and not suppressed:
                for eid in urls_by_event.get(url, ()):
                    _add(eid, pid, pname, 'url')

    report = []
    for eid in ids:
        if eid not in partners:
            continue
        found = sorted((pid, pname, '+'.join(sorted(kinds)))
                       for pid, (pname, kinds) in partners[eid].items())
        report.append((eid, found))
        sources = ', '.join(f'ce{ce}' for ce, _w in landings[eid]['sources'])
        keepers = '; '.join(f'e{pid} "{pname}" ({kinds})' for pid, pname, kinds in found[:5])
        more = f' (+{len(found) - 5} more)' if len(found) > 5 else ''
        print(f"  DEAD-KEEPER e{eid} \"{landings[eid]['name']}\" (suppressed, no redirect) "
              f"took {sources}; archived keeper(s): {keepers}{more}")
    return report


def _visible_url_twin(suppressed_id, name, url, website_id, crawl_event_id,
                      dates_overlap, existing_by_url, url_name_counts,
                      listing_url_keys, roster, dismissed_pairs,
                      redirect_survivors, reviewed_owner_ids):
    """The VISIBLE event that should take a source the matcher gave to a
    SUPPRESSED twin, or None.

    The name tiers prefer a visible candidate, but only among candidates they
    can SEE. Two shapes hide the visible canonical from them, so a hidden
    dedupe loser that still matches by venue + exact name keeps taking every
    fresh source, and the canonical starves and is archived:

    - the publisher RENAMED the event, so only the loser (created from the
      new title) shares the name: Climate Cafe w489, e200908 "Fall of Freedom:
      Erasure Poetry Workshop" vs suppressed e242112 "Excavating the Future..."
      on luma.com/36g32qr5, 2026-10-03;
    - the canonical was kept at its REAL venue and the loser at the source's
      home pin, so the venue tier only finds the loser (Untapped NY e170841 vs
      e215907; Tri-State Bi+ e101241 vs e255561).

    Both rows still hold the source's own event URL. The visible holder wins
    when all of these hold:

    - the URL is event-specific on this website (not a crawl/listing URL, and
      at most URL_IDENTITY_MAX_DISTINCT_NAMES distinct names behind it), and
      the suppressed match ITSELF holds it, so the two rows are URL twins;
    - the suppressed row is not an owner in `event_source_identities` (a
      reviewed editorial ownership decision stays binding), the visible twin
      is not itself an `event_merge_redirects` duplicate, and when the
      suppressed row has a redirect, its survivor must be this twin;
    - the pair is not in `dedupe_dismissed_pairs`;
    - the crawl_event's dates overlap the twin's;
    - when the twin's name differs from the source's, the same extraction
      pass did not also emit a row with the twin's exact (normalized) name.
      Such a row speaks for the twin, so this source is a different listing
      that shares a page (two gallery shows on one exhibition URL), not a
      rename. Exact only: fuzzy similarity vetoed templated series siblings
      ("Westchester 2nd Tuesday Bisexual Group" against the 4th-Tuesday twin,
      w3709) and was measured to block 5 correct recent handoffs, 0 wrong.

    Exactly one twin must qualify; anything else fails closed. Returns its id.
    """
    if suppressed_id in reviewed_owner_ids or not url or website_id is None:
        return None
    url_key = normalize_url_for_identity(url)
    if not _url_key_is_event_specific(website_id, url_key, listing_url_keys,
                                      url_name_counts):
        return None
    holders = existing_by_url.get((website_id, url_key), [])
    if not any(holder['id'] == suppressed_id for holder in holders):
        return None
    norm_name = normalize_name_for_dedup(name)
    survivor = redirect_survivors.get(suppressed_id)
    twins = set()
    for holder in holders:
        twin_id = holder['id']
        if twin_id == suppressed_id or holder.get('suppressed') or twin_id in twins:
            continue
        if twin_id in redirect_survivors or survivor not in (None, twin_id):
            continue
        if (min(twin_id, suppressed_id), max(twin_id, suppressed_id)) in dismissed_pairs:
            continue
        if not dates_overlap(twin_id):
            continue
        twin_name = normalize_name_for_dedup(holder['name'])
        if twin_name != norm_name and any(
                sibling_id != crawl_event_id and sibling_name
                and normalize_name_for_dedup(sibling_name) == twin_name
                for sibling_id, sibling_name in roster):
            continue
        twins.add(twin_id)
    return twins.pop() if len(twins) == 1 else None


REDIRECT_MAX_HOPS = 5


def resolve_redirect_survivor(duplicate_id, redirect_survivors, max_hops=REDIRECT_MAX_HOPS):
    """Follow `event_merge_redirects` from a duplicate to the end of its chain.

    A survivor can itself be merged away later (A -> B, then B -> C), so the
    live row is the last link. Returns (survivor_id, hops) with hops the ids
    walked in order (survivor last), or (None, hops) for a row with no
    redirect, a cycle, or a chain longer than `max_hops` (fail closed).
    """
    hops = []
    current = duplicate_id
    seen = {duplicate_id}
    while current in redirect_survivors:
        if len(hops) >= max_hops:
            return None, hops
        nxt = redirect_survivors[current]
        if nxt is None or nxt in seen:
            return None, hops
        seen.add(nxt)
        hops.append(nxt)
        current = nxt
    return (hops[-1] if hops else None), hops


def redirect_location_bridges(rows):
    """duplicate id -> {(loser_location_id, survivor_location_id): (websites, names)}.

    `rows` = [(duplicate_id, source_identities JSON)] from
    `event_merge_redirects`; only `location_bridge_v1` scopes count (the
    cross-venue decisions `reviewed_event_identity.record_merge` writes).
    `websites` are the publishers the decision reviewed and `names` their
    titles (`reviewed_event_identity.name_key`). Malformed JSON is skipped.
    """
    bridges = {}
    for duplicate_id, payload in rows:
        try:
            scopes = json.loads(payload or '[]')
        except (TypeError, ValueError):
            continue
        for scope in scopes if isinstance(scopes, list) else ():
            if not isinstance(scope, dict) or scope.get('policy') != \
                    reviewed_event_identity.LOCATION_BRIDGE_POLICY:
                continue
            venues = (scope.get('location_id'), scope.get('survivor_location_id'))
            if None in venues or scope.get('website_id') is None:
                continue
            websites, names = bridges.setdefault(duplicate_id, {}).setdefault(
                venues, (set(), set()))
            websites.add(scope['website_id'])
            if scope.get('name'):
                names.add(reviewed_event_identity.name_key(scope['name']))
    return bridges


def location_bridge_holds(event_id, location_id, event_location_id, website_id, name,
                          redirect_survivors, bridges):
    """True when a reviewed cross-venue merge (`location_bridge_v1`) put a row
    at `location_id` into `event_id` at `event_location_id` for this publisher
    or this title (`redirect_location_bridges` scopes).

    Read by the same-capture venue veto (BL25 (f)): Huntington's main-library
    "Huntington Financial Roundtable" 226771 (l5400) was merged into the
    Station-branch row 283342 (l10052) on 10-31, so a main-library listing of
    it is that reviewed event, not another venue's program (12-04 replay).
    """
    if event_id is None or location_id is None or event_location_id is None:
        return False
    key = reviewed_event_identity.name_key(name) if name else None
    for duplicate_id, survivor_id in redirect_survivors.items():
        if survivor_id != event_id:
            continue
        scope = (bridges or {}).get(duplicate_id, {}).get((location_id, event_location_id))
        if scope and (website_id in scope[0] or (key and key in scope[1])):
            return True
    return False


def redirect_route_target(duplicate_id, redirect_survivors, survivor_state, dismissed_pairs,
                          reviewed_owner_ids, location_id, same_place_fn,
                          *, dateless=False, dates_overlap=None,
                          website_id=None, name=None, location_bridges=None,
                          incoming_generic=False):
    """The visible survivor a source matched to a redirected duplicate should go to (BL14).

    The match tiers prefer visible candidates, but a hidden dedupe loser that
    is the only name/venue/date match still wins, and before 2026-10-16 the
    duplicate decision recorded in `event_merge_redirects` was read only by
    the URL-twin handoff (`_visible_url_twin`, which needs both rows to hold
    the source's own event URL). Renamed survivors ("Knit, Purl, or Crochet
    Blankets of Love" for "Craft Circle: Knitting and Crocheting"), listing
    URLs and survivors without the URL kept feeding the hidden row, so the
    survivor starved: 19 sources on 17 duplicates in the 10 days to
    2026-10-07, 186 sources on 74 duplicates in the 10 days to 2026-10-16.

    The source follows the redirect chain to its live end when all of these
    hold, and otherwise stays where it is (the previous behaviour):

    - the duplicate is not a reviewed source-identity owner
      (`event_source_identities`: editorial ownership stays binding);
    - no pair along the chain is in `dedupe_dismissed_pairs`;
    - the survivor is not suppressed; when archived, it must still have a
      date in the merge window that overlaps the source's (a survivor that
      starved and was archived while still listed is revived; a finished
      one-off is not handed next week's recurring listing, e.g. "Giants v
      Cardinals Watch Party" for the weekly NFL Sunday watch party). A
      dateless source never revives an archived survivor;
    - the survivor sits at the source's venue (same place, or containment)
      when both venues are known: a cross-venue duplicate decision does not
      authorize bypassing the cross-location guard (BL38). The one exception
      is a direct (one-hop) location bridge (`location_bridges`): the source
      names the loser's venue exactly, the loser still sits there, the
      survivor still sits at the venue the decision kept, and the source is
      from a publisher the decision reviewed or carries one of its reviewed
      titles exactly. `reviewed_event_identity` matches a bridge only for the
      reviewed URL + slots, so a new date or a fresh per-occurrence URL fell
      through to the hidden loser (nyc.gov w1 ce 1587376 "Bodyweight Circuit
      Training" on suppressed 206764 instead of 209115, 2026-10-16; the
      review had seen the NYC Parks w2 copies). An unreviewed publisher under
      another title stays put: "Halloween In Greenwich Village. Stand Up
      Show" sits on a loser merged into the Village Halloween Parade.

    `survivor_state(id)` returns {'suppressed', 'archived', 'location_id',
    'in_window'} or None. Returns the survivor id, or None.

    A SUPPRESSED survivor (the whole family is hidden, e.g. SoHarlem's shop
    hours 314478 with redirected 286367-286370) takes the source too since
    2026-11-08: the source is hidden either way, and on the survivor it stops
    re-feeding a merged-away row every crawl. See `redirect_route_decision`.
    """
    return redirect_route_decision(
        duplicate_id, redirect_survivors, survivor_state, dismissed_pairs,
        reviewed_owner_ids, location_id, same_place_fn, dateless=dateless,
        dates_overlap=dates_overlap, website_id=website_id, name=name,
        location_bridges=location_bridges, incoming_generic=incoming_generic)[0]


def redirect_route_decision(duplicate_id, redirect_survivors, survivor_state, dismissed_pairs,
                            reviewed_owner_ids, location_id, same_place_fn,
                            *, dateless=False, dates_overlap=None,
                            website_id=None, name=None, location_bridges=None,
                            incoming_generic=False):
    """(survivor_id, None) or (None, reason) for `redirect_route_target`'s rules.

    Exact-title revival (BL94, 2026-11-20): a listing whose normalized title
    equals the survivor's own name follows the redirect to an ARCHIVED survivor
    even without an overlapping date (the dedupe decision named this very
    program; a new date of it must not stay on the hidden loser: Bronx River
    298150 -> 291207, Nov 19). When the listing's venue is a generic pin
    (`incoming_generic`, `locations.generic_location`: "Manhattan (exact
    location unspecified)") and the duplicate itself sits on that same pin,
    the cross-venue rule does not stop it either: the reviewed merge already
    moved that pin's copy to the survivor's venue.

    `reason` names the rule that declined: 'reviewed_owner', 'no_chain',
    'dismissed', 'missing', 'archived' or 'cross_venue'. The caller keeps the
    source on the duplicate for all of them (2026-11-08: see
    `release_redirect_loser` for the one decline that does not).
    """
    if duplicate_id in reviewed_owner_ids:
        return None, 'reviewed_owner'
    survivor, hops = resolve_redirect_survivor(duplicate_id, redirect_survivors)
    if survivor is None:
        return None, 'no_chain'
    chain = [duplicate_id] + hops
    for a, b in zip(chain, chain[1:]):
        if (min(a, b), max(a, b)) in dismissed_pairs:
            return None, 'dismissed'
    state = survivor_state(survivor)
    if not state:
        return None, 'missing'
    exact_title = bool(name and state.get('name')
                       and normalize_name_for_dedup(name)
                       == normalize_name_for_dedup(state['name']))
    if state.get('archived'):
        if dateless or not ((state.get('in_window') and dates_overlap is not None
                             and dates_overlap(survivor)) or exact_title):
            return None, 'archived'
    survivor_loc = state.get('location_id')
    if (location_id is not None and survivor_loc is not None
            and not same_place_fn(survivor_loc, location_id)
            and not (exact_title and incoming_generic and len(hops) == 1
                     and (survivor_state(duplicate_id) or {}).get('location_id')
                     == location_id)):
        scope = (location_bridges or {}).get(duplicate_id, {}).get(
            (location_id, survivor_loc)) if len(hops) == 1 else None
        duplicate_state = survivor_state(duplicate_id) if scope else None
        if not (duplicate_state and duplicate_state.get('location_id') == location_id
                and (website_id in scope[0]
                     or reviewed_event_identity.name_key(name) in scope[1])):
            return None, 'cross_venue'
    return survivor, None


# ── Same-capture veto on a redirect survivor (2026-11-08) ─────────────────────
# The 11-08 merge left 7 fresh sources on 6 merged-away rows because the BL14
# handoff above was refused by the same-capture veto (_same_capture_conflict):
# a sibling listing of the same capture, under another title, already holds
# the survivor. The source then stayed on the HIDDEN duplicate, where nobody
# sees it and the next dedupe pass has to merge it again. Two shapes:
#
# - The survivor already runs every slot of the listing (w463 Sunday Skate
#   Club 200548 and its per-night DICE listings 304078/304094/309227; Recess
#   Grove "Jazz and Draw: featuring the Sohei Narita Band" -> 255543; the
#   Mehanata Y2K Thanksgiving Saturday -> Saturdays series 276875). The
#   reviewed merge and the schedule agree, so the listing follows the redirect
#   (BL25: listings a reviewed dedupe merge sends to an event are exempt from
#   the veto). Nothing new is shown; the source and URL join the survivor.
# - The survivor lacks a slot the listing brings (NYC Parks "Interval Walking
#   Sessions" at Torsney 311855 -> "Cardio Sculpt" 97638, which had stopped
#   running). Then the veto stands and the duplicate is RELEASED: the source is
#   matched as if the hidden row were not there, i.e. it creates (or is handed
#   to) a visible event, instead of hiding on a row merged away.
def redirect_survivor_covers(incoming_slots, survivor_slots):
    """Every incoming (date, clock) is a date the survivor lists at that clock.

    An unknown clock on either side does not disagree. Exact dates only (no
    weekday inference): this waives a veto, so it needs the survivor to show
    the very occurrence already.
    """
    if not incoming_slots or not survivor_slots:
        return False
    clocks_by_day = {}
    for day, clock in survivor_slots:
        clocks_by_day.setdefault(str(day), set()).add(_standardize_time(clock) or '')
    for day, clock in incoming_slots:
        clocks = clocks_by_day.get(str(day))
        clock = _standardize_time(clock) or ''
        if not clocks or not (not clock or '' in clocks or clock in clocks):
            return False
    return True


# The covers waiver is for a listing of the survivor's OWN program: one night
# of its series (Sunday Skate Club per-night pages, the Y2K Thanksgiving
# Saturday) or a title that starts like the survivor's ("Safaera Saturdays" ->
# "Safaera Saturdays @ The Delancey's Lower Level", "Loco Carnaval: TBA" ->
# "Loco Carnaval Sundays", "Jazz and Draw: featuring …" -> "Jazz & Draw with
# …"). A multi-date listing under another title that merely runs in the same
# weekly slot is another program (BL96, 2026-11-12: Brooklyn Museum "Manga
# Mornings", 6 Saturdays 10am, followed the redirect 240848 -> 219048 "Member
# Mornings: Art of Manga" although its sibling listing of that title held
# 219048; hand-split to 326781). Then the same-capture veto stands and the
# hidden duplicate is released as for a survivor that lacks a slot. The five
# waived routes in 30 days of run logs (.scratch/bl96/shapes/) were the four
# own-program cases above plus Manga Mornings.
def redirect_cover_is_own_program(name, survivor_name, incoming_slots):
    """Whether the covers waiver may apply to this listing (see above)."""
    if len({str(day) for day, _clock in incoming_slots or ()}) <= 1:
        return True

    def _head_words(title):
        parts = _subtitle_cut(_strip_status_marks(title or ''))
        return _ordered_significant_words(parts[0] if parts else title or '')

    mine = _ordered_significant_words(name or '')
    theirs = _ordered_significant_words(survivor_name or '')
    my_head, their_head = _head_words(name), _head_words(survivor_name)
    return bool((my_head and theirs[:len(my_head)] == my_head)
                or (their_head and mine[:len(their_head)] == their_head))


def release_redirect_loser(decline_reason, *, dateless, reviewed_match, vetoed_hidden_homes):
    """True when a source left on a redirected duplicate must not stay there.

    Only the same-capture decline (`decline_reason == 'same_capture'`, see the
    block comment above) releases: the capture itself shows the listing is not
    the survivor, so the duplicate's redirect claim does not cover it. Every
    other decline keeps the BL14 behaviour. A dateless listing never creates an
    event; a reviewed identity match and a dismissed-pair home handoff
    (`vetoed_hidden_homes`) keep their own paths.
    """
    return (decline_reason == 'same_capture' and not dateless
            and not reviewed_match and not vetoed_hidden_homes)


# ── Reviewed-title redirect fallback (2026-11-16) ─────────────────────────────
# A dedupe decision records the exact titles it reviewed (`source_identities`
# scopes: publisher, normalized title, venue, slots), but the redirect is only
# followed once a source has MATCHED the hidden duplicate. Posh re-slugs
# recurring instances and the same-capture veto releases a listing whose
# survivor runs another title (REDIRECT-LOSER-RELEASED), so a listing the
# reviewer already merged came back as a new visible row: Ritmos 60 w4462
# "Colombian Latin Party at the Famous Ritmos 60 Bar Astoria" / "Cocktails &
# Dance: …" -> 330014/330015 on 11-16, a re-run of 307097/307098 -> 255087
# (10-27). Before creating an event, a source whose publisher + exact
# normalized title + venue equal an ordinary reviewed scope of a still-hidden
# duplicate goes to that redirect's survivor, when the survivor still runs one
# of the incoming (date, clock) slots. The survivor-slot overlap keeps BL94's
# release for a survivor that stopped running ("Interval Walking Sessions" vs
# "Cardio Sculpt"), and exact-title equality keeps BL96's Manga Mornings out
# (its hidden row was "Free Member Mornings: Art of Manga"). Measured over the
# events created 2026-09-23..11-16 (.scratch/fix1116/code/bug1/): 21 rows the
# fallback would have folded, 20 of them later merged into that same survivor
# by dedupe; the 21st (w5005 "Ready To Play" 329086) was dismissed against its
# survivor on 11-15 although 11-11 had merged the same title into it.
def reviewed_title_redirect_index(redirect_rows):
    """(website_id, name_key, location_id) -> {duplicate_id} from ordinary scopes.

    `redirect_rows` = [(duplicate_id, source_identities JSON)]. Policy scopes
    (location bridges, reviewed unmapped umbrellas) and scopes without a venue
    are skipped: they have their own rules.
    """
    index = {}
    for duplicate_id, payload in redirect_rows:
        try:
            scopes = json.loads(payload or '[]')
        except (TypeError, ValueError):
            continue
        for scope in scopes if isinstance(scopes, list) else ():
            if (not isinstance(scope, dict) or scope.get('policy')
                    or scope.get('website_id') is None or scope.get('location_id') is None
                    or not scope.get('name')):
                continue
            key = (scope['website_id'], reviewed_event_identity.name_key(scope['name']),
                   scope['location_id'])
            index.setdefault(key, set()).add(duplicate_id)
    return index


def slots_overlap(incoming_slots, survivor_slots):
    """Some incoming (date, clock) is a date the survivor lists at a compatible clock."""
    clocks_by_day = {}
    for day, clock in survivor_slots or ():
        clocks_by_day.setdefault(str(day), set()).add(_standardize_time(clock) or '')
    for day, clock in incoming_slots or ():
        clocks = clocks_by_day.get(str(day))
        clock = _standardize_time(clock) or ''
        if clocks and (not clock or '' in clocks or clock in clocks):
            return True
    return False


def reviewed_title_redirect_target(website_id, name, location_id, incoming_slots, title_index,
                                   route_fn, is_hidden_fn, survivor_slots_fn):
    """The survivor a not-yet-matched source should join instead of creating an event.

    `route_fn(duplicate_id)` applies the BL14 redirect rules
    (`redirect_route_decision`) and returns the survivor or None;
    `is_hidden_fn(duplicate_id)` says whether the duplicate is still suppressed;
    `survivor_slots_fn(survivor_id)` returns its current (date, clock) slots.
    Ambiguous (two survivors) and slot-less cases return None.
    """
    if website_id is None or location_id is None or not name or not incoming_slots:
        return None
    duplicates = title_index.get(
        (website_id, reviewed_event_identity.name_key(name), location_id), ())
    survivors = set()
    for duplicate_id in sorted(duplicates):
        if not is_hidden_fn(duplicate_id):
            continue
        survivor = route_fn(duplicate_id)
        if survivor is not None and slots_overlap(incoming_slots, survivor_slots_fn(survivor)):
            survivors.add(survivor)
    return survivors.pop() if len(survivors) == 1 else None


# ── Dismissed-pair source-home veto ───────────────────────────────────────────
# `dedupe_dismissed_pairs` is a human/agent ruling that two events are
# DIFFERENT. The name/venue tiers never read it, so once a sibling listing's
# source had been moved back to its own event, the next crawl's copy of that
# listing fused onto the wrong one again (recheck 2026-10-04: Tami Luchow
# exhibit 254561 vs closing talk 277552, INSTINCTS 276485 vs reception/ArTalk
# 276644/276645, RU Open House 225277 vs OHNY Climate Imaginarium 226662/226663,
# Halloween del Perreo 265861 vs Thursday series 184837, Build the Future 158805
# vs Navy Yard Open House 264718).
#
# A fresh crawl_event has no event of its own yet, but its SOURCE IDENTITY does:
# earlier crawl_events from the same website for the same listing are linked to
# some event through `event_sources`. A listing's identity is: same website,
# same normalized name, and either the same event-specific URL or the same
# known venue. (So a shared exhibition page carrying a run and its reception
# stays two identities.) When the tier's winner is dismissed against an event
# holding that identity, attaching would put one listing on both sides of a
# "these are different" ruling, so the winner is skipped.
#
# Conservative by construction, and measured over 21 days of real links
# (.scratch/fix-20261005/merger-dismissed/replay_recent.py):
# - a winner whose name EQUALS the incoming name is never skipped (same-name
#   sibling sessions are out of scope; an exact-name bleed has no name signal);
# - a URL-only identity (same URL, other name) was tried and rejected: it
#   fired on every show of a festival sharing the umbrella's URL (United Solo
#   w195, 46 links) and on run-vs-benefit-night pairs;
# - a winner that already holds the identity (the unrepaired bleed) is only
#   skipped when the dismissed partner holds it at least as often AND carries
#   the incoming name exactly.
#
# Posting boards retitle every repeat of one listing. Park Slope Parents posted
# Dads Trivia as "Dads Trivia Night", "Dads Trivia Night at Sound & Fury" and
# "Dads Trivia Night 10/21 @ Sound & Fury @ 6:30pm", so the exact identity never
# matched and each new posting fused onto the venue's own Sound + Fury Trivia
# Nights (510) despite the 510/253403 dismissed pair (BL13, 2026-10-07). When
# no source matches exactly, a CORE identity is tried: same website, same known
# venue, and the same words once date/time shapes and the venue's own words are
# removed (_listing_core_words; at least two must remain). The home must carry
# that core in its own name and the candidate must not. Exact matches always
# decide first, so every verdict the exact identity reaches is unchanged.
DISMISSED_HOME_SOURCES_SQL = (
    "SELECT es.event_id, ce.url, ce.name, ce.location_id FROM event_sources es "
    "JOIN crawl_events ce ON ce.id = es.crawl_event_id "
    "JOIN crawl_results cr ON cr.id = ce.crawl_result_id "
    "WHERE cr.website_id = %s AND es.event_id IN ({placeholders})")


_CORE_MONTHS = frozenset(
    'jan feb mar apr may jun jul aug sep sept oct nov dec january february march '
    'april june july august september october november december'.split())
_CORE_WEEKDAYS = frozenset(
    'mon tue tues wed thu thur thurs fri sat sun monday tuesday wednesday thursday '
    'friday saturday sunday'.split())
_CORE_NUM_RE = re.compile(r'^\d{1,2}$')
_CORE_ORDINAL_RE = re.compile(r'^\d{1,2}(st|nd|rd|th)$')
_CORE_TIME_RE = re.compile(r'^\d{1,2}(am|pm)$')
_CORE_YEAR_RE = re.compile(r'^(\d{2}|\d{4})$')
CORE_NAME_MIN_WORDS = 2


def _listing_core_words(norm_name, venue_norm=''):
    """Words of a normalized listing name minus its date, time and venue words.

    Removes only date/time SHAPES (weekday names, a month with its day, M/D and
    a year, clock times) plus "at" and the venue's own name words, so "dads
    trivia night 10 21 sound fury 6 30pm" and "dads trivia night at sound fury"
    at Sound + Fury both give {dads, trivia, night}, while "Climate Imaginarium
    (Day 2)" keeps its 2. Compared as a set, only between names at the SAME
    known venue.
    """
    words = (norm_name or '').split()
    drop = [False] * len(words)
    for i, word in enumerate(words):
        if word in _CORE_WEEKDAYS or word == 'at':
            drop[i] = True
        elif word in _CORE_MONTHS:
            drop[i] = True
            if i + 1 < len(words) and (_CORE_NUM_RE.match(words[i + 1])
                                       or _CORE_ORDINAL_RE.match(words[i + 1])):
                drop[i + 1] = True
        elif _CORE_TIME_RE.match(word):
            drop[i] = True
            if i > 0 and _CORE_NUM_RE.match(words[i - 1]) and int(words[i - 1]) <= 12:
                drop[i - 1] = True
        elif word in ('am', 'pm') and i > 0 and _CORE_NUM_RE.match(words[i - 1]):
            drop[i] = drop[i - 1] = True
            if i > 1 and _CORE_NUM_RE.match(words[i - 2]) and int(words[i - 2]) <= 12:
                drop[i - 2] = True
        elif (_CORE_NUM_RE.match(word) and i + 1 < len(words)
              and _CORE_NUM_RE.match(words[i + 1])
              and 1 <= int(word) <= 12 and 1 <= int(words[i + 1]) <= 31):
            drop[i] = drop[i + 1] = True
            if i + 2 < len(words) and _CORE_YEAR_RE.match(words[i + 2]):
                drop[i + 2] = True
    venue_words = set((venue_norm or '').split())
    return frozenset(w for w, dropped in zip(words, drop)
                     if not dropped and w not in venue_words)


def _source_identity_counts(group_sources, url_key, norm_name, location_id):
    """Per-event count of prior same-website sources speaking for this listing.

    `group_sources` maps event_id -> [(url_key, norm_name, location_id), ...]
    (already restricted to the crawl_event's website). `url_key` is '' unless
    event-specific. Returns {event_id: count} for events with at least one hit.
    """
    counts = {}
    if not norm_name:
        return counts
    for event_id, sources in group_sources.items():
        hits = sum(1 for s_url, s_name, s_loc in sources
                   if s_name == norm_name
                   and ((url_key and s_url == url_key)
                        or (location_id is not None and s_loc == location_id)))
        if hits:
            counts[event_id] = hits
    return counts


def _dismissed_home_veto(candidate_id, partners, group_sources, url_key, norm_name,
                         location_id, event_name, venue_norm=None):
    """Skip `candidate_id` when a dismissed partner owns this listing.

    Returns None (no veto) or the tuple of partner ids holding the listing most
    often. `event_name(event_id)` reads an event's stored name. `venue_norm`
    (the normalized name of `location_id`) enables the core-identity fallback,
    which is consulted only when no source carries the exact identity; every
    name comparison below then uses core names.
    """
    if not partners:
        return None
    counts = _source_identity_counts(group_sources, url_key, norm_name, location_id)
    key = norm_name
    ident = normalize_name_for_dedup
    core = False
    if not counts and venue_norm is not None and location_id is not None:
        key = _listing_core_words(norm_name, venue_norm)
        if len(key) < CORE_NAME_MIN_WORDS:
            return None
        core = True

        def ident(name):
            return _listing_core_words(normalize_name_for_dedup(name or ''), venue_norm)
        for event_id, sources in group_sources.items():
            hits = sum(1 for _s_url, s_name, s_loc in sources
                       if s_loc == location_id
                       and _listing_core_words(s_name, venue_norm) == key)
            if hits:
                counts[event_id] = hits
    best = max((counts.get(p, 0) for p in partners), default=0)
    if not best:
        return None
    if core:
        # A core identity cannot tell apart two listings whose names differ
        # only by date (Common Ground's dismissed 10/30 vs 10/31 parties), and
        # a partner can hold a bleed of this listing (five Azure Day Party
        # postings sit on RIVA 108035). So the candidate is exempt when its own
        # name already covers the core, and a home must carry the core itself.
        if key <= ident(event_name(candidate_id)):
            return None
    elif ident(event_name(candidate_id)) == key:
        return None
    homes = sorted(p for p in partners if counts.get(p, 0) == best)
    if core:
        homes = [h for h in homes if ident(event_name(h)) == key]
        if not homes:
            return None
    held = counts.get(candidate_id, 0)
    if held:
        # Contested: the candidate holds this listing too (usually the
        # unrepaired bleed). Only an exact-name partner with at least as much
        # evidence outranks it.
        if best < held:
            return None
        homes = [h for h in homes if ident(event_name(h)) == key]
        if not homes:
            return None
    return tuple(homes)


# BL75 (2026-11-05). The identity above is name-bound, so a bare-titled listing
# reads a DORMANT catalog row's old same-name sources as its home even when the
# candidate it vetoes already holds the listing's own event page. Clay Space
# w5293: the studio's semester catalog rows (240669-240674, undated once the
# semester span lapsed) and one Sawyer section row per weekly slot (274511-
# 274526, each holding its `/schedules/activity-set/<id>` page) are dismissed
# pairs. On 10-25 and 11-02 the extraction titled sections with the bare course
# name ("Handbuilding Tableware"); the veto skipped section 274518, which holds
# that crawl_event's page, and the dormant handoff un-archived catalog row
# 240673 with the section's dates and URL (hand-repaired both times).
#
# A dormant home is reachable only through this handoff, and its evidence here
# is a title at the venue, never the page. So the permalink holder keeps the
# listing when EVERY home is dormant and NONE of the home's sources carried the
# page. A home in the dedup window (a live listing the repair placed) keeps the
# ordinary veto, and a candidate without the page is vetoed as before.
def permalink_holder_keeps_listing(candidate_id, homes, url_key, candidate_url_keys,
                                   group_sources, is_dormant):
    """True when the dismissed-pair veto of `candidate_id` in favour of `homes`
    must not stand (BL75). `url_key` is the crawl_event's event-specific page
    key ('' for a listing URL), `candidate_url_keys` the candidate's own event
    URL keys, `group_sources` {event_id: [(url_key, norm_name, location_id)]}
    as for `_dismissed_home_veto`, `is_dormant(event_id)` whether a home is
    outside the dedup window."""
    if not url_key or not homes or url_key not in candidate_url_keys:
        return False
    return all(is_dormant(home)
               and not any(s_url == url_key for s_url, _n, _l in group_sources.get(home, ()))
               for home in homes)


# BL25/BL85 (2026-11-04). The source identity above is NAME-bound, so it cannot
# see a dismissed partner that owns a listing under ANOTHER title. Pratt w536
# lists the 11/17 online GCPE session twice: "Grad Center for Planning and the
# Environment Virtual Information Session" (`…virtual-information-session-2/`)
# and "GCPE Graduate Admissions Information Session" (`…-session/`, Online).
# The user un-merged the virtual 278442 from the in-person 277086 on 10-18 and
# the `…-session/` page stayed on 278442, but every merge since sent the
# online listing to 277086: the venue tier finds the hidden dedupe loser 278408
# (exact name), whose 10-05 merge redirect (or URL twin) points at 277086, and
# the name identity found no "GCPE Graduate Admissions…" source on 278442. The
# 6pm slot and the URL were stripped by hand on 10-24, 11-01 and 11-04.
#
# The repair's own record of which listing belongs where is the partner's
# EVENT URL. So when a source would reach an event only through a HIDDEN row's
# dedupe decision (its URL twin, or its merge-redirect survivor: decisions that
# can predate the dismissal), that event is skipped when the crawl_event's
# permalink is event-specific on its website, a visible dismissed partner holds
# it as an event URL, and the event does not. The source then goes to that
# partner when the dismissed-pair handoff accepts it, and otherwise stays on the
# hidden row. The name tiers' own matches are NOT judged this way: over 30 days
# of real crawls that also vetoed Meetup and per-date pages a partner held by
# misattribution and created twins (2026-11-04 replay, v1). A candidate holding the permalink
# itself (contested, or a page two events legitimately share) is never
# skipped, and a listing/umbrella URL never counts (`_url_key_is_event_specific`:
# at most URL_IDENTITY_MAX_DISTINCT_NAMES names behind it), which is what made
# the source-URL-only identity misfire on festival umbrella pages (United Solo
# w195).
def _dismissed_url_owner_veto(candidate_id, partners, url_key, website_id, event_url_keys,
                              hidden_ids, listing_url_keys, url_key_name_counts):
    """Partners (tuple) owning this crawl_event's permalink that `candidate_id`
    lacks, or None. `event_url_keys` = {event_id: {normalized URL keys}}."""
    if not partners or not url_key or website_id is None:
        return None
    if not _url_key_is_event_specific(website_id, url_key, listing_url_keys,
                                      url_key_name_counts):
        return None
    if url_key in event_url_keys.get(candidate_id, ()):
        return None
    owners = tuple(sorted(p for p in partners
                          if p not in hidden_ids and url_key in event_url_keys.get(p, ())))
    return owners or None


# BL52 (2026-10-14). The processor groups same-titled rows even when each has
# its own permalink: that is right for a series listed once per date
# (/event/family-night-<date>/), but an extraction that gives distinct sessions
# the page's bare title fuses them too: Syosset's "Afternoon Book Discussion"
# (two books), QPL's "Back to Work" (topic sessions), ShapeShifter's six "New
# York Yoga Club — <date>" cards whose themed flows are separate rows. The fused
# source then lands on whichever event the name tiers pick, carrying every
# session's dates and URLs, and the dismissed-pair veto never fires because the
# winner's name equals the incoming name.
#
# The repair records which event each session belongs to: a dismissed partner
# of the winner holds that session's permalink. So once a source has matched,
# a session whose permalink a visible dismissed partner owns (and the winner
# does not) is routed to that partner. Dates are compared by start_date, the
# grouping map (`url_sessions`, or the older `session_details`) is only a
# record of which page listed which date, and the occurrences actually merged
# are still the crawl_event's own rows (a detail crawl may have rewritten them).
DISMISSED_SESSION_OWNERS_SQL = (
    "SELECT eu.event_id, eu.url FROM event_urls eu JOIN events e ON e.id = eu.event_id "
    "WHERE e.suppressed = 0 AND eu.event_id IN ({placeholders})")
DISMISSED_SESSION_DATES_SQL = (
    "SELECT DISTINCT event_id, start_date FROM event_occurrences "
    "WHERE event_id IN ({placeholders})")


def source_url_sessions(raw_data, is_listing_key):
    """{url_key: {start_date}} for a source fused from two or more permalinks.

    `is_listing_key(key)` says whether a normalized key is one of the website's
    own listing URLs; those say nothing about which session is which. Returns
    {} unless at least two event-specific permalinks remain.
    """
    if isinstance(raw_data, str):
        try:
            raw_data = json.loads(raw_data)
        except (ValueError, TypeError):
            return {}
    if not isinstance(raw_data, dict):
        return {}
    pairs = []
    if isinstance(raw_data.get('url_sessions'), dict):
        for page, occurrences in raw_data['url_sessions'].items():
            for occ in occurrences if isinstance(occurrences, list) else ():
                if isinstance(occ, (list, tuple)) and occ and occ[0]:
                    pairs.append((page, occ[0]))
    if not pairs and isinstance(raw_data.get('session_details'), list):
        # An undated session still names a permalink of the fused source
        # (BL85: Pratt cr 138799 fused the in-person `…-session-2/` record,
        # whose dates the extraction dropped, with the online `…-session/`
        # record's 11/17 6pm). It votes for no date, but it counts toward the
        # "fused from two or more permalinks" test and can be withheld.
        for variant in raw_data['session_details']:
            for session in (variant.get('sessions') or []) if isinstance(variant, dict) else ():
                if isinstance(session, dict) and session.get('url'):
                    pairs.append((session.get('url'), session.get('start_date') or None))
    sessions = {}
    for page, start in pairs:
        key = normalize_url_for_identity(page) if isinstance(page, str) else ''
        if key and not is_listing_key(key):
            dates = sessions.setdefault(key, set())
            if start:
                dates.add(str(start))
    if len(sessions) < 2 or not any(sessions.values()):
        return {}
    return sessions


def route_dismissed_sessions(target_id, url_dates, owners, owner_dates):
    """{start_date: home_id} for sessions that belong to a dismissed partner.

    `url_dates` = {url_key: {start_date}} from source_url_sessions. `owners` =
    {url_key: {event_id}} among the target and its visible dismissed partners.
    `owner_dates` = {event_id: {start_date}} of those partners.

    A permalink the target holds itself, or that nobody holds (a new session),
    stays with the target. One partner holding it takes its dates. Several
    partners holding one page (QPL lists two topic sessions on 005214) split
    it by the date each already carries; anything still ambiguous stays. A
    date listed by two pages is moved only when both send it to one home.
    """
    votes = {}
    for key, dates in url_dates.items():
        holders = owners.get(key, set())
        for start in dates:
            if not holders or target_id in holders:
                home = target_id
            else:
                candidates = (holders if len(holders) == 1 else
                              {h for h in holders if start in owner_dates.get(h, ())})
                home = next(iter(candidates)) if len(candidates) == 1 else target_id
            votes.setdefault(start, set()).add(home)
    return {start: homes.pop() for start, homes in votes.items()
            if len(homes) == 1 and target_id not in homes}


def source_url_slots(raw_data, is_listing_key):
    """{url_key: {(start_date, start_time)}} from a fused source's `url_sessions`
    (event-specific pages only; {} unless two or more pages carry slots)."""
    if isinstance(raw_data, str):
        try:
            raw_data = json.loads(raw_data)
        except (ValueError, TypeError):
            return {}
    if not isinstance(raw_data, dict) or not isinstance(raw_data.get('url_sessions'), dict):
        return {}
    slots = {}
    for page, occurrences in raw_data['url_sessions'].items():
        key = normalize_url_for_identity(page) if isinstance(page, str) else ''
        if not key or is_listing_key(key):
            continue
        for occ in occurrences if isinstance(occurrences, list) else ():
            if isinstance(occ, (list, tuple)) and occ and occ[0]:
                slots.setdefault(key, set()).add(
                    (str(occ[0]), (occ[1] if len(occ) > 1 and occ[1] else '')))
    return slots if len(slots) >= 2 else {}


def route_sessions_by_slot(target_id, url_slots, owners):
    """{(start_date, start_time): home_id} for slots one page lists and one
    other event owns (BL75 only). `route_dismissed_sessions` votes by date, so
    two sections meeting the same day (Clay Space's Saturday 10am and 2pm
    Center & Throw) stay ambiguous there; their start times tell them apart."""
    listed = {}
    for key, slots in url_slots.items():
        for slot in slots:
            listed.setdefault(slot, set()).add(key)
    routed = {}
    for slot, keys in listed.items():
        if len(keys) != 1:
            continue
        holders = owners.get(next(iter(keys)), set())
        if len(holders) == 1 and target_id not in holders:
            routed[slot] = next(iter(holders))
    return routed


def _dormant_dismissed_home_ok(cursor, home_id, location_id):
    """May a dismissed-pair home outside the dedup window take this source?"""
    if location_id is None:
        return False
    cursor.execute(
        "SELECT e.suppressed, e.location_id, "
        "       EXISTS (SELECT 1 FROM event_merge_redirects r WHERE r.duplicate_id = e.id) "
        "FROM events e WHERE e.id = %s", (home_id,))
    row = cursor.fetchone()
    return bool(row) and not row[0] and row[1] == location_id and not row[2]


# ── Sibling-listing veto ──────────────────────────────────────────────────────
# The one shape the name tiers cannot judge on their own: an UMBRELLA listing
# (an exhibition, a festival, a program strand) whose title is wholly contained
# in a sub-event's title. Every containment tier reads that as "the same event,
# described more fully" and fuses them — and because the umbrella carries a
# weeks-long run while the sub-event is one evening, the fusion drags the whole
# span onto a point event.
#
# BPL e220817 is the reference case: the exhibition "Machel Montano: Journey of
# a Soca King" (8/22–9/12) fused onto the talk "Journey of a Soca King:
# Elizabeth 'Lady' Montano on Machel Montano's Lyrics with Dr. Ottley & Melissa
# Noel" (8/27, 7–9pm). The exhibition's five significant words are a strict
# subset of the talk's thirteen, so `_subset_match` matches — and so does the
# 0.75 asymmetric containment tier at ratio 1.0, which is why vetoing the subset
# tier alone fixes nothing.
#
# Names alone cannot separate this from the legitimate "fuller title of the same
# event" shape. What CAN separate them is what the SOURCE says, and the veto
# fires only when all four of these agree:
#
# (One name shape DOES separate itself — "<run>" vs "<run> Opening Reception".
# It arrives through `_subevent_kind_extension` instead of C and needs T plus
# only ONE of U/S; see that function and `_sibling_listing_veto`'s docstring.)
#
#   C  the name relation is LOPSIDED CONTAINMENT — >= 0.75 of the shorter
#      name's words sit in the longer one (the same threshold the asymmetric
#      containment tier in `are_names_similar` uses, so the veto covers exactly
#      the pairs the containment family can reach), the longer adds >= 3 words,
#      and the shorter is not the longer's leading prefix (that shape is a
#      fuller title of one event, the exemption `_bare_name_vs_distinct_subtitle`
#      already makes).
#   S  the SAME extraction pass also emitted a different row that matches this
#      event cleanly (similar, and not through containment). That pass already
#      speaks for the event under its own name, so this lopsided row is a
#      second, different listing — not a re-spelling of the first.
#   U  same website, and both sides carry an event-specific permalink, and those
#      permalinks are disjoint. (Across sites a URL difference is free and
#      carries no evidence at all, which is why same-website is required.)
#   T  they share no occurrence SLOT (date + canonical start time). A shared slot
#      is the merger's strongest same-event corroboration for this rule — it
#      is also what separates the merges that would inject FOREIGN dates from
#      the ones that would not.
#
# Measured over all 90,500 non-exact (event, source crawl_event) name matches
# reachable through `event_sources` (.scratch/final2.py, 2026-08-30): 164 links /
# 144 distinct name pairs stop matching, 0 newly match — 0.18% of the non-exact
# merges. Hand-labelled: ~120 are genuinely distinct and ~21 are one event under
# two titles (~4 borderline). The wins are the known over-merge families — an
# umbrella vs its sub-events (Whitney's "Free Second Sundays" vs its two tours,
# "Zumba" vs "Ailey Summer Groove Zumba Masterclass", AMC "Private Theatre
# Rental" vs one film's, plus e220817 itself), NYPL "Early Literacy" siblings,
# We Speak NYC level variants, Grisly Pear's 8pm/10pm/midnight shows, bookmobile
# stops at different addresses, #NYTechWeek talks sharing a host suffix. The
# losses degrade to duplicate events, which /dedupe-events catches; the wins
# each stop foreign dates landing on a live event. That is the documented bias.
SIBLING_VETO_MIN_EXTRA_WORDS = 3
# Mirrors the 0.75 asymmetric-containment tier in `are_names_similar`: below it,
# the two names disagree too much for any containment tier to have fused them.
SIBLING_VETO_MIN_CONTAINMENT = 0.75


def _url_key_is_event_specific(website_id, url_key, listing_url_keys, url_key_name_counts):
    """True when a normalized URL key plausibly addresses ONE event on its site.

    Reuses the two tells `_match_by_url_identity` already trusts — the key is
    not one of the website's own crawl/listing URLs, and it does not carry more
    distinct event names than a detail page should — plus a host check, because
    a legacy relative row ("/events/2026/08/01/foo") normalizes to a key that can
    never equal the absolute spelling of the same page and would read as a
    spurious difference.
    """
    if not url_key:
        return False
    host = url_key.split('/', 1)[0].split('?', 1)[0]
    if '.' not in host:
        return False
    if (website_id, url_key) in listing_url_keys:
        return False
    return url_key_name_counts.get((website_id, url_key), 0) <= URL_IDENTITY_MAX_DISTINCT_NAMES


def _is_containment_match(name_a, name_b, min_extra=SIBLING_VETO_MIN_EXTRA_WORDS,
                          min_containment=SIBLING_VETO_MIN_CONTAINMENT):
    """True when the two names meet through LOPSIDED CONTAINMENT: at least
    `min_containment` of the shorter name's significant words sit in the longer,
    the longer adds at least `min_extra` words of its own, and the shorter is
    not the longer's leading significant-word prefix.

    Checked on both the raw and the stemmed word sets — either one showing the
    shape is enough, because either one is enough to drive the containment tiers
    in `are_names_similar`.

    The leading-prefix escape is what keeps the common legitimate shape out:
    "Matinee with Ry Daddy" vs "Matinee w/ Ry Daddy ft: <lineup>" is one show
    spelled two ways, and it always shares its opening run of words. An umbrella
    sits elsewhere in the longer title ("Machel Montano: Journey of a Soca King"
    against "Journey of a Soca King: Elizabeth ... on Machel Montano's Lyrics").
    """
    for stem in (False, True):
        words_a = get_significant_words(name_a, stem=stem)
        words_b = get_significant_words(name_b, stem=stem)
        if not words_a or not words_b or words_a == words_b:
            continue
        if len(words_a) <= len(words_b):
            short, long_name, short_words, long_words = name_a, name_b, words_a, words_b
        else:
            short, long_name, short_words, long_words = name_b, name_a, words_b, words_a
        if len(short_words & long_words) / len(short_words) < min_containment:
            continue
        if len(long_words - short_words) < min_extra:
            continue
        short_ordered = _ordered_significant_words(short)
        long_ordered = _ordered_significant_words(long_name)
        if stem:
            short_ordered = [stem_word(w) for w in short_ordered]
            long_ordered = [stem_word(w) for w in long_ordered]
        if short_ordered and long_ordered[:len(short_ordered)] == short_ordered:
            continue  # leading prefix — a fuller title of the same event
        return True
    return False


# ── Sub-event kind suffix ─────────────────────────────────────────────────────
# A sub-event of a run — an exhibition's opening reception, its artist talk, its
# press preview — is named by appending (or prepending) the KIND of thing it is
# to the run's own title. `_is_containment_match` is structurally blind to that
# shape: "ReLensing Opening Reception" adds only two words (under
# SIBLING_VETO_MIN_EXTRA_WORDS = 3) and leads with the run's exact title, which
# is the "fuller title of one event" escape that test makes on purpose. So the
# sibling veto returned False on its first line and every gallery's exhibition
# swallowed its own opening — 11 live events on 2026-08-31.
#
# The kind phrase is far stronger evidence than the lopsided containment the
# veto normally judges: "<title>" vs "<title> Opening Reception" names two
# different happenings, where "<title>" vs "<title>: <lineup>" does not. That is
# why this shape substitutes for conjunct C and, unlike C, does not need BOTH
# corroborating conjuncts — see `_sibling_listing_veto` for the T and (U or S)
# rule it carries instead.
#
# Deliberately excluded: bare "opening"/"closing"/"reception"/"preview"/"talk"/
# "tour". A greenmarket's "Opening" is its first market day, not a party held
# alongside the season; a film's "Preview" is the film. Those bare words name
# the thing itself as often as a satellite of it, and the multi-word phrases
# below carry the distinction without the ambiguity.
_SUBEVENT_KIND_PHRASES = frozenset({
    # Receptions and parties held alongside a run
    'opening reception', 'closing reception', 'artist reception',
    'artists reception', 'opening celebration', 'closing celebration',
    'opening party', 'closing party', 'launch party', 'opening night',
    'closing night', 'vernissage', 'finissage',
    # Talks, tours and walkthroughs attached to a run
    'artist talk', 'artists talk', 'gallery talk', 'curator talk',
    'curators talk', 'curatorial talk', 'artist presentation',
    'artists presentation', 'artist conversation', 'artists conversation',
    'curator tour', 'curators tour', 'curator led tour', 'gallery tour',
    'artist walkthrough', 'artists walkthrough',
    # Previews and private views ahead of a run
    'press preview', 'vip preview', 'member preview', 'members preview',
    'press view', 'private view', 'public opening',
    # Rehearsals an audience may attend, listed beside the performances they
    # prepare. "Donor Rehearsal: <program>" is a morning session for donors,
    # not a fuller title of the evening concerts: the NY Philharmonic's Bruce
    # Liu concerts sat inside the hidden donor-rehearsal row for two months
    # (267310, 2026-09-26) and the John Adams ones fused the same way on
    # 2026-11-24 (338302). Bare "rehearsal" is deliberately absent: a choir's
    # weekly "Rehearsal" or a play called "The Rehearsal" names the thing itself.
    'donor rehearsal', 'open rehearsal', 'working rehearsal',
    'public rehearsal', 'dress rehearsal', 'open dress rehearsal',
    'final dress rehearsal', 'invited dress rehearsal',
    # A family concert beside the concert of the same program is its own
    # ticketed, shortened performance at another hour, not a second session:
    # mmc.band lists "Park Avenue Chamber Symphony: Beethoven (Family Concert)"
    # at 2pm and "… Beethoven" at 5pm on Feb 6 2027 as two records, and the
    # merge put both on 333919 (split by hand 2026-11-20, 333976). The K path
    # still keeps them together when they share a (date, clock) slot. Other
    # audience words ("Family Storytime", "Kids Crafternoon", "(Sensory)")
    # name library programs or showings and are deliberately not kinds.
    'family concert',
})

# Dropped from the leftover before it is matched against a kind phrase, so
# "Art Exhibition Closing Reception: <title>" and "<title> — the Opening
# Reception" reduce to the phrase itself. Only connectives and the generic
# nouns for a run; nothing that could name a distinct happening.
_SUBEVENT_KIND_FILLER = frozenset({
    'the', 'a', 'an', 'and', 'of', 'for', 'with', 'at', 'to', 'on', 'in',
    'event', 'events', 'exhibition', 'exhibitions', 'exhibit', 'exhibits',
    'show', 'shows',
})


def _subevent_kind_extension(name_a, name_b):
    """Return the kind phrase when one name is the other plus a recognized kind
    of sub-event, else None.

    Matches both spellings sites use — trailing ("ReLensing Opening Reception")
    and leading ("Opening Reception: LIC Morphology") — on the normalized names,
    so punctuation between the title and the phrase is already gone.
    """
    norm_a = normalize_name_for_dedup(name_a)
    norm_b = normalize_name_for_dedup(name_b)
    if not norm_a or not norm_b or norm_a == norm_b:
        return None
    short, long_name = sorted((norm_a, norm_b), key=len)

    if long_name.startswith(short + ' '):
        leftover = long_name[len(short) + 1:]
    elif long_name.endswith(' ' + short):
        leftover = long_name[:-(len(short) + 1)]
    else:
        return None

    phrase = ' '.join(w for w in leftover.split() if w not in _SUBEVENT_KIND_FILLER)
    if phrase not in _SUBEVENT_KIND_PHRASES:
        return None

    # The shorter name already saying the kind means the longer one is a
    # DOUBLED spelling of the same listing, not a satellite of it — extractors
    # re-emit a prefix they already captured ("Artist Talk - America, the
    # Beautiful?" vs "Artist Talk - Artist Talk - America, the Beautiful?").
    # Splitting those is the one false-positive family in this shape.
    if re.search(r'\b' + re.escape(phrase) + r'\b', short):
        return None
    return phrase


class _CaptureRoster(list):
    """Names plus explicit Film rows from one captured publisher inventory."""
    def __init__(self):
        super().__init__()
        self.films = {}


def _film_sibling_listing_veto(name, url_key, website_id, crawl_event_id,
                                candidate, roster, listing_url_keys,
                                url_key_name_counts, event_url_keys):
    """Two separately named films co-listed at their own URLs stay separate.

    Require exact witnesses for BOTH titles in this capture, each explicitly
    classified Film. A shared showtime cannot erase the publisher's program
    partition. Missing witnesses, other publishers, listing URLs and ordinary
    spelling/screening-format variants provide no negative evidence.
    """
    films = getattr(roster, 'films', {})
    incoming = films.get(crawl_event_id)
    if (not incoming or candidate.get('website_id') != website_id
            or incoming != (normalize_name_for_dedup(name), url_key)):
        return False
    candidate_name = normalize_name_for_dedup(candidate.get('name') or '')
    if not candidate_name or candidate_name == incoming[0]:
        return False
    if not _url_key_is_event_specific(website_id, url_key, listing_url_keys,
                                      url_key_name_counts):
        return False
    keys = event_url_keys.get(candidate['id'], set())
    if url_key in keys:
        return False
    return any(sid != crawl_event_id and title == candidate_name
               and key != url_key and key in keys
               and _url_key_is_event_specific(website_id, key, listing_url_keys,
                                              url_key_name_counts)
               for sid, (title, key) in films.items())


def _kind_extension_on_core(name_a, name_b):
    """`_subevent_kind_extension`, also read past a leading presenter head.

    One publisher titles the family concert "Park Avenue Chamber Symphony:
    Beethoven (Family Concert)" (mmc.band w2263) while the orchestra's own site
    (w2175) lists the evening concert as bare "Beethoven": the presenter head
    hides the kind phrase, so the w2175 5pm concert re-fused onto the 2pm
    family row on 2026-11-27 (BL25 (a)). When the plain pair states no kind,
    the leading "Head:" segments are dropped from either side (each title
    keeps its last segment) and the pair is read again. A head that itself
    holds the kind ("Opening Reception: <title>") is already the leading
    spelling `_subevent_kind_extension` reads, so it is never dropped.
    """
    kind = _subevent_kind_extension(name_a, name_b)
    if kind:
        return kind
    cores = []
    for name in (name_a, name_b):
        segments = _colon_segments(name)
        head = normalize_name_for_dedup(' '.join(segments[:-1]))
        if len(segments) > 1 and not any(
                re.search(r'\b' + re.escape(phrase) + r'\b', head)
                for phrase in _SUBEVENT_KIND_PHRASES):
            cores.append((name, segments[-1]))
        else:
            cores.append((name, None))
    (a, core_a), (b, core_b) = cores
    for left, right in ((core_a, b), (a, core_b), (core_a, core_b)):
        if left and right:
            kind = _subevent_kind_extension(left, right)
            if kind:
                return kind
    return None


def _distinct_listing_titles(name_a, name_b):
    """True when two similar titles differ by a word, not by spelling.

    The plain similar-name shape of `_sibling_listing_veto` reads a pair only
    when this holds: "Story Time" / "Storytime" and "Women's" / "Womens" are
    one title spelled two ways, and a publisher that spells one weekly program
    both ways in one pass must not split it.
    """
    norm_a, norm_b = normalize_name_for_dedup(name_a), normalize_name_for_dedup(name_b)
    if not norm_a or not norm_b or norm_a.replace(' ', '') == norm_b.replace(' ', ''):
        return False
    return (get_significant_words(name_a, stem=True)
            != get_significant_words(name_b, stem=True))


def _leading_prefix_pair(name_a, name_b):
    """True when one title's significant words open the other's ("Drama With
    Your Mama" / "Drama with your Mama: Broadway Babies") — the "fuller title of
    one event" shape `_is_containment_match` exempts on purpose."""
    for stem in (False, True):
        words_a = _ordered_significant_words(name_a)
        words_b = _ordered_significant_words(name_b)
        if stem:
            words_a = [stem_word(w) for w in words_a]
            words_b = [stem_word(w) for w in words_b]
        short, long_words = sorted((words_a, words_b), key=len)
        if short and long_words[:len(short)] == short:
            return True
    return False


def _is_own_title_of(sibling_name, candidate_name):
    """True when a listing carries the candidate event's own title: the same
    normalized name, or the same significant words in another order ("Greenmarket
    at Grand Army Plaza" / "Grand Army Plaza Greenmarket")."""
    norm_s = normalize_name_for_dedup(sibling_name)
    norm_c = normalize_name_for_dedup(candidate_name)
    if not norm_s or not norm_c:
        return False
    if norm_s == norm_c:
        return True
    words_s = get_significant_words(sibling_name, stem=True)
    return bool(words_s) and words_s == get_significant_words(candidate_name, stem=True)


# Source URLs (and their titles) of one website that an event already holds,
# read by the U test of `_sibling_listing_veto` when the event belongs to
# another website (BL114), and by `_match_by_publisher_held_url`.
PUBLISHER_PERMALINK_SOURCES_SQL = (
    "SELECT ce.url, ce.name FROM event_sources es "
    "JOIN crawl_events ce ON ce.id = es.crawl_event_id "
    "JOIN crawl_results cr ON cr.id = ce.crawl_result_id "
    "WHERE es.event_id = %s AND cr.website_id = %s AND ce.url IS NOT NULL")


def _sibling_listing_veto(name, url_key, website_id, crawl_event_slots, crawl_event_id,
                          candidate, candidate_slots, roster,
                          listing_url_keys, url_key_name_counts, event_url_keys,
                          capture_claims=(), publisher_keys=None,
                          incoming_run=False, candidate_run=False):
    """Refuse a partial match contradicted by the captured program inventory.

    Explicit Film siblings use the exact-title/own-URL witnesses above, even
    with shared slots. The umbrella/sub-event rules below retain their
    historical slot corroboration. Exact name matches never reach here.

    Three name shapes reach the conjuncts, and they carry different weight:

    C  lopsided containment (`_is_containment_match`) — the names alone say
       nothing, so ALL of U, T and S must corroborate. Unchanged.
    K  a sub-event KIND extension (`_kind_extension_on_core`) — "<run>" vs
       "<run> Opening Reception", also past a presenter head. Here the name
       itself is the evidence: the phrase states that one is a satellite of
       the other. T still binds
       for this shape (after the explicit Film sibling exception above), but
       one corroborating witness is enough — either disjoint permalinks (U) or
       a clean sibling in the same pass (S). Requiring both left the two
       commonest real shapes unfixed: a gallery whose run and reception are
       both reachable only from listing pages has no permalinks to compare (U
       is unavailable), and a venue that publishes the talk on a different day
       than the run has no sibling in that pass (S is unavailable).
    P  any other similar pair whose titles differ by a word
       (`_distinct_listing_titles`; BL114, 2026-12-04). "Grand Army Plaza
       Menorah Lighting" vs "Grand Army Plaza Greenmarket", "Telenovela" (the
       exhibition) vs "Telenovela Karaoke Night …", "Krasner and Pollock: Past
       Continuous" vs "School Break Program—Krasner and Pollock" are neither
       containment nor kind, so the first three each fused a publisher's
       second listing onto the first. All of T, U and a strict S bind: the
       same pass lists the candidate under its OWN title (`_is_own_title_of`)
       as another listing, so the publisher has named both events. When one
       title opens the other (the "fuller title" shape: a library's bare
       "Drama With Your Mama" 11:45am card is the second session of "Drama
       with your Mama: Broadway Babies"), P also needs one side to be a
       multi-day run while the candidate is not (`incoming_run` /
       `candidate_run`): the Telenovela exhibition beside its own karaoke
       night. Not the reverse: a timed tour that reaches a row which once
       absorbed a span ("Exhibition Tour: “Untitled” (America) (Free Second
       Sundays)", Whitney) is still that tour.

    U is read for the publisher of the incoming listing, not the candidate's
    owner (BL114 / BL25 (a)): the candidate's permalinks from that website's
    sources (`publisher_keys`, a callable on the candidate id) and the
    listings of this capture already linked to it (`capture_claims`,
    [(crawl_event_id, name, url_key)]) count alongside its own URLs when it is
    the same website's row. 18002 is a GrowNYC row, yet it holds Prospect
    Park's greenmarket permalinks; 333919 is an mmc.band row, yet the
    orchestra's own capture put its family-concert page on it first.
    """
    if _film_sibling_listing_veto(
            name, url_key, website_id, crawl_event_id, candidate, roster,
            listing_url_keys, url_key_name_counts, event_url_keys):
        return True
    candidate_name = candidate.get('name') or ''
    if not candidate_name:
        return False
    kind_extension = _kind_extension_on_core(name, candidate_name)
    containment = not kind_extension and _is_containment_match(name, candidate_name)
    plain = (not kind_extension and not containment
             and _distinct_listing_titles(name, candidate_name)
             and ((incoming_run and not candidate_run)
                  or not _leading_prefix_pair(name, candidate_name)))
    if not (kind_extension or containment or plain):
        return False

    # T — after the explicit Film sibling exception, shared slots corroborate
    # every shape: this keeps a one-night show's "(Opening Night)" spelling
    # attached to the show it is, and a retitled listing at a new URL on its
    # own row.
    if crawl_event_slots and candidate_slots and (crawl_event_slots & candidate_slots):
        return False

    # U — both sides addressable by the incoming listing's publisher, and
    # addressed differently.
    def _disjoint_permalinks():
        if website_id is None:
            return False
        if not _url_key_is_event_specific(website_id, url_key, listing_url_keys,
                                          url_key_name_counts):
            return False
        own_keys = set(event_url_keys.get(candidate['id'], ()))
        if url_key in own_keys:
            return False
        keys = set(own_keys) if candidate.get('website_id') == website_id else set()
        if publisher_keys is not None:
            keys |= set(publisher_keys(candidate['id']))
        keys |= {claim[2] for claim in capture_claims
                 if claim[0] != crawl_event_id and claim[2]}
        # Only the event's own URLs say it holds this page: a source link is
        # history (a listing once merged there, maybe wrongly), so it can add
        # another permalink but never withdraw this one's difference.
        keys.discard(url_key)
        return any(_url_key_is_event_specific(website_id, key, listing_url_keys,
                                              url_key_name_counts)
                   and _url_key_is_event_specific(candidate.get('website_id'), key,
                                                  listing_url_keys, url_key_name_counts)
                   for key in keys)

    candidate_core = normalize_name_for_dedup(_colon_segments(candidate_name)[-1])

    # S — this extraction already emitted a clean match for the event.
    def _clean_sibling_in_pass():
        for sibling_id, sibling_name in roster:
            if sibling_id == crawl_event_id or not sibling_name:
                continue
            if (are_names_similar(sibling_name, candidate_name)
                    and not _is_containment_match(sibling_name, candidate_name)):
                return True
            # The candidate's title past its presenter head ("Beethoven (Family
            # Concert)" for "Park Avenue Chamber Symphony: Beethoven (Family
            # Concert)") is that same title from another publisher.
            if (kind_extension and candidate_core
                    and normalize_name_for_dedup(sibling_name) == candidate_core):
                return True
        return False

    # S, strict (P) — the same pass lists the candidate under its own title.
    def _own_title_in_pass():
        norm_name = normalize_name_for_dedup(name)
        for sibling_id, sibling_name in roster:
            if sibling_id == crawl_event_id or not sibling_name:
                continue
            if normalize_name_for_dedup(sibling_name) == norm_name:
                continue
            if _is_own_title_of(sibling_name, candidate_name):
                return True
        return False

    if kind_extension:
        return _disjoint_permalinks() or _clean_sibling_in_pass()
    if containment:
        return _disjoint_permalinks() and _clean_sibling_in_pass()
    return _own_title_in_pass() and _disjoint_permalinks()


# ── Same-capture partition veto (BL25) ────────────────────────────────────────
# One crawl_result is one publisher's inventory. When it lists two things at two
# different event-specific permalinks under clearly different titles, the
# publisher has already said they are two events, and they must not end up on
# one row. `are_names_similar` is far looser than that ("Sos26: Us" ~ "SOS26:
# The Addams Family (1991)", "Monday Meditation" ~ "Monday: Open Game Time for
# Adults", "Intro to xTool Fiber Laser" ~ "Intro to: Direct To Garment
# Printing"), so the second listing of a capture fused onto the first one's
# event, its own listing was lost, and its dates and URL bled onto the winner.
# 2026-10-11 recheck: 49 → 53 → 75 such live events per week, 123 of 131
# absorbed listings with no event of their own (Regal SOS26 at six theaters, RA
# w388, Hunterdon w5240, Oceanside w5247, Sachem w6013, Monmouth w5238, FUUB).
#
# A candidate event is refused when a SIBLING listing from the same capture —
# one already attached to it in this capture, or one whose name IS the event's
# name (so it will claim the event whichever order the two are merged in) —
# sits at a different event-specific URL and its title is not related to the
# incoming one (`same_capture_names_related`). The listing then falls through
# to the other tiers and, usually, creates its own event. Exact-name siblings
# are always related, so the multi-date listings of one event (a fresh LibCal
# id per occurrence) still group; a shared listing/calendar URL is no evidence
# at all and never fires it.
#
# Replayed over the event_sources linked 2026-09-20 → 10-12 (.scratch/bl25/
# replay.py): live events holding a name-divergent same-capture fusion fall
# 60 → 26, 53 → 29 and 75 → 28 per week, and none of the 1,506 live
# name-related same-capture groups is split. What still passes is mostly one
# show under two titles ("Fatherland" / "FATHERLAND – Q&A with …", "Matinee
# with Ry Daddy ft: …", "Sunday Platform with …"), which the relation keeps on
# purpose. Known losses, each degrading to a duplicate /dedupe-events catches:
# a LibCal room-change re-post ("Bridge * In the Loft today only"), a
# short-link vs long-link spelling of one DICE event, and two listings of one
# Harlem One Stop concert.
SAME_CAPTURE_MIN_NAME_RATIO = 0.5  # the 2026-10-11 detector's divergence cut
SAME_CAPTURE_VARIANT_RATIO = 0.8  # a re-worded copy of the event's own title
SAME_CAPTURE_MIN_SERIES_WORDS = 2

_TITLE_BREAK_RE = re.compile(
    r':|\s[-–—|]\s|—|\b(?:with|w/|ft|feat|featuring|presents?)\b', re.IGNORECASE)


def _lineup_only_title(name):
    """True for a title that is nothing but a performer list.

    Comedy clubs list each night of a named show under its lineup ("Ayanna
    Dookie, Dara Jemmott, Liam Dalton, …" on East Ville's "Stand Up
    Shenanigans", Westside's "Saturday Favs"). Such a title names no event of
    its own, so it is related to any sibling. Three or more short items and no
    title break (colon, spaced dash, "with"/"ft"/"presents"): "Families, Books,
    and Tunes Storytime - West Long Branch" is a title, not a lineup.
    """
    name = name or ''
    if _TITLE_BREAK_RE.search(name):
        return False
    items = [item.strip() for item in re.split(r',|&|\+|\band\b', name) if item.strip()]
    return len(items) >= 3 and all(len(item.split()) <= 4 for item in items)


# A spaced dash or pipe closes a title segment: "Arthritis Exercise - Virtual
# Program - Zoom" is the class, then its format, then its platform. A dash
# inside brackets is a range, not a break ("Storycraft (Kindergarten - Grade 5)").
_TITLE_SEGMENT_SEP_RE = re.compile(r'\s+[-–—|]\s+')
_BRACKET_DEPTH = {'(': 1, '[': 1, '{': 1, ')': -1, ']': -1, '}': -1}


def _title_segments(name):
    """`name` split at its top-level spaced dashes and pipes."""
    name = (name or '').strip()
    segments, start, depth, pos = [], 0, 0, 0
    while pos < len(name):
        sep = _TITLE_SEGMENT_SEP_RE.match(name, pos) if depth == 0 else None
        if sep:
            segments.append(name[start:pos])
            start = pos = sep.end()
            continue
        depth = max(0, depth + _BRACKET_DEPTH.get(name[pos], 0))
        pos += 1
    segments.append(name[start:])
    return [seg.strip() for seg in segments if seg.strip()]


def _strip_shared_trailing_segments(name_a, name_b):
    """Drop the trailing " - …" segments two titles have in common.

    A library calendar suffixes every class with its format and branch
    ("… - Virtual Program - Zoom", "… - Dix Hills"). Those segments describe
    how or where a program runs, not which program it is, yet a 23-character
    shared suffix lifted "Arthritis Exercise" vs "CardioFit" past the
    same-capture ratio (BL46, Half Hollow Hills w3880, e290122). Segments are
    compared normalized and popped from the end while both titles keep at
    least one segment of their own. Returns (core_a, core_b, suffix) with the
    shared segments normalized; the suffix is empty when nothing is shared.
    """
    segs_a, segs_b = _title_segments(name_a), _title_segments(name_b)
    shared = []
    while len(segs_a) > 1 and len(segs_b) > 1:
        tail = normalize_name_for_dedup(segs_a[-1])
        if not tail or tail != normalize_name_for_dedup(segs_b[-1]):
            break
        shared.insert(0, tail)
        segs_a.pop()
        segs_b.pop()
    return ' - '.join(segs_a), ' - '.join(segs_b), shared


def _strip_trailing_segments(name, suffix):
    """`name` without the normalized trailing `suffix` segments, if it ends so."""
    segs = _title_segments(name)
    if (suffix and len(segs) > len(suffix)
            and [normalize_name_for_dedup(s) for s in segs[-len(suffix):]] == suffix):
        return ' - '.join(segs[:-len(suffix)])
    return name


# A listing's scheduling status is not part of its name: Sachem w6013 posts the
# moved session of "Mutt-i-Grees Club: Nocturnal Critters" as "Nocturnal
# Critters - RESCHEDULED TO 10/29". Set aside as a trailing segment, bracket or
# leading "STATUS:" mark, never when nothing else would remain.
_STATUS_WORDS_RX = (r'(?:re-?scheduled|postponed|cancell?ed|sold[\s-]*out|new\s+date'
                    r'|date\s+change[ds]?|moved)')
_TRAILING_STATUS_RE = re.compile(
    r'(?:\s+[-–—|]\s+|\s*[(\[])\s*' + _STATUS_WORDS_RX + r'\b[^()\[\]]*[)\]]?\s*$',
    re.IGNORECASE)
_LEADING_STATUS_RE = re.compile(
    r'^\s*[(\[]?\s*' + _STATUS_WORDS_RX + r'\s*[)\]]?\s*[:!–—-]+\s*', re.IGNORECASE)


def _strip_status_marks(name):
    """`name` without a trailing or leading scheduling-status mark."""
    name = (name or '').strip()
    stripped = _LEADING_STATUS_RE.sub('', _TRAILING_STATUS_RE.sub('', name)).strip()
    return stripped if normalize_name_for_dedup(stripped) else name


def _colon_segments(name):
    """`name` split at its top-level "Head: rest" colons (`_split_on_subtitle_colon`)."""
    segments = []
    rest = (name or '').strip()
    while True:
        split = _split_on_subtitle_colon(rest)
        if not split:
            break
        segments.append(split[0])
        rest = split[1]
    segments.append(rest)
    return segments


def _strip_shared_leading_colon_heads(name_a, name_b):
    """Drop the leading "Head:" segments two titles have in common.

    "OHNY Weekend: BAT Clay Studio at Brooklyn Army Terminal" and "OHNY
    Weekend: BioBAT at …" are two sites of one festival. Like a shared format
    tail (BL46), the shared festival or program head lifts the ratio without
    saying which program a listing is (BL25, 2026-10-17: five OHNY events held
    12 sibling sites). Returns (core_a, core_b, head) with `head` the
    normalized shared segments, empty when nothing is shared; each title keeps
    at least one segment of its own.
    """
    segs_a, segs_b = _colon_segments(name_a), _colon_segments(name_b)
    # One publisher writes the same program head with a colon on one card and
    # a spaced dash on the next: FUUB w843 "Child's Play: Twelfth Night" /
    # "Child's Play - Holiday Camp (Election Day)" — the camp fused onto the
    # class at the 2026-10-15 merge (263713). Read the dash as the colon only
    # when the other title's colon head matches it.
    for segs, other in ((segs_a, segs_b), (segs_b, segs_a)):
        if len(segs) == 1 and len(other) > 1:
            dash = re.split(r'\s+[-–—]\s+', segs[0], maxsplit=1)
            if (len(dash) == 2 and dash[1].strip()
                    and normalize_name_for_dedup(dash[0])
                    == normalize_name_for_dedup(other[0])):
                segs[:] = dash
    shared = []
    while len(segs_a) > 1 and len(segs_b) > 1:
        lead = normalize_name_for_dedup(segs_a[0])
        if not lead or lead != normalize_name_for_dedup(segs_b[0]):
            break
        shared.append(lead)
        segs_a.pop(0)
        segs_b.pop(0)
    return ': '.join(segs_a), ': '.join(segs_b), ' '.join(shared)


_AT_VENUE_RE = re.compile(r'^(?P<program>.+?)\s+(?:at|@)\s+(?:the\s+)?(?P<venue>.+)$',
                          re.IGNORECASE)


def _at_venue_parts(name):
    """(program, venue) of "<program> at <venue>", normalized; None otherwise."""
    m = _AT_VENUE_RE.match((name or '').strip())
    if not m:
        return None
    program = normalize_name_for_dedup(m.group('program'))
    venue = normalize_name_for_dedup(m.group('venue'))
    return (program, venue) if program and venue else None


def _ordinal_sibling_names_differ(name_a, name_b):
    """Sibling listings that differ only by an explicit cohort marker (BL62).

    A bare trailing Roman numeral ("Beethoven Piano Sonatas II" / "III"), a
    numbered or Roman skill level ("Level I" / "Level II") or disjoint age /
    grade bands ("for ages 9-13" / "13-17") are near-identical titles, so the
    0.5 ratio below reads them as one listing. At two permalinks of one
    capture they are two events; `are_names_similar` already says so through
    `is_false_positive`.
    """
    return bool(name_a and name_b and (
        _numbered_levels_differ(name_a, name_b)
        or trailing_roman_ordinal_mismatch(name_a, name_b)
        or explicit_disjoint_age_band_mismatch(name_a, name_b)))


def same_capture_names_related(name_a, name_b, head='', *, program_affixes=True):
    """May two listings of ONE capture, at different permalinks, be one event?

    True when the titles are the same or near-same (normalized ratio >= 0.5),
    when one is the other's leading or trailing run of (stemmed) words
    ("Nice Try" / "Nice Try ft: …", "Unzipped" / "Isaac Mizrahi in UNZIPPED"),
    when either is a bare performer list, or when both open with every
    significant word of `head` — the receiving event's own name — and that name
    has at least two ("Sunday Platform with Jean Rohe" / "… with Curt Collier"
    on "Sunday Platform"). The head rule is what keeps a shared one-word brand
    ("Ritmos: …", "SOS26: …") or a shared program prefix that is not the event
    ("Child's Play: Legally Blonde Jr." / "Child's Play - Holiday Camp") from
    passing as a series. Trailing " - …" segments both titles share (a format
    or branch tail, "… - Virtual Program - Zoom") are set aside first, so the
    verdict rests on the program names in front of them (BL46).

    With `program_affixes` (the same-capture veto; a same-URL retitle check
    passes False) three more affixes carry no verdict (BL25, 2026-10-18): a
    scheduling-status mark ("… - RESCHEDULED TO 10/29"), a shared leading
    "Head:" that is not the event's own name ("OHNY Weekend: …"), and a shared
    " at <venue>" tail ("Yoga at Pier 35" / "Zumba at Pier 35"). A title that
    is nothing but the other's venue ("Brooklyn Army Terminal" beside "BioBAT
    at Brooklyn Army Terminal") names the building, not that program.
    """
    if program_affixes:
        name_a, name_b = _strip_status_marks(name_a), _strip_status_marks(name_b)
    # Symbol-graded levels normalize to one title (BL102).
    if symbol_level_mismatch(name_a, name_b):
        return False
    norm_a = normalize_name_for_dedup(name_a or '')
    norm_b = normalize_name_for_dedup(name_b or '')
    if not norm_a or not norm_b or norm_a == norm_b:
        return True
    if _ordinal_sibling_names_differ(name_a, name_b):
        return False
    # Concurrent graded sessions (tier / rating floor / format / slot) are
    # separate listings however much of the title they share (2026-11-08).
    if _skill_tiers_differ(name_a, name_b):
        return False
    # A program's English and Mandarin sessions.
    if language_variant_mismatch(name_a, name_b):
        return False
    # One studio's oil / watercolor / acrylic classes (BL25 (e)).
    if _painting_media_differ(name_a, name_b, norm_a, norm_b):
        return False
    # Two headliners sharing only "+ Special Guests TBA" (BL43b): the shared
    # tail alone lifts the ratio past the threshold.
    if _placeholder_lineup_differs(name_a, name_b):
        return False
    if _lineup_only_title(name_a) or _lineup_only_title(name_b):
        return True
    # A shared format/branch tail (" - Virtual Program - Zoom", BL46) carries
    # no verdict either: judge the titles by what remains in front of it, and
    # read the event's own name the same way. The lineup test above stays on
    # the full titles: a stripped core like "Jean d'Armes, Lord Fascinator,
    # Laura Lynn" (RA "<lineup> - Dead Letter No.9" nights) or "Fania's World
    # of Flavors, Smells, and Colors" is a title, not a bare performer list.
    core_a, core_b, suffix = _strip_shared_trailing_segments(name_a, name_b)
    if suffix:
        # Unless the shared tail IS the event: "<DJ> - Friends In High Places"
        # nights of a series named "Friends In High Places" (the trailing twin
        # of the head rule below, with the same two-word floor).
        head_words = _ordered_significant_words(head or '')
        if (len(head_words) >= SAME_CAPTURE_MIN_SERIES_WORDS
                and head_words == _ordered_significant_words(' '.join(suffix))):
            return True
        name_a, name_b = core_a, core_b
        head = _strip_trailing_segments(head, suffix)
        norm_a = normalize_name_for_dedup(name_a)
        norm_b = normalize_name_for_dedup(name_b)
        if not norm_a or not norm_b or norm_a == norm_b:
            return True
    full_a, full_b = name_a, name_b
    if program_affixes:
        # A shared leading "Head:" that IS the event's name stays: those are
        # nights of one series ("The Invasion: <host> Invades" on "The
        # Invasion"), judged on the full titles as before.
        core_a, core_b, lead = _strip_shared_leading_colon_heads(name_a, name_b)
        if lead and lead != normalize_name_for_dedup(head or ''):
            name_a, name_b = core_a, core_b
        venue_a, venue_b = _at_venue_parts(name_a), _at_venue_parts(name_b)
        bare_a, bare_b = normalize_name_for_dedup(name_a), normalize_name_for_dedup(name_b)
        if (venue_a and bare_b == venue_a[1]) or (venue_b and bare_a == venue_b[1]):
            return False
        if venue_a and venue_b and venue_a[1] == venue_b[1]:
            if venue_a[0] == venue_b[0]:
                return True
            name_a, name_b = venue_a[0], venue_b[0]
        norm_a = normalize_name_for_dedup(name_a)
        norm_b = normalize_name_for_dedup(name_b)
        if not norm_a or not norm_b or norm_a == norm_b:
            return True
    # SequenceMatcher is not symmetric ("potluck halloween" vs "jacobdior
    # presents halloween" scores 0.53 one way, 0.49 the other); the lower score
    # keeps the verdict independent of merge order.
    ratio = min(difflib.SequenceMatcher(None, norm_a, norm_b).ratio(),
                difflib.SequenceMatcher(None, norm_b, norm_a).ratio())
    if ratio >= SAME_CAPTURE_MIN_NAME_RATIO:
        return True
    words_a = [stem_word(w) for w in norm_a.split()]
    words_b = [stem_word(w) for w in norm_b.split()]
    short, long_words = sorted((words_a, words_b), key=len)
    if long_words[:len(short)] == short or long_words[-len(short):] == short:
        return True
    head_words = _ordered_significant_words(head or '')
    if len(head_words) >= SAME_CAPTURE_MIN_SERIES_WORDS:
        n = len(head_words)
        if (_ordered_significant_words(full_a)[:n] == head_words
                and _ordered_significant_words(full_b)[:n] == head_words):
            return True
    return False


def _name_closeness(norm_a, norm_b):
    """Order-independent difflib ratio of two normalized names."""
    return min(difflib.SequenceMatcher(None, norm_a, norm_b).ratio(),
               difflib.SequenceMatcher(None, norm_b, norm_a).ratio())


def same_capture_reserving(name, head, listings, own_names=frozenset(), *,
                           elsewhere=None):
    """Listings of one capture that hold the event named `head` against `name`.

    `listings` = [(ce_id, name, norm_name, url_key)], the other listings of the
    capture. A listing titled exactly like the event reserves it however the
    merge orders the two. So does a near-identical variant of the event's
    title (ratio >= SAME_CAPTURE_VARIANT_RATIO) when `name` is unrelated to it
    (`same_capture_names_related`), unless an event already
    carries that listing's exact title (`own_names`, normalized), where it will
    go instead. Without the second rule the first listing by id owned the
    event: Talon Bar 110256 "Slander Factory at Talon Bar! … Every Thurs. in
    Bushwick" kept "Slander Factory Comedy" and lost "… Every Thurs. in
    Brooklyn" to a duplicate (BL25 repair, 2026-10-12).

    `elsewhere(sibling_id)` is True when that listing sits at a known venue
    that is not the event's: it could never join the event (cross-location
    guard), so it reserves nothing. NYC Parks "Cardio Sculpt" at Chelsea /
    Queensbridge / Sunnyside held 97638 at Torsney against "Interval Walking
    Sessions" (BL94, 2026-11-08).
    """
    head_norm = normalize_name_for_dedup(head or '')
    norm = normalize_name_for_dedup(name or '')
    if not head_norm or head_norm == norm:
        return []
    incoming_related = None
    reserving = []
    for sibling_id, sibling_name, sibling_norm, sibling_key in listings:
        if not sibling_norm or sibling_norm == norm:
            continue
        if elsewhere is not None and elsewhere(sibling_id):
            continue
        if sibling_norm != head_norm:
            if sibling_norm in own_names:
                continue
            if incoming_related is None:
                incoming_related = same_capture_names_related(name, head, head)
            if (incoming_related
                    or _name_closeness(sibling_norm, head_norm) < SAME_CAPTURE_VARIANT_RATIO):
                continue
        reserving.append((sibling_id, sibling_name, sibling_key))
    return reserving


def edition_key_of(raw_data):
    """The `edition_key` processor.group_event_occurrences stamped, or None."""
    if isinstance(raw_data, str):
        try:
            raw_data = json.loads(raw_data)
        except (ValueError, TypeError):
            return None
    if isinstance(raw_data, dict) and isinstance(raw_data.get('edition_key'), str):
        return raw_data['edition_key']
    return None


# Sources of the same site whose edition keys an event "holds" (BL88 11-20:
# a crawl_event linked to more than one event, i.e. a listing whose dates were
# shared out by title-holder or session routing, claims none of them).
EDITION_HOLDINGS_SQL = (
    "SELECT ce.raw_data FROM event_sources es "
    "JOIN crawl_events ce ON ce.id = es.crawl_event_id "
    "JOIN crawl_results cr ON cr.id = ce.crawl_result_id "
    "WHERE es.event_id = %s AND cr.website_id = %s AND ce.id <> %s "
    "AND ce.raw_data LIKE %s "
    "AND NOT EXISTS (SELECT 1 FROM event_sources es2 "
    "WHERE es2.crawl_event_id = es.crawl_event_id AND es2.event_id <> es.event_id)")


def edition_conflict(incoming_key, held_keys):
    """An edition must not join an event the same site's sources hold for
    other editions only (user ruling 2026-11-11: texts that disagree on a
    price, age band or class count are separate events). Keys match by
    conflict, not equality (`session_details.editions_conflict`): "47 329"
    and "47" are one edition, "47" and "52" are two. Events whose sources
    carry no edition key are open to any edition, so the first edition of a
    previously fused event keeps it and the others split off."""
    return (incoming_key is not None and bool(held_keys)
            and all(editions_conflict(incoming_key, held) for held in held_keys))


def _same_capture_conflict(name, url_key, website_id, head, siblings,
                           listing_url_keys, url_key_name_counts):
    """The first sibling listing that rules `name` off the event named `head`.

    `siblings` = [(crawl_event_id, name, url_key)] from the same capture. Both
    URLs must be event-specific (`_url_key_is_event_specific`) and different;
    then an unrelated title is a conflict. Returns that sibling's name or None.
    """
    if not _url_key_is_event_specific(website_id, url_key, listing_url_keys,
                                      url_key_name_counts):
        return None
    for _sibling_id, sibling_name, sibling_key in siblings:
        if not sibling_key or sibling_key == url_key:
            continue
        if not _url_key_is_event_specific(website_id, sibling_key, listing_url_keys,
                                          url_key_name_counts):
            continue
        if not same_capture_names_related(name, sibling_name, head):
            return sibling_name
    return None


# Venue labels that name no place (the website fallback tier's set), and the
# online ones ("Virtual via Discord" is the Adelphi counselor series' own
# per-date card, not another venue). Two resolved venues closer than
# VENUE_VETO_MIN_KM are one building under two rows.
GENERIC_VENUE_LABELS = frozenset({
    '', 'online', 'virtual', 'zoom', 'tba', 'tbd', 'in person', 'various',
    'multiple locations', 'not specified', 'na', 'n a'})
_ONLINE_VENUE_LABEL_RE = re.compile(
    r'\b(?:online|virtual(?:ly)?|zoom|discord|webinar|livestream(?:ed)?|live stream|'
    r'remote|teams|google meet|youtube|facebook live|twitch)\b')
VENUE_VETO_MIN_KM = 0.3


# A capture that lists one title at two event-specific permalinks, at two
# named venues and on different dates, lists two events: Trivia AD (w6526)
# "Gilmore Girls Trivia" at Slattery's (4211, Dec 7 / Jan 12) and at Lovesick
# (Nov 30, venue not in `locations`). Exact titles are always related, so the
# partition veto above never fires; the incoming venue is unresolved, so no
# location tier refuses it; and the row already held the Lovesick page from an
# earlier capture that grouped both cards, so the URL tier took it (BL25 (f),
# cr 147900, 2026-11-27). The sibling that sits at the event's own venue
# reserves the event against a listing that names another place.
def same_capture_venue_conflict(name, url_key, website_id, incoming_slots, siblings,
                                listing_url_keys, url_key_name_counts, *,
                                sibling_slots, sibling_at_event_venue,
                                incoming_elsewhere):
    """The first sibling listing that holds the event at its own venue against
    an incoming listing of the same (or a related) title at another venue.

    `siblings` = [(crawl_event_id, name, url_key)] of the same capture.
    `incoming_elsewhere` is True when the incoming listing names a place that
    is not the event's (decided by the caller); `sibling_at_event_venue(id)`
    when that listing's resolved venue is the event's; `sibling_slots(id)` its
    (date, time) slots. Both permalinks must be event-specific and different,
    and the two listings must share no slot: one occurrence printed twice with
    two venue spellings stays one event. Returns the sibling's name or None.
    """
    if not incoming_elsewhere:
        return None
    if not _url_key_is_event_specific(website_id, url_key, listing_url_keys,
                                      url_key_name_counts):
        return None
    for sibling_id, sibling_name, sibling_key in siblings:
        if not sibling_key or sibling_key == url_key:
            continue
        if not _url_key_is_event_specific(website_id, sibling_key, listing_url_keys,
                                          url_key_name_counts):
            continue
        if not sibling_at_event_venue(sibling_id):
            continue
        if incoming_slots & sibling_slots(sibling_id):
            continue
        return sibling_name
    return None


# ── Series-subtitle members (BL88) ────────────────────────────────────────────
# A library calendar titles each screening of a recurring slot "<series> -
# <film>" at its own permalink, beside a bare "<series>" card for the slots
# whose film is not announced yet (Sachem w6013 "EVENING MOVIE (In Person) -
# Frankenstein" next to "Evening Movie (in Person)", 2026-11-05). Every name
# tier fuses them: the bare name is a substring of the titled one, the dash is
# not a subtitle colon (`_bare_name_vs_distinct_subtitle`), the titled card
# opens with the series (the "fuller title" escape of `_is_containment_match`
# and `same_capture_names_related`), and `_sibling_listing_veto`'s shared-slot
# corroboration passed because the series row still held the date from the
# capture before the film was announced. Three films sat on the series row
# (split by hand into 314917/314918/314919) and 250819 "AFTERNOON MOVIE (In
# Person) - Carolina Caroline" held the afternoon series plus four other films.
#
# The evidence is the capture itself: the same publisher, in the same pass,
# lists another member of the series (the bare series or another "<series> -
# <title>") at a different event-specific permalink, and does not give that
# member this card's slot. Shared slots there mean one occurrence printed
# twice ("Fatherland" / "FATHERLAND – Q&A with …" on the same showtime), which
# stays one event. The series must carry two significant words, and a subtitle
# that is a lineup ("ft: …", a bare performer list), a status mark or only a
# date/number is not a member title ("Nice Try ft: …" is the same show).
_SERIES_DASH_RE = re.compile(r'\s+[-–—]\s+')


def _presents_colon(name):
    """(head, subtitle) at a top-level colon right after "presents"/"present"
    ("The Stand Presents: Erica Nicole Clark, …"), else None.
    `_split_on_subtitle_colon` skips that colon on purpose: there the title is
    what follows "presents", here the head is the venue's TBA slot title."""
    depth = 0
    for i, ch in enumerate(name):
        depth = max(0, depth + _BRACKET_DEPTH.get(ch, 0))
        if ch == ':' and depth == 0:
            head, subtitle = name[:i].strip(), name[i + 1:].strip()
            words = head.split()
            if (head and subtitle and words
                    and re.sub(r'[^a-z]', '', words[-1].lower()) in ('presents', 'present')):
                return head, subtitle
    return None


def _subtitle_cut(name, *, presents_colon=False):
    """(head, subtitle) at the first top-level spaced dash or subtitle colon
    (`_split_on_subtitle_colon`: never a clock or "ft:" colon), else None.
    `presents_colon` also accepts a colon right after "presents" (BL96)."""
    name = name or ''
    cut = None
    depth = 0
    pos = 0
    while pos < len(name):
        if depth == 0:
            m = _SERIES_DASH_RE.match(name, pos)
            if m:
                cut = (pos, m.end())
                break
        depth = max(0, depth + _BRACKET_DEPTH.get(name[pos], 0))
        pos += 1
    for colon in (_split_on_subtitle_colon(name),
                  _presents_colon(name) if presents_colon else None):
        if colon is None:
            continue
        colon_pos = next((i for i, ch in enumerate(name)
                          if ch == ':' and name[:i].strip() == colon[0]), None)
        if colon_pos is not None and (cut is None or colon_pos < cut[0]):
            cut = (colon_pos, colon_pos + 1)
    if cut is None:
        return None
    head, subtitle = name[:cut[0]].strip(), name[cut[1]:].strip()
    return (head, subtitle) if head and subtitle else None


def series_subtitle_parts(name):
    """(series, subtitle) of "<series> - <subtitle>" / "<series>: <subtitle>", else None.

    Splits at the first top-level spaced dash or subtitle colon
    (`_split_on_subtitle_colon`: never a clock or "ft:" colon). Only a
    member-title shape counts; see the block comment above.
    """
    parts = _subtitle_cut(_strip_status_marks(name or ''))
    if parts is None:
        return None
    series, subtitle = parts
    if len(_ordered_significant_words(series)) < SAME_CAPTURE_MIN_SERIES_WORDS:
        return None
    if _session_label_subtitle(subtitle):
        return None
    first = re.sub(r'[^a-z/]', '', subtitle.split()[0].lower())
    if first in _LINEUP_MARKERS or first == 'w/' or _lineup_only_title(subtitle):
        return None
    if first in ('a', 'an'):
        return None  # a tagline ("Studio Social: A Happy Hour Studio Session")
    if subtitle.rstrip().endswith('+'):
        return None  # a lineup tail ("KEIN KLUB: Martyn, Kendal +")
    return series, subtitle


# Subtitles that label a session, performance or room of ONE program rather
# than name a member of a series (2026-11-05 replay: "- Second Set" / "- First
# Set" at Smalls, "Sensory Day - Afternoon Session", "Other Bodies - Opening
# Night", "Tilt!: Sensory-Friendly", "Got2Lindy … – GREAT ROOM",
# "Foundations Course — Wednesday Mornings", "… - Final Show, MC'd by …").
_SESSION_LABEL_WORDS = frozenset(
    'morning mornings afternoon afternoons evening evenings night nights day days '
    'session sessions set sets seating seatings show shows performance performances '
    'early late first second third final last matinee matinees weekday weekdays '
    'weekend weekends teen teens adult adults kids family'.split())
_PERFORMANCE_VARIANT_RE = re.compile(
    r'\b(?:opening|closing|preview|previews|sensory|relaxed|asl|audio described|captioned'
    r'|talkback|talk back|ticket|tickets|boletos|sold out|final show|encore)\b')
_ROOM_WORDS = frozenset(
    'room hall studio gallery floor stage lounge auditorium ballroom annex lobby '
    'terrace rooftop gym theater theatre space wing'.split())


def _session_label_subtitle(subtitle):
    """True when `subtitle` is a date, clock, session, performance or room label."""
    norm = normalize_name_for_dedup(subtitle)
    if _PERFORMANCE_VARIANT_RE.search(norm):
        return True
    words = [w for w in _subtitle_content_words(subtitle) if not re.search(r'\d', w)]
    words = [w for w in words if w not in _CORE_MONTHS and w not in _CORE_WEEKDAYS
             and w.rstrip('s') not in _CORE_WEEKDAYS and w not in _SESSION_LABEL_WORDS]
    if not words:
        return True
    ordered = norm.split()
    return len(ordered) <= 3 and ordered[-1] in _ROOM_WORDS


def series_member_relation(name_a, name_b):
    """The normalized series two titles are members of, or None.

    Either one title is "<other> - <subtitle>" (a titled member beside the
    bare series), or both are "<series> - <x>" with different subtitles
    neither of which contains the other (two titled members).
    """
    norm_a = normalize_name_for_dedup(name_a or '')
    norm_b = normalize_name_for_dedup(name_b or '')
    if not norm_a or not norm_b or norm_a == norm_b:
        return None
    parts_a, parts_b = series_subtitle_parts(name_a), series_subtitle_parts(name_b)
    series_a = normalize_name_for_dedup(parts_a[0]) if parts_a else None
    series_b = normalize_name_for_dedup(parts_b[0]) if parts_b else None
    if series_a and series_a == norm_b:
        return series_a
    if series_b and series_b == norm_a:
        return series_b
    if series_a and series_a == series_b:
        sub_a = normalize_name_for_dedup(parts_a[1])
        sub_b = normalize_name_for_dedup(parts_b[1])
        # Two spellings of one subtitle ("World of Motion" / "World in
        # Motion", a re-ordered or truncated title) are one member.
        if (sub_a and sub_b and sub_a not in sub_b and sub_b not in sub_a
                and not _same_member_title(parts_a[1], parts_b[1])):
            return series_a
    return None


def _member_title_words(subtitle):
    """Content words of a member title without date, clock and session labels."""
    return {w for w in _subtitle_content_words(subtitle)
            if not re.search(r'\d', w) and w not in _CORE_MONTHS
            and w not in _CORE_WEEKDAYS and w not in _SESSION_LABEL_WORDS}


def _same_member_title(sub_a, sub_b):
    """Two spellings of one member title: a typo, re-ordered words, a truncated
    or month-stamped cohort ("Step Stool - DEC" / "Step Stool NOV")."""
    if are_names_similar(sub_a, sub_b):
        return True
    if _name_closeness(normalize_name_for_dedup(sub_a),
                       normalize_name_for_dedup(sub_b)) >= SAME_CAPTURE_VARIANT_RATIO:
        return True
    words_a, words_b = _member_title_words(sub_a), _member_title_words(sub_b)
    return bool(words_a and words_b and (words_a <= words_b or words_b <= words_a))


def _slots_share(slots_a, slots_b):
    """True when two slot sets share a calendar date.

    Any time counts: a card listed the same day as its sibling at another hour
    is a second session of one program, not another member ("Drama With Your
    Mama" 11:45am beside "Drama with your Mama: Broadway Babies" 10:30am,
    w6058 2026-10-22 / 12-03). Members of a series run on different days.
    """
    days = {day for day, _clock in slots_b}
    return any(day in days for day, _clock in slots_a)


def series_member_veto(name, url_key, website_id, crawl_event_id, crawl_event_slots,
                       candidate_name, listings, sibling_slots,
                       listing_url_keys, url_key_name_counts, candidate_url_keys=()):
    """The sibling listing that keeps this titled series member off `candidate_name`.

    `listings` = [(ce_id, name, norm_name, url_key)] of the same capture,
    `sibling_slots(ce_id)` their (date, time) slots. Returns the first
    sibling member of the series (see `series_member_relation`) listed at
    another event-specific permalink, provided no such member shares a slot
    with this listing; otherwise None. A candidate that already holds this
    listing's own permalink (`candidate_url_keys`) is the same record
    retitled ("House of Time" → "House of Time: Circle of Life" at
    gemsny.org/event/house-of-time-26/) and is never vetoed.
    """
    series = series_member_relation(name, candidate_name)
    if series is None or not crawl_event_slots:
        return None
    if url_key and url_key in candidate_url_keys:
        return None
    if not _url_key_is_event_specific(website_id, url_key, listing_url_keys,
                                      url_key_name_counts):
        return None
    norm = normalize_name_for_dedup(name)
    # A row named for the bare series loses a titled member only when the
    # capture still lists the bare series as its own card: an ensemble's
    # calendar that titles every concert "<ensemble>: <program>" has no bare
    # card, and its ensemble-named rows are the members' reviewed home (mmc.band
    # w2263 → 275775 "Park Avenue Chamber Symphony", decisions.md "PACS").
    bare_only = normalize_name_for_dedup(candidate_name or '') == series
    evidence = None
    for sibling_id, sibling_name, sibling_norm, sibling_key in listings:
        if sibling_id == crawl_event_id or not sibling_norm or sibling_norm == norm:
            continue
        if not sibling_key or sibling_key == url_key:
            continue
        if bare_only and sibling_norm != series:
            continue
        if sibling_norm != series:
            parts = series_subtitle_parts(sibling_name)
            if not parts or normalize_name_for_dedup(parts[0]) != series:
                continue
        if not _url_key_is_event_specific(website_id, sibling_key, listing_url_keys,
                                          url_key_name_counts):
            continue
        if _slots_share(crawl_event_slots, sibling_slots(sibling_id)):
            return None  # one program listed under two titles that day
        if evidence is None:
            evidence = sibling_name
    return evidence


def redirect_program_mismatch(name, duplicate_name, survivor_name):
    """True when a redirect would hand another program to the survivor (BL88).

    A redirect records that a hidden row IS its survivor. When the hidden row
    carries only an ensemble or series name ("Park Avenue Chamber Symphony",
    224790 → 306822 "Romeo and Juliet (Family Concert)") and the incoming
    title adds a program to that name ("Park Avenue Chamber Symphony:
    Nutcracker"), the program must be the survivor's; otherwise the source is
    another program of the ensemble and does not follow the redirect.
    """
    parts = series_subtitle_parts(name)
    if not parts or not duplicate_name or not survivor_name:
        return False
    if normalize_name_for_dedup(parts[0]) != normalize_name_for_dedup(duplicate_name):
        return False
    return not (are_names_similar(parts[1], survivor_name)
                or are_names_similar(name, survivor_name))


# ── Per-slot groups and their titled slots (BL96) ─────────────────────────────
# A venue lists slots before their lineups are posted ("The Stand Presents",
# The Stand w118). The extractor groups the untitled slots into ONE crawl_event
# whose `url_sessions` map every slot's own show page to its date and clock, and
# that source makes one row holding every slot and every page (308989). When a
# slot's lineup is posted, its titled listing "The Stand Presents: Erica Nicole
# Clark, …" at that slot's page is name-similar to the row and shares its slot,
# so every name tier put it on the catch-all, and no veto fired: a lineup is
# not a BL88 series member, the shared slot satisfies `_sibling_listing_veto`,
# and the row's TBA title is still printed by the capture. Six lineups were
# absorbed by 2026-11-12 and dedupe then merged two correct lineup rows into it.
#
# The row's own sources are the evidence. When they list the incoming page as
# one slot of a group of pages, and the incoming title is the row's title plus
# a performer lineup, the publisher has posted that slot's lineup: the listing
# does not join the row ('titled-slot'), and once it lands elsewhere the row
# gives up that slot and page (`release_grouped_slot`). The same night's other
# lineups must not fuse either ('lineup-sibling': "The Stand Present: Jourdain
# Fisher, …" 9pm Upstairs and "The Stand Presents: Josh Ocean Thomas, …" 10pm
# Main room at two show pages fused into 322108): two lineups of one head, on
# one site, at two pages, on one date at different hours, in two different
# known rooms. The room is required: a title names only the top three comics
# and their order rotates, so an early and a late show of one bill carry two
# different title lineups ("The Stand West Presents: Jamie Wolf, Jourdain
# Fisher, Adrienne Iapalucci, & More!" 7pm / "…: Jourdain Fisher, Adrienne
# Iapalucci, Nataly Aukar, & More!" 9pm list the same four comics; 314214 is
# rightly one row, and a 2026-11-12 split of it and 314213 was reverted).
#
# Only lineups. A 30-day scan of live rows (.scratch/bl96/impact_scan*.py)
# found the wider shapes are mostly one program under two titles: a host or
# tagline ("The Gong Show - Hosted by …", "Ink & Drink: a weekly writing meet
# up"), a branch ("New York Philosophy Club: Williamsburg"), a placeholder
# ("[Tuesday] Discussion: TBD"); and lineup-like taglines on weekly per-date
# pages ("Glizzy Sundays NYC Bar - Hotdogs & Happy Hour & DJ"), hence the
# same-date rule. The reverse shape, an untitled group joining a row titled
# "<group>: <subtitle>" (Harlem Pilates w6438 "Signature (Mat/Tower/Reformer)"
# onto "…: Piper O."), reads the same as those taglines by title; it is
# handled by `session_host_veto` from the group's per-session host text.
# A one-slot row retitled with its lineup, a page the row's group does not
# list, and a lineup re-spelled at the same page or slot still merge.
GROUPED_SLOT_SOURCES_SQL = (
    "SELECT ce.raw_data FROM event_sources es "
    "JOIN crawl_events ce ON ce.id = es.crawl_event_id "
    "WHERE es.event_id = %s AND ce.raw_data LIKE %s")
GROUPED_SLOT_OCCURRENCES_SQL = (
    "SELECT id, start_date, start_time, end_date FROM event_occurrences WHERE event_id = %s")
GROUPED_SLOT_URLS_SQL = "SELECT id, url FROM event_urls WHERE event_id = %s"
GROUPED_SLOT_ROOM_SQL = "SELECT sublocation FROM events WHERE id = %s"


def grouped_slot_subtitle(name, generic_name):
    """The subtitle `name` adds to `generic_name` ("<generic>: <subtitle>",
    "<generic> - <subtitle>"), or None.

    The head must carry the generic title's significant words (stemmed:
    "The Stand Present" is "The Stand Presents"), and the subtitle must name
    something: a session, clock, date, performance or room label
    (`_session_label_subtitle`) labels a slot of the same program.
    """
    parts = _subtitle_cut(_strip_status_marks(name or ''), presents_colon=True)
    if parts is None:
        return None
    head, subtitle = parts
    head_words = get_significant_words(head, stem=True)
    if not head_words or head_words != get_significant_words(generic_name or '', stem=True):
        return None
    if _session_label_subtitle(subtitle) or not get_significant_words(subtitle):
        return None
    return subtitle


_LINEUP_ITEM_SPLIT_RE = re.compile(r',|&|\+|\band\b', re.IGNORECASE)
_LINEUP_MORE_RE = re.compile(r'(?:,|&|\+|\band)\s*more\W*$', re.IGNORECASE)


def performer_lineup(subtitle):
    """frozenset of normalized performers when `subtitle` is a performer list
    ("Erica Nicole Clark, Max Manticof, Judah Friedlander, & More!"), else None.

    `_lineup_only_title` plus a performer tell: an "& More" tail, or two items
    that read as names (two to four words). "Create, Explore, Express!"
    (Saturday Arts Lab w2439) is a tagline, not a lineup.
    """
    if not subtitle or not _lineup_only_title(subtitle):
        return None
    items = [normalize_name_for_dedup(item) for item in _LINEUP_ITEM_SPLIT_RE.split(subtitle)]
    items = [item for item in items if item and item != 'more']
    named = sum(1 for item in items if 2 <= len(item.split()) <= 4)
    if not items or not (_LINEUP_MORE_RE.search(subtitle.strip()) or named >= 2):
        return None
    return frozenset(items)


def _lineup_subtitle(name):
    """(stemmed head words, performers) of "<head>: <performer list>", else None."""
    parts = _subtitle_cut(_strip_status_marks(name or ''), presents_colon=True)
    performers = performer_lineup(parts[1]) if parts else None
    if not performers:
        return None
    head_words = get_significant_words(parts[0], stem=True)
    return (frozenset(head_words), performers) if head_words else None


def _lineups_differ(mine, theirs):
    """True when each lineup names a performer the other lacks. An item counts
    as shared when one spelling contains the other ("98dots" / "Jek b2b
    98dots"), so a re-ordered or extended lineup is the same bill."""
    def unmatched(a, b):
        return {x for x in a if not any(x in y or y in x for y in b)}
    return bool(unmatched(mine, theirs)) and bool(unmatched(theirs, mine))


def _clock_slots(slots):
    return {(str(d), normalize_time_for_dedup(t)) for d, t in slots}


def _url_host(url_key):
    return (url_key or '').split('/', 1)[0].split('?', 1)[0]


def _rooms_differ(incoming_room, candidate_room):
    """Both rooms known and neither names the other ("Upstairs" vs "Main room";
    "Upstairs / Main room" contains "Upstairs")."""
    mine = ' '.join(str(incoming_room or '').lower().split())
    theirs = ' '.join(str(candidate_room or '').lower().split())
    return bool(mine and theirs and mine not in theirs and theirs not in mine)


def grouped_slot_veto(name, url_key, candidate_name, candidate_pages, candidate_url_keys, *,
                      incoming_slots=(), candidate_slots=(), incoming_room=None,
                      candidate_room=None):
    """Why this listing must not join the candidate row (BL96), or None.

    `candidate_pages` = {page key: {(date, clock)}} the row's grouped sources
    list (`source_url_slots` over its sources), `candidate_url_keys` the row's
    event-specific page keys; `url_key` is this listing's event-specific page
    key (or ''). See the block comment above for the two shapes.
    """
    subtitle = grouped_slot_subtitle(name, candidate_name)
    if (subtitle and performer_lineup(subtitle)
            and url_key and url_key in candidate_pages and len(candidate_pages) >= 2):
        return 'titled-slot'
    mine, theirs = _lineup_subtitle(name), _lineup_subtitle(candidate_name)
    if not (mine and theirs and mine[0] == theirs[0] and url_key
            and _lineups_differ(mine[1], theirs[1])):
        return None
    same_site = {key for key in candidate_url_keys or ()
                 if _url_host(key) == _url_host(url_key)}
    mine_slots, their_slots = _clock_slots(incoming_slots), _clock_slots(candidate_slots)
    if (same_site and url_key not in same_site
            and {d for d, _ in mine_slots} & {d for d, _ in their_slots}
            and not (mine_slots & their_slots)):
        if callable(candidate_room):
            candidate_room = candidate_room()
        if _rooms_differ(incoming_room, candidate_room):
            return 'lineup-sibling'
    return None


# ── A titled lineup and a HIDDEN bare-head row (BL96 follow-up, 2026-11-20) ──
# The Stand (w118) also has 110105 "The Stand Presents": the generic head of
# every lineup, suppressed and reviewed (and archived on 11-20) but still in the
# match index because it keeps future dates from an old grouped source. A titled
# lineup "The Stand Presents: Oscar Aydin, TaTa Sherise, …" at its own show page
# is name-similar to it and shares its dates, and the BL96 veto above only reads
# visible rows, so on 2026-11-20 (cr 144856) all 21 of the week's main-club
# lineups joined the hidden row and none reached the map. A hidden row whose
# title is the listing's bare head is never that show's home: a performer lineup
# at an event-specific page does not join a suppressed or archived row titled
# with its head ('hidden-head'), in any name tier or the relaxed URL tier (the
# strict URL tier needs the exact title anyway). A row with a merge redirect
# keeps the BL14 route (its decision says where the title goes), and a
# reviewed source identity still wins. Hidden rows titled with a lineup,
# untitled slots, taglines and session labels are untouched.
def hidden_head_veto(name, url_key, candidate_name):
    """'hidden-head' when a performer lineup "<head>: <performers>" at its own
    event page would join a hidden row titled with the bare head, else None.
    The caller checks that the row is hidden and has no redirect."""
    if not url_key:
        return None
    subtitle = grouped_slot_subtitle(name, candidate_name)
    if subtitle and performer_lineup(subtitle):
        return 'hidden-head'
    return None


def plan_grouped_slot_release(url_key, incoming_dates, candidate_pages):
    """({(date, normalized clock)} the group row gives up, whether its page goes too).

    The titled listing's page lists these slots in the row's group. A slot is
    released only on a date the titled listing runs, and only when no other
    page of the group lists it (two rooms at 7pm keep the TBA room's slot).
    The page goes when all of its slots go.
    """
    page_slots = _clock_slots(candidate_pages.get(url_key, ()))
    others = set()
    for key, slots in candidate_pages.items():
        if key != url_key:
            others |= _clock_slots(slots)
    drop = {slot for slot in page_slots if slot[0] in incoming_dates} - others
    return drop, bool(drop) and drop == page_slots


def release_grouped_slot(cursor, event_id, url_key, incoming_dates, candidate_pages,
                         current_date):
    """Take a titled slot (and its page) off the group row it was listed in.

    Returns the row's remaining occurrences as (start_date, start_time,
    end_date) rows and whether the page went, or None when nothing was
    released. Only single-day rows are removed, and the last current or
    future date never is: a row whose every slot got a title is left for the
    archival tail to judge.
    """
    drop, whole_page = plan_grouped_slot_release(url_key, incoming_dates, candidate_pages)
    if not drop:
        return None
    cursor.execute(GROUPED_SLOT_OCCURRENCES_SQL, (event_id,))
    rows = cursor.fetchall()
    doomed = [r for r in rows
              if (str(r[1]), normalize_time_for_dedup(r[2])) in drop
              and (r[3] is None or r[3] == r[1])]
    kept = [r for r in rows if r not in doomed]
    if not doomed or not any((r[1] and r[1] >= current_date) or (r[3] and r[3] >= current_date)
                             for r in kept):
        return None
    ids = [r[0] for r in doomed]
    cursor.execute("DELETE FROM event_occurrences WHERE id IN (%s)" % ','.join(['%s'] * len(ids)),
                   tuple(ids))
    page_gone = False
    if whole_page:
        cursor.execute(GROUPED_SLOT_URLS_SQL, (event_id,))
        url_ids = [row_id for row_id, url in cursor.fetchall()
                   if normalize_url_for_identity(url) == url_key]
        if url_ids:
            cursor.execute("DELETE FROM event_urls WHERE id IN (%s)"
                           % ','.join(['%s'] * len(url_ids)), tuple(url_ids))
            page_gone = True
    return [(r[1], r[2], r[3]) for r in kept], page_gone


# ── An untitled multi-host group and a one-host row (BL96 reverse shape) ──────
# Harlem Pilates (w6438, cr 141700) lists every class per instructor
# ("Signature (Mat/Tower/Reformer): Piper O.") and, further out, the same class
# with mixed instructors, which the extractor groups into ONE untitled
# crawl_event whose `session_details` variants each name their instructor
# ("… Instructor: Skylar S.; $40 …"). The untitled group is name-similar to
# every per-instructor row (its title is their head) and shares a date with
# some, so it joined Piper O.'s row 325273 (ce 1756441) and, at 129th, a row
# already holding "…: Adia E." (ce 1756447 -> 325242). Both were split by hand
# on 2026-11-12 (326778, 326782).
#
# The veto needs the group's own record of who leads which session: at least
# two variant descriptions name a host after a host cue ("Instructor:", "with",
# "led by", "hosted by", …), and the row's title suffix appears as such a host
# in SOME variants but not all, so the group is several hosts' sessions and the
# row is one of them. The suffix must be a short Title-Case name, not a session
# label; the incoming title has no subtitle of its own. Without per-variant
# host text nothing changes: taglines, branches and "Discussion: TBD" rows read
# the same as a host suffix by title alone (see the BL96 scan above), and a
# title suffix that is a book, film or talk topic ("Afternoon Book Discussion:
# The Marriage Portrait", "Recreational Mathematics: Tiling Problems") is not
# introduced by a host cue. Scope (.scratch/bl96/shapes/session_host_scan.py,
# 7,867 grouped sources merged in 30 days): the two Harlem Pilates groups and
# Saturday Night Swings (w1248, "with George Gee Swing All Stars" vs "with live
# swing bands (December band TBA)").
_HOST_SUFFIX_WORD_RE = re.compile(r"^[A-Z][\w'’.-]*$")
_HOST_CUE = (r"(?i:\b(?:instructors?|teachers?|coach(?:es)?|hosts?|hosted\s+by|led\s+by|"
             r"taught\s+by|presented\s+by|with|featuring|feat\.|ft\.|dj)\b)\s*:?\s*")
_HOST_NAME = r"[A-Z][\w'’.-]*(?:\s+[A-Z][\w'’.-]*){0,3}"
_HOST_CUED_RE = re.compile(_HOST_CUE + r"[A-Z]")


def _host_suffix(candidate_name):
    """The row's title suffix when it reads like a person's name, else None."""
    parts = _subtitle_cut(_strip_status_marks(candidate_name or ''))
    if parts is None:
        return None
    suffix = ' '.join(parts[1].split())
    words = suffix.split()
    if (not 1 <= len(words) <= 4 or _session_label_subtitle(suffix)
            or not all(_HOST_SUFFIX_WORD_RE.match(w) for w in words)):
        return None
    return suffix


def session_host_veto(name, candidate_name, raw_data):
    """'session-host' when an untitled group whose sessions several hosts lead
    would join a row titled for one of them (see the block comment), else None."""
    if _subtitle_cut(_strip_status_marks(name or '')) is not None:
        return None
    suffix = _host_suffix(candidate_name)
    if not suffix or suffix.lower() in (name or '').lower():
        return None
    if isinstance(raw_data, (str, bytes)):
        try:
            raw_data = json.loads(raw_data)
        except (ValueError, TypeError):
            return None
    variants = raw_data.get('session_details') if isinstance(raw_data, dict) else None
    if not isinstance(variants, list):
        return None
    texts = [' '.join(str(v.get('description') or '').split())
             for v in variants if isinstance(v, dict)]
    texts = [t for t in texts if t]
    if len(set(texts)) < 2 or sum(1 for t in texts if _HOST_CUED_RE.search(t)) < 2:
        return None
    # The suffix as a cued host, possibly after co-hosts ("Instructors: Ana B., Piper O.").
    pattern = re.compile(_HOST_CUE + r"(?:" + _HOST_NAME + r"\s*(?:,|&|\band\b)\s*){0,4}"
                         + re.escape(suffix) + r"(?!\w)")
    hits = sum(1 for t in texts if pattern.search(t))
    return 'session-host' if 0 < hits < len(texts) else None


# ── Suppressed title holders (BL88) ───────────────────────────────────────────
# A hidden dedupe loser with no redirect keeps winning its old title, because
# that title is no visible row's name. Mehanata 156307 "THE Y2K Parrty at the
# Legendary Mehanata NYC - 18" took every RA/posh card under that title while
# the party runs as two visible series kept apart by a dismissal (Fridays
# 210496, Saturdays 276875): one redirect cannot route by weekday, so the
# 2026-11-05 repair moved 154 sources by date. Those moved sources are the
# routing record: a visible row at the source's venue that already holds
# sources under this exact title, and that covers each of the source's dates
# (the date itself, or its weekday among the row's current dates), takes the
# source. Exactly one such row routes; a tie on weekdays is broken only by
# exact dates. A source whose dates need several rows (it spans the split)
# stays where it landed and is logged as WEEKDAY-SPLIT. A LONE holder takes the
# source only when it already runs every incoming slot (date or weekday, same
# clock): the 30-day replay's 116 TITLE-HOLDER lines were dedupe losers beside
# their visible twin (Greenmarkets, Carnegie, CRUX), except Otto's 7pm "Band
# Night" beside the 5pm/6pm open mic and BRIC's online class at another hour.
SUPPRESSED_TITLE_HOLDERS_SQL = (
    "SELECT es.event_id, ce.name FROM event_sources es "
    "JOIN crawl_events ce ON ce.id = es.crawl_event_id "
    "WHERE es.event_id IN ({placeholders})")


def _weekday(day):
    try:
        return date_type.fromisoformat(day).weekday()
    except (TypeError, ValueError):
        return None


def _single_holder_covers(incoming_slots, held_slots):
    """Every incoming (date, clock) is a slot the lone holder already runs.

    Covered = the holder lists that date, or lists that weekday, at the same
    start time (an unknown time on either side does not disagree). Otto's
    "Wednesday Band Night" at 7pm is not the 5pm/6pm open mic that also holds
    the title, so it stays for review.
    """
    if not incoming_slots or not held_slots:
        return False
    by_day, by_weekday = {}, {}
    for day, clock in held_slots:
        by_day.setdefault(day, set()).add(clock or '')
        by_weekday.setdefault(_weekday(day), set()).add(clock or '')
    for day, clock in incoming_slots:
        clocks = by_day.get(day) or by_weekday.get(_weekday(day))
        if not clocks or not (not clock or '' in clocks or clock in clocks):
            return False
    return True


def title_holder_route(incoming_dates, holders, holder_dates,
                       incoming_slots=None, holder_slots=None):
    """Assign a source's dates to the visible title holders.

    `holders`: candidate event ids (visible, same venue, holding the title);
    `holder_dates(eid)`: their current date strings. A date goes to the one
    holder listing that date, else to the one holder whose current dates fall
    on its weekday. Returns ('route', {holder: {dates}}) when there are at
    least two holders (the weekday split no single redirect can express) and
    every date has exactly one, or when the one holder already runs every
    incoming (date, clock) slot (`holder_slots(eid)`, see
    _single_holder_covers); ('split', holders) when some date has none or
    several; ('single', holder) for one holder that does not cover the source,
    left to review; (None, None) otherwise.
    """
    holders = sorted(holders)
    if not incoming_dates or not holders:
        return None, None
    if len(holders) == 1:
        if (holder_slots is not None and incoming_slots
                and _single_holder_covers(incoming_slots, holder_slots(holders[0]) or ())):
            return 'route', {holders[0]: set(incoming_dates)}
        return 'single', holders[0]
    days = {eid: set(holder_dates(eid) or ()) for eid in holders}
    weekdays = {eid: {_weekday(d) for d in days[eid]} - {None} for eid in holders}
    assigned = {}
    for day in sorted(incoming_dates):
        exact = [eid for eid in holders if day in days[eid]]
        pick = exact if exact else [eid for eid in holders if _weekday(day) in weekdays[eid]]
        if len(pick) != 1:
            return 'split', holders
        assigned.setdefault(pick[0], set()).add(day)
    return 'route', assigned


def _event_has_live_occurrence(cursor, event_id, current_date):
    """True when the event still has a current or future occurrence.

    Gates the un-archive on a dateless link: "the venue still lists this" is
    reason enough to record a source, but not to put a finished run back on the
    map. An archived event with only past occurrences stays archived — its
    fresh event_sources row simply stops archival from re-firing on it.
    """
    cursor.execute(
        "SELECT 1 FROM event_occurrences WHERE event_id = %s "
        "  AND (start_date >= %s OR (end_date IS NOT NULL AND end_date >= %s)) LIMIT 1",
        (event_id, current_date, current_date),
    )
    return cursor.fetchone() is not None


# A listing that says, in its own words, that the display is up now and names
# no dates. "Permanent"/"long-term" only count beside a display noun, so
# "permanently closed" is never a signal.
_ONGOING_RUN_RE = re.compile(
    r'\bongoing\b|\bon[\s-]+(?:view|display)\b'
    r'|\b(?:permanent|long[\s-]?term)\s+(?:exhibit(?:ion)?s?|installations?|collections?'
    r'|displays?|galler(?:y|ies))\b', re.I)
_ENDED_RUN_RE = re.compile(
    r'\b(?:closed|ended|concluded|past\s+exhibit(?:ion)?s?|no\s+longer\s+on\s+(?:view|display)'
    r'|was\s+on\s+(?:view|display))\b', re.I)


def has_ongoing_run_signal(*texts):
    """True when a listing's own title/description says the run is on now."""
    text = ' '.join(t for t in texts if t)
    return bool(_ONGOING_RUN_RE.search(text)) and not _ENDED_RUN_RE.search(text)


def has_open_run_tag(tags):
    return any(str(t).strip().lower().replace(' ', '').replace('-', '')
               in occurrence_provenance.OPEN_RUN_TAGS for t in (tags or ()))


def plan_ongoing_run_extension(rows, observed, today, end_owners=(), dateless_seen=()):
    """(occurrence_id, new_end) for a dateless "Ongoing" listing, or None.

    A show first listed by its opening date ("Opens Oct 19") is stored as that
    one day, or as an open run to crawl date + OPEN_RUN_HORIZON_DAYS once the
    opening has passed. When the page then drops the date and prints only
    "Ongoing", the extraction is dateless: nothing renews the stored end, the
    run falls out of the merge index 10 days later, and the row is archived
    while the show is on the wall (MoMA "Art Lab: Imagination" 246434,
    2026-11-30). This renews the SAME open-run horizon from the day the
    dateless listing was observed.

    It never dates an event that has no published opening (the BL12 ruling: no
    endpoint is guessed for undated displays), and never moves a published
    closing date. All of these must hold:
    - ``rows`` [(id, start_date, start_time, end_date, end_time)] is the
      event's ONE occurrence, untimed, with a start on or before ``observed``;
    - its end is open: missing or equal to the start; or a synthesized horizon
      (``end_owners``: one bool per dated source carrying that end, True when
      the source synthesized it; all must be True); or, when no dated source
      carries it, exactly the horizon from a day one of the event's dateless
      listings was observed (``dateless_seen``), i.e. an earlier renewal;
    - the renewed end is later than the stored one and not already past.
    """
    if len(rows) != 1 or observed is None:
        return None
    occ_id, sd, st, ed, et = rows[0]
    if not sd or (st or '').strip() or (et or '').strip() or sd > observed:
        return None
    horizon = timedelta(days=occurrence_provenance.OPEN_RUN_HORIZON_DAYS)
    if ed and ed != sd:
        owners = list(end_owners)
        if owners:
            if not all(owners):
                return None
        elif not any(d and ed - d == horizon for d in dateless_seen):
            return None
    new_end = observed + horizon
    if new_end < today or new_end <= (ed or sd):
        return None
    return occ_id, new_end


def extend_ongoing_open_run(cursor, event_id, crawl_event_id, name, description, today):
    """Renew a stored open run from a dateless listing that says "Ongoing".

    Only for a run-shaped record (the listing's own tags, or an Exhibition
    event) whose title/description carries an explicit on-view signal; see
    plan_ongoing_run_extension for the date rules. Returns the new end or None.
    """
    if not has_ongoing_run_signal(name, description):
        return None
    cursor.execute("SELECT tag FROM crawl_event_tags WHERE crawl_event_id = %s", (crawl_event_id,))
    run_shaped = has_open_run_tag(r[0] for r in cursor.fetchall())
    if not run_shaped:
        cursor.execute("SELECT event_type FROM events WHERE id = %s", (event_id,))
        row = cursor.fetchone()
        run_shaped = bool(row) and row[0] == 'Exhibition'
    if not run_shaped:
        return None
    cursor.execute(
        "SELECT id, start_date, start_time, end_date, end_time FROM event_occurrences "
        "WHERE event_id = %s LIMIT 2", (event_id,))
    rows = cursor.fetchall()
    if len(rows) != 1:
        return None
    cursor.execute(
        "SELECT DATE(cr.crawled_at), DATE(cr.processed_at) FROM crawl_events ce "
        "JOIN crawl_results cr ON cr.id = ce.crawl_result_id WHERE ce.id = %s", (crawl_event_id,))
    seen = cursor.fetchone() or (None, None)
    observed = seen[0] or seen[1]
    # Every source of the event, with its occurrence rows (none = dateless).
    cursor.execute(
        "SELECT ce.id, ce.raw_data, DATE(cr.crawled_at), DATE(cr.processed_at), "
        "       co.start_date, co.end_date "
        "FROM event_sources es "
        "JOIN crawl_events ce ON ce.id = es.crawl_event_id "
        "JOIN crawl_results cr ON cr.id = ce.crawl_result_id "
        "LEFT JOIN crawl_event_occurrences co ON co.crawl_event_id = ce.id "
        "WHERE es.event_id = %s", (event_id,))
    ed = rows[0][3]
    end_owners, dateless_seen = [], [d for d in seen if d]
    for _sid, raw, crawled, processed, co_sd, co_ed in cursor.fetchall():
        if co_sd is None:
            dateless_seen.extend(d for d in (crawled, processed) if d)
        elif ed and co_ed == ed:
            marked = (str(co_sd), str(co_ed)) in occurrence_provenance.endpoint_slots(
                occurrence_provenance.sidecar_from_raw(raw),
                occurrence_provenance.END_OPEN_RUN_HORIZON)
            end_owners.append(marked or any(
                d and (ed - d).days == occurrence_provenance.OPEN_RUN_HORIZON_DAYS
                for d in (crawled, processed)))
    plan = plan_ongoing_run_extension(rows, observed, today, end_owners, dateless_seen)
    if not plan:
        return None
    cursor.execute("UPDATE event_occurrences SET end_date = %s WHERE id = %s",
                   (plan[1], plan[0]))
    print(f"    ONGOING-RUN e{event_id}: dateless listing (crawl_event {crawl_event_id}) "
          f"says on view; open run {rows[0][1]} now ends {plan[1]}")
    return plan[1]


_MONTH_NAMES_RE = (r'(?:january|february|march|april|may|june|july|august|september'
                   r'|october|november|december)')
# Crawl-URL placeholders (crawler.resolve_url_templates) and the value shape
# each one resolves to.
_URL_TEMPLATE_TOKEN_RE = re.compile(
    r'\{\{(date|mdy)(?:[+-]\d+)?\}\}'
    r'|\{\{(month|next_month|month_num|next_month_num|year|next_month_year)\}\}'
    r'|\{\{(month_num|month_year)\+\d+\}\}')
_URL_TEMPLATE_VALUES = {
    'month_year': r'\d{4}',
    'date': r'\d{4}-\d{2}-\d{2}',
    'mdy': r'\d{2}/\d{2}/\d{2}',
    'month': _MONTH_NAMES_RE, 'next_month': _MONTH_NAMES_RE,
    'month_num': r'\d{2}', 'next_month_num': r'\d{2}',
    'year': r'\d{4}', 'next_month_year': r'\d{4}',
}


def _url_template_probe(url):
    """A URL in the form template patterns compare against."""
    return unquote(html.unescape(url or '')).strip().rstrip('/')


def listing_template_regex(template):
    """Regex matching every resolved form of a templated crawl URL, or None.

    `{{date}}` / `{{date+92}}` rows never equal their resolved form, so the raw
    feed endpoint they fetched survived as an event's popup link
    (`brooklynbridgepark.org/wp-admin/admin-ajax.php?…&start=2026-09-24&end=…`,
    MTS Productions' Tribe REST feed; BL11 2026-10-09).
    """
    if not template or '{{' not in template:
        return None
    probe = _url_template_probe(template)
    parts, last = [], 0
    for match in _URL_TEMPLATE_TOKEN_RE.finditer(probe):
        parts.append(re.escape(probe[last:match.start()]))
        parts.append(_URL_TEMPLATE_VALUES[match.group(1) or match.group(2) or match.group(3)])
        last = match.end()
    if not parts:
        return None
    parts.append(re.escape(probe[last:]))
    return re.compile(''.join(parts), re.IGNORECASE)


class ListingUrlSet(set):
    """A website's trimmed crawl URLs; membership also covers a resolved
    date-templated crawl URL (`listing_template_regex`)."""

    home_page = None  # set for a site that is crawled from a Google calendar

    def __init__(self, urls=()):
        super().__init__()
        self.templates = []
        for url in urls:
            trimmed = url.rstrip('/')
            self.add(trimmed)
            pattern = listing_template_regex(trimmed)
            if pattern is not None:
                self.templates.append(pattern)

    def __contains__(self, url):
        if set.__contains__(self, url):
            return True
        if not self.templates or not isinstance(url, str):
            return False
        probe = _url_template_probe(url)
        return any(pattern.fullmatch(probe) for pattern in self.templates)


def source_url_listing_set(cursor, cache, website_id):
    """Return the set of trimmed website_urls for a website (memoized).
    Used to detect when a candidate URL is a generic listing page so we can
    prefer event-specific detail URLs in event_urls. A date-templated row also
    claims its resolved forms (ListingUrlSet)."""
    if website_id is None:
        return ListingUrlSet()
    if website_id not in cache:
        cursor.execute("SELECT url FROM website_urls WHERE website_id = %s", (website_id,))
        urls = [row[0] for row in cursor.fetchall()]
        listing_urls = ListingUrlSet(urls)
        if any(is_google_calendar_url(url) for url in urls):
            cursor.execute("SELECT base_url FROM websites WHERE id = %s", (website_id,))
            row = cursor.fetchone()
            if row and row[0]:
                listing_urls.home_page = row[0]
                listing_urls.add(row[0].rstrip('/'))
        cache[website_id] = listing_urls
    return cache[website_id]


def is_google_calendar_url(url):
    """True for a Google Calendar page, which is never an event's link (user
    ruling 2026-12-26): for one date of a recurring entry Google sends visitors
    to a product page, and no entry page sells a ticket."""
    return bool(url and GOOGLE_CALENDAR_URL_RE.match(url))


def visitor_link(url, raw_data, listing_urls):
    """The link to store for a listing. For a listing read from a Google calendar
    that is another page the listing names, else the page the site is crawled from,
    else the site's homepage. The calendar link itself still tells listings apart
    during matching."""
    if not is_google_calendar_url(url):
        return url
    pages = _grouped_event_urls(raw_data)
    return next((page for page in pages if page.rstrip('/') not in listing_urls),
                pages[0] if pages else listing_urls.home_page)


# Labels that say the venue is not known yet. A stored one is replaced by the
# next source that names a place, and an incoming one never overwrites a label
# (2026-11-20; the refresh used to know only 'Not specified' and '', so
# "Location not specified" stayed on Council 262775 pinned to City Hall). Online,
# virtual and Zoom labels are NOT placeholders: `location_name` is the delivery
# ground truth (tag-system.md, Virtual).
_PLACEHOLDER_LOCATION_LABELS = frozenset({
    'not specified', 'location not specified',
    'tba', 'tbd', 'location tba', 'location tbd',
    'to be announced', 'to be determined',
    'location to be announced', 'location to be determined',
})


def is_placeholder_location_label(label):
    """True for an empty label or one that only says the venue is not known yet."""
    norm = re.sub(r'[^a-z]+', ' ', (label or '').lower()).strip()
    return not norm or norm in _PLACEHOLDER_LOCATION_LABELS


def _norm_location_label(name):
    """Conservative comparison form for a location LABEL — case/whitespace only.

    Deliberately NOT `normalize_name_for_dedup`: this decides whether a stored
    label is byte-for-byte our own copy of a `locations.name`, so anything
    fuzzier ("The Foo" ≡ "Foo") would start matching source-written strings.
    """
    return (name or '').strip().lower()


def resolve_stale_location_name(stored_name, current_location_id, location_names_by_id,
                                source_location_ids, source_raw_names, sources=None):
    """Return the canonical name `events.location_name` should be rewritten to, or None.

    THE BUG: `location_name` is set to `locations.name` of the then-current
    `location_id` on event CREATION only. The merge path refreshes it only when it
    is NULL/'Not specified'/''. So once an event's `location_id` is corrected —
    by a later merge, by `/fix-unmapped-events`, by a repin script — the displayed
    label FREEZES at the *previous* location's canonical name.

    THE NAIVE FIX WAS MEASURED AND REJECTED (2026-08-09): refreshing from
    `locations.name` on every merge overwrites correct, more-specific EXTRACTED
    labels with a generic row name. A global scan found 3874 events (106 live)
    where `location_name` merely equals the `locations.name` of some *other*
    location row, and that population is dominated by legitimate coincidences —
    a source that genuinely wrote "Harlem" / "Park Slope" / "Chelsea", which also
    happen to be neighborhood rows in `locations`.

    THE DISCRIMINATOR: rewrite only when the stored label is provably OUR OWN
    canonical copy rather than a source string, i.e. both of:
      1. no crawl_event feeding this event ever emitted that raw string
         (`source_raw_names`) — if any source wrote it, the label is the
         source's, not ours, and must stand; and
      2. the label exactly equals `locations.name` of a location one of this
         event's own crawl_events resolved to (`source_location_ids`) — the
         "frozen at the previous location's canonical name" signature proven on
         the SAPO block parties.
    Measured on live data: 3874 rows pass the naive test, 39 live rows pass this
    one, and hand-inspection of all 39 found no correct label rewritten.

    BL72 (b), CONDITION 1 (2026-11-05): rule 1 froze a label a source wrote at a
    venue the event has since LEFT. Middle Country PL w6058 Selden rows kept
    "Middle Country Public Library Centereach" because their first source
    resolved to Centereach; the label followed the old pin, not a string about
    this event. So when `sources` — (location_id, raw label) per crawl_event,
    the incoming one included — is given, the label's writers are set aside
    when EVERY writer resolved to a location other than the pin (none unmapped,
    none at the pin) and at least one source resolved to the pin itself. A pin
    no source supports (Ciao Evento → 75 Murray, Nuyorican → La Marqueta on
    10-23) keeps its label: the pin, not the label, is the suspect there.
    Measured 2026-11-05 (`.scratch/backlog-1105/merger/`): 30-day population 7
    → 103 rewrites, live 4 → 75. Condition 2 (a writer newer than the newest
    pin source logs LOCNAME-PIN-DISPUTE instead) was measured and NOT adopted:
    it held back 7 rewrites, all umbrella/organizer/chain labels over a more
    specific pin (Carnegie Hall → Weill Recital Hall, Prospect Park →
    Boathouse, Emmy Squared → its Midtown West branch), and caught no wrong one.
    """
    if not current_location_id:
        return None
    canonical = location_names_by_id.get(current_location_id)
    if not canonical:
        return None
    stored = _norm_location_label(stored_name)
    if not stored or stored in ('not specified',):
        return None
    if stored == _norm_location_label(canonical):
        return None  # already in sync
    if sources is not None:
        writers = [loc for loc, raw in sources if stored == _norm_location_label(raw)]
        if writers and not (all(loc is not None and loc != current_location_id
                                for loc in writers)
                            and any(loc == current_location_id for loc, _raw in sources)):
            return None  # a source at the pin, or an unmapped one, wrote it
        source_location_ids = [loc for loc, _raw in sources]
    elif any(stored == _norm_location_label(raw) for raw in source_raw_names):
        return None  # a source wrote this exact string — it is not our copy
    if any(stored == _norm_location_label(location_names_by_id.get(lid))
           for lid in source_location_ids if lid):
        return canonical
    return None


def _grouped_event_urls(raw_data):
    """The links of a listing that visitors may get, see is_google_calendar_url."""
    return [url for url in _raw_data_urls(raw_data) if not is_google_calendar_url(url)]


def _raw_data_urls(raw_data):
    """Read processed series links without trusting malformed legacy raw data."""
    if isinstance(raw_data, str):
        try:
            raw_data = json.loads(raw_data)
        except (ValueError, TypeError):
            return []
    if not isinstance(raw_data, dict) or not isinstance(raw_data.get('urls'), list):
        return []
    urls = []
    for value in raw_data['urls']:
        if not isinstance(value, str):
            continue
        value = value.strip()
        if not value or len(value) > 2000 or re.search(r'\s', value):
            continue
        try:
            parsed = urlsplit(value)
            if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username:
                continue
            parsed.port  # Reject malformed ports as well as malformed hosts.
        except ValueError:
            continue
        value = site_profiles.canonicalize_url(value)
        if value not in urls:
            urls.append(value)
    return urls


def _without_url_keys(raw_data, url_keys):
    """raw_data with the grouped links whose identity key is in `url_keys` removed."""
    if not url_keys or not raw_data:
        return raw_data
    try:
        data = json.loads(raw_data) if isinstance(raw_data, str) else dict(raw_data)
    except (ValueError, TypeError):
        return raw_data
    if not isinstance(data, dict) or not isinstance(data.get('urls'), list):
        return raw_data
    data['urls'] = [u for u in data['urls']
                    if not (isinstance(u, str) and normalize_url_for_identity(u) in url_keys)]
    return data


def _merge_grouped_event_urls(cursor, event_id, raw_data, listing_urls, *, url_exclusions=None):
    """Retain secondary session links after identity matching has finished.

    These links never enter the matching indexes. The processor appends the
    source listing to raw_data.urls too; omit it when detail links exist.
    Preserve current detail priority and append new links in source order.
    """
    listing_urls = ListingUrlSet(
        [site_profiles.canonicalize_url(u) for u in listing_urls]
        + [u for u in listing_urls if '{{' in u])
    incoming = [u for u in _grouped_event_urls(raw_data)
                if u.rstrip('/') not in listing_urls]
    if not incoming:
        return
    cursor.execute('SELECT id, url, sort_order FROM event_urls WHERE event_id = %s',
                   (event_id,))
    existing = cursor.fetchall()
    detail_rows = [r for r in existing
                   if site_profiles.canonicalize_url(r[1]).rstrip('/') not in listing_urls]
    for row_id, url, _ in existing:
        if site_profiles.canonicalize_url(url).rstrip('/') in listing_urls:
            cursor.execute('DELETE FROM event_urls WHERE id = %s', (row_id,))
    seen = {site_profiles.canonicalize_url(r[1]) for r in detail_rows}
    order = max((r[2] or 0 for r in detail_rows), default=-1) + 1
    for url in incoming:
        if not canonical_url_identity.canonical_url_allowed(cursor, event_id, url, index=url_exclusions):
            continue
        if url in seen:
            continue
        cursor.execute('INSERT INTO event_urls (event_id, url, sort_order) VALUES (%s, %s, %s)',
                       (event_id, url, order))
        seen.add(url)
        order += 1


def _demote_other_primary_urls(cursor, event_id, keep_id=None):
    """Ensure at most one `event_urls` row for `event_id` keeps sort_order = 0.

    The exporter orders an event's URLs by `sort_order` alone, so two rows at 0
    make the published link query-plan-dependent — the user can get either one.
    Call this immediately BEFORE promoting/inserting a new primary URL: every
    other row currently at 0 is pushed to the end of the ordering (max + 1, 2, …)
    so the incoming URL is the sole primary and the demoted ones keep a stable,
    distinct rank instead of all colliding on one value.
    """
    cursor.execute(
        "SELECT id FROM event_urls WHERE event_id = %s AND sort_order = 0 ORDER BY id",
        (event_id,),
    )
    stale = [row[0] for row in cursor.fetchall() if row[0] != keep_id]
    if not stale:
        return 0
    cursor.execute(
        "SELECT COALESCE(MAX(sort_order), 0) FROM event_urls WHERE event_id = %s",
        (event_id,),
    )
    next_order = cursor.fetchone()[0]
    for row_id in stale:
        next_order += 1
        cursor.execute(
            "UPDATE event_urls SET sort_order = %s WHERE id = %s", (next_order, row_id)
        )
    return len(stale)


def _site_link_rank(is_event_site, is_venue_site):
    """How much say a site has over an event's primary link: 3 the event's own
    site at its own venue, 2 another site of the venue, 1 the event's site
    elsewhere (`events.website_id` is only the first site that listed it), 0 anyone
    else. An aggregator is never an event's own site.
    """
    return 2 * bool(is_venue_site) + bool(is_event_site)


def _primary_link_rank(cursor, event_id, url):
    """(best _site_link_rank, {website ids}) of the sites that list `url` for
    this event NOW, i.e. in their latest crawl of that surface (Picnob or site).

    A page its own site no longer lists has no say: it is an old date's page or
    a dead one, and must not hold the link against a guide that is current.
    Nor has a site's overview page (one it is crawled from, or gives for several
    titles): the guide's page is about this event.
    """
    cursor.execute("""
        SELECT DISTINCT cr.website_id, ce.url,
               cr.website_id = e.website_id AND w.source_type <> 'aggregator',
               EXISTS (SELECT 1 FROM website_locations wl
                       WHERE wl.website_id = cr.website_id AND wl.location_id = e.location_id)
        FROM events e
        JOIN event_sources es ON es.event_id = e.id
        JOIN crawl_events ce ON ce.id = es.crawl_event_id
        JOIN crawl_results cr ON cr.id = ce.crawl_result_id
        JOIN websites w ON w.id = cr.website_id
        WHERE e.id = %s AND ce.url IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM crawl_results newer
              WHERE newer.website_id = cr.website_id AND newer.id > cr.id
                AND newer.status = 'processed'
                AND (newer.filename LIKE 'picnob%') = (cr.filename LIKE 'picnob%'))
          AND NOT EXISTS (
              SELECT 1 FROM website_urls wu WHERE wu.website_id = cr.website_id
                AND TRIM(TRAILING '/' FROM wu.url) = TRIM(TRAILING '/' FROM ce.url))
          AND (SELECT COUNT(DISTINCT other.name) FROM crawl_events other
               WHERE other.crawl_result_id = ce.crawl_result_id AND other.url = ce.url) <= %s
    """, (event_id, URL_IDENTITY_MAX_DISTINCT_NAMES))
    rank, sites = 0, set()
    for site_id, source_url, is_event_site, is_venue_site in cursor.fetchall():
        if site_profiles.canonicalize_url(source_url)[:2000] == url:
            sites.add(site_id)
            rank = max(rank, _site_link_rank(is_event_site, is_venue_site))
    return rank, sites


def _store_event_url(cursor, event_id, url, listing_urls, *, keeps_primary):
    """Store a listing's link on an existing event; returns (stored, removed URLs).

    An event page replaces the site's listing pages and becomes the primary
    link (sort_order 0), unless `keeps_primary(incumbent)` says the current one
    stays; then it goes last. A listing page is stored only on an event that
    has no link at all.
    """
    cursor.execute(
        "SELECT id FROM event_urls WHERE event_id = %s AND url = %s LIMIT 1",
        (event_id, url)
    )
    already_present = cursor.fetchone()

    if url.rstrip('/') in listing_urls:
        if already_present:
            return True, []
        cursor.execute(
            "SELECT 1 FROM event_urls WHERE event_id = %s LIMIT 1", (event_id,))
        if cursor.fetchone():
            return False, []
        cursor.execute(
            "INSERT INTO event_urls (event_id, url, sort_order) VALUES (%s, %s, 99)",
            (event_id, url)
        )
        return True, []

    cursor.execute(
        "SELECT id, url, sort_order FROM event_urls WHERE event_id = %s ORDER BY sort_order, id",
        (event_id,)
    )
    rows = cursor.fetchall()
    listing_rows, incumbent = [], None
    for row in rows:
        if row[1].rstrip('/') in listing_urls:
            listing_rows.append(row)
        elif incumbent is None:
            incumbent = row
    if listing_rows:
        placeholders = ','.join(['%s'] * len(listing_rows))
        cursor.execute(
            f"DELETE FROM event_urls WHERE id IN ({placeholders})",
            [row[0] for row in listing_rows]
        )
    removed = [row[1] for row in listing_rows]

    if (incumbent and not (already_present and incumbent[0] == already_present[0])
            and keeps_primary(incumbent[1])):
        if sum(row[2] == 0 for row in rows) > 1:
            _demote_other_primary_urls(cursor, event_id, keep_id=incumbent[0])
        if not already_present:
            cursor.execute(
                "INSERT INTO event_urls (event_id, url, sort_order) "
                "SELECT %s, %s, COALESCE(MAX(sort_order), 0) + 1 FROM event_urls WHERE event_id = %s",
                (event_id, url, event_id)
            )
    elif already_present and [row[0] for row in rows if row[2] == 0] == [already_present[0]]:
        pass  # already the one primary link
    elif already_present:
        _demote_other_primary_urls(cursor, event_id, keep_id=already_present[0])
        cursor.execute(
            "UPDATE event_urls SET sort_order = 0 WHERE id = %s", (already_present[0],))
    else:
        # Only one row may hold sort_order=0 — the exporter breaks
        # ties arbitrarily, so demote any incumbent primary first.
        _demote_other_primary_urls(cursor, event_id)
        cursor.execute(
            "INSERT INTO event_urls (event_id, url, sort_order) VALUES (%s, %s, 0)",
            (event_id, url)
        )
    return True, removed


# A meridiem-less 1-11 o'clock ('6:50', '7', '7:00'). occurrence_times.standardize_time
# deliberately leaves these alone — a bare '7:00' is as plausibly 7am as 7pm, and
# guessing PM is the documented trap. But the same showtime routinely arrives twice
# from one site, once bare and once qualified (Film Forum listed "Late Fame" at
# both '6:50' and '6:50pm' on 2026-08-07), and the two spellings are different
# dedupe keys, so both rows land. The bare form carries strictly less information,
# so it loses to its own am/pm twin exactly the way a dateless row loses to a timed
# one. No AM/PM is ever inferred: without a twin the bare value is stored unchanged.
_BARE_CLOCK_RE = re.compile(r'^(\d{1,2})(?::([0-5]\d))?$')
_QUALIFIED_CLOCK_RE = re.compile(r'^(\d{1,2})(?::([0-5]\d))?(am|pm)$')


def _bare_clock_twins(start_time):
    """The am/pm spellings a bare, meridiem-less start_time could stand for."""
    m = _BARE_CLOCK_RE.match(start_time or '')
    if not m:
        return ()
    hour = int(m.group(1))
    if not 1 <= hour <= 11:
        return ()  # 0/12/13-23 are unambiguous and already canonicalized
    minute = m.group(2)
    face = f'{hour}:{minute}' if minute and minute != '00' else str(hour)
    return (f'{face}am', f'{face}pm')


def _qualified_clock_bare_forms(start_time):
    """The bare spellings that a canonical am/pm start_time supersedes."""
    m = _QUALIFIED_CLOCK_RE.match(start_time or '')
    if not m:
        return ()
    hour = int(m.group(1))
    if not 1 <= hour <= 11:
        return ()
    minute = m.group(2)
    if minute and minute != '00':
        return (f'{hour}:{minute}',)
    return (str(hour), f'{hour}:00')


# ── Single-occasion date guard ────────────────────────────────────────────────
# A named single occasion — an exhibition's opening reception, a run's closing
# night, a festival's "(Friday Ticket)" — happens on ONE day. The regression
# this guard exists to stop is that it keeps re-acquiring the PARENT run's
# schedule at merge time, three ways, all converging on the occurrence union:
#
#   (a) the extractor emits the parent's span on the reception's own
#       crawl_event  (e199544: "…Chef Residency Series Finale with Adam
#       Purcell" carried 7/29 → 8/2 on all three of its crawl_events);
#   (b) the PARENT run's crawl_event name-matches the RECEPTION event and its
#       span is unioned in. `_sibling_listing_veto` cannot stop this on the
#       sites where it actually happens: on a listing-page-only gallery both
#       of its corroborating witnesses are unavailable (no permalinks for U,
#       no clean sibling in the pass for S — e204117 Putnam Arts Council), a
#       run listing that already carries the reception's time shares a slot so
#       conjunct T bails first (e234384 GHP), and two of the five regressions
#       are not even a recognized name shape (e222964 "Camille Henrot Dog
#       Sculptures", e234384's year-suffixed run title — neither is a
#       `_subevent_kind_extension` nor an `_is_containment_match`);
#   (c) the reverse — a sub-event's crawl_event teaching the parent a date.
#
# Because all three paths end at the same place, the guard lives at the
# occurrence boundary rather than in the name matcher: the name matcher decides
# *identity*, which is a genuinely hard call, while "a reception does not run
# for 24 days" needs no identity judgment at all.
#
# The signal and the span threshold are deliberately the same ones
# `scripts/fix_single_occasion_events.py` has been auto-applying weekly
# (its DROP_SPAN and COLLAPSE_WEEKDAY buckets) — this is that sweep moved
# upstream of the damage, so the rule's precision is already measured on the
# live corpus. That script is untracked/local, so the patterns are restated
# here rather than imported; keep the two in sync, and treat THIS as the
# authority. Its deliberately-manual buckets are excluded on purpose:
# "Day N"/"Night N" (which day is "the" day is unknowable) and the polysemous
# premiere/preview (Adobe Premiere, Preview Club, "Premiere: <show>" runs).
# Bare "talk"/"preview" are not signals either — they name the thing itself as
# often as a satellite of it; those shapes reach clause C below through
# `_subevent_kind_extension`, which requires the name pair to *state* the
# parent/sub relation.

# An occurrence longer than this many days is a multi-day "span" — the parent
# run's shape, never a reception's. Matches the sweep's SPAN_THRESHOLD.
SINGLE_OCCASION_SPAN_MAX_DAYS = 2

# EARLIEST-day signals — a clearly single, first-of-run occasion.
_SINGLE_OCCASION_EARLIEST_RE = re.compile(
    r'\b(opening reception|opening night|opening party|opening celebration|'
    r'opening gala|opening day|grand opening|vernissage)\b', re.I)
# LATEST-day signals.
_SINGLE_OCCASION_CLOSING_RE = re.compile(
    r'\b(closing reception|closing night|closing party|closing celebration|'
    r'closing gala|finale|final night|last night)\b', re.I)
# A standalone reception with no opening/closing qualifier → treat as earliest.
_SINGLE_OCCASION_RECEPTION_RE = re.compile(r'\breception\b', re.I)
# A bare "Opening"/"Closing" that ENDS the title as a separate label (BL59:
# White Columns 211656 "Mieko Meguro, Eric Spencer, Juliette Collet — Opening",
# whose Sep 12 → Oct 24 span a merge re-added after the sweep dropped it):
#   * after an em/en dash (spaced or not) or a SPACED hyphen — "Show – Opening".
#     An unspaced hyphen is excluded so "Grand Re-Opening" stays out, and the
#     label must follow the dash directly so "Off-Broadway – The Opening" (a
#     show's title) stays out;
#   * in a trailing parenthetical — "Before We Call It Home (Closing)";
#   * right after an art-show noun — "Exhibition Opening", "Gallery Opening",
#     "Exhibit Closing". Holiday-hours titles ("Presidents' Day Opening",
#     "Early Closing", "Closing: Labor Day") never match.
# An optional trailing "Reception" is allowed. Mirrors the sweep's
# EDGE_SUFFIX_RE (2026-10-23).
_SINGLE_OCCASION_EDGE_SUFFIX_RE = re.compile(
    r'(?:(?:\s*[\u2014\u2013]|\s-+)\s*(opening|closing)(?:\s+reception)?'
    r'|\(\s*(opening|closing)(?:\s+reception)?\s*\)'
    r'|\b(?:exhibition|exhibit|gallery|art)\s+(opening|closing))\s*$', re.I)
# "(Friday Ticket)" / "Saturday ticket" — the weekday is exact, not inferred.
_SINGLE_OCCASION_WEEKDAY_TICKET_RE = re.compile(
    r'\b(mon|tues?|wednes|wed|thurs?|thu|fri|satur|sat|sun)(?:day)?\s+ticket\b', re.I)
_SINGLE_OCCASION_WEEKDAYS = {
    'mon': 0, 'tue': 1, 'tues': 1, 'wed': 2, 'wednes': 2, 'thu': 3, 'thur': 3,
    'thurs': 3, 'fri': 4, 'sat': 5, 'satur': 5, 'sun': 6,
}


def _single_occasion_edge(name):
    """'earliest' | 'latest' | None — which end of a span the name pins."""
    if not name:
        return None
    suffix = _SINGLE_OCCASION_EDGE_SUFFIX_RE.search(name)
    suffix_kind = next(g for g in suffix.groups() if g).lower() if suffix else None
    if _SINGLE_OCCASION_CLOSING_RE.search(name) or suffix_kind == 'closing':
        return 'latest'
    if (_SINGLE_OCCASION_EARLIEST_RE.search(name)
            or suffix_kind == 'opening'
            or _SINGLE_OCCASION_RECEPTION_RE.search(name)):
        return 'earliest'
    return None


def _single_occasion_weekday(name):
    """The weekday a "(<weekday> Ticket)" name pins, or None."""
    if not name:
        return None
    m = _SINGLE_OCCASION_WEEKDAY_TICKET_RE.search(name)
    return _SINGLE_OCCASION_WEEKDAYS.get(m.group(1).lower()) if m else None


def _is_multi_day_span(start_date, end_date):
    """True for an occurrence covering more days than a single occasion can."""
    if not start_date or not end_date:
        return False
    return (end_date - start_date).days > SINGLE_OCCASION_SPAN_MAX_DAYS


def _is_iso_date(value):
    try:
        date_type.fromisoformat(value)
    except (TypeError, ValueError):
        return False
    return True


def filter_single_occasion_occurrences(event_name, incoming_name, occurrences,
                                       existing_days=()):
    """Drop the parent run's dates from occurrences headed for a single occasion.

    `occurrences` are `(start_date, start_time, end_date, end_time, ...)` tuples
    as the merge loop builds them; `existing_days` are the ISO start-date strings
    the receiving event already holds (the merge loop's own `event_dates` index —
    empty when the event is being created from this crawl_event).

    Returns `(kept, report)`. `report` counts what was removed:
    `spans_dropped`, `spans_collapsed`, `dates_dropped`.

    Three clauses, in order of how much evidence each needs:

    A  The RECEIVING event's name pins one occasion → every incoming multi-day
       span is the parent's run, not this occasion, and is dropped. If that
       would leave the event with no date at all, the span collapses to its
       signalled edge day instead (earliest for an opening, latest for a
       closing) — the sweep's span-only behaviour, and the invariant that a
       dated crawl_event never yields a date-less event.
    B  The receiving event's name pins one WEEKDAY ("(Friday Ticket)") → the
       other days of the festival are dropped. Skipped entirely unless some day
       on that weekday survives, so the guard never has to guess a day.
    C  The two names literally state a parent/sub relation
       (`_subevent_kind_extension`) and exactly one side carries a
       single-occasion signal → neither may teach the other a NEW date. Only
       dates the event does not already hold are refused; nothing stored is
       removed, and a pair that is really one listing spelled two ways shares
       its dates anyway.

    Genuine multi-night shapes are untouched by construction: "Night One" /
    "Day 2" siblings carry no signal, and an overnight pair (10/28 8pm +
    10/29 12am) is two point occurrences, not a span.
    """
    occurrences = list(occurrences)
    report = {'spans_dropped': 0, 'spans_collapsed': 0, 'dates_dropped': 0}
    if not occurrences:
        return occurrences, report

    existing_days = set(existing_days or ())
    edge = _single_occasion_edge(event_name)

    # ── A — the parent run's span never belongs to a named single occasion.
    if edge:
        spans = [o for o in occurrences if _is_multi_day_span(o[0], o[2])]
        if spans:
            kept = [o for o in occurrences if not _is_multi_day_span(o[0], o[2])]
            report['spans_dropped'] = len(spans)
            if not kept and not existing_days:
                # Span-only: collapse to the signalled edge rather than leave
                # the event date-less (a date-less event is invisible on the
                # map yet still absorbs sources and counts against archival).
                # Times are deliberately left empty: they are the RUN's hours,
                # not the occasion's, and the sweep synthesizes the same
                # time-less point. A later detail crawl of the occasion's own
                # page supplies the real time through the specificity ladder.
                if edge == 'earliest':
                    day = min(o[0] for o in spans)
                else:
                    day = max((o[2] or o[0]) for o in spans)
                kept = [(day, '', None, '') + tuple(spans[0][4:])]
                report['spans_collapsed'] = 1
            occurrences = kept

    # ── B — a "(<weekday> Ticket)" name is exact; the festival's other days are not it.
    weekday = _single_occasion_weekday(event_name)
    if weekday is not None and occurrences:
        on_day = [o for o in occurrences if o[0].weekday() == weekday]
        existing_on_day = any(
            date_type.fromisoformat(d).weekday() == weekday
            for d in existing_days if _is_iso_date(d)
        )
        if on_day or existing_on_day:
            report['dates_dropped'] += len(occurrences) - len(on_day)
            occurrences = on_day

    # ── C — a stated parent/sub pair may not teach the other side a new date.
    if (occurrences and existing_days and incoming_name and event_name
            and normalize_name_for_dedup(incoming_name)
            != normalize_name_for_dedup(event_name)
            and (edge is None) != (_single_occasion_edge(incoming_name) is None)
            and _subevent_kind_extension(event_name, incoming_name)):
        kept = [o for o in occurrences if str(o[0]) in existing_days]
        report['dates_dropped'] += len(occurrences) - len(kept)
        occurrences = kept

    return occurrences, report


def _source_explicit_false_dates(cursor, crawl_event_id, cache):
    """{(start_date, end_date|None)} the source's bound sidecar marks all_day=false."""
    if crawl_event_id is None:
        return set()
    if crawl_event_id not in cache:
        cursor.execute('SELECT raw_data FROM crawl_events WHERE id = %s', (crawl_event_id,))
        row = cursor.fetchone()
        cache[crawl_event_id] = occurrence_provenance.entry_slots(
            occurrence_provenance.sidecar_from_raw(row[0] if row else None), False)
    return cache[crawl_event_id]


def _retire_full_day_placeholders(cursor, event_id, crawl_event_id=None):
    """Blank canonical 12am–11:59pm rows their own publisher page has since
    reported without clocks (occurrence_provenance.plan_placeholder_retirement).

    Considers every linked source plus ``crawl_event_id`` (whose event_sources
    link may not exist yet). Source rows and raw captures are never touched.
    Returns True when a canonical row changed.
    """
    cursor.execute(
        "SELECT start_date, start_time, end_date, end_time FROM event_occurrences "
        "WHERE event_id = %s", (event_id,))
    rows = cursor.fetchall()
    if not any(occurrence_provenance.is_full_day_placeholder(r[1], r[3]) for r in rows):
        return False
    cursor.execute('SELECT suppressed FROM events WHERE id = %s', (event_id,))
    flag = cursor.fetchone()
    if flag and flag[0]:
        return False  # an editorial decision owns this schedule
    source_ids = _source_ce_ids(cursor, event_id, crawl_event_id)
    cursor.execute(
        f'''SELECT {_SOURCE_ORDER_COLUMNS},
                  ce.id, cr.website_id, ce.url, cr.crawled_at, ce.raw_data,
                  co.start_date, co.start_time, co.end_date, co.end_time
           FROM crawl_events ce
           JOIN crawl_results cr ON cr.id = ce.crawl_result_id
           LEFT JOIN crawl_event_occurrences co ON co.crawl_event_id = ce.id
           WHERE ce.id IN ({_in_placeholders(source_ids)})''',
        tuple(source_ids))
    sources = {}
    for ce, website, url, observed, raw, *occ in _in_source_order(cursor.fetchall()):
        source = sources.setdefault(ce, dict(
            website_id=website, url=url, observed_at=observed, occurrences=[],
            sidecar=occurrence_provenance.sidecar_from_raw(raw)))
        if occ[0]:
            source['occurrences'].append(tuple(occ))
    plan, _vetoes = occurrence_provenance.plan_placeholder_retirement(
        rows, list(sources.values()), normalize_url_for_identity)
    for (sd, ed), action in plan.items():
        params = (event_id, sd, ed, ed, occurrence_provenance.PLACEHOLDER_START,
                  occurrence_provenance.PLACEHOLDER_END)
        where = ("WHERE event_id = %s AND start_date = %s "
                 "AND (end_date <=> %s OR (%s IS NULL AND end_date = start_date)) "
                 "AND start_time = %s AND end_time = %s")
        if action == 'drop':
            cursor.execute("DELETE FROM event_occurrences " + where, params)
        else:
            cursor.execute(
                "UPDATE event_occurrences SET start_time = '', end_time = '' " + where, params)
            # Collapse twins the update produced so one blank row remains.
            cursor.execute(
                "SELECT id FROM event_occurrences WHERE event_id = %s AND start_date = %s "
                "AND (end_date <=> %s OR (%s IS NULL AND end_date = start_date)) "
                "AND COALESCE(start_time, '') = '' "
                "AND COALESCE(end_time, '') = '' ORDER BY sort_order, id",
                (event_id, sd, ed, ed))
            extra = [r[0] for r in cursor.fetchall()][1:]
            if extra:
                cursor.execute(
                    "DELETE FROM event_occurrences WHERE id IN (%s)" % ','.join(['%s'] * len(extra)),
                    tuple(extra))
    return bool(plan)


def _renewed_by_dateless_listing(cursor, event_id, ed):
    """True when ``ed`` is an end `extend_ongoing_open_run` wrote.

    That renewal has no dated source: its end is the horizon from the day one
    of the event's dateless listings was observed. Ask only about an end no
    source carries (the same reading as ``dateless_seen`` in
    `plan_ongoing_run_extension`).
    """
    observed = ed - timedelta(days=occurrence_provenance.OPEN_RUN_HORIZON_DAYS)
    cursor.execute(
        "SELECT 1 FROM event_sources es "
        "JOIN crawl_events ce ON ce.id = es.crawl_event_id "
        "JOIN crawl_results cr ON cr.id = ce.crawl_result_id "
        "LEFT JOIN crawl_event_occurrences co ON co.crawl_event_id = ce.id "
        "WHERE es.event_id = %s AND co.crawl_event_id IS NULL "
        "  AND (DATE(cr.crawled_at) = %s OR DATE(cr.processed_at) = %s) LIMIT 1",
        (event_id, observed, observed))
    return cursor.fetchone() is not None


def _span_horizon_sources(cursor, event_id, crawl_event_id, sd, ed):
    """Sources carrying untimed span (sd, ed) -> whether each synthesized ``ed``.

    ``event_id`` None restricts to ``crawl_event_id`` alone. A source counts as
    a horizon owner when its sidecar marks the slot END_OPEN_RUN_HORIZON, or --
    for crawl_events written before the marker existed -- when ``ed`` is
    exactly OPEN_RUN_HORIZON_DAYS after its crawl or processing date.
    """
    source_ids = _source_ce_ids(cursor, event_id, crawl_event_id)
    cursor.execute(
        f"SELECT {_SOURCE_ORDER_COLUMNS}, ce.raw_data, DATE(cr.crawled_at), DATE(cr.processed_at) "
        "FROM crawl_events ce "
        "JOIN crawl_results cr ON cr.id = ce.crawl_result_id "
        "JOIN crawl_event_occurrences co ON co.crawl_event_id = ce.id "
        f"WHERE ce.id IN ({_in_placeholders(source_ids)}) "
        "  AND co.start_date = %s AND co.end_date = %s "
        "  AND COALESCE(co.start_time, '') = '' AND COALESCE(co.end_time, '') = ''",
        (*source_ids, sd, ed))
    owners = []
    key = (str(sd), str(ed))
    end = ed if isinstance(ed, date_type) else date_type.fromisoformat(str(ed))
    for raw, crawled, processed in _in_source_order(cursor.fetchall()):
        sidecar = occurrence_provenance.sidecar_from_raw(raw)
        if key in occurrence_provenance.endpoint_slots(
                sidecar, occurrence_provenance.END_OPEN_RUN_HORIZON):
            owners.append(True)
            continue
        owners.append(any(d and (end - d).days == occurrence_provenance.OPEN_RUN_HORIZON_DAYS
                          for d in (crawled, processed)))
    return owners


# Crawls processed before this date carry no endpoint markers; their as-of
# starts are recognised by arithmetic (start = crawl or processing date), as
# exporter.ENDPOINT_MARKERS_SINCE does. A marked crawl is never guessed at: a
# published opening can fall on the crawl date.
ENDPOINT_MARKERS_SINCE = date_type(2026, 10, 8)


def _same_end_as_of_owners(cursor, event_id, crawl_event_id, ed):
    """{start_iso: [(crawl_event_id, synthesized_start)]} for untimed spans ending ``ed``.

    Sources are the event's linked crawl_events plus ``crawl_event_id`` (not
    linked yet). A source's start is synthesized when its sidecar marks the
    slot START_AS_OF_CRAWL (an end-only run "Through Apr 18" got the crawl
    date as its start) or, for an unmarked pre-marker crawl, when the start is
    its crawl or processing date. BL12 nested same-end spans.
    """
    # Fetch the source ids first: an `OR ce.id IN (SELECT …)` here made
    # MariaDB 10.4 full-scan crawl_event_occurrences (2.4M rows) per call.
    cursor.execute("SELECT crawl_event_id FROM event_sources WHERE event_id = %s", (event_id,))
    source_ids = sorted({row[0] for row in cursor.fetchall()} | {crawl_event_id})
    placeholders = ','.join(['%s'] * len(source_ids))
    cursor.execute(
        "SELECT ce.id, co.start_date, ce.raw_data, DATE(cr.crawled_at), DATE(cr.processed_at) "
        "FROM crawl_event_occurrences co "
        "JOIN crawl_events ce ON ce.id = co.crawl_event_id "
        "JOIN crawl_results cr ON cr.id = ce.crawl_result_id "
        f"WHERE co.crawl_event_id IN ({placeholders}) "
        "  AND co.end_date = %s AND co.start_date < co.end_date "
        "  AND COALESCE(co.start_time, '') = '' AND COALESCE(co.end_time, '') = ''",
        (*source_ids, ed))
    owners = {}
    for ce_id, sd, raw, crawled, processed in cursor.fetchall():
        key = (str(sd), str(ed))
        synthesized = key in occurrence_provenance.endpoint_slots(
            occurrence_provenance.sidecar_from_raw(raw), occurrence_provenance.START_AS_OF_CRAWL)
        stamp = processed or crawled
        if not synthesized and stamp and stamp < ENDPOINT_MARKERS_SINCE:
            synthesized = sd in (crawled, processed)
        owners.setdefault(str(sd), []).append((ce_id, synthesized))
    return owners


def plan_same_end_as_of_collapse(incoming_sd, stored_sds, owners, incoming_ce_id):
    """BL12: which nested same-end untimed spans are as-of copies of an earlier one.

    `stored_sds` are the starts of the event's stored untimed spans sharing the
    incoming span's end (the incoming start excluded); `owners` is
    `_same_end_as_of_owners`. The earliest start (the anchor) always stays, so
    the covered dates never change. A later span goes only when it has at least
    one source and every source synthesized its start: "as of <crawl date>,
    running through <end>" adds nothing to an earlier span with that end. A
    span any source published a start for is a separate run and stays, and so
    does one no source carries any more. Returns (skip_incoming, drop_starts).
    """
    def as_of(sd, only_ce=None):
        marks = [s for ce, s in owners.get(str(sd), ()) if only_ce is None or ce == only_ce]
        return bool(marks) and all(marks)

    anchor = min([incoming_sd] + list(stored_sds))
    skip_incoming = incoming_sd != anchor and as_of(incoming_sd, incoming_ce_id)
    drop = [sd for sd in stored_sds if sd != anchor and as_of(sd)]
    return skip_incoming, drop


# BL23 R2 (2026-10-23): an untimed span this long is a season / series
# envelope, never one attendable slot. schedule_envelopes.envelope() stops at
# 30 days and its SESSION_TYPES lacks Sports, so the w3524 NYC Tourism Knicks
# card (Oct 20 – Apr 11) re-attached to e240927 beside MSG's dated games on
# the 2026-10-10 merge and nothing removed it.
SEASON_ENVELOPE_MIN_DAYS = 31
# Dated sessions from another publisher inside the span that make it redundant.
SEASON_ENVELOPE_MIN_SESSIONS = 3
# Those sessions must reach both ends of the span's visible part (from today to
# the FUTURE_WINDOW_DAYS horizon) within this many days, so a few preview
# dates of a long run never erase the rest of it. 14 days tolerates a team's
# road trips (Knicks 2026-10: last stored game 7 days short of the horizon).
SEASON_ENVELOPE_EDGE_DAYS = 14
# Scheduled-attendance formats only: an exhibition's or festival's run is the
# event itself, and its dated satellites must never erase it.
SEASON_ENVELOPE_TYPES = frozenset(SESSION_TYPES | {'Sports'})


def _drop_covered_season_envelopes(cursor, event_id, crawl_event_id, existing_rows,
                                   new_occurrences):
    """Drop season envelopes that other publishers' dated sessions cover (BL23 R2).

    An untimed span of SEASON_ENVELOPE_MIN_DAYS or more on a scheduled-attendance
    event is refused (incoming) or deleted (stored) when the event holds timed
    single-day occurrences on at least SEASON_ENVELOPE_MIN_SESSIONS distinct days
    inside it, each supported by a linked or incoming source from a website that
    does not carry the span, and those days reach both ends of the span's visible
    part (SEASON_ENVELOPE_EDGE_DAYS). Spans with no source provenance, and
    sessions with none, are left alone; crawl evidence is untouched. Every
    action is printed. Returns the filtered (existing_rows, new_occurrences).
    """
    def is_span(o):
        return (o[0] and o[2] and not o[1] and not o[3]
                and (o[2] - o[0]).days >= SEASON_ENVELOPE_MIN_DAYS)

    merged = [occurrence(r) for r in list(existing_rows) + list(new_occurrences)]
    spans = {o for o in merged if is_span(o)}
    if not spans:
        return existing_rows, new_occurrences
    cursor.execute('SELECT event_type FROM events WHERE id = %s', (event_id,))
    row = cursor.fetchone()
    if not row or row[0] not in SEASON_ENVELOPE_TYPES:
        return existing_rows, new_occurrences
    source_ids = _source_ce_ids(cursor, event_id, crawl_event_id)
    cursor.execute(
        f"SELECT {_SOURCE_ORDER_COLUMNS}, "
        "cr.website_id, co.start_date, co.start_time, co.end_date, co.end_time "
        "FROM crawl_events ce JOIN crawl_results cr ON cr.id = ce.crawl_result_id "
        "JOIN crawl_event_occurrences co ON co.crawl_event_id = ce.id "
        f"WHERE ce.id IN ({_in_placeholders(source_ids)})",
        tuple(source_ids))
    span_owners, session_sites = {}, {}
    for website_id, *occ in _in_source_order(cursor.fetchall()):
        o = occurrence(occ)
        if is_span(o):
            span_owners.setdefault(o, set()).add(website_id)
        elif o[0] and o[1] and o[2] in (None, o[0]):
            session_sites.setdefault((o[0], o[1]), set()).add(website_id)
    held_sessions = {(o[0], o[1]) for o in merged
                     if o[0] and o[1] and o[2] in (None, o[0])}
    today, horizon = get_active_date_window()
    covered = {}
    for span in spans:
        owners = span_owners.get(span)
        if not owners:
            continue
        days = {d for d, t in held_sessions
                if span[0] <= d <= span[2] and session_sites.get((d, t), set()) - owners}
        edge = timedelta(days=SEASON_ENVELOPE_EDGE_DAYS)
        if (len(days) >= SEASON_ENVELOPE_MIN_SESSIONS
                and min(days) <= max(span[0], today) + edge
                and max(days) >= min(span[2], horizon) - edge):
            others = set().union(*(session_sites.get((d, t), set()) for d, t in held_sessions
                                   if d in days)) - owners
            covered[span] = (len(days), sorted(owners), sorted(others))
    if not covered:
        return existing_rows, new_occurrences
    stored = {occurrence(r) for r in existing_rows}
    for span, (n_days, owners, others) in sorted(covered.items()):
        if span in stored:
            cursor.execute(
                "DELETE FROM event_occurrences WHERE event_id = %s AND start_date = %s "
                "AND end_date = %s AND COALESCE(start_time, '') = '' "
                "AND COALESCE(end_time, '') = ''", (event_id, span[0], span[2]))
            action = 'removed'
        else:
            action = 'refused'
        print(f"    SEASON-ENVELOPE {action} e{event_id} {span[0]}..{span[2]} "
              f"(from w{','.join(map(str, owners))}): {n_days} dated session day(s) "
              f"from w{','.join(map(str, others))} cover it")
    return ([r for r in existing_rows if occurrence(r) not in covered],
            [r for r in new_occurrences if occurrence(r) not in covered])


# BL23 R2 follow-up (2026-11-02): the SAME publisher's run span over dated
# performances it (or a reviewer reading its pages) already enumerated. The
# Tank w94 lists each show as "Oct 15 – Nov 8" on its calendar while the event
# holds the dated performances; every crawl re-added the span, so the show sat
# on the map on dark nights (run1102: 15 events cleaned by hand). The ruling is
# decisions.md "Point occurrences plus a bracketing span = redundant envelope at
# ANY length", so there is no minimum span length here.
PUBLISHER_ENVELOPE_MIN_DAYS = SEASON_ENVELOPE_MIN_SESSIONS
# R2's edge tolerance, capped at a quarter of the span's visible part (floor 3
# days, so dark nights at either end still pass): on a 5-day run a 14-day
# tolerance would let three preview dates erase the rest of the run.
PUBLISHER_ENVELOPE_MIN_EDGE_DAYS = 3


def _publisher_envelope_edge(first_visible, last_visible):
    visible = max(0, (last_visible - first_visible).days)
    return timedelta(days=min(SEASON_ENVELOPE_EDGE_DAYS,
                              max(PUBLISHER_ENVELOPE_MIN_EDGE_DAYS, visible // 4)))


def _drop_tiled_publisher_envelopes(cursor, event_id, crawl_event_id, existing_rows,
                                    new_occurrences):
    """Drop a publisher's untimed run span its own dated performances tile.

    The same-publisher sibling of `_drop_covered_season_envelopes` (BL23). On
    a scheduled-attendance event (SEASON_ENVELOPE_TYPES; exhibitions, festivals
    and other browsable runs are never touched) an untimed multi-day span is
    refused (incoming) or deleted (stored) when:

    - a source carries it (a span with no provenance is kept) and none of its
      sources marks it all-day (`occurrence_provenance` sidecar);
    - the event holds timed single-day occurrences on at least
      PUBLISHER_ENVELOPE_MIN_DAYS distinct days inside it, each either
      supported by a source from a website that carries the span or carried by
      no source at all (written by a detail reviewer or by hand from the
      publisher's pages). A day only another publisher supports does not count:
      that is R2's case;
    - those days reach both ends of the span's visible part (today to the
      horizon) within `_publisher_envelope_edge`.

    Every action is printed as `PUBLISHER-ENVELOPE`. Crawl evidence is
    untouched. Returns the filtered (existing_rows, new_occurrences).
    """
    def is_span(o):
        return bool(o[0] and o[2] and o[2] > o[0] and not o[1] and not o[3])

    merged = [occurrence(r) for r in list(existing_rows) + list(new_occurrences)]
    spans = {o for o in merged if is_span(o)}
    held = {(o[0], o[1]) for o in merged if o[0] and o[1] and o[2] in (None, o[0])}
    if not spans or len({d for d, _t in held}) < PUBLISHER_ENVELOPE_MIN_DAYS:
        return existing_rows, new_occurrences
    cursor.execute('SELECT event_type FROM events WHERE id = %s', (event_id,))
    row = cursor.fetchone()
    if not row or row[0] not in SEASON_ENVELOPE_TYPES:
        return existing_rows, new_occurrences
    source_ids = _source_ce_ids(cursor, event_id, crawl_event_id)
    cursor.execute(
        f"SELECT {_SOURCE_ORDER_COLUMNS}, "
        "ce.id, cr.website_id, co.start_date, co.start_time, co.end_date, co.end_time "
        "FROM crawl_events ce JOIN crawl_results cr ON cr.id = ce.crawl_result_id "
        "JOIN crawl_event_occurrences co ON co.crawl_event_id = ce.id "
        f"WHERE ce.id IN ({_in_placeholders(source_ids)})",
        tuple(source_ids))
    span_owners, span_sources, slot_sites = {}, {}, {}
    for ce_id, website_id, *occ in _in_source_order(cursor.fetchall()):
        o = occurrence(occ)
        if is_span(o):
            span_owners.setdefault(o, set()).add(website_id)
            span_sources.setdefault(o, set()).add(ce_id)
        elif o[0] and o[1] and o[2] in (None, o[0]):
            slot_sites.setdefault((o[0], o[1]), set()).add(website_id)
    today, horizon = get_active_date_window()
    covered = {}
    for span in spans:
        owners = span_owners.get(span)
        if not owners:
            continue
        days, unsourced = set(), set()
        for d, t in held:
            if not span[0] <= d <= span[2]:
                continue
            sites = slot_sites.get((d, t))
            if not sites:
                days.add(d)
                unsourced.add(d)
            elif sites & owners:
                days.add(d)
        first, last = max(span[0], today), min(span[2], horizon)
        edge = _publisher_envelope_edge(first, last)
        if (len(days) >= PUBLISHER_ENVELOPE_MIN_DAYS
                and min(days) <= first + edge and max(days) >= last - edge):
            covered[span] = (len(days), len(days - unsourced), sorted(owners))
    if covered:
        ce_ids = sorted(set().union(*(span_sources[s] for s in covered)))
        cursor.execute("SELECT raw_data FROM crawl_events WHERE id IN (%s)"
                       % ','.join(['%s'] * len(ce_ids)), tuple(ce_ids))
        all_day = set()
        for (raw,) in cursor.fetchall():
            all_day |= occurrence_provenance.entry_slots(
                occurrence_provenance.sidecar_from_raw(raw), True)
        covered = {s: v for s, v in covered.items() if (str(s[0]), str(s[2])) not in all_day}
    if not covered:
        return existing_rows, new_occurrences
    stored = {occurrence(r) for r in existing_rows}
    for span, (n_days, n_sourced, owners) in sorted(covered.items()):
        if span in stored:
            cursor.execute(
                "DELETE FROM event_occurrences WHERE event_id = %s AND start_date = %s "
                "AND end_date = %s AND COALESCE(start_time, '') = '' "
                "AND COALESCE(end_time, '') = ''", (event_id, span[0], span[2]))
            action = 'removed'
        else:
            action = 'refused'
        print(f"    PUBLISHER-ENVELOPE {action} e{event_id} {span[0]}..{span[2]} "
              f"(from w{','.join(map(str, owners))}): {n_days} dated day(s) tile it "
              f"({n_sourced} from the same website, {n_days - n_sourced} unsourced)")
    return ([r for r in existing_rows if occurrence(r) not in covered],
            [r for r in new_occurrences if occurrence(r) not in covered])


# BL103 (2026-11-24): the merge only ADDS occurrences, so when the publisher
# that supplied a run's span re-states the run with a later end, the old span
# stayed beside the new one (Lisson 312302 / 246813 kept 11/04-01/09 beside
# 11/04-01/23 for three weeks). The same-start block in
# `_merge_occurrences_into_event` only retires synthesized open-run horizons,
# and the same-end rules (Exhibition earliest span, BL12 as-of copies) compare
# spans that share an END. Moved day slots (Watermill 264364) are deliberately
# NOT handled here: a 30-day replay of a slot rule retired 812 slots on 119
# events, and booking widgets that list only the slots still open (FareHarbor
# Eldridge Street tours, Humanitix timed entry) made it unsafe.


def plan_superseded_spans(incoming, sources, existing_rows, *, horizon_spans=frozenset()):
    """BL103: stored spans the same publisher has extended. Pure planner.

    ``incoming`` is (ce_id, website_id, occurrences) for the crawl_event being
    merged; ``sources`` is (ce_id, website_id, occurrences) for each linked
    source (any website). Occurrences are ``schedule_envelopes.occurrence``
    tuples.

    A stored untimed span (S, E1) goes when the incoming listing carries an
    untimed span (S, E2) with E2 > E1 that is not a synthesized open-run horizon
    (``horizon_spans``), and every source carrying (S, E1) is an OLDER listing
    from the incoming website that gave the event that one span only. A source
    that gave two weekend spans (Weaving 102 240263: 11/21-22 and 12/05-06) was
    listing sessions, and a later 11/21-12/06 envelope must not erase the first
    of them. Extension only, so no covered date is lost; a shortened run, a span
    another website carries and an unsourced span are kept. Returns the set of
    dropped keys (sd, '', ed).
    """
    ce_id, website_id, incoming_occs = incoming

    def is_span(o):
        return bool(o[0] and o[2] and o[0] < o[2] and not o[1] and not o[3])

    carriers, span_count = {}, {}
    for sid, ssite, occs in sources:
        spans = [o for o in occs if is_span(o)]
        span_count[sid] = len(spans)
        for o in spans:
            carriers.setdefault((o[0], o[2]), set()).add((sid, ssite))
    longer = [o for o in incoming_occs
              if is_span(o) and (str(o[0]), str(o[2])) not in horizon_spans]
    drops = set()
    for sd, st, ed, et in (occurrence(r) for r in existing_rows):
        if not is_span((sd, st, ed, et)) or not any(o[0] == sd and o[2] > ed for o in longer):
            continue
        owners = carriers.get((sd, ed))
        if owners and all(site == website_id and sid < ce_id and span_count[sid] == 1
                          for sid, site in owners):
            drops.add((sd, '', ed))
    return drops


def _drop_superseded_source_spans(cursor, event_id, crawl_event_id, existing_rows,
                                  new_occurrences):
    """Apply `plan_superseded_spans` (BL103). Returns the filtered existing_rows.

    Nothing is read unless the event stores an untimed span that an incoming
    untimed span extends from the same start. Every deletion logs
    `SUPERSEDED-SPAN`; crawl evidence is untouched.
    """
    def is_span(o):
        return bool(o[0] and o[2] and o[0] < o[2] and not o[1] and not o[3])

    new_spans = [o for o in (occurrence(r) for r in new_occurrences) if is_span(o)]
    if not new_spans or not any(
            is_span(o) and any(n[0] == o[0] and n[2] > o[2] for n in new_spans)
            for o in (occurrence(r) for r in existing_rows)):
        return existing_rows
    cursor.execute(
        "SELECT cr.website_id, ce.raw_data FROM crawl_events ce "
        "JOIN crawl_results cr ON cr.id = ce.crawl_result_id WHERE ce.id = %s",
        (crawl_event_id,))
    head = cursor.fetchone()
    if not head:
        return existing_rows
    website_id, raw = head
    cursor.execute(
        "SELECT ce.id, cr.website_id, co.start_date, co.start_time, co.end_date, co.end_time "
        "FROM event_sources es "
        "JOIN crawl_events ce ON ce.id = es.crawl_event_id "
        "JOIN crawl_results cr ON cr.id = ce.crawl_result_id "
        "LEFT JOIN crawl_event_occurrences co ON co.crawl_event_id = ce.id "
        "WHERE es.event_id = %s AND ce.id <> %s", (event_id, crawl_event_id))
    by_source = {}
    for sid, ssite, *occ in cursor.fetchall():
        entry = by_source.setdefault(sid, (sid, ssite, []))
        if occ[0] is not None:
            entry[2].append(occurrence(occ))
    horizon = occurrence_provenance.endpoint_slots(
        occurrence_provenance.sidecar_from_raw(raw), occurrence_provenance.END_OPEN_RUN_HORIZON)
    drops = plan_superseded_spans(
        (crawl_event_id, website_id, [n for n in new_spans]), list(by_source.values()),
        existing_rows, horizon_spans=horizon)
    # A synthesized open-run horizon beside a published end stays (see the
    # same-start block in `_merge_occurrences_into_event`).
    drops = {k for k in drops
             if not any(_span_horizon_sources(cursor, event_id, None, k[0], k[2]))}
    if not drops:
        return existing_rows
    for sd, _st, ed in sorted(drops):
        cursor.execute(
            "DELETE FROM event_occurrences WHERE event_id = %s AND start_date = %s "
            "AND end_date = %s AND COALESCE(start_time, '') = '' "
            "AND COALESCE(end_time, '') = ''", (event_id, sd, ed))
        print(f"    SUPERSEDED-SPAN e{event_id} {sd}..{ed}: w{website_id} now lists a later "
              f"end from the same start (crawl_event {crawl_event_id})")
    return [r for r in existing_rows
            if not (lambda o: not o[1] and (o[0], '', o[2]) in drops)(occurrence(r))]


def _merge_occurrences_into_event(cursor, event_id, new_occurrences, *, crawl_event_id=None):
    """Insert new occurrences into event_occurrences, deduping by (sd, st, ed).

    Within a (start_date, end_date) bucket, a row with non-empty start_time supersedes
    one with empty start_time. Within a (start_date, start_time, end_date) key, only
    one row exists; end_time is reconciled by promoting empty → non-empty, but conflicting
    non-empty end_times resolve to the existing row (first-writer-wins). This prevents
    later sources from clobbering established occurrences when their extractor misreads
    a time (e.g. 12am → 12pm).

    Incoming start_time/end_time strings are canonicalized (occurrence_times)
    before the dedupe key is built, and again by the db write helpers, so the
    key compares strings in a single normalized form.

    With source provenance, a separately published untimed date envelope may
    yield to complete, nonconflicting daily sessions (schedule_envelopes).
    Original crawl evidence is retained.

    new_occurrences is an iterable of (start_date, start_time, end_date, end_time, ...).
    Returns the event's rows as stored now, (start_date, start_time, end_date,
    end_time), for the caller's date/range/slot indexes.
    """
    cursor.execute(
        "SELECT start_date, start_time, end_date, end_time, COALESCE(MAX(sort_order), -1) "
        "FROM event_occurrences WHERE event_id = %s "
        "GROUP BY start_date, start_time, end_date, end_time",
        (event_id,),
    )
    existing_rows = cursor.fetchall()
    new_occurrences = list(new_occurrences)
    existing_rows, new_occurrences = reconcile_overnights(
        cursor, event_id, existing_rows, new_occurrences)
    if (crawl_event_id is not None
            and any(envelope(r) for r in existing_rows + new_occurrences)
            and any(r[1] and r[2] in (None, r[0]) for r in existing_rows + new_occurrences)):
        existing_rows, new_occurrences = reconcile_envelopes(
            cursor, event_id, crawl_event_id, existing_rows, new_occurrences)
    if crawl_event_id is not None:
        existing_rows, new_occurrences = _drop_covered_season_envelopes(
            cursor, event_id, crawl_event_id, existing_rows, new_occurrences)
        existing_rows, new_occurrences = _drop_tiled_publisher_envelopes(
            cursor, event_id, crawl_event_id, existing_rows, new_occurrences)
        existing_rows = _drop_superseded_source_spans(
            cursor, event_id, crawl_event_id, existing_rows, new_occurrences)
    # (sd, start_time, ed) -> end_time. Legacy data may have multiple rows per key
    # (pre-tightening); we keep the first non-empty end_time we see so the new
    # merger doesn't clobber a real value with a stale empty one.
    existing_by_key = {}
    # (sd, ed) -> set of start_times for the dateless-vs-timed supersession check
    starts_by_date = {}
    for sd, st, ed, et, _so in existing_rows:
        st_s = st or ''
        et_s = et or ''
        key = (sd, st_s, ed)
        prev = existing_by_key.get(key, '')
        if not prev:
            existing_by_key[key] = et_s
        starts_by_date.setdefault((sd, ed), set()).add(st_s)
    next_sort = max((row[4] for row in existing_rows), default=-1) + 1
    is_exhibition = None
    false_cache = {}

    for occ in new_occurrences:
        sd = occ[0]
        ed = occ[2]
        # Canonicalize at the write boundary — guarantees the dedupe key compares
        # strings in a single normalized form (e.g. '17:38' vs '5:38pm' both
        # collapse to '5:38pm').
        new_st = _standardize_time(occ[1])
        new_et = _standardize_time(occ[3])

        # A closing-date-only exhibition gets today's date during processing.
        # Repeated crawls must not accumulate nested, untimed spans for the
        # same closing date. Keep the earliest evidenced opening date. Do not
        # reconcile conflicting closing dates or touch timed sessions here.
        # An open run's synthesized horizon end slides forward with every
        # crawl. A newer horizon supersedes older horizon-only ends for the
        # same opening; a span already reaching past it makes it redundant.
        # An end renewed from a dateless "Ongoing" listing is such a horizon
        # too. Left beside the new one it made two rows, and the renewal needs
        # exactly one, so a mural the site lists now with, now without its
        # opening date lapsed (MoMA 66274, BL12). Published closing dates are
        # never removed here.
        same_start = []
        if crawl_event_id is not None and not new_st and not new_et and ed and sd and sd < ed:
            same_start = [k for k, old_et in existing_by_key.items()
                          if k[0] == sd and k[2] and k[2] != ed and not k[1] and not old_et]
        if same_start and all(
                _span_horizon_sources(cursor, None, crawl_event_id, sd, ed) or [False]):
            for old_key in same_start:
                owners = (_span_horizon_sources(cursor, event_id, None, sd, old_key[2])
                          if old_key[2] < ed else [])
                if (all(owners) if owners else old_key[2] < ed
                        and _renewed_by_dateless_listing(cursor, event_id, old_key[2])):
                    cursor.execute(
                        "DELETE FROM event_occurrences WHERE event_id = %s AND start_date = %s "
                        "AND end_date = %s AND COALESCE(start_time, '') = '' "
                        "AND COALESCE(end_time, '') = ''", (event_id, sd, old_key[2]))
                    existing_by_key.pop(old_key, None)
                    starts_by_date.get((sd, old_key[2]), set()).discard('')
            if any(k[0] == sd and k[2] and k[2] > ed and not k[1] and not old_et
                   for k, old_et in existing_by_key.items()):
                continue

        same_end_spans = []
        if not new_st and not new_et and ed and sd and sd < ed:
            same_end_spans = [
                old_key for old_key, old_et in existing_by_key.items()
                if old_key[2] == ed and old_key[0] and old_key[0] < ed
                and old_key[0] != sd and not old_key[1] and not old_et
            ]
        if same_end_spans:
            if is_exhibition is None:
                cursor.execute('SELECT event_type FROM events WHERE id = %s', (event_id,))
                event_row = cursor.fetchone()
                is_exhibition = bool(event_row and event_row[0] == 'Exhibition')
            if is_exhibition:
                if any(old_sd < sd for old_sd, _st, _ed in same_end_spans):
                    continue
                for old_sd, old_st, old_ed in same_end_spans:
                    cursor.execute(
                        "DELETE FROM event_occurrences WHERE event_id = %s "
                        "AND start_date = %s AND (start_time IS NULL OR start_time = '') "
                        "AND end_date = %s AND (end_time IS NULL OR end_time = '')",
                        (event_id, old_sd, old_ed),
                    )
                    existing_by_key.pop((old_sd, old_st, old_ed), None)
                    starts_by_date[(old_sd, old_ed)].discard(old_st)
            elif crawl_event_id is not None:
                # BL12 (2026-11-05): any other type collapses only as-of
                # copies -- spans whose every source synthesized the start
                # from its crawl date -- into the earliest same-end span.
                # Published starts are separate runs and stay.
                skip_incoming, drop = plan_same_end_as_of_collapse(
                    sd, [k[0] for k in same_end_spans],
                    _same_end_as_of_owners(cursor, event_id, crawl_event_id, ed),
                    crawl_event_id)
                for old_sd in drop:
                    cursor.execute(
                        "DELETE FROM event_occurrences WHERE event_id = %s "
                        "AND start_date = %s AND (start_time IS NULL OR start_time = '') "
                        "AND end_date = %s AND (end_time IS NULL OR end_time = '')",
                        (event_id, old_sd, ed),
                    )
                    existing_by_key.pop((old_sd, '', ed), None)
                    starts_by_date.get((old_sd, ed), set()).discard('')
                if drop:
                    print(f"    AS-OF-SPAN e{event_id} through {ed}: dropped {len(drop)} "
                          f"nested as-of span(s) (crawl_event {crawl_event_id})")
                if skip_incoming:
                    continue

        date_key = (sd, ed)
        existing_starts = starts_by_date.get(date_key, set())

        # Dateless incoming loses to any timed existing row at this (sd, ed).
        if not new_st and any(s for s in existing_starts):
            continue

        # The full-day placeholder (12am–11:59pm) carries no attendance clock,
        # so it never demotes a blank row for the same dates -- unless this
        # source's publisher explicitly said all_day=false for that slot.
        if ('' in existing_starts
                and occurrence_provenance.is_full_day_placeholder(new_st, new_et)
                and (str(sd), str(ed) if ed and ed != sd else None) not in
                _source_explicit_false_dates(cursor, crawl_event_id, false_cache)):
            continue

        # A bare, meridiem-less clock face loses to its own am/pm twin.
        if any(twin in existing_starts for twin in _bare_clock_twins(new_st)):
            continue

        key = (sd, new_st, ed)
        if key in existing_by_key:
            existing_et = existing_by_key[key]
            if existing_et or not new_et:
                # Existing already has an end_time, or incoming has nothing to add.
                continue
            # Promote: existing rows for this key have empty end_time; fill them in.
            db.promote_event_occurrence_end_time(cursor, event_id, sd, new_st, ed, new_et)
            existing_by_key[key] = new_et
            continue

        # New (sd, st, ed) key. Demote any dateless existing row at this date if
        # incoming has a start_time.
        if new_st and ('' in existing_starts):
            if ed is None:
                cursor.execute(
                    "DELETE FROM event_occurrences WHERE event_id = %s "
                    "AND start_date = %s AND (start_time IS NULL OR start_time = '') "
                    "AND end_date IS NULL",
                    (event_id, sd),
                )
            else:
                cursor.execute(
                    "DELETE FROM event_occurrences WHERE event_id = %s "
                    "AND start_date = %s AND (start_time IS NULL OR start_time = '') "
                    "AND end_date = %s",
                    (event_id, sd, ed),
                )
            existing_by_key.pop((sd, '', ed), None)
            existing_starts.discard('')

        # Symmetric case: a qualified time arriving over an already-stored bare
        # twin. Drop the bare row so the pair collapses whichever order they land.
        for bare in _qualified_clock_bare_forms(new_st):
            if bare not in existing_starts:
                continue
            if ed is None:
                cursor.execute(
                    "DELETE FROM event_occurrences WHERE event_id = %s "
                    "AND start_date = %s AND start_time = %s AND end_date IS NULL",
                    (event_id, sd, bare),
                )
            else:
                cursor.execute(
                    "DELETE FROM event_occurrences WHERE event_id = %s "
                    "AND start_date = %s AND start_time = %s AND end_date = %s",
                    (event_id, sd, bare, ed),
                )
            existing_by_key.pop((sd, bare, ed), None)
            existing_starts.discard(bare)

        db.insert_event_occurrences(cursor, event_id, [(sd, new_st, ed, new_et, next_sort)])
        next_sort += 1
        existing_by_key[key] = new_et
        existing_starts.add(new_st)
        starts_by_date[date_key] = existing_starts

    if crawl_event_id is not None and any(
            occurrence_provenance.is_full_day_placeholder(st, et)
            for (_sd, st, _ed), et in existing_by_key.items()) and _retire_full_day_placeholders(
            cursor, event_id, crawl_event_id):
        cursor.execute(
            "SELECT start_date, start_time, end_date, end_time FROM event_occurrences "
            "WHERE event_id = %s", (event_id,))
        return [tuple(r) for r in cursor.fetchall()]
    return [(sd, st, ed, et) for (sd, st, ed), et in existing_by_key.items()]


def _unknown_venue_is_reviewed(cursor, event_id, name, website_id):
    """True when somebody decided that this event's venue stays unknown: a
    NULL-venue override for its title, a reviewed umbrella that spans venues, or
    a reviewed source identity recorded without one."""
    cursor.execute("SELECT event_name FROM event_venue_overrides "
                   "WHERE enabled = 1 AND location_id IS NULL AND website_id = %s", (website_id,))
    if venue_overrides.name_key(name) in {
            venue_overrides.name_key(row[0]) for row in cursor.fetchall()}:
        return True
    cursor.execute("SELECT source_identities FROM event_merge_redirects WHERE survivor_id = %s",
                   (event_id,))
    if any(scope.get('policy') == reviewed_event_identity.UNMAPPED_POLICY
           for (scopes,) in cursor.fetchall() for scope in json.loads(scopes)):
        return True
    cursor.execute("SELECT identity FROM event_source_identities WHERE event_id = %s", (event_id,))
    return any(json.loads(identity).get('location_id') is None
               for (identity,) in cursor.fetchall())


def _inherit_from_duplicate(cursor, keep_id, remove_id, edit_logger=None):
    """Give the kept row what only its newer duplicate knows, as if the matcher
    had merged the duplicate's listing into it: a venue where it has none, the
    duplicate's links, and a first real description or emoji.

    The kept row is the older one, often made before the venue resolved, so
    dropping these kept an event off the map however many crawls placed it
    (audit 2026-12-23, DATA-1). Call after the duplicate's sources have moved
    and before its dates do: a reviewed link exclusion holds only while the
    event is unchanged. Returns the kept row's venue.
    """
    cursor.execute("SELECT id, name, website_id, location_id, location_name, sublocation, "
                   "description, emoji, event_type FROM events WHERE id IN (%s, %s)",
                   (keep_id, remove_id))
    columns = [d[0] for d in cursor.description]
    rows = {row[0]: dict(zip(columns, row)) for row in cursor.fetchall()}
    keep, twin = rows[keep_id], rows[remove_id]

    cursor.execute("SELECT url FROM event_urls WHERE event_id = %s ORDER BY sort_order, id",
                   (remove_id,))
    links = [url for (url,) in cursor.fetchall()
             if canonical_url_identity.canonical_url_allowed(cursor, keep_id, url)]
    listing_urls = source_url_listing_set(cursor, {}, keep['website_id'])
    for url in links:
        # The duplicate's first link is the newest word on the event's page.
        def _keeps_primary(incumbent, url=url):
            if url != links[0]:
                return True
            rank = _primary_link_rank(cursor, keep_id, incumbent)[0]
            return rank > 0 and rank >= _primary_link_rank(cursor, keep_id, url)[0]
        _store_event_url(cursor, keep_id, url, listing_urls, keeps_primary=_keeps_primary)

    changes = {}
    if (keep['location_id'] is None and twin['location_id'] is not None
            and not _unknown_venue_is_reviewed(cursor, keep_id, keep['name'], keep['website_id'])):
        changes['location_id'] = twin['location_id']
    if (is_placeholder_location_label(keep['location_name'])
            and not is_placeholder_location_label(twin['location_name'])
            and changes.get('location_id', keep['location_id']) == twin['location_id']):
        changes['location_name'] = twin['location_name']
        if twin['sublocation']:
            changes['sublocation'] = twin['sublocation']
    if (twin['description'] or NO_DESCRIPTION) != NO_DESCRIPTION and (
            keep['description'] or NO_DESCRIPTION) == NO_DESCRIPTION:
        # Its emoji and Format were chosen from the title alone.
        changes['description'] = twin['description']
        changes['event_type'] = None
        if twin['emoji']:
            changes['emoji'] = twin['emoji']
    elif twin['emoji'] and keep['emoji'] in (None, '', '📅'):
        changes['emoji'] = twin['emoji']
    changes = {field: value for field, value in changes.items() if value != keep[field]}
    if changes:
        cursor.execute(
            f"UPDATE events SET {', '.join(f'{field} = %s' for field in changes)} WHERE id = %s",
            (*changes.values(), keep_id))
        if edit_logger:
            edit_logger.log_updates('events', keep_id, keep, changes)
        print(f"  Post-merge dedup: {keep_id} takes {', '.join(changes)} from its newer copy {remove_id}")

    cursor.execute("UPDATE IGNORE event_source_identities SET event_id = %s WHERE event_id = %s",
                   (keep_id, remove_id))
    return changes.get('location_id', keep['location_id'])


def _deduplicate_same_name_events(cursor, connection, current_date, edit_logger=None,
                                  *, website_ids=None):
    """Find and merge exact-name duplicate events within the same website.

    Catches duplicates that slip through the main matching logic when AI extraction
    assigns inconsistent location info between crawls. Two events are treated as
    duplicates only when they share at least one (start_date, start_time) tuple —
    otherwise same-name events from a single website are legitimately distinct
    (e.g. SummerStage's Met Opera Summer Recital touring 5 different parks; a
    festival re-running the same program at multiple venues; weekly recurring
    library programs). Without the shared-occurrence gate, this safety net
    aggressively conflates those into a single row at the wrong venue.

    Keeps the oldest event (lowest id) and merges newer duplicates into it. An
    active duplicate also hands over what the kept row lacks (see
    _inherit_from_duplicate); an archived one is stale and lends nothing.

    ARCHIVED events with future occurrences also join their group, but only as
    absorb candidates — never keepers. When a site re-lists an event after its
    row was archived and the fresh extraction maps to a different location row
    (venue-mapping drift: a corrected alt-name, duplicate location rows, sibling
    venues), the main matcher's cross-location guard correctly refuses the merge
    and a new active row is created — leaving a stale archived twin that churns
    every subsequent run. Folding the archived twin into the active row also
    moves its event_sources, so the next crawl merges into the survivor instead
    of resurrecting the stale copy.

    A nonempty website_ids list restricts cleanup to those websites, matching
    merge_crawl_events' input scope. Unfiltered runs retain global cleanup.

    Returns the number of duplicate events removed.
    """
    # Fetch candidate (name, website, date, time) tuples and group in Python so
    # we can apply `normalize_time_for_dedup` to start_time. Doing this in SQL
    # would require a hairy REGEXP_REPLACE; doing it in Python keeps the rule
    # alongside the helper so future format-drift can be patched in one place.
    # Active-but-suppressed events stay excluded (a human hid them; the dedupe
    # workflow owns those), but archived rows are included regardless of
    # suppression so stale twins of re-listed events get absorbed.
    candidate_query = """
        SELECT LOWER(TRIM(e.name)) AS norm_name, e.website_id, e.id,
               eo.start_date, eo.start_time, e.location_id,
               e.archived, e.suppressed, e.location_name
        FROM events e
        JOIN event_occurrences eo ON eo.event_id = e.id
        WHERE eo.start_date >= %s
          AND (e.archived = 1 OR e.suppressed = 0)
    """
    candidate_params = [current_date]
    if website_ids:
        placeholders = ','.join(['%s'] * len(website_ids))
        candidate_query += f" AND e.website_id IN ({placeholders})"
        candidate_params.extend(website_ids)
    cursor.execute(candidate_query, candidate_params)

    groups = {}
    event_location = {}  # event_id -> location_id (for the cross-location guard)
    event_archived = {}
    event_suppressed = {}
    event_loc_name = {}  # event_id -> normalized extracted location_name
    for (norm_name, website_id, event_id, start_date, start_time, location_id,
         archived, suppressed, location_name) in cursor.fetchall():
        key = (norm_name, website_id, start_date, normalize_time_for_dedup(start_time))
        groups.setdefault(key, set()).add(event_id)
        event_location[event_id] = location_id
        event_archived[event_id] = bool(archived)
        event_suppressed[event_id] = bool(suppressed)
        event_loc_name[event_id] = normalize_name_for_dedup(location_name) if location_name else ''

    dup_groups = [(key, sorted(ids)) for key, ids in groups.items() if len(ids) > 1]

    if not dup_groups:
        return 0

    # URL identity for the archived-twin absorption below: a stale twin that
    # shares the keeper's event URL is the same event however its venue string
    # happened to resolve. Same guards as the URL-identity tier — the website's
    # own listing URLs and URLs carrying many distinct event names are excluded,
    # because those are shared by every event on the site and would fuse a
    # multi-branch program's twins. See _match_by_url_identity.
    dup_ids = sorted({eid for _key, ids in dup_groups for eid in ids})
    event_url_keys = {}
    url_key_names = {}
    listing_url_keys = set()
    cursor.execute("SELECT website_id, url FROM website_urls")
    for site_id, site_url in cursor.fetchall():
        key = normalize_url_for_identity(site_url)
        if key:
            listing_url_keys.add((site_id, key))
    placeholders = ','.join(['%s'] * len(dup_ids))
    cursor.execute(f"""
        SELECT eu.event_id, eu.url, e.website_id, e.name
        FROM event_urls eu
        JOIN events e ON e.id = eu.event_id
        WHERE eu.event_id IN ({placeholders})
    """, tuple(dup_ids))
    for event_id, event_url, site_id, event_name in cursor.fetchall():
        key = normalize_url_for_identity(event_url)
        if not key or site_id is None:
            continue
        index_key = (site_id, key)
        if index_key in listing_url_keys:
            continue
        event_url_keys.setdefault(event_id, set()).add(index_key)
        url_key_names.setdefault(index_key, set()).add(
            normalize_name_for_dedup(event_name or '')
        )
    shared_url_keys = {
        k for k, names in url_key_names.items()
        if len(names) <= URL_IDENTITY_MAX_DISTINCT_NAMES
    }
    cursor.execute("SELECT id, lat, lng FROM locations")
    location_coords = {row[0]: (row[1], row[2]) for row in cursor.fetchall()}

    # An event has multiple occurrences, so the same event id can appear in
    # several (name, website, date, time) groups. When duplicate rows of the
    # same name span different dates (e.g. a gallery artwork re-extracted across
    # crawls, each row covering an overlapping run of days), one event can be the
    # keeper (lowest id) in one group but a removed duplicate in another. If the
    # group where it's removed is processed first, its row is gone before the
    # group where it's the keeper runs — and `UPDATE event_sources SET event_id`
    # would then point at a deleted id, violating the FK. Resolve every id through
    # `merged_into` to its surviving keeper so merges chain transitively and the
    # keeper always exists, regardless of dict iteration order.
    merged_into = {}

    # Decisions are edges between event identities. Repoint those edges when
    # an allowed merge changes an identity, both here and in the DB: checking
    # only the original pair IDs loses the decision across chains or runs.
    cursor.execute("SELECT event_id_a, event_id_b FROM dedupe_dismissed_pairs")
    dismissed_neighbors = {}
    for a, b in cursor.fetchall():
        dismissed_neighbors.setdefault(a, set()).add(b)
        dismissed_neighbors.setdefault(b, set()).add(a)

    def _pair_is_dismissed(a, b):
        return b in dismissed_neighbors.get(a, ())

    def resolve(event_id):
        while event_id in merged_into:
            event_id = merged_into[event_id]
        return event_id

    def _merge_pair_into(keep_id, remove_id):
        """Fold an allowed duplicate into its keeper; return whether it merged."""
        if _pair_is_dismissed(keep_id, remove_id):
            return False

        neighbors = dismissed_neighbors.get(remove_id, set()).copy()
        if neighbors:
            # Keep the original decision for provenance, and preserve its
            # reason/time on the surviving pair. An existing keeper decision
            # takes precedence over inherited metadata (INSERT IGNORE).
            cursor.execute("""
                INSERT IGNORE INTO dedupe_dismissed_pairs
                    (event_id_a, event_id_b, reason, dismissed_at)
                SELECT LEAST(%s, IF(event_id_a = %s, event_id_b, event_id_a)),
                       GREATEST(%s, IF(event_id_a = %s, event_id_b, event_id_a)),
                       reason, dismissed_at
                FROM dedupe_dismissed_pairs
                WHERE (event_id_a = %s OR event_id_b = %s)
                  AND event_id_a <> %s AND event_id_b <> %s
            """, (keep_id, remove_id, keep_id, remove_id,
                  remove_id, remove_id, keep_id, keep_id))

        # Preserve previously reviewed redirect targets before deleting a twin.
        cursor.execute("""UPDATE event_merge_redirects SET survivor_id=%s,
            survivor_name=(SELECT name FROM events WHERE id=%s)
            WHERE survivor_id=%s AND duplicate_id<>%s""",
            (keep_id, keep_id, remove_id, keep_id))

        # Transfer event_sources that don't already exist on the keeper
        cursor.execute("""
            UPDATE event_sources SET event_id = %s
            WHERE event_id = %s
              AND crawl_event_id NOT IN (
                  SELECT crawl_event_id FROM (
                      SELECT crawl_event_id FROM event_sources WHERE event_id = %s
                  ) t
              )
        """, (keep_id, remove_id, keep_id))

        # Remove leftover sources
        cursor.execute("DELETE FROM event_sources WHERE event_id = %s", (remove_id,))

        if not event_archived.get(remove_id):
            event_location[keep_id] = _inherit_from_duplicate(
                cursor, keep_id, remove_id, edit_logger)

        # Merge any unique occurrences into the keeper.
        #
        # `INSERT IGNORE` looks like it deduplicates, but event_occurrences has
        # NO unique index (only PRIMARY, idx_event, idx_start_date,
        # idx_date_range), so there is nothing for IGNORE to ignore and this
        # copied the keeper's OWN rows back onto it on every absorption. A
        # recurring same-name dedup therefore grew byte-identical rows that
        # differ only in sort_order — 442 redundant rows across 86 live events
        # by 2026-08-31, and 4,716 rows collapsed by an earlier cleanup that
        # blamed NULL-vs-'' times and so never found this.
        #
        # NULL and '' times are logically the same absent time but differ under
        # `=`, so both sides are COALESCEd; end_date uses the NULL-safe `<=>`.
        # The GROUP BY collapses duplicates already present on the source.
        cursor.execute("""
            INSERT INTO event_occurrences
                (event_id, start_date, start_time, end_date, end_time, sort_order)
            SELECT %s, src.start_date, src.start_time, src.end_date, src.end_time,
                   MIN(src.sort_order)
            FROM event_occurrences src
            WHERE src.event_id = %s
              AND NOT EXISTS (
                  SELECT 1 FROM (
                      SELECT start_date, start_time, end_date, end_time
                      FROM event_occurrences WHERE event_id = %s
                  ) dst
                  WHERE dst.start_date = src.start_date
                    AND COALESCE(dst.start_time, '') = COALESCE(src.start_time, '')
                    AND dst.end_date <=> src.end_date
                    AND COALESCE(dst.end_time, '') = COALESCE(src.end_time, '')
              )
            GROUP BY src.start_date, src.start_time, src.end_date, src.end_time
        """, (keep_id, remove_id, keep_id))

        # Clean up the duplicate
        cursor.execute("DELETE FROM event_occurrences WHERE event_id = %s", (remove_id,))
        # The copy above can put a twin's stale 12am–11:59pm row beside the
        # keeper's blank one; resolve it with the combined source history.
        _retire_full_day_placeholders(cursor, keep_id)
        cursor.execute("DELETE FROM event_urls WHERE event_id = %s", (remove_id,))
        cursor.execute("DELETE FROM event_tags WHERE event_id = %s", (remove_id,))

        # The keeper inherits the twin's crawl history, so judged tag blocks
        # must carry over or re-crawl votes could re-apply a removed tag.
        cursor.execute("""
            INSERT IGNORE INTO event_tag_blocks (event_id, tag_id, reason)
            SELECT %s, tag_id, reason FROM event_tag_blocks WHERE event_id = %s
        """, (keep_id, remove_id))
        # A copied block must also strip the tag the keeper already holds (BL24).
        db.enforce_event_tag_blocks(cursor, keep_id)

        if edit_logger:
            cursor.execute("SELECT * FROM events WHERE id = %s", (remove_id,))
            record = cursor.fetchone()
            if record:
                col_names = [d[0] for d in cursor.description]
                edit_logger.log_delete('events', remove_id, {
                    **dict(zip(col_names, record)), 'merged_into': keep_id})

        from event_icon_assignments import merge_assignments
        merge_assignments(cursor, keep_id, remove_id)
        cursor.execute("DELETE FROM events WHERE id = %s", (remove_id,))
        merged_into[remove_id] = keep_id
        for neighbor in neighbors:
            dismissed_neighbors.setdefault(keep_id, set()).add(neighbor)
            dismissed_neighbors[neighbor].discard(remove_id)
            dismissed_neighbors[neighbor].add(keep_id)
        dismissed_neighbors.pop(remove_id, None)
        return True

    # BL103 (2026-11-24): a SUPPRESSED archived twin is absorbed only when it
    # is a plain copy of the keeper's title. Absorption moves every source of
    # the hidden row onto the visible keeper and then deletes the row (its
    # redirect and reviewed source identities cascade away), so a hidden row
    # that held other listings, a merge redirect to another survivor or a
    # reviewed source identity would un-hide those listings on the wrong row:
    # The Stand's hidden 110105 "The Stand Presents" held 21 named lineups and
    # was folded into the visible TBA row 308989 on 2026-11-20 15:11, so every
    # lineup showed twice. Such rows are left alone (they stay hidden).
    hidden_twin_blockers = {}
    hidden_stale = sorted(eid for eid in dup_ids
                          if event_archived.get(eid) and event_suppressed.get(eid))
    if hidden_stale:
        placeholders = ','.join(['%s'] * len(hidden_stale))
        cursor.execute(f"SELECT id, name FROM events WHERE id IN ({placeholders})",
                       tuple(hidden_stale))
        own_name = {eid: normalize_name_for_dedup(n or '') for eid, n in cursor.fetchall()}
        cursor.execute(f"""
            SELECT es.event_id, ce.name FROM event_sources es
            JOIN crawl_events ce ON ce.id = es.crawl_event_id
            WHERE es.event_id IN ({placeholders})""", tuple(hidden_stale))
        for eid, ce_name in cursor.fetchall():
            if normalize_name_for_dedup(ce_name or '') != own_name.get(eid):
                hidden_twin_blockers.setdefault(eid, 'sources titled otherwise')
        cursor.execute(f"SELECT duplicate_id, survivor_id FROM event_merge_redirects "
                       f"WHERE duplicate_id IN ({placeholders})", tuple(hidden_stale))
        redirect_survivor = dict(cursor.fetchall())
        cursor.execute(f"SELECT DISTINCT event_id FROM event_source_identities "
                       f"WHERE event_id IN ({placeholders})", tuple(hidden_stale))
        for (eid,) in cursor.fetchall():
            hidden_twin_blockers.setdefault(eid, 'reviewed source identity')
    else:
        redirect_survivor = {}

    def _hidden_twin_blocked(keep_id, dead_id):
        reason = hidden_twin_blockers.get(dead_id)
        survivor = redirect_survivor.get(dead_id)
        if reason is None and survivor is not None and resolve(survivor) != keep_id:
            reason = f'merge redirect to {survivor}'
        if reason and (keep_id, dead_id) not in hidden_twin_logged:
            hidden_twin_logged.add((keep_id, dead_id))
            print(f"  HIDDEN-TWIN-KEPT e{dead_id} not folded into {keep_id}: {reason}")
        return reason is not None

    hidden_twin_logged = set()

    removed = 0
    for _key, ids in dup_groups:
        live = []
        for i in ids:
            r = resolve(i)
            if r not in live:
                live.append(r)
        if len(live) < 2:
            continue
        live.sort()
        active = [eid for eid in live if not event_archived.get(eid)]
        stale = [eid for eid in live if event_archived.get(eid)]
        if not active:
            continue  # nothing live to absorb into; leave archived twins alone

        # Cross-location guard: same-name/time events at DIFFERENT known
        # location_ids are distinct venues (a recurring program — Open Play,
        # Zumba, Story Time — running the same hour at multiple library/park
        # branches), not duplicates. Cluster the live events so each only merges
        # with location-compatible peers; a NULL location_id is a wildcard that
        # joins the first located cluster (the inconsistent-extraction case this
        # dedup exists to catch). Mirrors find_best_match()'s
        # `require_location_id_match` guard.
        clusters = []  # each: [keep_id (lowest), cluster_loc, [member_ids...]]
        for eid in active:  # active is id-ordered, so each cluster's first member is its keeper
            loc = event_location.get(eid)
            for cl in clusters:
                if ((cl[1] is None or loc is None or cl[1] == loc)
                        and not any(_pair_is_dismissed(eid, member) for member in cl[2])):
                    cl[2].append(eid)
                    if cl[1] is None and loc is not None:
                        cl[1] = loc  # pin the cluster to the first known location
                    break
            else:
                clusters.append([eid, loc, [eid]])

        for keep_id, _cluster_loc, members in clusters:
            for remove_id in members[1:]:
                if _merge_pair_into(keep_id, remove_id):
                    removed += 1

        # Absorb stale archived twins into a location-compatible active keeper.
        # Location compatibility is looser here than for active-active merges:
        # same location_id, NULL on either side, the same extracted
        # location_name (the drift case — an identical venue string mapped to
        # different location rows across crawls), or a shared event URL at a
        # nearby venue (the same drift seen from the source's side, which is the
        # only signal that survives when BOTH the location row and the extracted
        # venue string changed). Twins whose extracted venue strings genuinely
        # differ AND that sit at unrelated venues (multi-branch programs sharing
        # a time slot) stay untouched.
        for dead_id in stale:
            dead_loc = event_location.get(dead_id)
            dead_loc_name = event_loc_name.get(dead_id, '')
            dead_urls = event_url_keys.get(dead_id, set())
            for cl in clusters:
                keep_id = cl[0]
                if _pair_is_dismissed(keep_id, dead_id):
                    continue
                loc_compatible = cl[1] is None or dead_loc is None or cl[1] == dead_loc
                name_compatible = bool(dead_loc_name) and dead_loc_name == event_loc_name.get(keep_id, '')
                url_compatible = (
                    bool(dead_urls & event_url_keys.get(keep_id, set()) & shared_url_keys)
                    and _locations_within(dead_loc, cl[1], location_coords)
                )
                if not (loc_compatible or name_compatible or url_compatible):
                    continue
                if event_suppressed.get(dead_id) and _hidden_twin_blocked(keep_id, dead_id):
                    break
                # Deliberately no suppression propagation: suppressed=1 on an
                # archived twin almost always means "hidden as a duplicate copy"
                # (find_duplicate_events --suppress), not "this event is
                # uninteresting" — copying it would hide the live keeper.
                if _merge_pair_into(keep_id, dead_id):
                    removed += 1
                    break

    connection.commit()
    return removed


# Maximum keyword tags to keep per event after majority vote
MAX_KEYWORD_TAGS = 6


# Instance records (2026-11-18). One crawl of a site can hold several records
# of one event: the series itself and a single instance of it with its own
# page and title (Regal's "(Open Cap/Eng Sub)" showtimes beside the film's
# run, "Chelsea Symphony: Holiday Concert" beside the season, an opening-night
# or sensory-friendly performance, an exhibition's reception, a themed week of
# a weekly party). Every source used to be one equal vote, and an instance is
# re-crawled as often as its series, so its tags reached the whole event (Open
# Captions on a film's run). A record speaks for an instance, not the series,
# when in its own capture it (a) lists a strict minority of the days the
# capture gives the event, beside a record listing at least half of them, and
# (b) its title adds a word to that series record's title. Such a record does
# not vote on the event's tags. (b) matters: a same-titled or shorter-titled
# minority record is the series seen through one date's page ("CB 16 Public
# Meeting", "Toddlers Tango" beside "Toddlers Tango (16-36 months)"), and its
# tags are usually the richer, true ones.
_INSTANCE_SPAN_DAY_CAP = 366
_INSTANCE_TITLE_FILLER = frozenset(
    'a an and at by feat for ft from in of on the to w with'.split())


def _occurrence_days(occurrences):
    days = set()
    for start, end in occurrences:
        if start is None:
            continue
        last = min(end or start, start + timedelta(days=_INSTANCE_SPAN_DAY_CAP - 1))
        day = start
        while day <= last:
            days.add(day)
            day += timedelta(days=1)
    return days


def _instance_title_words(name):
    return {w for w in re.findall(r'[a-z0-9]+', (name or '').casefold())
            if w not in _INSTANCE_TITLE_FILLER}


def _title_adds_words(name, series_name):
    """`name` carries a word `series_name` lacks (a typo of one is not a word)."""
    series = _instance_title_words(series_name)
    return any(word not in series
               and not any(len(word) >= 4 and len(known) >= 4
                           and difflib.SequenceMatcher(None, word, known).ratio() >= 0.8
                           for known in series)
               for word in _instance_title_words(name))


def instance_records(records):
    """Ids of the instance records among (crawl_event_id, crawl_result_id, name, occurrences).

    `occurrences` are (start_date, end_date) pairs; a span counts every day it
    covers, so a one-night reception is a minority beside its exhibition's run.
    A capture whose records each list a small share (one page per session, no
    series record) has no instances: all of them vote, as before.
    """
    captures = {}
    for crawl_event_id, crawl_result_id, name, occurrences in records:
        captures.setdefault(crawl_result_id, {})[crawl_event_id] = (
            name, _occurrence_days(occurrences))
    instances = set()
    for capture in captures.values():
        if len(capture) < 2:
            continue
        total = len(set().union(*(days for _, days in capture.values())))
        series = [name for name, days in capture.values() if days and 2 * len(days) >= total]
        if not series:
            continue
        instances.update(
            record for record, (name, days) in capture.items()
            if days and 2 * len(days) < total
            and all(_title_adds_words(name, series_name) for series_name in series))
    return instances


def instance_source_ids(cursor, event_id, current_source=None):
    """Instance records among an event's linked sources (see instance_records).

    `current_source` is the (crawl_event_id, crawl_result_id, name) being
    merged, which is not in event_sources yet. One indexed query for most
    events; occurrences are read only for captures holding two or more of the
    event's records.
    """
    cursor.execute(
        "SELECT ce.id, ce.crawl_result_id, ce.name FROM event_sources es "
        "JOIN crawl_events ce ON ce.id = es.crawl_event_id WHERE es.event_id = %s",
        (event_id,))
    sources = {row[0]: (row[1], row[2]) for row in cursor.fetchall()}
    if current_source:
        sources[current_source[0]] = (current_source[1], current_source[2])
    per_capture = {}
    for capture, _ in sources.values():
        per_capture[capture] = per_capture.get(capture, 0) + 1
    ids = sorted(record for record, (capture, _) in sources.items() if per_capture[capture] > 1)
    if not ids:
        return set()
    cursor.execute(
        "SELECT crawl_event_id, start_date, end_date FROM crawl_event_occurrences "
        "WHERE crawl_event_id IN (%s)" % ','.join(['%s'] * len(ids)), ids)
    occurrences = {record: [] for record in ids}
    for crawl_event_id, start, end in cursor.fetchall():
        occurrences[crawl_event_id].append((start, end))
    return instance_records((record, *sources[record], occurrences[record]) for record in ids)


def compute_voted_tags(cursor, event_id, current_crawl_tags, curated_tag_set,
                       ancestor_map, root_tags, current_described=None,
                       exclude_sources=()):
    """Compute tags for an event using majority vote across crawl history.

    Tags that appear consistently across multiple crawl runs are kept;
    one-off keywords are dropped. Curated hierarchy tags (type='tag') present
    in the current source are exempt from voting, so historical omissions do
    not erase a newly supplied category such as Virtual. Historical-only tags
    still need consensus; an old outlier must not gain a permanent exemption.
    Explicit reviewed blocks remain enforced by db.upsert_event_tags.

    Args:
        cursor: Database cursor
        event_id: The event ID to compute tags for
        current_crawl_tags: Tags from the current (not yet linked) crawl event
        curated_tag_set: Set of tag names with type='tag'
        ancestor_map: Dict mapping normalized_tag -> set of ancestor tag names
        root_tags: Set of normalized root tag names
        current_described: whether the current crawl event carries a real
            description. When given and the event has any described source
            (this one or a linked one), only described sources vote: tags
            from title-only records are guesses, and repeated guesses must
            not outvote the source that says what the event is. Parkside
            Lounge's "SomethingTogether" was tagged Music/Concert by every
            title-only listing crawl; its flyer says poetry reading + book
            launch (2026-10-09). When no source is described, every tag was
            read off a title and the current (newest) crawl's tags are
            authoritative: crawls before the 2026-10-09 prompt fix guessed a
            genre from the venue, and those stale guesses must not outvote a
            newer [] / ["Other"] (E282893 "Drive in Saturdays" kept Concert).
            None keeps every source voting.
        exclude_sources: crawl_event ids that do not vote: the event's
            instance records (instance_source_ids), which speak for one
            instance of it, not for the series.

    Returns:
        List of tag names that passed the vote
    """
    def _norm(t):
        return db.normalize_tag_key(t)

    excluded_ids = sorted(exclude_sources or ())
    excluded = (" AND es.crawl_event_id NOT IN (%s)" % ','.join(['%s'] * len(excluded_ids))
                if excluded_ids else "")

    evidence_only = False
    if current_described is not None:
        cursor.execute(f"""
            SELECT EXISTS(SELECT 1 FROM event_sources es
                          JOIN crawl_events ce ON ce.id = es.crawl_event_id
                          WHERE es.event_id = %s AND ce.description IS NOT NULL
                            AND ce.description NOT IN ('', %s){excluded})
        """, (event_id, NO_DESCRIPTION, *excluded_ids))
        evidence_only = bool(current_described or cursor.fetchone()[0])
    if current_described is not None and not evidence_only:
        # Title-only everywhere: the newest crawl's tags stand alone, still
        # expanded with ancestors and the Other fallback below.
        tag_counts = {tag: 1 for tag in dict.fromkeys(current_crawl_tags) if tag}
        threshold = 1
        total_crawls, held = 1, set()  # no hysteresis: the newest crawl stands alone
    else:
        described = (" AND ce.description IS NOT NULL AND ce.description NOT IN ('', %s)"
                     if evidence_only else "") + excluded
        params = ((event_id, NO_DESCRIPTION) if evidence_only else (event_id,)) + tuple(excluded_ids)
        current_votes = not evidence_only or bool(current_described)

        # Count how many crawl runs produced each tag (from already-linked crawl events)
        cursor.execute(f"""
            SELECT cet.tag, COUNT(DISTINCT es.crawl_event_id) as crawl_count
            FROM event_sources es
            JOIN crawl_event_tags cet ON cet.crawl_event_id = es.crawl_event_id
            JOIN crawl_events ce ON ce.id = es.crawl_event_id
            WHERE es.event_id = %s{described}
            GROUP BY cet.tag
        """, params)
        tag_counts = {row[0]: row[1] for row in cursor.fetchall()}

        # Count existing crawl runs for this event
        cursor.execute(
            "SELECT COUNT(DISTINCT es.crawl_event_id) FROM event_sources es "
            "JOIN crawl_events ce ON ce.id = es.crawl_event_id "
            f"WHERE es.event_id = %s{described}",
            params
        )
        existing_crawl_count = cursor.fetchone()[0]

        if not current_votes:
            # A title-only crawl adds nothing to described history.
            current_crawl_tags = []
            if existing_crawl_count <= 1:
                return list(tag_counts)

        # Include current crawl's tags (not yet in event_sources)
        for tag in dict.fromkeys(current_crawl_tags):
            if tag:
                tag_counts[tag] = tag_counts.get(tag, 0) + 1
        total_crawls = existing_crawl_count + (1 if current_votes else 0)

        # If only 1 crawl total, keep all tags (no history to vote on)
        if total_crawls <= 1:
            return list(current_crawl_tags)

        # Apply majority vote threshold
        threshold = max(2, ceil(total_crawls * 0.3))

        # Hysteresis (BL21, 2026-10-23): a tag the event already holds stays
        # while >= 15% of crawls still carry it; adding one still needs the
        # 30% vote. Without it a tag hovering at the threshold flipped on and
        # off merge to merge (replay over 8,000 events: curated tags flipping
        # >= 2x 5,390 -> 1,740) and every flip re-queued the icon review.
        cursor.execute(
            "SELECT t.name FROM event_tags et JOIN tags t ON t.id = et.tag_id "
            "WHERE et.event_id = %s", (event_id,))
        held = {row[0] for row in cursor.fetchall()}

    surviving = []
    current_curated = set(current_crawl_tags) & curated_tag_set
    for tag, count in tag_counts.items():
        if tag_vote_survives(tag, count, threshold, total_crawls, current_curated, held):
            surviving.append((tag, count))

    # Separate curated vs keyword tags
    curated_survivors = [(t, c) for t, c in surviving if t in curated_tag_set]
    keyword_survivors = [(t, c) for t, c in surviving if t not in curated_tag_set]

    # Cap keyword tags, keeping highest-frequency first
    keyword_survivors.sort(key=lambda x: (-x[1], x[0]))
    keyword_tags = [t for t, _ in keyword_survivors[:MAX_KEYWORD_TAGS]]

    # Start with all surviving tags (curated + capped keywords)
    seen = set()
    final_tags = [t for t, _ in curated_survivors]
    for tag in final_tags:
        seen.add(_norm(tag))
    for tag in keyword_tags:
        if _norm(tag) not in seen:
            final_tags.append(tag)
            seen.add(_norm(tag))

    # Also derive ancestor (curated) tags from surviving tags
    # This catches curated parents that weren't in crawl_event_tags directly
    # (e.g., "Science" as ancestor of "Civic Tech")
    for tag in list(final_tags):
        key = _norm(tag)
        for ancestor in ancestor_map.get(key, set()):
            anc_key = _norm(ancestor)
            if anc_key not in seen:
                final_tags.append(ancestor)
                seen.add(anc_key)

    # Fallback: add "Other" if no root-level tag was assigned
    has_root = any(
        _norm(t) in root_tags for t in final_tags
    )
    if not has_root and 'other' not in seen:
        final_tags.append('Other')

    return final_tags


def drop_eligibility_only_family(cursor, event_id, tags, ancestor_map):
    """Apply process_tags' eligibility-only Family guard to an event's merged tags.

    process_tags only sees one source's hashtags. After the 2026-10-21 prompt
    fix new crawls say AllAges where older ones said Family, and the vote
    joins the new AllAges to the Family the pre-guard history still carries
    (Family-only-via-eligibility 23 -> 75 by 10-28, 42 of them never paired
    in one source). Family is dropped when it stands only beside an
    eligibility tag, no linked website has a Family tag, and neither the event
    nor any linked source names kids or families as the audience.
    """
    names = set(tags)
    if not tf.eligibility_only_family(names):
        return tags
    intent = [t for t in tags
              if tf.FAMILY_TAG in ancestor_map.get(db.normalize_tag_key(t), ())]
    cursor.execute("""
        SELECT EXISTS(SELECT 1 FROM website_tags wt
                      WHERE wt.tag = %s
                        AND (wt.website_id = (SELECT website_id FROM events WHERE id = %s)
                             OR wt.website_id IN (
                                 SELECT cr.website_id FROM event_sources es
                                 JOIN crawl_events ce ON ce.id = es.crawl_event_id
                                 JOIN crawl_results cr ON cr.id = ce.crawl_result_id
                                 WHERE es.event_id = %s)))
    """, (tf.FAMILY_TAG, event_id, event_id))
    if cursor.fetchone()[0]:
        return tags
    cursor.execute("""
        SELECT name, description FROM events WHERE id = %s
        UNION ALL
        SELECT ce.name, ce.description FROM event_sources es
        JOIN crawl_events ce ON ce.id = es.crawl_event_id WHERE es.event_id = %s
    """, (event_id, event_id))
    text = ' '.join(f'{name or ""} {description or ""}' for name, description in cursor.fetchall())
    if not tf.eligibility_only_family(names, intent, text):
        return tags
    return [t for t in tags if t != tf.FAMILY_TAG]


class MergeIndex:
    """The events a merge can match a listing to, kept current as it writes.

    Holds every event with an occurrence in the matching window, plus those the
    merge creates or gives dates. The schedule views (`dates`, `ranges`, `slots`)
    cover current and future occurrences; the page views are keyed by
    normalize_url_for_identity. Change them through the methods only: a later
    listing that does not see what an earlier one stored forks the event (audit
    2026-12-23, DATA-3 and DATA-4).
    """

    def __init__(self, cursor, current_date, future_limit_date):
        self._cursor = cursor
        self._current_date, self._future_limit_date = current_date, future_limit_date
        self.in_window = set()  # events loaded: an occurrence in the matching window
        self.suppressed = set()  # hidden rows among them, see _visible_url_twin
        self.names = {}
        self.website_ids = {}
        self._location_ids = {}  # read on demand
        self._website_event_names = {}  # website id -> (entries counted, {normalized names})
        # Candidate entries: venue, coordinates, normalized venue label, website.
        self.by_location_id, self.by_coords = {}, {}
        self.by_location_name, self.by_website = {}, {}
        self.dates = {}  # event id -> {'YYYY-MM-DD'}
        self.ranges = {}  # event id -> [(start, end)]
        self.slots = {}  # event id -> {('YYYY-MM-DD', start time)}
        # The URL-identity index (see _match_by_url_identity): (website id, page)
        # -> entries, the names behind each such page (the listing-page tell),
        # page -> entries of every owner (_match_by_publisher_held_url), and
        # event id -> its own pages (_sibling_listing_veto).
        self.by_url, self.by_url_any = {}, {}
        self._url_names, self.url_name_counts, self.url_count_free_counts = {}, {}, {}
        self.url_keys = {}
        self._gains = {}  # (crawl_result id, event id) -> (dates, ranges) its listings added
        self._calendar_sites = set()  # see load_calendar_links

    def load(self, recent_cutoff):
        """Read every event with an occurrence on or after `recent_cutoff`."""
        cursor = self._cursor
        cursor.execute("""
            SELECT DISTINCT e.id, e.name, e.location_id, l.lat, l.lng, e.location_name,
                   e.website_id, e.suppressed
            FROM events e
            JOIN event_occurrences eo ON e.id = eo.event_id
            LEFT JOIN locations l ON e.location_id = l.id
            WHERE eo.start_date >= %s
               OR (eo.end_date IS NOT NULL AND eo.end_date >= %s)
        """, (recent_cutoff, recent_cutoff))
        for event_id, name, location_id, lat, lng, location_name, website_id, suppressed in cursor.fetchall():
            self.in_window.add(event_id)
            if suppressed:
                self.suppressed.add(event_id)
            self._add_candidate(event_id, name, location_id, lat, lng, location_name, website_id,
                                suppressed=bool(suppressed))
        print(f"  Loaded {len(self.in_window)} existing events with future occurrences")
        for event_id in self.in_window:
            self.dates[event_id], self.ranges[event_id], self.slots[event_id] = set(), [], set()
        if not self.in_window:
            return
        placeholders = ','.join(['%s'] * len(self.in_window))
        cursor.execute(f"""
            SELECT event_id, start_date, start_time, end_date FROM event_occurrences
            WHERE event_id IN ({placeholders})
              AND (start_date >= %s AND start_date <= %s
                   OR (end_date IS NOT NULL AND end_date >= %s))
        """, (*self.in_window, self._current_date, self._future_limit_date, self._current_date))
        for event_id, start_date, start_time, end_date in cursor.fetchall():
            if start_date:
                self.dates[event_id].add(str(start_date))
                self.slots[event_id].add((str(start_date), start_time or ''))
            if start_date and end_date:
                self.ranges[event_id].append((start_date, end_date))
        cursor.execute(f"""
            SELECT eu.event_id, eu.url, e.name, e.website_id, e.location_id, e.suppressed
            FROM event_urls eu
            JOIN events e ON e.id = eu.event_id
            WHERE eu.event_id IN ({placeholders})
        """, tuple(self.in_window))
        for event_id, url, name, website_id, location_id, suppressed in cursor.fetchall():
            url_key = normalize_url_for_identity(url)
            if website_id is None or not name or not url_key:
                continue
            self._url_names.setdefault((website_id, url_key), set()).add(normalize_name_for_dedup(name))
            self.url_keys.setdefault(event_id, set()).add(url_key)
            if self.slots.get(event_id):
                self._add_page_entry(event_id, url_key, name, website_id, location_id, bool(suppressed))
        self.url_name_counts = {k: len(v) for k, v in self._url_names.items()}
        self.url_count_free_counts = url_count_free_name_counts(self._url_names)

    def _add_candidate(self, event_id, name, location_id, lat, lng, location_name, website_id,
                       suppressed=False):
        """Register an event under its venue, coordinates, venue label and website.
        `suppressed` lets the matcher prefer a visible twin over a hidden one."""
        self.names[event_id] = name
        self.website_ids[event_id] = website_id
        event_entry = {'id': event_id, 'name': name, 'website_id': website_id,
                       'suppressed': suppressed}

        # location_id is the primary matching method.
        if location_id is not None:
            self.by_location_id.setdefault(location_id, []).append(event_entry)

        # Coordinates, for legacy compatibility.
        if lat is not None and lng is not None:
            self.by_coords.setdefault(_coord_key(lat, lng), []).append(event_entry)

        # Normalized location_name (fallback matching). Carry location_id so the
        # fallback can reject candidates whose location_id conflicts with the
        # crawl_event's (AMC theaters all share the brand "AMC Theatres" as a
        # location_name but are distinct venues with distinct location_ids).
        if location_name:
            loc_key = normalize_name_for_dedup(location_name)
            if loc_key and len(loc_key) >= 3:
                self.by_location_name.setdefault(loc_key, []).append(
                    {**event_entry, 'location_id': location_id})

        # website_id (last-resort fallback for location mismatches). Carry
        # location_name so the fallback can avoid merging events at clearly
        # different specific venues.
        if website_id is not None:
            self.by_website.setdefault(website_id, []).append(
                {**event_entry, 'location_name': location_name})

    def _add_page_entry(self, event_id, url_key, name, website_id, location_id, suppressed):
        entry = {
            'id': event_id,
            'name': name,
            'location_id': location_id,
            'slots': self.slots[event_id],
            'suppressed': suppressed,
            'website_id': website_id,
        }
        self.by_url.setdefault((website_id, url_key), []).append(entry)
        self.by_url_any.setdefault(url_key, []).append(entry)

    def add_event(self, event_id, name, location_id, lat, lng, location_name, website_id,
                  occurrences, url):
        """Register an event this merge created, as it was stored, so a later
        listing of the batch joins it (a listing and its detail page arrive
        back to back)."""
        self._location_ids[event_id] = location_id
        self._set_schedule(event_id, occurrences)
        self._add_candidate(event_id, name, location_id, lat, lng, location_name, website_id)
        self.add_url(event_id, normalize_url_for_identity(url), location_id)

    def refresh_occurrences(self, event_id, rows, capture=None):
        """Take over the event's stored rows after the merge added or removed some.
        `capture` is the crawl_result whose listing added them; see schedule_for."""
        dates, ranges = self.dates.get(event_id, set()), self.ranges.get(event_id, [])
        self._set_schedule(event_id, [
            o for o in rows
            if (o[0] and self._current_date <= o[0] <= self._future_limit_date)
            or (o[2] and o[2] >= self._current_date)])
        if capture is not None:
            gained_dates, gained_ranges = self._gains.setdefault((capture, event_id), (set(), []))
            gained_dates |= self.dates[event_id] - dates
            gained_ranges += [r for r in self.ranges[event_id] if r not in ranges]

    def schedule_for(self, capture, event_id):
        """(dates, ranges) a listing of this capture may match the event on: all
        but what the capture's own earlier listings added.

        A page that lists a class for babies and one for toddlers, or a tour and
        its virtual twin, means two events, and the first one's date is no
        evidence that the second belongs to it.
        """
        gained_dates, gained_ranges = self._gains.get((capture, event_id), ((), ()))
        return (self.dates.get(event_id, set()).difference(gained_dates),
                [r for r in self.ranges.get(event_id, ()) if r not in gained_ranges])

    def _set_schedule(self, event_id, rows):
        self.dates[event_id] = {str(o[0]) for o in rows if o[0]}
        self.ranges[event_id] = [(o[0], o[2]) for o in rows if o[0] and o[2]]
        # Page entries reference this set: retain its identity.
        slots = self.slots.setdefault(event_id, set())
        slots.clear()
        slots.update((str(o[0]), o[1] or '') for o in rows if o[0])

    def add_url(self, event_id, url_key, location_id):
        """Let later listings match on a link the event has now. Its other links
        join too when its first live date only arrived in this merge."""
        website_id = self.website_ids.get(event_id)
        name = self.names.get(event_id)
        if website_id is None or not name:
            return
        held = self.url_keys.setdefault(event_id, set())
        if url_key and url_key not in held:
            held.add(url_key)
            index_key = (website_id, url_key)
            names_at_key = self._url_names.setdefault(index_key, set())
            names_at_key.add(normalize_name_for_dedup(name))
            self.url_name_counts[index_key] = len(names_at_key)
            self.url_count_free_counts[index_key] = len(
                {leading_count_name_key(n)[0] or n for n in names_at_key})
        if not self.slots.get(event_id):
            return
        for key in held:
            if not any(e['id'] == event_id for e in self.by_url.get((website_id, key), ())):
                self._add_page_entry(event_id, key, name, website_id, location_id,
                                     event_id in self.suppressed)

    def load_calendar_links(self, website_id):
        """Let the site's listings match on the Google Calendar entries its events
        were read from. Events do not store those links (visitor_link), but one
        still finds its event after the entry was renamed or moved."""
        if website_id in self._calendar_sites:
            return
        self._calendar_sites.add(website_id)
        self._cursor.execute("""
            SELECT es.event_id, ce.url, ce.raw_data
            FROM crawl_results cr
            JOIN crawl_events ce ON ce.crawl_result_id = cr.id
            JOIN event_sources es ON es.crawl_event_id = ce.id
            WHERE cr.website_id = %s AND ce.url LIKE '%%google.com/%%'
        """, (website_id,))
        for event_id, url, raw_data in self._cursor.fetchall():
            if event_id not in self.in_window or not is_google_calendar_url(url):
                continue
            for link in (url, *_raw_data_urls(raw_data)):
                if is_google_calendar_url(link):
                    self.add_url(event_id, normalize_url_for_identity(link), self.location_of(event_id))

    def release_url(self, event_id, url_key):
        """Forget a link the event no longer has."""
        self.url_keys.get(event_id, set()).discard(url_key)
        for index, key in ((self.by_url, (self.website_ids.get(event_id), url_key)),
                           (self.by_url_any, url_key)):
            if key in index:
                index[key] = [e for e in index[key] if e['id'] != event_id]

    def move_event(self, event_id, location_id, page=None):
        """The event has another venue now; `page` is the (website id, page) it
        moved by, whose entry follows."""
        self._location_ids[event_id] = location_id
        for entry in self.by_url.get(page, ()):
            if entry['id'] == event_id:
                entry['location_id'] = location_id

    def location_of(self, event_id):
        if event_id not in self._location_ids:
            self._cursor.execute("SELECT location_id FROM events WHERE id = %s", (event_id,))
            row = self._cursor.fetchone()
            self._location_ids[event_id] = row[0] if row else None
        return self._location_ids[event_id]

    def name_of(self, event_id):
        if event_id not in self.names:
            self._cursor.execute("SELECT name FROM events WHERE id = %s", (event_id,))
            row = self._cursor.fetchone()
            self.names[event_id] = row[0] if row else ''
        return self.names[event_id]

    def website_event_names(self, website_id):
        """Normalized names of the website's indexed events."""
        entries = self.by_website.get(website_id, ())
        cached = self._website_event_names.get(website_id)
        if cached is None or cached[0] != len(entries):
            cached = (len(entries), frozenset(
                normalize_name_for_dedup(e['name']) for e in entries if e.get('name')))
            self._website_event_names[website_id] = cached
        return cached[1]


def _merge_edit_logger(cursor, connection, context, **details):
    """Give merge edits and archival transitions one durable batch identity."""
    if EditLogger is None:
        return None
    return EditLogger(cursor, connection, source='crawl',
                      editor_info=json.dumps({**context, **details}, sort_keys=True))


def _clean_empty_capture(content):
    """True when a 0-event crawl's stored content is a real (empty) page.

    The crawler already fails unbeaten bot challenges, soft 404s and js_code
    FOMO-CRAWL-INCOMPLETE captures; this re-checks the stored body with the
    same detectors before an empty crawl is allowed to count as absence
    evidence, because a challenge stored as a successful 0-event crawl is the
    archival hazard this path must never reopen (memory:
    cf_challenge_stored_as_success). Fails closed: no content, or detectors
    that cannot be loaded, mean "not clean".
    """
    if not content or not content.strip():
        return False
    try:
        import crawler
    except Exception:
        return False
    try:
        return not (crawler._is_bot_challenge(content)
                    or crawler._is_soft_404(content)
                    or crawler._jscode_incomplete_reason(content))
    except Exception:
        return False


def _empty_latest_archival_websites(cursor, website_ids=None):
    """Websites to archive against because their latest crawl is a clean EMPTY one.

    See db.get_empty_latest_crawl_websites (selection) and _clean_empty_capture
    (content screen). `website_ids` is the merge's own scope (None = all).
    Returns {website_id: stored content of that empty crawl}; the content is
    passed to db.archive_outdated_events as `absence_content`.
    """
    found = {}
    for website_id, crawl_result_id, content in db.get_empty_latest_crawl_websites(
            cursor, website_ids):
        if _clean_empty_capture(content):
            found[website_id] = content
        else:
            print(f"  Empty latest crawl cr{crawl_result_id} (w{website_id}) not used as "
                  "absence evidence: challenge / soft-404 / incomplete content")
    return found


def _sweep_expired_occasions(cursor, connection, ancestor_map, root_tags, today,
                             config_seasons):
    """Drop occasion tags (Halloween) whose season the event's remaining dates
    have left, globally, once per merge: a series that wore a themed edition's
    tag may not be re-merged for weeks. A tag cleanup, so a failure never
    blocks the merge. See occasion_tags."""
    try:  # Same pass for medium variants of typed events (see medium_variants).
        medium = medium_variants.sweep(cursor, ancestor_map, root_tags)[0]
        if medium:
            connection.commit()
            print(f"  MEDIUM-VARIANT sweep re-resolved {len(medium)} event(s)")
    except mysql.connector.Error as e:
        connection.rollback()
        print(f"  ⚠️ Medium-variant sweep failed ({type(e).__name__}: {e}); continuing without it")
    try:
        changes = occasion_tags.sweep_expired(cursor, ancestor_map, root_tags, today,
                                              config_seasons=config_seasons)
        if changes:
            connection.commit()
    except mysql.connector.Error as e:
        connection.rollback()
        print(f"  ⚠️ Occasion-tag sweep failed ({type(e).__name__}: {e}); continuing without it")
        return
    if changes:
        print(f"  Removed out-of-season occasion tags from {len(changes)} event(s)")
        for event_id, name, removed, add_other in changes[:20]:
            print(f"    OCCASION-EXPIRED event {event_id} '{(name or '')[:60]}': "
                  f"-{', -'.join(removed)}" + (' +Other' if add_other else ''))
        if len(changes) > 20:
            print(f"    ... and {len(changes) - 20} more")
    _sweep_type_topics(cursor, connection)


def _sweep_type_topics(cursor, connection):
    """A typed Concert, Comedy Show ... that a sweep left without a topic takes the
    one its type names (db.sync_type_topics). A failure never blocks the merge."""
    try:
        result = db.sync_type_topics(cursor)
        filled, stale_other = result[0], result[1]
        if filled or stale_other:
            connection.commit()
            print(f"  TYPE-TOPIC {len(filled)} event(s) took their type's topic; "
                  f"'Other' dropped beside a topic on {len(stale_other)}")
    except mysql.connector.Error as e:
        connection.rollback()
        print(f"  ⚠️ Type-topic sweep failed ({type(e).__name__}: {e}); continuing without it")


def _unsuppressed_warnings(cursor, upcoming_events):
    """Drop `suppressed` events from an archival warning list.

    The "current/upcoming event(s) archived (may indicate crawl failure)"
    warning exists to surface visible events a crawl may have lost. A
    suppressed row (a dedupe loser redirected through event_merge_redirects, a
    hidden event) is not shown on the map either way, so listing it there is
    noise: run1125 flagged suppressed E289781 as a possible crawl failure. Only
    the warning is filtered; what gets archived is unchanged."""
    if not upcoming_events:
        return upcoming_events
    ids = [row[0] for row in upcoming_events]
    placeholders = ','.join(['%s'] * len(ids))
    cursor.execute(f"SELECT id FROM events WHERE id IN ({placeholders}) "
                   f"AND COALESCE(suppressed, 0) = 1", ids)
    hidden = {row[0] for row in cursor.fetchall()}
    return [row for row in upcoming_events if row[0] not in hidden]


def _run_archival_tail(cursor, connection, website_ids, audit_context, empty_contents=None):
    """Superseded-date pruning and archival for the websites this merge reached,
    then the global disabled-source and sourceless sweeps.

    `empty_contents` maps the websites reached through a clean empty latest
    crawl to that crawl's content (see _empty_latest_archival_websites)."""
    empty_contents = empty_contents or {}
    total_archived = 0
    total_upcoming_flagged = 0

    # Precompute the archival helper temp tables ONCE for the whole loop so
    # each per-website archive query is a ~1s indexed lookup rather than a
    # ~35s scan (this loop was the dominant cost of Step 6 — 47min on a full
    # run). See db.build_archival_temps for the correctness argument.
    db.build_archival_temps(cursor)
    try:
        # Dates only a superseded crawl of the same website ever listed
        # (a source switch, a retimed series). See db.prune_superseded_dates.
        pruned, pruned_rows = _retry_on_deadlock(
            db.prune_superseded_dates, cursor, connection, website_ids, temps_built=True,
            edit_logger=_merge_edit_logger(
                cursor, connection, audit_context,
                archival_reason='superseded_source_dates'))
        if pruned:
            print(f"  Removed {pruned} future date(s) no current crawl supports "
                  f"on {len({r[0] for r in pruned_rows})} event(s)")
        # Same-day slots the same website has since re-timed (a single listed
        # time replacing another). See db.prune_superseded_times.
        retimed, retimed_rows = _retry_on_deadlock(
            db.prune_superseded_times, cursor, connection, website_ids, temps_built=True,
            edit_logger=_merge_edit_logger(
                cursor, connection, audit_context,
                archival_reason='superseded_source_times'))
        if retimed:
            print(f"  Removed {retimed} superseded same-day time(s) "
                  f"on {len({r[0] for r in retimed_rows})} event(s)")
        for website_id in website_ids:
            archived_count, upcoming_events = _retry_on_deadlock(
                db.archive_outdated_events, cursor, connection, website_id, temps_built=True,
                edit_logger=_merge_edit_logger(
                    cursor, connection, audit_context,
                    archival_reason=('missing_from_empty_latest_crawl'
                                     if website_id in empty_contents
                                     else 'missing_from_latest_sources'),
                    trigger_website_id=website_id),
                absence_content=empty_contents.get(website_id))
            if archived_count > 0:
                # Get website name for logging
                cursor.execute("SELECT name FROM websites WHERE id = %s", (website_id,))
                result = cursor.fetchone()
                website_name = result[0] if result else f"ID {website_id}"
                print(f"  Archived {archived_count} outdated event(s) from {website_name}")
                total_archived += archived_count

                # Include ongoing spans as well as future-starting events.
                upcoming_events = _unsuppressed_warnings(cursor, upcoming_events)
                if upcoming_events:
                    print(f"    ⚠️  WARNING: {len(upcoming_events)} current/upcoming event(s) archived (may indicate crawl failure):")
                    for event_id, name, next_occ in upcoming_events:
                        print(f"        - Event {event_id}: {name} (occurrence starts: {next_occ})")
                    total_upcoming_flagged += len(upcoming_events)

        # Events whose every source website is now disabled are unreachable
        # from the per-website loop above (a disabled website is never
        # crawled, so no iteration ever runs for it). Sweep them once per
        # merge, globally: even automatic runs freeze website_ids to the
        # sites they crawled, excluding these disabled sources. The helper
        # checks all contributing sources and the future-event grace;
        # filtering by either crawl scope or events.website_id is unsafe.
        # See db.archive_dead_source_events.
        dead_archived, dead_upcoming = _retry_on_deadlock(
            db.archive_dead_source_events, cursor, connection, temps_built=True,
            edit_logger=_merge_edit_logger(
                cursor, connection, audit_context,
                archival_reason='all_sources_disabled'))
        if dead_archived > 0:
            print(f"  Archived {dead_archived} event(s) whose source websites are all disabled")
            total_archived += dead_archived
            dead_upcoming = _unsuppressed_warnings(cursor, dead_upcoming)
            if dead_upcoming:
                print(f"    ⚠️  WARNING: {len(dead_upcoming)} current/upcoming event(s) among them:")
                for event_id, name, next_occ in dead_upcoming:
                    print(f"        - Event {event_id}: {name} (occurrence starts: {next_occ})")
                total_upcoming_flagged += len(dead_upcoming)

        # Visible events with NO event_sources rows (a crawl_events purge
        # cascades them away) are unreachable from both passes above.
        # See db.archive_sourceless_events.
        sourceless_archived, sourceless_upcoming = _retry_on_deadlock(
            db.archive_sourceless_events, cursor, connection,
            website_ids=website_ids, temps_built=True,
            edit_logger=_merge_edit_logger(
                cursor, connection, audit_context,
                archival_reason='no_sources'))
        if sourceless_archived > 0:
            print(f"  Archived {sourceless_archived} event(s) that no crawl sources")
            total_archived += sourceless_archived
            if sourceless_upcoming:
                print(f"    ⚠️  WARNING: {len(sourceless_upcoming)} current/upcoming event(s) among them:")
                for event_id, name, next_occ in sourceless_upcoming:
                    print(f"        - Event {event_id}: {name} (occurrence starts: {next_occ})")
                total_upcoming_flagged += len(sourceless_upcoming)
    finally:
        db.drop_archival_temps(cursor)

    if total_archived > 0:
        print(f"  Total archived: {total_archived}")
    if total_upcoming_flagged > 0:
        print(f"  ⚠️  Total current/upcoming events archived: {total_upcoming_flagged} (review recommended)")

    # Season / series umbrellas whose dated programs now have their own rows
    # (BL23 R1). An editorial hide, so a failure here never blocks the merge.
    try:
        hide_covered_umbrellas(cursor, connection, website_ids,
                               edit_logger=_merge_edit_logger(
                                   cursor, connection, audit_context,
                                   suppression_reason='covered_umbrella'))
    except mysql.connector.Error as e:
        connection.rollback()
        print(f"  ⚠️ Umbrella hide step failed ({type(e).__name__}: {e}); continuing without it")


# ── BL23 R1: hide season / program umbrellas covered by dated rows ──
# User ruling 2026-10-23 (decisions.md#season-umbrellas-hidden-2026-10-23):
# when a team season or a program series has individually dated rows, the
# untimed season / series umbrella is hidden (suppressed=1, reviewed=1).
# Precision over recall: every test below must hold, and each hide is logged.
UMBRELLA_MIN_SPAN_DAYS = 7     # inclusive days; an untimed run this long is an envelope
UMBRELLA_EDGE_DAYS = 3         # children's dates must reach both ends of the remaining window
UMBRELLA_MIN_CHILDREN = 2
# Without edge coverage (the Kou shape: a fall-season card whose dated programs
# sit mid-season), this many future rows from the umbrella's own website carry
# its programs.
UMBRELLA_DECLARED_MIN_CHILDREN = 3
# An umbrella must DECLARE itself: a span alone also describes a show's run, a
# month-long library activity or a comedy club residency (the 2026-10-23
# replay without this test hid 43 such rows). "Season" needs a season word or
# a year before it, so "Spooky Season" and "Season's Greetings" do not count.
_SEASON_DECL_RE = re.compile(
    r"\b(?:fall|autumn|spring|summer|winter|holiday|\d{4}(?:[-–/]\d{2,4})?)"
    r"\s+season\b(?!['’]s)", re.I)
_SERIES_DECL_RE = re.compile(r"\bseries\b(?!['’]s)", re.I)
_TEAM_SEASON_RE = re.compile(
    r'^(.+) (?:Football|Basketball|Baseball|Hockey|Soccer|Softball|Lacrosse)$', re.I)
# Festival umbrellas always stay visible (user ruling 2026-10-23: a festival's
# marquee row is its entry point even when every show has its own row).
# No leading \b, so "NewFest" / "Oktoberfest" count as festivals too.
_FESTIVAL_NAME_RE = re.compile(r'fest(?:ival)?s?\b', re.I)
_UMBRELLA_LIST_RE = re.compile(r'\b(?:including|featuring)\b:?\s+([^.;\n]+)', re.I)
_UMBRELLA_LIST_FILLER = frozenset({'more', 'many more', 'much more', 'others', 'many others'})
# Series identity (2026-10-23 false positive: Film Forum "Rossellini 120", a
# declared series naming no titles, was "covered" by the venue's unrelated
# Lubitsch / McCarey screenings). When the description names no titles, every
# covering row must carry the umbrella's identity: the distinctive words of its
# name's head, with the venue, season words, years and anniversary numbers
# dropped ("Kou Records at Blank Forms—Fall 2026 season" -> "kou records";
# "Area Coded: American Regionalism in Film" -> "area coded").
_UMBRELLA_HEAD_SPLIT_RE = re.compile(r'\s*(?::|—|–|\s-\s|\|)\s*')
_UMBRELLA_IDENTITY_STOPWORDS = frozenset({
    'a', 'an', 'the', 'at', 'of', 'in', 'on', 'for', 'and', 'presents', 'present',
    'season', 'seasons', 'series', 'fall', 'autumn', 'spring', 'summer', 'winter',
    'holiday', 'annual', 'film', 'films'})


def _umbrella_aggregator_settings():
    """Extra aggregator website ids from the city config (optional).

    `merge.umbrella_aggregator_website_ids` adds to the websites whose
    source_type is 'aggregator'; a missing key or config means none."""
    try:
        import city_config
        cfg = city_config.get_config().get('merge') or {}
    except Exception:
        cfg = {}
    return {int(w) for w in (cfg.get('umbrella_aggregator_website_ids') or ())}


def _umbrella_listed_titles(description):
    """Titles an umbrella's description names after "including" / "featuring"."""
    titles = []
    for m in _UMBRELLA_LIST_RE.finditer(description or ''):
        items = [s.strip() for s in m.group(1).split(',')]
        if len(items) > 1 and re.search(r'\s+and\s+', items[-1]):
            items[-1:] = re.split(r'\s+and\s+', items[-1], maxsplit=1)
        for item in items:
            item = re.sub(r'^(?:and|&)\s+', '', item, flags=re.I).strip()
            norm = normalize_name_for_dedup(item)
            if norm and norm not in _UMBRELLA_LIST_FILLER:
                titles.append((item, norm))
    return titles


def _umbrella_title_matches(title_norm, names):
    """True when a normalized listed title and one of `names` contain each other."""
    padded = f' {title_norm} '
    for name in names:
        other = normalize_name_for_dedup(name or '')
        if len(min(other, title_norm, key=len)) < 4:
            continue
        if f' {other} ' in padded or padded in f' {other} ':
            return True
    return False


def _umbrella_identity(umbrella):
    """(kind, phrase) naming what a covering row must carry for this umbrella.

    'venue': the name is the venue plus season words ("New York City Center
    Fall Season"), so sharing the location is the identity; 'phrase': a
    normalized phrase (a team-season card uses the team's last word, "Knicks");
    'none': nothing distinctive is left ("Film Series"), so no row can carry it.
    """
    name = umbrella.get('name') or ''
    team = _TEAM_SEASON_RE.match(name)
    if team:
        words = normalize_name_for_dedup(team.group(1)).split()
        return ('phrase', words[-1]) if words else ('none', None)
    head = next((part for part in _UMBRELLA_HEAD_SPLIT_RE.split(name) if part.strip()), name)
    padded = f' {normalize_name_for_dedup(head)} '
    venue_named = False
    venues = {normalize_name_for_dedup(v) for v in umbrella.get('location_names') or () if v}
    for venue in sorted(venues, key=len, reverse=True):
        if venue and f' {venue} ' in padded:
            padded = padded.replace(f' {venue} ', ' ')
            venue_named = True
    words = [w for w in padded.split()
             if w not in _UMBRELLA_IDENTITY_STOPWORDS and not w.isdigit()]
    if words:
        return 'phrase', ' '.join(words)
    return ('venue', None) if venue_named else ('none', None)


def _url_path_slug(url):
    """Lower-case, accent-free URL path with every non-alphanumeric run as '-'."""
    path = unquote(urlsplit(url or '').path)
    ascii_path = ''.join(c for c in unicodedata.normalize('NFKD', path)
                         if not unicodedata.combining(c))
    return '-' + re.sub(r'[^a-z0-9]+', '-', ascii_path.lower()).strip('-') + '-'


def _carries_umbrella_identity(child, phrase):
    """True when a row's title, description, section or URL path names `phrase`."""
    text = ' '.join(str(child.get(k) or '') for k in ('name', 'description', 'section'))
    # Uncached: descriptions are long and would only churn the name cache.
    if f' {phrase} ' in f' {normalize_name_for_dedup.__wrapped__(text)} ':
        return True
    slug = '-' + phrase.replace(' ', '-') + '-'
    return any(slug in _url_path_slug(url) for url in child.get('urls') or ())


def _occ_end(occ):
    return occ[2] or occ[0]


def _declares_umbrella(text, team=False):
    """True when `text` calls itself a dated season or a series."""
    text = text or ''
    return bool(_SEASON_DECL_RE.search(text) or _SERIES_DECL_RE.search(text)
                or (team and _TEAM_SEASON_RE.match(text)))


def plan_umbrella_hide(umbrella, children, today, horizon, past_names=(),
                       aggregator=False):
    """Decide one candidate umbrella (BL23 R1). Pure; no database access.

    `umbrella`: dict with id, name, description, event_type, occurrences and
    optional location_names (the venue's names, for the identity test).
    `children`: visible rows at the umbrella's location from its own website
    (any website for an aggregator umbrella), each a dict with id, name,
    event_type, website_id, occurrences and optional description, section,
    urls; `aggregator` marks an aggregator's
    umbrella, whose covering rows may have any format. `past_names`: names of the same
    publisher's other rows at that location in any state, used only to
    accept a title the description names that has already screened.
    Occurrences are (start_date, start_time, end_date, end_time).

    Returns (action, detail): ('hide', [child ids]), ('keep', reason) when an
    umbrella is otherwise covered but a named title has no row or -- when it
    names no titles -- the covering rows do not carry its series identity, or
    (None, reason) when the row is not a covered umbrella.
    """
    occs = umbrella['occurrences']
    name = umbrella['name'] or ''
    if not occs or umbrella.get('event_type') == 'Exhibition':
        return None, 'not a candidate'
    if any(o[1] or o[3] for o in occs):
        return None, 'timed occurrence'
    # Only envelopes: a row that also carries its own single days (IFC "Optic
    # Nerve", one untimed date per screening day beside its Oct 28 – Nov 3
    # span) is a hybrid series row, left for per-row review by the ruling.
    if any(_occ_end(o) == o[0] for o in occs):
        return None, 'carries its own dated days'
    u_start = min(o[0] for o in occs)
    u_end = max(_occ_end(o) for o in occs)
    if u_end < today:
        return None, 'past'
    u_span = max((_occ_end(o) - o[0]).days + 1 for o in occs)
    if _declares_umbrella(name, team=True):
        pass
    elif u_span < UMBRELLA_MIN_SPAN_DAYS or not _declares_umbrella(umbrella.get('description')):
        return None, 'not a declared season / series envelope'
    if _FESTIVAL_NAME_RE.search(name):
        return None, 'festival (always kept visible)'

    # Covering rows: dated single days inside the window, a shorter run than the
    # umbrella's, and -- unless the umbrella is an aggregator's card (NYC Tourism
    # "City Center Fall Season" typed Festival over the venue's Theater Shows) --
    # the umbrella's own format, so a series of screenings is never "covered" by
    # the same venue's talks, classes or theater runs.
    covering = []
    for child in children:
        c_occs = child['occurrences']
        if not c_occs or child['id'] == umbrella['id']:
            continue
        if not aggregator and child.get('event_type') != umbrella.get('event_type'):
            continue
        c_span = max((_occ_end(o) - o[0]).days + 1 for o in c_occs)
        days = sorted({o[0] for o in c_occs
                       if _occ_end(o) == o[0] and u_start <= o[0] <= u_end})
        if days and c_span < u_span:
            covering.append((child, days))
    rem_start, rem_end = max(today, u_start), min(u_end, horizon)

    def uncovered(rows):
        """Why `rows` do not cover the umbrella's remaining window, or None."""
        if len(rows) < UMBRELLA_MIN_CHILDREN:
            return f'{len(rows)} dated child row(s)'
        remaining = sorted({d for _, days in rows for d in days if rem_start <= d <= rem_end})
        edge = timedelta(days=UMBRELLA_EDGE_DAYS)
        if remaining and remaining[0] <= rem_start + edge and remaining[-1] >= rem_end - edge:
            return None
        # A declared season / series whose programs sit mid-window (a fall
        # season Oct 16 – Dec 5 with programs Nov 10–14) is still covered when
        # enough of its own publisher's rows carry future programs.
        own_future = [c for c, days in rows
                      if c.get('website_id') == umbrella.get('website_id')
                      and any(rem_start <= d <= rem_end for d in days)]
        if len(own_future) < UMBRELLA_DECLARED_MIN_CHILDREN:
            return 'dated rows do not reach both ends of its window'
        return None

    reason = uncovered(covering)
    if reason:
        return None, reason

    listed = _umbrella_listed_titles(umbrella.get('description'))
    if listed:
        names = [c['name'] for c in children if c['id'] != umbrella['id']] + list(past_names)
        for title, norm in listed:
            if not _umbrella_title_matches(norm, names):
                return 'keep', f'missing {title}'
    else:
        # No titles named: only rows that carry the series' identity cover it
        # (a venue season is identified by the shared location itself).
        kind, phrase = _umbrella_identity(umbrella)
        if kind != 'venue':
            carrying = [(c, days) for c, days in covering
                        if phrase and _carries_umbrella_identity(c, phrase)]
            if uncovered(carrying):
                lacking = [c['id'] for c, _ in covering
                           if not any(c is k for k, _ in carrying)]
                shown = ', '.join(f'e{i}' for i in lacking[:6])
                more = f' (+{len(lacking) - 6} more)' if len(lacking) > 6 else ''
                label = f'"{phrase}"' if phrase else '(none derivable)'
                return 'keep', f'no series identity {label} in {shown}{more}'
            covering = carrying
    return 'hide', sorted(c['id'] for c, _ in covering)


def _umbrella_candidates(cursor, website_ids, aggregator_ids, today, extra_ids=()):
    """Visible, unreviewed, non-exhibition rows with a future untimed envelope.

    Scoped to `website_ids` (None = every website) plus aggregator rows, whose
    covering rows come from any publisher. `extra_ids` is a read-only replay
    hook: those rows are considered whatever their suppressed/reviewed state.
    """
    # Envelope-only rows: every occurrence untimed and multi-day, one in the
    # future. Two statements so each references event_occurrences once (a
    # TEMPORARY table cannot be reopened within one statement).
    query = """
        SELECT e.id, e.name, e.description, e.event_type, e.website_id, e.location_id
        FROM events e JOIN event_occurrences o ON o.event_id = e.id
        WHERE e.archived = 0 AND e.location_id IS NOT NULL
          AND COALESCE(e.event_type, '') <> 'Exhibition'
    """
    params = []
    visible = "(e.suppressed = 0 AND e.reviewed = 0)"
    if extra_ids:
        visible = f"({visible} OR e.id IN ({','.join(['%s'] * len(extra_ids))}))"
        params.extend(extra_ids)
    query += f" AND {visible}"
    if website_ids is not None:
        scope = sorted(set(website_ids) | set(aggregator_ids))
        if not scope:
            return []
        query += f" AND e.website_id IN ({','.join(['%s'] * len(scope))})"
        params.extend(scope)
    query += """
        GROUP BY e.id
        HAVING MAX(COALESCE(o.end_date, o.start_date)) >= %s
           AND MIN(COALESCE(o.end_date, o.start_date) > o.start_date) = 1
           AND MAX(COALESCE(o.start_time, '') <> '' OR COALESCE(o.end_time, '') <> '') = 0
    """
    params.append(today)
    cursor.execute(query, params)
    by_id = {eid: {'id': eid, 'name': name, 'description': desc, 'event_type': etype,
                   'website_id': wid, 'location_id': loc, 'occurrences': []}
             for eid, name, desc, etype, wid, loc in cursor.fetchall()}
    ids = sorted(by_id)
    for i in range(0, len(ids), 1000):
        chunk = ids[i:i + 1000]
        cursor.execute("SELECT event_id, start_date, start_time, end_date, end_time "
                       "FROM event_occurrences WHERE event_id IN ("
                       + ','.join(['%s'] * len(chunk)) + ")", chunk)
        for eid, *occ in cursor.fetchall():
            by_id[eid]['occurrences'].append(tuple(occ))
    loc_ids = sorted({u['location_id'] for u in by_id.values()})
    loc_names = {}
    for i in range(0, len(loc_ids), 1000):
        chunk = loc_ids[i:i + 1000]
        cursor.execute("SELECT id, name, short_name, very_short_name FROM locations "
                       "WHERE id IN (" + ','.join(['%s'] * len(chunk)) + ")", chunk)
        for lid, *names in cursor.fetchall():
            loc_names[lid] = [n for n in names if n]
    for u in by_id.values():
        u['location_names'] = loc_names.get(u['location_id'], [])
    return [by_id[k] for k in sorted(by_id)]


def _umbrella_children(cursor, umbrella, aggregator):
    """(visible covering-candidate rows, past names) for one umbrella."""
    query = """
        SELECT e.id, e.name, e.event_type, e.website_id, e.archived, e.suppressed,
               e.description, e.section,
               o.start_date, o.start_time, o.end_date, o.end_time
        FROM events e LEFT JOIN event_occurrences o ON o.event_id = e.id
        WHERE e.location_id = %s AND e.id <> %s
    """
    params = [umbrella['location_id'], umbrella['id']]
    if not aggregator:
        query += " AND e.website_id = %s"
        params.append(umbrella['website_id'])
    cursor.execute(query, params)
    children, past = {}, set()
    for eid, name, etype, wid, archived, suppressed, desc, section, *occ in cursor.fetchall():
        if archived or suppressed:
            if not suppressed:
                past.add(name)
            continue
        row = children.setdefault(eid, {'id': eid, 'name': name, 'event_type': etype,
                                        'website_id': wid, 'description': desc,
                                        'section': section, 'urls': [], 'occurrences': []})
        if occ[0] is not None:
            row['occurrences'].append(tuple(occ))
    ids = sorted(children)
    for i in range(0, len(ids), 1000):
        chunk = ids[i:i + 1000]
        cursor.execute("SELECT event_id, url FROM event_urls WHERE event_id IN ("
                       + ','.join(['%s'] * len(chunk)) + ")", chunk)
        for eid, url in cursor.fetchall():
            children[eid]['urls'].append(url)
    return [children[k] for k in ids], sorted(past)


def hide_covered_umbrellas(cursor, connection, website_ids, *, apply=True,
                           edit_logger=None, today=None, horizon=None, extra_ids=()):
    """BL23 R1 merge-tail step: hide season / series umbrellas that dated rows cover.

    Runs after archival under the merge tail's lock. Candidates and the
    coverage test are in plan_umbrella_hide. A hidden umbrella gets
    suppressed=1, reviewed=1 (the ruling's representation, and what makes the
    hide durable: the match ladder only reaches a suppressed row when no
    visible one qualifies). Logs `UMBRELLA-HIDDEN e<U> covered by e<C…>` and
    `UMBRELLA-KEEP-UNCOVERED e<U> missing <title>` for /run-pipeline triage.
    `apply=False` plans without writing. Returns [(event_id, action, detail)].
    """
    if today is None or horizon is None:
        today, horizon = get_active_date_window()
    extra_aggregators = _umbrella_aggregator_settings()
    cursor.execute("SELECT id FROM websites WHERE source_type = 'aggregator'")
    aggregator_ids = {row[0] for row in cursor.fetchall()} | extra_aggregators
    decisions = []
    for umbrella in _umbrella_candidates(cursor, website_ids, aggregator_ids, today, extra_ids):
        aggregator = umbrella['website_id'] in aggregator_ids
        if website_ids is not None and not aggregator \
                and umbrella['website_id'] not in website_ids:
            continue
        children, past = _umbrella_children(cursor, umbrella, aggregator)
        action, detail = plan_umbrella_hide(umbrella, children, today, horizon, past,
                                            aggregator=aggregator)
        if action is None:
            continue
        decisions.append((umbrella['id'], action, detail))
        if action == 'keep':
            print(f"  UMBRELLA-KEEP-UNCOVERED e{umbrella['id']} {detail}")
            continue
        print(f"  UMBRELLA-HIDDEN e{umbrella['id']} \"{umbrella['name']}\" covered by "
              + ', '.join(f'e{c}' for c in detail))
        if not apply:
            continue
        cursor.execute("UPDATE events SET suppressed = 1, reviewed = 1 WHERE id = %s "
                       "AND archived = 0 AND suppressed = 0 AND reviewed = 0",
                       (umbrella['id'],))
        if cursor.rowcount and edit_logger is not None:
            edit_logger.log_update('events', umbrella['id'], 'suppressed', 0, 1)
            edit_logger.log_update('events', umbrella['id'], 'reviewed', 0, 1)
    if apply and any(a == 'hide' for _, a, _ in decisions):
        connection.commit()
    return decisions


def _horizon_only_unmerged_results(cursor, future_limit_date, website_ids=None):
    """Unstamped processed crawl_results carrying a row dated past the horizon.

    The candidate query skips a crawl_event whose every date is beyond
    `future_limit_date`, so a result holding only such rows never reaches
    new_crawl_events. Before BL22 it did, and the merge stamped its merged_at;
    `liveness_probe._ws_latest` reads only merged crawls, so without this a
    site whose latest crawl lists only far-future dates loses its latest
    merged crawl. A result that also has in-window rows is in the candidate
    set anyway. Plan: `range` on crawl_event_occurrences.idx_start_date
    (~2k rows, 0.12 s unscoped, 2026-10-23).
    """
    query = """
        SELECT DISTINCT cr.id
        FROM crawl_results cr
        JOIN crawl_events ce ON ce.crawl_result_id = cr.id
        JOIN crawl_event_occurrences ceo ON ceo.crawl_event_id = ce.id
        WHERE cr.status = 'processed'
          AND cr.merged_at IS NULL
          AND ceo.start_date > %s
    """
    params = [future_limit_date]
    if website_ids:
        query += f" AND cr.website_id IN ({','.join(['%s'] * len(website_ids))})"
        params.extend(website_ids)
    cursor.execute(query, params)
    return sorted(row[0] for row in cursor.fetchall())


def _interrupted_archival_results(cursor, website_ids=None):
    """{crawl_result id: website id} of the latest crawls whose links a merge
    saved before it died, so archival never ran and `merged_at` is still NULL.

    Nothing of theirs is left unlinked, so the pending query cannot find them.
    A listing that is still unlinked though it had a date to come was held (an
    identity review, a failure): so is its site's archival, also once that date
    has passed and the pending query no longer returns it.
    A superseded crawl is left alone: archival judges a site by its latest one.
    """
    query = """
        SELECT cr.id, cr.website_id
        FROM crawl_results cr
        WHERE cr.status = 'processed'
          AND cr.merged_at IS NULL
          AND EXISTS (SELECT 1 FROM crawl_events ce
                      JOIN event_sources es ON es.crawl_event_id = ce.id
                      WHERE ce.crawl_result_id = cr.id)
          AND NOT EXISTS (SELECT 1 FROM crawl_events ce
                          LEFT JOIN event_sources es ON es.crawl_event_id = ce.id
                          JOIN crawl_event_occurrences ceo ON ceo.crawl_event_id = ce.id
                          WHERE ce.crawl_result_id = cr.id AND es.id IS NULL
                            AND COALESCE(ceo.end_date, ceo.start_date) > DATE(cr.processed_at))
          AND cr.id = (SELECT MAX(cr2.id) FROM crawl_results cr2
                       WHERE cr2.website_id = cr.website_id
                         AND cr2.status IN ('processed', 'extracted'))
    """
    if website_ids:
        query += f" AND cr.website_id IN ({','.join(['%s'] * len(website_ids))})"
    cursor.execute(query, tuple(website_ids or ()))
    return dict(cursor.fetchall())


def _stamp_merged_at(cursor, crawl_result_ids):
    """Set crawl_results.merged_at = NOW() for these ids, by primary key.

    The old `WHERE id IN (SELECT DISTINCT crawl_result_id FROM crawl_events
    WHERE id IN (...))` planned as a full PRIMARY index scan (~87k rows) with a
    DEPENDENT SUBQUERY whatever the list size (MariaDB 10.4 cannot semi-join a
    single-table UPDATE), and under REPEATABLE-READ it next-key-locked every
    row it read: the 10-18 s stamp BL22 observed. The id list plans as `range
    PRIMARY` and locks only these rows.
    """
    ids = sorted(set(crawl_result_ids))
    for i in range(0, len(ids), 1000):
        chunk = ids[i:i + 1000]
        cursor.execute(
            "UPDATE crawl_results SET merged_at = NOW() WHERE id IN ("
            + ','.join(['%s'] * len(chunk)) + ")", chunk)


# More listings than this failing in one merge is a defect in the code or the
# database, not in a listing: stop instead of skipping them all.
MAX_FAILED_LISTINGS = 5


class _ListingFailed(Exception):
    """One listing raised. Its own writes are rolled back and the ones before it
    are committed, but the in-memory indexes still describe the failed state."""

    def __init__(self, ce_row, new_events_count, merged_count):
        super().__init__(f'crawl_event {ce_row[0]}')
        self.ce_row = ce_row
        self.new_events_count = new_events_count
        self.merged_count = merged_count


def merge_crawl_events(cursor, connection, crawl_run_id=None, website_ids=None):
    """
    Merge new crawl_events into the final events table with deduplication.
    Archives outdated events that are no longer found in recent crawls.

    Deduplication logic:
    - Events are considered duplicates if they share the same lat/lng, similar name,
      and have an overlapping occurrence date.
    - For duplicates, we merge URLs and keep the shorter name / longer description.
    - Links to crawl_events are tracked in event_sources table.

    Archiving logic:
    - After merging, archives events from processed websites where ALL source websites
      have newer crawls that don't include the event.
    - Multi-source events are only archived when ALL sources stop listing them.

    A listing that raises is logged and left unlinked for the next merge, with
    its website's archival held; the pass then starts again from what is stored.

    Args:
        cursor: Database cursor
        connection: Database connection
        crawl_run_id: Optional crawl run ID for edit logging context
        website_ids: Optional list of website IDs to restrict to

    Returns:
        Tuple of (new_events_count, merged_count)
    """
    audit_context = {'merge_id': uuid.uuid4().hex}
    if crawl_run_id is not None:
        audit_context['crawl_run_id'] = crawl_run_id
    print(f"  Merge audit ID: {audit_context['merge_id']}")
    failed_listings = {}  # crawl_event id -> why it was skipped
    new_events = merged = 0
    while True:
        try:
            pass_new, pass_merged = _merge_pass(
                cursor, connection, audit_context, website_ids, failed_listings, new_events)
            break
        except _ListingFailed as failure:
            ce_id, name, *_ = failure.ce_row
            error = failure.__cause__
            failed_listings[ce_id] = f"{type(error).__name__}: {error}"
            new_events += failure.new_events_count
            merged += failure.merged_count
            print(f"  ⚠️ LISTING-FAILED crawl_event {ce_id} '{(name or '')[:80]}' "
                  f"(website {failure.ce_row[9]}): {failed_listings[ce_id]}")
            traceback.print_exception(error, file=sys.stdout)
    if failed_listings:
        print(f"  ⚠️ {len(failed_listings)} listing(s) could not be merged and stay pending; "
              f"archival is held for their websites: "
              + '; '.join(f"crawl_event {i} ({why})" for i, why in failed_listings.items()))
    return new_events + pass_new, merged + pass_merged


def _load_pending_listings(cursor, website_ids, current_date, future_limit_date):
    """The processed crawl_events no event is linked to yet, in merge order."""
    # Get crawl_events that haven't been linked to any final event yet.
    # Only fetch CEs that have at least one future occurrence — skips historical
    # backlog CEs with only past dates that can never match future events.
    #
    # BL22 (2026-11-05): the unlinked set is found first, on covering indexes
    # only (crawl_results.idx_status -> crawl_events.idx_crawl_result ->
    # event_sources.idx_crawl_event), and materialized (DISTINCT keeps the
    # derived table from being merged back). The date test below used to be
    # pushed down onto crawl_events AHEAD of the anti-join, so all ~1.55M
    # processed crawl_events were read in full and tested (ANALYZE: 5.4 s on
    # crawl_events + 1.9 s of NOT EXISTS probes) to keep ~52k unlinked rows.
    # Same rows in the same order; unscoped 21.1 s cold / 8.6 s warm -> 3.4 s.
    scope_sql = ''
    if website_ids:
        scope_sql = f" AND cr0.website_id IN ({','.join(['%s'] * len(website_ids))})"
    merge_query = f"""
        SELECT ce.id, ce.name, ce.short_name, ce.description, ce.emoji,
               ce.location_name, ce.sublocation, ce.location_id, ce.url,
               cr.website_id, l.lat, l.lng, ce.crawl_result_id
        FROM (
            SELECT DISTINCT ce0.id
            FROM crawl_results cr0
            JOIN crawl_events ce0 ON ce0.crawl_result_id = cr0.id
            LEFT JOIN event_sources es ON es.crawl_event_id = ce0.id
            WHERE cr0.status = 'processed' AND es.id IS NULL{scope_sql}
        ) unlinked
        STRAIGHT_JOIN crawl_events ce ON ce.id = unlinked.id
        STRAIGHT_JOIN crawl_results cr ON ce.crawl_result_id = cr.id
        LEFT JOIN locations l ON ce.location_id = l.id
        WHERE cr.status = 'processed'
          AND (
              EXISTS (
                  SELECT 1 FROM crawl_event_occurrences ceo
                  WHERE ceo.crawl_event_id = ce.id
                    AND (ceo.start_date >= %s OR (ceo.end_date IS NOT NULL AND ceo.end_date >= %s))
                    -- Same horizon as the loop's valid-occurrence filter: a row
                    -- dated only past FUTURE_WINDOW_DAYS is always skipped there,
                    -- so fetching it only forced the full event-index load on
                    -- every merge (w336's four 2027-05-01 rows, BL22). It stays
                    -- unlinked and qualifies once its dates enter the window.
                    AND ceo.start_date <= %s
              )
              OR (
                  -- Dateless listing: an "Ongoing" exhibition whose detail page
                  -- is dateless too ends up with NO occurrence rows at all. It
                  -- can still say "this show is still listed" by linking to its
                  -- existing event (see _match_dateless_crawl_event), which is
                  -- what stops archival from burying long-running shows.
                  --
                  -- Tightly bounded on purpose: only from the website's most
                  -- recent crawl and only recently. ~27k such crawl_events sit
                  -- in the historical backlog, and replaying those would link
                  -- long-superseded listings and resurrect finished runs.
                  NOT EXISTS (
                      SELECT 1 FROM crawl_event_occurrences ceo2
                      WHERE ceo2.crawl_event_id = ce.id
                  )
                  AND cr.processed_at >= %s
                  AND cr.id = (
                      SELECT MAX(cr2.id) FROM crawl_results cr2
                      WHERE cr2.website_id = cr.website_id
                        AND cr2.status IN ('processed', 'extracted')
                  )
              )
          )
        -- The order the old single join produced: by crawl_result when
        -- unscoped (idx_status), by website first when scoped (idx_website).
        ORDER BY {'cr.website_id, ' if website_ids else ''}ce.crawl_result_id, ce.id
    """
    dateless_cutoff = datetime.now() - timedelta(days=DATELESS_MERGE_WINDOW_DAYS)
    merge_params = list(website_ids or []) + [
        current_date, current_date, future_limit_date, dateless_cutoff]
    cursor.execute(merge_query, merge_params)
    return cursor.fetchall()


class PendingCaptures:
    """The crawls whose listings are pending: what each capture listed, and the
    events its listings are on (`claims`, which grows as the merge links more)."""

    def __init__(self, cursor, new_crawl_events):
        self._cursor = cursor
        self.rosters = {}  # crawl_result_id -> _CaptureRoster, read by _sibling_listing_veto
        self.listings = {}  # crawl_result_id -> [(ce_id, name, norm_name, url_key)]
        self.claims = {}  # (crawl_result_id, event_id) -> [(ce_id, name, url_key)]
        self.listing_venues = {}  # ce_id -> location_id (BL94 reservation venue)
        # crawl_result_id -> {url_key: {location_id}}, for the BL72 venue-move
        # tier: a URL one capture lists at two venues is a shared program page,
        # never a record that moved.
        self.url_venues = {}
        self.occurrences, self.tags, self.raw_data = {}, {}, {}  # by pending ce_id
        self._sibling_slots = {}
        result_ids = tuple({row[12] for row in new_crawl_events if row[12] is not None})
        if result_ids:
            self._load_rosters(result_ids)
            self._load_listings(result_ids)
        for row in new_crawl_events:
            if row[12] is not None and row[7] is not None and row[8]:
                self.url_venues.setdefault(row[12], {}).setdefault(
                    normalize_url_for_identity(row[8]), set()).add(row[7])
        ce_ids = [row[0] for row in new_crawl_events]
        for i in range(0, len(ce_ids), 1000):
            self._load_details(tuple(ce_ids[i:i + 1000]))

    def _load_rosters(self, result_ids):
        placeholders = ','.join(['%s'] * len(result_ids))
        self._cursor.execute(
            f"SELECT crawl_result_id, id, name FROM crawl_events "
            f"WHERE crawl_result_id IN ({placeholders})", result_ids)
        for result_id, sibling_id, sibling_name in self._cursor.fetchall():
            if sibling_name:
                self.rosters.setdefault(result_id, _CaptureRoster()).append((sibling_id, sibling_name))
        self._cursor.execute(f'''SELECT DISTINCT ce.crawl_result_id,ce.id,ce.name,ce.url
            FROM crawl_events ce JOIN crawl_event_tags cet ON cet.crawl_event_id=ce.id
            WHERE ce.crawl_result_id IN ({placeholders}) AND cet.tag='Film' ''', result_ids)
        for result_id, sibling_id, sibling_name, sibling_url in self._cursor.fetchall():
            if sibling_name and sibling_url:
                self.rosters.setdefault(result_id, _CaptureRoster()).films[sibling_id] = (
                    normalize_name_for_dedup(sibling_name), normalize_url_for_identity(sibling_url))

    def _load_listings(self, result_ids):
        """The same-capture partition (see _same_capture_conflict)."""
        placeholders = ','.join(['%s'] * len(result_ids))
        self._cursor.execute(
            f"SELECT ce.crawl_result_id, ce.id, ce.name, ce.url, es.event_id, ce.location_id "
            f"FROM crawl_events ce LEFT JOIN event_sources es ON es.crawl_event_id = ce.id "
            f"WHERE ce.crawl_result_id IN ({placeholders})", result_ids)
        seen_listings = set()
        for row in self._cursor.fetchall():
            result_id, sibling_id, sibling_name, sibling_url, linked_event = row[:5]
            sibling_location = row[5] if len(row) > 5 else None
            if not sibling_name:
                continue
            if sibling_location is not None:
                self.listing_venues[sibling_id] = sibling_location
            key = normalize_url_for_identity(sibling_url)
            if sibling_id not in seen_listings:
                seen_listings.add(sibling_id)
                self.listings.setdefault(result_id, []).append(
                    (sibling_id, sibling_name, normalize_name_for_dedup(sibling_name), key))
            if linked_event is not None:
                self.claims.setdefault((result_id, linked_event), []).append(
                    (sibling_id, sibling_name, key))

    def _load_details(self, ce_ids):
        placeholders = ','.join(['%s'] * len(ce_ids))
        self._cursor.execute(f"""
            SELECT crawl_event_id, start_date, start_time, end_date, end_time, sort_order
            FROM crawl_event_occurrences
            WHERE crawl_event_id IN ({placeholders})
            ORDER BY crawl_event_id, start_date, sort_order
        """, ce_ids)
        for row in self._cursor.fetchall():
            self.occurrences.setdefault(row[0], []).append(row[1:])
        self._cursor.execute(
            f"SELECT crawl_event_id, tag FROM crawl_event_tags "
            f"WHERE crawl_event_id IN ({placeholders}) ORDER BY crawl_event_id, id", ce_ids)
        for ce_id, tag in self._cursor.fetchall():
            self.tags.setdefault(ce_id, []).append(tag)
        self._cursor.execute(f'SELECT id, raw_data FROM crawl_events WHERE id IN ({placeholders})', ce_ids)
        self.raw_data.update(self._cursor.fetchall())

    def sibling_slots(self, sibling_id):
        """Slots of a capture's listing, for series_member_veto (an
        already-linked one is read once)."""
        if sibling_id not in self._sibling_slots:
            rows = self.occurrences.get(sibling_id)
            if rows is None:
                self._cursor.execute("SELECT start_date, start_time FROM crawl_event_occurrences "
                                     "WHERE crawl_event_id = %s", (sibling_id,))
                rows = self._cursor.fetchall()
            self._sibling_slots[sibling_id] = {(str(r[0]), r[1] or '') for r in rows if r[0]}
        return self._sibling_slots[sibling_id]


def _report_merge(cursor, stats, index, listing_url_keys, dead_keeper_landings,
                  weekday_split_report, single_occasion_report):
    """Print the merge's totals and what each guard and hand-off did."""
    print(f"  Added {stats['new_events']} new events, merged {stats['merged']} duplicates")
    if stats['redirect_routes']:
        print(f"  Redirected duplicates: {stats['redirect_routes']} source(s) routed to their survivor")
    if stats['redirect_title_routes']:
        print(f"  Reviewed-title redirect fallback: {stats['redirect_title_routes']} source(s) joined the "
              "survivor of a merged-away duplicate with their exact title (REDIRECT-TITLE-FALLBACK)")
    try:
        dead_keepers = report_dead_keepers(cursor, dead_keeper_landings,
                                           listing_url_keys, index.url_name_counts)
    except mysql.connector.Error as e:
        dead_keepers = []
        print(f"  ⚠️ Dead-keeper check failed ({type(e).__name__}: {e}); continuing")
    if dead_keepers:
        print(f"  Dead-keeper tripwire: {len(dead_keepers)} hidden row(s) without a redirect "
              "took sources an archived visible row shares (review: un-suppress or redirect)")
    if stats['series_member_skips']:
        print(f"  Series-subtitle veto: {stats['series_member_skips']} candidate(s) skipped "
              "(titled series member vs the series / another member, BL88)")
    if stats['weak_match_skips']:
        print(f"  Weak-name veto: {stats['weak_match_skips']} candidate(s) skipped (the names share "
              "only the venue's or a holiday's words, or name another audience, part of day or "
              "volunteer shift, and no start or page is shared)")
    if stats['grouped_slot_skips'] or stats['grouped_slot_releases']:
        print(f"  Grouped-slot veto: {stats['grouped_slot_skips']} candidate(s) skipped, "
              f"{stats['grouped_slot_releases']} titled slot(s) released from their group row (BL96)")
    if stats['redirect_program_skips']:
        print(f"  Redirect program veto: {stats['redirect_program_skips']} source(s) named another "
              "program than the redirect survivor (BL88)")
    if stats['redirect_loser_releases']:
        print(f"  Redirected duplicates released: {stats['redirect_loser_releases']} source(s) the "
              "same-capture veto kept off a survivor lacking their slots no longer stay on "
              "the hidden duplicate (REDIRECT-LOSER-RELEASED)")
    if stats['title_holder_routes'] or weekday_split_report:
        print(f"  Title-holder handoff: {stats['title_holder_routes']} source(s) moved off hidden rows "
              f"to the visible row(s) holding their title; {len(weekday_split_report)} "
              "WEEKDAY-SPLIT / TITLE-HOLDER source(s) left on the hidden row for review (BL88)")
    if stats['dismissed_home_skips'] or stats['dismissed_home_handoffs']:
        print(f"  Dismissed-pair veto: {stats['dismissed_home_skips']} candidate(s) skipped, "
              f"{stats['dismissed_home_handoffs']} source(s) handed to their listing's home")
    if stats['stale_labels_followed']:
        print(f"  Stale location labels: {stats['stale_labels_followed']} label(s) a source wrote at "
              "another venue now follow the pin (LOCNAME-FOLLOWS-PIN, BL72 (b))")
    if stats['permalink_holder_keeps']:
        print(f"  Dismissed-pair veto: {stats['permalink_holder_keeps']} source(s) kept on the event "
              "holding their page instead of a dormant same-name home (BL75)")
    if stats['dismissed_session_routes']:
        print(f"  Dismissed-pair session routing: {stats['dismissed_session_routes']} fused source "
              "session group(s) sent to the partner owning their permalink (BL52)")
    if stats['same_capture_skips']:
        print(f"  Same-capture veto: {stats['same_capture_skips']} candidate(s) skipped "
              "(a sibling listing of the same capture holds them)")
    if stats['publisher_page_matches']:
        print(f"  Publisher-page matches: {stats['publisher_page_matches']} source(s) joined another "
              f"website's row that already holds their page under the same title")
    if stats['area_page_matches']:
        print(f"  Area-page matches: {stats['area_page_matches']} source(s) joined their row across a "
              f"big park's grain (BL122)")
    if stats['url_relaxed_matches']:
        print(f"  URL identity (relaxed): {stats['url_relaxed_matches']} source(s) matched by URL "
              "despite an organizer-fallback venue, a missing time or a retitle")
    if stats['url_venue_moves']:
        print(f"  URL venue move: {stats['url_venue_moves']} event(s) followed their publisher's "
              "record id to another of its linked venues (BL72)")
    if single_occasion_report['events']:
        print(f"  Single-occasion guard: dropped "
              f"{single_occasion_report['spans_dropped']} parent span(s), "
              f"{single_occasion_report['dates_dropped']} off-occasion date(s), "
              f"collapsed {single_occasion_report['spans_collapsed']} span-only "
              f"occasion(s) across {len(single_occasion_report['events'])} event(s)")


def _archive_and_stamp(cursor, connection, audit_context, merge_scope, new_crawl_events,
                       horizon_result_ids, interrupted_results,
                       identity_review_websites, identity_review_results):
    """Archive what the merged sites stopped listing, then stamp `merged_at`.

    Only websites whose LATEST crawl result had crawl_events in this merge: a
    backlog of old crawls must not mass-archive. Websites whose latest crawl
    finished cleanly with ZERO events are reached too (BL13; see
    _empty_latest_archival_websites): they have no crawl_events to link.
    """
    crawl_event_ids = [row[0] for row in new_crawl_events]
    placeholders = ','.join(['%s'] * len(crawl_event_ids))
    cursor.execute(f"""
        SELECT DISTINCT cr.website_id
        FROM crawl_events ce
        JOIN crawl_results cr ON ce.crawl_result_id = cr.id
        JOIN event_sources es ON ce.id = es.crawl_event_id
        WHERE ce.id IN ({placeholders})
          AND cr.id = (
              SELECT MAX(cr2.id)
              FROM crawl_results cr2
              WHERE cr2.website_id = cr.website_id
                AND cr2.status IN ('processed', 'extracted')
          )
    """, crawl_event_ids)

    website_ids = [w for w in dict.fromkeys(
                       [row[0] for row in cursor.fetchall()] + sorted(interrupted_results.values()))
                   if w not in identity_review_websites]
    empty_contents = {
        w: content
        for w, content in _empty_latest_archival_websites(cursor, merge_scope).items()
        if w not in website_ids and w not in identity_review_websites}
    website_ids += sorted(empty_contents)
    _run_archival_tail(cursor, connection, website_ids, audit_context,
                       empty_contents=empty_contents)

    # ── Stamp merged_at on the crawl_results whose events went through this merge ──
    # Pure observability: lets `status='processed' AND merged_at IS NULL` flag
    # crawl results whose merge tail was interrupted (lock race / killed run)
    # without joining through event_sources. Results held for identity
    # review stay unstamped.
    stamp_ids = ({row[12] for row in new_crawl_events} | set(horizon_result_ids)
                 | {r for r, w in interrupted_results.items() if w not in identity_review_websites}
                 ) - identity_review_results
    _stamp_merged_at(cursor, stamp_ids)
    connection.commit()


def _merge_pass(cursor, connection, audit_context, website_ids, failed_listings, earlier_new_events):
    """One pass of merge_crawl_events; see there. `failed_listings` are skipped,
    `earlier_new_events` were created by the passes those listings cut short."""
    current_date, future_limit_date = get_active_date_window()
    # The caller's scope, kept apart from the archival website list built at the end.
    merge_scope = list(website_ids) if website_ids else None

    # ── Setup ──
    # Initialize edit logger if available
    edit_logger = _merge_edit_logger(cursor, connection, audit_context)

    # ── Pre-load tag voting data ──
    cursor.execute("SELECT name FROM tags WHERE type = 'tag' AND scope='event'")
    curated_tag_set = {row[0] for row in cursor.fetchall()}
    ancestor_map, root_tags = db.build_tag_ancestor_map(cursor)
    occasion_seasons = occasion_tags.seasons()

    new_crawl_events = _load_pending_listings(
        cursor, website_ids, current_date, future_limit_date)
    print(f"  Found {len(new_crawl_events)} unprocessed crawl_events")
    # Crawl results whose rows are all past the horizon no longer reach
    # new_crawl_events, but they still went through this merge (deferred by
    # design) and liveness_probe needs their merged_at. Read at the same point
    # as the candidate query so a result processed mid-merge is not stamped.
    horizon_result_ids = _horizon_only_unmerged_results(
        cursor, future_limit_date, merge_scope)
    interrupted_results = _interrupted_archival_results(cursor, merge_scope)
    if interrupted_results:
        print(f"  Resuming archival for {len(interrupted_results)} crawl result(s) "
              "an earlier merge linked but did not finish")

    if not new_crawl_events:
        # Nothing to link, but a website whose latest crawl is a clean empty
        # listing still has to be judged (BL13): its crawl has no crawl_events,
        # so a merge scoped to it always lands here.
        empty_contents = _empty_latest_archival_websites(cursor, merge_scope)
        archival_websites = sorted({*empty_contents, *interrupted_results.values()})
        if archival_websites:
            _run_archival_tail(cursor, connection, archival_websites, audit_context,
                               empty_contents=empty_contents)
        if horizon_result_ids or interrupted_results:
            _stamp_merged_at(cursor, {*horizon_result_ids, *interrupted_results})
            connection.commit()
        _sweep_expired_occasions(cursor, connection, ancestor_map, root_tags,
                                 current_date, occasion_seasons)
        return 0, 0

    # ── Build lookup indexes for deduplication ──
    # Build website -> location_ids map for authoritative location correction
    cursor.execute("SELECT website_id, location_id FROM website_locations")
    website_location_ids = {}
    for row in cursor.fetchall():
        website_location_ids.setdefault(row[0], set()).add(row[1])
    # Campus/park/complex -> venue containment, so a linked umbrella never
    # overwrites the specific hall an event is already pinned to.
    location_containment = LocationContainment.load(cursor)

    # Build location_id -> canonical name so events.location_name stays in sync
    # with locations.name when a venue is resolved (otherwise the AI's raw
    # location string — e.g. an IG handle "@stella34macys" — leaks through).
    cursor.execute("SELECT id, name, emoji, lat, lng FROM locations")
    location_rows = cursor.fetchall()
    location_names_by_id = {row[0]: row[1] for row in location_rows}
    cursor.execute("SELECT id, short_name FROM locations WHERE short_name <> ''")
    location_short_names = {row[0]: row[1] for row in cursor.fetchall()}

    @functools.lru_cache(maxsize=None)
    def location_words(known_location_id):
        return venue_name_words(location_names_by_id.get(known_location_id),
                                location_short_names.get(known_location_id))

    # Reverse index used only as a cheap pre-filter for the stale-label refresh
    # below: a label that matches no location row at all can never be our copy.
    location_norm_names = {_norm_location_label(row[1]) for row in location_rows}
    # Venue emoji fallback: events whose extraction (listing or detail crawl)
    # returned no emoji inherit their venue's emoji so they never render blank.
    location_emoji_by_id = {row[0]: row[2] for row in location_rows}
    # Coordinates for the URL-identity tier's proximity guard.
    location_coords = {row[0]: (row[3], row[4]) for row in location_rows}

    # Websites needing strict name matching: a fuzzy (non-exact) name match must
    # be confirmed by a shared occurrence before merging. Without this, distinct
    # recurring programs at a shared generic venue (e.g. different daily.nyc run
    # clubs all meeting in Central Park, whose names share tokens) collapse onto
    # one event via the partial-name fallback. Exact-name matches and
    # same-schedule co-listings still merge. Configured per-website via
    # websites.strict_name_match to keep the merger generic — no site-specific
    # logic here.
    cursor.execute("SELECT id FROM websites WHERE strict_name_match = 1")
    strict_name_match_ids = {row[0] for row in cursor.fetchall()}
    # Publisher names, to recognise a venue string that only names the
    # organizer (is_organizer_fallback_location).
    cursor.execute("SELECT id, name FROM websites")
    website_names = {row[0]: row[1] for row in cursor.fetchall()}
    cursor.execute("SELECT id FROM websites WHERE source_type = 'aggregator'")
    aggregator_ids = {row[0] for row in cursor.fetchall()}
    # Generic area pins ("Manhattan (exact location unspecified)"), read by
    # the BL94 exact-title redirect rule (redirect_route_decision).
    cursor.execute("SELECT id FROM locations WHERE generic_location = 1")
    generic_location_ids = {row[0] for row in cursor.fetchall()}

    # Read per call (this merge may un-archive a row or link a source); only a
    # BL72 venue-move candidate that passed every in-memory test asks.
    def _event_is_archived(event_id):
        cursor.execute("SELECT archived FROM events WHERE id = %s", (event_id,))
        row = cursor.fetchone()
        return bool(row and row[0])

    def _event_has_source_at(event_id, source_website_id, source_location_id):
        cursor.execute(
            "SELECT 1 FROM event_sources es "
            "JOIN crawl_events ce ON ce.id = es.crawl_event_id "
            "JOIN crawl_results cr ON cr.id = ce.crawl_result_id "
            "WHERE es.event_id = %s AND cr.website_id = %s AND ce.location_id = %s LIMIT 1",
            (event_id, source_website_id, source_location_id))
        return cursor.fetchone() is not None

    def _event_has_earlier_source_from(event_id, source_website_id, before_ce_id):
        cursor.execute(
            "SELECT 1 FROM event_sources es "
            "JOIN crawl_events ce ON ce.id = es.crawl_event_id "
            "JOIN crawl_results cr ON cr.id = ce.crawl_result_id "
            "WHERE es.event_id = %s AND cr.website_id = %s AND ce.id < %s LIMIT 1",
            (event_id, source_website_id, before_ce_id))
        return cursor.fetchone() is not None

    # Only events with at least one recent/future occurrence are matched against.
    # Use 10-day buffer to catch recurring events that may not have next occurrence posted yet
    recent_cutoff = (datetime.now() - timedelta(days=10)).date()
    listing_url_keys = set()  # (website_id, url key) of each website's own crawl pages
    cursor.execute("SELECT website_id, url FROM website_urls")
    crawl_pages = cursor.fetchall()
    for row in crawl_pages:
        key = normalize_url_for_identity(row[1])
        if key:
            listing_url_keys.add((row[0], key))
    # A site crawled from a Google calendar gives its homepage as every event's link.
    calendar_sites = sorted({row[0] for row in crawl_pages if is_google_calendar_url(row[1])})
    if calendar_sites:
        cursor.execute("SELECT id, base_url FROM websites WHERE base_url IS NOT NULL AND id IN ("
                       + ','.join(['%s'] * len(calendar_sites)) + ")", tuple(calendar_sites))
        listing_url_keys |= {(row[0], normalize_url_for_identity(row[1])) for row in cursor.fetchall()}
    index = MergeIndex(cursor, current_date, future_limit_date)
    index.load(recent_cutoff)

    # Dismissed pairs, loaded once, for the source-home veto (see
    # _dismissed_home_veto). Sources are read lazily per (event, website), and
    # only for candidates that have a dismissed partner at all.
    cursor.execute("SELECT event_id_a, event_id_b FROM dedupe_dismissed_pairs")
    dismissed_pairs = {(min(a, b), max(a, b)) for a, b in cursor.fetchall()}
    dismissed_neighbors = {}
    for a, b in dismissed_pairs:
        dismissed_neighbors.setdefault(a, set()).add(b)
        dismissed_neighbors.setdefault(b, set()).add(a)
    dismissed_home_sources = {}  # (event_id, website_id) -> [(url_key, norm_name, loc_id, name)]
    redirect_survivor_states = {}  # survivor id -> state dict (lazy, see redirect_route_target)
    dead_keeper_landings = {}  # suppressed id -> sources it took (see report_dead_keepers)

    def _redirect_state(event_id):
        """What redirect_route_target asks about an event on a redirect chain."""
        if event_id not in redirect_survivor_states:
            cursor.execute("SELECT suppressed, archived, location_id, name "
                           "FROM events WHERE id = %s", (event_id,))
            row = cursor.fetchone()
            redirect_survivor_states[event_id] = None if not row else {
                'suppressed': bool(row[0]), 'archived': bool(row[1]),
                'location_id': row[2], 'name': row[3],
                'in_window': event_id in index.in_window}
        return redirect_survivor_states[event_id]

    # Explicit human decisions the suppressed URL-twin handoff must respect.
    url_twin_redirect_survivors = {}
    redirect_bridges = {}
    redirect_title_index = {}  # see reviewed_title_redirect_target
    url_twin_reviewed_owners = set()
    if index.suppressed:
        cursor.execute("SELECT duplicate_id, survivor_id, source_identities "
                       "FROM event_merge_redirects")
        _redirect_rows = cursor.fetchall()
        url_twin_redirect_survivors = {row[0]: row[1] for row in _redirect_rows}
        redirect_bridges = redirect_location_bridges(
            [(row[0], row[2]) for row in _redirect_rows if len(row) > 2])
        redirect_title_index = reviewed_title_redirect_index(
            [(row[0], row[2]) for row in _redirect_rows if len(row) > 2])
        cursor.execute("SELECT DISTINCT event_id FROM event_source_identities")
        url_twin_reviewed_owners = {row[0] for row in cursor.fetchall()}

    reviewed_identity_index = reviewed_event_identity.load_index(cursor)
    reviewed_identity_index = reviewed_source_aliases.load_into(cursor, reviewed_identity_index)
    url_exclusions = canonical_url_identity.load_url_exclusions(cursor)
    identity_review_websites = set()
    identity_review_sources = set()
    identity_review_results = set()

    captures = PendingCaptures(cursor, new_crawl_events)
    publisher_permalink_cache = {}  # (event_id, website_id) -> {URL key: titles}, see _publisher_titles

    # Retained source notices also protect against a later replay of the old
    # crawl. Restrict the extra provenance queries to events with such evidence.
    cursor.execute('''SELECT DISTINCT es.event_id FROM event_sources es
        JOIN crawl_events ce ON ce.id=es.crawl_event_id
        WHERE CONCAT(COALESCE(ce.name, ''), ' ', COALESCE(ce.description, ''))
            REGEXP '(^|[^[:alnum:]_])((rescheduled([[:space:]]+date)?|moved)[[:space:]]+from|complete[[:space:]]+revised[[:space:]]+schedule)'  ''')
    rescheduled_event_ids = {row[0] for row in cursor.fetchall()}

    # ── Match crawl events to existing events or create new ones ──
    stats = Counter()  # what the merge did, see _report_merge
    source_url_lookup_cache = {}  # website_id -> set of trimmed listing URLs
    program_profile_cache = {}
    delivery_cache = {}  # event id -> {delivery of each source}, see delivery_conflict
    # New rows are classified after merging. Retain their source format evidence
    # so opposite-format listings in this very batch cannot collapse together.
    new_event_format_hints = {}
    reviewed_venue_rules = venue_overrides.load_rules(cursor)
    # Tally of what the single-occasion guard removed, for the run summary.
    single_occasion_report = {'spans_dropped': 0, 'spans_collapsed': 0,
                              'dates_dropped': 0, 'events': set()}

    def _apply_single_occasion_guard(event_name, incoming_name, occurrences,
                                     existing_days, event_id=None):
        """Run the guard and fold its counts into the run summary."""
        kept, report = filter_single_occasion_occurrences(
            event_name, incoming_name, occurrences, existing_days)
        if any(report.values()):
            for key, value in report.items():
                single_occasion_report[key] += value
            if event_id is not None:
                single_occasion_report['events'].add(event_id)
        return kept

    weekday_split_report = []  # (suppressed id, ce id, holder ids)
    title_holder_names = {}  # event id -> {normalized source names}

    def _title_holder_names(event_ids):
        missing = [eid for eid in event_ids if eid not in title_holder_names]
        for eid in missing:
            title_holder_names[eid] = set()
        for i in range(0, len(missing), 500):
            chunk = missing[i:i + 500]
            cursor.execute(SUPPRESSED_TITLE_HOLDERS_SQL.format(
                placeholders=','.join(['%s'] * len(chunk))), tuple(chunk))
            for eid, source_name in cursor.fetchall():
                if source_name:
                    title_holder_names[eid].add(normalize_name_for_dedup(source_name))
        return title_holder_names

    def _merge_listing(ce_row):
        """Match one pending listing to an event, or create one, and link it."""
        (ce_id, name, short_name, description, emoji, location_name, sublocation,
         location_id, url, website_id, lat, lng, crawl_result_id) = ce_row
        raw_source_location_name = location_name

        # Host aliases must be folded before the URL is compared to, or stored
        # alongside, an event's existing links: `already_present` below is an
        # exact string match, so an un-canonicalized `lu.ma/<slug>` would insert
        # a second row for a page the event already links to (and demote the
        # canonical one off sort_order 0). New crawls are canonicalized by
        # `processor.absolutize_url`; this covers crawl_events written before it.
        url = site_profiles.canonicalize_url(url)

        if not name:
            return

        occurrences = captures.occurrences.get(ce_id, [])
        reviewed_venue = venue_overrides.find_rule(
            reviewed_venue_rules, website_id, name, [url], occurrences)
        if reviewed_venue:
            # Apply before every location-based matching tier. Otherwise a
            # source's home pin can create a new twin before the later update
            # guard has any opportunity to preserve the reviewed correction.
            location_id = reviewed_venue['location_id']
            location_name = reviewed_venue['location_name']
            sublocation = reviewed_venue['sublocation']
            lat, lng = reviewed_venue['lat'], reviewed_venue['lng']

        # Filter occurrences by date range
        valid_occurrences = []
        for occ in occurrences:
            start_date = occ[0]
            end_date = occ[2]
            if start_date and start_date <= future_limit_date:
                # Include if start_date is today or future, OR if end_date extends past today
                if start_date >= current_date or (end_date and end_date >= current_date):
                    valid_occurrences.append(occ)

        # A crawl_event with NO occurrence rows at all is a dateless listing
        # (see _match_dateless_crawl_event). It is handled on a restricted path:
        # it may link to an existing event, but never creates one — inventing a
        # date for an undated listing would drop arbitrary events onto the map.
        dateless = not occurrences

        if not valid_occurrences and not dateless:
            # Had dates, none of them current/future — skip
            return

        # Build set of occurrence dates and date ranges for this crawl event
        crawl_event_dates = set(str(occ[0]) for occ in valid_occurrences if occ[0])
        crawl_event_ranges = [(occ[0], occ[2]) for occ in valid_occurrences if occ[0] and occ[2]]
        crawl_event_slots = {(str(occ[0]), occ[1] or '') for occ in valid_occurrences if occ[0]}
        strict_match = website_id in strict_name_match_ids
        incoming_is_fallback = is_organizer_fallback_location(
            location_id, location_name, website_location_ids.get(website_id, ()),
            website_names.get(website_id))
        url_relaxed_match = False
        area_page_match = False  # BL122 (a), see _match_by_page_in_area
        url_venue_move = None  # (event, old location, new location, url key), BL72 (a)
        # Inputs to `_sibling_listing_veto` (see its block comment).
        ce_url_key = normalize_url_for_identity(url) if url else ''
        if is_google_calendar_url(url):
            index.load_calendar_links(website_id)
        crawl_result_roster = captures.rosters.get(crawl_result_id, ())

        series_member_verdicts = {}  # candidate id -> sibling name (or None), BL88

        def _series_member_veto(existing):
            # BL88 titled series member vs the series / another member (see
            # series_member_veto).
            # Visible rows only: a hidden row is either a redirect (left to
            # its program check, redirect_program_mismatch) or a deliberate
            # hide whose sources stay hidden.
            if existing.get('suppressed'):
                return None
            if existing['id'] not in series_member_verdicts:
                sibling = series_member_veto(
                    name, ce_url_key, website_id, ce_id, crawl_event_slots,
                    existing['name'], captures.listings.get(crawl_result_id, ()),
                    captures.sibling_slots, listing_url_keys, index.url_name_counts,
                    index.url_keys.get(existing['id'], ()))
                series_member_verdicts[existing['id']] = sibling
                if sibling:
                    stats['series_member_skips'] += 1
                    print(f"  Series-subtitle veto: source {ce_id} ({name}) skips "
                          f"{existing['id']} ({existing['name']}); capture lists "
                          f"'{sibling}' at its own page")
            return series_member_verdicts[existing['id']]

        def _sibling_veto(existing):
            # A broad festival envelope and a numbered night can have different
            # titles/publishers, so the ordinary suffix/permalink rule misses
            # them. Read full dates only for this rare explicit title shape.
            if numbered_member_pair(name, existing['name']):
                cursor.execute('''SELECT start_date,start_time,end_date,end_time
                    FROM event_occurrences WHERE event_id=%s''', (existing['id'],))
                if numbered_festival_span_mismatch(
                        name, valid_occurrences, existing['name'], cursor.fetchall()):
                    return True
            if _series_member_veto(existing):
                return True
            return _sibling_listing_veto(
                name, ce_url_key, website_id, crawl_event_slots, ce_id,
                existing, index.slots.get(existing['id'], set()),
                crawl_result_roster, listing_url_keys, index.url_name_counts,
                index.url_keys,
                capture_claims=captures.claims.get((crawl_result_id, existing['id']), ()),
                publisher_keys=_publisher_permalinks,
                incoming_run=any(_is_multi_day_span(s, e) for s, e in crawl_event_ranges),
                candidate_run=any(_is_multi_day_span(s, e)
                                  for s, e in index.ranges.get(existing['id'], ())),
            )

        weak_match_verdicts = {}  # candidate id -> refused?

        def _weak_match_veto(existing):
            # A name match on the venue's or holiday's words, or across
            # audiences, needs a second witness (weak_name_match_reason).
            event_id = existing['id']
            if event_id not in weak_match_verdicts:
                weak_match_verdicts[event_id] = False
                venues = {location_id, index.location_of(event_id)} - {None}
                reason = weak_name_match_reason(
                    name, existing['name'],
                    frozenset().union(*(location_words(v) for v in venues)))
                if (reason and not crawl_event_slots & index.slots.get(event_id, set())
                        and not (ce_url_key in index.url_keys.get(event_id, ())
                                 and _url_key_is_event_specific(
                                     website_id, ce_url_key, listing_url_keys,
                                     index.url_name_counts))):
                    weak_match_verdicts[event_id] = True
                    stats['weak_match_skips'] += 1
                    print(f"  Weak-name veto ({reason}): source {ce_id} ({name}) skips "
                          f"{event_id} ({existing['name']}); no shared start or page")
            return weak_match_verdicts[event_id]

        def _note_linked_source(event_id):
            """Tell what this merge remembers of the event's sources that this
            listing is now one of them."""
            captures.claims.setdefault((crawl_result_id, event_id), []).append(
                (ce_id, name, ce_url_key))
            if event_id in title_holder_names:
                title_holder_names[event_id].add(norm_name)
            if (event_id, website_id) in dismissed_home_sources:
                dismissed_home_sources[(event_id, website_id)].append(
                    (ce_url_key, norm_name, location_id, name))
            if event_id in delivery_cache:
                delivery_cache[event_id].add(incoming_delivery)
            if ce_url_key and (event_id, website_id) in publisher_permalink_cache:
                publisher_permalink_cache[(event_id, website_id)].setdefault(ce_url_key, set()).add(
                    normalize_name_for_dedup(strip_availability_qualifiers(name)))
            # Read again: the merge may also have changed the stored schedule.
            program_profile_cache.pop(event_id, None)

        def _give_dates(event_id, share):
            """Put a share of this listing's dates, and the listing, on another event."""
            index.refresh_occurrences(event_id, _merge_occurrences_into_event(
                cursor, event_id, share, crawl_event_id=ce_id), capture=crawl_result_id)
            cursor.execute(
                "INSERT IGNORE INTO event_sources (event_id, crawl_event_id, is_primary) "
                "VALUES (%s, %s, FALSE)", (event_id, ce_id))
            _note_linked_source(event_id)

        def _publisher_titles(event_id):
            # The event's URLs that this listing's website gave it (BL114), each
            # with the normalized titles that website listed there; read only
            # for a candidate the veto's name and slot tests reach, or one the
            # publisher-held URL tier finds.
            cache_key = (event_id, website_id)
            if cache_key not in publisher_permalink_cache:
                titles = {}
                if website_id is not None:
                    cursor.execute(PUBLISHER_PERMALINK_SOURCES_SQL, (event_id, website_id))
                    for source_url, source_name in cursor.fetchall():
                        key = normalize_url_for_identity(source_url)
                        if not key:
                            continue
                        titles.setdefault(key, set()).add(
                            normalize_name_for_dedup(strip_availability_qualifiers(source_name or '')))
                publisher_permalink_cache[cache_key] = titles
            return publisher_permalink_cache[cache_key]

        def _publisher_permalinks(event_id):
            return set(_publisher_titles(event_id))

        tags = captures.tags.get(ce_id, [])
        incoming_program_profile = program_profile(tags, valid_occurrences)
        incoming_delivery = listing_delivery(name, raw_source_location_name, description, tags)

        def _candidate_deliveries(event_id):
            if event_id not in delivery_cache:
                cursor.execute('''SELECT ce.id, ce.name, ce.location_name, ce.description
                    FROM event_sources es JOIN crawl_events ce ON ce.id = es.crawl_event_id
                    WHERE es.event_id = %s ORDER BY ce.id DESC LIMIT 40''', (event_id,))
                rows = cursor.fetchall()
                source_tags = {}
                if rows:
                    marks = ','.join(['%s'] * len(rows))
                    cursor.execute(f'''SELECT crawl_event_id, tag FROM crawl_event_tags
                        WHERE crawl_event_id IN ({marks})''', tuple(r[0] for r in rows))
                    for source_id, tag in cursor.fetchall():
                        source_tags.setdefault(source_id, []).append(tag)
                delivery_cache[event_id] = {
                    listing_delivery(r[1], r[2], r[3], source_tags.get(r[0], ())) for r in rows}
            return delivery_cache[event_id]

        def _delivery_veto(event_id):
            if incoming_delivery is None:
                return False
            if not delivery_conflict(incoming_delivery, _candidate_deliveries(event_id),
                                     crawl_event_slots, index.slots.get(event_id, set())):
                return False
            print(f"  Delivery veto: source {ce_id} ({name}, {incoming_delivery}) skips "
                  f"{event_id}; its sources are {next(iter(delivery_cache[event_id]))} "
                  f"at other times")
            return True

        def _program_veto(existing):
            # "Copy of <title>" on another date is another event (BL47).
            if copied_card_differs(name, existing['name'], crawl_event_dates,
                                   index.dates.get(existing['id'], ())):
                return True
            if _delivery_veto(existing['id']):
                return True
            if (incoming_program_profile is None
                    and companion_parent_side(name, existing['name']) is None):
                return False
            event_id = existing['id']
            if event_id not in program_profile_cache:
                # Lazy: only name-compatible candidates for a coherent incoming
                # program pair needs full clocks and the canonical format.
                cursor.execute('''SELECT e.event_type, eo.start_date, eo.start_time,
                                         eo.end_date, eo.end_time
                    FROM events e JOIN event_occurrences eo ON eo.event_id=e.id
                    WHERE e.id=%s AND COALESCE(eo.end_date, eo.start_date)>=%s''',
                               (event_id, recent_cutoff))
                rows = cursor.fetchall()
                formats = ([rows[0][0]] if rows and rows[0][0]
                           else new_event_format_hints.get(event_id, ()))
                program_profile_cache[event_id] = (formats, [row[1:] for row in rows])
            formats, existing_occurrences = program_profile_cache[event_id]
            return (conflicting_program_profiles(
                incoming_program_profile, program_profile(formats, existing_occurrences))
                or exhibition_companion_mismatch(
                    name, tags, valid_occurrences, existing['name'],
                    formats, existing_occurrences))

        # Check for duplicate in existing events (same location + overlapping dates + similar name)
        matched_event_id = reviewed_event_identity.match(
            reviewed_identity_index, website_id, name, url, location_id, valid_occurrences,
            full_source_occurrences=occurrences)
        if (matched_event_id is not None and reviewed_source_aliases.delivery_conflicts(
                reviewed_identity_index, website_id, name, url, location_id,
                matched_event_id, raw_source_location_name)):
            matched_event_id = None
        # A reviewed identity may legitimately target a suppressed row; the
        # URL-twin handoff below never overrides it.
        reviewed_match_id = matched_event_id
        # A reviewed cross-venue duplicate decision (BL38): this source names
        # the loser's venue exactly and goes to the survivor at its own venue.
        reviewed_bridge = reviewed_event_identity.is_location_bridge(
            reviewed_identity_index, website_id, name, url, location_id, matched_event_id)
        if reviewed_source_aliases.needs_review(
                reviewed_identity_index, website_id, name, url, matched_event_id):
            # Preserve the unlinked source for explicit review. Repeated merge
            # attempts cannot make twins, and this incomplete identity decision
            # cannot retire the site's previously reviewed canonical records.
            identity_review_websites.add(website_id)
            identity_review_sources.add(ce_id)
            identity_review_results.add(crawl_result_id)
            print(f"  Identity review required: source {ce_id} ({name}); "
                  "reviewed source title/venue/schedule ownership changed")
            return
        reviewed_unmapped_schedule = reviewed_event_identity.unmapped_schedule(
            reviewed_identity_index, matched_event_id) if matched_event_id is not None else None
        norm_name = normalize_name_for_dedup(name)
        # This crawl_event's source identity: its URL counts only when it is
        # not one of the website's own crawl/listing URLs.
        identity_url_key = (ce_url_key if ce_url_key and website_id is not None
                            and (website_id, ce_url_key) not in listing_url_keys else '')
        dismissed_home_verdicts = {}  # candidate id -> veto verdict (or None)
        permalink_spared = {}  # BL75: candidate id -> the dormant homes it was kept from
        url_owner_homes = set()  # homes named by _dismissed_url_owner (hidden-row handoffs)

        def _dismissed_home(existing_id):
            """Veto verdict for attaching this crawl_event to `existing_id`."""
            if existing_id in dismissed_home_verdicts:
                return dismissed_home_verdicts[existing_id]
            partners = dismissed_neighbors.get(existing_id)
            verdict = None
            if partners and website_id is not None and norm_name:
                group = {existing_id} | partners
                missing = sorted(eid for eid in group
                                 if (eid, website_id) not in dismissed_home_sources)
                for eid in missing:
                    dismissed_home_sources[(eid, website_id)] = []
                for i in range(0, len(missing), 500):
                    chunk = missing[i:i + 500]
                    cursor.execute(DISMISSED_HOME_SOURCES_SQL.format(
                        placeholders=','.join(['%s'] * len(chunk))), (website_id, *chunk))
                    for eid, s_url, s_name, s_loc in cursor.fetchall():
                        dismissed_home_sources[(eid, website_id)].append(
                            (normalize_url_for_identity(s_url),
                             normalize_name_for_dedup(s_name or ''), s_loc, s_name or ''))
                # A source of another symbol-graded level never speaks for this
                # listing: the normalized name drops the emoji, so "Mat Pilates
                # 🔥" sources made 325590 the home of the 🔥🔥 / 🔥🔥🔥 listings
                # (BL102, Everyone Yoga 2026-11-20).
                group_sources = {eid: [(s_url, s_norm, s_loc)
                                       for s_url, s_norm, s_loc, s_name
                                       in dismissed_home_sources[(eid, website_id)]
                                       if not _level_markers_differ(name, s_name)]
                                 for eid in group}
                verdict = _dismissed_home_veto(
                    existing_id, partners, group_sources,
                    identity_url_key, norm_name, location_id, index.name_of,
                    venue_norm=(normalize_name_for_dedup(location_names_by_id[location_id])
                                if location_id in location_names_by_id else None))
                # BL75: a dated listing stays on the event holding its own
                # page rather than reviving a dormant same-name home.
                if (verdict and not dateless
                        and _url_key_is_event_specific(website_id, identity_url_key,
                                                       listing_url_keys, index.url_name_counts)
                        and permalink_holder_keeps_listing(
                            existing_id, verdict, identity_url_key,
                            index.url_keys.get(existing_id, ()), group_sources,
                            is_dormant=lambda eid: eid not in index.in_window)):
                    stats['permalink_holder_keeps'] += 1
                    permalink_spared[existing_id] = verdict
                    print(f"  BL75 permalink holder: source {ce_id} ({name}) stays on "
                          f"{existing_id}, which holds its page; dormant home "
                          f"{list(verdict)} has only its title")
                    verdict = None
                if verdict:
                    stats['dismissed_home_skips'] += 1
                    print(f"  Dismissed-pair veto: source {ce_id} ({name}) skips "
                          f"{existing_id}; its listing belongs to {list(verdict)}")
            dismissed_home_verdicts[existing_id] = verdict
            return verdict

        def _dismissed_url_owner(existing_id):
            """URL-owner verdict (see _dismissed_url_owner_veto) for a target the
            source would reach only through a HIDDEN row's dedupe decision (its
            URL twin or merge-redirect survivor). Those decisions can predate a
            later dismissal; the name tiers' own matches are not judged by it
            (measured 2026-11-04: in the name tiers it also vetoed Meetup /
            per-date pages a partner held by misattribution, creating twins)."""
            verdict = _dismissed_url_owner_veto(
                existing_id, dismissed_neighbors.get(existing_id), identity_url_key,
                website_id, index.url_keys, index.suppressed,
                listing_url_keys, index.url_name_counts)
            if verdict:
                url_owner_homes.update(verdict)
                print(f"  Dismissed-pair URL veto: source {ce_id} ({name}) skips "
                      f"{existing_id}; its page belongs to {list(verdict)}")
            return verdict

        same_capture_verdicts = {}  # candidate id -> conflicting sibling name (or None)
        incoming_edition = edition_key_of(captures.raw_data.get(ce_id))

        def _same_capture_venue(existing_id, head):
            """BL25 (f): a same-titled sibling at the event's own venue holds it
            against this listing at another place (see same_capture_venue_conflict)."""
            if dateless or website_id is None or not ce_url_key:
                return None
            head_norm = normalize_name_for_dedup(head or '')
            siblings = [s for s in captures.claims.get((crawl_result_id, existing_id), ())
                        if s[0] != ce_id]
            claimed = {s[0] for s in siblings}
            siblings += [(s[0], s[1], s[3]) for s in captures.listings.get(crawl_result_id, ())
                         if s[0] != ce_id and s[0] not in claimed and head_norm
                         and s[2] == head_norm]
            if not siblings:
                return None
            event_loc = index.location_of(existing_id)
            if event_loc is None:
                return None
            if location_bridge_holds(existing_id, location_id, event_loc, website_id, name,
                                     url_twin_redirect_survivors, redirect_bridges):
                return None  # a reviewed cross-venue merge already joined them
            if location_id is not None:
                # Two rows for one building ("Pace University Art Gallery" /
                # "Pace University — One Pace Plaza", 90 m) are not two venues.
                elsewhere = (not same_place(location_id, event_loc, location_containment)
                             and not _locations_within(location_id, event_loc, location_coords,
                                                       max_km=VENUE_VETO_MIN_KM))
            else:
                label = normalize_name_for_dedup(raw_source_location_name or '')
                elsewhere = bool(
                    label and label not in GENERIC_VENUE_LABELS and not incoming_is_fallback
                    and not _ONLINE_VENUE_LABEL_RE.search(label)
                    and not location_containment.names_place(event_loc, raw_source_location_name))
            verdict = same_capture_venue_conflict(
                name, ce_url_key, website_id, crawl_event_slots, siblings,
                listing_url_keys, index.url_name_counts,
                sibling_slots=captures.sibling_slots,
                sibling_at_event_venue=lambda sid: (
                    captures.listing_venues.get(sid) is not None
                    and same_place(captures.listing_venues[sid], event_loc,
                                   location_containment)),
                incoming_elsewhere=elsewhere)
            if verdict:
                stats['same_capture_skips'] += 1
                print(f"  Same-capture venue veto: source {ce_id} ({name} @ "
                      f"{raw_source_location_name or location_id}) skips {existing_id}; "
                      f"sibling listing '{verdict}' holds it at its venue")
                verdict = f'{verdict} (another venue)'
            return verdict

        def _same_capture(existing_id):
            """Veto attaching this listing to an event a sibling listing of the
            same capture holds or will hold (see _same_capture_conflict)."""
            if existing_id in same_capture_verdicts:
                return same_capture_verdicts[existing_id]
            # Editions (session_details.split_editions): another edition of
            # this title, from this capture or an earlier crawl of the same
            # site, already holds the event. A listing whose dates were shared
            # out over several events (title-holder weekday routing, session
            # routing) is no edition claim on any one of them (BL88, 11-12:
            # Mehanata's 18+ Friday listing gave its one Saturday to the
            # Saturday row 276875, whose own 21+ listing was then vetoed off
            # it and stayed on hidden 156307).
            if incoming_edition is not None:
                cursor.execute(EDITION_HOLDINGS_SQL,
                               (existing_id, website_id, ce_id, '%"edition_key"%'))
                held = {edition_key_of(raw) for (raw,) in cursor.fetchall()} - {None}
                if edition_conflict(incoming_edition, held):
                    stats['same_capture_skips'] += 1
                    verdict = f'{name} (edition {sorted(held)[0]!r})'
                    print(f"  Edition veto: source {ce_id} ({name}, edition "
                          f"{incoming_edition!r}) skips {existing_id}; it holds "
                          f"edition(s) {sorted(held)}")
                    same_capture_verdicts[existing_id] = verdict
                    return verdict
            head = index.name_of(existing_id)
            siblings = [s for s in captures.claims.get((crawl_result_id, existing_id), ())
                        if s[0] != ce_id]
            # A sibling titled exactly like the event, or closer to its title,
            # claims it however the two listings are ordered in this merge.
            head_loc = []

            def _elsewhere(sibling_id):
                sibling_loc = captures.listing_venues.get(sibling_id)
                if sibling_loc is None:
                    return False
                if not head_loc:
                    head_loc.append(index.location_of(existing_id))
                return (head_loc[0] is not None
                        and not same_place(sibling_loc, head_loc[0], location_containment))

            siblings += same_capture_reserving(
                name, head,
                [s for s in captures.listings.get(crawl_result_id, ()) if s[0] != ce_id],
                index.website_event_names(website_id) - {normalize_name_for_dedup(head or '')},
                elsewhere=_elsewhere)
            verdict = _same_capture_conflict(
                name, ce_url_key, website_id, head, siblings,
                listing_url_keys, index.url_name_counts) if siblings else None
            if verdict:
                stats['same_capture_skips'] += 1
                print(f"  Same-capture veto: source {ce_id} ({name}) skips {existing_id}; "
                      f"sibling listing '{verdict}' holds it")
            else:
                verdict = _same_capture_venue(existing_id, head)
            same_capture_verdicts[existing_id] = verdict
            return verdict

        grouped_slot_verdicts = {}  # candidate id -> BL96 verdict (or None)
        grouped_slot_pages = {}  # 'titled-slot' candidate id -> its group's pages
        grouped_slot_reported = set()

        def _is_listing_key(key):
            return (website_id, key) in listing_url_keys

        def _grouped_slot_verdict(existing_id):
            """BL96 verdict for this listing joining `existing_id` (see grouped_slot_veto)."""
            if existing_id in grouped_slot_verdicts:
                return grouped_slot_verdicts[existing_id]
            verdict = None
            if (not dateless and website_id is not None
                    and existing_id != reviewed_match_id
                    and existing_id not in url_twin_redirect_survivors):
                own_key = (ce_url_key if _url_key_is_event_specific(
                    website_id, ce_url_key, listing_url_keys, index.url_name_counts) else '')
                verdict = hidden_head_veto(name, own_key, index.name_of(existing_id))
                if verdict and not (existing_id in index.suppressed
                                    or _event_is_archived(existing_id)):
                    verdict = None
            if (verdict is None and not dateless and website_id is not None
                    and existing_id not in index.suppressed):
                candidate_name = index.name_of(existing_id)
                own_key = (ce_url_key if _url_key_is_event_specific(
                    website_id, ce_url_key, listing_url_keys, index.url_name_counts) else '')
                candidate_keys = {
                    key for key in index.url_keys.get(existing_id, ())
                    if _url_key_is_event_specific(website_id, key, listing_url_keys,
                                                  index.url_name_counts)}
                pages = {}
                if own_key and performer_lineup(grouped_slot_subtitle(name, candidate_name)):
                    # Read the row's grouped sources only for this title shape.
                    cursor.execute(GROUPED_SLOT_SOURCES_SQL,
                                   (existing_id, '%"url_sessions"%'))
                    for (raw,) in cursor.fetchall():
                        for key, slots in source_url_slots(raw, _is_listing_key).items():
                            pages.setdefault(key, set()).update(slots)
                def _candidate_room(event_id=existing_id):
                    cursor.execute(GROUPED_SLOT_ROOM_SQL, (event_id,))
                    row = cursor.fetchone()
                    return row[0] if row else None

                verdict = grouped_slot_veto(
                    name, own_key, candidate_name, pages, candidate_keys,
                    incoming_slots=crawl_event_slots,
                    candidate_slots=index.slots.get(existing_id, ()),
                    incoming_room=sublocation, candidate_room=_candidate_room)
                if verdict == 'titled-slot':
                    grouped_slot_pages[existing_id] = pages
                if verdict is None:
                    verdict = session_host_veto(name, candidate_name,
                                                captures.raw_data.get(ce_id))
            grouped_slot_verdicts[existing_id] = verdict
            return verdict

        def _grouped_slot(existing_id):
            """The BL96 veto as a matching tier sees it (counted and logged once)."""
            verdict = _grouped_slot_verdict(existing_id)
            if verdict and existing_id not in grouped_slot_reported:
                grouped_slot_reported.add(existing_id)
                stats['grouped_slot_skips'] += 1
                print(f"  Grouped-slot veto ({verdict}): source {ce_id} ({name}) "
                      f"skips {existing_id} ({index.name_of(existing_id)})")
            return verdict

        def _dates_overlap(existing_id):
            """Check if crawl event dates overlap with existing event dates.
            First checks start_date intersection, then falls back to date range overlap
            (for ongoing events like exhibitions where start_dates may differ between crawls).
            """
            existing_dates, existing_ranges = index.schedule_for(crawl_result_id, existing_id)
            if crawl_event_dates & existing_dates:
                return True
            # Fallback: check date range overlap (s1 <= e2 and s2 <= e1)
            for cs, ce in crawl_event_ranges:
                for es, ee in existing_ranges:
                    if cs <= ee and es <= ce:
                        return True
                # Also check if crawl event's range contains an existing start_date
                for ed_str in existing_dates:
                    try:
                        ed = date_type.fromisoformat(ed_str)
                        if cs <= ed <= ce:
                            return True
                    except ValueError:
                        pass
            # Also check if any existing range contains a crawl start_date
            for es, ee in existing_ranges:
                for cd_str in crawl_event_dates:
                    try:
                        cd = date_type.fromisoformat(cd_str)
                        if es <= cd <= ee:
                            return True
                    except ValueError:
                        pass
            return False

        def find_best_match(candidates, require_location_id_match=False, allow_no_date_overlap=False):
            """Find best matching event, preferring exact normalized name matches.

            When `require_location_id_match` is set and the crawl_event has a
            location_id, candidates with a different location_id are rejected.
            This prevents cross-venue merges when the location_name fallback
            tier matches generic brand names that are shared across venues
            (e.g. "AMC Theatres" appears at every AMC location).

            When `allow_no_date_overlap` is set, exact-name matches (normalized)
            are accepted even when date ranges don't overlap. This rescues
            recurring weekly programs whose previously-extracted occurrences
            ran out before the new crawl extracted fresh dates — without this,
            the merger creates a duplicate event each time a recurring program's
            "schedule horizon" lapses.

            For `strict_match` websites a *partial* (non-exact) name match is only
            accepted when the crawl_event shares at least one occurrence slot
            (date + start time) with the candidate. This stops different recurring
            programs at a shared generic venue — whose generic names merely share
            tokens (e.g. several run clubs in Central Park) — from collapsing,
            while still allowing same-schedule co-listings to merge. Exact matches
            are unaffected.

            A `suppressed` candidate (a hidden dedupe loser that is still in the
            index) is never allowed to win over a visible one. Suppressed hits
            are remembered and only returned when nothing visible qualified —
            otherwise fresh crawl_events attach to the hidden twin, the visible
            canonical starves for sources and gets archived, and the series
            renders nowhere. A visible PARTIAL match deliberately outranks a
            suppressed EXACT one ("Ballet Storytime" vs "Ballet Storytime with
            West Jersey Youth Ballet", Hunterdon w5240).
            """
            best_id = None
            exact_no_overlap_id = None
            suppressed_exact_id = None
            suppressed_best_id = None
            suppressed_exact_no_overlap_id = None
            for existing in candidates:
                if require_location_id_match and location_id is not None:
                    existing_loc_id = existing.get('location_id')
                    if existing_loc_id is not None and existing_loc_id != location_id:
                        continue
                is_suppressed = bool(existing.get('suppressed'))
                if _dates_overlap(existing['id']):
                    if are_names_similar(name, existing['name']):
                        if _program_veto(existing):
                            continue
                        if normalize_name_for_dedup(existing['name']) == norm_name:
                            if not is_suppressed:
                                return existing['id']  # Exact match — best possible
                            if suppressed_exact_id is None:
                                suppressed_exact_id = existing['id']  # hidden — remember only
                        elif (suppressed_best_id if is_suppressed else best_id) is None:
                            if strict_match and not (crawl_event_slots & index.slots.get(existing['id'], set())):
                                continue  # partial name match unconfirmed by schedule — skip
                            if _sibling_veto(existing) or _weak_match_veto(existing):
                                continue  # umbrella vs sub-event — see _sibling_listing_veto
                            if is_suppressed:
                                suppressed_best_id = existing['id']
                            else:
                                best_id = existing['id']  # Partial match — keep looking
                elif allow_no_date_overlap:
                    target = (suppressed_exact_no_overlap_id if is_suppressed
                              else exact_no_overlap_id)
                    if (target is None
                            and normalize_name_for_dedup(existing['name']) == norm_name
                            # The normalized key drops emoji: "Mat Pilates 🔥🔥🔥"
                            # is not "🔥🔥" (BL102; Everyone Yoga 333016, 11-20).
                            and not _level_markers_differ(name, existing['name'])):
                        if _program_veto(existing):
                            continue
                        if is_suppressed:
                            suppressed_exact_no_overlap_id = existing['id']
                        else:
                            exact_no_overlap_id = existing['id']
            # Visible candidates first, in the historical order; the suppressed
            # buckets are the same ladder, reached only when nothing visible
            # qualified.
            for candidate_id in (best_id, exact_no_overlap_id,
                                 suppressed_exact_id, suppressed_best_id,
                                 suppressed_exact_no_overlap_id):
                if candidate_id is not None:
                    return candidate_id
            return None

        def _area_match_ok(event_id, event_name, event_location_id):
            # See area_match_corroborated. Read BEFORE this listing's slots
            # are merged into index.slots.
            if not area_grain_pair(location_id, event_location_id,
                                   location_containment, generic_location_ids):
                return True
            return (area_match_corroborated(
                        name, event_name,
                        shared_slot=slots_agree(crawl_event_slots,
                                                index.slots.get(event_id, ())))
                    or _event_has_earlier_source_from(event_id, website_id, ce_id))

        if dateless:
            # Exact name at this crawl_event's own venue, or nothing. No fuzzy
            # names, no coordinate-less website fallback, no creation.
            matched_event_id = _match_dateless_crawl_event(
                name, location_id, lat, lng, location_name,
                index.by_location_id, index.by_coords,
                index.by_location_name, website_id, index.by_website,
            )
            if matched_event_id is not None and (_dismissed_home(matched_event_id)
                                                 or _same_capture(matched_event_id)):
                matched_event_id = None
            if matched_event_id is None:
                return

        def _undismissed(matcher, candidates, **kwargs):
            # Run a tier, and if its winner is vetoed by a dismissed pair (see
            # _dismissed_home_veto) or by a sibling listing of the same capture
            # (_same_capture_conflict), re-run it without that candidate. Same
            # result as skipping it inside the tier, but a verdict is only ever
            # computed for an actual winner.
            excluded = set()
            while True:
                pool = (candidates if not excluded
                        else [c for c in candidates if c['id'] not in excluded])
                found = matcher(pool, **kwargs)
                if found is None or not (_dismissed_home(found) or _same_capture(found)
                                         or _grouped_slot(found)):
                    return found
                excluded.add(found)

        # Try matching by location_id first (most precise and reliable).
        # Allow no-date-overlap match here only: same venue + exact name is a
        # strong-enough signal to merge a recurring event whose old occurrences
        # have lapsed before the new crawl extracted fresh dates.
        if matched_event_id is None and location_id is not None and location_id in index.by_location_id:
            matched_event_id = _undismissed(
                find_best_match, index.by_location_id[location_id],
                allow_no_date_overlap=True,
            )

        # Same tier one grain up or down: events on a venue inside this
        # crawl_event's campus, or on the campus containing its venue. Once
        # Hania Rani 220582 sits on David Geffen Hall 248, w4833's calendar row
        # that only says "Lincoln Center" (493) finds no event AT 493 and would
        # otherwise create a campus-level duplicate. Dates must overlap. Like
        # find_best_match's ladder, a visible event here outranks a hidden
        # dedupe loser that was the only candidate at the exact location.
        # A FUZZY title at the exact venue does not outrank the EXACT title one
        # grain up or down (BL114, 2026-12-04): once the menorah lighting stood
        # on its own row at Grand Army Plaza 357, GrowNYC's "Grand Army Plaza
        # Greenmarket" listings matched it by name there instead of reaching
        # their own row 18002 at the plaza entrance 683. Only an exact-name,
        # visible related match replaces a partial one.
        partial_location_match = (
            matched_event_id is not None and matched_event_id not in index.suppressed
            and normalize_name_for_dedup(index.name_of(matched_event_id)) != norm_name)
        if location_id is not None and (matched_event_id is None
                                        or matched_event_id in index.suppressed
                                        or partial_location_match):
            related_candidates = [
                existing
                for related_id in sorted(location_containment.related(location_id))
                for existing in index.by_location_id.get(related_id, ())
            ]
            related_location_of = {
                existing['id']: related_id
                for related_id in location_containment.related(location_id)
                for existing in index.by_location_id.get(related_id, ())
            }

            area_vetoes = {}

            def _area_veto(existing):
                # Decided once per candidate the name tier would accept.
                event_id = existing['id']
                if event_id not in area_vetoes:
                    area_vetoes[event_id] = (
                        area_grain_pair(location_id, related_location_of.get(event_id),
                                        location_containment, generic_location_ids)
                        and _dates_overlap(event_id)
                        and are_names_similar(name, existing['name'])
                        and not _area_match_ok(event_id, existing['name'],
                                               related_location_of.get(event_id)))
                    if area_vetoes[event_id]:
                        print(f"  Area-grain veto: source {ce_id} ({name}) skips {event_id} "
                              f"({existing['name']}); a shared area is not a shared venue")
                return area_vetoes[event_id]

            def _related_match(pool):
                return find_best_match([c for c in pool if not _area_veto(c)])

            if related_candidates:
                related_match = _undismissed(_related_match, related_candidates)
                if partial_location_match:
                    if (related_match is not None
                            and related_match not in index.suppressed
                            and normalize_name_for_dedup(index.name_of(related_match))
                            == norm_name):
                        print(f"  Exact-over-partial: source {ce_id} ({name}) takes "
                              f"{related_match} over {matched_event_id} one grain away")
                        matched_event_id = related_match
                elif related_match is not None and (matched_event_id is None
                                                    or related_match not in index.suppressed):
                    matched_event_id = related_match

        # Fallback: match by coordinates if no location_id match found
        if matched_event_id is None and lat is not None and lng is not None:
            key = _coord_key(lat, lng)
            if key in index.by_coords:
                matched_event_id = _undismissed(find_best_match, index.by_coords[key])

        # Second fallback: match by location_name if still no match found.
        # Pass require_location_id_match=True so that brand-name location_names
        # shared across distinct venues (e.g. "AMC Theatres" at every AMC) don't
        # collapse different theaters' events into one.
        if matched_event_id is None and location_name:
            loc_key = normalize_name_for_dedup(location_name)
            if loc_key and len(loc_key) >= 3:
                # Try exact normalized match first
                if loc_key in index.by_location_name:
                    matched_event_id = _undismissed(
                        find_best_match, index.by_location_name[loc_key],
                        require_location_id_match=True,
                    )
                # If no exact match, try prefix containment (catches AI-added suffixes
                # like ", Brooklyn" or " New York" on otherwise matching location names).
                # Require the shorter key to be ≥20 chars to avoid false matches on
                # generic short names.
                if matched_event_id is None and len(loc_key) >= 20:
                    for existing_loc_key, candidates in index.by_location_name.items():
                        if len(existing_loc_key) >= 20 and (
                            loc_key.startswith(existing_loc_key) or existing_loc_key.startswith(loc_key)
                        ):
                            matched_event_id = _undismissed(
                                find_best_match, candidates,
                                require_location_id_match=True,
                            )
                            if matched_event_id:
                                break

        # Last-resort fallback: match by website_id when location strategies all failed.
        # Catches cases where AI extraction assigns inconsistent location names between
        # crawls (e.g., "Online (via Zoom)" vs "Online", "Various NYC Venues" vs
        # "New York City Venues").
        #
        # Guard against false merges across distinct venues on the same website (e.g.,
        # NYPL has 90+ branches; "Library A" event must NOT match "Library B" event):
        # only allow this fallback when at least one side lacks a specific location
        # signal, OR when the location_names are similar.
        if matched_event_id is None and website_id in index.by_website:
            crawl_loc_norm = normalize_name_for_dedup(location_name) if location_name else ''
            crawl_loc_is_generic = (not crawl_loc_norm) or (crawl_loc_norm in _GENERIC_LOCATION_LABELS)

            def _safe_website_match(candidates):
                # Same suppression rule as find_best_match: a hidden dedupe
                # loser never wins over a visible candidate, but it is still
                # returned when it is the only thing that qualifies.
                suppressed_exact_id = None
                suppressed_best_id = None
                for existing in candidates:
                    if not _dates_overlap(existing['id']):
                        continue
                    if not are_names_similar(name, existing['name']):
                        continue
                    if _program_veto(existing):
                        continue
                    # strict_match sites: a non-exact name match needs a shared
                    # occurrence slot (see find_best_match) to merge here too.
                    if (strict_match
                            and normalize_name_for_dedup(existing['name']) != norm_name
                            and not (crawl_event_slots & index.slots.get(existing['id'], set()))):
                        continue
                    if (normalize_name_for_dedup(existing['name']) != norm_name
                            and (_sibling_veto(existing) or _weak_match_veto(existing))):
                        continue  # umbrella vs sub-event — see _sibling_listing_veto
                    existing_loc_norm = normalize_name_for_dedup(existing.get('location_name') or '') if existing.get('location_name') else ''
                    existing_loc_is_generic = (not existing_loc_norm) or (existing_loc_norm in _GENERIC_LOCATION_LABELS)
                    # Allow merge only if either side is generic, or location_names match
                    if crawl_loc_is_generic or existing_loc_is_generic or crawl_loc_norm == existing_loc_norm:
                        if not existing.get('suppressed'):
                            return existing['id']
                        if normalize_name_for_dedup(existing['name']) == norm_name:
                            if suppressed_exact_id is None:
                                suppressed_exact_id = existing['id']
                        elif suppressed_best_id is None:
                            suppressed_best_id = existing['id']
                for candidate_id in (suppressed_exact_id, suppressed_best_id):
                    if candidate_id is not None:
                        return candidate_id
                return None
            matched_event_id = _undismissed(
                _safe_website_match, index.by_website[website_id])

        # Global cross-location guard: never merge a crawl_event into an event at a
        # DIFFERENT known location. Same-name events at distinct venues (library
        # programs across branches, a film across theaters, a class series across
        # parks) are the dominant over-merge cause — the per-path guards missed
        # cases routed through the coordinate/website fallbacks or via NULL-location
        # "bridge" crawl_events. This is the authoritative backstop.
        #
        # A campus and a venue inside it are the same place at two grains, not
        # distinct venues: once Hania Rani 220582 sits on David Geffen Hall 248,
        # the w4833 calendar row that only says "Lincoln Center" (493) must
        # still reach it, or it spawns a campus-level duplicate.
        current_loc_id = None
        if matched_event_id is not None and location_id is not None:
            current_loc_id = index.location_of(matched_event_id)
            if (current_loc_id is not None
                    and not same_place(current_loc_id, location_id, location_containment)
                    and not (reviewed_bridge and matched_event_id == reviewed_match_id)):
                matched_event_id = None
                # The reviewed decision no longer owns the eventual match.
                # A subsequent URL fallback must follow its ordinary metadata
                # and occurrence rules, even if it returns the same event ID.
                reviewed_unmapped_schedule = None

        # URL-identity tier — the ONE tier exempt from the guard above, and the
        # last one to run, so it only ever rescues a crawl_event that would
        # otherwise have created a duplicate row (it can never steal a match
        # another tier already made). Its own guards are stricter than any other
        # tier's; see _match_by_url_identity. Dateless crawl_events carry no
        # slots and are deliberately out of scope.
        if matched_event_id is None and not dateless:
            matched_event_id = _match_by_url_identity(
                name, url, website_id, location_id, crawl_event_slots,
                index.by_url, index.url_name_counts, listing_url_keys,
                location_coords, count_free_name_counts=index.url_count_free_counts,
            )
            if matched_event_id is not None and (
                    _dismissed_home(matched_event_id) or _same_capture(matched_event_id)
                    ):
                matched_event_id = None
            # The same page on a row another website owns, which this
            # publisher's own earlier listing of the page, under this exact
            # title, already joined (BL114 follow-up, 2026-12-04).
            if matched_event_id is None:
                held_id = _match_by_publisher_held_url(
                    name, url, website_id, location_id, crawl_event_slots,
                    index.by_url_any, listing_url_keys, location_coords,
                    _publisher_titles,
                )
                if held_id is not None and not (_dismissed_home(held_id)
                                                or _same_capture(held_id)
                                                or _grouped_slot(held_id)):
                    matched_event_id = held_id
                    stats['publisher_page_matches'] += 1
                    print(f"  Publisher-page match: source {ce_id} ({name}) joins {held_id} "
                          f"({index.name_of(held_id)}), which holds its page")
            # Same URL, but the listing lost its venue (organizer fallback),
            # its time, or was retitled: see _match_by_url_identity_relaxed.
            if matched_event_id is None:
                relaxed_id = _match_by_url_identity_relaxed(
                    name, url, website_id, location_id, crawl_event_slots,
                    index.by_url, index.url_name_counts, listing_url_keys,
                    location_coords, incoming_is_fallback=incoming_is_fallback,
                    capture_names={entry[2] for entry in
                                   captures.listings.get(crawl_result_id, ())},
                    count_free_name_counts=index.url_count_free_counts,
                )
                if relaxed_id is not None and not (_dismissed_home(relaxed_id)
                                                   or _same_capture(relaxed_id)
                                                   or _grouped_slot(relaxed_id)):
                    matched_event_id = relaxed_id
                    url_relaxed_match = True
                    stats['url_relaxed_matches'] += 1
            # The publisher moved its own event to another of its linked
            # venues under the same record id (BL72 (a)); the re-pin below
            # follows the source.
            if matched_event_id is None:
                moved = _match_url_venue_move(
                    name, url, website_id, location_id, crawl_event_dates,
                    index.by_url, index.url_name_counts, listing_url_keys,
                    location_coords, website_location_ids.get(website_id, ()),
                    location_containment,
                    capture_names={entry[2] for entry in
                                   captures.listings.get(crawl_result_id, ())},
                    capture_key_venues=captures.url_venues.get(crawl_result_id),
                    event_url_keys=index.url_keys,
                    dismissed_neighbors=dismissed_neighbors,
                    incoming_is_fallback=incoming_is_fallback,
                    is_archived=_event_is_archived,
                    has_source_at=_event_has_source_at,
                )
                if moved is not None and not (_dismissed_home(moved[0])
                                              or _same_capture(moved[0])):
                    matched_event_id = moved[0]
                    url_venue_move = (moved[0], moved[1], location_id, ce_url_key)
            # The same page, title and slot across a big park's grain (BL122 (a)).
            if matched_event_id is None:
                area_id = _match_by_page_in_area(
                    name, url, website_id, location_id, crawl_event_slots,
                    index.by_url, listing_url_keys, location_containment)
                if area_id is not None and not (_dismissed_home(area_id)
                                                or _same_capture(area_id)
                                                or _grouped_slot(area_id)):
                    matched_event_id = area_id
                    area_page_match = True
                    stats['area_page_matches'] += 1
                    print(f"  Area-page match: source {ce_id} ({name}, l{location_id}) "
                          f"-> {area_id} (w{website_id}, {ce_url_key})")
            if matched_event_id is not None and location_id is not None:
                current_loc_id = index.location_of(matched_event_id)

        # Suppressed URL-twin handoff: a match that landed on a hidden dedupe
        # loser moves to the visible event holding the same event URL (see
        # _visible_url_twin). Like the URL tier it is exempt from the
        # cross-location guard, and it never rewrites the visible row's venue
        # below: that venue is the one the dedupe decision kept.
        suppressed_handoff = False
        # A hidden-row handoff target (URL twin or redirect survivor) that a
        # dismissed pair vetoes: the source then goes to the verdict's home,
        # not to the hidden loser (see the dismissed-pair home handoff below).
        vetoed_hidden_homes = ()
        if (matched_event_id is not None and not dateless
                and matched_event_id != reviewed_match_id
                and matched_event_id in index.suppressed):
            twin_id = _visible_url_twin(
                matched_event_id, name, url, website_id, ce_id, _dates_overlap,
                index.by_url, index.url_name_counts, listing_url_keys,
                crawl_result_roster, dismissed_pairs,
                url_twin_redirect_survivors, url_twin_reviewed_owners,
            )
            if twin_id is not None:
                vetoed_hidden_homes = _dismissed_home(twin_id) or _dismissed_url_owner(twin_id) or ()
                if vetoed_hidden_homes:
                    twin_id = None
            if twin_id is not None and not _same_capture(twin_id):
                print(f"  Suppressed twin {matched_event_id} -> visible URL twin "
                      f"{twin_id}: source {ce_id} ({name})")
                matched_event_id = twin_id
                suppressed_handoff = True
                current_loc_id = (index.location_of(matched_event_id)
                                  if location_id is not None else None)

        # Redirected-duplicate routing (BL14): a match still sitting on a
        # hidden dedupe loser follows its `event_merge_redirects` decision to
        # the visible survivor (see redirect_route_target). Like the URL-twin
        # handoff, the survivor's venue is the one the dedupe decision kept,
        # so it is never re-pinned below.
        redirect_handoff = False
        if (matched_event_id is not None
                and matched_event_id != reviewed_match_id
                and matched_event_id in index.suppressed
                and matched_event_id in url_twin_redirect_survivors):

            survivor_id = redirect_route_target(
                matched_event_id, url_twin_redirect_survivors, _redirect_state,
                dismissed_pairs, url_twin_reviewed_owners, location_id,
                lambda a, b: same_place(a, b, location_containment),
                dateless=dateless, dates_overlap=_dates_overlap,
                website_id=website_id, name=name, location_bridges=redirect_bridges,
                incoming_generic=location_id in generic_location_ids)
            if survivor_id is not None and (
                    (_redirect_state(survivor_id) or {}).get('archived')
                    and not (_redirect_state(survivor_id).get('in_window')
                             and _dates_overlap(survivor_id))):
                print(f"  REDIRECT-EXACT-TITLE: source {ce_id} ({name}) follows "
                      f"{matched_event_id} -> archived survivor {survivor_id} "
                      "(same title, no overlapping date; BL94)")
            if survivor_id is not None and redirect_program_mismatch(
                    name, index.name_of(matched_event_id),
                    index.name_of(survivor_id)):
                # Another program of the hidden row's ensemble/series (BL88):
                # neither the survivor nor the hidden row is this listing.
                print(f"  Redirect program veto: source {ce_id} ({name}) does not follow "
                      f"{matched_event_id} -> {survivor_id} "
                      f"({index.name_of(survivor_id)})")
                stats['redirect_program_skips'] += 1
                survivor_id = None
                matched_event_id = None
            if (survivor_id is not None
                    and not _program_veto({'id': survivor_id,
                                           'name': index.name_of(survivor_id)})):
                vetoed = _dismissed_home(survivor_id) or _dismissed_url_owner(survivor_id)
                if vetoed:
                    vetoed_hidden_homes = vetoed
                    survivor_id = None
            redirect_decline = None
            if (survivor_id is not None
                    and not _program_veto({'id': survivor_id,
                                           'name': index.name_of(survivor_id)})):
                # 2026-11-08: the same-capture veto does not bind a listing the
                # survivor already runs slot for slot (see
                # redirect_survivor_covers); otherwise it stands and the hidden
                # duplicate is released below instead of keeping the source.
                if (redirect_survivor_covers(crawl_event_slots,
                                             index.slots.get(survivor_id, ()))
                        and redirect_cover_is_own_program(
                            name, index.name_of(survivor_id), crawl_event_slots)):
                    capture_conflict = None
                else:
                    capture_conflict = _same_capture(survivor_id)
                if capture_conflict:
                    survivor_state = _redirect_state(survivor_id) or {}
                    redirect_decline = (None if survivor_state.get('suppressed')
                                        else 'same_capture')
                else:
                    print(f"  Redirected duplicate {matched_event_id} -> survivor "
                          f"{survivor_id}: source {ce_id} ({name})")
                    matched_event_id = survivor_id
                    redirect_handoff = True
                    stats['redirect_routes'] += 1
                    current_loc_id = (index.location_of(matched_event_id)
                                      if location_id is not None else None)
            if (matched_event_id is not None and not redirect_handoff
                    and release_redirect_loser(
                        redirect_decline, dateless=dateless,
                        reviewed_match=matched_event_id == reviewed_match_id,
                        vetoed_hidden_homes=vetoed_hidden_homes)):
                print(f"  REDIRECT-LOSER-RELEASED e{matched_event_id}: source {ce_id} "
                      f"({name}) is not survivor {survivor_id} (same-capture veto, survivor "
                      "lacks its slots); matched as if the hidden row were absent")
                stats['redirect_loser_releases'] += 1
                matched_event_id = None
                current_loc_id = None

        # Suppressed title-holder handoff (BL88): a source still on a hidden
        # row with no redirect goes to the visible row(s) at its venue that
        # already hold this exact title, chosen by date / weekday (see
        # title_holder_route). A reviewed match or owner is never moved.
        title_holder_handoff = False
        title_holder_sessions = {}  # other holder -> its share of the source's dates
        if (matched_event_id is not None and not dateless
                and location_id is not None
                and matched_event_id in index.suppressed
                and matched_event_id != reviewed_match_id
                and matched_event_id not in url_twin_redirect_survivors
                and matched_event_id not in url_twin_reviewed_owners
                and not suppressed_handoff and not redirect_handoff):
            hidden_id = matched_event_id
            pool = [e['id'] for e in index.by_location_id.get(location_id, ())
                    if not e.get('suppressed') and e['id'] != hidden_id
                    and (min(e['id'], hidden_id), max(e['id'], hidden_id))
                    not in dismissed_pairs]
            if pool:
                names_by_event = _title_holder_names(pool)
                holders = [eid for eid in pool if norm_name in names_by_event.get(eid, ())
                           and not _level_markers_differ(name, index.name_of(eid))
                           and not _event_is_archived(eid)]
                verdict, target = title_holder_route(
                    crawl_event_dates, holders, lambda eid: index.dates.get(eid, set()),
                    incoming_slots={(d, _standardize_time(t) or '')
                                    for d, t in crawl_event_slots},
                    holder_slots=lambda eid: index.slots.get(eid, set()))
                if verdict == 'route':
                    # The holder with most of the dates takes the source; the
                    # others take their dates (and a source row) below.
                    main = max(sorted(target), key=lambda eid: len(target[eid]))
                    # The holders are usually each other's dismissed partners
                    # (Fri 210496 / Sat 276875, 48819): a verdict naming only
                    # another holder is the split itself, not a veto.
                    if any(_program_veto({'id': eid, 'name': index.name_of(eid)})
                           or set(_dismissed_home(eid) or ()) - set(target)
                           or _same_capture(eid) for eid in target):
                        verdict = None
                if verdict == 'route':
                    print(f"  Title-holder handoff: suppressed {hidden_id} -> "
                          + ', '.join(f"{eid} ({len(target[eid])} date(s))"
                                      for eid in sorted(target))
                          + f": source {ce_id} ({name})")
                    for eid in sorted(target):
                        if eid != main:
                            title_holder_sessions[eid] = [
                                o for o in valid_occurrences if str(o[0]) in target[eid]]
                    valid_occurrences = [o for o in valid_occurrences
                                         if str(o[0]) not in
                                         {d for eid in title_holder_sessions
                                          for d in target[eid]}]
                    matched_event_id = main
                    title_holder_handoff = True
                    stats['title_holder_routes'] += 1
                    current_loc_id = index.location_of(matched_event_id)
                elif verdict in ('split', 'single'):
                    holder_ids = target if verdict == 'split' else [target]
                    weekday_split_report.append((hidden_id, ce_id, holder_ids))
                    label = 'WEEKDAY-SPLIT' if verdict == 'split' else 'TITLE-HOLDER'
                    print(f"  {label} e{hidden_id} \"{index.name_of(hidden_id)}\" "
                          f"(suppressed, no redirect) took ce{ce_id}; visible holder(s) of "
                          f"this title: {['e%d' % t for t in holder_ids]} "
                          "(review: redirect or un-suppress)")

        # Dismissed-pair home handoff: a veto above found the event that owns
        # this listing (same website + same name + same URL or venue on an
        # earlier source). When nothing else matched, give it the source rather
        # than create a duplicate of it. Exactly one visible home whose dates
        # overlap, or a DORMANT one; the home must not itself be contested.
        # Like the URL tier it is exempt from the cross-location guard, and it
        # never rewrites the home's venue below (the repair placed it there).
        #
        # Dormant = no occurrence in the dedup window (usually archived after
        # its last date passed), so it is absent from the index and no tier can
        # reach it. A recurring posting that returns weeks later (Park Slope
        # Parents' monthly Dads Trivia, BL13) would otherwise create a fresh
        # duplicate of its own home. A dormant home must be visible, at the
        # incoming venue and not a merge-redirect duplicate; the matched path
        # below un-archives it and adds the new dates.
        dismissed_home_handoff = False
        # A source left on a hidden dedupe loser because the loser's twin /
        # survivor is dismissed against this listing's home goes to that home
        # (only that verdict counts; the hidden row keeps it otherwise).
        hidden_vetoed = (bool(vetoed_hidden_homes)
                         and matched_event_id in index.suppressed
                         and not suppressed_handoff and not redirect_handoff)
        if (matched_event_id is None or hidden_vetoed) and not dateless:
            homes = ({h for verdict in dismissed_home_verdicts.values()
                      if verdict for h in verdict} if matched_event_id is None
                     else set(vetoed_hidden_homes))
            if len(homes) == 1:
                home_id = homes.pop()
                if home_id in index.in_window:
                    home_ok = (home_id not in index.suppressed
                               and _dates_overlap(home_id))
                else:
                    home_ok = _dormant_dismissed_home_ok(cursor, home_id, location_id)
                # A home that holds this listing's own permalink (the URL-owner
                # rule) is not re-judged by the name identity: a same-titled
                # sibling listing of the partner at the same venue (the
                # in-person GCPE session on its own page) would read as this
                # listing's home and veto the page's owner.
                if (home_ok
                        and not _program_veto({'id': home_id,
                                               'name': index.name_of(home_id)})
                        and (home_id in url_owner_homes or not _dismissed_home(home_id))
                        and not _same_capture(home_id)):
                    print(f"  Dismissed-pair handoff: source {ce_id} ({name}) -> {home_id}")
                    matched_event_id = home_id
                    dismissed_home_handoff = True
                    stats['dismissed_home_handoffs'] += 1
                    current_loc_id = (index.location_of(matched_event_id)
                                      if location_id is not None else None)

        # Reviewed-title redirect fallback (see reviewed_title_redirect_target):
        # about to create an event for a title a dedupe decision already merged
        # away. The same-capture veto is not consulted: the decision reviewed this
        # very title from this publisher at this venue as the survivor's.
        if (matched_event_id is None and not dateless and redirect_title_index
                and location_id is not None and website_id is not None):

            title_target = reviewed_title_redirect_target(
                website_id, name, location_id, crawl_event_slots, redirect_title_index,
                lambda dup: redirect_route_target(
                    dup, url_twin_redirect_survivors, _redirect_state,
                    dismissed_pairs, url_twin_reviewed_owners, location_id,
                    lambda a, b: same_place(a, b, location_containment),
                    dates_overlap=_dates_overlap, website_id=website_id, name=name,
                    location_bridges=redirect_bridges),
                lambda dup: (dup in index.suppressed
                             or bool((_redirect_state(dup) or {}).get('suppressed'))),
                lambda eid: index.slots.get(eid, ()))
            if (title_target is not None
                    and not _program_veto({'id': title_target,
                                           'name': index.name_of(title_target)})
                    and not _dismissed_home(title_target)
                    and not _dismissed_url_owner(title_target)):
                print(f"  REDIRECT-TITLE-FALLBACK: source {ce_id} ({name}) -> survivor "
                      f"{title_target} (reviewed title of a merged-away duplicate)")
                matched_event_id = title_target
                redirect_handoff = True
                stats['redirect_title_routes'] += 1
                current_loc_id = index.location_of(matched_event_id)

        # A dateless crawl_event that HAD a match and lost it to the cross-location
        # guard above must not fall through to the create-new branch: it carries no
        # occurrences, so the new event would be created with ZERO occurrence rows —
        # invisible on the map (the exporter needs a date) yet still absorbing
        # event_sources, participating in dedup, and counting against archival. The
        # no-match case already `continue`s inside the dateless block; this closes the
        # guard-rejected case so the rule "a dateless listing never creates an event"
        # holds on every path.
        if dateless and matched_event_id is None:
            return

        # BL52: sessions of a fused source whose permalink a dismissed partner
        # of the winner owns go to that partner (see route_dismissed_sessions).
        session_homes = {}
        withheld_url_keys = set()
        if (matched_event_id and not dateless and website_id is not None
                and reviewed_unmapped_schedule is None
                and matched_event_id != reviewed_match_id
                and dismissed_neighbors.get(matched_event_id)):
            url_dates = source_url_sessions(
                captures.raw_data.get(ce_id),
                lambda key: (website_id, key) in listing_url_keys)
            moved = {}
            slot_moved = {}
            url_slots = {}
            # BL75: a source kept on its page's holder instead of a dormant
            # catalog home is routed among that home's partners too (the
            # catalog's sections), never to the dormant home itself.
            spared_homes = set(permalink_spared.get(matched_event_id, ()))
            if url_dates:
                group = {matched_event_id} | dismissed_neighbors[matched_event_id]
                for spared in spared_homes:
                    group |= dismissed_neighbors.get(spared, set())
                group = sorted(group - (spared_homes - {matched_event_id}))
                cursor.execute(DISMISSED_SESSION_OWNERS_SQL.format(
                    placeholders=','.join(['%s'] * len(group))), tuple(group))
                owners = {}
                for owner_id, page in cursor.fetchall():
                    key = normalize_url_for_identity(page)
                    if key in url_dates:
                        owners.setdefault(key, set()).add(owner_id)
                partners = sorted({e for held in owners.values() for e in held}
                                  - {matched_event_id})
                if partners:
                    cursor.execute(DISMISSED_SESSION_DATES_SQL.format(
                        placeholders=','.join(['%s'] * len(partners))), tuple(partners))
                    owner_dates = {}
                    for owner_id, start in cursor.fetchall():
                        owner_dates.setdefault(owner_id, set()).add(str(start))
                    moved = route_dismissed_sessions(
                        matched_event_id, url_dates, owners, owner_dates)
                    if spared_homes:
                        url_slots = source_url_slots(
                            captures.raw_data.get(ce_id),
                            lambda key: (website_id, key) in listing_url_keys)
                        slot_moved = route_sessions_by_slot(matched_event_id, url_slots, owners)
            for occ in valid_occurrences:
                home = moved.get(str(occ[0]))
                if home is None:
                    home = slot_moved.get((str(occ[0]), occ[1] or ''))
                if home is not None:
                    session_homes.setdefault(home, []).append(occ)
            if session_homes:
                routed_ids = {id(o) for occs in session_homes.values() for o in occs}
                kept = [o for o in valid_occurrences if id(o) not in routed_ids]
                if not kept:
                    # Every current session belongs elsewhere: the partner
                    # holding the source's own permalink takes the source
                    # itself, so the name-tier winner gets nothing.
                    own_dates = url_dates.get(ce_url_key, set())
                    matched_event_id = next(
                        (moved[d] for d in sorted(own_dates) if moved.get(d) in session_homes),
                        max(session_homes, key=lambda h: len(session_homes[h])))
                    kept = session_homes.pop(matched_event_id)
                    # Like the dismissed-pair handoff: the repair placed this
                    # home's venue, so the source does not re-pin it.
                    dismissed_home_handoff = True
                    current_loc_id = (index.location_of(matched_event_id)
                                      if location_id is not None else None)
                # A page whose every session went elsewhere is a partner's
                # page; an undated one is when a partner holds it and the
                # final home does not.
                withheld_url_keys = {
                    key for key, dates in url_dates.items()
                    if (all(moved.get(d) not in (None, matched_event_id) for d in dates)
                        if dates else
                        (owners.get(key) and matched_event_id not in owners[key]))}
                # BL75: a page whose every slot went to a section by time.
                withheld_url_keys |= {
                    key for key, slots in url_slots.items()
                    if slots and all((moved.get(d) or slot_moved.get((d, t)))
                                     not in (None, matched_event_id) for d, t in slots)}
                valid_occurrences = kept
            for home_id, home_occurrences in session_homes.items():
                home_occurrences = _apply_single_occasion_guard(
                    index.name_of(home_id), name, home_occurrences,
                    index.dates.get(home_id, set()), event_id=home_id)
                if home_occurrences:
                    cursor.execute(
                        "UPDATE events SET archived = FALSE WHERE id = %s AND archived = TRUE",
                        (home_id,))
                _give_dates(home_id, home_occurrences)
                stats['dismissed_session_routes'] += 1
                print(f"  Dismissed-pair session routing: source {ce_id} ({name}) -> "
                      f"{home_id} ({len(home_occurrences)} date(s)); rest -> {matched_event_id}")
            if withheld_url_keys and normalize_url_for_identity(url) in withheld_url_keys:
                url = None  # that permalink is a partner's page, not the winner's

        # BL88: the other weekday series' share of a title-holder handoff.
        for home_id, home_occurrences in title_holder_sessions.items():
            _give_dates(home_id, home_occurrences)

        area_refine_ok = True
        if (matched_event_id and current_loc_id and location_id
                and current_loc_id != location_id):
            area_refine_ok = _area_match_ok(
                matched_event_id, index.name_of(matched_event_id), current_loc_id)

        if matched_event_id:
            # Merge with existing event
            # Un-archive event if it was previously archived (event found in new crawl).
            # A dateless link brings no date of its own, so it may only revive an
            # event that still has a current/future occurrence — otherwise the
            # source row is recorded (which is what stops archival re-firing)
            # while a genuinely finished run stays archived.
            if dateless:
                extend_ongoing_open_run(
                    cursor, matched_event_id, ce_id, name, description, current_date)
            if not dateless or _event_has_live_occurrence(cursor, matched_event_id, current_date):
                cursor.execute(
                    "UPDATE events SET archived = FALSE WHERE id = %s AND archived = TRUE",
                    (matched_event_id,)
                )

            # Append new occurrences from this crawl that aren't already on the event.
            # Without this, a multi-day run first ingested with one date (e.g. announcement-only)
            # would stay stuck on that date even after later crawls discover the full schedule.
            #
            # Specificity ladder for same (start_date, end_date): a row with a non-empty
            # start_time is more specific than one with empty start_time, and within a
            # given start_time, a non-empty end_time is more specific than empty. Listing
            # crawls often re-emit dateless variants of dates the detail crawl already
            # populated with times — without this ladder, the merger ended up storing both
            # rows and the popup showed e.g. "2026-05-22 11am-4pm" and "2026-05-22" as
            # two separate occurrences.
            #
            # Single-occasion guard: a named reception/opening/closing/finale
            # event must not re-acquire the parent run's span or dates on every
            # re-crawl (see filter_single_occasion_occurrences).
            merge_occurrences = _apply_single_occasion_guard(
                index.name_of(matched_event_id), name, valid_occurrences,
                index.dates.get(matched_event_id, set()),
                event_id=matched_event_id,
            )
            # A reviewed multi-venue umbrella's complete edition can arrive as
            # a span or individual dates. Its approved canonical partition is
            # already stored; source representation must not inflate it.
            if reviewed_unmapped_schedule is not None:
                merge_occurrences = []
            if reviewed_unmapped_schedule is None and has_reschedule_notice((name or '') + ' ' + (description or '')):
                rescheduled_event_ids.add(matched_event_id)
            if reviewed_unmapped_schedule is None and matched_event_id in rescheduled_event_ids:
                cursor.execute('''SELECT start_date,start_time,end_date,end_time,sort_order
                    FROM event_occurrences WHERE event_id=%s''', (matched_event_id,))
                _, merge_occurrences = reconcile_reschedules(
                    cursor, matched_event_id, ce_id, cursor.fetchall(), merge_occurrences)
            # Later captures of this merge must see the dates this one added
            # or removed, or they fork the event (audit 2026-12-23, DATA-3).
            had_live_dates = bool(index.slots.get(matched_event_id))
            index.refresh_occurrences(matched_event_id, _merge_occurrences_into_event(
                cursor, matched_event_id, merge_occurrences, crawl_event_id=ce_id), capture=crawl_result_id)

            # Add the listing's URL. The newest link becomes the primary one,
            # except that a guide's page never displaces the page of the event's
            # own site or its venue's site (DATA-7).
            stored_url, removed_urls = False, []
            listing_urls = source_url_listing_set(cursor, source_url_lookup_cache, website_id)
            link = visitor_link(url, captures.raw_data.get(ce_id), listing_urls)
            if link and canonical_url_identity.canonical_url_allowed(
                    cursor, matched_event_id, link[:2000], index=url_exclusions):
                site_rank = _site_link_rank(
                    (website_id == index.website_ids.get(matched_event_id)
                     and website_id not in aggregator_ids),
                    (current_loc_id or location_id) in website_location_ids.get(website_id, ()))

                def _owners_link_stays(incumbent):
                    if site_rank == 3:
                        return False
                    rank, sites = _primary_link_rank(cursor, matched_event_id, incumbent)
                    return rank > 0 and rank >= site_rank and website_id not in sites

                stored_url, removed_urls = _store_event_url(
                    cursor, matched_event_id, link[:2000], listing_urls,
                    keeps_primary=_owners_link_stays)

            _merge_grouped_event_urls(
                cursor, matched_event_id,
                _without_url_keys(captures.raw_data.get(ce_id), withheld_url_keys),
                listing_urls, url_exclusions=url_exclusions)

            # Update location_id if missing, if the new value is the website's
            # linked location (corrects stale fuzzy-match errors from earlier
            # crawls), or if it is a venue inside the event's current umbrella.
            #
            # Containment beats the linked-location rule in both directions
            # (2026-10-07): Lincoln Center Presents w4833 is linked to the
            # campus 493, so any source row that only said "Lincoln Center"
            # re-pinned Hania Rani 220582 off David Geffen Hall 248 and the
            # last source processed won; and the OSL w1771 Koch Theater 249
            # rows never left 493 because 249 is not linked to w1771. A source
            # naming the hall is more specific than one naming the campus, so
            # the hall is kept and the campus is refined to it.
            effective_location_id = current_loc_id
            if location_id and reviewed_unmapped_schedule is None:
                current_location_id = current_loc_id
                if not current_location_id or (
                    not suppressed_handoff and not dismissed_home_handoff and
                    not redirect_handoff and not title_holder_handoff and
                    not (reviewed_bridge and matched_event_id == reviewed_match_id) and
                    # An area-page match never pulls a venue's row out to the park.
                    not (area_page_match and location_containment.contains_wide(
                        location_id, current_location_id)) and
                    should_repin_location(current_location_id, location_id,
                                          website_location_ids.get(website_id, ()),
                                          location_containment,
                                          incoming_is_fallback=incoming_is_fallback,
                                          area_refine_ok=area_refine_ok)
                ):
                    cursor.execute("UPDATE events SET location_id = %s WHERE id = %s", (location_id, matched_event_id))
                    effective_location_id = location_id
                    if (url_venue_move and url_venue_move[0] == matched_event_id
                            and url_venue_move[1] == current_location_id):
                        stats['url_venue_moves'] += 1
                        print(f"  URL-VENUE-MOVE e{matched_event_id} l{current_location_id}"
                              f"→l{location_id} (w{website_id}, {url_venue_move[3]})")
                        index.move_event(matched_event_id, location_id,
                                         page=(website_id, url_venue_move[3]))
                    else:
                        url_venue_move = None
                        index.move_event(matched_event_id, location_id)
                else:
                    url_venue_move = None

            # Update location_name/sublocation if currently missing or placeholder
            cursor.execute(
                "SELECT location_name, location_id FROM events WHERE id = %s",
                (matched_event_id,),
            )
            result = cursor.fetchone()
            current_loc = result[0] if result else None
            if result and result[1] is not None:
                effective_location_id = result[1]
            for removed_url in removed_urls:
                index.release_url(matched_event_id, normalize_url_for_identity(removed_url))
            if stored_url or not had_live_dates:
                index.add_url(matched_event_id,
                                 normalize_url_for_identity(link) if stored_url else '',
                                 effective_location_id)
            if is_google_calendar_url(url):  # not stored, still a tell for later listings
                index.add_url(matched_event_id, ce_url_key, effective_location_id)
            # A BL72 move carries its label along: a label that is exactly the
            # old venue's canonical name described the old venue, whoever
            # wrote it, so it follows the pin. Any other label is left to the
            # stale-label rule below (BL72 (b), Condition 1).
            if (url_venue_move and current_loc and effective_location_id == url_venue_move[2]
                    and location_names_by_id.get(effective_location_id)
                    and _norm_location_label(current_loc)
                        == _norm_location_label(location_names_by_id.get(url_venue_move[1]))):
                current_loc = location_names_by_id[effective_location_id]
                cursor.execute("UPDATE events SET location_name = %s WHERE id = %s",
                               (current_loc[:255], matched_event_id))
            if (reviewed_unmapped_schedule is None and location_name
                    and location_name not in ('Not specified', '')):
                # An empty label takes any label; a placeholder ("TBA",
                # "Location not specified") only one that names a place.
                if (not (current_loc or '').strip()
                        or (is_placeholder_location_label(current_loc)
                            and not is_placeholder_location_label(location_name))):
                    update_fields = ["location_name = %s"]
                    update_values = [location_name]
                    if sublocation:
                        update_fields.append("sublocation = %s")
                        update_values.append(sublocation)
                    update_values.append(matched_event_id)
                    cursor.execute(
                        f"UPDATE events SET {', '.join(update_fields)} WHERE id = %s",
                        update_values,
                    )
                    current_loc = location_name

            # Refresh a POPULATED-but-STALE location_name. The label is only
            # rewritten when it is provably our own copy of some *other*
            # location's canonical name rather than a string a source wrote —
            # see resolve_stale_location_name for the discriminator and for why
            # the unconditional refresh was measured and rejected on 2026-08-09.
            # The cheap in-memory pre-filter below keeps the extra query off the
            # ~92% of merges whose label matches no location row at all.
            if (current_loc and effective_location_id
                    and _norm_location_label(current_loc) in location_norm_names
                    and _norm_location_label(current_loc)
                        != _norm_location_label(location_names_by_id.get(effective_location_id))):
                cursor.execute("""
                    SELECT ce.location_id, ce.location_name
                    FROM event_sources es
                    JOIN crawl_events ce ON ce.id = es.crawl_event_id
                    WHERE es.event_id = %s
                """, (matched_event_id,))
                src_rows = cursor.fetchall()
                # This crawl_event is not linked yet: add its own (venue, string).
                label_sources = [(r[0], r[1]) for r in src_rows] + [(location_id, location_name)]
                refreshed = resolve_stale_location_name(
                    current_loc, effective_location_id, location_names_by_id,
                    None, None, sources=label_sources,
                )
                if refreshed:
                    cursor.execute(
                        "UPDATE events SET location_name = %s WHERE id = %s",
                        (refreshed[:255], matched_event_id),
                    )
                    if any(_norm_location_label(raw) == _norm_location_label(current_loc)
                           for _loc, raw in label_sources):
                        stats['stale_labels_followed'] += 1
                        print(f"  LOCNAME-FOLLOWS-PIN e{matched_event_id} "
                              f"l{effective_location_id} '{current_loc}' → '{refreshed}' "
                              "(its sources wrote it at another venue)")

            # Backfill placeholder description/emoji from this source. The two
            # are handled INDEPENDENTLY: an event can have a real description but
            # a missing emoji (e.g. the detail crawl returned an empty emoji and
            # overwrote the listing's), so the emoji must be able to backfill
            # even when the description is already populated — otherwise the
            # event stays emoji-less forever.
            cursor.execute(
                "SELECT description, emoji, name, short_name, event_type FROM events WHERE id = %s",
                (matched_event_id,),
            )
            result = cursor.fetchone()
            current_desc = result[0] if result else None
            current_emoji = result[1] if result else None

            backfill_fields = []
            backfill_values = []
            neutral_name = (merged_screening_display_name(result[2], name)
                            if result and result[4] == 'Screening' else None)
            if neutral_name:
                backfill_fields.append("name = %s")
                backfill_values.append(neutral_name[:500])
                # The short label may be an abbreviation of the full title.
                # The full-name match above already establishes film identity.
                neutral_short = re.sub(
                    r'\s+', ' ', _strip_format_parentheticals(result[3] or '')
                ).strip()
                if neutral_short and neutral_short != result[3]:
                    backfill_fields.append("short_name = %s")
                    backfill_values.append(neutral_short[:255])
            # A routed source's text covers sessions that now live elsewhere.
            first_description = (not session_homes
                                 and description and description != NO_DESCRIPTION
                                 and (not current_desc or current_desc == NO_DESCRIPTION))
            if first_description:
                backfill_fields.append("description = %s")
                backfill_values.append(description)
                # The emoji and Format were chosen from the title alone; now
                # that a source says what the event is, take its emoji and
                # let the classifier (event_type IS NULL) look again.
                if emoji and emoji[:10] != current_emoji:
                    backfill_fields.append("emoji = %s")
                    backfill_values.append(emoji[:10])
                    current_emoji = emoji[:10]
                if result and result[4]:
                    backfill_fields.append("event_type = NULL")
            if not current_emoji or current_emoji == '📅':
                new_emoji = (emoji[:10] if emoji else None) or location_emoji_by_id.get(location_id)
                if new_emoji and new_emoji != current_emoji:
                    backfill_fields.append("emoji = %s")
                    backfill_values.append(new_emoji)
            if backfill_fields:
                backfill_values.append(matched_event_id)
                cursor.execute(
                    f"UPDATE events SET {', '.join(backfill_fields)} WHERE id = %s",
                    backfill_values,
                )

            # Recover ordinary same-source room/text metadata independently of
            # the location-label placeholder and grouped-session paths.
            if reviewed_unmapped_schedule is None:
                refresh_source_metadata(cursor, matched_event_id, ce_id,
                                        today=current_date, edit_logger=edit_logger)
                if not session_homes:
                    refresh_source_session_details(cursor, matched_event_id, ce_id,
                                                   captures.raw_data.get(ce_id))
            # Update tags using majority vote across crawl history. A
            # title-only crawl with no tags still runs it: its [] may be the
            # newest word on an event older crawls tagged with a venue guess.
            current_described = bool(description) and description != NO_DESCRIPTION
            # An instance record (one themed or captioned date listed beside
            # its series) never votes: arriving, it leaves the tags alone; once
            # linked, it is left out of every later vote. See instance_records.
            instance_ids = instance_source_ids(
                cursor, matched_event_id, (ce_id, crawl_result_id, name))
            if ce_id in instance_ids:
                print(f"    INSTANCE-RECORD ce {ce_id} '{name[:60]}' does not vote on "
                      f"event {matched_event_id}'s tags")
            elif tags or not current_described:
                voted_tags = compute_voted_tags(
                    cursor, matched_event_id, tags,
                    curated_tag_set, ancestor_map, root_tags,
                    current_described=current_described,
                    exclude_sources=instance_ids,
                )
                voted_tags = drop_eligibility_only_family(
                    cursor, matched_event_id, voted_tags, ancestor_map)
                # A themed edition's occasion (Halloween) must not outlive its
                # season on the series it merged into. See occasion_tags.
                voted_tags = occasion_tags.gate_event_tags(
                    cursor, matched_event_id, voted_tags, ancestor_map, root_tags,
                    current_date, config_seasons=occasion_seasons)
                # Horror / Film vs / Literature follows the event's type; this
                # source's history gets the same name. See medium_variants.
                voted_tags = medium_variants.gate_event_tags(
                    cursor, matched_event_id, voted_tags, ancestor_map, root_tags, crawl_event_id=ce_id)
                db.upsert_event_tags(cursor, matched_event_id, voted_tags, replace=True)

            # Link crawl_event to existing event
            cursor.execute(
                "INSERT IGNORE INTO event_sources (event_id, crawl_event_id, is_primary) VALUES (%s, %s, FALSE)",
                (matched_event_id, ce_id)
            )
            stats['merged'] += 1
            _note_linked_source(matched_event_id)
            if matched_event_id in new_event_format_hints:
                new_event_format_hints[matched_event_id].update(tags)
            # BL13 dead-keeper tripwire: a hidden row with no redirect decision
            # took this source; report_dead_keepers checks it after the loop.
            if (matched_event_id in index.suppressed
                    and not redirect_handoff  # a hidden survivor (redirect_route_target)
                    and matched_event_id not in url_twin_redirect_survivors
                    and matched_event_id != reviewed_match_id
                    and matched_event_id not in url_twin_reviewed_owners):
                dead_keeper_landings.setdefault(matched_event_id, {
                    'name': index.names.get(matched_event_id, ''), 'sources': [],
                })['sources'].append((ce_id, website_id))

        else:
            # Create new event
            canonical_loc_name = location_names_by_id.get(location_id) if location_id else None
            effective_loc_name = canonical_location_label(location_name, canonical_loc_name)
            # Never create an emoji-less event: AI emoji → venue emoji → 📅.
            effective_emoji = (emoji[:10] if emoji else None) or location_emoji_by_id.get(location_id) or '📅'
            new_event = {
                'name': name[:500],
                'short_name': short_name[:255] if short_name else None,
                'description': description,
                'emoji': effective_emoji,
                'location_id': location_id,
                'location_name': effective_loc_name[:255] if effective_loc_name else None,
                'sublocation': sublocation[:255] if sublocation else None,
                'website_id': website_id,
            }
            cursor.execute("""
                INSERT INTO events (name, short_name, description, emoji, location_id, location_name,
                                   sublocation, website_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, tuple(new_event.values()))
            new_event_id = cursor.lastrowid
            # Log the insert for sync tracking
            if edit_logger:
                edit_logger.log_insert('events', new_event_id, new_event)

            # Add occurrences (times canonicalized by the write helper).
            # The single-occasion guard runs here too: shape (a) of the
            # regression is the extractor emitting the parent run's span on the
            # occasion's OWN crawl_event, so the bad span would otherwise be
            # baked in at creation and re-confirmed by every later crawl.
            created_occurrences = _apply_single_occasion_guard(
                name, name, valid_occurrences, (), event_id=new_event_id,
            )
            _, created_occurrences, _ = coalesce_overnight_occurrences(
                (), created_occurrences)
            db.insert_event_occurrences(
                cursor, new_event_id,
                [(occ[0], occ[1], occ[2], occ[3], i)
                 for i, occ in enumerate(created_occurrences)],
                ignore=True)

            # Add URL
            listing_urls = source_url_listing_set(cursor, source_url_lookup_cache, website_id)
            link = visitor_link(url, captures.raw_data.get(ce_id), listing_urls)
            if link and canonical_url_identity.canonical_url_allowed(
                    cursor, new_event_id, link[:2000], index=url_exclusions):
                cursor.execute(
                    "INSERT INTO event_urls (event_id, url, sort_order) VALUES (%s, %s, 0)",
                    (new_event_id, link[:2000])
                )

            _merge_grouped_event_urls(
                cursor, new_event_id, captures.raw_data.get(ce_id),
                listing_urls, url_exclusions=url_exclusions)

            # Add tags (an occasion only while a date is in its season)
            db.upsert_event_tags(cursor, new_event_id, occasion_tags.gate_event_tags(
                cursor, new_event_id, tags, ancestor_map, root_tags, current_date,
                config_seasons=occasion_seasons))

            # Link crawl_event to new event
            cursor.execute(
                "INSERT IGNORE INTO event_sources (event_id, crawl_event_id, is_primary) VALUES (%s, %s, TRUE)",
                (new_event_id, ce_id)
            )
            captures.claims.setdefault((crawl_result_id, new_event_id), []).append(
                (ce_id, name, ce_url_key))

            # The index describes what was STORED: `created_occurrences`, not the
            # raw crawl set, or a span the guard just dropped would still steer
            # overlap matching for the rest of the batch.
            index.add_event(new_event_id, name, location_id, lat, lng, location_name, website_id,
                            created_occurrences, link)
            if is_google_calendar_url(url):
                index.add_url(new_event_id, ce_url_key, location_id)
            if has_reschedule_notice((name or '') + ' ' + (description or '')):
                rescheduled_event_ids.add(new_event_id)

            stats['new_events'] += 1
            new_event_format_hints[new_event_id] = set(tags)
            delivery_cache[new_event_id] = {incoming_delivery}

        # BL96: a titled slot that landed off its group row takes its slot and
        # page with it (see release_grouped_slot).
        # Every row holding this listing's page is asked, not only a vetoed
        # candidate: a re-listed lineup goes straight to its own row by exact
        # name while the group row still holds its slot.
        linked_event_id = matched_event_id if matched_event_id else new_event_id
        page_holders = ({e['id'] for e in index.by_url.get((website_id, ce_url_key), ())}
                        if ce_url_key and website_id is not None else set())
        for group_id in sorted(page_holders | set(grouped_slot_pages)):
            if (group_id == linked_event_id
                    or _grouped_slot_verdict(group_id) != 'titled-slot'):
                continue
            released = release_grouped_slot(cursor, group_id, ce_url_key, crawl_event_dates,
                                             grouped_slot_pages[group_id], current_date)
            if released is None:
                continue
            kept_rows, page_gone = released
            index.refresh_occurrences(group_id, kept_rows)
            program_profile_cache.pop(group_id, None)
            delivery_cache.pop(group_id, None)  # the source left it: re-read
            if page_gone:
                index.release_url(group_id, ce_url_key)
            stats['grouped_slot_releases'] += 1
            print(f"  BL96 grouped-slot release: {group_id} gives up {ce_url_key}"
                  f"{'' if page_gone else ' (slots only)'} to {linked_event_id} "
                  f"(source {ce_id}, {name})")

    for ce_row in new_crawl_events:
        if ce_row[0] in failed_listings:
            # Judge its site only once the listing merges: it may be the
            # evidence that an event is still on.
            identity_review_websites.add(ce_row[9])
            identity_review_results.add(ce_row[12])
            continue
        cursor.execute('SAVEPOINT merge_listing')
        try:
            _merge_listing(ce_row)
        except Exception as error:
            if len(failed_listings) >= MAX_FAILED_LISTINGS:
                raise
            try:
                cursor.execute('ROLLBACK TO SAVEPOINT merge_listing')
            except mysql.connector.Error:
                raise error  # a deadlock or lost connection took the whole transaction
            connection.commit()
            raise _ListingFailed(ce_row, stats['new_events'], stats['merged']) from error

    connection.commit()
    _report_merge(cursor, stats, index, listing_url_keys, dead_keeper_landings,
                  weekday_split_report, single_occasion_report)

    # ── Post-merge dedup (safety net) ──
    # Catches exact-name duplicates the matching missed, as when extraction
    # gave one event different locations between crawls.
    if stats['new_events'] + earlier_new_events > 0:
        deduped = _retry_on_deadlock(
            _deduplicate_same_name_events, cursor, connection, current_date,
            edit_logger, website_ids=website_ids)
        if deduped > 0:
            print(f"  Post-merge dedup: merged {deduped} duplicate(s)")

    _archive_and_stamp(cursor, connection, audit_context, merge_scope, new_crawl_events,
                       horizon_result_ids, interrupted_results,
                       identity_review_websites, identity_review_results)

    _sweep_expired_occasions(cursor, connection, ancestor_map, root_tags,
                             current_date, occasion_seasons)

    if identity_review_sources:
        print(f"  Pending reviewed identities: {len(identity_review_sources)} source(s); "
              f"archival held for websites {sorted(identity_review_websites)}")
    return stats['new_events'], stats['merged']
