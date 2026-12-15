"""Behavioral tests for the owner-guidance findings `raven assess` reports."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from raven_lib.findings import Severity
from raven_lib.owner_guidance import owner_guidance_findings

RULE = "Run the narrowest relevant test before claiming that the change works."


def _managed(body: str) -> str:
    return f"<!-- RAVEN:BEGIN -->\n{body}\n<!-- RAVEN:END -->\n"


class OwnerGuidanceTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)

    def write(self, rel: str, text: str) -> None:
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def findings(self, finding_id: str | None = None):
        found = owner_guidance_findings(self.repo)
        for finding in found:
            self.assertIs(finding.severity, Severity.WARN)
        return [f for f in found if finding_id is None or f.id == finding_id]

    def test_sentence_repeated_across_two_files_names_both_locations(self):
        self.write("AGENTS.md", f"# Project\n\n{RULE}\n")
        self.write("CLAUDE.local.md", f"# Local\n\nSome intro.\n\n- {RULE.upper()}\n")
        [finding] = self.findings("assess.guidance.repeat")
        self.assertIn("CLAUDE.local.md:5 repeats AGENTS.md:3", finding.detail)

    def test_repeat_within_one_file_is_not_a_cross_file_finding(self):
        self.write("AGENTS.md", f"{RULE}\n\n{RULE}\n")
        self.assertEqual(self.findings(), [])

    def test_stale_path_names_the_mention_and_the_path(self):
        self.write("scripts/real.py", "")
        self.write("CLAUDE.md", "Edit `scripts/real.py`, never `scripts/gone.py:12`.\n")
        [finding] = self.findings("assess.guidance.path")
        self.assertIn("CLAUDE.md:1", finding.detail)
        self.assertIn("`scripts/gone.py`", finding.detail)

    def test_extensionless_slash_token_needs_an_existing_parent(self):
        self.write(".raven/git-hooks/pre-commit", "")
        self.write(
            "AGENTS.md",
            "Hooks: `.raven/git-hooks/pre-commit` and `.raven/git-hooks/pre-push`.\n"
            "Upstream is `someone/project`; plans go to `.raven/plans/`.\n",
        )
        [finding] = self.findings("assess.guidance.path")
        self.assertIn("`.raven/git-hooks/pre-push`", finding.detail)

    def test_bare_markdown_name_is_found_anywhere_in_the_tree(self):
        self.write("skills/demo/SKILL.md", "")
        self.write(
            "AGENTS.md",
            "Each `SKILL.md` stays short; see `MISSING.md`. Never loosen `ruff.toml`.\n",
        )
        [finding] = self.findings("assess.guidance.path")
        self.assertIn("`MISSING.md`", finding.detail)

    def test_stale_recipe_names_the_mention_and_the_justfile(self):
        self.write("justfile", "check: lint\n\nlint:\n    ruff check\n\nalias l := lint\n")
        self.write(
            ".claude/docs/raven-precedents.md",
            "Run `just check`, `just l`, `just lint --fix`, `just --list`, and `just deploy`.\n",
        )
        [finding] = self.findings("assess.guidance.recipe")
        self.assertIn(".claude/docs/raven-precedents.md:1", finding.detail)
        self.assertIn("`just deploy`", finding.detail)
        self.assertIn("justfile", finding.detail)

    def test_recipes_are_not_judged_without_a_justfile(self):
        self.write("AGENTS.md", "Run `just deploy` before release.\n")
        self.assertEqual(self.findings(), [])

    def test_managed_block_text_is_not_reported(self):
        managed = _managed(f"{RULE}\n\nSee `docs/managed-only.md` and run `just managed`.")
        self.write("justfile", "check:\n    true\n")
        self.write("AGENTS.md", f"# Owner\n\nOwner text.\n{managed}")
        self.write("CLAUDE.md", f"# Claude\n{_managed(RULE)}")
        self.assertEqual(self.findings(), [])

    def test_symlinked_claude_md_is_not_its_own_duplicate(self):
        self.write("AGENTS.md", f"{RULE}\n")
        (self.repo / "CLAUDE.md").symlink_to("AGENTS.md")
        self.assertEqual(self.findings(), [])

    def test_gitignored_local_file_is_not_stale(self):
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.write(".gitignore", "CLAUDE.local.md\n")
        self.write("AGENTS.md", "Personal notes go in `CLAUDE.local.md`.\n")
        self.assertEqual(self.findings(), [])

    def test_gitignored_non_ascii_local_file_is_not_stale(self):
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.write(".gitignore", "notes/café.local.md\n")
        self.write("AGENTS.md", "Personal notes go in `notes/café.local.md`.\n")
        self.assertEqual(self.findings(), [])

    def test_clean_repo_has_no_findings(self):
        self.write("justfile", "check:\n    true\n")
        self.write("docs/guide.md", "")
        self.write(
            "AGENTS.md",
            f"# Project\n\n{RULE}\n\nRead `docs/guide.md`, then run `just check`.\n\n"
            "```sh\ncat missing/file.py\n```\n" + _managed("Raven text."),
        )
        self.write("CLAUDE.md", "@AGENTS.md\n\nClaude-specific notes stay brief here.\n")
        self.assertEqual(self.findings(), [])

    def test_no_guidance_files_has_no_findings(self):
        self.assertEqual(self.findings(), [])


if __name__ == "__main__":
    unittest.main()
