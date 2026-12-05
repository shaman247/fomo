"""The unmapped/MISMATCHED queue judges a pin by its NEWEST source (fix1204).

342566 "Day with(Out) Art 2026" (Allied Productions, w2057) was re-pinned by
hand to #8380 Allied Storefront (368 E 8th St). Its stored `location_name` still
said "Le Petit Versailles", its only source (ce 1847193) said "Allied
Productions" / "368 East 8th St. Storefront West", and the run1203 pass, reading
the stored label, re-routed it back to #4890 Le Petit Versailles.
"""
from pathlib import Path
import datetime
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import find_unmapped_events as fue  # noqa: E402


def allied_event(**changes):
    return dict(dict(id=342566, name='Day with(Out) Art 2026 World Aids Day',
                     location_id=8380, location_name='Le Petit Versailles', sublocation=None,
                     website_id=2057, website_name='Allied Productions',
                     venue_name='Allied Storefront',
                     venue_address='368 E 8th St, New York, NY 10009, USA',
                     venue_generic=0), **changes)


ALLIED_SOURCE = {'event_id': 342566, 'crawl_event_id': 1847193,
                 'location_name': 'Allied Productions',
                 'sublocation': '368 East 8th St. Storefront West',
                 'location_id': 8380, 'crawled_at': datetime.datetime(2026, 11, 30, 5, 10)}


class _FakeCursor:
    """Answers load_latest_sources' one query from a fixed row list."""

    def __init__(self, rows):
        self.rows = rows
        self._result = []

    def execute(self, _sql, params):
        wanted = set(params)
        self._result = [r for r in self.rows if r['event_id'] in wanted]

    def fetchall(self):
        return list(self._result)


class AddressAndSublocationAgreement(unittest.TestCase):

    def test_stale_label_alone_is_still_mismatched(self):
        self.assertEqual(fue.classify(allied_event(), {}, generic_names=set()), 'MISMATCHED')

    def test_sublocation_with_the_venue_address_agrees(self):
        ev = allied_event(sublocation='368 East 8th St. Storefront West')
        self.assertIsNone(fue.classify(ev, {}, generic_names=set()))

    def test_label_spelling_the_address_differently_agrees(self):
        ev = allied_event(location_name='368 East 8th Street')
        self.assertIsNone(fue.classify(ev, {}, generic_names=set()))

    def test_other_address_does_not_agree(self):
        ev = allied_event(location_name='Le Petit Versailles', sublocation='247 E 2nd St')
        self.assertEqual(fue.classify(ev, {}, generic_names=set()), 'MISMATCHED')

    def test_sublocation_naming_the_venue_agrees(self):
        ev = allied_event(location_name='Hillsborough Branch Library',
                          sublocation='Flounder Brewing Co (offsite)',
                          venue_name='Flounder Brewing Co.',
                          venue_address='2 Clerico Ln Bldg 4, Hillsborough Township, NJ 08844')
        self.assertIsNone(fue.classify(ev, {}, generic_names=set()))

    def test_generic_pin_ignores_address_agreement(self):
        ev = allied_event(location_name='368 East 8th Street', venue_generic=1,
                          venue_name='East Village')
        self.assertEqual(fue.classify(ev, {}, generic_names=set()), 'GENERIC')

    def test_address_keys(self):
        self.assertEqual(fue._address_keys('368 East 8th St. Storefront West'),
                         fue._address_keys('368 E 8th St, New York, NY'))
        self.assertTrue(fue._address_keys('1467 Rockaway Parkway')
                        & fue._address_keys('1467 Rockaway Pkwy, Brooklyn, NY 11236'))
        self.assertFalse(fue._address_keys('247 E 2nd St') & fue._address_keys('368 E 8th St'))


class NewestSourceDecides(unittest.TestCase):

    def test_342566_drops_out_when_newest_source_agrees(self):
        flagged = fue.classify_events(_FakeCursor([ALLIED_SOURCE]), [allied_event()], {})
        self.assertEqual(flagged, [])

    def test_still_flagged_when_newest_source_also_disagrees(self):
        source = dict(ALLIED_SOURCE, location_name='Le Petit Versailles', sublocation=None,
                      location_id=None)
        flagged = fue.classify_events(_FakeCursor([source]), [allied_event()], {})
        self.assertEqual([issue for issue, _e in flagged], ['MISMATCHED'])

    def test_newest_by_crawl_time_wins(self):
        older = dict(ALLIED_SOURCE, crawl_event_id=1700000, location_name='Le Petit Versailles',
                     sublocation=None, crawled_at=datetime.datetime(2026, 11, 1))
        latest = fue.load_latest_sources(_FakeCursor([ALLIED_SOURCE, older]), [342566])
        self.assertEqual(latest[342566]['crawl_event_id'], 1847193)

    def test_view_reports_the_stale_label(self):
        view = fue.with_latest_source(allied_event(), ALLIED_SOURCE)
        self.assertEqual(view['location_name'], 'Allied Productions')
        self.assertEqual(view['stored_location_name'], 'Le Petit Versailles')
        self.assertEqual(view['sublocation'], '368 East 8th St. Storefront West')

    def test_blank_source_label_keeps_the_stored_one(self):
        view = fue.with_latest_source(allied_event(), dict(ALLIED_SOURCE, location_name=''))
        self.assertEqual(view['location_name'], 'Le Petit Versailles')
        self.assertNotIn('stored_location_name', view)

    def test_no_cursor_keeps_stored_verdicts(self):
        flagged = fue.classify_events(None, [allied_event()], {})
        self.assertEqual([issue for issue, _e in flagged], ['MISMATCHED'])


class SuggestionMarksSourcePinnedRows(unittest.TestCase):

    def test_source_pinned_suggestion_is_marked(self):
        orig = fue.get_location_id
        fue.get_location_id = lambda *a, **k: {'id': 4890}
        try:
            view = fue.with_latest_source(
                allied_event(), dict(ALLIED_SOURCE, location_name='Le Petit Versailles',
                                     sublocation=None))
            fix = fue.maybe_suggest_fix(view, {}, {4890: {'name': 'Le Petit Versailles',
                                                         'address': '247 E 2nd St'}})
        finally:
            fue.get_location_id = orig
        self.assertEqual(fix['id'], 4890)
        self.assertTrue(fix['source_pinned'])
        self.assertEqual(fix['source_ce'], 1847193)


if __name__ == '__main__':
    unittest.main()
