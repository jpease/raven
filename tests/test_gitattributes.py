"""Tests for #206: a shipped ``common/.gitattributes`` merged append-only into a
destination's own ``.gitattributes``, never whole-file copied.

Two concerns, kept in separate test classes:

* ``GitattributesShippedCoverageTests`` derives the set of paths that need an
  explicit ``eol=lf`` entry by scanning the real shipped
  ``common/.raven/git-hooks/`` tree, instead of restating a hand-typed list
  that could silently drift from reality. A newly added extensionless
  shebang git-hook entry point, or a new ``.raven/git-hooks/lib/*.py`` file,
  fails this test until ``common/.gitattributes`` is updated to cover it. A
  newly added ``*.sh`` file needs no such update -- the blanket ``*.sh text
  eol=lf`` rule covers it by construction -- but a regression that removed or
  narrowed that blanket rule would still be caught here.
* ``GitattributesInstallTests`` exercises the installer end to end: a clean
  install writes every required line, an existing destination
  ``.gitattributes`` with unrelated content keeps every existing line and
  gains only the missing Raven ones, and repeated installs/upgrades are
  idempotent (no duplicate lines).
"""

from __future__ import annotations

import contextlib
import fnmatch
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from helpers import REPO_ROOT, RavenTestCase, install_ns, raven, upgrade_ns

COMMON = REPO_ROOT / "common"
GIT_HOOKS_DIR = COMMON / ".raven" / "git-hooks"


def _shebang_extensionless_relatives(git_hooks_dir: Path) -> list[str]:
    """Extensionless files directly under ``git_hooks_dir`` whose first line is a shebang.

    These are git's actual hook entry points -- git invokes them directly by
    path, relying on their own ``#!`` line, so the ``*.sh`` glob (which cannot
    match an extensionless name) does not cover them.
    """
    relatives = []
    for entry in sorted(git_hooks_dir.iterdir()):
        if not entry.is_file() or "." in entry.name:
            continue
        with entry.open("rb") as f:
            first_line = f.readline()
        if first_line.startswith(b"#!"):
            relatives.append(f".raven/git-hooks/{entry.name}")
    return relatives


def _lib_python_relatives(lib_dir: Path) -> list[str]:
    """``.py`` files directly under ``.raven/git-hooks/lib/``.

    Always invoked as ``<python> "$path"`` from a calling shell hook (explicit
    interpreter, shebang irrelevant), so ``eol=lf`` is not correctness-critical
    here the way it is for the extensionless entry points above -- but they get
    an explicit entry anyway so the directory does not have a confusing
    partial-coverage split between visually identical siblings.
    """
    return sorted(f".raven/git-hooks/lib/{p.name}" for p in lib_dir.iterdir() if p.suffix == ".py")


def _gitattributes_eol_lf_patterns(text: str) -> list[str]:
    """Patterns from ``.gitattributes`` text whose attribute list includes ``eol=lf``."""
    patterns = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if "eol=lf" in parts[1:]:
            patterns.append(parts[0])
    return patterns


def _covered_by_eol_lf(relative: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(relative, pattern) for pattern in patterns)


