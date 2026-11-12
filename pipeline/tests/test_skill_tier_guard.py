"""Graded skill sessions stay apart (run 2026-11-08, `merger._skill_tiers_differ`).

A court calendar (w5278) lists concurrent sessions per skill tier, rating floor,
format and slot. `are_names_similar` and `same_capture_names_related` read them
as one event: "3.25+" normalizes to "3 25" and both halves drop as short tokens,
a SUBSET of level words passed `_level_variant_mismatch`, and only "Level N" was
a numbered level. Eight series fused; the 11-08 repair split them. Price tiers
of one session ("$5 / $15 / $20 …") carry none of the marks and still fold.

The pairs are the 11-08 w5278 capture's own titles (replayed in
`.scratch/run-20261108/fix-routing/velto_replay.py`).
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import merger

APART = [
    # rating floors
    ("DUPR Logged Intermediate Open Play 3.25+", "Intermediate Level 1 DUPR-Logged Open Play 3.0+"),
    ("DUPR Logged Intermediate Open Play 3.25+", "High Intermediate DUPR-Logged Open Play 3.5+"),
    ("Advanced Open Play 4.0+", "Advanced Open Play 4.25+"),
    # tiers (compound-aware, graded modifiers)
    ("Velto Fridays — Intermediate / Advanced Open Play",
     "Velto Fridays — Developing Intermediate Open Play 2.75+"),
    ("Intermediate+ Social Open Play — Coffee on Us",
     "Developing Intermediate Social Open Play — Coffee on Us"),
    ("Intermediate / Advanced Open Play", "Developing Intermediate Open Play 2.75+"),
    ("Beginner / Advanced Beginner Open Play", "Advanced Open Play 4.25+"),
    ("Advanced Open Play 4.0+", "Intermediate / Advanced Open Play"),
    ("Let's Talk: Intermediate Level via Zoom", "Let's Talk: High Intermediate Level via Zoom"),
    # session formats
    ("Intermediate Level 2 DUPR-Logged Open Play 3.25+", "Intermediate Open Play with Prizes 3.25+"),
    ("Developing Intermediate Open Play with Prizes 2.75+",
     "Developing Intermediate DUPR-Logged Open Play 2.75+"),
    ("Beginner / Advanced Beginner Open Play with Prizes", "Beginner / Advanced Beginner Open Play"),
    # different named slots
    ("Weekend Social Open Play + Challenge Court", "Friday Night Social Open Play + Challenge Court"),
    ("Beginner Wednesday PM Wheel Class", "Beginner Sunday PM Wheel Class"),
]

FOLD = [
    # price tiers of one session
    ("$15 Beginner / Advanced Beginner Open Play", "Beginner / Advanced Beginner Open Play"),
    ("$5 Beginner / Advanced Beginner Open Play", "$20 Beginner / Advanced Beginner Open Play"),
    ("$15 Open Play Beginner / Advanced Beginner", "Beginner / Advanced Beginner Open Play"),
    ("$15 Intermediate / Advanced Open Play", "Intermediate / Advanced Open Play"),
    ("$15 Developing Intermediate Open Play 2.75+", "Developing Intermediate Open Play 2.75+"),
    ("$20 Velto Fridays — Developing Intermediate Open Play 2.75+",
     "Velto Fridays — Developing Intermediate Open Play 2.75+"),
    # spelling variants of one session
    ("DUPR Logged Intermediate Open Play 3.25+", "Intermediate DUPR-Logged Open Play 3.25+"),
    ("Intermediate Open Play w/ Prizes 3.25+", "Intermediate Open Play with Prizes 3.25+"),
    # a rating or a slot on ONE side is a fuller title
    ("Women's Developing Intermediate Open Play", "Women's Developing Intermediate Open Play 2.75+"),
    ("Developing Intermediate Open Play 2.75+",
     "Velto Fridays — Developing Intermediate Open Play 2.75+"),
]

# Pre-existing level rulings that must not move (test_merger level cases).
UNCHANGED_SIMILAR = [
    ("Advanced Beginner Ballet", "Beginner Ballet"),
    ("West Coast Swing Beginner Boot Camp", "West Coast Swing for Beginners"),
    ("Computer Basics", "Computer Basic"),
    ("Excel Class", "Excel Class: Advanced"),
]


class SkillTierGuardTests(unittest.TestCase):

    def test_concurrent_graded_sessions_are_not_one_event(self):
        for a, b in APART:
            with self.subTest(a=a, b=b):
                self.assertTrue(merger._skill_tiers_differ(a, b))
                self.assertTrue(merger._skill_tiers_differ(b, a))
                self.assertFalse(merger.are_names_similar(a, b))
                self.assertFalse(merger.same_capture_names_related(a, b, a))

    def test_price_tiers_and_variants_of_one_session_fold(self):
        for a, b in FOLD:
            with self.subTest(a=a, b=b):
                self.assertFalse(merger._skill_tiers_differ(a, b))
                self.assertTrue(merger.are_names_similar(a, b))

    def test_existing_level_rulings_hold(self):
        for a, b in UNCHANGED_SIMILAR:
            with self.subTest(a=a, b=b):
                self.assertFalse(merger._skill_tiers_differ(a, b))
                self.assertTrue(merger.are_names_similar(a, b))

    def test_ungraded_names_never_fire(self):
        for a, b in (("Friday Night Jazz", "Saturday Night Jazz"),
                     ("Sunday Brunch", "Weekend Brunch"),
                     ("Open Play", "Open Play 3.25+"),
                     # A format word alone is not a grade (review 2026-11-12).
                     ("Youth Basketball Clinic", "Youth Basketball Clinic with Coach Dan"),
                     ("Social Security Clinic", "Social Security Info Session")):
            with self.subTest(a=a, b=b):
                self.assertFalse(merger._skill_tiers_differ(a, b))

    def test_profile(self):
        tiers, ratings, formats, periods = merger._skill_profile(
            "Velto Fridays — Beginner / Advanced Beginner DUPR-Logged Open Play 2.75+")
        self.assertEqual(tiers, {('', 'beginner')})
        self.assertEqual(ratings, {2.75})
        self.assertEqual(formats, {'dupr'})
        self.assertEqual(periods, {'friday'})
        self.assertEqual(merger._skill_profile("$15 Open Play 3.0+")[1], {3.0})
        self.assertEqual(merger._skill_profile("Tickets $3.50+ fees")[1], set())


if __name__ == '__main__':
    unittest.main()
