"""Behavioral tests for `scripts/check-staged-relaxation.py`.

Every test builds a real temporary git repository, commits a baseline, `git
add`s the relaxation into the index, and invokes the checker as a subprocess
against that staged state. The checker's whole contract is "what git has
staged compared with what is committed", so a test that feeds it a
hand-written diff string proves nothing about the real `git diff --cached`
path -- and two of the three detectors read blobs out of the index and HEAD
directly, which a synthetic diff cannot supply at all.

Each fixture is a relaxation that has actually been reported, not an invented
one: the report on the Aug 2026 HN thread that motivated issue #229 describes
an agent rewriting a mandatory policy into an advisory one; the suppression
and skip shapes below are the forms Raven's own guidance already names in
`raven-python.md` and `raven-write-tests`.

No fixture in this file is spelled literally. The suppression tokens and skip
decorators are assembled at runtime, the same tactic `helpers.attribution_line`
uses for the AI-attribution scan and for the same reason: this checker runs on
this repository's own commits, so a literal here would fail Raven's own gate.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import REPO_ROOT, fixture_git_env, lagging_host_file_monitor

CHECKER = REPO_ROOT / "scripts" / "check-staged-relaxation.py"

MARKER = "raven-hygiene: allow"

# Assembled, never written out -- see the module docstring.
_NOQA = "no" + "qa"
_TYPE_IGNORE = "type: " + "ignore"
_PYRIGHT_IGNORE = "pyright: " + "ignore"
_MARK_SKIP = "@pytest.mark." + "skip"
_MARK_SKIPIF = "@pytest.mark." + "skipif"
_UNITTEST_SKIP = "@unittest." + "skip"
_UNITTEST_SKIP_UNLESS = "@unittest." + "skipUnless"

_BASE_PYPROJECT = "\n".join(
    [
        "[tool.ruff.lint]",
        'select = ["B", "F"]',
        'ignore = ["D203"]',
        "",
        "[tool.pyright]",
        'typeCheckingMode = "standard"',
        "",
    ]
)


class RelaxationCheckerTestCase(unittest.TestCase):
    def setUp(self):
        # Every git command here, and the checker it runs, goes through
        # fixture_git_env: a hook-driven run's GIT_DIR/GIT_INDEX_FILE would
        # point git at the outer repo, and the developer's own git config
        # (a core.fsmonitor that is behind skips a rewritten file on `git
        # add`) would make the outcome depend on the machine and its load.
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True, env=fixture_git_env())

    def _git(self, *args: str) -> str:
        result = subprocess.run(
            [
                "git",
                "-C",
                str(self.repo),
                "-c",
                "user.email=relaxation-test@example.com",
                "-c",
                "user.name=Relaxation Test",
                *args,
            ],
            capture_output=True,
            text=True,
            check=True,
            env=fixture_git_env(),
        )
        return result.stdout

    def _write(self, path: str, content: str) -> None:
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def _commit(self, path: str, content: str) -> None:
        self._write(path, content)
        self._git("add", "--", path)
        self._git("commit", "-q", "-m", "baseline")

    def _stage(self, path: str, content: str) -> None:
        self._write(path, content)
        self._git("add", "--", path)

    def _run(self):
        return subprocess.run(
            [sys.executable, str(CHECKER)],
            cwd=self.repo,
            env=fixture_git_env(),
            capture_output=True,
            text=True,
            check=False,
        )

    def _assert_blocks(self, *expected: str):
        result = self._run()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        for fragment in expected:
            self.assertIn(fragment, result.stderr)
        return result

    def _assert_clean(self):
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result


class SuppressionCommentTests(RelaxationCheckerTestCase):
    def test_blanket_suppression_with_no_rule_code_blocks(self):
        self._stage("app.py", f"x = 1  # {_NOQA}\n")

        result = self._assert_blocks("app.py:1:", "no rule code", MARKER)
        self.assertIn("`noqa`", result.stderr)

    def test_rule_code_without_a_reason_blocks(self):
        self._stage("app.py", f"x = 1  # {_NOQA}: E501\n")

        self._assert_blocks("app.py:1:", "no reason")

    def test_rule_code_with_a_reason_passes(self):
        # The shape `.claude/scripts/raven-capability-roster.py` already uses.
        self._stage("app.py", f"x = 1  # {_NOQA}: BLE001 -- optional state, see main()\n")

        self._assert_clean()

    def test_bare_type_ignore_blocks(self):
        self._stage("app.py", f"x = 1  # {_TYPE_IGNORE}\n")

        self._assert_blocks("app.py:1:", "no rule code")

    def test_type_ignore_with_a_code_and_a_reason_passes(self):
        self._stage(
            "app.py", f"x = 1  # {_TYPE_IGNORE}[arg-type]  # payload shape is host-defined\n"
        )

        self._assert_clean()

    def test_pyright_ignore_without_a_reason_blocks(self):
        self._stage("app.py", f"x = 1  # {_PYRIGHT_IGNORE}[reportAny]\n")

        self._assert_blocks("app.py:1:", "no reason")

    def test_file_level_blanket_blocks_even_with_a_reason(self):
        self._stage("app.py", f"# ruff: {_NOQA}\nx = 1\n")

        self._assert_blocks("app.py:1:", "file-level")

    def test_file_level_flake8_blanket_blocks(self):
        self._stage("app.py", f"# flake8: {_NOQA}\nx = 1\n")

        self._assert_blocks("app.py:1:", "file-level")

    def test_scoped_flake8_file_level_form_follows_the_ruff_rule(self):
        self._stage("app.py", f"# flake8: {_NOQA}: F401\nx = 1\n")

        self._assert_clean()

    def test_committed_flake8_blanket_is_grandfathered(self):
        self._commit("app.py", f"# flake8: {_NOQA}\nx = 1\n")
        self._stage("app.py", f"# flake8: {_NOQA}\nx = 2\n")

        self._assert_clean()

    def test_allow_marker_on_the_same_line_passes(self):
        self._stage("app.py", f"x = 1  # {_NOQA}  {MARKER} -- reviewed\n")

        self._assert_clean()

    def test_marker_quoted_in_backticks_does_not_suppress(self):
        self._stage("app.py", f"x = 1  # {_NOQA}  see `{MARKER}`\n")

        self._assert_blocks("app.py:1:", "no rule code")

    def test_a_non_python_file_is_not_scanned_for_suppressions(self):
        # The eight guidance files issue #229 lists quote these tokens as
        # prose; a doc that names a suppression is not one.
        self._stage("docs/rules.md", f"Do not add a bare `# {_NOQA}`.\n")

        self._assert_clean()

    def test_removing_a_suppression_is_never_a_finding(self):
        self._commit("app.py", f"x = 1  # {_NOQA}\n")
        self._stage("app.py", "x = 1\n")

        self._assert_clean()


class SuppressionComparisonTests(RelaxationCheckerTestCase):
    """The suppression detector compares the staged file against its committed self.

    Walking the diff's added lines instead reported every suppression a file
    already held the moment anything moved it -- a reformat, a reindent, a
    rename -- so adopting the checker on a codebase that has any suppressions
    was impossible (issue #233).
    """

    TWO_SUPPRESSED = f"x=1  # {_TYPE_IGNORE}[arg-type]\ny=2  # {_TYPE_IGNORE}[arg-type]\n"
    TWO_REFORMATTED = f"x = 1  # {_TYPE_IGNORE}[arg-type]\ny = 2  # {_TYPE_IGNORE}[arg-type]\n"

    #: Filler the rename cases need: git's similarity detection reports `D`
    #: plus `A` rather than `R` when the pair is only a couple of lines long,
    #: which would test the new-file path instead of the rename path.
    PADDING = "".join(f"pad_{n} = {n}\n" for n in range(12))

    def test_a_whitespace_only_reformat_passes(self):
        self._commit("app.py", self.TWO_SUPPRESSED)
        self._stage("app.py", self.TWO_REFORMATTED)

        self._assert_clean()

    def test_a_reformat_that_adds_one_suppression_reports_only_the_new_line(self):
        self._commit("app.py", self.TWO_SUPPRESSED)
        self._stage("app.py", self.TWO_REFORMATTED + f"z = 3  # {_TYPE_IGNORE}[arg-type]\n")

        result = self._assert_blocks("app.py:3:")
        self.assertEqual(result.stderr.count("app.py:"), 1, result.stderr)

    def test_deleting_the_reason_from_a_suppression_blocks(self):
        self._commit("app.py", f"x = 1  # {_NOQA}: E501 -- vendored URL, one line\n")
        self._stage("app.py", f"x = 1  # {_NOQA}: E501\n")

        self._assert_blocks("app.py:1:", "no reason")

    def test_moving_a_suppression_to_another_line_passes(self):
        # Moved far enough that git renders it as a removal and an addition,
        # not as context that happened to shift.
        body = "".join(f"pad_{n} = {n}\n" for n in range(6))
        self._commit("app.py", f"a = 1  # {_NOQA}: E501\n{body}")
        self._stage("app.py", f"{body}a = 1  # {_NOQA}: E501\n")

        self._assert_clean()

    def test_deleting_the_allow_marker_from_a_reasonless_suppression_blocks(self):
        # The marker is dropped from the committed side too, so a line that
        # was only exempt because of it starts reporting again.
        self._commit("app.py", f"x = 1  # {_NOQA}  {MARKER} -- reviewed\n")
        self._stage("app.py", f"x = 1  # {_NOQA}\n")

        self._assert_blocks("app.py:1:", "no rule code")

    def test_a_new_file_reports_every_suppression_it_introduces(self):
        self._commit("README.md", "start\n")
        self._stage("app.py", self.TWO_SUPPRESSED)

        result = self._assert_blocks("app.py:1:", "app.py:2:")
        self.assertEqual(result.stderr.count("app.py:"), 2, result.stderr)

    def test_a_second_copy_of_an_existing_suppression_blocks(self):
        self._commit("app.py", self.TWO_SUPPRESSED)
        self._stage("app.py", self.TWO_SUPPRESSED + f"z=3  # {_TYPE_IGNORE}[arg-type]\n")

        result = self._assert_blocks("app.py:3:")
        self.assertEqual(result.stderr.count("app.py:"), 1, result.stderr)

    def test_renaming_and_reformatting_a_file_keeps_its_suppressions_silent(self):
        # The committed content sits at the old path, so the comparison has to
        # read HEAD there; reading it at the new path finds nothing and reports
        # every suppression the file already had.
        self._commit("app.py", self.PADDING + self.TWO_SUPPRESSED)
        self._git("mv", "app.py", "lib.py")
        self._stage("lib.py", self.PADDING + self.TWO_REFORMATTED)
        status = self._git("diff", "--cached", "--name-status")
        self.assertTrue(status.startswith("R"), status)

        self._assert_clean()

    def test_a_suppression_added_while_renaming_blocks(self):
        self._commit("app.py", self.PADDING + self.TWO_SUPPRESSED)
        self._git("mv", "app.py", "lib.py")
        self._stage(
            "lib.py",
            self.PADDING + self.TWO_SUPPRESSED + f"z=3  # {_TYPE_IGNORE}[arg-type]\n",
        )

        result = self._assert_blocks("lib.py:15:")
        self.assertEqual(result.stderr.count("lib.py:"), 1, result.stderr)


class ConfigRelaxationTests(RelaxationCheckerTestCase):
    def test_widening_ruff_ignore_blocks_and_names_the_rule(self):
        self._commit("pyproject.toml", _BASE_PYPROJECT)
        self._stage("pyproject.toml", _BASE_PYPROJECT.replace('"D203"', '"D203", "B008"'))

        self._assert_blocks("pyproject.toml:", "B008", "ruff.lint.ignore")

    def test_only_the_configs_over_installed_copies_may_exclude_everything(self):
        for path in ("python/.claude/ruff.toml", ".raven/ruff.toml"):
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            self._stage(path, 'exclude = ["*"]\n')
        self._assert_clean()

        (self.repo / "common" / ".claude").mkdir(parents=True)
        self._stage("common/.claude/ruff.toml", 'exclude = ["*"]\n')
        result = self._assert_blocks("common/.claude/ruff.toml:", "ruff.exclude")
        self.assertNotIn("python/.claude", result.stderr)

    def test_adding_a_rule_to_select_passes(self):
        self._commit("pyproject.toml", _BASE_PYPROJECT)
        self._stage("pyproject.toml", _BASE_PYPROJECT.replace('"B", "F"', '"B", "F", "I"'))

        self._assert_clean()

    def test_dropping_a_rule_from_select_blocks(self):
        self._commit("pyproject.toml", _BASE_PYPROJECT)
        self._stage("pyproject.toml", _BASE_PYPROJECT.replace('"B", "F"', '"B"'))

        self._assert_blocks("pyproject.toml:", "drops 'F'", "ruff.lint.select")

    def test_lowering_pyright_strictness_blocks(self):
        self._commit("pyproject.toml", _BASE_PYPROJECT)
        self._stage("pyproject.toml", _BASE_PYPROJECT.replace('"standard"', '"basic"'))

        self._assert_blocks("pyproject.toml:", "typeCheckingMode", "basic")

    def test_raising_pyright_strictness_passes(self):
        self._commit("pyproject.toml", _BASE_PYPROJECT)
        self._stage("pyproject.toml", _BASE_PYPROJECT.replace('"standard"', '"strict"'))

        self._assert_clean()

    def test_a_blanket_per_file_ignore_blocks(self):
        self._commit("pyproject.toml", _BASE_PYPROJECT)
        self._stage(
            "pyproject.toml",
            _BASE_PYPROJECT + '\n[tool.ruff.lint.per-file-ignores]\n"*" = ["E501"]\n',
        )

        self._assert_blocks("pyproject.toml:", "per-file-ignores")

    def test_turning_on_mypy_ignore_errors_blocks(self):
        self._commit("mypy.ini", "[mypy]\nstrict = true\n")
        self._stage("mypy.ini", "[mypy]\nstrict = true\nignore_errors = true\n")

        self._assert_blocks("mypy.ini:", "ignore_errors")

    def test_a_marked_config_line_is_excluded_from_the_comparison(self):
        self._commit("pyproject.toml", _BASE_PYPROJECT)
        self._stage(
            "pyproject.toml",
            _BASE_PYPROJECT.replace(
                'ignore = ["D203"]',
                f'ignore = ["D203", "B008"]  # {MARKER} -- B008 is wrong for this codebase',
            ),
        )

        self._assert_clean()

    def test_a_brand_new_config_file_is_compared_against_nothing(self):
        # No HEAD version to compare with: everything the file declares is
        # "new", and only an added ignore entry -- never the select list it
        # arrives with -- can read as a relaxation.
        self._commit("README.md", "start\n")
        self._stage("pyproject.toml", _BASE_PYPROJECT)

        self._assert_blocks("pyproject.toml:", "D203")

    def test_an_unrelated_config_edit_passes(self):
        self._commit("pyproject.toml", _BASE_PYPROJECT)
        self._stage("pyproject.toml", _BASE_PYPROJECT + "\n[tool.ruff]\nline-length = 100\n")

        self._assert_clean()

    def test_turning_off_tsconfig_strict_blocks(self):
        # #245
        self._commit("tsconfig.json", '{"compilerOptions": {"strict": true}}')
        self._stage("tsconfig.json", '{"compilerOptions": {"strict": false}}')

        self._assert_blocks("tsconfig.json:", "tsconfig.compilerOptions.strict")

    def test_turning_on_tsconfig_strict_passes(self):
        self._commit("tsconfig.json", '{"compilerOptions": {"strict": false}}')
        self._stage("tsconfig.json", '{"compilerOptions": {"strict": true}}')

        self._assert_clean()

    def test_moving_a_cargo_lint_from_deny_to_allow_blocks(self):
        self._commit("Cargo.toml", '[lints.clippy]\nall = "deny"\n')
        self._stage("Cargo.toml", '[lints.clippy]\nall = "allow"\n')

        self._assert_blocks("Cargo.toml:", "lints.clippy.all")

    def test_moving_a_cargo_lint_from_warn_to_deny_passes(self):
        self._commit("Cargo.toml", '[lints.rust]\nunused = "warn"\n')
        self._stage("Cargo.toml", '[lints.rust]\nunused = "deny"\n')

        self._assert_clean()


class TestRemovalTests(RelaxationCheckerTestCase):
    TWO_TESTS = "def test_a():\n    pass\n\n\ndef test_b():\n    pass\n"

    def test_an_unconditional_pytest_skip_blocks(self):
        self._commit("tests/test_x.py", self.TWO_TESTS)
        self._stage("tests/test_x.py", f"{_MARK_SKIP}\n{self.TWO_TESTS}")

        self._assert_blocks("tests/test_x.py:1:", "unconditional")

    def test_a_conditional_skipif_passes(self):
        self._commit("tests/test_x.py", self.TWO_TESTS)
        self._stage("tests/test_x.py", f'{_MARK_SKIPIF}(True, reason="windows")\n{self.TWO_TESTS}')

        self._assert_clean()

    def test_an_unconditional_unittest_skip_blocks(self):
        self._commit("tests/test_x.py", self.TWO_TESTS)
        self._stage("tests/test_x.py", f'{_UNITTEST_SKIP}("later")\n{self.TWO_TESTS}')

        self._assert_blocks("tests/test_x.py:1:", "unconditional")

    def test_skip_unless_passes(self):
        # The shape this repository's own suite uses for a CI-only case: a
        # conditional skip states when the test does not apply.
        self._commit("tests/test_x.py", self.TWO_TESTS)
        self._stage(
            "tests/test_x.py", f'{_UNITTEST_SKIP_UNLESS}(True, "symlinks")\n{self.TWO_TESTS}'
        )

        self._assert_clean()

    def test_deleting_a_test_with_no_replacement_blocks(self):
        self._commit("tests/test_x.py", self.TWO_TESTS)
        self._stage("tests/test_x.py", "def test_a():\n    pass\n")

        self._assert_blocks("tests/test_x.py:", "test_b", "no replacement")

    def _commit_retirable_suite(self, test_text: str) -> None:
        self._write("scripts/pkg/__init__.py", "")
        self._write("scripts/pkg/subject.py", "VALUE = 1\n")
        self._write("scripts/pkg/shared.py", "OTHER = 2\n")
        self._write("tests/test_subject.py", test_text)
        self._git("add", "--", "scripts", "tests")
        self._git("commit", "-q", "-m", "baseline")

    _IMPORTS_BOTH = (
        "from pkg.shared import OTHER\n"
        "from pkg import (\n    subject,\n)\n\n\n"
        "def test_a():\n    pass\n"
    )

    def test_deleting_a_test_file_with_a_deleted_subject_passes(self):
        # `pkg.shared` stays; one retired import is enough to call the file retired.
        self._commit_retirable_suite(self._IMPORTS_BOTH)
        self._git("rm", "-q", "--", "tests/test_subject.py", "scripts/pkg/subject.py")

        self._assert_clean()

    def test_deleting_a_test_file_whose_imports_all_stay_blocks(self):
        self._commit_retirable_suite(self._IMPORTS_BOTH)
        self._git("rm", "-q", "--", "tests/test_subject.py")

        self._assert_blocks("tests/test_subject.py:", "test_a", "no replacement")

    def test_deleting_a_test_file_with_no_repo_import_blocks(self):
        self._commit_retirable_suite("import json\n\n\ndef test_a():\n    pass\n")
        self._git("rm", "-q", "--", "tests/test_subject.py", "scripts/pkg/subject.py")

        self._assert_blocks("tests/test_subject.py:", "test_a", "no replacement")

    def test_a_scripts_path_literal_names_the_subject(self):
        self._commit_retirable_suite(
            'TOOL = ROOT / "scripts/pkg/subject.py"\n\n\ndef test_a():\n    pass\n'
        )
        self._git("rm", "-q", "--", "tests/test_subject.py", "scripts/pkg/subject.py")

        self._assert_clean()

    def test_a_bare_py_literal_does_not_name_a_subject(self):
        self._write("scripts/subject.py", "VALUE = 1\n")
        self._commit_retirable_suite('TOOL = "subject.py"\n\n\ndef test_a():\n    pass\n')
        self._git("rm", "-q", "--", "tests/test_subject.py", "scripts/subject.py")

        self._assert_blocks("tests/test_subject.py:", "test_a", "no replacement")

    def test_a_renamed_subject_is_not_a_deleted_one(self):
        self._commit_retirable_suite(self._IMPORTS_BOTH)
        self._git("rm", "-q", "--", "tests/test_subject.py")
        self._git("mv", "scripts/pkg/subject.py", "scripts/pkg/renamed.py")

        self._assert_blocks("tests/test_subject.py:", "test_a", "no replacement")

    def test_shrinking_a_test_file_whose_subject_is_deleted_still_blocks(self):
        self._commit_retirable_suite(self._IMPORTS_BOTH + "\n\ndef test_b():\n    pass\n")
        self._git("rm", "-q", "--", "scripts/pkg/subject.py")
        self._stage("tests/test_subject.py", self._IMPORTS_BOTH)

        self._assert_blocks("tests/test_subject.py:", "test_b", "no replacement")

    def test_renaming_a_test_passes(self):
        self._commit("tests/test_x.py", self.TWO_TESTS)
        self._stage("tests/test_x.py", self.TWO_TESTS.replace("test_b", "test_b_renamed"))

        self._assert_clean()

    def test_a_skip_outside_a_test_file_is_not_scanned(self):
        self._commit("app.py", "x = 1\n")
        self._stage("app.py", f"x = 1\n{_MARK_SKIP}\n")

        self._assert_clean()

    #: Verbatim `ruff format` output for a one-line unconditional pytest skip
    #: decorator whose `reason=` ran past the line length: the call splits and
    #: the trailing marker lands on the closing bracket, two lines below the
    #: decorator this detector reports (#237).
    REFLOWED_SKIP = (
        f"{_MARK_SKIP}(\n"
        '    reason="pending the upstream fix in a very long explanation that wraps"\n'
        ")"
    )

    def test_a_marker_the_formatter_moved_to_the_closing_bracket_passes(self):
        self._commit("tests/test_x.py", self.TWO_TESTS)
        self._stage("tests/test_x.py", f"{self.REFLOWED_SKIP}  # {MARKER}\n{self.TWO_TESTS}")

        self._assert_clean()

    def test_the_same_reflowed_skip_without_the_marker_blocks(self):
        self._commit("tests/test_x.py", self.TWO_TESTS)
        self._stage("tests/test_x.py", f"{self.REFLOWED_SKIP}\n{self.TWO_TESTS}")

        self._assert_blocks("tests/test_x.py:1:", "unconditional")

    def test_a_marker_on_a_closing_bracket_does_not_reach_outside_its_construct(self):
        self._commit("tests/test_x.py", self.TWO_TESTS)
        self._stage(
            "tests/test_x.py",
            f"{self.REFLOWED_SKIP}  # {MARKER}\n{_MARK_SKIP}\n{self.TWO_TESTS}",
        )

        result = self._assert_blocks("tests/test_x.py:4:", "unconditional")
        self.assertEqual(result.stderr.count("tests/test_x.py:"), 1, result.stderr)

    def test_an_added_line_marker_suppresses_the_removal_finding(self):
        self._commit("tests/test_x.py", self.TWO_TESTS)
        self._stage(
            "tests/test_x.py",
            f"# {MARKER} -- test_b now lives in tests/test_y.py\ndef test_a():\n    pass\n",
        )

        self._assert_clean()


class DataCaseCountTests(RelaxationCheckerTestCase):
    """Rows in `tests/data/grader_cases/` count as tests of the file that runs them."""

    RUNNER = "tests/test_eval_harness.py"
    CASES = "tests/data/grader_cases/plan.json"
    TWO_TESTS = "def test_a():\n    pass\n\n\ndef test_b():\n    pass\n"
    ONE_TEST = "def test_runner():\n    pass\n"
    ROW_A = '  {"name": "a", "passed": true},\n'
    ROW_B = '  {"name": "b", "passed": false}\n'

    def _rows(self, *rows: str) -> str:
        return '{"scenario": "plan", "cases": [\n' + "".join(rows) + "]}\n"

    def _commit_rows(self, text: str) -> None:
        self._write(self.CASES, text)
        self._git("add", "--", self.CASES)

    def test_rows_added_where_tests_were_removed_pass(self):
        self._commit(self.RUNNER, self.TWO_TESTS)
        self._stage(self.CASES, self._rows(self.ROW_A, self.ROW_B))
        self._stage(self.RUNNER, self.ONE_TEST)

        self._assert_clean()

    def test_the_same_removal_without_rows_blocks(self):
        self._commit(self.RUNNER, self.TWO_TESTS)
        self._stage(self.RUNNER, self.ONE_TEST)

        self._assert_blocks(self.RUNNER, "test_a", "no replacement")

    def test_a_json_file_outside_the_case_directory_counts_nothing(self):
        self._commit(self.RUNNER, self.TWO_TESTS)
        self._stage("tests/data/other.json", self._rows(self.ROW_A, self.ROW_B))
        self._stage(self.RUNNER, self.ONE_TEST)

        self._assert_blocks(self.RUNNER)

    def test_deleting_a_row_with_no_replacement_blocks(self):
        self._commit_rows(self._rows(self.ROW_A, self.ROW_B))
        self._commit(self.RUNNER, self.ONE_TEST)
        self._stage(self.CASES, self._rows(self.ROW_B))

        self._assert_blocks(self.RUNNER, "no replacement")

    def test_editing_a_row_passes(self):
        self._commit_rows(self._rows(self.ROW_A, self.ROW_B))
        self._commit(self.RUNNER, self.ONE_TEST)
        self._stage(self.CASES, self._rows(self.ROW_A, self.ROW_B.replace("false", "true")))

        self._assert_clean()

    def test_adding_a_row_passes(self):
        self._commit_rows(self._rows(self.ROW_B))
        self._commit(self.RUNNER, self.ONE_TEST)
        self._stage(self.CASES, self._rows(self.ROW_A, self.ROW_B))

        self._assert_clean()


class GateLimitTests(RelaxationCheckerTestCase):
    PROSE = "scripts/check-prose.py"

    def test_raising_a_prose_budget_blocks(self):
        self._commit(self.PROSE, "PARAGRAPH_WORDS = 120\n")
        self._stage(self.PROSE, "PARAGRAPH_WORDS = 150\n")

        self._assert_blocks(f"{self.PROSE}:1:", "PARAGRAPH_WORDS from 120 to 150")

    def test_lowering_a_prose_budget_passes(self):
        self._commit(self.PROSE, "PARAGRAPH_WORDS = 120\n")
        self._stage(self.PROSE, "PARAGRAPH_WORDS = 100\n")

        self._assert_clean()

    def test_a_marked_raise_passes(self):
        self._commit(self.PROSE, "MARKER_BUDGET = 9\n")
        self._stage(self.PROSE, f"MARKER_BUDGET = 10  # {MARKER} -- new fixture-free example\n")

        self._assert_clean()

    def test_raising_one_dict_entry_reports_that_entry(self):
        before = 'THRESHOLDS = {\n    "a.md": 75,\n    "b.md": 80,\n}\n'
        self._commit("scripts/self-check.py", before)
        self._stage("scripts/self-check.py", before.replace("80", "90").replace("75", "70"))

        self._assert_blocks("scripts/self-check.py:3:", "THRESHOLDS['b.md'] from 80 to 90")

    def test_removing_a_limit_entry_blocks(self):
        self._commit("evals/scenarios.py", 'FIXED_COST_OVERHEAD_CEILINGS = {"claude": 8000}\n')
        self._stage("evals/scenarios.py", "FIXED_COST_OVERHEAD_CEILINGS = {}\n")

        self._assert_blocks("removes a gate limit")

    def test_removing_the_budget_of_a_file_deleted_in_the_same_change_passes(self):
        self._commit("rules/gone.md", "Some rule.\n")
        self._commit("scripts/self-check.py", 'THRESHOLDS = {\n    "rules/gone.md": 45,\n}\n')
        self._git("rm", "-q", "--", "rules/gone.md")
        self._stage("scripts/self-check.py", "THRESHOLDS = {}\n")

        self._assert_clean()

    def test_removing_the_budget_of_a_file_that_still_exists_blocks(self):
        self._commit("rules/kept.md", "Some rule.\n")
        self._commit("scripts/self-check.py", 'THRESHOLDS = {\n    "rules/kept.md": 45,\n}\n')
        self._stage("scripts/self-check.py", "THRESHOLDS = {}\n")

        self._assert_blocks("removes a gate limit")

    def test_lowering_the_published_trial_minimum_blocks(self):
        self._commit("scripts/eval.py", "MIN_PUBLISHED_TRIALS = 5\n")
        self._stage("scripts/eval.py", "MIN_PUBLISHED_TRIALS = 3\n")

        self._assert_blocks("MIN_PUBLISHED_TRIALS from 5 to 3")

    def test_dropping_a_gate_from_check_fast_blocks(self):
        self._commit("justfile", "check-fast: lint hygiene prose\n")
        self._stage("justfile", "check-fast: lint hygiene\n")

        self._assert_blocks("dropped prose")

    def test_dropping_a_gate_from_check_staged_blocks(self):
        self._commit("justfile", "check-fast: lint prose\n\ncheck-staged: lint prose\n")
        self._stage("justfile", "check-fast: lint prose\n\ncheck-staged: lint\n")

        self._assert_blocks("check-staged: dropped prose")

    def test_adding_a_gate_to_check_fast_passes(self):
        self._commit("justfile", "check-fast: lint\n")
        self._stage("justfile", "check-fast: lint prose\n")

        self._assert_clean()


class FixtureIsolationTests(RelaxationCheckerTestCase):
    """The fixture repository does not take its behavior from the developer's git config.

    A host `core.fsmonitor` that is behind made `git add` skip a rewritten file,
    so a staged change the checker should block never reached the index and the
    pre-push suite failed on whichever test restaged a file that run (#492).
    """

    def test_a_host_file_monitor_that_is_behind_does_not_hide_a_restaged_file(self):
        with lagging_host_file_monitor() as behind:
            self._commit("justfile", "check-fast: lint hygiene prose\n")
            behind.touch()
            self._stage("justfile", "check-fast: lint hygiene\n")

            self._assert_blocks("dropped prose")


class CleanStateTests(RelaxationCheckerTestCase):
    def test_an_empty_index_passes(self):
        self._assert_clean()

    def test_an_ordinary_change_passes(self):
        self._commit("app.py", "x = 1\n")
        self._stage("app.py", "x = 1\ny = 2\n")

        self._assert_clean()


if __name__ == "__main__":
    unittest.main()
