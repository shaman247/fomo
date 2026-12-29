"""Small name-identity guards shared by source grouping and canonical matching."""
import functools
import re
from datetime import date
import unicodedata


_COMEDY_LEVEL = re.compile(
    r'\b(?:musical\s+improv|improv|sketch|stand[ -]?up|clown)\s*:?\s*level\s+\d+\b', re.I)
_CLASS_SHOW = re.compile(r'\bclass\s+show\b', re.I)


def class_show_identity_mismatch(left, right):
    """Keep an explicitly billed class show apart from its course/other teacher.

    Restrict the course side to a numbered comedy curriculum with an explicit
    instructor credit. Bare show titles and missing teacher names are unknown.
    Shared teacher-name tokens allow spelling/short-name variants to survive.
    """
    shows = [bool(_CLASS_SHOW.search(n)) for n in (left, right)]
    if shows[0] != shows[1]:
        course, show = (right, left) if shows[0] else (left, right)
        if (_COMEDY_LEVEL.search(course) and _COMEDY_LEVEL.search(show)
                and re.search(r'\b(?:w/|with\s+)\s*\w', course, re.I)):
            return True
        # An unnumbered named course can still explicitly identify its public
        # show: "Program w/ Teacher Name" vs "Teacher Name's Program Class Show".
        # Require the complete title AND credit, not a generic shared topic.
        def words(value):
            value = re.sub(r"['’]s\b", '', value.casefold())
            value = re.sub(r'\([^)]*\)|\[[^]]*\]', '', value)
            return re.findall(r'[^\W\d_]+', value)
        credit = re.split(r'\b(?:w/|with\s+)\s*', course, maxsplit=1, flags=re.I)
        if len(credit) != 2:
            return False
        title, teacher = map(words, credit)
        show_words = words(_CLASS_SHOW.sub('', show))
        return (len(title) >= 3 and 2 <= len(teacher) <= 4
                and sorted(title + teacher) == sorted(show_words))
    if not all(shows):
        return False

    def teacher(name):
        suffix = name[_CLASS_SHOW.search(name).end():].strip()
        name = re.sub(r'^\s*class\s+show\s*:\s*', '', name, flags=re.I)
        course = _COMEDY_LEVEL.search(name)
        if not course:
            return set()
        prefix = name[:course.start()].strip()
        credit = prefix or re.sub(r'^(?:w/|with)\s*', '', suffix, flags=re.I)
        credit = re.sub(r"['’]s?$", '', credit.strip())
        credit = re.split(r'[,()]', credit.lstrip('('), maxsplit=1)[0].strip()
        words = re.findall(r'[^\W\d_]+', credit.casefold())
        if not 2 <= len(words) <= 4 or any(w in {
                'class', 'section', 'show', 'monday', 'tuesday', 'wednesday',
                'thursday', 'friday', 'saturday', 'sunday'} for w in words):
            return set()
        return set(words)

    a, b = teacher(left), teacher(right)
    return bool(a and b and a.isdisjoint(b))


_COPIED_CARD = re.compile(r'^\s*copy\s+of\s+\S', re.I)


def copied_card_mismatch(left, right):
    """A "Copy of <title>" card is its own listing, never a date of <title>.

    Venues duplicate a calendar card and forget to rename it (Gladys w994,
    BL47). Exactly one side being a copy keeps the two apart; two copies
    are judged like any other pair. Mirrors merger.copied_card_differs, which
    never saw the copy because in-crawl grouping had already folded it in.
    """
    return bool(_COPIED_CARD.match(left or '')) != bool(_COPIED_CARD.match(right or ''))


def conversation_subject_mismatch(left, right):
    """A generic conversation label cannot merge unrelated named speakers.

    Only explicit ``In Conversation: ...`` / ``In Conversation with ...``
    labels qualify. Overlapping names remain compatible: an expanded guest
    list alone does not establish a separate event.
    """
    def subject(name):
        match = re.fullmatch(r'in\s+conversation(?:\s*[:–—]\s*|\s+with\s+)(.+)',
                             name.strip(), re.I)
        if not match:
            return None
        value = unicodedata.normalize('NFKD', match[1].casefold())
        value = ''.join(c for c in value if not unicodedata.combining(c))
        return set(re.findall(r'\w+', value)) - {'and', 'with'}

    a, b = subject(left), subject(right)
    if a and b:
        return len(a) >= 2 and len(b) >= 2 and a.isdisjoint(b)
    return bool((a and right.strip().casefold() == 'in conversation')
                or (b and left.strip().casefold() == 'in conversation'))


