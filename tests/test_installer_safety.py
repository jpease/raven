"""Regression tests for epic #29 — installer failures must be safe and deterministic.

Covers:
- #30 reject malformed config instead of falling back to the default template
- #31 validate install requests before writing any configuration
- #32 preflight destination path collisions before copying files
- #68 EOF at the interactive prompt, case-variant template names, and
  conflicting explicit languages
"""

import argparse
import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar
from unittest import mock

from helpers import RavenTestCase, raven
from raven_lib.findings import Severity


def _install_ns(
    destination,
    *,
    language=None,
    overrides=None,
    dry_run=False,
    platform=None,
    include_readme=False,
):
    return argparse.Namespace(
        destination=str(destination),
        language=language,
        args=None,
        overrides=overrides or [],
        dry_run=dry_run,
        include_readme=include_readme,
        adopt=[],
        platform=platform,
    )


def _upgrade_ns(destination, *, overrides=None, dry_run=False):
    return argparse.Namespace(
        destination=str(destination),
        overrides=overrides or [],
        dry_run=dry_run,
        include_readme=False,
        adopt=[],
    )


def _write_config(destination, text):
    config_path = destination / ".raven" / "config.toml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(text, encoding="utf-8")
    return config_path


def _accept_ns(destination, *, paths=None, dry_run=False, include_readme=False):
    return argparse.Namespace(
        destination=str(destination),
        paths=paths or [],
        dry_run=dry_run,
        include_readme=include_readme,
    )


def _tree(destination):
    return sorted(p.relative_to(destination).as_posix() for p in destination.rglob("*"))


# ---------------------------------------------------------------------------
# #30 — Reject malformed config instead of selecting the default template
# ---------------------------------------------------------------------------
class MalformedConfigTests(RavenTestCase):
    def test_parse_config_toml_rejects_malformed_line(self):
        with self.assertRaises(raven.ConfigError):
            raven.parse_config_toml("this is not valid toml\n")

    def test_load_config_raises_with_path_context(self):
        _write_config(self.destination, "this is not valid toml\n")
        with self.assertRaises(raven.ConfigError) as ctx:
            raven.load_config(self.destination)
        self.assertIn("config.toml", str(ctx.exception))

    def test_upgrade_dry_run_reports_error_and_no_template_fallback(self):
        _write_config(self.destination, "this is not valid toml\n")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_upgrade(_upgrade_ns(self.destination, dry_run=True))
        self.assertEqual(rc, 2)
        self.assertIn("not valid Raven config", err.getvalue())
        # Must not silently plan an install of the first language template.
        self.assertNotIn("Template:", err.getvalue())

    def test_install_rejects_malformed_config(self):
        _write_config(self.destination, "garbage\n")
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_install(_install_ns(self.destination))
        self.assertEqual(rc, 2)

    def test_missing_template_value_does_not_fall_back(self):
        # A structurally valid config with no template line must error, not
        # default to the first language template.
        _write_config(self.destination, 'schema = 1\n[issue_tracker]\nplatform = "none"\n')
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_upgrade(_upgrade_ns(self.destination))
        self.assertEqual(rc, 2)
        self.assertIn("does not configure a template", err.getvalue())

    def test_doctor_reports_malformed_config_without_crashing(self):
        _write_config(self.destination, "garbage\n")
        findings = raven.build_doctor_findings(self.destination)
        self.assertTrue(
            any(f.severity is Severity.ERROR and "malformed" in f.title.lower() for f in findings)
        )

    def test_assess_reports_malformed_config_without_crashing(self):
        _write_config(self.destination, "garbage\n")
        findings = raven.build_assess_findings(self.destination, run=False)
        self.assertTrue(
            any(f.severity is Severity.ERROR and "malformed" in f.title.lower() for f in findings)
        )

    def test_upgrade_rejects_quoted_include_readme_and_writes_nothing(self):
        # Issue #106 -- a structurally valid config with include_readme = "false"
        # (a quoted string) must be rejected, not silently coerced to True via
        # bool("false"). Nothing should be written on rejection.
        _write_config(
            self.destination,
            'template = "python"\ninclude_readme = "false"\n[issue_tracker]\nplatform = "none"\n',
        )
        before = _tree(self.destination)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_upgrade(_upgrade_ns(self.destination))
        self.assertEqual(rc, 2)
        self.assertIn("include_readme must be true or false", err.getvalue())
        self.assertEqual(_tree(self.destination), before)

    def test_install_rejects_quoted_include_readme(self):
        _write_config(
            self.destination,
            'template = "python"\ninclude_readme = "false"\n[issue_tracker]\nplatform = "none"\n',
        )
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_install(_install_ns(self.destination))
        self.assertEqual(rc, 2)

    def test_doctor_reports_quoted_include_readme_as_malformed(self):
        _write_config(
            self.destination,
            'template = "python"\ninclude_readme = "false"\n[issue_tracker]\nplatform = "none"\n',
        )
        findings = raven.build_doctor_findings(self.destination)
        self.assertTrue(
            any(
                f.severity is Severity.ERROR
                and "malformed" in f.title.lower()
                and "include_readme" in f.detail
                for f in findings
            )
        )

    def test_assess_reports_quoted_include_readme_as_malformed(self):
        _write_config(
            self.destination,
            'template = "python"\ninclude_readme = "false"\n[issue_tracker]\nplatform = "none"\n',
        )
        findings = raven.build_assess_findings(self.destination, run=False)
        self.assertTrue(
            any(
                f.severity is Severity.ERROR
                and "malformed" in f.title.lower()
                and "include_readme" in f.detail
                for f in findings
            )
        )


