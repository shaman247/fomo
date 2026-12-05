"""A fused series record keeps the tags most of its sessions carry (2026-11-18).

`group_event_occurrences` seeds a group from its first row. With sessions whose
content differs, the series wore the first session's tags (and emoji) under
another session's description: ce1642182 "20s & 30s Book Club" carried
Halloween + Horror (October's The Amityville Horror) beside November's text.

Run: ./venv/bin/python pipeline/tests/test_shared_session_tags.py
"""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import processor
from processor import group_event_occurrences
from session_details import shared_session_emoji, shared_session_tags

LIB = 4321
URL = 'https://library.example/event/'


def _row(date, tags, description='', name='20s & 30s Book Club', emoji='📚', url='', start='7pm'):
    return {'name': name, 'location': 'Six Harbors Brewing Co.', 'location_id': LIB,
            'url': url, 'start_date': date, 'start_time': start, 'end_date': '', 'end_time': '',
            'description': description, 'tags': list(tags), 'emoji': emoji}


OCT = "Librarians lead a discussion of The Amityville Horror. Wear a Halloween costume."
NOV = "Librarians lead a discussion of The Spellshop; the author joins via Zoom."


class SharedSessionTagsTests(unittest.TestCase):
    def test_two_sessions_keep_what_both_share(self):
        rows = [_row('2026-10-27', ['Literature', 'Book Club', 'Halloween', 'Horror', 'Occasion'], OCT),
                _row('2026-11-24', ['Literature', 'Book Club', 'Fantasy'], NOV)]
        self.assertEqual(shared_session_tags(rows), ['Literature', 'Book Club'])

    def test_majority_of_three(self):
        rows = [_row('2026-10-27', ['Family', 'Kids', 'Crafts', 'Halloween', 'Occasion', 'Art']),
                _row('2026-11-10', ['Family', 'Kids', 'Crafts', 'Art']),
                _row('2026-12-08', ['Family', 'Kids', 'Art', 'Free'])]
        self.assertEqual(shared_session_tags(rows), ['Family', 'Kids', 'Crafts', 'Art'])

    def test_one_record_flattened_into_rows_outweighs_an_edition(self):
        # A 4-date series record (rows share its tags) beside one themed date.
        rows = [_row(d, ['Dance', 'Salsa', 'Nightlife']) for d in
                ('2026-10-23', '2026-11-06', '2026-11-13', '2026-11-20')]
        rows.append(_row('2026-10-30', ['Dance', 'Salsa', 'Nightlife', 'Halloween', 'Occasion']))
        self.assertEqual(shared_session_tags(rows), ['Dance', 'Salsa', 'Nightlife'])

    def test_rows_of_one_session_pool_their_tags(self):
        # A listing card and its detail block describe the same slot.
        rows = [_row('2026-11-24', ['Literature']), _row('2026-11-24', ['Literature', 'Book Club']),
                _row('2026-12-22', ['Literature', 'Book Club'])]
        self.assertIsNone(shared_session_tags(rows))  # both sessions agree once pooled

    def test_agreeing_or_single_sessions_are_left_alone(self):
        self.assertIsNone(shared_session_tags([_row('2026-11-24', ['Literature'])]))
        self.assertIsNone(shared_session_tags([_row('2026-11-24', ['Literature', 'Free']),
                                               _row('2026-12-22', ['Free', 'Literature'])]))

    def test_sessions_sharing_nothing_keep_the_seed(self):
        self.assertIsNone(shared_session_tags([_row('2026-11-24', ['Film', 'Horror']),
                                               _row('2026-12-22', ['Literature'])]))

    def test_rows_without_tags_do_not_count(self):
        rows = [_row('2026-11-24', ['Literature']), {'name': 'x', 'start_date': '2026-12-22'}]
        self.assertIsNone(shared_session_tags(rows))


class SharedSessionEmojiTests(unittest.TestCase):
    def test_emoji_follows_the_chosen_description(self):
        rows = [_row('2026-10-27', [], OCT, emoji='🎃'), _row('2026-11-24', [], NOV, emoji='📚')]
        self.assertEqual(shared_session_emoji({'description': NOV}, rows), '📚')
        self.assertEqual(shared_session_emoji({'description': OCT}, rows), '🎃')
        self.assertIsNone(shared_session_emoji({'description': 'A series overview.'}, rows))


class GroupingTests(unittest.TestCase):
    def group(self, rows, roots=frozenset({'literature', 'film', 'dance'})):
        with patch.object(processor, '_load_tag_ancestor_map', return_value=({}, set(roots))):
            return group_event_occurrences(rows)

    def test_book_club_series_drops_one_months_theme(self):
        with patch('session_details.date') as today:
            today.today.return_value.isoformat.return_value = '2026-11-18'
            events = self.group([
                _row('2026-10-27', ['Literature', 'Book Club', 'Halloween', 'Horror', 'Occasion'],
                     OCT, emoji='🎃'),
                _row('2026-11-24', ['Literature', 'Book Club'], NOV)])
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event['tags'], ['Literature', 'Book Club'])
        self.assertEqual(event['description'], NOV)
        self.assertEqual(event['emoji'], '📚')
        self.assertEqual(len(event['occurrences']), 2)

    def test_uniform_series_is_untouched(self):
        rows = [_row(d, ['Dance', 'Salsa', 'Free'], 'Weekly social.', name='Salsa Social', emoji='💃')
                for d in ('2026-11-20', '2026-11-27')]
        event = self.group(rows)[0]
        self.assertEqual(event['tags'], ['Dance', 'Salsa', 'Free'])
        self.assertEqual(event['emoji'], '💃')

    def test_other_fallback_when_no_root_is_shared(self):
        rows = [_row('2026-11-20', ['Film', 'Free', 'Horror'], 'A scary movie.', name='Movie Night'),
                _row('2026-11-27', ['Literature', 'Free'], 'Read along.', name='Movie Night')]
        event = self.group(rows)[0]
        self.assertEqual(event['tags'], ['Free', 'Other'])


class MultiDateTagRuleTests(unittest.TestCase):
    """The extractor is told the same thing: a tag must hold for every listed date."""

    def test_every_tag_instruction_carries_the_rule(self):
        import extractor
        for name in ('VISION_INSTRUCTIONS_TEMPLATE', 'ENRICHMENT_PROMPT_TEMPLATE', 'SINGLE_PROMPT_TEMPLATE'):
            self.assertIn('each tag must hold for every one of them', getattr(extractor, name), name)
        for model in (extractor.Event, extractor.EventEnrichment, extractor.SingleEventExtraction):
            self.assertIn('each tag must hold for every date',
                          model.model_fields['hashtags'].description)


if __name__ == '__main__':
    unittest.main()
