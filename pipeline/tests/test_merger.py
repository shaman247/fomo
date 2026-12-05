"""Tests for merger.py deduplication utilities."""

import inspect
import re
import unittest
import sys
import os
from datetime import date

# Add parent directory to path for imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import merger
from merger import normalize_name_for_dedup, normalize_time_for_dedup, stem_word, get_significant_words, are_names_similar, is_false_positive, extract_core_title

# Test cases for normalize_name_for_dedup: (input, expected_output)
NORMALIZE_TEST_CASES = [
    # Basic lowercasing and whitespace normalization
    ("Hello World", "hello world"),
    ("  Multiple   Spaces  ", "multiple spaces"),

    # Punctuation removal
    ("Event - With Dashes", "event with dashes"),

    # Apostrophes are DELETED, not spaced, so a possessive matches the
    # apostrophe-less spelling of the same title. This case previously expected
    # "what s happening" — changed deliberately when the possessive-mismatch bug
    # was fixed (sources disagree about apostrophes on the same event name).
    ("What's Happening?", "whats happening"),
    ("Hell's Kitchen", "hells kitchen"),
    ("Hells Kitchen", "hells kitchen"),
    ("Women's Day", "womens day"),
    ("Womens Day", "womens day"),
    # Curly apostrophe (U+2019) — what most CMSes emit — normalizes identically
    ("Kid’s Crafternoon", "kids crafternoon"),
    ("Kids Crafternoon", "kids crafternoon"),
    # Plural possessive
    ("Writers' Circle", "writers circle"),
    ("Writer's Circle", "writers circle"),
    # Contractions were already fine and must stay that way
    ("Rock 'n' Roll", "rock n roll"),
    ("Rock n Roll", "rock n roll"),
    # An apostrophe must not glue two real words together
    ("Alice/Bob", "alice bob"),

    # Underscore removal
    ("Event_Name", "eventname"),

    # Accent/diacritic removal
    ("Stéphane Wrembel", "stephane wrembel"),
    ("Café Concert", "cafe concert"),
    ("Zürich Festival", "zurich festival"),
    ("Naïve Art Show", "naive art show"),

    # Combined cases
    ("Café_Night - Live Músic!", "cafenight live music"),
]

# Test cases for stem_word: (input, expected_output)
STEM_TEST_CASES = [
    # -ency/-ence variations
    ("residency", "residenc"),
    ("residence", "residenc"),
    ("emergency", "emergenc"),  # ency -> enc

    # -ing removal
    ("running", "runn"),
    ("singing", "sing"),

    # -tion/-sion
    ("creation", "creat"),
    ("decision", "decis"),

    # -ies -> -y
    ("stories", "story"),
    ("parties", "party"),

    # -es removal
    ("boxes", "box"),
    ("classes", "class"),

    # -s removal
    ("cats", "cat"),
    ("events", "event"),

    # Words too short for suffix removal
    ("is", "is"),
    ("as", "as"),
    ("yes", "yes"),

    # No suffix match
    ("hello", "hello"),
    ("world", "world"),
]

# Test cases for extract_core_title: (input, expected_output)
CORE_TITLE_TEST_CASES = [
    # Presenter prefixes
    ("Manhattan Theatre Club Presents The Monsters", "The Monsters"),
    ("Lincoln Center Presents: Jazz at Midnight", "Jazz at Midnight"),
    ("BAM Productions: Dance Performance", "Dance Performance"),
    ("Hosted by John Smith: Comedy Night", "Comedy Night"),

    # Subtitles after colon
    ("The Monsters: a Sibling Love Story", "The Monsters"),
    ("Hamilton: An American Musical", "Hamilton"),
    ("Star Wars: A New Hope", "Star Wars"),

    # No changes needed
    ("The Monsters", "The Monsters"),
    ("Jazz Concert", "Jazz Concert"),

    # Short title before colon - keep full name
    ("Q&A: Discussion Panel", "Q&A: Discussion Panel"),

    # Generic delivery/category prefixes — keep full name so the subtitle isn't
    # collapsed to a high-collision substring (e.g. "online" matching every
    # event whose name contains the word "online").
    ("Online: Nothing Stands Alone", "Online: Nothing Stands Alone"),
    ("Virtual: Yoga Class", "Virtual: Yoga Class"),
    ("Workshop: Photography 101", "Workshop: Photography 101"),

    # "In-Person:" / "In Person:" is NYPL's and BPL's house prefix — a delivery
    # mode, never a title. Collapsing it handed the containment tiers the core
    # "In-Person", which matched every other library program sharing the prefix
    # and fused unrelated classes into one event (regression 2026-08-17).
    ("In-Person: Searching Bloomberg: One-on-One", "In-Person: Searching Bloomberg: One-on-One"),
    ("In Person: Friday Open Lab - Databases", "In Person: Friday Open Lab - Databases"),
    ("IN PERSON: Open Lab", "IN PERSON: Open Lab"),
    ("Hybrid: Book Club", "Hybrid: Book Club"),
    # A real head that merely CONTAINS a delivery word still collapses.
    ("Class Act: The Musical", "Class Act"),

    # The presenter patterns must not match INSIDE a word. Without a word
    # boundary "Tax Preparation Presentation" reduced to the core "ation",
    # which the containment tier found inside "English CONVERSATION Group" and
    # merged two unrelated BPL programs (event 26789). Likewise "Production"
    # only introduces a presenter when a colon follows it, or "FOSSS Guided
    # Music Production Session: Beginner" reduces to "Session" and fuses with
    # every other session listing. Regression 2026-08-17.
    ("Tax Preparation Presentation", "Tax Preparation Presentation"),
    ("Special Monday Movie Presentation: Origin", "Special Monday Movie Presentation"),
    ("FOSSS Guided Music Production Session: Beginner", "FOSSS Guided Music Production Session"),
    ("Digital Music Production Workshop", "Digital Music Production Workshop"),
]

# Test cases for are_names_similar: (name1, name2, should_match)
# These are real duplicate cases that were missed before
SIMILARITY_TEST_CASES = [
    # Exact match after normalization
    ("Hello World", "hello world", True),
    ("Event  Name", "Event Name", True),

    # Accent variations (real case: Stéphane vs Stephane)
    ("Stéphane Wrembel", "Stephane Wrembel", True),
    ("Café Concert", "Cafe Concert", True),

    # Suffix variations (real case: Residency vs Residence)
    ("Tim Berne Residency", "TIM BERNE - In residence", True),
    ("Art Exhibition", "Art Exhibitions", True),

    # Word subset (real case: Weekly Karaoke subset of Weekly Thursday Karaoke)
    ("Weekly Thursday Karaoke", "Weekly Karaoke", True),
    ("Jazz Night at the Club", "Jazz Night", True),
    ("Annual Summer Festival", "Summer Festival", True),

    # Substring matching
    ("Brooklyn Museum Tour", "Brooklyn Museum", True),
    ("Concert Series", "Concert Series 2026", True),

    # Core title extraction (real case: The Monsters variants)
    ("Manhattan Theatre Club Presents The Monsters", "The Monsters", True),
    ("Manhattan Theatre Club Presents The Monsters", "The Monsters: a Sibling Love Story", True),
    ("The Monsters", "The Monsters: a Sibling Love Story", True),
    ("Lincoln Center Presents: Jazz Night", "Jazz Night at Lincoln Center", True),

    # Screening-format/accessibility parentheticals must not make DIFFERENT films
    # match. Regression 2026-06-01: "(Open Cap/Eng Sub)" contributed 4 generic
    # tokens (open/cap/eng/sub) that tripped asymmetric word-containment, merging
    # different films screened at the same cinema (e106069 Star Wars + Pressure).
    ("Star Wars: Mandalorian & Grogu (Open Cap/Eng Sub)", "Pressure (Open Cap/Eng Sub)", False),
    ("Wicked (Open Cap/Eng Sub)", "Pressure (Open Cap/Eng Sub)", False),
    # ...but the same film across screening labels must still merge
    ("Star Wars: Mandalorian & Grogu (Open Cap/Eng Sub)", "Star Wars: The Mandalorian & Grogu", True),
    ("Pressure (Open Cap/Eng Sub)", "Pressure", True),

    # Should NOT match - different events
    ("Weekly Thursday Karaoke", "Friday Night Karaoke", False),
    ("Tim Berne Concert", "John Smith Concert", False),
    ("Jazz Festival", "Rock Festival", False),
    ("Art Show", "Food Festival", False),
    ("Morning Yoga", "Evening Dance", False),

    # Generic "Online:" prefix must not act as a core-title hook (regression
    # 2026-05-14 — a brooklynpride.org admin notice "Parade Registration is
    # online NOW!" was merging into "Online: Nothing Stands Alone …" because
    # extract_core_title collapsed the latter to "Online" and the 6-char
    # substring matched any title containing the word "online").
    ("Parade Registration is online NOW!", "Online: Nothing Stands Alone – A Four Part Course Exploring the Heart Sutra", False),

    # Umbrella name vs enumerated "N of M" series member must NOT merge
    # (regression 2026-06-24: the bare Broadway run "Schmigadoon" absorbed the
    # Entertainment Community Fund benefit "Schmigadoon! Producer's Picks
    # [3 of 4]" via substring matching, polluting the run with foreign URLs).
    ("Schmigadoon", "Schmigadoon! Producer's Picks [3 of 4]", False),
    ("Summer Camp", "Summer Camp Session 2 of 8", False),
    # ...but the same enumerated member across crawls must still merge.
    ("Schmigadoon! Producer's Picks [3 of 4]", "Schmigadoon! Producer's Picks [3 of 4]", True),

    # Distinct sub-events under a shared generic prefix must NOT merge: core-title
    # extraction reduces "Early Literacy: ..." to the umbrella head "Early
    # Literacy", which is contained in the other's core. The DISTINCT subtitles
    # ("Fine Motor Skills" vs "...Summer Stories") are the tell. Regression
    # 2026-06-24 (two different NYPL "Early Literacy ..." programs at one branch).
    ("Early Literacy Process Art: Fine Motor Skills",
     "Early Literacy: Lapsit and Little Movers Storytime: Summer Stories", False),
    ("Teen Tech Lab: 3D Printing Basics", "Teen Tech: Robotics Build Workshop", False),
    # ...but when the SUBTITLES match, it's the same event with a fuller prefix —
    # must still merge (the umbrella-head gate only blocks divergent subtitles).
    ("Brooklyn Museum First Saturdays: Live Jazz Set", "First Saturdays: Live Jazz Set", True),
    ("Williamsburg Lapsit Storytime: Babies and Books", "Lapsit Storytime: Babies and Books", True),
    # ...and a subtitled "Artist: Tour" vs an unsubtitled "Artist at Venue"
    # listing is the SAME concert — the gate must not split it (no subtitle on
    # one side => not an umbrella-head conflation).
    ("Chet Faker: A Love For Strangers Tour", "Chet Faker at The Rooftop at Pier 17", True),
    # ...a pure leading prefix is a fuller title of the SAME event — merge.
    ("Summer Reading Kickoff", "Summer Reading Kickoff Party at the Library", True),

    # Two unrelated NYPL programs sharing the house prefix "In-Person" / "In
    # Person" must NOT merge. `extract_core_title` used to reduce the subtitled
    # one to the core "In-Person", which the containment tier then found inside
    # ANY other title starting with the prefix; the 2026-06-24 umbrella-head gate
    # missed it because it only bit when BOTH names carried a colon, and NYPL
    # routinely writes the prefix without one. Regression 2026-08-17 — this
    # fused ~18 live library events across w3/w4.
    ("In-Person An Introduction to the Business Center and Its Resources",
     "In-Person: Searching Bloomberg: One-on-One", False),
    ("In Person: Friday Open Lab - Databases",
     "In Person - We Speak NYC English Conversation Classes", False),
    ("Money Matters [In-Person Financial Coaching with NYLAG at the Business Center]",
     "In-Person: Excel Open Lab", False),
    # ...but the SAME program across two crawls still merges, prefix noise and all.
    ("In-Person: Microsoft Excel for Beginners",
     "*In-Person: Microsoft Excel for Beginners", True),
    ("In-Person: Open Lab", "In Person - Open Lab", True),

    # Sibling class listings that differ only by skill level are different
    # classes. Six of seven stemmed tokens are shared, so the 75% asymmetric
    # containment tier fused them (regression 2026-08-17: this is what
    # over-merged the "We Speak NYC" English conversation classes).
    ("High Beginner Level English Conversation Classes: We Speak NYC",
     "Intermediate Level English Conversation Classes: We Speak NYC", False),
    ("Online: Beginner Level English Conversation Classes",
     "Online: Advanced Level English Conversation Classes", False),
    ("Mah Jongg Beginner (6-week workshop)", "Mah Jongg Intermediate (6-week workshop)", False),
    # ...but spelling variants of ONE level are the same class ("Computer
    # Basics" vs BPL's "Computer Basic"), and a level word on only one side is
    # the ordinary fuller-title shape.
    ("Computer Basics", "Computer Basic", True),
    ("West Coast Swing Beginner Boot Camp", "West Coast Swing for Beginners", True),
    ("Excel Class", "Excel Class: Advanced", True),

    # Garbage core titles from a word-internal presenter match must not fuse
    # unrelated programs (event 26789 / 124725, regression 2026-08-17).
    ("English Conversation Group", "Tax Preparation Presentation", False),
    ("Immigrant Job Support (one-on-one) Sessions",
     "FOSSS Guided Music Production Session: Beginner", False),
    # ...and a real presenter credit still collapses to the core title.
    ("Manhattan Theatre Club Presents The Monsters", "The Monsters", True),
    ("BAM Productions: Dance Performance", "Dance Performance", True),

    # A private booking must never merge into the public class it names. w1190
    # Painting Lounge publishes both in one feed, and the public title is a
    # literal substring of the private one, so every containment tier fused
    # them — crawl_event 1227898 landed on the public class 67670 and put a
    # stranger's party date on it. Regression 2026-08-17.
    ("Starry Night Over Empire State Building",
     "Private Party - Ryan W. / NYU - Starry Night Over Empire State Building", False),
    ("Indivisible Western Queens Meeting", "Private event (Indivisible Western Queens Meeting)", False),
    # ...but two private bookings are left to the ordinary rules.
    ("Private Event", "Private Events", True),

    # Spelled-out installment numbers are installment numbers (event 187715).
    ("First Five Years: Story and Play - Session One",
     "First Five Years: Story and Play - Session Two", False),
    ("Junk Journal Meetup at YTB! (Session One)", "Junk Journal Meetup at YTB! (Session 1)", True),

    # Edge cases
    ("A", "B", False),  # Single letters
    ("Concert Tonight", "Gallery Opening", False),  # Completely different events
]