def named_sub_event_mismatch(left, right):
    """An explicitly labelled satellite is not its parent event.

    Require a title separator and a specific gathering label. Bare words such
    as opening, preview or tour can describe the parent itself and are not
    sufficient. Two spellings of the same reception/tour remain compatible.
    """
    def normalize(value):
        words = re.findall(r'\w+', value.casefold())
        # Older canonical titles may append the generic format to the title.
        # Keep that spelling from hiding an otherwise explicit satellite.
        if len(words) > 1 and words[-1] in {'exhibition', 'exhibit'}:
            words.pop()
        return ' '.join(words)

    def parts(name):
        split = re.split(r'\s*[:–—]\s*|\s+-\s+', name)
        if len(split) != 2:
            return None
        for base, qualifier in (split, split[::-1]):
            kind = normalize(qualifier)
            if re.fullmatch(r'(?:(?:opening|closing|artist|artists) )?reception', kind):
                return normalize(base), 'reception'
            if re.fullmatch(r'(?:curator|curatorial|artist|artists|gallery) (?:led )?(?:walk through|walkthrough|tour)', kind):
                return normalize(base), 'tour'
            if re.fullmatch(r'(?:curator|curatorial|artist|artists|gallery) talk', kind):
                return normalize(base), 'talk'
            if re.fullmatch(r'\w+(?: \w+)* workshop', kind):
                return normalize(base), kind
        return None

    a, b = parts(left), parts(right)
    if a and b:
        return a[0] == b[0] and a[1] != b[1]
    return bool((a and a[0] == normalize(right))
                or (b and b[0] == normalize(left)))


_SUBTITLE_BREAK_RE = re.compile(r'\s*[:–—|]\s+|\s+-\s+')


def days_and_runs(slots):
    """({single day}, [(first, last)]) of (start, start_time, end, ...) slots.

    A run covers several days. A timed slot that ends the next day is one night.
    """
    days, runs = set(), []
    for start, start_time, end, *_ in slots:
        try:
            first = date.fromisoformat(str(start))
        except ValueError:
            continue
        try:
            last = date.fromisoformat(str(end))
        except ValueError:
            last = first
        if (last - first).days >= (2 if start_time else 1):
            runs.append((first, last))
        else:
            days.add(first)
    return days, runs


def named_run_beside_series(left, left_slots, right, right_slots):
    """"<series>: <named run>" is not one more date of "<series>".

    A club lists its weekly residency as single dates and, on the same ticket
    page, the residency's anniversary week as one run with its own billing.
    The titles contain each other and the page is shared, so only the dates
    tell them apart: the subtitled title has a run of several days, the bare
    one has single days only, and at least one of those lies outside the run.
    When every bare day lies inside it, the two may be one engagement listed
    twice. The reverse shape (a bare exhibition and its reception) is not
    judged here. Slots are (start, start_time, end, ...) with ISO dates.
    """
    def normalize(value):
        return ' '.join(re.findall(r'\w+', value.casefold()))

    for run, run_slots, series, series_slots in (
            (left, left_slots, right, right_slots), (right, right_slots, left, left_slots)):
        head = normalize(series)
        if not head or not any(normalize(run[:cut.start()]) == head
                               for cut in _SUBTITLE_BREAK_RE.finditer(run)):
            continue
        runs = days_and_runs(run_slots)[1]
        days, series_runs = days_and_runs(series_slots)
        return bool(runs) and not series_runs and any(
            not any(first <= day <= last for first, last in runs) for day in days)
    return False


def library_program_variant_mismatch(left, right):
    """A recurring strand's named book, film or craft identifies its session.

    Compare the raw subject, before stop-word filtering: a film called ``It``
    must not become an empty subject and match every Film Friday screening.
    """
    pattern = r'^(film\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)\s+(?:matinee|book\s+club)|great\s+books\s+discussion\s+group|teen\s+night)\s*[:–—-]\s*(.+)$'
    def parts(name):
        match = re.match(pattern, name.strip(), re.I)
        if not match:
            return None
        subject = re.sub(r'\s*\((?:19|20)\d{2}\)\s*$', '', match[2])
        return tuple(' '.join(re.findall(r'\w+', text.casefold())) for text in (match[1], subject))
    a, b = parts(left), parts(right)
    # A legacy weekday book-club umbrella must not become a bridge between
    # separately named monthly books when each incoming row matches it.
    for named, other in ((a, right), (b, left)):
        if (named and named[0].endswith(' book club')
                and named[0] == ' '.join(re.findall(r'\w+', other.casefold()))):
            return True
    return bool(a and b and a[0] == b[0] and a[1] != b[1])


