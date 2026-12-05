"""A process_images site whose plugin marks images optional extracts as text when
its capture names no image; every other no-image case still fails closed."""
import asyncio
import re
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent_extraction as queue
import extractor
import site_profiles


class ImagesOptionalTests(unittest.TestCase):
    TEXT = '### [Chair Yoga](https://example.test/e/1)\nDecember 9, 2026 at 10am.\n' + 'Program text. ' * 60
    IMAGE = '\n![Preview of PDF page 1](https://example.test/uploads/december.jpg)\n'

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        previous = queue.work_dir()
        self.addCleanup(queue.configure, previous)
        queue.configure(Path(temporary.name))
        queue.atomic_json(Path(temporary.name) / 'run.json', {
            'reference_date': '2026-12-03',
            'prompt_snapshot': queue.snapshot_prompts(extractor.prompt_templates())})

    def prepare(self, source, optional, images=(None, 0)):
        cursor = MagicMock()
        cursor.fetchone.return_value = (1, None, None, False, None, None)
        self.vision = AsyncMock(return_value=images)
        with patch.object(extractor, '_profile_candidate_urls', return_value=['https://example.test/events/']), \
                patch.object(extractor.db, 'get_crawled_content', return_value=source), \
                patch.object(extractor.db, 'find_prior_crawl_with_same_content', return_value=None), \
                patch.object(site_profiles, 'images_optional_for', return_value=optional), \
                patch.object(extractor, 'prepare_vision_content', new=self.vision):
            return asyncio.run(extractor.prepare_extraction(
                cursor, 7, 'Venue', notes='', use_vision=True, base_url='https://example.test/'))

    def test_no_images_fails_closed_by_default(self):
        prep = self.prepare(self.TEXT, optional=False)
        self.assertEqual(prep.error, 'No usable images for vision extraction')

    def test_optional_images_and_none_named_extracts_as_text(self):
        prep = self.prepare(self.TEXT, optional=True)
        self.assertIsNone(prep.error)
        self.assertNotEqual(prep.extraction_type, 'vision')
        self.vision.assert_not_called()

    def test_optional_images_but_a_named_image_is_unusable_still_fails(self):
        prep = self.prepare(self.TEXT + self.IMAGE, optional=True)
        self.assertEqual(prep.error, 'No usable images for vision extraction')

    def test_optional_images_present_stay_vision(self):
        prep = self.prepare(self.TEXT + self.IMAGE, optional=True,
                            images=([{'inline_data': {'mime_type': 'image/png', 'data': 'eA=='}}], 1))
        self.assertIsNone(prep.error)
        self.assertEqual(prep.extraction_type, 'vision')

    def test_profile_flag_defaults_off_and_resolves_by_url(self):
        self.assertFalse(site_profiles.images_optional_for('https://example.test/events/'))
        profile = site_profiles.SiteProfile(name='t', host_re=re.compile('x'), images_optional=True)
        with patch.object(site_profiles, 'resolve_profile', return_value=profile):
            self.assertTrue(site_profiles.images_optional_for(['https://example.test/events/']))


if __name__ == '__main__':
    unittest.main()