# Test cases for is_false_positive: (name1, name2, is_false_positive)
# These are cases where names look similar but are actually different events
FALSE_POSITIVE_TEST_CASES = [
    # Men's vs Women's sports - should NOT match
    ("NYU Men's Basketball vs Columbia", "NYU Women's Basketball vs Columbia", True),
    ("Men's Tennis Tournament", "Women's Tennis Tournament", True),

    # Different showtimes - should NOT match
    ("New Year's Eve at The Stand! (6:00 PM)", "New Year's Eve at The Stand! (8:00 PM)", True),
    ("Comedy Show 7:30 PM", "Comedy Show 9:30 PM", True),

    # Different bare-hour showtimes - should NOT match (comedy-club multi-showtime listings)
    ("Friday: Primetime Comedy 8pm", "Friday: Primetime Comedy 10pm", True),
    ("Friday: Primetime Comedy 10pm", "Friday: Primetime Comedy 12am", True),
    ("Late Show 11pm", "Late Show 9pm", True),
    # Same time in different formats - SHOULD match (not a false positive)
    ("Comedy Show 8pm", "Comedy Show 8:00pm", False),

    # Early vs Late sets - should NOT match
    ("New Years Eve Early Set", "New Years Eve Late Set", True),
    ("Jazz Night Early Show", "Jazz Night Late Show", True),

    # Different night numbers - should NOT match
    ("Festival Night 1", "Festival Night 2", True),
    ("Concert Series Night 3", "Concert Series Night 4", True),

    # Different episodes - should NOT match
    ("Twin Peaks: Season 2, Ep. 1", "Twin Peaks: Season 2, Ep. 2", True),
    ("Breaking Bad Episode 5", "Breaking Bad Episode 6", True),

    # Different sports opponents - should NOT match
    ("NYU Basketball vs Columbia", "NYU Basketball vs Princeton", True),
    ("Yankees vs Red Sox", "Yankees vs Mets", True),

    # Same opponent variations - should match (NOT false positive)
    ("NYU vs Columbia University", "NYU vs Columbia", False),
    ("Team A vs Team B - Finals", "Team A vs Team B", False),

    # Regular duplicates - should match (NOT false positive)
    ("Jazz Concert", "Jazz Concert at the Club", False),
    ("Art Exhibition", "Art Exhibition Opening", False),

    # Bare/umbrella name vs distinct "Head: Subtitle" sibling - should NOT merge.
    # Regression 2026-06-01: a single-token festival name ("DanceAfrica") was
    # absorbing a long-running art installation ("BAM DanceAfrica 2026: Visual
    # Art | Sanaa Gateja", on view May–Sep) via loose substring/subset matching,
    # dragging the festival's displayed end date to September 30.
    ("DanceAfrica", "BAM DanceAfrica 2026: Visual Art | Sanaa Gateja", True),
    ("Jazz", "Jazz at Lincoln Center: Duke Ellington Tribute", True),
    # Bare name EQUALS the head => same event, must still merge (NOT a false positive)
    ("The Monsters", "The Monsters: a Sibling Love Story", False),
    ("Brooklyn Museum", "Brooklyn Museum: First Saturdays", False),

    # Umbrella vs enumerated "N of M" member - should NOT merge (regression
    # 2026-06-24: "Schmigadoon" absorbing "...Producer's Picks [3 of 4]").
    ("Schmigadoon", "Schmigadoon! Producer's Picks [3 of 4]", True),
    ("Summer Camp", "Summer Camp Session 2 of 8", True),
    # Same enumerated member - NOT a false positive (must still merge)
    ("Schmigadoon! Producer's Picks [3 of 4]", "Schmigadoon! Producer's Picks [3 of 4]", False),

    # Different skill levels of one class series - should NOT merge
    # (regression 2026-08-17, NYPL/BPL "We Speak NYC" conversation classes).
    ("High Beginner Level English Conversation Classes: We Speak NYC",
     "Intermediate Level English Conversation Classes: We Speak NYC", True),
    ("Beginner Latin (Samba) with Tatiana Keegan", "Intermediate Latin (Samba) with Tatiana Keegan", True),
    ("Intro to Oil Painting - Summer '26", "Oil Painting - Intermediate/Advanced - Summer '26", True),
    ("Intro to Hip Hop (Absolute Beginner)", "Hip Hop (Advanced Beginner)", True),
    # Spelling variants of the same level - NOT a false positive
    ("Computer Basics", "Computer Basic", False),
    ("West Coast Swing Beginner Boot Camp", "West Coast Swing for Beginners", False),
    ("Advanced Beginner Ballet", "Beginner Ballet", False),
    # A level word on only ONE side is a fuller title, not a disagreement
    ("Excel Class", "Excel Class: Advanced", False),

    # Private booking vs the public class it names (w1190, 2026-08-17)
    ("Starry Night Over Empire State Building",
     "Private Party - Ryan W. / NYU - Starry Night Over Empire State Building", True),
    ("Private Party - Jennifer L. / Group Outting - Starry Night Over Manhattan",
     "Starry Night over Manhattan", True),
    ("Private Event", "Private Events", False),

    # Spelled-out installment numbers, canonicalized against digits
    ("First Five Years: Story and Play - Session One",
     "First Five Years: Story and Play - Session Two", True),
    ("Tots For Sculpture | Shifting Shapes: Session One",
     "Tots For Sculpture | Shifting Shapes: Session Two", True),
    ("NYU Golf at Stith Invitational - Round 3",
     "NYU Golf at Stith Invitational - Rounds One and Two", True),
    ("Junk Journal Meetup at YTB! (Session One)", "Junk Journal Meetup at YTB! (Session 1)", False),
]


class TestNormalizeNameForDedup(unittest.TestCase):
    """Tests for the normalize_name_for_dedup function."""

    def test_normalize_cases(self):
        """Test all normalization cases."""
        for input_str, expected in NORMALIZE_TEST_CASES:
            with self.subTest(input=input_str):
                self.assertEqual(normalize_name_for_dedup(input_str), expected)


