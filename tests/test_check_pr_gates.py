"""Behavioral tests for `scripts/check-pr-gates.py`.

Each test builds the merge commit a pull request job checks out: a base
branch, a topic branch, and `--no-ff` of the second into the first.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import REPO_ROOT, fixture_git_env

CHECKER = REPO_ROOT / "scripts" / "check-pr-gates.py"

# Assembled so this file does not trip the checkers it tests.
_BLANKET = "# no" + "qa"
_HOME_PATH = "/Us" + "ers/someone/project"
_MARKER = "raven-hygiene: allow"


class PrGatesTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self._git("init", "-q", "-b", "main")
        self._commit("base.txt", "base\n")

    def _git(self, *args: str) -> str:
        identity = ["-c", "user.email=t@example.com", "-c", "user.name=T"]
        return subprocess.run(
            ["git", "-C", str(self.repo), *identity, *args],
            capture_output=True,
            text=True,
            check=True,
            env=fixture_git_env(),
        ).stdout

    def _commit(self, path: str, content: str) -> None:
        (self.repo / path).write_text(content, encoding="utf-8")
        self._git("add", "--", path)
        self._git("commit", "-q", "-m", f"change {path}")

    def _merge_topic(self, *files: tuple[str, str]) -> None:
        self._git("switch", "-q", "-c", "topic")
        for path, content in files:
            self._commit(path, content)
        self._git("switch", "-q", "main")
        self._git("merge", "-q", "--no-ff", "topic", "-m", "merge topic")

    def _run(self):
        return subprocess.run(
            [sys.executable, str(CHECKER)],
            cwd=self.repo,
            env=fixture_git_env(),
            capture_output=True,
            text=True,
        )

    def test_clean_pull_request_with_several_commits_passes_and_leaves_repo_alone(self):
        self._merge_topic(("a.py", "A = 1\n"), ("b.py", "B = 2\n"))
        head = self._git("rev-parse", "HEAD")

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._git("rev-parse", "HEAD"), head)
        self.assertEqual(self._git("status", "--porcelain"), "")
        self.assertEqual(len(self._git("worktree", "list").splitlines()), 1)

    def test_blanket_suppression_in_an_earlier_commit_fails(self):
        self._merge_topic(("a.py", f"import os  {_BLANKET}\n"), ("b.py", "B = 2\n"))

        result = self._run()

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("a.py", result.stderr)

    def test_home_directory_path_fails(self):
        self._merge_topic(("notes.md", f"cd {_HOME_PATH}\n"))

        result = self._run()

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("notes.md", result.stderr)

    def test_marked_line_passes(self):
        self._merge_topic(("notes.md", f"cd {_HOME_PATH} <!-- {_MARKER} -->\n"))

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_head_that_is_not_a_merge_commit_is_refused(self):
        self._commit("a.py", "A = 1\n")

        result = self._run()

        self.assertEqual(result.returncode, 2, result.stderr)

    def test_merge_that_changes_nothing_is_refused(self):
        self._git("switch", "-q", "-c", "topic")
        self._git("commit", "-q", "--allow-empty", "-m", "empty")
        self._git("switch", "-q", "main")
        self._git("merge", "-q", "--no-ff", "topic", "-m", "merge topic")

        result = self._run()

        self.assertEqual(result.returncode, 2, result.stderr)


if __name__ == "__main__":
    unittest.main()
