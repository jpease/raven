"""The shipped git hooks must run on a machine whose Python is not named `python3`.

A python.org install on Windows provides `python` and `py`; its `python3` is
usually a Store stub that fails when run. The hooks used to hard-code `python3`
and so refused every commit there. These tests simulate it by running the hooks
under a PATH that holds only chosen tools.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from helpers import REPO_ROOT

HOOKS_SRC = REPO_ROOT / "common" / ".raven" / "git-hooks"
_ZERO = "0" * 40
_MARKER_STUB = (
    "import sys\n"
    "from pathlib import Path\n"
    "Path(__file__).with_suffix('.ran').write_text(repr(sys.argv[1:]))\n"
)
_LIB_CHECKS = (
    "check-ai-attribution-content.py",
    "check-managed-block-integrity.py",
    "check-gate-relaxation.py",
    "check-precedent-links.py",
    "check-prose-contrast.py",
    "check-secret-scan-required.py",  # runs because PATH holds no gitleaks
)


class HookPythonResolveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True, capture_output=True)
        shutil.copytree(HOOKS_SRC, self.repo / ".raven" / "git-hooks")
        self.lib = self.repo / ".raven" / "git-hooks" / "lib"
        for name in _LIB_CHECKS:
            (self.lib / name).write_text(_MARKER_STUB, encoding="utf-8")
        self.bin = Path(tmp.name) / "bin"
        self.bin.mkdir()
        for tool in ("git", "sh", "env"):
            found = shutil.which(tool)
            assert found is not None
            (self.bin / tool).symlink_to(found)

    def _add_python(self, name: str, *, works: bool = True) -> None:
        path = self.bin / name
        if works:
            # The base interpreter: a symlink to a venv's python would lose the venv.
            path.symlink_to(os.path.realpath(shutil.which("python3") or "python3"))
        else:
            path.write_text("#!/bin/sh\necho 'not a real python' >&2\nexit 9\n", encoding="utf-8")
            path.chmod(0o755)

    def _run(self, hook: str, *args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env["PATH"] = str(self.bin)
        return subprocess.run(
            [str(self.repo / ".raven" / "git-hooks" / hook), *args],
            cwd=self.repo,
            env=env,
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
        )

    def _ran(self, *names: str) -> list[str]:
        return [n for n in names if (self.lib / n).with_suffix(".ran").exists()]

    def _assert_all_hooks_run_their_checks(self) -> None:
        commit = self._run("pre-commit")
        self.assertEqual(commit.returncode, 0, commit.stderr)
        self.assertEqual(self._ran(*_LIB_CHECKS), list(_LIB_CHECKS))

        plan = f"refs/heads/x {'1' * 40} refs/heads/x {_ZERO}\n"
        push = self._run("pre-push", "origin", stdin=plan)
        self.assertEqual(push.returncode, 0, push.stderr)

        msg = self.repo / "MSG"
        msg.write_text("feat: x\n\nCo-Authored-By: Claude <noreply@anthropic.com>\n")
        message = self._run("commit-msg", str(msg))
        self.assertEqual(message.returncode, 0, message.stderr)
        self.assertNotIn("Claude", msg.read_text())

    def test_a_path_with_only_python_runs_every_hook(self):
        self._add_python("python")

        self._assert_all_hooks_run_their_checks()

    def test_a_failing_python3_stub_is_skipped_for_a_working_python(self):
        self._add_python("python3", works=False)
        self._add_python("python")

        self._assert_all_hooks_run_their_checks()

    def test_missing_resolve_helper_fails_every_hook_with_one_line(self):
        (self.lib / "resolve-python.sh").unlink()
        msg = self.repo / "MSG"
        msg.write_text("feat: x\n")
        plan = f"refs/heads/x {'1' * 40} refs/heads/x {_ZERO}\n"
        runs = {
            "pre-commit": self._run("pre-commit"),
            "pre-push": self._run("pre-push", "origin", stdin=plan),
            "commit-msg": self._run("commit-msg", str(msg)),
        }

        for hook, result in runs.items():
            with self.subTest(hook=hook):
                self.assertNotEqual(result.returncode, 0)
                lines = result.stderr.strip().splitlines()
                self.assertEqual(len(lines), 1, result.stderr)
                self.assertTrue(lines[0].startswith("raven:"), result.stderr)
                self.assertIn("resolve-python.sh", lines[0])
                self.assertIn("raven upgrade", lines[0])

    def test_no_interpreter_fails_every_hook_with_one_line(self):
        self._add_python("python3", works=False)
        msg = self.repo / "MSG"
        msg.write_text("feat: x\n")
        plan = f"refs/heads/x {'1' * 40} refs/heads/x {_ZERO}\n"
        runs = {
            "pre-commit": self._run("pre-commit"),
            "pre-push": self._run("pre-push", "origin", stdin=plan),
            "commit-msg": self._run("commit-msg", str(msg)),
        }

        for hook, result in runs.items():
            with self.subTest(hook=hook):
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(len(result.stderr.strip().splitlines()), 1, result.stderr)
                self.assertIn("no working Python", result.stderr)


if __name__ == "__main__":
    unittest.main()
