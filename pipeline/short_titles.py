"""Shorter versions of an event's title, each one readable by itself.

The map shows the longest version that fits beside the marker (Utils.titleVersions in
src/js/core/utils.js), and cuts the shortest one with "…" when none does.
They are worked out at export time from the current name, so they never go stale
and see what a single event does not show: its venue, and which words its site
puts before every title.
"""
import functools
import re
from collections import defaultdict

import city_config

# The lengths the map works with: the longest label it draws, and one that it never cuts
# (the first and last of TITLE_LENGTHS in utils.js, + MIN_SAVINGS).
LONGEST_LABEL, NEVER_CUT = 59, 25
MIN_SAVINGS = 3
# So many different titles after the same words, at one site, make those words a series.
SERIES_SIZE = 3

_FILLER = set('the of and at in a an for to on by with from or'.split())
# Words that say what kind of thing it is, when, or for whom, not which one.
_KIND = set("""event events program programs programme class classes course courses workshop workshops talk talks
lecture lectures seminar webinar author book books club movie movies film films cinema matinee screening screenings
concert show shows party live music open mic trivia karaoke bingo jazz comedy dance dancing yoga art arts craft crafts
storytime story time tour tours exhibition exhibitions exhibit gallery experience festival fest series meeting group
session sessions set part vol volume performance presents presented residency celebration conversation discussion
reading meetup social game games play make making create creating build cooking drawing painting duo trio education ed
continuing special annual anniversary edition library center community support help host hosted
theme themed new year year's years eve nye holiday
teen teens tween tweens kids adult adults family families children children's ages age grades grade level beginner
beginners intermediate advanced virtual online person hybrid free drop-in bar entry admission ticket tickets
registration rsvp required only tba""".split())
_WHEN_WORDS = set("""night nights day days morning mornings afternoon afternoons evening evenings early late noon
midnight weekend weekly daily monthly monday tuesday wednesday thursday friday saturday sunday mondays tuesdays
wednesdays thursdays fridays saturdays sundays january february march april may june july august september october
november december jan feb mar apr jun jul aug sep sept oct nov dec winter spring summer fall autumn""".split())
_KIND |= _WHEN_WORDS
_NUMBER = re.compile(r"'?\d[\d:.,/]*(?:st|nd|rd|th|am|pm|s)?|[ivx]+")
# A head that ends in one of these is a series, whatever follows the colon is this one.
_SERIES_HEAD = re.compile(
    r"\b(?:club|society|series|matinee|movies?|films?|cinema|program(?:me)?|workshops?|class(?:es)?|courses?|talks?|lectures?"
    r"|screenings?|story ?time|discussion|ed|education|crafts?|teens?|tweens?|kids|adults?|famil(?:y|ies)|nights?|lab"
    r"|seminar|webinar|toolkit|presents|festival|fest|exhibition|residency|(?:sun|mon|tues|wednes|thurs|fri|satur)days?)"
    r"(?:\s+(?:[ivx]+|\d+))?[!.]?$", re.I)

_MONTH = (r'(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sept?(?:ember)?'
          r'|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)')
_DATE = rf'(?:{_MONTH}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?(?!\d)(?:,?\s+20\d\d)?|\d{{1,2}}/\d{{1,2}}/(?:20)?\d\d)'
_CLOCK = r'\d{1,2}(?::\d\d)?\s*[ap]\.?m\b\.?'
_TIME = rf'(?:\d{{1,2}}(?::\d\d)?\s*(?:[ap]m)?\s*[-–]\s*)?{_CLOCK}'
_WEEKDAY = r'(?:Mon|Tues?|Wed(?:nes)?|Thu(?:rs)?|Fri|Sat(?:ur)?|Sun)(?:day)?s?'
_WHEN_AT_END = re.compile(rf'(?:[\s,|@–—-]+(?:{_DATE}|{_TIME}|{_WEEKDAY}(?=[\s,|–—-]+(?:{_DATE}|{_TIME}))))+[\s,|–—-]*$', re.I)
_WHEN_INSIDE = re.compile(rf'\s+(?:@\s*)?(?:{_DATE}|{_TIME})(?=\s)', re.I)

_SEPARATOR = r'\s*:\s+|\s+[|•·]\s*|\s+[–—-]\s+|\s*—\s*'
_BRACKET_OR_SEPARATOR = re.compile(rf'[(\[]|[)\]]|{_SEPARATOR}')
_BRACKETS = re.compile(r'\s*(?:\((?:[^()]|\([^()]*\))*\)|\[[^\[\]]*\])(?=[\s,.:;!?|]|$)')
_SPECIAL_DAY = re.compile(r"\b(?:eve|nye)$", re.I)
_LINEUP = re.compile(r'\s(?://|/|•|·)\s')
_AT = re.compile(r'\s+(?:live\s+)?(?:at|@)\s+', re.I)
_AFTER_VENUE = re.compile(rf'{_SEPARATOR}|\s*[(\[]')
_WITH = re.compile(r'\s+(?:with|w/|feat\.?|featuring|ft\.?|hosted by|led by|presented by)\s+', re.I)
_QUOTED = re.compile(r'[“"‘\'].+[”"’\'][!.]?')


def _words(text):
    return re.findall(r"[\w'-]+", (text or '').lower().replace('’', "'"))


@functools.lru_cache(maxsize=1)
def _city_words():
    names = (city_config.city_name(), city_config.city_short(), city_config.region_tag_token())
    return {word for name in names for word in _words(name)}


