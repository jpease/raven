#!/usr/bin/env python3
"""Nominate debloat candidates from git history. Read-only.

Prints two bounded lists, both from one `git log` pass:

  hotspots   files changed often in the window, ranked by changes x current lines
  coupling   file pairs that change together in a large share of commits

The numbers only nominate. Whether a file is bloat is a judgment made by
reading the code. Run from inside the repository. Exit codes: 0 printed,
2 not a git repository or no history. Standard library only, Python 3.11+.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections import Counter
from itertools import combinations
from pathlib import Path

COMMIT_MARK = "\x01"


def git(*args: str) -> subprocess.CompletedProcess[str]:
    """Run git with the given arguments and capture its text output."""
    return subprocess.run(
        ["git", "-c", "core.quotepath=off", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def read_history(months: int) -> list[list[str]] | None:
    """Return the file list of each non-merge commit in the window, or None."""
    inside = git("rev-parse", "--is-inside-work-tree")
    if inside.returncode != 0:
        print("raven-debloat-history: not inside a git repository.", file=sys.stderr)
        return None
    if git("rev-parse", "--verify", "--quiet", "HEAD").returncode != 0:
        print("raven-debloat-history: the repository has no commits yet.", file=sys.stderr)
        return None
    log = git(
        "log",
        "--no-merges",
        "--no-renames",
        f"--since={months} months ago",
        "--name-only",
        f"--pretty=format:{COMMIT_MARK}",
    )
    if log.returncode != 0:
        print(f"raven-debloat-history: git log failed: {log.stderr.strip()}", file=sys.stderr)
        return None
    commits = []
    for block in log.stdout.split(COMMIT_MARK)[1:]:
        files = [line for line in block.splitlines() if line.strip()]
        if files:
            commits.append(files)
    return commits


def line_count(path: Path) -> int | None:
    """Newline count of a tracked file, or None if it is gone or binary."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data[:8192]:
        return None
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def hotspots(commits: list[list[str]], root: Path, top: int, min_changes: int):
    """Rank files by changes in the window times current line count."""
    changes = Counter(f for files in commits for f in set(files))
    rows = []
    for name, count in changes.items():
        if count < min_changes:
            continue
        lines = line_count(root / name)
        if lines:
            rows.append((count * lines, count, lines, name))
    rows.sort(key=lambda r: (-r[0], r[3]))
    return rows[:top]


def coupling(
    commits: list[list[str]],
    root: Path,
    top: int,
    min_shared: int,
    min_share: float,
    max_files: int,
):
    """Pairs ranked by shared commits; share is shared over the busier file's commits."""
    changes = Counter(f for files in commits for f in set(files))
    pairs: Counter[tuple[str, str]] = Counter()
    for files in commits:
        unique = sorted({f for f in files if (root / f).is_file()})
        if len(unique) > max_files:
            continue
        pairs.update(combinations(unique, 2))
    rows = []
    for (a, b), shared in pairs.items():
        share = shared / max(changes[a], changes[b])
        if shared >= min_shared and share >= min_share:
            rows.append((shared, share, a, b))
    rows.sort(key=lambda r: (-r[0], -r[1], r[2], r[3]))
    return rows[:top]


def main(argv: list[str] | None = None) -> int:
    """Print the hotspot and coupling lists; return the process exit code."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--months", type=int, default=12, help="history window (default 12)")
    parser.add_argument("--top", type=int, default=10, help="rows per list (default 10)")
    parser.add_argument("--min-changes", type=int, default=2, help="hotspot floor (default 2)")
    parser.add_argument(
        "--min-shared", type=int, default=3, help="shared commits per pair (default 3)"
    )
    parser.add_argument(
        "--min-share", type=float, default=0.5, help="shared share, 0-1 (default 0.5)"
    )
    parser.add_argument(
        "--max-files", type=int, default=20, help="skip commits touching more files (default 20)"
    )
    args = parser.parse_args(argv)

    commits = read_history(args.months)
    if commits is None:
        return 2
    top = git("rev-parse", "--show-toplevel").stdout.strip()
    root = Path(top)

    print(
        f"{len(commits)} commits in the last {args.months} months. Numbers nominate; read the code."
    )
    print("\nHotspots (changes x lines):")
    rows = hotspots(commits, root, args.top, args.min_changes)
    for score, count, lines, name in rows:
        print(f"  {score:>7}  {count:>3} changes  {lines:>5} lines  {name}")
    if not rows:
        print("  none")

    print("\nChange coupling (shared commits, share of the busier file):")
    pair_rows = coupling(commits, root, args.top, args.min_shared, args.min_share, args.max_files)
    for shared, share, a, b in pair_rows:
        print(f"  {shared:>3} shared  {share:>4.0%}  {a}  <->  {b}")
    if not pair_rows:
        print("  none")
    return 0


if __name__ == "__main__":
    sys.exit(main())
