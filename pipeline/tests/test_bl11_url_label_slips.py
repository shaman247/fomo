"""Neighbour-link slips are restored from the source's own link labels (BL11)."""
import contextlib
import io
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from extractor import repair_url_label_slips

def repair(case):
    response = json.dumps({'events': case['events']})
    with contextlib.redirect_stdout(io.StringIO()):
        out = repair_url_label_slips(case['content'], response)
    return response, json.loads(out)['events']


class UrlLabelSlipTests(unittest.TestCase):
    PAGE = '\n'.join(f'### [{name}](https://example.test/node/{n})\nDec {n}, 2026\nText.\n'
                     for n, name in ((1, 'Health Workshop'), (2, 'Drawing for Beginners'), (3, 'Chess Club')))

    def events(self, *numbers):
        names = ('Health Workshop', 'Drawing for Beginners', 'Chess Club')
        return [{'name': name, 'url': f'https://example.test/node/{n}'} for name, n in zip(names, numbers)]

    def test_shifted_card_gets_the_link_its_title_labels(self):
        _, events = repair({'content': self.PAGE, 'events': self.events(2, 2, 3)})
        self.assertEqual(events, self.events(1, 2, 3))

    def test_records_that_own_their_links_are_untouched(self):
        _, events = repair({'content': self.PAGE, 'events': self.events(1, 2, 3)})
        self.assertEqual(events, self.events(1, 2, 3))

    def test_unparseable_or_empty_responses_pass_through(self):
        self.assertEqual(repair_url_label_slips('[A](https://a.example/1)', 'not json'), 'not json')
        self.assertEqual(repair_url_label_slips('', '{"events": []}'), '{"events": []}')


if __name__ == '__main__':
    unittest.main()
