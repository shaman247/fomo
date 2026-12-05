#!/usr/bin/env python
"""Tests for scripts/due_tasks.py: which task blocks are scheduled, and the
warnings for blocks that can never fire as written.

Run: ./venv/bin/python pipeline/tests/test_due_tasks.py

The reader only schedules `## ` blocks below the first `---` rule, and only a
`pending` task is ever due. Until 2026-11-24 it said nothing about the rest:
23 task blocks sat above the rule in scheduled-tasks.md (new blocks had been
added at the top of the file) and 13 tasks were marked `open`, so ten overdue
checks never surfaced in a pipeline run.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import due_tasks

DOC = """# Scheduled Tasks

Intro text.

## Hidden task (w1): added at the top of the file

- Due: 2020-01-01
- Status: pending
- Recur: none

Body of the hidden task.

## Format

One task per heading:

```
## <short title>
- Due: YYYY-MM-DD
- Status: pending
```

Only tasks below the rule are scheduled.

---
## Overdue task (w2)

- Due: 2020-02-02
- Status: pending
- Recur: none

Do the thing.

## Open task (w3)

- Due: 2020-03-03
- Status: open
- Recur: none

## Future task (w4)

- Due: 2999-01-01
- Status: pending   # pending | done
- Recur: 90d

## Undated task (w5)

- Status: pending

## Finished task (w6)

