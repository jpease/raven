#!/usr/bin/env python3
"""Block a staged line whose `raven-precedent:` marker names no precedent entry.

A marker is the token `raven-precedent: <entry-slug>` inside any comment. It
ties deliberately unusual code to the owner decision in
`.claude/docs/raven-precedents.md` that protects it. The slug is the entry's
`### ` heading lowercased, with each run of other characters turned into one
hyphen.

Only added lines in the staged diff are read, so an existing dangling marker
does not block an unrelated commit; `raven assess` reports those. The log is
read from the index when staged, else from the working tree. With no log at
all the check is silent. The slug rule is copied in
`scripts/raven_lib/precedent_links.py`; a test pins the two together.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

PRECEDENT_LOG = ".claude/docs/raven-precedents.md"
MARKER_RE = re.compile(r"raven-precedent:\s*([a-z0-9][a-z0-9-]*)")
_HEADING_RE = re.compile(r"^###\s+(.+?)\s*#*\s*$")


def entry_slug(heading: str) -> str:
    """Slug for a `### ` heading: lowercase, non-alphanumeric runs become one hyphen."""
    return re.sub(r"[^a-z0-9]+", "-", heading.lower()).strip("-")


def entry_slugs(log_text: str) -> set[str]:
    """Slugs of every entry heading in the precedent log."""
    slugs = set()
    for line in log_text.splitlines():
        match = _HEADING_RE.match(line)
        if match:
            slugs.add(entry_slug(match.group(1)))
    return slugs


def _git(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], capture_output=True, text=True, encoding="utf-8", errors="replace"
    )


def _read_log(root: Path) -> str | None:
    staged = _git(["show", f":{PRECEDENT_LOG}"])
    if staged.returncode == 0:
        return staged.stdout
    path = root / PRECEDENT_LOG
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None


def staged_markers(diff: str) -> list[tuple[str, str]]:
    """(path, slug) for every marker on an added line of a unified diff."""
    found = []
    path = ""
    for line in diff.splitlines():
        if line.startswith("+++ "):
            target = line[4:]
            path = target[2:] if target.startswith("b/") else target
        elif line.startswith("+") and path != PRECEDENT_LOG:
            found.extend((path, slug) for slug in MARKER_RE.findall(line))
    return found


def dangling(diff: str, log_text: str) -> list[tuple[str, str]]:
    """Markers in ``diff`` whose slug matches no entry in ``log_text``."""
    slugs = entry_slugs(log_text)
    return [(path, slug) for path, slug in staged_markers(diff) if slug not in slugs]


def main() -> int:
    """Check the staged diff against the precedent log and return an exit code."""
    log_text = _read_log(Path.cwd())
    if log_text is None:
        return 0
    diff = _git(["diff", "--cached", "--no-color", "--unified=0", "--diff-filter=ACMR", "--", "."])
    problems = dangling(diff.stdout, log_text)
    if not problems:
        return 0
    print("raven-precedent-links: marker names no entry in " + PRECEDENT_LOG + ":", file=sys.stderr)
    for path, slug in problems:
        print(f"  {path}: raven-precedent: {slug}", file=sys.stderr)
    print(
        "Fix the slug to match an entry's `### ` heading (lowercase, hyphenated), "
        "or ask the owner to record the precedent first.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
