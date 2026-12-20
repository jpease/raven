"""The shipped staged-prose check, `.raven/git-hooks/lib/check-prose-contrast.py`."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import REPO_ROOT, load_script_module

SCRIPT_PATH = REPO_ROOT / "common" / ".raven" / "git-hooks" / "lib" / "check-prose-contrast.py"
MODULE = load_script_module("check_prose_contrast", SCRIPT_PATH)
MARKER = "raven-hygiene" + ": allow"


def _lines(text: str) -> list[int]:
    return [first for first, _ in MODULE.contrasts(text)]


class ContrastTests(unittest.TestCase):
    def test_rhetorical_contrasts_are_found(self):
        cases = {
            "## Islands, not server rendering\n": [1],
            "Use islands — not a server.\n": [1],
            "Use islands &mdash; not a server.\n": [1],
            "Correctness, Not Speed\n": [1],
            "Use islands,\nnot a server.\n": [1],
            "Use islands\n— not a server.\n": [2],
            "- top\n    - nested item, not that one\n": [2],
            "1. step\n\n   Keep it, not that.\n": [3],
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(_lines(text), expected)

    def test_code_and_exempt_words_pass(self):
        for text in (
            "Use `cwd`, not `PWD`.\n",
            "Use cwd, not ``PWD``.\n",
            "Use <code>cwd</code> — not <code>PWD</code>.\n",
            "It is `earned,\nnot claimed`, they say.\n",
            "It runs locally, not necessarily in CI.\n",
            "Read it, not only skim it.\n",
            "Check each, not all at once.\n",
            "```text\nIslands, not server rendering\n```\n",
            "~" * 4 + "\nIslands, not servers\n" + "~" * 3 + "\nstill code, not prose\n" + "~" * 4,
            "  ```\n  Islands, not servers\n  ```\n",
            "- item\n\n      ```\n      Islands, not servers\n      ```\n",
            "Intro.\n\n    Islands, not servers\n",
            "# Heading\n    Islands, not servers\n",
            "Press <kbd>a, not b</kbd>.\n<pre>\nIslands,\n\nnot servers\n</pre>\n",
            "Use islands,\r\nnot a server.\r\n".replace("Use", "```\r\nUse") + "```\r\n",
            "<!-- Islands,\nnot servers -->\n",
            "A notable, nothing-like case.\n",
        ):
            with self.subTest(text=text):
                self.assertEqual(_lines(text), [])

    def test_an_over_indented_fence_outside_a_list_is_not_a_fence(self):
        self.assertEqual(_lines("    ```python\n\nUse islands, not a server.\n"), [3])
        self.assertEqual(_lines("```\ncode\n    ```\nstill code, not prose\n```\n"), [])

    def test_crlf_text_is_read_like_lf(self):
        self.assertEqual(_lines("Use islands,\r\nnot a server.\r\n"), [1])

    def test_a_backtick_info_string_does_not_open_a_fence(self):
        self.assertEqual(_lines("```code``` is short.\nUse islands, not a server.\n"), [2])

    def test_a_paragraph_break_ends_a_contrast(self):
        self.assertEqual(_lines("Use islands,\n\nnot a server.\n"), [])

    def test_allow_marker_on_any_line_of_the_match_passes(self):
        self.assertEqual(_lines(f"Use islands, not a server. <!-- {MARKER} -->\n"), [])
        self.assertEqual(_lines(f"Use islands,\nnot a server. <!-- {MARKER} -->\n"), [])

    def test_a_marker_quoted_as_code_does_not_count(self):
        self.assertEqual(_lines(f"Use islands, not a server; `{MARKER}`.\n"), [1])

    def test_findings_need_an_added_line(self):
        text = "Use islands,\nnot a server.\nKeep it, not that.\n"
        self.assertEqual(MODULE.findings(text, {2}), [1])
        self.assertEqual(MODULE.findings(text, {3}), [3])
        self.assertEqual(MODULE.findings(text, set()), [])

    def test_added_by_path_reads_unified_zero_hunks_per_file(self):
        diff = (
            "diff --git a/a.md b/a.md\n--- a/a.md\n+++ b/a.md\n"
            "@@ -1,0 +2,3 @@\n+a\n++++ b/fake.md\n+c\n@@ -9 +12 @@\n-x\n+y\n@@ -20,2 +23,0 @@\n"
            'diff --git "a/caf\\303\\251.md" "b/caf\\303\\251.md"\n'
            '--- "a/caf\\303\\251.md"\n+++ "b/caf\\303\\251.md"\n@@ -0,0 +1 @@\n+z\n'
        )
        self.assertEqual(MODULE.added_by_path(diff), {"a.md": {2, 3, 4, 12}, "café.md": {1}})


class ShippedGuidanceTests(unittest.TestCase):
    def test_shipped_markdown_has_no_contrast(self):
        trees = [
            path
            for path in REPO_ROOT.iterdir()
            if path.is_dir() and not path.name.startswith(".") and (path / ".claude").is_dir()
        ]
        files = [
            path
            for tree in trees
            for path in tree.rglob("*")
            if path.suffix.lower() in MODULE.SUFFIXES and path.is_file() and not path.is_symlink()
        ]
        self.assertGreaterEqual(len(files), 85)
        found = [
            f"{path.relative_to(REPO_ROOT)}:{line}"
            for path in files
            for line in _lines(path.read_text(encoding="utf-8"))
        ]
        self.assertEqual(found, [])


class StagedCheckTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(
            RAVEN_REPO_ROOT=str(self.root),
            GIT_AUTHOR_NAME="t",
            GIT_AUTHOR_EMAIL="t@example.invalid",
            GIT_COMMITTER_NAME="t",
            GIT_COMMITTER_EMAIL="t@example.invalid",
        )
        self._git("init", "-q", "-b", "main")
        self._git("config", "commit.gpgsign", "false")

    def _git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.root, env=self.env, check=True, capture_output=True)

    def _write(self, relative: str, text: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _check(self) -> subprocess.CompletedProcess[str]:
        # cwd is elsewhere: the check must read the repository the hook names.
        return subprocess.run(
            [sys.executable, str(SCRIPT_PATH)],
            cwd=REPO_ROOT,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_only_lines_this_commit_adds_are_reported(self):
        self._write("docs/guide.md", "Old islands, not servers.\n")
        self._git("add", "-A")
        self._git("commit", "-qm", "base", "--no-verify")
        self._write("docs/guide.md", "Old islands, not servers.\nNew islands, not servers.\n")
        self._write("notes.txt", "Build it this way, not that way.\n")
        self._git("add", "-A")

        result = self._check()

        self.assertEqual(result.returncode, 1)
        self.assertIn("docs/guide.md:2: x-not-y", result.stderr)
        self.assertNotIn("guide.md:1:", result.stderr)
        self.assertNotIn("notes.txt", result.stderr)

    def test_staged_content_is_checked_and_the_working_tree_is_not(self):
        self._write("a.md", "Fine.\n")
        self._git("add", "-A")
        self._write("a.md", "Islands, not servers.\n")
        self.assertEqual(self._check().returncode, 0)

    def _commit_base(self, relative: str, text: str) -> None:
        self._write(relative, text)
        self._git("add", "-A")
        self._git("commit", "-qm", "base", "--no-verify")

    def test_a_rename_or_copy_charges_only_lines_it_changes(self):
        self._commit_base("a.md", "Old line, not new.\n")
        self._git("mv", "a.md", "docs_a.md")
        self.assertEqual(self._check().returncode, 0)
        self._write("docs_a.md", "Old line, not new.\nAdded, not kept.\n")
        self._git("add", "-A")
        result = self._check()
        self.assertIn("docs_a.md:2: x-not-y", result.stderr)
        self.assertNotIn("docs_a.md:1:", result.stderr)

    def test_a_copy_of_a_changed_file_charges_only_new_lines(self):
        self._commit_base("a.md", "Old line, not new.\nKeep.\n")
        self._write("a.md", "Old line, not new.\nKeep it.\n")
        self._write("b.md", "Old line, not new.\nKeep.\n")
        self._git("add", "-A")
        self.assertEqual(self._check().returncode, 0, self._check().stderr)

    def test_a_diff_attribute_does_not_hide_markdown(self):
        self._write(".gitattributes", "*.md -diff\n")
        self._write("a.md", "New line, not old.\n")
        self._git("add", "-A")
        self.assertIn("a.md:1: x-not-y", self._check().stderr)

    def test_a_file_with_nul_bytes_is_skipped(self):
        (self.root / "a.md").write_bytes(b"Islands, not servers.\0\n")
        self._git("add", "-A")
        self.assertEqual(self._check().returncode, 0)

    def test_non_ascii_path_is_reported_as_written(self):
        self._write("café.md", "Islands, not servers.\n")
        self._git("add", "-A")
        self.assertIn("café.md:1: x-not-y", self._check().stderr)

    def test_config_toggle_turns_the_check_off(self):
        self._write(".raven/config.toml", "[git_hooks]\nblock_prose_contrast = false\n")
        self._write("a.md", "Islands, not servers.\n")
        self._git("add", "-A")
        self.assertEqual(self._check().returncode, 0)

    def test_merge_reports_only_lines_new_to_both_parents(self):
        self._write("a.md", "Base.\n")
        self._git("add", "-A")
        self._git("commit", "-qm", "base", "--no-verify")
        self._git("checkout", "-qb", "side")
        self._write("a.md", "Base.\nSide islands, not servers.\n")
        self._git("commit", "-qam", "side", "--no-verify")
        self._git("checkout", "-q", "main")
        self._write("b.md", "Main.\n")
        self._git("add", "-A")
        self._git("commit", "-qm", "main", "--no-verify")
        self._git("merge", "--no-commit", "-q", "side")
        self._write("a.md", "Base.\nSide islands, not servers.\nResolved, not merged.\n")
        self._git("add", "-A")

        result = self._check()

        self.assertIn("a.md:3: x-not-y", result.stderr)
        self.assertNotIn("a.md:2:", result.stderr)


if __name__ == "__main__":
    unittest.main()