class GitattributesShippedCoverageTests(unittest.TestCase):
    def setUp(self):
        self.gitattributes_text = (COMMON / ".gitattributes").read_text(encoding="utf-8")
        self.patterns = _gitattributes_eol_lf_patterns(self.gitattributes_text)

    def test_every_sh_file_under_common_is_covered_by_the_blanket_glob(self):
        sh_files = sorted(
            str(p.relative_to(COMMON)) for p in COMMON.rglob("*.sh") if not p.is_symlink()
        )
        self.assertTrue(sh_files, "expected at least one .sh file under common/ to exercise this")
        uncovered = [p for p in sh_files if not _covered_by_eol_lf(p, self.patterns)]
        self.assertEqual(uncovered, [], f".sh files with no eol=lf coverage: {uncovered}")

    def test_git_hook_entry_points_and_lib_python_files_are_covered(self):
        required = sorted(
            _shebang_extensionless_relatives(GIT_HOOKS_DIR)
            + _lib_python_relatives(GIT_HOOKS_DIR / "lib")
        )
        self.assertTrue(required, "expected at least one required path from the scan")
        uncovered = [p for p in required if not _covered_by_eol_lf(p, self.patterns)]
        self.assertEqual(
            uncovered,
            [],
            f"missing an eol=lf .gitattributes entry for: {uncovered} -- add one to "
            "common/.gitattributes",
        )

    def test_scan_finds_exactly_the_three_entry_points_and_nine_lib_files(self):
        # Pins the scan's own result, not the .gitattributes coverage (the two
        # tests above already assert that) -- so a change to the shipped
        # git-hooks tree that this scan silently stops seeing (a bug in the
        # scan itself, not in .gitattributes) is caught here instead.
        self.assertEqual(
            _shebang_extensionless_relatives(GIT_HOOKS_DIR),
            [
                ".raven/git-hooks/commit-msg",
                ".raven/git-hooks/pre-commit",
                ".raven/git-hooks/pre-push",
            ],
        )
        self.assertEqual(
            _lib_python_relatives(GIT_HOOKS_DIR / "lib"),
            [
                ".raven/git-hooks/lib/check-ai-attribution-content.py",
                ".raven/git-hooks/lib/check-gate-relaxation.py",
                ".raven/git-hooks/lib/check-managed-block-integrity.py",
                ".raven/git-hooks/lib/check-precedent-links.py",
                ".raven/git-hooks/lib/check-prose-contrast.py",
                ".raven/git-hooks/lib/check-secret-scan-required.py",
                ".raven/git-hooks/lib/commit-msg.py",
                ".raven/git-hooks/lib/raven_config.py",
                ".raven/git-hooks/lib/raven_secrets.py",
            ],
        )