def game_program_variant_mismatch(left, right):
    """A gaming series' pipe-delimited game/set is identity, not decoration.

    E.g. ``RPG Night | Delta Green`` cannot donate its dates to ``RPG Night``
    or ``RPG Night | Brindlewood Bay``. Restrict this to gaming-series heads;
    ordinary fuller book/show titles keep their existing matching behavior.
    """
    def normalize(value):
        value = unicodedata.normalize('NFKD', value.casefold())
        return ' '.join(re.findall(r'\w+', ''.join(c for c in value if not unicodedata.combining(c))))

    head1, separator1, subject1 = left.partition('|')
    head2, separator2, subject2 = right.partition('|')
    if not (separator1 or separator2):
        return False
    # A one- or two-word billing qualifier on the head ("RPG SideQuest
    # Spotlight | Mindpaths") is still the same series head: Twenty Sided
    # w1030 (cr 142785) lists the generic "RPG SideQuest" and its named
    # Spotlight sessions on one product URL, and the substring branch folded
    # "Spotlight | Mindpaths" into the generic card (event 260934 archived).
    words1, words2 = normalize(head1).split(), normalize(head2).split()
    short_head, long_head = sorted((words1, words2), key=len)
    if (long_head[:len(short_head)] != short_head
            or len(long_head) - len(short_head) > 2):
        return False
    if not re.search(r'\b(?:rpg|role[ -]?playing|mtg|magic the gathering|game night)\b',
                     ' '.join(short_head), re.I):
        return False
    # A GM credit ("Mindpaths w/ Smitha Nagar") does not rename the game.
    def game(subject):
        return normalize(re.sub(r'\s+(?:w/|with\s)\s*.*$', '', subject, flags=re.I))
    return game(subject1) != game(subject2)


def participatory_program_variant_mismatch(left, right):
    """Keep an explicitly different activity from its similarly named sibling.

    These checks use the activity words before generic title normalization can
    reduce both equipment classes to "BUS / Basic Use and Safety". They do not
    infer a distinction from different dates or missing audience information.
    """
    def normalized(name):
        return ' '.join(re.findall(r'\w+', unicodedata.normalize('NFKC', name).casefold()))

    a, b = normalized(left), normalized(right)
    for jam, parent in ((a, b), (b, a)):
        if len(parent.split()) >= 2 and jam == parent + ' jam':
            return True

    def language(name):
        match = re.fullmatch(
            r'(.+ language) (for families|readiness for pre\s?school)(.*)', name)
        return match.groups() if match else None

    la, lb = language(a), language(b)
    if la and lb and la[0] == lb[0] and la[2] == lb[2] and la[1] != lb[1]:
        return True

    def equipment(name):
        match = re.match(r'^(3d print(?:er|ing)|laser cut(?:ter|ting))\b', name)
        if not match:
            return None
        # Require a class label or a bare equipment activity, not a general
        # lecture mentioning both tools later in its title.
        rest = name[match.end():].strip()
        if rest not in ('', 'bus', 'basic use and safety', 'bus basic use and safety'):
            return None
        return 'printer' if match[1].startswith('3d') else 'laser'

    ea, eb = equipment(a), equipment(b)
    return bool(ea and eb and ea != eb)


# Chinese names the family, so it stays compatible with either of its
# varieties; Mandarin and Cantonese tours are separate sessions.
_LANGUAGE_KEYS = {
    'chinese': {'mandarin', 'cantonese'},
    'espanol': {'spanish'}, 'castellano': {'spanish'},
    'creole': {'haitian'}, 'kreyol': {'haitian'},
    'filipino': {'tagalog'}, 'persian': {'farsi'}, 'bangla': {'bengali'},
    **{word: {word} for word in (
        'mandarin', 'cantonese', 'english', 'spanish', 'haitian', 'korean',
        'japanese', 'french', 'russian', 'italian', 'german', 'portuguese',
        'arabic', 'hindi', 'bengali', 'urdu', 'polish', 'yiddish', 'hebrew',
        'greek', 'tagalog', 'vietnamese', 'ukrainian', 'turkish', 'farsi', 'asl')},
}
_SUBTITLE_LANGUAGE = re.compile(
    r'\b\w+\s+(?:sub(?:s|bed|titles?|titled)?|captions?|captioned)\b')


@functools.lru_cache(maxsize=131072)
def _named_languages(name):
    value = unicodedata.normalize('NFKD', (name or '').casefold())
    value = ''.join(c for c in value if not unicodedata.combining(c))
    words = re.findall(r'[a-z]+', _SUBTITLE_LANGUAGE.sub(' ', value))
    if {'bilingual', 'multilingual'} & set(words):
        return frozenset()
    languages = set().union(*(_LANGUAGE_KEYS.get(word, ()) for word in words))
    # Interpretation is offered beside the spoken language, not instead of it.
    return frozenset(languages - {'asl'} or languages)


def language_variant_mismatch(left, right):
    """The same program offered in two languages is two listings.

    "Saturday Guided Tours in English Language" and "... in Mandarin Chinese
    Language" share every other word, which is just what the containment tiers
    accept. Fires only when both names name a language and share none; a
    bilingual title fits either, and the language of the subtitles says nothing
    (dubbed against subtitled is merger._screening_versions_differ).
    """
    a, b = _named_languages(left), _named_languages(right)
    return bool(a and b and a.isdisjoint(b))
