"""The Bash cwd-drift hook: warns when the persistent shell leaves the project root."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from helpers import REPO_ROOT, RavenTestCase

HOOK = REPO_ROOT / "common" / ".claude" / "hooks" / "raven-post-bash-cwd.py"


def _run(stdin: str, project: str | None) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
    if project is not None:
        env["CLAUDE_PROJECT_DIR"] = project
    return subprocess.run(
        [sys.executable, str(HOOK)],
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def _context(result: subprocess.CompletedProcess[str]) -> str:
    out = json.loads(result.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "PostToolUse"
    return out["additionalContext"]


class CwdDriftHookTests(RavenTestCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.project = self.base / "project"
        (self.project / "vendor" / "parser").mkdir(parents=True)
        (self.base / "elsewhere").mkdir()

    def _payload(self, cwd: Path | str) -> str:
        return json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Bash", "cwd": str(cwd)})

    def test_project_root_is_silent(self):
        result = _run(self._payload(self.project), str(self.project))
        self.assertEqual((result.returncode, result.stdout), (0, ""))

    def test_nested_directory_names_the_relative_path(self):
        result = _run(self._payload(self.project / "vendor" / "parser"), str(self.project))
        self.assertEqual(result.returncode, 0)
        text = _context(result)
        self.assertIn("`vendor/parser` inside the project", text)
        self.assertIn("( cd dir && ... )", text)
        self.assertNotIn(str(self.base), text)

    def test_outside_directory_names_the_absolute_path(self):
        outside = self.base / "elsewhere"
        text = _context(_run(self._payload(outside), str(self.project)))
        self.assertIn(f"`{outside.as_posix()}`, outside the project", text)

    def test_symlink_to_the_root_is_silent(self):
        link = self.base / "link"
        link.symlink_to(self.project, target_is_directory=True)
        for cwd, project in ((link, self.project), (self.project, link)):
            with self.subTest(cwd=cwd.name):
                result = _run(self._payload(cwd), str(project))
                self.assertEqual((result.returncode, result.stdout), (0, ""))

    def test_unusable_input_is_silent(self):
        cases = {
            "malformed": ("{not json", str(self.project)),
            "not an object": ("[1]", str(self.project)),
            "no cwd": (json.dumps({"tool_name": "Bash"}), str(self.project)),
            "empty cwd": (json.dumps({"cwd": ""}), str(self.project)),
            "no project dir": (self._payload(self.base), None),
        }
        for name, (stdin, project) in cases.items():
            with self.subTest(case=name):
                result = _run(stdin, project)
                self.assertEqual((result.returncode, result.stdout), (0, ""))