class TestNormalizeTimeForDedup(unittest.TestCase):
    """Tests for normalize_time_for_dedup — collapses format drift from nyc.gov etc."""

    def test_format_variants_collapse(self):
        cases = [
            ('11:30 AM', '11:30am'),
            ('11:30am',  '11:30am'),
            ('1:00 PM',  '1pm'),
            ('1pm',      '1pm'),
            ('9:00 AM',  '9am'),
            ('9am',      '9am'),
            ('12pm',     '12pm'),
            (None,       ''),
            ('',         ''),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(normalize_time_for_dedup(raw), expected)


class TestStemWord(unittest.TestCase):
    """Tests for the stem_word function."""

    def test_stem_cases(self):
        """Test all stemming cases."""
        for input_str, expected in STEM_TEST_CASES:
            with self.subTest(input=input_str):
                self.assertEqual(stem_word(input_str), expected)


class TestGetSignificantWords(unittest.TestCase):
    """Tests for the get_significant_words function."""

    def test_filters_short_words(self):
        """Words shorter than 3 characters and stop words should be filtered out."""
        result = get_significant_words("A is the an")
        self.assertEqual(result, set())  # "the" is a stop word, rest are < 3 chars

    def test_returns_set(self):
        """Should return a set of words."""
        result = get_significant_words("Hello World Hello")
        self.assertEqual(result, {"hello", "world"})

    def test_stemmed_words(self):
        """With stem=True, words should be stemmed."""
        result = get_significant_words("running events", stem=True)
        self.assertEqual(result, {"runn", "event"})


class TestExtractCoreTitle(unittest.TestCase):
    """Tests for the extract_core_title function."""

    def test_core_title_cases(self):
        """Test all core title extraction cases."""
        for input_str, expected in CORE_TITLE_TEST_CASES:
            with self.subTest(input=input_str):
                self.assertEqual(extract_core_title(input_str), expected)


class TestIsFalsePositive(unittest.TestCase):
    """Tests for the is_false_positive function."""

    def test_false_positive_cases(self):
        """Test all false positive detection cases."""
        for name1, name2, expected_fp in FALSE_POSITIVE_TEST_CASES:
            with self.subTest(name1=name1, name2=name2):
                result = is_false_positive(name1, name2)
                self.assertEqual(
                    result,
                    expected_fp,
                    f"Expected is_false_positive({name1!r}, {name2!r}) = {expected_fp}"
                )

    def test_gendered_guard_survives_apostrophe_deletion(self):
        """Men's vs Women's must stay distinct in every apostrophe spelling.

        Normalization deletes apostrophes, so "Men's" reaches this guard as the
        single token "mens". A guard matching only \\bmen\\b stops firing on the
        possessive form — which is the form these listings almost always use —
        and lets men's and women's fixtures merge into one event.
        """
        for men, women in [
            ("Men's Tennis Tournament", "Women's Tennis Tournament"),
            ("Mens Tennis Tournament", "Womens Tennis Tournament"),
            ("Men’s Tennis Tournament", "Women’s Tennis Tournament"),
            ("Men Tennis Tournament", "Women Tennis Tournament"),
        ]:
            with self.subTest(men=men, women=women):
                self.assertTrue(is_false_positive(men, women))
                self.assertFalse(are_names_similar(men, women))

    def test_gendered_guard_does_not_overreach(self):
        """The optional trailing s must not fire on unrelated words."""
        # "documentary"/"commencement" contain "men" but are not gendered events;
        # identical names must never be called a false positive.
        for name in ["Documentary Night", "Commencement Ceremony", "Menswear Pop-Up"]:
            with self.subTest(name=name):
                self.assertFalse(is_false_positive(name, name))

    def test_symmetry(self):
        """False positive detection should be symmetric."""
        test_pairs = [
            ("NYU Men's Basketball", "NYU Women's Basketball"),
            ("NYU Mens Basketball", "NYU Women's Basketball"),
            ("Show 6:00 PM", "Show 8:00 PM"),
            ("Twin Peaks Ep. 1", "Twin Peaks Ep. 2"),
        ]
        for name1, name2 in test_pairs:
            with self.subTest(name1=name1, name2=name2):
                self.assertEqual(
                    is_false_positive(name1, name2),
                    is_false_positive(name2, name1)
                )


class TestFanShowingIsFalsePositive(unittest.TestCase):
    """A cinema "Fan Event" is a separately ticketed showing on its own date, listed
    alongside the film's regular run under a nearly identical name. Merging the two
    unions their occurrences and leaves the survivor holding two sort_order=0 URLs,
    so the primary ticket link becomes non-deterministic and often wrong.

    The guard is deliberately narrow — screening-FORMAT variants of the same showing
    must keep merging, and the bare word "fan" appears in plenty of ordinary titles.
    """

    FAN_SHOWING_SPLITS = [
        ("Legend of the White Dragon", "Legend of the White Dragon Fan Event"),
        ("Super Troopers 3", "Super Troopers 3: Special Broken Lizard Fan Event"),
        ("Scary Movie", "Scary Movie Opening Night Fan Event"),
        ("Supergirl", "Supergirl Fan First Screenings"),
        ("Dune: Part Three", "Dune: Part Three Fan Screening"),
        ("Wicked: For Good", "Wicked: For Good Fan Premiere"),
    ]

    MUST_STILL_MERGE = [
        # Screening-format variants of the same showing (memory:
        # merger_cinema_format_parens_false_match) — no fan marker on either side.
        ("Spider-Man: Brand New Day", "Spider-Man: Brand New Day (Open Cap/Eng Sub)"),
        ("The Odyssey", "The Odyssey (IMAX)"),
        ("PAW Patrol: The Dino Movie", "PAW Patrol: The Dino Movie (3D)"),
        # Both sides carry the fan marker — same showing, differently punctuated.
        ("Legend of the White Dragon Fan Event", "Legend of the White Dragon - Fan Event"),
        # "fan" as an ordinary word, not a showing marker.
        ("Met Opera Live in HD: Cosi Fan Tutte", "Met Opera: Live in HD Cosi Fan Tutte"),
        ("When Sh*t Hits the Fan - Broken Heart Dharma",
         "Online: When Sh*t Hits the Fan – Broken Heart Dharma"),
        ("World Cup 26 Fan Village", "World Cup 26 Fan Village at Rockefeller Center"),
    ]

    def test_fan_showing_splits_from_regular_run(self):
        for regular, fan in self.FAN_SHOWING_SPLITS:
            with self.subTest(regular=regular, fan=fan):
                self.assertTrue(
                    is_false_positive(regular, fan),
                    f"{fan!r} is a distinct showing and must not merge into {regular!r}"
                )
                self.assertFalse(
                    are_names_similar(regular, fan),
                    f"{fan!r} must not be treated as similar to {regular!r}"
                )

    def test_guard_is_symmetric(self):
        for regular, fan in self.FAN_SHOWING_SPLITS:
            with self.subTest(regular=regular, fan=fan):
                self.assertEqual(
                    is_false_positive(regular, fan),
                    is_false_positive(fan, regular),
                )

    def test_guard_does_not_split_legitimate_pairs(self):
        for name1, name2 in self.MUST_STILL_MERGE:
            with self.subTest(name1=name1, name2=name2):
                self.assertFalse(
                    is_false_positive(name1, name2),
                    f"{name1!r} vs {name2!r} must NOT be flagged as a false positive"
                )


class TestAreNamesSimilar(unittest.TestCase):
    """Tests for the are_names_similar function."""

    def test_similarity_cases(self):
        """Test all similarity cases."""
        for name1, name2, should_match in SIMILARITY_TEST_CASES:
            with self.subTest(name1=name1, name2=name2):
                result = are_names_similar(name1, name2)
                self.assertEqual(
                    result,
                    should_match,
                    f"Expected {name1!r} vs {name2!r} to {'match' if should_match else 'NOT match'}"
                )

    def test_false_positives_dont_match(self):
        """Events that are false positives should not be considered similar."""
        false_positive_pairs = [
            ("NYU Men's Basketball vs Columbia", "NYU Women's Basketball vs Columbia"),
            ("New Year's Eve at The Stand! (6:00 PM)", "New Year's Eve at The Stand! (8:00 PM)"),
            ("Twin Peaks: Season 2, Ep. 1", "Twin Peaks: Season 2, Ep. 2"),
            ("Festival Night 1", "Festival Night 2"),
            ("New Years Eve Early Set", "New Years Eve Late Set"),
        ]
        for name1, name2 in false_positive_pairs:
            with self.subTest(name1=name1, name2=name2):
                self.assertFalse(
                    are_names_similar(name1, name2),
                    f"Expected {name1!r} vs {name2!r} to NOT match (false positive)"
                )

    def test_single_word_name_must_lead_the_longer_name(self):
        """A lone significant word only matches when it LEADS the other name.

        Regression 2026-08-04: "Block by Block" normalizes to the word set
        {block} ("by" is a stop word, the set collapses the repeat), which is a
        subset of {brooklyn, botanic, garden, block, party}. The BBG exhibition
        (May 23 - Oct 25) merged into the one-evening Block Party and kept a
        finished event on the map for three extra months.

        The single-word subset itself is load-bearing (see _subset_match), so the
        guard is positional: a shared word buried mid-name is coincidence, a
        shared word at the front is a title.
        """
        buried = [  # shared word is NOT the longer name's first significant word
            ("Brooklyn Botanic Garden Block Party 2026", "Block by Block"),
            ("A Midsummer Night's Dream", "The Dream"),
            ("Queer Book Club Meetup", "Meetup #29"),
            ("Graduating Student Exhibition", "An Exhibit"),
            ("Boy Band Brunch with The Boy Band Project", "The the Band Band"),
            ("Ari Kiki", "The Kiki"),
            ("Board Game Cafe'", "Game On!"),
            ("Live Jazz at Nook", "Nook"),
        ]
        for name1, name2 in buried:
            with self.subTest(name1=name1, name2=name2):
                self.assertFalse(
                    are_names_similar(name1, name2),
                    f"Expected {name1!r} vs {name2!r} to NOT match "
                    f"(lone shared word is buried in the longer name)"
                )

    def test_leading_single_word_still_matches(self):
        """A bare headliner/title still picks up its fuller listing.

        These are the merges the guard above must not cost us — refusing every
        single-word subset would break all of them.
        """
        leading = [
            ("Yoga", "Yoga with Nicole and ShapeUp NYC"),
            ("SYTË, Von Stearns", "SYTË"),
            ("OGUZ", "OGUZ with Stan Christ & Guests"),
            ("QED: A conversation about math education", "QED"),
            ("Alok", "Alok presents Rave The World"),
            ("Tournaments", "Tournament Play"),          # stemmed side
            ("Baby & Me Storytime", "Baby and Me"),
            # Equal word sets: differ only in stop words, and too short for the
            # 5-char substring branch upstream to catch.
            ("The Moth", "Moth"),
        ]
        for name1, name2 in leading:
            with self.subTest(name1=name1, name2=name2):
                self.assertTrue(
                    are_names_similar(name1, name2),
                    f"Expected {name1!r} vs {name2!r} to match"
                )

    def test_stem_only_lone_word_does_not_match_a_long_title(self):
        """A lone word that matches only after stemming must not swallow a
        3+ word title.

        Regression 2026-09-04: "It Ends" -> {end} led "The End of Oak Street"
        and the merger fused two films sharing an Alamo Drafthouse screen week,
        writing both showtime grids onto one event. Plural/inflection twins of
        a title's FIRST word are coincidence when the title is long; the
        two-word leniency ("Tournaments" <- "Tournament Play") stays.
        """
        blocked = [
            ("It Ends", "The End of Oak Street"),
            ("Groups", "Group Field Trips"),
            ("Op Ed Fridays", "Friday Night Movie"),
            ("Baby & Me", "Baby's First Valentine's Day"),
        ]
        for name1, name2 in blocked:
            with self.subTest(name1=name1, name2=name2):
                self.assertFalse(are_names_similar(name1, name2))
                self.assertFalse(are_names_similar(name2, name1))
        kept = [
            ("Tournaments", "Tournament Play"),
            ("Legos", "Lego Club"),
        ]
        for name1, name2 in kept:
            with self.subTest(name1=name1, name2=name2):
                self.assertTrue(are_names_similar(name1, name2))

    def test_single_word_rule_is_symmetric(self):
        """Argument order must not change the verdict.

        find_best_match calls are_names_similar(crawl_name, event_name), but the
        same pair is reached in both orders across the merge tiers.
        """
        pairs = [
            ("Brooklyn Botanic Garden Block Party 2026", "Block by Block"),
            ("Yoga", "Yoga with Nicole and ShapeUp NYC"),
            ("Graduating Student Exhibition", "An Exhibit"),
        ]
        for name1, name2 in pairs:
            with self.subTest(name1=name1, name2=name2):
                self.assertEqual(
                    are_names_similar(name1, name2),
                    are_names_similar(name2, name1),
                )

    def test_symmetry(self):
        """Similarity should be symmetric: similar(a,b) == similar(b,a)."""
        test_pairs = [
            ("Tim Berne Residency", "TIM BERNE - In residence"),
            ("Weekly Karaoke", "Weekly Thursday Karaoke"),
            ("Jazz Festival", "Rock Festival"),
        ]
        for name1, name2 in test_pairs:
            with self.subTest(name1=name1, name2=name2):
                self.assertEqual(
                    are_names_similar(name1, name2),
                    are_names_similar(name2, name1)
                )


class TestDatelessCrawlEventMatching(unittest.TestCase):
    """A crawl_event carrying NO dates at all (an "Ongoing" exhibition whose
    detail page is dateless too) must still be able to say "this show is still
    listed" by linking to its existing event.

    MoMA's `Marcel Duchamp` (e66269) went archived because its crawl_events had
    zero crawl_event_occurrences: the merger's loader required a future
    occurrence, so the crawl_event was never even considered, never linked, and
    archival read the show as absent from the crawl.
    """

    def setUp(self):
        # MoMA (location 582) and Gagosian (location 331) both run a show called
        # "Marcel Duchamp" — the classic wrong-link this matcher must not make.
        self.by_location_id = {
            582: [{'id': 66269, 'name': 'Marcel Duchamp'},
                  {'id': 70001, 'name': 'Frida and Diego: The Last Dream'}],
            331: [{'id': 194543, 'name': 'Marcel Duchamp'}],
        }
        self.by_coords = {}
        self.by_location = {
            'museum of modern art moma': [
                {'id': 66269, 'name': 'Marcel Duchamp', 'location_id': 582}],
            'moma design store soho': [
                {'id': 80002, 'name': 'Modern Mural: Nina Chanel Abney', 'location_id': None}],
        }

        self.by_website = {
            62: [{'id': 66269, 'name': 'Marcel Duchamp', 'location_name': 'MoMA'},
                 {'id': 66275, 'name': 'Modern Mural: Nina Chanel Abney',
                  'location_name': 'MoMA'}],
            77: [{'id': 90001, 'name': 'Studio Visit', 'location_name': 'North Gallery'},
                 {'id': 90002, 'name': 'Studio Visit', 'location_name': 'South Gallery'}],
        }

    def _match(self, name, location_id=None, lat=None, lng=None, location_name=None,
               website_id=None):
        return merger._match_dateless_crawl_event(
            name, location_id, lat, lng, location_name,
            self.by_location_id, self.by_coords, self.by_location,
            website_id, self.by_website)

    def test_exact_name_at_the_same_venue_matches(self):
        self.assertEqual(self._match('Marcel Duchamp', location_id=582), 66269)

    def test_same_name_at_a_different_venue_is_not_matched(self):
        """The Gagosian show is a different exhibition that happens to share a name."""
        self.assertEqual(self._match('Marcel Duchamp', location_id=999), None)
        self.assertNotEqual(self._match('Marcel Duchamp', location_id=331), 66269)

    def test_partial_name_match_is_refused(self):
        """With no dates there is no second signal, so only exact names count."""
        self.assertIsNone(self._match('Marcel Duchamp: A Retrospective', location_id=582))
        self.assertIsNone(self._match('Duchamp', location_id=582))

    def test_case_and_punctuation_are_normalized(self):
        self.assertEqual(self._match('MARCEL  DUCHAMP!', location_id=582), 66269)

    def test_location_name_tier_matches_when_no_location_id(self):
        self.assertEqual(
            self._match('Modern Mural: Nina Chanel Abney',
                        location_name='MoMA Design Store Soho'),
            80002)

    def test_location_name_tier_rejects_a_conflicting_location_id(self):
        """A resolved location_id outranks the raw location_name text: the
        crawl_event is pinned to venue 999, so MoMA's event is not its show."""
        self.assertIsNone(
            self._match('Marcel Duchamp', location_id=999,
                        location_name='Museum of Modern Art (MoMA)'))

    def test_unknown_venue_without_a_website_matches_nothing(self):
        self.assertIsNone(self._match('Marcel Duchamp', location_name='Somewhere Else'))
        self.assertIsNone(self._match('Marcel Duchamp'))

    def test_venueless_row_falls_back_to_a_unique_same_website_name(self):
        """MoMA's satellite "MoMA Design Store Soho" isn't in `locations`, so the
        crawl_event has no venue signal at all — but the website has exactly one
        show by that name."""
        self.assertEqual(
            self._match('Modern Mural: Nina Chanel Abney',
                        location_name='MoMA Design Store Annex', website_id=62),
            66275)

    def test_website_fallback_refuses_an_ambiguous_name(self):
        """Two same-named shows at different venues: a dateless row can't choose."""
        self.assertIsNone(
            self._match('Studio Visit', location_name='Unknown Annex', website_id=77))

    def test_website_fallback_is_not_used_when_the_venue_is_known(self):
        """A crawl_event pinned to a venue that has no such show links to nothing —
        it must not wander to another venue of the same website."""
        self.assertIsNone(self._match('Marcel Duchamp', location_id=999, website_id=62))
        # Venue known (MoMA has events under that location_name) but no show by
        # this name there — must not jump to the same website's other venue.
        self.assertIsNone(
            self._match('Modern Mural: Nina Chanel Abney',
                        location_name='Museum of Modern Art (MoMA)', website_id=62))

    def test_blank_name_matches_nothing(self):
        self.assertIsNone(self._match('', location_id=582))


class TestDatelessUnarchiveGate(unittest.TestCase):
    """A dateless link may only un-archive an event that is still showable."""

    class FakeCursor:
        def __init__(self, row):
            self.row = row
            self.params = None

        def execute(self, sql, params=None):
            self.params = params

        def fetchone(self):
            return self.row

    def test_event_with_a_live_occurrence_may_unarchive(self):
        cursor = self.FakeCursor((1,))
        self.assertTrue(merger._event_has_live_occurrence(cursor, 66269, date(2026, 7, 26)))

    def test_event_with_only_past_occurrences_stays_archived(self):
        cursor = self.FakeCursor(None)
        self.assertFalse(merger._event_has_live_occurrence(cursor, 66269, date(2026, 7, 26)))


class TestSinglePrimaryUrl(unittest.TestCase):
    """`exporter` orders an event's URLs by `sort_order` alone, so two rows at
    sort_order = 0 make the published link query-plan-dependent — the user gets
    whichever the optimizer happens to return first.

    Regal exposed this: 139 live events carried two sort_order = 0 rows because
    the merger inserts every new event-specific detail URL at 0 without looking
    at the incumbent primary. `_demote_other_primary_urls` makes the incoming
    URL the sole primary and pushes the incumbents to the end of the ordering.
    """

    class FakeCursor:
        """Just enough of event_urls to exercise the guard's three statements."""

        def __init__(self, rows):
            # rows: list of dicts with id / event_id / sort_order
            self.rows = rows
            self._result = []

        def execute(self, sql, params=None):
            s = ' '.join(sql.split())
            if s.startswith('SELECT id FROM event_urls WHERE event_id = %s AND sort_order = 0'):
                self._result = [(r['id'],) for r in
                                sorted(self.rows, key=lambda r: r['id'])
                                if r['event_id'] == params[0] and r['sort_order'] == 0]
            elif s.startswith('SELECT COALESCE(MAX(sort_order), 0)'):
                orders = [r['sort_order'] for r in self.rows if r['event_id'] == params[0]]
                self._result = [(max(orders) if orders else 0,)]
            elif s.startswith('UPDATE event_urls SET sort_order = %s WHERE id = %s'):
                for r in self.rows:
                    if r['id'] == params[1]:
                        r['sort_order'] = params[0]
                self._result = []
            else:  # pragma: no cover - guard should issue nothing else
                raise AssertionError('unexpected SQL: ' + s)

        def fetchall(self):
            return self._result

        def fetchone(self):
            return self._result[0] if self._result else None

    def _rows(self, spec, event_id=1):
        return [{'id': i, 'event_id': event_id, 'sort_order': so}
                for i, so in spec]

    def test_incumbent_primary_is_demoted_before_a_new_one_is_inserted(self):
        rows = self._rows([(10, 0), (11, 1)])
        cursor = self.FakeCursor(rows)
        self.assertEqual(merger._demote_other_primary_urls(cursor, 1), 1)
        self.assertEqual({r['id']: r['sort_order'] for r in rows}, {10: 2, 11: 1})

    def test_several_incumbents_get_distinct_ranks(self):
        """All-at-0 rows must not merely be moved to a single shared value —
        that would leave the same ambiguity one rank down."""
        rows = self._rows([(10, 0), (11, 0), (12, 0)])
        cursor = self.FakeCursor(rows)
        self.assertEqual(merger._demote_other_primary_urls(cursor, 1), 3)
        self.assertEqual(sorted(r['sort_order'] for r in rows), [1, 2, 3])

    def test_keep_id_stays_primary(self):
        """The promote branch keeps the row it is about to promote at 0."""
        rows = self._rows([(10, 0), (11, 0)])
        cursor = self.FakeCursor(rows)
        self.assertEqual(merger._demote_other_primary_urls(cursor, 1, keep_id=11), 1)
        self.assertEqual({r['id']: r['sort_order'] for r in rows}, {10: 1, 11: 0})

    def test_no_primary_row_is_a_no_op(self):
        rows = self._rows([(10, 1), (11, 2)])
        cursor = self.FakeCursor(rows)
        self.assertEqual(merger._demote_other_primary_urls(cursor, 1), 0)
        self.assertEqual({r['id']: r['sort_order'] for r in rows}, {10: 1, 11: 2})

    def test_other_events_are_untouched(self):
        rows = self._rows([(10, 0)]) + self._rows([(20, 0)], event_id=2)
        cursor = self.FakeCursor(rows)
        merger._demote_other_primary_urls(cursor, 1)
        self.assertEqual({r['id']: r['sort_order'] for r in rows}, {10: 1, 20: 0})

    def test_demoted_row_lands_after_the_listing_url_rank(self):
        """A listing URL sits at 99; the demoted primary must sort after it so it
        cannot become the fallback link ahead of a real detail page."""
        rows = self._rows([(10, 0), (11, 99)])
        cursor = self.FakeCursor(rows)
        merger._demote_other_primary_urls(cursor, 1)
        self.assertEqual({r['id']: r['sort_order'] for r in rows}, {10: 100, 11: 99})


class TestTrailingDateToken(unittest.TestCase):
    """A trailing MM/DD is the per-night discriminator on RA / posh.vip feeds.

    `get_significant_words` drops tokens shorter than 3 chars, so "08/02"
    normalized to "08 02" and both halves vanished — two listings differing ONLY
    by their date suffix looked identical (event 167515 swallowed 5 RA listings
    that already had rows of their own).
    """

    def test_slash_forms(self):
        self.assertEqual(merger._trailing_date_token("Joonbug Dusk 08/02"), "0802")
        self.assertEqual(merger._trailing_date_token("Joonbug Dusk 8/2"), "0802")
        self.assertEqual(merger._trailing_date_token("$5 Friday Family Fun 8/14"), "0814")
        self.assertEqual(merger._trailing_date_token("Ailey in London - 9/15/26"), "0915")
        self.assertEqual(merger._trailing_date_token("Ambient Music (2/3)"), "0203")
        self.assertEqual(merger._trailing_date_token("voguing 101 w/ zenith • (9/15)"), "0915")

    def test_padded_dot_form(self):
        self.assertEqual(merger._trailing_date_token("Lyra Rooftop Party 06.12.26"), "0612")
        self.assertEqual(merger._trailing_date_token("NYC Summer Boat Series - 05.09"), "0509")

    def test_hyphen_ranges_are_not_dates(self):
        """"Ages 12-16" is an age band, not December 16th — the hyphen form is
        deliberately not recognised."""
        self.assertIsNone(merger._trailing_date_token("Free Filmmaking Lab: Ages 12-16"))
        self.assertIsNone(merger._trailing_date_token("Junior Youth Modern (ages 11-12)"))

    def test_unpadded_dot_is_not_a_date(self):
        """Requiring MM.DD zero-padding keeps "Vol. 2.5" from reading as Feb 5."""
        self.assertIsNone(merger._trailing_date_token("Mixtape Vol. 2.5"))

    def test_embedded_date_is_part_of_the_title(self):
        self.assertIsNone(merger._trailing_date_token("9/11 Memorial Tour"))
        self.assertIsNone(merger._trailing_date_token("The 9/11 Museum After Hours"))

    def test_impossible_dates_rejected(self):
        self.assertIsNone(merger._trailing_date_token("Studio 13/40"))
        self.assertIsNone(merger._trailing_date_token("Room 24/99"))

    def test_bare_date_has_no_series_name(self):
        self.assertIsNone(merger._trailing_date_token("08/02"))


class TestTrailingDateSuffixMatching(unittest.TestCase):

    def test_different_date_suffixes_never_match(self):
        """The reproduced 167515 bug."""
        self.assertFalse(are_names_similar(
            "Joonbug Presents: Dusk Rooftop Party at The Crown 08/02",
            "Joonbug Presents: Dusk Rooftop Party at The Crown 08/16"))
        self.assertTrue(is_false_positive("Joonbug Dusk 08/02", "Joonbug Dusk 08/16"))

    def test_long_names_differing_only_by_date(self):
        """Word-overlap rules alone would still fuse these — 5 shared tokens push
        Jaccard over 0.7 — so the suffix has to be a hard false-positive."""
        self.assertFalse(are_names_similar(
            "DSA Running Club - Chinatown Office Loop (05/26/26)",
            "DSA Running Club - Chinatown Office Loop (06/02/26)"))

    def test_session_enumeration_is_a_discriminator(self):
        """"(1/3)" vs "(2/3)" are separate sessions of one class series."""
        self.assertFalse(are_names_similar("Ambient Music (2/3)", "Ambient Music (3/3)"))
        self.assertFalse(are_names_similar("Learn To Play Mahjong (1/3)",
                                           "Learn To Play Mahjong (3/3)"))

    def test_bare_series_name_still_matches_a_dated_listing(self):
        """Deliberate: only ONE side carries a suffix, which is the ordinary
        fuller-title shape. The merger still requires an overlapping date, so a
        bare name can only absorb the night it actually shares dates with."""
        self.assertTrue(are_names_similar("Joonbug Presents: Dusk Rooftop Party",
                                          "Joonbug Presents: Dusk Rooftop Party 08/02"))

    def test_identical_suffixes_still_match(self):
        self.assertTrue(are_names_similar("Joonbug Presents: Dusk Rooftop Party 08/02",
                                          "Joonbug Presents: Dusk Rooftop Party at The Crown 08/02"))

    def test_undated_names_are_unaffected(self):
        self.assertTrue(are_names_similar("The Monsters", "The Monsters: a Sibling Love Story"))
        self.assertFalse(are_names_similar("Jazz Night", "Comedy Brunch"))


class TestShortNumbersAreSignificant(unittest.TestCase):
    """A short number is the whole discriminator between two identical names.

    The 3-char floor dropped every token under 3 chars, so "Rugby Clinic (Ages
    3-6)" and "Rugby Clinic (Ages 7-12)" both reduced to {ages, clinic, rugby}
    and BPCA events 212806/215628 genuinely cross-merged (both rows ended up
    holding both cohorts' event_sources) and had to be repaired by hand.
    """

    def test_age_cohorts_are_distinct(self):
        """The reproduced 212806/215628 bug."""
        self.assertNotEqual(get_significant_words("Rugby Clinic (Ages 3-6)"),
                            get_significant_words("Rugby Clinic (Ages 7-12)"))
        self.assertFalse(are_names_similar("Rugby Clinic (Ages 3-6)",
                                           "Rugby Clinic (Ages 7-12)"))
        self.assertFalse(are_names_similar("Basketball Clinic (Ages 3-5)",
                                           "Basketball Clinic (Ages 6-10)"))
        self.assertFalse(are_names_similar("Children's Soccer (Ages 3-5)",
                                           "Children's Soccer (Ages 6-10)"))

    def test_numbered_weeks_levels_and_programs_are_distinct(self):
        self.assertFalse(are_names_similar("Swingiversity 201 [Week 1 of 8]",
                                           "Swingiversity 201 [Week 3 of 8]"))
        self.assertFalse(are_names_similar("Program 12 - Shorts", "Program 14 - Shorts"))
        self.assertFalse(are_names_similar(
            "CQ – Saturday – Level 1 – (4 – 8 years) – 12:00PM-12:45PM",
            "CQ – Saturday – Level 3 – (5 – 9 years) – 12:00PM-12:45PM"))

    def test_trailing_mm_dd_suffixes_stay_distinct(self):
        """Already guarded by `_trailing_date_token`; pinned here because the
        numeric tokens are now the second line of defence for the same shape."""
        self.assertFalse(are_names_similar("Joonbug Dusk 08/14", "Joonbug Dusk 08/02"))
        self.assertFalse(are_names_similar("Ambient Music (2/3)", "Ambient Music (1/3)"))

    def test_years_are_still_dropped(self):
        self.assertNotIn("2026", get_significant_words("Fall Festival 2026"))

    def test_stop_words_and_short_non_numbers_still_dropped(self):
        self.assertEqual(get_significant_words("A is the an"), set())


class TestShortNumbersDoNotBreakLegitimateMerges(unittest.TestCase):
    """The regressions the measurement hunted for — a name-rule change cuts both
    ways, and a legitimate pair differing only by a stray number must still merge.
    """

    def test_leading_bare_number_is_an_artifact_not_a_discriminator(self):
        """Partiful's discover page prefixes an RSVP count and NYC DSA's canvass
        feed a per-day count. "39 ⁂ release party ⁂" and "47 ⁂ release party ⁂"
        are the same Partiful URL on the same date."""
        self.assertTrue(are_names_similar("39 ⁂ release party ⁂", "47 ⁂ release party ⁂"))
        self.assertTrue(are_names_similar("4 Candidate Canvasses", "119 Candidate Canvasses"))
        self.assertTrue(are_names_similar(
            "56 Lotería Pride", "Lotería Pride Hosted by Iranipapi Sponsored by ASSET*"))
        self.assertTrue(are_names_similar("2 Day Balboa Crash Course/Fundamentals",
                                          "Balboa CRASH Course / Fundamentals w/ Sara-Sofia Rentas"))

    def test_fuller_title_with_an_extra_number_still_merges(self):
        """One-sided numbers break set containment, not the subset tier."""
        self.assertTrue(are_names_similar("Yoga", "Yoga 2"))
        self.assertTrue(are_names_similar("Level 2 Improv Class", "Level 2 Improv Class with Brook"))

    def test_zero_padding_is_not_a_different_number(self):
        self.assertTrue(are_names_similar(
            "Sunset Latin & Reggaeton Yacht Party - August 8",
            "Sunset Latin & Reggaeton Yacht Party at Skyport Marina | Aug 08"))

    def test_a_date_only_subtitle_is_not_distinguishing_content(self):
        """A bare series name must still absorb its own dated listing — the same
        call the `_trailing_date_token` comment makes."""
        self.assertTrue(are_names_similar("NEW VENUE! Reading Rhythms Lower Manhattan: July 27",
                                          "Reading Rhythms Lower Manhattan"))

    def test_a_shared_number_cannot_manufacture_a_match(self):
        """Numbers block a match but never create one: two acts on one night at
        one venue share the date tokens and nothing else."""
        self.assertFalse(are_names_similar("Sunday June 21 | the Alex Owen Quartet",
                                           "Sunday June 21 | DJ Dance"))
        self.assertFalse(are_names_similar(
            "FRI 8 & 9:30 - Igor Lumpert w/Drew Gress, Jeff Miles, Tom Rainey",
            "FRI 8 & 9:30 - Igor Lumpert w/Drew Gress, Damion Reid"))


class TestCohortLabelsAreSignificant(unittest.TestCase):
    """A short LETTER after a cohort keyword is a cohort label, not noise.

    Same shape as the short-number carve-out: NYC Parks publishes one row per
    class letter, so "... Learn to Swim Level 1 (Class C)", "(Class D)" and
    "(Class E)" reduced to byte-identical token lists and e203371 ended up
    holding the Class D and Class E permalinks. Measured 2026-08-19 over all
    32,856 distinct (event, source crawl_event) name pairs: 39 stop matching,
    0 newly match, and all 39 stops are distinct events.
    """

    def test_class_letter_reaches_the_comparison(self):
        self.assertIn("c", get_significant_words(
            "Session 3: Astoria Pool - Learn to Swim Level 1 (Class C)"))
        self.assertNotEqual(
            get_significant_words("Session 3: Astoria Pool - Learn to Swim Level 1 (Class C)"),
            get_significant_words("Session 3: Astoria Pool - Learn to Swim Level 1 (Class D)"))

    def test_distinct_cohorts_stop_merging(self):
        self.assertFalse(are_names_similar(
            "Session 1: Astoria Pool - Children's Learn to Swim Level 1 (Class A)",
            "Session 1: Astoria Pool - Parent and Tots Learn to Swim (Class B)"))
        self.assertFalse(are_names_similar("Kerboom Kidz- Grades K-2",
                                           "Kerboom Kidz- Grades 3-5"))
        self.assertFalse(are_names_similar("Layer the Walls Part II: Mid-Century",
                                           "Layer the Walls Part I"))

    def test_only_a_letter_or_roman_numeral_after_a_cohort_keyword_counts(self):
        """The keyword is the trigger, not the letter — a bare short letter is
        noise almost everywhere else."""
        self.assertNotIn("b", get_significant_words("Plan B Karaoke"))
        self.assertNotIn("of", get_significant_words("Day of the Dead Celebration"))
        # Connectors directly after a keyword are still connectors.
        self.assertNotIn("w", get_significant_words(
            "Solo Jazz & SWING Classes w/Margaret Batiuchok NYC"))
        self.assertNotIn("x", get_significant_words(
            "Marvin's First Day x Brooklyn Book Bodega"))

    def test_a_run_of_short_letters_is_mangled_text_not_a_label(self):
        """Measured regressions of the looser rule: a censored word split at its
        asterisk, and an ampersand joining two installments."""
        self.assertTrue(are_names_similar("HMU Academy: Navigating Group S*x",
                                          "HMU Acamdey: Navigating Group Sex"))
        self.assertTrue(are_names_similar("Intro to Microsoft Excel Part I & II",
                                          "Learn Microsoft Excel (2 Parts)"))

    def test_a_shared_cohort_label_cannot_manufacture_a_match(self):
        """Two different lectures in the same Part II must not fuse on the "ii"
        (`_drop_shared_weak_tokens`)."""
        self.assertFalse(are_names_similar(
            "Lecture Series - Glass in Context Part II: The Rise of the Artist",
            "Lecture Series - Glass in Context: Part II - From Venice to "
            "Industrialization and Beyond (February)"))

    def test_fuller_title_with_an_extra_cohort_label_still_merges(self):
        self.assertTrue(are_names_similar("Improv Level 2 Class",
                                          "Improv Level 2 Class (Section A)"))


class TestNormalizeUrlForIdentity(unittest.TestCase):

    def test_scheme_www_slash_and_fragment_are_dropped(self):
        self.assertEqual(
            merger.normalize_url_for_identity("https://www.Example.com/Events/Foo/#tickets"),
            "example.com/events/foo")
        self.assertEqual(merger.normalize_url_for_identity("http://example.com/events/foo"),
                         "example.com/events/foo")

    def test_tracking_params_dropped_but_real_query_kept(self):
        """The query is the identity on several platforms — Alamo Drafthouse's
        `?cinemaId=` is the ONLY thing separating its Brooklyn and Staten Island
        listings of the same film — so only tracking params may be stripped."""
        self.assertEqual(
            merger.normalize_url_for_identity("https://drafthouse.com/show/blow-out?cinemaId=2101&utm_source=x"),
            "drafthouse.com/show/blow-out?cinemaid=2101")
        self.assertNotEqual(
            merger.normalize_url_for_identity("https://drafthouse.com/show/blow-out?cinemaId=2101"),
            merger.normalize_url_for_identity("https://drafthouse.com/show/blow-out?cinemaId=2102"))

    def test_param_order_does_not_split_one_event(self):
        self.assertEqual(
            merger.normalize_url_for_identity("https://x.com/e?b=2&a=1"),
            merger.normalize_url_for_identity("https://x.com/e?a=1&b=2"))

    def test_empty(self):
        self.assertEqual(merger.normalize_url_for_identity(None), "")
        self.assertEqual(merger.normalize_url_for_identity(""), "")

    def test_trailing_occurrence_date_is_dropped(self):
        """Tribe mints one permalink per DATE of the same event.

        Industry City's "Guided Brewery Tour and Sake Tasting" ran as two live
        rows — one holding the August dates, one the September/November ones —
        purely because these variants never met on a key.
        """
        base = "industrycity.com/event/guided-brewery-tour-and-sake-tasting"
        for url in (
            "https://industrycity.com/event/guided-brewery-tour-and-sake-tasting/2026-08-23/",
            "https://industrycity.com/event/guided-brewery-tour-and-sake-tasting/2026-11-01/",
            "https://industrycity.com/event/guided-brewery-tour-and-sake-tasting/",
        ):
            self.assertEqual(merger.normalize_url_for_identity(url), base, url)

    def test_trailing_datetime_variant_is_dropped(self):
        self.assertEqual(
            merger.normalize_url_for_identity("https://x.com/e/summer-fest/2026-08-23T19:00/"),
            "x.com/e/summer-fest")

    def test_per_day_listing_index_is_left_intact(self):
        """`/events/2026-08-23/` is a per-day INDEX, not one event's permalink.

        Collapsing it would hand every event on the site a single shared key.
        The listing-segment guard is what separates it from an event slug.
        """
        for url, expected in (
            ("https://x.com/events/2026-08-23/", "x.com/events/2026-08-23"),
            ("https://x.com/calendar/2026-08-23/", "x.com/calendar/2026-08-23"),
            ("https://x.com/e/2026-08-23", "x.com/e/2026-08-23"),
        ):
            self.assertEqual(merger.normalize_url_for_identity(url), expected, url)

    def test_date_in_a_query_string_is_not_stripped(self):
        """A query-string date may be doing real routing work."""
        self.assertEqual(
            merger.normalize_url_for_identity("https://x.com/e/show?date=2026-08-23"),
            "x.com/e/show?date=2026-08-23")

    def test_mid_path_date_is_not_stripped(self):
        """Only a TRAILING date segment is per-occurrence; a WordPress-style
        mid-path date is part of the permalink itself."""
        self.assertEqual(
            merger.normalize_url_for_identity("https://x.com/blog/2026/08/23/post"),
            "x.com/blog/2026/08/23/post")

    def test_distinct_slugs_still_differ(self):
        self.assertNotEqual(
            merger.normalize_url_for_identity("https://x.com/event/jazz-night/2026-08-23/"),
            merger.normalize_url_for_identity("https://x.com/event/blues-night/2026-08-23/"))

    def test_lookalike_hosts_are_not_folded(self):
        for url in ("https://notlu.ma/84fec4e2", "https://lu.market/84fec4e2"):
            with self.subTest(url=url):
                self.assertNotIn("luma.com", merger.normalize_url_for_identity(url))

    def test_showing_fragment_is_kept(self):
        # Regression 2026-10-06: Anthology links every program to one monthly
        # calendar page plus `#showing-N`; dropping it gave "Pgm 1" and
        # "Pgm 2" one URL key.
        base = ("https://www.anthologyfilmarchives.org/film_screenings/calendar"
                "?view=list&month=10&year=2026")
        k1 = merger.normalize_url_for_identity(base + "#showing-62071")
        k2 = merger.normalize_url_for_identity(base + "#showing-62073")
        self.assertNotEqual(k1, k2)
        self.assertTrue(k1.endswith("#showing-62071"))
        self.assertNotEqual(k1, merger.normalize_url_for_identity(base))
        self.assertEqual(k1, merger.normalize_url_for_identity(
            base.replace("https://www.", "http://") + "#Showing-62071"))

    def test_other_fragments_still_fold(self):
        for frag in ("#tickets", "#top", "#showing", "#showing-abc", "#62071"):
            with self.subTest(frag=frag):
                self.assertEqual(
                    merger.normalize_url_for_identity("https://x.com/e/foo" + frag),
                    "x.com/e/foo")


class TestOrdinalSiblings(unittest.TestCase):
    """Names that differ only by the ordinal on a series label are siblings.

    Regression 2026-10-06: the 0.75 asymmetric-containment tier fused equal-
    length names differing by one ordinal token.
    """

    SIBLINGS = [
        ("Vika Kirchenbauer Pgm 1", "Vika Kirchenbauer Pgm 2"),
        ("Pelechian Project Program 1", "Pelechian Project Program 2"),
        ("Family Program: Apple Pie (Session I: Grades Pre-K - 5)",
         "Family Program: Apple Pie (Session II: Grades Pre-K - 5)"),
        ("Diy Wooden Ornament (Session I: Grades K - 2)",
         "Diy Wooden Ornament (Session II: Grades K - 2)"),
        ("Open House New York Weekend: The Climate Imaginarium (Day 1)",
         "Open House New York Weekend: The Climate Imaginarium (Day 2)"),
        ("Kids Coding Camp Week 3", "Kids Coding Camp Week 4"),
        ("Story Time Session One", "Story Time Session Two"),
        ("First Session: Story Time", "Second Session: Story Time"),
        ("Hanukkah Concert 2nd Night", "Hanukkah Concert 3rd Night"),
        ("Hamlet Part II", "Hamlet Part III"),
        ("Lecture Series Chapter IV", "Lecture Series Chapter V"),
        ("Trivia Championship Round 1", "Trivia Championship Round 2"),
        ("Mixtape Vol. XII", "Mixtape Vol. XIII"),
        ("Podcast Taping Episode 9", "Podcast Taping Ep 10"),
    ]

    SAME = [
        ("Vika Kirchenbauer Pgm 2", "Vika Kirchenbauer Program 2"),
        ("Story Time Session 1", "Story Time Session One"),
        ("Story Time Session I", "Story Time Session 1"),
        ("Vika Kirchenbauer Pgm 1", "Vika Kirchenbauer Pgm 1 (35mm)"),
    ]

    def test_ordinal_siblings_never_match(self):
        for a, b in self.SIBLINGS:
            with self.subTest(a=a, b=b):
                self.assertTrue(is_false_positive(a, b))
                self.assertFalse(are_names_similar(a, b))
                self.assertFalse(are_names_similar(b, a))

    def test_same_ordinal_spelling_variants_still_match(self):
        for a, b in self.SAME:
            with self.subTest(a=a, b=b):
                self.assertTrue(are_names_similar(a, b))

    def test_years_ranges_and_clock_times_are_not_ordinals(self):
        norm = normalize_name_for_dedup
        self.assertIsNone(merger._ordinal_labels(norm("Fashion Week 2026 Party")))
        self.assertIsNone(merger._ordinal_labels(norm("Field Day 10 am")))
        self.assertIsNone(merger._ordinal_labels(norm("Field Day 10:00 am")))
        self.assertIsNone(merger._ordinal_labels(norm("Festival Days 1-3")))
        self.assertTrue(are_names_similar("Fashion Week 2026 Party",
                                          "Fashion Week 2026 Party!"))

    def test_shared_number_on_either_side_is_not_a_conflict(self):
        # "Rounds 1 & 2" reads as a range, never a disagreement with "Round 1".
        self.assertFalse(merger._ordinal_labels_differ(
            {"day": {"1", "2"}}, {"day": {"2"}}))
        self.assertFalse(merger._ordinal_labels_differ(
            {"day": {"1"}}, {"week": {"2"}}))


class TestLocationsWithin(unittest.TestCase):
    COORDS = {
        1: ('40.730000', '-73.997000'),   # Father Demo Square
        2: ('40.733000', '-74.002000'),   # Greenwich Village, ~0.5 km away
        3: ('40.660000', '-73.969000'),   # Prospect Park, ~8 km away
        4: (None, None),
    }

    def test_same_or_unknown_is_compatible(self):
        self.assertTrue(merger._locations_within(1, 1, self.COORDS))
        self.assertTrue(merger._locations_within(None, 3, self.COORDS))
        self.assertTrue(merger._locations_within(3, None, self.COORDS))
        self.assertTrue(merger._locations_within(1, 4, self.COORDS))

    def test_near_and_far(self):
        self.assertTrue(merger._locations_within(1, 2, self.COORDS))
        self.assertFalse(merger._locations_within(1, 3, self.COORDS))


class TestUrlIdentityTier(unittest.TestCase):
    """The tier is exempt from the merger's cross-location guard, so every other
    signal is held at maximum strictness. Each test removes exactly one."""

    COORDS = TestLocationsWithin.COORDS
    URL = "https://www.boweryboyswalks.com/walking-tours/greenwich-village-history-walking-tour"
    KEY = ("boweryboyswalks.com/walking-tours/greenwich-village-history-walking-tour")
    SLOTS = {("2026-08-12", "2pm")}

    def _index(self, name="The Hidden History of Greenwich Village", location_id=1,
               slots=None, event_id=100):
        return {(495, self.KEY): [{
            'id': event_id, 'name': name, 'location_id': location_id,
            'slots': slots if slots is not None else set(self.SLOTS),
        }]}

    def _match(self, index=None, counts=None, listing=None, name="The Hidden History of Greenwich Village",
               url=None, website_id=495, location_id=2, slots=None):
        return merger._match_by_url_identity(
            name, url if url is not None else self.URL, website_id, location_id,
            slots if slots is not None else set(self.SLOTS),
            index if index is not None else self._index(),
            counts if counts is not None else {(495, self.KEY): 1},
            listing if listing is not None else set(),
            self.COORDS,
        )

    def test_matches_across_a_location_disagreement(self):
        """The whole point: the listing page said "Greenwich Village" and the
        detail page said "Father Demo Square", so no other tier survives the
        cross-location guard and a duplicate row is created and then archived."""
        self.assertEqual(self._match(), 100)

    def test_listing_url_is_refused(self):
        self.assertIsNone(self._match(listing={(495, self.KEY)}))

    def test_url_carrying_many_names_is_refused(self):
        """Painting Lounge's rezclick root carries 190 distinct event names
        across two real studios; without the cap the tier fuses the branches."""
        self.assertIsNone(self._match(counts={(495, self.KEY): 3}))

    def test_fuzzy_name_is_refused(self):
        self.assertIsNone(self._match(name="The Hidden History of Greenwich Village Food Tour"))

    def test_exact_name_ignores_punctuation_and_case(self):
        self.assertEqual(self._match(name="the hidden history of GREENWICH village!"), 100)

    def test_shared_date_without_a_shared_slot_is_refused(self):
        """Two showtimes of one film on one day share a date but not a slot."""
        self.assertIsNone(self._match(slots={("2026-08-12", "7pm")}))

    def test_distant_venue_is_refused(self):
        """A run club that meets in two parks (w4860) publishes one club page,
        one name and one weekly slot for both meeting points."""
        self.assertIsNone(self._match(index=self._index(location_id=3)))

    def test_unlocated_crawl_event_is_allowed(self):
        self.assertEqual(self._match(location_id=None), 100)

    def test_other_website_does_not_match(self):
        self.assertIsNone(self._match(website_id=496))

    def test_no_slots_means_no_match(self):
        """Dateless crawl_events are out of scope — they carry no schedule to
        corroborate a cross-location merge."""
        self.assertIsNone(self._match(slots=set()))

    def test_same_location_candidate_beats_a_nearer_lower_id(self):
        """Two branch rows can both end up holding one branch's URL; the branch
        the crawl_event actually names must win over the lowest id."""
        index = {(495, self.KEY): [
            {'id': 100, 'name': 'X', 'location_id': 2, 'slots': set(self.SLOTS)},
            {'id': 200, 'name': 'X', 'location_id': 1, 'slots': set(self.SLOTS)},
        ]}
        self.assertEqual(self._match(index=index, name='X', location_id=1), 200)
        self.assertEqual(self._match(index=index, name='X', location_id=2), 100)

    def test_missing_url_or_website(self):
        self.assertIsNone(self._match(url=""))
        self.assertIsNone(self._match(website_id=None))


class TestDatelessNeverCreatesAnEvent(unittest.TestCase):
    """A dateless crawl_event carries no occurrences, so any event it creates has
    ZERO `event_occurrences` rows — invisible on the map (the exporter needs a
    date) yet still absorbing `event_sources`, participating in dedup, and
    counting against archival. `merge_crawl_events` must therefore reach its
    create-new branch only with `dateless` false.

    Two paths inside the function can leave a dateless crawl_event unmatched: the
    dateless matcher returning None (guarded since the matcher was added), and the
    global cross-location guard nulling a match the matcher DID make (unguarded
    until 2026-08-13 — that hole created 834 zero-occurrence rows). The check is
    structural because the create-new branch sits ~600 lines into a DB-driven loop
    with no unit-test seam; what matters is that BOTH `continue` guards survive a
    refactor of the matching tiers.
    """

    def _merge_source(self):
        import ast
        import inspect
        tree = ast.parse(inspect.getsource(merger))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == 'merge_crawl_events':
                return node
        self.fail("merge_crawl_events not found in merger.py")

    @staticmethod
    def _is_bare_continue(if_node):
        import ast
        return len(if_node.body) == 1 and isinstance(if_node.body[0], ast.Continue)

    def test_guard_rejected_dateless_match_does_not_fall_through(self):
        """The cross-location guard nulls `matched_event_id` AFTER the dateless
        matcher succeeded. Without a top-level `if dateless and matched_event_id
        is None: continue`, that crawl_event lands in the create-new branch."""
        import ast
        found = any(
            isinstance(node, ast.If)
            and self._is_bare_continue(node)
            and {'dateless', 'matched_event_id'} <= {
                n.id for n in ast.walk(node.test) if isinstance(n, ast.Name)}
            for node in ast.walk(self._merge_source())
        )
        self.assertTrue(found,
            "merge_crawl_events lost the `if dateless and matched_event_id is None: "
            "continue` guard — a dateless crawl_event whose match is rejected by the "
            "cross-location guard will create a zero-occurrence event again."
        )

    def test_the_dateless_no_match_guard_also_survives(self):
        """The other hole: the dateless matcher itself returning None. That guard
        lives INSIDE `if dateless:` so it does not name `dateless` in its own test
        — match on the nesting, or this silently passes on the unrelated
        `not valid_occurrences and not dateless` skip a few lines earlier."""
        import ast
        dateless_blocks = [
            node for node in ast.walk(self._merge_source())
            if isinstance(node, ast.If)
            and isinstance(node.test, ast.Name) and node.test.id == 'dateless'
        ]
        self.assertTrue(dateless_blocks, "the `if dateless:` matching block is gone")
        self.assertTrue(
            any(self._is_bare_continue(inner)
                for block in dateless_blocks
                for inner in ast.walk(block) if isinstance(inner, ast.If)),
            "the `if dateless:` block no longer short-circuits when "
            "_match_dateless_crawl_event returns None."
        )


class TestResolveStaleLocationName(unittest.TestCase):
    """`events.location_name` is written from `locations.name` on event CREATION
    but never refreshed on merge, so a later `location_id` correction leaves the
    label frozen at the PREVIOUS location's canonical name.

    Every case below is drawn from the live scan run before the fix shipped:
    the REWRITE cases are real stale rows, the SKIP cases are the coincidence
    class that killed the naive "always refresh from locations.name" version —
    a source that genuinely wrote a neighborhood generic's name."""

    LOCATIONS = {
        2425: 'Flatbush',
        2505: 'Park Slope',
        2385: 'Chelsea',
        4727: 'Kadampa Meditation Center NYC',
        7390: 'Trinity Lutheran Church of Manhattan',
        100: 'Flatbush Library',
        101: 'BPL Park Slope',
        102: 'Kadampa Meditation Center NYC',
        103: 'The Sheen Center for Thought & Culture',
        104: 'Trinity Lutheran Church of Staten Island',
    }

    def resolve(self, stored, current_loc_id, source_loc_ids, source_raw_names):
        return merger.resolve_stale_location_name(
            stored, current_loc_id, self.LOCATIONS, source_loc_ids, source_raw_names
        )

    # ── rewrite: the label is our own copy of a previous location's name ──

    def test_rewrites_label_frozen_at_previous_location(self):
        """ev 144834: pinned to Flatbush Library, still labelled 'Flatbush'
        because the first crawl_event resolved to the neighborhood row 2425.
        No source ever wrote the bare word."""
        self.assertEqual(
            self.resolve('Flatbush', 100, [2425, 100], ['Flatbush Library']),
            'Flatbush Library',
        )

    def test_rewrites_park_slope_label(self):
        """ev 192836 / 198467 — same shape via BPL's branch pages."""
        self.assertEqual(
            self.resolve('Park Slope', 101, [2505], ['Park Slope Library']),
            'BPL Park Slope',
        )

    def test_rewrites_when_previous_location_was_a_sibling_venue(self):
        """ev 193577: an alt-name hijack was repaired by moving location_id from
        the Manhattan church to the Staten Island one; the label never moved."""
        self.assertEqual(
            self.resolve('Trinity Lutheran Church of Manhattan', 104, [7390],
                         ['Trinity Evangelical Lutheran Church, Staten Island']),
            'Trinity Lutheran Church of Staten Island',
        )

    def test_rewrites_umbrella_label_after_branch_split(self):
        """ev 139214: branch classes split off the KMC umbrella row 4727."""
        self.assertEqual(
            self.resolve('Kadampa Meditation Center NYC', 103, [4727],
                         ['KMC NYC Main Center Chelsea']),
            'The Sheen Center for Thought & Culture',
        )

    def test_comparison_ignores_case_and_surrounding_whitespace(self):
        self.assertEqual(
            self.resolve('  flatbush  ', 100, [2425], ['Flatbush Library']),
            'Flatbush Library',
        )

    # ── skip: the coincidence class the naive fix would have destroyed ──

    def test_skips_when_a_source_wrote_the_label_itself(self):
        """The 3464-row majority: the extractor genuinely emitted 'Chelsea'.
        That is the source's label, not our copy — it must stand even though it
        also happens to be the name of location row 2385."""
        self.assertIsNone(
            self.resolve('Chelsea', 102, [2385, 102], ['Chelsea', 'Kadampa Meditation Center NYC'])
        )

    def test_skips_when_only_the_incoming_crawl_event_wrote_the_label(self):
        """The corroborating source can be THIS merge's crawl_event."""
        self.assertIsNone(self.resolve('Park Slope', 101, [2505], ['Park Slope']))

    def test_skips_when_label_matches_no_location_the_event_resolved_to(self):
        """A label equal to some unrelated location row's name is not evidence
        that WE wrote it — the task's proposed global 'equals some other row'
        test alone would have rewritten 3874 rows on this signal."""
        self.assertIsNone(self.resolve('Chelsea', 100, [2425], ['Flatbush Library']))

    def test_skips_when_label_already_matches_the_current_location(self):
        self.assertIsNone(self.resolve('Flatbush Library', 100, [2425], ['Flatbush Library']))

    def test_skips_free_text_labels(self):
        """Anything that is not verbatim some location row's name is a source
        string by construction and is never touched."""
        self.assertIsNone(
            self.resolve('Flatbush Library, Large Meeting Room', 100, [2425], ['Flatbush Library'])
        )

    def test_skips_unmapped_events_and_placeholders(self):
        self.assertIsNone(self.resolve('Flatbush', None, [2425], []))
        self.assertIsNone(self.resolve('Not specified', 100, [2425], []))
        self.assertIsNone(self.resolve('', 100, [2425], []))
        self.assertIsNone(self.resolve(None, 100, [2425], []))

    def test_skips_when_current_location_id_is_unknown(self):
        self.assertIsNone(self.resolve('Flatbush', 999999, [2425], []))

    def test_tolerates_null_source_location_ids(self):
        """crawl_events that never resolved a venue carry location_id NULL."""
        self.assertIsNone(self.resolve('Flatbush', 100, [None, None], ['Flatbush Library']))


class TestMergeRefreshesStaleLocationName(unittest.TestCase):
    """Structural pin: the merge path must actually call the discriminator, and
    must not regress to refreshing `location_name` unconditionally."""

    def _merge_source(self):
        import ast
        import inspect
        return ast.parse(inspect.getsource(merger.merge_crawl_events))

    def test_merge_path_calls_resolve_stale_location_name(self):
        import ast
        calls = [
            node for node in ast.walk(self._merge_source())
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == 'resolve_stale_location_name'
        ]
        self.assertTrue(
            calls,
            "merge_crawl_events no longer consults resolve_stale_location_name — "
            "a corrected location_id will freeze location_name again."
        )


class TestSiblingSubtitleVeto(unittest.TestCase):
    """Equal series head + word-disjoint subtitles = sibling sub-events; the
    containment tiers must not let the shared head outvote the subtitle.
    Dominant shape of the 2026-08-19 URL contamination (21 of 37 wrong rows).
    Measured 2026-08-27 (.scratch/nametier_measure.py): 498 pairs stop, 0 new."""

    def test_distinct_program_categories_do_not_match(self):
        self.assertFalse(merger.are_names_similar(
            '2026 Oscar Nominated Shorts: Animation',
            '2026 Oscar Nominated Shorts: Documentary'))

    def test_distinct_playgrounds_do_not_match(self):
        self.assertFalse(merger.are_names_similar(
            'Kids in Motion: Flynn Playground',
            'Kids in Motion: Willis Playground'))

    def test_distinct_author_talks_do_not_match(self):
        self.assertFalse(merger.are_names_similar(
            '67th Street Library Comic Book Festival: Author Talk with Kevin Alvir',
            '67th Street Library Comic Book Festival: Author Talk with Adam Szym'))

    def test_muhlenberg_cinema_screenings_do_not_match(self):
        self.assertFalse(merger.are_names_similar(
            "Muhlenberg Cinema Club: 'Rocky'",
            "Muhlenberg Cinema Club: 'Cat on a Hot Tin Roof'"))

    def test_abbreviated_lineup_still_matches_full_spelling(self):
        # Word-level corroboration: subtitle subset (abbreviated vs full names)
        self.assertTrue(merger.are_names_similar(
            '30th Showcase Reading: Khraibani, Matuk, Peñaloza, & Salas Rivera',
            '30th Showcase Reading: Sahar Khraibani, Farid Matuk, Michelle '
            'Peñaloza, and Roque Raquel Salas Rivera'))

    def test_expanded_lineup_still_matches(self):
        self.assertTrue(merger.are_names_similar(
            '4 Years of Paragon: Joey Beltram, WTCHCRFT, LISAS+',
            '4 Years of Paragon: Joey Beltram, WTCHCRFT, Guillotine, '
            'Dream + Andi b2b Arvin T, LISAS'))

    def test_formatting_twin_still_matches_via_jaccard(self):
        # "&" vs "and" twins judge on whole names in the symmetric tiers,
        # which the veto leaves on.
        self.assertTrue(merger.are_names_similar(
            '30th Showcase Reading: Almallah, Shunnarah, Tbakhi, & Tuffaha',
            '30th Showcase Reading: Almallah, Shunnarah, Tbakhi, and Tuffaha'))


class BareClockTwinTests(unittest.TestCase):
    """A meridiem-less showtime must collapse into its own am/pm twin.

    `processor._standardize_time` leaves a bare 1-11 o'clock alone on purpose
    (inferring PM from '7:00' is the documented trap), so one site can emit the
    same screening as both '6:50' and '6:50pm' and the two spellings hash to
    different dedupe keys. Film Forum's "Late Fame" carried three such twin rows.
    `_merge_occurrences_into_event` now treats the bare form as strictly less
    specific — in BOTH arrival orders — without ever guessing a meridiem.
    """

    class FakeCursor:
        """Minimal event_occurrences store for _merge_occurrences_into_event."""

        def __init__(self, rows):
            # rows: (start_date, start_time, end_date, end_time)
            self.rows = list(rows)
            self._result = []

        def execute(self, sql, params=None):
            s = ' '.join(sql.split())
            if s.startswith('SELECT start_date, start_time, end_date, end_time'):
                self._result = [(sd, st, ed, et, i)
                                for i, (sd, st, ed, et) in enumerate(self.rows)]
            elif s.startswith('INSERT INTO event_occurrences'):
                _eid, sd, st, ed, et, _so = params
                self.rows.append((sd, st, ed, et))
                self._result = []
            elif s.startswith('DELETE FROM event_occurrences'):
                if 'end_date IS NULL' in s:
                    _eid, sd, st = params
                    ed = None
                else:
                    _eid, sd, st, ed = params
                if 'start_time IS NULL OR start_time' in s:
                    self.rows = [r for r in self.rows
                                 if not (r[0] == sd and not r[1] and r[2] == ed)]
                else:
                    self.rows = [r for r in self.rows
                                 if not (r[0] == sd and r[1] == st and r[2] == ed)]
                self._result = []
            elif s.startswith('UPDATE event_occurrences SET end_time'):
                self._result = []
            else:  # pragma: no cover
                raise AssertionError('unexpected SQL: ' + s)

        def fetchall(self):
            return self._result

        def fetchone(self):
            return self._result[0] if self._result else None

    def _merge(self, existing, incoming):
        cursor = self.FakeCursor(existing)
        merger._merge_occurrences_into_event(cursor, 1, incoming)
        return sorted(cursor.rows, key=lambda r: (r[0], r[1]))

    D = date(2026, 8, 7)

    def test_bare_time_loses_to_its_existing_qualified_twin(self):
        rows = self._merge([(self.D, '6:50pm', None, '')],
                           [(self.D, '6:50', None, '')])
        self.assertEqual(rows, [(self.D, '6:50pm', None, '')])

    def test_qualified_time_evicts_an_existing_bare_twin(self):
        rows = self._merge([(self.D, '6:50', None, '')],
                           [(self.D, '6:50pm', None, '')])
        self.assertEqual(rows, [(self.D, '6:50pm', None, '')])

    def test_am_twin_collapses_too(self):
        """No meridiem is inferred — either qualified spelling absorbs the bare one."""
        rows = self._merge([(self.D, '2:25am', None, '')],
                           [(self.D, '2:25', None, '')])
        self.assertEqual(rows, [(self.D, '2:25am', None, '')])

    def test_whole_hour_forms_collapse(self):
        # '7' and '7:00' both normalize through _standardize_time to bare forms
        # of the same clock face as '7pm'.
        self.assertEqual(self._merge([(self.D, '7pm', None, '')],
                                     [(self.D, '7', None, '')]),
                         [(self.D, '7pm', None, '')])
        self.assertEqual(self._merge([(self.D, '7:00', None, '')],
                                     [(self.D, '7pm', None, '')]),
                         [(self.D, '7pm', None, '')])

    def test_a_different_clock_face_is_not_collapsed(self):
        rows = self._merge([(self.D, '6:50pm', None, '')],
                           [(self.D, '7:50', None, '')])
        self.assertEqual(rows, [(self.D, '6:50pm', None, ''),
                                (self.D, '7:50', None, '')])

    def test_bare_time_with_no_twin_is_stored_unchanged(self):
        """The fix must never invent a meridiem."""
        rows = self._merge([], [(self.D, '6:50', None, '')])
        self.assertEqual(rows, [(self.D, '6:50', None, '')])

    def test_twelve_and_24_hour_values_are_untouched(self):
        # '12pm'/'12am' are unambiguous and already canonical; a bare '12'
        # normalizes to '12pm' upstream, so no bare twin can exist for them.
        self.assertEqual(merger._bare_clock_twins('12'), ())
        self.assertEqual(merger._bare_clock_twins('19:30'), ())
        self.assertEqual(merger._qualified_clock_bare_forms('12pm'), ())

    def test_helper_forms(self):
        self.assertEqual(merger._bare_clock_twins('6:50'), ('6:50am', '6:50pm'))
        self.assertEqual(merger._bare_clock_twins('7'), ('7am', '7pm'))
        self.assertEqual(merger._bare_clock_twins('7:00'), ('7am', '7pm'))
        self.assertEqual(merger._qualified_clock_bare_forms('6:50pm'), ('6:50',))
        self.assertEqual(merger._qualified_clock_bare_forms('7am'), ('7', '7:00'))


EXHIBITION = 'Machel Montano: Journey of a Soca King'
TALK = ('Journey of a Soca King: Elizabeth \u201cLady\u201d Montano on Machel '
        'Montano\u2019s Lyrics with Dr. Ottley & Melissa Noel')
TALK_RECRAWL = ('Journey of a Soca King: Elizabeth \u201cLady\u201d Montano on Machel '
                'Montano\u2019s Lyrics with Dr. Rudolph Ottley & Melissa Noel')


class TestContainmentMatchShape(unittest.TestCase):
    """`_is_containment_match` — the name half of the sibling-listing veto."""

    def test_umbrella_inside_subevent_title_is_containment_match(self):
        # BPL e220817: the exhibition's five significant words are a strict
        # subset of the talk's, and the talk's extra words are not a suffix of
        # a shared leading run.
        self.assertTrue(merger._is_containment_match(EXHIBITION, TALK))

    def test_leading_prefix_is_a_fuller_title_not_containment(self):
        # "<name>" vs "<name> + more" is the same event spelled out — the same
        # exemption `_bare_name_vs_distinct_subtitle` makes.
        self.assertFalse(merger._is_containment_match(
            'Matinee with Ry Daddy',
            'Matinee w/ Ry Daddy ft: Daniel Simonsen, Henry Sir, Alingon Mitra'))

    def test_too_few_extra_words_is_not_a_containment_match(self):
        # A one- or two-word difference is ordinary title drift, not an umbrella.
        self.assertFalse(merger._is_containment_match('Craft Circle',
                                                      'Virtual Crafting Circle'))
        self.assertFalse(merger._is_containment_match(TALK, TALK_RECRAWL))

    def test_near_subset_still_counts(self):
        # The threshold mirrors the 0.75 asymmetric-containment tier: a sibling
        # talk that drops one of the umbrella's words is still reachable by it.
        # (BPL e220820, the second sub-event the strict-subset form missed.)
        self.assertTrue(merger._is_containment_match(
            EXHIBITION,
            'Journey of a Soca King Exhibition Conversation with Elizabeth '
            '\u201cLady\u201d Montano on King of Soca (Book)'))

    def test_names_that_barely_overlap_are_not_a_containment_match(self):
        # Below 0.75 no containment tier could have fused them anyway.
        self.assertFalse(merger._is_containment_match(
            'C-41 Developing Workshop', 'Advanced Darkroom Printing Intensive'))


class TestSiblingListingVeto(unittest.TestCase):
    """An umbrella listing must not fuse onto a sub-event inside it.

    Reference case (2026-08-30): BPL w74 published the exhibition "Machel
    Montano: Journey of a Soca King" (8/22\u20139/12) and, in the same crawl, the
    talk "Journey of a Soca King: Elizabeth 'Lady' Montano ..." (8/27 7pm). The
    exhibition's words are a strict subset of the talk's, so both `_subset_match`
    and the 0.75 asymmetric-containment tier fuse them and the three-week span
    lands on the one-evening talk (e220817).
    """

    WEBSITE = 74
    EXHIBITION_URL = 'bklynlibrary.org/exhibitions/machel-montano-journey'
    TALK_URL = ('bklynlibrary.org/calendar/journey-soca-king-central-library-'
                'dweck-20260827-0700pm')

    def setUp(self):
        self.candidate = {'id': 220817, 'name': TALK, 'website_id': self.WEBSITE}
        self.candidate_slots = {('2026-08-27', '7pm')}
        self.crawl_slots = {('2026-08-22', '')}
        # The same extraction pass also emitted the talk itself.
        self.roster = [(1292759, TALK_RECRAWL), (1292787, EXHIBITION)]
        self.event_url_keys = {220817: {self.TALK_URL}}
        self.listing_url_keys = {(self.WEBSITE, 'bklynlibrary.org/calendar')}
        self.url_key_name_counts = {
            (self.WEBSITE, self.EXHIBITION_URL): 1,
            (self.WEBSITE, self.TALK_URL): 1,
        }

    def _veto(self, name=EXHIBITION, url_key=None, website_id=None,
              crawl_slots=None, roster=None, event_url_keys=None,
              candidate=None, candidate_slots=None):
        return merger._sibling_listing_veto(
            name,
            self.EXHIBITION_URL if url_key is None else url_key,
            self.WEBSITE if website_id is None else website_id,
            self.crawl_slots if crawl_slots is None else crawl_slots,
            1292787,
            self.candidate if candidate is None else candidate,
            self.candidate_slots if candidate_slots is None else candidate_slots,
            self.roster if roster is None else roster,
            self.listing_url_keys,
            self.url_key_name_counts,
            self.event_url_keys if event_url_keys is None else event_url_keys,
        )

    def test_names_still_look_similar_to_the_name_tiers(self):
        """The veto is needed precisely because no name tier rejects this pair."""
        self.assertTrue(are_names_similar(EXHIBITION, TALK))

    def test_exhibition_does_not_fuse_onto_the_talk(self):
        self.assertTrue(self._veto())

    def test_shared_occurrence_slot_wins(self):
        """A shared date+time is same-eventness whatever the names say."""
        self.assertFalse(self._veto(crawl_slots={('2026-08-27', '7pm')}))

    def test_no_clean_sibling_in_the_same_extraction_means_no_veto(self):
        """Without a row that already speaks for the event, this row may BE it."""
        self.assertFalse(self._veto(roster=[(1292787, EXHIBITION)]))

    def test_shared_permalink_means_no_veto(self):
        self.assertFalse(self._veto(url_key=self.TALK_URL))

    def test_event_without_its_own_permalink_is_not_vetoed(self):
        self.assertFalse(self._veto(event_url_keys={}))

    def test_listing_page_url_is_not_evidence(self):
        self.assertFalse(self._veto(url_key='bklynlibrary.org/calendar'))

    def test_relative_legacy_url_is_not_evidence(self):
        """A host-less key can never equal the absolute spelling of one page."""
        self.assertFalse(self._veto(url_key='/exhibitions/machel-montano-journey'))

    def test_url_carrying_many_names_is_not_evidence(self):
        counts = dict(self.url_key_name_counts)
        counts[(self.WEBSITE, self.EXHIBITION_URL)] = 40
        self.url_key_name_counts = counts
        self.assertFalse(self._veto())

    def test_cross_website_difference_is_free_and_never_vetoes(self):
        """Two sites always spell a URL differently; that is not evidence."""
        other = dict(self.candidate, website_id=999)
        self.assertFalse(self._veto(candidate=other))

    def test_fuller_title_of_the_same_event_still_merges(self):
        """The re-crawled talk (one extra word, leading run shared) is unaffected."""
        self.assertFalse(self._veto(name=TALK_RECRAWL, url_key=self.TALK_URL))



class TestSubEventKindVeto(unittest.TestCase):
    """A run must not swallow its own opening reception / artist talk.

    "<run>" vs "<run> Opening Reception" is invisible to `_is_containment_match`
    — it adds only two words (under SIBLING_VETO_MIN_EXTRA_WORDS) and leads with
    the run's exact title, which is the "fuller title of one event" escape that
    test makes on purpose. So `_sibling_listing_veto` returned False on its first
    line and every gallery's exhibition absorbed its opening: 11 live events on
    2026-08-31 (bitforms "ReLensing", BBG "Ancestral Ecologies", Society of
    Illustrators, Art Students League, Women's Studio Workshop, Putnam Arts
    Council). Measured over all 33,673 non-exact (event, crawl_event) name pairs
    reachable through event_sources: 94 pairs (0.28%) take the new shape.
    """

    WEBSITE = 5255
    RUN = 'ReLensing'
    RECEPTION = 'ReLensing Opening Reception'
    RUN_URL = 'bitforms.art/exhibition/relensing'
    RSVP_URL = 'luma.com/i5ww495a'

    def setUp(self):
        self.candidate = {'id': 238010, 'name': self.RUN, 'website_id': self.WEBSITE}
        self.candidate_slots = {('2026-09-10', '')}
        self.crawl_slots = {('2026-09-10', '6pm')}
        self.roster = [(1339393, self.RUN), (1339394, self.RECEPTION)]
        self.listing_url_keys = {(self.WEBSITE, 'bitforms.art/exhibitions')}
        self.url_key_name_counts = {
            (self.WEBSITE, self.RUN_URL): 1,
            (self.WEBSITE, self.RSVP_URL): 1,
        }
        self.event_url_keys = {238010: {self.RUN_URL}}

    def _veto(self, name=None, url_key=None, crawl_slots=None, roster=None,
              candidate=None, candidate_slots=None, event_url_keys=None):
        return merger._sibling_listing_veto(
            self.RECEPTION if name is None else name,
            self.RSVP_URL if url_key is None else url_key,
            self.WEBSITE,
            self.crawl_slots if crawl_slots is None else crawl_slots,
            1339394,
            self.candidate if candidate is None else candidate,
            self.candidate_slots if candidate_slots is None else candidate_slots,
            self.roster if roster is None else roster,
            self.listing_url_keys,
            self.url_key_name_counts,
            self.event_url_keys if event_url_keys is None else event_url_keys,
        )

    def test_name_tiers_fuse_the_pair_on_their_own(self):
        """The veto is needed because the raw-substring tier matches these."""
        self.assertTrue(are_names_similar(self.RUN, self.RECEPTION))

    def test_containment_test_is_blind_to_this_shape(self):
        """Why the veto never fired: two extra words, and a leading prefix."""
        self.assertFalse(merger._is_containment_match(self.RUN, self.RECEPTION))

    def test_reception_does_not_fuse_onto_the_run(self):
        self.assertTrue(self._veto())

    def test_shared_occurrence_slot_still_wins(self):
        """T binds both shapes: a one-night show keeps its '(Opening Night)'."""
        self.assertFalse(self._veto(crawl_slots=self.candidate_slots))

    def test_permalinks_alone_are_enough(self):
        """U without S — the talk is published in a pass of its own (BBG)."""
        self.assertTrue(self._veto(roster=[(1339394, self.RECEPTION)]))

    def test_sibling_alone_is_enough(self):
        """S without U — run and reception both live on listing pages (Putnam).

        Both URLs are the website's own crawl URLs, so neither is a permalink.
        """
        listing_only = dict(self.event_url_keys)
        listing_only[238010] = {'bitforms.art/exhibitions'}
        self.assertTrue(self._veto(url_key='bitforms.art/exhibitions',
                                   event_url_keys=listing_only))

    def test_same_permalink_and_no_sibling_does_not_veto(self):
        """Boffo: one crawl abbreviated 'Will Rawls Artist Talk' to 'Will Rawls'
        at the SAME URL — a re-spelling, not a satellite."""
        self.assertFalse(self._veto(url_key=self.RUN_URL,
                                    roster=[(1339394, self.RECEPTION)]))

    def test_doubled_kind_phrase_is_not_a_sub_event(self):
        """'Artist Talk - Artist Talk - X' is one listing emitted twice."""
        self.assertIsNone(merger._subevent_kind_extension(
            'Artist Talk - America, the Beautiful?',
            'Artist Talk - Artist Talk - America, the Beautiful?'))

    def test_leading_kind_phrase_is_recognized(self):
        self.assertEqual(
            merger._subevent_kind_extension('LIC Morphology',
                                            'Opening Reception: LIC Morphology'),
            'opening reception')

    def test_generic_run_nouns_are_filler(self):
        self.assertEqual(
            merger._subevent_kind_extension(
                'Circling In Situ', 'Circling In Situ: Exhibition Opening Reception'),
            'opening reception')

    def test_bare_opening_is_too_ambiguous_to_split(self):
        """A greenmarket's 'Opening' is its first market day, not a party."""
        self.assertIsNone(merger._subevent_kind_extension(
            'Poe Park Greenmarket', 'Poe Park Greenmarket Opening'))

    def test_ordinary_subtitle_is_not_a_kind_extension(self):
        self.assertIsNone(merger._subevent_kind_extension(
            'Hamlet', 'Hamlet: A Tragedy in Five Acts'))


class TestRehearsalKindVeto(unittest.TestCase):
    """A concert must not fuse with the donor rehearsal that prepares it.

    The NY Philharmonic calendar lists "Donor Rehearsal: <program>" (one
    morning, donors only) beside "<program>" (the public concerts) at two
    different pages. The names differ only by the leading kind phrase, so every
    name tier matched them: the Bruce Liu concerts of Dec 3-5 sat inside the
    hidden rehearsal row 267310 from 2026-09-26 to 2026-11-24, and the John
    Adams concerts fused into 338302 in the very run that repaired the first
    (cr 146554: ce 1825098 rehearsal, ce 1825099 concerts).
    """

    WEBSITE = 392
    CONCERT = 'John Adams & Víkingur Ólafsson'
    REHEARSAL = 'Donor Rehearsal: John Adams & Víkingur Ólafsson'
    CONCERT_URL = 'nyphil.org/concerts-tickets/2627/john-adams-and-vikingur-olafsson'
    REHEARSAL_URL = ('nyphil.org/concerts-tickets/2627/'
                     'donor-rehearsal-john-adams-and-vikingur-olafsson')
    CONCERT_SLOTS = {('2027-02-04', '7:30pm'), ('2027-02-05', '11am'),
                     ('2027-02-06', '7:30pm')}
    REHEARSAL_SLOTS = {('2027-02-04', '9:45am')}

    def _veto(self, name, url_key, crawl_slots, candidate_name, candidate_url,
              candidate_slots, roster=None, suppressed=False):
        candidate = {'id': 338302, 'name': candidate_name,
                     'website_id': self.WEBSITE, 'suppressed': int(suppressed)}
        return merger._sibling_listing_veto(
            name, url_key, self.WEBSITE, crawl_slots, 1825099, candidate,
            candidate_slots,
            [(1825098, self.REHEARSAL), (1825099, self.CONCERT)] if roster is None else roster,
            {(self.WEBSITE, 'nyphil.org/concerts-tickets/event-calendar')},
            {(self.WEBSITE, self.CONCERT_URL): 1, (self.WEBSITE, self.REHEARSAL_URL): 1},
            {338302: {candidate_url}},
        )

    def test_the_name_tiers_fuse_the_pair(self):
        """Why a veto is needed at all."""
        self.assertTrue(are_names_similar(self.CONCERT, self.REHEARSAL))
        self.assertFalse(merger._is_containment_match(self.CONCERT, self.REHEARSAL))

    def test_leading_rehearsal_phrase_is_a_kind(self):
        self.assertEqual(
            merger._subevent_kind_extension(self.CONCERT, self.REHEARSAL),
            'donor rehearsal')
        self.assertEqual(
            merger._subevent_kind_extension(
                'Bruce Liu Performs Tchaikovsky',
                'Donor Rehearsal: Bruce Liu Performs Tchaikovsky'),
            'donor rehearsal')

    def test_trailing_rehearsal_phrases_are_kinds(self):
        self.assertEqual(
            merger._subevent_kind_extension('La Bohème', 'La Bohème: Open Dress Rehearsal'),
            'open dress rehearsal')
        self.assertEqual(
            merger._subevent_kind_extension('Mahler 5', 'Mahler 5 Open Rehearsal'),
            'open rehearsal')

    def test_concert_does_not_join_the_rehearsal_row(self):
        """cr 146554: the rehearsal listing came first and made the row."""
        self.assertTrue(self._veto(
            self.CONCERT, self.CONCERT_URL, self.CONCERT_SLOTS,
            self.REHEARSAL, self.REHEARSAL_URL, self.REHEARSAL_SLOTS))

    def test_concert_does_not_join_a_hidden_rehearsal_row(self):
        """267310 was suppressed (donors only); later crawls kept feeding it."""
        self.assertTrue(self._veto(
            'Bruce Liu Performs Tchaikovsky',
            'nyphil.org/concerts-tickets/2627/bruce-liu-and-nielsen',
            {('2026-12-03', '7:30pm'), ('2026-12-04', '2pm'), ('2026-12-05', '7:30pm')},
            'Donor Rehearsal: Bruce Liu Performs Tchaikovsky',
            'nyphil.org/concerts-tickets/2627/donor-rehearsal-bruce-liu-performs-tchaikovsky',
            {('2026-12-03', '9:45am')},
            roster=[(1825099, 'Bruce Liu Performs Tchaikovsky')], suppressed=True))

    def test_rehearsal_does_not_join_the_concert_row(self):
        """The other arrival order: the concerts already have their row."""
        self.assertTrue(self._veto(
            self.REHEARSAL, self.REHEARSAL_URL, self.REHEARSAL_SLOTS,
            self.CONCERT, self.CONCERT_URL, self.CONCERT_SLOTS))

    def test_a_shared_slot_keeps_one_listing_together(self):
        """T still binds: a listing retitled '<show> Open Rehearsal' at the very
        date and clock of the row it matches is that row."""
        self.assertFalse(self._veto(
            self.REHEARSAL, self.REHEARSAL_URL, self.REHEARSAL_SLOTS,
            self.CONCERT, self.CONCERT_URL, self.REHEARSAL_SLOTS))

    def test_same_page_and_no_sibling_is_a_respelling(self):
        self.assertFalse(self._veto(
            self.REHEARSAL, self.CONCERT_URL, self.REHEARSAL_SLOTS,
            self.CONCERT, self.CONCERT_URL, self.CONCERT_SLOTS,
            roster=[(1825099, self.REHEARSAL)]))

    def test_bare_rehearsal_is_not_a_kind(self):
        self.assertIsNone(merger._subevent_kind_extension(
            'Brooklyn Community Chorus', 'Brooklyn Community Chorus Rehearsal'))
        self.assertIsNone(merger._subevent_kind_extension(
            'Streb Extreme Action', 'Streb Extreme Action Open Rehearsals'))


class SingleOccasionSignalTests(unittest.TestCase):
    """The name signal that says "this event is ONE occasion".

    Same signal `scripts/fix_single_occasion_events.py` auto-applies weekly
    (its DROP_SPAN / COLLAPSE_WEEKDAY buckets). Its deliberately-manual buckets
    must stay unrecognized here, or the guard would auto-fix what that script
    refuses to.
    """

    def test_real_regression_names_carry_the_signal(self):
        for name, expected in [
            ('Annual Juried Fine Arts Show Opening Reception', 'earliest'),
            ('Opening Celebration for Camille Henrot: Dogs', 'earliest'),
            ('GHP Artists Exhibition Opening Reception', 'earliest'),
            ('Opening Reception: Gen’ichirō Inokuma’s NYC Salon', 'earliest'),
            ('With Others Chef Residency Series Finale with Adam Purcell', 'latest'),
        ]:
            with self.subTest(name=name):
                self.assertEqual(merger._single_occasion_edge(name), expected)

    def test_closing_wins_over_a_co_occurring_opening_word(self):
        self.assertEqual(
            merger._single_occasion_edge('Closing Reception for the Opening Show'),
            'latest')

    def test_the_sweeps_manual_buckets_are_not_signals(self):
        """Ambiguous or polysemous names must never reach an automatic fix."""
        for name in ('Night One: Big Thief', 'Afropunk Day 2',
                     'Premiere: The Hours', 'Member Preview Hours',
                     'Adobe Premiere Workshop', 'Artist Talk with Ry Daddy',
                     'Curator Tour of the Collection', 'Press Preview'):
            with self.subTest(name=name):
                self.assertIsNone(merger._single_occasion_edge(name))

    def test_known_limitation_a_multi_day_grand_opening(self):
        """Documented, inherited from the sweep: 'opening day'/'grand opening'
        read as a single occasion, so a business's three-day grand-opening
        weekend would be collapsed to its first day. Same verdict the weekly
        sweep has been applying; recorded here so a change is deliberate."""
        self.assertEqual(
            merger._single_occasion_edge('Grand Opening Weekend'), 'earliest')

    def test_trailing_opening_closing_label_is_a_signal(self):
        """BL59: White Columns 211656's Sep 12 → Oct 24 span came back through
        a merge after the sweep dropped it, because only the sweep knew the
        trailing "— Opening" label. Same cases as the sweep's EDGE_SUFFIX_RE."""
        for name in ('Mieko Meguro, Eric Spencer, Juliette Collet — Opening',
                     'The Architecture of Genocide – Opening',
                     'Portraits—Opening',
                     'Unboxed: Black Fathers Art - Opening',
                     'Some Show — Opening Reception',
                     'Some Show — OPENING',
                     'Before We Call It Home (Opening)',
                     'Tith Kanitha: Journey into Clarity Exhibition Opening',
                     'Sebastian Ferruzo Gallery Opening',
                     'Riders Ready: The Science of BMX Exhibit Opening'):
            with self.subTest(name=name):
                self.assertEqual(merger._single_occasion_edge(name), 'earliest')
        for name in ('Some Show — Closing', 'Some Show - Closing Reception',
                     'Before We Call It Home (Closing)',
                     'Crossing Relations: Exhibition Closing'):
            with self.subTest(name=name):
                self.assertEqual(merger._single_occasion_edge(name), 'latest')

    def test_holiday_hours_and_show_titles_are_not_edge_labels(self):
        for name in ('Brooke Di Spirito presents Off-Broadway – The Opening',
                     'Museum Grand Re-Opening',
                     'Opening – 2026 Art by Construction Workers Show',
                     "Presidents' Day Opening",
                     'New Year’s Eve: Early Closing',
                     'Closing: Labor Day Weekend 2026',
                     'Delayed Opening',
                     "Disney's Mary Poppins - Press Opening",
                     'In Residence – West Harlem Arts Space Opening',
                     'Lecture: Long Island State Hospitals - Thirty Years After Closing',
                     'The Opening Act — Comedy Night Out'):
            with self.subTest(name=name):
                self.assertIsNone(merger._single_occasion_edge(name))

    def test_weekday_ticket_signal_is_exact(self):
        self.assertEqual(
            merger._single_occasion_weekday('Brooklyn World Wide (Friday Ticket)'), 4)
        self.assertEqual(
            merger._single_occasion_weekday('Fest 2026 — Saturday Ticket'), 5)
        self.assertIsNone(merger._single_occasion_weekday('General Admission Ticket'))

    def test_span_threshold_matches_the_sweep(self):
        d = date(2026, 10, 28)
        self.assertFalse(merger._is_multi_day_span(d, None))
        self.assertFalse(merger._is_multi_day_span(d, d))
        self.assertFalse(merger._is_multi_day_span(d, date(2026, 10, 29)))
        self.assertFalse(merger._is_multi_day_span(d, date(2026, 10, 30)))
        self.assertTrue(merger._is_multi_day_span(d, date(2026, 10, 31)))


class SingleOccasionGuardTests(unittest.TestCase):
    """`filter_single_occasion_occurrences` — the merge-time date guard.

    Datasets are the real `crawl_event_occurrences` rows behind the five events
    that the weekly sweep fixed on 2026-09-08 and that were all back on
    2026-09-15 (204117 Putnam, 222964 Public Art Fund, 234384 GHP,
    237978 Japan Society, 199544 With Others).
    """

    def test_white_columns_trailing_opening_span_is_refused(self):
        """BL59: e211656 '… — Opening' got the shows' Sep 12 → Oct 24 span
        (occurrence 1078499) back from a merge after the sweep dropped it."""
        kept, report = merger.filter_single_occasion_occurrences(
            'Mieko Meguro, Eric Spencer, Juliette Collet — Opening',
            'Mieko Meguro, Eric Spencer, Juliette Collet — Opening',
            [(date(2026, 9, 12), '18:00', None, '20:00'),
             (date(2026, 9, 12), '', date(2026, 10, 24), '')],
            {'2026-09-12'})
        self.assertEqual(kept, [(date(2026, 9, 12), '18:00', None, '20:00')])
        self.assertEqual(report['spans_dropped'], 1)

    def test_show_title_with_the_opening_keeps_its_run(self):
        span = [(date(2026, 10, 1), '', date(2026, 11, 15), '')]
        kept, report = merger.filter_single_occasion_occurrences(
            'Brooke Di Spirito presents Off-Broadway – The Opening',
            'Brooke Di Spirito presents Off-Broadway – The Opening', span, set())
        self.assertEqual(kept, span)
        self.assertEqual(report['spans_dropped'], 0)

    def test_putnam_parent_run_span_is_refused(self):
        """ce1188403 'Annual Juried Fine Arts Show' 10/17 → 11/8 into e204117."""
        kept, report = merger.filter_single_occasion_occurrences(
            'Annual Juried Fine Arts Show Opening Reception',
            'Annual Juried Fine Arts Show',
            [(date(2026, 10, 17), '', date(2026, 11, 8), '')],
            {'2026-10-17'})
        self.assertEqual(kept, [])
        self.assertEqual(report['spans_dropped'], 1)
        self.assertEqual(report['spans_collapsed'], 0)

    def test_public_art_fund_354_day_span_is_refused(self):
        """ce1371677 'Camille Henrot Dog Sculptures' 9/9 → 2027-08-29 into e222964.

        Neither a `_subevent_kind_extension` nor an `_is_containment_match`, so
        no name-shape veto can see it — the span's shape is the only signal.
        """
        self.assertIsNone(merger._subevent_kind_extension(
            'Camille Henrot Dog Sculptures',
            'Opening Celebration for Camille Henrot: Dogs'))
        kept, report = merger.filter_single_occasion_occurrences(
            'Opening Celebration for Camille Henrot: Dogs',
            'Camille Henrot Dog Sculptures',
            [(date(2026, 9, 9), '', date(2027, 8, 29), '')],
            {'2026-09-09'})
        self.assertEqual(kept, [])
        self.assertEqual(report['spans_dropped'], 1)

    def test_ghp_run_listing_keeps_the_reception_point_and_loses_the_span(self):
        """ce1394499 carried BOTH the run span and the reception's own point."""
        kept, report = merger.filter_single_occasion_occurrences(
            'GHP Artists Exhibition Opening Reception',
            'GHP Artists Exhibition 2026',
            [(date(2026, 11, 19), '', date(2026, 12, 13), ''),
             (date(2026, 11, 19), '5pm', None, '7pm')],
            {'2026-11-19'})
        self.assertEqual(kept, [(date(2026, 11, 19), '5pm', None, '7pm')])
        self.assertEqual(report['spans_dropped'], 1)

    def test_japan_society_cross_website_span_is_refused(self):
        """ce1382012 from aaartsalliance.org, 10/6 → 2027-01-10, into e237978."""
        kept, report = merger.filter_single_occasion_occurrences(
            'Opening Reception: Gen’ichirō Inokuma’s NYC Salon',
            "Gen'Ichiro Inokuma's Nyc Salon",
            [(date(2026, 10, 6), '', date(2027, 1, 10), '')],
            {'2026-10-06'})
        self.assertEqual(kept, [])
        self.assertEqual(report['spans_dropped'], 1)

    def test_with_others_finale_span_collapses_to_its_last_day(self):
        """Shape (a): the span arrived on the occasion's OWN crawl_event, and it
        is the only occurrence — so it collapses to the signalled edge instead
        of leaving a date-less event. 8/2 is what the sweep produced."""
        kept, report = merger.filter_single_occasion_occurrences(
            'With Others Chef Residency Series Finale with Adam Purcell',
            'With Others Chef Residency Series Finale with Adam Purcell',
            [(date(2026, 7, 29), '', date(2026, 8, 2), '')],
            ())
        self.assertEqual(kept, [(date(2026, 8, 2), '', None, '')])
        self.assertEqual(report['spans_collapsed'], 1)

    def test_span_only_opening_collapses_to_its_first_day(self):
        kept, report = merger.filter_single_occasion_occurrences(
            'Opening Reception: Beyond Dark Flow',
            'Opening Reception: Beyond Dark Flow',
            [(date(2026, 6, 4), '6:30pm', date(2026, 7, 10), '8:30pm')],
            ())
        self.assertEqual(kept, [(date(2026, 6, 4), '', None, '')])
        self.assertEqual(report['spans_collapsed'], 1)

    def test_a_dated_crawl_event_never_yields_a_dateless_event(self):
        """Every span-only single occasion must still contribute one date."""
        for name in ('X Opening Reception', 'X Closing Night', 'X Finale'):
            with self.subTest(name=name):
                kept, _ = merger.filter_single_occasion_occurrences(
                    name, name, [(date(2026, 5, 1), '', date(2026, 6, 1), '')], ())
                self.assertEqual(len(kept), 1)

    def test_no_collapse_once_the_event_already_holds_a_date(self):
        """The occasion's own dated row is the answer; don't invent an edge day."""
        kept, report = merger.filter_single_occasion_occurrences(
            'Show Opening Reception', 'Show',
            [(date(2026, 10, 1), '', date(2026, 11, 8), '')],
            {'2026-10-05'})
        self.assertEqual(kept, [])
        self.assertEqual(report['spans_collapsed'], 0)

    # ── clause B — the weekday-ticket signal
    def test_weekday_ticket_drops_the_festivals_other_days(self):
        kept, report = merger.filter_single_occasion_occurrences(
            'Brooklyn World Wide (Friday Ticket)',
            'Brooklyn World Wide',
            [(date(2026, 10, 2), '6pm', None, ''),   # Friday
             (date(2026, 10, 3), '6pm', None, ''),   # Saturday
             (date(2026, 10, 4), '6pm', None, '')],  # Sunday
            set())
        self.assertEqual(kept, [(date(2026, 10, 2), '6pm', None, '')])
        self.assertEqual(report['dates_dropped'], 2)

    def test_weekday_ticket_with_no_matching_day_is_left_alone(self):
        """The sweep sends this to REVIEW; the guard must not guess a day."""
        incoming = [(date(2026, 10, 3), '6pm', None, ''),
                    (date(2026, 10, 4), '6pm', None, '')]
        kept, report = merger.filter_single_occasion_occurrences(
            'Brooklyn World Wide (Friday Ticket)', 'Brooklyn World Wide',
            incoming, set())
        self.assertEqual(kept, incoming)
        self.assertEqual(report['dates_dropped'], 0)

    def test_weekday_ticket_honours_a_matching_day_already_on_the_event(self):
        kept, report = merger.filter_single_occasion_occurrences(
            'Brooklyn World Wide (Friday Ticket)', 'Brooklyn World Wide',
            [(date(2026, 10, 3), '6pm', None, '')],
            {'2026-10-02'})
        self.assertEqual(kept, [])
        self.assertEqual(report['dates_dropped'], 1)

    # ── clause C — a stated parent/sub pair may not teach the other a new date
    def test_run_listing_may_not_teach_the_reception_a_new_date(self):
        kept, report = merger.filter_single_occasion_occurrences(
            'ReLensing Opening Reception', 'ReLensing',
            [(date(2026, 8, 20), '6pm', None, ''),
             (date(2026, 8, 27), '6pm', None, '')],
            {'2026-08-20'})
        self.assertEqual(kept, [(date(2026, 8, 20), '6pm', None, '')])
        self.assertEqual(report['dates_dropped'], 1)

    def test_reception_listing_may_not_teach_the_run_a_new_date(self):
        """Symmetric: the guard runs whichever side is the receiving event."""
        kept, report = merger.filter_single_occasion_occurrences(
            'ReLensing', 'ReLensing Opening Reception',
            [(date(2026, 8, 19), '6pm', None, '')],
            {'2026-08-20'})
        self.assertEqual(kept, [])
        self.assertEqual(report['dates_dropped'], 1)

    def test_clause_c_needs_the_signal_asymmetry(self):
        """Two receptions of the same run are not a parent/sub pair."""
        incoming = [(date(2026, 8, 27), '6pm', None, '')]
        kept, report = merger.filter_single_occasion_occurrences(
            'ReLensing Opening Reception', 'ReLensing Closing Reception',
            incoming, {'2026-08-20'})
        self.assertEqual(kept, incoming)
        self.assertEqual(report['dates_dropped'], 0)

    def test_clause_c_needs_a_stated_kind_phrase(self):
        """An ordinary fuller title is not evidence of two happenings."""
        incoming = [(date(2026, 8, 27), '6pm', None, '')]
        kept, report = merger.filter_single_occasion_occurrences(
            'Hamlet Opening Reception',
            'Hamlet Opening Reception: A Tragedy in Five Acts',
            incoming, {'2026-08-20'})
        self.assertEqual(kept, incoming)
        self.assertEqual(report['dates_dropped'], 0)

    def test_clause_c_never_fires_on_a_brand_new_event(self):
        """With no stored dates there is nothing to measure "new" against."""
        incoming = [(date(2026, 8, 20), '6pm', None, ''),
                    (date(2026, 8, 27), '6pm', None, '')]
        kept, _ = merger.filter_single_occasion_occurrences(
            'ReLensing Opening Reception', 'ReLensing', incoming, set())
        self.assertEqual(kept, incoming)

    # ── shapes that must be left completely alone
    def test_an_overnight_pair_is_untouched(self):
        """e207536: 10/28 8pm + 10/29 12am is ONE overnight, two point rows."""
        incoming = [(date(2026, 10, 28), '8pm', None, ''),
                    (date(2026, 10, 29), '12am', None, '')]
        for name in ('Halloween Closing Party', 'Warehouse Rave'):
            with self.subTest(name=name):
                kept, report = merger.filter_single_occasion_occurrences(
                    name, name, incoming, {'2026-10-28'})
                self.assertEqual(kept, incoming)
                self.assertEqual(report, {'spans_dropped': 0, 'spans_collapsed': 0,
                                          'dates_dropped': 0})

    def test_night_and_day_numbered_siblings_are_untouched(self):
        incoming = [(date(2026, 7, 1), '8pm', None, ''),
                    (date(2026, 7, 2), '8pm', None, '')]
        for name in ('Big Thief: Night One', 'Afropunk Day 2'):
            with self.subTest(name=name):
                kept, _ = merger.filter_single_occasion_occurrences(
                    name, name, incoming, {'2026-07-01'})
                self.assertEqual(kept, incoming)

    def test_an_exhibition_keeps_its_own_run_span(self):
        """The inverse defect: never strip a span off a run. No signal, no guard."""
        incoming = [(date(2026, 11, 19), '', date(2026, 12, 13), '')]
        kept, report = merger.filter_single_occasion_occurrences(
            'GHP Artists Exhibition 2026', 'GHP Artists Exhibition 2026',
            incoming, {'2026-11-19'})
        self.assertEqual(kept, incoming)
        self.assertEqual(report['spans_dropped'], 0)

    def test_a_short_multi_day_reception_is_untouched(self):
        """Two-day is inside the sweep's threshold — not a run's shape."""
        incoming = [(date(2026, 6, 4), '6pm', date(2026, 6, 6), '8pm')]
        kept, report = merger.filter_single_occasion_occurrences(
            'Opening Reception: Beyond Dark Flow',
            'Opening Reception: Beyond Dark Flow', incoming, set())
        self.assertEqual(kept, incoming)
        self.assertEqual(report['spans_dropped'], 0)

    def test_empty_input_is_a_no_op(self):
        kept, report = merger.filter_single_occasion_occurrences(
            'X Opening Reception', 'X', [], {'2026-01-01'})
        self.assertEqual(kept, [])
        self.assertEqual(report, {'spans_dropped': 0, 'spans_collapsed': 0,
                                  'dates_dropped': 0})

    def test_extra_tuple_fields_survive(self):
        """The merge loop's occurrence tuples may carry a trailing sort_order."""
        kept, _ = merger.filter_single_occasion_occurrences(
            'X Opening Reception', 'X',
            [(date(2026, 5, 1), '', date(2026, 6, 1), '', 7)], ())
        self.assertEqual(kept, [(date(2026, 5, 1), '', None, '', 7)])


class SingleOccasionMergePathTests(unittest.TestCase):
    """Guard + `_merge_occurrences_into_event` over a real occurrence store.

    Exercising the predicate alone would prove nothing about what lands in
    `event_occurrences` — the write path has its own specificity ladder that
    can drop or promote a row the guard let through. These replay the merge
    loop's two steps in order against the same fake store the bare-clock tests
    use, and assert the rows that would be STORED.
    """

    FakeCursor = BareClockTwinTests.FakeCursor

    def _merge(self, event_name, incoming_name, existing, incoming):
        cursor = self.FakeCursor(existing)
        kept = merger.filter_single_occasion_occurrences(
            event_name, incoming_name, incoming,
            {str(row[0]) for row in existing})[0]
        merger._merge_occurrences_into_event(cursor, 1, kept)
        return sorted(cursor.rows, key=lambda r: (r[0], r[1]))

    def test_putnam_reception_keeps_only_its_own_evening(self):
        self.assertEqual(
            self._merge('Annual Juried Fine Arts Show Opening Reception',
                        'Annual Juried Fine Arts Show',
                        [(date(2026, 10, 17), '2pm', None, '5pm')],
                        [(date(2026, 10, 17), '', date(2026, 11, 8), '')]),
            [(date(2026, 10, 17), '2pm', None, '5pm')])

    def test_public_art_fund_reception_keeps_only_its_own_evening(self):
        self.assertEqual(
            self._merge('Opening Celebration for Camille Henrot: Dogs',
                        'Camille Henrot Dog Sculptures',
                        [(date(2026, 9, 9), '6pm', None, '7pm')],
                        [(date(2026, 9, 9), '', date(2027, 8, 29), '')]),
            [(date(2026, 9, 9), '6pm', None, '7pm')])

    def test_ghp_reception_keeps_only_its_own_evening(self):
        self.assertEqual(
            self._merge('GHP Artists Exhibition Opening Reception',
                        'GHP Artists Exhibition 2026',
                        [(date(2026, 11, 19), '5pm', None, '7pm')],
                        [(date(2026, 11, 19), '', date(2026, 12, 13), ''),
                         (date(2026, 11, 19), '5pm', None, '7pm')]),
            [(date(2026, 11, 19), '5pm', None, '7pm')])

    def test_japan_society_reception_keeps_only_its_own_evening(self):
        self.assertEqual(
            self._merge('Opening Reception: Gen’ichirō Inokuma’s NYC Salon',
                        "Gen'Ichiro Inokuma's Nyc Salon",
                        [(date(2026, 10, 6), '6pm', None, '')],
                        [(date(2026, 10, 6), '', date(2027, 1, 10), '')]),
            [(date(2026, 10, 6), '6pm', None, '')])

    def test_with_others_finale_stays_on_its_collapsed_day(self):
        """Re-crawls of the span-carrying source must be idempotent, not additive."""
        self.assertEqual(
            self._merge('With Others Chef Residency Series Finale with Adam Purcell',
                        'With Others Chef Residency Series Finale with Adam Purcell',
                        [(date(2026, 8, 2), '', None, '')],
                        [(date(2026, 7, 29), '', date(2026, 8, 2), '')]),
            [(date(2026, 8, 2), '', None, '')])

    def test_the_guard_is_idempotent_across_repeated_crawls(self):
        rows = [(date(2026, 10, 17), '2pm', None, '5pm')]
        for _ in range(3):
            rows = self._merge('Annual Juried Fine Arts Show Opening Reception',
                               'Annual Juried Fine Arts Show', rows,
                               [(date(2026, 10, 17), '', date(2026, 11, 8), '')])
        self.assertEqual(rows, [(date(2026, 10, 17), '2pm', None, '5pm')])

    def test_overnight_pair_survives_the_whole_path(self):
        self.assertEqual(
            self._merge('Halloween Closing Party', 'Halloween Closing Party',
                        [(date(2026, 10, 28), '8pm', None, '')],
                        [(date(2026, 10, 28), '8pm', None, ''),
                         (date(2026, 10, 29), '12am', None, '')]),
            [(date(2026, 10, 28), '8pm', None, ''),
             (date(2026, 10, 29), '12am', None, '')])

    def test_an_exhibitions_span_still_reaches_the_store(self):
        self.assertEqual(
            self._merge('GHP Artists Exhibition 2026', 'GHP Artists Exhibition 2026',
                        [(date(2026, 11, 19), '5pm', None, '7pm')],
                        [(date(2026, 11, 19), '', date(2026, 12, 13), '')]),
            [(date(2026, 11, 19), '', date(2026, 12, 13), ''),
             (date(2026, 11, 19), '5pm', None, '7pm')])


class SingleOccasionWiringTests(unittest.TestCase):
    """The guard is worthless if `merge_crawl_events` stops calling it.

    Both write paths must run it: the merge branch (the parent run's span
    arriving on a re-crawl) and the create branch (the span arriving on the
    occasion's own crawl_event, which would otherwise be baked in at creation).
    """

    def test_both_occurrence_write_paths_run_the_guard(self):
        source = inspect.getsource(merger.merge_crawl_events)
        self.assertIn('_apply_single_occasion_guard(', source)
        merge_call = source.index('_merge_occurrences_into_event(')
        create_call = source.index('db.insert_event_occurrences(')
        guarded = [m.start() for m in re.finditer(
            r'_apply_single_occasion_guard\(', source)]
        self.assertTrue(any(g < merge_call for g in guarded),
                        'merge branch writes occurrences without the guard')
        self.assertTrue(any(merge_call < g < create_call for g in guarded),
                        'create branch writes occurrences without the guard')

    def test_the_guard_delegates_to_the_shared_filter(self):
        self.assertIn('filter_single_occasion_occurrences(',
                      inspect.getsource(merger.merge_crawl_events))


if __name__ == "__main__":
    unittest.main()
