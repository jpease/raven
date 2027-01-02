"""`[git_hooks] require_secret_scan`: the pre-commit hook, the upgrade question, and doctor."""

from __future__ import annotations

import contextlib
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import REPO_ROOT, RavenTestCase, fixture_git_env, install_ns, raven, upgrade_ns
from raven_lib.cli import build_parser
from raven_lib.config import default_config_text, load_config
from raven_lib.constants import CONFIG_PATH
from raven_lib.doctor import build_doctor_findings
from raven_lib.findings import Severity
from raven_lib.runner import RunResult

HOOKS_SRC = REPO_ROOT / "common" / ".raven" / "git-hooks"
INSTALL_LINK = "https://github.com/betterleaks/betterleaks#installation"


@unittest.skipUnless(shutil.which("git"), "git is required")
class MissingScannerTestCase(unittest.TestCase):
    """A real `git commit` on a PATH that holds no scanner unless a test adds one."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.bin = Path(tmp.name) / "bin"
        self.bin.mkdir()
        # Only these tools, so a gitleaks in a system directory stays out of reach.
        for tool in ("git", "sh", "env", "uname", "cut", "mktemp", "rm", "cat"):
            found = shutil.which(tool)
            assert found is not None, tool
            (self.bin / tool).symlink_to(found)
        (self.bin / "python3").symlink_to(sys.executable)
        self.env = fixture_git_env()
        self.env.update(
            PATH=str(self.bin),
            GIT_AUTHOR_NAME="t",
            GIT_AUTHOR_EMAIL="t@example.com",
            GIT_COMMITTER_NAME="t",
            GIT_COMMITTER_EMAIL="t@example.com",
        )
        subprocess.run(["git", "init", "-q", str(self.repo)], env=self.env, check=True)
        shutil.copytree(HOOKS_SRC, self.repo / ".raven" / "git-hooks")
        self._git("config", "core.hooksPath", ".raven/git-hooks")
        (self.repo / "page.html").write_text("<p>hi</p>\n", encoding="utf-8")
        self._git("add", "page.html")

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args], cwd=self.repo, env=self.env, capture_output=True, text=True, check=False
        )

    def _config(self, content: str | bytes) -> None:
        data = content.encode() if isinstance(content, str) else content
        (self.repo / ".raven" / "config.toml").write_bytes(data)

    def _commit(self) -> subprocess.CompletedProcess[str]:
        return self._git("commit", "-m", "feat: add a page")

    def _assert_refused(self) -> str:
        result = self._commit()
        self.assertNotEqual(result.returncode, 0, "the commit passed unscanned")
        self.assertNotEqual(self._git("rev-parse", "-q", "--verify", "HEAD").returncode, 0)
        self.assertIn("neither betterleaks nor gitleaks is installed", result.stderr)
        self.assertIn(INSTALL_LINK, result.stderr)
        self.assertIn("require_secret_scan = false", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result.stderr

    def _add_gitleaks(self, scan_exit: int) -> Path:
        log = self.bin / "scans.log"
        fake = self.bin / "gitleaks"
        fake.write_text(
            '#!/bin/sh\nif [ "$1" = version ]; then echo 8.24.0; exit 0; fi\n'
            f'echo "$*" >> "{log}"\nexit {scan_exit}\n',
            encoding="utf-8",
        )
        fake.chmod(0o755)
        return log

    def test_an_unset_key_refuses_the_commit(self):
        for label, text in {
            "no config": None,
            "no section": 'template = "python"\n',
            "section without the key": "[git_hooks]\nblock_prose_contrast = true\n",
        }.items():
            with self.subTest(label):
                if text is not None:
                    self._config(text)
                self._assert_refused()

    def test_true_refuses_the_commit(self):
        self._config("[git_hooks]\nrequire_secret_scan = true\n")
        self._assert_refused()

    def test_false_commits_with_a_one_line_notice(self):
        self._config("[git_hooks]\nrequire_secret_scan = false\n")
        result = self._commit()
        self.assertEqual(result.returncode, 0, result.stderr)
        notice = result.stderr.strip().splitlines()
        self.assertEqual(len(notice), 1, result.stderr)
        self.assertIn("not scanned for secrets", notice[0])

    def test_an_unreadable_config_refuses_even_with_the_opt_out_in_it(self):
        self._config(b"[git_hooks]\nrequire_secret_scan = false\n# caf\xe9\n")
        self.assertIn("could not be read", self._assert_refused())

    def test_a_value_that_is_no_boolean_refuses(self):
        self._config('[git_hooks]\nrequire_secret_scan = "off"\n')
        self._assert_refused()

    def test_a_missing_lib_script_refuses(self):
        self._config("[git_hooks]\nrequire_secret_scan = false\n")
        (self.repo / ".raven/git-hooks/lib/check-secret-scan-required.py").unlink()
        result = self._commit()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("raven upgrade", result.stderr)

    def test_an_installed_gitleaks_scans_whatever_the_key_says(self):
        for value in ("true", "false"):
            with self.subTest(value):
                log = self._add_gitleaks(scan_exit=1)
                log.unlink(missing_ok=True)
                self._config(f"[git_hooks]\nrequire_secret_scan = {value}\n")
                self.assertNotEqual(self._commit().returncode, 0, "a leak did not block")
                self.assertIn("--staged", log.read_text(encoding="utf-8"))

    def test_a_clean_scan_commits_without_a_notice(self):
        self._add_gitleaks(scan_exit=0)
        result = self._commit()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")


class BetterleaksHookTests(MissingScannerTestCase):
    """Which scanner a real `git commit` runs, with fakes that record their arguments."""

    def _add_betterleaks(self, scan_exit: int, version: str = "2.0.3") -> Path:
        log = self.bin / "betterleaks.log"
        fake = self.bin / "betterleaks"
        fake.write_text(
            f'#!/bin/sh\nif [ "$1" = --version ]; then echo {version}; exit 0; fi\n'
            f'echo "$*" >> "{log}"\ncat > "{log}.stdin"\nexit {scan_exit}\n',
            encoding="utf-8",
        )
        fake.chmod(0o755)
        return log

    def test_betterleaks_scans_the_staged_diff_without_contacting_providers(self):
        log = self._add_betterleaks(scan_exit=0)
        gitleaks_log = self._add_gitleaks(scan_exit=1)

        result = self._commit()

        self.assertEqual(result.returncode, 0, result.stderr)
        arguments = log.read_text(encoding="utf-8").split()
        for expected in ("--git-diff", "--validate=false", "--analyze=false", "--redact"):
            self.assertIn(expected, arguments)
        self.assertIn("+<p>hi</p>", Path(f"{log}.stdin").read_text(encoding="utf-8"))
        self.assertFalse(gitleaks_log.exists())

    def test_a_finding_or_a_failed_scan_blocks(self):
        for status in (1, 2):
            with self.subTest(status=status):
                log = self._add_betterleaks(scan_exit=status)
                log.unlink(missing_ok=True)
                self.assertNotEqual(self._commit().returncode, 0)
                self.assertTrue(log.exists(), "betterleaks did not run")

    def test_the_project_config_replaces_the_shipped_rules(self):
        log = self._add_betterleaks(scan_exit=0)
        (self.repo / ".betterleaks.toml").write_text("", encoding="utf-8")

        self.assertEqual(self._commit().returncode, 0)

        arguments = log.read_text(encoding="utf-8").split()
        self.assertEqual(arguments[arguments.index("--config") + 1], ".betterleaks.toml")

    def test_an_unsupported_version_leaves_the_scan_to_gitleaks(self):
        for version in ("1.10.1", "2.0.2", "3.0.0"):
            with self.subTest(version=version):
                log = self._add_betterleaks(scan_exit=0, version=version)
                self._add_gitleaks(scan_exit=1)
                self.assertNotEqual(self._commit().returncode, 0)
                self.assertFalse(log.exists())

    def test_gitleaks_settings_keep_the_scan_on_gitleaks(self):
        log = self._add_betterleaks(scan_exit=0)
        gitleaks_log = self._add_gitleaks(scan_exit=0)
        (self.repo / ".gitleaks.toml").write_text("", encoding="utf-8")

        self.assertEqual(self._commit().returncode, 0)

        self.assertTrue(gitleaks_log.exists())
        self.assertFalse(log.exists())

    def test_gitleaks_settings_without_gitleaks_are_named_and_still_scanned(self):
        log = self._add_betterleaks(scan_exit=0)
        (self.repo / ".gitleaks.toml").write_text("", encoding="utf-8")

        result = self._commit()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(".betterleaks.toml", result.stderr)
        self.assertTrue(log.exists())


def _without_key(text: str) -> str:
    """Config text as an install from before the setting would have it."""
    return re.sub(r"(?m)^require_secret_scan = .*\n", "", text)


class UpgradeDecisionTests(RavenTestCase):
    def setUp(self):
        super().setUp()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(raven.cmd_install(install_ns(self.destination)), 0)
        self.config = self.destination / CONFIG_PATH
        self.fresh = self.config.read_text(encoding="utf-8")
        self.config.write_text(_without_key(self.fresh), encoding="utf-8")

    def _upgrade(
        self,
        answer: object = None,
        *,
        tty: bool = True,
        installed: bool = True,
        expect: int = 0,
        **flags: object,
    ) -> str:
        """Run an upgrade; ``answer`` feeds the prompt, and None forbids one."""
        ns = upgrade_ns(self.destination)
        for name, value in flags.items():
            setattr(ns, name, value)
        replies = [answer] if answer is not None else AssertionError("prompted")
        out = io.StringIO()
        with (
            mock.patch("sys.stdin.isatty", return_value=tty),
            mock.patch("builtins.input", side_effect=replies),
            mock.patch("raven_lib.secret_scan.scanner_installed", return_value=installed),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
        ):
            self.assertEqual(raven.cmd_upgrade(ns), expect, out.getvalue())
        return out.getvalue()

    def _recorded(self) -> bool | None:
        return load_config(self.destination).require_secret_scan

    def test_new_installs_ship_the_scan_required(self):
        parsed = tomllib.loads(default_config_text("python", False))
        self.assertIs(parsed["git_hooks"]["require_secret_scan"], True)

    def test_yes_is_recorded_and_never_asked_again(self):
        for answer in ("y", ""):
            with self.subTest(answer=answer):
                self.config.write_text(_without_key(self.fresh), encoding="utf-8")
                self.assertNotIn(INSTALL_LINK, self._upgrade(answer))
                self.assertIs(self._recorded(), True)
                self._upgrade()

    def test_yes_without_gitleaks_says_how_to_install_it(self):
        self.assertIn(INSTALL_LINK, self._upgrade("y", installed=False))
        self.assertIs(self._recorded(), True)

    def test_no_is_recorded_and_never_asked_again(self):
        self.assertNotIn(INSTALL_LINK, self._upgrade("n", installed=False))
        self.assertIs(self._recorded(), False)
        self._upgrade()
        self.assertIs(self._recorded(), False)

    def test_no_terminal_records_nothing_and_says_commits_will_fail(self):
        before = self.config.read_bytes()
        output = self._upgrade(tty=False)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertRegex(output, r"commits? .*fails? .*neither")
        self.assertIn("--no-require-secret-scan", output)

    def test_end_of_input_at_the_prompt_records_nothing(self):
        before = self.config.read_bytes()
        output = self._upgrade(EOFError())
        self.assertEqual(self.config.read_bytes(), before)
        self.assertIn("--require-secret-scan", output)

    def test_dry_run_reports_the_pending_decision_only(self):
        before = self.config.read_bytes()
        output = self._upgrade(dry_run=True)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertIn("Decision needed", output)
        self.assertIn("require_secret_scan", output)

    def test_dry_run_with_a_recorded_answer_says_nothing(self):
        self.config.write_text(self.fresh, encoding="utf-8")
        self.assertNotIn("require_secret_scan", self._upgrade(dry_run=True))

    def test_flags_answer_without_a_prompt_and_replace_an_earlier_answer(self):
        for value in (True, False, True):
            with self.subTest(value=value):
                self._upgrade(require_secret_scan=value)
                self.assertIs(self._recorded(), value)

    def test_a_flag_on_a_dry_run_writes_nothing(self):
        before = self.config.read_bytes()
        output = self._upgrade(dry_run=True, require_secret_scan=False)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertIn("require_secret_scan = false", output)
        self.assertNotIn("Decision needed", output)

    def test_the_parser_maps_both_flags_and_refuses_them_together(self):
        parser = build_parser()
        for argv, expected in (
            ([], None),
            (["--require-secret-scan"], True),
            (["--no-require-secret-scan"], False),
        ):
            self.assertIs(parser.parse_args(["upgrade", *argv]).require_secret_scan, expected)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(["upgrade", "--require-secret-scan", "--no-require-secret-scan"])

    def _drop_git_hooks_section(self) -> None:
        head, _, tail = self.fresh.partition("[git_hooks]\n")
        rest = tail[tail.index("# [sources.superpowers]") :]
        self.config.write_text(head + rest, encoding="utf-8")

    def test_sync_config_appends_the_section_with_the_users_answer(self):
        for answer, expected in (("n", False), ("y", True)):
            with self.subTest(answer=answer):
                self._drop_git_hooks_section()
                self._upgrade(answer, sync_config=True)
                self.assertIs(self._recorded(), expected)
                text = self.config.read_text(encoding="utf-8")
                self.assertIn("block_prose_contrast = true", text)
                self.assertEqual(text.count("require_secret_scan ="), 1)

    def test_sync_config_without_a_terminal_leaves_the_question_open(self):
        self._drop_git_hooks_section()
        self._upgrade(tty=False, sync_config=True)
        self.assertIsNone(self._recorded())
        self.assertIn("block_prose_contrast = true", self.config.read_text(encoding="utf-8"))
        self._upgrade("n")
        self.assertIs(self._recorded(), False)

    def test_a_refused_upgrade_asks_nothing(self):
        (self.destination / ".raven" / "manifest.json").write_text("{", encoding="utf-8")
        before = self.config.read_bytes()
        self._upgrade(expect=2)
        self.assertEqual(self.config.read_bytes(), before)

    def test_no_question_when_raven_ships_no_pre_commit_hook_here(self):
        text = self.config.read_text(encoding="utf-8")
        self.config.write_text(text.replace("\nhooks = true", "\nhooks = false", 1), "utf-8")
        self._upgrade()
        self.assertIsNone(self._recorded())

    def test_an_inline_table_is_left_alone_with_the_edit_to_make(self):
        self._drop_git_hooks_section()
        text = self.config.read_text(encoding="utf-8")
        text = text.replace(
            "\n[components]", "\ngit_hooks = { block_prose_contrast = true }\n[components]", 1
        )
        self.config.write_text(text, encoding="utf-8")
        output = self._upgrade("n", expect=2)
        self.assertEqual(self.config.read_text(encoding="utf-8"), text)
        self.assertIn("require_secret_scan = false", output)
        self.assertIn("by hand", output)


def _runner(gitleaks: bool):
    def run(cmd, cwd):
        found = gitleaks and cmd[0] == "gitleaks"
        return RunResult(
            ok=found, code=0 if found else 127, stdout="", stderr="", found=found, timed_out=False
        )

    return run


UNDECIDED = "doctor.config.secret_scan_undecided"
MISSING = "doctor.hooks.secret_scanner_missing"
STALE = "doctor.hooks.secret_scan_stale"
INERT = "doctor.hooks.secret_scan_inert"
_ALL = {UNDECIDED, MISSING, STALE, INERT}


class DoctorSecretScanTests(RavenTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, fixture_git_env(), clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        subprocess.run(["git", "init", "-q", str(self.destination)], check=True)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(raven.cmd_install(install_ns(self.destination)), 0)
        self.config = self.destination / CONFIG_PATH
        self.hook = self.destination / ".raven" / "git-hooks" / "pre-commit"

    def _set(self, value: str | None) -> None:
        text = self.config.read_text(encoding="utf-8")
        line = "" if value is None else f"require_secret_scan = {value}\n"
        self.config.write_text(
            re.sub(r"(?m)^require_secret_scan = .*\n", line, text), encoding="utf-8"
        )

    def _findings(self, *, gitleaks: bool):
        found = build_doctor_findings(self.destination, _runner(gitleaks))
        mine = {f.id: f for f in found if f.id in _ALL}
        for finding in mine.values():
            self.assertEqual(finding.severity, Severity.WARN)
        return mine

    def _husky(self, hook_text: str) -> None:
        husky = self.destination / ".husky"
        (husky / "_").mkdir(parents=True)
        (husky / "pre-commit").write_text(hook_text, encoding="utf-8")
        subprocess.run(
            ["git", "-C", str(self.destination), "config", "core.hooksPath", ".husky/_"], check=True
        )

    def test_a_default_install_with_gitleaks_is_quiet(self):
        self.assertEqual(self._findings(gitleaks=True), {})

    def test_required_and_missing_warns(self):
        findings = self._findings(gitleaks=False)
        self.assertEqual(set(findings), {MISSING})
        self.assertIn(INSTALL_LINK, findings[MISSING].fix or "")

    def test_an_unset_key_warns_with_or_without_gitleaks(self):
        self._set(None)
        self.assertEqual(set(self._findings(gitleaks=True)), {UNDECIDED})
        self.assertEqual(set(self._findings(gitleaks=False)), {UNDECIDED, MISSING})

    def test_an_opted_out_repository_is_quiet(self):
        self._set("false")
        self.assertEqual(self._findings(gitleaks=False), {})

    def test_an_edited_hook_from_before_the_check_warns(self):
        self.hook.write_text("#!/bin/sh\ngitleaks git --staged || exit 1\n", encoding="utf-8")
        findings = self._findings(gitleaks=False)
        self.assertEqual(set(findings), {STALE, MISSING})
        self.assertNotIn("refuses", findings[MISSING].detail)
        self.assertIn("raven accept", findings[STALE].fix or "")

    def test_husky_without_a_scan_warns(self):
        self._husky("just check-fast\n")
        finding = self._findings(gitleaks=True)[INERT]
        self.assertIn("husky", finding.detail)

    def test_husky_running_gitleaks_itself_is_quiet(self):
        self._husky("gitleaks git --staged --redact\n")
        self.assertEqual(self._findings(gitleaks=True), {})

    def test_a_pre_commit_framework_hook_is_reported_with_the_setting(self):
        (self.destination / ".git" / "hooks" / "pre-commit").write_text(
            "#!/usr/bin/env bash\n# File generated by pre-commit: https://pre-commit.com\n",
            encoding="utf-8",
        )
        found = {f.id: f for f in build_doctor_findings(self.destination, _runner(True))}
        finding = found["doctor.hooks.pre-commit"]
        self.assertEqual(finding.severity, Severity.WARN)
        self.assertIn("[git_hooks] require_secret_scan", finding.detail)


if __name__ == "__main__":
    unittest.main()
