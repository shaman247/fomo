"""Merged-away rows must not keep collecting sources (run 2026-11-08).

The 11-08 merge linked fresh sources to 10 suppressed dedupe losers that have
an `event_merge_redirects` decision. Seven of them reached the BL14 handoff and
were refused by the same-capture veto on the survivor (a sibling listing of
the same capture, under another title, holds it), so the source stayed on the
HIDDEN loser:

- the survivor already ran every slot (w463 Sunday Skate Club 200548 and its
  per-night DICE listings; Recess Grove Jazz & Draw 255543; Mehanata Y2K
  Saturdays 276875 with the Thanksgiving Saturday): the listing now follows
  the redirect (`redirect_survivor_covers`);
- the survivor lacked the listing's slots (NYC Parks "Interval Walking
  Sessions" 311855 -> "Cardio Sculpt" 97638): the loser is released and the
  source is matched as if it were absent (`release_redirect_loser`).

SoHarlem 286367-286370 -> 314478: the survivor is itself suppressed (shop
hours). It now takes the source, which stays hidden there.

The merge tests reuse the BL14 fake-cursor harness.
"""
import sys
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import merger
import test_bl14_redirect_routing as bl14

DUP, SURVIVOR, CE = bl14.DUP, bl14.SURVIVOR, bl14.CE


class SameCaptureOnSurvivorMergeTests(unittest.TestCase):

    def run_merge(self, *, capture_conflict=True, **kwargs):
        """(links, merge result) for the BL14 shape with the survivor's capture veto."""
        harness = bl14.RedirectRoutingMergeTests('test_cycle_declines')
        results = []
        original_assert = harness.assertEqual

        def capture_result(first, second, *a, **kw):
            if second == (0, 1) and isinstance(first, tuple):
                results.append(first)  # the harness's merge-result check
                return None
            return original_assert(first, second, *a, **kw)

        harness.assertEqual = capture_result
        with ExitStack() as stack:
            if capture_conflict:
                stack.enter_context(patch.object(
                    merger, 'same_capture_reserving',
                    return_value=[(7, 'Cardio Sculpt', 'nycgovparks.org/events/x')]))
                # The capture's sibling holds the SURVIVOR only (by its title).
                stack.enter_context(patch.object(
                    merger, '_same_capture_conflict',
                    side_effect=lambda name, url_key, website_id, head, *a:
                        'Cardio Sculpt' if head == bl14.SURVIVOR_NAME else None))
            links, _relocations, _unarchived = harness.run_merge(**kwargs)
        return links, results[0]

    def test_survivor_running_every_slot_takes_the_listing_despite_the_veto(self):
        # Harness: the source and the survivor both run today at 2pm.
        links, result = self.run_merge(survivor_days=0)
        self.assertEqual(links, [(SURVIVOR, CE)])
        self.assertEqual(result, (0, 1))

    def test_survivor_lacking_the_slot_releases_the_hidden_duplicate(self):
        links, result = self.run_merge(survivor_days=7)
        self.assertNotIn((DUP, CE), links)
        self.assertNotIn((SURVIVOR, CE), links)
        self.assertEqual(result, (1, 0))  # a visible event of its own

    def test_without_the_veto_the_survivor_takes_it_as_before(self):
        links, _ = self.run_merge(capture_conflict=False, survivor_days=7)
        self.assertEqual(links, [(SURVIVOR, CE)])

    def test_hidden_survivor_with_the_veto_keeps_the_source_hidden(self):
        """Releasing would create a visible copy of a deliberately hidden family."""
        links, result = self.run_merge(
            survivor_days=7, survivor_state={SURVIVOR: (1, 0, bl14.VENUE, bl14.SURVIVOR_NAME)})
        self.assertEqual(links, [(DUP, CE)])
        self.assertEqual(result, (0, 1))

    def test_other_declines_still_keep_the_duplicate(self):
        for kwargs in ({'dismissed': [(SURVIVOR, DUP)]}, {'reviewed_owners': [DUP]},
                       {'survivor_venue': 9999}):
            with self.subTest(**{k: str(v) for k, v in kwargs.items()}):
                links, result = self.run_merge(survivor_days=7, **kwargs)
                self.assertEqual(links, [(DUP, CE)])
                self.assertEqual(result, (0, 1))


class HelperTests(unittest.TestCase):

    def test_survivor_covers_exact_dates_at_the_clock(self):
        covers = merger.redirect_survivor_covers
        held = {('2026-11-15', '8pm'), ('2026-11-22', '8pm')}
        self.assertTrue(covers({('2026-11-15', '8pm')}, held))
        self.assertTrue(covers({('2026-11-15', '8:00 PM')}, held))  # same clock, other spelling
        self.assertTrue(covers({('2026-11-15', '')}, held))       # unknown clock agrees
        self.assertTrue(covers({('2026-11-15', '9pm')}, {('2026-11-15', '')}))
        self.assertFalse(covers({('2026-11-15', '9pm')}, held))   # another clock
        self.assertFalse(covers({('2026-11-29', '8pm')}, held))   # weekday is not enough
        self.assertFalse(covers({('2026-11-15', '8pm'), ('2026-11-18', '9am')}, held))
        self.assertFalse(covers(set(), held))
        self.assertFalse(covers({('2026-11-15', '8pm')}, ()))

    def test_only_the_same_capture_decline_releases(self):
        release = merger.release_redirect_loser
        ok = dict(dateless=False, reviewed_match=False, vetoed_hidden_homes=())
        self.assertTrue(release('same_capture', **ok))
        for reason in (None, 'archived', 'cross_venue', 'dismissed', 'reviewed_owner'):
            self.assertFalse(release(reason, **ok))
        self.assertFalse(release('same_capture', **dict(ok, dateless=True)))
        self.assertFalse(release('same_capture', **dict(ok, reviewed_match=True)))
        self.assertFalse(release('same_capture', **dict(ok, vetoed_hidden_homes=(5,))))

    def test_route_decision_reasons(self):
        def decide(state, **kw):
            args = dict(duplicate_id=1, redirect_survivors={1: 2},
                        survivor_state=lambda eid: state, dismissed_pairs=set(),
                        reviewed_owner_ids=set(), location_id=10,
                        same_place_fn=lambda a, b: a == b)
            args.update(kw)
            return merger.redirect_route_decision(**args)

        live = {'suppressed': False, 'archived': False, 'location_id': 10, 'in_window': True}
        self.assertEqual(decide(live), (2, None))
        self.assertEqual(decide(dict(live, suppressed=True)), (2, None))
        self.assertEqual(decide(dict(live, archived=True)), (None, 'archived'))
        self.assertEqual(decide(live, location_id=11), (None, 'cross_venue'))
        self.assertEqual(decide(live, reviewed_owner_ids={1}), (None, 'reviewed_owner'))
        self.assertEqual(decide(live, dismissed_pairs={(1, 2)}), (None, 'dismissed'))
        self.assertEqual(decide(None), (None, 'missing'))
        self.assertEqual(decide(live, redirect_survivors={}), (None, 'no_chain'))


if __name__ == '__main__':
    unittest.main()
