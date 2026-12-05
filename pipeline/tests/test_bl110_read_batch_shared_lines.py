"""read-batch prints task-text lines that every packet repeats once (BL110 h, 2026-12-04).

A single-page listing packet carries the whole extraction rule text in its own
prompt, so a batch of 12 small gallery pages printed it 12 times (run1204 f28:
245,871 characters, 97,422 with the shared lines printed once).
"""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent_extraction as queue
import extractor

RULES = [f'- Rule {i}: extract every listed event and keep each listed date ({i}).' for i in range(40)]


def single_prompt(i, rules=RULES, notes=None, reference=True):
    parts = [f"Today's date is 2026-12-04. Currently, we are inspecting Gallery {i} (https://g{i}.test).", '']
    if reference:
        parts += ['REFERENCE - Previously extracted events (for naming consistency only):',
                  json.dumps([{'name': f'Show {i}', 'location': 'Shared Venue Name For All',
                               'hashtags': ['Art']}], indent=2), '',
                  'NOTE: The above is ONLY for reference to maintain consistent naming.', '']
    parts += ['Based on the website content below, extract all upcoming events. For each event, provide:']
    if notes:
        parts += ['', f'IMPORTANT: {notes}']
    parts += ['', f'IMPORTANT: Set request_id to "cr-{i}" in your response.', 'Rules:'] + list(rules)
    parts += ['', 'Website content:', '', f'Gallery {i} source: Show {i} on view Dec {i + 1}.',
              '- Rule 0: extract every listed event and keep each listed date (0).']
    return '\n'.join(parts)


class ReadBatchSharedLinesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        patcher = patch.object(queue, '_work_dir', Path(temp.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _queue(self, prompts):
        ids = []
        for prompt in prompts:
            with self.assertRaises(queue.AgentExtractionPending) as raised:
                queue.request(prompt, extractor.EventList)
            ids.append(raised.exception.request_id)
        manifest = queue.work_dir() / 'm.json'
        queue.atomic_json(manifest, [dict(request_id=i) for i in ids])
        return ids, manifest

    def _block(self, text, rid):
        start = text.index(f'===== PACKET {rid} =====')
        end = text.find('\n===== PACKET ', start + 10)
        return text[start:end if end > 0 else None]

    def test_rules_are_printed_once_and_every_packet_keeps_its_own_lines(self):
        prompts = [single_prompt(i, notes='Skip the members-only previews.' if i == 2 else None)
                   for i in range(6)]
        ids, manifest = self._queue(prompts)
        output, toc, chars = queue.read_batch(manifest)
        text = output.read_text()
        full, _, full_chars = queue.read_batch(manifest, output=queue.work_dir() / 'full.txt',
                                               share_prompt_lines=False)
        # Five of the six copies of the rules are gone.
        self.assertGreater(full_chars - chars, 4 * sum(len(rule) for rule in RULES))
        self.assertEqual(text.count('----- PROMPT LINES P1 -----'), 1)
        for rule in RULES[1:]:
            self.assertEqual(text.count(rule), 1)
        # Rule 0 is also printed by every source, which is never shared.
        self.assertEqual(text.count(RULES[0]), 1 + len(prompts))
        for i, (rid, prompt) in enumerate(zip(ids, prompts)):
            block = self._block(text, rid)
            self.assertIn('"prompt_lines":"P1"', block)
            self.assertIn(f'Currently, we are inspecting Gallery {i}', block)
            self.assertIn(f'Set request_id to "cr-{i}"', block)
            self.assertIn(f'"name": "Show {i}"', block)
            # JSON lines stay whole even when every packet repeats them.
            self.assertIn('"location": "Shared Venue Name For All"', block)
            self.assertIn(prompt[prompt.index('Website content:'):], block)
            self.assertEqual(json.loads(block.split('\n', 2)[1])['request_id'], rid)
        self.assertIn('Skip the members-only previews.', self._block(text, ids[2]))
        self.assertEqual(text.count('Skip the members-only previews.'), 1)
        self.assertEqual([entry['prompt_chars'] for entry in toc], [len(p) for p in prompts])
        # The full form still prints every prompt verbatim.
        full_text = full.read_text()
        for prompt in prompts:
            self.assertIn(prompt, full_text)

    def test_a_packet_missing_a_shared_line_is_printed_whole(self):
        prompts = [single_prompt(i) for i in range(11)]
        odd = single_prompt(11, rules=RULES[:-1])          # lacks the last rule
        ids, manifest = self._queue(prompts + [odd])
        text = queue.read_batch(manifest)[0].read_text()
        block = self._block(text, ids[-1])
        self.assertNotIn('prompt_lines', block)
        self.assertIn(odd, block)
        self.assertIn('"prompt_lines":"P1"', self._block(text, ids[0]))

    def test_lines_in_few_packets_stay_with_their_packets(self):
        prompts = [single_prompt(i, rules=RULES + ([f'- Extra rule only some sites carry, number {i % 2}.']))
                   for i in range(6)]
        ids, manifest = self._queue(prompts)
        text = queue.read_batch(manifest)[0].read_text()
        for i, rid in enumerate(ids):
            self.assertIn(f'- Extra rule only some sites carry, number {i % 2}.', self._block(text, rid))

    def test_small_groups_and_prompts_without_a_source_marker_are_unchanged(self):
        ids, manifest = self._queue([f'Extract "E{i}" from this page.\n\nBody {i}.' for i in range(3)])
        text = queue.read_batch(manifest)[0].read_text()
        self.assertNotIn('PROMPT LINES', text)
        ids, manifest = self._queue([single_prompt(i, rules=RULES[:2]) for i in range(2)])
        text = queue.read_batch(manifest)[0].read_text()
        self.assertNotIn('PROMPT LINES', text)      # saves less than SHARED_PROMPT_MIN_SAVING

    def test_split_uses_the_first_marker_line(self):
        head, source = queue._split_prompt('Rules here.\n\nPage content:\n\nBody\nWebsite content:\nmore')
        self.assertEqual(head, 'Rules here.\n\n')
        self.assertTrue(source.startswith('Page content:'))
        self.assertIsNone(queue._split_prompt('No marker at all. Website content: inline'))


if __name__ == '__main__':
    unittest.main()
