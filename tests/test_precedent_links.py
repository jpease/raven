"""Tests for precedent-entry links: the shipped pre-commit check and the assess findings.

Markers are assembled at runtime from parts, so this file's own staged diff and
`git grep` never see a literal marker naming a missing entry.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import REPO_ROOT, load_script_module
from raven_lib import precedent_links
from raven_lib.findings import Severity

SCRIPT_PATH = REPO_ROOT / "common" / ".raven" / "git-hooks" / "lib" / "check-precedent-links.py"
PRE_COMMIT_PATH = REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-commit"
TOKEN = "raven-" + "precedent:"

LOG = """# Repo Precedent Log

## Entry Format

- **Location**: prose about the field, not an entry

## Entries

### Sync call on hot path

- Decision: keep the blocking call.
- Scope: src/fast.py.
- Decided: 2026-12-01, owner.
- Reconsider when: the runtime gains async IO.
- Location: `src/fast.py:load`

### Old format entry

- Decision: no location here.
- Scope: everywhere.
- Decided: 2025-01-01, owner.
- Reconsider when: never.
"""


def _marker(slug: str) -> str:
    return f"# {TOKEN} {slug}\n"


def _env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@example.invalid",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@example.invalid",
    )
    return env


class RepoTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self._git("init", "-q")
        self._git("config", "commit.gpgsign", "false")

    def _git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.root, env=_env(), check=True, capture_output=True)

    def _write(self, relative: str, text: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _write_log(self, text: str = LOG) -> None:
        self._write(precedent_links.PRECEDENT_LOG, text)


class PreCommitCheckTests(RepoTestCase):
    def _run_check(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT_PATH)],
            cwd=self.root,
            env=_env(),
            capture_output=True,
            text=True,
        )

    def test_valid_marker_passes(self):
        self._write_log()
        self._write("src/fast.py", _marker("sync-call-on-hot-path"))
        self._git("add", "-A")
        result = self._run_check()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_dangling_staged_marker_blocks_with_a_clear_message(self):
        self._write_log()
        self._write("src/fast.py", _marker("no-such-entry"))
        self._git("add", "-A")
        result = self._run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("src/fast.py", result.stderr)
        self.assertIn("no-such-entry", result.stderr)
        self.assertIn(precedent_links.PRECEDENT_LOG, result.stderr)

    def test_no_precedent_log_is_silent(self):
        self._write("src/fast.py", _marker("no-such-entry"))
        self._git("add", "-A")
        result = self._run_check()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")

    def test_unstaged_dangling_marker_does_not_block(self):
        self._write_log()
        self._git("add", "-A")
        self._write("src/fast.py", _marker("no-such-entry"))
        self.assertEqual(self._run_check().returncode, 0)

    def test_pre_commit_invokes_the_check_and_skips_when_missing(self):
        text = PRE_COMMIT_PATH.read_text(encoding="utf-8")
        tail = text[text.index("check-precedent-links.py") :][:200]
        self.assertIn('if [ -f "$', tail)
        self.assertIn("|| exit 1", tail)


class ParseTests(unittest.TestCase):
    def test_old_format_entry_parses_without_location(self):
        entries = {entry.slug: entry for entry in precedent_links.parse_entries(LOG)}
        self.assertEqual(set(entries), {"sync-call-on-hot-path", "old-format-entry"})
        self.assertEqual(entries["old-format-entry"].locations, [])
        self.assertEqual(entries["sync-call-on-hot-path"].locations, ["src/fast.py:load"])

    def test_slug_rule_matches_the_shipped_copy(self):
        shipped = load_script_module("check_precedent_links", SCRIPT_PATH)
        for heading in ("Sync call on hot path", "Pin CI actions (by SHA)!", "  a--b  "):
            self.assertEqual(shipped.entry_slug(heading), precedent_links.entry_slug(heading))
        self.assertEqual(shipped.MARKER_RE.pattern, precedent_links.MARKER_RE.pattern)
        self.assertEqual(shipped.PRECEDENT_LOG, precedent_links.PRECEDENT_LOG)


class AssessFindingTests(RepoTestCase):
    def _ids(self) -> list[str]:
        return [finding.id for finding in precedent_links.precedent_link_findings(self.root)]

    def test_no_precedent_file_yields_no_findings(self):
        self._write("src/fast.py", _marker("no-such-entry"))
        self._git("add", "-A")
        self.assertEqual(precedent_links.precedent_link_findings(self.root), [])

    def test_stale_location_is_reported(self):
        self._write_log()
        findings = precedent_links.precedent_link_findings(self.root)
        self.assertEqual([f.id for f in findings], ["assess.precedents.stale_location"])
        self.assertEqual(findings[0].severity, Severity.WARN)
        self.assertIn("src/fast.py", findings[0].detail)

    def test_committed_dangling_marker_is_reported(self):
        self._write_log()
        self._write("src/fast.py", _marker("no-such-entry"))
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "init")
        self.assertEqual(self._ids(), ["assess.precedents.dangling_marker"])

    def test_resolved_links_report_ok(self):
        self._write_log()
        self._write("src/fast.py", _marker("sync-call-on-hot-path"))
        self._git("add", "-A")
        self.assertEqual(self._ids(), ["assess.precedents.links"])


if __name__ == "__main__":
    unittest.main()
