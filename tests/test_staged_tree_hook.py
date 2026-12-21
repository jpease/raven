"""The pre-commit hook's `check-staged` run judges the commit, not the working tree."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.helpers import raven

HOOKS_SRC = raven.REPO_ROOT / "common" / ".raven" / "git-hooks"

#: `check-staged` passes only when `value` and `user` agree in the tree it sees.
_JUSTFILE = """\
check-fast:
    @true

check-staged:
    @cmp value user
    @test -f "$RAVEN_CHECKOUT_DIR/value"
    @pwd > "$RAVEN_CHECKOUT_DIR/.git/staged-tree"
"""


@unittest.skipUnless(shutil.which("just"), "just is not installed")
class StagedTreeHookTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.repo.mkdir()
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": tmp.name,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        }
        self._git("init", "-q")
        self._write("justfile", _JUSTFILE)
        self._write("value", "one\n")
        self._write("user", "one\n")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "base")
        hook = self.repo / ".git" / "hooks" / "pre-commit"
        shutil.copy2(HOOKS_SRC / "pre-commit", hook)
        hook.chmod(0o755)
        lib = self.repo / ".raven" / "git-hooks" / "lib"
        lib.mkdir(parents=True)
        shutil.copy2(HOOKS_SRC / "lib" / "resolve-python.sh", lib)

    def _write(self, name: str, text: str) -> None:
        (self.repo / name).write_text(text, encoding="utf-8")

    def _git(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *args], cwd=self.repo, env=self.env, capture_output=True, text=True
        )

    def test_partial_commit_needing_its_unstaged_half_is_blocked(self) -> None:
        self._write("value", "two\n")
        self._write("user", "two\n")
        self._git("add", "user")
        result = self._git("commit", "-m", "half")
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.repo / "value").read_text(encoding="utf-8"), "two\n")

    def test_whole_commit_passes_despite_broken_unstaged_work(self) -> None:
        self._write("value", "two\n")
        self._write("user", "two\n")
        self._git("add", "value", "user")
        self._write("value", "broken\n")
        result = self._git("commit", "-m", "whole")
        self.assertEqual(result.returncode, 0, result.stderr)
        exported = (self.repo / ".git" / "staged-tree").read_text(encoding="utf-8").strip()
        self.assertFalse(Path(exported).exists())

    def test_pathspec_commit_is_judged_by_its_private_index(self) -> None:
        self._write("value", "two\n")
        self._write("user", "two\n")
        self._git("add", "value", "user")
        result = self._git("commit", "-m", "half", "--", "user")
        self.assertNotEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
