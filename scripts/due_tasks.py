#!/usr/bin/env python3
"""List scheduled tasks that are due, from .claude/scheduled-tasks.md and
.claude/recurring-checks.md.

The daily /run-pipeline command runs this at Step 0 to find date-triggered
maintenance tasks (recrawls, annual gate bumps, deferred-site tests, etc.) that
should be performed today. Detection is deterministic here rather than relying
on the model eyeballing dates.

Task file format (both files) — one task per `## ` heading:

    ## <title>
    - Due: YYYY-MM-DD
    - Status: pending          # pending | done
    - Recur: none              # none | annual | <N>d  (e.g. 365d)
    <freeform action steps, SQL, commands ...>

A task is DUE when Status == pending and Due <= today. After performing a task,
mark `Status: done` (or, for a recurring task, bump `Due` forward by the Recur
interval and leave Status: pending) — see /run-pipeline Step 0.

Usage:
    python scripts/due_tasks.py            # human-readable list of due tasks
    python scripts/due_tasks.py --all      # every task with computed state
    python scripts/due_tasks.py --json     # machine-readable due tasks
Exit code: 0 if any task is due, 1 if none (so callers can branch on it).

Warnings: a task that can never fire as written is reported, in a WARNINGS block
ahead of the list (or under "warnings" with --json), whatever the mode:
  - a task block above the first `---` rule (only blocks below it are read);
  - a Status other than pending or done (only `pending` is ever due);
  - a pending task whose Due is missing or not a date.
Warnings do not change the exit code.
"""
import argparse
import datetime as dt
import json
import os
import re
import sys

_CLAUDE_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".claude",
)
# Externally gated one-offs live in scheduled-tasks.md; cadence-driven checks in
# recurring-checks.md. backlog.md (undated engineering work) and decisions.md
# (settled rulings) are deliberately NOT read here.
DEFAULT_PATHS = [
    os.path.join(_CLAUDE_DIR, "scheduled-tasks.md"),
    os.path.join(_CLAUDE_DIR, "recurring-checks.md"),
]

FIELD_RE = re.compile(r"^-\s*(Due|Status|Recur)\s*:\s*(.+?)\s*$", re.IGNORECASE)
# Trailing inline comment in a field value, e.g. "pending   # pending | done".
INLINE_COMMENT_RE = re.compile(r"\s+#.*$")


VALID_STATUSES = ("pending", "done")


def _scan_blocks(text):
    """Return every `## ` block outside fenced code as a task dict.

    `above_rule` is True for a block that starts before the first `---`
    horizontal rule. The header and format docs sit there, and nothing above
    the rule is scheduled. Lines inside ``` fenced code blocks are ignored so
    the format example doesn't get parsed as a real task.
    """
    blocks = []
    current = None
    started = False   # have we passed the first `---` rule?
    in_fence = False
    for lineno, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if not started and stripped == "---":
            started = True
            if current:   # a block never continues across the rule
                blocks.append(current)
                current = None
            continue
        if raw.startswith("## "):
            if current:
                blocks.append(current)
            current = {
                "title": raw[3:].strip(),
                "due": None, "status": "pending", "recur": "none",
                "body": [], "line": lineno, "above_rule": not started,
            }
            continue
        if current is None:
            continue
        m = FIELD_RE.match(stripped)
        if m:
            key = m.group(1).lower()
            val = INLINE_COMMENT_RE.sub("", m.group(2)).strip()
            current[key] = val
        else:
            current["body"].append(raw)
    if current:
        blocks.append(current)
    return blocks


def parse_tasks(text):
    """Return a list of {title, due, status, recur, body, line} task dicts.

    Tasks are the `## ` headings BELOW the first `---` horizontal rule (the
    header/format docs sit above it).
    """
    return [{k: v for k, v in b.items() if k != "above_rule"}
            for b in _scan_blocks(text) if not b["above_rule"]]


def skipped_blocks(text):
    """Return the task-shaped blocks that parse_tasks() does not schedule.

    A block is task-shaped when its `## ` heading carries a `Due` field. One
    that starts above the first `---` rule (or anywhere in a file that has no
    rule) is never read. New blocks added "at the top of the file" land there:
    23 tasks sat unread in scheduled-tasks.md until 2026-11-24, ten of them
    overdue. The Format section's own example is inside a code fence, so it is
    not reported.
    """
    return [b for b in _scan_blocks(text) if b["above_rule"] and b["due"] is not None]


def parse_due(val):
    if not val:
        return None
    try:
        return dt.date.fromisoformat(val.strip())
    except ValueError:
        return None


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--path", action="append", dest="paths",
                    help="task file to read (repeatable; default: both queue files)")
    ap.add_argument("--all", action="store_true", help="show every task, not just due")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args()

    paths = args.paths or DEFAULT_PATHS
    missing = [p for p in paths if not os.path.exists(p)]
    if missing:
        for p in missing:
            print(f"No task file at {p}", file=sys.stderr)
        if len(missing) == len(paths):
            return 1

    today = dt.date.today()
    tasks = []
    # Everything that can never fire as written, so it is never silent.
    warnings = []

    def warn(kind, t, problem):
        warnings.append({
            "kind": kind, "file": t["file"], "line": t["line"], "title": t["title"],
            "message": f"{t['file']}:{t['line']} task '{t['title']}' {problem}",
        })

    for p in paths:
        if p in missing:
            continue
        with open(p) as f:
            text = f.read()
        for t in parse_tasks(text):
            t["file"] = os.path.basename(p)
            tasks.append(t)
        for b in skipped_blocks(text):
            b["file"] = os.path.basename(p)
            warn("above_rule", b,
                 "sits above the first '---' rule and is NOT scheduled; move the block below the rule")

    rows = []
    for t in tasks:
        due = parse_due(t["due"])
        status = (t["status"] or "pending").lower()
        is_due = status == "pending" and due is not None and due <= today
        if status not in VALID_STATUSES:
            warn("unknown_status", t,
                 f"has Status {t['status']!r} and will never fire; use pending or done")
        elif status == "pending" and due is None:
            warn("malformed_due", t, f"has missing/invalid Due: {t['due']!r}")
        rows.append({
            "title": t["title"],
            "file": t["file"],
            "due": t["due"],
            "status": status,
            "recur": t["recur"],
            "is_due": is_due,
            "malformed_due": due is None,
        })

    selected = rows if args.all else [r for r in rows if r["is_due"]]

    if args.json:
        print(json.dumps({"today": today.isoformat(), "tasks": selected,
                          "warnings": warnings}, indent=2))
    else:
        if warnings:
            print(f"WARNINGS: {len(warnings)} task(s) will not fire as written")
            for w in warnings:
                print(f"  ⚠ {w['message']}")
            print()
        if not selected:
            print(f"No scheduled tasks due as of {today.isoformat()}.")
        else:
            label = "ALL TASKS" if args.all else "DUE TASKS"
            print(f"{label} (as of {today.isoformat()}): {len(selected)}")
            for r in selected:
                flag = "DUE" if r["is_due"] else r["status"].upper()
                print(f"  [{r['due']}] {flag:8} {r['title']}  ({r['file']})")

    any_due = any(r["is_due"] for r in rows)
    return 0 if any_due else 1


if __name__ == "__main__":
    sys.exit(main())