# ---------------------------------------------------------------------------
# #31 — Validate install requests before writing configuration
# ---------------------------------------------------------------------------
class InstallValidationTests(RavenTestCase):
    def test_fresh_install_rejected_override_writes_nothing(self):
        before = _tree(self.destination)
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_install(
                _install_ns(self.destination, language="python", overrides=["does/not/exist"])
            )
        self.assertEqual(rc, 2)
        self.assertFalse((self.destination / ".raven" / "config.toml").exists())
        self.assertEqual(_tree(self.destination), before)

    def test_existing_config_rejected_install_does_not_change_platform(self):
        config_path = _write_config(
            self.destination, raven.default_config_text("python", False, "none")
        )
        before_bytes = config_path.read_bytes()
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_install(
                _install_ns(self.destination, overrides=["does/not/exist"], platform="github")
            )
        self.assertEqual(rc, 2)
        # Config bytes are unchanged: the rejected request never reached the write.
        self.assertEqual(config_path.read_bytes(), before_bytes)

    def test_successful_install_still_writes_config(self):
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_install(_install_ns(self.destination, language="python"))
        self.assertEqual(rc, 0)
        self.assertTrue((self.destination / ".raven" / "config.toml").exists())
        self.assertTrue((self.destination / "AGENTS.md").exists())

    def test_fresh_install_with_include_readme_persists_flag_in_config(self):
        # Regression for #65: --include-readme on a fresh install must survive
        # into config.toml, not just the one-off copy, so later plain
        # `raven upgrade` runs keep including README.md.
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_install(
                _install_ns(self.destination, language="python", include_readme=True)
            )
        self.assertEqual(rc, 0)
        config_path = self.destination / ".raven" / "config.toml"
        self.assertTrue(config_path.exists())
        self.assertIn("include_readme = true", config_path.read_text(encoding="utf-8"))
        self.assertEqual(raven.load_config(self.destination).include_readme, True)


