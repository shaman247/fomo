"""Tests for `site_profiles.resolve_notes` URL scoping (added 2026-08-26).

A source plugin is selected at CRAWL time from `website_urls.url`. Its
`extraction_notes` (the prompt guidance it wants attached to every extraction
of its content) were once resolved from `websites.base_url` instead. For a
profile with a `path_substr` those two disagree, because base_url is normally
the bare site root, so the notes silently never reached the model.

Notes must follow the URL the plugin actually matched, not the site root. The
plugin here is made up: the real ones are not in git.
"""

import os
import re
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import site_profiles


# A bare-root base_url next to the crawl URL that carries the path segment the
# profile is scoped to.
BASE = "https://groups.example/hikers/"
CRAWL = "https://groups.example/hikers/events/"
PROFILE = site_profiles.SiteProfile(
    'groups', re.compile(r'^groups\.example$'), path_substr='/events/',
    extraction_notes='PLUGIN NOTES')


class TestResolveNotesUrlScoping(unittest.TestCase):

    def setUp(self):
        registry = patch.object(site_profiles, 'PROFILES', [PROFILE])
        registry.start()
        self.addCleanup(registry.stop)

    def test_base_url_alone_misses_a_path_scoped_profile(self):
        """The precondition for the bug — kept so the fix can't be misread.

        base_url does not match the profile at all. If this ever starts
        matching, the scoping problem has moved rather than been fixed.
        """
        self.assertIsNone(site_profiles.resolve_profile(BASE))
        self.assertIsNotNone(site_profiles.resolve_profile(CRAWL))

    def test_crawl_url_in_candidates_restores_the_notes(self):
        notes = site_profiles.resolve_notes([BASE, CRAWL], "")
        self.assertIn("PLUGIN NOTES", notes)

    def test_site_notes_are_preserved_and_come_after(self):
        notes = site_profiles.resolve_notes([BASE, CRAWL],
                                            "site-specific note")
        self.assertIn("PLUGIN NOTES", notes)
        self.assertIn("site-specific note", notes)
        self.assertLess(notes.index("PLUGIN NOTES"),
                        notes.index("site-specific note"))

    def test_accepts_a_bare_string(self):
        """Backward compatibility — the old single-URL call must still work."""
        self.assertIn("PLUGIN NOTES",
                      site_profiles.resolve_notes(CRAWL, ""))

    def test_none_and_unmatched_urls_pass_notes_through_untouched(self):
        self.assertEqual("abc", site_profiles.resolve_notes(None, "abc"))
        self.assertEqual("abc", site_profiles.resolve_notes(
            ["https://example.org/whatever"], "abc"))
        self.assertEqual("", site_profiles.resolve_notes([], None))

    def test_first_matching_url_wins(self):
        """Order is significant: crawl URLs are passed before base_url."""
        notes = site_profiles.resolve_notes(
            ["https://example.org/nothing", CRAWL], "")
        self.assertIn("PLUGIN NOTES", notes)


if __name__ == '__main__':
    unittest.main()
