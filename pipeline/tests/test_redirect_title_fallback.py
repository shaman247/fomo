"""Reviewed-title redirect fallback (run 2026-11-16).

Ritmos 60 (w4462) lists one nightly party on Posh under several titles. Dedupe
merged "Colombian Latin Party at the Famous Ritmos 60 Bar Astoria" 307098 and
"Cocktails & Dance: …" 307097 into "Salsa on Steinway …" 255087 on 10-27. On
11-16 Posh re-slugged the instances, the same-capture veto refused the survivor
(its own listing was in the capture) and REDIRECT-LOSER-RELEASED let both
titles create new visible rows (330014/330015), which dedupe merged again.

Before creating an event the merger now sends a source to the survivor of a
still-hidden duplicate whose reviewed scope names the same publisher, exact
title and venue, when the survivor still runs one of the incoming slots
(`merger.reviewed_title_redirect_target`). The merge tests reuse the
REDIRECT-LOSER-RELEASED harness (BL14 fake cursor + same-capture veto).
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import merger
import test_bl14_redirect_routing as bl14
import test_redirect_loser_release as release

DUP, SURVIVOR, CE, VENUE = bl14.DUP, bl14.SURVIVOR, bl14.CE, bl14.VENUE


def scope(name=bl14.DUP_NAME, website_id=3, location_id=VENUE, policy=None):
    entry = dict(website_id=website_id, url='https://posh.test/e/party-1',
                 name=name.casefold(), location_id=location_id,
                 slots=[['2026-10-29', '5pm', '2026-10-29']])
    if policy:
        entry['policy'] = policy
    return json.dumps([entry])


class TitleFallbackMergeTests(unittest.TestCase):

    def run_merge(self, **kwargs):
        return release.SameCaptureOnSurvivorMergeTests('test_hidden_survivor_with_the_veto_'
                                                       'keeps_the_source_hidden').run_merge(**kwargs)

    def test_released_listing_with_a_reviewed_title_joins_the_survivor(self):
        # Two incoming dates; the survivor runs today's: the covers waiver fails,
        # the loser is released, and the reviewed title routes to the survivor.
        links, result = self.run_merge(survivor_days=0, ce_days=(0, 7),
                                       redirects=((DUP, SURVIVOR, scope()),))
        self.assertEqual(links, [(SURVIVOR, CE)])
        self.assertEqual(result, (0, 1))

    def test_without_a_reviewed_scope_the_release_still_creates(self):
        links, result = self.run_merge(survivor_days=0, ce_days=(0, 7))
        self.assertNotIn((SURVIVOR, CE), links)
        self.assertEqual(result, (1, 0))

    def test_survivor_that_stopped_running_the_slot_keeps_the_release(self):
        """BL94 Interval Walking vs Cardio Sculpt: no shared slot, no fallback."""
        links, result = self.run_merge(survivor_days=3, ce_days=(0, 7),
                                       redirects=((DUP, SURVIVOR, scope()),))
        self.assertNotIn((SURVIVOR, CE), links)
        self.assertEqual(result, (1, 0))

    def test_other_title_publisher_or_venue_keeps_the_release(self):
        for redirect in (scope(name='Free Member Mornings: Art of Manga'),
                         scope(website_id=4), scope(location_id=9999),
                         scope(policy='location_bridge_v1')):
            with self.subTest(redirect=redirect[:60]):
                links, result = self.run_merge(survivor_days=0, ce_days=(0, 7),
                                               redirects=((DUP, SURVIVOR, redirect),))
                self.assertNotIn((SURVIVOR, CE), links)
                self.assertEqual(result, (1, 0))

    def test_dismissed_pair_on_the_chain_blocks_the_fallback(self):
        links, result = self.run_merge(survivor_days=0, ce_days=(0, 7),
                                       redirects=((DUP, SURVIVOR, scope()),),
                                       dismissed=[(SURVIVOR, DUP)])
        self.assertNotIn((SURVIVOR, CE), links)


class TitleFallbackHelperTests(unittest.TestCase):

    def test_index_keeps_ordinary_scopes_with_a_venue(self):
        rows = [(1, scope()), (2, scope(policy='location_bridge_v1')),
                (3, scope(location_id=None)), (4, 'not json'), (5, None)]
        index = merger.reviewed_title_redirect_index(rows)
        self.assertEqual(index, {(3, bl14.DUP_NAME.casefold(), VENUE): {1}})

    def test_slots_overlap(self):
        held = {('2026-11-19', '5pm'), ('2026-11-20', '')}
        self.assertTrue(merger.slots_overlap({('2026-11-19', '5:00 PM')}, held))
        self.assertTrue(merger.slots_overlap({('2026-11-20', '9pm')}, held))
        self.assertTrue(merger.slots_overlap({('2026-11-19', '')}, held))
        self.assertFalse(merger.slots_overlap({('2026-11-19', '9pm')}, held))
        self.assertFalse(merger.slots_overlap({('2026-11-21', '5pm')}, held))
        self.assertFalse(merger.slots_overlap(set(), held))

    def target(self, index, *, routes=None, hidden=(1, 2), slots=None,
               name='Colombian Latin Party', website_id=4462, location_id=6207):
        routes = {1: 255087, 2: 255087} if routes is None else routes
        slots = {255087: {('2026-11-19', '5pm')}, 999: {('2026-11-19', '5pm')}} \
            if slots is None else slots
        return merger.reviewed_title_redirect_target(
            website_id, name, location_id, {('2026-11-19', '5pm'), ('2026-12-31', '5pm')},
            index, routes.get, lambda dup: dup in hidden, lambda eid: slots.get(eid, ()))

    def test_target_rules(self):
        key = (4462, 'colombian latin party', 6207)
        index = {key: {1, 2}}
        self.assertEqual(self.target(index), 255087)
        self.assertEqual(self.target(index, name='  COLOMBIAN  latin party '), 255087)
        self.assertIsNone(self.target(index, name='Colombian Latin Party NYC'))
        self.assertIsNone(self.target(index, website_id=1))
        self.assertIsNone(self.target(index, location_id=None))
        self.assertIsNone(self.target(index, hidden=()))  # un-suppressed rows are not losers
        self.assertIsNone(self.target(index, routes={}))  # BL14 rules declined
        self.assertIsNone(self.target(index, slots={}))   # survivor runs none of the slots
        self.assertIsNone(self.target(index, routes={1: 255087, 2: 999}))  # ambiguous


if __name__ == '__main__':
    unittest.main()
