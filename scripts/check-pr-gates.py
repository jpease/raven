#!/usr/bin/env python3
"""Run the staged-diff gates over a pull request's whole diff, for CI.

`check-staged-hygiene.py` and `check-staged-relaxation.py` read the index
against HEAD, which in a commit hook is one commit's change. A pull request
job checks out a merge commit, whose first parent is the base branch. A
throwaway worktree at that parent, with the merge commit read into its index,
holds the pull request's diff as a staged change, and the caller's HEAD and
index stay as they are.

Exit codes: 0 clean, 1 a gate reported a finding, 2 there was nothing to check
or git failed.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
CHECKERS = ("check-staged-hygiene.py", "check-staged-relaxation.py")


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout.strip()


def _run_checkers(worktree: Path) -> int:
    # --quiet exits 0 for an empty diff.
    empty = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=worktree)
    if empty.returncode != 1:
        print(
            "error: raven-pr-gates: the pull request diff is empty or unreadable", file=sys.stderr
        )
        return 2
    codes = [
        subprocess.run([sys.executable, str(SCRIPTS_DIR / name)], cwd=worktree).returncode
        for name in CHECKERS
    ]
    return max(codes)


def main() -> int:
    """Check the merge commit at HEAD and return an exit code."""
    try:
        # HEAD^2 exists only on a merge commit; anywhere else HEAD^1 is just
        # the previous commit and most of the pull request would go unread.
        _git("rev-parse", "--verify", "--quiet", "HEAD^2")
        head = _git("rev-parse", "HEAD")
        with tempfile.TemporaryDirectory() as scratch:
            worktree = Path(scratch) / "base"
            _git("worktree", "add", "--quiet", "--detach", "--no-checkout", str(worktree), "HEAD^1")
            try:
                _git("-C", str(worktree), "read-tree", head)
                return _run_checkers(worktree)
            finally:
                _git("worktree", "remove", "--force", str(worktree))
    except (subprocess.CalledProcessError, OSError) as exc:
        print(f"error: raven-pr-gates: expected a merge commit at HEAD: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
