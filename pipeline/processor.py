"""
Event Processing Module

Parses extracted JSON events, enriches with location data, and stores in database.

Key features:
- Sanitizes text (removes HTML, entities, normalizes whitespace)
- Enriches events with location data (coordinates from locations table)
- Creates short names for events (removes redundant location info)
- Processes and normalizes tags (using rules from tag_rules table)
- Handles emoji extraction and validation
- Supports both JSON (structured output) and legacy markdown table formats
"""

import asyncio
import functools
import html
import time
import json
import hashlib
import os
from pathlib import Path
import tempfile
from collections import Counter
from contextlib import asynccontextmanager
import re
import urllib.parse
from html.entities import html5 as html5_entities

import city_config
import subprocess
import unicodedata
from datetime import datetime, timedelta
from types import SimpleNamespace

import regex

import db
import tag_facets
import venue_overrides
import occurrence_provenance
from tag_canonicalization import resolve_tag_name
import crawler
import link_sessions
import site_profiles
from event_name_guards import conversation_subject_mismatch, copied_card_mismatch, game_program_variant_mismatch, library_program_variant_mismatch, named_run_beside_series, named_sub_event_mismatch, participatory_program_variant_mismatch
from event_name_guards import class_show_identity_mismatch, days_and_runs
from symbol_levels import symbol_level_mismatch
from remaining_name_identity import remaining_name_identity_mismatch
from festival_member_identity import (explicit_festival_member_mismatch,
                                      festival_sibling_program_mismatch)
from program_identity import program_profile, conflicting_program_profiles
from companion_identity import companion_parent_side, exhibition_companion_mismatch
# Occurrence-time canonicalization lives in `occurrence_times` (the single
# owner, also used by db.py's write helpers and the merger). The underscore
# aliases keep this module's historical names for callers and scripts.
from occurrence_times import (
    standardize_time as _standardize_time,
    canonical_time as _canonical_time,
    TWELVE_HOUR_RE as _TWELVE_HOUR_RE,
    HHMM_RE as _HHMM_RE,
    HH_RE as _HH_RE,
)
from constants import FUZZY_MATCH_THRESHOLD, PREFIX_MATCH_COVERAGE, get_active_date_window
from crawler import create_safe_filename

# Blocked emoji characters that render poorly
BLOCKED_EMOJI = {'⬜', '□', '◻', '⬛', '■', '▪', '▫', '◼', '◾', '◽', '◿', '▢', '▣', '▤', '▥', '▦', '▧', '▨', '▩'}

from delivery import virtual_tags_for_location


# =============================================================================
# Text Processing Utilities
# =============================================================================

def find_first_emoji(text: str) -> str:
    """
    Finds the first emoji in a string.

    Handles simple emojis, skin-tone modifiers, variation selectors,
    and complex multi-character emojis like family groups.
    Rejects bare ASCII characters (digits 0-9, #, *) which are technically
    in Unicode's Emoji category but render as plain text without keycap sequences.
    """
    emoji_pattern = regex.compile(
        r'(?:\p{Regional_Indicator}{2})'  # Flag emojis
        r'|'
        r'[0-9#*]\uFE0F\u20E3'  # Keycap sequences (e.g. 1️⃣) — must have both VS16 + enclosing keycap
        r'|'
        r'(?![0-9#*])\p{Emoji}'  # Other emoji, excluding bare digits/hash/asterisk
        r'[\uFE0E\uFE0F]?'  # Variation selectors
        r'(?:\p{Emoji_Modifier})?'  # Skin tone modifiers
        r'(?:\u200D\p{Emoji}[\uFE0E\uFE0F]?(?:\p{Emoji_Modifier})?)*'  # ZWJ sequences
    )
    match = emoji_pattern.search(text)
    return match.group(0) if match else ""


# ---------------------------------------------------------------------------
# Ingest normalization for the `emoji` field the extractor returns.
#
# Two failure classes recur, both found by the 2026-09-15 icon-artwork review
# (every example below is a row it had to dismiss by hand from
# `icon_review_queue`):
#
# (a) SKIN-TONE VARIANTS — `🚶🏿`, `🧑🏽‍🎨`, `🧘🏻‍♀️`, `🖐🏽`, `🫱🏾‍🫲🏾`, … The model
#     picks a Fitzpatrick modifier essentially at random. `config/event-icons/
#     noto.json` carries 1,712 aliases of which only **178** are toned, so an
#     arbitrary tone misses the catalog and the frontend renders the fallback
#     calendar icon — while the neutral base is present for all of them
#     (verified: `🚶`, `🧑‍🎨`, `🧘‍♀️` all resolve; their toned forms do not).
#
#     The neutral base is also the form the house palette *wants*, which is the
#     load-bearing half of this decision and comes from the code, not the doc:
#     `scripts/standardize_emoji.propose()` replaces **only the neutral-yellow
#     default** with the house tone (`HOUSE_TONES` / `HOUSE_TONE_OVERRIDES`) and
#     deliberately leaves an already-toned value alone unless `--retone` is
#     passed. So an extraction-supplied tone is a permanent fixed point that the
#     house tone can never reach, whereas a neutral base is exactly the input
#     that pass is built to convert (💃 → 💃🏻, ✍️ → ✍🏼, 🧑‍🍳 → 🧑🏼‍🍳). Stripping at
#     ingest therefore *enables* the house policy rather than fighting it:
#     `pipeline/icon_artwork.md`'s "skin tones are preserved" is a statement
#     about the RENDERER (it never folds a tone away), not a licence for the
#     extractor to invent one.
#
#     Deliberate tones (✊🏿 on a Juneteenth event) remain possible — they are a
#     curator decision made on `events`/`locations` by the standardize pass, and
#     this function only touches values arriving from extraction.
#
#     Tone-stripping a ZWJ sequence must leave it valid: `🏾‍♀️` (a lone modifier
#     joined to a gender sign) degenerates to a bare ZWJ + sign and is rejected,
#     and the toned handshake `🫱🏾‍🫲🏾` folds to `🫱‍🫲`, which is not an emoji at
#     all — it is mapped to `🤝`, the neutral form whose house tone
#     (`HOUSE_TONE_OVERRIDES['🤝'] = 🫱🏾‍🫲🏼`) is the site's two-tone handshake.
#
# (b) THE 5-HEX-DIGIT ARTIFACT — a codepoint above U+FFFF whose 5-digit hex was
#     decoded as 4 digits, leaving the 5th as a literal character: `ὁE`
#     (U+1F41 + "E" → U+1F41E 🐞), `Ὅ6` → 📖, `ᾘ0` → 🦀, `ἸF` → 🎏, `ᾑD` → 🐝,
#     plus the un-decoded literal `὏9` → 📹. Fourteen such values were
#     dismissed on 2026-09-15. The lead character always lands in the Greek
#     Extended block (U+1D00–U+1FFF, i.e. the 4-digit prefix of an emoji
#     codepoint), which is what makes the repair unambiguous: re-decode and keep
#     the result ONLY if it is a pictographic emoji.
#
# Anything that is still not a valid emoji afterwards is rejected and the caller
# falls through to its missing-emoji path (the venue's emoji, or nothing). That
# reject is itself a fix: `process_crawl_result` only *overwrote* the field when
# `find_first_emoji` found something, so a row whose emoji was junk AND whose
# venue had none kept the junk — which is how `clarinet`, `Rex`, `fb7`, `袋` and
# the bare modifier `🏾` (316 crawl_events rows) reached the database.
#
# Deliberately NOT gated on catalog membership: a valid-but-unknown emoji must
# still reach `icon_review_queue` so artwork can be approved for it (that is how
# 😛 and 🧑‍🚒 were resolved). Only malformed values are dropped.
_SKIN_TONE_RE = re.compile('[\U0001F3FB-\U0001F3FF]')
# A whole-string `\uXXXX` / `\uXXXXX` / `\u{XXXXX}` escape that was never decoded.
_EMOJI_LITERAL_ESCAPE_RE = re.compile(
    r'^\s*\\[uU]\+?\{?([0-9A-Fa-f]{4,8})\}?\s*$')   # \uXXXX, \u{XXXXX}, \U000XXXXX
# Greek-Extended lead char + one stray hex digit = a 5-digit codepoint read as 4.
_FIVE_HEX_ARTIFACT_RE = re.compile(r'[ᴀ-῿][0-9A-Fa-f]')
# Tone-stripped two-hand handshake; not an emoji on its own, so fold to `🤝`.
_TONELESS_HANDSHAKE_RE = re.compile('\U0001FAF1‍\U0001FAF2|\U0001FAF2‍\U0001FAF1')
_PICTOGRAPHIC_RE = regex.compile(r'^\p{Extended_Pictographic}$')


def _repair_five_hex_artifact(text: str) -> str:
    """Re-decode `<Greek-Extended char><hex digit>` pairs as one codepoint."""
    def repair(match):
        pair = match.group(0)
        try:
            candidate = chr(int(f'{ord(pair[0]):X}{pair[1]}', 16))
        except (ValueError, OverflowError):
            return pair
        return candidate if _PICTOGRAPHIC_RE.match(candidate) else pair
    return _FIVE_HEX_ARTIFACT_RE.sub(repair, text)


def normalize_extracted_emoji(value: str) -> str:
    """Canonicalize an extractor-supplied emoji, or return '' if unusable.

    Repairs the 5-hex-digit decode artifact, strips skin-tone modifiers back to
    the base emoji (keeping ZWJ sequences valid), and rejects anything that is
    not a renderable emoji or is in `BLOCKED_EMOJI`. See the comment block above
    for why the neutral base — not the extractor's tone — is the canonical
    ingest form.
    """
    if not value:
        return ''
    text = value
    escape = _EMOJI_LITERAL_ESCAPE_RE.match(text)
    if escape:
        try:
            candidate = chr(int(escape.group(1), 16))
        except (ValueError, OverflowError):
            candidate = ''
        if candidate and _PICTOGRAPHIC_RE.match(candidate):
            text = candidate
    text = _repair_five_hex_artifact(text)
    text = _SKIN_TONE_RE.sub('', text)
    # Tone stripping can leave a ZWJ dangling or doubled (`🏾‍♀️`, `🫱🏾‍🫲🏾`).
    text = _TONELESS_HANDSHAKE_RE.sub('\U0001F91D', text)
    text = re.sub('‍{2,}', '‍', text)
    if text.startswith('‍'):
        # The sequence's BASE was the lone skin-tone modifier we just removed
        # (`🏾‍♀️`), so all that survives is a gender/role tail. Nothing says what
        # the extractor meant; reject rather than ship a bare `♀️`.
        return ''
    text = text.strip('‍')
    first = find_first_emoji(text)
    if not first or first in BLOCKED_EMOJI:
        return ''
    return first


def strip_leading_emoji(text: str) -> str:
    """Strips leading emoji characters (and surrounding whitespace) from text."""
    if not text:
        return text
    emoji_pattern = regex.compile(
        r'^(?:\s*(?:'
        r'(?:\p{Regional_Indicator}{2})'  # Flag emojis
        r'|'
        r'(?:\p{Extended_Pictographic}[\uFE0E\uFE0F]?)'  # Pictographic emoji (text- or emoji-default; excludes bare digits/#/*)
        r'[\u20E3]?'  # Keycap combining enclosing
        r'(?:\p{Emoji_Modifier})?'  # Skin tone modifiers
        r'(?:\u200D\p{Extended_Pictographic}[\uFE0E\uFE0F]?(?:\p{Emoji_Modifier})?)*'  # ZWJ sequences
        r'))+\s*'
    )
    return emoji_pattern.sub('', text)


# Every element name an HTML parser gives meaning to, old presentational ones
# included. "<br>" is markup; "<NYC>" is somebody's title.
_HTML_ELEMENTS = frozenset("""
a abbr acronym address animate animatetransform applet area article aside audio b base basefont bdi
bdo bgsound big blink blockquote body br button canvas caption center circle cite code col colgroup
data datalist dd del details dfn dialog dir div dl dt em embed fieldset figcaption figure font
footer foreignobject form frame frameset h1 h2 h3 h4 h5 h6 head header hgroup hr html i iframe image
img input ins isindex kbd keygen label legend li link listing main map mark marquee math menu
menuitem meta meter nav nobr noembed noframes noscript object ol optgroup option output p param path
picture plaintext portal pre progress q rb rp rt rtc ruby s samp script search section select set
slot small source spacer span strike strong style sub summary sup svg table tbody td template
textarea tfoot th thead time title tr track tt u ul use var video wbr xmp
""".split())

_MARKUP_RE = re.compile(
    r'<!--.*?-->|<[!?][A-Za-z\[][^>]*>'          # comment, doctype, processing instruction
    r'|<(?P<close>/?)(?P<name>[A-Za-z][^\s/>]*)(?P<rest>[^>]*)>', re.DOTALL)
# A tag cut off before its ">" goes live once other markup follows it.
_CUT_TAG_RE = re.compile(r'<(?P<name>[A-Za-z][^\s/>]*)(?P<rest>.*)', re.DOTALL)
_HANDLER_ATTRIBUTE_RE = re.compile(r'\bon[a-z]+\s*=', re.IGNORECASE)

_HTML_ENTITY_RE = re.compile(r'&(#?[A-Za-z0-9]+);')
_ENTITY_TEXT = {
    '&nbsp;': ' ', '&rsquo;': "'", '&lsquo;': "'", '&rdquo;': '"', '&ldquo;': '"',
}


def _markup_to_space(match):
    if match.group('name') is None or match.group('close'):
        return ' '
    name, rest = match.group('name').lower(), match.group('rest')
    if '=' in name + rest:
        return ' '
    # An element name can also open a bracketed title ("<Body Language>"), so
    # one followed by bare words is a tag only in the lower case of markup.
    if name in _HTML_ELEMENTS and (not rest.strip(' \t\r\n/') or rest == rest.lower()):
        return ' '
    return match.group(0)


def _strip_tags(text):
    """Replace HTML tags with a space, by the rule a browser opens one with.

    A tag needs a letter (or "/", "!", "?") right after "<", so "<3", "<>",
    "<->" and "Ages < 5" are text. So is a bracketed title: sources print
    "<TWO DECADES>" and "S<per Tuesday", and a word that is no element and has
    no attribute does nothing in a page."""
    if '<' not in text:
        return text
    text = _MARKUP_RE.sub(_markup_to_space, text)
    cut = _CUT_TAG_RE.search(text, text.rfind('>') + 1)
    if cut and '=' in cut.group('rest') and (
            cut.group('name').lower() in _HTML_ELEMENTS
            or _HANDLER_ATTRIBUTE_RE.search(cut.group('rest'))):
        text = text[:cut.start()]
    return text


def _decode_entity(match):
    token = match.group(0)
    if token in _ENTITY_TEXT:
        return _ENTITY_TEXT[token]
    if token[1] == '#':
        return html.unescape(token)
    return html5_entities.get(token[1:], token)


def sanitize_text(text):
    """Removes HTML tags, entities, and normalizes whitespace."""
    if not text:
        return text

    # Decode BEFORE stripping, and repeat until nothing changes: an escaped tag
    # ("&lt;img ...&gt;", or "&amp;lt;" escaped twice) is a tag once decoded, and
    # some readers of this text decode it again. Every pass that changes the
    # text shortens it, so this ends.
    previous = None
    while text != previous:
        previous = text
        text = _HTML_ENTITY_RE.sub(_decode_entity, text)
        # Remove invisible Unicode characters (one can hide a tag's "<")
        for char in ['\u200b', '\u200c', '\ufeff', '\u00ad']:
            text = text.replace(char, '')
        text = _strip_tags(text)

    # Normalize curly apostrophes
    text = text.replace(''', "'").replace(''', "'")

    # Replace newlines/tabs with spaces
    text = text.replace('\n', ' ').replace('\r', ' ').replace('\t', ' ')

    # Normalize whitespace
    text = re.sub(r'\s+', ' ', text)
    return text.strip()


def create_short_name(name):
    """Creates a shortened version of the event name for search results."""
    if not name:
        return name

    short_name = name

    # Remove common prefixes
    prefix_patterns = [
        r'^Exhibition\s*[–:\-]\s*', r'^Talks?\s*[:\-]\s*',
        r'^Screening\s*[:\-]\s*', r'^Performance\s*[:\-]\s*',
        r'^Concert\s*[:\-]\s*', r'^Event\s*[:\-]\s*',
    ]
    for pattern in prefix_patterns:
        short_name = re.sub(pattern, '', short_name, flags=re.IGNORECASE)

    # Extract subtitle if title is long and has colon (not time)
    if len(short_name) > 40 and ':' in short_name:
        colon_idx = short_name.index(':')
        before_colon = short_name[:colon_idx]
        after_colon = short_name[colon_idx+1:]
        is_time_colon = (before_colon and before_colon[-1].isdigit() and
                         after_colon and after_colon[0].isdigit())
        if not is_time_colon:
            parts = short_name.split(':', 1)
            if len(parts[1].strip()) > 3:
                short_name = parts[1].strip()

    # Remove metadata after dash
    short_name = re.sub(r'\s+[-–]\s+.*\b(?:20\d{2}|at\s+\w).*$', '', short_name, flags=re.IGNORECASE)

    # Remove parenthetical details
    short_name = re.sub(r'\s*\([^)]*\)', '', short_name)

    # Remove Q&A, performer, venue suffixes — only if name exceeds the map
    # label width (matches MAX_LEN in src/js/map/mapManager.js). Short titles
    # like "Java with Jo Anne" fit on the label and shouldn't be over-shortened.
    LABEL_MAX_LEN = 22
    if len(short_name) > LABEL_MAX_LEN:
        short_name = re.sub(r'\s*[-–]\s*Q&A\s+with\s+.*$', '', short_name)
        short_name = re.sub(r'\s*\\?\s*\|\s*with\s+.*$', '', short_name)
        short_name = re.sub(r'\s+w/\s+.*$', '', short_name)
        short_name = re.sub(r'\s+with\s+.*$', '', short_name, flags=re.IGNORECASE)
        short_name = re.sub(r'\s+at\s+.*$', '', short_name, flags=re.IGNORECASE)
        short_name = re.sub(r'\s*@.*$', '', short_name)
        _region_tok = city_config.region_tag_token()
        if _region_tok:
            short_name = re.sub(rf'\s+in\s+{re.escape(_region_tok)}\s*[-–].*$', '', short_name)

    # Remove date patterns
    short_name = re.sub(r'\s*[-–]\s*(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),\s+.*$', '', short_name)
    months = r'(?:January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec)'
    short_name = re.sub(rf'\s+{months}\s+\d{{1,2}}(?:st|nd|rd|th)?\s+(.+?)\s+\d{{1,2}}:\d{{2}}\s*(?:am|pm|AM|PM)?$', r' \1', short_name, flags=re.IGNORECASE)
    short_name = re.sub(rf'\s+{months}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:\s+\d{{1,2}}:\d{{2}}\s*(?:am|pm|AM|PM)?)?$', '', short_name, flags=re.IGNORECASE)

    # Remove day + time patterns
    days_short = r'(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)'
    short_name = re.sub(rf'\s*[-–]\s*{days_short}(?:\s+\d{{1,2}}:\d{{2}}\s*(?:am|pm)|\s*[-–]\s*\d{{1,2}}:\d{{2}}\s*(?:am|pm))?(?:\s*[-–]\s*{months})?$', '', short_name, flags=re.IGNORECASE)

    # Remove trailing times with am/pm
    short_name = re.sub(r'\s+\d{1,2}:\d{2}\s*(?:am|pm)$', '', short_name, flags=re.IGNORECASE)
    short_name = re.sub(r'\s+\d{1,2}\s*(?:am|pm)$', '', short_name, flags=re.IGNORECASE)

    return re.sub(r'\s+', ' ', short_name).strip()


# =============================================================================
# Tag Ancestor Map (loaded from database tag_hierarchy)
# =============================================================================

_tag_ancestor_data = None

def _load_tag_ancestor_map(cursor=None):
    """Load tag hierarchy from database, build ancestor map.

    Returns (ancestor_map, root_tags) where:
      - ancestor_map: dict mapping normalized_tag_name -> set of ancestor tag names
      - root_tags: set of normalized names for root tags (no parents, excl. Free/Virtual)

    If cursor is None, returns cached data (or empty defaults).
    """
    global _tag_ancestor_data
    if _tag_ancestor_data is not None:
        return _tag_ancestor_data

    if cursor is None:
        return {}, set()

    _tag_ancestor_data = db.build_tag_ancestor_map(cursor)
    return _tag_ancestor_data


def load_tag_context(cursor):
    """Load the tag-processing context: (tag_rules, ancestor_map, root_tags, disambiguation_rules).

    `tag_rules` has the tag aliases merged into its 'rewrite' dict (aliases
    override rewrites). The ancestor map comes from _load_tag_ancestor_map, which
    is process-cached, so repeated calls within a run reuse the same data
    (tag_hierarchy is immutable mid-run). Consolidates the identical block that
    process_events and crawl_event_details previously built inline.
    """
    tag_rules = db.get_tag_rules(cursor)
    tag_rules['rewrite'].update(db.get_tag_aliases(cursor))  # aliases override rewrites
    ancestor_map, root_tags = _load_tag_ancestor_map(cursor)
    disambiguation_rules = db.get_tag_disambiguations(cursor)
    return tag_rules, ancestor_map, root_tags, disambiguation_rules


# =============================================================================
# Tag Processing
# =============================================================================

def _disambiguate(alias_norm, processed_tags, disambiguation_rules, ancestor_map):
    """Resolve an ambiguous tag alias to a specific variant based on co-tags.

    Scoring: each rule's context contributes points to its variant equal to how
    many co-tags are the context tag itself or descendants of it. The variant
    with the highest score wins. Ties are broken by max priority among the
    rules that contributed. If no rule scored, the unconditional fallback
    (rule with ctx_name=None) is used. Returns the target tag name, or None.
    """
    rules = disambiguation_rules.get(alias_norm)
    if not rules:
        return None
    co_tag_keys = {db.normalize_tag_key(t) for t in processed_tags}
    # Build a per-co-tag ancestor set so we can count descendants relative to a context
    co_tag_ancestor_sets = {
        k: {db.normalize_tag_key(a) for a in ancestor_map.get(k, set())}
        for k in co_tag_keys
    }

    fallback = None
    variant_scores = {}  # target_name -> {'score': int, 'priority': int}
    for rule in rules:
        ctx = rule['ctx_name']
        target = rule['target_name']
        priority = rule['priority']
        if ctx is None:
            if fallback is None:
                fallback = target
            continue
        score = 0
        if ctx in co_tag_keys:
            score += 1
        for k, anc in co_tag_ancestor_sets.items():
            if ctx in anc:
                score += 1
        if score == 0:
            continue
        v = variant_scores.setdefault(target, {'score': 0, 'priority': priority})
        v['score'] += score
        v['priority'] = max(v['priority'], priority)

    if not variant_scores:
        return fallback
    return max(variant_scores.items(),
               key=lambda kv: (kv[1]['score'], kv[1]['priority']))[0]


def _ambiguous_order(aliases, disambiguation_rules, ancestor_map):
    """Order ambiguous names so that one which can be another's context goes first.

    `SoloShow` + `Comedy`: Comedy is ambiguous too (live or film), so in listed
    order the solo show was resolved before any co-tag existed. Names that wait
    for each other keep their listed order.
    """
    pending = list(dict.fromkeys(aliases))
    if len(pending) < 2:
        return pending
    contexts, meanings = {}, {}
    for alias in pending:
        rules = disambiguation_rules.get(alias, ())
        contexts[alias] = {r['ctx_name'] for r in rules if r['ctx_name']}
        keys = {db.normalize_tag_key(r['target_name']) for r in rules}
        meanings[alias] = keys | {db.normalize_tag_key(a) for k in keys
                                  for a in (ancestor_map or {}).get(k, ())}
    ordered = []
    while pending:
        alias = next((a for a in pending if not any(
            contexts[a] & meanings[b] for b in pending if b != a)), pending[0])
        pending.remove(alias)
        ordered.append(alias)
    return ordered


FREE_TAG = 'Free'

# Wording in an event's own name or description that means it may cost money.
# It only ever withholds a website's default Free, so a false hit ("$20 gift
# card giveaway") errs towards not calling a paid event free.
_PRICE_WORDING_RE = re.compile(
    r"\$\s?\d{1,3}(?:\.\d\d)?(?![\d,]|\.\d|\s*(?:million|billion|trillion|k\b))|"
    r"\b(?:suggested donation|cash only|check or money order|gala|book\s?sale|fundraiser|"
    r"fundraising (?:event|night|dinner|party)|box office|"
    r"free with (?:\w+ )?admission|drink minimum)\b|"
    r"\b(?:materials?|supply|supplies|registration|program|course|class|entry|admission|"
    r"non-?refundable) fees?\b|"
    r"\b(?:smart|safe|defensive) driv(?:er|ing)|\bdriver safety\b", re.IGNORECASE)


def process_tags(row_dict, tag_rules, extra_tags=None, ancestor_map=None, root_tags=None,
                 disambiguation_rules=None):
    """Processes the 'hashtags' field (string or list) into a list of 'tags'.

    `extra_tags` are the website's default tags. A default Free is withheld when
    the row's name, description or `listing_description` (the stored text a detail
    page is about to replace) has price wording; a Free among the hashtags stays.
    """
    if 'hashtags' not in row_dict:
        return row_dict

    hashtags_field = row_dict.pop('hashtags')
    rewrite_rules = tag_rules.get('rewrite', {})
    canonical = tag_rules.get('canonical', {})
    exclude_list = set(tag_rules.get('exclude', []))
    disambiguation_rules = disambiguation_rules or {}

    # Handle both list (JSON) and string (markdown) formats
    if isinstance(hashtags_field, list):
        # Extractors can retain the hashtag marker in JSON arrays too. Strip
        # only a leading marker: a literal sharp in C# / F# is part of the name.
        cleaned = (tag.strip().lstrip('#').strip().rstrip(',').strip()
                   for tag in hashtags_field)
        raw_tags = [tag for tag in cleaned if tag]
    else:
        raw_tags = [tag.strip().rstrip(',') for tag in hashtags_field.split('#') if tag.strip()]

    processed_tags = []
    seen_tags = set()
    deferred_ambiguous = []

    # Add extra_tags first
    if extra_tags:
        priced = _PRICE_WORDING_RE.search(' '.join(
            str(row_dict.get(k) or '') for k in ('name', 'description', 'listing_description')))
        for tag in extra_tags:
            tag = resolve_tag_name(tag, rewrite_rules, canonical, disambiguation_rules)
            tag_normalized = db.normalize_tag_key(tag)
            if priced and tag_normalized == db.normalize_tag_key(FREE_TAG):
                continue
            if tag_normalized in disambiguation_rules:
                deferred_ambiguous.append(tag_normalized)
                continue
            if tag_normalized not in exclude_list and tag_normalized not in seen_tags:
                processed_tags.append(tag)
                seen_tags.add(tag_normalized)

    # Region prefix/suffix patterns are constant for the whole call (lru_cached
    # config); compile once. Empty token => no-op, same as the inline guard.
    _region_tok = city_config.region_tag_token()
    if _region_tok:
        _rt = re.escape(_region_tok)
        _region_prefix_pat = re.compile(rf'^{_rt}\s+', re.IGNORECASE)
        _region_suffix_pat = re.compile(rf'\s+{_rt}$', re.IGNORECASE)
    else:
        _region_prefix_pat = None
        _region_suffix_pat = None

    for tag in raw_tags:
        # Add spaces in camelCase
        processed_tag = re.sub(r'(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])', ' ', tag).strip()
        processed_tag = re.sub(r'([a-zA-Z])(\d+)', r'\1 \2', processed_tag)

        # Fix name patterns
        processed_tag = re.sub(r'\bMc\s+([A-Z])', r'Mc\1', processed_tag)
        processed_tag = re.sub(r'\bO\s+([A-Z])', r"O'\1", processed_tag)
        processed_tag = re.sub(r'\bSt\s+([A-Z])', r'St. \1', processed_tag)

        # Apply rewrite rules
        lookup_tag = db.normalize_tag_key(processed_tag)

        # Defer ambiguous tags for second-pass resolution once co-tags are known
        if lookup_tag in disambiguation_rules:
            deferred_ambiguous.append(lookup_tag)
            continue

        final_tag = resolve_tag_name(processed_tag, rewrite_rules, canonical, disambiguation_rules)

        # Lowercase connecting words
        final_tag = re.sub(r'(?<!^)\b(A|And|Of|The|Or|In|At|On|For|To|With|From|By)\b',
                          lambda m: m.group(1).lower(), final_tag)

        # Fix number patterns
        final_tag = re.sub(r'\b(\d+)\s+K\b', r'\1K', final_tag)
        final_tag = re.sub(r'\b(\d+)\s+D\b', r'\1D', final_tag)
        final_tag = re.sub(r'(\d+)(St|Nd|Rd|Th)\b', lambda m: m.group(1) + m.group(2).lower(), final_tag)
        final_tag = re.sub(r'\b([A-Z])&([a-z])\b', lambda m: m.group(1) + '&' + m.group(2).upper(), final_tag)

        # Remove region prefix/suffix (e.g. "NYC Comedy" -> "Comedy")
        if _region_prefix_pat is not None:
            final_tag = _region_prefix_pat.sub('', final_tag)
            final_tag = _region_suffix_pat.sub('', final_tag)

        # Region/name formatting can expose another alias or split a known name.
        final_tag = resolve_tag_name(final_tag, rewrite_rules, canonical, disambiguation_rules)
        final_tag_lookup = db.normalize_tag_key(final_tag)
        if final_tag_lookup in disambiguation_rules:
            deferred_ambiguous.append(final_tag_lookup)
            continue
        if final_tag_lookup not in exclude_list and final_tag_lookup not in seen_tags:
            processed_tags.append(final_tag)
            seen_tags.add(final_tag_lookup)

    # Derive ancestor tags from the database hierarchy
    if ancestor_map is None or root_tags is None:
        ancestor_map, root_tags = _load_tag_ancestor_map()

    # Second pass: resolve deferred ambiguous tags now that co-tags are known
    for alias_norm in _ambiguous_order(deferred_ambiguous, disambiguation_rules, ancestor_map):
        target = _disambiguate(alias_norm, processed_tags, disambiguation_rules, ancestor_map)
        if target is None:
            continue
        target_norm = db.normalize_tag_key(target)
        if target_norm in seen_tags or target_norm in exclude_list:
            continue
        processed_tags.append(target)
        seen_tags.add(target_norm)

    if ancestor_map:
        ancestors_to_add = set()
        for tag in processed_tags:
            key = db.normalize_tag_key(tag)
            for ancestor in ancestor_map.get(key, set()):
                if db.normalize_tag_key(ancestor) not in seen_tags:
                    ancestors_to_add.add(ancestor)
        for anc in sorted(ancestors_to_add):
            processed_tags.append(anc)
            seen_tags.add(db.normalize_tag_key(anc))

        # BL23: eligibility never implies Family. A hashtag Family beside only
        # AllAges/BeginnerFriendly (no Family-descendant tag, no website Family
        # tag, no kids/families wording in the name or description) is dropped.
        family_key = db.normalize_tag_key(tag_facets.FAMILY_TAG)
        if (family_key in seen_tags
                and family_key not in {db.normalize_tag_key(t) for t in (extra_tags or ())}):
            intent = [t for t in processed_tags if tag_facets.FAMILY_TAG in
                      ancestor_map.get(db.normalize_tag_key(t), ())]
            text = ' '.join(str(row_dict.get(k) or '') for k in ('name', 'description'))
            if tag_facets.eligibility_only_family(processed_tags, intent, text):
                processed_tags = [t for t in processed_tags
                                  if db.normalize_tag_key(t) != family_key]
                seen_tags.discard(family_key)

        # Fallback: add "Other" if no root-level tag was assigned
        # (Free/Virtual are cross-cutting and don't count as root tags)
        has_root = any(
            db.normalize_tag_key(t) in root_tags for t in processed_tags
        )
        if not has_root and 'other' not in seen_tags:
            processed_tags.append('Other')
            seen_tags.add('other')

    row_dict['tags'] = processed_tags
    return row_dict


def filter_by_tag(processed_row, tag_rules):
    """Filters a row based on removable tags."""
    tags_to_remove = set(tag_rules.get('remove', []))
    event_tags = set(db.normalize_tag_key(tag) for tag in processed_row.get('tags', []))
    return event_tags.isdisjoint(tags_to_remove)


# =============================================================================
# Date/Time Processing
# =============================================================================

# Grace period (days) for events with a start_date in the past but no
# explicit end_date. Covers multi-session events where only the first date
# was extracted, recently-ended one-offs whose listing hasn't updated yet,
# and timezone edge cases. Events with an explicit end_date ignore this
# grace and are rejected as soon as end_date < today.
PAST_START_GRACE_DAYS = 7

# An open-ended RUN (a gallery/museum show listed only by its opening date —
# "Opened May 28, 2026") has a past start_date and no end_date at all, so the
# PAST_START_GRACE_DAYS branch below rejected it on day 8 as 'end_in_past'. A
# rejected row never becomes a crawl_event, so archive_outdated_events then
# archives a show that is still on the wall (w2322 Figure/Ground, rejected on
# six consecutive crawls). This is the MIRROR IMAGE of the "Through Aug 22"
# case handled inside filter_by_date: that one has a real end and no start,
# this one a real start and no end. A run has no natural end date, so cap it at
# a horizon that comfortably outlives the crawl cadence and let
# absence-from-crawl do the archiving when the show actually closes.
OPEN_RUN_HORIZON_DAYS = occurrence_provenance.OPEN_RUN_HORIZON_DAYS  # 60
# Row key naming an endpoint filter_by_date synthesized (never a source date).
# Carried per occurrence by group_event_occurrences and stored in the raw_data
# sidecar, so the merger can tell a sliding horizon from a published closing.
SYNTHESIZED_ENDPOINT_KEY = '_synthesized_endpoint'

# Explicit exhibition spans are exempt from the 400-day duration guard, but a
# museum's PERMANENT galleries are often published with placeholder bounds
# rather than real ones (MoMI "Behind the Screen" 1988-09-10 -> 2030-09-10,
# "Reflected Forms" 2023 -> 2043). The Tribe API's old `start_date=${today}`
# filter hid them; `ends_after` (2026-10-02) returns them, and an accepted span
# would pin the show on the map every day for years. A span that opened more
# than this many years ago, or closes more than this many years out, is treated
# as a placeholder. Measured 2026-10-02: 0 active events exceed either bound,
# while the 11 genuine >400-day exhibition runs all fall inside them.
PLACEHOLDER_SPAN_PAST_YEARS = 10
PLACEHOLDER_SPAN_FUTURE_YEARS = 5

# Tags that mark a row as a RUN rather than a one-off occasion. Only these get
# a past start_date with no end_date read as "still on view" instead of "over";
# a concert from last month must keep being rejected. Gating on the row's own
# tags rather than on the dates is what keeps the blast radius tiny: replayed
# over 144,424 extracted occurrences from 7 days of crawls, this changes 11
# decisions across 4 events and newly rejects nothing.
_OPEN_RUN_TAGS = occurrence_provenance.OPEN_RUN_TAGS


def _is_open_ended_run(row_dict, slot=None, dated_slots=1):
    """True when a past, start-only slot is a gallery/museum run still on view.

    All three must hold:
    - the row's own tags mark it as a run. Reads both `hashtags` (raw extractor
      output, still present at the filter_by_date call site — process_tags pops
      it later) and `tags` (post-processing), and tolerates either a list or a
      comma-separated string;
    - the slot (`slot`, default the row itself) has no clock. A timed start-only
      slot is one attendable session — an opening reception, an open-house
      day — not a run;
    - it is the event's only dated slot (`dated_slots`). "Opened May 28" is one
      date; an event that enumerates several is a schedule of sessions, and its
      past ones are over. Giving each its own horizon stacked them into
      overlapping months-long spans (e297825 Verdant Earth: six May–June
      gallery days, each stretched to crawl date + 60 on two crawls → twelve
      rows ending Dec 19 and Dec 23, 2026-10-26).
    """
    slot = row_dict if slot is None else slot
    if dated_slots > 1 or (slot.get('start_time') or '').strip() \
            or (slot.get('end_time') or '').strip():
        return False
    for field in ('hashtags', 'tags'):
        raw = row_dict.get(field)
        if not raw:
            continue
        values = raw.split(',') if isinstance(raw, str) else raw
        for tag in values:
            if str(tag).strip().lower().replace(' ', '').replace('-', '') in _OPEN_RUN_TAGS:
                return True
    return False


def _is_explicit_exhibition_span(row_dict):
    """A dated, untimed exhibition run can legitimately last over a year.

    Require both supplied endpoints, before filter_by_date synthesizes either
    one. Broad art/gallery tags also describe talks and classes, so only an
    explicit exhibition tag qualifies. Timed sessions keep the duration guard.
    """
    if (not row_dict.get('start_date') or not row_dict.get('end_date')
            or (row_dict.get('start_time') or '').strip()
            or (row_dict.get('end_time') or '').strip()):
        return False
    for field in ('hashtags', 'tags'):
        raw = row_dict.get(field) or []
        values = raw.split(',') if isinstance(raw, str) else raw
        if any(str(tag).strip().lower() in
               {'exhibition', 'exhibitions', 'exhibit', 'exhibits'} for tag in values):
            return True
    return False


def _is_source_listing_metadata(row_dict, effective_url, source_url):
    """A dated calendar session remains an event without a detail URL or blurb."""
    return (not (row_dict.get('start_date') or row_dict.get('end_date'))
            and _description_is_blank(row_dict.get('description'))
            and site_profiles.is_listing_url(effective_url, source_url))


def filter_by_date(row_dict, current_date, future_limit_date, dated_slots=1,
                   open_ranges=frozenset()):
    """Filters a row based on its start and end dates.

    `dated_slots` is how many dated rows the row's event extracted with; only a
    sole slot can be an open-ended run (`_is_open_ended_run`). `open_ranges` is
    the start dates the page prints as "<date> – ongoing"
    (`occurrence_provenance.open_range_starts`).

    Returns (True, None) if the row passes, or (False, reason) if rejected.
    Reason is one of: 'start_too_future', 'end_in_past', 'duration_too_long', 'placeholder_span',
    'invalid_date'.

    When end_date is present, rejects as soon as end_date < today.
    When end_date is absent, allows a PAST_START_GRACE_DAYS grace period
    before rejecting so multi-session events and recently-ended listings
    aren't dropped on day 1.

    Open-ended runs ("Through Aug 22") arrive with an end_date and NO
    start_date; row_dict['start_date'] is backfilled with today so the row
    survives (see below).

    Explicit, untimed exhibition spans may exceed 400 days, and so may an
    open-ended run the page itself prints as open ("Mar 8, 2025–ongoing").
    Other missing endpoints and timed/non-exhibition events retain the guard.
    """
    start_date_str = (row_dict.get('start_date') or '').strip()
    end_date_str = (row_dict.get('end_date') or '').strip()
    explicit_exhibition_span = bool(start_date_str and end_date_str
                                    and _is_explicit_exhibition_span(row_dict))
    announced_open_run = False

    # Open-ended run: an exhibition listed only by its closing date ("Through
    # Aug 22") comes back from Gemini as {"start_date": null, "end_date":
    # "2026-08-22"}. strptime('') used to raise here, the row was rejected as
    # 'invalid_date', and — because a rejected row never becomes a crawl_event —
    # archive_outdated_events then archived the show as absent-from-crawl while
    # it was still on the page (MoMA's Marcel Duchamp, e66269, across three
    # crawls). The run IS happening today, so today is the correct start.
    # Rows with NEITHER date fall through unchanged and stay 'invalid_date'.
    if not start_date_str and end_date_str:
        try:
            open_run_end = datetime.strptime(end_date_str, '%Y-%m-%d').date()
        except (ValueError, TypeError):
            return False, 'invalid_date'
        if open_run_end < current_date:
            return False, 'end_in_past'
        start_date_str = current_date.strftime('%Y-%m-%d')
        row_dict['start_date'] = start_date_str
        # An as-of date, not a published opening (occurrence_provenance).
        row_dict[SYNTHESIZED_ENDPOINT_KEY] = occurrence_provenance.START_AS_OF_CRAWL

    try:
        start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
        if start_date > future_limit_date:
            return False, 'start_too_future'

        if end_date_str:
            end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
            if end_date < current_date:
                return False, 'end_in_past'
            duration_days = (end_date - start_date).days
        else:
            # No explicit end_date: grace period on start_date
            duration_days = 0
            if start_date < current_date - timedelta(days=PAST_START_GRACE_DAYS):
                if not _is_open_ended_run(row_dict, dated_slots=dated_slots):
                    return False, 'end_in_past'
                # Open-ended run: real opening date, no closing date. Give it a
                # bounded horizon anchored on TODAY, so every crawl slides it
                # forward and the show stays on the map until it actually drops
                # off the page. The duration_too_long guard below still rejects
                # a scrape-artifact opening from years ago, unless the page
                # prints this very date as an open range: MoMA's mural "Mar 8,
                # 2025–ongoing" passed 400 days with its horizon and was
                # dropped while on the wall (BL12, 2026-12-26). The extracted
                # description is not enough: a replay had "currently on view"
                # for shows whose page gave a closing date long past.
                announced_open_run = start_date.isoformat() in open_ranges
                open_run_end = current_date + timedelta(days=OPEN_RUN_HORIZON_DAYS)
                end_date_str = open_run_end.strftime('%Y-%m-%d')
                row_dict['end_date'] = end_date_str
                row_dict[SYNTHESIZED_ENDPOINT_KEY] = occurrence_provenance.END_OPEN_RUN_HORIZON
                duration_days = (open_run_end - start_date).days

        if duration_days > 400 and not (explicit_exhibition_span or announced_open_run):
            return False, 'duration_too_long'
        if (explicit_exhibition_span or announced_open_run) and (
                start_date < current_date - timedelta(days=365 * PLACEHOLDER_SPAN_PAST_YEARS)):
            return False, 'placeholder_span'
        if explicit_exhibition_span and (
                end_date > current_date + timedelta(days=365 * PLACEHOLDER_SPAN_FUTURE_YEARS)):
            return False, 'placeholder_span'
    except (ValueError, TypeError):
        return False, 'invalid_date'
    return True, None


# URL path segments too generic to use for grounding checks (they appear
# in site navigation / home page, not as unique event identifiers).
_GENERIC_URL_SEGMENTS = {
    '', 'events', 'event', 'calendar', 'schedule', 'programs', 'program',
    'shows', 'show', 'upcoming', 'news', 'home', 'index', 'page',
    'performances', 'performance', 'exhibitions', 'exhibition',
    'whats-on', 'tickets', 'ticket',
}


def _url_grounded_in_content(url, crawled_content):
    """Check whether an extracted event URL can be found in the crawled content.

    Returns True if the URL's meaningful path segment is present in content
    (likely a real event link the AI saw), False if not (likely hallucinated).

    Returns True for URLs we can't meaningfully check (no path, only generic
    segments, or very short tokens) to avoid false-positive rejections.
    """
    if not url or not crawled_content:
        return True

    # Strip protocol and query/fragment
    cleaned = re.sub(r'^https?://', '', url, flags=re.IGNORECASE)
    cleaned = cleaned.split('?', 1)[0].split('#', 1)[0].rstrip('/')
    parts = cleaned.split('/', 1)
    if len(parts) < 2 or not parts[1]:
        # Domain-only URL (e.g. https://venue.com/) — can't ground, skip check
        return True

    path = parts[1]
    # Find the most distinctive segment: longest non-generic path piece
    segments = [s for s in path.split('/') if s]
    candidate_segments = [
        s for s in segments
        if s.lower() not in _GENERIC_URL_SEGMENTS and len(s) >= 6
    ]
    if not candidate_segments:
        # Nothing distinctive to check (e.g. /events/123 numeric-only)
        # Fall back to full path substring if it's long enough
        if len(path) >= 10:
            return path in crawled_content
        return True

    # At least one distinctive segment must appear in the content
    return any(seg in crawled_content for seg in candidate_segments)


def log_rejection(cursor, crawl_result_id, website_id,
                  rejection_type, stage, event_name=None, event_url=None,
                  start_date=None, end_date=None, details=None):
    """Log an extraction/detail-crawl rejection for later investigation.

    Writes to the extraction_rejections table. Does not raise on failure —
    logging must never break the pipeline.
    """
    try:
        cursor.execute(
            """INSERT INTO extraction_rejections
               (crawl_result_id, website_id, rejection_type, stage, event_name,
                event_url, extracted_start_date, extracted_end_date, details)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                crawl_result_id, website_id, rejection_type, stage,
                (event_name or '')[:500] or None,
                (event_url or '')[:2000] or None,
                start_date if start_date else None,
                end_date if end_date else None,
                details,
            ),
        )
    except Exception as e:
        print(f"    - Warning: failed to log rejection: {e}")


# High-precision "this is not a real public event" name patterns. Kept
# deliberately conservative — these must (almost) never match a genuine event,
# since matches are dropped at extraction time before they ever become a
# crawl_event. Broader / fuzzier heuristics live in
# scripts/find_review_candidates.py, which only flags events for human review.
# Patterns are matched case-insensitively against the (sanitized) event name.
_NON_EVENT_NAME_PATTERNS = [
    # Calls for submissions / applications / grants (not attendable events)
    r'\bopen call\b',
    # "Call to Artists" is the same notice as "Call for Artists" — arts councils
    # use the two interchangeably ("The Art Guild presents Call to Artist:
    # Abstract Perspectives", e235646 w1716 Huntington Arts Council, which
    # reached the map and was hand-suppressed at classification on 2026-08-29).
    # Corpus-checked over all 204,375 events: the `to` arm adds 6 rows /
    # 5 distinct names, every one a genuine call for entries, 0 false positives.
    #
    # 2026-09-02: the noun list was too short and had no room for a qualifier,
    # so the marker being INSIDE the title rather than a prefix was never the
    # problem -- the words after "for" were. e238812 "Arts on Terry - Call for
    # Street Artists & Live Painters" and e238813 "CALL FOR MUSIC ... Spotlight
    # Stage @ Arts on Terry" (both w1970) reached classification and were
    # hand-suppressed. Two changes: up to two qualifier words may sit between
    # the preposition and the noun ("Street Artists", "Mural Artists",
    # "Artisan Vendors", "Visual Artists", "Nonfiction Submissions"), and the
    # noun list now covers the rest of the disciplines an arts council
    # solicits. Corpus-checked over all 208,019 events: 33 -> 50 matches, and
    # all 17 added rows are genuine calls for entries -- 0 false positives.
    r'\bcalls?\s+(?:for|to)\s+(?:[\w\'-]+[\s-]+){0,2}'
    r'(?:artists?|art|artworks?|submissions?|entries|proposals|papers?|works?|'
    r'applicants?|applications?|vendors?|volunteers?|participants?|exhibitors?|'
    r'sponsors?|nominations?|nominees?|speakers?|panelists?|presenters?|'
    r'performers?|music|musicians?|bands?|singers?|songwriters?|djs?|dancers?|'
    r'comedians?|poets?|writers?|authors?|filmmakers?|films?|photographers?|'
    r'designers?|makers?|chefs?|models?|actors?|painters?|muralists?|curators?|'
    r'abstracts?|pitches|hosts?)\b',
    r'\bsubmissions?\s+(period|deadline|window|open|guidelines)\b',
    # "Submit <work> for ..." intake notices and "Submit by <date> | <show>" entry
    # deadlines: e312894 "Submit Art and Photography for Lenoir Nature Center's
    # Exhibit" (w4718, 2026-11-03) said "Submit" rather than "open call" and
    # reached classification. Corpus-checked 2026-11-03 over all 73 titles holding
    # "submit"/"drop-off": 4 matches (312894 + three hand-suppressed
    # "Submit by <date> |" listings), 0 false positives. Start-anchored, so
    # "I Cannot Submit to Injustices" and "last day to submit ballots" survive.
    r'^\s*submit\s+(?:your\s+)?(?:[\w\'&-]+\s+){0,3}?(?:art|artworks?|photos?|photographs?|'
    r'photography|works?|poems?|poetry|writing|films?|entries|stories|pieces?|designs?)\b',
    r'^\s*submit\s+by\s+\w+',
    r'^\s*submissions?\s*:',
    r'\b(now\s+)?accepting\s+(submissions|applications|entries|proposals)\b',
    r'^\s*grants?\s*:',
    r'\bmicro[\s-]?grants?\b',
    r'\bgrants?\s+(cycle|round|application|deadline)\b',
    # Program/initiative announcements that lead with "Announcing ..." — a press
    # release about a residency, fellowship or partnership, not something you
    # attend ("Announcing PlayCo & Švanda Theatre Residency Exchange", e199661).
    # Vetoed when the name also names an attendable occasion, so the announcement
    # OF an event survives ("Announcing the Winners: Awards Ceremony").
    r'^\s*announcing\b(?!.*\b(ceremony|reception|party|gala|concert|screening|'
    r'performance|showcase|festival|opening|premiere|celebration|awards?|night|'
    r'launch|tour|talk|workshop|class|reading|film|show|club|series|meetup|'
    r'open\s+house|session)\b)',
    # Season/program announcements ("Upcoming 2026 Exhibitions", e199675).
    # Start-anchored so a real event that merely contains the words survives
    # ("Upcoming Exhibition Opening Reception", "2026 Exhibitions Curator Talk").
    #
    # A sibling "Save the Date" prefix rule was tried and REJECTED: it matched
    # 7 of 7 live events on 2026-07-26 (e138919 Randalls Island Full Moon Ride,
    # e180036 Art of Fairy Tales Symposium, e186058 Flight Night, e187265 Demo
    # Rinpoche, e189389 ArtTable Leadership Series, e199776 MOCA Mid-Autumn
    # Festival, e184215 Brompton Urban Challenge) — venues use "Save the Date"
    # as a marketing prefix on fully-scheduled events, not as a placeholder.
    r'^\s*upcoming\s+20\d{2}\b',
    # Venue operating hours published as an "event" ("Museum Open Daily",
    # e200267; "Gallery Hours"; "Open Daily, April – December"). The ENTIRE name
    # must be the hours notice, so real programming that contains the words is
    # untouched: "Gallery Hours Happy Hour", "Open Daily Meditation Practice",
    # "After Hours at the Museum", "Open Studio Hours with the Artist".
    #
    # Two precision guards learned from the live corpus:
    #  - a leading venue noun (or the literal "Open Daily") is required, or a
    #    bare "Hours" would eat the film "The Hours";
    #  - the optional trailing clause may contain ONLY schedule tokens (months,
    #    weekdays, numbers, am/pm, "year-round", …). An earlier `.{0,60}` tail
    #    swallowed "Gallery Hours - New Jersey Birds X New Jersey Artists"
    #    (e81745), a real exhibition listed by its viewing hours.
    r'^\s*(?:the\s+)?(?:'
    r'open\s+daily'
    r'|(?:museum|gallery|galleries|garden|gardens|shop|store|library|park|zoo|'
    r'aquarium|conservatory|farm|barn|observatory|planetarium|grounds|'
    r'visitor\s+cent(?:er|re)|exhibit(?:ion)?s?)\s+'
    r'(?:open\s+daily|hours(?:\s+of\s+operation)?)'
    r')(?:\s*[,:–—-]\s*(?:(?:'
    r'(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*|'
    r'(?:mon|tues?|wed(?:nes)?|thur?s?|fri|sat(?:ur)?|sun)(?:day)?s?|'
    r'\d{1,4}(?:st|nd|rd|th)?|[ap]\.?m\.?|noon|midnight|'
    r'thru|through|to|and|until|year[\s-]?round|daily|weekends?|weekdays?|'
    r'hours?|closed|open|except|holidays?'
    r')(?:[\s,:/&–—-]+|$))+)?\s*$',
    # Casting / talent-recruitment calls (auditions to be cast or hired, not an
    # attendable public event — sibling of "open call" above). High precision:
    # "casting call" is unambiguous; the "<role> wanted/needed/sought" forms
    # match recruitment notices ("Models Wanted", "Dancers Needed").
    r'\bcasting call\b',
    r'\b(models?|actors?|dancers?|performers?|stylists?|extras?|vocalists?|musicians?)\s+(wanted|needed|sought)\b',
    # Closures / cancellations (venue/program notices, not events)
    r'\bclosed\s*[:\|\-—]',
    r'\bclosed\s+(to the public|for|on|due|until|this|next|all)\b',
    r'\b(museum|library|park|gallery|office|building|city hall|center|centre|garden|gym|pool|branch|store|shop|hall|room\b[^a-z]*\w*)\s+clos(ed|es|ure)\b',
    # Estate / nature-preserve closure notices, added for the recurring Duke
    # Farms "Campus Closed" weekly notice (captured as an event 13 times) and
    # its "Farm Barn Cafe CLOSED" sibling. Same shape as the venue-noun rule
    # above — the noun must sit immediately before the closure word — plus a
    # lookahead veto so a real programmed event ABOUT a closure survives
    # ("Trail Closure Workshop", e166530).
    r'\b(campus|grounds|farm|trails?|preserve|conservatory|arboretum|zoo|aquarium|caf[eé])'
    r'\s+clos(ed|es|ure)\b'
    r'(?!(?:\s+[\w&\'-]+){0,2}\s+(?:workshop|talk|tour|hike|walk|class|meeting|discussion|panel|'
    r'seminar|celebration|party|festival|program|series|lecture|session))',
    r'\bcloses?\s+(early|today|tonight|at\s+\d|\d)',
    r'^\s*closed\s+(today|tonight|this\s+(?:week|weekend|morning|afternoon|evening))\b',
    # "No <thing> Today" cancelled-instance notices. The interior character
    # classes allow hyphens/apostrophes/slashes so compound program names match
    # ("No Walk-In Class Today", "No Drop-in Open Gym This Week"); the original
    # `[\w\s]*` form broke on the hyphen in "Walk-In" and let those through.
    # Both a program noun AND a temporal marker are required, which is what
    # keeps genuine "No ..." events alive ("No Pants Subway Ride").
    #
    # Dark-night notices are the same shape with a performance noun and a
    # HOLIDAY instead of "today": a venue announces it is not programming over a
    # long weekend ("No Shows - Labor Day Weekend", e214750 Brooklyn Comedy
    # Collective, which reached the map and was hand-suppressed at
    # classification on 2026-08-09). Both extensions are required together — a
    # bare `^No Show` would eat 54 Below's real cabaret **"No Show"** (e20967),
    # and it is the temporal marker that spares it. Measured over all 183,900
    # events: the noun+holiday extension adds exactly ONE match (214750), loses
    # none of the 10 the pattern already had, and leaves "No Show" untouched.
    r'^\s*no\s+[\w\s\-\'/&]{0,40}\b(program|programming|class|classes|session|'
    r'sessions|service|services|meeting|meetings|practice|rehearsal|'
    r'show|shows|performance|performances|screening|screenings|matinee|matinees|'
    r'story\s*time|open\s*gym|drop[\s-]?in|hours)\b[\w\s\-\'/&]{0,25}\b'
    r'(today|tonight|this\s+(?:week|weekend|morning|afternoon|evening|month)|'
    r'(?:labor|memorial|presidents?\'?|columbus|veterans?|independence|'
    r'new\s+year\'?s?)\s+day(?:\s+weekend)?|thanksgiving|christmas|halloween|'
    r'easter|holiday\s+weekend)\b',
    # Cancelled-instance notices. Venues announce a dead occurrence by editing
    # the title rather than pulling the row. Three unambiguous shapes only:
    # a "CANCELLED:" prefix, a trailing "(CANCELLED)" / "- CANCELED" marker,
    # and an explicit "<X> is/has been cancelled" sentence. A bare "cancel"
    # anywhere is deliberately NOT matched — real events discuss cancel
    # culture, cancelled plans, etc.
    # En dash added 2026-12-04: "Cancelled – Cannabis Licensing" (CB2) and
    # "CANCELLED – Italo Calvino …" (IIC) slipped through with only \-—.
    r'^\s*cancell?ed\s*[:\|\-—–]',
    # Temporal-marker prefix: "Canceled today - New Adults Social Group"
    # (Great Neck LibCal), "Cancelled Today: Mindfulness Meditation". Corpus
    # audit 2026-11-11: 1 event + 3 crawl_events, all genuine notices.
    r'^\s*cancell?ed\s+(?:today|tonight|this\s+(?:week|weekend))\b',
    # Emphasis-wrapped prefix: "** CANCELED ** Center for Fiction | ..." (pw.org).
    r'^\s*\*+\s*cancell?ed\s*\*+',
    # Bracketed prefix: "[Cancelled] Son Lux" (Pioneer Works calendar, 2026-12-07).
    r'^\s*[\(\[]\s*cancell?ed\s*[\)\]]',
    r'[\(\[\-—–|]\s*cancell?ed\s*[\)\]]?\s*$',
    r'\b(?:is|are|has\s+been|have\s+been|was|were)\s+cancell?ed\b',
    r'^\s*(?:class|classes|session|program|meeting|show|screening|performance|'
    r'practice|rehearsal|tour|workshop|service|game)e?s?\s+cancell?ed\b',
    # Rentals / venue marketing (selling the space, not hosting an event).
    # NOTE: a bare "RENTAL:" prefix is NOT auto-dropped — venues use it as an
    # internal booking label on public events too (rented-out dance parties,
    # comedy shows). Only match the rental *listing itself* ("Space Rental",
    # "Point Rental"); leave bare-prefix cases to editorial review.
    r'\b(venue|space|room|hall|studio|facility|point|field|court|table)\s+rental\b',
    r'\bavailable for (booking|rent|hire|private|your)\b',
    r'\bprivate\s+(rental|booking)\b',
    # A cinema's private screening held in a public showtime grid ("Private
    # Theatre Rental", "Spider-Man: Brand New Day: Private Theatre Rental", AMC
    # Empire 25, fix1212). Corpus 2026-12-12: 1 event + 4 crawl_events, all rentals.
    r'\bprivate\s+(?:theat(?:re|er)|screening|auditorium|cinema)\s+(?:rental|booking)s?\b',
    # Production / location-shoot booking notices. Community gardens and small
    # venues post these to warn that a film crew has the space — the venue stays
    # open and there is nothing to attend ("Film Shooting – Happy Accidents",
    # event 200503 at La Plaza Cultural, 2026-07-27).
    # Deliberately requires a SEPARATOR after the shoot phrase, or the phrase to
    # be the entire name: "Photo Shoot Workshop" and "Video Shoot Basics" are
    # real classes and must survive. Note "shoot" never matches "screening", so
    # film screenings are unaffected.
    r'^\s*(film|photo|video|tv|television|commercial)\s+shoot(ing)?\s*(?:[:\|\-—–]|$)',
    # Season passes / passes-for-sale
    r'\bseason\s*pass\b',
    r'\bsummer\s*pass\b',
    # Registration / enrollment notices — the sign-up window itself, not an
    # attendable event. Anchored to the start of the name so genuine events that
    # merely contain the word (e.g. "Voter Registration Drive", "Open
    # Registration Soccer Tournament") are not dropped.
    r'^\s*registration\s+(for|is|now|open|opens?|closes?|closed|deadline|required|begins?|ends?|available)\b',
    r'^\s*(class|workshop|camp|program|course|session)\s+registration\b',
    # Academic-calendar day markers (school/library sources leak these as "events")
    r'^\s*(first|last)\s+day\s+of\s+(the\s+)?(\d{4}\s*[-–/]\s*\d{2,4}\s+)?school\b',
    r'^\s*no\s+school\b',
    # Early-dismissal / half-day school markers ("Fair Lawn Schools Early
    # Dismissal"). A fixed school-calendar phrase, never an attendable event.
    r'\bearly\s+dismissal\b',
    # Civic date markers (election / voting days leak from government & library
    # calendars as "events"). Anchored to the END of the name so attendable
    # election-night occasions survive ("Election Day Watch Party", "Election
    # Returns Social"); only the bare marker is dropped.
    r'^\s*(primary|general|presidential|municipal|special|run[\s-]?off|local|state|federal|school\s+board|village|town|county|borough)?\s*election\s+day\s*(\d{4})?\s*$',
    r'^\s*(presidential\s+)?primary\s+(election\s+)?day\s*(\d{4})?\s*$',
    # Donation intake is not an attendable event. A terminal payment note
    # immediately following an activity ("Yin Yoga (Donation Accepted)")
    # is different: preserve that class without exempting "Yoga Mat Donations
    # Accepted" or any donation drop-off notice. Other junk rules still apply.
    r'\bdonations?\s+drop[\s-]?off\b',
    r'^(?!.*\b(?:yoga|vinyasa|meditation|classes?|workshops?|concerts?|'
    r'performances?|lectures?|talks?|tours?|screenings?)'
    r'\s*[\(\[]?\s*donations?\s+accepted\s*[\)\]]?\s*$)'
    r'.*\bdonations?\s+accepted\b',
    # Cinema/venue placeholder listing pages
    r'\bshowtimes\b',
    # SEO / spam injected into crawled calendars
    r'\[[^\]]*~[^\]]*\]',
    r'\bpay (my|your)\b[\w\s]{0,30}\bbill\b',
    r'\bover the phone\b',
    r'\b(customer (service|support|care)|help[\s-]?line|toll[\s-]?free)\b[\w\s]{0,20}\bnumber\b',
    # Bill-pay / account-enrollment SEO spam (vendor titles like
    # "ATT Automated Payment Enrollment No Login Required Same Day")
    r'\b(automated|automatic|same[\s-]?day|instant|24[\s-]?hour)\s+payment\b',
    r'\bpayment\s+(enrollment|portal|hotline|help[\s-]?line|processing|cent(er|re)|line)\b',
    r'\bno\s+login\s+(required|needed)\b',
    # Fundraising / donation-match campaigns (a giving drive, not an attendable
    # gathering — "Give Where Your Heart Lives Match Campaign"). Attendable
    # fundraisers put words after "campaign" ("Annual Campaign Kickoff Gala"),
    # so all but the unmistakable "match campaign" are anchored to the end of
    # the name (optionally trailed by a year). Attendable BENEFITS (benefit
    # concerts, galas) are real events and must not match here.
    r'\bmatch(ing)?\s+campaign\b',
    r'\b(donation|fundraising|giving|annual|capital)\s+campaign\s*(\d{4})?\s*$',
    r'\bgiving\s+day\s*(\d{4})?\s*$',
    # Standing physical-attraction admission tickets — a zoo / wildlife park /
    # water park / botanical garden's general admission sold as a dated "2026"
    # ticket, not a scheduled event ("Bergen County Zoo Admission 2026"). Gated
    # to true attraction venues so a show's "General Admission" ticket tier never
    # matches (only "<attraction-venue> admission").
    r'\b(zoo|aquarium|safari\s+park|wildlife\s+(?:cent(?:er|re)|preserve|park)|'
    r'water\s*park|theme\s*park|amusement\s*park|botanical\s+garden|'
    r'observation\s+deck)\s+admission\b',
    # Retail loyalty / membership marketing rows leaked from store calendars
    # ("Premium & Rewards Members Online Exclusive Bonus $10 Reward ..."). A real
    # member occasion ("Member Appreciation Night") carries an occasion word and
    # won't pair "members" with bonus/exclusive/reward/offer/deal marketing.
    r'\b(?:premium|rewards?)\s+members?\b[^.\n]{0,80}\b(?:exclusive|bonus|reward|offer|deal)\b',
    # Obvious test / placeholder rows ("Do not buy tickets test test").
    r'\btest\s+test\b',
    r'^\s*do\s+not\s+buy\b',
    # Registration-window announcements where the notice is a SUFFIX rather than
    # the start of the name ("Read a Palooza Registration Open", "Summer Camp
    # Registration Now Open"). The start-anchored rule above misses these. Gated
    # to the END of the name so events that merely mention registration mid-name
    # ("Open Registration Soccer Tournament") survive.
    r'\bregistration\s+(?:is\s+)?(?:now\s+)?opens?\s*!?\s*$',
    # Hiatus / series-paused announcements. A recurring series announces its
    # break by publishing a DATED row whose title is the announcement ("Summer
    # Hiatus ... Monthly Saturday Night Swings (Returning in Sep)"), so the
    # description still describes the real series and can't be used as a gate.
    # "Hiatus" is essentially never in a genuine event title, but a band can be
    # named it (Hiatus Kaiyote), so a bare leading "Hiatus" only counts when a
    # delimiter follows it (announcement punctuation, not a band's second word).
    r'^\s*(?:summer|winter|spring|fall|autumn|holiday|seasonal)\s+hiatus\b',
    r'^\s*hiatus\b\s*(?:[:\|\-–—]|\.{2,})',
    r'\bon\s+hiatus\b',
    # Library room-booking placeholder leaked as an "event" ("Non Library
    # Program" = a non-library use of a room; never an attendable program).
    r'^\s*non[\s-]*library\s+program\s*$',
    # Cinema "premium offering" / format / accessibility badge chips that leak
    # from theater calendars (esp. AMC) as standalone "events" — e.g. "Dolby
    # Cinema at AMC", "RealD 3D", "Laser at AMC", "70mm", "Open Caption
    # (On-screen Subtitles)". High precision: the ENTIRE name must be just the
    # format/amenity descriptor. A real screening always carries the film title
    # too ("Wicked (Open Caption)", "Oppenheimer in 70mm", "Avatar: RealD 3D"),
    # so anchoring to the whole name leaves those untouched.
    r'^\s*(?:'
    r'dolby\s+cinema(?:\s+at\s+amc)?|'
    r'dolby\s+atmos(?:\s+at\s+amc)?|'
    r'reald\s*3d|'
    r'imax(?:\s+(?:at\s+amc|with\s+laser|3d))?|'
    r'laser\s+at\s+amc|'
    r'(?:amc\s+prime|prime\s+at\s+amc)|'
    r'big\s*d|'
    r'\d{2,3}\s*mm|'
    r'(?:open|closed)\s+caption(?:ing|s)?(?:\s*\([^)]*\))?(?:\s+at\s+amc)?|'
    r'audio\s+description(?:\s+at\s+amc)?'
    r')\s*$',
    # Whole-name "Group Visits" / "Class Visit" / "Private Tours" rows: a museum's
    # booking-page link for organised groups, published in the calendar feed as
    # if it were a dated program (e.g. the 6 "Group Visits" rows this caught at
    # classification on 2026-09-17). Anchored to the whole name on purpose: a
    # titled program such as "School Group Visits: Discovery Trail" (live,
    # w-scoped, a real drop-in family activity) must keep passing. Corpus-checked
    # over all events 2026-09-17: 10 matches, 10 archived-or-suppressed, 0 live.
    r'^\s*(?:group|school|class|private|corporate)\s+(?:visits?|tours?)\s*$',
    # Sign-up subscription products, not dated gatherings (BL90): a library's
    # "Library Book Subscription Box: Winter Wonderland Box" (w6062, 315555
    # reached classification as UNKNOWN and was suppressed at Step 4), a
    # chamber series' "Hoch Concert Series Subscription 26-27 Season" (w2421)
    # and "2026-27 The Met Live in HD Subscription" (w1690). Measured
    # 2026-11-20 over 90 days of crawl_events and all events: every name with
    # "subscription" that matches is one of these 6 products; the only other
    # name, the talk "Tech Talks: Why Is Everything a Subscription Now?",
    # does not match (`.scratch/backlog-1120/processor/bl90/`).
    r'\bsubscription\s+box(?:es)?\b|\b(?:series|season)\s+subscriptions?\b'
    r'|\bsubscriptions?\s*$',
]

_NON_EVENT_NAME_RE = re.compile('|'.join(_NON_EVENT_NAME_PATTERNS), re.IGNORECASE)

# Holiday CLOSURE notices — "Memorial Day-Closed", "Juneteenth Closure",
# "Labor Day Holiday". Libraries, museums and schools publish these on the same
# calendar feed as their programming, so they arrive looking like events.
#
# THE CUE IS REQUIRED, and that is the whole design. Measured 2026-09-04 over all
# 210,814 events: requiring an explicit closure word matches 8 rows, ALL genuine
# closures (every one had already been archived or hand-suppressed), with zero
# false positives. Dropping the requirement — matching a BARE holiday name —
# matches 103 rows and destroys real events: "Mother's Day" is a Troma horror
# film at Anthology Film Archives, "Easter Sunday" is a service at Holy Trinity
# Lutheran, "Yom Kippur" is a service at Stephen Wise Free Synagogue, and
# "Halloween"/"Thanksgiving" are restaurant events at Barking Dog.
# **Do not relax this to a bare holiday name.** A holiday name alone is a topic,
# not a closure.
_HOLIDAY_NAME = (
    r"new\s*year'?s?(?:\s+day|\s+eve)?|christmas(?:\s+day|\s+eve)?|thanksgiving(?:\s+day)?|"
    r"labor\s+day|memorial\s+day|independence\s+day|juneteenth|veterans?\s+day|"
    r"presidents?'?\s*day|columbus\s+day|indigenous\s+peoples?'?\s+day|"
    r"martin\s+luther\s+king,?\s*jr\.?,?\s*day|mlk\s+day|rosh\s+hashanah|yom\s+kippur|"
    r"passover|easter(?:\s+sunday|\s+monday)?|good\s+friday|diwali|eid(?:\s+al[- ]\w+)?|"
    r"lunar\s+new\s+year|chinese\s+new\s+year|halloween|hanukkah|chanukah|"
    r"valentine'?s?\s+day|st\.?\s*patrick'?s?\s+day|mother'?s?\s+day|father'?s?\s+day"
)
_CLOSURE_CUE = (
    r"closed|closure|closing|holiday|observed|observance|"
    r"no\s+(?:classes|class|school|programs?|service)"
)
_CLOSE_SEP = r"[\s:,–—\-()]*"
_HOLIDAY_CLOSURE_NAME_RE = re.compile(
    rf'^\W*(?:(?:{_CLOSURE_CUE}){_CLOSE_SEP})+(?:{_HOLIDAY_NAME}){_CLOSE_SEP}'
    rf'(?:(?:{_CLOSURE_CUE}){_CLOSE_SEP})*\W*$'
    rf'|^\W*(?:{_HOLIDAY_NAME}){_CLOSE_SEP}(?:(?:{_CLOSURE_CUE}){_CLOSE_SEP})+\W*$',
    re.IGNORECASE)

# A venue's own room-booking calendar leaking a PRIVATE BUYOUT as an event. The
# tell is in the sublocation, not the name — the name is whatever the booker
# typed ("EDM event with Name DJ", a literal template placeholder). Measured
# 2026-09-04: 2 rows in 210,814, both genuine private bookings, no false
# positives. Requires a blank description so a real, described public event held
# during a buyout is never dropped.
_PRIVATE_BOOKING_SUBLOC_RE = re.compile(
    r'\b(?:venue\s+)?buyout\b|\bprivate\s+(?:event|party|booking|rental)s?\b', re.IGNORECASE)

# Cancellation marker in the event's own URL slug. Many CMSes (NYC Parks,
# Carnegie Hall, Asia Society, Eventbrite, Bowery/Knitting Factory, MCNY, …)
# announce a cancellation by re-slugging the URL — `/events/2026/07/18/
# canceled-kids-in-motion-flynn-playground` — while leaving the VISIBLE title
# untouched. The extractor faithfully reads the clean title, so the event
# lands looking perfectly live and only a URL inspection reveals it is dead.
# The existing `CANCELED:`/`CANCELLED:` name-prefix drop in
# group_event_occurrences never fires on these because the name is clean.
#
# Must be a delimited whole word: `canceled`, `cancelled` or `postponed`
# bounded by `-`, `_`, `/` or end-of-path. That precision matters —
#   - bare `cancel` would swallow `.../382314-cancel-culture-context-gender...`
#     (a real NYU panel ABOUT cancel culture),
#   - no trailing delimiter would swallow `/events/cancelledpitched-through-friends`,
#   - `rescheduled` is deliberately EXCLUDED: a rescheduled event still happens,
#     just on a new date, and its listing carries the corrected date.
# Query strings are stripped before matching so an `?aff=…cancel…` tracking
# param can never trigger it.
#
# Measured over all 241,679 event_urls rows: 36 matches, 36 true cancellations,
# zero false positives.
_CANCELLED_URL_SLUG_RE = re.compile(
    r'[-_/](?:canceled|cancelled|postponed)(?=[-_/]|$)', re.IGNORECASE
)


def is_cancelled_by_url(url):
    """True if the event URL's path marks it cancelled/postponed.

    Venues that re-slug a cancelled event's URL but keep the original title are
    the only signal we get that the event is dead; without this the row lands
    active and indistinguishable from a real listing.
    """
    if not url:
        return False
    path = re.sub(r'^[a-z]+://[^/]*', '', url.strip(), flags=re.IGNORECASE)
    path = path.split('?')[0].split('#')[0]
    return bool(_CANCELLED_URL_SLUG_RE.search(path))


# Bare generic single-word names ("Music", "Program", "TBD") carry no event
# information; combined with a missing description they are placeholder rows the
# extractor should never have emitted. Only fires when the description is empty
# (a real event reaching here virtually always has a description), so a richly
# described event that happens to be titled "Music" is never dropped.
_BARE_GENERIC_NAME_RE = re.compile(
    r'(?:music|events?|programs?|performances?|shows?|class(?:es)?|workshops?|'
    r'sessions?|meetings?|activit(?:y|ies)|general|misc(?:ellaneous)?|untitled|'
    r'placeholder|n/?a|none|tba|tbd|'
    # Opaque calendar-availability markers. Shared/booking calendars (NYC
    # Resistor, room-reservation systems) publish these as "events" with no
    # body — they say the space is taken, not that anything is happening.
    r'busy|reserved|blocked|booked|occupied|unavailable|hold|on\s+hold|'
    r'private|closed|maintenance)',
    re.IGNORECASE)

# The Giving Tuesday label can also name a real benefit. Require an appeal in
# the body and refuse this rule when the body describes an attendable format.
# Missing descriptions and "Save the Date" alone do not establish non-events.
_GIVING_TUESDAY_NAME_RE = re.compile(
    r'^\s*(?:save\s+the\s+date\s*[:\u2013\u2014-]\s*)?'
    r'giving\s+tuesday(?:\s+\d{4})?\s*[!.]?\s*$', re.IGNORECASE)
_GIVING_APPEAL_RE = re.compile(
    r'\bdonat(?:e|es|ed|ing|ions?)\b|\byour\s+(?:support|gift)\b|'
    r'\b(?:day\s+of\s+generosity|make\s+a\s+gift)\b', re.IGNORECASE)
_GIVING_GATHERING_RE = re.compile(
    r'\b(?:concerts?|galas?|part(?:y|ies)|receptions?|screenings?|performances?|'
    r'workshops?|classes|volunteer(?:ing)?|dinners?|breakfasts?|luncheons?|'
    r'brunch|auctions?|tours?|talks?|panels?|readings?|meetups?|rall(?:y|ies)|'
    r'runs?|walks?|dancing|celebrations?|open\s+house|live\s+music)\b', re.IGNORECASE)

# Placeholder screening rows: a cinema publishes an unannounced slot as
# "Untitled Movie (Angelika SoHo)" — no title, no description, 20 occurrences —
# and it comes back every run. The bare "Untitled" case is already covered by
# _BARE_GENERIC_NAME_RE; this catches the "<format> (<venue>)" shape.
#
# Precision comes from requiring "untitled" to LEAD the title and be immediately
# followed by the format word, plus a blank description. Real films whose titles
# contain the word survive: "An Untitled Horror Movie" and '"Untitled" Movie'
# don't lead with it, "Untitled Horror Movie" has a word in between, and
# "Untitled: A Dance Work" isn't followed by a format word.
_UNTITLED_PLACEHOLDER_NAME_RE = re.compile(
    r'^\s*untitled\s+(?:movie|film|feature|screening|event|program|programme|'
    r'show|performance|concert|exhibit(?:ion)?)\s*(?:\([^)]*\))?\s*$',
    re.IGNORECASE)

# Serial placeholder rows: a listing whose ENTIRE name is a generic place plus
# a run number, with nothing else attached. w5147 (Hash House Harriers) posts a
# "receding hareline" of scheduled runs, and every run whose start venue has not
# been announced yet comes through as "Nyc #2174" / "Brooklyn #1197" -- no
# title, no description, and a location that is only the borough. Three of them
# reached event-type classification on 2026-09-02 and were hand-suppressed.
#
# All three legs are required, and each one is carrying weight:
#  - the prefix must be a GENERIC PLACE, not merely short. "SideQuest IRL #47",
#    "Beer Mile Special #255", "Queens Black Knights #73" and "Bklyn Mile Track
#    Workout #2" are all real numbered events with blank descriptions, and a
#    "<anything> #<n>" rule would eat every one of them.
#  - the description must be blank. "Nyc #2164" has a real body and is a real
#    trail.
#  - the LOCATION must be unspecified. This is the leg that spares the same
#    name once the venue is announced: "Nyc #2157" at Tompkins Square Park and
#    "Brooklyn #1187" at Alligator Lounge are the identical title with a real
#    start point, and they are attendable.
# Corpus-checked over all 208,019 events: 26 matches, every one a venue-TBA
# hash run from w5147, 0 from any other website.
_SERIAL_PLACEHOLDER_NAME_RE = re.compile(r'^\s*(.+?)\s*#\s*\d{1,6}\s*$')

# Location strings that name no venue. The parenthetical is the extractor's own
# marker ("Manhattan (exact location unspecified)"); the bare words are what
# booking feeds put in the field when nothing is set.
_UNSPECIFIED_LOCATION_MARKER_RE = re.compile(
    r'\(\s*exact location unspecified\s*\)', re.IGNORECASE)
_BLANK_LOCATION_RE = re.compile(
    r'^\s*(?:tba|tbd|n/?a|none|unspecified|unknown|-+)?\s*$', re.IGNORECASE)

_GENERIC_PLACE_NAMES = None


def _generic_place_names():
    """Lower-cased place names that are too vague to be a venue.

    The city config's geotags (boroughs, neighbourhoods, towns, regions) plus
    the city-level generic names. Deliberately the same list db.py uses to
    decide a location needs a detail crawl -- "too vague to be a venue" and
    "carries no event information as a title" are the same judgement, and
    keeping one list keeps the rule city-agnostic. Note it does NOT contain
    specific venues, so "Tompkins Square Park" is not generic.
    """
    global _GENERIC_PLACE_NAMES
    if _GENERIC_PLACE_NAMES is None:
        names = {g.strip().lower() for g in city_config.geotags() if g}
        names |= {g.strip().lower()
                  for g in city_config.generic_location_names() if g}
        _GENERIC_PLACE_NAMES = frozenset(n for n in names if n)
    return _GENERIC_PLACE_NAMES


def _location_is_unspecified(location):
    """True if `location` names no venue at all."""
    location = (location or '').strip()
    if _BLANK_LOCATION_RE.match(location):
        return True
    if _UNSPECIFIED_LOCATION_MARKER_RE.search(location):
        return True
    return location.lower() in _generic_place_names()


def _is_serial_placeholder(name, description, location):
    """True for a "<generic place> #<number>" row with no body and no venue."""
    if not _description_is_blank(description or ''):
        return False
    m = _SERIAL_PLACEHOLDER_NAME_RE.match(name or '')
    if not m:
        return False
    if m.group(1).strip().lower() not in _generic_place_names():
        return False
    return _location_is_unspecified(location)


# Descriptions that carry no information. Merged rows use the literal
# "No description available." placeholder, so an empty-description gate must
# treat it the same as ''.
_EMPTY_DESCRIPTION_RE = re.compile(
    r'^\s*(?:no\s+description(?:\s+available)?\.?|n/?a|none|-+)?\s*$',
    re.IGNORECASE)

# Room-setup instructions in place of a description. A library/community-center
# booking system exports the room's furniture layout into the description field
# ("Theatre Style, 40 chairs."), which is contentless in exactly the way an
# empty string is — it describes the room, never the programming.
#
# Treated as BLANK rather than as junk on its own, deliberately. "Senior Movie"
# (e214155) carries this same description and is a real library screening with a
# useless body; dropping on the description alone would take it. Feeding the
# existing blank-description machinery instead means the name still has to carry
# a junk signal — which is what separates e230446 "Girl Scouts of America" (an
# org name booking a room -> dropped by `_is_org_room_booking`) from it.
#
# Corpus-checked over all 199,302 events: 2 descriptions match, both the
# "Theatre Style, 40 chairs." shape, 0 false positives.
_ROOM_SETUP_FRAGMENT_RE = re.compile(
    r'^\W*(?:'
    r'(?:theat(?:re|er)|classroom|boardroom|conference|banquet|lecture|'
    r'u[\s-]?shape[d]?|hollow\s+square|round\s*table|open\s+space)\s*'
    r'(?:style|setup|set[\s-]?up|seating)?'
    r'|\d+\s*(?:chairs?|tables?|seats?|rounds?)'
    r'|no\s+(?:setup|chairs?|tables?)'
    r'|(?:setup|set[\s-]?up|seating)\s*[:\-]?'
    r')(?:[\s,;/&+.]+|$)', re.IGNORECASE)

# Cap on how much text the setup rule will consider. A real description that
# merely opens with seating info ("Theatre style seating. Tonight the quartet
# plays...") must never be read as blank, and length is the cheap guard.
_ROOM_SETUP_MAX_CHARS = 120


def _is_room_setup_only(description):
    """True when a description is nothing but room/furniture setup instructions."""
    if not description:
        return False
    remaining = description.strip()
    if len(remaining) > _ROOM_SETUP_MAX_CHARS:
        return False
    matched = False
    for _ in range(8):
        m = _ROOM_SETUP_FRAGMENT_RE.match(remaining)
        if not m:
            break
        matched = True
        remaining = remaining[m.end():]
    if not matched:
        return False
    # Any leftover letter or digit in ANY script is real content. `isalnum`
    # rather than `[A-Za-z]` because the corpus carries CJK, Bengali and
    # Cyrillic descriptions that a Latin-only test would call empty.
    return not any(ch.isalnum() for ch in remaining)


def _description_is_blank(description):
    """True when the description carries no information at all."""
    if _EMPTY_DESCRIPTION_RE.match(description or ''):
        return True
    return _is_room_setup_only(description)


def _description_adds_nothing(name, description):
    """True when the description is blank OR merely repeats the title.

    Several junk gates below are deliberately conditioned on "no description",
    because a described row is usually a real event someone bothered to write up.
    But a feed that echoes the title into the description defeats that gate while
    adding no information at all — e2​16438 "Patron Reservation - O'Connor" carried
    the description "Patron Reservation - O'Connor" and so slipped a rule that
    matched its name exactly. `_is_seo_listicle_spam` already treats a
    title-verbatim description as title-only for the same reason; this shares that
    definition instead of restating it per-rule.

    Deliberately strict: only an exact match after whitespace/case normalisation
    counts. A description that merely STARTS with the title ("Patron Reservation -
    O'Connor. Join us for…") is real content and must not be treated as blank.
    """
    if _description_is_blank(description):
        return True
    if not name:
        return False
    norm = lambda s: re.sub(r'\s+', ' ', (s or '').strip().lower())
    return norm(name) == norm(description)

# Two-signal patterns: the name alone is ambiguous (real attendable events
# share these words), so a corroborating description signal is required before
# dropping. Same conservatism as above — a miss just means the row falls
# through to find_review_candidates.py instead.
#
# Submission-call contests: creative-work contests entered by submitting a
# piece, not by showing up ("Children's Library Card Art Contest"). Attendable
# contest EVENTS (trivia contests, dance contests, pie-eating contests) are
# real, so three gates: the name must carry a creative-work qualifier directly
# before "contest"/"competition", the description must use call-for-entries
# framing, and names signalling an attendable occasion (awards night, winners'
# screening) never match.
_SUBMISSION_CONTEST_NAME_RE = re.compile(
    r'\b(arts?|design|poster|photo(?:graphy)?|essay|writing|poetry|drawing|'
    r'coloring|logo|bookmark|recipe|video|short[\s-]story)\s+(contest|competition)\b',
    re.IGNORECASE)
_ATTENDABLE_CONTEST_NAME_RE = re.compile(
    r'\b(screening|ceremony|awards?|reception|party|showcase|show|night|gala|'
    r'festival|celebration|finale?|finals)\b', re.IGNORECASE)
_SUBMISSION_CALL_DESC_RE = re.compile(
    r'\b(submission|entry)\s+deadline\b|'
    r'\bdeadline\s+(to|for)\s+(submit|enter|entries|submissions?)\b|'
    r'\bsubmissions?\s+(are\s+|is\s+)?due\b|'
    r'\b(now\s+)?accepting\s+(submissions?|entries)\b|'
    r'\bsubmit\s+(your|an?|one|original)\b|'
    r'\bwinning\s+submissions?\b',
    re.IGNORECASE)

# Calls for applications that only reveal themselves in the DESCRIPTION. The
# name-level rules above catch "Open Call: ..." titles, but a residency or
# fellowship is usually titled after the program ("2027 Artist Residency",
# "Emerging Artists Program") with the call framing in the body. Two gates: the
# description must use unmistakable call-for-applications language, and the name
# must not name an attendable occasion (an info session or grant-writing
# workshop ABOUT applying is a real event).
#
# Deliberately NOT included: a bare "open call" / "call for artists" in the
# description. Galleries routinely describe a real, attendable exhibition by how
# its work was solicited ("an annual open call exhibition", "presents an Open
# Call: SUMMER JAM — a Non-Juried Exhibition"), and those phrases matched 5 live
# events on 2026-07-26 (e111902, e180673, e180675, e189495, e194641). The
# name-level `\bopen call\b` rule above already covers titles that ARE the call.
_APPLICATION_CALL_DESC_RE = re.compile(
    r'\b(?:now\s+)?accepting\s+applications\b|'
    r'\bapplications?\s+(?:are\s+|is\s+)?(?:now\s+)?(?:open|being\s+accepted)\b|'
    r'\bapplication\s+(?:deadline|window|period)\b|'
    r'\bdeadline\s+to\s+apply\b',
    re.IGNORECASE)
_ATTENDABLE_OCCASION_NAME_RE = re.compile(
    r'\b(session|workshop|class|classes|course|reception|ceremony|awards?|party|'
    r'gala|concert|screening|performance|panel|talk|lecture|tour|festival|'
    r'showcase|opening|premiere|celebration|meeting|orientation|open\s+house|'
    r'fair|market|reading|seminar|conference|symposium|brunch|dinner|mixer|'
    r'social|hike|walk|run|race|game|clinic|demo|demonstration|q\s*&\s*a)\b',
    re.IGNORECASE)

# Open-call contest, the general form. `submission_contest` above requires a
# creative-work qualifier immediately before "contest"/"competition", which is
# high precision but blind to the majority of these titles: "Imagine a Better
# World Contest!" (e245581), "Juvenile Spooky Story Halloween Contest"
# (e241883), "NYU Faculty Housing Pet Photo Contest" (e203999) — all three had
# already been suppressed by hand at classification, which is the tell that the
# name gate, not the concept, was the miss.
#
# The non-event property is NOT the word "contest": it is that participation is
# an ENTRY YOU SEND IN. Nothing happens at a place and there is nothing to
# attend, so the row is a call for submissions that happens to be titled as a
# contest. That is why the name gate here may be broad — every one of the three
# other gates keys on the submission shape:
#   1. the description must use call-for-entries framing (`_SUBMISSION_CALL_DESC_RE`
#      plus a bare "Deadline: <date>", the form juried art calls use),
#   2. the name must not denote an attendable occasion (awards night, finals,
#      showcase — `_ATTENDABLE_CONTEST_NAME_RE`/`_ATTENDABLE_OCCASION_NAME_RE`),
#   3. the description must not describe attendance (`_CONTEST_ATTENDANCE_DESC_RE`:
#      "join us", "stop by", "in person", "pick up", "registration required").
#
# Gate 3 is what separates this from the SELF-PACED CHALLENGE event type added
# 2026-09-06 (`event_types.py`). A library reading/film/decorating challenge is
# a real, dated program: the venue supplies the log, sheet, prompt or pumpkin
# and you come get it. Those rows say "Grab a challenge sheet at the Toms River
# Library" (e226887), "pick up your reading log at the Children's Desk"
# (e235680), "Stop by the library every day in October" (e241248). A submission
# call says "Submit your ideas from now until December". The taxonomy types the
# first family; this rule drops the second, and the two never overlap.
#
# Measured over all 214,370 events: 13 rows match, 8 of which existing rules
# already catch. The 5 this rule adds are e81689 (gARTbage Art Contest),
# e201551 (Summer Poetry Challenge — "Submit your poem to the Summer Writing
# Contest"), and e203999/e241883/e245581, the three hand-suppressed rows above.
# ZERO live, visible events are lost.
_OPEN_CALL_CONTEST_NAME_RE = re.compile(
    r'\b(contest|competition|challenge|'
    r'call\s+(?:for|to)\s+(?:artists?|entries|submissions?|writers?|proposals?))\b',
    re.IGNORECASE)
# `_SUBMISSION_CALL_DESC_RE` plus the two forms juried calls use that it lacks:
# a bare "Deadline: <date>" line, and "entries are due".
_OPEN_CALL_DESC_RE = re.compile(
    _SUBMISSION_CALL_DESC_RE.pattern + r'|'
    r'\bdeadline\s*:\s*\w|'
    r'\bentries\s+(?:are\s+)?due\b|'
    r'\bwinning\s+(?:pictures?|entries|photos?)\b',
    re.IGNORECASE)
# The body describes SHOWING UP — so whatever the entry mechanism, there is an
# occasion or a venue-side pickup attached and the row is a real program.
_CONTEST_ATTENDANCE_DESC_RE = re.compile(
    r'\bjoin\s+us\b|\bcome\s+(?:to|by|in|down|out)\b|\bstop\s+by\b|'
    r'\bdrop[\s-]?in\b|\bin[\s-]person\b|\bon\s+stage\b|'
    r'\btake\s+the\s+stage\b|\bdoors\s+open\b|\bpick\s+up\b|'
    r'\bregistration\s+(?:required|opens)\b|\bregister\s+(?:here|now|at)\b|'
    r'\bwe\s+will\s+(?:meet|gather)\b|\bmeet\s+at\b|'
    # An in-person handoff is venue-side participation, however the entry is
    # phrased ("submit your name at the desk", "drop your entry at the branch").
    r'\bat\s+the\s+(?:front\s+|circulation\s+|reference\s+)?'
    r'(?:desk|branch|library|museum|office|studio)\b',
    re.IGNORECASE)

# A bare "RENTAL:" prefix is deliberately NOT auto-dropped anywhere in this file
# -- venues reuse it for genuinely public programming (Brooklyn Comedy Collective
# lists its comedy shows that way), so the convention is editorial review, not a
# rule. See the note at `_NON_EVENT_NAME_PATTERNS`. Rules added later have to
# honour it explicitly rather than inherit it.
_RENTAL_PREFIX_NAME_RE = re.compile(r'^\s*rental\s*:', re.IGNORECASE)

# Chain-wide / nationwide marketing promotion. Sibling of the `national_food_day`
# rule below, raised by e245997 "National Lobster Day at Luke’s Lobster"
# ("Luke’s shacks nationwide are celebrating with $20 Quarter Pound Lobster
# Rolls"), which that rule cannot see: its name anchor deliberately spares any
# "National <food> Day AT <venue>" title, because "National Ice Cream Day at the
# Carousel" is a real Prospect Park occasion. That anchor stays.
#
# The property keyed here is different and is not about food at all: the body
# says the offer runs at EVERY branch of a chain. A promotion the operator is
# running nationwide is, by its own description, not something programmed at
# this venue on this date — there is nothing here that is not also in Boston.
# Three gates: the chain-wide phrase, an actual offer ($N, half off, BOGO,
# "deal"), and no programming word anywhere in the name or body.
#
# "at participating restaurants" is deliberately NOT a chain-wide phrase: that
# is the Restaurant Week form, a genuine multi-venue citywide occasion (e9006).
# Measured over all 214,370 events: 4 rows, all correct kills — e16474/e96150
# ("half-off arcade all day at all of our stores"), e24311 (a mall spend-and-get
# promo, already hand-suppressed) and e245997. ZERO live, visible events lost.
_CHAINWIDE_PROMO_DESC_RE = re.compile(
    r'\b(?:nationwide|chain[\s-]?wide|company[\s-]?wide)\b|'
    r'\b(?:at\s+)?(?:all|every)\s+(?:of\s+)?(?:our\s+)?(?:participating\s+)?'
    r'(?:locations?|stores?|shops?|shacks?|branches)\b|'
    r'\b(?:at\s+)?participating\s+(?:locations?|stores?|shops?|shacks?)\b',
    re.IGNORECASE)
_PROMO_OFFER_DESC_RE = re.compile(
    r'\$\d|\bhalf[\s-]?off\b|\bbogo\b|\bbuy\s+one\b|\b\d+%\s*off\b|'
    r'\bfree\s+(?:scoop|slice|cone|drink|coffee|donut|doughnut|taco|dessert)\b|'
    r'\bspecial(?:ty)?\s+(?:menu|pricing|deal)|\bdeal\b|\bpromo(?:tion)?\b|\boffer\b',
    re.IGNORECASE)
# Any programming in the body means an occasion was built around the offer.
_CHAINWIDE_PROMO_VETO_RE = re.compile(
    r'\b(?:live\s+music|dj|band|concert|performance|trivia|bingo|karaoke|comedy|'
    r'tasting|class|workshop|party|festival|screening|parade|rsvp|ticket(?:s|ed)?|'
    r'register|registration|guest\s+chef|cook[\s-]?off|contest|competition|'
    r'volunteer|fundraiser|benefit|panel|speaker)\b',
    re.IGNORECASE)

# Private bookings leaked from a venue's own calendar ("FAB5 @ The Jacob Javits
# Center" — description: "Private event, not open to the public.", e199703).
# Both signals are required, which is what keeps a public event that merely
# mentions private hire alive ("...the back room is also available for private
# events"), and what keeps "private view"/"private shopping appointment"
# phrasing out of scope.
_PRIVATE_BOOKING_DESC_RE = re.compile(
    r'\bprivate\s+(event|function|booking|rental|party|hire)s?\b', re.IGNORECASE)
_NOT_PUBLIC_DESC_RE = re.compile(
    r'\bnot\s+open\s+to\s+the\s+(?:general\s+)?public\b|'
    r'\bclosed\s+to\s+the\s+(?:general\s+)?public\b|'
    r'\bnot\s+a\s+public\s+event\b|'
    r'\binvitation\s+only\b|\binvite[\s-]only\b',
    re.IGNORECASE)

# ...and the one alternative above that stands on its OWN, without a "private
# event" phrase anywhere in the body. LibCal community-room bookings say it flatly
# and say nothing else about privacy — e231431 "Community Sponsored: RMA Book
# Group" (w5242 Greenwich Library) reached the map with the body "This event is
# not open to the public. This event and the content thereof are neither sponsored
# nor endorsed by Greenwich Library."
#
# ONLY this exact phrase is promoted to a single-signal rule. Measured 2026-08-24
# over ALL 1,130,648 crawl_events and all 199,916 events:
#   `not open to the (general) public`  10 crawl rows / 7 distinct, 100% junk —
#       the Greenwich book group, w2167's private Javits gig, w1771 Orchestra of
#       St. Luke's private youth recital, w1359 Capitol Theatre closed-for-private,
#       w1477 Urban Bush Women's two private engagements, w753 "Recirculation
#       Closed". TWO of them (e57177, e43668) reached the map unsuppressed.
#   `closed to the (general) public`   152 rows and NOT safe: BCPC's real,
#       public TGNC Swim Night is described as "swimming in a pool closed to the
#       public", and the phrase is ordinary prose about a facility.
#   `invitation only` / `invite-only`  256 rows and NOT safe: Downtown Music
#       Gallery's 31st-anniversary in-store series, Fabrik's "Breakfast With
#       Friends", Copland House concerts are all real, listed events.
#   `neither sponsored nor endorsed`   REFUTED as an arm of its own, see
#       `_is_not_public_notice`.
#
# The veto guards the one shape the corpus does not contain but easily could: a
# real event with a private PORTION ("the reception afterwards is not open to the
# public"). It is applied to the sentence carrying the phrase, not the whole body,
# so a private booking that happens to mention a reception elsewhere still fires.
_NOT_PUBLIC_STANDALONE_DESC_RE = re.compile(
    r'\bnot\s+open\s+to\s+the\s+(?:general\s+)?public\b', re.IGNORECASE)
_NOT_PUBLIC_PARTIAL_VETO_RE = re.compile(
    r'\b(?:portion|part|parts|segment|section|rehearsals?|receptions?|'
    r'after[\s-]?part(?:y|ies)|afterparty|backstage|green\s?room|'
    r'load[\s-]?in|first\s+(?:hour|half)|second\s+half|'
    r'dinner|q\s*&\s*a|talkback)\b',
    re.IGNORECASE)
_SENTENCE_BREAK_RE = re.compile(r'[.;!?]')


# (BL26, 2026-10-12) One-on-one service desks: a staffer helps one patron at a
# time with their device, benefits paperwork or job search, so nothing is held
# that a visitor could attend as an audience ("Tech Time (Point Lookout)":
# "one-on-one tech help monthly"). 11 of 16 suppressions in the 2026-10-09
# hide-uninteresting pass were this shape. Two signals: a help-desk NAME and a
# one-on-one BODY. Measured over all 256,683 events (2026-10-12): 29 reviewed
# hits, all suppressed by hand, 0 kept (e193555 "Provide Tech Support for Food
# Access Programming", a volunteer shift reviewers kept, is spared by the name
# veto); the 17 live unreviewed hits are all booked/drop-in help sessions.
# Homework Help is deliberately NOT here: reviewers kept 13 of 30 (drop-in
# tutoring rooms read as programs), so it goes to find_review_candidates #40.
_SERVICE_DESK_NAME_RE = re.compile(
    r'\b(?:tech(?:nology)?|computer|device|digital|smartphone|phone)\s+(?:help|assistance|'
    r'support|clinic|q\s*&\s*a|appointments?|drop[- ]?in|time|tuesdays?)\b|'
    r'\b(?:job|career|employment)\s+coach(?:ing)?\b|'
    r'\bresume\s+(?:help|review|clinic|assistance)\b|'
    r'\b(?:health\s+)?insurance\s+enrollment\b|'
    r'\b(?:medicare|medicaid|ship|hiicap|snap|benefits?)\s+(?:counsel\w*|assistance|enrollment|'
    r'q\s*(?:and|&)\s*a)\b|'
    # BL26 2026-10-18: tax-exemption / citizenship / legal / health-navigator desks
    # ("Nassau County Department of Assessment Tax Exemption Assistance", "Free
    # Immigration Consultation Day", "Healthcare Navigator Assistance", "Ask A Tech").
    # Measured over all events with a one-on-one body: +9 suppressed, 0 kept.
    r'\b(?:tax\s+exemption|property\s+tax|tax|citizenship|immigration|legal|energy|social\s+work|'
    r'health\s*care|health\s+insurance)\s+(?:application\s+)?(?:help|assistance|navigators?|'
    r'consultations?|counsel\w*)\b|'
    r'\b(?:patient|healthcare|health\s+insurance|snap|benefits)\s+navigators?\b|'
    r'\bask\s+an?\s+tech\b|\bcareer\s+counsel\w*\b',
    re.IGNORECASE)
_ONE_ON_ONE_DESC_RE = re.compile(
    r'\b(?:one[- ]on[- ]one|1[- ]on[- ]1|one[- ]to[- ]one|'
    r'personali[sz]ed\s+(?:assistance|help)|individual(?:ized)?\s+(?:assistance|help|appointments?))\b',
    re.IGNORECASE)
# A class/workshop/group is held for an audience even when its blurb promises
# one-on-one attention, and a "one-on-one tech class" is taught, not staffed
# (e112534 "Tech Assistance with Library Staff"); a volunteer listing recruits
# the helpers instead.
_SERVICE_DESK_NAME_VETO_RE = re.compile(
    r'\b(?:volunteer\w*|provide|class(?:es)?|workshops?|course|seminar|lecture|'
    r'presentation|group|training|series)\b',
    re.IGNORECASE)
_SERVICE_DESK_DESC_VETO_RE = re.compile(
    r'\bone[- ]on[- ]one\s+(?:\w+\s+)?(?:class|lesson|workshop)\b|\bnot\s+one[- ]on[- ]one\b|\bvolunteer\s+(?:opportunit\w*|roles?|positions?|shifts?)\b|'
    r'\bseeking\b[^.]{0,40}\bvolunteers\b',
    re.IGNORECASE)


def _is_one_on_one_service_desk(name, description=None):
    """True for a help desk staffed one patron at a time (see the block above)."""
    if not name or not description or not _SERVICE_DESK_NAME_RE.search(name):
        return False
    if _SERVICE_DESK_NAME_VETO_RE.search(name) or _SERVICE_DESK_DESC_VETO_RE.search(description):
        return False
    return bool(_ONE_ON_ONE_DESC_RE.search(description))


# (BL26) A dinner/brunch reserved for one bank's card or rewards-tier members
# (NYCWFF "Dinner Hosted By Flynn McGarry": "reserved exclusively for Bank of
# America Rewards Premier tier members"). The card term and the exclusivity cue
# must share a sentence, and the card is a bank's: a LIBRARY card restriction
# ("Teens in Grades 6-12 NENPL cardholders only") is a residency rule on a real
# program, and a craft class that sews "cardholders" is a craft class.
# Measured over all 256,683 events (2026-10-12): 3 hits, the 3 NYCWFF tier
# meals suppressed by hand; 0 library programs. Bank "Museums on Us" free-entry
# promos are a different shape (the museum itself is open) and stay out.
_CARD_MEMBER_TERM_RE = re.compile(
    r'\b(?:rewards\s+premier|premier\s+(?:rewards\s+)?tier|rewards\s+(?:tier\s+)?members|'
    r'(?:credit|debit)\s+card\s*(?:holders?|members?)|'
    r'(?:bank\s+of\s+america|bofa|merrill|chase|citi(?:bank)?|amex|american\s+express|'
    r'capital\s+one|mastercard|visa)\b[^.]{0,60}\bcard\s*(?:holders?|members?))\b',
    re.IGNORECASE)
_CARD_MEMBER_EXCLUSIVE_RE = re.compile(
    r'\b(?:exclusive(?:ly)?|reserved|only)\b|'
    r'\b(?:dinner|brunch|lunch(?:eon)?|tasting|reception|party)\s+for\b',
    re.IGNORECASE)


def _is_card_member_exclusive(name, description=None):
    """True when one sentence of the body limits the occasion to card members."""
    for sentence in re.split(r'(?<=[.;!?])\s+', description or ''):
        if _CARD_MEMBER_TERM_RE.search(sentence) and _CARD_MEMBER_EXCLUSIVE_RE.search(sentence):
            return True
    return False


def _is_not_public_notice(name, description=None):
    """True when the body states the occasion itself is not open to the public.

    Deliberately a SINGLE-signal rule, unlike the `_PRIVATE_BOOKING_DESC_RE` +
    `_NOT_PUBLIC_DESC_RE` pair below it: a library community-room booking never
    calls itself a "private event", it just says it is not open to the public.

    The "neither sponsored nor endorsed by <library>" half of the same LibCal
    boilerplate was prototyped as its own arm and REFUTED: it is a blanket
    disclaimer the library staples onto EVERY outside-group booking, including
    fully public ones. Its 2-row hit set contains e228086 "Community Sponsored:
    Little Readers, Big Creators", a real, live children's storytime whose body
    carries the disclaimer and nothing else. Do not add it.
    """
    description = description or ''
    match = _NOT_PUBLIC_STANDALONE_DESC_RE.search(description)
    if not match:
        return False
    start = description.rfind('.', 0, match.start()) + 1
    for char in ';!?':
        start = max(start, description.rfind(char, 0, match.start()) + 1)
    end = _SENTENCE_BREAK_RE.search(description, match.end())
    sentence = description[start:end.end() if end else len(description)]
    return not _NOT_PUBLIC_PARTIAL_VETO_RE.search(sentence)


# Members-only programming — a real occasion, but attendable only by holders of
# a membership (museum member tours/previews, social-club meetups, coworking
# member sessions, gym member classes). The map lists attendable PUBLIC events,
# so these are out of scope, and the title says so itself: venues label them
# explicitly ("Members-Only Tour: …", "[MEMBERS ONLY] …", "… | MEMBERS ONLY",
# "(Members Only)", "Fabrik Member Exclusive"). e220070 (Fabrik DUMBO) reached
# the map and was hand-suppressed on 2026-08-20, joining a long hand-suppression
# trail (90906, 157004, 173129, 206565, 210142, 223832, 224595, 197142, …).
#
# NAME-ONLY on purpose: the phrase in a title is the venue's own access notice.
# A "members only" phrase in the DESCRIPTION is deliberately NOT matched —
# museums advertise a members-only preview day inside the body of a fully
# public exhibition, and "become a member" upsell copy is everywhere.
#
# Measured over all 193,909 events: "member(s) only" 146 name matches and
# "member(s) exclusive" 20 more, every one a true members-only occasion except
# a single venue NAMED "Members Only" (a West Village lounge, e5405 "New Year's
# Eve @ Members Only West Village Lounge") — which is what the venue veto is
# for: the phrase preceded by "@"/"at", or followed by a venue noun, is a place,
# not an access restriction.
_MEMBERS_ONLY_NAME_RE = re.compile(
    r'\bmembers?[\s-]+only\b|\bmembers?[\s-]?exclusive\b', re.IGNORECASE)
_MEMBERS_ONLY_VENUE_VETO_RE = re.compile(
    r'[@]\s*members?[\s-]+only\b|\b(?:at|in)\s+members\s+only\b|'
    r'\bmembers?[\s-]+only\s+(?:lounge|club|bar|tavern|venue|band|nyc)\b',
    re.IGNORECASE)

# A member-titled preview can state its restriction without saying "only":
# members visit/view the venue before public admission. Require both signals;
# ordinary public events can advertise the same benefit in their description.
_MEMBER_PREVIEW_NAME_RE = re.compile(r'^\s*members?\b', re.IGNORECASE)
_MEMBER_PREVIEW_ACCESS_RE = re.compile(
    r'\bmembers?\b[^.!?\n]{0,100}\b(?:view|explore|visit|access|enter)\b'
    r'[^.!?\n]{0,100}\bbefore\s+the\s+(?:general\s+)?public\b',
    re.IGNORECASE)
_MEMBER_PREVIEW_PUBLIC_VETO_RE = re.compile(
    r'\b(?:open\s+to\s+(?:the\s+)?(?:general\s+)?public|public\s+welcome|'
    r'non[ -]?members?\s+(?:are\s+)?welcome)\b', re.IGNORECASE)

# Supporter-only sessions — the members-only rule for giving tiers. A "Donor
# Rehearsal", a "Patron Exclusive" dinner or a "Patrons-only Preview" is open to
# people who have given at some level, not to anyone who buys a ticket, and the
# title is again the organization's own access notice. The NY Philharmonic's
# "Donor Rehearsal: <program>" rows were hand-suppressed one at a time (267310,
# 234301, 234305) and two more reached the map on 2026-11-24 (338300, 338302).
#
# NAME-ONLY, like members-only: a public concert's description may thank its
# donors. Bare "Donor" / "Patron" without only/exclusive stays editorial
# ("Alumni & Donor Event", "Patron Week: …", "Young Patron programs"), and so do
# the public shapes that merely contain the word (blood-donor drives, "Donor
# Relationships" workshops, a library's "Patron Picks Book Club"). A library's
# patrons are its cardholders, so a title naming a library is spared.
#
# Measured 2026-11-24 over all 305,496 events: 11 name matches (8 donor
# rehearsals, 2 "Patron Exclusive", 1 "Patrons-only Preview"), every one a
# supporter-only occasion; 9 distinct source titles in crawl_events, all true.
# An OPEN rehearsal is a public event and is untouched.
_SUPPORTER_ONLY_NAME_RE = re.compile(
    r'\b(?:donors?|patrons?)[\s-]+only\b|\b(?:donors?|patrons?)[\s-]?exclusive\b|'
    r'\bdonor\s+(?:open\s+|working\s+|dress\s+)?rehearsal\b', re.IGNORECASE)
_SUPPORTER_ONLY_VETO_RE = re.compile(
    r'\b(?:librar(?:y|ies)|card\s?holders?)\b', re.IGNORECASE)

# Enrolled-student academic orientations ("New Student Orientation",
# e207564 w536 Pratt, hand-suppressed on 2026-08-20 with its two siblings) —
# a closed-audience event for a school's own incoming students, not public
# programming. NOT the same thing as a public orientation: volunteer/docent
# orientations are attendable by anyone who wants to volunteer, and the
# academic-milestone veto above deliberately spares "orientation" for exactly
# that reason — so this rule is scoped to the STUDENT form only.
#
# Two arms:
#  - the literal "…Student(s) Orientation" phrase in the name (name-only;
#    3 corpus matches, all true — Pratt ×2, NYU Performance Studies);
#  - "Orientation" in the name corroborated by a student audience in the
#    description ("A welcome and orientation day for MFA … students",
#    e207565, whose name lacks the phrase). The veto spares public
#    orientations (volunteer/docent/usher/mentor/tutor) and open-enrollment
#    phrasing ("students of all levels welcome" at a dance studio).
# Measured over all 193,909 events: the two arms together match 7 rows, all of
# them school orientations for enrolled students/their families (Pratt ×4,
# NYU ×3), 0 false positives.
_STUDENT_ORIENTATION_NAME_RE = re.compile(
    r"\b(?:new\s+)?students?'?\s+orientation\b", re.IGNORECASE)
_ORIENTATION_NAME_RE = re.compile(r'\borientation\b', re.IGNORECASE)
_STUDENT_AUDIENCE_DESC_RE = re.compile(r'\bstudents?\b', re.IGNORECASE)
_ORIENTATION_PUBLIC_VETO_RE = re.compile(
    r'\b(?:volunteer|docent|usher|mentor|tutor)s?\b|'
    r'\ball\s+levels\b|\bbeginners?\s+welcome\b|'
    r'\bopen\s+to\s+(?:the\s+)?(?:public|all|everyone)\b|'
    r'\bno\s+experience\b',
    re.IGNORECASE)

# Festival info-booth sub-listings: an org's marketing booth inside a festival
# program ("L'Alliance Booths"), not an attendable event. The name must END
# with "Booths"/"Info Booth(s)" (a name merely containing "booths" mid-phrase
# is left alone) and the description must read as visit-our-booth marketing.
_BOOTH_NAME_RE = re.compile(r'\b(info(?:rmation)?\s+booths?|booths)\s*$',
                            re.IGNORECASE)
_BOOTH_MARKETING_DESC_RE = re.compile(
    r'\b(visit|stop by|swing by|come by|find)\b[^.!?]{0,80}\bbooths?\b|'
    r'\bbooths?\b[^.!?]{0,80}\blearn more\b',
    re.IGNORECASE)

# Childcare-amenity listings: nursery/childcare offered as a convenience
# DURING another activity at the venue ("Nursery-Preschool Care ... during
# worship services"), not an attendable event itself. Children's programs and
# childcare-themed workshops ARE real events ("Toddler Storytime", "Childcare
# CPR Training", "Preschool Open House", "Kids' Night Out drop-off party"),
# so two tight gates: the name must consist ENTIRELY of childcare-amenity
# vocabulary — any other word vetoes the rule (this is what keeps
# "Babysitting 101 Training Course" and Public Records' "The Nursery: <DJ>"
# club series alive) — and the description must frame the care as provided
# during/while parents attend something else, be blank, or (for a bare
# nursery/childcare title) not describe a course; see `_is_childcare_amenity`.
_CHILDCARE_AMENITY_NAME_RE = re.compile(
    r'^(?=.*\b(?:nursery|child\s*care|babysitting)\b)'
    r'(?:(?:nursery|child\s*care|preschool|babysitting|care|and)\b[\s/&-]*)+$',
    re.IGNORECASE)
_CHILDCARE_DURING_DESC_RE = re.compile(
    r'\bduring\b[^.;!?]{0,60}\b(?:worship|services?|mass|church|meetings?|'
    r'performances?|shows?|concerts?|events?|programming|festival)\b|'
    r'\bwhile\s+(?:you|parents?|caregivers?|adults?|families)\b[^.;!?]{0,40}'
    r'\b(?:attend|participate|worship)\b|'
    r'\b(?:parents?|families|caregivers?)\s+(?:can\s+|may\s+)?attend(?:ing)?\b',
    re.IGNORECASE)
# (BL26 tail, 2026-10-16) The during-framing gate missed the bare listings these
# calendars mostly publish: "Child Care" / "Nursery" with no body at all, and
# "Nursery Care" bodies that only say "during morning hours". A title made of
# nothing but nursery/childcare words is the amenity on its own, so the rule
# also fires on a blank description, or on such a bare title whatever the body
# says — unless the body describes a course/training (a "Childcare" title over
# a provider-certification class would otherwise go). Babysitting is left out
# of the title-alone arm: a bare "Babysitting" is as often the Red Cross course.
# Measured over all crawl_events (2026-10-16): the name gate matches 300 rows on
# 7 sites, every one an amenity listing (church nurseries, Hudson Valley
# Shakespeare's festival childcare); the old gate dropped 236, this drops 300.
_CHILDCARE_BARE_TITLE_RE = re.compile(
    r'^(?=.*\b(?:nursery|child\s*care)\b)'
    r'(?:(?:nursery|child\s*care|preschool|care|and)\b[\s/&-]*)+$',
    re.IGNORECASE)
_CHILDCARE_COURSE_DESC_RE = re.compile(
    r'\b(?:course|class(?:es)?|training|certif\w*|workshop|seminar|lessons?|'
    r'info(?:rmation(?:al)?)?\s+session|subsid\w*|licens\w*)\b',
    re.IGNORECASE)


def _is_childcare_amenity(name, description):
    """Nursery/childcare offered alongside the venue's real programming."""
    name = name.strip()
    if not _CHILDCARE_AMENITY_NAME_RE.match(name):
        return False
    if _description_is_blank(description) or _CHILDCARE_DURING_DESC_RE.search(description):
        return True
    return bool(_CHILDCARE_BARE_TITLE_RE.match(name)
                and not _CHILDCARE_COURSE_DESC_RE.search(description))


# (BL26 tail, 2026-10-16) A library Friends group's book/media donation
# drop-off window ("Book Sale Collection", "Book Donation Day", "The Friends of
# the Plumsted Library Book Donation/Drop-Off"): a time to hand over boxes, not
# an occasion. The title names books plus a collection word (a "Drop-in" is a
# program, so "drop" never counts when "in" follows); then either the title
# itself says donation/drop-off, or the body talks about accepting gently-used
# / unwanted books. Program words in the title veto it (a donation
# celebration, a book swap/donation drive, a talk on a collection, an exhibit
# of books "From the Collection of …"). Mirrors find_review_candidates.py #44.
# Measured over all crawl_events (2026-10-16): 28 rows / 16 distinct listings
# on 6 sites, all donation windows (6 already dropped as "Book Donations
# Accepted" by non_event_name); the only name-gate row without either signal
# is a Grolier Club exhibit, kept.
_BOOK_DONATION_NAME_RE = re.compile(
    r'\bbooks?\b.*\b(?:donations?|collection|drop[\s-]?off|drop)\b(?![\s-]*ins?\b)'
    r'|\b(?:donations?|collection|drop[\s-]?off)\b.*\bbooks?\b',
    re.IGNORECASE)
_BOOK_DONATION_NAME_VETO_RE = re.compile(
    r'\b(?:celebrat\w*|talks?|tours?|swaps?|readings?|signings?|launch|exhibit\w*'
    r'|storytime|workshops?|clubs?|part(?:y|ies)|concerts?|festivals?)\b',
    re.IGNORECASE)
_BOOK_DONATION_STRONG_NAME_RE = re.compile(r'\b(?:donations?|drop[\s-]?off)\b', re.IGNORECASE)
_BOOK_DONATION_DESC_RE = re.compile(
    r'\b(?:accept\w*|collect\w*|bring\w*|drop(?:ping)?[\s-]?off|donat\w*)\b[^.!?]{0,80}'
    r'\b(?:gently[\s-]used|like[\s-]new|unwanted|used books|book donations|donations of)\b',
    re.IGNORECASE)


def _is_book_donation_window(name, description):
    if not _BOOK_DONATION_NAME_RE.search(name) or _BOOK_DONATION_NAME_VETO_RE.search(name):
        return False
    return bool(_BOOK_DONATION_STRONG_NAME_RE.search(name)
                or _BOOK_DONATION_DESC_RE.search(description or ''))

# Congregate-meal menu listings: a senior/older-adult center's daily lunch menu
# leaked one row per dish ("BBQ Pulled Pork", "Roasted Chicken Legs"), where the
# description is the day's menu rather than an attendable occasion. Real events
# DO happen at senior centers (concerts, bingo, classes), so two gates: the
# description must name a meal served at an older-adult/senior center with menu
# framing ("featuring"/"served with"/"menu"), AND the name must carry no
# attendable-event word — any such word vetoes the drop so a genuine
# "Bingo at the Senior Center" survives.
_CONGREGATE_MEAL_DESC_RE = re.compile(
    r'(?=.*\b(?:older[\s-]adult|senior)\s+cent(?:er|re)\b)'
    r'\b(?:breakfast|brunch|lunch|dinner)\b[^.!?]{0,60}'
    r'\b(?:featuring|served with|menu)\b',
    re.IGNORECASE)
_MEAL_ATTENDABLE_NAME_RE = re.compile(
    r'\b(?:class|workshop|concert|show|bingo|party|social|dance|tour|talk|'
    r'lecture|meeting|club|game|movie|film|trip|celebration|festival|fair|'
    r'market|performance|screening|reading|seminar|presentation|learn)\b',
    re.IGNORECASE)
# A menu's "featuring" precedes food; a real lunch gathering's precedes a
# speaker/activity. If the description carries event-content language, it's a
# genuine occasion (a lunch-and-learn, performance, etc.), not a menu — veto.
_MEAL_REAL_EVENT_DESC_RE = re.compile(
    r'\b(?:speakers?|presenters?|presentation|learn|discussion|workshop|'
    r'seminar|performance|live music|\bdj\b|rsvp|registers?|registration|'
    r'q&a|screening|demonstration|entertainment|guest)\b',
    re.IGNORECASE)

# Standing physical attractions described as something you ride or visit
# whenever the venue is open, rather than a scheduled event — a park's splash
# pad / water obstacle course, a carousel ("Le Carrousel", "The Splash Zone").
# The "<attraction-venue> admission" names are dropped on the name above; these
# carry a plain proper-noun name, so they need a corroborating description: an
# attraction/ride noun AND visit-it framing. Any attendable-event word in the
# name vetoes the drop (a "Carousel Concert" or "Splash Pad Story Hour" is a
# real event), and the rule never fires when the description is missing.
_ATTRACTION_DESC_RE = re.compile(
    r'\b(?:water\s+attraction|newest\s+attraction|carr?ousel|'
    r'splash\s+(?:pad|zone)|obstacle\s+course\s+on\s+the\s+water)\b',
    re.IGNORECASE)
_ATTRACTION_VISIT_RE = re.compile(
    r'\b(?:creatures?\s+to\s+ride|to\s+ride\b|hop\s+(?:on|around)|climb\s+on|'
    r'take\s+a\s+(?:whirl|spin|ride))\b',
    re.IGNORECASE)
_ATTRACTION_NAME_VETO_RE = re.compile(
    r'\b(?:concert|show|class|workshop|party|social|dance|tour|talk|lecture|'
    r'meeting|club|game|movie|film|screening|reading|festival|fair|market|'
    r'performance|celebration|night|series|hour|story\s*time|camp|race|run|'
    r'meet|fest|recital|jam|mixer|opening|reception|sing-?along)\b',
    re.IGNORECASE)

# Bare holiday-name closure markers: a venue/office calendar leaks a federal
# holiday as an "event" whose body announces a CLOSURE ("Memorial Day" — "The
# office is closed in observance of the holiday."), not an attendable occasion.
# Real holiday programming shares the name ("Memorial Day" BBQ at a bar,
# "Juneteenth" art workshop, "Independence Day" teaser), so three gates: the
# name must be ONLY a bare holiday marker (exact-anchored, optional
# "(observed)"/year), the description must carry closure/observance framing, and
# any attendable language in the description vetoes the drop. Never fires without
# a description.
_HOLIDAY_NAMES = (
    r"(?:new\s+year'?s?(?:\s+(?:eve|day))?|"
    r"martin\s+luther\s+king(?:\s+jr\.?)?(?:\s+day)?|mlk(?:\s+jr\.?)?(?:\s+day)?|"
    r"presidents?'?\s+day|washington'?s?\s+birthday|lincoln'?s?\s+birthday|"
    r"memorial\s+day|juneteenth|independence\s+day|fourth\s+of\s+july|july\s+4(?:th)?|"
    r"labor\s+day|columbus\s+day|indigenous\s+peoples[’']?\s+day|veterans?\s+day|"
    r"thanksgiving(?:\s+day)?|christmas(?:\s+eve|\s+day)?|halloween|easter(?:\s+sunday)?)"
)
_HOLIDAY_MARKER_NAME_RE = re.compile(
    r"^\s*" + _HOLIDAY_NAMES +
    r"\s*(?:\(?observed\)?)?\s*(?:\d{4})?\s*$", re.IGNORECASE)

# Venue-OPEN holiday notices — the exact inverse of the closure rule above and
# just as much a non-event ("Columbus Day/Indigenous Peoples' Day | Innisfree
# Open for Holiday" — "Innisfree is open in observance of..."). It announces the
# building's hours on a holiday; nothing is scheduled.
#
# The danger of any "Open"/"Holiday" rule is eating real programming, so the
# gates are narrow: the name must contain BOTH a holiday name AND an explicit
# "open for/on/during <the holiday>" construction (which "Open Studios", "Open
# House", "July 4th Concert" never produce), the description must carry
# observance framing, and the same attendable-language veto as the closure rule
# applies — so "Memorial Day BBQ - We're Open for the Holiday!" survives.
_HOLIDAY_OPEN_NOTICE_NAME_RE = re.compile(
    r"\bopen\s+(?:for|on|during)\s+(?:the\s+)?"
    r"(?:holiday|observance|" + _HOLIDAY_NAMES + r")\b", re.IGNORECASE)
_HOLIDAY_NAME_ANYWHERE_RE = re.compile(r"\b" + _HOLIDAY_NAMES + r"\b", re.IGNORECASE)
_CLOSURE_OBSERVANCE_DESC_RE = re.compile(
    r"\b(?:closed|will\s+be\s+closed|office\s+closed|closure|"
    r"no\s+(?:school|classes|programs?|programming|service|services)|"
    r"in\s+observance|observ(?:ed|ance)\s+of|holiday\s+closure)\b", re.IGNORECASE)
_HOLIDAY_ATTENDABLE_DESC_VETO_RE = re.compile(
    r"\b(?:celebrate|celebration|join\s+us|come\s+(?:celebrate|join|out)|party|bbq|"
    r"cookout|parade|concert|live\s+music|\bdj\b|festival|kick\s+off|kickoff|"
    r"brunch|dinner|cocktails?|drinks?|special\s+menu|performance|dance)\b",
    re.IGNORECASE)

# Drink/food "month"/"week" promotions: a bar/restaurant's marketing period
# ("Martini Month" — "special Tanqueray martinis throughout June"), a span of
# drink specials rather than a single attendable event. Real events anchor on
# these too (a "Negroni Week Tasting", a "Burger Month Kickoff Party"), so three
# gates: name = "<drink/food> month|week", description carries promo-special
# framing ($price / special / all-month), and any attendable word in name or
# description vetoes the drop. Weekday forms ("Margarita Mondays") are excluded —
# those are recurring social events people attend.
_DRINK_PROMO_NAME_RE = re.compile(
    r'\b(?:martini|cocktail|margarita|negroni|spritz|wine|whisk(?:e)?y|bourbon|'
    r'tequila|mezcal|gin|rum|vodka|sangria|champagne|prosecco|beer|cider|sake|'
    r'oyster|burger|taco|lobster|pizza|pasta|ramen|dumpling|wing|milkshake|sundae)'
    r'\s+(?:month|week)\b', re.IGNORECASE)
_PROMO_SPECIAL_DESC_RE = re.compile(
    r'(?:\$\d+|\bspecials?\b|\bdeals?\b|half[\s-]?off|\bdiscount\b|\bfeatured\b|'
    r'\ball\s+(?:month|week)\b|throughout\s+(?:the\s+)?(?:month|week|january|'
    r'february|march|april|may|june|july|august|september|october|november|'
    r'december))', re.IGNORECASE)
_PROMO_ATTENDABLE_VETO_RE = re.compile(
    r'\b(?:party|tasting|dinner|pairing|class|workshop|festival|fest|kickoff|'
    r'kick-?off|live\s+music|\bdj\b|concert|dance|competition|contest|throwdown|'
    r'crawl)\b', re.IGNORECASE)

# Buy-one-get-one ticket promotions ("Kids' Night on Broadway at Top of the
# Rock" — "Buy one full-price adult Timed Admission ticket and receive one
# complimentary youth ticket…", e225309 w41 Rockefeller Center, hand-suppressed
# on 2026-08-20). Nothing is programmed: the attraction's normal admission is
# discounted for a few days.
#
# The offer must OPEN the description, and that anchor is the entire rule. A
# BOGO phrase merely present in the body is emphatically NOT junk — 53 events
# carry one, and they include real programming that happens to advertise a deal
# ("Missing Movies Double Feature", "DUMBO After Dark", "Karaoke Tuesday with
# the Fabulous LaMaria", 6 of them live right now). What separates the promo is
# that the offer is ALL there is: the body opens with the transaction because
# there is no event to describe first. Anchored, the corpus yields 4 matches
# over all 193,874 events — a pretzel-day BOGO, "Best Friend Promo!", "July 4
# Weekend BOGO!" and e225309 — all four promos, none live.
#
# The veto is the second safety net for the day a real event leads with its
# ticket offer and then describes itself.
#
# fix1214: the anchor tolerates a short "<label>:" lead-in and a "a
# complimentary <item> and" sweetener before the offer — e355794 "Date Night at
# the Banksy Museum" ("Friday Date Night: a complimentary glass of wine and buy
# one, get one 50% off museum admission.", w800, suppressed by hand). Over all
# 322,899 events that adds exactly that row; over 1.73M crawl_events it adds no
# other name/body pair. The NAME now also vetoes on `_PROMO_ONLY_VETO_RE`: the
# start anchor alone dropped "Comedy Mob Mondays" ("Buy one drink get one drink
# free no minimums.", a comedy show, one crawl_event).
_BOGO_OFFER_DESC_RE = re.compile(
    r'^\s*(?:[^:.!?\n]{1,40}:\s*)?'
    r'(?:(?:a|one)\s+(?:free|complimentary)\s+(?:[\w\'’-]+\s+){0,3}?(?:and|plus|&|\+)\s+)?'
    r'buy\s+one\b[^.]{0,80}?\b(?:get|receive)\s+one\b', re.IGNORECASE)
_BOGO_ATTENDABLE_VETO_RE = re.compile(
    r'\b(?:join\s+us|featuring|performance|performing|live\s+music|\bdj\b|'
    r'concert|show(?:case)?|screening|class|workshop|tour|doors\s+open|'
    r'lineup|line-up|hosted\s+by|presents)\b', re.IGNORECASE)

# Standing daily happy hour — a bar's permanent drink-deal window published as a
# dated row ("Happy Hour & Live Music" — "The venue advertises daily happy hour
# deals on drinks and food along with live music", e225510 w1290 Don't Tell
# Mama, hand-suppressed on 2026-08-20). It is the `<drink> Month/Week` promo's
# nearest sibling: an offer that is true every day, not something that happens.
#
# **"Happy hour" in a name is NOT a junk signal and must never become one** —
# 50 live events are named one right now, and they are named programming: DJ
# sets ("[happy hour] ✽ she.they.dj ✽"), "Poetry Happy Hour", "Art History
# Happy Hour", comedy hours, networking mixers, run-club post-run drinks. The
# discriminator is entirely in the BODY, and specifically in its FREQUENCY: a
# standing offer describes itself as daily/nightly/every day, which no dated
# programme ever does. Weekly and monthly forms are deliberately excluded — a
# weekly happy hour IS a recurring event people show up to ("Sunday Football
# Happy Hour", "Weekly Happy Hour", "Dumbo Happy Hour" on first Wednesdays,
# all live), and only the every-single-day form is a pure venue amenity.
#
# Measured over all 193,874 events: 14 matches, 0 live, and every one of the 14
# is a venue's standing happy hour. None of the 50 live "happy hour" events
# comes within reach of the frequency gate.
_HAPPY_HOUR_NAME_RE = re.compile(r'\bhappy\s+hour\b', re.IGNORECASE)
_STANDING_OFFER_DESC_RE = re.compile(
    r'\b(?:daily|nightly|every\s+day|seven\s+days\s+a\s+week|'
    r'7\s+days\s+a\s+week)\b', re.IGNORECASE)
_HAPPY_HOUR_DEAL_DESC_RE = re.compile(
    r'\b(?:deals?|specials?|discounted)\b|\$\d', re.IGNORECASE)


def _is_standing_happy_hour(name, description):
    """True for a venue's permanent daily happy hour published as an event."""
    if not name or not description:
        return False
    return bool(_HAPPY_HOUR_NAME_RE.search(name)
                and _STANDING_OFFER_DESC_RE.search(description)
                and _HAPPY_HOUR_DEAL_DESC_RE.search(description))

# National FOOD/DRINK holiday marketing posts ("National Fajita Day" — "Come
# grab some sizzling goodness for National Fajita Day!", e221838 w868 Hudson
# Blue, hand-suppressed at classification on 2026-08-17). A bar or restaurant
# hangs a hashtag holiday on its normal service: nothing is programmed, nothing
# starts, you just eat there that day. Sibling of the `<drink> Month/Week` promo
# rule above, which covers the named-period form.
#
# **A name-only version of this rule was measured and REFUTED on 2026-07-27**
# (test_processor.TestJunkFilterGaps20260727
# .test_national_food_day_deliberately_not_dropped): a bare "National Chicken
# Wing Day" with no body is a coin flip on intent, because venues do host real
# themed nights on the same food holidays. That ruling stands — this rule adds
# the second signal it was missing and fires ONLY on a body written as dining
# marketing ("Come grab…", "Buy one, get one", "$5 pours"). A bare marker with
# no description still survives, and so does one whose body describes a party.
# The narrowing costs 7 of the 30 name matches (30 → 23) and is the right
# direction. It also catches e200728, the row the 2026-07-27 pass suppressed by
# hand — that one's body is "Come grab some wings…", i.e. it always had the
# second signal the refuted name-only rule could not see.
#
# The load-bearing gate is that the WHOLE name is "National <food/drink> Day"
# and the qualifier comes from a closed food/drink list. The national-day family
# at large is overwhelmingly real programming — National Trails Day, National
# Cleanup Day, National Zoo Day, National Superhero Day, National Scrabble Day,
# National Seed Swap Day, National Honey Bee Day, National Youth Takeover Day —
# so nothing but the food/drink axis may decide this. Anything appended to the
# title means a real occasion was built on the holiday and the anchor spares it:
# "National Ice Cream Day at the Carousel" (Prospect Park), "National Pizza Day
# Dinner", "National Chicken Finger Day Challenge", "Whispering Angel Rosé
# Tasting – National Rosé Day". A trailing dash clause is allowed ONLY because
# e221838 arrived with its own description glued onto the title.
#
# Measured over all 190,989 events: 30 name matches, all 30 bar/restaurant promos
# from five venues (w868, w1348, w1349, w1199, w5057), ZERO real events; 23 of
# them also clear the description gate and are what this rule drops. Zero of the
# nine a human has already reviewed were KEPT — all nine were suppressed by hand,
# the opposite of the "Whiskey Wednesday" weekday-special precedent (see
# test_junk_filter_calendar_non_events.TestWeekdayFoodSpecialsStayUnfiltered),
# where the reviewed row was deliberately kept. The one still live (e191338
# "National Drink Beer Day", w1349) is a correct kill the suppression pass has
# not reached. Foods NOT on the list keep their
# rows: "National Oreo Day" at Chelsea Market and 'National "Tziki" Day' are real
# and are spared by omission, which is the intended failure direction.
_FOOD_DRINK_HOLIDAY_NOUN = (
    r'(?:'
    r'pizza|taco|fajita|burrito|nacho(?:s)?|guacamole|quesadilla|empanada(?:s)?|'
    r'burger|cheeseburger|hamburger|hot\s*dog|meatball(?:s)?|'
    r'chicken\s+(?:wing|finger|tender|nugget)s?|wing(?:s)?|'
    r'french\s+fr(?:y|ies)|tater\s+tot(?:s)?|'
    r'pasta|spaghetti|lasagna|ramen|dumpling(?:s)?|sushi|steak|bbq|barbecue|'
    r'oyster(?:s)?|lobster|shrimp|'
    r'bagel|pretzel|pancake(?:s)?|waffle(?:s)?|french\s+toast|'
    r'donut(?:s)?|doughnut(?:s)?|cookie(?:s)?|brownie(?:s)?|cupcake(?:s)?|'
    r'ice\s*cream|gelato|sundae|milkshake|dessert|cheesecake|'
    r'wine\s+and\s+cheese|wine\s*&\s*cheese|'
    r'margarita|martini|mojito|daiquiri|pi(?:n|ñ)a\s+colada|sangria|'
    r'cocktail(?:s)?|mimosa|bloody\s+mary|old\s+fashioned|negroni|spritz|'
    r'whisk(?:e)?y(?:\s+sour)?|bourbon|scotch|rum|vodka|gin|tequila|mezcal|sake|'
    r'wine|prosecco|champagne|beer|ipa|lager|stout|cider|'
    r'espresso|latte|boba|bubble\s+tea|iced\s+tea'
    r')'
)
# Optional flavour/colour qualifiers ("Vanilla Ice Cream", "Red Wine"). Kept
# separate from the noun list so the list stays a list of foods.
_FOOD_HOLIDAY_NAME_RE = re.compile(
    r'^\s*national\s+'
    r'(?:(?:drink|eat|sip)\s+)?'
    r'(?:(?:vanilla|chocolate|strawberry|red|white|ros(?:e|é)|sparkling|iced|'
    r'frozen|craft|dark|spicy)\s+){0,2}'
    + _FOOD_DRINK_HOLIDAY_NOUN +
    r'\s+day\s*[!.]?'
    r'(?:\s*[-–—:]\s*.{0,160})?'      # e221838 glued its description onto the title
    r'\s*$',
    re.IGNORECASE)
# The second signal: the body reads as dining marketing rather than an occasion.
# Deliberately does NOT accept a blank description — that is the exact case the
# 2026-07-27 refutation covers.
_FOOD_HOLIDAY_DESC_RE = re.compile(
    r'\bcome\s+(?:on\s+)?(?:grab|in|down|by|celebrate|enjoy|try|sip|taste|indulge)\b|'
    r'\bgrab\s+(?:a|an|some|your|yourself)\b|'
    r'\bstop\s+(?:by|in)\b|'
    r'\bjoin\s+us\b[^.!?]{0,70}\b(?:grab|sip|try|enjoy|indulge|drink|taste|order|'
    r'bite|glass|pour|pours|slice)\b|'
    r'\bsip\s+on\b|\bindulge\b|'
    r'\bbuy\s+one\b|\bwhile\s+supplies\s+last\b|'
    r'\bspecial(?:ty)?\s+(?:drink|cocktail|menu|food|pricing)|'
    r'\$\d|\bhalf[\s-]?off\b|\bbogo\b|'
    r'\bour\s+(?:bartenders|kitchen|chefs?)\b|'
    r'\bhappy\s+hour\b',
    re.IGNORECASE)
# Any real programming hung on the holiday keeps the row. Measured to fire on
# none of the 30 name matches, so it costs no yield and covers the realistic
# failure mode (a venue that turns the holiday into an actual party one year).
_FOOD_HOLIDAY_VETO_RE = re.compile(
    r'\b(?:party|tasting|pairing|class|workshop|demo(?:nstration)?|festival|fest|'
    r'live\s+music|\bdj\b|band|concert|screening|film|comedy|trivia|karaoke|'
    r'bingo|tour|parade|hike|volunteer|ranger|market|pop[\s-]?up|competition|'
    r'contest|challenge|fundraiser|benefit|ticket(?:s|ed)?|rsvp|register|'
    r'registration|guest\s+chef|cook[\s-]?off)\b',
    re.IGNORECASE)

# (6) Ticketing upsell PRODUCTS. A venue's ticket store publishes its packages
# and bundles on the same feed as its exhibitions, so a thing you BUY reaches the
# extractor looking like a thing you ATTEND. Raised by the 2026-08-17
# classification pass, which could only label two ARTECHOUSE (w1166) rows
# UNKNOWN: e222525 "VIP & Date Night Packages" and e222526 "ARTECHOUSE x Color
# Factory Experience Bundle" ("Both tickets must be redeemed within 30 days of
# purchase"). The venue's genuine exhibitions already exist as their own rows, so
# these add nothing but a duplicate pin. The same shape recurs across the
# corpus — Empire State Building "Birthday Celebration Packages", SUMMIT "Spring
# Bundle", ArtTable "VIP Pass Packages".
#
# Two gates plus a veto, per this block's convention:
#   - the NAME must END on "package(s)" / "bundle(s)". The tail anchor is
#     load-bearing: "VIP package" appears INSIDE plenty of real listings (Bear
#     Mountain's "Magical Princess Brunch" offers "an optional VIP package"), and
#     only a title that ends on the product noun IS the product.
#   - the DESCRIPTION must read as a purchase product: the package/bundle
#     "includes"/"provides" a ticket or access, must be "redeemed", is a
#     "pre-order", names an "availability window" or an "anytime ticket".
#   - the VETO spares the two real-event families that clear both gates.
#
# The veto is measured, not decorative. Over all 191,070 events only 17 titles
# end on package/bundle, and TWO of them are real: e21299 "Buster Keaton Shorts
# Package" (a cinema shorts PROGRAMME — `shorts`/`films` veto) and e23209 "LIU
# Cares Week: Care in Every Package" (a care-package packing drive — `come
# together`/`participate`/`donate`/`drive` veto). A bare name-tail rule would
# have killed both.
#
# Measured over all 191,070 events plus 134,254 crawl_events from the last 21
# days: 8 net-new events and 2 net-new crawl_events, every one a purchase
# product or a private-hire package. ZERO live, ZERO reviewed-and-kept, ZERO
# false positives. Known accepted miss (fail-safe): e205218, the February
# ARTECHOUSE bundle whose body is pure marketing copy with no purchase term.
_TICKET_PRODUCT_NAME_RE = re.compile(
    r'\b(?:packages?|bundles?)\s*[.!]?\s*$', re.IGNORECASE)
_TICKET_PRODUCT_DESC_RE = re.compile(
    r'\b(?:package|packages|bundle|bundles|tickets?)\b[^.!?]{0,80}'
    r'\b(?:includes?|provides?|grants?|offers?)\b'
    r'|\b(?:includes?|provides?|grants?|offers?)\b[^.!?]{0,80}'
    r'\b(?:ticket|tickets|admission|access|entry|pass|passes)\b'
    r'|\bmust\s+be\s+redeemed\b|\bredeem(?:ed|able)?\b[^.!?]{0,40}\bpurchase\b'
    r'|\bdays?\s+of\s+purchase\b|\bpre-?order\b'
    r'|\bavailability\s+window\b|\banytime\s+ticket\b'
    r'|\badd[\s-]?on\b[^.!?]{0,40}\b(?:ticket|purchase|price)\b',
    re.IGNORECASE)
_TICKET_PRODUCT_VETO_RE = re.compile(
    r'\b(?:short(?:s)?|film(?:s)?|feature|screening|double\s+feature|'
    r'programme?\s+of|retrospective|'
    r'come\s+together|participate|volunteer|donate|drive|'
    r'performance|concert|band|\bdj\b|live\s+music|'
    r'workshop|class(?:es)?|lecture|panel|reading|tour\b|'
    r'parade|festival)\b',
    re.IGNORECASE)

# Retail spend-and-get promotions: a vendor's purchase incentive leaked from a
# venue calendar ("Blackbird Special World Cup Promotion" — "Spend $40 ...
# receive a free 4-pack ... while supplies last"). Two gates: name ends in
# "promo(tion)" and the description carries retail-incentive framing. (Name
# alone is ambiguous — a band can be named "...Pawn Promotion".)
_RETAIL_PROMO_NAME_RE = re.compile(r'\bpromo(?:tion)?\s*$', re.IGNORECASE)
_RETAIL_PROMO_DESC_RE = re.compile(
    r'(?:spend\s+\$?\d+|while\s+supplies\s+last|receive\s+a\s+free|'
    r'\bfree\s+\w+.{0,25}\b(?:with|when\s+you)\b|%\s*off|\$\d+\s+(?:off|reward)|'
    r'purchase\s+\w+.{0,20}\bget\b)', re.IGNORECASE)

# Promotions with no gathering (BL116, run1128): a tourism board's deal week or
# a mall's shop-for-charity window published as a dated row. Nothing is
# programmed anywhere on those dates; the row is an offer. Three narrow shapes,
# measured over all 308,856 events (decisions.md, "Promotion-only listings are
# junk"):
#
# * `deal_week_umbrella` -- the whole NAME is the deal week ("NYC Broadway
#   Week", "NYC Must-See Week", "NYC Hotel Week", "NYC Off-Broadway Week",
#   optionally with a mark, season or year). Name-only and fullmatch: a
#   programmed occasion inside the week names itself after the colon
#   ("Must-See Week 2027: Art Chantry Sneak Peek", "NYC Must-See Week 2026:
#   Behind the Scenes Archives Tour") and survives. Restaurant Week is NOT in
#   the list on purpose: the data1114 ruling keeps one official row per
#   citywide occasion.
# * `offer_bundle` -- the body calls the row "a bundle of offers/deals" ("NYC
#   Winter Outing").
# * `purchase_donation_promo` -- the body addresses a SHOPPER, not an attendee:
#   "25% of your full price, pre-tax purchases will be donated" (Champions for
#   Charity at a mall), "20% of your qualifying food sales donated" (a
#   dine-to-donate night). The second person is the whole rule: "10% of all
#   sales benefit ..." appears in 60 rows that are benefit concerts, markets,
#   art shows and sip-and-shop evenings, and those stay.
#
# A bare "2-for-1" is refuted as a signal: 57 rows carry one and 40 of them are
# karaoke nights, comedy shows, parties and a double feature.
_DEAL_WEEK_NAME_RE = re.compile(
    r"(?:[\w.'’-]+\s+){0,2}"
    r'(?:broadway|off[\s-]broadway|must[\s-]see|hotel)\s+week'
    r'\s*(?:℠|®|™|\((?:sm|tm|r)\))?'
    r'(?:\s+(?:winter|spring|summer|fall|autumn))?(?:\s+20\d\d)?\s*[.!]?',
    re.IGNORECASE)
_OFFER_BUNDLE_DESC_RE = re.compile(r'\bbundle\s+of\s+(?:offers|deals)\b', re.IGNORECASE)
_PURCHASE_DONATION_DESC_RE = re.compile(
    r'\b\d{1,3}\s*%\s+of\s+your\s+(?:[\w,-]+\s+){0,5}?'
    r'(?:purchases?|sales|bill|check|order|tab)\b[^.]{0,60}?'
    r'\b(?:donat|benefit|go(?:es)?\s+to\b|support)', re.IGNORECASE)
# Programming in the body means an occasion was built around the offer.
_PROMO_ONLY_VETO_RE = re.compile(
    r'\b(?:live\s+music|dj|band|concert|perform(?:ance|ances|ing|s)?|reception|'
    r'class|workshop|tasting|party|raffle|auction|trivia|bingo|karaoke|comedy|'
    r'screening|speaker|panel|talk|tour|market|fair|festival|vendors?|'
    r'meet\s+(?:and|&)\s+greet|signing|parade|ceremony)\b', re.IGNORECASE)

# DISCOUNT-OFFER listings (fix1214): a member perk or ticket deal published as
# its own dated row, titled by the offer — e356331 "15% Discount: Masterpieces:
# A Virtual Experience of the Museo del Prado" (Untapped New York w4733: "Member
# discount (15% off) on the in-person immersive experience …"), e15569 "2 for 1
# Tickets | NYC Must See Week". The thing being discounted is listed by its own
# venue; this row is the coupon.
#
# The offer PREFIX alone is refuted: Murray's Cheese titles real tastings "$20
# OFF Spanish Cheese & Wine Tasting" and "BUY ONE GET ONE! Pasta Making &
# Cheese Tasting", "Two for one TICKETS comedy night with …" is a comedy show and
# "50% OFF OMNY Cards with Fair Fares" is an enrollment event. Three gates:
#   1. the name OPENS with the offer (N% off/discount, $N off, BOGO, buy one get
#      one, 2-for-1 tickets/admission, promo/discount code, coupon, "Discount:",
#      member discount) — "Discount Tuesday Comedy Show", "Half-price wine night"
#      and "Happy hour" never reach gate 2;
#   2. the description's FIRST sentence is about the offer too (a real tasting
#      opens by describing the tasting);
#   3. no programming word (`_PROMO_ONLY_VETO_RE`) in name or body, and no
#      weekday/food/drink word: "50% Off Mondays" and other weekday food/drink
#      specials are the human-review class pinned by
#      test_junk_filter_calendar_non_events.TestWeekdayFoodSpecialsStayUnfiltered.
# Measured 2026-12-14 over all 322,899 events: 27 name hits, 12 fire — 10 were
# already `retail_sale_window` rows (used-book sale, member musical discount,
# back-to-school code) and 2 are new (e356331, e15569), all offers, 0 real
# events. Over 1.73M crawl_events one more distinct pair fires, 'Discount: "The
# Scout" at New York's Film Forum' (an Untapped member discount).
_DISCOUNT_OFFER_NAME_RE = re.compile(
    r'^\s*[\W_]*(?:(?:up\s+to\s+)?\d{1,3}\s*(?:%|percent)\s*(?:off|discount)\b'
    r'|\$\d+\s+off\b|bogo\b|buy\s+one,?\s+get\s+one\b|b1g1\b'
    r'|(?:2|two)[\s-]*(?:for|4)[\s-]*(?:1|one)\s+(?:tickets?|admissions?|entry)\b'
    r'|promo(?:tion(?:al)?)?\s+code\b|discount\s+code\b|coupon\b'
    r'|discount\s*(?::|\s[-–—])|member(?:s|s\'|’s|\'s)?\s+discount\b)', re.IGNORECASE)
_FIRST_SENTENCE_RE = re.compile(r'^[^.!?\n]*')
_DISCOUNT_OFFER_DESC_RE = re.compile(
    r'\b\d{1,3}\s*(?:%|percent)\s*(?:off|discount)\b|\bdiscount(?:s|ed)?\b|\$\d+\s+off\b'
    r'|\bbogo\b|\bbuy\s+one\b|\b(?:2|two)[\s-]*(?:for|4)[\s-]*(?:1|one)\b'
    r'|\b(?:promo|discount|coupon)\s+code\b|\buse\s+code\b|\bwith\s+code\b', re.IGNORECASE)
_DISCOUNT_OFFER_FOOD_VETO_RE = re.compile(
    r'\b(?:(?:mon|tues|wednes|thurs|fri|satur|sun)days?|food|drinks?|beers?|'
    r'cocktails?|wines?|margaritas?|menu|brunch|tacos?|wings?|pizza|burgers?|'
    r'oysters?|happy\s+hour)\b', re.IGNORECASE)


def _is_discount_offer_listing(name, description):
    """True for a row titled by a discount offer whose body is only that offer."""
    if not name or not description or not _DISCOUNT_OFFER_NAME_RE.search(name):
        return False
    first = _FIRST_SENTENCE_RE.match(description.strip()).group(0)
    if not _DISCOUNT_OFFER_DESC_RE.search(first):
        return False
    both = name + ' ' + description
    return not (_PROMO_ONLY_VETO_RE.search(both)
                or _DISCOUNT_OFFER_FOOD_VETO_RE.search(both))

# Retail DISCOUNT WINDOWS: a shop's markdown period published as a dated row
# ("Storewide Sale!", "30% off Used Books", "Member Shopping Days", "Winter
# Member Shopping Week", "Valentino Sample Sale - Up to 80% Off"). Nothing is
# programmed; the store's normal merchandise is cheaper for a while. Raised by
# the 2026-09-15 pass, which found ~26 of these handled inconsistently — the
# same MoMA "Member Shopping Days" row typed `Market` one month and `Party`
# another, two rows left UNKNOWN, nine suppressed by hand and two still live.
#
# **A `\bsales?\b` gate was MEASURED AND REFUTED.** Over the 37,129 active
# events a broad name regex (percent-off | sale | discount | shopping day/week |
# markdown | clearance | black friday) returns 70 hits and the great majority
# are REAL: library Friends book sales (14 of them), plant sales, bake sales,
# yard/stoop/sidewalk sales, juried arts-&-crafts sales, holiday pottery
# shows-and-sales, "Discount Philosophy (Live Comedy)", "Yard Sale Comedy Open
# Mic", and two workshops about building a SALES FUNNEL. A rule keyed on the
# word "sale" is unshippable at any description gate, so it is not shipped.
#
# What IS shippable splits in two, and both halves veto on
# `_ATTENDABLE_OCCASION_NAME_RE` over the NAME plus a small programming veto
# over both fields:
#
#   - SELF-DESCRIBING windows, name-only: "storewide sale/discount/savings",
#     "member(s) shopping day(s)/week(end)/event", "discount day(s)/week(end)".
#     The title IS the offer; no other reading exists. Name-only is required,
#     not lazy — the live MoMA row's body is literally "No description
#     available.", so a description gate would spare the one row most in need.
#   - OFFER titles needing corroboration: an explicit "N% off" / "up to N%
#     off" / "N percent off", or "sample sale", plus a body that reads as a
#     markdown (a discount/percentage, half-price, clearance, overstock, "use
#     code", "priced at $5", "$5 & up", "a fraction of the cost").
#
# The name veto is what keeps the near misses alive, and it earns its keep on
# real rows: "Your Social Summer Starts Here 20% Off for NEW Bowlers!" (a 6-week
# bowling league — `social`), "50% OFF OMNY (Metro) Cards with Fair Fares" (a
# benefits ENROLLMENT event — `fair`), "Sample Sale Party with DJ". The
# programming veto covers the rest: a sample sale with a `pop-up`, a `giveaway`,
# `drink specials` or a `charm bar` is an occasion built around the markdown and
# survives (e70851 "Spring Sample Sale" with food pop-ups, e224755 "Late Summer
# Sample Sale" with drink specials and a giveaway, e158946 "Pop-Up Sample Sale").
#
# Measured over all 223,966 events: **27 hits, 27 retail discount windows, 0
# false positives, 0 previously reviewed-and-KEPT rows** (2 live, 12
# hand-suppressed, 13 archived-only), and none of them was already caught by
# another junk rule. 27 matching crawl_events over the last 21 days. Accepted
# fail-safe misses, all in the safe direction: a sample sale whose body names no
# discount at all (e216402 Tibi; the THIN-body ones such as e16543 Moose
# Knuckles and e142306 are caught since BL60, see below) and "Buy One
# Tour Ticket, Get One 50% Off", vetoed by its own word `tour`. A bare
# "<season> Sale" / "Black Friday Sale" deliberately does NOT match; that is the
# exact shape the refutation above is about.
_SALE_WINDOW_SELF_NAME_RE = re.compile(
    r'\bstore[\s-]?wide\s+(?:sale|discount|savings)\b'
    r'|\bmember(?:s|s\')?\s+shopping\s+(?:day|days|week|weekend|event)\b'
    r'|\bdiscount\s+(?:day|days|week|weekend)\b', re.IGNORECASE)
_SALE_WINDOW_OFFER_NAME_RE = re.compile(
    r'\b(?:up\s+to\s+)?\d{1,3}\s*(?:%|percent)\s*off\b'
    r'|\bsample\s+sale\b', re.IGNORECASE)
_SALE_WINDOW_OFFER_DESC_RE = re.compile(
    r'\b\d{1,3}\s*(?:%|percent)\s*(?:off|discount)\b|\bdiscount(?:s|ed)?\b'
    r'|\bhalf[\s-]?(?:off|price(?:d)?)\b|\bmarked\s+down\b|\bclearance\b'
    r'|\bsavings\b|\buse\s+code\b|\bpromo\s+code\b|\bwith\s+code\b'
    r'|\bsale\s+price|\bfraction\s+of\s+the\s+cost\b|\boverstock\b'
    r'|\bstarting\s+at\s+\$\d|\bpriced\s+at\s+\$\d|\$\d+\s*(?:&|and)\s*up\b',
    re.IGNORECASE)
# Programming built around the markdown means there IS something to attend.
_SALE_WINDOW_VETO_RE = re.compile(
    r'\bpop[\s-]?ups?\b|\bgiveaway\b|\btasting\b|\bcharm\s+bar\b'
    r'|\bdrink\s+specials?\b|\blive\s+music\b|\bdj\b|\bkaraoke\b|\btrivia\b'
    r'|\bfood\s+truck', re.IGNORECASE)
# THIN-BODY sample sales (BL60, user-approved 2026-10-23). The fail-safe miss
# above — a sample sale whose body names no discount — turned out to be the
# common shape of an aggregator's sample-sale card: a blank body, the title
# echoed back, or one short sentence saying where it is ("Save The Duck
# Outerwear Sample Sale at Chelsea Market."). Such a row has nothing to attend
# beyond the shopping window, so a "sample sale" title is enough once the body
# is that thin (≤ `_SAMPLE_SALE_THIN_CHARS`, at most one sentence plus a
# trailing one/two-word fragment such as "Free."). A body that says anything
# more still needs the markdown corroboration, and the name/programming vetoes
# above still apply. Measured 2026-10-23 over all events: 9 new hits (e16543
# Moose Knuckles, e88684/e91219/e294465 James Perse, e142306 Privé, e156867 and
# e298465 Mackage, e282875 holiCHIC, e299786 Save the Duck), all retail sample
# sales, 0 false positives; over all crawl_events, 14 distinct name/body pairs,
# all sample sales.
_SAMPLE_SALE_NAME_RE = re.compile(r'\bsample\s+sale\b', re.IGNORECASE)
_SAMPLE_SALE_THIN_CHARS = 120
# A sentence boundary followed by at least three more words: a second real
# sentence, not a "Free." tail.
_SECOND_SENTENCE_RE = re.compile(r'[.!?]\s+\S+\s+\S+\s+\S')
# In-store GIVEAWAYS (BL60, 2026-10-23): a café/shop's purchase-free freebie
# mechanic published as a dated row. Three w6018 (Dumbo Improvement District)
# rows about the café maman, suppressed in the 2026-10-19 run: e297019 "Maelys x
# maman collaboration" (first 50 guests receive a complimentary beverage),
# e297023 "Find a Pumpkin, Find a Cookie at Maman" (sticker hidden under the
# cup, bring it to the register) and e297027 "Come in Costume, Leave With a
# Croissant at Maman" (a voucher for a complimentary croissant).
#
# The mechanics alone are NOT junk — real events advertise the same freebies:
# "first 15 people in a Knicks jersey get a SHOT" (a watch party), "everyone in
# costume gets a free shot" (Devil's Disco, a live party), "first 50 people get
# a free signature drink" (a DJ morning party), "the first 25 people to register
# receive free admission" (a singles walk). Three gates, all required:
#   1. a giveaway MECHANIC in the body (first-N-guests-receive, a hidden
#      sticker, bring-it-to-the-register, a voucher for a free item, in costume
#      receive);
#   2. the prize is a complimentary/free café ITEM (cookie, croissant, latte,
#      beverage, sample …) — drops the free-admission and merch shapes;
#   3. no programming word anywhere (join us, DJ, music, party, workshop,
#      tasting, game, celebrate, contest, prizes …). Any of them means there is
#      something to attend besides the freebie, and the row survives.
# A "gift with (your) purchase" title or body is the retail form of the same
# offer (e18173 "Gift with Purchase at TUMI") and shares gate 3.
#
# Measured over all 267,846 events: 4 hits, the 3 maman rows plus e18173, all
# hand-suppressed. Without gate 2 the mechanic also hits Devil's Disco and a
# live customization pop-up — the reason gate 2 exists. Product collaborations
# with no giveaway ("<brand> x <café> latte") are not covered; the maman one
# falls to its first-50-guests mechanic.
_INSTORE_GIVEAWAY_MECHANIC_RE = re.compile(
    r'\bfirst\s+\d+\s+(?:guests|customers|visitors|shoppers|people|patrons)\b'
    r'[^.]{0,40}\b(?:receive|get|gets|will\s+receive)\b'
    r'|\b(?:sticker|stamp|token)s?\b[^.]{0,40}\bhidden\b'
    r'|\bbring\s+(?:it|this|them)\s+to\s+the\s+(?:register|counter|cashier)\b'
    r'|\bvoucher\s+for\s+a\s+(?:free|complimentary)\b'
    r'|\bin\s+costume\s+(?:receive|get|gets)\b', re.IGNORECASE)
_INSTORE_GIVEAWAY_ITEM_RE = re.compile(
    r'\b(?:complimentary|free)\s+(?:[\w\'-]+\s+){0,2}?'
    r'(?:cookie|croissant|pastry|pastries|pain\s+au\s+chocolat|coffee|latte|'
    r'drink|beverage|treat|scoop|cone|donut|doughnut|bagel|muffin|sample|'
    r'pup\s+cup|slice|tea|matcha)s?\b', re.IGNORECASE)
_GIFT_WITH_PURCHASE_RE = re.compile(
    r'\bgift\s+with\s+(?:your\s+|any\s+|every\s+)?purchase\b', re.IGNORECASE)
_INSTORE_PROMO_VETO_RE = re.compile(
    r'\b(?:join\s+us|live\s+music|dj|djs|party|workshop|class|classes|tasting|'
    r'performance|concert|game|watch|screening|contest|competition|prizes?|'
    r'raffle|mingle|singles|celebrat\w*|hang\s+out|tour|talk|reading|signing|'
    r'meet\s+(?:and|&)\s+greet|music|dance|dancing|crafts?|activit(?:y|ies)|'
    r'trivia|bingo|karaoke|parade|festival|market|fair|show|lecture|panel)\b',
    re.IGNORECASE)

# Retail PERSONALIZATION services (BL60, 2026-10-23): a shop's monogramming /
# hand-painting / personalization station published as a dated row — e299938
# "Tartan Tales: Hand-Painted Keepsakes" (personalize your Jo Malone gift),
# e299943 "The Personalization Station", e172233 "Soccer Ball Monogramming",
# e140438 "Complimentary Classic Monogramming at Tumi". A service counter, not
# an occasion. Teaching words veto ("Intro to Embroidery: Tote Bags" creates
# monogrammed designs in a beginner class), as do party/DJ/grand-opening
# programming (the West Elm grand opening with chainstitch monogramming and a
# DJ). Measured over all 267,846 events: 4 hits, all 4 hand-suppressed.
_RETAIL_PERSONALIZATION_RE = re.compile(
    r'\b(?:personali[sz]ation\s+station|monogramming|'
    r'hand-painted\s+(?:finishing\s+touch|keepsakes?)|engraving\s+station)\b',
    re.IGNORECASE)
_RETAIL_PERSONALIZATION_VETO_RE = re.compile(
    r'\b(?:learn|class|classes|workshop|course|beginners?|stitch\w*|dj|music|'
    r'celebrat\w*|party|grand\s+opening|demo|make\s+your\s+own|diy)\b',
    re.IGNORECASE)

# Venue reopening announcements: a "<venue> Reopening" status notice ("Museum
# Reopening" — "reopens in Autumn 2026 following summer restoration") rather than
# an attendable event. Two gates plus a veto: name ENDS in "reopening", the
# description carries reopening-status framing, and event words in the name
# ("Grand Reopening Party") veto the drop.
_REOPENING_NAME_RE = re.compile(r'\bre[\s-]?open(?:ing|s)?\s*$', re.IGNORECASE)
_REOPENING_NAME_VETO_RE = re.compile(
    r'\b(?:party|celebration|gala|bash|reception|concert|festival|night|tour|'
    r'preview)\b', re.IGNORECASE)
_REOPENING_DESC_RE = re.compile(
    r'\breopen(?:s|ing|ed)?\b.{0,80}\b(?:autumn|spring|summer|fall|winter|\d{4}|'
    r'following|after|restoration|renovation|renovated|refurbish|closed)\b|'
    r'welcomed?\s+back', re.IGNORECASE)


# Standing menu / food-and-drink specials leaked from a bar or restaurant's
# calendar ("Lunch Specials" — "Daily lunch specials are available Monday
# through Friday"). Not an occasion: it describes what the kitchen offers
# whenever it is open. Sibling of the "<drink> Month/Week" promo rule above,
# which only covers the named-period marketing form.
#
# Precision comes from the name being FULLY anchored: the whole title must be
# "<meal-or-drink> <specials|menu|deals>" and nothing else, so any real event
# built on the same words survives untouched ("Lunch Specials Tasting Party",
# "Prix Fixe Dinner with the Chef", "Happy Hour Trivia"). The description must
# additionally frame it as an ongoing/recurring offer rather than a one-night
# occasion.
_MENU_SPECIAL_NAME_RE = re.compile(
    r'^\s*(?:new\s+|our\s+|daily\s+|weekly\s+|weekday\s+|weekend\s+)?'
    r'(?:lunch|brunch|dinner|breakfast|drink|food|bar|late[\s-]night|'
    r'bottomless|prix[\s-]?fixe|happy[\s-]?hour)\s+'
    r'(?:special(?:s)?|menu|deal(?:s)?|offering(?:s)?)\s*$',
    re.IGNORECASE)
_MENU_SPECIAL_DESC_RE = re.compile(
    r'\b(?:daily|weekly|weekday|every\s+day|all\s+week|seven\s+days)\b'
    r'[^.!?]{0,50}\b(?:special(?:s)?|menu|deal(?:s)?|offer(?:ed|ing|ings)?|'
    r'available|served)\b|'
    r'\b(?:special(?:s)?|menu|deal(?:s)?)\b[^.!?]{0,80}\b(?:monday|tuesday|'
    r'wednesday|thursday|friday|saturday|sunday|weekdays?|daily|every\s+day|'
    r'all\s+week)\b',
    re.IGNORECASE)
# Any of these in the description means a real, dated occasion is attached and
# the row is more than a standing menu.
_MENU_SPECIAL_VETO_RE = re.compile(
    r'\b(?:live\s+music|\bdj\b|band|concert|performance|trivia|bingo|karaoke|'
    r'comedy|tasting|class|workshop|party|festival|screening|rsvp|ticket)\b',
    re.IGNORECASE)


# Shapes that reached the map and only got caught downstream, by the event-type
# classifier labelling them UNKNOWN. Same two-signal conservatism as the block
# above: each needs a corroborating description, so a miss just falls through to
# find_review_candidates.py. Every candidate here was measured over the whole
# events table before shipping — most of the batch failed that bar and is
# recorded as rejected below.

# (1) Library room-booking placeholders. Public LibCal/EventKeeper calendars
# expose patron room reservations alongside real programming
# ("Patron Reservation - Furbacher.", e210295). Always nameless-of-content, so
# a blank description is required — a described "Room Reservation Workshop"
# survives.
_ROOM_RESERVATION_NAME_RE = re.compile(
    r'^\s*(?:patron|room|study\s+room|meeting\s+room|space|equipment)\s+reservation\b',
    re.IGNORECASE)

# Opening-hours notices. Library and museum calendars publish their own hours as
# calendar rows — "Library open 9 AM - 5 PM", body "Library will be open 9 AM to
# 5 PM for Columbus Day". Nothing is happening; the building is merely unlocked.
#
# This is the mirror image of the existing CLOSURE family (which is already
# filtered): a holiday that changes the hours gets published either way round,
# and only the "closed" half was covered.
#
# "open" is a very live word, so a CLOCK TIME is the load-bearing gate — not the
# word "open" and not a trailing preposition. A precision audit over all 185,367
# events proved how narrow this has to be: an earlier draft that accepted
# `open … (until|from|for)` swept up "Open for Bowling!" (a real Brooklyn Bowl
# session, 6 rows), "Open for cocktails" (Zinc Bar), "Open for Ops", and even
# "Open Forum" — where `for` matched the first three letters of "Forum".
#
# So: the name must state open/closed AND carry an explicit clock time, and must
# contain no attendable-event word. "Open for Bowling!" has no clock time and is
# spared; "Library open 9 AM - 5 PM" is caught.
#
# Note the CLOSED half of this shape is already handled by the closure family
# above; this exists for the "open" half, which was the uncovered mirror image.
_HOURS_NOTICE_NAME_RE = re.compile(
    r'^\s*(?:the\s+)?'
    r'(?:library|museum|gallery|building|office|branch|center|centre|store|shop|'
    r'garden|park|pool|rink|cafe|kitchen|desk|lobby|front\s+desk)?\s*'
    r'(?:will\s+be\s+|is\s+|are\s+)?'
    r'(?:open|closed|closing|opening\s+hours|hours)\b'
    r'[^A-Za-z0-9]{0,4}'
    r'\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)\b'   # an explicit clock time
    r'.{0,60}$',
    re.IGNORECASE)
# Anything implying a gathering vetoes the drop, even with a clock time present.
_HOURS_NOTICE_VETO_RE = re.compile(
    r'\b(?:mic|house|studios?|reception|rehearsal|swim|play|gym|skate|practice|'
    r'run|call|casting|audition|tour|class|workshop|reading|concert|show|party|'
    r'market|fair|meeting|talk|screening|social|bowling|cocktails?|forum|ops)\b',
    re.IGNORECASE)


def _is_hours_notice(name, description=None):
    """True for a bare opening/closing-hours announcement, not an event."""
    if not name:
        return False
    if _HOURS_NOTICE_VETO_RE.search(name):
        return False
    return bool(_HOURS_NOTICE_NAME_RE.match(name.strip()))


# (1b) Delayed / late opening notices ("Delayed Opening - Staff Development",
# body "Due to staff development, the library will be opening at 1:00pm" —
# e225218 w3530 BCCLS, hand-suppressed at classification on 2026-08-20). The
# building opens late; nothing is programmed. This is the third face of the same
# operational-calendar shape the closure and hours families already cover, and
# neither of them reaches it: the hours rule's load-bearing gate is a clock time
# in the NAME, and these carry the time in the body if anywhere.
#
# Two gates, per this block's convention: the delay phrase in the name, plus
# either a body that adds nothing or one that states the later opening. The
# hours-notice attendable veto is reused, which is what keeps a gallery's "Late
# Opening Reception" or a "Late Opening Party" out of reach.
#
# Verified over all 193,874 events: 6 name matches, all 6 operational notices
# (4 NYPL system-wide, 1 museum, plus e225218), 0 live, 0 false positives.
_DELAYED_OPENING_NAME_RE = re.compile(
    r'\b(?:delayed|late)\s+opening\b|\bopening\s+(?:late|delayed)\b'
    r'|\bdelayed\s+open\b', re.IGNORECASE)
_DELAYED_OPENING_DESC_RE = re.compile(
    r'\bdelayed\s+opening\b'
    r'|\b(?:will\s+(?:be\s+)?open(?:ing)?|opens?)\b[^.]{0,40}'
    r'\b(?:at\s+\d{1,2}|later|delayed|noon)\b',
    re.IGNORECASE)


def _is_delayed_opening_notice(name, description=None):
    """True for a "<facility> is opening late today" notice, not an event."""
    if not name:
        return False
    if not _DELAYED_OPENING_NAME_RE.search(name):
        return False
    if _HOURS_NOTICE_VETO_RE.search(name):
        return False
    description = description or ''
    return bool(_description_adds_nothing(name, description)
                or _DELAYED_OPENING_DESC_RE.search(description))

# (2) "On this Day:" historical archival posts. Park conservancies publish these
# alongside real programming — they narrate a past anniversary ("On October 12,
# 1935, Fort Tryon Park was officially dedicated…") and no gathering is being
# held. All 5 in the DB come from w82 Fort Tryon Park Conservancy; two reached
# the map and were hand-suppressed at classification on 2026-08-05.
#
# Two gates, per this block's convention. The historical gate is what makes the
# rule about archival posts rather than about the phrase: a future event simply
# *titled* "On This Day" carries no past year and no commemoration language.
# The veto is the second safety net, so a conservancy that ever turns one of
# these into an actual guided anniversary walk keeps it.
# Verified over all 180,262 events (.scratch/on_this_day_verify.py): 5 name
# matches, 5 suppressed, 0 false positives, 0 spared.
_ARCHIVAL_ON_THIS_DAY_NAME_RE = re.compile(
    r'^\s*on\s+this\s+day\b\s*[:—–-]', re.IGNORECASE)
# Year range starts at 1500: colonial-era anniversaries are exactly what these
# posts narrate, and e218929 ("On this Day: Margaret Corbin's Birthday", born
# **1751**) slipped through the original 18xx/19xx/20xx range and had to be
# caught downstream by the event-type classifier on 2026-08-14. Re-verified
# over all 188,480 events after widening: still only the 7 genuine archival
# posts match the name gate, 0 false positives.
_ARCHIVAL_HISTORICAL_DESC_RE = re.compile(
    r'\b(?:1[5-9]\d{2}|20[0-2]\d)\b|\b(?:anniversar|commemorat)\w*',
    re.IGNORECASE)
_ARCHIVAL_GATHERING_VETO_RE = re.compile(
    r'\b(?:join\s+us|rsvp|register|registration|tickets?|admission|'
    r'workshop|class|guided|meet\s+(?:us|at)|performance|screening|'
    r'doors\s+open|refreshments)\b', re.IGNORECASE)

# Recordings of past library programs. BPL republishes a finished program as
# "Virtual - <title>" whose body opens "Watch a video of this prior event:"; the
# row is a video link, not something on the calendar. Verified 2026-11-11 over
# all events: 4 description matches (221173, 229367, 234849, 319251), all
# "Virtual - " BPL recordings, 0 false positives; 25 other "Virtual - " rows
# (live online programs) do not carry the phrase.
_PAST_RECORDING_NAME_RE = re.compile(r'^\s*virtual\s*[-\u2013\u2014:]\s*\S', re.IGNORECASE)
_PAST_RECORDING_DESC_RE = re.compile(
    r'\b(?:watch|view)\s+(?:a|the)\s+(?:video|recording)\s+of\s+(?:this|the|a)\s+'
    r'(?:prior|past|previous)\s+event\b', re.IGNORECASE)

# (3) Academic / registrar calendar milestones. University and community-college
# feeds publish their whole academic calendar as "events": add/drop deadlines,
# tuition-refund cutoffs, pass/fail request windows, term start dates, final-exam
# periods. Nobody attends a deadline. Seven LIU rows had to be hand-suppressed at
# classification on 2026-08-06 and e214913 on 2026-08-09; NYU and Bronx CC emit
# the same shape continuously.
#
# NAME-ONLY on purpose (unlike the two-signal rules above): these rows are
# usually description-less, and where a description exists it just restates the
# deadline ("The deadline for students to drop or add courses"), so it carries
# no independent signal. The precision instead comes from the phrases themselves
# being registrar jargon plus an attendable-occasion veto over the NAME.
#
# The veto is what keeps this off real programming, and it is not decoration:
#  - "Classes Resume, Town Hall (Dance and Music Recitals)" (e78067) is a real
#    recital and is spared by `recitals?` — note the plural, the singular form
#    missed it;
#  - the singular "final exam" was DROPPED from the exam arm because it eats
#    "Final Exam Horror Trivia, No. 39" (e154254, a real NYChorror trivia
#    night). Only the plural "final examinations"/"final exams" and the explicit
#    "final exam period/schedule/week" forms are matched.
#  - `registration begins/opens` was likewise DROPPED: it hits real library
#    sign-up programming ("2026 Summer Reading Program Registration Begins",
#    "Adult Summer Reading Registration Begins!") and half of its matches were
#    already covered by the start-anchored registration rule above.
#  - "<term/session> begins/ends" was DROPPED: it hits "Bronx Bops Weekday
#    Session Start" (e39357), a real children's music program's first day.
#
# Measured over all 183,900 events (.scratch/jf_final2.py): 71 matches, ALL of
# them registrar/school-calendar markers (NYU 33, Bronx CC 25, LIU 9,
# Mind-Builders 2, Ballet Tech 1, plus NYC Events' "Primary Election - Last Day
# to Register to Vote"), and exactly ONE currently-live row — 117776 "Last Day
# of Summer 2026 5W1 Instruction / Final Exams" — which is itself junk. Zero
# false positives. Of the 408 live events from academic-named websites, this is
# the only one that fires, so real university lectures/concerts are untouched.
_ACADEMIC_MILESTONE_NAME_RE = re.compile(
    r'\bclasses\s+(?:begin|begins|start|starts|end|ends|resume|resumes)\b'
    r'|\bno\s+classes\b'
    r'|\blast\s+class(?:es)?(?:\s+meeting)?\b(?=\s*[/,:&-]|\s*$)'
    r'|\bfinal\s+exam(?:ination)?s\b'
    r'|\bfinal\s+exam(?:ination)?\s+(?:period|schedule|week)\b'
    r'|\b(?:last|final)\s+day\s+(?:to|for)\s+[\w/\s]{0,30}?'
    r'(?:add|drop|withdraw|withdrawal|enroll|register|registration|refund|'
    r'pass\s*/?\s*fail|audit)\b'
    r'|\b(?:drop\s*/\s*add|add\s*/\s*drop)\b'
    r'|\bpass\s*/?\s*fail\s+(?:grade\s+)?option\b'
    r'|^\s*week(?:end|day)\s+session\s+[a-z0-9]\s*:',
    re.IGNORECASE)
_ACADEMIC_ATTENDABLE_VETO_RE = re.compile(
    r'\b(?:recitals?|ceremon(?:y|ies)|commencement|graduation|convocation|'
    r'part(?:y|ies)|receptions?|concerts?|festivals?|celebrations?|'
    r'open\s+house|orientation|fairs?|showcases?|performances?|screenings?|'
    r'exhibit(?:ion)?s?|tours?|talks?|lectures?|panels?|workshops?|'
    r'trivia|quiz|comedy|games?|socials?|mixers?|brunch|dinners?|breakfast|bbq|'
    r'town\s+hall|study\s+(?:break|jam|session)|meet\s*(?:&|and)\s*greet|'
    r'rall(?:y|ies)|march|fundraiser|auction|clinic|camp)\b',
    re.IGNORECASE)

# Take-home / grab-and-go kit distributions. Libraries publish "Grab & Go:
# <craft>" / "Adult Take-Home Craft" rows where patrons pick up a kit at the
# desk and do the activity at home — nobody attends anything, so they are not
# map events. Three reached `events` from w3530 (BCCLS) on 2026-08-14 and were
# only caught downstream by the event-type classifier labelling them Other
# (219397, 219412, 219497).
#
# Three gates: the pickup idiom in the NAME, a kit/craft word in name or
# description, and pickup corroboration in the DESCRIPTION. The veto spares
# in-person programming that merely sends attendees home with the result:
# "Indoor Spring: Learn Grow and Take Home Plants" is a real 4-session class
# and is spared by `session`/`join us`.
#
# Verified over all 188,480 events: 105 fires, every one a genuine kit
# distribution (13 live, all kits — including the three above); 0 false
# positives. Known safe misses: kit rows whose description omits any pickup
# word ("Grab & Go: Blackout Poetry Kits" — body is just the activity blurb).
#
# 2026-08-17 WIDENING (e221467 "Take-n-Make!", w3 Roosevelt Island Library,
# raised by the 2026-08-16 classification pass). The arm missed it twice over:
#
#   (a) The NAME idiom list was too literal. `grab\s*(?:&|and|n)\s*go` cannot
#       match a HYPHENATED separator, so "Grab-and-Go Craft", "Grab 'n Go" and
#       "Kids Create Grab-and-Go" all fell through; and the whole "Take & Make"
#       / "Take n Make" / "Take & Create" family — the same libraries' other
#       house style for the identical thing — had no pattern at all. Both
#       separators are now `[-–\s]*` and the take-<verb> family is spelled out.
#
#   (b) The `join us` veto is now SOFT. e221467's body is "Join us at the
#       Roosevelt Island Library World Cup Celebration to pick up some fun craft
#       materials to take home while supplies last!" — a kit pickup that happens
#       to open with the branch's stock invitation. `join us` alone is far too
#       weak to prove somebody attends something, so it only vetoes when the
#       body carries no UNAMBIGUOUS distribution phrase ("while supplies last",
#       "first come first served", "pick up a …", "available for pickup"). The
#       hard veto (workshop/class/session/instructor/…) is untouched and still
#       spares "Indoor Spring: Learn Grow and Take Home Plants", the real
#       4-session class this arm was originally tuned around.
#
# Re-measured over all 191,070 events plus 134,254 crawl_events from the last 21
# days: the widening fires on 14 NET-NEW events (1 live, e210845 "August Take &
# Make - Paint by Number", a correct kill) and 4 net-new crawl_events. Every one
# is a library kit pickup. ZERO false positives, ZERO reviewed-and-kept rows.
#
# 2026-09-15 WIDENING (raised by the same day's classification pass, which had
# to suppress three by hand: e255947 "Take & Make: Snail Paper Holder", e256046
# "Grab and Create - Take Home Craft: Bottle Top Castanets", e256047 "Kids Mini
# Animal Building Blocks Grab & Go"). All three carried an unmistakable NAME
# idiom and were lost to the AND between the two corroboration gates:
#
#   - e256046 cleared the signal gate on its own name ("… Take Home Craft: …")
#     but its two-line body ("Grab & Create bottle top castanets. For children
#     of all ages.") carries no pickup word, so the DESC gate failed.
#   - e256047 cleared the DESC gate ("Projects are available for pick up
#     starting at 10AM") but said "Projects"/"building blocks" rather than
#     kit/craft, so the SIGNAL gate failed.
#   - e255947 failed BOTH as written, yet its body says "Available first come,
#     first serve" — a phrase already on `_TAKE_HOME_KIT_PICKUP_RE`, the
#     project's own list of unambiguous distribution language, which the DESC
#     gate simply did not consult.
#
# Three changes, all narrow:
#   1. The two corroboration gates become an OR, not an AND. A body is still
#      REQUIRED (`desc_mode='present'`): a bare idiomatic name with no text at
#      all stays out, as it always has.
#   2. The SIGNAL list gains `projects?|supplies|materials` — the same object
#      under the libraries' other house words.
#   3. The DESC gate accepts `_TAKE_HOME_KIT_PICKUP_RE` as well, so "first come,
#      first serve" / "while supplies last" corroborate here too.
#
# With the gates OR'd, the loose `take[\s-]?home` idiom starts leaking: it also
# matches a VERB PHRASE inside a longer real title. So it is now QUALIFIED —
# "take home" must sit next to a kit/craft noun, which is how the product idiom
# is always spelled ("Take Home Craft", "STEAM Take Home Kit", "… supplies to
# take home"). The grab-and-go / take-&-make families need no qualifier; they
# are never anything but this. That qualification is what spares e222900 /
# e251249 "Build a happy little robot that draws (and take home)" (a real
# paint-and-sip-style build class, LIVE) and e182315 "Gratis Grove Presents - a
# Free Community Swap Where You Can Donate, Browse, and Take Home Clothing …" —
# both of which the unqualified idiom killed. One veto is added for the same
# reason: `drop in FOR` is an attendance invitation ("Drop in for a fun craft
# with us here at Jamaica Bay", e195171), whereas "drop in AND pick up"
# (e155311) is pickup language and must stay filtered.
#
# Measured over all 223,966 events: 141 → 211 fires, **70 net-new, 0 lost**.
# Every net-new row is a library kit/giveaway pickup (10 live, 7 already
# hand-suppressed, 53 archived); the single judgement call is e187773 "STEAM
# Take Home Kit: A Message To The Future", whose NYPL boilerplate body describes
# the topic rather than the pickup. Over 134,849 crawl_events from the last 21
# days: 39 net-new rows / 19 distinct names, all the same shape. CONTROL: 40
# live in-person craft classes (name LIKE '%craft%', mapped venue, real
# start_time, real body — "Crafts for Grown-Ups: Pumpkin Signs", "Teen Drop-In
# Craft: Safety Pin Bracelets", "Crafting with Maria", "Crafternoon", …) →
# **0 fires**, same as before the change.
_TAKE_HOME_KIT_NOUN = (
    r'(?:kits?|crafts?|craft[\s-]?bags?|activit(?:y|ies)|projects?|art|bags?|'
    r'packets?|supplies|materials|makes?|creations?|stem|steam|diy)')
# BL113(h) 2026-12-04: Brooklyn Public Library (w4) spells its spring seed-kit
# giveaway "Grab & GROW" ("Grab & GROW: Wildflower Kits", "Grab & GrOw Kits:
# Grow Your Own Plants at Home"), and BPL/BCCLS craft kits also run as "Grab
# & Create - Take Home Craft: …". So the grab-& family takes `grow|create` as
# well as `go` — in THIS name gate only, never in `_TAKE_HOME_KIT_IDIOM_RE`
# below, so a grow/create row still needs a kit word or pickup language in the
# body. Measured 2026-12-04 over all events and every crawl_event: see
# .scratch/backlog-1204/e2-processor/RESULT.md.
_TAKE_HOME_KIT_NAME_RE = re.compile(
    r'\b(?:'
    r'grab\s*[-–\s]*(?:&(?:amp;)?|and|\'?n\'?|’n’)\s*[-–\s]*(?:go|grow|create)'
    r'|take\s*[-–\s]*(?:&(?:amp;)?|and|\'?n\'?|’n’)\s*[-–\s]*'
    r'(?:make|create|craft|bake|go)'
    r'|take[\s-]?home\s+' + _TAKE_HOME_KIT_NOUN +
    r'|' + _TAKE_HOME_KIT_NOUN + r'\s+to\s+take[\s-]?home'
    r')\b', re.IGNORECASE)
# 2026-11-27 WIDENING (run1127 hide pass): the two UNQUALIFIED name families —
# grab-&-go and take-&-make/create/craft/bake/go — are never anything but a kit
# pickup, so they no longer also need the signal-or-pickup corroboration in the
# body (a body is still required, and both vetoes still apply). NENPL's
# LibraryCalendar cards ("Suncatcher Wind Chime - Take and Make", body only
# "Teens in Grades 6-12. NENPL cardholders only.") and Queens/Lindenhurst rows
# ("Grab & Go No Sew Yarn Ghosts", "Take & Make: Snowman Bottlecap Picture")
# carried no kit/pickup word and reached the map. Measured over all events
# (final form, with the attendance veto below): 45 net-new fires, 0 lost; every
# net-new row is a kit, puzzle-sheet or giveaway pickup (12 live, all hidden by
# the run1127 hide pass; one, e327626 "Harvest Brunch Pumpkin Cake … Take and
# Make", had been reviewed and KEPT by mistake). Crawl_events (21 days): 16
# net-new, same shape. "Fun Fridays: Grab & Go Craft session …" stays spared by the
# hard `session` veto; an uncorroborated idiom row also needs a non-placeholder
# body that invites nobody to come (`_TAKE_HOME_KIT_ATTEND_RE`), so "Grab & Go:
# Polar Bear Day" ("… with us at the branch") still falls through.
_TAKE_HOME_KIT_IDIOM_RE = re.compile(
    r'\b(?:'
    r'grab\s*[-–\s]*(?:&(?:amp;)?|and|\'?n\'?|’n’)\s*[-–\s]*go'
    r'|take\s*[-–\s]*(?:&(?:amp;)?|and|\'?n\'?|’n’)\s*[-–\s]*'
    r'(?:make|create|craft|bake|go)'
    r')\b', re.IGNORECASE)
# An uncorroborated idiom row is spared when its body invites people to come
# ("Grab & Go: Polar Bear Day" — "Celebrate … with us at the branch").
_TAKE_HOME_KIT_ATTEND_RE = re.compile(
    r'\bwith\s+us\b|\bjoin\s+(?:us|the)\b|\bcome\s+(?:to|celebrate|and|join)\b',
    re.IGNORECASE)
_TAKE_HOME_KIT_SIGNAL_RE = re.compile(
    r'\b(?:kits?|crafts?|projects?|supplies|materials)\b', re.IGNORECASE)
_TAKE_HOME_KIT_DESC_RE = re.compile(
    r'\b(?:kits?|pick\s*-?\s*up|supplies\s+last|take\s+home)\b', re.IGNORECASE)
# HARD veto: words that assert an actual gathering. Never overridden.
_TAKE_HOME_KIT_VETO_RE = re.compile(
    r'\b(?:workshop|class|session|together|in[\s-]?person|'
    r'demonstration|instructor|learn\s+how|drop\s*-?\s*in\s+for)\b', re.IGNORECASE)
# SOFT veto: boilerplate invitation language that says nothing about attending.
_TAKE_HOME_KIT_SOFT_VETO_RE = re.compile(r'\bjoin\s+us\b', re.IGNORECASE)
# Distribution phrases that are unambiguous enough to override the SOFT veto.
_TAKE_HOME_KIT_PICKUP_RE = re.compile(
    r'\bwhile\s+(?:the\s+)?supplies\s+last\b|\bwhile\s+they\s+last\b|'
    r'\bfirst\s+come,?\s+first\s+serve[d]?\b|'
    r'\bpick\s*-?\s*up\s+(?:a|an|one|some|your|free|,)|'
    r'\bpick\s+up\b[^.!?]{0,60}\bto\s+take\s+home\b|'
    r'\bavailable\s+(?:for\s+)?pick\s*-?\s*up\b',
    re.IGNORECASE)

# BL103 (2026-11-24): a kit titled only by its NAME ("January Alphabits Kit
# (3 - 5 years)", Oceanside Library w5247, events 315432 / 315478) carries none
# of the pickup idioms above, so the NAME gate never opened although the body
# is pure distribution: "Pick up your January Alphabits kit at the Youth
# Services Desk this week." The second NAME arm is a title whose LAST word
# (before an age/grade parenthetical) is "Kit", corroborated by a body that
# tells the reader to collect THAT kit at a desk or counter, or says the kits
# are available for pickup. The hard veto still applies, so "Robotics Kit
# Workshop" or a kit class that meets is never filtered by this arm.
_KIT_TITLE_RE = re.compile(
    r'\bkits?\s*(?:\([^)]*\)\s*)*[!.]*\s*$', re.IGNORECASE)
_KIT_DESK_PICKUP_RE = re.compile(
    r'\bpick\s*-?\s*up\s+(?:your|a|the|one|their)\b[^.!?]{0,60}\bkits?\b'
    r'[^.!?]{0,40}\b(?:desk|counter|circulation|front\s+desk|information)\b|'
    r'\bkits?\s+(?:are|is|will\s+be)\s+available\s+(?:for\s+)?pick\s*-?\s*up\b',
    re.IGNORECASE)

# Program-deadline notices: "<program> Ends!" rows whose body is a submit-your-
# logs reminder ("Please SUBMIT all Summer Reading logs by AUGUST 17!"), not a
# wrap-up gathering. e219452 (w3530) reached the map this way on 2026-08-14.
#
# The NAME gate requires a program noun before "Ends" — a bare `ends$` matched
# the film "It Ends" seven times over the events table, so the noun is
# load-bearing, not decoration. The description gate requires deadline
# language, and the veto spares an actual end-of-program party ("celebrate",
# "prizes awarded"). Verified over all 188,480 events: 3 name matches, 1 fire
# (219452 itself); the other two are description-less echoes already handled
# manually.
#
# Widened 2026-08-20 for the PLURAL/bare form ("Summer Reading Programs End",
# e225219 w3530, description-less): the noun may be plural and the verb may
# therefore lose its "s", and the trailing "!" was never required anyway. The
# program noun stays mandatory for the same reason as before — it is the only
# thing standing between this rule and the film "It Ends". Re-verified over all
# 193,874 events: 4 name matches (up from 3), all four are summer-reading
# wrap-up markers, none live.
_PROGRAM_DEADLINE_NAME_RE = re.compile(
    r'\b(?:reading|programs?|challenges?|registrations?)\s+ends?!?\s*$',
    re.IGNORECASE)
_PROGRAM_DEADLINE_DESC_RE = re.compile(
    r'\b(?:submit|deadline|last\s+day\s+to|logs?\s+by)\b', re.IGNORECASE)
_PROGRAM_DEADLINE_VETO_RE = re.compile(
    r'\b(?:party|celebration|celebrate|join\s+us|performance|concert|ceremony|'
    r'prizes?\s+awarded)\b', re.IGNORECASE)

# (4) Facility-closure notices. Parks, golf courses, schools and community-board
# calendars publish "<facility> Closed" as a dated row ("Hendricks Field Golf
# Course Closed", "Francis A Byrne Golf Course Closed", w Essex County Parks).
# The `_NON_EVENT_NAME_RE` closure family above only covers a fixed list of venue
# nouns ("museum|library|park|…  clos(ed|es|ure)") and the punctuated
# "Closed: …" / "Closed for …" forms, so a facility it has never heard of keeps
# coming back: the extractor re-creates the row every run and a human re-
# suppresses it. This is a CHURN cost, not a correctness bug — none of these are
# on the map.
#
# Two gates, per this block's convention: the word anywhere in the name, plus a
# corroborating description. A blank description counts as corroboration
# (`_description_adds_nothing`) because "No description available." is the common
# shape here — these rows say nothing beyond the closure itself.
#
# The description gate is what makes it safe, and it is keyed on `closed|closure`
# only — never `closing`/`closes`. That is what spares the real events that
# merely contain the word: 8452 "Closed Curtain" (the Jafar Panahi film), 42435
# "Saidah Gets Closure", 50432 "Poetic Closure" (a poetry workshop), and the
# early-closing HOURS notices whose bodies say the venue "will close early".
#
# `closed(?!\s*caption)` is REQUIRED, not decoration: BCCLS runs a real "Closed
# Captioning Film Club", which a bare `closed` matched — the same false positive
# was hit and fixed on 2026-08-05 in the w3530 admin-marker regex.
#
# The name veto covers the two families that are about something OTHER than the
# facility being shut: an early-closing hours change ("Early Closure: 2 PM
# Saturday, January 31" — the venue is open, just for fewer hours) and a real
# event whose SIGN-UP has closed ("Drag Story Hour … (Registration Closed)").
# Both would otherwise fire on a blank description. A third family is a street
# BLOCK closed for a block party ("Halloween Block Closed", "Halloween Block
# Closure for Trick or Treating", w5069 2026-10-26, whose body says the street
# "is closed to traffic for the event"). Measured 2026-10-26 over all 272,583
# events: every name with `block clos(ed|ure|ing)` is a w5069 block party.
#
# Known accepted misses (fail-safe, not bugs): "Closed For Private Event"
# (38318, 60244) whose bodies say "unavailable"/"not open"; "Mid-Winter Recess
# (Bms Closed, Open for Makeups)". Missing junk is the right failure direction.
#
# The ANCHORED `Closing: <thing>` alternative is the LibCal/library punctuation
# form of the same notice ("Closing: Labor Day Weekend 2026", w2014 New York
# Society Library, e231355 hand-suppressed 2026-08-24). It is anchored to the
# start of the name and requires the colon/dash immediately after the word,
# because an unanchored or bare-word `closing` is a trap: 33 of the 37 events
# whose name starts with "Closing" are real occasions — "Closing Reception",
# "Closing Party for IDENTITIES", "Closing Night With Juilliard Music",
# "Closing the Gap: Investor Breakfast" — and mid-name "Closing:" adds
# "Summer Reading Closing: Myron the Magnificent", "Gallery Closing: …",
# "Early Closing: 2PM". Measured 2026-08-24 over all 199,916 events: the
# anchored form matches 4, all four of them w2014 holiday closures (28631
# Presidents Day, 75335 Easter, 132286 Memorial Day, 231355 Labor Day), 0 false
# positives. The `closed|closure` description gate below still applies and is
# what would spare a hypothetical "Closing: Party for <show>".
_CLOSURE_NOTICE_NAME_RE = re.compile(
    r'\b(?:closed(?!\s*caption)|closure)\b'
    r'|^\s*closing\s*[:\u2013\u2014-]\s*\S', re.IGNORECASE)
_CLOSURE_NOTICE_NAME_VETO_RE = re.compile(
    r'\bearly\s+clos(?:ure|ing|ed|es)\b|\bclos(?:ing|ed|es)\s+early\b'
    r'|\bblock\s+clos(?:ed|ure|ing)\b'
    r'|\b(?:registration|application|applications|submission|submissions|'
    r'entries|entry|rsvps?|ticket|tickets|voting|nominations?)\s+'
    r'clos(?:ed|es|ure|ing)\b',
    re.IGNORECASE)
_CLOSURE_NOTICE_DESC_RE = re.compile(r'\b(?:closed|closure)\b', re.IGNORECASE)


def _is_closure_notice(name, description=None):
    """True for a "<facility> Closed" notice, not an event."""
    if not name:
        return False
    if not _CLOSURE_NOTICE_NAME_RE.search(name):
        return False
    if _CLOSURE_NOTICE_NAME_VETO_RE.search(name):
        return False
    description = description or ''
    return bool(_description_adds_nothing(name, description)
                or _CLOSURE_NOTICE_DESC_RE.search(description))


# Sibling shapes prototyped here and DELIBERATELY REJECTED — they cannot be made
# precise enough for this function, so they live in
# scripts/find_review_candidates.py (human review) instead.
# Measured over all 179,767 events (180,262 for the observance rule):
#
#   awareness-observance titles ("National … Day/Week", "World … Day") — filed
#     as the sibling of (2) above, and it is the opposite verdict. 75 matches
#     and the large majority are REAL programming: World Tai Chi Day at Bryant
#     Park (free instruction + demonstrations), National Trails Day (a hike),
#     World Fish Migration Day (seining the Harlem River), National Scrabble
#     Day, World Circus Day, International Women's Day. Scoping it to the
#     Parks/conservancy source that raised it does NOT rescue it — Fort Tryon's
#     own "National Wildflower Week" and "World Migratory Bird Day" are guided
#     tours and bird walks. The two genuine junk rows (190775, 190776) differ
#     only in the DESCRIPTION: they invite you to visit the park on your own
#     ("the perfect place to celebrate", "take a moment to recharge") with no
#     gathering. That distinction is far too fuzzy for this function.
#
#   ticket giveaways ("… Free Tickets Giveaway") — 6 hits, but e191251 "Free
#     Shakespeare in the Park Ticket Giveaway" at Snug Harbor is a REAL,
#     attendable in-person ticket-distribution event. A promo notice and a
#     distribution event are not separable from the text.
#
#   standing food/drink features ("Taco Tuesday", "Jerk Fest") — a
#     dining-offer description gate caught **109 rows, many of them real
#     events**: "Soul Supper - Live Motown & Soul Dining Experience", the
#     immersive murder mystery "Speakeasy, Die Softly" (three-course meal
#     included), the "Month Of Love" jazz series, a community potluck. A
#     three-course meal is a very common *component* of a real event.
#
#     RE-TESTED 2026-08-09 in its tightest possible form and REJECTED AGAIN
#     (.scratch/jf_measure.py). The tight form was: the WHOLE name is
#     "<menu-item> <Weekday>", the description is a bare price offer
#     ($N / half-price / "buy X get Y"), and no programming word appears. Over
#     all 183,900 events it fires on **3 rows** — Greenwood Park's already-
#     suppressed "Taco Tuesdays" and "Burger Mondays", plus **e18533 "Whiskey
#     Wednesday" (Mosaic), which is LIVE and `reviewed=1`: a human looked at it
#     and deliberately kept it.** So the tightest safe rule buys 2 rows and
#     costs 1 reversal of an explicit editorial decision.
#     The review record shows the class is a venue-by-venue judgment, not a
#     fact: `reviewed=1, suppressed=0` on "Taco Tuesday" (e7862, Jungly),
#     "Martini Monday" (e13254), "Whiskey Wednesday" (e18533) and "Happy Hour
#     Friday" (e139462, the Aldrich Museum's extended-hours art programming);
#     `reviewed=1, suppressed=1` on the near-identical "Taco Tuesday" (e210703,
#     Miss Lily's) and "Steak Monday" (e138556). Near-misses in the same shape
#     are unambiguously real: "Soup Sunday" (e211561, a free communal meal),
#     "Taco Tuesday" whose body is "$5 Tacos & Margarita Pitchers + Bingo
#     Night!". `_DRINK_PROMO_NAME_RE` above already excludes weekday forms for
#     the same reason. **This class belongs to `/hide-uninteresting-events`**
#     (find_review_candidates.py pattern 1 + pattern 31), where the call stays
#     visible and reversible — do not also add it here.
#
# Don't re-add either without re-running .scratch/junkfilter_precision.py.


# SEO / affiliate listicles injected into a crawled feed. Nine of these landed
# on the map in July 2026 via website 388 (RA / Resident Advisor's GraphQL feed),
# each with a real NYC venue attached because the location matcher happily pinned
# the fake row: "Allstate Insurance Quick Pay — Fastest Bill Pay Method Available
# 2026", "Progressive Insurance — The Definitive Consumer Guide 2026", ...
#
# They all share one shape: the title IS the whole row (description is either the
# title verbatim or empty), the title ends in the target SEO year, and it carries
# commercial bill-pay / how-to-guide phrasing. All four gates are required —
# any single one of them alone would eat real events:
#   - "How to Apply For Funding" clinics are real, dated, attendable events;
#   - plenty of real events end in a year ("... (May 2026)");
#   - plenty of real events have a blank description.
# The attendable-word veto is the lookahead that saves them (verified: it is what
# spares the three "Brooklyn Org Application Clinic: How to Apply ... (2026)"
# rows, the only real events that clear the year+marker gates).
_SEO_LISTICLE_YEAR_TAIL_RE = re.compile(r'\b(?:20[2-3]\d)\s*[)\]\.]?\s*$')
_SEO_LISTICLE_MARKER_RE = re.compile(
    r'\b(?:bill\s*pay|quick\s*pay|auto[\s-]?pay|one[\s-]?time\s+payment|'
    r'make\s+a\s+payment|pay\s+(?:my|your|online|by\s+phone|without|bill)|'
    r'how\s+to\s+(?:pay|find|get|cancel|contact|apply|file|claim|save)|'
    r'ways?\s+to\s+pay|where\s+to\s+find|'
    r'policy\s+number|account\s+number|routing\s+number|member\s+id|'
    r'grace\s+period|customer\s+(?:service|support|care)|'
    r'no\s+(?:account|login|credentials?|sign[\s-]?up|password)\s+'
    r'(?:needed|required)|'
    r'without\s+(?:login|logging\s+in|an?\s+account|credentials)|'
    r'(?:definitive|ultimate|complete|comprehensive|essential|beginner\'?s?)\s+'
    r'(?:[a-z]+\s+){0,2}guide|'
    r'step[\s-]by[\s-]step|everything\s+you\s+need\s+to\s+know|'
    r'\bexplained\b|\blogin\b|\bsign[\s-]?in\b|'
    r'promo\s+code|coupon\s+code|discount\s+code|free\s+trial|'
    r'refinance|mortgage\s+rates?|credit\s+score|'
    r'\bnear\s+me\b)',
    re.IGNORECASE)
# Any word that implies somebody shows up somewhere vetoes the drop.
_SEO_LISTICLE_VETO_RE = re.compile(
    r'\b(?:party|concert|gig|festival|fest|workshop|class(?:es)?|show(?:case)?|'
    r'\bdj\b|live|tour|screening|film|movie|market|gala|benefit|night|brunch|'
    r'dinner|meetup|meeting|conference|summit|panel|talk|lecture|seminar|fair|'
    r'expo|race|run|walk|yoga|dance|comedy|karaoke|trivia|exhibition|opening|'
    r'reception|performance|reading|book|game|tournament|camp|retreat|'
    r'celebration|parade|ceremony|graduation|recital|jam|mixer|social|'
    r'fundraiser|auction|clinic|training|bootcamp|hackathon|demo\s*day)\b',
    re.IGNORECASE)


def _is_seo_listicle_spam(name, description):
    """True for affiliate/SEO listicle rows injected into an event feed.

    Four gates, all required: the row is title-only (description empty or a
    verbatim copy of the title), the title ends in a year, it carries commercial
    bill-pay/how-to-guide phrasing, and it contains no attendable-event word.
    """
    if not name:
        return False
    normalized_name = re.sub(r'\s+', ' ', name.strip().lower())
    normalized_desc = re.sub(r'\s+', ' ', (description or '').strip().lower())
    if not (_description_is_blank(description) or normalized_name == normalized_desc):
        return False
    if not _SEO_LISTICLE_YEAR_TAIL_RE.search(name):
        return False
    if not _SEO_LISTICLE_MARKER_RE.search(name):
        return False
    return not _SEO_LISTICLE_VETO_RE.search(name)


# (5) Room-booking-calendar shapes. Some venues publish their internal
# room-reservation calendar on the same feed as their public programming, so
# staff meetings, third-party private bookings, maintenance blocks and
# hours/closure notices all reach the extractor looking like events. BCCLS
# Libraries (w3530, 77 member libraries on LibCal) is the worst offender: on
# 2026-08-08 it produced 13 of the 14 rows that the event-type classifier could
# only label UNKNOWN, and every one had to be hand-suppressed.
#
# The arms below were each measured over all 188,480 events before shipping
# (.scratch/rb_precision2.py): 53 net-new rows, 53 genuine junk, 0 false
# positives, 1 of them live (186516, below). They are deliberately NOT scoped to
# w3530 — every arm is anchored tightly enough to measure clean corpus-wide, and
# the same shapes come from other booking calendars (Glow Cultural Center w3009,
# ArteVino Studio, 54 Below). Hard-coding a website id here would also break the
# city-agnostic fork contract in CLAUDE.md.
#
# `RENTAL:`-prefixed listings stay OUT of scope, per the existing convention in
# `_NON_EVENT_NAME_PATTERNS`: venues use that prefix on public events too.

# (5a) Private-booking titles. `_NON_EVENT_NAME_PATTERNS` already covers
# "private rental" / "private booking"; these are the sibling nouns the same
# calendars use ("Private Meeting", "Private Session - Up Lift", "Private Event
# - Girl Scouts", "SUMMIT Private Events"). 40 corpus hits, all of them either a
# genuine invitation-only booking or the venue advertising its private-hire
# space; none live.
#
# The veto is measured, not decorative: St. Mazie posts "Private Event from
# 7-9pm + Open to the Public at 9:30pm!" (e73111, `reviewed=1, suppressed=0` —
# a human deliberately kept it) and e43997. The room is privately booked for
# part of the night and genuinely public afterwards, so the row is a real
# listing and must survive.
# `part(y|ies)` added 2026-08-17 for the rezclick class-booking calendars
# (Painting Lounge w1190, w28), which publish every reserved slot in the same
# feed as the public classes: "Private Party - Ryan W. / NYU - Starry Night Over
# Manhattan (2hr:Midtown:Main)", "Private Party - Amber P. / Galentine's Event",
# down to a bare "Private Party". Before this the merger folded them into the
# public class of the same painting; the cross-location guard now detaches them
# instead, which left them displaying as nothing at all — so drop them at
# extraction rather than relying on the merger. Measured over all 191,070
# events: 80 net-new rows, **all** of them bookings, **zero** live, all from
# those two websites. The existing "open to the public" veto still applies.
_PRIVATE_BOOKING_NAME_RE = re.compile(
    r'\bprivate\s+(?:meeting|event|session|function|use|hire|'
    r'(?:(?:opening|closing)\s+)?part(?:y|ies))s?\b',
    re.IGNORECASE)
_PRIVATE_BOOKING_NAME_VETO_RE = re.compile(
    r'\bopen\s+to\s+the\s+(?:general\s+)?public\b|\bpublic\s+welcome\b',
    re.IGNORECASE)

# (5a2) A tentative HOLD leaked from a shared room-booking calendar. The
# organiser blocks the room before the session is confirmed and titles the block
# "HOLD: <what it might become>"; the feed publishes the placeholder verbatim.
# This is the [[shared_calendar_leakage]] shape, and until 2026-08-24 it was
# caught only by hand: NYC Resistor (w716) alone accounts for a hand-suppression
# trail of 20+ rows, joined by Greenwich Library (e228047) and Yonkers Public
# Library ("Hold-Devon", "Hold-Peggy Belles" — both room bookings whose entire
# body is "meeting").
#
# TWO SHAPES, both deliberately narrow:
#   * `Hold<sep>` — the word followed immediately by a colon or dash, any case.
#   * `HOLD ` — the word in ALL CAPS followed by a space, and the next token must
#     contain a lowercase letter ("HOLD Kitchen Lithography", e231327). The
#     lowercase lookahead is what keeps an all-caps real title safe: a site that
#     upper-cases every name would otherwise donate "HOLD YOUR BREATH".
#
# The separator is REQUIRED, not decoration. Measured 2026-08-24 over all 199,916
# events: `^hold\b` matches 54 and a dozen of them are real — "Hold It Down Nyc",
# "Hold Me Tight (Serre-moi fort)", "Hold On To Your Butts", "Hold Up Movie Club",
# "Hold Em In Harlem", "Hold The Phone! & Some Beers", "Hold On To Your Music".
# The two shapes here match 40 of those 54 and EVERY ONE is a booking placeholder
# — 0 false positives — with 39 more rows over the last 60 days of crawl_events.
#
# `^hold for <thing>` ("Hold for Art Exhibit Installation", e228423) was measured
# and deliberately LEFT OUT: 2 rows DB-wide, both already suppressed, against a
# live collision risk with film titles of the "Hold for Ransom" shape, which
# cinema feeds publish with a blank description. Revisit only if it recurs.
_HOLD_PLACEHOLDER_NAME_RE = re.compile(
    r'^\s*(?:HOLD|Hold|hold)'
    r'(?:\s*[:\u2013\u2014-]\s*\S'
    r'|(?<=HOLD)\s+(?=\S*[a-z]))')

# (5b) Staff-only internal blocks ("Staff event", "Booked for Staff", "Dept Head
# Mtg."). The whole name must BE the marker — that anchoring is what keeps real
# programming alive, since "staff" is common inside genuine event titles ("Tech
# Assistance with Library Staff", e112534, a real one-on-one class). 4 corpus
# hits, all w3530, none live.
#
# A bare `^booked` prefix arm was prototyped and REJECTED: "Booked for the
# Movies: Inside Out" is a real monthly book-and-film club (6 rows), and "Booked
# & Busy", "Booked & Brewed", "Booked & Unbothered" are real reading events —
# 8 false positives against 2 true hits. "Booked for Staff" is caught here only
# because `staff` closes the name.
_STAFF_ONLY_BLOCK_NAME_RE = re.compile(
    r'^\s*(?:booked\s+for\s+)?staff\s*'
    r'(?:event|meeting|mtg\.?|day|training|development|in[\s-]?service|'
    r'only|use|retreat|luncheon)?\s*[.!]?\s*$'
    r'|\b(?:dept|department)\s+heads?\s+(?:mtg\.?|meeting)\b',
    re.IGNORECASE)

# (5c) Bare private life-occasion bookings ("Wedding", "Baby Shower"). The whole
# name is the occasion and the body says nothing — a room is booked for somebody
# else's party. 2 corpus hits: e214016 (w3530) and e186516 "Baby Shower" at Glow
# Cultural Center (w3009), which was LIVE and is the one row this batch removed
# from the map; w3009 is the same kind of raw booking calendar ("Private Event
# 2:00pm - 6:00pm", "Jerry Hold", "Volunteer Interview").
#
# Church sacraments are deliberately EXCLUDED. "Communion" (e141704, First
# Presbyterian) is a real recurring service published with no description, and
# "Baptism"/"Christening"/"Memorial Service" are the same shape. The list here
# is only occasions that are private by definition.
_PRIVATE_OCCASION_NAME_RE = re.compile(
    r'^\s*(?:the\s+)?(?:'
    r'wedding(?:\s+(?:reception|ceremony))?|'
    r'baby\s+shower|bridal\s+shower|wedding\s+shower|'
    r'rehearsal\s+dinner|engagement\s+party|'
    r'bar\s+mitzvah|bat\s+mitzvah|'
    r'funeral|repast|wake'
    r')\s*[.!]?\s*$',
    re.IGNORECASE)

# (5d) Maintenance blocks ("Repair Work" — "Community room unavailable for some
# repair work."). The whole name must be the maintenance phrase plus a
# work/project noun, which is what spares the very common real programming built
# on the same words: "Rock Painting", "Watercolor Painting for Adults", "Repair
# Cafe", "Bike Repair Workshop". 1 corpus hit.
#
# Second arm added 2026-08-20 for the equipment-work form, which needs no
# work/project noun to close it ("AV upgrade", e225249 w3530 Wyckoff Public
# Library, description-less, reached the event-type classifier as UNKNOWN). Same
# whole-name anchoring, and the systems list is a closed one: the name must be a
# building-system noun plus a work verb and nothing else, so "Sound Bath",
# "Lighting Design Workshop" and "Computer Class" cannot match. 1 corpus hit
# over all 193,874 events, not live.
_MAINTENANCE_BLOCK_NAME_RE = re.compile(
    r'^\s*(?:building|room|facility|community\s+room|floor|carpet|hvac|'
    r'boiler|elevator|roof)?\s*'
    r'(?:repair|repairs|maintenance|renovation|construction|cleaning|painting)\s*'
    r'(?:work|works|project|day)\s*$'
    r'|^\s*(?:a[/\s]?v|audio[\s-]?visual|it|network|wi[\s-]?fi|hvac|boiler|'
    r'elevator|carpet|server|phone|computer|lighting|sound|electrical|'
    r'plumbing|security)\s+'
    r'(?:upgrades?|installation|install|outage|replacement|work|works|'
    r'repairs?|maintenance)\s*[.!]?\s*$',
    re.IGNORECASE)

# (5f) Staff prep blocks — a room held while someone SETS UP for a program that
# happens later ("Kindergarten Kick-Off Craft Setup", e225259 w3530 Oakland
# Public Library, description-less). The row is the prep, not the program.
#
# A bare "setup" anywhere in the name is far too broad, so two things scope it:
# the word must CLOSE the name, and the description must add nothing. Both are
# load-bearing. Of the 5 tail-anchored corpus matches over all 193,874 events,
# 4 are real, described events — "Tech Help: Libby Set-Up" (a library class, 2
# rows), "BKO Volunteer Day: … Unpacking & Store Setup" and "Picnic Set-up"
# (volunteer shifts people sign up for) — and every one of them is spared by the
# description gate. That leaves 1 fire: e225259 itself.
_SETUP_BLOCK_NAME_RE = re.compile(r'\S\s+set[\s-]?up\s*[.!]?\s*$', re.IGNORECASE)

# (5e) "No <program>" cancelled-instance notices whose body says nothing ("No
# Storytime"). The existing `_NON_EVENT_NAME_PATTERNS` negation rule requires
# BOTH a program noun and a temporal marker ("No Storytime Today"), so the bare
# form fell through.
#
# This is the narrowest possible slice of the `^no <noun>` family that the
# facility-closure task deliberately deferred as unmeasurable: the ENTIRE name
# must be "No" plus one program noun from a closed list, AND the description
# must add nothing. Real events that open with "No" carry more than a program
# noun ("No Kidding! Comedy", "No Lights No Lycra", "No Pants Subway Ride") and
# cannot match a full-name anchor. 1 corpus hit. The broader arm — free-form
# noun phrases, "[CANCELLED]" prefixes — remains unshipped and unmeasured.
_NO_PROGRAM_NAME_RE = re.compile(
    r'^\s*no\s+(?:'
    r'story\s*times?|story\s*hours?|'
    r'programs?|programming|classes?|sessions?|meetings?|'
    r'practices?|rehearsals?|services?|'
    r'(?:baby|toddler|preschool|family|children\'?s?|kids?|teen|adult|'
    r'morning|evening)\s+'
    r'(?:story\s*time|story\s*hour|programs?|classes?|sessions?|time)'
    r')\s*[.!]?\s*$',
    re.IGNORECASE)

# (5f) Seasonal / weekday HOURS notices ("Summer Hours (2 PM Close)", "Summer
# Saturday Hours"). `_is_hours_notice` above needs a clock time in the NAME, and
# these put it in the body instead.
#
# The name gate is the load-bearing part and it is deliberately brutal: the
# whole title must be one to three season/weekday qualifiers plus the word
# "Hours", optionally trailed by a parenthetical or a short dash clause. A
# looser draft keyed on "<anything> Hours" plus an hours-y body took **31 false
# positives out of 33** — "Extended Museum Hours", "Member Morning Hours",
# "Members-Only Hours", "Open Studio Hours", "Garden Hours with a Garden
# Educator", "Teen Open Hours", "Friday Extended Hours", "Winter Recess Hours"
# are all real programming, exactly the "Extended Hours gallery night" the
# scheduled task warned about. Requiring the qualifier to be the ONLY thing
# before "Hours" removes every one of them. "Social Worker Office Hours" (a real
# recurring BCCLS service) cannot match for the same reason.
#
# The description must then state the building's hours, and any gathering
# language vetoes the drop. 2 corpus hits, both w3530.
_SEASONAL_HOURS_NAME_RE = re.compile(
    r'^\s*(?:the\s+)?'
    r'(?:(?:summer|winter|spring|fall|autumn|holiday|seasonal|weekend|weekday|'
    r'monday|tuesday|wednesday|thursday|friday|saturday|sunday)s?\s+){1,3}'
    r'hours\b'
    r'\s*(?:\([^)]{0,40}\)|[-–—:,][^.!?]{0,40})?\s*$',
    re.IGNORECASE)
_SEASONAL_HOURS_DESC_RE = re.compile(
    r'\bclos(?:e|es|ed|ing)\s+(?:at|early|on)\b'
    r'|\bhours\s+(?:are|will\s+be|:)'
    r'|\b(?:library|building|branch|museum|office)\b[^.!?]{0,40}'
    r'\b(?:open|closed?)\b[^.!?]{0,20}\d',
    re.IGNORECASE)
_SEASONAL_HOURS_VETO_RE = re.compile(
    r'\b(?:join\s+us|register|registration|rsvp|workshop|class|performance|'
    r'concert|screening|tour|drop[\s-]?in|all\s+ages\s+welcome)\b',
    re.IGNORECASE)

# (5g) Outside organizations booking the room. The calendar row names WHO has the
# space, not what is happening ("Historical Society", e222076 w3530 Oakland
# Public Library; "Saddle River Valley Lions Club", e214224; "Girl Scouts",
# e169811) — the same BCCLS LibCal feed as the rest of this block.
#
# Two gates, both required. The whole name must BE an organization name whose
# head is one of a closed list of civic/fraternal org types, and the description
# must add nothing: a described row is a real program the org is hosting and
# survives untouched. Measured over all 190,989 events, the name gate alone hits
# 14 rows; the blank-description gate cuts that to 5 (e92077, e169811, e210304,
# e214224 and today's e222076), and every row it drops is a bare booking. Zero
# of the 5 are live, zero were reviewed-and-kept.
#
# What the description gate saves is the point of it: "Yonkers Historical
# Society" (e99365, e144607) carries "Monthly meeting", "Girl Scouts" (e131176)
# carries "Join the Girl Scouts for an afternoon gathering held at the Oakland
# Public Library's Makerspace", "Hawthorne Rotary Club Meeting" (e210893,
# e222090) carries a joining pitch, and "Troop 3200" (e196602) is a real Girl
# Scouts camp show — all described, all spared.
#
# Deliberately EXCLUDED after measurement: garden clubs ("Our Garden Club" is a
# real BPL children's program, 8 rows; "Kids Garden Club" is a real w3530 one),
# bare "Scout"/"Troop N" (e193225 "The Scout" is a Film Forum SCREENING), PTA/PTO
# and boards of education (public meetings people attend), and craft guilds
# (library knitting/quilt guilds are open programs).
_ORG_BOOKING_NAME_RE = re.compile(
    r'^\s*(?:the\s+)?[\w.,&\'’\- ]{0,40}?\b(?:'
    r'historical\s+society|genealogical\s+society|preservation\s+society|'
    r'rotary\s+club|lions\s+club|kiwanis\s+club|optimist\s+club|'
    r'elks\s+(?:lodge|club)|moose\s+lodge|knights\s+of\s+columbus|'
    r'american\s+legion(?:\s+post\s*\d*)?|vfw(?:\s+post\s*\d*)?|'
    r'chamber\s+of\s+commerce|'
    r'(?:girl|boy|cub)\s+scouts?(?:\s+troop\s*\d*)?'
    r')'
    # Optional "of <Affiliation>" tail — national and council-level org names
    # ("Girl Scouts of America", "Girl Scouts of Northern New Jersey") are the
    # same bare booking as the bare head, but the original tail stopped at
    # "meeting" and let them through. Added 2026-08-23 after e230446 reached the
    # map and was only caught at event-type classification. Re-measured over all
    # 199,302 events: 3 newly dropped (214080, 216487, 230446), all genuine bare
    # bookings, 0 false positives — "Girl Scouts of NJ" (e98162) writes up its
    # meetings and the description gate spares it, exactly as designed.
    r'(?:\s+of\s+(?:the\s+)?[\w.\'’\- ]{1,40}?)?'
    r'\s*(?:meeting)?\s*[.!]?\s*$',
    re.IGNORECASE)
# A content word anywhere in the title means the org is PRESENTING something, so
# the row is a real program even though it ends on the org's name
# ("Lecture: Bergen County Historical Society").
_ORG_BOOKING_NAME_VETO_RE = re.compile(
    r'\b(?:lecture|talk|presentation|program|workshop|class|tour|exhibit(?:ion)?|'
    r'sale|fair|festival|dinner|breakfast|lunch(?:eon)?|ceremony|awards?|'
    r'open\s+house|book|film|concert|show|party|celebration|fundraiser|'
    r'induction|installation)\b',
    re.IGNORECASE)

# (5h) Month-CALENDAR placeholder rows. A venue's own monthly calendar page gets
# extracted as if it were an event: "The Stone at The New School: September
# Calendar" (e221887 w653) — description is boilerplate venue copy, occurrence is
# the whole month (2026-09-01 → 2026-09-30). **This shape recurs every month** —
# the June (e158041) and July (e178870) rows are already in the table — and the
# community-board feeds emit it continuously in the mirrored word order
# ("Bronx Community Board 11 Calendar - April 2026", e19334; "Bronx Community
# Board 11 Monthly Calendar - May 2026", e25605, which is LIVE on the map today).
#
# The gate is the month qualifier sitting directly on "Calendar" at the end of
# the title, in either order. That is what separates a calendar-page row from the
# real events that merely end on the word: 40 events table-wide end in
# "Calendar", and a bare `calendar$` rule would kill "Back-to-School: Design you
# Own Calendar" (e217078, LIVE), "What Are You Doing Tonight? How to Start Your
# Own Events Calendar" (e143159, a real panel) and "Calendar" (e17132, Atom
# Egoyan's FILM at w986). Requiring the month drops all three.
#
# Venue-listing placeholders without a month ("Chelsea Studio Calendar",
# "Event Calendar", "Brooklyn Music Kitchen Entertainment Calendar" — 20 rows,
# all junk, all archived) are a DIFFERENT shape and stay unfiltered: the same
# name gate that catches them catches the film and the two craft programs.
#
# Measured over all 190,989 events: 16 matches, 16 calendar-page placeholders,
# zero real events, zero reviewed-and-kept, 2 of them currently live (e25605,
# e47673 — both correct kills).
_MONTH_NAMES = (
    r'(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|'
    r'jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|'
    r'dec(?:ember)?)'
)
# (5i) Operational notices that a venue's CMS dates like programming. Three
# shapes, all surfaced 2026-08-22 as UNKNOWN rows that reached the map:
#
#   - Early-closing notices ("Greenwich Library Early Close (5pm ET)",
#     "Bookstore Closing Early", "Early Closing: 2PM"). Name-only by design: the
#     body is always a real sentence explaining the early close, so a
#     description gate would spare every one of them. Corpus-checked over all
#     198,068 events: 20 matches, all genuine closure notices, 0 false
#     positives. A programmed event never advertises itself by its closing time.
_EARLY_CLOSE_NAME_RE = re.compile(
    r'\b(?:early\s+clos(?:e|ing)|clos(?:es|ing)\s+early|will\s+close\s+at|'
    r'clos(?:ed|ing)\s+at\s+\d)',
    re.IGNORECASE)

#   - Administrative deadlines ("Last Day to Turn in Reading Logs",
#     "Photography Show Registration Closes", "Application Deadline"). Adjacent
#     to the existing submission-call rule, which keys on "Open Call" /
#     "Submissions:" and misses deadline phrasing. Anchored at the START of the
#     name so a real program that merely mentions a deadline downstream survives.
#     Corpus-checked at the final width: 67 matches, all genuine deadlines
#     (mostly NYU/CUNY registrar milestones already covered in spirit by the
#     academic-calendar rule), 0 false positives.
#     Two shapes, anchored at opposite ends, and both anchors are load-bearing.
#     "Last Day to" / "Deadline" only count at the START, so a real program that
#     mentions a deadline downstream survives. The registration/submission idiom
#     only counts at the END: an earlier draft allowed a 50-character prefix and
#     a unit test immediately caught "Poetry Workshop (registration closes
#     Friday)" — a real workshop whose title merely names its cutoff. Requiring
#     the idiom to CLOSE the title keeps "Photography Show Registration Closes"
#     and "Teen Council Spring 2026 Application Deadline" while sparing it.
_ADMIN_DEADLINE_NAME_RE = re.compile(
    r'^\s*(?:last\s+(?:day|chance)\s+to\b|deadline\b)'
    r'|\b(?:registration|sign[\-\s]?ups?|submissions?|applications?)\s+'
    r'(?:close|closes|closed|due|deadline|ends)\s*[.!]?\s*$',
    re.IGNORECASE)

#   - Facility maintenance blocks whose name ENDS on "maintenance"
#     ("Discovery Lab Maintenance"). The existing
#     `_MAINTENANCE_BLOCK_NAME_RE` only recognises a fixed prefix vocabulary
#     (building/room/HVAC/...), so a named room slips it. Tail-anchoring alone
#     is NOT safe — "Bike Maintenance" and "Car Maintenance" are real library
#     classes — so this additionally requires the body to be blank or to say the
#     space is closed/unavailable. Corpus-checked: 1 match, 0 false positives.
_MAINTENANCE_TAIL_NAME_RE = re.compile(
    r'^[\w\'\u2019\-&. ]{1,45}\bmaintenance\s*[.!]?\s*$', re.IGNORECASE)
_MAINTENANCE_CLOSED_DESC_RE = re.compile(
    r'\b(?:clos(?:ed|ing|es)|unavailable|out\s+of\s+service)\b', re.IGNORECASE)

# (5j) A housing corporation / co-op board booking a public room, titled with the
# entity's own name ("Huntington Village Coop / Nathan Hale Owners Corp").
# Deliberately NARROW: an earlier draft keyed on a generic "association|inc|corp"
# tail and produced 7 false positives out of 10 corpus matches — "Street Tree
# Care w/ Decatur Block Association" and "Music Storytime With Intersection Music
# and Arts, Inc." are real programs, and "RVC Civic Association" is exactly the
# civic engagement the review doc says to KEEP. Only housing/condo entity types
# are listed here, and a preposition or activity word anywhere vetoes the match.
# Corpus-checked at this width: 1 match, 0 false positives.
_HOUSING_CORP_NAME_RE = re.compile(
    r'^\s*(?:the\s+)?[\w.,&\'\u2019/\- ]{0,60}?\b(?:'
    r'owners\s+corp\.?(?:oration)?|home\s?owners\s+association|hoa|'
    r'tenants?\s+association|condominium(?:\s+association)?|'
    r'co[\-\s]?op(?:erative)?(?:\s+board)?'
    r')\s*[.!]?\s*$', re.IGNORECASE)
_HOUSING_CORP_VETO_RE = re.compile(
    r'\b(?:w/|with|feat\.?|featuring|presented\s+by|hosted\s+by|celebrate|'
    r'storytime|lecture|talk|workshop|class|tour|sale|fair|festival|party)\b',
    re.IGNORECASE)

# (5l) Exhibit logistics leaked from a gallery / library exhibit calendar. The
# dates a show is hung and struck get published next to the programming
# ("Exhibit removal - Suzi Gerace", e235700 w3530 BCCLS Libraries, which reached
# the map and was hand-suppressed at classification on 2026-08-29; also "HAFA -
# Art display breakdown", "NAWA Art drop off", "Photo Show Drop Off", "Art
# Pickup"). Somebody is moving artwork; there is nothing to attend.
#
# Two arms, and the split is load-bearing:
#   - The TEARDOWN family (removal / take-down / de-install / breakdown /
#     drop-off / pick-up) is unambiguous once it sits immediately after an
#     art noun, so it matches on the name alone — several of these rows carry a
#     real sentence ("Pick up artwork following the conclusion of the 'Extremes'
#     exhibition") and a description gate would spare every one of them.
#   - "Installation" is NOT unambiguous: "Illumination NYC's temporary art
#     installation" (e199419) is a real, live public artwork. That arm therefore
#     also requires a body that adds nothing, which spares it.
# `strike` and `hang` are deliberately absent: "Art Strike" is a protest and
# "Teen Art Hang" / "Weekend Art: Sunday Art Hang" are real drop-in programs.
# Measured over all 204,375 events plus 102,518 crawl_events from the last 14
# days: teardown arm 8 event rows / 6 distinct names, all genuine logistics
# rows, 0 false positives; installation arm 1 row ("Hold for Art Exhibit
# Installation"), 0 false positives.
_ART_LOGISTICS_NOUN_RE = (
    r'(?:exhibit(?:ion)?s?|artworks?|art|photo\s+show|show|display)')
_ART_TEARDOWN_NAME_RE = re.compile(
    r'\b' + _ART_LOGISTICS_NOUN_RE + r'\s*(?:[-–—:]\s*)?'
    r'(?:removal|take[\s-]?down|de[\s-]?install(?:ation|s)?|break[\s-]?down|'
    r'drop[\s-]?off|pick[\s-]?up)\b',
    re.IGNORECASE)
_ART_INSTALL_NAME_RE = re.compile(
    r'\b' + _ART_LOGISTICS_NOUN_RE + r'\s*(?:[-–—:]\s*)?'
    r'install(?:ation|s)?\b',
    re.IGNORECASE)

# (5m) A venue's own ROOM, published as a dated event ("Front Bar @ GP Midtown",
# e235378 w3574 The Grisly Pear Comedy Club — a comedy club listing its front
# barroom, hand-suppressed at classification on 2026-08-29). Sibling of the
# `<venue|space|room> rental` rule in `_NON_EVENT_NAME_PATTERNS`, which only
# fires when the word "rental" is present; here the room designation IS the
# whole title.
#
# Three gates, all load-bearing. The ENTIRE name must be
# `<room noun> @/at <venue>` — a colon or a trailing program word means it is a
# real series held in that room ("Studio at the Woods: Adult Ceramics",
# e192318, is spared by exactly this). The description must add nothing — "The
# Rooftop at Pier 17 Halloween" is a real party and is spared by exactly this.
# And the noun list is closed to rooms INSIDE a venue: "studio", "gallery",
# "hall", "garden" and "space" are deliberately absent because real series are
# named after them. Measured over all 204,375 events plus 102,518 recent
# crawl_events: 2 matches ("Front Bar @ GP Midtown", "Rooftop @ Exchange Place"
# — both blank-bodied room rows), 0 false positives.
_VENUE_SPACE_QUALIFIER_RE = (
    r'(?:front|back|rear|main|side|upper|lower|upstairs|downstairs|private|'
    r'small|big|large|first|second|third)')
_VENUE_SPACE_NAME_RE = re.compile(
    r'^\s*(?:the\s+)?(?:'
    # A bare "Room" only counts when a qualifier names WHICH room, or the rule
    # would eat a venue or charity called "Room at the Inn".
    + _VENUE_SPACE_QUALIFIER_RE + r'\s+room'
    r'|' + _VENUE_SPACE_QUALIFIER_RE + r'?\s*'
    r'(?:bar\s*room|barroom|bar|lounge|patio|rooftop|roof\s*deck|deck|'
    r'basement|cellar|mezzanine|balcony|atrium|terrace|parlou?r|den)'
    r')\s*(?:@|\bat\b)\s*'
    r'[\w\'’&.\- ]{2,40}\s*[.!]?\s*$',
    re.IGNORECASE)


_MONTH_CALENDAR_NAME_RE = re.compile(
    r'(?:'
    #  "... September Calendar", "May 2026 Meeting Calendar", "June 2026 Monthly Calendar"
    r'\b(?:' + _MONTH_NAMES + r'|monthly)\s+(?:\d{4}\s+)?'
    r'(?:(?:meeting|monthly|events?|program(?:ming)?)\s+)?calendar'
    r'|'
    #  "... Calendar - April 2026", "Monthly Calendar: September"
    r'\bcalendar\s*[-–—:,]\s*' + _MONTH_NAMES + r'\b(?:\s+\d{4})?'
    r')\s*[.!]?\s*$',
    re.IGNORECASE)
# A calendar someone MAKES is a real craft program, not a listing page.
_MONTH_CALENDAR_VETO_RE = re.compile(
    r'\b(?:make|makes|making|maker|create|creating|craft(?:ing)?|diy|'
    r'design(?:ing)?|decorate|decorating|paint(?:ing)?|collage|print(?:ing)?|'
    r'scrapbook(?:ing)?|photo|workshop|class|advent)\b',
    re.IGNORECASE)


def _is_private_booking_name(name, description=None):
    """True for a title that IS a private booking, not an attendable event."""
    if not name:
        return False
    if not _PRIVATE_BOOKING_NAME_RE.search(name):
        return False
    return not _PRIVATE_BOOKING_NAME_VETO_RE.search(name + ' ' + (description or ''))


def _is_room_reservation(name, description=None):
    """True for a patron/room-reservation placeholder row.

    The description gate accepts three shapes, all of which say nothing beyond
    the booking: blank, a verbatim echo of the title, or ANOTHER reservation
    line. The third case is why e214168 ("Patron Reservation" / "Patron
    Reservation - Mahjong") slipped the original rule — the body restates the
    booking with the patron's activity appended, which `_description_adds_nothing`
    correctly refuses to call an echo.
    """
    if not name or not _ROOM_RESERVATION_NAME_RE.match(name):
        return False
    if _description_adds_nothing(name, description):
        return True
    return bool(_ROOM_RESERVATION_NAME_RE.match((description or '').strip()))


def _is_seasonal_hours_notice(name, description=None):
    """True for a "<season/weekday> Hours" building-hours notice."""
    if not name or not _SEASONAL_HOURS_NAME_RE.match(name.strip()):
        return False
    if _SEASONAL_HOURS_VETO_RE.search(name + ' ' + (description or '')):
        return False
    return bool(_SEASONAL_HOURS_DESC_RE.search(description or ''))


# (5f') "Open Hours" listings (2026-12-06). A venue publishing its own drop-in
# opening hours as a dated row: "Open Hours 10AM-4PM" (JCFPL LibCal), "Old Stone
# House: Open Hours" (NYC Parks), "Open Hours at the Environmental Education
# Center (Weekends)" (Brooklyn Bridge Park), "Learning Center Open Hours"
# (Shirley Chisholm State Park), "Jackson Sensory Space Open Hours". Hide passes
# had suppressed some and kept others; the extraction prompt already says
# opening hours are not events. `_is_seasonal_hours_notice` needs an hours-y
# body and only knows season/weekday qualifiers; `_is_hours_notice` needs a
# clock time straight after the word; neither saw these.
#
# Name-only and whole-name, in three shapes:
#   1. bare: optional qualifiers (general / regular / public / weekday / season)
#      + "Open|Opening|Public|Visiting Hours" ("Visiting Hours" alone is a film
#      title, so it needs a qualifier);
#   2. "<place>: Open Hours" / "<place> Open Hours", where the place is one to
#      five words ending in a venue noun (house, center, garden, farm, space …);
#   3. "Open Hours at (the) <place ending in a venue noun>".
# Each may be trailed only by schedule tokens (clock times, dates, weekdays,
# "(Weekends)", a year, "Canceled"). Anything else — a program after a colon
# ("Open Hours: Kumihimo Workshop"), an exhibition ("OPEN HOURS | The
# Disappearance of Landscape"), an audience ("Teen Open Hours"), an activity
# ("Sustainable Gift Wrapping Open Hours", "Sparks's Lab Open Hours - Maker
# Monday") — is real programming and survives. "Viewing Hours" is never matched:
# an exhibition listed by its viewing hours is an exhibition (e81745).
# Measured 2026-12-06 over all 'open/visiting/public hours' names (106 distinct):
# every hit is an hours listing; every program/exhibition/audience row is spared
# (pipeline/tests/test_junk_filter_open_hours_listings.py freezes the audit).
_OPEN_HOURS_TOKEN = (
    r'(?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*'
    r'|(?:mon|tues?|wed(?:nes)?|thur?s?|fri|sat(?:ur)?|sun)(?:day)?s?'
    r'|\d+(?:st|nd|rd|th)?(?:[ap]\.?m\.?)?|[ap]\.?m\.?|noon|midnight'
    r'|thru|through|to|and|until|daily|weekends?|weekdays?|only'
    r'|cancell?ed|closed)\b')
_OPEN_HOURS_TAIL = r'(?:[\s,:/&()\[\]–—.-]|' + _OPEN_HOURS_TOKEN + r')*$'
_OPEN_HOURS_QUALIFIER = (
    r'(?:(?:general|regular|public|summer|winter|spring|fall|autumn|seasonal|holiday|'
    r'(?:mon|tues?|wed(?:nes)?|thur?s?|fri|sat(?:ur)?|sun)(?:day)?|weekend|weekday)s?\s+)')
_OPEN_HOURS_VENUE_NOUN = (
    r'(?:house|center|centre|centers|centres|museum|gallery|galleries|garden|gardens|'
    r'farm|library|branch|park|preserve|barn|space|room|landing|nature\s+center)')
_OPEN_HOURS_PLACE = r"(?:[\w'’.&]+\s+){0,4}" + _OPEN_HOURS_VENUE_NOUN
_OPEN_HOURS_BARE_RE = re.compile(
    r'^\s*(?P<qual>' + _OPEN_HOURS_QUALIFIER + r'*)'
    r'(?P<kind>open|opening|public|visiting)\s+hours\b' + _OPEN_HOURS_TAIL,
    re.IGNORECASE)
_OPEN_HOURS_PLACE_FIRST_RE = re.compile(
    r'^\s*(?:the\s+)?' + _OPEN_HOURS_PLACE + r'\s*:?\s+'
    r'(?:open|opening|public|visiting)\s+hours\b' + _OPEN_HOURS_TAIL,
    re.IGNORECASE)
_OPEN_HOURS_AT_PLACE_RE = re.compile(
    r'^\s*(?:open|opening|public|visiting)\s+hours\s+at\s+(?:the\s+)?'
    + _OPEN_HOURS_PLACE + r'\b' + _OPEN_HOURS_TAIL,
    re.IGNORECASE)
# A program word anywhere in the name means something is being run, not that
# the doors are open ("Storytime Stretches at Urban Farm Open Hours").
_OPEN_HOURS_VETO_RE = re.compile(
    r'\b(?:workshop|class|lab|maker\w*|printer|stor(?:y|ies)\s*times?|stretch\w*|craft\w*|'
    r'tour|talk|concert|show|party|fireworks?|music\w*|performance|reading|screening|'
    r'exhibit\w*|installation|launch|teen|kids?|family|tots?|switch|gaming|games?|'
    r'repair|wrapping|meditation|yoga|festival|celebration)\b',
    re.IGNORECASE)
# The body can still say a program is being run under the "Open Hours" banner:
# WindScape's "Saturday Open Hours" with a 2pm Turbine Building Workshop, NYU
# Tisch's "Summer Open Hours" career-advice sessions, BPL's "Ponderosa Community
# Garden Open Hours" ("Join the Solar One's Youth Advisory Council for a day of
# fun building up the garden"). A plain "visit / explore / drop in" body never
# trips it.
_OPEN_HOURS_DESC_VETO_RE = re.compile(
    r'\b(?:workshops?|classes|sessions?|career|resume|lecture|performance|concert|'
    r'guided\s+tour|led\s+by|register|registration|rsvp|'
    r'join\s+(?:the\b|us\s+for\s+an?\b))',
    re.IGNORECASE)


def _is_open_hours_listing(name, description=None):
    """True for a venue's own "Open Hours" listing — opening hours, not an event."""
    if not name:
        return False
    text = name.strip()
    if _OPEN_HOURS_VETO_RE.search(text):
        return False
    if description and _OPEN_HOURS_DESC_VETO_RE.search(description):
        return False
    m = _OPEN_HOURS_BARE_RE.match(text)
    if m:
        # Bare "Visiting Hours" is a film/play title; it needs a qualifier.
        return not (m.group('kind').lower() == 'visiting' and not m.group('qual').strip())
    return bool(_OPEN_HOURS_PLACE_FIRST_RE.match(text) or _OPEN_HOURS_AT_PLACE_RE.match(text))


def _is_org_room_booking(name, description=None):
    """True for a calendar row whose whole title is the organization holding it."""
    if not name or not _ORG_BOOKING_NAME_RE.match(name):
        return False
    if _ORG_BOOKING_NAME_VETO_RE.search(name):
        return False
    return _description_adds_nothing(name, description)


# (5k) The library "NO <Program>" cancelled-session convention. LibNet/LibCal
# branches announce a skipped session by prefixing the program's own title with
# a capitalised "NO" ("NO Senior Movie", "NO Music & Movement"). The existing
# "No <thing> Today" rule above cannot reach these: it requires a temporal
# marker ("today", "this week", a holiday), and this convention carries none.
#
# Two guards, and BOTH are load-bearing — a bare `^NO ` matched 12 rows corpus-
# wide of which 9 were real events:
#   - Case-sensitive, and vetoed when the rest of the title is itself all-caps,
#     so a shouted title contributes no signal.
#   - A blank / title-echoing description is REQUIRED. That single gate is what
#     separates the notices from "NO PICNIC Introduced by filmmaker Philip
#     Hartman" (a 1985 film, 5 rows) and "NO TE ENAMORES FEST 3" (a Spanish
#     warehouse party, 3 rows) — every one of those is written up properly.
#
# Corpus-checked over all 199,302 events: 2 matches, both genuine cancellation
# notices (230422, 230474), 0 false positives.
_NO_PREFIX_CANCELLED_RE = re.compile(r'^\s*NO\s+(?=[^\W\d_])')


def _is_no_prefix_cancellation(name, description=None):
    """True for a library "NO <Program>" skipped-session row with no body."""
    if not name or not _NO_PREFIX_CANCELLED_RE.match(name):
        return False
    rest = _NO_PREFIX_CANCELLED_RE.sub('', name.strip())
    letters = [c for c in rest if c.isalpha()]
    # An all-caps remainder means the whole title is shouted; "NO" is then just
    # part of the styling, not a marker. Too few letters to judge = same veto.
    if len(letters) < 3 or all(c.isupper() for c in letters):
        return False
    # A subtitle can use normal capitalization after a shouted main title:
    # "NO LIMBS, NO LIMITS: The NickV Story". Its case must not turn the
    # otherwise exempt main title into a library cancellation convention.
    # Keep mixed-case main titles ("NO Senior Movie: ...") eligible.
    main_title, separator, subtitle = rest.partition(':')
    main_letters = [c for c in main_title if c.isalpha()]
    if (separator and subtitle.strip() and len(main_letters) >= 3
            and all(c.isupper() for c in main_letters)):
        return False
    return _description_adds_nothing(name, description)


# (5k') "CANCELLED <Program>" with only a space after the marker. The
# `^cancell?ed\s*[:|-—]` pattern in _NON_EVENT_NAME_PATTERNS needs a delimiter,
# so "Canceled Fiber Arts" (NYPL), "CANCELLED Homeschool Hangout" (BCCLS) and
# Caveat's "Cancelled Chris Redd" badge-in-title rows got through.
#
# The word can also START a real title. Two vetoes keep those alive:
#   - a short list of brand/title words right after it ("Cancelled Plans: A
#     Comedy Night", "Canceled Comedy" — Chelsea Table + Stage's and New York
#     Comedy Club's recurring show brand, verified 2026-12-04);
#   - the description uses the same two words as a proper name ("Canceled
#     Comedy is a full comedy experience …") and says nothing else about a
#     cancellation. An all-caps marker never earns this veto: "CANCELLED NEW
#     DATE AND TIME" echoed into the body is still a notice.
#
# Corpus audit 2026-12-04 (all events + crawl_events names): 26 events / 90
# crawl_events start "Cancel(l)ed <space>"; with this rule every one that is a
# notice drops, and the 2 events / 5 crawl_events of the "Canceled Comedy"
# brand survive (see .scratch/fix1204/engine/REPORT.md).
_CANCELLED_SPACE_PREFIX_RE = re.compile(r'^\s*(cancell?ed)\s+([^\W_][\w\'’]*)', re.IGNORECASE)
_CANCELLED_PREFIX_TITLE_WORD_RE = re.compile(r'(?:comedy|plans)', re.IGNORECASE)
_CANCELLATION_WORD_RE = re.compile(r'\bcancel(?:l?ed|lations?|ing|s)?\b', re.IGNORECASE)


def _is_cancelled_space_prefix(name, description=None):
    """True for "Cancelled <Program>" notices that carry no delimiter."""
    if not name:
        return False
    m = _CANCELLED_SPACE_PREFIX_RE.match(name)
    if not m:
        return False
    marker, next_word = m.group(1), m.group(2)
    if _CANCELLED_PREFIX_TITLE_WORD_RE.fullmatch(next_word):
        return False
    if description and not marker.isupper():
        phrase = f'{marker} {next_word}'
        if phrase in description:
            rest = description.replace(phrase, ' ')
            if not _CANCELLATION_WORD_RE.search(rest):
                return False
    return True


# (5k''') ALL-CAPS "CANCELLED" suffix with only a space before it ("Drop-in
# Mahjong CANCELLED", BCCLS; "Halloween + The Keep CANCELLED"). The delimited
# suffix forms ("- CANCELLED", "(Canceled)") are matched above; this one is
# case-sensitive so a title that merely ends in the word ("Plans Cancelled")
# survives. Corpus 2026-12-12: 1 event + 3 crawl_events, all notices (fix1212).
_CANCELLED_CAPS_SUFFIX_RE = re.compile(r'\S\s+CANCELL?ED[\s!.]*$')


def _is_cancelled_caps_suffix(name, description=None):
    """True for "<Program> CANCELLED" notices (upper-case marker, no delimiter)."""
    return bool(name and _CANCELLED_CAPS_SUFFIX_RE.search(name))


# (5k'') Postponed-instance notices (2026-12-12, BL126 e). The cancelled family
# above has a "POSTPONED" twin: venues mark a dead date by editing the title
# ("POSTPONED: In Person Small Group", "Salon d'Ayiti (Postponed)", "Gaymer
# Pride 2026–Postponed", "[POSTPONED] Techno Yoga", "Art class by David Reuss
# postponed", "Monotype party postponed during summer"). The row keeps its OLD
# date, so letting it through re-matches the live event on a date that will not
# happen (Ukrainian Institute 326413, run1211).
#
# Matched only in marker positions: at the start (after optional brackets,
# emphasis or "Event"), straight after a delimiter or bracket, at the very end,
# or followed by a postponement phrase ("to", "until", "due", "during",
# "indefinitely", "date"). A title that merely uses the word ("Book Talk: The
# Postponed Life") survives.
#
# Four vetoes keep real listings:
#   - the title carries the NEW day ("Drink and Draw – POSTPONED – NEW DATE
#     August 27", "POSTPONED EVENT: Story Adventures - NEW DATE: Wednesday,
#     December 23rd", "[Postponed to July 25th] Future Heads", "POSTPONED TO
#     11/4 …"): that row is the event on its new date. A year, a month or "TBA"
#     alone is not a new date ("POSTPONED to 2027", "Postponed to September.
#     Date TBD");
#   - the description gives the new day and the row is ON it ("Macy's
#     Thanksgiving Day Parade - Postponed", "…has been postponed to Saturday,
#     November 28th", dated 11-28; crawl_event 1841237). A row still on the old
#     day is dropped, or the event would show on a date that will not happen;
#   - "postponed from <date>": the rescheduled event itself;
#   - a conditional weather caveat ("Sunday June 14 | May Be Postponed").
#
# Corpus audit 2026-12-12 (all events + crawl_events names containing
# "postpon"): 56 events / 128 distinct crawl_event names. Every match is a
# notice; the kept rows are exactly the new-date, "from" and conditional ones
# plus "… No cover charge postpone for rsvps" (verb, not a marker). See
# pipeline/tests/test_bl126_junk_filter_gaps.py.
_POSTPONED_MARKER_RE = re.compile(
    r'^[\W_]*(?:event\s+)?postponed\b'
    r'|[:|\-–—(\[*]\s*(?:event\s+)?postponed\b'
    r'|\bpostponed[\W_]*$'
    r'|\bpostponed\s+(?:to|until|till|due|during|indefinitely|date|for\s+now)\b'
    r'|\b(?:has|have)\s+been\s+postponed\b|\b(?:is|are|was|were)\s+postponed\b',
    re.IGNORECASE)
_POSTPONED_MONTHS = ('jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec')
_POSTPONED_MONTH = (r'(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?'
                    r'|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?')
# A day: "Sat, Nov. 28th, 2026", "Saturday the 28th of November" or "11/28".
_POSTPONED_DAY = (
    r'(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+)?(?:the\s+)?'
    r'(?:(?P<month>' + _POSTPONED_MONTH + r')\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(?P<year>20\d\d)\b)?'
    r'|(?P<day2>\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<month2>' + _POSTPONED_MONTH + r')(?:,?\s+(?P<year2>20\d\d)\b)?'
    r'|(?P<month3>\d{1,2})/(?P<day3>\d{1,2})\b(?:/(?P<year3>(?:20)?\d\d)\b)?)')
_POSTPONED_NEW_DATE_RE = re.compile(
    r'(?:postponed\s+(?:to|until|till)|new\s+date|make[\s-]?up\s+date|re-?scheduled\s+(?:to|for))'
    r'[\s:,\-–—]*' + _POSTPONED_DAY,
    re.IGNORECASE)
# Prose has more ways to announce the new day. Nothing but the listed words may
# stand before it: "a new date to be announced and will not take place on
# October 8" names the old one. Not for titles, whose day is not compared with the
# row: "(rain date 9/27)" there can be an offer made before the postponement.
_POSTPONED_NEW_DATE_DESC_RE = re.compile(
    r'\b(?:postponed(?:\s+from\b[^;!?\n]{1,40}?)?\s+(?:to|until|till)'
    r'|(?:re-?scheduled|moved)(?:\s+from\b[^;!?\n]{1,40}?)?\s+(?:to|until|till|for|on)'
    r'|now\s+(?:be\s+)?(?:held|scheduled|taking\s+place)\s+(?:on|for)'
    r'|(?:new|make[\s-]?up|rain)\s+date)\b'
    r'[\s:,\-–—]*(?:(?:is|of|on|for|the|(?:new|make[\s-]?up|rain)\s+date)\b[\s:,\-–—]*){0,4}'
    + _POSTPONED_DAY,
    re.IGNORECASE)
_POSTPONED_KEEP_RE = re.compile(
    r'\bpostponed\s+from\b'
    r'|\b(?:may|might|could|will)\s+be\s+postponed\b|\bif\s+postponed\b',
    re.IGNORECASE)


def _is_postponed_notice(name, description=None, start_date=None):
    """True for a "POSTPONED" instance notice that carries no new date."""
    if not name or not _POSTPONED_MARKER_RE.search(name):
        return False
    if _POSTPONED_KEEP_RE.search(name) or _POSTPONED_NEW_DATE_RE.search(name):
        return False
    return not _is_on_new_date(description, start_date)


def _is_on_new_date(description, start_date):
    """True when `start_date` ("YYYY-MM-DD") is the new day the description gives."""
    try:
        row_day = datetime.strptime(start_date or '', '%Y-%m-%d')
    except ValueError:
        return False
    for match in _POSTPONED_NEW_DATE_DESC_RE.finditer(description or ''):
        found = match.groupdict()
        month = found['month'] or found['month2']
        month = _POSTPONED_MONTHS.index(month[:3].lower()) + 1 if month else int(found['month3'])
        day = int(found['day'] or found['day2'] or found['day3'])
        year = found['year'] or found['year2'] or found['year3']
        if (month, day) == (row_day.month, row_day.day) and (not year or int(year) % 100 == row_day.year % 100):
            return True
    return False


def _is_early_close_notice(name, description=None):
    """True for an early-closing operational notice ("Bookstore Closing Early")."""
    return bool(name and _EARLY_CLOSE_NAME_RE.search(name))


def _is_admin_deadline(name, description=None):
    """True for an administrative deadline row ("Last Day to ...", "... Registration Closes")."""
    return bool(name and _ADMIN_DEADLINE_NAME_RE.search(name.strip()))


def _is_maintenance_tail_block(name, description=None):
    """True for "<named room> Maintenance" when the body is blank or says closed.

    The description gate is load-bearing: "Bike Maintenance" is a real class.
    """
    if not name or not _MAINTENANCE_TAIL_NAME_RE.match(name.strip()):
        return False
    if _description_is_blank(description):
        return True
    return bool(_MAINTENANCE_CLOSED_DESC_RE.search(description or ''))


def _is_housing_corp_booking(name, description=None):
    """True for a co-op / owners-corp room booking titled with the entity name."""
    if not name or not _HOUSING_CORP_NAME_RE.match(name.strip()):
        return False
    if _HOUSING_CORP_VETO_RE.search(name):
        return False
    return _description_adds_nothing(name, description)


def _is_month_calendar_placeholder(name, description=None):
    """True for a "<Month> Calendar" listing-page row extracted as an event."""
    if not name or not _MONTH_CALENDAR_NAME_RE.search(name.strip()):
        return False
    return not _MONTH_CALENDAR_VETO_RE.search(name)


def _is_take_home_kit(name, description=None):
    """True for a take-home / grab-and-go kit distribution, not a gathering.

    Three gates: the pickup idiom in the NAME (qualified for the loose
    `take home` form), a body that EITHER names the object (kit/craft/project/
    supplies/materials, in the name or the body) OR corroborates the pickup, and
    no veto. The veto is two-tier — see the comment block above
    `_TAKE_HOME_KIT_NAME_RE` for why `join us` alone is not allowed to save a row
    that also says "while supplies last", and for the 2026-09-15 measurement
    behind the OR.
    """
    description = description or ''
    if not name or not description:
        return False
    if not _TAKE_HOME_KIT_NAME_RE.search(name):
        # Second arm (BL103): "<Month> <Name> Kit" collected at a desk.
        return bool(_KIT_TITLE_RE.search(name)
                    and _KIT_DESK_PICKUP_RE.search(description)
                    and not _TAKE_HOME_KIT_VETO_RE.search(name + ' ' + description))
    signal = (_TAKE_HOME_KIT_SIGNAL_RE.search(name)
              or _TAKE_HOME_KIT_SIGNAL_RE.search(description))
    pickup = (_TAKE_HOME_KIT_DESC_RE.search(description)
              or _TAKE_HOME_KIT_PICKUP_RE.search(description))
    if not (signal or pickup):
        # 2026-11-27: the unqualified idioms stand on their own, given a real
        # body that does not invite anyone to come ("with us at the branch").
        if not (_TAKE_HOME_KIT_IDIOM_RE.search(name)
                and not _description_is_blank(description)
                and not _TAKE_HOME_KIT_ATTEND_RE.search(description)):
            return False
    both = name + ' ' + description
    if _TAKE_HOME_KIT_VETO_RE.search(both):
        return False
    if (_TAKE_HOME_KIT_SOFT_VETO_RE.search(both)
            and not _TAKE_HOME_KIT_PICKUP_RE.search(description)):
        return False
    return True


def _is_ticket_product_package(name, description=None):
    """True for a ticketing upsell product (a package/bundle), not an event.

    See the comment block above `_TICKET_PRODUCT_NAME_RE`.
    """
    if not name or not _TICKET_PRODUCT_NAME_RE.search(name):
        return False
    description = description or ''
    if not _TICKET_PRODUCT_DESC_RE.search(description):
        return False
    return not _TICKET_PRODUCT_VETO_RE.search(name + ' ' + description)


def _sale_body_is_thin(name, description):
    """Blank, an echo of the title, or one short sentence (BL60 sample sales)."""
    if _description_adds_nothing(name, description):
        return True
    text = re.sub(r'\s+', ' ', description or '').strip()
    return (len(text) <= _SAMPLE_SALE_THIN_CHARS
            and not _SECOND_SENTENCE_RE.search(text))


def _is_retail_sale_window(name, description=None):
    """True for a shop's discount/markdown window published as a dated event.

    See the comment block above `_SALE_WINDOW_SELF_NAME_RE`, including why a
    bare `sale` gate was measured and refuted.
    """
    if not name:
        return False
    description = description or ''
    if _ATTENDABLE_OCCASION_NAME_RE.search(name):
        return False
    if _SALE_WINDOW_VETO_RE.search(name + ' ' + description):
        return False
    if _SALE_WINDOW_SELF_NAME_RE.search(name):
        return True
    if _SAMPLE_SALE_NAME_RE.search(name) and _sale_body_is_thin(name, description):
        return True
    return bool(_SALE_WINDOW_OFFER_NAME_RE.search(name)
                and description
                and _SALE_WINDOW_OFFER_DESC_RE.search(description))


def _is_instore_giveaway(name, description=None):
    """True for a shop/café freebie mechanic or gift-with-purchase offer.

    See the comment block above `_INSTORE_GIVEAWAY_MECHANIC_RE`.
    """
    description = description or ''
    both = name + ' ' + description
    if _INSTORE_PROMO_VETO_RE.search(both):
        return False
    if _GIFT_WITH_PURCHASE_RE.search(both):
        return True
    return bool(_INSTORE_GIVEAWAY_MECHANIC_RE.search(description)
                and _INSTORE_GIVEAWAY_ITEM_RE.search(description))


def _is_retail_personalization(name, description=None):
    """True for a shop's monogramming/personalization service row."""
    both = name + ' ' + (description or '')
    return bool(_RETAIL_PERSONALIZATION_RE.search(both)
                and not _RETAIL_PERSONALIZATION_VETO_RE.search(both))


def _is_food_holiday_promo(name, description=None):
    """True for a "National <food/drink> Day" restaurant marketing post."""
    if not name or not _FOOD_HOLIDAY_NAME_RE.match(name):
        return False
    if not _FOOD_HOLIDAY_DESC_RE.search(description or ''):
        return False
    return not _FOOD_HOLIDAY_VETO_RE.search(name + ' ' + (description or ''))


# ---------------------------------------------------------------------------
# The non-event junk filter is a table of rules, evaluated by `_junk_rule_fires`.
# Every rule answers "this row is unmistakable junk"; none can veto another,
# so the table is an OR and row order carries no meaning (the first hit is the
# one reported). A row is either a declarative regex rule —
#
#   name        patterns the NAME must satisfy (all of them), each with how to
#               apply it: 'search' | 'match' | 'fullmatch'
#   strip_name  apply the name patterns to name.strip()
#   desc_mode   what the DESCRIPTION must be: 'any' (not consulted),
#               'blank' (_description_is_blank), 'adds_nothing'
#               (_description_adds_nothing — the feed echoes the title into the
#               body), or 'present' (non-empty; the row needs a body to read)
#   desc        a pattern the description must satisfy (implies 'present')
#   vetoes      patterns that must NOT hit, each over 'name', 'desc' or 'both'
#               (name + ' ' + description)
#
# — or a bespoke predicate `pred(name, description, location, sublocation, start_date)` for
# the shapes a regex triple can't express (still gated by desc_mode).
#
# High precision by design; anything fuzzier belongs in
# scripts/find_review_candidates.py for human review.
# ---------------------------------------------------------------------------

class _JunkRule:
    __slots__ = ('label', 'name', 'strip_name', 'desc_mode', 'desc', 'vetoes', 'pred')

    def __init__(self, label, name=(), how='search', strip_name=False,
                 desc_mode='any', desc=None, vetoes=(), pred=None):
        self.label = label
        # `name` may be one pattern (applied with `how`) or a tuple of
        # (pattern, how) pairs when a rule needs several name conditions.
        if name and not isinstance(name, tuple):
            name = ((name, how),)
        self.name = tuple(name)
        self.strip_name = strip_name
        self.desc_mode = 'present' if (desc is not None and desc_mode == 'any') else desc_mode
        self.desc = desc
        self.vetoes = tuple(vetoes)
        self.pred = pred


def _junk_rule_fires(rule, name, description, location, sublocation, start_date):
    if rule.desc_mode == 'present' and not description:
        return False
    if rule.desc_mode == 'blank' and not _description_is_blank(description):
        return False
    if rule.desc_mode == 'adds_nothing' and not _description_adds_nothing(name, description):
        return False
    if rule.pred is not None:
        return bool(rule.pred(name, description, location, sublocation, start_date))
    subject = name.strip() if rule.strip_name else name
    for pattern, how in rule.name:
        if not getattr(pattern, how)(subject):
            return False
    if rule.desc is not None and not rule.desc.search(description):
        return False
    for pattern, on in rule.vetoes:
        text = name if on == 'name' else description if on == 'desc' else name + ' ' + description
        if pattern.search(text):
            return False
    return True


def _pred(fn):
    """Adapt a (name, description) helper to the five-argument pred signature."""
    return lambda name, description, location, sublocation, start_date: fn(name, description)


_JUNK_RULES = (
    # Curated name-only patterns: closures, calls for submissions/grants, venue
    # rentals, season passes, cinema showtime placeholders, fundraising
    # campaigns, info-booth listings, … (see _NON_EVENT_NAME_PATTERNS).
    _JunkRule('non_event_name', _NON_EVENT_NAME_RE),
    _JunkRule('giving_tuesday_appeal', _GIVING_TUESDAY_NAME_RE, how='fullmatch',
              desc=_GIVING_APPEAL_RE, vetoes=((_GIVING_GATHERING_RE, 'desc'),)),
    # Holiday closure notice ("Memorial Day-Closed", "Labor Day Holiday").
    # Fires on the name alone: these carry no description worth reading, and the
    # required closure cue is what makes it safe. See the regex comment.
    _JunkRule('holiday_closure', _HOLIDAY_CLOSURE_NAME_RE, how='match', strip_name=True),
    # Private venue buyout leaking off a room-booking calendar. The signal is the
    # sublocation; the blank description keeps a real described event safe.
    _JunkRule('private_buyout_sublocation', desc_mode='blank',
              pred=lambda n, d, loc, sub, start: bool(sub and _PRIVATE_BOOKING_SUBLOC_RE.search(sub))),
    # Bare generic name with no description at all -> placeholder junk.
    _JunkRule('bare_generic_name', _BARE_GENERIC_NAME_RE, how='fullmatch', strip_name=True,
              desc_mode='blank'),
    # Placeholder "Untitled <format> (<venue>)" screening rows.
    _JunkRule('untitled_placeholder', _UNTITLED_PLACEHOLDER_NAME_RE, how='match', desc_mode='blank'),
    # "<generic place> #<number>", no description, no venue -> a scheduled slot
    # whose details have not been published yet.
    _JunkRule('serial_placeholder',
              pred=lambda n, d, loc, sub, start: _is_serial_placeholder(n, d, loc)),
    # Library room-booking placeholder. Uses `adds_nothing` rather than `blank`:
    # these feeds echo the title into the body.
    _JunkRule('room_reservation', pred=_pred(_is_room_reservation)),
    # Room-booking-calendar shapes (block 5): private bookings, staff-only
    # blocks, bare private occasions, maintenance blocks, bare "No <program>"
    # notices and seasonal hours notices. All fire with or without a
    # description — a blank body IS the corroboration for most of them.
    _JunkRule('private_booking_name', pred=_pred(_is_private_booking_name)),
    # Tentative shared-calendar HOLD ("HOLD: Synth Night", "Hold-Peggy Belles").
    # Name-only by design: the prefix is the booker's own "not confirmed" marker,
    # and these rows carry a real-looking body as often as a blank one.
    _JunkRule('hold_placeholder', _HOLD_PLACEHOLDER_NAME_RE, how='match'),
    _JunkRule('staff_only_block', _STAFF_ONLY_BLOCK_NAME_RE),
    _JunkRule('private_occasion', _PRIVATE_OCCASION_NAME_RE, how='match', desc_mode='adds_nothing'),
    _JunkRule('maintenance_block', _MAINTENANCE_BLOCK_NAME_RE, how='match'),
    # Staff prep block ("… Craft Setup"). The blank/echo body is the second gate
    # — a described "… Set-Up" is a class or a volunteer shift, not a prep hold.
    _JunkRule('setup_block', _SETUP_BLOCK_NAME_RE, desc_mode='adds_nothing'),
    _JunkRule('no_program_notice', _NO_PROGRAM_NAME_RE, how='match', desc_mode='adds_nothing'),
    _JunkRule('seasonal_hours_notice', pred=_pred(_is_seasonal_hours_notice)),
    # A venue's own "Open Hours" listing ("Open Hours 10AM-4PM", "Old Stone
    # House: Open Hours", "Open Hours at the Environmental Education Center").
    # Name-only; programs, exhibitions and audiences named in it are spared.
    _JunkRule('open_hours_listing', pred=_pred(_is_open_hours_listing)),
    # An outside organization's room booking, titled with the org's own name
    # ("Historical Society", "Saddle River Valley Lions Club"). Requires a body
    # that adds nothing, so a described program the org hosts survives.
    _JunkRule('org_room_booking', pred=_pred(_is_org_room_booking)),
    # (5i/5j) Operational notices and housing-corp room bookings — see the regex
    # block above for the corpus counts behind each of these gates.
    _JunkRule('early_close_notice', pred=_pred(_is_early_close_notice)),
    # (5k) Library "NO <Program>" skipped-session notice with no body.
    _JunkRule('no_prefix_cancellation', pred=_pred(_is_no_prefix_cancellation)),
    # (5k') "CANCELLED <Program>" with only a space after the marker; brand
    # titles ("Canceled Comedy") are vetoed inside the predicate.
    _JunkRule('cancelled_space_prefix', pred=_pred(_is_cancelled_space_prefix)),
    # (5k''') "<Program> CANCELLED" upper-case suffix with no delimiter.
    _JunkRule('cancelled_caps_suffix', pred=_pred(_is_cancelled_caps_suffix)),
    # (5k'') "POSTPONED" instance notices; a title carrying its new day survives,
    # and so does a row on the new day its description gives.
    _JunkRule('postponed_notice',
              pred=lambda n, d, loc, sub, start: _is_postponed_notice(n, d, start)),
    _JunkRule('admin_deadline', pred=_pred(_is_admin_deadline)),
    _JunkRule('maintenance_tail_block', pred=_pred(_is_maintenance_tail_block)),
    _JunkRule('housing_corp_booking', pred=_pred(_is_housing_corp_booking)),
    # (5l) Exhibit teardown logistics ("Exhibit removal - <artist>", "Art
    # Pickup"). Name-only — these rows often carry a real sentence about the
    # move — while the ambiguous installation half needs a blank/echo body.
    _JunkRule('art_teardown', _ART_TEARDOWN_NAME_RE),
    _JunkRule('art_install', _ART_INSTALL_NAME_RE, desc_mode='adds_nothing'),
    # (5m) A room inside a venue, published as an event ("Front Bar @ GP
    # Midtown"). The whole-name anchor plus the blank/echo body are what keep
    # real series held in that room alive.
    _JunkRule('venue_space_name', _VENUE_SPACE_NAME_RE, how='match', desc_mode='adds_nothing'),
    # "<Month> Calendar" listing-page placeholder ("The Stone at The New School:
    # September Calendar", "Bronx Community Board 11 Calendar - April 2026").
    # Name-only by design — the body is venue boilerplate either way.
    _JunkRule('month_calendar_placeholder', pred=_pred(_is_month_calendar_placeholder)),
    # "National <food/drink> Day" restaurant marketing post. Two signals plus a
    # veto — a bare marker with no body stays editorial, per the 2026-07-27
    # refutation. `_is_food_holiday_promo` requires a description of its own.
    _JunkRule('food_holiday_promo', pred=_pred(_is_food_holiday_promo)),
    # A shop's discount/markdown window published as a dated row ("Storewide
    # Sale!", "30% off Used Books", "Member Shopping Days", "Valentino Sample
    # Sale - Up to 80% Off"). Sibling of the two promo arms around it; the
    # self-describing half is name-only on purpose (the live MoMA row has no
    # body at all). See `_SALE_WINDOW_SELF_NAME_RE` for the refuted `sale` gate.
    _JunkRule('retail_sale_window', pred=_pred(_is_retail_sale_window)),
    # BL60: a café/shop freebie mechanic ("first 50 guests receive a
    # complimentary latte", a sticker under the cup) or gift-with-purchase, and
    # a shop's monogramming/personalization station. Programming words veto.
    _JunkRule('instore_giveaway', pred=_pred(_is_instore_giveaway)),
    _JunkRule('retail_personalization', pred=_pred(_is_retail_personalization)),
    # "<program> Ends!" deadline notice: the blank/echo-body half …
    _JunkRule('program_deadline_bare', _PROGRAM_DEADLINE_NAME_RE, desc_mode='adds_nothing',
              vetoes=((_PROGRAM_DEADLINE_VETO_RE, 'both'),)),
    # … and the deadline-language half ("Summer Reading Ends!" with a
    # submit-your-logs body).
    _JunkRule('program_deadline_desc', _PROGRAM_DEADLINE_NAME_RE, desc=_PROGRAM_DEADLINE_DESC_RE,
              vetoes=((_PROGRAM_DEADLINE_VETO_RE, 'both'),)),
    # Opening-hours notice ("Library open 9 AM - 5 PM"). Fires with or without a
    # description — the body is normally a restatement of the hours.
    _JunkRule('hours_notice', pred=_pred(_is_hours_notice)),
    # Delayed/late opening notice ("Delayed Opening - Staff Development").
    _JunkRule('delayed_opening_notice', pred=_pred(_is_delayed_opening_notice)),
    # Facility-closure notice ("Hendricks Field Golf Course Closed"). Fires with
    # or without a description — the blank body IS the corroboration here.
    _JunkRule('closure_notice', pred=_pred(_is_closure_notice)),
    # Academic/registrar calendar milestone (add/drop deadline, term start, exam
    # period). These rows are usually description-less.
    _JunkRule('academic_milestone', _ACADEMIC_MILESTONE_NAME_RE,
              vetoes=((_ACADEMIC_ATTENDABLE_VETO_RE, 'name'),)),
    # SEO / affiliate listicle spam ("Allstate Insurance Quick Pay — Fastest Bill
    # Pay Method Available 2026").
    _JunkRule('seo_listicle_spam', pred=_pred(_is_seo_listicle_spam)),
    # Members-only programming ("Members-Only Tour: …", "… | MEMBERS ONLY").
    # Name-only: the title is the venue's own access notice. The veto spares
    # events AT a venue named "Members Only".
    _JunkRule('members_only', _MEMBERS_ONLY_NAME_RE,
              vetoes=((_MEMBERS_ONLY_VENUE_VETO_RE, 'name'),)),
    _JunkRule('member_preview_access', _MEMBER_PREVIEW_NAME_RE,
              desc=_MEMBER_PREVIEW_ACCESS_RE,
              vetoes=((_MEMBER_PREVIEW_PUBLIC_VETO_RE, 'both'),)),
    # Supporter-only sessions ("Donor Rehearsal: …", "Patron Exclusive: …",
    # "Patrons-only Preview"). Name-only; the veto spares a library's patrons.
    _JunkRule('supporter_only', _SUPPORTER_ONLY_NAME_RE,
              vetoes=((_SUPPORTER_ONLY_VETO_RE, 'name'),)),
    # Enrolled-student academic orientation, literal-phrase arm ("New Student
    # Orientation") …
    _JunkRule('student_orientation', _STUDENT_ORIENTATION_NAME_RE),
    # … and the desc-corroborated arm: a name lacking the literal phrase whose
    # body names the student audience ("A welcome and orientation day for MFA …
    # students", e207565).
    _JunkRule('student_orientation_desc', _ORIENTATION_NAME_RE, desc=_STUDENT_AUDIENCE_DESC_RE,
              vetoes=((_ORIENTATION_PUBLIC_VETO_RE, 'both'),)),
    # Childcare amenity (BL26): a title of nothing but nursery/childcare words,
    # plus a blank body, during-another-activity framing, or (bare title) no
    # course language. See `_is_childcare_amenity`.
    _JunkRule('childcare_amenity', pred=_pred(_is_childcare_amenity)),
    # Book/media donation drop-off window (BL26): the title says donation /
    # drop-off, or the body says gently-used books are accepted. See
    # `_is_book_donation_window`.
    _JunkRule('book_donation_window', pred=_pred(_is_book_donation_window)),
    # --- rules below need a description to read ---
    # "On this Day:" archival post narrating a past anniversary, not a gathering.
    _JunkRule('archival_on_this_day', _ARCHIVAL_ON_THIS_DAY_NAME_RE, how='match',
              desc=_ARCHIVAL_HISTORICAL_DESC_RE, vetoes=((_ARCHIVAL_GATHERING_VETO_RE, 'desc'),)),
    _JunkRule('past_event_recording', _PAST_RECORDING_NAME_RE, how='match',
              desc=_PAST_RECORDING_DESC_RE),
    _JunkRule('menu_special', _MENU_SPECIAL_NAME_RE, how='match', desc=_MENU_SPECIAL_DESC_RE,
              vetoes=((_MENU_SPECIAL_VETO_RE, 'desc'),)),
    # Take-home / grab-and-go / take-n-make kit distribution — a pickup, not a
    # gathering.
    _JunkRule('take_home_kit', desc_mode='present', pred=_pred(_is_take_home_kit)),
    # Ticketing upsell product ("VIP & Date Night Packages", "… Experience
    # Bundle") — a thing you buy, not a thing you attend.
    _JunkRule('ticket_product_package', desc_mode='present', pred=_pred(_is_ticket_product_package)),
    _JunkRule('submission_contest', _SUBMISSION_CONTEST_NAME_RE, desc=_SUBMISSION_CALL_DESC_RE,
              vetoes=((_ATTENDABLE_CONTEST_NAME_RE, 'name'),)),
    _JunkRule('application_call', desc=_APPLICATION_CALL_DESC_RE,
              vetoes=((_ATTENDABLE_OCCASION_NAME_RE, 'name'),)),
    # Open call titled as a contest/challenge -- an entry you send in, nothing to
    # attend. Broad name gate, three submission-shape gates. See the block above
    # for why gate 3 keeps the `Self-Paced Challenge` event type out of it.
    _JunkRule('open_call_contest', _OPEN_CALL_CONTEST_NAME_RE, desc=_OPEN_CALL_DESC_RE,
              vetoes=((_ATTENDABLE_CONTEST_NAME_RE, 'name'),
                      (_ATTENDABLE_OCCASION_NAME_RE, 'name'),
                      (_CONTEST_ATTENDANCE_DESC_RE, 'desc'))),
    # Chain-wide / nationwide marketing promotion -- the body says the offer runs
    # at every branch, so nothing is programmed at this venue on this date.
    _JunkRule('chainwide_promo', desc=_CHAINWIDE_PROMO_DESC_RE, desc_mode='present',
              pred=lambda n, d, loc, sub, start: bool(
                  _CHAINWIDE_PROMO_DESC_RE.search(d)
                  and _PROMO_OFFER_DESC_RE.search(d)
                  and not _ATTENDABLE_OCCASION_NAME_RE.search(n)
                  and not _RENTAL_PREFIX_NAME_RE.search(n)
                  and not _CHAINWIDE_PROMO_VETO_RE.search(d))),
    # The body says, in the venue's own words, that this occasion is not open
    # to the public — enough on its own; see `_is_not_public_notice`.
    _JunkRule('not_public_notice', desc_mode='present', pred=_pred(_is_not_public_notice)),
    # One-on-one help desks and card-member-only occasions (BL26); see the
    # regex blocks above `_is_not_public_notice` for the measurements.
    _JunkRule('one_on_one_service_desk', desc_mode='present', pred=_pred(_is_one_on_one_service_desk)),
    _JunkRule('card_member_exclusive', desc_mode='present', pred=_pred(_is_card_member_exclusive)),
    _JunkRule('private_booking_desc', (( _PRIVATE_BOOKING_DESC_RE, 'search'),), desc_mode='present',
              pred=lambda n, d, loc, sub, start: bool(_PRIVATE_BOOKING_DESC_RE.search(d)
                                                      and _NOT_PUBLIC_DESC_RE.search(d))),
    _JunkRule('info_booth', _BOOTH_NAME_RE, desc=_BOOTH_MARKETING_DESC_RE),
    _JunkRule('congregate_meal', desc=_CONGREGATE_MEAL_DESC_RE,
              vetoes=((_MEAL_ATTENDABLE_NAME_RE, 'name'), (_MEAL_REAL_EVENT_DESC_RE, 'desc'))),
    _JunkRule('attraction_listing', desc_mode='present',
              pred=lambda n, d, loc, sub, start: bool(_ATTRACTION_DESC_RE.search(d)
                                                      and _ATTRACTION_VISIT_RE.search(d)
                                                      and not _ATTRACTION_NAME_VETO_RE.search(n))),
    _JunkRule('holiday_marker_closure', _HOLIDAY_MARKER_NAME_RE, desc=_CLOSURE_OBSERVANCE_DESC_RE,
              vetoes=((_HOLIDAY_ATTENDABLE_DESC_VETO_RE, 'desc'),)),
    _JunkRule('holiday_open_notice',
              ((_HOLIDAY_OPEN_NOTICE_NAME_RE, 'search'), (_HOLIDAY_NAME_ANYWHERE_RE, 'search')),
              desc=_CLOSURE_OBSERVANCE_DESC_RE,
              vetoes=((_HOLIDAY_ATTENDABLE_DESC_VETO_RE, 'both'),)),
    _JunkRule('drink_promo', _DRINK_PROMO_NAME_RE, desc=_PROMO_SPECIAL_DESC_RE,
              vetoes=((_PROMO_ATTENDABLE_VETO_RE, 'both'),)),
    # Buy-one-get-one ticket promotion whose body IS the offer.
    _JunkRule('bogo_offer', desc=_BOGO_OFFER_DESC_RE, vetoes=((_BOGO_ATTENDABLE_VETO_RE, 'desc'),
                                                             (_PROMO_ONLY_VETO_RE, 'name'))),
    # A row titled by a discount offer whose body is only that offer (fix1214).
    _JunkRule('discount_offer_listing', desc_mode='present',
              pred=_pred(_is_discount_offer_listing)),
    # A venue's standing daily happy hour, published as a dated row.
    _JunkRule('standing_happy_hour', desc_mode='present', pred=_pred(_is_standing_happy_hour)),
    _JunkRule('retail_promo', _RETAIL_PROMO_NAME_RE, desc=_RETAIL_PROMO_DESC_RE),
    # BL116: promotions with no gathering -- a tourism board's deal week, a
    # "bundle of offers", a shop-for-charity purchase window. See
    # `_DEAL_WEEK_NAME_RE` for the measurements and what is deliberately kept.
    _JunkRule('deal_week_umbrella', _DEAL_WEEK_NAME_RE, how='fullmatch', strip_name=True),
    _JunkRule('offer_bundle', desc=_OFFER_BUNDLE_DESC_RE,
              vetoes=((_PROMO_ONLY_VETO_RE, 'both'),)),
    _JunkRule('purchase_donation_promo', desc=_PURCHASE_DONATION_DESC_RE,
              vetoes=((_PROMO_ONLY_VETO_RE, 'both'),)),
    _JunkRule('reopening_notice', _REOPENING_NAME_RE, desc=_REOPENING_DESC_RE,
              vetoes=((_REOPENING_NAME_VETO_RE, 'name'),)),
)


def normalize_registration_status(name):
    """Preserve closed enrollment as a suffix on a named program, not cancellation.

    Require the explicit colon-delimited status used by calendar program cards.
    Bare registration notices and opening/deadline announcements stay unchanged
    and still go through the ordinary non-event filters.
    """
    match = re.match(r'^\s*registration\s+closed\s*:\s*(\S.*?)\s*$', name or '', re.I)
    if not match:
        return name
    title = match.group(1)
    if re.search(r'\(registration\s+closed\)\s*$', title, re.I):
        return title
    return f'{title} (Registration Closed)'


# A trailing "(Show #N)" numbers one SHOWING of an event, like a date or a
# clock time: TV Eye's "Rising Stars Music School 2026 Winter Showcase (Show
# #1)" / "(Show #2)" are two showings of one event, and the merged event kept
# the "#1" name while it held both (318832; BL25, 2026-11-17). Only the
# bracketed form, optionally followed by the showing's own date/time, is a
# showing label. "Another Rap Show #19", "PSFC Performance Series: Show #19",
# "Nutcracker Show 2" and "(Show #2: Jazz Ensemble)" name episodes or
# programs and keep their numbers.
_SHOWING_ORDINAL_SUFFIX_RE = re.compile(
    r'\s*[(\[]\s*show\s*(?:#|no\.?\s*)?\s*\d{1,2}'
    r'(?:\s*[-–—,]\s*(?:[-–—,/:.\s\d]|[ap]\.?m\b\.?)*)?\s*[)\]]\s*$',
    re.IGNORECASE)


def strip_showing_ordinal(name):
    """Drop a trailing "(Show #N)" showing label from an event name."""
    if not name:
        return name
    stripped = _SHOWING_ORDINAL_SUFFIX_RE.sub('', name)
    return stripped if stripped.strip() else name


def which_junk_rule(name, description=None, location=None, sublocation=None, start_date=None):
    """Label of the first `_JUNK_RULES` row that fires, or None.

    `start_date` ("YYYY-MM-DD") is read by the postponed rule only, which without
    it drops a notice whose new day is in the description alone.
    """
    if not name:
        return None
    name = normalize_registration_status(name)
    description = description or ''
    for rule in _JUNK_RULES:
        if _junk_rule_fires(rule, name, description, location, sublocation, start_date):
            return rule.label
    return None


def is_obvious_non_event(name, description=None, location=None, sublocation=None):
    """Return True if the event is an unmistakable non-event.

    Covers closures, calls for submissions/grants, venue rentals, season-pass
    listings, cinema showtime placeholders, SEO spam, fundraising campaigns,
    submission-call contests, festival info-booth listings, childcare-amenity
    listings, book-donation drop-off windows, senior-center congregate-meal menus, registration-window
    announcements, academic/registrar calendar milestones (add/drop deadlines,
    term start dates, exam periods), take-home/grab-and-go kit distributions,
    program-deadline notices, room-booking-calendar shapes (private bookings,
    staff-only blocks, private life occasions, maintenance blocks, bare
    "No <program>" notices, seasonal hours notices, a venue's own "Open Hours"
    listings, tentative shared-calendar
    HOLD placeholders, outside-organization
    bookings titled with the org's own name), holiday CLOSURE notices,
    private venue buyouts, month-calendar listing
    placeholders, "National <food/drink> Day" restaurant promos, retail
    discount windows (storewide/member-shopping/percent-off/sample sales),
    promotion-only listings (tourism deal weeks, offer bundles,
    percent-of-your-purchases donation windows),
    café/shop in-store giveaways and gift-with-purchase offers, monogramming/
    personalization stations,
    ticketing upsell products (packages/bundles), serial "<place> #<n>" placeholders,
    and bare generic placeholder names — the kinds of rows that
    should never reach the map. High precision by design; anything fuzzier
    belongs in scripts/find_review_candidates.py for human review.

    Most patterns match on the name alone; a few ambiguous categories
    (contests, booths, congregate meals) also require corroborating
    description language and never fire when the description is missing.
    Childcare amenities are the reverse: a bare nursery/childcare title fires
    unless the body describes a course. `location` is optional and read by exactly one rule -- the serial
    placeholder rule, which needs it to tell an unannounced run number from the
    same run number once its start venue is published. Omitting it reads as
    "no venue", which is what an absent location means.

    `sublocation` is likewise optional and read by exactly one rule -- the
    private-buyout rule, where the booking signal lives in the sublocation
    ("Venue Buyout") rather than the name, which is whatever the booker typed.
    That rule additionally requires a blank description, so omitting the
    argument only ever makes the filter more permissive, never less.
    The rules themselves live in `_JUNK_RULES`.
    """
    return which_junk_rule(name, description, location, sublocation) is not None


# Signed-media CDN hosts (Instagram/Facebook photo delivery). The Instagram/picnob
# path sometimes hands us the post's *image* URL instead of the post permalink; those
# carry an expiring signature and 404 within weeks, so the event silently loses its
# only link. Same family as the relative-URL bug below, but time-delayed.
_SIGNED_CDN_HOST_RE = re.compile(
    r'(^|\.)(cdninstagram\.com|fbcdn\.net|fbsbx\.com)$', re.I)


def is_signed_cdn_url(url):
    """True for expiring signed-CDN media URLs, which are never event pages."""
    try:
        host = (urllib.parse.urlparse(url or '').hostname or '').lower()
    except ValueError:
        return False
    if not host:
        return False
    if _SIGNED_CDN_HOST_RE.search(host):
        return True
    # Meta's edge nodes are always a first label of `scontent` / `scontent-<pop>`;
    # matched separately so a future signed host on a new apex is still caught.
    label = host.split('.')[0]
    return label == 'scontent' or label.startswith('scontent-')


def absolutize_url(url, source_url):
    """Resolve an extracted event URL against the page it was extracted from.

    Gemini returns the href as written in the markup, so site-root paths
    ("/events/2026/05/27/ranger-tot-time") and Luma's bare event slugs ("b8mc6adj") arrive
    relative. Nothing downstream fixes them: they are stored verbatim, the exporter counts
    them as a URL, and the frontend's Utils.isValidUrl (http/https only) then skips them —
    so the event publishes with no link at all. A 2026-07-25 sweep found 2,688 such rows on
    601 live events, 175 of which had no other URL.

    Returns '' when no absolute URL can be formed, so the caller can drop it rather than
    store a link that cannot work.

    Also folds platform alias hosts to one spelling (`site_profiles.canonicalize_url`,
    e.g. `lu.ma` -> `luma.com`) so one event page has one spelling everywhere downstream.
    """
    url = (url or '').strip()
    if not url:
        return ''
    if is_signed_cdn_url(url):
        return ''  # expiring image CDN link, not an event page
    # "http://https://real.url" — a scheme glued onto an already-absolute URL.
    doubled = re.match(r'^https?://(https?://.+)$', url, re.I)
    if doubled:
        return site_profiles.canonicalize_url(doubled.group(1))
    if re.match(r'^https?://', url, re.I):
        return site_profiles.canonicalize_url(url)
    if url.startswith('//'):
        scheme = urllib.parse.urlparse(source_url or '').scheme or 'https'
        return site_profiles.canonicalize_url(f'{scheme}:{url}')
    if re.match(r'^[a-z][a-z0-9+.-]*:', url, re.I):
        return ''  # mailto:, tel:, javascript: — not an event page
    if not source_url:
        return ''
    # A platform may resolve relative refs its own way (Luma's bare event slugs
    # are site-global, not relative to the calendar path they were listed on).
    resolved = site_profiles.absolutize_relative(url, source_url)
    if resolved:
        return resolved
    resolved = urllib.parse.urljoin(source_url, url)
    if is_signed_cdn_url(resolved):
        return ''
    if not re.match(r'^https?://', resolved, re.I):
        return ''
    return site_profiles.canonicalize_url(resolved)


_SOURCE_MIDNIGHT_RE = re.compile(r'(?<!\d)12\s*am\b', re.IGNORECASE)


def _sanity_check_end_time(start_time, end_time, source_text):
    """Fix '12pm' (noon) end_time when context implies midnight close.

    Gemini occasionally emits '12am' (midnight) as '12pm' (noon). Two cheap
    heuristics catch the common cases:

    1. PM start with 12pm end is impossible — '7pm-12pm' would mean going
       backward through noon, so flip to 12am unconditionally.
    2. AM start with 12pm end is usually noon — but if the source text
       explicitly mentions '12am', the extractor probably misread it.

    Inputs are canonicalized internally; the original end_time is returned
    when nothing matches, so the caller's idempotency contract is preserved.
    """
    if _standardize_time(end_time) != '12pm':
        return end_time
    std_st = _standardize_time(start_time)
    m = _TWELVE_HOUR_RE.match(std_st)
    if m and m.group(3) == 'pm' and 1 <= int(m.group(1)) <= 11:
        return '12am'
    if source_text and _SOURCE_MIDNIGHT_RE.search(source_text):
        return '12am'
    return end_time


# =============================================================================
# Event Grouping
# =============================================================================

def unescape_event_name(name):
    """Decode HTML entities in an extracted event name, case-insensitively.

    Plain `html.unescape` is not enough here because named entities are
    case-sensitive (`&Euml;` is valid, `&EUML;` is not) and many sources publish
    their listings in ALL CAPS — Knitting Factory's feed yields
    `SYT&EUML;, VON STEARNS` and `LA S&EACUTE;CURIT&EACUTE;, YUVEES`, which
    `html.unescape` leaves untouched and `normalize_event_name_caps` then
    title-cases into the entity-bearing names that show up in `events.name`.
    Any entity left standing after the strict pass is retried lowercased, then
    capitalized; the letter's own case does not survive the title-casing
    downstream anyway. A bare "&" (as in "Arts & Crafts") never matches.

    A decoded tag is dropped like a literal one: `sanitize_text` ran before,
    but only this decoder accepts an entity without its semicolon ("&ltimg").
    """
    decoded = _decode_name_entities(name)
    text = _strip_tags(decoded)
    return decoded if text == decoded else ' '.join(text.split())


def _decode_name_entities(name):
    decoded = html.unescape(name)
    if '&' not in decoded:
        return decoded

    def _resolve(match):
        token = match.group(0)
        body = match.group(1)
        for variant in (f'&{body.lower()};', f'&{body.capitalize()};'):
            out = html.unescape(variant)
            if out != variant:
                return out
        return token

    return _HTML_ENTITY_RE.sub(_resolve, decoded)


def normalize_event_name_caps(event_name):
    """Normalizes mostly-caps event names to title case with smart rules.

    Handles: connecting words, apostrophes, Roman numerals, ordinals,
    two-letter acronyms, film sizes, and w/ prefix.
    Returns the name unchanged if it's not mostly-caps or too short.
    """
    alpha_chars = [char for char in event_name if char.isalpha()]
    if not alpha_chars or len(event_name) <= 5:
        return event_name
    num_upper = sum(1 for char in alpha_chars if char.isupper())
    if (num_upper / len(alpha_chars)) <= 0.5:
        return event_name

    # Find two-letter acronyms before title casing (excluding common words)
    common_words = {'OF', 'OR', 'IN', 'AT', 'ON', 'TO', 'BY', 'AN', 'AS', 'IF', 'SO', 'UP', 'WE', 'NO', 'BE', 'DO', 'GO', 'HE', 'IT', 'ME', 'MY', 'US'}
    two_letter_acronyms = {m for m in re.findall(r'\b([A-Z]{2})\b', event_name) if m not in common_words}

    event_name = event_name.title()
    # Lowercase any letter after apostrophe at word boundary (handles 's, 't, 'd, 've, 'll, etc.)
    event_name = re.sub(r"['\u2018\u2019\u02BC]([A-Z])\b", lambda m: "'" + m.group(1).lower(), event_name)
    event_name = re.sub(r'(?<!^)\b(A|And|Of|The|Or|In|At|On|For|To|With|From|By)\b(?!\.)',
                       lambda m: m.group(1).lower(), event_name)
    event_name = re.sub(r'\bW/', r'w/', event_name)
    event_name = re.sub(r'\b(I|Ii|Iii|Iv|V|Vi|Vii|Viii|Ix|X|Xi|Xii)\b',
                       lambda m: m.group(1).upper(), event_name)
    event_name = re.sub(r'\b(35|65|70)Mm\b', r'\1mm', event_name)
    event_name = re.sub(r'(\d+)(St|Nd|Rd|Th)\b',
                       lambda m: m.group(1) + m.group(2).lower(), event_name)
    event_name = re.sub(r'\b([BCDFGHJKLMNPQRSTVWXYZ])([bcdfghjklmnpqrstvwxyz])\b',
                       lambda m: m.group(0).upper(), event_name)
    # Restore two-letter acronyms that contained vowels
    for acronym in two_letter_acronyms:
        event_name = re.sub(r'\b' + acronym.title() + r'\b', acronym, event_name)

    return event_name


def _grouping_norm(name):
    no_punct = re.sub(r'[^\w\s]', '', (name or '').replace('_', '').strip().lower())
    return re.sub(r'\s+', ' ', no_punct).strip()


_ROMAN_I_TO_X = r'(?:ix|iv|v?i{1,3}|v|x)'
_SEQUENCE_MARKER_TAIL_RE = re.compile(
    r'(?:part|level|book|session)\s+(?:\d{1,2}|' + _ROMAN_I_TO_X + r'|one|two|three|four|five)'
    r'|\d{1,2}|(' + _ROMAN_I_TO_X + r')')


def _trailing_sequence_marker_only(left, right):
    """BL25 A1: one title is the other plus only a trailing sequence marker.

    "Animation Fundamentals" vs "Animation Fundamentals II" (w2439, cr 134373):
    the gcal feed lists the bare course name without a URL, and the
    containment branch let it absorb every URL-less "…II" date and then the
    "…I" row's URL — 14 rows became 2 groups and II's six dates landed on the
    I event. A Roman numeral I–X, a 1–2 digit number, or "Part / Level / Book /
    Session N" after the full shorter title names a different course level or
    sequel. Complements `trailing_roman_ordinal_mismatch`, which needs a
    numeral on both sides. A bare Roman numeral must be uppercase in the raw
    title ("Party X", not "… with x"); a four-digit year is not a marker.
    """
    a, b = _grouping_norm(left), _grouping_norm(right)
    if len(a) == len(b):
        return False
    (short, _), (long_norm, long_raw) = sorted(((a, left), (b, right)), key=lambda p: len(p[0]))
    if not short or not long_norm.startswith(short + ' '):
        return False
    match = _SEQUENCE_MARKER_TAIL_RE.fullmatch(long_norm[len(short) + 1:])
    if not match:
        return False
    if match[1]:
        return bool(re.search(r'(?<!\w)' + match[1].upper() + r'\W*$', long_raw or ''))
    return True


_DELIVERY_FILLER_RE = re.compile(
    r'\b(?:online|virtual(?:ly)?|zoom|webinars?|live\s*stream(?:ed|ing)?|'
    r'livestream(?:ed|ing)?|streaming|remote(?:ly)?|microsoft|ms|teams|google|'
    r'meet|webex|hangouts?|via|on|events?|only|platform|meetings?|sessions?|links?)\b')


def _delivery_only_location(location):
    """BL25 A2: the location string is only a delivery label ("Online",
    "Zoom", "Virtual Event", "Livestream") and names no physical place.
    A hybrid ("Online and Pratt Manhattan …") or a "Zoom Room" gym is not."""
    if not virtual_tags_for_location(location):
        return False
    return not re.sub(r'[\W_]+', '', _DELIVERY_FILLER_RE.sub(' ', location.lower()))


def _url_stem(url):
    """A URL with its digits removed: the shape a per-date series keeps.

    The Boat Yard's /event/family-night-<date>/ pages and nyc.gov's
    ?permalinkName=<x>&id=<n> rows share one stem; LES Ecology Center's
    /calendar/upper-west-side-amsterdam-avenue/ and
    /calendar/flushing-queens-botanical-garden/ do not.
    """
    try:
        parts = urllib.parse.urlsplit(url or '')
    except ValueError:
        return url
    path = re.sub(r'[-_/.]+', '/', re.sub(r'\d+', '', parts.path.lower())).strip('/')
    query = tuple(sorted((k.lower(), re.sub(r'\d+', '', v.lower()))
                         for k, v in urllib.parse.parse_qsl(parts.query)))
    host = (parts.netloc or '').lower()
    return (host[4:] if host.startswith('www.') else host, path, query)


_RECORD_ID_RE = re.compile(r'(?<!\d)\d{5,}(?!\d)')


def _same_series_url(a, b):
    """Two event URLs of one series or one record: the same digit-free stem, or
    a shared 5+ digit record id (nyc.gov lists one record both as
    /events/farm-stand/1294736/1 and ?permalinkName=farm-stand&id=1294736)."""
    if _url_stem(a) == _url_stem(b):
        return True
    return bool(set(_RECORD_ID_RE.findall(a or '')) & set(_RECORD_ID_RE.findall(b or '')))


def _copied_page_urls(name, a, b):
    """Pages a site builder duplicated from one page titled `name`.

    Squarespace gives each copy of a page the slug it was copied from plus five
    random characters, so one run's performances sit at /winter-tale,
    /winter-tale-zbwt8 and /winter-tale-zbwt8-hw8ya. Without a digit in either
    tail the pair is not read as copies: "-north" and "-south" are places.
    `name` is the grouping-normalized event name."""
    slug = '-'.join((name or '').split())
    tails = []
    for url in (a, b):
        try:
            last = urllib.parse.urlsplit(url or '').path.rstrip('/').rpartition('/')[2].lower()
        except ValueError:
            return False
        if not slug or not last.startswith(slug):
            return False
        tails.append(last[len(slug):])
    return (all(re.fullmatch(r'(?:-[a-z0-9]{5})*', tail) for tail in tails)
            and any(ch.isdigit() for tail in tails for ch in tail))


def _text_streets(text):
    """Every street a location string names, compass prefix dropped: house
    numbers, intersections, bare streets and "<main> between <A> & <B>" blocks."""
    names = set()
    for chunk in [text or ''] + (text or '').split(','):
        names |= _address_street_names(chunk)
        block = _extract_street_block(chunk.strip()) if chunk.strip() else None
        if block:
            names.add(block[0])
            names.update(block[1])
    return {re.sub(r'^(?:n|s|e|w)\s+', '', n) for n in names if n}


def _street_site_mismatch(unresolved_texts, resolved_texts):
    """BL75: a street/intersection string that names none of the resolved
    venue's streets is another SITE, not a door of the venue.

    DSNY w594 titles every LES Ecology Center site "Community Recycling", so
    per-site separation rests on the venue. "Amsterdam Avenue & W. 109th
    Street" (Upper West Side, unresolved) is street-shaped, which
    `_venue_shaped_mismatch` exempts as "the venue's own address written
    differently, or a door of it", so every resolved site (Queens Botanical
    Garden, Maria Hernandez Park, ...) grouped into it: cr 137157 stored 13
    sites as one location-less crawl_event.

    `unresolved_texts`: the unresolved row's location (which must be
    street-shaped) and sublocation. `resolved_texts`: the resolved venue's
    address plus its rows' own location/sublocation strings (a park's address
    is often a plus code, but its row says "Knickerbocker Avenue & Suydam
    Street"). With no street known on either side this stays False.
    """
    texts = [t for t in unresolved_texts or () if t]
    if not texts or not _mentions_street(_normalize_location_name(texts[0])):
        return False
    own = set().union(*(_text_streets(t) for t in texts))
    venue = set().union(*(_text_streets(t) for t in resolved_texts or () if t))
    return bool(own and venue and not (own & venue))


_ADDRESS_INDEX_CACHE = {}


def location_addresses_for(locations_map, location_ids):
    """{location_id: address} for the ids, read from `build_locations_map`'s
    primary-name tier (indexed once per map)."""
    if not locations_map or not location_ids:
        return {}
    key = id(locations_map)
    index = _ADDRESS_INDEX_CACHE.get(key)
    if index is None or index[0] is not locations_map:
        by_id = {}
        for rec in (locations_map.get('names') or {}).values():
            for item in (rec if isinstance(rec, list) else [rec]):
                if isinstance(item, dict) and item.get('id') is not None:
                    by_id.setdefault(item['id'], item.get('address'))
        _ADDRESS_INDEX_CACHE.clear()
        index = _ADDRESS_INDEX_CACHE[key] = (locations_map, by_id)
    return {lid: index[1].get(lid) for lid in location_ids if index[1].get(lid)}


def drop_open_ended_copies(occurrences):
    """Drop [date, start, end_date, ''] when the same (date, start, end_date)
    also appears with an end time. Untimed rows and lone open-ended slots stay."""
    timed = {(o[0], o[1], o[2]) for o in occurrences
             if len(o) > 3 and o[1] and o[3]}
    if not timed:
        return occurrences
    return [o for o in occurrences
            if not (len(o) > 3 and o[1] and not o[3] and (o[0], o[1], o[2]) in timed)]


def _group_loc_key(d):
    """Location identity for a row/group: resolved location_id if known,
    else the normalized location_name, else None (unknown)."""
    lid = d.get('location_id')
    if lid:
        return ('id', lid)
    loc = re.sub(r'\s+', ' ', (d.get('location') or '').strip().lower())
    return ('name', loc) if loc else None


def _group_loc_name(d):
    """The raw normalized location STRING, kept even when the row also
    resolved to a location_id — `_group_loc_key` drops it in that case, which is
    what blinded the id-vs-name comparison below."""
    return re.sub(r'\s+', ' ', (d.get('location') or '').strip().lower())


def _names_denote_different_places(a_name, b_name):
    """True only when both sides name a place AND neither name contains the
    other. Containment is tolerated on purpose so venue ALIASES still group
    ("Union Square Park" vs "Union Square Park, North Plaza"); it is the
    genuinely unrelated pair that must not.

    This is the only signal left when a same-named event runs at many venues
    that all share ONE listing URL, so the URL gate cannot separate them.
    DSNY's five "SAFE Disposal Event" rows all point at
    /programs/safe-disposal-events.page, and Midland Beach Parking Lot 8 —
    the one venue of the five that did not resolve to a location_id — was
    absorbed by Union Square Park purely because their names were never
    compared (measured 2026-09-01)."""
    if not a_name or not b_name:
        return False
    return not (a_name == b_name or a_name in b_name or b_name in a_name)


def _locations_conclusive(a, b):
    """True when the two location keys were actually COMPARABLE — both
    present and of the same kind (id-vs-id or name-vs-name).

    `_OccurrenceGroups.locations_compatible` deliberately answers True for the cases it
    cannot decide (a missing location, or an id on one side and a bare
    name on the other). That permissiveness is right for letting a row
    group, but on its own it let an UNRESOLVED venue be swallowed by a
    same-named resolved one: DSNY's "Community Recycling" runs at nine
    different sites on nine dates, five resolved to a location_id and four
    did not, and the four were absorbed into the first resolved group —
    silently dropping five real venues every run and hanging Breezy Point's
    9am-12pm slot on the Andrew Freedman Home event (measured 2026-09-01,
    14 extracted -> 9 crawl_events).

    Callers use this to know when a location verdict is too weak to group
    on by itself and a second signal (the event URL) has to agree."""
    return a is not None and b is not None and a[0] == b[0]


def _event_urls_compatible(row_url, existing_urls):
    """Gate for the substring-containment branch only: two listings that
    carry DIFFERENT event URLs are different ticketed events, so a shorter
    name must not swallow a longer one across a URL boundary.

    Measured failure (2026-07-31, every Regal site): the chain lists
    "PAW Patrol: The Dino Movie-Early Access" (HO00022109, Aug 8) and
    "PAW Patrol: The Dino Movie" (HO00021331, Aug 13-20) as separate
    detail pages. Containment fused them, the shorter name won, and the
    regular run's eight showtimes inherited the Early Access ticket URL —
    the same shape for "… Fan Event" and "(Sensory)" siblings.

    Deliberately permissive: a missing URL on either side still groups, and
    exact / normalized-equal names never reach this check, so a series
    listed once per date with per-date URLs (The Boat Yard's "Family Night"
    at /event/family-night-<date>/) still collapses into one event."""
    if not row_url or not existing_urls:
        return True
    return row_url in existing_urls


class _OccurrenceGroups:
    """The groups `group_event_occurrences` builds, one row at a time."""

    def __init__(self, rows, source_url=None, location_refs=None, location_addresses=None):
        self.source_url = source_url
        self.location_refs = location_refs or {}
        self.location_addresses = location_addresses or {}
        self.events = {}  # group key -> event
        self.rows = {}  # group key -> its rows
        self.names = {}  # group key -> normalized name it was opened under
        # Event-specific URLs per group (source_url excluded) — the containment
        # branch consults these via _event_urls_compatible.
        self.urls = {}
        # {group_key: {row_url: [occurrence, ...]}}: which dated session came from
        # which permalink. Grouping keeps same-titled per-date pages together (the
        # Boat Yard "Family Night" shape), and the merger needs this map to route a
        # session whose page another event already owns (BL52).
        self.url_sessions = {}
        # A discrete exhibition run is broad only after several rows are seen.
        # Inspect its complete same-title/venue evidence before the first date can
        # be swallowed by an earlier reception card. Keep this separate from the
        # per-row format guard: identical titles can still denote opposite formats.
        self.evidence = {}
        for row in rows:
            key = (_grouping_norm(unescape_event_name(row.get('name') or '')),
                   _group_loc_key(row))
            formats, occurrences = self.evidence.setdefault(key, (set(), []))
            formats.update(row.get('tags') or [])
            occurrences.append((row.get('start_date'),
                                _standardize_time(row.get('start_time', '')),
                                row.get('end_date'),
                                _standardize_time(row.get('end_time', ''))))

    def locations_compatible(self, a, b, a_text='', b_text=''):
        """Two rows may group only if their locations don't conflict. A missing
        location, or an id-vs-name mismatch we can't compare, is treated as
        compatible; two different resolved ids (or two different names) are not.
        This stops a generic name ("National Trails Day") from absorbing a
        distinct event at another venue ("...: Highbridge Park Guided Walk")
        purely because one name is a substring of the other."""
        if a is None or b is None:
            return True
        if a[0] != b[0]:
            # MIXED: one side resolved, the other is a bare string we could not
            # resolve. Incompatible only when that string is venue-shaped; a
            # room, placeholder, locality or address of the resolved venue still
            # groups (see _venue_shaped_mismatch).
            if a[0] == 'id':
                return not _venue_shaped_mismatch(b[1], self.refs_for(a, a_text))
            return not _venue_shaped_mismatch(a[1], self.refs_for(b, b_text))
        return a[1] == b[1]

    def comma_rival_session(self, a, b, a_text='', b_text=''):
        """MIXED pair whose unresolved side names a rival venue before a
        street address (`_venue_shaped_mismatch(judge_comma_head=True)`)."""
        if a[0] == 'id':
            return _venue_shaped_mismatch(b[1], self.refs_for(a, a_text), judge_comma_head=True)
        return _venue_shaped_mismatch(a[1], self.refs_for(b, b_text), judge_comma_head=True)

    def street_site_split(self, row_loc, existing_key, row_text, row_sub,
                          house_numbered_only=False):
        """MIXED pair whose unresolved side is a street-named site that is
        not the resolved venue (`_street_site_mismatch`).

        `house_numbered_only`: the unresolved side must also be a house-numbered
        street address ("246 Grand Avenue"), the form a per-date series URL
        cannot excuse (BL75(a))."""
        members = self.rows.get(existing_key, ())
        if row_loc[0] == 'id':
            unresolved = [_group_loc_name(members[0]) if members else '',
                          (members[0].get('sublocation') or '') if members else '']
            resolved_id, resolved_rows = row_loc[1], [{'location': row_text,
                                                       'sublocation': row_sub}]
        else:
            unresolved = [row_text, row_sub]
            resolved_rows = [r for r in members if r.get('location_id')]
            resolved_id = resolved_rows[0].get('location_id') if resolved_rows else None
        if house_numbered_only and not _extract_street_address(unresolved[0] or ''):
            return False
        resolved = [self.location_addresses.get(resolved_id)]
        for r in resolved_rows:
            resolved += [r.get('location') or '', r.get('sublocation') or '']
        return _street_site_mismatch(unresolved, resolved)

    def refs_for(self, key, loc_text):
        refs = [loc_text] if loc_text else []
        refs.extend(self.location_refs.get(key[1], ()))
        return refs

    def delivery_mode_split(self, row_loc_text, existing_key):
        """BL25 A2: exactly one side is a delivery-only label ("Online") and
        the other names a physical place. Callers pair it with a URL mismatch:
        Pratt w536 lists "GCPE Graduate Admissions Information Session" twice,
        in person at Higgins Hall (`…-session-2/`) and Online (`…-session/`).
        An unresolved "Online" is not venue-shaped, so the exact-name MIXED
        branch grouped it with the resolved in-person row. Only the MIXED
        branch asks this: when both rows resolve to the same id (cr 134005 on
        10-20, where "Online" and Higgins Hall both fell back to loc 1786), the
        pair reads as a per-date series of one venue — Riverside Church and
        library programs alternate Online and in-person dates on per-date
        URLs — and splitting those is a broader BL12 question."""
        texts = [(r.get('location') or '').strip()
                 for r in self.rows.get(existing_key, ())]
        texts = [t for t in texts if t]
        row_text = (row_loc_text or '').strip()
        if not row_text or not texts:
            return False
        existing_online = [_delivery_only_location(t) for t in texts]
        if _delivery_only_location(row_text):
            return not any(existing_online)
        return all(existing_online)

    def named_run_apart(self, existing_key, event_name, normalized_event, row_loc):
        """The row and the group are a weekly series and its named run (BL125).

        Judged on every slot the page gives either title, so the order of the
        rows does not matter."""
        def slots(name, loc):
            return self.evidence.get((name, loc), (None, ()))[1]

        own = slots(normalized_event, row_loc)
        return any(
            named_run_beside_series(event_name, own, name, slots(_grouping_norm(name), loc))
            for name, loc in {(r['name'], _group_loc_key(r)) for r in self.rows[existing_key]}
            if _grouping_norm(name) != normalized_event)

    def accepts(self, existing_key, event_name, normalized_event, row_loc, row_url,
                row_name_loc='', row_profile=None, row_sub=''):
        """Whether a row is another session of the group's event."""
        existing = self.events[existing_key]
        # The name first: it is the cheap test and refuses almost every
        # pair, where comparing two venues normalizes both of them.
        normalized_existing = self.names[existing_key]
        name_eligible = (event_name == existing_key
                         or normalized_event == normalized_existing
                         or (min(len(normalized_event), len(normalized_existing)) >= 5
                             and (normalized_event in normalized_existing
                                  or normalized_existing in normalized_event)))
        if not name_eligible:
            return False
        existing_loc = _group_loc_key(existing)
        if not self.locations_compatible(row_loc, existing_loc,
                                         row_name_loc, _group_loc_name(existing)):
            return False
        # BL75: the pairwise test above only sees the group's FIRST row.
        # An unresolved first row let every resolved venue in as a MIXED
        # pair, so one group gathered rows at several resolved ids (DSNY
        # cr 137157: 13 sites). Two resolved ids never share a group.
        if row_loc is not None and row_loc[0] == 'id' and any(
                r.get('location_id') and r.get('location_id') != row_loc[1]
                for r in self.rows.get(existing_key, ())):
            return False
        # Preserve explicit format/schedule evidence before grouping can
        # union a timed companion into its exhibition's span. The canonical
        # merger cannot recover that distinction from an already mixed row.
        if (row_profile is not None or companion_parent_side(
                event_name, existing.get('name', '')) is not None):
            formats = {tag for grouped in self.rows[existing_key]
                       for tag in grouped.get('tags', [])}
            existing_profile = program_profile(formats, existing['occurrences'])
            if conflicting_program_profiles(row_profile, existing_profile):
                return False
            complete_formats, complete_occurrences = set(), []
            for grouped in self.rows[existing_key]:
                evidence = self.evidence[(_grouping_norm(
                    grouped['name']), _group_loc_key(grouped))]
                complete_formats.update(evidence[0])
                complete_occurrences.extend(evidence[1])
            if exhibition_companion_mismatch(
                    event_name, *self.evidence[(normalized_event, row_loc)],
                    existing['name'], complete_formats, complete_occurrences):
                return False
        # `locations_compatible` says True both when the locations agree
        # and when it simply could not compare them. Those are very
        # different verdicts, and treating the second as agreement is what
        # let one venue's event swallow another's. When the verdict is
        # inconclusive, a matching name alone is not enough — a second
        # signal has to agree as well.
        inconclusive = not _locations_conclusive(row_loc, existing_loc)

        # Signal 1: the venue names themselves. Works even when every row
        # shares one listing URL, which is where the URL gate below is
        # powerless.
        # A MIXED pair was just judged by locations_compatible, which asks
        # the venue-shape question. Re-testing it here with raw containment
        # is what split rooms and placeholders ("Play Area" vs
        # "Bloomingdale Playground") off into unmapped crawl_events.
        mixed = (row_loc is not None and existing_loc is not None
                 and row_loc[0] != existing_loc[0])
        if mixed:
            unresolved = row_loc if row_loc[0] == 'name' else existing_loc
            # An explicitly unannounced venue on another dated listing is
            # not a room of the known venue. Keep same-URL enrichment and
            # genuine room labels compatible.
            if (re.fullmatch(r'(?:location not specified|venue not specified|'
                             r'unannounced venue|tba|tbd|to be announced|to be determined)', unresolved[1])
                    and not _event_urls_compatible(row_url, self.urls.get(existing_key))):
                return False
        if mixed:
            pass
        elif inconclusive and _names_denote_different_places(
                row_name_loc, _group_loc_name(existing)):
            return False

        if (game_program_variant_mismatch(event_name, existing.get('name', ''))
                or library_program_variant_mismatch(event_name, existing.get('name', ''))
                or named_sub_event_mismatch(event_name, existing.get('name', ''))
                or participatory_program_variant_mismatch(event_name, existing.get('name', ''))
                or class_show_identity_mismatch(event_name, existing.get('name', ''))
                or remaining_name_identity_mismatch(event_name, existing.get('name', ''))
                or explicit_festival_member_mismatch(event_name, existing.get('name', ''))
                or festival_sibling_program_mismatch(event_name, existing.get('name', ''))
                or conversation_subject_mismatch(event_name, existing.get('name', ''))
                or copied_card_mismatch(event_name, existing.get('name', ''))
                # BL102: "… 🔥" / "… 🔥🔥" / "… 🔥🔥🔥" are class levels;
                # the normalized names drop the emoji and compare equal.
                or symbol_level_mismatch(event_name, existing.get('name', ''))):
            return False
        if event_name == existing_key or normalized_event == normalized_existing:
            # A per-date event URL must not keep a ROOM of the resolved
            # venue out of its own event: nyc.gov emits one
            # ?permalinkName=...&id=<n> per date, and the dates whose location
            # string is "Play Area" are mixed pairs (9 unmapped crawl_events
            # in cr 122926 alone). A venue-shaped mismatch never reaches
            # here - locations_compatible already rejected it.
            if mixed:
                # BL43: but a "<venue>, <street address>" session at a
                # rival venue, on its own event URL, is another session
                # (BCCLS "Novels at Night" at Bonefish Grill vs the Upper
                # Saddle River library). Same-URL rows still group: a
                # duplicate record that adds the room's address (Hunter's
                # "Leubsdorf Gallery, 132 East 68th St") is one listing.
                if (not _event_urls_compatible(row_url, self.urls.get(existing_key))
                        and self.comma_rival_session(row_loc, existing_loc,
                                                     row_name_loc, _group_loc_name(existing))):
                    return False
                # BL25 A2: nor is an online session on its own URL a
                # date of the same-titled in-person event.
                if (not _event_urls_compatible(row_url, self.urls.get(existing_key))
                        and self.delivery_mode_split(row_name_loc, existing_key)):
                    return False
                # BL75: nor a street-named site on its own page whose
                # streets are not the resolved venue's. A per-date URL of
                # one series ("Play Area" dates of one nyc.gov record
                # family) excuses a room or a bare street, but not a
                # house-numbered address on another street: nyc.gov w1
                # "Delivery Worker Outreach" at 246 Grand Avenue and at
                # 22 Linden Blvd (Flatbush Library) are two sites whose
                # ?permalinkName=…&id=<n> URLs share one stem (cr 148278,
                # BL75(a) 2026-12-04).
                if (row_url and self.urls.get(existing_key)
                        and not _event_urls_compatible(row_url, self.urls.get(existing_key))
                        and self.street_site_split(
                            row_loc, existing_key, row_name_loc, row_sub,
                            house_numbered_only=any(
                                _same_series_url(row_url, u)
                                for u in self.urls[existing_key]))):
                    return False
                return True
            # Signal 2: the event URL. Two listings carrying different
            # event URLs are different events — the same reasoning
            # `_event_urls_compatible` already applies to the containment branch.
            # Rows resolving to the SAME location id never reach here, so a
            # series listed once per date with per-date URLs still collapses.
            # Nor does one whose rows name no place at all, as long as the
            # URLs themselves read as one series.
            if inconclusive and not _event_urls_compatible(
                    row_url, self.urls.get(existing_key)):
                if row_loc is not None or existing_loc is not None or not any(
                        _same_series_url(row_url, u)
                        or _copied_page_urls(normalized_event, row_url, u)
                        for u in self.urls[existing_key]):
                    return False
            return True
        if len(normalized_event) >= 5 and len(normalized_existing) >= 5:
            if normalized_event in normalized_existing or normalized_existing in normalized_event:
                if not _event_urls_compatible(row_url, self.urls.get(existing_key)):
                    return False
                # BL25 A1: "<course> II" is not a date of "<course>".
                if _trailing_sequence_marker_only(event_name, existing.get('name', '')):
                    return False
                if self.named_run_apart(existing_key, event_name, normalized_event, row_loc):
                    return False
                return True
        return False

    def key_for(self, event_name, row_loc, row_url, row_name_loc='', row_profile=None, row_sub=''):
        """The key of the first group that accepts the row, or a new one."""
        normalized_event = _grouping_norm(event_name)
        for existing_key in self.events:
            if self.accepts(existing_key, event_name, normalized_event, row_loc, row_url,
                            row_name_loc, row_profile, row_sub):
                return existing_key
        # No location-compatible group matched. If the plain name is already a
        # key, it belongs to a location-INCOMPATIBLE group (a compatible one
        # would have matched above) — returning it here would silently merge two
        # distinct venues that share an event name (e.g. Puzzled Pint's identical
        # monthly theme running the same night at Farm.One and Beer Authority).
        # Return a location-scoped key so the two stay separate.
        if event_name not in self.events:
            return event_name
        # That scoped key can itself belong to a group this row was just refused
        # by (another ticket page, format or class level at the same place), so
        # a taken key gets a counter: filing the row there would fuse the very
        # sessions the tests above kept apart, for the third row onwards only.
        scoped_key, copies = (event_name, row_loc), 1
        while scoped_key in self.events:
            copies += 1
            scoped_key = (event_name, row_loc, copies)
        return scoped_key

    def add(self, row_dict):
        """File one extracted row under its event, opening a group if none takes it."""
        event_name = row_dict.get('name')
        if not event_name:
            return

        # Decode HTML entities (&aacute; &amp; …) before any grouping or dedupe
        # comparison, so an entity-encoded name and its decoded twin collapse
        # into one group instead of racing as duplicates.
        if '&' in event_name:
            event_name = unescape_event_name(event_name)
            row_dict['name'] = event_name

        if event_name.upper().startswith(('CANCELED:', 'CANCELLED:', 'KIM:', 'KIM -')):
            return

        # Normalize mostly-caps names to title case
        event_name = normalize_event_name_caps(event_name)
        row_dict['name'] = event_name

        start_date = row_dict.get('start_date', '')
        end_date = row_dict.get('end_date', '')
        if start_date and end_date and start_date == end_date:
            end_date = ''

        occurrence = [
            start_date,
            _standardize_time(row_dict.get('start_time', '')),
            end_date,
            _standardize_time(row_dict.get('end_time', ''))
        ]

        row_url = absolutize_url(row_dict.get('url'), self.source_url)
        group_key = self.key_for(
            event_name, _group_loc_key(row_dict), row_url, _group_loc_name(row_dict),
            program_profile(row_dict.get('tags', []), [occurrence]),
            (row_dict.get('sublocation') or '').strip())
        self.rows.setdefault(group_key, []).append(row_dict)
        if row_url:
            self.urls.setdefault(group_key, set()).add(row_url)
            sessions = self.url_sessions.setdefault(group_key, {}).setdefault(row_url, [])
            if occurrence[0] and occurrence not in sessions:
                sessions.append(list(occurrence))

        if group_key not in self.events:
            base_event = {k: v for k, v in row_dict.items()
                         if k not in ['start_date', 'start_time', 'end_date', 'end_time', 'sublocation', 'url',
                                      SYNTHESIZED_ENDPOINT_KEY]}
            base_event['occurrences'] = []

            sublocation = (row_dict.get('sublocation') or '').strip()
            if sublocation and sublocation.upper() != 'N/A':
                base_event['sublocation'] = sublocation

            # Prefer event-specific URL over source_url (which is often generic)
            urls = []
            url = absolutize_url(row_dict.get('url'), self.source_url)
            if url:
                urls.append(url)
            if self.source_url and self.source_url not in urls:
                urls.append(self.source_url)
            base_event['urls'] = urls

            self.events[group_key] = base_event
            # Key off the event name, not group_key: the latter may be a
            # (name, loc) tuple for location-disambiguated groups, which
            # _grouping_norm can't consume.
            self.names[group_key] = _grouping_norm(event_name)
        else:
            existing_name = self.events[group_key]['name']
            if len(event_name) < len(existing_name):
                self.events[group_key]['name'] = event_name

            url = absolutize_url(row_dict.get('url'), self.source_url)
            if url and url not in self.events[group_key]['urls']:
                self.events[group_key]['urls'].append(url)

        if occurrence not in self.events[group_key]['occurrences']:
            self.events[group_key]['occurrences'].append(occurrence)
        if row_dict.get(SYNTHESIZED_ENDPOINT_KEY):
            # Copy: run-end cleanup below may rewrite the occurrence in place,
            # and a rewritten slot must not keep the marker.
            self.events[group_key].setdefault(SYNTHESIZED_ENDPOINT_KEY, []).append(
                (list(occurrence), row_dict[SYNTHESIZED_ENDPOINT_KEY]))


def group_event_occurrences(rows, source_url=None, location_refs=None,
                            location_addresses=None, _split_editions=True):
    """Groups event rows by name and consolidates their occurrences.

    `location_refs`: {location_id -> [reference strings]} (the resolved venue's
    name, address, aliases) so a MIXED id-vs-name pair can ask whether the bare
    string is a room of that venue or a rival venue (`_venue_shaped_mismatch`).
    `location_addresses`: {location_id -> street address} for the BL75
    street-site test (`_street_site_mismatch`).
    """
    rows = list(rows)
    groups = _OccurrenceGroups(rows, source_url, location_refs, location_addresses)
    for row_dict in rows:
        groups.add(row_dict)

    # Post-process: detect and clear "run end dates"
    # If multiple occurrences have the same end_date but different start_dates,
    # the end_date is likely the show's run end date, not each occurrence's end
    for event in groups.events.values():
        occurrences = event.get('occurrences', [])
        if len(occurrences) > 3:
            # Check if all occurrences have the same non-empty end_date
            end_dates = [occ[2] for occ in occurrences if len(occ) > 2 and occ[2]]
            start_dates = [occ[0] for occ in occurrences if occ[0]]
            if end_dates and len(set(end_dates)) == 1 and len(set(start_dates)) > 3:
                # A show's run end spans its other listed dates. A run none of
                # them falls into (a weekend class among weekday ones, an
                # anniversary week among twelve Mondays) is a session of its
                # own and keeps its end (BL125).
                days, runs = days_and_runs(occurrences)
                if runs and not any(first < day <= last for first, last in runs
                                    for day in days | {start for start, _ in runs}):
                    continue
                # Same end_date for many different start_dates = run end date
                # Clear the end_date from all occurrences
                for occ in occurrences:
                    if len(occ) > 2:
                        occ[2] = ''

    # A listing card that prints only a start ("1pm") beside its detail block
    # that prints "1pm - 3pm" yields an open-ended copy of the timed slot. The
    # merger collapses (date, start, end_date) for an existing event, but a new
    # event takes its occurrence list as-is, so both rows were stored (Art
    # Studio NY w6356, 2026-11-12). Drop the open-ended copy here.
    for event in groups.events.values():
        event['occurrences'] = drop_open_ended_copies(event.get('occurrences', []))

    from session_details import (preserve_session_details, shared_session_emoji,
                                 shared_session_tags, split_editions)
    grouped = []
    for key, event in groups.events.items():
        # Dates whose texts disagree on a price, age band or class count are
        # separate events (user ruling 2026-11-11): regroup each edition on
        # its own rows and mark it so the merger keeps the editions apart.
        editions = split_editions(groups.rows[key]) if _split_editions else None
        if editions:
            for edition_key, edition_rows in editions:
                for edition in group_event_occurrences(
                        edition_rows, source_url, location_refs, location_addresses,
                        _split_editions=False):
                    edition['edition_key'] = edition_key
                    grouped.append(edition)
            continue
        preserve_session_details(event, groups.rows[key])
        # One session's theme is not the series' (see shared_session_tags): the
        # fused record keeps the tags most sessions carry, and the emoji of the
        # sessions whose text became its description.
        shared = shared_session_tags(groups.rows[key])
        if shared is not None:
            _, root_tags = _load_tag_ancestor_map()
            if (root_tags and 'Other' not in shared
                    and not any(db.normalize_tag_key(t) in root_tags for t in shared)):
                shared.append('Other')
            event['tags'] = shared
            if event.get('session_details'):
                event['emoji'] = shared_session_emoji(event, groups.rows[key]) or event.get('emoji')
        # Only a group fused from two or more permalinks needs the map. The
        # run-end cleanup above may have blanked an end_date in the occurrence
        # list; the merger matches sessions by start_date, which it never edits.
        url_sessions = {u: s for u, s in groups.url_sessions.get(key, {}).items() if s}
        if len(url_sessions) >= 2:
            event['url_sessions'] = url_sessions
        grouped.append(event)
    return grouped


# =============================================================================
# Location Matching
# =============================================================================

# Generic venue-type / room-descriptor common nouns. Stripping a borough suffix
# from a venue name like "Gallery Brooklyn" would collapse it to one of these
# bare tokens ("gallery"), and that token then exact-matches any unrelated event
# whose location is just the generic word (e.g. the Ace Hotel's in-house
# "Gallery"). When borough-stripping would leave only a single generic token, we
# keep the borough so the name stays specific. Distinctive single tokens
# ("Fotografiska", "Aurora") are unaffected and still strip normally.
#
# Deliberately NOT included: directional/area words (downtown, midtown, lower,
# east, ...). Those ARE the short form of neighborhood locations ("Midtown" ->
# "Midtown Manhattan"), so collapsing them is intended neighborhood resolution,
# not a venue collision.
GENERIC_LOCATION_WORDS = {
    'gallery', 'bar', 'lounge', 'studio', 'garden', 'lobby', 'hall', 'room',
    'cafe', 'kitchen', 'market', 'club', 'space', 'theater', 'theatre',
    'museum', 'library', 'park', 'shop', 'store', 'center', 'centre', 'hotel',
    'restaurant', 'rooftop', 'terrace', 'patio', 'courtyard', 'atrium',
    'mezzanine', 'auditorium', 'chapel', 'sanctuary', 'annex', 'pavilion',
    'plaza', 'commons', 'field', 'court', 'pool', 'deck', 'stage', 'cellar',
    'ballroom', 'parlor', 'parlour', 'gym', 'loft', 'table', 'basement',
    'harbor', 'harbour', 'sea', 'dance',
}

# Tokens that must not PREFIX-MATCH or COLLAPSE-TO a specific venue, but which
# must still count as *distinctive* when comparing two venue names.
#
# "playground" needs the first behaviour and not the second. A bare
# "Playground" was prefix-matching loc 8914 "Playground One" (a Lower East Side
# playground) at 10/13 = 0.77 coverage, dragging NYC Parks "Kids In Motion"
# programs for St. John's Park, Schmul, Elmhurst, Rosemary's and Phil "Scooter"
# Rizzuto Park onto one unrelated pin. But putting it in GENERIC_LOCATION_WORDS
# outright ALSO makes it a non-significant leftover in the fuzzy tripwire, which
# measurably broke "Matthews Muliner Playground" -> loc 7487 (a correct match).
# Measured A/B over every playground-touching crawl_event: as a bare-token block
# this fixes 47 mis-pins and newly resolves "Playground, Elmhurst Park" -> 283,
# with zero regressions.
BARE_ONLY_GENERIC_WORDS = GENERIC_LOCATION_WORDS | {'playground'}

# An explicit delimiter between a parent venue and the specific feature inside
# it: "Brooklyn Bridge Park — Pier 3 Central Lawn", "Riverside Park - Pier I",
# "Grand Central Terminal | Vanderbilt Hall". Requires whitespace on both sides
# so a hyphenated venue name ("Bed-Stuy Restoration Plaza") is never split.
_PARENT_FEATURE_DELIMITER = re.compile(r'\s+[\u2014\u2013|:-]\s+')


# "<venue> at <container>" / "<venue> @ <container>". Split on the FIRST
# connector so "Rose Theater at Jazz at Lincoln Center" keeps the container
# whole ("jazz at lincoln center" is the location's own name).
_VENUE_AT_CONTAINER_RE = re.compile(r'\s+(?:at|@)\s+', re.IGNORECASE)


def _split_venue_at_container(raw):
    """'Fort Hamilton Distillery at Industry City' -> ('Fort Hamilton Distillery',
    'Industry City'); None when the string is not that shape."""
    if not raw or not raw.strip():
        return None
    parts = _VENUE_AT_CONTAINER_RE.split(raw.strip(), 1)
    if len(parts) != 2:
        return None
    venue, container = parts[0].strip(), parts[1].strip()
    if len(venue) < 2 or len(container) < 2:
        return None
    return venue, container


def _exact_unambiguous(locations_map, key, website_id, tiers):
    """The ONE location `key` names exactly in `tiers`, or None.

    Website-scoped keys are consulted first when 'website_scoped' is listed. A
    key that names 2+ distinct locations, or that is a brand-family key for its
    candidate ("smorgasburg", "green room"), declines rather than guessing —
    these are the same refusals Step 2 applies, kept here so the venue-at-
    container tiers can never resolve a bare key Step 2 would have refused.
    """
    if not key:
        return None
    for tier_name in tiers:
        if tier_name == 'website_scoped':
            if not website_id:
                continue
            match = locations_map.get('website_scoped', {}).get(website_id, {}).get(key)
        else:
            match = locations_map.get(tier_name, {}).get(key)
        if match is None:
            continue
        cands = match if isinstance(match, list) else [match]
        if len({c.get('id') for c in cands}) != 1:
            return None
        cand = cands[0]
        if _is_brand_family_key(locations_map, key, cand.get('id')):
            return None
        return cand
    return None


def _within_metres(a, b, limit):
    """True if locations `a` and `b` both carry coordinates within `limit` metres."""
    try:
        lat1, lng1 = float(a.get('lat')), float(a.get('lng'))
        lat2, lng2 = float(b.get('lat')), float(b.get('lng'))
    except (TypeError, ValueError):
        return False
    from math import radians, sin, cos, asin, sqrt
    dlat, dlng = radians(lat2 - lat1), radians(lng2 - lng1)
    h = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlng / 2) ** 2
    return 2 * 6371000 * asin(sqrt(h)) <= limit


# BL105 Step 1c: how far a website-scoped sublocation alias may sit from the
# parent venue the location_name names. Park Avenue Synagogue (50 E 87th St) to
# its Eli M. Black Lifelong Learning Center (11 E 89th St) is about 210 m; a
# campus annex is a few blocks at most.
_SUBLOCATION_ALIAS_MAX_METRES = 400
# BL123(k), 2026-12-06: an OFF-SITE meeting place the organizer names in the
# sublocation ("Hicksville Public Library" + "Broadway Mall", 1.4 km; Somerville
# library programs at a church or coffee lounge) is not a room of the parent, so
# the 400 m annex radius refused it. Within this radius the scoped alias still
# routes when its target is NOT one of the website's own linked venues: an
# organizer's room alias ("Main Hall" -> its own hall) can never drag a listing
# at another of its buildings. Replay over 120 days of stored crawl_events
# (18,500 location/sublocation pairs): 11 pairs newly route, all to the named
# off-site venue (`.scratch/fix1206/crawl/hx_replay.py`); w316 "Off-Site" ->
# Film Forum (4.4 km) and a 22 km alias stay refused.
_SUBLOCATION_ALIAS_OFFSITE_MAX_METRES = 3000


def _parent_qualified_feature_key(location_name_raw, locations_map):
    """Split "<known parent> <delim> <feature>" into (parent_key, feature_key).

    Returns None when the string is not that shape. A source that writes the
    parent venue's name in front of the feature it is actually naming makes
    EVERY search key we build carry the parent along, so the only exact hit
    available is the parent's own name and the event lands on the whole
    park/campus instead of the pier/lawn/room it is on.

    Deliberately strict, because a bare feature name ("Pier 6", "The Glade",
    "Studio A") is exactly the string that must never pick a venue on its own:
    an explicit delimiter is required, and the LEADING half must EXACTLY name a
    location in the `names` tier — that is what proves it is a parent qualifier
    rather than an address tail or half of one venue's name. The caller applies
    two more gates on top; see `_child_of_parent` and the call site.
    """
    if not location_name_raw:
        return None
    parts = _PARENT_FEATURE_DELIMITER.split(location_name_raw, 1)
    if len(parts) != 2:
        return None
    parent_key = _normalize_location_name(parts[0])
    if not parent_key or parent_key not in locations_map.get('names', {}):
        return None
    feature_key = _normalize_location_name(parts[1])
    if len(feature_key) <= 3 or feature_key == parent_key:
        return None
    return parent_key, feature_key


def _child_of_parent(candidate, parent_key):
    """True if `candidate` is named or addressed as sitting INSIDE `parent_key`.

    The containment gate on the parent-qualified split. Without it the trailing
    half is merely "the other half", which is not the same thing as "the more
    specific half" — measured 2026-09-02 over the whole crawl_events corpus, an
    ungated split produced three mis-pins in 51 changes, every one of them a
    trailing half that named something BROADER or generic rather than a feature:

        "The Paris Theater - Screen 1"          -> Upstate Films, Rhinebeck
        "The Perfect Pint — Midtown East"       -> EVEN Hotel Midtown East
        "St. Paul's Chapel – Columbia University" -> Columbia Maison Francaise

    A real child carries its parent in its own name or street address
    ("Pier 3 at Brooklyn Bridge Park", "Harbor View Lawn (Brooklyn Bridge
    Park)", "Painting Lounge (Chelsea)" -> "painting lounge"), and none of the
    three above do.
    """
    for field in ('name', 'address'):
        text = _normalize_location_name(candidate.get(field) or '')
        if text and parent_key in text:
            return True
    return False


# Leftover tokens that don't distinguish one venue from another, so a mismatch
# on them shouldn't block the fuzzy token-overlap tripwire: corporate/legal
# suffixes (Inc vs Corp for the same business) and grammatical connectors.
_DROPPABLE_LEFTOVER_TOKENS = {
    'inc', 'corp', 'corporation', 'incorporated', 'llc', 'ltd', 'co', 'lp',
    'plc', 'company', 'the', 'and', 'of', 'at', 'for', 'a', 'an', 'in', 'on',
}


# Words that name a KIND of venue rather than a particular venue. Superset of
# GENERIC_LOCATION_WORDS, used ONLY by the venue-type-swap guard below (which
# the prefix and fuzzy tiers consult) — these extra words must stay out of
# GENERIC_LOCATION_WORDS itself, where they would also suppress prefix matching
# and collapse real venue names ("Picnic House", "Brooklyn Grange Farm") to
# bare generics.
_VENUE_TYPE_WORDS = GENERIC_LOCATION_WORDS | {
    'house', 'church', 'cathedral', 'temple', 'synagogue', 'mosque',
    'school', 'academy', 'college', 'university', 'institute', 'conservatory',
    'arena', 'stadium', 'cinema', 'playhouse', 'tavern', 'pub', 'inn',
    'brewery', 'winery', 'distillery', 'taproom', 'diner', 'bakery',
    'warehouse', 'factory', 'foundry', 'barn', 'farm', 'beach', 'pier',
    'playground', 'boathouse', 'firehouse', 'clubhouse', 'greenhouse',
    'bookstore', 'bookshop', 'arcade', 'casino', 'spa', 'salon', 'showroom',
    'workshop', 'studios', 'galleries', 'gardens', 'lanes', 'grounds',
}


# Different words for the SAME venue type. A swap between two of these is not a
# venue-type mismatch: "Housing Works Chelsea Thrift Store" and "Housing Works
# Chelsea Thrift Shop" are one shop. (Spelling variants like theatre/theater and
# harbour/harbor already reconcile via _leftover_reconciles; these don't.)
_TYPE_SYNONYMS = {
    'store': 'shop', 'shoppe': 'shop', 'bookshop': 'bookstore',
    'cinema': 'theater', 'theatre': 'theater', 'centre': 'center',
    'harbour': 'harbor', 'parlour': 'parlor',
}


def _generic_type_swap(leftover_a, leftover_b):
    """True when two names differ ONLY by a swap of venue-TYPE words.

    "Brooklyn Public Library" vs "Brooklyn Public House": the two names are
    token-identical apart from one venue-type word each, and those words name
    different KINDS of place. Levenshtein happily scores that pair over
    FUZZY_MATCH_THRESHOLD (one word out of three, same length), and the
    significant-leftover tripwire never fires because at least one of the two
    differing tokens is a generic venue word, so `sig_v and sig_k` is False.

    A venue-type mismatch is a stronger signal of "different place" than string
    distance is of "same place", so this is a rejection, not an abstention.

    Deliberately narrow: BOTH sides must have a leftover (a pure subset like
    "Picnic House" ⊂ "Prospect Park Picnic House" is not a swap), and EVERY
    leftover on both sides must be a venue-type word (anything distinctive is
    the existing tripwire's business). Spelling variants of the same type
    ("theater"/"theatre", "harbor"/"harbour", "studio"/"studios") reconcile and
    are not a swap.
    """
    a = {t for t in leftover_a if t not in _DROPPABLE_LEFTOVER_TOKENS}
    b = {t for t in leftover_b if t not in _DROPPABLE_LEFTOVER_TOKENS}
    if not a or not b or a == b:
        return False
    if not (a <= _VENUE_TYPE_WORDS and b <= _VENUE_TYPE_WORDS):
        return False
    a = {_TYPE_SYNONYMS.get(t, t) for t in a}
    b = {_TYPE_SYNONYMS.get(t, t) for t in b}
    if a == b:
        return False
    if (all(_leftover_reconciles(x, b) for x in a)
            and all(_leftover_reconciles(y, a) for y in b)):
        return False
    return True


def _venue_type_swap_names(a, b):
    """_generic_type_swap for two whole normalized names.

    "madison square park" vs "madison square garden" — token-identical apart
    from one venue-type word each. Levenshtein scores that 0.90 exactly.
    """
    if not a or not b:
        return False
    ta, tb = set(a.split()), set(b.split())
    shared = ta & tb
    return _generic_type_swap(ta - shared, tb - shared)


_DIGIT_RUN_RE = re.compile(r'\d+')
# A whole token that IS a number: bare, zero-padded, or ordinal ("6", "006",
# "67th"). Anything else containing digits ("21a", "w4") is not treated as one.
_NUMBER_TOKEN_RE = re.compile(r'^(\d+)(?:st|nd|rd|th)?$')


def _token_number(token):
    """The integer a token denotes, or None if the token is not a number."""
    m = _NUMBER_TOKEN_RE.match(token) if token else None
    return int(m.group(1)) if m else None


def _numeric_identifiers(name):
    """The set of numbers a venue name carries, as ints.

    Every digit RUN counts, wherever it sits, so an ordinal or a unit letter
    contributes its number too ("beach 67th street" -> {67}, "21a clinton" ->
    {21}) and reads the same as the plain form. Zero-padding is not an identity
    difference ("P.S. 006" and "PS 6" are the same school), so the runs are
    compared as integers, not strings.
    """
    if not name:
        return frozenset()
    return frozenset(int(n) for n in _DIGIT_RUN_RE.findall(name))


def _numeric_identity_conflict(a, b):
    """True when two names carry DIFFERENT numeric identifiers.

    A digit is not a typo. "Pier 6" and "Pier 66 at Hudson River Park" differ by
    one trailing character, which every edit-distance measure calls a near-match
    (0.923 here, over the 0.90 threshold) — and they are venues four miles apart
    in different boroughs. Seven NYC Parks crawl_events for "NYRR Open Run:
    Brooklyn Bridge Park" were pinned to the Manhattan pier that way (2026-08-31).

    A number in a venue name is an IDENTIFIER, not a spelling: Pier 6/17/57/66,
    Studio 54/111, Manhattan Community Board 1/11/12, P.S. 15/155, Beach 67/97,
    Building 77/92. The live corpus holds 22 such families and 816 fuzzy-reachable
    (ratio >= 0.90 or substring) same-stem pairs, so this is a whole class, not
    one venue.

    Deliberately narrow in two ways, both of which matter:
      - a ONE-SIDED number is not a conflict ("Pier 6" vs "Pier 6 at Brooklyn
        Bridge Park" shares its number; "Brooklyn Bowl, 61 Wythe Ave" vs
        "Brooklyn Bowl" has a house number the key simply doesn't carry);
      - a SUBSET is not a conflict either, so a source that adds a street number
        to a numbered venue ("Pier 17 at 89 South St" vs "Pier 17") still matches.

    Only genuinely divergent number sets are refused.

    Measured 2026-08-31 over all 65,825 distinct crawl_event location rows: 83
    move, 226 crawl_event rows — 11 re-pinned onto the RIGHT numbered venue
    (Pier 6 -> BBP not HRP, Pier 2 -> BBP not Pier 26, Pier 76 -> Pier 76 not
    Pier 84, 37th Ave -> 37th Ave not 35th) and 72 refused into NULL. Sampled by
    hand, roughly three quarters of the refusals were pins that were plainly
    WRONG (168 vs 68 Ludlow St, Beach 87th vs Beach 67th, Pier 5 -> Pier 57,
    Studio 5 -> Studio 54, PS179 -> P.S. 17, Jerome Greene Hall -> Jerome Greene
    Annex). The rest are a real cost, and they share one shape: an
    address-shaped curated ALTERNATE name whose number happens to differ
    ("W 116th Street & Riverside Drive" vs the curated W 120th/W 143rd/W 150th
    entrances of Riverside Park, 1300 vs a typo'd "1301 Morris Park Ave"). A
    different house number IS a different address, so the rule is right and the
    remedy is the missing alternate name, which NULL surfaces in
    /fix-unmapped-events rather than hiding under a lucky pin.
    """
    na, nb = _numeric_identifiers(a), _numeric_identifiers(b)
    if not na or not nb:
        return False
    return not (na <= nb or nb <= na)


def _contains_at_word_end(hay, needle):
    """`needle in hay`, where the match does not end inside a word.

    The fuzzy tier admits a candidate key that CONTAINS the source name, then
    scores it by Levenshtein ratio. A name whose last word is cut short scores
    high and names something else (BL31): "the shop" in "the shope" (0.94, a
    Brooklyn cafe took a Midtown store's events), "manhatta" (a restaurant) in
    "manhattan", a sublocation "roof" in "unlisted rooftop". A dropped plural
    is the one in-word extension kept ("nowaday" / "nowadays"). The START may
    fall inside a word: normalization glues hyphenated prefixes
    ("PGML-Biblioteca Criolla" -> "pgmlbiblioteca criolla"), and no measured
    mis-pin came from that side.
    """
    start = hay.find(needle)
    while start != -1:
        tail = hay[start + len(needle):]
        if (not tail or not tail[0].isalnum()
                or (tail[0] == 's' and (len(tail) == 1 or not tail[1].isalnum()))):
            return True
        start = hay.find(needle, start + 1)
    return False


def _fuzzy_ratio(candidate, key):
    """Levenshtein ratio for the fuzzy tier, but 0 for a venue-type swap or a
    numeric-identifier conflict."""
    if _venue_type_swap_names(candidate, key):
        return 0
    if _numeric_identity_conflict(candidate, key):
        return 0
    return _calculate_levenshtein_ratio(candidate, key)


def _significant_leftovers(tokens):
    """Keep only tokens that actually identify a venue.

    Drops generic venue-type words ("center", "theater"), corporate/legal
    suffixes and connectors, and very short non-numeric tokens (abbreviations
    like "st" for "saint", articles like "la"/"le"). Numbers are always kept —
    a street/pier number is identifying ("100" vs "55 Washington St").
    """
    sig = set()
    for t in tokens:
        if t in GENERIC_LOCATION_WORDS or t in _DROPPABLE_LEFTOVER_TOKENS:
            continue
        if len(t) >= 3 or t.isdigit():
            sig.add(t)
    return sig


def _leading_place_word(name, shared):
    """{first word} when a generic venue word OPENS a multi-word name and the
    other name lacks it: there it is part of a place name, not the venue type.

    "Park Ridge Library" vs "Bay Ridge Library": `_significant_leftovers` drops
    "park" as a venue-type word, leaving the NJ town nothing to set against
    "bay", so the token tripwire pinned it to Brooklyn at 0.91 (2026-12-14).
    Only the leading position counts — a trailing "Park"/"Garden" is still the
    venue type ("Crotona Park Tennis House" / "Crotona Tennis House").
    """
    words = name.split()
    if (len(words) > 1 and words[0] not in shared
            and words[0] in GENERIC_LOCATION_WORDS and len(words[0]) >= 3):
        return {words[0]}
    return set()


CROSS_SITE_ALT_MAX_NAME_SPREAD = 10


def _key_name_spread(key, locations_map, exclude_id=None):
    """How many location names (other than `exclude_id`) contain every token of `key`."""
    index = locations_map.get('name_tokens', {})
    tokens = set((key or '').split())
    if not tokens:
        return 0
    ids = None
    for token in tokens:
        held = index.get(token, set())
        ids = set(held) if ids is None else ids & held
        if not ids:
            return 0
    return len(ids - {exclude_id})


def _raw_address_conflicts(raw_strings, info):
    """True when a source string carries a street address and none is the venue's."""
    venue_address = _extract_street_address_loose((info or {}).get('address') or '')
    if not venue_address:
        return False
    printed = {_extract_street_address_loose(raw) for raw in raw_strings if raw} - {None, ''}
    return bool(printed) and venue_address not in printed


def _shares_distinctive_token(a, b):
    """True if two normalized names share at least one venue-identifying token.

    Generic venue-type words ("rooftop", "plaza", "dance") and connectors are
    discarded first, so this asks whether the two strings actually name the same
    thing rather than merely describing the same kind of thing. Used to decide
    whether a website-scoped alternate name is portable knowledge about a venue
    ("Prospect Park Picnic House" ↔ "Picnic House") or in-site shorthand that
    means nothing elsewhere ("The Rooftop" ↔ "Elsewhere").
    """
    if not a or not b:
        return False
    return bool(_significant_leftovers(set(a.split()))
                & _significant_leftovers(set(b.split())))


# "Play Area (in Spuyten Duyvil Playground), Bronx" — NYC Parks (and its
# conservancy siblings) name a sub-feature first and put the containing park in
# an "(in …)" parenthetical. The parenthetical is the only part that names a
# venue we actually have a row for; see _extract_parenthetical_parent.
_PARENTHETICAL_PARENT_RE = re.compile(r'\(\s*in\s+([^)]{3,})\)', re.IGNORECASE)


def _extract_parenthetical_parent(raw):
    """Return the normalized parent venue from a "<feature> (in <Parent>)" string.

    NYC Parks emits sub-feature locations like "Main Pool (in Crotona Park)",
    "Dance Room (in St. John's Recreation Center)" or "Pier 2 (in Brooklyn
    Bridge Park)". The full string matches nothing (the leading feature name
    drags prefix coverage below PREFIX_MATCH_COVERAGE and Levenshtein below the
    fuzzy threshold), so ~57 Parks sub-features re-orphaned to NULL on every
    crawl. The parenthetical names the park itself, which we do have.

    Returns '' when there is no "(in …)" parenthetical.
    """
    if not raw or '(' not in raw:
        return ''
    match = _PARENTHETICAL_PARENT_RE.search(raw)
    if not match:
        return ''
    return _normalize_location_name(match.group(1))


def _squash_identity(name):
    """Collapse a name to its bare identity: alphanumerics only, plural dropped.

    Two names squash to the same key only when they are the *same* name written
    differently — spacing, punctuation, an @handle, a stray apostrophe, a
    trailing "s". Used by the source-site fallback (Step 6 of get_location_id),
    which has nothing but the organizer's name to go on and therefore cannot
    afford a fuzzy threshold. See the comment there.
    """
    squashed = re.sub(r'[^a-z0-9]', '', (name or '').lower())
    return squashed[:-1] if squashed.endswith('s') else squashed


# Words skipped when building a venue initialism — "Museum of the Moving Image"
# is MMI, not MOTMI.
_INITIALISM_STOPWORDS = {'the', 'of', 'and', 'at', 'in', 'for', 'a', 'an', 'on', '&'}


def _is_initialism_of(key, venue_name):
    """True if `key` is an acronym-shaped self-abbreviation of `venue_name`.

    Venues routinely refer to themselves by their initials on their own site
    ("SRC" on secretrisoclub.com), which the extractor faithfully emits as the
    location name. Substring and Levenshtein tests both miss that relationship —
    "src" is neither contained in nor similar to "secret riso club" — so the
    acronym has to be built explicitly. Deliberately narrow: only bare
    alphanumeric keys of 2-6 characters, and only an exact initials match.
    """
    if not key or not venue_name:
        return False
    if len(key) < 2 or len(key) > 6 or not key.isalnum():
        return False
    words = [w for w in re.findall(r'[a-z0-9]+', venue_name.lower())
             if w not in _INITIALISM_STOPWORDS]
    if len(words) < 2:
        return False
    return key.lower() == ''.join(w[0] for w in words)


# How many linked locations a website may have before the WEAK arms of
# `_website_home_venue` (token-prefix, lone is_primary) stop trusting it. The
# strong arms (name identity, name identity after stripping a trailing
# parenthetical) are self-limiting and ungated: a linked row that carries the
# organizer's OWN name is the organizer's venue however many branches the site
# also lists. Measured 2026-09-09 over every 120-day crawl_events group the
# branch can reach (1,503 groups / 5,197 rows): 6 and 10 are indistinguishable,
# and removing the gate entirely reintroduces exactly the aggregator mistakes
# this fallback must not make (GrowNYC's 43 greenmarkets -> Union Square via a
# lone is_primary, QPL's 52 branches -> QPL Central via prefix).
HOME_VENUE_MAX_LINKED = 6

# A trailing word that names the FEED rather than the organizer ("NYU Events",
# "Lincoln Center Presents", "Montefiore Einstein Events Calendar").
_SITE_NAME_TRAILING_GENERIC = {'events', 'event', 'calendar', 'calendars',
                               'presents', 'programs', 'tickets'}
_VENUE_PARENTHETICAL_RE = re.compile(r'\s*\([^()]*\)\s*$')


def _site_name_tokens(website_name):
    toks = _normalize_location_name(website_name or '').split()
    while len(toks) > 1 and toks[-1] in _SITE_NAME_TRAILING_GENERIC:
        toks = toks[:-1]
    return toks


def _is_token_prefix(short_toks, long_toks):
    return (len(short_toks) >= 2 and len(long_toks) > len(short_toks)
            and long_toks[:len(short_toks)] == short_toks)


def _home_name_parts(name):
    """(squashed identity, area qualifier) for a home-venue name comparison.

    The area qualifier must travel with the key, because `_normalize_location_name`
    COLLAPSES it: "NYU Brooklyn" normalizes to the bare brand "nyu", which makes
    it an exact match for the website "NYU Events" and pins all 184 of NYU's
    virtual/unspecified rows to 370 Jay St instead of Washington Square. That is
    the bare-brand catch-all (memory `brand_borough_alias_is_bare_brand_catchall`);
    two names are the same name only when they collapsed the SAME qualifier.
    """
    norm, area = _normalize_location_name_parts(name or '')
    return _squash_identity(norm), area


def _website_home_venue(linked, website_name, max_linked=None):
    """The ORGANIZER'S OWN venue among the several locations a website links to.

    Policy: a venue-less/virtual event maps to the organizer's physical location
    (`virtual_events_map_to_organizer_location`). Step 7 does that for a
    single-venue website; this does it for a multi-venue one, which otherwise
    gets location_id NULL and is never exported at all (`export_events` INNER
    JOINs locations).

    Arms, strongest first; an arm that matches 2+ linked venues is AMBIGUOUS and
    aborts the search - between two venues, unmapped is the honest answer:
      1. the linked venue whose name IS the website's name,
      2. same, ignoring a trailing parenthetical qualifier
         ("Long Island University (LIU)", "Brooklyn Public Library (Central Library)"),
      3. the one whose name is a leading token-prefix of the website's name or
         vice versa, both sides 2+ tokens ("Riverside Park" <- "Riverside Park
         Conservancy"; "NYU Tisch Events" -> "NYU Tisch School of the Arts"),
      4. the single `website_locations.is_primary` row, if exactly one is marked.
    Arms 3 and 4 additionally require few linked locations (HOME_VENUE_MAX_LINKED).

    Deliberately NOT a Levenshtein threshold: measured over the 145 multi-venue
    placeholder triples, 0.6-0.7 scores name BRANCHES, not the organizer
    ("Yonkers Public Library" 0.70 "Grinton I. Will Library", "NJ State Parks"
    0.69 "Leonardo State Marina", "It's In Queens" 0.62 "Astoria").
    """
    if not linked or len(linked) < 2:
        return None
    max_linked = HOME_VENUE_MAX_LINKED if max_linked is None else max_linked
    site_toks = _site_name_tokens(website_name)
    site_parts = _home_name_parts(' '.join(site_toks))

    def pick(matches):
        return matches[0] if len(matches) == 1 else None

    if site_parts[0]:
        if (m := [l for l in linked if _home_name_parts(l.get('name')) == site_parts]):
            return pick(m)
        if (m := [l for l in linked
                  if _home_name_parts(_VENUE_PARENTHETICAL_RE.sub('', l.get('name') or ''))
                  == site_parts]):
            return pick(m)
    if len(linked) > max_linked:
        return None
    if site_toks:
        def _vtoks(loc):
            vnorm, varea = _normalize_location_name_parts(loc.get('name') or '')
            return vnorm.split() if varea == site_parts[1] else []
        if (m := [l for l in linked
                  if _is_token_prefix(_vtoks(l), site_toks)
                  or _is_token_prefix(site_toks, _vtoks(l))]):
            return pick(m)
    if len(m := [l for l in linked if l.get('is_primary')]) == 1:
        return m[0]
    return None


def _single_linked_venue(locations_map, website_id):
    """The one venue a website is linked to, or None if it isn't single-venue."""
    if not website_id:
        return None
    linked = locations_map.get('website_linked', {}).get(website_id, [])
    return linked[0] if len(linked) == 1 else None


# Roving organizers. Step 3.5 (single-venue website authority) has a
# Levenshtein arm that accepts any name scoring >= 0.6 against the one venue a
# website is linked to. For a real venue's own site that is the right loose
# catch ("Regal" from one Regal's site, "Barbaralee Theater" from The Public).
# For an ORGANIZER it silently relocates other people's venues: under Lit
# Society (linked to Temple Bar) "Penrose Bar" resolved to Temple Bar; under
# CycleBar NYC (linked to the NoHo studio) every other branch landed in NoHo;
# under NYC DSA every "<Group> Office" became the DSA office. The flag
# `websites.roving_organizer` turns that arm off for such sites, so an
# unrecognised venue string stays unmapped (dropped from the map) instead of
# being wrong on it. Venue-less / placeholder captions still land on the
# organizer via `_is_venueless_placeholder` + Step 7, per
# `virtual_events_map_to_organizer_location`.
#
# Why a hand-set flag and not a heuristic: it was measured. Over 66,941
# distinct crawl_events triples (2026-09-04, .scratch/loc0904/), "3+ recent
# venue strings foreign to the linked venue" flagged 310 websites, then 262
# after requiring no shared word — and still swept in MoMA, the Whitney, the
# Public Theater, NYBG, Green-Wood and every museum whose feed names its own
# rooms, gardens and wings; those sub-spaces are exactly what the Levenshtein
# arm is for, and "Everett Children's Adventure Garden" is not lexically
# distinguishable from "Penrose Bar". A person can tell them apart in one
# look at `roving_candidates`, so that is the contract: the report proposes,
# the flag decides.
ROVING_MIN_FOREIGN_VENUES = 3
ROVING_WINDOW_DAYS = 60

# A location string that names no venue: the extractor's own placeholders and
# "somewhere in the city" labels. For a roving organizer these still fall
# back to its linked venue (the organizer's home), which is the policy for
# venue-less events; only a string that looks like SOMEBODY'S venue is refused.
_ROVING_PLACEHOLDER_RE = re.compile(
    r'^(?:not specified|unspecified|location (?:tba|tbd)|tba|tbd|'
    r'to be (?:announced|determined|confirmed)|various\b.*|multiple\b.*|'
    r'online\b.*|virtual\b.*|zoom\b.*|livestream\b.*|.*\bcalendar|'
    r'new york city|nyc|new york)$')


_CITY_LEVEL_NAMES = None


def _city_level_names():
    """The city-level generic names only ("new york", "nyc", ...) — NOT the
    neighbourhood/borough geotags. A bare neighbourhood under a roving
    organizer is better served by its placemarker row ("Midtown Manhattan
    (exact location unspecified)") than by the organizer's office: measured
    2026-09-04, treating geotags as placeholders moved 34 Municipal Art
    Society "Midtown Manhattan" tours and NYC DSA's "Kew Gardens" meetings
    onto the organizers' offices."""
    global _CITY_LEVEL_NAMES
    if _CITY_LEVEL_NAMES is None:
        _CITY_LEVEL_NAMES = frozenset(
            g.strip().lower() for g in city_config.generic_location_names() if g)
    return _CITY_LEVEL_NAMES


def _is_venueless_placeholder(normalized_loc):
    """True if a normalized location string names no venue (see above)."""
    if not normalized_loc:
        return True
    if normalized_loc in _city_level_names():
        return True
    return bool(_ROVING_PLACEHOLDER_RE.match(normalized_loc))


def roving_candidates(website_linked, recent_venue_strings,
                      min_foreign=ROVING_MIN_FOREIGN_VENUES):
    """Single-linked website ids whose recent crawl_events name `min_foreign`+
    distinct venues foreign to the linked one — CANDIDATES for the hand-set
    `websites.roving_organizer` flag (see the block comment above for why the
    flag is not set from this directly). `scripts/roving_candidates.py` prints
    them with their venue strings for review.
    """
    roving = set()
    for website_id, linked in (website_linked or {}).items():
        if len(linked) != 1:
            continue
        home = _normalize_location_name(linked[0].get('name') or '')
        home_tokens = _roving_tokens(home)
        if not home_tokens:
            continue
        foreign = set()
        for raw in (recent_venue_strings or {}).get(website_id, {}):
            norm = _normalize_location_name(raw)
            if not norm or norm in home or home in norm:
                continue
            # A string that shares ANY word with the home venue is a room,
            # wing, garden or department of it ("The Gym at Judson Church",
            # "AMC Theatres" under AMC Kips Bay, "Everett Children's Adventure
            # Garden" under the Botanical Garden) — the sub-space shape Step
            # 3.5 exists to catch. Only a string with no word in common is
            # evidence of somebody else's venue.
            if _roving_tokens(norm) & home_tokens:
                continue
            foreign.add(norm)
        if len(foreign) >= min_foreign:
            roving.add(website_id)
    return roving


_ROVING_STOP = frozenset({'the', 'of', 'at', 'and', 'in', 'on', 'for', 'a', 'an', 'to',
                          'de', 'la', 'le', 'du', 'des', 'el', 'los', 'las'})


def _roving_tokens(normalized):
    """Words of a normalized venue string that can carry identity (drops
    articles/prepositions and 1-2 letter fragments)."""
    return {w for w in normalized.split() if len(w) >= 3 and w not in _ROVING_STOP}


def _leftover_reconciles(token, others):
    """True if `token` plausibly refers to the same thing as some token in
    `others` — a typo (high Levenshtein ratio) or a hyphen-join / containment
    ("hudson" ⊂ "midhudson"). Used to tell "Saint/St"-style noise apart from a
    genuine venue-identity conflict ("BCC" vs "DEP", "Java" vs "Maple").

    Two NUMBERS reconcile only by VALUE, never by containment: containment
    reconciled "6" with "66" and "15" with "155", which is one of the ways Pier 6
    reached Pier 66. Zero-padding ("P.S. 006" / "PS 6") and an ordinal suffix
    ("Beach 67 Street" / "Beach 67th Street") still reconcile, since both sides
    denote the same value.

    Deliberately scoped to number-vs-number. A number against an ALPHANUMERIC
    token is left to the containment rule, because that pairing is how a source's
    spacing drifts from a curated alternate name rather than how two venues
    differ — measured, refusing it un-pinned "74 East 4th Street" from La MaMa's
    "74a East 4th Street" alt, "CB2 Conference Room" from Manhattan CB2, and
    "Bronx 111E 210th St" from "111 E 210th St"."""
    for other in others:
        n_tok, n_other = _token_number(token), _token_number(other)
        if n_tok is not None and n_other is not None:
            if n_tok == n_other:
                return True
            continue
        if token in other or other in token:
            return True
        if _calculate_levenshtein_ratio(token, other) >= 0.8:
            return True
    return False


# Sentinel marking a street address shared by 2+ distinct venues in the
# addresses tier. Address matching skips these — it can't disambiguate which
# venue an event at that address belongs to.
_AMBIGUOUS_ADDRESS = object()


# A trailing postal address on a venue name: a separator, a house number and
# street, then whatever city/state cruft, anchored by a 5-digit ZIP.
#
# The ZIP is the whole point — it is what distinguishes a genuine address tail
# from a room, stage, branch or cross-street suffix that must be preserved
# ("Bartow Community Center - Room 31", "Montague Store - 122 Montague St.",
# "NY - 14TH ST. Mainstage", "Entrance - 34th Avenue between 77th and 78th
# Streets in Travers Park"). Without it this would shred those.
_TRAILING_POSTAL_ADDRESS_RE = re.compile(
    r'\s*[,;:–—-]\s*'                     # separator
    r'\d+[A-Za-z]?\s+'                    # house number
    r'[^,]{2,40}?'                        # street
    r'(?:,[^,]{0,40}?){0,3}'              # optional unit / city / state parts
    r',?\s*\b\d{5}(?:-\d{4})?\b'          # the ZIP
    r'[\s,]*(?:USA|United States)?\s*$',
    re.I)


def _strip_trailing_postal_address(name):
    """Return `name` with a trailing full postal address removed, or `name`.

    Only used as a last-resort retry inside `get_location_id` (see Step 8 there
    for the measured reason it must not run as an up-front normalization).
    """
    if not name:
        return name
    stripped = _TRAILING_POSTAL_ADDRESS_RE.sub('', name).strip(' ,;:-–—')
    # Never reduce a name to nothing, to a bare number, or to a stub.
    if not stripped or stripped.isdigit() or len(stripped) < 3:
        return name
    return stripped


def _normalize_location_name(name):
    """Normalizes a location name for matching."""
    return _normalize_location_name_parts(name)[0]


def _normalize_location_name_parts(name):
    """Normalize `name`, and report which area qualifier the collapse consumed.

    Returns `(normalized, area_token)`. `area_token` is the
    `city_config.city_area_tokens()` entry stripped off the END of the name
    ("Downtown Brooklyn" -> ("downtown", "brooklyn")), or None when nothing was
    stripped. That token is the ONLY information the collapse destroys which
    still names a different place, so it is what `_area_qualifier_conflict`
    needs to tell "Downtown Brooklyn" apart from "Downtown NYC" after both have
    become the bare key "downtown". Kept as one function with
    `_normalize_location_name` so the two can never disagree about what was
    stripped.
    """
    if not name:
        return "", None

    # Strip diacritics so "Café" matches "Cafe", "Jardín" matches "Jardin".
    name = ''.join(
        c for c in unicodedata.normalize('NFKD', name)
        if not unicodedata.combining(c)
    )
    # Normalize "&" and "+" to "and" so "Art & Architecture" matches "Art and Architecture".
    name = re.sub(r'\s*[&+]\s*', ' and ', name)

    # A period used as a separator with no space after it ("St.Albans Library",
    # "Mt.Vernon Library") would otherwise be *deleted* by the punctuation strip
    # below and fuse the two words ("stalbans library"), which matches nothing.
    # Restore the space instead. Deliberately requires two letters on BOTH sides
    # so initialisms keep collapsing the way they always have ("P.S. 321",
    # "A.R.T.", "J.F.K." are untouched) and no decimal or version number is
    # split.
    name = re.sub(r'(?<=[A-Za-z][A-Za-z])\.(?=[A-Za-z][A-Za-z])', ' ', name)

    original_lower = name.lower()
    has_dash_before_borough = any(
        f'- {b}' in original_lower or f'_{b}' in original_lower
        for b in city_config.borough_tokens()
    )

    normalized = re.sub(r'[^\w\s]', '', original_lower)

    if normalized in ['virtual', 'online', 'livestream', 'private residence',
                      'various locations', 'zoom', 'unknown venue']:
        return "", None
    if len(normalized) > 15 and normalized.startswith('the '):
        normalized = normalized[4:]

    # Strip trailing state abbreviations/names (e.g., "Brooklyn, NY" -> "brooklyn")
    suffixes = city_config.city_area_tokens()
    area_token = None
    state_suffixes = city_config.state_suffixes()
    for ss in state_suffixes:
        if normalized.endswith(ss) and len(normalized) > len(ss) + 1:
            stripped = normalized[:-len(ss)].strip()
            # See BARE_ONLY_GENERIC_WORDS: don't collapse to a bare generic token.
            if ' ' not in stripped and stripped in BARE_ONLY_GENERIC_WORDS:
                break
            normalized = stripped
            # "New York" is both a state suffix and the city's own name, so this
            # branch — not the area-token loop below — is what consumes it in
            # "Downtown New York". Record it, or that string stays
            # indistinguishable from "Downtown Brooklyn". Suffixes that are only
            # ever states ("ny", "nj") name no area and are not recorded.
            if ss.strip() in suffixes:
                area_token = ss.strip()
            break

    if normalized in suffixes:
        return "", None

    if not has_dash_before_borough:
        for suffix in suffixes:
            if normalized.endswith(f' {suffix}') and len(normalized) > len(suffix) + 2:
                stripped = normalized[:-len(f' {suffix}')].strip()
                # Don't collapse a venue to a bare generic token (e.g.
                # "Gallery Brooklyn" -> "gallery"), which would then exact-match
                # any unrelated event whose location is just that word. Keep the
                # borough so the name stays specific.
                if ' ' not in stripped and stripped in BARE_ONLY_GENERIC_WORDS:
                    break
                normalized = stripped
                area_token = suffix
                break

    return " ".join(normalized.split()), area_token


@functools.lru_cache(maxsize=65536)
def _key_token_sets(key):
    """(all tokens, tokens of length >= 4) for a locations-map key.

    Keys are constant for a run and every crawl_event's fuzzy tier walks the
    same keys, so the split is cached rather than redone ~2M times per run.
    """
    key_all = frozenset(key.split())
    return key_all, frozenset(t for t in key_all if len(t) >= 4)


@functools.lru_cache(maxsize=200000)
def _calculate_levenshtein_ratio(s1, s2):
    """Calculates the Levenshtein distance ratio between two strings.

    Cached: the fuzzy tripwire compares each crawl_event name against the same
    locations-map keys, so ~99% of calls per run repeat an earlier pair.
    """
    if not s1 or not s2:
        return 0.0
    if len(s1) < len(s2):
        return _calculate_levenshtein_ratio(s2, s1)
    if len(s2) == 0:
        return 1.0

    previous_row = range(len(s2) + 1)
    for i, c1 in enumerate(s1):
        current_row = [i + 1]
        for j, c2 in enumerate(s2):
            insertions = previous_row[j + 1] + 1
            deletions = current_row[j] + 1
            substitutions = previous_row[j] + (c1 != c2)
            current_row.append(min(insertions, deletions, substitutions))
        previous_row = current_row

    distance = previous_row[-1]
    return (len(s1) + len(s2) - distance) / (len(s1) + len(s2))


def _normalize_street_address(address_str):
    """Normalize a street address for matching.

    Handles common abbreviations: Ave/Avenue, St/Street, Blvd/Boulevard, etc.
    E.g., "347 Davis Avenue" -> "347 davis ave"
    """
    if not address_str:
        return None

    addr = address_str.lower().strip()

    # Common street type abbreviations (normalize to short form)
    replacements = [
        ('avenue', 'ave'),
        ('street', 'st'),
        ('boulevard', 'blvd'),
        ('drive', 'dr'),
        ('road', 'rd'),
        ('place', 'pl'),
        ('court', 'ct'),
        ('lane', 'ln'),
        ('parkway', 'pkwy'),
        ('highway', 'hwy'),
        ('east', 'e'),
        ('west', 'w'),
        ('north', 'n'),
        ('south', 's'),
    ]
    for long_form, short_form in replacements:
        # Replace as whole word (with word boundaries)
        addr = re.sub(r'\b' + long_form + r'\b', short_form, addr)
    addr = _join_house_unit_letter(addr)  # "112 a mont sec ave" → "112a …"

    return addr if len(addr) >= 5 else None


def _extract_street_address(full_address):
    """Extract just the street number and name from a full address.

    E.g., "347 Davis Ave, Staten Island, NY 10310, USA" -> "347 davis ave"
    """
    if not full_address:
        return None
    # Take everything before the first comma (or the whole thing if no comma)
    street_part = full_address.split(',')[0].strip()
    if not street_part or len(street_part) < 5:
        return None
    # Require a leading house number. Without this, a value like "Harbor" (from a
    # venue whose address is literally "Harbor, Frankfort, NY") or a bare park
    # name ("Bryant Park, New York") becomes an address key and collides with
    # unrelated queries. Real street addresses start with a number; venues are
    # matched by name elsewhere.
    if not re.match(r'\d', street_part):
        return None
    return _normalize_street_address(street_part)


# How close a name-prefixed location and a bare-address sibling must sit to be
# the same building when their address cities are spelled differently
# ("Brooklyn Heights" vs "Brooklyn" at 334 Furman St, 0.2 km apart). The
# same-key pairs that are NOT one place are towns apart: 1 Museum Dr is
# Greenwich CT and Roslyn NY (23 km), 1 Ocean Pkwy is Massapequa and Wantagh
# (7 km). Same-place pairs measured 2026-10-07 sit within 0.55 km.
_PREFIXED_ADDRESS_SAME_PLACE_M = 1000

# A co-tenant counts as NAMED only on a name at least this long, so a stub row
# name cannot claim an address from a passing word.
_MIN_COTENANT_NAME_LEN = 6


def _name_prefixed_address_keys(address):
    """Strict-tier keys of an address that LEADS with a venue name, else empty.

    `_extract_street_address` refuses "Madison Square Park, 11 Madison Ave, …"
    (no leading house number), so such a row never enters the strict tier, and a
    bare-address sibling owns the key alone. These keys never own a key either.
    They only register the row as a CO-TENANT of that building (see
    `_address_tier_match`).

    Returns the strict parse of the first comma part that reads as a street
    address ("l, 6409, 338 Moffat St" skips the bare "6409"), plus the loose key
    for spellings the strict parser keeps apart.
    """
    if not address or _extract_street_address(address):
        return set()
    keys = set()
    parts = address.split(',')
    for i, part in enumerate(parts):
        if re.match(r'\s*\d', part) and _extract_street_address_loose(part):
            key = _extract_street_address(','.join(parts[i:]))
            if key:
                keys.add(key)
                break
    loose = _extract_street_address_loose(address)
    if loose:
        keys.add(loose)
    return keys


def _plain_words(text):
    """Lowercase `text` to space-separated alphanumeric words, padded for
    word-boundary containment tests."""
    return ' ' + ' '.join(re.findall(r'[a-z0-9]+', (text or '').lower())) + ' '


def _names_location(info, venue_words):
    """Whether `venue_words` (from `_plain_words`) names location `info`."""
    for name in {info.get('name') or '', _normalize_location_name(info.get('name') or '') or ''}:
        words = _plain_words(name)
        if len(words.strip()) >= _MIN_COTENANT_NAME_LEN and words in venue_words:
            return True
    return False


def _alias_names_anothers_address(locations_map, alias_key, target, venue_text, website_id):
    """A website-scoped alias that is a bare street address some OTHER row owns.

    NYU Events w590 carried "105 East 17th Street" (and "… St") as aliases of
    the generic NYU campus row (70 Washington Sq S), written before NYU Wagner
    had its own row at 105 E 17th St, so every event there kept landing on the
    campus (BL25, 2026-11-17; the 09-22 and 10-06 over-merge runs record the
    same mis-pin). A location's own street address is the stronger identity:
    the alias yields when its target's address is elsewhere and at least one
    location's own address is the alias, but only when the address tier can
    name ONE such row for this source; a building it cannot decide between
    (Brooklyn CB3's "1368 Fulton St" alias: three rows own that address, none
    linked to w412) keeps the curated alias rather than going unmapped.
    """
    key = _extract_street_address(alias_key)
    if not key or not isinstance(target, dict):
        return False
    target_key = _extract_street_address(target.get('address') or '')
    if not target_key or target_key == key:
        return False
    owner = _address_tier_match(locations_map, key, venue_text, website_id)
    return (owner is not None and owner is not _AMBIGUOUS_ADDRESS
            and owner.get('id') != target.get('id'))


def _ambiguous_address_pick(locations_map, key, venue_text, website_id=None):
    """One owner of an AMBIGUOUS strict address key, or `_AMBIGUOUS_ADDRESS`.

    Several rows can own one building's address (NYU Wagner and two of its
    event rooms at 105 E 17th St). The source still picks one when its venue
    text names exactly one owner, or else when exactly one owner is linked to
    the publishing website (`website_locations`). NYU Events w590's "105 East
    17th Street" otherwise fell through to the generic NYU campus pin
    (BL25, 2026-11-17).
    """
    owners = locations_map.get('address_owners', {}).get(key) or []
    if len(owners) < 2:
        return _AMBIGUOUS_ADDRESS
    venue_words = _plain_words(venue_text)
    named = [o for o in owners if _names_location(o, venue_words)]
    if len(named) == 1:
        return named[0]
    if website_id is not None:
        linked_ids = {l.get('id') for l in
                      locations_map.get('website_linked', {}).get(website_id, ())}
        linked = [o for o in (named or owners) if o.get('id') in linked_ids]
        if len(linked) == 1:
            return linked[0]
    return _AMBIGUOUS_ADDRESS


def _address_tier_match(locations_map, key, venue_text, website_id=None):
    """The strict address tier's answer for `key`, given the source's venue text.

    The bare-address owner answers, unless the source NAMES exactly one
    name-prefixed co-tenant of the same building and does not name the owner:
    Turnstile's "10 South Street" + "Battery Maritime Building lobby" is the
    Battery Maritime Building, not Cipriani South Street, which owns the bare
    key.

    Co-tenants deliberately do not make the key AMBIGUOUS. Measured 2026-10-07
    over every crawl_event at the 27 contested keys, that blanket rule unpinned
    45 wrong matches (Pier 57 events on City Winery) and 51 right ones
    (Hidden Jewel Box inside Port Authority, Bronx River Art Center inside West
    Farms Rapids Park's borrowed address). It also undid a curated choice:
    Last Frontier 4010 is name-prefixed precisely so that bare 520 Kingsland Ave
    means Kingsland Wildflowers 1511. A name-prefixed address says the row does
    not claim the bare building address; which tenant a bare address means is
    data, fixed per building.

    A key several rows own outright is AMBIGUOUS; `_ambiguous_address_pick`
    still answers when the source names one owner or links exactly one.
    """
    match = locations_map.get('addresses', {}).get(key) if key else None
    if match is _AMBIGUOUS_ADDRESS:
        return _ambiguous_address_pick(locations_map, key, venue_text, website_id)
    if match is None:
        return match
    cotenants = locations_map.get('address_cotenants', {}).get(key)
    if not cotenants:
        return match
    venue_words = _plain_words(venue_text)
    if _names_location(match, venue_words):
        return match
    named = [c for c in cotenants if _names_location(c, venue_words)]
    return named[0] if len(named) == 1 else match


def _same_address_place(a, b):
    """Whether two locations that share a street key are plausibly one building.

    A different state is never the same place. The same address city is. Anything
    else must sit within `_PREFIXED_ADDRESS_SAME_PLACE_M`.
    """
    city_a, state_a = _parse_city_state(a.get('address'))
    city_b, state_b = _parse_city_state(b.get('address'))
    if state_a and state_b and state_a != state_b:
        return False
    if city_a and city_a == city_b:
        return True
    return _within_metres(a, b, _PREFIXED_ADDRESS_SAME_PLACE_M)


# US state abbreviations, used to parse the "City, ST" tail of an address.
_US_STATES = {
    'AL', 'AK', 'AZ', 'AR', 'CA', 'CO', 'CT', 'DE', 'FL', 'GA', 'HI', 'ID',
    'IL', 'IN', 'IA', 'KS', 'KY', 'LA', 'ME', 'MD', 'MA', 'MI', 'MN', 'MS',
    'MO', 'MT', 'NE', 'NV', 'NH', 'NJ', 'NM', 'NY', 'NC', 'ND', 'OH', 'OK',
    'OR', 'PA', 'RI', 'SC', 'SD', 'TN', 'TX', 'UT', 'VT', 'VA', 'WA', 'WV',
    'WI', 'WY', 'DC',
}


def _parse_city_state(address):
    """Parse the (city, state) tail of a US address string.

    "9003 Bergenline Ave, North Bergen, NJ 07047, USA" -> ("north bergen", "NJ")
    "Central Park, New York, NY, USA"                   -> ("new york", "NY")
    Returns (None, None) when no recognizable "City, ST" tail is present.
    """
    if not address:
        return (None, None)
    parts = [p.strip() for p in address.split(',') if p.strip()]
    if parts and parts[-1].upper() in ('USA', 'US', 'UNITED STATES'):
        parts = parts[:-1]
    if len(parts) < 2:
        return (None, None)
    m = re.match(r'^([A-Za-z]{2})(?:\s+\d{5}(?:-\d{4})?)?$', parts[-1])
    if not m:
        return (None, None)
    state = m.group(1).upper()
    if state not in _US_STATES:
        return (None, None)
    return (parts[-2].lower(), state)


def _is_city_placemarker(info, city):
    """Whether a candidate represents this municipality rather than a venue.

    City pins have a city-only postal address, or our explicit unspecified-
    location marker. A station/library whose address happens to be in the
    city is not a city pin.
    """
    name = info.get('name') or ''
    if _UNSPECIFIED_LOCATION_MARKER_RE.search(name):
        return _normalize_location_name(
            _UNSPECIFIED_LOCATION_MARKER_RE.sub('', name)) == city
    address = info.get('address') or ''
    address_city, state = _parse_city_state(address)
    return bool(state and address_city == city
                and address.split(',')[0].strip().lower() == city)


# Sentinel class for the city's own names ("NYC", "New York", "New York City"),
# which denote the whole city rather than one area inside it. Not a possible
# normalized token, so it can never collide with a real one.
_CITY_WIDE_CLASS = '\x00city'


def _area_qualifier_class(token):
    """Collapse equivalent spellings of one area qualifier to a single class.

    "the bronx" and "bronx" are one place; so are the city's own names ("nyc",
    "new york", "new york city"), which sources use interchangeably. Everything
    else — each borough, "long island" — is its own class. Derived from the
    active city config, so no NYC strings live in engine code.
    """
    if not token:
        return None
    token = re.sub(r'^the\s+', '', token.strip().lower())
    if token in _city_self_tokens():
        return _CITY_WIDE_CLASS
    return token


@functools.lru_cache(maxsize=1)
def _city_self_tokens():
    """Normalized spellings that name the CITY itself rather than a sub-area."""
    names = {city_config.city_name(), city_config.city_short(),
             city_config.metro_name(), city_config.region_tag_token()}
    out = set()
    for n in names:
        n = re.sub(r'[^\w\s]', '', (n or '').lower()).strip()
        if n:
            out.add(n)
            out.add(re.sub(r'\s+city$', '', n).strip())
    return {t for t in out if t}


def _area_qualifier_conflict(raw_text, candidate_info, area_classes=None):
    """True if the source and the candidate name DIFFERENT area qualifiers.

    `_normalize_location_name` strips a trailing borough/city qualifier, which
    is what lets a source that only said "Midtown" reach "Midtown Manhattan".
    But the collapse is lossy on BOTH sides, so it also fuses qualifiers that
    name different places: "Downtown NYC", "Downtown Manhattan" and "Downtown
    Brooklyn" all become the bare key "downtown", and every one of them landed
    on the Downtown Brooklyn geotag.

    The prefix/fuzzy tier cannot use the brand-family guard to tell these apart
    (see the note there — it un-pinned 2,971 correctly-matched rows, because by
    the time that tier runs, a spelled-out branch is indistinguishable from a
    bare brand). This restores exactly the bit that was destroyed instead: it
    fires ONLY when both sides actually carried a qualifier and the two name
    different areas. A source that named no area ("Midtown") still resolves, and
    a source that agrees ("Green Room NYC" -> "Green Room NYC") is untouched.

    `area_classes` maps location_id -> every area a location is CURATED to
    answer to, gathered in build_locations_map from its name, its global
    alternate names and its short_name. A curated alias is an explicit
    statement that a spelling refers to this venue, so "Lower Manhattan"
    aliased as "Downtown NYC" accepts a source that says "Downtown NYC" —
    while Downtown Brooklyn, which claims no such alias, still rejects it.
    """
    cand_classes = (area_classes or {}).get((candidate_info or {}).get('id'))
    if cand_classes is None:
        cand_class = _area_qualifier_class(
            _normalize_location_name_parts((candidate_info or {}).get('name') or '')[1])
        cand_classes = {cand_class} if cand_class else set()
    if not cand_classes or cand_classes == {_CITY_WIDE_CLASS}:
        # A row we only ever called "<Name> New York" claims the whole city, so
        # a source naming a borough INSIDE it adds specificity rather than
        # contradicting: "The Meadows Brooklyn" is "The Meadows New York"
        # (loc 869, 17 Meadow St, Brooklyn). The reverse is not symmetric and is
        # handled below — a source saying "Downtown NYC" is VAGUER than a row
        # specifically named "Downtown Brooklyn", and must not claim it.
        return False
    src_classes = set()
    for part in re.split(r'[,/]', raw_text or ''):
        # A segment that IS an area name on its own ("…, Brooklyn") carries no
        # venue name for the trailing-qualifier split to strip, so it would
        # otherwise contribute nothing. Test the whole segment against the
        # candidate's own curated classes — and use it ONLY to establish
        # AGREEMENT, never conflict. `_area_qualifier_class` is a normalizer
        # that echoes anything it does not recognize, so treating a whole
        # segment as a class in general would invent areas out of venue names
        # ("city hall park"). Matching against cand_classes is safe because
        # that set contains only real curated areas for this location, and the
        # check can only ever cancel a rejection, never add one.
        whole = _area_qualifier_class(part.strip().lower())
        if whole is not None and whole in cand_classes:
            return False
        # A segment carrying a house number is an ADDRESS, not a venue name, so
        # its trailing city is a postal tail rather than a qualifier — the
        # comma split alone does not catch "…(between 31st & 32nd Streets) New
        # York" (loc 3497, whose street address matches exactly).
        if any(ch.isdigit() for ch in part):
            continue
        src_class = _area_qualifier_class(
            _normalize_location_name_parts(part)[1])
        if src_class is not None:
            src_classes.add(src_class)
    # AGREEMENT WINS over a vaguer conflicting segment. A source often names
    # the brand city-wide and then pins the branch in another field:
    # "Holland Bikes NYC" + "131 Concord Street, Brooklyn" carries both a
    # city-wide qualifier and "Brooklyn", and the Brooklyn branch (loc 8839) is
    # the exact address match. Rejecting on the city-wide segment alone sent it
    # to the Central Park branch instead (measured 2026-09-01). So a conflict
    # requires that NO segment agrees with the candidate.
    if src_classes & cand_classes:
        return False
    return bool(src_classes)


def _region_conflict(raw_text, candidate_info, city_states):
    """True if `raw_text`'s address tail names a city in a conflicting state.

    Guards the heuristic match tiers (alternate-name/short-name/prefix/fuzzy)
    against bare-name collisions across municipalities — e.g. a "Columbus Park,
    199 W Franklin St, Hackensack, NJ" event fuzzy-matching "Columbus Park" in
    Manhattan. The city->state knowledge is learned from the DB's own location
    addresses (see build_locations_map), so the engine stays city-agnostic.

    Conservative by construction to avoid false positives: it only inspects the
    comma/slash-delimited segments AFTER the first comma (the address tail, not
    the venue name), and a segment must EQUAL a known city — modulo a trailing
    state/zip — to count. This ignores city words embedded in a venue name
    ("Elizabeth Catlett Art Space", "Fairfield Inn") or in a street ("50 Madison
    Ave"), and only fires when the named city maps to a single state in the data
    that differs from the candidate's.
    """
    if not raw_text or ',' not in raw_text or not city_states:
        return False
    _, cand_state = _parse_city_state((candidate_info or {}).get('address') or '')
    if not cand_state:
        return False
    tail = raw_text.split(',', 1)[1]
    for seg in re.split(r'[,/]', tail):
        toks = seg.split()
        if len(toks) >= 2 and toks[-1].upper() in _US_STATES:
            toks = toks[:-1]
        if toks and re.fullmatch(r'\d{5}(?:-\d{4})?', toks[-1]):
            toks = toks[:-1]
        states = city_states.get(_normalize_location_name(' '.join(toks)))
        if states and len(states) == 1 and cand_state not in states:
            return True
    return False


_ADDR_STREET_TYPES = sorted(
    # City-specific street NAMES that act as a type ("broadway", "bowery", the
    # Bronx's "concourse") come from `processor.address` in the city config.
    # "ter" is the abbreviated form Google returns for Terrace ("6 River Ter.",
    # loc 4080). Without it the DB side of the comparison doesn't parse as a
    # street at all, so "6 River Terrace" never matched "6 River Ter." and the
    # sublocation exported redundantly. `_ADDR_LONG_TO_SHORT` folds the long
    # form onto it; 'terrace' stays in the set so `_ADDR_TYPE_WORDS` keeps
    # recognizing the spelled-out word.
    {'st', 'ave', 'blvd', 'dr', 'rd', 'pl', 'ct', 'ln', 'pkwy', 'hwy',
     'way', 'sq', 'ter', 'terrace', 'tpke'}
    | set(city_config.address_extra_street_types()),
    key=len, reverse=True,
)
# Street names that can stand alone with no preceding name word (e.g. "350 Bowery").
_ADDR_STANDALONE_TYPES = set(city_config.address_standalone_street_names())
_ADDR_LONG_TO_SHORT = {
    'avenue': 'ave', 'street': 'st', 'boulevard': 'blvd', 'drive': 'dr',
    'road': 'rd', 'place': 'pl', 'court': 'ct', 'lane': 'ln',
    'parkway': 'pkwy', 'highway': 'hwy', 'east': 'e', 'west': 'w',
    'north': 'n', 'south': 's', 'turnpike': 'tpke', 'square': 'sq',
    'terrace': 'ter',
    # "Saint Marks Ave" → "St Marks Ave" (matches DB form "St Marks Ave")
    'saint': 'st',
    # "Adam Clayton Powell Junior Boulevard" → "... Jr Blvd" (Google's form;
    # loc 3584, run1208 address scan)
    'junior': 'jr',
}
_ADDR_WORD_NUMS = {
    'first': '1st', 'second': '2nd', 'third': '3rd', 'fourth': '4th',
    'fifth': '5th', 'sixth': '6th', 'seventh': '7th', 'eighth': '8th',
    'ninth': '9th', 'tenth': '10th', 'eleventh': '11th', 'twelfth': '12th',
}
_ADDR_PATTERN = re.compile(
    r'(\d+(?:-\d+)?)\s+(?:([\w.&\'\- ]+?)\s+)?(' + '|'.join(_ADDR_STREET_TYPES) + r')\b\.?',
    re.IGNORECASE,
)
# Abbreviated and spelled-out street types together — "does this text mention a
# street at all?" See `sublocation_looks_like_address`.
_ADDR_TYPE_WORDS = sorted(
    set(_ADDR_STREET_TYPES) | {
        'street', 'avenue', 'boulevard', 'drive', 'road', 'place', 'court',
        'lane', 'parkway', 'highway', 'square', 'turnpike'},
    key=len, reverse=True,
)
# A unit letter written apart from its house number: "112 A Mont Sec Avenue" /
# "112-A Mont Sec Ave" are "112A Mont Sec Ave" (run1125 address-mismatch scan).
# Joined only when the letter is a lone letter that is not a compass point
# ("5 E 22nd St" is East 22nd) and the next token is a street NAME word (or an
# ordinal), never a street type: "1 A St" / "40 I Street" name lettered streets,
# and "112 Avenue A" has no letter after the number at all. The next token must
# be a word, not another initial ("8 P T Barnum Square" is P. T. Barnum). Input
# is lowercase.
_HOUSE_UNIT_LETTER_RE = re.compile(
    r'\b(\d+)(?:\s+|-)([a-df-mo-rt-vx-z])\s+'
    r'(?!(?:' + '|'.join(_ADDR_TYPE_WORDS) + r'|and|at)\b)'
    r'(?=[a-z][a-z0-9\']|\d+(?:st|nd|rd|th)\b)')


def _join_house_unit_letter(s):
    """"112 a mont sec ave" / "112-a mont sec ave" → "112a mont sec ave"."""
    return _HOUSE_UNIT_LETTER_RE.sub(r'\1\2 ', s)


# Cross-street suffix on a house address: galleries and theaters write their
# address as "980 Madison at 76th Street" (loc 333 Gagosian). The cross street's
# own type token closes the address regex, so the key comes out as
# "980 madison at 76 st" and never equals the DB form "980 madison ave" — the
# sublocation then exports redundantly next to the venue address.
#
# Stripping " at ..." is only safe when the *house address comes first*: plenty
# of real sublocations put the address AFTER the preposition ("Studio B at 150 W
# 42nd St") or use " at " to name a sub-venue ("The Loft at Prince Street",
# "Audubon Center at the Boathouse"), and those must be left alone. So the strip
# requires the text to START with a house number.
_LEADS_WITH_HOUSE_NUMBER_RE = re.compile(r'^\d+(?:-\d+)?[a-z]?\s+\S')
_CROSS_STREET_SUFFIX_RE = re.compile(r'\s+at\s+.*$')


def _strip_cross_street_suffix(s):
    """Drop a trailing " at <cross street>" clause from a house address."""
    if s and _LEADS_WITH_HOUSE_NUMBER_RE.match(s):
        return _CROSS_STREET_SUFFIX_RE.sub('', s).strip()
    return s


# "980 madison" — a house number plus a street name with no street-type token at
# all, which is what remains once the cross-street clause is stripped. Anchored
# to the whole string so only a bare address qualifies.
_TYPELESS_HOUSE_ADDR_RE = re.compile(r"^(\d+)\s+([a-z][a-z0-9.'\- ]{2,})$")
_TRAILING_STREET_TYPE_RE = re.compile(
    r'\s+(?:' + '|'.join(_ADDR_STREET_TYPES) + r')$')


def _extract_typeless_house_address(s):
    """Return "<num> <street name>" for a house address written with no street type.

    "980 Madison at 76th Street" → "980 madison". Returns None for anything that
    still carries a street type (the normal `_extract_street_address_loose` path
    handles those) or that is not purely a house number plus a name.
    """
    if not s:
        return None
    s = s.lower().strip()
    for long, short in _ADDR_LONG_TO_SHORT.items():
        s = re.sub(r'\b' + long + r'\b', short, s)
    s = _strip_cross_street_suffix(s)
    m = _TYPELESS_HOUSE_ADDR_RE.match(s)
    if not m:
        return None
    name = re.sub(r'\s+', ' ', re.sub(r"[.']+", '', m.group(2))).strip()
    if not name or _TRAILING_STREET_TYPE_RE.search(' ' + name):
        return None
    return f"{m.group(1)} {name}"


def _flatten_house_number(num):
    """Flatten a house number to its comparison key, zero-padding Queens/Bronx
    hyphenates so the same address written two ways lands on one key.

    Queens and Bronx addresses are `<block>-<lot>` with the lot conventionally
    written as two digits ("180-04 State Rd", "45-50 Van Dam St"). Sources drop
    the pad freely, and a bare `.replace('-', '')` then turns "180-04" into
    `18004` but "180-4" into `1804` — two different keys for one building, so
    the sublocation-vs-address redundancy check reports a false mismatch. Seen
    2026-08-23 on loc 10077 (Roxbury 9/11 Memorial), where DB "180-04 State Rd"
    and source "180-4 State Road" are the same address.

    Padding to the convention's own width is what makes both spellings agree;
    the *value* of the key does not matter, only that the two forms share it.
    Segments already two or more digits are untouched, so the range-looking
    forms that are really block-lot pairs ("5-11 47th Ave") keep the key they
    have today and no existing match changes.
    """
    if '-' not in num:
        return num
    block, _, lot = num.partition('-')
    return block + lot.zfill(2)


def _extract_street_address_loose(s):
    """Extract first <number> <words> <street-type> match from anywhere in `s`.

    More permissive than `_extract_street_address`: handles a leading venue
    name ("Gotham Park, 1 Rose St" → "1 rose st"), trailing apt/suite suffixes,
    word ordinals ("Tenth" → "10th"), hyphenated Queens numbers ("5-52" → "552"),
    apartment-letter on house number ("161A Chrystie" → "161 chrystie st"),
    Avenue A/B/C/D, redundant "Bowery St" / "Broadway St", and a trailing
    " at <cross street>" clause ("980 Madison at 76th Street" → "980 madison").
    """
    if not s:
        return None
    s = s.lower().strip()
    s = _strip_cross_street_suffix(s)
    for long, short in _ADDR_LONG_TO_SHORT.items():
        s = re.sub(r'\b' + long + r'\b', short, s)
    for word, num in _ADDR_WORD_NUMS.items():
        s = re.sub(r'\b' + word + r'\b', num, s)
    s = re.sub(r'\b([nsew])(\d)', r'\1 \2', s)
    # Leading room/suite code before the real street address ("122 CC 150 First
    # Avenue" — room 122CC at 150 1st Ave). Without this the regex latches onto
    # the room number as the house number and the address never matches the DB
    # form. Tightly gated: a number plus a 2-4 letter code immediately followed
    # by another number, and the code must not be a compass directional (so
    # "150 W 42nd St" is never mistaken for a room code) or a street type.
    s = re.sub(
        r'^\s*\d+\s*(?!(?:n|s|e|w|ne|nw|se|sw|no|so|' + '|'.join(_ADDR_STREET_TYPES)
        + r')\b)[a-z]{2,4}\s+(?=\d)', '', s)
    # Strip apartment-letter glued to house number ("161a chrystie" → "161 chrystie",
    # "626b 10th" → "626 10th") so the regex's `\d+\s+` can match. A letter
    # written apart ("112 a mont sec", "112-a mont sec") is joined first.
    s = _join_house_unit_letter(s)
    s = re.sub(r'\b(\d+)[a-z](?=\s)', r'\1', s)
    # Lettered avenues — the letter follows the type word, which the main regex
    # can't express. Manhattan has Avenue A-D; Brooklyn runs Avenue C through
    # Avenue Z (Ave H, Ave J, Ave S, Ave U...), so the whole alphabet qualifies
    # and every one of those rows returned None here before 2026-09-13 (loc 4508
    # Marine Park Coffee, DB "3411 Ave S" vs sub "3411 Ave. S"). The optional
    # period covers Google's own "Ave. S" spelling. A house number must sit
    # immediately before "ave", so "100 Park Ave S" (Park Avenue South) and
    # "5th Ave N" are untouched — their street name intervenes.
    m_ave = re.search(r'\b(\d+)\s+ave\.?\s+([a-z])\b', s)
    if m_ave:
        return f"{m_ave.group(1)} ave {m_ave.group(2)}"
    m = _ADDR_PATTERN.search(s)
    if not m:
        return None
    num, name, st = m.groups()
    num = _flatten_house_number(num)
    # "4140 Broadway & 176th St" — a trailing "& <cross street>" after a
    # standalone street name gets absorbed into the name group ("broadway &
    # 176") with the cross street's type closing the match. The address is
    # just "<num> <standalone>". (After a *typed* street the regex already
    # stops at the first type token, so only standalone names need this.)
    if name and '&' in name:
        head = name.split('&')[0].strip().rstrip('.').lower()
        if head in _ADDR_STANDALONE_TYPES:
            return f"{num} {head}"
    # "50 Bowery St" / "350 Broadway St" — the standalone street is the real
    # street name and the trailing "st" is redundant. Drop it.
    if name and name.lower() in _ADDR_STANDALONE_TYPES:
        return f"{num} {name.lower()}"
    if name:
        name = re.sub(r'[.\']+', '', name)
        name = re.sub(r'\s+', ' ', name.strip())
        # Drop ordinal suffixes from numbered street names so "14 st" and
        # "14th st" normalize to the same form ("14 st" vs "39 w 14th st").
        name = re.sub(r'\b(\d+)(st|nd|rd|th)\b', r'\1', name)
        return f"{num} {name} {st}"
    # Standalone street (Broadway, Bowery) — guard against bare "<n> st" matches
    if st not in _ADDR_STANDALONE_TYPES:
        return None
    return f"{num} {st}"


_INTERSECTION_SPLIT = re.compile(r'\s+(?:&|and|at)\s+|\s*&\s*')


def _normalize_street_side(side):
    """Normalize one side of a cross-street pair, or None if it isn't a street.

    Applies the same long→short / ordinal-word normalization the house-address
    parser uses, then requires the result to actually name a street: it must
    carry a street-type token ("ave", "st", "blvd") or be a standalone street
    name ("Broadway", "Bowery"). That requirement is what keeps "Arts & Crafts
    Room" from being read as an intersection.
    """
    if not side:
        return None
    s = side.lower().strip().strip('.,')
    for long, short in _ADDR_LONG_TO_SHORT.items():
        s = re.sub(r'\b' + long + r'\b', short, s)
    for word, num in _ADDR_WORD_NUMS.items():
        s = re.sub(r'\b' + word + r'\b', num, s)
    s = re.sub(r'\b(\d+)(st|nd|rd|th)\b', r'\1', s)
    s = re.sub(r"[.']+", '', s)
    s = re.sub(r'\s+', ' ', s).strip()
    if not s:
        return None
    tokens = s.split()
    if not (set(tokens) & (set(_ADDR_STREET_TYPES) | _ADDR_STANDALONE_TYPES)):
        return None
    # Drop a leading compass directional: "W 176 st" and "176 st" are the same
    # cross street, and one side of the pair routinely omits it.
    if tokens[0] in ('n', 's', 'e', 'w', 'ne', 'nw', 'se', 'sw') and len(tokens) > 1:
        tokens = tokens[1:]
    return ' '.join(tokens)


def _extract_intersection(s):
    """Extract a cross-street pair from `s` as an order-insensitive key.

    Greenmarkets, park entrances and street fairs are addressed by intersection
    ("14th St Loop & Avenue A") rather than house number, so the house-address
    parser returns None for them and any comparison built on it silently fails.
    Returns a frozenset of the two normalized sides, or None.

    Only the comma-delimited segments are considered, and a segment must split
    into exactly two street-looking sides — an address like Bay Ridge's
    "3rd Avenue & 95th Street, Walgreen's Parking, lot 9408 3rd Ave, ..." still
    yields the intersection from its first segment.
    """
    if not s:
        return None
    # Google's canonical intersection format puts a comma AFTER the joiner
    # ("7th Ave &, 44th St, Brooklyn, NY"). Splitting on commas first would
    # leave the segment "7th Ave &", which yields only one side and is skipped —
    # so the whole intersection is lost. Pull the joiner back together first.
    s = re.sub(r'\s*(&|\band\b|\bat\b)\s*,\s*', r' \1 ', s)
    for segment in s.split(','):
        parts = [p for p in _INTERSECTION_SPLIT.split(segment) if p.strip()]
        if len(parts) != 2:
            continue
        a = _normalize_street_side(parts[0])
        b = _normalize_street_side(parts[1])
        if a and b and a != b:
            return frozenset((a, b))
    return None


def _extract_intersection_pairs(s):
    """Every cross-street pair named in `s`, as a set of frozensets.

    Looser than `_extract_intersection`, which only reads a segment that splits
    into exactly two sides. A greenmarket sitting mid-block is addressed with
    three streets ("34th Ave & 79th Street &, 80th St" — loc 428 Jackson
    Heights) and that segment yields nothing under the strict rule. Here every
    unordered pair is returned instead.

    Only the block/range comparisons use this: both are anchored by a street
    the sublocation named explicitly, so the extra pairs can never fire alone.
    """
    if not s:
        return frozenset()
    # Same joiner-comma repair as `_extract_intersection` ("7th Ave &, 44th St").
    s = re.sub(r'\s*(&|\band\b|\bat\b)\s*,\s*', r' \1 ', s)
    pairs = set()
    for segment in s.split(','):
        sides = []
        for part in _INTERSECTION_SPLIT.split(segment):
            if not part.strip():
                continue
            side = _normalize_street_side(part)
            if side:
                sides.append(side)
        for i in range(len(sides)):
            for j in range(i + 1, len(sides)):
                if sides[i] != sides[j]:
                    pairs.add(frozenset((sides[i], sides[j])))
    return pairs


# A house number leads the text: "112 W 34th St", "34-12 36th Ave" (Queens),
# "626B 10th Ave". Matched on lowercased text. This is the gate that keeps the
# bare-street-name rule below from ever swallowing a real building number —
# "19th St." does NOT match (the ordinal suffix is glued to the digits), while
# every one of those three does.
_HOUSE_NUMBER_LEAD_RE = re.compile(r'^\s*\d+(?:-\d+)?[a-z]?\s')
# The whole (normalized) text is a street and nothing else: an optional one- or
# two-word name, or a number, followed by the street type. "40th Street Plaza"
# and "14th Street corridor" deliberately fail — those name a spot inside a
# venue and stay on the map.
_BARE_STREET_RE = re.compile(
    r"^(\d+|[a-z][a-z'\-]*(?:\s+[a-z][a-z'\-]*)?)\s+("
    + '|'.join(_ADDR_STREET_TYPES) + r')$')
_NUMBERED_STREET_RE = re.compile(
    r'^(\d+)\s+(' + '|'.join(_ADDR_STREET_TYPES) + r')$')


# A comma-separated tail that is only a place qualifier: a state, a ZIP, a
# country, or a metro place name. Anything else after the comma is content
# ("Adams Street, Multipurpose Room" names a room; "Centre Street, Domino Park,
# Rockefeller Center, ..." lists other venues) and must keep the text from
# reading as a bare street name.
_PLACE_QUALIFIER_RE = re.compile(
    r'^(?:usa?|u\.s\.a?\.?|ny|n\.y\.|nj|ct)$'
    r'|^(?:ny|nj|ct)\s+\d{5}(?:-\d{4})?$'
    r'|^\d{5}(?:-\d{4})?$')
_place_qualifiers = None


def _is_place_qualifier(segment):
    """True when a trailing comma segment only says *where*, not *what*."""
    global _place_qualifiers
    seg = segment.strip().lower().rstrip('.')
    if not seg:
        return True
    if _PLACE_QUALIFIER_RE.match(seg):
        return True
    if _place_qualifiers is None:
        _place_qualifiers = (
            {g.lower() for g in city_config.geotags()}
            | set(city_config.city_area_tokens())
            | {s.strip() for s in city_config.state_suffixes()})
    return seg in _place_qualifiers


def _bare_street_name(s):
    """Normalized street name when `s` names a street and carries no address.

    "19th St." → "19 st", "27th Street" → "27 st", "34th Avenue, Jackson
    Heights" → "34 ave", "W 27th St" → "27 st".

    Returns None as soon as a house number leads the text — "112 W 34th St",
    "34-12 36th Ave" and "626B 10th Ave" are addresses, not bare street names —
    and also for anything carrying more than the street ("40th Street Plaza",
    "65th Street Entrance"), which is sub-venue detail worth keeping. Only a
    place-qualifier tail (", Jackson Heights", ", Brooklyn, NY 11249, USA") is
    allowed past the comma.
    """
    if not s:
        return None
    segments = s.lower().split(',')
    seg = segments[0].strip()
    if not seg or _HOUSE_NUMBER_LEAD_RE.match(seg):
        return None
    if not all(_is_place_qualifier(t) for t in segments[1:]):
        return None
    name = _normalize_street_side(seg)
    if not name:
        return None
    if name in _ADDR_STANDALONE_TYPES:
        return name
    return name if _BARE_STREET_RE.match(name) else None


def _address_street_names(address):
    """Every street named by `address`, normalized the cross-street way.

    "537 W 27th St, New York, NY" → {"w 27 st", "27 st"}; "5th Ave & 17th St,
    Brooklyn" → {"5 ave", "17 st"}; "34th Ave, Queens, NY 11372" → {"34 ave"}.
    Built from the three parsers that already exist so a street is recognized
    the same way whether it appears with a house number, in an intersection, or
    on its own.
    """
    names = set()
    if not address:
        return names
    key = _extract_street_address_loose(address)
    if key:
        m = re.match(r'^\d+\s+(.+)$', key)
        if m:
            street = m.group(1)
            names.add(street)
            # One side of a comparison routinely omits the compass directional.
            names.add(re.sub(r'^(?:n|s|e|w|ne|nw|se|sw)\s+', '', street))
    for pair in _extract_intersection_pairs(address):
        names.update(pair)
    for segment in address.split(','):
        bare = _bare_street_name(segment)
        if bare:
            names.add(bare)
    return names


# "<main street> between <A> & <B>" — how GrowNYC writes every greenmarket
# ("2nd Avenue between 90th & 91st Streets") and how community boards write an
# Open Street block. "btw"/"bet" are the abbreviations that turn up in the wild.
_BETWEEN_SPLIT = re.compile(r'\s+(?:between|btwn?\.?|bet\.)\s+')
_CROSS_PAIR_SPLIT = re.compile(r'\s*(?:&|\band\b|\bto\b|/)\s*')
# A plural street type at the end of the second side applies to BOTH sides:
# "49th & 50th Streets" means 49th Street and 50th Street. Without
# redistributing it the first side carries no street type and is rejected.
_SHARED_PLURAL_TYPES = {
    'streets': 'st', 'sts': 'st', 'avenues': 'ave', 'aves': 'ave',
    'boulevards': 'blvd', 'blvds': 'blvd', 'roads': 'rd', 'places': 'pl',
    'drives': 'dr', 'lanes': 'ln', 'courts': 'ct',
}
_SHARED_PLURAL_RE = re.compile(
    r'\b(' + '|'.join(_SHARED_PLURAL_TYPES) + r')\b\.?\s*$', re.IGNORECASE)
# "69th Street to 89th Street" — a block range along one corridor. A bare "-"
# is deliberately excluded: that is Queens house-number punctuation.
_STREET_RANGE_SPLIT = re.compile(r'\s*(?:\bto\b|\bthrough\b|\bthru\b|–|—)\s*')


def _split_cross_street_pair(text):
    """Split "90th & 91st Streets" into ["90 st", "91 st"], or None."""
    parts = [p.strip() for p in _CROSS_PAIR_SPLIT.split(text) if p.strip()]
    if len(parts) != 2:
        return None
    shared = None
    m = _SHARED_PLURAL_RE.search(parts[1])
    if m:
        shared = _SHARED_PLURAL_TYPES[m.group(1).lower()]
        parts[1] = (parts[1][:m.start()].strip() + ' ' + shared).strip()
    sides = []
    for part in parts:
        side = _normalize_street_side(part)
        if not side and shared:
            side = _normalize_street_side(part + ' ' + shared)
        if not side:
            return None
        sides.append(side)
    return sides if sides[0] != sides[1] else None


def _cross_pair_tail(tail):
    """The comma segments of `tail` that still name cross streets.

    Google's formatting can push the second cross street past a comma ("1st Ave
    &, York Ave, New York, NY 10128, USA"), so keep taking segments until one
    says only *where* ("New York", "NY 10128", "USA") — anything past that is
    the address tail, not part of the block.
    """
    kept = []
    for seg in tail.split(','):
        seg = seg.strip()
        if not seg or _is_place_qualifier(seg):
            break
        kept.append(seg)
    return ' '.join(kept)


def _extract_street_block(s, allow_numbered_main=False):
    """Parse "<main street> between <A> & <B>" into (main, [a, b]), or None.

    The main street must be bare — a house number in front means the text is
    already a full address and the normal address path handles it. A DB address
    written in this same block form drops the ordinal ("82 St between 1st Ave &,
    York Ave"), which the bare-name parser reads as house number 82; pass
    `allow_numbered_main=True` when parsing such an address for comparison.
    """
    if not s:
        return None
    text = re.sub(r'\s+', ' ', s.lower().replace('(', ' ').replace(')', ' ')).strip()
    parts = _BETWEEN_SPLIT.split(text, maxsplit=1)
    if len(parts) != 2:
        return None
    main = _bare_street_name(parts[0])
    if not main and allow_numbered_main:
        main = _normalize_street_side(parts[0])
    if not main:
        return None
    sides = _split_cross_street_pair(_cross_pair_tail(parts[1]))
    if not sides:
        return None
    return main, sides


def _street_range_sides(s):
    """Parse "69th Street to 89th Street" into ("st", 69, 89), or None."""
    if not s:
        return None
    parts = [p.strip() for p in _STREET_RANGE_SPLIT.split(s.lower().strip())
             if p.strip()]
    if len(parts) != 2:
        return None
    ends = []
    for part in parts:
        side = _normalize_street_side(part)
        m = _NUMBERED_STREET_RE.match(side) if side else None
        if not m:
            return None
        ends.append((m.group(2), int(m.group(1))))
    (type_a, lo), (type_b, hi) = ends
    if type_a != type_b or lo >= hi:
        return None
    return type_a, lo, hi


def _street_range_covers(sublocation, location_address):
    """True for "69th Street to 89th Street" against an address inside it.

    Corridor locations (Jackson Heights' 37th Ave and Northern Blvd, loc 8345 /
    8547) are named for the block range they run along and addressed at an
    intersection in the middle of it, so a sublocation restating the range adds
    nothing the location already says. Deliberately narrow: the sublocation
    must be *only* the range, both ends must be numbered streets of the same
    type, and the address must name an intersection whose same-type numbered
    street falls inside the range.
    """
    rng = _street_range_sides(sublocation)
    if not rng:
        return False
    st_type, lo, hi = rng
    for pair in _extract_intersection_pairs(location_address):
        for side in pair:
            m = _NUMBERED_STREET_RE.match(side)
            if m and m.group(2) == st_type and lo <= int(m.group(1)) <= hi:
                return True
    return False


def sublocation_looks_like_address(sublocation):
    """True when a sublocation is street-address-shaped enough to compare.

    The /fix-address-mismatches scan asks "does this sublocation claim an
    address that disagrees with the venue's?", so it must first decide whether
    the text claims an address at all. Starting with a digit and containing a
    street-type word is not enough: "65th Street Entrance", "14TH ST.
    Mainstage" and "24th floor terrace" all pass that test while naming a door
    or a room, and they then sit in the candidate list forever because no
    address fix can ever resolve them.

    The gate is structural rather than a list of banned nouns: text leading
    with a house number is always an address, and text without one only counts
    if it parses as a street form we recognize (a bare street name, an
    intersection, a between-block, or a block range). A label like "24th floor
    terrace" parses as none of them.

    This does NOT feed the exporter — labels are useful detail and keep
    publishing; it only keeps them out of the wrong-address scan.
    """
    if not sublocation:
        return False
    text = sublocation.lower().strip()
    if not re.match(r'^\d', text):
        return False
    if not re.search(r'\b(' + '|'.join(_ADDR_TYPE_WORDS) + r')\b\.?', text):
        return False
    if _HOUSE_NUMBER_LEAD_RE.match(text):
        return True
    return bool(_bare_street_name(sublocation)
                or _extract_intersection(sublocation)
                or _extract_street_block(sublocation)
                or _street_range_sides(sublocation))


def _num_in_building_range(num, lo, hi):
    """True if house number `num` falls inside the building range `lo`-`hi`.

    A single building spanning several lot numbers is written as a range
    ("53-83 Water St" = Empire Stores), and a listing may cite any number in
    that range ("55 Water Street"). Endpoint equality alone misses those, so
    the interior is accepted too — but only for forms that are unmistakably a
    range, because Queens-style hyphenated addresses ("5-52 47th Ave") use the
    same punctuation for something else entirely. Three gates keep them apart:

    - `lo < hi` (a Queens address is frequently the reverse or wildly apart),
    - equal digit length (Queens glues a short block number to a house number,
      so "5-52" is excluded while "53-83" passes),
    - matching parity across lo, hi and num — a real range runs down one side
      of the street, so every number in it is odd or every one is even.
    """
    if not (num and lo and hi):
        return False
    if num in (lo, hi):
        return True
    if len(lo) != len(hi):
        return False
    lo_i, hi_i, num_i = int(lo), int(hi), int(num)
    if lo_i >= hi_i:
        return False
    if not (lo_i % 2 == hi_i % 2 == num_i % 2):
        return False
    return lo_i < num_i < hi_i


def _street_name_single_typo(sub_key, addr_key):
    """True when two loose address keys differ only by a one-letter misspelling
    of a long street name ("111 conselya st" vs "111 conselyea st").

    Some sources (Luma listings for Studio 111 Brooklyn, for example) drop or
    double a letter in the street name. The house number, the street type and
    every other word must match exactly, and the one word that differs must be
    at least 6 characters on both sides and off by a single edit -- short names
    are excluded on purpose, because real distinct streets can sit one letter
    apart ("26 Bond St" vs "26 Pond St").
    """
    m_sub = re.match(r'^(\d+)\s+(.+)$', sub_key or '')
    m_addr = re.match(r'^(\d+)\s+(.+)$', addr_key or '')
    if not m_sub or not m_addr:
        return False
    if m_sub.group(1) != m_addr.group(1):
        return False
    sub_words = m_sub.group(2).split()
    addr_words = m_addr.group(2).split()
    # Same shape: same number of words, and the trailing street type identical.
    if len(sub_words) != len(addr_words) or len(sub_words) < 2:
        return False
    if sub_words[-1] != addr_words[-1]:
        return False
    diffs = [(a, b) for a, b in zip(sub_words, addr_words) if a != b]
    if len(diffs) != 1:
        return False
    a, b = diffs[0]
    if len(a) < 6 or len(b) < 6:
        return False
    if any(ch.isdigit() for ch in a + b):
        return False
    if abs(len(a) - len(b)) > 1:
        return False
    # Levenshtein distance of exactly 1, derived from the shared ratio helper.
    ratio = _calculate_levenshtein_ratio(a, b)
    distance = len(a) + len(b) - ratio * (len(a) + len(b))
    return round(distance) == 1


def sublocation_redundant_with_address(sublocation, location_address):
    """True when sublocation is just the venue address (safe to clear).

    Handles house addresses ("150 1st Ave"), intersection addresses ("14th St
    Loop & Avenue A" — how greenmarkets and park entrances are addressed,
    compared order-insensitively), bare street names ("27th Street" against
    "537 W 27th St"), the between-block form ("2nd Avenue between 90th & 91st
    Streets" against "90th Street & 2nd Ave") and the corridor block range
    ("69th Street to 89th Street" against "37th Ave & 79th St").

    Some scrapers (e.g. Posh.vip) put the venue's full street address into
    sublocation. After location matching, that's redundant with the matched
    location's own address — clear it. Real sub-venue values like "Studio B"
    or "5th Floor" don't parse as a street address and are preserved.

    Also handles the case where one form glues a suite/unit number to the
    house number via a hyphen ("68-117 Jay St") and the other expresses it
    as a #-suffix or comma-separated suite ("68 Jay St #117"). When the
    hyphenated form's leading segment matches the other form's bare house
    number on the same street, treat them as equivalent.
    """
    if not sublocation or not location_address:
        return False
    # Intersection form ("14th St Loop & Avenue A") — neither side parses as a
    # house address, so compare cross-street pairs first. Order-insensitive:
    # "Avenue A & 14th St Loop" is the same corner.
    sub_x = _extract_intersection(sublocation)
    if sub_x and sub_x == _extract_intersection(location_address):
        return True
    # Bare street name ("27th Street", "19th St.") against an address that is
    # already on that street ("537 W 27th St", "2 19th St"). The sublocation
    # names no house number, so it says strictly less than the address does.
    # `_bare_street_name` refuses anything leading with a house number, which
    # is what keeps "112 W 34th St" / "34-12 36th Ave" / "626B 10th Ave" out.
    bare = _bare_street_name(sublocation)
    if bare and bare in _address_street_names(location_address):
        return True
    # "<main> between <A> & <B>" (GrowNYC's greenmarket block form) against the
    # corner the address names ("2nd Avenue between 90th & 91st Streets" vs
    # "90th Street & 2nd Ave"). Anchored on the main street, so a block on some
    # other street can't match.
    block = _extract_street_block(sublocation)
    if block:
        main, sides = block
        addr_pairs = _extract_intersection_pairs(location_address)
        if any(frozenset((main, side)) in addr_pairs for side in sides):
            return True
        # The DB address can be written in that same block form ("82nd Street
        # between 1st & York Avenues" vs "82 St between 1st Ave &, York Ave,
        # New York, NY 10128, USA") — same main street, same two cross streets.
        addr_block = _extract_street_block(location_address,
                                           allow_numbered_main=True)
        if (addr_block and addr_block[0] == main
                and set(addr_block[1]) == set(sides)):
            return True
    # Corridor block range ("69th Street to 89th Street") around the address.
    if _street_range_covers(sublocation, location_address):
        return True
    sub = _extract_street_address_loose(sublocation)
    addr = _extract_street_address_loose(location_address)
    # Type-less house address ("980 Madison at 76th Street" → "980 madison")
    # against the DB's typed form ("980 Madison Ave" → "980 madison ave"): same
    # number, same street name, the sublocation just omits the street type.
    # Both the number AND the full street name must match exactly, so this can
    # only fire on what is literally the venue's own address.
    if not sub and addr:
        typeless_sub = _extract_typeless_house_address(sublocation)
        if typeless_sub:
            typeless_addr = _TRAILING_STREET_TYPE_RE.sub('', addr)
            if typeless_addr != addr and typeless_sub == typeless_addr:
                return True
    if not sub or not addr:
        return False
    if sub == addr:
        return True
    # One-letter misspelling of a long street name ("conselya" vs "conselyea").
    if _street_name_single_typo(sub, addr):
        return True
    # Hyphenated suite form ("68117 jay st") vs bare house number ("68 jay st")
    # on the same street. Check both directions.
    def _split(key):
        # key is "<digits> <rest>" — return (digits, rest) or (None, None)
        m = re.match(r'^(\d+)\s+(.+)$', key)
        return (m.group(1), m.group(2)) if m else (None, None)
    s_num, s_rest = _split(sub)
    a_num, a_rest = _split(addr)
    if s_num and a_num and s_rest == a_rest:
        # One side might be the hyphen-glued form. The original raw addresses
        # need to have a "#<suite>" or ", suite/unit/apt <suite>" marker that
        # numerically matches the suffix the other side glued on.
        def _suite(raw):
            m = re.search(r'#\s*(\w+)', raw)
            if m:
                return m.group(1).lower()
            m = re.search(r'\b(?:suite|unit|apt|apartment|ste)\s*#?\s*(\w+)',
                          raw, re.IGNORECASE)
            if m:
                return m.group(1).lower()
            return None
        sub_suite = _suite(sublocation)
        addr_suite = _suite(location_address)
        # Case A: sub has the hyphen-glued form (s_num starts with a_num),
        # and the DB raw has a #-suite matching the trailing digits.
        if s_num.startswith(a_num) and len(s_num) > len(a_num):
            tail = s_num[len(a_num):]
            if addr_suite and addr_suite.lstrip('0') == tail.lstrip('0'):
                return True
        # Case B: DB has the hyphen-glued form and sub raw has a #-suite.
        if a_num.startswith(s_num) and len(a_num) > len(s_num):
            tail = a_num[len(s_num):]
            if sub_suite and sub_suite.lstrip('0') == tail.lstrip('0'):
                return True
        # Case C: building-range form ("12-16 Vestry St" — one building spanning
        # numbers 12 through 16) vs a single number in the range. Distinguish
        # from the suite case (which carries a #/suite marker on the non-glued
        # side); here both sides should be bare addresses, and the range form's
        # original raw text must contain "<a>-<b>" with the other side's number
        # equal to <a> or <b>.
        def _range_endpoints(raw):
            # Find first "<digits>-<digits>" at the start of a token
            m = re.search(r'\b(\d+)-(\d+)\b', raw)
            return (m.group(1), m.group(2)) if m else (None, None)
        if not sub_suite and not addr_suite:
            a_lo, a_hi = _range_endpoints(location_address)
            if a_lo and a_hi and _num_in_building_range(s_num, a_lo, a_hi):
                return True
            s_lo, s_hi = _range_endpoints(sublocation)
            if s_lo and s_hi and _num_in_building_range(a_num, s_lo, s_hi):
                return True
    return False


# Length floors for keys admitted to the map's exact tiers. The two must be
# read together with `short_exact_keys` in `get_location_id`, which is the ONLY
# thing that can look a short key up.
#
# RAW keys (the name/alias exactly as curated) keep the historical floor of 3:
# a 1-2 character literal venue name carries no identifying information.
#
# NORMALIZED keys have no floor, because normalization is what MAKES them
# short, and dropping them means a venue is unreachable BY ITS OWN NAME.
# `_normalize_location_name` strips a trailing area qualifier, so the location
# "OS NYC" (#2986) normalizes to the 2-character "os" — and `get_location_id`
# also normalizes the incoming "OS NYC" to "os", so "os" is the only key the
# two sides can ever meet on. The raw "os nyc" key sitting in the map is
# unreachable: every search key is built from a NORMALIZED string, never the
# raw one. With the floor applied to both, the stored key was discarded and the
# query key matched nothing — five events sat at location_id IS NULL and were
# hand-fixed every run, silently.
#
# This is the other half of the 2026-08-27 `short_exact_keys` fix, which taught
# the QUERY side to build 1-3 character keys but left the MAP side still
# refusing to index them. It closed the 3-character cases (d.b.a., Q.E.D., NYU
# Brooklyn, …) and missed the 1-2 character ones, whose comment's claim that
# "build_locations_map indexes the key" was true only for length 3.
#
# Safe because a short key is reachable ONLY by full-string identity: Step 2 is
# an exact-tier lookup; Step 4 (prefix) requires `len(key) >= 5` on the query
# side and a `key + ' '`/`key + '('` prefix on the stored side, which a 1-2
# character stored key can never satisfy; and Step 5 (fuzzy) gates every
# substring arm on `len(...) > 3`, leaving `key == normalized_loc` as the only
# arm a short key can trip. Every Step 1/2 guard (area conflict, region
# conflict, brand-family, bare-room, single-venue initialism) still applies.
_MIN_RAW_KEY_LEN = 3
_MIN_NORMALIZED_KEY_LEN = 1


def _note_key_collision(locations_map, tier, key, info):
    """Record (and warn about) an alias/short-name key claimed by two locations.

    `alternate_names` and `short_names` are plain dicts written with
    `tier[key] = info`, so when two locations carry the same curated alias the
    later row silently wins and the earlier one loses every crawl string that
    spelled its alias — last-write-wins (memory: alias_key_collision_last_write_wins).
    A 2026-09-04 audit found 31 such keys and cleaned them by hand; this makes
    the next one visible at map-build time instead of weeks later in a
    mis-pinned event. Same-location repeats (raw and normalized form of one
    alias) are not collisions. The key still gets overwritten exactly as
    before — this only reports, it does not change resolution.
    """
    prev = locations_map[tier].get(key)
    if prev is None or prev.get('id') == info.get('id'):
        return
    locations_map.setdefault('key_collisions', []).append(
        (tier, key, prev.get('id'), prev.get('name'), info.get('id'), info.get('name')))


def _report_key_collisions(locations_map):
    """Print the collisions `_note_key_collision` collected while the map was built.

    `alternate_names` collisions are curated data errors and are listed one per
    line (the 2026-09-04 cleanup left 0; each new one is worth a look).
    `short_names` collisions are mostly by design -- block-party rows share
    normalized shorthands like '72nd st' (460 on 2026-09-07) and the tier is
    weak-keyed precisely so those never decide a pin on their own -- so they
    get a single count line, not 460 warnings.
    """
    collisions = locations_map.get('key_collisions') or []
    alts = [c for c in collisions if c[0] == 'alternate_names']
    shorts = [c for c in collisions if c[0] == 'short_names']
    for _tier, key, pid, pname, nid, nname in alts:
        print(f"  ⚠️  alternate_names key {key!r} is claimed by locations "
              f"{pid} ({pname}) and {nid} ({nname}); {nid} wins (last write) -- "
              f"fix the data (memory: alias_key_collision_last_write_wins)")
    if shorts:
        print(f"  ℹ️  {len(shorts)} short_names keys are claimed by 2+ locations "
              f"(weak keys; expected for block-party shorthands)")


def build_locations_map(cursor):
    """Query locations table and build tiered maps for lat/lng enrichment.

    Returns a dict with:
    - 'names': main location names -> info (for unique) or list (for ambiguous)
    - 'alternate_names': global alternate names (not website-scoped)
    - 'short_names': short names
    - 'addresses': street addresses (number + street name portion)
    - 'website_scoped': dict mapping website_id -> {normalized_name -> info}
    """
    locations_map = {
        'names': {},
        'alternate_names': {},
        'short_names': {},
        'addresses': {},
        # Same addresses keyed by the LOOSE parser (word ordinals -> numerals,
        # unit/floor suffixes dropped), so a sublocation spelled "412 Eighth
        # Ave, 4th flr" still meets a row stored as "412 8th Ave 4th Floor".
        # Ambiguity is marked the same way; two venues in one building decline.
        'addresses_loose': {},
        # strict address key -> name-prefixed locations in the same building as
        # the key's owner ("Madison Square Park, 11 Madison Ave, ..."). They never
        # own the key; see `_address_tier_match`.
        'address_cotenants': {},
        # strict address key -> every location whose own address parses to it
        # (the 'addresses' tier keeps only "one owner" or AMBIGUOUS); see
        # `_ambiguous_address_pick`.
        'address_owners': {},
        'website_scoped': {},
        # Curated aliases that identify a branch only within their own source.
        # Keep them usable there, but never export that knowledge to other sites.
        'nonportable_scoped_keys': set(),
        'ambiguous_bare_names': set(),
        # city (lowercase) -> set of states seen at that city in our data.
        # Learned from location addresses; powers the region-conflict guard.
        'city_states': {},
        # Keys that were DERIVED rather than curated: every `short_names` entry,
        # plus any name/alternate_name key that only exists because
        # _normalize_location_name collapsed the raw string (dropping a borough
        # or city qualifier). See the brand-family guard in get_location_id.
        'weak_keys': set(),
        # normalized bare key -> set of location ids whose own normalized name
        # EXTENDS it ("smorgasburg" -> {2977, 3016, 3017}). A key with 2+ such
        # members names a FAMILY of venues, not one venue.
        'brand_family': {},
        # token -> ids of the locations whose normalized name contains it. A
        # cross-site alias whose every token sits in 10+ other venue names is a
        # descriptor ("community center"), not a venue (see Step 5c).
        'name_tokens': {},
        # location id -> every area qualifier the row is CURATED to answer to,
        # from its name, its global alternate names and its short_name. Powers
        # _area_qualifier_conflict; see the note there.
        'area_classes': {},
        # Keys shorter than _MIN_RAW_KEY_LEN, indexed ONLY because normalization
        # collapsed a longer name onto them ("OS NYC" -> "os"). Before 2026-09-02
        # they were not in the map at all, so the prefix (Step 4) and fuzzy
        # (Step 5) tiers have never seen a key this short from the TIER side and
        # must not start now: both scan every key in a tier, so widening the
        # index silently widens THEM too, in the one direction the 2026-08-27
        # query-side fix deliberately left alone. Those two steps skip this set,
        # which makes their behavior provably identical to before the widening
        # and confines the change to the exact tiers — where a hit is a
        # full-string identity, not a guess.
        'short_index_keys': set(),
        # Ids of permanently closed venues (`location_match_policies.closed`).
        # They are indexed ONLY in `website_scoped` (and Step 5c never lends
        # those aliases to other websites): an explicitly scoped alias
        # is a reviewed per-source decision, but the street address usually has
        # a successor tenant and the bare name only survives in stale listings,
        # so no global tier, address tier, brand family or prefix/fuzzy scan
        # may hand a new crawl_event to them (BL54, The Freehold at 45 S 3rd
        # St). Reviewed `event_venue_overrides` and `website_locations` links
        # never consult these tiers and are unaffected.
        'closed_ids': set(),
    }

    locations_data = db.get_all_locations(cursor)

    def add_with_duplicates(tier, key, full_info, min_len=_MIN_RAW_KEY_LEN):
        """Add to tier, tracking multiple locations with same name."""
        if not key or len(key) < min_len:
            return
        if key not in tier:
            tier[key] = full_info
        elif isinstance(tier[key], list):
            # Already have multiple candidates
            tier[key].append(full_info)
        else:
            # Convert single to list of candidates
            tier[key] = [tier[key], full_info]

    weak_keys = locations_map['weak_keys']
    strong_keys = set()
    short_index_keys = locations_map['short_index_keys']
    prefixed_addresses = []

    def note_if_short(key):
        """Record a key too short to have been indexed before the widening."""
        if key and len(key) < _MIN_RAW_KEY_LEN:
            short_index_keys.add(key)

    def index_website_scoped(loc, full_info):
        """Index `loc`'s website-scoped alternate names (curated per source)."""
        for scoped_id, aliases in loc.get('nonportable_scoped_names', {}).items():
            for alias in aliases:
                locations_map['nonportable_scoped_keys'].update(
                    (scoped_id, key) for key in (alias.lower(), _normalize_location_name(alias)) if key)
        for website_id, scoped_names in loc.get('website_scoped_names', {}).items():
            if website_id not in locations_map['website_scoped']:
                locations_map['website_scoped'][website_id] = {}
            for alt_name in scoped_names:
                if alt_name and len(alt_name) >= _MIN_RAW_KEY_LEN:
                    locations_map['website_scoped'][website_id][alt_name.lower()] = full_info
                    normalized_alt = _normalize_location_name(alt_name)
                    if normalized_alt and len(normalized_alt) >= _MIN_NORMALIZED_KEY_LEN:
                        locations_map['website_scoped'][website_id][normalized_alt] = full_info
                        note_if_short(normalized_alt)

    for loc in locations_data:
        locations_map['ambiguous_bare_names'].update(
            name.strip().lower() for name in loc.get('ambiguous_bare_names', []) if name.strip())
        # Full info for location matching
        full_info = {
            'id': loc.get('id'),
            'name': loc.get('name'),
            'address': loc.get('address'),
            'lat': loc.get('lat'),
            'lng': loc.get('lng'),
            'emoji': loc.get('emoji')
        }
        if loc.get('closed'):
            locations_map['closed_ids'].add(loc.get('id'))
            index_website_scoped(loc, full_info)
            continue
        main_name = loc.get('name', '')
        normalized_main, main_area = _normalize_location_name_parts(main_name)
        area_classes = locations_map['area_classes'].setdefault(loc.get('id'), set())
        if _area_qualifier_class(main_area):
            area_classes.add(_area_qualifier_class(main_area))

        # For names tier, track multiple locations with same name
        add_with_duplicates(locations_map['names'], main_name.lower(), full_info)
        strong_keys.add(main_name.lower())
        if normalized_main != main_name.lower():
            add_with_duplicates(locations_map['names'], normalized_main, full_info,
                                min_len=_MIN_NORMALIZED_KEY_LEN)
            note_if_short(normalized_main)
            if _collapse_is_significant(main_name, normalized_main):
                weak_keys.add(normalized_main)

        # Every prefix of the location's own name, so a bare brand key can be
        # recognised as naming a FAMILY rather than a venue. Both the raw and
        # the normalized form are indexed: normalization strips the borough, so
        # "Alamo Drafthouse Staten Island" normalizes to the bare brand and
        # would otherwise look like a venue in its own right rather than one
        # member of the family it shares with the Brooklyn and Downtown rows.
        for variant in (normalized_main, main_name.lower()):
            main_tokens = variant.split()
            for i in range(1, len(main_tokens)):
                locations_map['brand_family'].setdefault(
                    ' '.join(main_tokens[:i]), set()).add(loc.get('id'))
        for token in set(normalized_main.split()):
            locations_map['name_tokens'].setdefault(token, set()).add(loc.get('id'))

        # Global alternate names (no website_id) - use full_info to include id
        for alt_name in loc.get('alternate_names', []):
            if alt_name and len(alt_name) >= _MIN_RAW_KEY_LEN:
                _note_key_collision(locations_map, 'alternate_names', alt_name.lower(), full_info)
                locations_map['alternate_names'][alt_name.lower()] = full_info
                strong_keys.add(alt_name.lower())
                normalized_alt, alt_area = _normalize_location_name_parts(alt_name)
                if _area_qualifier_class(alt_area):
                    area_classes.add(_area_qualifier_class(alt_area))
                if normalized_alt and len(normalized_alt) >= _MIN_NORMALIZED_KEY_LEN:
                    _note_key_collision(locations_map, 'alternate_names', normalized_alt, full_info)
                    locations_map['alternate_names'][normalized_alt] = full_info
                    note_if_short(normalized_alt)
                    if _collapse_is_significant(alt_name, normalized_alt):
                        weak_keys.add(normalized_alt)

        short_name = loc.get('short_name', '')
        if short_name and len(short_name) >= _MIN_RAW_KEY_LEN:
            _note_key_collision(locations_map, 'short_names', short_name.lower(), full_info)
            locations_map['short_names'][short_name.lower()] = full_info
            weak_keys.add(short_name.lower())
            normalized_short, short_area = _normalize_location_name_parts(short_name)
            if _area_qualifier_class(short_area):
                area_classes.add(_area_qualifier_class(short_area))
            if normalized_short and len(normalized_short) >= _MIN_NORMALIZED_KEY_LEN:
                _note_key_collision(locations_map, 'short_names', normalized_short, full_info)
                locations_map['short_names'][normalized_short] = full_info
                note_if_short(normalized_short)
                weak_keys.add(normalized_short)

        # Website-scoped alternate names
        index_website_scoped(loc, full_info)

        # Index by street address (e.g., "347 davis ave" from "347 Davis Ave, Staten Island, NY").
        # Use full_info so an address match actually resolves a location_id (not
        # just an emoji). Multiple distinct venues can share a street address (a
        # building with several venues); an address match can't tell them apart,
        # so the second distinct venue marks the address AMBIGUOUS and match-time
        # skips it rather than guessing.
        address = loc.get('address', '')
        city, state = _parse_city_state(address)
        if city and state and len(city) >= 4:
            locations_map['city_states'].setdefault(city, set()).add(state)
        street_address = _extract_street_address(address)
        if street_address:
            owners = locations_map['address_owners'].setdefault(street_address, [])
            if all(o.get('id') != loc.get('id') for o in owners):
                owners.append(full_info)
            existing = locations_map['addresses'].get(street_address)
            if existing is None:
                locations_map['addresses'][street_address] = full_info
            elif existing is not _AMBIGUOUS_ADDRESS and existing.get('id') != loc.get('id'):
                locations_map['addresses'][street_address] = _AMBIGUOUS_ADDRESS
        loose_address = _extract_street_address_loose(address)
        if loose_address:
            existing = locations_map['addresses_loose'].get(loose_address)
            if existing is None:
                locations_map['addresses_loose'][loose_address] = full_info
            elif existing is not _AMBIGUOUS_ADDRESS and existing.get('id') != loc.get('id'):
                locations_map['addresses_loose'][loose_address] = _AMBIGUOUS_ADDRESS
        prefixed_addresses.extend(
            (key, full_info) for key in _name_prefixed_address_keys(address))

    # A name-prefixed row shares its building's strict key without being in the
    # strict tier. Record it as a co-tenant of the owner's key, gated to the
    # same place: "1 museum dr" is Greenwich CT and Roslyn NY.
    for key, info in prefixed_addresses:
        owner = locations_map['addresses'].get(key)
        if (owner is not None and owner is not _AMBIGUOUS_ADDRESS
                and owner.get('id') != info.get('id')
                and _same_address_place(owner, info)):
            cotenants = locations_map['address_cotenants'].setdefault(key, [])
            if all(c.get('id') != info.get('id') for c in cotenants):
                cotenants.append(info)

    # A key that some location owns outright is never "weak" — an explicit
    # curated name or alias states the mapping, and the brand-family guard must
    # not override a human's deliberate flagship choice.
    weak_keys -= strong_keys

    # short_names key -> every location claiming it, for keys 2+ rows claim.
    # The tier is a plain dict, so the last row written answers for all of
    # them; the fuzzy tier picks among the claimants instead (BL31).
    claimants = {}
    for loc in locations_data:
        if loc.get('closed'):
            continue
        short_name = loc.get('short_name') or ''
        for key in {short_name.lower(), _normalize_location_name(short_name)}:
            info = locations_map['short_names'].get(key)
            if info is not None:
                claimants.setdefault(key, {})[loc.get('id')] = dict(
                    info, id=loc.get('id'), name=loc.get('name'),
                    address=loc.get('address'), lat=loc.get('lat'),
                    lng=loc.get('lng'), emoji=loc.get('emoji'))
    locations_map['shared_short_names'] = {
        key: list(by_id.values()) for key, by_id in claimants.items() if len(by_id) >= 2}

    # Website-linked locations (from website_locations table)
    locations_map['website_linked'] = db.get_website_locations_map(cursor)
    # Organizer names, for the multi-venue home-venue fallback (Step 7b): the
    # only way to tell an organizer's OWN venue from the other venues it lists.
    locations_map['website_names'] = db.get_website_names(cursor)

    # Organizers / promoters / listers whose one linked row is an office or
    # home base, flagged by hand (`websites.roving_organizer`). Gates the loose
    # arm of single-venue authority in Step 3.5; see `roving_candidates` for
    # why this is a curated flag and not a heuristic.
    locations_map['roving_websites'] = db.get_roving_organizer_websites(cursor)
    # Area key -> {id: info} for the borough/neighbourhood placemarkers that a
    # "TBA - <area>" string, or a bare area under a roving organizer, may
    # resolve to (BL56; see `_area_pin`).
    area_pins = locations_map['area_pins'] = {}
    # Generic places (parks, plazas, areas): their name-prefixed "family" are
    # things INSIDE them, not branches (BL120: Domino Park / Domino Park
    # Greenmarket), so Step 0b's name-tail probe skips them.
    locations_map['generic_ids'] = {
        loc.get('id') for loc in locations_data if loc.get('generic_location')}
    for loc in locations_data:
        if not loc.get('generic_location') or loc.get('closed'):
            continue
        for label in (loc.get('name'), loc.get('short_name')):
            key = _area_key(label)
            if key:
                area_pins.setdefault(key, {})[loc.get('id')] = {
                    'id': loc.get('id'), 'name': loc.get('name'),
                    'address': loc.get('address'), 'lat': loc.get('lat'),
                    'lng': loc.get('lng'), 'emoji': loc.get('emoji')}
    # A None cursor is used only by in-memory map fixtures.
    locations_map['venue_overrides'] = venue_overrides.load_rules(cursor) if cursor is not None else []

    _report_key_collisions(locations_map)
    return locations_map


def _collapse_is_significant(raw, normalized):
    """True if normalizing `raw` dropped a venue-DISTINGUISHING part of the name.

    `_normalize_location_name` removes punctuation, a leading "The", and a
    trailing borough/city qualifier. Only the last of those changes which venue
    the string can refer to, so only it makes the resulting key a *derived* bare
    key (see `weak_keys`). Measured: without this, the curated alias
    "The Conference House" -> loc 1479 collapses to "conference house", gets
    treated as a brand key, and 65 Conference House Museum rows lose their pin
    to Conference House Park.
    """
    lowered = (raw or '').lower()
    if normalized == lowered:
        return False
    return normalized != re.sub(r"^the\s+", "", lowered).strip()


# --------------------------------------------------------------------------
# Venue-shape test for group_event_occurrences (mixed id-vs-name pairs).
# Backlog 2026-09-07 "group_event_occurrences fuses two venues when only ONE
# resolves"; measured 2026-09-09 over 2,271 crawl_results: the live damage was
# the OPPOSITE error - rooms and placeholders ("Play Area", "Venue not
# specified", "Via Zoom") splitting off into their own unmapped crawl_events,
# 147 duplicate events in two weeks. SPLIT precision 50/51 distinct combos.
# `.scratch/backlog0909/group_occ_report.md`.
# --------------------------------------------------------------------------

# Sub-space / venue-type nouns: words that describe a ROOM, wing, field or
# facility rather than identify a venue. A string built only from these is a
# sub-space of whatever venue the sibling row resolved to ("play area",
# "basketball court", "mainstage theatre"), and these words are also stripped
# before the shared-identity-token test so "Woolsey Hall at Yale" does not
# count as related to "Alice Tully Hall" merely because both are halls.
_SUBSPACE_WORDS = frozenset({
    'amphitheater', 'amphitheatre', 'annex', 'area', 'arena', 'atrium',
    'auditorium', 'backyard', 'balcony', 'ballroom', 'bandshell', 'bar',
    'basement', 'basketball', 'bleachers', 'cafe', 'cafeteria', 'chapel',
    'classroom', 'concourse', 'conference', 'courtyard', 'court', 'courts',
    'deck', 'dining', 'diamond', 'downstairs', 'entrance', 'exhibition',
    'field', 'fields', 'floor', 'foyer', 'front', 'galleries', 'gallery',
    'garage', 'garden', 'gardens', 'gate', 'greenhouse', 'grounds', 'gym',
    'gymnasium', 'hall', 'hallway', 'indoor', 'indoors', 'kitchen', 'lawn',
    'lawns', 'lobby', 'loft', 'lot', 'lounge', 'mainstage', 'meeting',
    'mezzanine', 'office', 'onsite', 'outdoor', 'outdoors', 'outside',
    'parking', 'patio', 'pavilion', 'pitch', 'play', 'playground',
    'playgrounds', 'plaza', 'pool', 'porch', 'rear', 'rink', 'rooftop',
    'room', 'sanctuary', 'screening', 'space', 'stage', 'stadium', 'studio',
    'studios', 'terrace', 'theater', 'theatre', 'track', 'upstairs',
    'veranda', 'wing', 'yard',
    # Delivery MODE, not a venue: sources publish "At the Garden & Online",
    # "Audition Essentials, in-person" as the location field.
    'hybrid', 'inperson', 'livestream', 'livestreamed', 'online', 'person',
    'remote', 'stream', 'streaming', 'virtual', 'zoom',
    # Positional / size modifiers that only ever qualify a sub-space
    # ("Open Area", "Main Lawn", "Upper Gallery", "Great Hall").
    'all', 'back', 'big', 'central', 'east', 'great', 'large', 'little',
    'lower', 'main', 'multipurpose', 'north', 'open', 'purpose', 'side',
    'small', 'south', 'upper', 'west',
})

# Placeholders that `_is_venueless_placeholder` does NOT cover. Kept local on
# purpose: that helper also drives get_location_id Step 7 (venueless -> the
# organizer's own venue) and widening it there is a separate, riskier change.
_EXTRA_PLACEHOLDER_RE = re.compile(
    r'^(?:no location|location (?:varies|unknown|pending)|venue(?: tb[adc])?|'
    r'no venue|in ?person|inperson|hybrid|citywide|'
    r'various venues|multiple venues|rain (?:location|site)|'
    r'n ?a|none|unknown)$')

# Phrases that mark a venueless row wherever they appear, not just as the whole
# string. The extractor itself writes several of them ("Venue not specified in
# page content", "Unknown (venue index not provided)", w1664 Upstate Films), and
# sources write "Offsite- please see description" (w3898 Jersey City FPL).
_PLACEHOLDER_PHRASES = (
    'not specified', 'not provided', 'not listed', 'not given', 'unspecified',
    'unknown', 'venue index', 'off site', 'offsite', 'see description',
    'see website', 'see details', 'please see', 'to be announced',
    'to be determined', 'to be confirmed', 'varies', 'via zoom', 'tba', 'tbd',
)

# Generic geographic qualifiers. Stripped before the locality test so
# "South Williamsburg", "Flatiron District" and "Upper West Side Branch" are
# recognized as the localities / branch labels they are.
_GEO_QUALIFIERS = frozenset({
    'district', 'neighborhood', 'neighbourhood', 'branch', 'area', 'greater',
    'north', 'south', 'east', 'west', 'upper', 'lower', 'central', 'downtown',
    'uptown', 'midtown', 'old', 'new', 'the', 'side', 'sides',
})

# Sub-space head nouns: a SHORT string ending in one of these is a room label
# ("Dance Room", "Multi-Use Room", "Side Lawn"), never a venue. Deliberately
# excludes the heads that real venues use ("… Theatre", "… Hall", "… Center"),
# which is what keeps "Miller Outdoor Theatre" and "Harris Theater" splitting.
# Deliberately NARROW: only heads that never name a venue in our data. NYC
# Parks venues really are called "Bloomingdale Playground", "Sheep Meadow",
# "Astoria Pool", "Wollman Rink", so 'playground'/'lawn'/'pool'/'field' must
# stay OUT — otherwise one park's event absorbs another park's.
_ROOM_HEAD_NOUNS = frozenset({
    'area', 'deck', 'floor', 'kitchen', 'lobby', 'lounge', 'patio', 'porch',
    'room', 'rooms',
})

_LOCALITY_NAMES = None


def _locality_names():
    """Bare place names that are a LOCALITY, not a venue: the city/area tokens,
    the borough tokens, every geotag in the city config (neighbourhoods, towns)
    and every city we have learned from a location address."""
    global _LOCALITY_NAMES
    if _LOCALITY_NAMES is None:
        names = set()
        for src in (city_config.generic_location_names(), city_config.geotags(),
                    city_config.city_area_tokens(), city_config.borough_tokens()):
            for n in src or ():
                key = _normalize_location_name(n)
                if key:
                    names.add(key)
                names.add(re.sub(r'[^\w\s]', '', (n or '').strip().lower()))
        names |= {'new york', 'new york city', 'nyc', 'online', 'virtual'}
        _LOCALITY_NAMES = frozenset(n for n in names if n)
    return _LOCALITY_NAMES


# BL56 (2026-10-18). A venue string that says the venue is not yet announced:
# RA writes "TBA - Brooklyn", "TBA - Secret Location", "TBA - The Bakery" and a
# bare "TBA". The text after the dash is a HINT, not a venue name, so the
# prefix/fuzzy tiers must never treat it as one ("TBA - The Bakery" fuzzy-
# matched The Bakery; "TBA - Brooklyn Warehouse" matched a venue called that).
_TBA_VENUE_RE = re.compile(
    r'^\s*(?:tba|tbd|to be (?:announced|determined|confirmed))\b'
    r'(?:\s*[-–—:,/|(]+\s*|\s+)?(?P<hint>.*?)\s*$',
    re.IGNORECASE)
_TRAILING_PAREN_RE = re.compile(r'\s*\([^()]*\)\s*$')
_AREA_VIRTUAL_NAMES = frozenset({'online', 'virtual'})


def _tba_venue_hint(location_name_raw):
    """For a "TBA"/"TBA - <hint>" venue string, the hint ('' for a bare TBA).

    None when the string is not a not-yet-announced venue.
    """
    m = _TBA_VENUE_RE.match(location_name_raw or '')
    if m is None:
        return None
    hint = m.group('hint').strip()
    if hint.endswith(')') and '(' not in hint:  # "TBA (Queens)"
        hint = hint[:-1].strip()
    return hint if re.search(r'\w', hint) else ''  # "To Be Announced!"


def _area_key(text):
    """`text` as a bare area name ("Brooklyn, NY" -> "brooklyn"), or ''.

    Same spelling rules as `_locality_names` (punctuation deleted, lower case),
    plus a trailing state suffix and our "(exact location unspecified)" marker
    dropped, so a placemarker row and a source string meet on one key. A key
    is only an AREA when `_locality_names` (the city config's boroughs,
    geotags and area tokens) lists it.
    """
    text = _UNSPECIFIED_LOCATION_MARKER_RE.sub('', text or '')
    text = ''.join(c for c in unicodedata.normalize('NFKD', text)
                   if not unicodedata.combining(c))
    key = ' '.join(re.sub(r'[^\w\s]', '', text.lower()).split())
    for suffix in city_config.state_suffixes():
        if key.endswith(suffix) and len(key) > len(suffix) + 1:
            key = key[:-len(suffix)].strip()
            break
    if key in _AREA_VIRTUAL_NAMES or key not in _locality_names():
        return ''
    return key


def _area_pin(locations_map, text):
    """The ONE generic placemarker for the area `text` names, or None.

    Pins come from the DB (`locations.generic_location = 1`), keyed by name
    and short_name via `_area_key`; area names come from the city config. Two
    pins answering one key decline.
    """
    key = _area_key(text)
    if not key:
        key = _area_key(_TRAILING_PAREN_RE.sub('', text or ''))
    index = locations_map.get('area_pins', {})
    pins = index.get(key) if key else None
    if not pins and key.startswith('the '):
        pins = index.get(key[4:])  # "The Bronx" -> the "Bronx (...)" pin
    if not pins or len(pins) != 1:
        return None
    return next(iter(pins.values()))


_ADDR_TYPE_WORD_SET = frozenset(_ADDR_TYPE_WORDS)
# Spelled-out street types are unambiguous anywhere in the string; the
# abbreviations are not (see _mentions_street).
_ADDR_SPELLED = frozenset({
    'street', 'avenue', 'boulevard', 'road', 'drive', 'place', 'lane',
    'parkway', 'highway', 'turnpike', 'terrace', 'broadway', 'bowery',
    'concourse', 'plaza'}) & _ADDR_TYPE_WORD_SET | frozenset({
    'street', 'avenue', 'boulevard', 'road', 'highway', 'parkway',
    'turnpike', 'broadway', 'bowery', 'concourse'})
_ADDR_ABBREV = _ADDR_TYPE_WORD_SET - _ADDR_SPELLED

# Words too weak to prove two strings name the SAME venue: generic geographic
# and institutional nouns, direction words, street types. Discounted on BOTH
# sides of the shared-identity-token test — "Midland Beach Parking Lot 8" must
# not read as a sub-space of "Orchard Beach" merely because both say "beach"
# (pipeline/tests/test_processor.py TestSameNameGroupingRespectsUnresolvedVenues).
_WEAK_SHARED_WORDS = frozenset(_SUBSPACE_WORDS) | _ADDR_TYPE_WORD_SET | frozenset({
    'bay', 'beach', 'bridge', 'building', 'campus', 'center', 'centre',
    'central', 'church', 'city', 'club', 'commons', 'community', 'county',
    'creek', 'east', 'green', 'harbor', 'harbour', 'heights', 'hill', 'hills',
    'house', 'island', 'lake', 'library', 'lower', 'market', 'meadow',
    'meadows', 'museum', 'new', 'north', 'old', 'park', 'parks', 'place',
    'point', 'pond', 'public', 'river', 'saint', 'school', 'south', 'square',
    'state', 'station', 'street', 'temple', 'upper', 'village', 'west',
    'york',
})


def _mentions_street(normalized):
    """True when the string names a street, intersection, block or door — the
    address/entrance shape ("Entrance—Parkside & Ocean Avenues", "86-01
    Rockaway Beach Boulevard"). Not venue-shaped: either it is the resolved
    venue's own address written differently, or a door of it.

    Plural street types count: park entrances are named by the cross streets
    ("Parkside & Ocean Avenues", "West 34th and West 35th Streets")."""
    words = normalized.split()
    for i, tok in enumerate(words):
        base = tok[:-1] if tok.endswith('s') and tok[:-1] in _ADDR_SPELLED else tok
        if base in _ADDR_SPELLED:
            return True
        if base in _ADDR_ABBREV:
            # "St" is Street only after a number or a street name — "St.
            # Cecilia Music Center" and "St. John's Rec Center" are venues, and
            # reading their "st" as Street made every saint-named venue look
            # like an address. Same trap with Dr / Ct / Pl / Sq.
            prev = words[i - 1] if i else ''
            if prev and any(c.isdigit() for c in prev):
                return True
    return bool(re.match(r'^\d+(?:-\d+)?\s', normalized))


def _depluralize(tokens):
    return {t[:-1] if len(t) > 3 and t.endswith('s') else t for t in tokens}


def _rival_venue_head(raw, normalized, resolved_refs):
    """True when a "<venue>, <street address>" string names a rival venue in
    its leading comma segment (BL43).

    That is the exact shape the extraction prompt's SESSION VENUES rule asks
    for when one listing carries sessions at two venues, and it only reaches
    the grouper when the address failed to resolve. The street tail made the
    whole string read as an address of the resolved venue, so BCCLS "Novels
    at Night" at "Bonefish Grill, 601 From Road" fused into the Upper Saddle
    River library's crawl_event (cr 135010, 2026-10-23). The head alone is
    judged by `_venue_shaped_mismatch`, so a room, locality, placeholder,
    street or anything sharing identity with the resolved venue still groups;
    the caller then still tests the WHOLE string against the resolved venue's
    references, so "Alameda Ave, Little Neck" keeps joining "Little Neck church
    parking lot".
    """
    if ',' not in raw:
        return False
    head = raw.split(',', 1)[0]
    h = _normalize_location_name(head)
    if not h or h == normalized or _mentions_street(h):
        return False
    # "Alameda Ave, Little Neck": a trailing abbreviation is a street name
    # even without a house number (`_mentions_street` wants the number so
    # that "St. Cecilia" stays a venue; a TRAILING "St"/"Ave" never is one).
    if h.split()[-1] in _ADDR_TYPE_WORD_SET:
        return False
    return _venue_shaped_mismatch(head, resolved_refs)


def _venue_shaped_mismatch(unresolved_text, resolved_refs, judge_comma_head=False):
    """True when `unresolved_text` names a DIFFERENT venue from the resolved
    row — the only case where a mixed (id vs name) pair must not fuse.

    `judge_comma_head` (BL43): also read a "<venue>, <street address>" string
    by its head instead of exempting it as street-shaped. Only the grouper's
    different-URL check asks this; see `_rival_venue_head`.

    False (keep fusing) for every shape that is not a rival venue:
      * collapses to nothing under normalization (virtual / online / bare borough)
      * a venueless placeholder ("TBD", "no location", "in-person", "offsite")
      * a bare locality (borough, town, geotag, "new york", "nyc")
      * fewer than 2 tokens, or no identity-carrying token at all
      * street / intersection / entrance shaped
      * built only from sub-space nouns ("play area", "mainstage theatre")
      * shares any identity token with, or is contained in / contains, one of
        the resolved side's reference strings (its own location text, name,
        short_name, alternate names or address) — the room/wing/garden shape
    """
    raw = unresolved_text or ''
    u = _normalize_location_name(raw)
    if not u:
        return False
    # When the RESOLVED row is itself a neighbourhood placemarker (roving
    # organizers pin to "Tribeca", "Upper East Side"), a locality string on the
    # other side is the venue's identity, not noise — w3641 Girls Who Meet runs
    # the same meetup in a different neighbourhood each week. Suppress the
    # locality exemptions in that case; the token comparison below still lets
    # "Park Slope" join "Park Slope".
    resolved_is_locality = any(
        _normalize_location_name(ref or '') in _locality_names()
        for ref in (resolved_refs or ()))
    # Sources write the listing MODE as the venue with a slash or pipe
    # ("Virtual/Online Workshop", "Mainstage Theatre|New York City Center").
    # The punctuation strip inside _normalize_location_name welds those words
    # together ("virtualonline"), which hides them from every token test.
    split_u = _normalize_location_name(re.sub(r'[/\\|;]+', ' ', raw))
    for cand in (u, split_u):
        if not cand:
            return False
        if _is_venueless_placeholder(cand) or _EXTRA_PLACEHOLDER_RE.match(cand):
            return False
        if not resolved_is_locality and cand in _locality_names():
            return False
        if any(ph in cand for ph in _PLACEHOLDER_PHRASES):
            return False
    u = split_u or u
    words = u.split()
    if len(words) < 2:
        return False
    # With `judge_comma_head`, a street tail does not exempt a rival venue
    # named before the comma (BL43); the whole string still has to share
    # nothing with the resolved venue below.
    if _mentions_street(u) and not (
            judge_comma_head and _rival_venue_head(raw, u, resolved_refs)):
        return False
    # A locality with a geographic qualifier, or a branch label.
    core = ' '.join(w for w in words if w not in _GEO_QUALIFIERS
                    and w not in _SUBSPACE_WORDS)
    if not resolved_is_locality and (not core or core in _locality_names()):
        # Nothing but geography and sub-space words left: a locality, a
        # neighbourhood with a qualifier, or a branch label ("Upper West Side
        # Branch" under Kadampa Meditation Center Upper West Side).
        return False
    toks = _roving_tokens(u)
    if not toks:
        return False
    identity = toks - _SUBSPACE_WORDS
    if not identity:
        return False
    # "<qualifier> room / area / lawn" — a room label, not a venue.
    if len(words) <= 2 and words[-1] in _ROOM_HEAD_NOUNS:
        return False
    strong = toks - _WEAK_SHARED_WORDS
    for ref in resolved_refs or ():
        r = _normalize_location_name(ref or '')
        if not r:
            continue
        if u == r or u in r or r in u:
            return False
        ref_toks = _roving_tokens(r)
        ref_identity = ref_toks - _SUBSPACE_WORDS
        if identity <= ref_toks:
            return False
        if ref_identity and ref_identity <= identity:
            return False
        # Fold plurals: Duke Farms' "Farm Barn Cafe" must read as part of
        # "Duke Farms", not as a rival venue.
        if _depluralize(strong) & _depluralize(ref_toks - _WEAK_SHARED_WORDS):
            return False
    return True


def _is_brand_family_key(locations_map, key, cand_id):
    """True if `key` is a DERIVED bare key that names 2+ same-family venues.

    The bare-`short_name` collision (memory `location_bare_shortname_collision`):
    three "Smorgasburg <somewhere>" rows exist, one of them carries the bare
    `short_name` "Smorgasburg", and so it captures every event whose source only
    said "Smorgasburg" — regardless of which market it was. The same shape
    appears without any `short_name` at all, because
    `_normalize_location_name` strips borough/city qualifiers: "Green Room NYC"
    is indexed under the bare "green room", which then out-ranks the two other
    Green Rooms. Deleting the offending row's alias does not help — the name
    just falls through to prefix/fuzzy and lands somewhere else, often worse.

    So the test is on the KEY, not on the row: a key is refused when
      (a) nothing owns it outright — no location is literally named that and no
          curated alias spells it out (see `weak_keys` in build_locations_map);
      (b) it is a strict prefix of the normalized names of 2+ DISTINCT
          locations, i.e. it names the family rather than a member;
      (c) the candidate it would return is ITSELF one of those family members.

    (c) is what keeps the rule about brands. Measured over all 62,163 distinct
    crawl_event location triples, dropping it costs 51 correct rows on one
    website alone: `short_name` "Montague" belongs to "Books Are Magic (Montague
    St)", which is not a "Montague …" venue at all — the key merely happens to
    prefix unrelated Montague Street rows, so it is distinctive shorthand rather
    than a family label, and must keep resolving.

    Refusing yields None, which `/fix-unmapped-events` surfaces — strictly
    better than a confidently wrong pin nobody notices on the map.
    """
    if key not in locations_map.get('weak_keys', ()):
        return False
    family = locations_map.get('brand_family', {}).get(key, ())
    return len(family) >= 2 and cand_id in family


# Curated bare ROOM phrases: each names a KIND of room INSIDE some larger venue,
# never a venue in its own right. A DERIVED key that collapses to one of these
# (a `short_name`, or a name whose area qualifier normalization stripped)
# captures every event whose source named only the room. loc 2488
# "Dance Room NYC" is a real Midtown dance studio, but its bare short_name and
# its normalized name both index as "dance room", and so it claimed 76 NYC Parks
# rec-center classes held in a room the feed labels "Dance Room" — the
# `location_bare_shortname_collision` shape, with no brand family for
# `_is_brand_family_key` to catch it by.
#
# Curated deliberately, NOT derived from GENERIC_LOCATION_WORDS. Measured over
# every crawl_event location string, the "every token is generic" rule refuses
# six keys, and three of them must keep resolving: "basement" (Basement NY, 303
# correct rows from RA alone), "club studio" and "park theater". Only add a
# phrase here after checking what currently reaches its owner.
#
# Refusing yields None, which `/fix-unmapped-events` surfaces — strictly better
# than a confidently wrong pin nobody notices on the map.
_BARE_ROOM_PHRASE_KEYS = {
    'dance room',
}


def _is_bare_room_phrase(locations_map, key, raw_loc_lower):
    """True if `key` is a curated bare ROOM phrase the source spelled bare.

    Only the COLLAPSED form is refused. A source that spelled the venue out in
    full ("Dance Room NYC") is naming the studio, not the room it collapses to,
    so it must still resolve — the refusal is keyed on the raw string, not on
    the normalized one both spellings share.
    """
    if key not in _BARE_ROOM_PHRASE_KEYS:
        return False
    if key not in locations_map.get('weak_keys', ()):
        return False
    return key == raw_loc_lower


def _location_record_by_id(locations_map, loc_id):
    """The full location record for `loc_id`, or None.

    The map is keyed by name, not id; this is only called on the rare Step 3.5
    redirect path, so a linear scan of the primary-name tier is fine.
    """
    if loc_id is None:
        return None
    for rec in locations_map.get('names', {}).values():
        first = rec[0] if isinstance(rec, list) else rec
        if first.get('id') == loc_id:
            return first
    return None


def _is_brand_family_name(locations_map, key):
    """True if `key` is a derived bare key naming 2+ venues of one family.

    The key-side half of `_is_brand_family_key`, with no candidate to check
    against — used where the question is "does this string name a family?"
    rather than "may this candidate answer it?".
    """
    if not key or key not in locations_map.get('weak_keys', ()):
        return False
    return len(locations_map.get('brand_family', {}).get(key, ())) >= 2


def build_websites_map(cursor):
    """Builds the website_id -> default tags map from the database."""
    return db.get_websites_with_tags(cursor)


def _brand_family_ids(locations_map, brand_key):
    """Ids of the locations a bare brand key names: name-prefix family + exact owners."""
    family = set(locations_map.get('brand_family', {}).get(brand_key, ()))
    named = locations_map.get('names', {}).get(brand_key, [])
    if isinstance(named, dict):
        named = [named]
    family.update(info['id'] for info in named)
    return family


def _names_a_generic_place(locations_map, brand_key):
    """Whether an exact name owner of `brand_key` is a generic place (park, area)."""
    generic = locations_map.get('generic_ids') or ()
    named = locations_map.get('names', {}).get(brand_key, [])
    if isinstance(named, dict):
        named = [named]
    return any(info.get('id') in generic for info in named)


def _branch_address_probes(location_name_raw, normalized_loc, sublocation_name_raw):
    """(brand key, address text, from location_name) for get_location_id's Step 0b.

    The sublocation first (BL87), then a "<brand>, <house number> <street>, …"
    location_name split at its first comma (BL120: "Threes Brewing, 113 Franklin
    Street, Brooklyn").
    """
    probes = []
    if sublocation_name_raw:
        probes.append((normalized_loc or '', sublocation_name_raw, False))
    if location_name_raw and ',' in location_name_raw:
        head, tail = location_name_raw.split(',', 1)
        tail = tail.strip()
        if _extract_street_address(tail):
            head_key = _normalize_location_name(head) or ''
            if head_key:
                probes.append((head_key, tail, True))
    return probes


# A step's answer when the event must stay unmapped: no later step may guess.
_UNMAPPED = object()


def _first_match(match):
    """Get first item if list, otherwise return as-is."""
    return match[0] if isinstance(match, list) else match


def _location_query(location_name_raw, sublocation_name_raw, source_site_name, event_name_raw,
                    locations_map, website_id):
    """What every step of `get_location_id` reads: the source strings, the keys
    built from them, and the guards a candidate has to pass."""
    normalized_loc = _normalize_location_name(location_name_raw)
    raw_loc_lower = (location_name_raw or '').strip().lower()
    normalized_subloc = _normalize_location_name(sublocation_name_raw)
    normalized_name = _normalize_location_name(event_name_raw)
    full_loc = f"{normalized_loc} {normalized_subloc}".strip()

    # Raw (un-normalized) location text + city->state index for the region-conflict
    # guard. Uses the raw strings, not the normalized keys, so the "City, ST" tail
    # and city tokens survive for _region_conflict.
    city_states = locations_map.get('city_states', {})
    # A known municipality without a named sub-venue is not a partial venue
    # name. Keep curated/exact and website-authority matches, but don't let
    # prefix/fuzzy guessing turn Rochester into Chester Court or a bare town
    # into its station. City placemarkers remain eligible.
    city_only = normalized_loc in city_states and (
        not normalized_subloc
        or bool(_extract_street_address(sublocation_name_raw or '')
                or _extract_street_address_loose(sublocation_name_raw or '')))
    area_classes = locations_map.get('area_classes', {})
    raw_geo = ' '.join(p for p in (location_name_raw, sublocation_name_raw) if p)
    # `_area_qualifier_conflict` reads the TRAILING qualifier of each `[,/]`
    # segment, so a space-join hides the city token whenever a sublocation
    # follows it: "Ace Hotel New York" + "Lobby" becomes one segment whose
    # trailing word is "Lobby", the "New York" is no longer trailing, and the
    # guard sees no qualifier at all. Measured 2026-09-01: bare
    # "Ace Hotel New York" resolved correctly to the Manhattan row, but the
    # same name with ANY sublocation fell through to Ace Hotel BROOKLYN.
    # location_name and sublocation are separate source fields, so keep that
    # boundary for the qualifier check. `_region_conflict` deliberately still
    # gets the space-joined form — it parses an address tail, not fields.
    raw_geo_fields = ', '.join(
        p for p in (location_name_raw, sublocation_name_raw) if p)

    def conflicts(info):
        """True if this candidate names a region/area the source contradicts.

        Two independent guards, both keyed on the RAW source text: a
        cross-municipality state conflict (`_region_conflict`), and a
        borough/city qualifier the name-collapse would otherwise have thrown
        away (`_area_qualifier_conflict`).
        """
        return (_region_conflict(raw_geo, info, city_states)
                or _area_qualifier_conflict(raw_geo_fields, info, area_classes))

    # Location-only keys (for prefix matching where event names cause false positives)
    location_keys = []
    if len(full_loc) > 3:
        location_keys.append(full_loc)
    if len(normalized_loc) > 3 and normalized_loc not in location_keys:
        location_keys.append(normalized_loc)

    # Keys too short for the guard above, admitted to the EXACT tiers only.
    #
    # The > 3 floor exists for prefix (Step 4) and fuzzy (Step 5) matching, where
    # a 2-3 character key matches half the corpus. Applied to the exact tiers as
    # well, it made every venue whose normalized name is that short unreachable
    # BY ITS OWN NAME: `_normalize_location_name('OS NYC')` strips the area
    # qualifier and yields 'os', so no search key was built at all and Steps 1-2
    # never ran. (`build_locations_map` only indexes such a key for length 3 and
    # up until 2026-09-02 — see `_MIN_NORMALIZED_KEY_LEN`, which is the other
    # half of this fix; without it 'os' is built here and still matches
    # nothing.) Blast radius
    # when found (2026-08-27): 7 locations (OS NYC, d.b.a., Q.E.D., NYU Brooklyn,
    # BKK New York, DSK Brooklyn, KRU Brooklyn) plus 46 curated alternate names
    # dead the same way ('A.I.R.', 'P.I.T.', 'FIT NYC', 'JCC Manhattan', …) —
    # their events went NULL on every crawl.
    #
    # Safe because an EXACT hit is a full-string identity, not a partial one, and
    # every Step 1/2 guard still applies (area conflict, region conflict,
    # brand-family, single-venue initialism). Measured over the live corpus the
    # same day: 86 short keys across the three tiers, and ZERO of them map to
    # more than one location — so this cannot introduce an ambiguous match. These
    # keys are deliberately kept OUT of `location_keys`, so prefix and fuzzy
    # matching still never see them.
    short_exact_keys = []
    for candidate in (full_loc, normalized_loc):
        if candidate and len(candidate) <= 3 and candidate not in short_exact_keys:
            short_exact_keys.append(candidate)

    # Snapshot before adding heuristic variants. The website-scoped tier (Step 1)
    # only consults primary keys — it represents user-curated mappings that take
    # precedence over our extraction-recovery heuristics.
    primary_search_keys = location_keys + short_exact_keys
    # BL33: a location_name that normalization empties ("Manhattan", any bare
    # borough or city name) builds no key, so a website-scoped alias spelling
    # exactly that string was unreachable: w3614/w3631 curate "Manhattan" ->
    # the borough pin and their ~60 rows in 90 days still fell through to a
    # fallback or NULL. The scoped tier indexes the raw lowercase alias too, so
    # try the raw string there, after the location keys and before the event
    # name. Only without a sublocation: "Manhattan" + "Central Park" names the
    # park, which the exact tier finds. Step 1 ONLY: the cross-site tier (5c)
    # also reads primary_search_keys, and one site's bare-borough alias must
    # not decide every other site's bare "Manhattan".
    website_alt_keys = list(primary_search_keys)
    if raw_loc_lower and not normalized_loc and not normalized_subloc:
        website_alt_keys.append(raw_loc_lower)
    if len(normalized_name) > 3:
        primary_search_keys.append(normalized_name)
        website_alt_keys.append(normalized_name)

    # Also let website-scoped alts (Step 1) match the venue-name portion before a
    # comma-address tail. Aggregators often emit "Columbus Park, 199 W Franklin
    # St, Hackensack" as one location string; a curated per-website alt keyed on
    # the bare "Columbus Park" should still resolve it (and disambiguate two
    # same-named parks in different towns that the state-level guard can't split).
    if location_name_raw and ',' in location_name_raw:
        before_comma_key = _normalize_location_name(location_name_raw.split(',')[0])
        if len(before_comma_key) > 3 and before_comma_key not in primary_search_keys:
            primary_search_keys.append(before_comma_key)
            website_alt_keys.append(before_comma_key)

    # Variant: handle "Branch, Room" patterns (e.g. BPL "Highlawn, Meeting Room")
    # by also trying just the part before the first comma. Some extraction passes
    # mash the room name into location instead of putting it in sublocation —
    # without this we silently miss the venue. We also try common venue-type
    # suffix completions so a bare "Highlawn" can hit "Highlawn Library".
    # ' park' deliberately omitted: too easily fuzzy-matches "X Parkway".
    # Heuristic (extraction-recovery) variants are tracked separately from the
    # keys the source actually gave us. Step 2 tries every EXACT key across all
    # tiers before it will consider a mangled variant in ANY tier — see the
    # comment there for why the reverse order silently lost library branches.
    heuristic_keys = set()

    if location_name_raw and ',' in location_name_raw:
        before_comma = _normalize_location_name(location_name_raw.split(',')[0])
        if before_comma and before_comma != normalized_loc and len(before_comma) > 3:
            for suffix in (' library', ' garden', ' center', ' studio', ''):
                variant = (before_comma + suffix).strip()
                if variant and variant not in location_keys:
                    location_keys.append(variant)
                    heuristic_keys.add(variant)

    # Variant: handle generic venue-type suffixes (e.g. "Pleasant Village
    # Community Garden" when DB has "Pleasant Village", or "La Petit Versailles
    # Garden" when DB has "Le Petit Versailles"). Strip and re-try.
    for suffix in (' community garden', ' garden', ' library', ' center', ' park'):
        if normalized_loc.endswith(suffix) and len(normalized_loc) > len(suffix) + 3:
            stripped = normalized_loc[:-len(suffix)].strip()
            if stripped and stripped not in location_keys:
                location_keys.append(stripped)
                heuristic_keys.add(stripped)
            break

    # All search keys including event name (for exact and fuzzy matching)
    search_keys = location_keys.copy()
    if len(normalized_name) > 3:
        search_keys.append(normalized_name)

    def make_result(info, step, guard='full'):
        """Screen a candidate and build the result, or None if a guard refuses it.

        EVERY return path of the cascade goes through here, so a candidate is
        screened by default and a new guard added to `conflicts` reaches every
        tier at once (until 2026-09-04 each tier called the guards by hand and
        four return paths — address, single-venue authority, sublocation
        address, website fallbacks — called none).

        `guard`: 'full' — region + area-qualifier conflicts (`conflicts`);
        'area' — only the area-qualifier guard, for the curated website-scoped
        tiers: the collapse overreaching is the ONE thing curation cannot
        speak for, every other heuristic yields to the curated mapping.
        `step` names the tier that answered, carried on the result for
        diagnostics and A/B measurement.
        """
        if guard == 'full' and conflicts(info):
            return None
        if guard == 'area' and _area_qualifier_conflict(raw_geo_fields, info, area_classes):
            return None
        return {
            'id': info.get('id'),
            'emoji': info.get('emoji'),
            'step': step,
        }

    # Keys the index only carries because normalization collapsed a longer name
    # onto them. Admitted to the EXACT tiers (Steps 1-2) and to nothing else —
    # see `short_index_keys` in build_locations_map.
    short_index_keys = locations_map.get('short_index_keys', frozenset())

    # A single-venue site abbreviating itself must not be captured by an
    # unrelated location that happens to own that acronym as its whole name.
    # secretrisoclub.com emits "SRC"; an exact match on names["src"] handed six
    # events to a DUMBO art space also called SRC, three miles from Bushwick.
    # Only the extracted location name itself is checked (not the mangled
    # variants or the event name), and only when the acronym expands to exactly
    # the venue this website is linked to — so a genuinely different venue named
    # in full still wins the exact match, as it should.
    home_venue = _single_linked_venue(locations_map, website_id)
    home_is_initialism = (
        home_venue is not None
        and _is_initialism_of(normalized_loc, home_venue.get('name') or '')
    )

    # The "<venue> at <container>" halves (Steps 3.6 and 5e).
    venue_at = _split_venue_at_container(location_name_raw)
    venue_text = f"{location_name_raw or ''} {sublocation_name_raw or ''}"

    # Every name tier, for the steps that scan keys (5 and 6).
    all_tiers = [
        (0, locations_map.get('names', {})),
        (1, locations_map.get('alternate_names', {})),
        (2, locations_map.get('short_names', {}))
    ]
    # This website's own curated aliases (Step 1).
    website_tier = (locations_map.get('website_scoped', {}).get(website_id) or {}
                    if website_id else {})
    if website_tier:
        all_tiers.insert(0, (-1, website_tier))

    return SimpleNamespace(
        location_name_raw=location_name_raw, sublocation_name_raw=sublocation_name_raw,
        source_site_name=source_site_name, locations_map=locations_map, website_id=website_id,
        normalized_loc=normalized_loc, normalized_subloc=normalized_subloc,
        normalized_name=normalized_name, full_loc=full_loc, raw_loc_lower=raw_loc_lower,
        raw_geo_fields=raw_geo_fields, venue_text=venue_text, city_only=city_only,
        area_classes=area_classes, location_keys=location_keys, short_exact_keys=short_exact_keys,
        heuristic_keys=heuristic_keys, search_keys=search_keys,
        primary_search_keys=primary_search_keys, website_alt_keys=website_alt_keys,
        short_index_keys=short_index_keys, home_venue=home_venue,
        home_is_initialism=home_is_initialism, venue_at=venue_at, website_tier=website_tier,
        all_tiers=all_tiers, conflicts=conflicts, make_result=make_result)


def _match_tba(q):
    location_name_raw, sublocation_name_raw = q.location_name_raw, q.sublocation_name_raw
    locations_map, website_id = q.locations_map, q.website_id
    normalized_loc, raw_loc_lower, make_result = q.normalized_loc, q.raw_loc_lower, q.make_result

    # Step 0 (BL56): a not-yet-announced venue ("TBA", "TBA - Brooklyn",
    # "TBA - The Bakery"). What follows the "TBA" is a HINT, so it may only
    # resolve by identity, never by prefix/fuzzy similarity:
    #   * an area hint ("Brooklyn", "Chinatown") -> that area's generic pin,
    #     or nothing when we have no pin for it;
    #   * a curated alias of the whole string (RA's w388 "TBA - Rock Bar -
    #     185 Christopher Street", the global "TBA - Little Shop of Soil");
    #   * a hint that is EXACTLY a venue's name or alternate name ("TBA -
    #     Brooklyn Brewery": RA prefixes promoter-made venue records whose
    #     venue is known);
    #   * anything else ("TBA - Secret Location", "TBA - Bushwick / Ridgewood")
    #     stays unmapped.
    # A bare "TBA" (or a city-wide "TBA - NYC") names no venue and no area and
    # keeps the ordinary cascade: curated aliases, then the venue-less policy
    # (the organizer's own venue, Steps 3.5/7). Its 3-letter key never reaches
    # the prefix/fuzzy tiers.
    tba_hint = _tba_venue_hint(location_name_raw)
    if tba_hint is not None and tba_hint.lower() in _city_level_names():
        tba_hint = ''
    if tba_hint == '' and _area_key(sublocation_name_raw):
        tba_hint = sublocation_name_raw.strip()  # "TBA" + sublocation "Queens"
    if tba_hint and _area_key(tba_hint):
        # Checked before the curated aliases: normalization drops a trailing
        # borough, so "TBA (Queens)" collapses to the same "tba" key as RA's
        # curated "TBA Brooklyn" alias.
        pin = _area_pin(locations_map, tba_hint)
        return (pin and make_result(pin, 'tba_area')) or _UNMAPPED
    if tba_hint:
        hint_keys = [k for k in dict.fromkeys((
            raw_loc_lower, normalized_loc,
            _normalize_location_name(location_name_raw.split(',')[0]),
            tba_hint.lower(), _normalize_location_name(tba_hint),
            _normalize_location_name(tba_hint.split(',')[0]))) if k]
        for tiers, guard in ((('website_scoped',), 'area'),
                             (('names', 'alternate_names'), 'full')):
            for key in hint_keys:
                cand = _exact_unambiguous(locations_map, key, website_id, tiers)
                if cand and (result := make_result(cand, 'tba_exact', guard=guard)):
                    return result
        # A street address in the hint is an identity too (Step 3's tier).
        match = _address_tier_match(
            locations_map, _extract_street_address(tba_hint.lower()), location_name_raw)
        if (match is not None and match is not _AMBIGUOUS_ADDRESS
                and (result := make_result(match, 'tba_address'))):
            return result
        pin = _area_pin(locations_map, tba_hint)
        return (pin and make_result(pin, 'tba_area')) or _UNMAPPED
    return None


def _match_branch_address(q):
    location_name_raw, sublocation_name_raw = q.location_name_raw, q.sublocation_name_raw
    locations_map, normalized_loc = q.locations_map, q.normalized_loc
    make_result = q.make_result

    # Step 0b: a bare brand plus a unique branch address identifies that branch
    # more precisely than the unqualified primary name of another branch.
    # Restrict this to members of the same named family: a co-tenant at the
    # address is not evidence that the explicitly named venue is wrong.
    #
    # Runs BEFORE the website-scoped tier (BL87, 2026-11-05). A scoped alias on
    # a bare chain name ("ShopRite" -> ShopRite of Greenway Plaza for w459
    # Yonkers PL) is a default for the listings that name no branch; it cannot
    # speak for a listing whose own street address is a different branch's
    # (Narcan pop-up at "278 Tuckahoe Rd" -> ShopRite of Tuckahoe Road, 4.3 km
    # away). The source's address is the stronger identity, and the family gate
    # keeps an unrelated co-tenant from overriding the curated mapping.
    #
    # BL120 (2026-12-04), two widenings, both still gated on the family:
    #   * the branch address may sit in the location_name TAIL rather than the
    #     sublocation: w1393's "Threes Brewing, 113 Franklin Street, Brooklyn"
    #     is brand "Threes Brewing" + the Greenpoint branch's address, and fell
    #     to the Gowanus flagship 1044 via the before-comma exact name;
    #   * a strict address key several rows own (Threes Greenpoint 4543 and
    #     Chama Mama Greenpoint 11542 both at 113 Franklin St) still names the
    #     branch when exactly ONE owner is a member of the named family. Two
    #     family members at one address stay undecided.
    for brand_key, address_text, from_name in _branch_address_probes(
            location_name_raw, normalized_loc, sublocation_name_raw):
        family = _brand_family_ids(locations_map, brand_key)
        if len(brand_key) < 5 or len(family) < 2:
            continue
        # The name-tail form only: "<place>, <its address>" names the place
        # itself when the place is generic ("Domino Park, 15 River St" is the
        # park, not the Domino Park Greenmarket that owns that address). The
        # sublocation form keeps BL87's answers ("Flushing" + "41-17 Main
        # Street" is Flushing Library; replay 2026-12-04).
        if from_name and _names_a_generic_place(locations_map, brand_key):
            continue
        for tier_name, parser in (
                ('addresses', _extract_street_address),
                ('addresses_loose', _extract_street_address_loose)):
            address_key = parser(address_text)
            branch = locations_map.get(tier_name, {}).get(address_key)
            if branch is _AMBIGUOUS_ADDRESS and tier_name == 'addresses':
                members = [o for o in locations_map.get('address_owners', {}).get(address_key, ())
                           if o.get('id') in family]
                branch = members[0] if len(members) == 1 else None
            if (branch is not None and branch is not _AMBIGUOUS_ADDRESS
                    and branch.get('id') in family
                    and (result := make_result(branch, 'branch_address'))):
                return result
    return None


def _match_website_alias(q):
    location_name_raw, sublocation_name_raw = q.location_name_raw, q.sublocation_name_raw
    locations_map, website_id = q.locations_map, q.website_id
    website_alt_keys, website_tier, make_result = q.website_alt_keys, q.website_tier, q.make_result

    # Step 1: Website-scoped alternate names (highest priority, most specific).
    # Uses primary_search_keys, not heuristic variants — user-curated mappings
    # should win, and a per-website override deserves the original input.
    for key in website_alt_keys:
        if key in website_tier:
            # The ONE thing curation cannot speak for: the key is the
            # COLLAPSED form, so a curated "Downtown Manhattan" alias also
            # answers to "Downtown Brooklyn" (both are the bare "downtown").
            # That is the collapse overreaching, not a mapping anyone chose
            # — MAS (w494) has exactly this alias, and all 36 of its
            # "Downtown Brooklyn" rows resolve to Lower Manhattan. Only an
            # area conflict is checked here; every other heuristic still
            # yields to the curated mapping.
            if _alias_names_anothers_address(
                    locations_map, key, website_tier[key],
                    f"{location_name_raw or ''} {sublocation_name_raw or ''}", website_id):
                continue
            if (result := make_result(website_tier[key], 'website_alt', guard='area')):
                return result
    return None


def _match_website_alias_feature(q):
    location_name_raw, locations_map = q.location_name_raw, q.locations_map
    website_tier, make_result = q.website_tier, q.make_result

    # Step 1b: the FEATURE half of a "<Parent venue> — <specific feature>"
    # string. Measured 2026-09-02: the more specific the source got, the
    # worse the resolver did — "Brooklyn Bridge Park — Pier 3 Central Lawn"
    # resolved to the whole 85-acre park (loc 140) while an earlier crawl of
    # the same page, emitting the bare "Pier 3", resolved correctly to Pier
    # 3 at Brooklyn Bridge Park. The qualifier was present and being thrown
    # away, and Step 3.5 (single-venue website authority, w162 is linked to
    # the park) answered with the parent before prefix/fuzzy saw anything.
    #
    # Three gates, because a bare feature key is the string that must never
    # pick a venue on its own:
    #   * `_parent_qualified_feature_key` requires an explicit delimiter and
    #     a leading half that EXACTLY names a location;
    #   * the lookup is confined to the website-scoped tier, which is
    #     hand-curated per website — w162 curates "pier 3 central lawn",
    #     "pier 2 turf", "greenway terrace" precisely for this site. The
    #     global tiers never see the key: a bare feature name pulling an
    #     event onto an unrelated venue that happens to share it is the
    #     sibling-hijack risk documented on `composite_keys` below; and
    #   * `_child_of_parent` requires the answer to actually sit inside the
    #     parent, which is what makes the trailing half "more specific"
    #     rather than merely "the other half".
    #
    # Runs AFTER the loop above, so every key the source itself supplied
    # still wins; this can only ever convert a non-Step-1 result into a
    # Step 1 one.
    split = _parent_qualified_feature_key(location_name_raw, locations_map)
    if split and split[1] in website_tier:
        parent_key, feature_key = split
        cand = _first_match(website_tier[feature_key])
        if (_child_of_parent(cand, parent_key)
                and (result := make_result(cand, 'website_alt_feature', guard='area'))):
            return result
    return None


def _match_website_alias_sublocation(q):
    sublocation_name_raw, locations_map = q.sublocation_name_raw, q.locations_map
    website_id, normalized_loc = q.website_id, q.normalized_loc
    normalized_subloc, website_tier, make_result = q.normalized_subloc, q.website_tier, q.make_result

    # Step 1c (BL105): the SUBLOCATION alone is a website-scoped alias of a
    # different location, and the location_name exactly names the parent.
    # Park Avenue Synagogue w6202 writes location_name "Park Avenue
    # Synagogue" with sublocation "89th Street" for programs in its Eli M.
    # Black Lifelong Learning Center (13050, 11 E 89th St). w6202 curates
    # the alias "89th Street" -> 13050, but no search key is the bare
    # sublocation, so Step 2 answered with the sanctuary row 12595 and every
    # such listing needed a venue override. Step 1b does not cover it: there
    # is no delimiter inside the location name, and 13050 is not named or
    # addressed as inside 12595.
    #
    # The composite-key comment below explains why a sublocation is never
    # a search key on its own ("Pier 6", "Studio A" would pull events onto
    # unrelated venues). Three gates keep this inside that rule:
    #   * the sublocation key is looked up in THIS website's curated tier
    #     only — a person mapped exactly that string for exactly this site;
    #   * the location_name must EXACTLY and unambiguously name a location
    #     (the parent) that is one of THIS website's own linked venues
    #     (`website_locations`). Measured 2026-11-24 over every stored
    #     crawl_event with a sublocation: without the link gate the rule
    #     moved 247 distinct rows, and the wrong ones were all a parent
    #     the site merely lists, with an alias naming its CONTAINER or a
    #     co-tenant: NYC Parks "Old Stone House" + "Washington Park" ->
    #     J.J. Byrne Playground, Seaport Museum "Bowne & Co." + "Seaport
    #     Museum" -> the museum, "The Attic" + "20 Meadow Street" ->
    #     Hello Meadow;
    #   * a delivery-only sublocation ("Online only", "Zoom") names no
    #     place, so it never moves a listing off the venue it names
    #     (NYPL "Stavros Niarchos Foundation Library (SNFL)" + "Online
    #     only" would otherwise go to the w3 "Online only" alias);
    #   * the alias target must be the parent's neighbour (within
    #     `_SUBLOCATION_ALIAS_MAX_METRES`) or named/addressed as its child.
    #     A site-wide room alias ("Main Hall" -> the organizer's hall) must
    #     not drag a listing at a DIFFERENT named venue that has its own
    #     "Main Hall" across town. An off-site target (not one of the
    #     website's linked venues) may sit up to
    #     `_SUBLOCATION_ALIAS_OFFSITE_MAX_METRES` away (BL123(k)).
    if (normalized_subloc and normalized_subloc in website_tier and normalized_loc
            and not _delivery_only_location(sublocation_name_raw or '')):
        target = _first_match(website_tier[normalized_subloc])
        parent = _exact_unambiguous(locations_map, normalized_loc, website_id,
                                    ('website_scoped', 'names', 'alternate_names'))
        linked_ids = {v.get('id') for v in
                      locations_map.get('website_linked', {}).get(website_id, ())}
        if (parent is not None and target is not None
                and parent.get('id') in linked_ids
                and target.get('id') != parent.get('id')
                and (_within_metres(target, parent, _SUBLOCATION_ALIAS_MAX_METRES)
                     or _child_of_parent(target, normalized_loc)
                     or (target.get('id') not in linked_ids
                         and _within_metres(target, parent,
                                            _SUBLOCATION_ALIAS_OFFSITE_MAX_METRES)))
                and (result := make_result(target, 'website_alt_sublocation', guard='area'))):
            return result
    return None


def _match_exact(q):
    locations_map, website_id = q.locations_map, q.website_id
    normalized_loc, normalized_subloc = q.normalized_loc, q.normalized_subloc
    full_loc, raw_loc_lower = q.full_loc, q.raw_loc_lower
    city_only, location_keys = q.city_only, q.location_keys
    short_exact_keys, heuristic_keys = q.short_exact_keys, q.heuristic_keys
    search_keys, home_venue = q.search_keys, q.home_venue
    home_is_initialism, make_result = q.home_is_initialism, q.make_result

    # Step 2: Exact matches in global tiers (names, alternate_names, short_names).
    # The 'names' tier is the location's own primary name (high confidence — a
    # city token there is usually part of the name). The alternate_names and
    # short_names tiers are looser, so a same-named place in a conflicting
    # municipality is rejected via the region-conflict guard (e.g. the global
    # "Columbus Park" alt of Manhattan's park vs a "Columbus Park, Hoboken" event).
    #
    # Key specificity outranks tier priority. The keys are grouped composite
    # (name + sublocation) first, then exact-location, then heuristic variants,
    # then the event name, and each GROUP is run
    # across all three tiers before the next group starts. Tier order is
    # unchanged within a group, and the groups preserve the original relative
    # order, so this only ever demotes a mangled key below an exact one.
    #
    # Why it matters: the suffix-strip above turns "Park Slope Library" into the
    # bare "park slope". With tiers looping outermost, that stripped key hit
    # names["park slope"] — the neighborhood GENERIC — before
    # alternate_names["park slope library"] — the actual branch — was ever
    # consulted. A library branch was therefore only reachable if its PRIMARY
    # name was literally "<Neighborhood> Library"; reachable-by-alt branches
    # silently dumped their events onto the neighborhood pin. That is the
    # `location_name_vs_program_name` failure mode, and 31 generic/branch pairs
    # were exposed to it.
    exact_loc_keys = ([k for k in location_keys if k not in heuristic_keys]
                      + short_exact_keys)
    variant_loc_keys = [k for k in location_keys if k in heuristic_keys]
    event_name_keys = [k for k in search_keys if k not in location_keys]

    # The SAME principle, one level finer: `full_loc` (location_name +
    # sublocation) is strictly more specific than `normalized_loc`, so it gets
    # its own group ahead of the bare name instead of merely sitting first
    # within a group whose loop puts tiers on the outside.
    #
    # Regression this fixes: location_name="Brooklyn Bridge Park",
    # sublocation="Pier 6" hit names["brooklyn bridge park"] (loc 140, the whole
    # 85-acre park) before alternate_names["brooklyn bridge park pier 6"]
    # (loc 10398, the actual pier) was ever consulted — the composite key was
    # built, it just never got its turn. Every multi-venue campus, park and
    # complex in the DB is in that shape: the parent's name is always in the
    # `names` tier, and a child feature's "<parent> <feature>" form is almost
    # always an ALTERNATE name, so the parent won every time.
    #
    # Only an EXACT full-string hit on the composite can win here, and only when
    # a sublocation exists at all (otherwise full_loc == normalized_loc and this
    # group is empty), so nothing without a sublocation changes. Measured
    # 2026-08-31 over all 65,825 distinct crawl_event (location_name,
    # sublocation, website_id, event_name) rows: 40 move, 470 crawl_event rows,
    # and every one of them is a RE-PIN onto the more specific feature — zero
    # newly-NULL. Jazz at Lincoln Center -> The Appel Room, Prospect Park ->
    # the Audubon Center / Grand Army Plaza entrance, Cornell Tech -> the Tata
    # Innovation Center, Gagosian -> Gagosian Park & 75, Temple Emanu-El -> the
    # Streicker Center, Time Out Market -> its Union Square hall.
    #
    # It also EXPOSES bad curated alts, because it consults rows nothing reached
    # before: "Jackie Robinson Park (Bandshell)" pointed at Northern Manhattan
    # Arts Alliance (the programmer's midtown-Heights office, not the venue) and
    # would have taken 32 rows with it. That row was corrected, not coded around
    # — a wrong alt is wrong at every tier, and this one already hijacked the
    # bare string. Expect more of them; they are data bugs this makes visible.
    #
    # NOT done here: making the sublocation a search key ON ITS OWN. That would
    # let a bare feature name pull an event off its correct parent onto an
    # unrelated venue that happens to share the feature's name ("Pier 6",
    # "The Glade", "Studio A"), which is the sibling-hijack risk this whole
    # family of bugs is about. The composite carries the parent's name with it
    # and cannot do that.
    composite_keys = []
    if normalized_subloc and full_loc != normalized_loc:
        composite_keys = [k for k in exact_loc_keys if k == full_loc]
        exact_loc_keys = [k for k in exact_loc_keys if k != full_loc]

    for key_group in (composite_keys, exact_loc_keys, variant_loc_keys, event_name_keys):
        for tier_name in ['names', 'alternate_names', 'short_names']:
            tier = locations_map.get(tier_name, {})
            for key in key_group:
                if key in tier:
                    cand = _first_match(tier[key])
                    # A derived bare key that names a whole family of venues
                    # ("smorgasburg", "green room") can't pick a member.
                    if _is_brand_family_key(locations_map, key, cand.get('id')):
                        continue
                    # A derived bare key that names a ROOM rather than a venue
                    # ("dance room") can't pick the building it sits in.
                    if _is_bare_room_phrase(locations_map, key, raw_loc_lower):
                        continue
                    # A bare municipality/neighbourhood name is not the
                    # display shorthand of a venue somewhere else (BL31): the
                    # short_name "Sunnyside" of Washington Irving's house in
                    # Irvington took every bare "Sunnyside" (a Queens
                    # neighbourhood). Prefix/fuzzy already refuse `city_only`
                    # input; this closes the exact short_names tier the same
                    # way, unless the venue is a placemarker for that place or
                    # this website's own linked venue.
                    if (city_only and tier_name == 'short_names'
                            and key == normalized_loc
                            and not _is_city_placemarker(cand, normalized_loc)
                            and cand.get('id') not in {
                                v.get('id') for v in
                                locations_map.get('website_linked', {}).get(website_id, ())}):
                        continue
                    if (home_is_initialism and key == normalized_loc
                            and cand.get('id') != home_venue.get('id')):
                        if (result := make_result(home_venue, 'initialism_home')):
                            return result
                        continue
                    if (result := make_result(cand, f'exact_{tier_name}')):
                        return result
    return None


def _match_address(q):
    locations_map, website_id = q.locations_map, q.website_id
    venue_text, search_keys = q.venue_text, q.search_keys
    make_result = q.make_result

    # Step 3: Address matching (e.g., "347 Davis Ave" matches location at that address)
    for key in search_keys:
        street_addr = _extract_street_address(key)
        match = _address_tier_match(locations_map, street_addr, venue_text, website_id)
        if (match is not None and match is not _AMBIGUOUS_ADDRESS
                and (result := make_result(match, 'address'))):
            return result
    return None


def _match_venue_at_container(q):
    locations_map, website_id = q.locations_map, q.website_id
    raw_loc_lower, venue_at = q.raw_loc_lower, q.venue_at
    make_result = q.make_result

    # Step 3.6: "<venue> at <container>" — the LEFT half exactly names a venue.
    #
    # Industry City w53 (2026-09-07): once the page carried each event once, the
    # extractor wrote "Fort Hamilton Distillery at Industry City", "Brooklyn Kura
    # at Industry City" ... and 16 of 48 rows resolved to NULL — the tenant alias
    # and the campus name both exist, the combined string matches neither, and
    # Step 1b only handles curated child alts behind a dash/colon. The shape is
    # general: "Pier 97 at Hudson River Park", "David H. Koch Theater at
    # Lincoln Center", "Audubon Center at Prospect Park", "Le Bain @ The
    # Standard" (233 NULL rows over 60 days had a half that resolves exactly).
    #
    # Deliberately exact-only on the venue half (website-scoped, names,
    # alternate_names — NOT short_names, whose weak keys turn "The Plaza at City
    # Point" into some other Plaza), with Step 2's ambiguity and brand-family
    # refusals, and it runs BEFORE Step 3.5 so a single-venue site's authority
    # cannot hand the park back when the pier was named. When the container
    # half ALSO resolves, the venue must sit inside it — named/addressed as its
    # child, or within 1 km — otherwise "Jersey City Theater Center at White
    # Eagle Hall" (an organization AT a venue) would pin to the organization's
    # office; that case falls through to Step 5e, which answers the container.
    if venue_at:
        venue_key = _normalize_location_name(venue_at[0])
        container_key = _normalize_location_name(venue_at[1])
        if (venue_key and len(venue_key) >= 4 and venue_key not in GENERIC_LOCATION_WORDS
                and not _is_bare_room_phrase(locations_map, venue_key, raw_loc_lower)):
            venue = _exact_unambiguous(locations_map, venue_key, website_id,
                                       ('website_scoped', 'names', 'alternate_names'))
            if venue:
                container = _exact_unambiguous(
                    locations_map, container_key, website_id,
                    ('website_scoped', 'names', 'alternate_names', 'short_names'))
                if container is None:
                    # Nothing to check the venue against, so the venue half
                    # must be distinctive on its own: two or more tokens and
                    # not a venue TYPE. Measured 2026-09-07: "The Amphitheater
                    # at Hebert Von King Park" (typo'd park) otherwise pinned to
                    # the Coney Island Amphitheater via its bare alias, and
                    # "Oberon at the New Museum" to an unrelated "Oberon".
                    inside = (len(venue_key.split()) >= 2
                              and venue_key not in _VENUE_TYPE_WORDS)
                else:
                    # 150 m = the same building or campus block. 1 km was
                    # measured and is too loose for this city: "Oko Farms @
                    # Honey's" pinned to the farm's own row a few blocks from
                    # the bar the event is at.
                    inside = (container.get('id') == venue.get('id')
                              or _child_of_parent(venue, container_key)
                              or _within_metres(venue, container, 150))
                if inside and (result := make_result(venue, 'venue_at_container')):
                    return result
    return None


def _match_single_venue_site(q):
    locations_map, website_id = q.locations_map, q.website_id
    normalized_loc, home_venue = q.normalized_loc, q.home_venue
    home_is_initialism, conflicts, make_result = q.home_is_initialism, q.conflicts, q.make_result

    # Step 3.5: Single-venue website authority.
    # When the source website is linked to exactly ONE venue, that venue is
    # authoritative for events crawled from it. If the extracted location_name is
    # only a brand prefix/substring of the venue (e.g. "Regal" from a specific
    # Regal theater's own site, "AMC" from one AMC) it would otherwise prefix- or
    # fuzzy-match an ARBITRARY same-brand venue below and collapse many theaters
    # onto one location. Prefer the website's own venue. A specific DIFFERENT
    # venue name is already returned by the exact/address steps above, so this
    # only fires for generic/partial names consistent with the linked venue.
    # An initialism counts as "consistent with the linked venue" too: neither the
    # substring nor the Levenshtein test relates "src" to "secret riso club", so
    # without it a self-abbreviating venue falls through to prefix/fuzzy matching
    # and lands on an arbitrary venue or nothing at all.
    if home_venue is not None and normalized_loc and len(normalized_loc) >= 3:
        v_name = _normalize_location_name(home_venue.get('name') or '')
        consistent = bool(v_name) and (
            normalized_loc in v_name or v_name in normalized_loc
            or home_is_initialism
        )
        # The Levenshtein arm is the loose one, and on its own it lets a
        # single-venue website claim a name that plainly belongs to somebody
        # else: "Books Are Magic" scores 0.69 against "Brooklyn Book Bodega",
        # so Brooklyn Book Bodega's site would pin the bookstore's readings onto
        # itself (memory `single_venue_website_authority_claims`). That only
        # became reachable once Step 2 started declining brand-family keys, so
        # the veto is scoped to exactly that: a name Step 2 refused because it
        # names a family of venues is a name that belongs to somebody else, and
        # unmapped is the honest answer. Deliberately NOT a general "is this a
        # known venue" test — measured, that also un-pinned 57 Bronx CB9 rows
        # ("ShopRite Community Room") and every org whose events say "New York
        # City", which the fallback is there to catch. The substring and
        # initialism arms are untouched: those describe the home venue itself,
        # which is the whole point of the tier ("Regal" from one Regal
        # theater's own site).
        # Second veto on the same loose arm: a ROVING ORGANIZER (hand-flagged
        # `websites.roving_organizer`; see the `roving_candidates` block
        # comment) gets no Levenshtein leniency for a string that looks like a
        # venue — its linked row is an office or home base, so a name that
        # merely resembles it is somebody else's venue and unmapped is the
        # honest answer. Placeholders ("Not specified", "Location TBA",
        # "Various venues", a bare city name) still fall back to the organizer,
        # which is the policy for venue-less events. The substring and
        # initialism arms are untouched (they describe the home venue itself).
        # Measured 2026-09-04 over all 66,941 distinct crawl_events triples
        # with the 43 flagged sites: `.scratch/loc0904/ab_result.json`.
        is_roving = website_id in locations_map.get('roving_websites', ())
        if (not consistent and _is_venueless_placeholder(normalized_loc)
                and (is_roving or len(normalized_loc.split()) <= 4)):
            # The organizer's own placeholder: home venue, explicitly. Left to
            # the Levenshtein arm this was luck ("not specified" happened to
            # score 0.6 against "nyc dsa office" and 0 against "temple bar").
            # This is the policy for venue-less events (virtual events map to
            # the organizer's physical location; Step 7 below does the same for
            # a string that normalizes to NOTHING). It was gated on roving
            # organizers only, so "Online (Zoom)" / "Virtual Event" / "Online
            # event" from an ordinary single-venue site fell to the Levenshtein
            # arm, failed it, and skipped Step 7 because "online zoom" is not
            # empty: 297 crawl_events in the 60 days to 2026-09-09 were left
            # unmapped (and therefore unexported) that way, across 5+ sites.
            # Capped at 4 tokens for non-roving sites: the placeholder test is
            # a prefix/keyword test, and "Virtual and Brooklyn Public Library,
            # Central" names a real venue the fuzzy tier resolves correctly.
            # Measured 2026-09-09 over the 487 single-venue placeholder
            # triples: 2,452 rows NULL -> home venue, 0 re-pins.
            consistent = True
        if (not consistent and not is_roving
                and not _is_brand_family_name(locations_map, normalized_loc)):
            consistent = _calculate_levenshtein_ratio(normalized_loc, v_name) >= 0.6
            # Third check on the loose arm: the name may be the PREFIX of
            # exactly one other venue we know ("Dai Bosatsu Zendo" vs "Dai
            # Bosatsu Zendo Kongo-ji"; "ShopRite Community Room" vs "ShopRite
            # Community Room (Bruckner Commons)"). Levenshtein 0.71 against the
            # home venue "New York Zendo" would hand the event to the wrong
            # zendo; the venue whose name the string literally begins is the
            # better answer. Only the unique-extender case redirects - two or
            # more extenders is a brand family and was vetoed above - and a
            # venue-less placeholder ("New York City") keeps falling back to
            # the organizer, which is the policy for venue-less events.
            # Measured 2026-09-09 over all 68,400 triples: 15 triples / 88 rows
            # change, 11 triples (77 rows) re-pinned to the extending venue,
            # 4 (10 rows) un-pinned; 0 rows newly NULL that were right before.
            if consistent and not _is_venueless_placeholder(normalized_loc):
                _extenders = (set(locations_map.get('brand_family', {}).get(normalized_loc, ()))
                              - {home_venue.get('id')})
                if len(_extenders) == 1:
                    _other = _location_record_by_id(locations_map, next(iter(_extenders)))
                    if _other is not None and (result := make_result(_other, 'name_extends_unique')):
                        return result
        if consistent and v_name and normalized_loc.startswith(v_name + ' '):
            # A qualified child can be written parent-first even when its
            # canonical name is child-first. Prefer a unique explicitly named
            # child; otherwise retain the home venue, never introduce a NULL.
            requested = set(re.findall(r'\w+', normalized_loc))
            parent_tokens = set(re.findall(r'\w+', v_name))
            children = {}
            for candidate in locations_map.get('names', {}).values():
                for child in candidate if isinstance(candidate, list) else [candidate]:
                    if child.get('id') == home_venue.get('id') or not _child_of_parent(child, v_name):
                        continue
                    child_tokens = set(re.findall(r'\w+', _normalize_location_name(child.get('name') or '')))
                    specific = child_tokens - parent_tokens - {'at', 'in', 'the', 'of'}
                    if specific and specific <= requested and not conflicts(child):
                        children[child['id']] = child
            if len(children) == 1 and (result := make_result(next(iter(children.values())), 'single_venue_child')):
                return result
        if consistent and (result := make_result(home_venue, 'single_venue_site')):
            return result
    return None


def _match_prefix(q):
    locations_map, normalized_loc = q.locations_map, q.normalized_loc
    raw_loc_lower, city_only = q.raw_loc_lower, q.city_only
    location_keys, short_index_keys = q.location_keys, q.short_index_keys
    conflicts, make_result = q.conflicts, q.make_result

    # Step 4: Prefix matching (e.g., "Devocíon" matches "Devocíon (Williamsburg)")
    # Only use location_keys here to avoid matching event names to unrelated locations
    # Require prefix to cover >= 70% of the key to avoid generic names matching
    # specific venues (e.g., "New York City" matching "New York City Center").
    # Scan alternate_names too: a curated alternate like "Agger Fish Building at BNY"
    # should still resolve when the extractor emits the bare "Agger Fish Building"
    # (73% coverage). Without this, such near-misses fall through to fuzzy matching,
    # whose 0.90 threshold rejects them — leaving location_id NULL and spawning a
    # duplicate event in the merger.
    for key in location_keys:
        # A bare generic word ("gallery", "studio") carries no venue-identifying
        # information — don't let it prefix-match a specific venue like
        # "Gallery MC" or "Studio 525". Such queries should fall through to
        # website-scoped resolution or stay unmatched.
        if (key in BARE_ONLY_GENERIC_WORDS
                or _is_bare_room_phrase(locations_map, key, raw_loc_lower)):
            continue
        if len(key) < 5:
            continue
        # Same reasoning as the Step 2 brand-family guard, applied one tier
        # lower. The coverage-ambiguity break below only sees the family members
        # that clear PREFIX_MATCH_COVERAGE, so a family whose members have
        # uneven name lengths ("bloomingdale" -> "Bloomingdale Park" at 0.71 but
        # "Bloomingdale School of Music" at 0.43) would otherwise be resolved by
        # whichever sibling happens to have the shortest name.
        #
        # Gated on the SAME weak-key test as Step 2, and measured: without it,
        # every key that merely prefixes two venue names is refused, which
        # un-pinned 51 Books Are Magic rows keyed on `short_name` "Montague",
        # plus BPL "Pacific", "Pratt Library" and "Queens College" — none of
        # them brand keys, all of them the only sensible answer.
        if (_is_brand_family_name(locations_map, key)
                or raw_loc_lower in locations_map.get('ambiguous_bare_names', ())):
            continue
        for tier_name in ('names', 'alternate_names'):
            # A branch-suffixed key ("devocion (williamsburg)") is a deliberate
            # disambiguation of a venue with several outposts, so a bare venue
            # name legitimately prefixes all of them. Keep first-wins there.
            paren_hit = None
            # Coverage-based hits, keyed by location_id so the same venue reached
            # via several keys counts once.
            coverage_hits = {}
            key_paren = key + '('
            key_space = key + ' '
            for loc_key, match in locations_map.get(tier_name, {}).items():
                # See `short_index_keys`: never reachable from the tier side.
                if loc_key in short_index_keys:
                    continue
                is_paren = loc_key.startswith(key_paren)
                is_coverage = (
                    loc_key.startswith(key_space)
                    and len(key) / len(loc_key) >= PREFIX_MATCH_COVERAGE
                )
                if not (is_paren or is_coverage):
                    continue
                # The key reaching this candidate is often a generic-STRIPPED
                # variant of the source name ("Brooklyn Public Library" ->
                # "brooklyn public"), which then re-completes with a DIFFERENT
                # venue-type word ("brooklyn public house", a bar, at 15/21 =
                # 0.71 coverage). Swapping one venue type for another names a
                # different kind of place, so the source name itself vetoes the
                # candidate — see _generic_type_swap.
                if is_coverage and _venue_type_swap_names(normalized_loc, loc_key):
                    continue
                for cand in (match if isinstance(match, list) else [match]):
                    if city_only and not _is_city_placemarker(cand, normalized_loc):
                        continue
                    if conflicts(cand):
                        continue
                    if is_paren:
                        if paren_hit is None:
                            paren_hit = cand
                    else:
                        coverage_hits.setdefault(cand.get('id'), cand)

            if paren_hit is not None and (result := make_result(paren_hit, 'prefix_branch')):
                return result
            if (len(coverage_hits) == 1
                    and (result := make_result(next(iter(coverage_hits.values())), 'prefix'))):
                return result
            if len(coverage_hits) > 1:
                # Ambiguous: this key prefixes 2+ distinct venues at >= coverage
                # (e.g. "first reformed church" covers exactly 0.700 of "first
                # reformed church of nyack" AND of a Brooklyn/Hastings twin).
                # Taking the first is a coin flip that silently mis-pins events
                # to another county, so reject the whole key and let the caller
                # fall through to website-scoped/fuzzy resolution or NULL.
                break
    return None


def _match_fuzzy(q):
    locations_map, normalized_loc = q.locations_map, q.normalized_loc
    normalized_subloc, normalized_name = q.normalized_subloc, q.normalized_name
    full_loc, raw_loc_lower = q.full_loc, q.raw_loc_lower
    raw_geo_fields, city_only = q.raw_geo_fields, q.city_only
    area_classes, location_keys = q.area_classes, q.location_keys
    short_index_keys, all_tiers = q.short_index_keys, q.all_tiers
    conflicts, make_result = q.conflicts, q.make_result

    # Step 5: Fuzzy matching across all tiers
    best_result, best_score, best_priority = None, -1, 999

    # Token sets for the variants we're willing to fuzzy-compare against.
    # Lets a single-character typo like "La Petit Versailles" vs "Le Petit
    # Versailles" trigger fuzzy matching even though substring containment
    # fails. Tokens shorter than 4 chars are excluded so generic words don't
    # cause spurious matches.
    variant_tokens = []
    for variant in location_keys:
        all_toks = variant.split()
        toks = {t for t in all_toks if len(t) >= 4}
        if len(toks) >= 2:
            variant_tokens.append((variant, toks, set(all_toks)))

    # A bare generic word shouldn't fuzzy-match a specific venue whose name
    # merely contains it (e.g. "gallery" in "gallery mc"). These depend only on
    # the normalized loc/subloc + module constant, so compute once.
    loc_is_generic = normalized_loc in GENERIC_LOCATION_WORDS
    subloc_is_generic = normalized_subloc in GENERIC_LOCATION_WORDS

    # Loop invariants for the per-key checks below.
    name_is_long = len(normalized_name) > 3
    loc_is_long = len(normalized_loc) > 3
    subloc_is_long = len(normalized_subloc) > 3

    # A short_name two or more rows claim belongs to whichever claimant the
    # source's own area/region text leaves standing, or to none of them (BL31).
    # The tier is a dict, so it answered with the row written last: bare
    # "Washington Park" (short_name of SAPO block 11433 in Fort Greene AND of
    # Union City's park 7211) went to the block at 0.99 from every website,
    # after Step 2 had declined it as a brand-family key. "Pratt Manhattan"
    # still reaches the Manhattan campus, since the Brooklyn one conflicts.
    # Narrower than a brand-family refusal here, which was measured on
    # 2026-08-17 and un-pinned 2,971 rows: normalization is lossy on both
    # sides, so "Green Room NYC" already looks like the bare brand.
    shared_short_names = locations_map.get('shared_short_names', {})

    def _sole_claimant(key):
        alive = [c for c in shared_short_names[key]
                 if not _area_qualifier_conflict(raw_geo_fields, c, area_classes)
                 and not conflicts(c)]
        return alive[0] if len(alive) == 1 else None

    # When the source location is literally such a key (no qualifier, no
    # sublocation), it is ambiguous, not misspelled: no global near-spelling
    # may answer it either ("Washington Park" -> short_name "Washington Sq
    # Park" at 0.91). The website's own scoped aliases and an exact event-name
    # key still can. Raw, not normalized: "Tipsy Scoop Manhattan" collapses to
    # the shared "tipsy scoop" but names its branch.
    ambiguous_identity = (not normalized_subloc
                          and raw_loc_lower in shared_short_names
                          and _sole_claimant(raw_loc_lower) is None)

    if len(full_loc) > 3 or name_is_long:
        for priority, tier in all_tiers:
            for key in tier:
                if not key.strip():
                    continue
                # See `short_index_keys`: never reachable from the tier side.
                if key in short_index_keys:
                    continue
                # A curated bare ROOM phrase names a room, not a venue. Unlike
                # the brand-family refusal (deliberately confined to the exact
                # tier — see the NOTE below), this list is small and hand-picked
                # precisely so it CAN be applied here: nothing has ever legitimately
                # named loc 2488 by its bare "dance room" key, so the fuzzy tier
                # answering it is pure loss.
                if _is_bare_room_phrase(locations_map, key, raw_loc_lower):
                    continue
                entry = _first_match(tier[key])
                # A short_name two or more rows claim: the dict kept whichever
                # row was written last, so pick among the claimants instead.
                if priority == 2 and key in shared_short_names:
                    entry = _sole_claimant(key)
                    if entry is None:
                        continue
                elif ambiguous_identity and priority >= 0 and key != normalized_name:
                    continue

                if (city_only and key != normalized_name
                        and not _is_city_placemarker(entry, normalized_loc)):
                    continue

                is_match = (
                    key == normalized_loc or
                    (name_is_long and key == normalized_name) or
                    (len(key) > 3 and key in full_loc) or
                    (loc_is_long and not loc_is_generic
                     and _contains_at_word_end(key, normalized_loc))
                )
                # A key reached ONLY because it contains the sublocation is
                # scored on the whole "location sublocation" string, so a
                # shared room phrase carries a different venue past the
                # threshold: "Midland Park Library" + "Children's Room" scored
                # 0.928 against "Seward Park Library, Children's Room" (a NJ
                # library pinned to Manhattan), "Umpire Rock" + "Central Park"
                # 0.917 against "Summit Rock, Central Park". Same distinctive-
                # leftover veto as the token tripwire below: when the source
                # and the key each keep an identifying word the other lacks
                # and they don't reconcile, the room phrase is all they share.
                if (not is_match and subloc_is_long and not subloc_is_generic
                        and _contains_at_word_end(key, normalized_subloc)):
                    key_all = _key_token_sets(key)[0]
                    src_all = set(full_loc.split())
                    sig_s = _significant_leftovers(src_all - key_all)
                    sig_k = _significant_leftovers(key_all - src_all)
                    is_match = not (sig_s and sig_k and not (
                        all(_leftover_reconciles(a, sig_k) for a in sig_s)
                        and all(_leftover_reconciles(b, sig_s) for b in sig_k)))

                # Token-overlap tripwire: if a variant shares ≥2 long tokens
                # with this key, fuzzy-compare against all matching variants.
                # This catches single-char typos that defeat substring checks.
                matched_variants = []
                if not is_match and variant_tokens:
                    key_all, key_toks = _key_token_sets(key)
                    for variant, toks, variant_all in variant_tokens:
                        if len(toks & key_toks) < 2:
                            continue
                        # The ≥2 shared long tokens are frequently a generic
                        # venue phrase ("training center", "community center",
                        # "arts center", "X at Hudson River Park"). On its own
                        # that phrase can pin two unrelated facilities to each
                        # other when the only thing distinguishing them is a
                        # short identifier the long-token filter never sees —
                        # e.g. "BCC training center" vs "DEP training center"
                        # (bcc/dep are 3 chars), "100/55 Washington Street",
                        # "Pier 25/66 at Hudson River Park". Honor the tripwire's
                        # actual purpose (recovering typos / abbreviations like
                        # "La/Le Petit Versailles", "Saint/St Nicholas Park"): if
                        # BOTH names carry a *distinctive* leftover token and
                        # they don't reconcile (typo, abbreviation, or hyphen-
                        # join), they're different venues — reject.
                        shared_all = variant_all & key_all
                        sig_v = (_significant_leftovers(variant_all - shared_all)
                                 | _leading_place_word(variant, shared_all))
                        sig_k = (_significant_leftovers(key_all - shared_all)
                                 | _leading_place_word(key, shared_all))
                        if sig_v and sig_k and not (
                            all(_leftover_reconciles(a, sig_k) for a in sig_v)
                            and all(_leftover_reconciles(b, sig_v) for b in sig_k)
                        ):
                            continue
                        matched_variants.append(variant)
                    if matched_variants:
                        is_match = True

                if is_match:
                    # Only reviewed bare names are blocked here. Inferring this
                    # from prefix families also rejects valid shorthand (clubs,
                    # campuses, neighborhoods). Check RAW spelling: a qualified
                    # name must survive lossy normalization. The owning site's
                    # curated aliases remain available, as do address tiers.
                    if priority >= 0 and raw_loc_lower in locations_map.get('ambiguous_bare_names', ()):
                        continue
                    # Reject an area-conflicting candidate HERE rather than
                    # only at the end, so the runner-up still gets to win. The
                    # final check alone returned None whenever the top scorer
                    # conflicted — e.g. "Downtown Brooklyn" scores the Lower
                    # Manhattan alias highest, and Downtown Brooklyn itself,
                    # sitting just below it, never got its turn. The
                    # region-conflict half stays where it was: falling through
                    # to a second-best candidate across a state line is exactly
                    # the guess that guard exists to refuse.
                    if _area_qualifier_conflict(raw_geo_fields, entry, area_classes):
                        continue
                    if name_is_long and key == normalized_name:
                        score = 1.0
                    elif (len(key) > 3
                            and (full_loc.startswith(key) or full_loc.endswith(key))
                            and len(key) / len(full_loc) >= PREFIX_MATCH_COVERAGE
                            and not _numeric_identity_conflict(full_loc, key)):
                        score = 0.9 + (len(key) / len(full_loc)) * 0.09
                    else:
                        # A source string that differs from the key ONLY by a
                        # venue-TYPE word ("… Library" vs "… House", "madison
                        # square park" vs "madison square garden") names a
                        # different kind of place, so it scores 0 no matter how
                        # close the Levenshtein ratio is (see _generic_type_swap).
                        #
                        # Applied to the SOURCE strings only, never to the
                        # tripwire's variant list. A/B over all 60,644
                        # crawl_event (location_name, sublocation, website_id)
                        # triples, 2026-08-11:
                        #
                        #   source strings only : 1 newly-NULL, a real mis-pin
                        #                         ("The Cornerstone Center",
                        #                         Harlem -> "Cornerstone Bar",
                        #                         Mineola)
                        #   + variants          : 13 newly-NULL, of which 8 were
                        #                         resolving CORRECTLY
                        #
                        # The 8 are venue types that genuinely nest or coincide —
                        # "Betsy Head Pool"/"Saxon Woods Pool" inside their
                        # PARKS, "Brooklyn Borough Plaza" at Borough HALL,
                        # "Crotona Park Tennis House" vs "Crotona Tennis House",
                        # "Clifton Place Memorial Park and Garden" vs the same
                        # venue's "… Garden & Park" — plus stripped variants
                        # manufacturing swaps the real names don't have. Winning
                        # 5 more mis-pins is not worth un-pinning 8 real venues.
                        score = max(
                            _fuzzy_ratio(normalized_loc, key),
                            _fuzzy_ratio(full_loc, key),
                            _fuzzy_ratio(normalized_name, key) if name_is_long else 0,
                            # The venue-type-swap veto deliberately does not
                            # reach the variants (measured: 8 real venues
                            # un-pinned). The numeric one does — a variant is
                            # still a name, and "pier 6" is not "pier 66"
                            # however the tripwire reached it.
                            *(_calculate_levenshtein_ratio(v, key)
                              for v in matched_variants
                              if not _numeric_identity_conflict(v, key))
                        )

                    if score >= FUZZY_MATCH_THRESHOLD and (score > best_score or (score == best_score and priority < best_priority)):
                        best_score, best_priority = score, priority
                        best_result = entry

    if best_result and (result := make_result(best_result, 'fuzzy')):
        return result
    return None


def _match_sublocation_address(q):
    sublocation_name_raw, locations_map = q.sublocation_name_raw, q.locations_map
    website_id, normalized_subloc = q.website_id, q.normalized_subloc
    venue_text, make_result = q.venue_text, q.make_result

    # Step 5b: Sublocation address matching
    # When name-based matching (steps 1-5) fails, try the sublocation as a street address.
    # This handles cases like location="POWRPLNT", sublocation="100 Hinsdale St, NY"
    # where the sublocation contains the actual venue address.
    # Placed after fuzzy matching to avoid overriding correct name-based matches
    # (e.g., "MoCADA Culture Lab" should fuzzy-match MoCADA, not match a different
    # venue at the same address like 651 ARTS).
    if normalized_subloc and len(normalized_subloc) > 3:
        street_addr = _extract_street_address(normalized_subloc)
        match = _address_tier_match(locations_map, street_addr, venue_text, website_id)
        if (match is not None and match is not _AMBIGUOUS_ADDRESS
                and (result := make_result(match, 'sublocation_address'))):
            return result
        # The strict parser keeps word ordinals and unit suffixes, so "412
        # Eighth Ave, 4th flr" never met our "412 8th Ave 4th Floor" row and
        # the event fell to the website-default pin (Ballroom Hub/Dance
        # Manhattan, backlog 2026-09-07: every hand re-pin on that URL was
        # undone by the next crawl). Retry on the loose key; a building with
        # two venues is AMBIGUOUS here too and declines.
        loose_addr = _extract_street_address_loose(sublocation_name_raw or normalized_subloc)
        loose_match = (locations_map.get('addresses_loose', {}).get(loose_addr)
                       if loose_addr else None)
        if (loose_match is not None and loose_match is not _AMBIGUOUS_ADDRESS
                and (result := make_result(loose_match, 'sublocation_address_loose'))):
            return result
    return None


def _match_cross_site_alias(q):
    location_name_raw, sublocation_name_raw = q.location_name_raw, q.sublocation_name_raw
    locations_map, website_id = q.locations_map, q.website_id
    primary_search_keys, make_result = q.primary_search_keys, q.make_result

    # Step 5c: Cross-website exact match on a curated website-scoped alternate name.
    #
    # A website-scoped alt exists to DISAMBIGUATE a string for one website, so it
    # is deliberately invisible to the others (Step 1). But when the whole cascade
    # above has failed, the alternative isn't "a safer match" — it's NULL, which
    # leaves the event unmapped and spawns a duplicate in the merger. A curated
    # alt is hand-entered venue knowledge, and an EXACT full-string hit on one is
    # far better evidence than nothing at all.
    #
    # Kept safe by three constraints:
    #   - runs last (after every global tier, prefix and fuzzy), so it can never
    #     override or weaken an existing match or guard;
    #   - exact match only, on primary_search_keys — no prefix, no fuzzy;
    #   - if the same key is scoped to DIFFERENT locations across websites, that
    #     string is genuinely ambiguous and we decline rather than coin-flip;
    #   - the alt must be CORROBORATED by the venue it points at — it has to
    #     share a distinctive token with the location's own name. Plenty of
    #     scoped alts are pure in-site shorthand that means nothing anywhere
    #     else ("Online Event" → NYU, "The Dance Floor" → Lincoln Center, "The
    #     Rooftop" → Elsewhere, "TODAY Plaza" → Rockefeller Center). Scoping is
    #     precisely what keeps those contained, so they must stay contained.
    #
    # Regression: "Prospect Park Picnic House" (an exact alt of location 6434,
    # scoped to website 2704) resolved to nothing when the same string arrived
    # from website 464.
    scoped_all = locations_map.get('website_scoped', {})
    if scoped_all:
        for key in primary_search_keys:
            hits = []
            for scoped_website_id, tier in scoped_all.items():
                if scoped_website_id == website_id:
                    continue  # already tried in Step 1
                cand = tier.get(key)
                if cand is not None:
                    hits.append(_first_match(cand))
            if not hits:
                continue
            # Do not simply filter out a blocked alias: its presence is evidence
            # that this shorthand is source-dependent, even if another source
            # happens to have a portable alias with the same spelling.
            if any((scoped_id, key) in locations_map.get('nonportable_scoped_keys', ())
                   for scoped_id in scoped_all if scoped_id != website_id):
                continue
            ids = {h.get('id') for h in hits}
            if len(ids) > 1:
                continue  # ambiguous across websites — decline
            if ids & locations_map.get('closed_ids', set()):
                continue  # a closed venue's alias stays with its own source
            if not _shares_distinctive_token(
                    key, _normalize_location_name(hits[0].get('name') or '')):
                continue  # in-site shorthand, not portable venue knowledge
            # A scoped alias is one website's knowledge that ITS "McDonald's"
            # is the Penn Station branch. That is not portable when the key
            # names a brand FAMILY of 2+ venues: every other website's bare
            # "McDonald's" is some other branch (BPL's bookmobile stops at
            # several). Steps 2/3.5/4/5 already refuse family keys; this tier
            # was the one path that did not, and it pinned 17 BPL rows to Penn
            # Station and ~290 "Broadway" rows to Broadway Library (family of
            # 14). Measured 2026-09-09 over all 68,400 triples: 65 triples /
            # 421 rows go cross_site_alt -> NULL, all of them such family keys.
            _fam = locations_map.get('brand_family', {}).get(key, ())
            if len(_fam) >= 2 and hits[0].get('id') in _fam:
                continue  # key names a FAMILY of venues, not this member
            # A website's "Community Center" is ITS community center (Battery
            # Park City w16 -> loc 12046); 77 other venue names contain both
            # words, so another site's bare "Community Center" is a descriptor.
            # BPL's "Community Center, 127 Pennsylvania Avenue" landed on
            # Stuyvesant HS this way (EYALP 319285, 2026-11-11). Measured
            # 2026-11-16 over 30 days of sources: the other 35 cross_site_alt
            # keys sit in <= 5 other names.
            if _key_name_spread(key, locations_map, hits[0].get('id')) \
                    >= CROSS_SITE_ALT_MAX_NAME_SPREAD:
                continue
            # The source printed a street address the alias's venue is not at.
            if _raw_address_conflicts((location_name_raw, sublocation_name_raw), hits[0]):
                continue
            if (result := make_result(hits[0], 'cross_site_alt')):
                return result
    return None


def _match_parenthetical_parent(q):
    location_name_raw, sublocation_name_raw = q.location_name_raw, q.sublocation_name_raw
    locations_map, make_result = q.locations_map, q.make_result

    # Step 5d: Parenthetical parent venue — "<feature> (in <Parent Venue>)".
    #
    # NYC Parks names a sub-feature first ("Main Pool", "Play Area", "Dance
    # Room", "Pier 2") and puts the venue we actually have a row for inside an
    # "(in …)" parenthetical. The full string defeats every tier above: the
    # leading feature drags prefix coverage below PREFIX_MATCH_COVERAGE
    # ("brooklyn bridge park" covers 0.69 of "pier 2 in brooklyn bridge park")
    # and the Levenshtein ratio below FUZZY_MATCH_THRESHOLD, so ~57 Parks
    # sub-features re-orphan to NULL on every crawl and get re-mapped by hand.
    #
    # Deliberately LAST-RESORT and deliberately narrow, because the parenthetical
    # names a *container*, not the venue itself — mapping to it is a coarsening,
    # correct only when we have nothing better:
    #   - runs after every global tier, so an exact/prefix/fuzzy hit on the real
    #     sub-feature (many playgrounds have their own location row) always wins;
    #   - EXACT normalized match only, no prefix and no fuzzy, so it cannot fuse
    #     two distinct venues whose names merely resemble each other;
    #   - declines when the parent name is ambiguous (2+ locations share it) or
    #     generic ("in the park"), rather than coin-flipping;
    #   - honors the region-conflict guard like every other tier.
    parenthetical_parent = (
        _extract_parenthetical_parent(location_name_raw)
        or _extract_parenthetical_parent(sublocation_name_raw)
    )
    if (parenthetical_parent and len(parenthetical_parent) >= 5
            and parenthetical_parent not in GENERIC_LOCATION_WORDS):
        for tier_name in ('names', 'alternate_names', 'short_names'):
            match = locations_map.get(tier_name, {}).get(parenthetical_parent)
            if match is None:
                continue
            if isinstance(match, list):
                # Same name at 2+ distinct locations — genuinely ambiguous.
                if len({m.get('id') for m in match}) > 1:
                    continue
            if (result := make_result(_first_match(match), 'parenthetical_parent')):
                return result
    return None


def _match_container_of_venue(q):
    locations_map, website_id = q.locations_map, q.website_id
    venue_at, make_result = q.venue_at, q.make_result

    # Step 5e: "<something> at <container>" — only the CONTAINER half resolves.
    # The sibling of Step 3.6 and of Step 5d's "(in <Parent>)": "Purslane Cafe
    # at Prospect Park Boathouse", "Concert Hall at Drew University", "LIRR at
    # Penn Station". Mapping to the container is a coarsening, so like 5d it is
    # last-resort (every real tier had its turn), exact + unambiguous only, and
    # declines generic containers.
    if venue_at:
        container_key = _normalize_location_name(venue_at[1])
        if (container_key and len(container_key) >= 5
                and container_key not in GENERIC_LOCATION_WORDS):
            container = _exact_unambiguous(
                locations_map, container_key, website_id,
                ('website_scoped', 'names', 'alternate_names', 'short_names'))
            if container and (result := make_result(container, 'container_of_venue')):
                return result
    return None


def _match_roving_area(q):
    location_name_raw, locations_map = q.location_name_raw, q.locations_map
    website_id, normalized_loc = q.website_id, q.normalized_loc
    raw_loc_lower, make_result = q.raw_loc_lower, q.make_result

    # Step 5f (BL56): a bare AREA ("Brooklyn", "Queens, NY") under a roving
    # organizer is its area's placemarker, not the organizer's office. The
    # name normalizes to nothing, so Step 7 below would otherwise read it as
    # venue-less: on 2026-10-18 the extraction shortened RA's "TBA - Brooklyn"
    # to "Brooklyn" and three RA parties landed on ARTSPACE, w388's one linked
    # row. City-level names ("NYC", "New York") stay venue-less placeholders
    # (see `_city_level_names`), and so do Online/Virtual.
    if (website_id and not normalized_loc and raw_loc_lower
            and website_id in locations_map.get('roving_websites', ())):
        area = _area_key(location_name_raw)
        if area and area not in _city_level_names():
            pin = _area_pin(locations_map, location_name_raw)
            return (pin and make_result(pin, 'roving_area')) or _UNMAPPED
    return None


def _match_source_site(q):
    source_site_name, locations_map = q.source_site_name, q.locations_map
    normalized_loc, all_tiers = q.normalized_loc, q.all_tiers
    make_result = q.make_result

    # Step 6: Source site fallback (match website name to location)
    # Only fires when no real venue name was extracted — otherwise an event
    # held at a partner venue (e.g., SVA exhibition at Pfizer Building) would
    # silently get pinned to the website's home location.
    #
    # This tier guesses a venue from the ORGANIZER's name, with nothing from the
    # event to corroborate it, so it must be an identity match — not a fuzzy one.
    # A Levenshtein threshold here is actively harmful: an organizer name is a
    # brand string, and brands differ from unrelated venues by one or two
    # characters all the time. Measured over the live locations table, a 0.90
    # ratio mapped "The Moth" -> "The MOUTH" (a Brooklyn bar), "NJ Botanical
    # Garden" -> "NY Botanical Garden", "Brooklyn Pride" -> "Brooklyn Bridge",
    # "Mint Theater Company" -> "Mayi Theater Company" and "Ulster County
    # Historical Society" -> "Suffolk County Historical Society" — 14 of the 29
    # sites that relied on the fuzzy path were pinned to the wrong venue.
    #
    # So compare on _squash_identity: the names must be the same string once
    # spacing/punctuation (and a plural 's') are discarded. That still absorbs
    # every benign way a website name drifts from its venue name — "OpenPlans" /
    # "Open Plans", "@dearfriendbooks" / "Dear Friend Books", "ITP|IMA" /
    # "ITP IMA", "Rullo's" / "Rullo’s", "Gallery 54" / "Gallery54" — while a
    # genuinely different word can no longer sneak through. Real spelling
    # variants that survive squashing (e.g. "Ave" vs "Avenue") belong in
    # location_alternate_names, which is checked earlier and is explicit.
    #
    # The squash compares NORMALIZED names, and normalization strips an area
    # qualifier, so a BRANCH name collapses onto the bare brand: Commonpoint
    # w3027's global alias "Commonpoint Bronx" squashes to the site name
    # "Commonpoint", and every venue-less Commonpoint row (Queens camps,
    # trips) landed on l2897 Commonpoint Bronx Center (BL12 delivery
    # follow-up, 2026-10-23). The area must travel with the key, as in
    # `_home_name_parts`: a key naming an area the site name does not is a
    # branch, and the already-collapsed key ("commonpoint") is declined by the
    # brand-family guard. A site that names the same area ("Kadampa
    # Meditation Center NYC") still matches its own venue. Declining leaves
    # the row to Step 7/7b, which pick the organizer's own venue only on name
    # evidence, else unmapped. Replay over 1,035 venue-less 120-day triples:
    # only the w3027 row changed venue (l2897 -> unmapped); w685 now reaches
    # the same l2180 through Step 7.
    if not normalized_loc:
        site_norm, site_area = _normalize_location_name_parts(source_site_name or '')
        site_key = _squash_identity(site_norm)
        site_class = _area_qualifier_class(site_area)
        if site_key:
            shared_shorts = locations_map.get('shared_short_names', {})
            for priority, tier in all_tiers:
                for key in tier:
                    match = tier[key]
                    if isinstance(match, list):
                        continue
                    norm_key, key_area = _normalize_location_name_parts(key)
                    if _squash_identity(norm_key) != site_key:
                        continue
                    key_class = _area_qualifier_class(key_area)
                    if key_class and key_class != site_class:
                        continue  # "Commonpoint Bronx" is a branch of "Commonpoint"
                    if (not key_class and _is_brand_family_key(
                            locations_map, norm_key, match.get('id'))):
                        continue  # the collapsed "commonpoint" key itself
                    if tier is locations_map.get('short_names') and key in shared_shorts:
                        # Claimed by 2+ venues; the dict holds the last write.
                        # w685's "St. Joseph's University" short_name is on both
                        # campuses, so it must not out-rank Step 7's one link.
                        continue
                    if (result := make_result(match, 'source_site')):
                        return result
    return None


def _match_website_linked(q):
    locations_map, website_id = q.locations_map, q.website_id
    normalized_loc, make_result = q.normalized_loc, q.make_result

    # Step 7: Website-linked location fallback
    # When the location name is virtual/generic (normalized to empty) and the website
    # has exactly one linked location, use it. Handles "Online" events from
    # single-venue websites (e.g., MoMath "Online" → MoMath).
    # Only applies when there's no real venue name to match against.
    if website_id and not normalized_loc:
        linked = locations_map.get('website_linked', {}).get(website_id, [])
        if len(linked) == 1 and (result := make_result(linked[0], 'website_linked')):
            return result
    return None


def _match_website_linked_home(q):
    locations_map, website_id = q.locations_map, q.website_id
    normalized_loc, make_result = q.normalized_loc, q.make_result

    # Step 7b: the same policy for a MULTI-venue organizer. Step 7 gives up when a
    # website links more than one location, so an organizer's Zoom/"Not specified"
    # rows got location_id NULL - and because `export_events` INNER JOINs
    # locations, an unmapped event is not "a pin we are missing", it silently
    # never reaches fomo.nyc. Measured 2026-09-09: 1,913 crawl_event rows in 120
    # days across 48 multi-venue websites, e.g. every "Not specified" row from
    # Big Reuse and Brooklyn CB6, and "Virtual Parlor Chat" (w748 Harlem One Stop,
    # five linked venues, whose own venue loc 2369 is one of the five).
    #
    # The answer is the organizer's OWN venue, never just "one of the venues it
    # lists": `_website_home_venue` requires name evidence for all but the
    # single-`is_primary` case and refuses when two venues match. That is what
    # keeps aggregators out - w1 nyc.gov (31 linked), w2 NYC Parks (109), NYPL
    # (70), GrowNYC (43) all resolve to None, where a generic borough pin or
    # unmapped is the correct outcome.
    #
    # The placeholder test (not just "normalizes to nothing") mirrors Step 3.5's
    # widened single-venue rule, with the same 4-token cap: "Virtual Event" and
    # "Online (Zoom)" are venue-less, while a longer compound string names a real
    # venue the fuzzy tier should keep trying to resolve.
    #
    # A/B 2026-09-09 over all 1,503 reachable 120-day groups (5,197 rows):
    # 893 rows / 268 groups / 23 websites NULL -> home venue, 0 re-pins,
    # 0 rows newly NULL. `.scratch/backlog0909/step7_multi_report.md`.
    if website_id and _is_venueless_placeholder(normalized_loc) and (
            not normalized_loc or len(normalized_loc.split()) <= 4):
        linked = locations_map.get('website_linked', {}).get(website_id, [])
        home = _website_home_venue(
            linked, locations_map.get('website_names', {}).get(website_id))
        if home is not None and (result := make_result(home, 'website_linked_home')):
            return result
    return None


# The cascade, in priority order. Each step takes the query and returns a result,
# `_UNMAPPED`, or None to let the next one try.
_LOCATION_STEPS = (
    _match_tba,
    _match_branch_address,
    _match_website_alias,
    _match_website_alias_feature,
    _match_website_alias_sublocation,
    _match_exact,
    _match_address,
    _match_venue_at_container,
    _match_single_venue_site,  # before prefix/fuzzy: beats arbitrary same-brand matches
    _match_prefix,
    _match_fuzzy,
    _match_sublocation_address,
    _match_cross_site_alias,
    _match_parenthetical_parent,
    _match_container_of_venue,
    _match_roving_area,
    _match_source_site,
    _match_website_linked,
    _match_website_linked_home,
)


def get_location_id(location_name_raw, sublocation_name_raw, source_site_name, event_name_raw, locations_map, website_id=None, _retry_without_address=False):
    """Finds the best matching location ID for an event.

    Matching cascade (checked in priority order, first match wins):
      1. Website-scoped alternate names (highest priority — exact match for this website)
      2. Exact name match (against names, alternate_names, short_names)
      3. Address match (normalized street address comparison)
      3.5. Single-venue website authority (a single-venue website's own venue wins
           over arbitrary same-brand prefix/fuzzy matches when the name is generic)
      3.6. "<venue> at <container>": the venue half exactly names a location that
           sits inside the container ("Pier 97 at Hudson River Park" → Pier 97)
      4. Prefix match (location name starts with known name, ≥PREFIX_MATCH_COVERAGE to avoid generics)
      5. Fuzzy match (Levenshtein ratio ≥ FUZZY_MATCH_THRESHOLD)
      5c. Cross-website exact match on a curated website-scoped alternate name
          (last resort, unambiguous only — beats leaving the event unmapped)
      5d. Parenthetical parent venue ("Main Pool (in Crotona Park)" → Crotona
          Park) — last resort, exact + unambiguous only
      5e. "<something> at <container>" where only the container resolves
          ("Purslane Cafe at Prospect Park Boathouse" → the Boathouse) — same rules as 5d
      6. Source site fallback (website name matches a location name)
      7. Website-linked location fallback (single-venue website, empty/virtual location_name)

    Each tier tries location_name, sublocation, and event_name variants.
    Within a tier, results are scored and the best match is selected.

    Args:
        location_name_raw: The location name from the event
        sublocation_name_raw: The sublocation name from the event
        source_site_name: The source website name
        event_name_raw: The event name
        locations_map: The locations map from build_locations_map()
        website_id: Optional website ID for website-scoped alternate name matching

    Returns:
        Dict with id, emoji keys, or None if no match found.
    """
    query = _location_query(location_name_raw, sublocation_name_raw, source_site_name,
                            event_name_raw, locations_map, website_id)
    for step in _LOCATION_STEPS:
        result = step(query)
        if result is not None:
            return None if result is _UNMAPPED else result

    # Step 8: retry with a trailing postal address stripped off the venue name.
    # Sources that render "<Venue>, <full street address ... ZIP>" — posh.vip's
    # "Pier 78 at Hudson River Park — 455 12th Ave, New York, NY 10018, USA",
    # Painting Lounge's "Midtown: 40 W 38th St, 2nd Fl, New York NY 10018" —
    # never match, because the address tail swamps every name comparison.
    #
    # This is deliberately a LAST RESORT rather than a normalization step. A/B
    # over all 30,119 distinct crawl_event location_names (2026-08-05): applying
    # the strip up front gives 49 wins but **16 regressions** and 3 wrong
    # re-pins, because when the venue name is not itself a known location the
    # ADDRESS is the only thing that resolves it (e.g. "Low Plaza, 535 W. 116
    # St." → loc 467, "Jerome Greene Hall, 435 W. 116 St." → 7537, both via the
    # address tier). Running it only after everything else has failed keeps all
    # 49 wins with zero regressions and zero re-pins.
    if not _retry_without_address and location_name_raw:
        stripped = _strip_trailing_postal_address(location_name_raw)
        if stripped and stripped != location_name_raw:
            return get_location_id(stripped, sublocation_name_raw, source_site_name,
                                   event_name_raw, locations_map, website_id=website_id,
                                   _retry_without_address=True)

    return None


# =============================================================================
# URL Extraction
# =============================================================================

def extract_url_from_content(content):
    """Extract URL from first line of content if present."""
    if content and content.startswith('http'):
        first_newline = content.find('\n')
        if first_newline != -1:
            return content[:first_newline].strip(), content[first_newline + 1:]
    return None, content


# =============================================================================
# Parsing Functions
# =============================================================================

# Pre-recorded video listings (2026-12-12, BL126 e). Libraries publish a
# YouTube release or an on-demand recording as a dated, all-day calendar card
# ("YouTube - Building an Empire with Ron Brown - John D. Rockefeller",
# "Interview Like a Rockstar (YouTube)", "Reading with Bernadette - Best
# Holiday Reads 2026 - (YouTube)"). Nothing happens at a time or a place, and
# every one reached the merge and was suppressed as UNKNOWN at classification
# (Sachem 354943, 268297, 268409, …).
#
# The platform word must be the title's own label: a prefix followed by a
# delimiter, a bracketed tag, or a delimited suffix. A title that merely
# mentions it ("YouTube Class (Spanish/English)", "Let's Make: A YouTube
# Thumbnail in Canva", "YouTube in the round", "Andrea McArdle's Broadway On
# Demand") is a class or a show and survives. "Live" / livestream / premiere /
# watch party / screening / in-person in the title veto. The row must also have
# NO clock time: "On Demand | Unsupervised and Unruly" at 4pm is a scheduled
# 24-hour stream and stays.
#
# Measured 2026-12-12 over all events (70 names with youtube / pre-recorded /
# on-demand): 9 matches, all Sachem pre-recorded videos, all untimed; 0 active
# (the 9 are archived or suppressed). crawl_events: the same 9 titles plus
# "YouTube - Reading with Bernadette - Best Books We're Looking Forward To 2027
# Part 1". Timed or merely mentioning rows: 0 matched.
_PRERECORDED_LABEL = (
    r'(?:youtube(?:\s+video)?'
    r'|pre-?recorded(?:\s+(?:video|program|lecture|talk|session|class))?'
    r'|on[\s-]?demand(?:\s+(?:video|program|lecture|talk|session|class))?'
    r'|video\s+on[\s-]?demand)')
_PRERECORDED_VIDEO_NAME_RE = re.compile(
    r'^\s*(?:[(\[]\s*' + _PRERECORDED_LABEL + r'\s*[)\]]|' + _PRERECORDED_LABEL + r'\s*[:|\-–—])\s*\S'
    r'|(?:[(\[]\s*' + _PRERECORDED_LABEL + r'\s*[)\]]|[|\-–—:]\s*' + _PRERECORDED_LABEL + r')\W*$',
    re.IGNORECASE)
_PRERECORDED_LIVE_VETO_RE = re.compile(
    r'\blive\b|\blive[\s-]?stream|\bpremiere|\bwatch[\s-]+party|\bscreening|\bin[\s-]person\b',
    re.IGNORECASE)


def is_prerecorded_video_listing(name, start_time=None):
    """True for an untimed "YouTube - …" / "… (pre-recorded)" video release row."""
    if not name or (start_time or '').strip():
        return False
    if not _PRERECORDED_VIDEO_NAME_RE.search(name):
        return False
    return not _PRERECORDED_LIVE_VETO_RE.search(name)


# Daily operating-hours rows (2026-12-12, BL126 e). A park calendar lists its
# attractions every day with their opening window: Bryant Park's "Ice Skating"
# (8am-11:59pm) and "Le Carrousel" (9am-10pm), one row per day for seven weeks,
# no description. They never say "hours", so the open-hours rules above cannot
# see them, and they merged into real events (229236 Meetup skate, 141477 Le
# Carrousel Extravaganza). The shape is only visible across the rows of one
# capture, so this is a group test, not a `_JUNK_RULES` row:
#   - a bare name: at most three words, no digits or delimiters, no program
#     word (`_OPEN_HOURS_VETO_RE`) and no market/fair/shop word;
#   - every row of that name in the capture has a blank or title-echo body;
#   - every row is a single-day window of at least 6 hours;
#   - at least 14 distinct dates and no day missing between the first and last.
# Measured 2026-12-12 over 400 days of crawl_events: only the two Bryant Park
# attractions match (21-49 days per capture, 10 captures). At 7 days two
# NYCxDESIGN festival showrooms ("Florim", "Frette", 7 days each) also matched,
# hence 14. Without the name gate the date test also caught exhibitions, a
# scavenger hunt and a 4-word "Toddler Time April Weekend".
OPERATING_HOURS_MIN_DAYS = 14
OPERATING_HOURS_MIN_MINUTES = 6 * 60
_OPERATING_HOURS_NAME_RE = re.compile(r"^[^\W\d_][^\W\d_'’.&\s]*(?:\s+[^\W\d_][\w'’.&]*){0,2}$")
_OPERATING_HOURS_NAME_VETO_RE = re.compile(
    r'\b(?:market|greenmarket|fair|bazaar|shops?|sale|village|voting|camp|clinic|club|night)\b',
    re.IGNORECASE)


def _clock_to_minutes(value):
    match = _TWELVE_HOUR_RE.fullmatch(_standardize_time(value or ''))
    if not match:
        return None
    hour, minute = int(match[1]), int(match[2] or 0)
    if not (1 <= hour <= 12 and 0 <= minute < 60):
        return None
    return (hour % 12 + (12 if match[3] == 'pm' else 0)) * 60 + minute


def _is_bare_attraction_name(name):
    text = (name or '').strip()
    return bool(text and _OPERATING_HOURS_NAME_RE.match(text)
                and not _OPEN_HOURS_VETO_RE.search(text)
                and not _OPERATING_HOURS_NAME_VETO_RE.search(text))


def daily_operating_hours_rows(rows):
    """Row indexes of a capture's daily attraction opening-hours listings.

    Returns {row index: detail}. Rows are grouped by (name, location); see the
    comment above for the four conditions a group must meet.
    """
    groups = {}
    for index, row in enumerate(rows):
        key = ((row.get('name') or '').strip().lower(), (row.get('location') or '').strip().lower())
        groups.setdefault(key, []).append(index)
    found = {}
    for indexes in groups.values():
        name = rows[indexes[0]].get('name') or ''
        if not _is_bare_attraction_name(name):
            continue
        days = set()
        for index in indexes:
            row = rows[index]
            if not _description_adds_nothing(name, row.get('description')):
                break
            start_date = row.get('start_date') or ''
            if not start_date or (row.get('end_date') and row['end_date'] != start_date):
                break
            start, end = _clock_to_minutes(row.get('start_time')), _clock_to_minutes(row.get('end_time'))
            if start is None or end is None or end - start < OPERATING_HOURS_MIN_MINUTES:
                break
            try:
                days.add(datetime.strptime(start_date, '%Y-%m-%d').date())
            except ValueError:
                break
        else:
            if len(days) < OPERATING_HOURS_MIN_DAYS:
                continue
            ordered = sorted(days)
            if (ordered[-1] - ordered[0]).days + 1 != len(ordered):
                continue
            detail = (f'{len(ordered)} consecutive daily opening-hours rows '
                      f'{ordered[0].isoformat()}..{ordered[-1].isoformat()}')
            for index in indexes:
                found[index] = detail
    return found


# LibraryCalendar room reservations (2026-12-12, BL126 e). The LibraryCalendar
# pager plugin prints every card's node type into the capture
# ("status: node--type-lc-reservation; public-event"). A reservation node is a
# room booked by an outside group: troop meetings, rehearsals, "Makerspace
# Appointment Hold" x61, school visits, club board meetings. On Half Hollow
# Hills they were 461 of 1,136 cards (run1211) and 35 of the run's 36 "upcoming
# archived" rows. The js strip that removes these nodes on a browser crawl never
# runs on the pager path, so the capture still carries them.
#
# The node type alone is not a private-booking verdict (decisions.md,
# "Five-library review rulings 2026-09-20": Ferguson's reservations are written
# public programs; 2026-12-12: Toastmasters 354497 under a named organization
# is kept). So a reservation card is dropped only on a booking signal of its
# own, and never when its card description invites the public:
#   - a bare card: blank description, or one that only repeats the title
#     ("Makerspace Appointment Hold", "RESERVED (DS)" with no text, "Bonnie");
#   - a booking word in the title or description: troop / scout / brownie /
#     cub / den / pack N, rehearsal / practice, appointment / hold / reserved,
#     evaluation, school or class visit, tutoring, private, staff, podcast,
#     planning / membership / general / annual meeting, PTA, BOCES, precinct;
#   - a game table (mahjong, canasta, bridge, cards, "Game Play - <name>"):
#     the 2026-12-12 ruling found every one of these on HHH to be a room
#     booking ("This is not a library sponsored event"), open play included.
# Programs the library runs are `node--type-lc-event` and never reach this test.
# Measured 2026-12-12 on the latest pager capture of all 29 LibraryCalendar
# sites: reservation cards on 6 (HHH 218 groups, Massapequa 45, Port
# Washington 11, Ferguson 5, YPL/Fort Lee/Commack 1 each); see RESULT.md of
# .scratch/fix1212/engine-proc for the kept and dropped lists.
_LC_SECTION_RE = re.compile(
    r'^### \[(?P<name>[^\]\n]*)\]\((?P<url>[^)\s]+)\)\n(?P<body>.*?)(?=^### \[|\Z)',
    re.MULTILINE | re.DOTALL)
_LC_STATUS_LINE_RE = re.compile(r'^status:\s*(.*)$', re.MULTILINE)
_LC_DESCRIPTION_LINE_RE = re.compile(r'^description:\s*(.*)$', re.MULTILINE)
# Schedule bullets link each dated card as "[name](url)"; the card's own
# description links are printed bare, so only bracketed links are taken.
_LC_BULLET_URL_RE = re.compile(r'\]\((https?://[^)\s]+)\)')
_LC_RESERVATION_PUBLIC_RE = re.compile(
    r'\bopen\s+to\s+(?:the\s+)?(?:public|all|everyone|community)\b|\ball\s+(?:are\s+)?welcome\b'
    r'|\beveryone\s+(?:is\s+)?welcome\b|\b(?:public|community)\s+(?:is\s+)?(?:invited|welcome)\b'
    r'|\bnewcomers\b|\bnew\s+members\s+(?:are\s+)?welcome\b|\bguests?\s+(?:are\s+)?welcome\b'
    r'|\bvisitors\s+welcome\b|\bjoin\s+us\b|\bfree\s+and\s+open\b|\bregist(?:er|ration)\b|\brsvp\b',
    re.IGNORECASE)
_LC_BOOKING_SIGNAL_RE = re.compile(
    r'\btroops?\b|\bscouts?\b|\bbrownies?\b|\bcub\b|\bden\b|\bpack\s*#?\s*\d'
    r'|\brehears\w*|\bpractice\b|\bappointments?\b|\bhold\b|\breserved\b|\bevaluation\b'
    r'|\b(?:school|class)\s+visit\b|\btutor\w*|\bprivate\b|\bstaff\b|\bpodcast\b'
    r'|\b(?:planning|membership|general|annual)\s+(?:\w+\s+)?meeting\b|\bpta\b|\bboces\b|\bprecinct\b'
    r'|\bmah[\s-]*j\w*|\bcanasta\b|\bbridge\b|\bcards?\b|\bgames?\s+(?:play|event)\b|\bgames?\s*-',
    re.IGNORECASE)


def _lc_reservation_is_private(name, description):
    text = (description or '').strip()
    if _LC_RESERVATION_PUBLIC_RE.search(text):
        return False
    if _description_adds_nothing(name, text):
        return True
    return bool(_LC_BOOKING_SIGNAL_RE.search(f'{name} {text}'))


def librarycalendar_reservation_urls(crawled_content):
    """Event URLs of private LibraryCalendar room-reservation cards in a capture."""
    if not crawled_content or 'node--type-lc-reservation' not in crawled_content:
        return set()
    urls = set()
    for section in _LC_SECTION_RE.finditer(crawled_content):
        body = section.group('body')
        status = _LC_STATUS_LINE_RE.search(body)
        if not status or 'node--type-lc-reservation' not in status.group(1):
            continue
        description = _LC_DESCRIPTION_LINE_RE.search(body)
        if not _lc_reservation_is_private(section.group('name'),
                                          description.group(1) if description else ''):
            continue
        urls.add(section.group('url').rstrip('/'))
        urls.update(u.rstrip('/') for u in _LC_BULLET_URL_RE.findall(body))
    return urls


def _parse_json_events(extracted_content):
    """Parse JSON structured output into list of row dicts with occurrences expanded."""
    try:
        data = json.loads(extracted_content)
        events = data.get('events', [])
    except json.JSONDecodeError:
        return None  # Not valid JSON, try markdown fallback

    def _row(event, occ):
        # Key insertion order matters — these rows flow into json.dumps stored in
        # crawl_events.raw_data, so the serialized key order must match.
        return {
            'name': event.get('name', ''),
            'location': event.get('location', ''),
            'sublocation': event.get('sublocation') or '',
            'start_date': occ.get('start_date', ''),
            'start_time': occ.get('start_time') or '',
            'end_date': occ.get('end_date') or '',
            'end_time': occ.get('end_time') or '',
            'description': event.get('description', ''),
            'url': event.get('url') or '',
            'hashtags': event.get('hashtags', []),  # Keep as list
            'emoji': event.get('emoji', ''),
        }

    rows = []
    for event in events:
        # Each occurrence becomes a separate row (matching legacy behavior)
        occurrences = event.get('occurrences') or []

        if not occurrences:
            # Event extracted without date info — store with empty dates
            # so it can be flagged for investigation
            row = _row(event, {})
            row['missing_date'] = True
            rows.append(row)
            continue

        for occ in occurrences:
            rows.append(_row(event, occ))

    return rows


def _redundant_extraction_stub_urls(rows, crawled_content):
    """Identify a truncated duplicate immediately before its complete record.

    A bad link alone is not enough: retain undated programs, unique metadata,
    different venues and dated rows. Only the missing numeric-ID/zero-ID shape
    is covered, and the complete successor's exact URL must occur in the source.
    Return row indexes for auditable rejection before location/grouping fallback.
    """
    found = {}
    structural = {'location', 'url', 'missing_date',
                  'start_date', 'start_time', 'end_date', 'end_time'}

    def source_has_link(url):
        return bool(crawled_content and re.search(
            re.escape(url) + r'''(?=$|[\s<>"'\)])''', crawled_content))

    for index, row in enumerate(rows[:-1]):
        if (not row.get('name')
                or (row.get('location') or '').strip() not in ('', ':')
                or row.get('sublocation')
                or any(row.get(k) for k in ('start_date', 'start_time', 'end_date', 'end_time'))):
            continue
        following = rows[index + 1]
        if (not (following.get('location') or '').strip().strip(':')
                or {k: v for k, v in row.items() if k not in structural}
                != {k: v for k, v in following.items() if k not in structural}):
            continue
        try:
            datetime.strptime(following.get('start_date') or '', '%Y-%m-%d')
            if following.get('end_date'):
                datetime.strptime(following['end_date'], '%Y-%m-%d')
            stub = urllib.parse.urlsplit(row.get('url') or '')
            full_url = following.get('url') or ''
            full = urllib.parse.urlsplit(full_url)
            if (stub.scheme not in ('http', 'https') or full.scheme != stub.scheme
                    or not stub.hostname or full.netloc.lower() != stub.netloc.lower()
                    or stub.username or stub.password
                    or stub.query or stub.fragment or full.query or full.fragment):
                continue
            # /node/ and /node/0 can precede /node/123. A domain root, a
            # shortened positive ID, or a nonnumeric slug is not this defect.
            trimmed = stub.path.rstrip('/')
            parent = trimmed[:-1] if trimmed.endswith('/0') else stub.path
            if not re.fullmatch(r'/(?:[^/]+/)+', parent) or not re.fullmatch(
                    re.escape(parent) + r'[1-9][0-9]*/?', full.path):
                continue
        except (ValueError, TypeError):
            continue
        # Require a whole source link, not the prefix of a longer ID or query.
        if source_has_link(full_url) and not source_has_link(row['url']):
            found[index] = full_url
    return found


def _parse_markdown_table(extracted_content):
    """Parse legacy markdown table format into list of row dicts."""
    lines = extracted_content.strip().split('\n')
    expected_headers = ['name', 'location', 'sublocation', 'start_date', 'start_time',
                        'end_date', 'end_time', 'description', 'url', 'hashtags', 'emoji']

    if len(lines) < 2:
        return []

    headers = [h.strip() for h in lines[0].strip().strip('|').split('|')]
    if headers != expected_headers:
        headers = expected_headers

    rows = []
    for line in lines[2:]:
        if not line.strip() or line.strip().startswith('|---') or line.strip().startswith('| :---'):
            continue

        values = [v.strip() for v in re.split(r'\s*\|\s*', line.strip().strip('|'))]

        # Handle pipe in event name
        if len(values) == len(headers) + 1:
            try:
                datetime.strptime(values[4], '%Y-%m-%d')
                values = [f"{values[0]} | {values[1]}"] + values[2:]
            except ValueError:
                continue
        else:
            is_missing_last = len(values) == len(headers) - 1 and line.strip().endswith('|')
            if len(values) != len(headers) and not is_missing_last:
                continue

        row_dict = dict(zip(headers, values))
        rows.append(row_dict)

    return rows


# =============================================================================
# Main Processing Function
# =============================================================================

# --- Cross-event description bleed: a locative sentence from a SIBLING event ---
#
# Multi-record listing pages repeat one house sentence per record — NYPL's is
# "This event will take place in person at the <Branch> Library." (2,251 of the
# ~2,340 crawl_events carrying that phrasing are w3). When the extractor chunks
# such a page it regularly staples one record's sentence onto a sibling record,
# producing a description that names a venue the event is not at. Measured
# 2026-08-24: 33 of 173 active w3 events with that phrasing named a branch
# contradicting their own pin.
#
# `location_name` is the reliable field here — on every one of those 33 rows all
# of the event's crawl_events agreed on the correct branch while carrying the
# wrong branch in the prose. So when the sentence contradicts `location_name`,
# the SENTENCE is what is wrong.
#
# The repair drops the whole sentence and never rewrites the venue name inside
# it: the sentence belongs to another record, so patching the name would only
# make a foreign sentence look correct. The body is left untouched — on these
# listing pages it is the program's system-wide blurb, shared across branches.
#
# WHY THIS IS DELIBERATELY NARROW. A general "description must not name a venue
# contradicting location_name" check is NOT safe. Backtested 2026-08-24 over the
# 9,132 crawl_events whose description contains "take(s) place", a loose
# `takes place ... at <X>` rule fired on 1,272 rows — only 488 of them w3 — and
# the non-w3 hits were overwhelmingly legitimate prose it would have destroyed:
#   - date/time tails: "A special opening reception will take place on Saturday,
#     April 11 at 2pm"  (captures "2pm" as the venue)
#   - genuine multi-venue copy under a neighborhood pin: "Performances take place
#     at BAM, Roulette, Public Records"  (pin "Downtown Brooklyn")
#   - a real venue named under a generic pin: "The event takes place at the
#     historic Cipriani"  (pin "Manhattan, New York")
# So the guard matches only the full house form: the subject must be the event
# itself ("This event/program/class..."), the sentence must carry an explicit
# in-person/online modality (which is what excludes the date/time tails), and the
# named venue must contain a capitalized or numbered word. Failure mode is then
# cheap: the worst a false positive can do is drop one redundant sentence that
# restates the venue.

_LOCATIVE_ABBREV = re.compile(r'\b(St|Ave|Blvd|Rd|Dr|Mt|Ft|Jr|Sr)\.$')

# "This event will take place in person at the Parkchester Library"
# The leading char is optional because extraction sometimes clips it ("his
# event will take place..." was observed on event 224496).
_LOCATIVE_SENTENCE = re.compile(
    r'^\W*\w?his\s+(?:event|program|class|workshop|session)\s+'
    r'(?:will\s+)?takes?\s+place\s+'
    r'(?:in[-‐-― ]?person|online|virtually)\s*,?\s+'
    r'(?:at|in)\s+(?:the\s+)?(.+?)\s*[.!?]*$',
    re.IGNORECASE | re.DOTALL,
)

# Words too generic to establish that two venue strings are different places.
_LOCATIVE_STOPWORDS = {
    'the', 'a', 'an', 'of', 'and', 'at', 'in', 'on', 'for', 'this', 'event',
    'program', 'class', 'workshop', 'session', 'person', 'online', 'virtually',
    'library', 'branch', 'center', 'centre', 'room', 'floor', 'building',
    'auditorium', 'community', 'lab', 'st', 'street', 'ave', 'avenue',
    'new', 'york', 'nyc', 'public',
}


def _locative_tokens(text):
    """Significant lowercase word set for comparing two venue strings."""
    text = (text or '').lower().replace("'", '').replace('’', '')
    text = re.sub(r'[^a-z0-9 ]', ' ', text)
    return {w for w in text.split()
            if len(w) > 1 and w not in _LOCATIVE_STOPWORDS}


def _names_a_venue(text):
    """True when the captured phrase looks like a place name rather than a time
    or a bare noun — i.e. it has a capitalized or number-led word."""
    return bool(re.search(r'\b([A-Z][a-zA-Z]|\d+(?:st|nd|rd|th)\b)', text or ''))


def _split_sentences(text):
    """Split on sentence terminators, keeping common abbreviations intact so
    "St. George Library Center" does not break into two sentences."""
    out, buf = [], ''
    for piece in re.split(r'(?<=[.!?])\s+', text):
        buf = (buf + ' ' + piece).strip() if buf else piece
        if _LOCATIVE_ABBREV.search(buf):
            continue
        out.append(buf)
        buf = ''
    if buf:
        out.append(buf)
    return out


def strip_contradicting_locative(description, location_name):
    """Drop a "This event will take place in person at <Venue>" sentence whose
    named venue shares no significant word with `location_name`.

    Returns the description unchanged when nothing contradicts, and None when
    the contradicting sentence was the ENTIRE description — a NULL description
    is recoverable (the detail crawl and the merger backfill both fill it in), a
    confidently wrong venue name is not.
    """
    if not description or not location_name:
        return description
    here = _locative_tokens(location_name)
    if not here:
        return description

    kept, dropped = [], False
    for sentence in _split_sentences(description.strip()):
        match = _LOCATIVE_SENTENCE.match(sentence)
        if match and _names_a_venue(match.group(1)):
            named = _locative_tokens(match.group(1))
            if named and not (named & here):
                dropped = True
                continue
        kept.append(sentence)

    if not dropped:
        return description
    return ' '.join(kept).strip() or None


def _annotate_occurrence_provenance(cursor, crawl_result_id, crawled_content, events):
    """Attach occurrence provenance to grouped events (in place).

    Records endpoints filter_by_date synthesized, then binds publisher all-day
    flags for content carrying the explicit-occurrence grammar (a no-op for
    every other source). Returns the number of events with bound flags.
    """
    for event in events:
        marks = event.pop(SYNTHESIZED_ENDPOINT_KEY, None)
        if marks:
            occurrence_provenance.record_synthesized_endpoints(event, marks)
    index = occurrence_provenance.index_records(
        occurrence_provenance.parse_explicit_records(crawled_content))
    if not index:
        return 0
    cursor.execute("SELECT crawled_at FROM crawl_results WHERE id = %s", (crawl_result_id,))
    row = cursor.fetchone()
    observed = row and (row[0] if not isinstance(row, dict) else row.get('crawled_at'))
    capture = dict(crawl_result_id=crawl_result_id,
                   observed_at=observed.isoformat(sep=' ') if hasattr(observed, 'isoformat')
                   else (str(observed) if observed else None))
    bound = 0
    for event in events:
        if occurrence_provenance.bind_event(event, index, capture):
            bound += 1
    return bound


def process_events(cursor, connection, crawl_result_id, website_name, run_date_str,
                   locations_map=None, websites_map=None, tag_context=None):
    """
    Process extracted events and store in crawl_events table.

    Supports both JSON (structured output) and legacy markdown table formats.

    locations_map, websites_map and tag_context are immutable across a single
    Step-4 run, so a caller processing many crawl_results (e.g. main.py) can build
    them once and pass them in to avoid rebuilding per result. When omitted they
    are built internally, preserving standalone-script callers. tag_context is the
    4-tuple returned by load_tag_context().

    Returns:
        Number of events processed
    """
    extracted_content, website_id = db.get_extracted_content(cursor, crawl_result_id)
    if not extracted_content:
        print("    - No extracted content found")
        return 0

    # Fingerprint-skip marker: extractor copied events from a prior identical
    # crawl and already marked this crawl 'processed'. Don't re-parse the empty
    # marker JSON (which would clobber the copied event count).
    if '"skipped": "fingerprint match' in extracted_content:
        cursor.execute(
            "SELECT event_count FROM crawl_results WHERE id = %s", (crawl_result_id,)
        )
        row = cursor.fetchone()
        copied = (row[0] if row and not isinstance(row, dict) else
                  (row['event_count'] if row else 0)) or 0
        print(f"    - Skipped (fingerprint match: {copied} events copied from prior crawl)")
        return copied

    crawled_content = db.get_crawled_content(cursor, crawl_result_id)
    source_url, _ = extract_url_from_content(crawled_content) if crawled_content else (None, None)

    # Load blocked location names for this website (e.g., "Chicago" for multi-city sites)
    blocked_location_names = set()
    if website_id:
        cursor.execute("SELECT blocked_location_names FROM websites WHERE id = %s", (website_id,))
        row = cursor.fetchone()
        if row and row[0]:
            # An empty part (a stray comma) would match every location.
            blocked_location_names = {name.strip().lower() for name in row[0].split(',')
                                      if name.strip()}

    safe_filename = create_safe_filename(website_name)

    # Try JSON first, fall back to markdown
    parsed_rows = _parse_json_events(extracted_content)
    if parsed_rows is None:
        # Fallback to markdown parsing
        parsed_rows = _parse_markdown_table(extracted_content)

    if not parsed_rows:
        db.update_crawl_result_processed(cursor, connection, crawl_result_id, 0)
        return 0

    redundant_stub_urls = _redundant_extraction_stub_urls(parsed_rows, crawled_content)
    operating_hours_rows = daily_operating_hours_rows(parsed_rows)
    lc_reservation_urls = librarycalendar_reservation_urls(crawled_content)

    # Sanity-fix 12pm/12am misreads before downstream processing.
    for row in parsed_rows:
        if row.get('end_time'):
            row['end_time'] = _sanity_check_end_time(
                row.get('start_time') or '',
                row['end_time'],
                crawled_content,
            )

    current_date, future_limit_date = get_active_date_window()

    # Build the per-run context lazily (only after we know there are rows to
    # process), reusing what the caller passed in. These are immutable across a
    # Step-4 run, so main.py builds them once and threads them through.
    if locations_map is None:
        locations_map = build_locations_map(cursor)
    if websites_map is None:
        websites_map = build_websites_map(cursor)
    if tag_context is None:
        tag_context = load_tag_context(cursor)
    tag_rules, ancestor_map, root_tags, disambiguation_rules = tag_context

    processed_rows = []

    location_refs = {}
    rejection_counts = {}

    # Rows are one per extracted occurrence; siblings share the event's raw
    # name/url/location. Counted before the loop sanitizes names in place.
    def _event_key(row):
        return (row.get('name') or '', row.get('url') or '', row.get('location') or '')
    dated_per_event = Counter(_event_key(r) for r in parsed_rows
                              if r.get('start_date') or r.get('end_date'))
    dated_slots = [dated_per_event[_event_key(r)] for r in parsed_rows]
    open_ranges = occurrence_provenance.open_range_starts(crawled_content)

    for row_index, row_dict in enumerate(parsed_rows):
        # Sanitize fields
        for field in ['name', 'description', 'location', 'sublocation']:
            if field in row_dict:
                row_dict[field] = sanitize_text(row_dict[field])
        if 'name' in row_dict:
            row_dict['name'] = row_dict['name'].replace(' \\ |', ':').replace(' \\|', ':')
            row_dict['name'] = strip_leading_emoji(row_dict['name'])
            row_dict['name'] = normalize_registration_status(row_dict['name'])
            row_dict['name'] = strip_showing_ordinal(row_dict['name'])

        # Non-event junk filter: closures, calls for submissions/grants, venue
        # rentals, season passes, showtime placeholders, SEO spam, fundraising
        # campaigns, submission-call contests, info-booth listings. Drop before
        # they ever become a crawl_event; log so the rejection is auditable.
        event_url = (row_dict.get('url') or '').strip()

        def _reject(rejection_type, details=None, url=event_url or None):
            """Log this row's rejection and bump the per-type tally."""
            log_rejection(
                cursor, crawl_result_id, website_id,
                rejection_type=rejection_type, stage='extract',
                event_name=row_dict.get('name'), event_url=url,
                start_date=(row_dict.get('start_date') or None),
                end_date=(row_dict.get('end_date') or None),
                details=details,
            )
            rejection_counts[rejection_type] = rejection_counts.get(rejection_type, 0) + 1

        if row_index in redundant_stub_urls:
            _reject('redundant_extraction_stub',
                    'Undated duplicate with a truncated numeric-record URL; '
                    'complete adjacent record retained: ' + redundant_stub_urls[row_index])
            continue

        junk_rule = which_junk_rule(row_dict.get('name', ''),
                                    row_dict.get('description', ''),
                                    row_dict.get('location', ''),
                                    row_dict.get('sublocation', ''),
                                    (row_dict.get('start_date') or '').strip())
        if junk_rule:
            _reject('non_event_junk', f'Matched non-event junk rule: {junk_rule}')
            continue

        # Cancellation marker in the URL slug: the venue re-slugged the event to
        # `.../canceled-<title>` (or `.../<title>-postponed`) but left the visible
        # title clean, so nothing else in the row says the event is dead. Drop it
        # here rather than letting it land as an active, real-looking listing.
        if event_url and is_cancelled_by_url(event_url):
            _reject('cancelled_url_slug', 'URL slug marks the event canceled/postponed')
            continue

        # Untimed pre-recorded video release ("YouTube - <title>", "<title>
        # (pre-recorded)"): nothing happens at a time or a place.
        if is_prerecorded_video_listing(row_dict.get('name', ''), row_dict.get('start_time')):
            _reject('non_event_junk', 'Matched non-event junk rule: prerecorded_video')
            continue

        # A park attraction's daily opening window ("Ice Skating" 8am-11:59pm on
        # every day for weeks, no description): opening hours, not an event.
        if row_index in operating_hours_rows:
            _reject('non_event_junk', 'Matched non-event junk rule: daily_operating_hours: '
                    + operating_hours_rows[row_index])
            continue

        # LibraryCalendar room reservation by an outside group, read from the
        # card's own node type in the capture (see librarycalendar_reservation_urls).
        if (lc_reservation_urls and event_url
                and {event_url.rstrip('/'), (absolutize_url(event_url, source_url) or '').rstrip('/')}
                & lc_reservation_urls):
            _reject('non_event_junk', 'Matched non-event junk rule: library_room_reservation')
            continue

        # Listing-level metadata read as an event (a Luma calendar's own
        # `tags[]`/`name`, say). `group_event_occurrences` falls back to
        # `source_url` when a row has no URL of its own, so the effective URL is
        # computed the same way here and tested against the listing endpoint
        # (`site_profiles.is_listing_url`). Require both a blank body and absent
        # dates: real calendar sessions can have no blurb or detail URL.
        if source_url and _description_is_blank(row_dict.get('description')):
            effective_url = absolutize_url(event_url, source_url) or source_url
            if _is_source_listing_metadata(row_dict, effective_url, source_url):
                _reject('source_listing_metadata',
                        'Record has no event URL of its own — points at the '
                        'listing endpoint it was extracted from',
                        url=effective_url)
                continue

        # URL grounding check: if the AI returned a URL that doesn't appear in
        # the crawled content, it's likely a hallucinated event. Log and skip.
        if event_url and crawled_content and not _url_grounded_in_content(event_url, crawled_content):
            _reject('url_not_in_content', 'URL path not found in crawled content')
            continue

        if not row_dict.get('missing_date'):
            ok, reason = filter_by_date(row_dict, current_date, future_limit_date,
                                        dated_slots=dated_slots[row_index],
                                        open_ranges=open_ranges)
            if not ok:
                if reason in ('end_in_past', 'start_too_future', 'duration_too_long',
                              'placeholder_span'):
                    _reject(reason)
                continue

        processed_row = process_tags(row_dict, tag_rules, extra_tags=websites_map.get(website_id),
                                     ancestor_map=ancestor_map, root_tags=root_tags,
                                     disambiguation_rules=disambiguation_rules)
        reviewed_venue = venue_overrides.for_event(
            locations_map.get('venue_overrides', ()), website_id, processed_row)
        if reviewed_venue:
            processed_row.update(location=reviewed_venue['location_name'],
                                 sublocation=reviewed_venue['sublocation'] or '')

        # Check for virtual events (delivery method comes from the raw source
        # location string, never from the venue the event is pinned to).
        for _vtag in virtual_tags_for_location(processed_row.get('location', '')):
            if _vtag not in processed_row.get('tags', []):
                processed_row.setdefault('tags', []).append(_vtag)

        # Both drops below are DESIGNED removals, and both used to be a bare
        # `continue`: nothing landed in extraction_rejections and the
        # "Rejected N event(s)" line never mentioned them. On w5236/w5237 the
        # blocked-location filter removes ~18% of every crawl by design, and
        # because that was invisible the gap was filed as an extractor bug,
        # investigated twice, and 61 correctly archived out-of-coverage events
        # were un-archived as "false archivals" (2026-09-06). Log them like
        # every other drop in this loop so the summary tells the truth.
        if not filter_by_tag(processed_row, tag_rules):
            _removed = sorted(
                set(db.normalize_tag_key(t) for t in processed_row.get('tags', []))
                & set(tag_rules.get('remove', [])))
            _reject('filtered_tag',
                    f"Tag matches websites tag removal rule ({', '.join(_removed)})")
            continue

        # Skip events at blocked locations (e.g., Chicago events from multi-city websites)
        event_loc = processed_row.get('location', '').strip().lower()
        if blocked_location_names and any(blocked in event_loc for blocked in blocked_location_names):
            _reject('blocked_location',
                    f'Location matches websites.blocked_location_names ({event_loc})')
            continue

        # Enrich with location ID
        location_info = (dict(id=reviewed_venue['location_id'], emoji=reviewed_venue['emoji'],
                              step='reviewed_override') if reviewed_venue else get_location_id(
            processed_row.get('location', '').strip(),
            processed_row.get('sublocation', '').strip(),
            safe_filename.replace('_', ' ').lower(),
            processed_row.get('name', '').strip(),
            locations_map,
            website_id=website_id
        ))

        if location_info:
            processed_row['location_id'] = location_info.get('id')
            # Reference strings for the grouper's venue-shape test (the
            # resolved venue's own name and address; the row's own location
            # text is added by the grouper itself).
            location_refs.setdefault(location_info.get('id'), [
                location_info.get('name'), location_info.get('address')])

        # Process emoji. `normalize_extracted_emoji` repairs the 5-hex decode
        # artifact, folds an extraction-supplied skin tone to the base emoji and
        # returns '' for anything unusable — so the final `else` is load-bearing:
        # without it a row whose emoji was junk AND whose venue had none kept the
        # junk (`clarinet`, `fb7`, the bare modifier `🏾`).
        first_emoji = normalize_extracted_emoji(processed_row.get('emoji', ''))
        if first_emoji:
            processed_row['emoji'] = first_emoji
        elif location_info and location_info.get('emoji'):
            processed_row['emoji'] = location_info['emoji']
        else:
            processed_row['emoji'] = ''

        processed_rows.append(processed_row)

    # Group occurrences and create short names
    events = group_event_occurrences(
        processed_rows, source_url, location_refs=location_refs,
        location_addresses=location_addresses_for(locations_map, location_refs))
    link_sessions.add_card_sessions(events, crawled_content)

    # Last-resort URL: an event with no URL at all is dropped by the exporter, so
    # a rejected event-specific URL must not be able to turn a real event into an
    # invisible one. group_event_occurrences already appends `source_url` (the
    # leading URL line of the crawled content) to every event, which covers the
    # normal case — Lehman College Art Gallery w885 emits expiring
    # `scontent.cdninstagram.com` image links as its event URLs, and
    # `is_signed_cdn_url` drops them, but the events still keep
    # `https://lehmangallery.org`.
    #
    # ~7% of recent crawls carry no leading URL line (Instagram/picnob bundles
    # and API source plugins build their own markdown header), so `source_url` is
    # None there and that safety net is absent. Fall back to the website's own
    # crawl URL, but ONLY for events that would otherwise have none — appending
    # it unconditionally would staple a raw JSON/API endpoint onto every event of
    # sites like the SAPO Socrata feed.
    if not source_url and website_id and any(not e.get('urls') for e in events):
        cursor.execute(
            "SELECT url FROM website_urls WHERE website_id = %s "
            "ORDER BY sort_order, id LIMIT 1", (website_id,)
        )
        row = cursor.fetchone()
        fallback_url = (row[0] if row and not isinstance(row, dict) else
                        (row['url'] if row else None)) or ''
        if not fallback_url:
            cursor.execute("SELECT base_url FROM websites WHERE id = %s", (website_id,))
            row = cursor.fetchone()
            fallback_url = (row[0] if row and not isinstance(row, dict) else
                            (row['base_url'] if row else None)) or ''
        # Templated multi-date URLs ({{date+3}}) and non-http endpoints are not
        # linkable, so they are no better than nothing.
        if fallback_url.startswith(('http://', 'https://')) and '{{' not in fallback_url:
            for event in events:
                if not event.get('urls'):
                    event['urls'] = [fallback_url]

    # Publisher all-day flags in the explicit-occurrence grammar bind to the
    # exact grouped slot they describe (occurrence_provenance). Runs after
    # grouping and run-end cleanup so a rewritten end date can never carry a
    # claim made for a different span.
    _annotate_occurrence_provenance(cursor, crawl_result_id, crawled_content, events)

    for event in events:
        if 'name' in event:
            event['short_name'] = create_short_name(event['name'])
        # Drop a locative sentence that belongs to a SIBLING record on the same
        # listing page (see strip_contradicting_locative above).
        cleaned = strip_contradicting_locative(
            event.get('description'), event.get('location'))
        if cleaned != event.get('description'):
            print(f"    - Dropped contradicting venue sentence from "
                  f"{event.get('name', '?')[:60]!r} "
                  f"(location_name: {event.get('location')})")
            event['description'] = cleaned

    # A re-processed crawl_result REPLACES its rows; it does not add to them.
    #
    # `db.create_crawl_result` is `ON DUPLICATE KEY UPDATE` on
    # `unique_run_file (crawl_run_id, filename)`, so re-crawling a website on a
    # day it has already been crawled REUSES the same `crawl_results` row —
    # `crawled_content`, `extracted_content`, `event_count` and `merged_at` are
    # all overwritten in place (see the `merged_at = NULL` note in
    # `db.update_crawl_result`). This insert loop was the one thing that did not
    # follow, so the second pass's crawl_events piled on top of the first's.
    #
    # w1981 Bronx Council on the Arts, cr-113663: 17 crawl_events written at
    # 2026-08-14 06:53:48, then the site was re-crawled at 09:24:01 and 21 more
    # written at 09:24:38 — 38 rows, 23 distinct names, from two Gemini runs over
    # the same page. It was never a chunked-extraction double-emit; the
    # `extracted_content` still holds a single clean 26-record extraction.
    # 237 crawl_results since 2026-07-15 carry rows spanning more than one pass,
    # 223 of them with duplicated (name, url) pairs.
    #
    # `event_sources.crawl_event_id` is ON DELETE CASCADE, so this drops the
    # superseded pass's source links too — which is the point: the merge that
    # follows re-links every event the new pass still lists, and an event the new
    # pass dropped is exactly what the archival guards exist to judge. The delete
    # is deliberately skipped when the new pass produced nothing to write, so a
    # re-crawl that extracts zero events can never strip a crawl_result bare.
    if events:
        cursor.execute(
            "DELETE FROM crawl_events WHERE crawl_result_id = %s", (crawl_result_id,)
        )
        superseded = cursor.rowcount or 0
        if superseded:
            print(f"    - Replaced {superseded} crawl_events from an earlier pass "
                  f"over crawl_result {crawl_result_id}")

    # Store in database
    event_count = 0
    undated_count = 0
    for event_data in events:
        if not event_data.get('name'):
            continue

        cursor.execute(
            """INSERT INTO crawl_events
               (crawl_result_id, name, short_name, description, emoji,
                location_name, sublocation, location_id, url, raw_data)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                crawl_result_id,
                event_data.get('name', '')[:500],
                event_data.get('short_name', '')[:255] if event_data.get('short_name') else None,
                event_data.get('description'),
                event_data.get('emoji', '')[:10] if event_data.get('emoji') else None,
                event_data.get('location', '')[:255] if event_data.get('location') else None,
                event_data.get('sublocation', '')[:255] if event_data.get('sublocation') else None,
                event_data.get('location_id'),
                (event_data.get('urls', [None])[0])[:2000] if event_data.get('urls') else None,
                json.dumps(event_data)
            )
        )
        crawl_event_id = cursor.lastrowid

        from icon_catalog import record_unknown
        record_unknown(cursor, event_data.get('emoji'), 'crawl_events',
                       crawl_event_id, event_data.get('name'))

        # Insert occurrences (times canonicalized at the write boundary)
        db.insert_crawl_event_occurrences(cursor, crawl_event_id, [
            (occ[0], occ[1] if len(occ) > 1 else None,
             occ[2] if len(occ) > 2 and occ[2] else None,
             occ[3] if len(occ) > 3 else None, i)
            for i, occ in enumerate(event_data.get('occurrences', []))
            if len(occ) >= 1 and occ[0]
        ])

        # Insert tags
        tag_rows = [(crawl_event_id, tag[:100]) for tag in event_data.get('tags', []) if tag]
        if tag_rows:
            cursor.executemany(
                "INSERT INTO crawl_event_tags (crawl_event_id, tag) VALUES (%s, %s)", tag_rows)

        # Track undated events (extracted without dates from source)
        has_valid_occurrences = any(
            len(occ) >= 1 and occ[0]
            for occ in event_data.get('occurrences', [])
        )
        if not has_valid_occurrences:
            undated_count += 1

        event_count += 1

    connection.commit()
    db.update_crawl_result_processed(cursor, connection, crawl_result_id, event_count)

    if undated_count > 0:
        print(f"    - ⚠️ {undated_count} event(s) extracted without dates (need investigation)")

    if rejection_counts:
        summary = ', '.join(f"{k}={v}" for k, v in rejection_counts.items())
        print(f"    - Rejected {sum(rejection_counts.values())} event(s): {summary}")

    return event_count


# BL75 (2026-11-04). A detail page can list one record's screenings at several
# venues while the listing gave each venue its own crawl_event under the same
# URL. DOC NYC w652 cr 133321: the listing split "Union Town" into ce1603076
# (SVA Theatre, 11-13) and ce1603122 (IFC Center, 11-15), both on
# /film/union-town/. Only the description-less IFC row was detail-crawled, and
# the film page answered "SVA Theatre" plus both screenings, so the IFC row was
# re-pinned to SVA and given the 11-13 slot (21 of 169 crawl_events that crawl;
# the merger then hung 14 second-venue slots on first-venue events).
# `SingleEventExtraction` has one location per page, so it cannot say which
# screening is where. The same-URL siblings of the same capture can: their
# venues and slots are theirs, not this row's.
SHARED_PAGE_SIBLINGS_SQL = (
    "SELECT c.location_id, c.location_name, s.id, s.location_id, s.location_name, "
    "o.start_date, o.start_time "
    "FROM crawl_events c "
    "JOIN crawl_events s ON s.crawl_result_id = c.crawl_result_id "
    " AND s.url = c.url AND s.id <> c.id "
    "LEFT JOIN crawl_event_occurrences o ON o.crawl_event_id = s.id "
    "WHERE c.id = %s AND c.url IS NOT NULL AND c.url <> ''")


def _venue_identity(location_id, location_name):
    return ('id', location_id) if location_id else (
        'name', _grouping_norm(location_name or '')) if (location_name or '').strip() else None


def shared_page_foreign_siblings(cursor, ce_id):
    """Same-capture rows sharing this crawl_event's URL at ANOTHER venue.

    Returns {'location_ids': set, 'location_names': set (grouping-normalized),
    'slots': {(start_date, std start_time)}, 'dates': {start_date}}, or None
    when there is no such sibling (the common case: one row per URL).
    """
    fetchall = getattr(cursor, 'fetchall', None)
    cursor.execute(SHARED_PAGE_SIBLINGS_SQL, (ce_id,))
    if not callable(fetchall):
        return None
    try:
        rows = list(cursor.fetchall() or ())
    except TypeError:
        return None
    foreign = None
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 7:
            continue
        own_id, own_name, _sid, sib_id, sib_name, start_date, start_time = row[:7]
        own = _venue_identity(own_id, own_name)
        sib = _venue_identity(sib_id, sib_name)
        if own is None or sib is None:
            continue
        if own[0] == sib[0]:
            if own == sib:
                continue
        elif _grouping_norm(own_name or '') == _grouping_norm(sib_name or ''):
            continue  # one side resolved, same venue text: not another venue
        if foreign is None:
            foreign = {'location_ids': set(), 'location_names': set(),
                       'slots': set(), 'dates': set()}
        if sib_id:
            foreign['location_ids'].add(sib_id)
        if (sib_name or '').strip():
            foreign['location_names'].add(_grouping_norm(sib_name))
        if start_date:
            foreign['dates'].add(str(start_date))
            foreign['slots'].add((str(start_date), _standardize_time(start_time or '')))
    return foreign


def _without_sibling_slots(occurrences, foreign):
    """Detail occurrences minus the ones a same-URL sibling at another venue lists."""
    kept = []
    for occ in occurrences or ():
        start = str(occ.get('start_date') or '')
        if start and start in foreign['dates']:
            clock = _standardize_time(occ.get('start_time') or '')
            if not clock or (start, clock) in foreign['slots']:
                continue
        kept.append(occ)
    return kept


def apply_crawled_details(cursor, connection, ce_id, data, tag_context,
                          locations_map=None, event_name=None, default_tags=None):
    """Apply detail-crawl data to a crawl_event row.

    Updates description, emoji, location, sublocation, occurrences, and tags
    in crawl_events/crawl_event_occurrences/crawl_event_tags.

    Args:
        cursor: DB cursor
        connection: DB connection
        ce_id: crawl_event ID
        data: dict from extract_single_event() with description, hashtags, emoji, etc.
        tag_context: tuple of (tag_rules, ancestor_map, root_tags, disambiguation_rules)
        locations_map: optional map from build_locations_map(). When the detail
            page supplies a NEW location/sublocation we must re-run location
            matching on it. Unresolved replacements retain the existing ID
            and its text together and log the detail candidate for review.
        default_tags: the website's default tags (build_websites_map). The tags
            written here replace the listing's, which already carried them.

    Returns True when an unresolved detail location change was retained for
    review, so the caller can include its count in the run summary.
    """
    tag_rules, ancestor_map, root_tags, disambiguation_rules = tag_context

    # Detail answers are source text like the listing's (see process_events).
    data = dict(data, **{field: sanitize_text(data[field])
                         for field in ('description', 'location', 'sublocation')
                         if data.get(field)})

    # Process tags through pipeline rules. Name and description are the
    # audience evidence the eligibility-only Family guard reads.
    row_dict = {'hashtags': data['hashtags'], 'name': event_name or data.get('name'),
                'description': data.get('description')}
    if default_tags:
        cursor.execute("SELECT description FROM crawl_events WHERE id = %s", (ce_id,))
        row_dict['listing_description'] = (cursor.fetchone() or (None,))[0]
    process_tags(
        row_dict, tag_rules, extra_tags=default_tags,
        ancestor_map=ancestor_map, root_tags=root_tags,
        disambiguation_rules=disambiguation_rules,
    )
    processed_tags = row_dict.get('tags', [])

    # Process emoji. Only overwrite the existing emoji when the detail
    # extraction actually produced one — single-event extraction frequently
    # returns an empty emoji, and blindly writing NULL here wiped the emoji the
    # listing extraction / venue fallback had already set, leaving the merged
    # event blank on the map.
    emoji = data.get('emoji', '')
    first_emoji = normalize_extracted_emoji(emoji) or None

    # BL75: a page shared with same-capture rows at other venues speaks for
    # them too. Their slots are dropped from the detail answer, and a detail
    # venue that is one of theirs never replaces this row's own.
    foreign_siblings = None
    if data.get('occurrences') or data.get('location') or data.get('sublocation'):
        foreign_siblings = shared_page_foreign_siblings(cursor, ce_id)
    if foreign_siblings:
        kept_occurrences = _without_sibling_slots(data.get('occurrences'), foreign_siblings)
        dropped = len(data.get('occurrences') or ()) - len(kept_occurrences)
        data = dict(data, occurrences=kept_occurrences)
        detail_venue = _grouping_norm(data.get('location') or '')
        if detail_venue and (detail_venue in foreign_siblings['location_names'] or (
                locations_map and (get_location_id(
                    (data.get('location') or '').strip(), (data.get('sublocation') or '').strip(),
                    '', (data.get('name') or event_name or '').strip(), locations_map,
                ) or {}).get('id') in foreign_siblings['location_ids'])):
            data = dict(data, location=None, sublocation=None)
            print(f"    - Shared detail page for crawl_event {ce_id}: detail venue "
                  f"belongs to a same-URL sibling row; listing venue kept")
        if dropped:
            print(f"    - Shared detail page for crawl_event {ce_id}: dropped {dropped} "
                  f"slot(s) listed by same-URL sibling rows at other venues")

    # Update crawl_events row. The description is optional: extract_single_event
    # omits it when the page yielded only a placeholder, and the stored one
    # (listing text, or a previous enrichment) must not be overwritten by that.
    update_fields = ["detail_crawl_attempts = detail_crawl_attempts"]  # always-valid SET head
    update_values = []
    if data.get('description'):
        update_fields.append("description = %s")
        update_values.append(data['description'])
    if first_emoji:
        from icon_catalog import record_unknown
        record_unknown(cursor, first_emoji, 'crawl_events', ce_id,
                       data.get('name'))
        update_fields.append("emoji = %s")
        update_values.append(first_emoji)

    location_warning = False
    if (data.get('location') or data.get('sublocation')
            or data.get('occurrences') and (locations_map or {}).get('venue_overrides')):
        cursor.execute(
            "SELECT ce.crawl_result_id, cr.website_id, ce.location_name, "
            "ce.sublocation, ce.location_id, ce.name "
            "FROM crawl_events ce "
            "JOIN crawl_results cr ON cr.id = ce.crawl_result_id "
            "WHERE ce.id = %s",
            (ce_id,),
        )
        row = cursor.fetchone()
        cr_id, ce_website_id, old_location, old_sub, old_id, old_name = (
            row if row else (None, None, None, None, None, None))
        new_location = (data.get('location') or old_location or '').strip()
        # A replacement venue must not inherit the old venue's address/room.
        new_sub = (data.get('sublocation') or
                   (old_sub if not data.get('location') or new_location == old_location else '') or '').strip()
        reviewed_venue = venue_overrides.for_event(
            (locations_map or {}).get('venue_overrides', ()), ce_website_id,
            dict(data, name=data.get('name') or old_name))
        if any(
                rule['website_id'] == ce_website_id
                and venue_overrides.name_key(rule['event_name']) == venue_overrides.name_key(old_name)
                for rule in (locations_map or {}).get('venue_overrides', ())):
            # A shared detail page can describe dates at several venues. Once
            # the listing was separated using reviewed date-specific rules,
            # that page must not reunite its dates or overwrite its venue.
            cursor.execute('SELECT url FROM crawl_events WHERE id = %s', (ce_id,))
            stored_url = cursor.fetchone()
            cursor.execute(
                'SELECT start_date, start_time, end_date, end_time '
                'FROM crawl_event_occurrences WHERE crawl_event_id = %s', (ce_id,))
            stored_occurrences = cursor.fetchall()
            stored_venue = venue_overrides.find_rule(
                (locations_map or {}).get('venue_overrides', ()), ce_website_id,
                old_name, [stored_url[0]] if stored_url else [], stored_occurrences)
            if stored_venue:
                # Keep the already reviewed schedule when the incoming detail
                # cannot be assigned wholly to this source's reviewed venue.
                if not reviewed_venue or any(
                        reviewed_venue[key] != stored_venue[key]
                        for key in ('location_id', 'location_name', 'sublocation')):
                    data = dict(data, occurrences=[])
                reviewed_venue = stored_venue
        if reviewed_venue:
            new_location = reviewed_venue['location_name']
            new_sub = reviewed_venue['sublocation'] or ''
            data.update(location=new_location, sublocation=new_sub)
        location_info = (dict(id=reviewed_venue['location_id'], emoji=reviewed_venue['emoji'],
                              step='reviewed_override') if reviewed_venue else get_location_id(
            new_location, new_sub, '',
            (data.get('name') or old_name or '').strip(),
            locations_map, website_id=ce_website_id,
        ) if locations_map else None)
        new_id = location_info.get('id') if location_info else None
        changed = (new_location, new_sub) != (old_location or '', old_sub or '')
        if old_id and not new_id and changed and not reviewed_venue:
            # Keep the listing-derived tuple coherent, but retain the rejected
            # detail candidate for investigation. Unknown text must neither
            # erase a known pin nor silently impersonate its provenance.
            location_warning = True
            log_rejection(
                cursor, cr_id, ce_website_id,
                rejection_type='detail_location_unresolved', stage='detail_crawl',
                event_name=data.get('name') or old_name, event_url=data.get('url'),
                details=json.dumps({
                    'crawl_event_id': ce_id, 'retained_location_id': old_id,
                    'retained_location': old_location, 'retained_sublocation': old_sub,
                    'detail_location': data.get('location'),
                    'detail_sublocation': data.get('sublocation'),
                    'reason': 'unmatched' if locations_map else 'no_locations_map',
                }, ensure_ascii=False),
            )
            print(f"    - ⚠️ Detail location unresolved for crawl_event {ce_id}: "
                  f"{new_location!r} / {new_sub!r}; retained location {old_id} "
                  "and its original text (logged for review)")
        else:
            if data.get('location'):
                update_fields.append("location_name = %s")
                update_values.append(new_location)
            if data.get('sublocation') or (data.get('location') and old_sub
                    and new_location != old_location and (not new_id or new_id != old_id)):
                update_fields.append("sublocation = %s")
                update_values.append(new_sub or None)
            if new_id or reviewed_venue:
                # A source/date-bounded review may explicitly establish that
                # the venue is still unknown; ordinary failed matches cannot.
                update_fields.append("location_id = %s")
                update_values.append(new_id)

    update_values.append(ce_id)
    cursor.execute(
        f"UPDATE crawl_events SET {', '.join(update_fields)} WHERE id = %s",
        update_values,
    )

    # Update occurrences if we got new ones
    if data.get('occurrences'):
        cursor.execute(
            "SELECT COUNT(*) FROM crawl_event_occurrences WHERE crawl_event_id = %s",
            (ce_id,),
        )
        existing_count = cursor.fetchone()[0]
        # Only replace if there were no occurrences or just one
        # (single occurrence from listing page may lack times)
        if existing_count <= 1:
            today = datetime.now().date()

            # Look up crawl_result_id + website_id for rejection logging
            cursor.execute(
                "SELECT ce.crawl_result_id, cr.website_id "
                "FROM crawl_events ce "
                "JOIN crawl_results cr ON cr.id = ce.crawl_result_id "
                "WHERE ce.id = %s",
                (ce_id,),
            )
            row = cursor.fetchone()
            cr_id, ws_id = (row[0], row[1]) if row else (None, None)

            # Build the surviving rows BEFORE touching the existing ones.
            # The DELETE below must not fire until we know at least one detail
            # occurrence survives date filtering: when a detail page lists only
            # past dates (a stale page, or one that reports a film's release
            # date / the wrong year instead of showtimes), deleting first left
            # the event with ZERO occurrences and destroyed the correct
            # listing-derived date. Measured 2026-07-27: ~48% of that run's
            # undated events came from this. Each dropped occurrence is still
            # logged as an `end_in_past` rejection either way.
            surviving = []
            synthesized = []
            dated_slots = sum(1 for o in data['occurrences']
                              if o.get('start_date') or o.get('end_date'))
            for occ in data['occurrences']:
                synthesized_kind = None
                start_date = occ.get('start_date')
                end_date = occ.get('end_date')
                parsed_end = None
                if end_date:
                    try:
                        parsed_end = datetime.strptime(str(end_date), '%Y-%m-%d').date()
                    except (ValueError, TypeError):
                        end_date = None

                if not start_date:
                    # Open-ended run ("Through Aug 22") — mirror filter_by_date:
                    # an occurrence with a live end_date and no start_date is a
                    # show that is running NOW, so today is its start. Without
                    # this the row was skipped outright and the exhibition lost
                    # its only occurrence. An occurrence with neither usable
                    # date is still dropped.
                    if not parsed_end:
                        continue
                    if parsed_end < today:
                        log_rejection(
                            cursor, cr_id, ws_id,
                            rejection_type='end_in_past', stage='detail_crawl',
                            event_name=data.get('name'),
                            event_url=data.get('url'),
                            start_date=None, end_date=end_date,
                            details=f'crawl_event_id={ce_id} (open-ended run)',
                        )
                        continue
                    parsed_start = today
                    start_date = today.strftime('%Y-%m-%d')
                    synthesized_kind = occurrence_provenance.START_AS_OF_CRAWL
                else:
                    try:
                        parsed_start = datetime.strptime(str(start_date), '%Y-%m-%d').date()
                    except (ValueError, TypeError):
                        continue

                # Filter past occurrences: mirror filter_by_date's policy —
                # reject immediately when end_date is present and past;
                # apply PAST_START_GRACE_DAYS grace when end_date is absent
                # (covers multi-session events / recently-ended listings).
                if parsed_end:
                    past = parsed_end < today
                else:
                    past = parsed_start < (today - timedelta(days=PAST_START_GRACE_DAYS))
                    if past and _is_open_ended_run(data, occ, dated_slots):
                        # Mirror filter_by_date: an open-ended run keeps a
                        # bounded, crawl-refreshed horizon instead of dying.
                        past = False
                        parsed_end = today + timedelta(days=OPEN_RUN_HORIZON_DAYS)
                        end_date = parsed_end.strftime('%Y-%m-%d')
                        synthesized_kind = occurrence_provenance.END_OPEN_RUN_HORIZON
                if past:
                    log_rejection(
                        cursor, cr_id, ws_id,
                        rejection_type='end_in_past', stage='detail_crawl',
                        event_name=data.get('name'),
                        event_url=data.get('url'),
                        start_date=start_date, end_date=end_date,
                        details=f'crawl_event_id={ce_id}',
                    )
                    continue

                # Mirror group_event_occurrences: collapse end_date when it
                # equals start_date so the merger's dedup matches the
                # listing-crawl rows (which use NULL for single-day events).
                if parsed_end and parsed_end == parsed_start:
                    end_date = None

                surviving.append((start_date, occ.get('start_time'),
                                  end_date, occ.get('end_time')))
                if synthesized_kind:
                    synthesized.append((surviving[-1], synthesized_kind))

            # Only replace when the detail crawl actually produced usable dates.
            # If nothing survived, keep whatever the listing page gave us.
            if surviving:
                # Bound all-day evidence follows only the exact slots that
                # survive; a changed date or newer clock ends its authority.
                cursor.execute("SELECT raw_data FROM crawl_events WHERE id = %s", (ce_id,))
                raw_row = cursor.fetchone()
                new_raw, surviving = occurrence_provenance.resync_after_detail(
                    raw_row[0] if raw_row else None, surviving, synthesized)
                if new_raw is not None:
                    cursor.execute("UPDATE crawl_events SET raw_data = %s WHERE id = %s",
                                   (new_raw, ce_id))
                cursor.execute(
                    "DELETE FROM crawl_event_occurrences WHERE crawl_event_id = %s",
                    (ce_id,),
                )
                db.insert_crawl_event_occurrences(cursor, ce_id, surviving)

    # Replace tags. `[]` is a valid answer from a page that describes the event
    # (ruling 2026-10-09: it becomes Other), but a page that gave no description
    # either said nothing about what the event is, so like the emoji above it
    # does not overrule the tags the listing's own text supported.
    if data.get('hashtags') or data.get('description'):
        cursor.execute(
            "DELETE FROM crawl_event_tags WHERE crawl_event_id = %s",
            (ce_id,),
        )
    else:
        processed_tags = []
    if processed_tags:
        cursor.executemany(
            "INSERT INTO crawl_event_tags (crawl_event_id, tag) VALUES (%s, %s)",
            [(ce_id, tag[:100]) for tag in processed_tags],
        )

    connection.commit()
    return location_warning


def _kill_crawl_browsers():
    """Force-kill crawl4ai's chromium processes to unblock a wedged browser.

    A single wedged page can hang Playwright's transport thread at the C level,
    where ``asyncio.wait_for``/task cancellation cannot interrupt it — and the
    browser instance is shared across the batch, so every subsequent ``arun``
    on it also hangs (the Step 5 deadlock). SIGKILL'ing the browser process is
    the only reliable way to make those wedged awaits raise and unblock.

    Matched by the ``playwright_chromiumdev_profile`` user-data-dir so the
    standalone Playwright MCP browser (run with ``--isolated``, a different
    profile) is left untouched.
    """
    try:
        subprocess.run(
            ["pkill", "-9", "-f", "playwright_chromiumdev_profile"],
            timeout=10, check=False,
        )
    except Exception as e:
        print(f"    (browser kill failed: {e})")


@asynccontextmanager
async def managed_crawler(browser_config, startup_timeout=90, teardown_timeout=30):
    """`AsyncWebCrawler` context with bounded startup and teardown.

    The in-loop crawl watchdogs (Steps 2 & 5) guard the worker ``gather`` but
    NOT the ``async with AsyncWebCrawler`` boundary itself. A wedged browser can
    hang ``__aenter__`` (startup) or — after a watchdog SIGKILLs it — ``__aexit__``
    (crawl4ai's ``close()`` awaiting a now-dead browser), leaving the step parked
    at 0% CPU with no coverage. Unlike a page wedge inside Playwright's C-level
    transport, start/close are crawl4ai coroutines awaiting their own RPCs, so an
    ``asyncio.wait_for`` over them DOES cancel; on timeout we also SIGKILL the
    chromium so the wedged await raises and teardown completes.
    """
    from crawl4ai import AsyncWebCrawler
    wc = AsyncWebCrawler(config=browser_config)
    try:
        await asyncio.wait_for(wc.__aenter__(), timeout=startup_timeout)
    except Exception as e:
        print(f"    ⚠️ browser startup failed/timed out ({type(e).__name__}); killing chromium")
        _kill_crawl_browsers()
        raise
    try:
        yield wc
    finally:
        try:
            await asyncio.wait_for(wc.__aexit__(None, None, None), timeout=teardown_timeout)
        except Exception as e:
            print(f"    ⚠️ browser teardown failed/timed out ({type(e).__name__}); killing chromium")
            _kill_crawl_browsers()


def _detail_source_path(extraction_dir, candidate, settings):
    """Key durable detail snapshots by the row and its extraction context."""
    identity = json.dumps(
        # Pre-guard snapshots did not verify the final dated URL and may carry
        # another session's content. Refetch them before any resumed enrichment.
        {'candidate': candidate, 'settings': settings, 'content_policy': 'complete-v3-session-evidence'},
        sort_keys=True, ensure_ascii=False, default=str,
    )
    key = hashlib.sha256(identity.encode('utf-8')).hexdigest()
    return Path(extraction_dir) / 'detail_sources' / f'{key}.json'


def _detail_candidate_identities(cursor, candidates):
    """Fingerprint live rows, source provenance, dates and tags before enrichment.

    The saved candidate list can outlive its database rows while an agent works.
    Include the full crawl_event and source revision so an unchanged ID cannot
    silently accept a response intended for an older event or listing page.
    """
    if not candidates:
        return {}
    expected = {row[0]: tuple(row) for row in candidates}
    ids = sorted(expected)
    placeholders = ','.join(['%s'] * len(ids))
    cursor.execute(f"""
        SELECT ce.id, ce.name, ce.url, cr.website_id,
               ce.created_at >= cr.crawled_at,
               EXISTS(SELECT 1 FROM event_sources es WHERE es.crawl_event_id = ce.id),
               ce.*, SHA2(COALESCE(cr.crawled_content, ''), 256),
               SHA2(COALESCE(cr.extracted_content, ''), 256),
               cr.crawled_at, cr.status, w.notes, w.skip_reenrichment, w.disabled
        FROM crawl_events ce
        JOIN crawl_results cr ON cr.id = ce.crawl_result_id
        JOIN websites w ON w.id = cr.website_id
        WHERE ce.id IN ({placeholders})
        ORDER BY ce.id
    """, ids)
    rows = cursor.fetchall()
    if {row[0] for row in rows} != set(expected):
        raise ValueError('Saved detail event was removed; start a fresh run')
    records = {}
    for row in rows:
        if tuple(row[:4]) != expected[row[0]] or not row[4] or row[5]:
            raise ValueError(
                f'Saved detail event {row[0]} changed, was superseded, or already merged; start a fresh run')
        records[row[0]] = {'event': row, 'occurrences': [], 'tags': []}
    for table, key in [('crawl_event_occurrences', 'occurrences'), ('crawl_event_tags', 'tags')]:
        cursor.execute(
            f'SELECT crawl_event_id, t.* FROM {table} t '
            f'WHERE crawl_event_id IN ({placeholders}) ORDER BY crawl_event_id, id', ids)
        for row in cursor.fetchall():
            records[row[0]][key].append(row)
    return {
        ce_id: hashlib.sha256(json.dumps(
            record, ensure_ascii=False, sort_keys=True, default=str).encode('utf-8')).hexdigest()
        for ce_id, record in records.items()
    }


def _detail_session_evidence(cursor, candidates):
    """Keep listing dates attached to the detail fetch, including reused URLs."""
    evidence = {row[0]: {'name': row[1], 'occurrences': []} for row in candidates}
    if not evidence:
        return evidence
    placeholders = ','.join(['%s'] * len(evidence))
    cursor.execute(f'''SELECT crawl_event_id, start_date, end_date
        FROM crawl_event_occurrences WHERE crawl_event_id IN ({placeholders})
        ORDER BY crawl_event_id, id''', list(evidence))
    for ce_id, start_date, end_date in cursor.fetchall():
        evidence[ce_id]['occurrences'].append({'start_date': start_date, 'end_date': end_date})
    return evidence


def _save_detail_source(path, content, identity):
    """Publish a complete snapshot before requesting agent extraction."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
            mode='w', encoding='utf-8', dir=path.parent, delete=False) as handle:
        temp_path = Path(handle.name)
        json.dump({'content': content, 'candidate_identity': identity}, handle, ensure_ascii=False)
    try:
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


async def crawl_event_details(cursor, connection, candidates, num_workers=10,
                              extraction_dir=None):
    """Crawl individual event pages to fill in missing details.

    For events whose listing pages lacked descriptions or locations, crawls
    the individual event URL, queues details for agent extraction, and updates
    crawl_events before the merger reads them. Durable source snapshots let
    the same run resume without fetching those pages again. Pending or invalid
    agent responses stop this phase before any database writes.

    Args:
        cursor: DB cursor
        connection: DB connection
        candidates: list of (ce_id, name, url, website_id) from
            db.get_detail_crawl_candidates()
        num_workers: max concurrent crawl workers
        extraction_dir: run workspace holding durable detail-page snapshots

    Returns number of events successfully updated.
    """
    import extractor  # Local import to avoid circular dependency with extractor→processor
    import agent_extraction
    from dblock import write_lock

    if extraction_dir is None:
        extraction_dir = agent_extraction.work_dir()

    print(f"\n  Crawling details for {len(candidates)} event(s) with missing descriptions...")

    connection.commit()  # Refresh the read snapshot before capturing identities.
    candidate_identities = _detail_candidate_identities(cursor, candidates)
    session_evidence = _detail_session_evidence(cursor, candidates)

    # Load per-website crawl + browser settings
    website_ids = {ws_id for _, _, _, ws_id in candidates}
    website_settings = db.get_website_crawl_settings(cursor, website_ids)

    # Load tag processing context
    tag_context = load_tag_context(cursor)
    websites_map = build_websites_map(cursor)

    # Location map for re-resolving location_id when a detail page supplies a
    # different (usually cleaner) venue name than the listing page did.
    locations_map = build_locations_map(cursor)

    # Build crawl configs per website (once each)
    crawl_configs = {
        ws_id: crawler.build_event_crawl_config(ws)
        for ws_id, ws in website_settings.items()
    }

    # Replay snapshots first; a fully cached resume never starts a browser.
    cached_events = []
    events_by_website = {}
    for event_tuple in candidates:
        ws_id = event_tuple[3]
        source_path = _detail_source_path(
            extraction_dir, event_tuple, website_settings.get(ws_id, {}))
        if source_path.exists():
            snapshot = json.loads(source_path.read_text(encoding='utf-8'))
            if snapshot.get('candidate_identity') != candidate_identities[event_tuple[0]]:
                raise ValueError(
                    f'Saved detail event {event_tuple[0]} changed during agent extraction; start a fresh run')
            cached_events.append((event_tuple, snapshot['content']))
        else:
            events_by_website.setdefault(ws_id, []).append(event_tuple)

    # Group websites by browser settings so each group shares a browser instance
    browser_batches = {}  # browser_key -> [ws_id, ...]
    for ws_id in events_by_website:
        key = crawler.get_browser_key(website_settings.get(ws_id, {}))
        browser_batches.setdefault(key, []).append(ws_id)

    # Phase 1: Crawl + extract with per-website sequential, cross-website parallel
    semaphore = asyncio.Semaphore(num_workers)
    results = []  # list of (ce_id, name, data) for successful extractions
    pending = []
    errors = []

    attempted_ids = []  # Only finalized fetch/extraction attempts consume retries.

    # Stall detection: each completed crawl bumps the heartbeat, and
    # crawler.gather_with_watchdog aborts a batch that makes no progress,
    # so a systemic hang (e.g. a wedged browser) fails fast instead of sitting
    # idle for hours. Individual hung pages are already bounded by the
    # per-crawl timeout in crawler.crawl_event_url(); this is the safety net
    # for failures that escape it.
    EXTRACT_TIMEOUT = 120  # ceiling for reading/validating a local agent response
    heartbeat = {'last': time.monotonic(), 'done': 0}
    total_candidates = len(candidates)

    async def extract_details(event_tuple, content):
        ce_id, name, url, ws_id = event_tuple
        if not content:
            attempted_ids.append(ce_id)
            return
        site_notes = website_settings.get(ws_id, {}).get('notes', '') or ''
        try:
            data = await asyncio.wait_for(
                extractor.extract_single_event(
                    name, content, notes=site_notes, url=url),
                timeout=EXTRACT_TIMEOUT,
            )
            if not (data or {}).get('description'):
                # Prose-less text: the description may be printed on a flyer.
                data = await _detail_flyer_pass(name, content, site_notes, url) or data
        except agent_extraction.AgentExtractionPending as exc:
            pending.append(exc)
            return
        if data:
            results.append((ce_id, name, data))
        attempted_ids.append(ce_id)

    async def _detail_flyer_pass(name, content, site_notes, url):
        """Re-ask with the page's content images (extractor.select_detail_images).

        Image downloads are best effort here: the text pass already gave this
        page's usable answer, so a missing flyer keeps it rather than failing
        the phase."""
        image_urls = extractor.select_detail_images(content, url)
        if not image_urls:
            return None
        try:
            images, _count = await extractor.prepare_image_parts(image_urls)
        except extractor.ExtractionCallFailure as exc:
            print(f"    - Flyer pass skipped for {name}: {exc}")
            return None
        if not images:
            return None
        return await asyncio.wait_for(
            extractor.extract_single_event(
                name, content, notes=site_notes, url=url, images=images),
            timeout=EXTRACT_TIMEOUT,
        )

    cached_outcomes = await asyncio.gather(
        *(extract_details(event_tuple, content)
          for event_tuple, content in cached_events),
        return_exceptions=True,
    )
    errors.extend(outcome for outcome in cached_outcomes
                  if isinstance(outcome, BaseException))

    async def process_website(web_crawler, ws_id):
        """Process all events for one website sequentially.

        Saves every fetched source before extraction, so a paused or failed
        batch can replay completed fetches on the next run.
        """
        crawl_config = crawl_configs.get(ws_id, crawler.build_event_crawl_config({}))
        for event_tuple in events_by_website[ws_id]:
            ce_id, name, url, _ = event_tuple
            async with semaphore:
                content = await crawler.crawl_event_url(
                    web_crawler, url, crawl_config,
                    user_agent=website_settings.get(ws_id, {}).get('user_agent'),
                    headed=bool(website_settings.get(ws_id, {}).get('headed')),
                    use_stealth=bool(website_settings.get(ws_id, {}).get('use_stealth')),
                    expected_session=session_evidence[ce_id])
                heartbeat['last'] = time.monotonic()
                heartbeat['done'] += 1
                _save_detail_source(_detail_source_path(
                    extraction_dir, event_tuple, website_settings.get(ws_id, {})),
                    content, candidate_identities[ce_id])
                try:
                    await extract_details(event_tuple, content)
                except Exception as exc:
                    # Keep preparing other jobs, then fail the whole phase.
                    errors.append(exc)

    async def process_website_isolated(web_crawler, ws_id):
        """One browser context per website for its detail pages (BL121).

        Same-origin sibling sites (two theatres of one chain) would otherwise
        share cookies/localStorage and per-session rate budgets here too. The
        context is created on the site's first fetch; crawl4ai's own LRU cap
        closes idle ones while many sites wait on the semaphore.
        """
        async with crawler.site_browser_context(web_crawler, f'detail-w{ws_id}'):
            await process_website(web_crawler, ws_id)

    def on_stall(idle):
        print(
            f"  ⚠️ WATCHDOG: detail crawl stalled — no progress for "
            f"{int(idle)}s ({heartbeat['done']}/{total_candidates} crawled). "
            f"Killing wedged browser and pausing Step 5 with saved sources."
        )
        _kill_crawl_browsers()

    for (text_mode, light_mode, use_stealth, headed, user_agent), ws_ids in browser_batches.items():
        if len(browser_batches) > 1:
            stealth_str = ", stealth" if use_stealth else ""
            headed_str = ", headed" if headed and not use_stealth else ""
            ua_str = ", custom UA" if user_agent else ""
            event_count = sum(len(events_by_website[ws_id]) for ws_id in ws_ids)
            print(f"    Browser batch: text={text_mode}{stealth_str}{headed_str}{ua_str} ({len(ws_ids)} sites, {event_count} events)")

        browser_config = crawler.get_browser_config(
            text_mode=text_mode, light_mode=light_mode,
            use_stealth=use_stealth, headed=headed, user_agent=user_agent,
        )
        try:
            async with managed_crawler(browser_config) as web_crawler:
                try:
                    outcomes = await crawler.gather_with_watchdog(
                        [process_website_isolated(web_crawler, ws_id) for ws_id in ws_ids],
                        idle_seconds=lambda: time.monotonic() - heartbeat['last'],
                        on_stall=on_stall)
                    errors.extend(outcome for outcome in outcomes
                                  if isinstance(outcome, BaseException))
                except (crawler.CrawlStalled, asyncio.CancelledError):
                    # Saved sources survive the watchdog; defer all DB writes.
                    print("  Detail crawl batch aborted; fetched sources are saved for resume.")
                    errors.append(RuntimeError('Detail crawl batch stalled; resume this run'))
        except Exception as e:
            # managed_crawler bounds startup/teardown (and SIGKILLs a wedged
            # browser); this catches a re-raised startup failure so remaining
            # batches still run.
            print(f"  Detail crawl batch error ({type(e).__name__}: {e}); continuing with remaining batches.")
            errors.append(e)

    # Never classify waiting/invalid extraction as completed or consume its
    # retry budget. All other source pages have still been saved and queued.
    if errors:
        raise errors[0]
    if pending:
        print(f"  Waiting for agent responses for {len(pending)} detail page(s).")
        raise pending[0]

    # Phase 2: Apply DB updates sequentially under the shared writer lock.
    enriched = 0
    location_warnings = 0
    with write_lock(connection):
        connection.commit()  # Discard the pre-lock read snapshot, not a pending write.
        if _detail_candidate_identities(cursor, candidates) != candidate_identities:
            raise ValueError('Detail events changed before applying agent responses; start a fresh run')
        website_by_event = {ce_id: ws_id for ce_id, _, _, ws_id in candidates}
        for ce_id, name, data in results:
            location_warnings += bool(apply_crawled_details(
                cursor, connection, ce_id, data, tag_context, locations_map=locations_map,
                event_name=name, default_tags=websites_map.get(website_by_event[ce_id])))
            enriched += 1
            location_info = f" @ {data['location']}" if data.get('location') else ""
            print(f"    + {name}{location_info}: {(data.get('description') or '(no description; kept existing)')[:80]}...")
        if attempted_ids:
            placeholders = ','.join(['%s'] * len(attempted_ids))
            cursor.execute(
                f"UPDATE crawl_events SET detail_crawl_attempts = detail_crawl_attempts + 1 "
                f"WHERE id IN ({placeholders})",
                attempted_ids,
            )
            connection.commit()

    print(f"  Detail-crawled {enriched}/{len(candidates)} events")
    if location_warnings:
        print(f"  ⚠️ {location_warnings} unresolved detail location change(s); "
              "retained original pins/text; see detail_location_unresolved rejections")
    return enriched