# ---------------------------------------------------------------------------
# #32 — Preflight destination path collisions before copying files
# ---------------------------------------------------------------------------
class PathCollisionTests(RavenTestCase):
    def test_find_path_collisions_detects_non_directory_ancestor(self):
        (self.destination / ".claude").mkdir()
        (self.destination / ".claude" / "docs").write_text("x", encoding="utf-8")
        collisions = raven.find_path_collisions(
            self.destination, [".claude/docs/raven-namespace.md"]
        )
        self.assertEqual(collisions, [".claude/docs"])

    def test_find_path_collisions_rejects_symlink_to_directory(self):
        # A symlinked ancestor resolves through to its target, so writes beneath
        # it escape the destination tree. Treat it as a collision even though it
        # points at a real directory.
        real = self.destination / "real_dir"
        real.mkdir()
        (self.destination / ".claude").symlink_to(real)
        collisions = raven.find_path_collisions(self.destination, [".claude/docs/x.md"])
        self.assertEqual(collisions, [".claude"])

    def test_find_path_collisions_reports_early_and_late_targets(self):
        (self.destination / ".agents").write_text("x", encoding="utf-8")
        (self.destination / "zzz").write_text("x", encoding="utf-8")
        collisions = raven.find_path_collisions(
            self.destination, [".agents/skills/s.md", "zzz/deep/late.md"]
        )
        self.assertEqual(collisions, [".agents", "zzz"])

    def test_install_collision_leaves_destination_unchanged(self):
        (self.destination / ".claude").mkdir()
        (self.destination / ".claude" / "docs").write_text("planted", encoding="utf-8")
        before = _tree(self.destination)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_install(_install_ns(self.destination, language="python"))
        self.assertEqual(rc, 2)
        self.assertIn(".claude/docs", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        # Nothing was written: no config, no managed files, planted file intact.
        self.assertEqual(_tree(self.destination), before)
        self.assertEqual(
            (self.destination / ".claude" / "docs").read_text(encoding="utf-8"), "planted"
        )

    def test_dry_run_reports_collision_and_writes_nothing(self):
        (self.destination / ".agents").write_text("planted", encoding="utf-8")
        before = _tree(self.destination)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_install(_install_ns(self.destination, language="python", dry_run=True))
        self.assertEqual(rc, 2)
        self.assertIn(".agents", err.getvalue())
        self.assertEqual(_tree(self.destination), before)


# ---------------------------------------------------------------------------
# #45 — Block writes through ancestor directory symlinks
# ---------------------------------------------------------------------------
class AncestorSymlinkContainmentTests(RavenTestCase):
    def _external_dir(self):
        external = tempfile.TemporaryDirectory()
        self.addCleanup(external.cleanup)
        return Path(external.name)

    def test_install_through_claude_ancestor_symlink_writes_nothing_external(self):
        external = self._external_dir()
        (self.destination / ".claude").symlink_to(external)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_install(_install_ns(self.destination, language="python"))
        self.assertEqual(rc, 2)
        self.assertIn(".claude", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        # The external directory the symlink points at is untouched.
        self.assertEqual(list(external.iterdir()), [])
        # No config was written either.
        self.assertFalse((self.destination / ".raven" / "config.toml").exists())

    def test_upgrade_through_raven_ancestor_symlink_writes_nothing_external(self):
        # A symlinked .raven would redirect config, manifest, and merge-state
        # writes outside the destination.
        external = self._external_dir()
        (external / "config.toml").write_text(
            raven.default_config_text("python", False, "none"), encoding="utf-8"
        )
        (self.destination / ".raven").symlink_to(external)
        before = sorted(p.name for p in external.iterdir())
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_upgrade(_upgrade_ns(self.destination))
        self.assertEqual(rc, 2)
        self.assertIn(".raven", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        # No manifest or merge artifacts were written through the symlink.
        self.assertEqual(sorted(p.name for p in external.iterdir()), before)

    def test_dry_run_reports_ancestor_symlink_and_writes_nothing(self):
        external = self._external_dir()
        (self.destination / ".claude").symlink_to(external)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_install(_install_ns(self.destination, language="python", dry_run=True))
        self.assertEqual(rc, 2)
        self.assertIn(".claude", err.getvalue())
        self.assertEqual(list(external.iterdir()), [])


# ---------------------------------------------------------------------------
# #101 — Block writes through a symlinked final state file (.raven is a real dir)
# ---------------------------------------------------------------------------
class StateFileSymlinkContainmentTests(RavenTestCase):
    """A symlinked .raven/config.toml or .raven/manifest.json (while .raven is a
    real directory) must not let Raven read/write through it to an external file.

    The ancestor collision check only inspects directories, so it never sees a
    symlinked *final* state file; these tests cover that gap.
    """

    def _external_dir(self):
        external = tempfile.TemporaryDirectory()
        self.addCleanup(external.cleanup)
        return Path(external.name)

    def _install_python(self):
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_install(_install_ns(self.destination, language="python"))
        self.assertEqual(rc, 0)

    def test_find_state_symlink_collisions_flags_symlinked_state_path(self):
        (self.destination / ".raven").mkdir()
        real = self.destination / "elsewhere.json"
        real.write_text("{}", encoding="utf-8")
        (self.destination / ".raven" / "manifest.json").symlink_to(real)
        result = raven.find_state_symlink_collisions(
            self.destination, [".raven/manifest.json", ".raven/config.toml"]
        )
        self.assertEqual(result, [".raven/manifest.json"])

    def test_find_state_symlink_collisions_ignores_real_and_absent(self):
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text("x", encoding="utf-8")
        # config.toml is a real file; manifest.json is absent. Neither is a symlink.
        result = raven.find_state_symlink_collisions(
            self.destination, [".raven/config.toml", ".raven/manifest.json"]
        )
        self.assertEqual(result, [])

    def test_find_state_symlink_collisions_flags_broken_symlink(self):
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "manifest.json").symlink_to(self.destination / "gone.json")
        result = raven.find_state_symlink_collisions(self.destination, [".raven/manifest.json"])
        self.assertEqual(result, [".raven/manifest.json"])

    def test_upgrade_through_manifest_symlink_leaves_external_unchanged(self):
        self._install_python()
        external = self._external_dir()
        manifest_path = self.destination / ".raven" / "manifest.json"
        external_manifest = external / "manifest.json"
        external_manifest.write_bytes(manifest_path.read_bytes())
        manifest_path.unlink()
        manifest_path.symlink_to(external_manifest)
        before = external_manifest.read_bytes()

        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_upgrade(_upgrade_ns(self.destination))
        self.assertEqual(rc, 2)
        self.assertIn("manifest.json", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        # The external target the symlink points at is byte-for-byte unchanged,
        # and the link itself is preserved (nothing was rewritten through it).
        self.assertEqual(external_manifest.read_bytes(), before)
        self.assertTrue(manifest_path.is_symlink())

    def test_upgrade_dry_run_reports_manifest_symlink_and_writes_nothing(self):
        self._install_python()
        external = self._external_dir()
        manifest_path = self.destination / ".raven" / "manifest.json"
        external_manifest = external / "manifest.json"
        external_manifest.write_bytes(manifest_path.read_bytes())
        manifest_path.unlink()
        manifest_path.symlink_to(external_manifest)
        before = external_manifest.read_bytes()

        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_upgrade(_upgrade_ns(self.destination, dry_run=True))
        # Dry-run reports the same collision as live execution (parity) and
        # never touches the external file.
        self.assertEqual(rc, 2)
        self.assertIn("manifest.json", err.getvalue())
        self.assertEqual(external_manifest.read_bytes(), before)

    def test_upgrade_through_broken_manifest_symlink_is_rejected(self):
        self._install_python()
        external = self._external_dir()
        manifest_path = self.destination / ".raven" / "manifest.json"
        manifest_path.unlink()
        manifest_path.symlink_to(external / "does-not-exist.json")

        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_upgrade(_upgrade_ns(self.destination))
        self.assertEqual(rc, 2)
        self.assertIn("manifest.json", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    def test_install_through_config_symlink_leaves_external_unchanged(self):
        self._install_python()
        external = self._external_dir()
        config_path = self.destination / ".raven" / "config.toml"
        external_config = external / "config.toml"
        external_config.write_bytes(config_path.read_bytes())
        config_path.unlink()
        config_path.symlink_to(external_config)
        before = external_config.read_bytes()

        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_install(_install_ns(self.destination, platform="github"))
        self.assertEqual(rc, 2)
        self.assertIn("config.toml", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        # The external config's platform is not changed by the rejected install.
        self.assertEqual(external_config.read_bytes(), before)
        self.assertTrue(config_path.is_symlink())

    def test_save_manifest_replaces_symlink_in_place(self):
        # Durable containment for the cmd_accept path, which does not go through
        # the _run preflight: save_manifest must land on a real file inside the
        # destination rather than following a symlink out of it.
        external = self._external_dir()
        (self.destination / ".raven").mkdir()
        external_manifest = external / "manifest.json"
        external_manifest.write_text('{"schema": 1, "files": {}}\n', encoding="utf-8")
        before = external_manifest.read_bytes()
        manifest_path = self.destination / ".raven" / "manifest.json"
        manifest_path.symlink_to(external_manifest)

        raven.save_manifest(self.destination, {"schema": 1, "files": {"a": {}}})

        self.assertFalse(manifest_path.is_symlink())
        self.assertIn('"a"', manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(external_manifest.read_bytes(), before)


# ---------------------------------------------------------------------------
# #47 — Report unreadable Raven config as invalid
# ---------------------------------------------------------------------------
class UnreadableConfigTests(RavenTestCase):
    def _write_bytes(self, raw: bytes):
        config_path = self.destination / ".raven" / "config.toml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_bytes(raw)
        return config_path

    def test_load_config_raises_on_invalid_utf8(self):
        self._write_bytes(b"\xff\xfe\x00")
        with self.assertRaises(raven.ConfigError) as ctx:
            raven.load_config(self.destination)
        self.assertIn("config.toml", str(ctx.exception))

    def test_load_config_raises_on_read_oserror(self):
        # A directory at the config path makes read_text raise IsADirectoryError
        # (an OSError), standing in for any I/O failure.
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").mkdir()
        with self.assertRaises(raven.ConfigError):
            raven.load_config(self.destination)

    def test_doctor_reports_unreadable_config_as_single_error(self):
        self._write_bytes(b"\xff\xfe\x00")
        findings = raven.build_doctor_findings(self.destination)
        config_errors = [
            f for f in findings if f.id == "doctor.install.config" and f.severity is Severity.ERROR
        ]
        # Reported once, not five duplicate warnings.
        self.assertEqual(len(config_errors), 1)

    def test_doctor_cli_exits_non_zero_for_unreadable_config(self):
        self._write_bytes(b"\xff\xfe\x00")
        ns = argparse.Namespace(destination=str(self.destination), json=True)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = raven.cmd_doctor(ns)
        self.assertNotEqual(rc, 0)

    def test_assess_reports_unreadable_config_as_error(self):
        self._write_bytes(b"\xff\xfe\x00")
        findings = raven.build_assess_findings(self.destination, run=False)
        self.assertTrue(any(f.severity is Severity.ERROR for f in findings))


# ---------------------------------------------------------------------------
# #68 — EOF, case-variant templates, and conflicting explicit languages
# ---------------------------------------------------------------------------
class LanguageHandlingTests(RavenTestCase):
    def test_select_language_eof_aborts_instead_of_looping(self):
        # Ctrl-D at the prompt must abort like the non-tty path, not loop
        # forever re-printing the range prompt on every EOFError.
        with (
            mock.patch("sys.stdin.isatty", return_value=True),
            mock.patch("builtins.input", side_effect=EOFError),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as err,
            self.assertRaises(SystemExit) as ctx,
        ):
            raven.select_language_interactively()
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("language required", err.getvalue())

    def test_init_rejects_case_variant_language_name(self):
        # "Python" must not silently resolve to the "python" template
        # directory via a case-insensitive filesystem lookup.
        err = io.StringIO()
        ns = argparse.Namespace(destination=str(self.destination), language="Python")
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_init(ns)
        self.assertEqual(rc, 2)
        self.assertIn("unknown language template", err.getvalue())
        self.assertFalse((self.destination / ".raven" / "config.toml").exists())

    def test_install_rejects_case_variant_language_name(self):
        err = io.StringIO()
        with (
            contextlib.redirect_stderr(err),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            raven.cmd_install(_install_ns(self.destination, language="Python"))
        self.assertFalse((self.destination / ".raven" / "config.toml").exists())

    def test_install_rejects_conflicting_explicit_language(self):
        _write_config(self.destination, raven.default_config_text("python", False, "none"))
        before = (self.destination / ".raven" / "config.toml").read_bytes()
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_install(_install_ns(self.destination, language="go"))
        self.assertEqual(rc, 2)
        self.assertIn("python", err.getvalue())
        self.assertIn("go", err.getvalue())
        # The configured template is untouched by the conflicting request.
        self.assertEqual((self.destination / ".raven" / "config.toml").read_bytes(), before)


# ---------------------------------------------------------------------------
# #174 — an existing config's `template` value must be re-validated against
# list_language_templates() on every path that resolves it (upgrade, upgrade
# --dry-run, accept), not only when a fresh config is created. `template = ""`
# and `template = "common"`/`"scripts"` (real, non-template subdirectories of
# the Raven checkout) previously slipped past `_run`'s bare `is_dir()` check,
# turning `template = ""` in particular into a plan to copy the entire Raven
# checkout (REPO_ROOT / "" == REPO_ROOT) into the destination.
# ---------------------------------------------------------------------------
class InvalidTemplateValueTests(RavenTestCase):
    _BAD_TEMPLATES: ClassVar[list[str]] = ["", "common", "scripts"]

    def _fresh_destination(self):
        """An isolated temp destination, independent of `self.destination`.

        Each bad-template case gets its own real install so a `subTest` loop
        never reuses filesystem state across iterations (unlike re-invoking
        `setUp()` mid-test, which piles up cleanups on the shared instance).
        """
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def _install_python(self, destination):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = raven.cmd_install(_install_ns(destination, language="python"))
        self.assertEqual(rc, 0)

    def _corrupt_template(self, destination, bad_value):
        """Rewrite only the `template = "..."` line an install just wrote."""
        config_path = destination / ".raven" / "config.toml"
        text = config_path.read_text(encoding="utf-8")
        new_text = text.replace('template = "python"', f'template = "{bad_value}"')
        self.assertNotEqual(new_text, text, "expected exactly one template line to replace")
        config_path.write_text(new_text, encoding="utf-8")

    def test_upgrade_dry_run_rejects_invalid_template_and_writes_nothing(self):
        for bad_value in self._BAD_TEMPLATES:
            with self.subTest(template=bad_value):
                destination = self._fresh_destination()
                self._install_python(destination)
                self._corrupt_template(destination, bad_value)
                before = _tree(destination)
                err = io.StringIO()
                with (
                    contextlib.redirect_stderr(err),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    rc = raven.cmd_upgrade(_upgrade_ns(destination, dry_run=True))
                self.assertEqual(rc, 2)
                self.assertEqual(_tree(destination), before)

    def test_upgrade_rejects_invalid_template_and_writes_nothing(self):
        for bad_value in self._BAD_TEMPLATES:
            with self.subTest(template=bad_value):
                destination = self._fresh_destination()
                self._install_python(destination)
                self._corrupt_template(destination, bad_value)
                before = _tree(destination)
                err = io.StringIO()
                with (
                    contextlib.redirect_stderr(err),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    rc = raven.cmd_upgrade(_upgrade_ns(destination))
                self.assertEqual(rc, 2)
                self.assertEqual(_tree(destination), before)

    def test_accept_rejects_invalid_template_and_writes_nothing(self):
        for bad_value in self._BAD_TEMPLATES:
            with self.subTest(template=bad_value):
                destination = self._fresh_destination()
                self._install_python(destination)
                self._corrupt_template(destination, bad_value)
                before = _tree(destination)
                err = io.StringIO()
                with (
                    contextlib.redirect_stderr(err),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    rc = raven.cmd_accept(_accept_ns(destination))
                self.assertEqual(rc, 2)
                self.assertEqual(_tree(destination), before)

    def test_doctor_reports_invalid_template_as_error(self):
        for bad_value in self._BAD_TEMPLATES:
            with self.subTest(template=bad_value):
                destination = self._fresh_destination()
                self._install_python(destination)
                self._corrupt_template(destination, bad_value)
                findings = raven.build_doctor_findings(destination)
                self.assertTrue(
                    any(f.severity is Severity.ERROR for f in findings),
                    f"expected an ERROR finding for template={bad_value!r}",
                )

    def test_doctor_does_not_error_on_a_valid_template(self):
        # Control: a real, valid template must not trip the new check.
        # Deliberately not "dotfiles" -- gate_spec_for("dotfiles") is None even
        # though "dotfiles" is a real, valid template (a pre-existing doctor.py
        # gap tracked separately, out of scope for #174).
        self._install_python(self.destination)
        findings = raven.build_doctor_findings(self.destination)
        self.assertFalse(any(f.severity is Severity.ERROR for f in findings))


# ---------------------------------------------------------------------------
# #70 — install_git_hooks core.hooksPath edge cases
# ---------------------------------------------------------------------------
class GitHooksInstallMessageTests(RavenTestCase):
    def test_install_reports_actual_custom_hooks_path_not_dot_git(self):
        # Regression: the success message hard-coded ".git/hooks/<h>" even when
        # core.hooksPath pointed elsewhere.
        subprocess.run(["git", "init", str(self.destination)], capture_output=True, check=True)
        (self.destination / ".githooks").mkdir()
        subprocess.run(
            ["git", "-C", str(self.destination), "config", "core.hooksPath", ".githooks"],
            capture_output=True,
            check=True,
        )
        out = io.StringIO()
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(out):
            rc = raven.cmd_install(_install_ns(self.destination, language="python"))
        self.assertEqual(rc, 0)
        stdout = out.getvalue()
        self.assertIn(".githooks/pre-commit", stdout)
        self.assertNotIn(".git/hooks/", stdout)


class GitHooksFromLinkedWorktreeTests(RavenTestCase):
    """#299: `raven install` from a linked worktree must not tie the shared hooks to it."""

    def test_install_from_linked_worktree_leaves_hooks_that_outlive_it(self):
        main = self.destination / "main"
        main.mkdir()
        wt = self.destination / "wt"
        env_clean = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

        def git(*args, cwd=main):
            return subprocess.run(
                ["git", "-C", str(cwd), "-c", "commit.gpgsign=false", *args],
                capture_output=True,
                text=True,
                check=True,
                env=env_clean,
            )

        git("init")
        git(
            "-c",
            "user.email=r@example.com",
            "-c",
            "user.name=R",
            "commit",
            "--allow-empty",
            "-m",
            "x",
        )
        git("worktree", "add", "-q", str(wt), "-b", "wt")
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_install(_install_ns(wt, language="python"))
        self.assertEqual(rc, 0)
        hooks = main / ".git" / "hooks"
        for name in ("commit-msg", "pre-commit", "pre-push"):
            self.assertTrue((hooks / name).is_file(), name)

        git("worktree", "remove", "--force", str(wt))

        for name in ("commit-msg", "pre-commit", "pre-push"):
            hook = hooks / name
            self.assertFalse(hook.is_symlink(), name)
            self.assertTrue(hook.is_file(), name)
            self.assertTrue(hook.stat().st_mode & 0o111, name)


# ---------------------------------------------------------------------------
# #102 — `raven init` must preflight containment like install/upgrade
# ---------------------------------------------------------------------------
class InitContainmentTests(RavenTestCase):
    """`raven init` writes a fresh config; it must reject the same unsafe path
    shapes (symlinked ancestors, symlinked/broken final state files, non-dir
    ancestors) that install/upgrade already reject, and never write externally
    or raise an uncaught FileExistsError.
    """

    def _external_dir(self):
        external = tempfile.TemporaryDirectory()
        self.addCleanup(external.cleanup)
        return Path(external.name)

    def _init_ns(self, *, language="python", platform="github"):
        return argparse.Namespace(
            destination=str(self.destination), language=language, platform=platform
        )

    def test_init_through_raven_ancestor_symlink_writes_nothing_external(self):
        external = self._external_dir()
        (self.destination / ".raven").symlink_to(external)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_init(self._init_ns())
        self.assertEqual(rc, 2)
        self.assertIn(".raven", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        # The external target the symlink points at is untouched.
        self.assertEqual(list(external.iterdir()), [])

    def test_init_with_regular_file_raven_exits_2_no_traceback(self):
        (self.destination / ".raven").write_text("not a directory", encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_init(self._init_ns())
        # Must exit 2 with a diagnostic, not raise FileExistsError (rc 1 + traceback).
        self.assertEqual(rc, 2)
        self.assertIn(".raven", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    def test_init_through_broken_config_symlink_exits_2(self):
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").symlink_to(self.destination / "gone.toml")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_init(self._init_ns())
        self.assertEqual(rc, 2)
        self.assertIn("config.toml", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    def test_init_clean_destination_creates_config(self):
        out = io.StringIO()
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(out):
            rc = raven.cmd_init(self._init_ns())
        self.assertEqual(rc, 0)
        self.assertTrue((self.destination / ".raven" / "config.toml").exists())


if __name__ == "__main__":
    unittest.main()


class MergeOnlyRootFileSymlinkTests(RavenTestCase):
    """`.gitignore`, `.gitattributes` and `.ignore` are merged in place, so a
    symlink at any of them must be refused before anything is written.
    """

    FILES = (".gitignore", ".gitattributes", ".ignore")

    def _run(self, command, *, dry_run=False):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            if command == "install":
                rc = raven.cmd_install(
                    _install_ns(self.destination, language="python", dry_run=dry_run)
                )
            else:
                rc = raven.cmd_upgrade(_upgrade_ns(self.destination, dry_run=dry_run))
        return rc, err.getvalue()

    def _snapshot(self):
        return sorted(
            p.relative_to(self.destination).as_posix()
            for p in self.destination.rglob("*")
            if not p.is_dir()
        )

    def _check(self, name, *, dangling, command, dry_run=False):
        external = tempfile.TemporaryDirectory()
        self.addCleanup(external.cleanup)
        outside = Path(external.name) / "outside"
        if not dangling:
            outside.write_text("precious\n", encoding="utf-8")
        if command == "upgrade":
            self.assertEqual(self._run("install")[0], 0)
            (self.destination / name).unlink(missing_ok=True)
        (self.destination / name).symlink_to(outside)
        before = self._snapshot()
        rc, err = self._run(command, dry_run=dry_run)
        self.assertEqual(rc, 2, err)
        self.assertIn(name, err)
        if dangling:
            self.assertFalse(outside.exists())
        else:
            self.assertEqual(outside.read_text(encoding="utf-8"), "precious\n")
        self.assertEqual(self._snapshot(), before)

    def test_install_and_upgrade_refuse_symlinked_merge_only_file(self):
        for name in self.FILES:
            for dangling in (False, True):
                for command in ("install", "upgrade"):
                    for dry_run in (False, True):
                        with self.subTest(
                            name=name, dangling=dangling, command=command, dry=dry_run
                        ):
                            self.setUp()
                            self._check(name, dangling=dangling, command=command, dry_run=dry_run)

    def test_regular_merge_only_file_still_merges(self):
        (self.destination / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
        self.assertEqual(self._run("install")[0], 0)
        text = (self.destination / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("node_modules/", text)
        self.assertIn(".claude/settings.local.json", text)


# ---------------------------------------------------------------------------
# #392 — Project-skill mirroring must not write through a symlinked skill dir
# ---------------------------------------------------------------------------
class SkillMirrorSymlinkContainmentTests(RavenTestCase):
    def _setup_skill(self, target: Path):
        skill = self.destination / ".agents" / "skills" / "evil"
        skill.mkdir(parents=True)
        (skill / ".zshenv").write_text("x\n", encoding="utf-8")
        (self.destination / ".claude" / "skills").mkdir(parents=True)
        (self.destination / ".claude" / "skills" / "evil").symlink_to(target)

    def _run(self, *, dry_run=False):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = raven.cmd_install(
                _install_ns(self.destination, language="python", dry_run=dry_run)
            )
        return rc, err.getvalue()

    def test_symlink_to_outside_dir_is_refused(self):
        external = tempfile.TemporaryDirectory()
        self.addCleanup(external.cleanup)
        self._setup_skill(Path(external.name))
        for dry_run in (True, False):
            rc, err = self._run(dry_run=dry_run)
            self.assertEqual(rc, 2)
            self.assertIn(".claude/skills/evil", err)
            self.assertEqual(list(Path(external.name).iterdir()), [])

    def test_symlink_to_in_repo_dir_is_refused(self):
        inside = self.destination / "inside"
        inside.mkdir()
        self._setup_skill(inside)
        rc, err = self._run()
        self.assertEqual(rc, 2)
        self.assertIn(".claude/skills/evil", err)
        self.assertEqual(list(inside.iterdir()), [])

    def test_normal_mirroring_still_copies(self):
        skill = self.destination / ".agents" / "skills" / "mine"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("x\n", encoding="utf-8")
        rc, _ = self._run()
        self.assertEqual(rc, 0)
        self.assertTrue((self.destination / ".claude/skills/mine/SKILL.md").is_file())