- Due: 2020-06-06
- Status: done
"""


def _plain_print(*args, sep=' ', end='\n', file=None, flush=False):
    (file or sys.stdout).write(sep.join(str(a) for a in args) + end)


def run_main(text, *flags):
    """Run due_tasks.main() on `text`; return (exit_code, stdout).

    The script's `print` is pinned to a plain one for the call: in a full
    suite run a pipeline module has already replaced the builtin with a
    timestamping wrapper, which would prefix every line (and break --json).
    """
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, 'scheduled-tasks.md')
        with open(path, 'w') as f:
            f.write(text)
        out = io.StringIO()
        with patch.object(sys, 'argv', ['due_tasks.py', '--path', path, *flags]), \
                patch.object(due_tasks, 'print', _plain_print, create=True), \
                contextlib.redirect_stdout(out):
            code = due_tasks.main()
    return code, out.getvalue()


class ParseTasksTest(unittest.TestCase):
    def test_only_blocks_below_the_rule_are_tasks(self):
        tasks = due_tasks.parse_tasks(DOC)
        self.assertEqual([t['title'] for t in tasks], [
            'Overdue task (w2)', 'Open task (w3)', 'Future task (w4)',
            'Undated task (w5)', 'Finished task (w6)'])

    def test_task_dict_shape_is_unchanged(self):
        task = due_tasks.parse_tasks(DOC)[0]
        self.assertEqual(set(task), {'title', 'due', 'status', 'recur', 'body', 'line'})
        self.assertEqual((task['due'], task['status'], task['recur']),
                         ('2020-02-02', 'pending', 'none'))
        self.assertEqual(task['line'], DOC.splitlines().index('## Overdue task (w2)') + 1)
        self.assertIn('Do the thing.', task['body'])

    def test_inline_comment_is_stripped_from_a_field(self):
        future = due_tasks.parse_tasks(DOC)[2]
        self.assertEqual((future['status'], future['recur']), ('pending', '90d'))


class SkippedBlocksTest(unittest.TestCase):
    def test_task_shaped_block_above_the_rule_is_reported(self):
        skipped = due_tasks.skipped_blocks(DOC)
        self.assertEqual([b['title'] for b in skipped],
                         ['Hidden task (w1): added at the top of the file'])
        self.assertEqual(skipped[0]['line'], DOC.splitlines().index(
            '## Hidden task (w1): added at the top of the file') + 1)
        self.assertEqual(skipped[0]['due'], '2020-01-01')

    def test_format_docs_are_not_reported(self):
        # The Format section's Due line is inside a code fence, and a docs
        # heading with no Due is not task-shaped.
        titles = [b['title'] for b in due_tasks.skipped_blocks(DOC)]
        self.assertNotIn('Format', titles)
        self.assertNotIn('<short title>', titles)

    def test_file_without_a_rule_schedules_nothing_and_reports_every_task(self):
        text = "# Tasks\n\n## A\n\n- Due: 2020-01-01\n\n## B\n\n- Due: 2020-01-02\n\n## Notes\n\ntext\n"
        self.assertEqual(due_tasks.parse_tasks(text), [])
        self.assertEqual([b['title'] for b in due_tasks.skipped_blocks(text)], ['A', 'B'])

    def test_block_above_the_rule_does_not_take_fields_from_below_it(self):
        text = "## Docs\n\ntext\n\n---\n- Due: 2020-01-01\n\n## Real\n\n- Due: 2020-01-02\n"
        self.assertEqual(due_tasks.skipped_blocks(text), [])
        self.assertEqual([t['title'] for t in due_tasks.parse_tasks(text)], ['Real'])

    def test_later_rules_do_not_hide_tasks(self):
        text = "---\n## A\n\n- Due: 2020-01-01\n\n---\n\n## B\n\n- Due: 2020-01-02\n"
        self.assertEqual([t['title'] for t in due_tasks.parse_tasks(text)], ['A', 'B'])
        self.assertEqual(due_tasks.skipped_blocks(text), [])


class MainWarningsTest(unittest.TestCase):
    def test_text_output_leads_with_warnings(self):
        code, out = run_main(DOC)
        self.assertEqual(code, 0)   # one task is due
        lines = out.splitlines()
        self.assertEqual(lines[0], 'WARNINGS: 3 task(s) will not fire as written')
        self.assertIn("scheduled-tasks.md:5 task 'Hidden task (w1): added at the top of the file' "
                      "sits above the first '---' rule and is NOT scheduled", out)
        self.assertIn("task 'Open task (w3)' has Status 'open' and will never fire", out)
        self.assertIn("task 'Undated task (w5)' has missing/invalid Due: None", out)
        self.assertIn('DUE TASKS', out)
        due_lines = [l for l in lines if ' DUE ' in l]
        self.assertEqual(len(due_lines), 1)
        self.assertIn('Overdue task (w2)', due_lines[0])

    def test_json_output_carries_warnings(self):
        code, out = run_main(DOC, '--json')
        data = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual([t['title'] for t in data['tasks']], ['Overdue task (w2)'])
        self.assertEqual(sorted(w['kind'] for w in data['warnings']),
                         ['above_rule', 'malformed_due', 'unknown_status'])
        hidden = [w for w in data['warnings'] if w['kind'] == 'above_rule'][0]
        self.assertEqual((hidden['file'], hidden['line']), ('scheduled-tasks.md', 5))

    def test_warnings_do_not_change_the_exit_code(self):
        # Only a hidden, overdue block: nothing is due, so exit 1 as before,
        # but the warning still prints.
        text = "## Hidden\n\n- Due: 2020-01-01\n- Status: pending\n\n---\n## Later\n\n- Due: 2999-01-01\n"
        code, out = run_main(text)
        self.assertEqual(code, 1)
        self.assertIn('WARNINGS: 1 task(s) will not fire as written', out)
        self.assertIn('No scheduled tasks due', out)

    def test_clean_file_prints_no_warnings(self):
        text = "## Format\n\ndocs\n\n---\n## Due\n\n- Due: 2020-01-01\n- Status: pending\n\n## Done\n\n- Due: 2020-01-01\n- Status: done\n"
        code, out = run_main(text)
        self.assertEqual(code, 0)
        self.assertNotIn('WARNINGS', out)
        self.assertNotIn('⚠', out)
        code, out = run_main(text, '--json')
        self.assertEqual(json.loads(out)['warnings'], [])

    def test_done_task_without_a_due_date_is_not_warned(self):
        text = "---\n## Done\n\n- Status: done\n"
        code, out = run_main(text, '--json')
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)['warnings'], [])


if __name__ == '__main__':
    unittest.main()