class GitattributesInstallTests(RavenTestCase):
    def _install(self, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = raven._run(
                self.destination,
                raven.load_config(self.destination),
                "python",
                False,
                False,
                [],
                **kwargs,
            )
        return rc, out.getvalue()

    def test_clean_install_writes_every_required_line(self):
        rc, output = self._install()
        self.assertEqual(rc, 0, output)

        gitattributes = self.destination / ".gitattributes"
        self.assertTrue(gitattributes.is_file())
        installed_lines = set(gitattributes.read_text(encoding="utf-8").splitlines())
        required_lines = [
            line.strip()
            for line in (COMMON / ".gitattributes").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.assertTrue(required_lines)
        for pattern_line in required_lines:
            self.assertIn(pattern_line, installed_lines)

    def _header_count(self) -> int:
        text = (self.destination / ".gitattributes").read_bytes().decode()
        return text.count("# Raven: normalize shipped hook/script line endings")

    def test_missing_lines_join_the_existing_raven_block(self):
        for eol in ("\n", "\r\n"):
            with self.subTest(eol=repr(eol)):
                header = "# Raven: normalize shipped hook/script line endings (see README.md)"
                old = [
                    "*.png binary",
                    "",
                    header,
                    "*.sh text eol=lf",
                    "",
                    "# mine",
                    "*.bin -diff",
                    "",
                ]
                path = self.destination / ".gitattributes"
                path.write_bytes(eol.join(old).encode())

                raven.ensure_gitattributes_lines(self.destination)

                data = path.read_bytes().decode()
                lines = data.split(eol)
                self.assertEqual(self._header_count(), 1)
                block = lines[lines.index(header) : lines.index("# mine")]
                self.assertIn(".raven/git-hooks/pre-commit text eol=lf", block)
                self.assertEqual(lines[-3:], ["# mine", "*.bin -diff", ""])
                if eol == "\r\n":
                    self.assertEqual(data.count("\n"), data.count("\r\n"))

    def test_repeated_raven_blocks_are_folded_into_one(self):
        header = "# Raven: normalize shipped hook/script line endings (see README.md)"
        path = self.destination / ".gitattributes"
        path.write_text(
            f"{header}\n*.sh text eol=lf\n\n{header}\nmine.txt -diff\n", encoding="utf-8"
        )

        raven.ensure_gitattributes_lines(self.destination)

        self.assertEqual(self._header_count(), 1)
        self.assertIn("*.sh text eol=lf\nmine.txt -diff\n", path.read_text(encoding="utf-8"))

    def test_existing_gitattributes_content_is_preserved(self):
        (self.destination / ".gitattributes").write_text(
            "# pre-existing, unrelated to Raven\n*.png binary\n*.bin -diff\n", encoding="utf-8"
        )

        rc, output = self._install()
        self.assertEqual(rc, 0, output)

        text = (self.destination / ".gitattributes").read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertIn("*.png binary", lines)
        self.assertIn("*.bin -diff", lines)
        self.assertIn(".raven/git-hooks/pre-commit text eol=lf", lines)

    def _check_attr(self, attr: str, path: str) -> str:
        out = subprocess.run(
            ["git", "check-attr", attr, "--", path],
            cwd=self.destination,
            env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return out.rsplit(": ", 1)[1].strip()

    def test_destination_opt_outs_win_after_install_and_upgrade(self):
        # #383: Raven must never ship a blanket `* text=auto`; the last
        # matching line wins, so it would override these opt-outs. Line-ending
        # model: Raven only pins `text eol=lf` on its own shipped paths.
        subprocess.run(["git", "init", "-q"], cwd=self.destination, check=True)
        (self.destination / ".gitattributes").write_text(
            "fixtures/** -text\n*.png binary\n", encoding="utf-8"
        )
        for _ in range(2):  # install, then upgrade
            rc, output = self._install()
            self.assertEqual(rc, 0, output)
            self.assertEqual(self._check_attr("text", "fixtures/x"), "unset")
            self.assertEqual(self._check_attr("text", "a.png"), "unset")
            self.assertEqual(self._check_attr("eol", ".raven/git-hooks/pre-commit"), "lf")
            self.assertEqual(self._check_attr("eol", "scripts/x.sh"), "lf")

    def test_upgrade_removes_legacy_text_auto_from_raven_block_only(self):
        subprocess.run(["git", "init", "-q"], cwd=self.destination, check=True)
        (self.destination / ".gitattributes").write_text(
            "*.png binary\n"
            "\n"
            "# Raven: normalize shipped hook/script line endings (see README.md)\n"
            "* text=auto\n"
            "*.sh text eol=lf\n"
            "\n"
            "* text=auto\n",
            encoding="utf-8",
        )
        rc, output = self._install()
        self.assertEqual(rc, 0, output)
        lines = (self.destination / ".gitattributes").read_text(encoding="utf-8").splitlines()
        # Only the user's own line outside Raven's block survives.
        self.assertEqual(lines.count("* text=auto"), 1)
        self.assertGreater(lines.index("* text=auto"), lines.index("*.sh text eol=lf"))

    def test_repeated_install_is_idempotent(self):
        self._install()
        first_text = (self.destination / ".gitattributes").read_text(encoding="utf-8")

        # `_run` (`_install`'s helper above) is the shared entry point both
        # `cmd_install` and `cmd_upgrade` call into -- running it again against
        # an already-installed destination is what `raven upgrade` does.
        rc, output = self._install()
        self.assertEqual(rc, 0, output)
        second_text = (self.destination / ".gitattributes").read_text(encoding="utf-8")

        self.assertEqual(first_text, second_text)
        lines = second_text.splitlines()
        non_blank = [line for line in lines if line.strip()]
        self.assertEqual(len(non_blank), len(set(non_blank)), "duplicate line(s) after a re-run")

    def test_disabling_hooks_component_skips_gitattributes_merge(self):
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            """
schema = 1
template = "python"

[components]
hooks = false
""".strip()
            + "\n",
            encoding="utf-8",
        )

        rc, output = self._install()
        self.assertEqual(rc, 0, output)
        self.assertFalse((self.destination / ".gitattributes").exists())


class GitattributesBlockFormattingTests(unittest.TestCase):
    """#217: the block separates from existing content without opening a new file blankly.

    ``ensure_gitattributes_lines`` emitted an unconditional blank-line separator,
    which is right when appending beneath existing content and wrong when the
    destination has no ``.gitattributes`` at all -- there the generated file
    opened with a stray blank line.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.destination = Path(self.tmp.name)

    def _merge(self) -> str:
        raven.ensure_gitattributes_lines(self.destination)
        return (self.destination / ".gitattributes").read_text(encoding="utf-8")

    def test_a_created_file_has_no_leading_blank_line(self):
        text = self._merge()
        self.assertTrue(
            text.startswith("# Raven:"),
            f"generated file should open with the header comment, got {text[:40]!r}",
        )

    def test_appending_separates_from_existing_content_with_one_blank_line(self):
        (self.destination / ".gitattributes").write_text("*.png binary\n", encoding="utf-8")

        text = self._merge()

        self.assertTrue(
            text.startswith("*.png binary\n\n# Raven:"),
            f"expected exactly one blank line before the header, got {text[:48]!r}",
        )

    def test_appending_to_content_without_a_trailing_newline_stays_well_formed(self):
        (self.destination / ".gitattributes").write_text("*.png binary", encoding="utf-8")

        text = self._merge()

        # The pre-existing rule must survive as its own line rather than being
        # joined onto the header comment.
        self.assertIn("*.png binary", text.splitlines())
        self.assertTrue(
            text.startswith("*.png binary\n\n# Raven:"),
            f"expected the missing newline to be supplied, got {text[:48]!r}",
        )

    def test_every_required_line_is_still_written(self):
        # Guards the formatting change against silently dropping content.
        text = self._merge()
        required = [
            line.strip()
            for line in (COMMON / ".gitattributes").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.assertTrue(required)
        for line in required:
            self.assertIn(line, text.splitlines())


class ExcludedMergeFileTests(RavenTestCase):
    """`[exclude]` covers the root files Raven appends to, not only whole-file copies (#544)."""

    MERGE_FILES = (".gitignore", ".gitattributes", ".ignore")

    def _config(self, *excluded: str) -> None:
        path = self.destination / ".raven" / "config.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        names = ", ".join(f'"{name}"' for name in excluded)
        path.write_text(f'template = "python"\n[exclude]\npaths = [{names}]\n', encoding="utf-8")

    def _apply(self, command, namespace) -> int:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return command(namespace)

    def _add_ignored_project_skill(self) -> None:
        subprocess.run(["git", "init", "-q", str(self.destination)], check=True)
        exclude = self.destination / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text(".agents/skills/mine/\n", encoding="utf-8")
        skill = self.destination / ".agents" / "skills" / "mine" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("mine\n", encoding="utf-8")

    def test_install_and_upgrade_leave_excluded_files_alone(self):
        self._config(*self.MERGE_FILES)
        self._add_ignored_project_skill()
        for name in self.MERGE_FILES:
            (self.destination / name).write_text("theirs\n", encoding="utf-8")
        # A project-owned justfile makes the apply write merge artifacts.
        (self.destination / "justfile").write_text("mine:\n    true\n", encoding="utf-8")
        self.assertEqual(self._apply(raven.cmd_install, install_ns(self.destination)), 0)
        self.assertEqual(self._apply(raven.cmd_upgrade, upgrade_ns(self.destination)), 0)
        self.assertTrue((self.destination / ".raven" / "merge").is_dir())
        for name in self.MERGE_FILES:
            with self.subTest(name):
                self.assertEqual((self.destination / name).read_text(encoding="utf-8"), "theirs\n")

    def test_an_excluded_file_is_not_created(self):
        self._config(*self.MERGE_FILES)
        self.assertEqual(self._apply(raven.cmd_install, install_ns(self.destination)), 0)
        for name in self.MERGE_FILES:
            self.assertFalse((self.destination / name).exists(), name)

    def test_excluding_one_file_still_merges_the_others(self):
        self._config(".gitattributes")
        self.assertEqual(self._apply(raven.cmd_install, install_ns(self.destination)), 0)
        self.assertFalse((self.destination / ".gitattributes").exists())
        self.assertTrue((self.destination / ".gitignore").is_file())
        self.assertTrue((self.destination / ".ignore").is_file())

    def test_an_excluded_symlink_does_not_block_the_install(self):
        self._config(".gitattributes")
        (self.destination / "shared-attributes").write_text("theirs\n", encoding="utf-8")
        (self.destination / ".gitattributes").symlink_to("shared-attributes")
        self.assertEqual(self._apply(raven.cmd_install, install_ns(self.destination)), 0)
        self.assertEqual(
            (self.destination / "shared-attributes").read_text(encoding="utf-8"), "theirs\n"
        )


if __name__ == "__main__":
    unittest.main()