@functools.lru_cache(maxsize=1)
def _areas():
    return {area.lower() for area in (*city_config.geotags(), *city_config.city_area_tokens(),
                                      *city_config.borough_tokens())}


def _content(text):
    return [w for w in _words(text) if w not in _FILLER and w not in _city_words()]


def _specific(text):
    """The words that tell this event from others of its kind."""
    return [w for w in _content(text) if w not in _KIND and not _NUMBER.fullmatch(w)]


def _only_when(text):
    return all(w in _WHEN_WORDS or _NUMBER.fullmatch(w) for w in _content(text))


def _is_area(text):
    parts = [part.strip().lower() for part in text.split(',')]
    return parts[0] in _areas() and all(part in _areas() or len(part) == 2 for part in parts[1:])


def _tidy(text):
    text = re.sub(r'^[\s,.:;&/|+–—-]+(?=\w)|(?:[\s,:;&/|–—-]|(?<=\s)\+)+$', '', text)
    return re.sub(r'\s+', ' ', text).strip()


def _is_whole(text):
    return text.count('(') == text.count(')') and text.count('[') == text.count(']')


def _split(title):
    """(head, separator, tail) at the first separator outside brackets, or None."""
    depth = 0
    for mark in _BRACKET_OR_SEPARATOR.finditer(title):
        if mark[0] in ('(', '['):
            depth += 1
        elif mark[0] in (')', ']'):
            depth = max(0, depth - 1)
        elif not depth:
            head, tail = title[:mark.start()].strip(), title[mark.end():].strip()
            is_range = head[-1:].isdigit() and tail[:1].isdigit()  # 2026 - 2027
            if head and tail and not is_range:
                return head, mark[0].strip(), tail
    return None


def _head_key(head):
    return ' '.join(w for w in _content(head) if not _NUMBER.fullmatch(w))


def series_heads(rows):
    """{website_id: heads that stand before SERIES_SIZE or more different titles}.

    rows: (website_id, event name) of every event, past ones too: a library's monthly
    "Parent Toolkit: …" has one date ahead and a year of them behind.
    """
    tails = defaultdict(set)
    for website_id, name in rows:
        parts = _split(name or '')
        if parts and _content(parts[2]):
            tails[website_id, _head_key(parts[0])].add(_head_key(parts[2]))
    heads = defaultdict(set)
    for (website_id, head), titles in tails.items():
        if head and len(titles) >= SERIES_SIZE:
            heads[website_id].add(head)
    return heads


class _Shortener:
    def __init__(self, venue, address, series):
        self.venue = set(_content(venue))
        self.place = self.venue | set(_content(address))
        self.series = series

    def _is_venue(self, phrase):
        words = set(_content(phrase))
        return bool(words) and len(words & self.venue) * 2 >= len(words)

    def _says(self, text):
        """Whether the text names something beyond a kind, a date and the place itself."""
        text = _WHEN_AT_END.sub('', f' {text}')
        return not _is_area(text.strip()) and bool(set(_specific(text)) - self.place)

    def without_brackets(self, title):
        return _BRACKETS.sub('', title)

    def without_when(self, title):
        return _WHEN_INSIDE.sub('', _WHEN_AT_END.sub('', title))

    def without_venue(self, title):
        for at in reversed(list(_AT.finditer(title))):
            rest = title[at.end():]
            end = _AFTER_VENUE.search(rest)
            stop = end.start() if end else len(rest)
            if self._is_venue(rest[:stop]):
                return title[:at.start()] + rest[stop:]
        return title

    def main_part(self, title):
        """Of "head: tail", the half that names the event; both when that is unclear."""
        parts = None if _LINEUP.search(title) else _split(title)
        if not parts:
            return title
        head, separator, tail = parts
        is_series = _head_key(head) in self.series
        if separator in (':', '|'):
            is_series = is_series or bool(_SERIES_HEAD.search(self.without_people(head)) or _QUOTED.fullmatch(tail))
        elif _SPECIAL_DAY.search(head):
            return head
        if is_series or not self._says(head):
            if self._says(tail):
                return tail
            return head if self._says(head) or self._is_venue(tail) or _is_area(tail) else title
        # One word before a colon ("Obsessions: Writing Toward What Haunts You") says too little.
        return title if separator == ':' and len(_content(head)) < 2 and self._says(tail) else head

    def without_people(self, title):
        cut = _WITH.search(title)
        left = title[:cut.start()] if cut else ''
        # What is left has to stand alone: not "PACE: People" with Arthritis Can Exercise.
        last = re.split(_SEPARATOR, left)[-1]
        return left if _specific(last) and len(_content(last)) > 1 else title


def short_titles(name, venue='', address='', series=frozenset()):
    """Ever shorter versions of a name, without the name itself; [] when it always fits.

    venue: every name the event's place goes by. series: the site's series_heads().
    """
    title = _tidy(name or '')
    shortener = _Shortener(venue, address, series)
    versions = [title]
    for shorten in (shortener.without_brackets, shortener.without_when, shortener.without_venue,
                    shortener.main_part, shortener.without_people, shortener.main_part):
        if len(title) <= NEVER_CUT:
            break
        shorter = _tidy(shorten(title))
        if len(shorter) < 3 or len(shorter) >= len(title) or not _is_whole(shorter) or _only_when(shorter):
            continue
        title = shorter
        if len(versions[-1]) - len(title) > MIN_SAVINGS:
            versions.append(title)
    # The last one is what the map cuts, so it counts even when it is too long to draw.
    return [version for version in versions[1:] if len(version) <= LONGEST_LABEL or version == versions[-1]]
