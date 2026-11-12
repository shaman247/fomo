"""BL93: a pinned event is never re-pinned TO an organizer fallback (2026-11-08).

A listing whose venue is "TBD" / "TBA" / "Online" is pinned by the processor
to the publisher's linked office (`is_organizer_fallback_location`). Only the
URL-relaxed path consulted that, so a later NYC-DSA w591 listing dragged
canvasses already at the Financial District (306734), North Brooklyn (317476,
312064) and Flatbush (317491) onto the Midtown office 11582.
"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import merger

OFFICE, FIDI, PARK, BANDSHELL = 11582, 3001, 3002, 3003


class _Containment:
    """The bandshell sits inside the park; nothing else contains anything."""
    def contains(self, outer, inner):
        return (outer, inner) == (PARK, BANDSHELL)


def containment():
    return _Containment()


class FallbackRepinTests(unittest.TestCase):

    def repin(self, current, incoming, fallback, linked=(OFFICE,)):
        return merger.should_repin_location(current, incoming, set(linked), containment(),
                                            incoming_is_fallback=fallback)

    def test_specific_pin_never_moves_to_the_fallback_office(self):
        self.assertFalse(self.repin(FIDI, OFFICE, fallback=True))

    def test_a_named_office_listing_still_repins_as_before(self):
        # "NYC-DSA Midtown Office" named as the venue is not a fallback.
        self.assertTrue(self.repin(FIDI, OFFICE, fallback=False))

    def test_unpinned_event_takes_the_fallback(self):
        self.assertTrue(self.repin(None, OFFICE, fallback=True))

    def test_default_keeps_the_old_signature(self):
        self.assertTrue(merger.should_repin_location(FIDI, OFFICE, {OFFICE}, containment()))
        self.assertTrue(merger.should_repin_location(PARK, BANDSHELL, set(), containment()))

    def test_merge_passes_the_fallback_verdict_to_the_repin(self):
        """Wiring: the general merge path hands `incoming_is_fallback` over."""
        import test_bl14_redirect_routing as bl14
        seen = []
        real = merger.should_repin_location

        def spy(*args, **kwargs):
            seen.append(kwargs.get('incoming_is_fallback'))
            return real(*args, **kwargs)

        with patch.object(merger, 'is_organizer_fallback_location', return_value=True), \
                patch.object(merger, 'should_repin_location', side_effect=spy):
            bl14.RedirectRoutingMergeTests('test_cycle_declines').run_merge(redirects=())
        self.assertIn(True, seen)


if __name__ == '__main__':
    unittest.main()
