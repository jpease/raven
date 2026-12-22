import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from helpers import RavenTestCase, place_deactivated_skill, raven
from raven_lib.config import _update_config_platform, load_config
from raven_lib.constants import CONFIG_PATH, LANE_CLAIMS, SKILLS_COMPAT_PATH, claude_config_dir
from raven_lib.doctor import (
    FOUND,
    NOT_FOUND,
    UNDETERMINABLE,
    build_doctor_findings,
    detect_plugin,
    drift_findings,
    hook_integrity_findings,
    integrity_findings,
    sources_findings,
)
from raven_lib.findings import Severity, exit_code
from raven_lib.models import Classification, OrphanClassification
from raven_lib.runner import RunResult


def _classification(needs_merge, local_only=(), will_copy=(), needs_adoption=()):
    return Classification(
        will_copy=list(will_copy),
        will_upgrade=[],
        identical=[],
        needs_merge=list(needs_merge),
        unknown_existing=[],
        excluded=[],
        local_only=list(local_only),
        needs_adoption=list(needs_adoption),
    )


def _install(testcase, platform=None):
    """Perform a real Raven install of the python template into the temp dir."""
    ns = argparse.Namespace(
        destination=str(testcase.destination),
        language="python",
        args=None,
        overrides=[],
        dry_run=False,
        include_readme=False,
        adopt=[],
        platform=platform,
    )
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        rc = raven.cmd_install(ns)
    testcase.assertEqual(rc, 0)


class DoctorIntegrityTests(RavenTestCase):
    def _ids(self, findings):
        return {f.id: f for f in findings}

    def _duplicate_agents_block(self):
        _install(self)
        agents = self.destination / "AGENTS.md"
        block = raven.raven_managed_block("# Guidance\n")
        agents.write_text("# Local\n" + block + "\n" + block + "\n", encoding="utf-8")
        return agents

    def test_duplicate_managed_blocks_fail_upgrade_naming_both_locations(self):
        # #406: the second block used to stay stale and unreported.
        agents = self._duplicate_agents_block()
        before = agents.read_text(encoding="utf-8")
        ns = argparse.Namespace(
            destination=str(self.destination),
            dry_run=False,
            include_readme=False,
            platform=None,
            sync_config=False,
            overrides=[],
            adopt=[],
            yes=True,
        )
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            rc = raven.cmd_upgrade(ns)
        self.assertNotEqual(rc, 0)
        lines = [int(n) for n in err.getvalue().split("marker lines ")[1].split(")")[0].split(", ")]
        self.assertEqual(lines, [3, 5, 7, 9])
        self.assertIn("AGENTS.md", err.getvalue())
        self.assertEqual(agents.read_text(encoding="utf-8"), before)

    def test_doctor_flags_duplicate_managed_blocks(self):
        self._duplicate_agents_block()
        ids = self._ids(build_doctor_findings(self.destination))
        self.assertEqual(ids["doctor.install.duplicate_block"].severity, Severity.ERROR)

    def test_single_managed_block_is_not_flagged_duplicate(self):
        _install(self)
        self.assertNotIn(
            "doctor.install.duplicate_block", self._ids(build_doctor_findings(self.destination))
        )

    def test_missing_config_is_single_error(self):
        findings = integrity_findings(self.destination)
        ids = self._ids(findings)
        self.assertIn("doctor.install.config", ids)
        self.assertEqual(ids["doctor.install.config"].severity, Severity.ERROR)

    def test_invalid_platform_value_is_error_not_clean(self):
        # #173: a typo'd `[issue_tracker].platform` value (e.g. "gihtub") must
        # surface as a `build_doctor_findings` ERROR, not report the
        # destination clean -- doctor.install.config already short-circuits
        # the rest of the findings on a malformed config, matching the
        # existing missing-config-file behavior above.
        _install(self, platform="github")
        _update_config_platform(self.destination / CONFIG_PATH, "gihtub")
        findings = build_doctor_findings(self.destination)
        self.assertTrue(any(f.severity == Severity.ERROR for f in findings))
        ids = self._ids(findings)
        self.assertIn("doctor.install.config", ids)
        self.assertEqual(ids["doctor.install.config"].severity, Severity.ERROR)
        self.assertEqual(len(findings), 1)

    def test_missing_agents_md_is_error_when_config_exists(self):
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "python"\n', encoding="utf-8"
        )
        findings = integrity_findings(self.destination)
        ids = self._ids(findings)
        self.assertEqual(ids["doctor.install.config"].severity, Severity.OK)
        self.assertIn("doctor.install.agents", ids)
        self.assertEqual(ids["doctor.install.agents"].severity, Severity.ERROR)

    def test_disabled_root_instructions_skips_agents_and_symlink(self):
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "python"\n\n[components]\nroot_instructions = false\n',
            encoding="utf-8",
        )
        findings = integrity_findings(self.destination)
        ids = self._ids(findings)
        self.assertNotIn("doctor.install.agents", ids)
        self.assertNotIn("doctor.install.symlink", ids)
        self.assertFalse(any(f.severity == Severity.ERROR for f in findings))

    def test_enabled_root_instructions_still_errors_when_missing(self):
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "python"\n\n[components]\nroot_instructions = true\n',
            encoding="utf-8",
        )
        findings = integrity_findings(self.destination)
        ids = self._ids(findings)
        self.assertIn("doctor.install.agents", ids)
        self.assertEqual(ids["doctor.install.agents"].severity, Severity.ERROR)
        self.assertIn("doctor.install.claude", ids)

    def test_correct_claude_import_is_ok(self):
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "python"\n', encoding="utf-8"
        )
        (self.destination / "AGENTS.md").write_text("# A\n", encoding="utf-8")
        (self.destination / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")
        findings = integrity_findings(self.destination)
        ids = self._ids(findings)
        self.assertEqual(ids["doctor.install.claude"].severity, Severity.OK)

    def test_claude_symlink_is_warn(self):
        # A repo installed before #253 still has CLAUDE.md as a symlink --
        # that is now the WARN case, not the OK one (#253 flips this).
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "python"\n', encoding="utf-8"
        )
        (self.destination / "AGENTS.md").write_text("# A\n", encoding="utf-8")
        (self.destination / "CLAUDE.md").symlink_to("AGENTS.md")
        findings = integrity_findings(self.destination)
        ids = self._ids(findings)
        self.assertEqual(ids["doctor.install.claude"].severity, Severity.WARN)

    def test_claude_wrong_content_is_warn(self):
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "python"\n', encoding="utf-8"
        )
        (self.destination / "AGENTS.md").write_text("# A\n", encoding="utf-8")
        (self.destination / "CLAUDE.md").write_text("not an import\n", encoding="utf-8")
        findings = integrity_findings(self.destination)
        ids = self._ids(findings)
        self.assertEqual(ids["doctor.install.claude"].severity, Severity.WARN)

    def test_unsupported_template_is_error(self):
        # Issue #50 — a configured but unsupported template must surface as ERROR
        # so a corrupted or mistyped template name cannot appear healthy.
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "bogus"\n', encoding="utf-8"
        )
        ids = self._ids(integrity_findings(self.destination))
        self.assertIn("doctor.install.template", ids)
        self.assertEqual(ids["doctor.install.template"].severity, Severity.ERROR)

    def test_dotfiles_template_is_not_unsupported_error(self):
        # Issue #187 -- dotfiles is a real template directory (per
        # list_language_templates()) that just ships no gate tooling. It must
        # not be reported as an unsupported/unknown template name.
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "dotfiles"\n', encoding="utf-8"
        )
        ids = self._ids(integrity_findings(self.destination))
        template_finding = ids.get("doctor.install.template")
        self.assertTrue(template_finding is None or template_finding.severity != Severity.ERROR)

    def test_generic_template_is_not_unsupported_error(self):
        # #224 -- same class as #187's dotfiles case. `generic` ships no gate
        # tooling by design, so the gate table cannot be the test for whether
        # the template name is real.
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "generic"\n', encoding="utf-8"
        )
        ids = self._ids(integrity_findings(self.destination))
        template_finding = ids.get("doctor.install.template")
        self.assertTrue(template_finding is None or template_finding.severity != Severity.ERROR)

    def test_template_switch_mismatch_is_warn(self):
        # Issue #188 -- config.template differs from the last-applied manifest
        # template, so `raven upgrade` will refuse until
        # --confirm-template-switch. doctor must surface this pending state
        # instead of reporting clean.
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "go"\n', encoding="utf-8"
        )
        (self.destination / ".raven" / "manifest.json").write_text(
            json.dumps({"schema": 1, "template": "python", "files": {}}), encoding="utf-8"
        )
        ids = self._ids(integrity_findings(self.destination))
        self.assertIn("doctor.install.template_switch_pending", ids)
        finding = ids["doctor.install.template_switch_pending"]
        self.assertEqual(finding.severity, Severity.WARN)
        self.assertIn("go", finding.detail)
        self.assertIn("python", finding.detail)

    def test_template_switch_no_mismatch_produces_no_finding(self):
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "python"\n', encoding="utf-8"
        )
        (self.destination / ".raven" / "manifest.json").write_text(
            json.dumps({"schema": 1, "template": "python", "files": {}}), encoding="utf-8"
        )
        ids = self._ids(integrity_findings(self.destination))
        self.assertNotIn("doctor.install.template_switch_pending", ids)

    def test_template_switch_fresh_install_no_manifest_produces_no_finding(self):
        # No manifest.json at all -- the normal pre-first-upgrade state, not a
        # mismatch.
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "python"\n', encoding="utf-8"
        )
        ids = self._ids(integrity_findings(self.destination))
        self.assertNotIn("doctor.install.template_switch_pending", ids)

    def test_template_switch_manifest_without_template_key_produces_no_finding(self):
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "python"\n', encoding="utf-8"
        )
        (self.destination / ".raven" / "manifest.json").write_text(
            json.dumps({"schema": 1, "files": {}}), encoding="utf-8"
        )
        ids = self._ids(integrity_findings(self.destination))
        self.assertNotIn("doctor.install.template_switch_pending", ids)


class DoctorDriftTests(RavenTestCase):
    def _config(self):
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "python"\n', encoding="utf-8"
        )

    def _drift(self, *, needs_merge, pending, local_only=(), will_copy=(), needs_adoption=()):
        self._config()
        with (
            mock.patch(
                "raven_lib.doctor.classify",
                return_value=_classification(
                    needs_merge,
                    local_only=local_only,
                    will_copy=will_copy,
                    needs_adoption=needs_adoption,
                ),
            ),
            mock.patch("raven_lib.doctor.pending_merge_paths", return_value=list(pending)),
        ):
            return {f.id: f for f in drift_findings(self.destination)}

    def test_complete_install_reports_ok_modified(self):
        _install(self)
        findings = drift_findings(self.destination)
        ids = {f.id for f in findings}
        self.assertIn("doctor.drift.modified", ids)

    def test_preexisting_starter_tool_config_is_not_reported_as_drift(self):
        # #239 -- entries_for_destination drops a starter tool config (e.g.
        # pyproject.toml) the moment the destination already has one, since
        # install never copies over a project's own config. drift_findings
        # must classify against the same entry set install used, or the
        # file it deliberately left alone comes back as "locally modified".
        (self.destination / "pyproject.toml").write_text(
            '[project]\nname = "mine"\nversion = "0.1.0"\n', encoding="utf-8"
        )
        _install(self)
        finding = {f.id: f for f in drift_findings(self.destination)}["doctor.drift.modified"]
        self.assertEqual(finding.severity, Severity.OK)
        self.assertNotIn("pyproject.toml", finding.detail)

    def test_preexisting_real_skills_dir_is_not_reported_as_drift(self):
        # #239 -- when .claude/skills already exists as a real directory (not
        # Raven's usual symlink), entries_for_destination replaces the symlink
        # entry with per-file copies. drift_findings must use that same
        # rewrite, or the directory install deliberately left alone shows up
        # as Raven-owned drift with no valid fix.
        skills_dir = self.destination / ".claude" / "skills" / "my-project-skill"
        skills_dir.mkdir(parents=True)
        (skills_dir / "SKILL.md").write_text(
            "---\nname: my-project-skill\ndescription: mine\n---\nbody\n", encoding="utf-8"
        )
        _install(self)
        finding = {f.id: f for f in drift_findings(self.destination)}["doctor.drift.modified"]
        self.assertEqual(finding.severity, Severity.OK)
        self.assertNotIn(".claude/skills", finding.detail)

    def test_missing_files_reported_and_suppress_ok(self):
        # will_copy holds template entries absent from the destination -- i.e.
        # individually deleted managed files. They must surface as drift, not be
        # masked by a "no drift detected" OK finding.
        findings = self._drift(
            needs_merge=[],
            pending=[],
            will_copy=[".claude/docs/raven-authority-map.md"],
        )
        self.assertIn("doctor.drift.missing", findings)
        self.assertEqual(findings["doctor.drift.missing"].severity, Severity.WARN)
        self.assertIn("raven-authority-map.md", findings["doctor.drift.missing"].detail)
        self.assertNotIn("doctor.drift.modified", findings)

    def test_pending_files_excluded_from_modified_count(self):
        shared = ".claude/rules/raven-python.md"
        only_modified = "pyproject.toml"
        findings = self._drift(needs_merge=[shared, only_modified], pending=[shared])
        modified = findings["doctor.drift.modified"]
        self.assertEqual(modified.severity, Severity.WARN)
        self.assertIn("1 Raven-owned file", modified.title)
        self.assertEqual(modified.detail, only_modified)
        self.assertNotIn(shared, modified.detail)
        self.assertIn("1 pending guided merge", findings["doctor.drift.pending"].title)

    def test_all_modified_are_pending_suppresses_modified_finding(self):
        shared = ".claude/rules/raven-python.md"
        findings = self._drift(needs_merge=[shared], pending=[shared])
        # Nothing is modified-without-a-merge, so no modified finding at all --
        # and no spurious "no drift detected" OK while a merge is still pending.
        self.assertNotIn("doctor.drift.modified", findings)
        self.assertIn("doctor.drift.pending", findings)

    def test_no_drift_and_no_pending_reports_ok(self):
        findings = self._drift(needs_merge=[], pending=[])
        self.assertEqual(findings["doctor.drift.modified"].severity, Severity.OK)
        self.assertNotIn("doctor.drift.pending", findings)

    def test_local_only_is_info_not_modified_warning(self):
        findings = self._drift(needs_merge=[], pending=[], local_only=["justfile"])
        # A locally customized file with no upstream change is informational,
        # never a WARN, and does not trigger the "no drift" OK either.
        self.assertIn("doctor.drift.local", findings)
        self.assertEqual(findings["doctor.drift.local"].severity, Severity.INFO)
        self.assertIn("justfile", findings["doctor.drift.local"].detail)
        self.assertNotIn("doctor.drift.modified", findings)

    def test_needs_adoption_is_warn_not_modified_and_suppresses_ok(self):
        # #200/#273: a file needing adoption consent is real, actionable
        # drift -- it must get its own WARN finding naming the exact `--adopt`
        # invocation, and must not be silently absorbed into (or masked by)
        # the generic "modified"/"no drift" findings, which no longer see it
        # since it left unknown_existing for its own classification bucket.
        findings = self._drift(needs_merge=[], pending=[], needs_adoption=[".claude/settings.json"])
        self.assertIn("doctor.drift.needs_adoption", findings)
        finding = findings["doctor.drift.needs_adoption"]
        self.assertEqual(finding.severity, Severity.WARN)
        self.assertIn(".claude/settings.json", finding.detail)
        assert finding.fix is not None
        self.assertIn("--adopt .claude/settings.json", finding.fix)
        self.assertNotIn("doctor.drift.modified", findings)

    def test_unsupported_template_drift_returns_error_not_false_ok(self):
        # Issue #50 — drift with an unsupported template must emit an ERROR and
        # must never produce a false "No Raven-owned drift detected" OK finding.
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "bogus"\n', encoding="utf-8"
        )
        findings = {f.id: f for f in drift_findings(self.destination)}
        # Must not report a healthy "no drift" OK
        ok_modified = findings.get("doctor.drift.modified")
        self.assertFalse(ok_modified and ok_modified.severity == Severity.OK)
        # Must surface an ERROR that explains the unusable template
        self.assertTrue(any(f.severity == Severity.ERROR for f in findings.values()))

    def test_dotfiles_template_drift_is_not_error(self):
        # Issue #187 -- same conflation bug in drift_findings: dotfiles has no
        # gate spec but is a real template, so drift must still be evaluated
        # rather than short-circuiting with an "unsupported template" ERROR.
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "dotfiles"\n', encoding="utf-8"
        )
        with (
            mock.patch(
                "raven_lib.doctor.classify",
                return_value=_classification([], local_only=[], will_copy=[]),
            ),
            mock.patch("raven_lib.doctor.pending_merge_paths", return_value=[]),
        ):
            findings = {f.id: f for f in drift_findings(self.destination)}
        self.assertFalse(any(f.severity == Severity.ERROR for f in findings.values()))

    def test_generic_template_drift_is_not_error(self):
        # #224 -- drift must still be evaluated for a gate-less template.
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "generic"\n', encoding="utf-8"
        )
        with (
            mock.patch(
                "raven_lib.doctor.classify",
                return_value=_classification([], local_only=[], will_copy=[]),
            ),
            mock.patch("raven_lib.doctor.pending_merge_paths", return_value=[]),
        ):
            findings = {f.id: f for f in drift_findings(self.destination)}
        self.assertFalse(any(f.severity == Severity.ERROR for f in findings.values()))

    def _add_orphan_record(self, *, installed_sha256, source_sha256):
        # .claude/docs/raven-dropped.md is not shipped anywhere in the python template, so
        # classify_orphans always treats it as an orphan once it is manifest-tracked.
        manifest = raven.load_manifest(self.destination)
        manifest["files"][".claude/docs/raven-dropped.md"] = {
            "kind": "file",
            "installedSha256": installed_sha256,
            "sourceSha256": source_sha256,
        }
        raven.save_manifest(self.destination, manifest)

    def test_doctor_reports_removable_orphan(self) -> None:
        # An orphan whose on-disk content still matches its recorded,
        # non-customized baseline is safe to remove automatically.
        _install(self)
        orphan_file = self.destination / ".claude" / "docs" / "raven-dropped.md"
        orphan_file.parent.mkdir(parents=True, exist_ok=True)
        orphan_file.write_text("dropped content\n", encoding="utf-8")
        sha = raven.file_sha256(orphan_file)
        self._add_orphan_record(installed_sha256=sha, source_sha256=sha)
        findings = {f.id: f for f in drift_findings(self.destination)}
        self.assertIn("doctor.orphan.removable", findings)
        self.assertEqual(findings["doctor.orphan.removable"].severity, Severity.WARN)
        self.assertIn(".claude/docs/raven-dropped.md", findings["doctor.orphan.removable"].detail)
        self.assertNotIn("doctor.orphan.modified", findings)

    def test_removable_orphan_suppresses_no_drift_ok(self) -> None:
        # A removable orphan is real drift the user should act on (or let
        # `raven upgrade` clean up); it must not be masked by a "no drift
        # detected" OK finding just because everything else is pristine.
        _install(self)
        orphan_file = self.destination / ".claude" / "docs" / "raven-dropped.md"
        orphan_file.parent.mkdir(parents=True, exist_ok=True)
        orphan_file.write_text("dropped content\n", encoding="utf-8")
        sha = raven.file_sha256(orphan_file)
        self._add_orphan_record(installed_sha256=sha, source_sha256=sha)
        findings = {f.id: f for f in drift_findings(self.destination)}
        self.assertIn("doctor.orphan.removable", findings)
        self.assertNotIn("doctor.drift.modified", findings)

    def test_clean_install_with_no_orphans_still_reports_ok(self) -> None:
        # Regression guard: a genuinely clean install (no orphans at all) must
        # still emit the "no drift detected" OK finding.
        _install(self)
        findings = {f.id: f for f in drift_findings(self.destination)}
        self.assertIn("doctor.drift.modified", findings)
        self.assertEqual(findings["doctor.drift.modified"].severity, Severity.OK)

    def test_doctor_reports_modified_orphan(self) -> None:
        # An orphan whose on-disk content diverges from its recorded baseline
        # must be reported for manual review, never auto-removed.
        _install(self)
        orphan_file = self.destination / ".claude" / "docs" / "raven-dropped.md"
        orphan_file.parent.mkdir(parents=True, exist_ok=True)
        orphan_file.write_text("dropped content\n", encoding="utf-8")
        self._add_orphan_record(installed_sha256="a" * 64, source_sha256="a" * 64)
        findings = {f.id: f for f in drift_findings(self.destination)}
        self.assertIn("doctor.orphan.modified", findings)
        self.assertEqual(findings["doctor.orphan.modified"].severity, Severity.WARN)
        self.assertIn(".claude/docs/raven-dropped.md", findings["doctor.orphan.modified"].detail)
        self.assertNotIn("doctor.orphan.removable", findings)

    def test_skill_twins_collapse_to_one_reported_path(self):
        # Since #274 each skill is installed twice -- `.agents/skills/<name>`
        # and its `.claude/skills/<name>` copy -- and the two are classified
        # independently, so reporting both doubled every skills finding's
        # listing and its count.
        source = ".agents/skills/raven-plan/SKILL.md"
        compat = ".claude/skills/raven-plan/SKILL.md"
        modified = self._drift(needs_merge=[source, compat], pending=[])["doctor.drift.modified"]
        self.assertEqual(modified.detail, source)
        self.assertIn("1 Raven-owned file", modified.title)

    def test_compat_skill_copy_without_its_twin_still_reports(self):
        # Only the Claude Code copy drifted while the source skill is
        # pristine: real independent drift in one copy, which collapsing must
        # not swallow.
        compat = ".claude/skills/raven-plan/SKILL.md"
        modified = self._drift(needs_merge=[compat], pending=[])["doctor.drift.modified"]
        self.assertEqual(modified.detail, compat)
        self.assertIn("1 Raven-owned file", modified.title)

    def _orphan_finding(self, relative: str):
        with mock.patch(
            "raven_lib.doctor.classify_orphans",
            return_value=OrphanClassification([relative], [], []),
        ):
            return self._drift(needs_merge=[], pending=[])["doctor.orphan.removable"]

    def test_skills_compat_orphan_wording_names_the_per_file_copies(self):
        # #274 stopped *installing* `.claude/skills` as a symlink; the template
        # still ships the link, so the generic "the template no longer ships
        # this" wording is false for this one path.
        finding = self._orphan_finding(SKILLS_COMPAT_PATH)
        self.assertNotIn("no longer ships", finding.title)
        self.assertIn("per-file copy", finding.detail)
        self.assertIn("#274", finding.detail)

    def test_ordinary_orphan_keeps_the_no_longer_ships_wording(self):
        finding = self._orphan_finding(".claude/docs/raven-dropped.md")
        self.assertIn("the template no longer ships", finding.title)
        self.assertEqual(finding.detail, ".claude/docs/raven-dropped.md")


class DoctorDeactivatedTests(RavenTestCase):
    """#160 -- doctor must report config-gated-but-still-shipped skills distinctly from orphans."""

    def test_doctor_reports_removable_deactivated_skill(self) -> None:
        _install(self)
        place_deactivated_skill(self.destination)
        findings = {f.id: f for f in drift_findings(self.destination)}
        self.assertIn("doctor.deactivated.removable", findings)
        self.assertEqual(findings["doctor.deactivated.removable"].severity, Severity.WARN)
        self.assertIn(
            ".agents/skills/raven-dotfiles/SKILL.md",
            findings["doctor.deactivated.removable"].detail,
        )
        self.assertNotIn("doctor.deactivated.preserved", findings)
        # Never labeled as an orphan: the template still ships this file.
        self.assertNotIn("doctor.orphan.removable", findings)
        self.assertNotIn("doctor.orphan.modified", findings)

    def test_removable_deactivated_skill_suppresses_no_drift_ok(self) -> None:
        _install(self)
        place_deactivated_skill(self.destination)
        findings = {f.id: f for f in drift_findings(self.destination)}
        self.assertIn("doctor.deactivated.removable", findings)
        ok_modified = findings.get("doctor.drift.modified")
        self.assertFalse(ok_modified and ok_modified.severity == Severity.OK)

    # Since #274 each skill is installed twice -- `.agents/skills/<name>` and
    # its `.claude/skills/<name>` copy -- and the two are classified
    # independently. These tests act on both copies, so each asserts one
    # logical skill's disposition rather than accidentally leaving an
    # untouched twin in a different bucket.
    SKILL_TWINS = (
        ".agents/skills/raven-dotfiles/SKILL.md",
        ".claude/skills/raven-dotfiles/SKILL.md",
    )

    def _rewrite_twin_records(self, **record) -> None:
        manifest_path = self.destination / ".raven" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for rel in self.SKILL_TWINS:
            manifest["files"][rel] = {"kind": "file", **record}
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    def test_doctor_reports_preserved_deactivated_skill(self) -> None:
        _install(self)
        place_deactivated_skill(self.destination)
        for rel in self.SKILL_TWINS:
            (self.destination / rel).write_text("edited locally\n", encoding="utf-8")
        findings = {f.id: f for f in drift_findings(self.destination)}
        self.assertIn("doctor.deactivated.preserved", findings)
        self.assertEqual(findings["doctor.deactivated.preserved"].severity, Severity.WARN)
        preserved = findings["doctor.deactivated.preserved"]
        # Both copies were edited and both are classified, but the report
        # collapses the #274 twins into the one logical skill they are, and
        # the title's count must match what it lists.
        self.assertEqual(preserved.detail, self.SKILL_TWINS[0])
        self.assertTrue(preserved.title.startswith("1 "), preserved.title)
        self.assertNotIn("doctor.deactivated.removable", findings)

    def test_a_config_that_deactivates_nothing_reports_nothing(self) -> None:
        _install(self)
        findings = {f.id: f for f in drift_findings(self.destination)}
        self.assertNotIn("doctor.deactivated.removable", findings)
        self.assertNotIn("doctor.deactivated.preserved", findings)
        self.assertEqual(findings["doctor.drift.modified"].severity, Severity.OK)

    def test_doctor_reports_stale_baseline_deactivated_skill_distinctly(self) -> None:
        # #179: a recorded baseline from an older template version, but
        # pristine on-disk content matching the *current* template, must be
        # its own WARN finding -- distinct id from doctor.deactivated.
        # preserved, and distinct wording naming `raven accept` as the fix
        # rather than accusing the user of modifying the file.
        _install(self)
        place_deactivated_skill(self.destination)
        for rel in self.SKILL_TWINS:
            self.assertTrue((self.destination / rel).exists())
        stale_hash = "a" * 64
        self._rewrite_twin_records(installedSha256=stale_hash, sourceSha256=stale_hash)

        findings = {f.id: f for f in drift_findings(self.destination)}
        self.assertIn("doctor.deactivated.stale", findings)
        self.assertEqual(findings["doctor.deactivated.stale"].severity, Severity.WARN)
        stale = findings["doctor.deactivated.stale"]
        self.assertEqual(stale.detail, self.SKILL_TWINS[0])
        self.assertTrue(stale.title.startswith("1 "), stale.title)
        assert findings["doctor.deactivated.stale"].fix is not None
        self.assertIn("raven accept", findings["doctor.deactivated.stale"].fix)
        self.assertNotIn("doctor.deactivated.preserved", findings)
        self.assertNotIn("doctor.deactivated.removable", findings)
        self.assertNotIn("doctor.deactivated.customized", findings)

    def test_doctor_reports_customized_deactivated_skill_as_info_not_warn(self) -> None:
        # #179: an accepted customization (installed != source) on a
        # deactivated skill is a deliberate, acknowledged state -- INFO, not
        # WARN, mirroring the doctor.drift.local precedent for accepted
        # local customizations elsewhere in this module.
        _install(self)
        place_deactivated_skill(self.destination)
        rel = ".agents/skills/raven-dotfiles/SKILL.md"
        manifest_path = self.destination / ".raven" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        sha = manifest["files"][rel]["installedSha256"]
        self._rewrite_twin_records(installedSha256=sha, sourceSha256="b" * 64)

        findings = {f.id: f for f in drift_findings(self.destination)}
        self.assertIn("doctor.deactivated.customized", findings)
        self.assertEqual(findings["doctor.deactivated.customized"].severity, Severity.INFO)
        self.assertIn(rel, findings["doctor.deactivated.customized"].detail)
        self.assertNotIn("doctor.deactivated.preserved", findings)
        self.assertNotIn("doctor.deactivated.removable", findings)
        self.assertNotIn("doctor.deactivated.stale", findings)
        self.assertTrue((self.destination / rel).exists())

    def test_customized_deactivated_skill_does_not_block_matching_ok(self) -> None:
        # An INFO-only customized finding must not itself count as an ERROR,
        # matching the existing doctor.drift.local OK-suppression contract:
        # OK is suppressed by anything in `deactivated.preserved` (the
        # customized path is still part of that aggregate), but no ERROR
        # severity should ever result from an accepted customization alone.
        _install(self)
        place_deactivated_skill(self.destination)
        rel = ".agents/skills/raven-dotfiles/SKILL.md"
        manifest_path = self.destination / ".raven" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        sha = manifest["files"][rel]["installedSha256"]
        manifest["files"][rel] = {
            "kind": "file",
            "installedSha256": sha,
            "sourceSha256": "b" * 64,
        }
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        findings = drift_findings(self.destination)
        self.assertFalse(any(f.severity == Severity.ERROR for f in findings))


# ---------------------------------------------------------------------------
# #39 -- doctor must report individually deleted managed files
# ---------------------------------------------------------------------------
class DoctorMissingFilesTests(RavenTestCase):
    def test_complete_install_reports_no_missing(self):
        _install(self)
        findings = {f.id: f for f in drift_findings(self.destination)}
        self.assertNotIn("doctor.drift.missing", findings)
        self.assertEqual(findings["doctor.drift.modified"].severity, Severity.OK)

    def test_deleted_file_from_multifile_component_is_reported(self):
        _install(self)
        deleted = self.destination / ".claude" / "docs" / "raven-authority-map.md"
        self.assertTrue(deleted.exists())
        deleted.unlink()
        findings = {f.id: f for f in drift_findings(self.destination)}
        self.assertIn("doctor.drift.missing", findings)
        self.assertEqual(findings["doctor.drift.missing"].severity, Severity.WARN)
        self.assertIn(
            ".claude/docs/raven-authority-map.md", findings["doctor.drift.missing"].detail
        )
        # The no-drift OK finding must not claim health while a file is missing.
        self.assertNotIn("doctor.drift.modified", findings)

    def test_deleted_skills_compat_file_is_reported(self):
        # #274: `.claude/skills` installs as per-file copies, so a deleted
        # copy is ordinary missing drift -- the same as any other file.
        _install(self)
        skills = self.destination / ".claude" / "skills"
        self.assertFalse(skills.is_symlink())
        deleted = skills / "raven-commit" / "SKILL.md"
        self.assertTrue(deleted.is_file())
        deleted.unlink()
        findings = {f.id: f for f in drift_findings(self.destination)}
        self.assertIn("doctor.drift.missing", findings)
        self.assertIn(
            ".claude/skills/raven-commit/SKILL.md", findings["doctor.drift.missing"].detail
        )
        self.assertNotIn("doctor.drift.modified", findings)


# ---------------------------------------------------------------------------
# #40 -- doctor must validate the manifest before reporting it healthy
# ---------------------------------------------------------------------------
class DoctorManifestTests(RavenTestCase):
    def _config(self):
        (self.destination / ".raven").mkdir(parents=True, exist_ok=True)
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "python"\n', encoding="utf-8"
        )

    def _write_manifest(self, text):
        (self.destination / ".raven").mkdir(parents=True, exist_ok=True)
        (self.destination / ".raven" / "manifest.json").write_text(text, encoding="utf-8")

    def _manifest_finding(self):
        self._config()
        ids = {f.id: f for f in integrity_findings(self.destination)}
        return ids["doctor.install.manifest"]

    def test_valid_manifest_is_ok(self):
        self._write_manifest(json.dumps({"schema": 1, "files": {}}))
        self.assertEqual(self._manifest_finding().severity, Severity.OK)

    def test_missing_manifest_is_warn(self):
        self._config()
        ids = {f.id: f for f in integrity_findings(self.destination)}
        self.assertEqual(ids["doctor.install.manifest"].severity, Severity.WARN)

    def test_malformed_json_is_error(self):
        self._write_manifest("{bad")
        self.assertEqual(self._manifest_finding().severity, Severity.ERROR)

    def test_non_utf8_manifest_is_error_without_traceback(self):
        (self.destination / ".raven").mkdir(parents=True, exist_ok=True)
        (self.destination / ".raven" / "manifest.json").write_bytes(
            b'{"schema": 1, "files": {}}\xff'
        )
        self.assertEqual(self._manifest_finding().severity, Severity.ERROR)

    def test_non_object_root_is_error(self):
        self._write_manifest("[]")
        self.assertEqual(self._manifest_finding().severity, Severity.ERROR)

    def test_invalid_files_is_error(self):
        self._write_manifest(json.dumps({"schema": 1, "files": []}))
        self.assertEqual(self._manifest_finding().severity, Severity.ERROR)

    def test_unsupported_schema_is_warn(self):
        self._write_manifest(json.dumps({"schema": 99, "files": {}}))
        finding = self._manifest_finding()
        self.assertEqual(finding.severity, Severity.WARN)
        self.assertIsNotNone(finding.fix)

    def test_corrupt_manifest_suppresses_no_drift_ok_without_stderr(self):
        _install(self)
        self._write_manifest("{bad")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            drift = {f.id: f for f in drift_findings(self.destination)}
            integ = {f.id: f for f in integrity_findings(self.destination)}
        # An unusable manifest must block the "no drift detected" OK finding...
        self.assertNotIn("doctor.drift.modified", drift)
        # ...and the manifest finding must be a structured ERROR.
        self.assertEqual(integ["doctor.install.manifest"].severity, Severity.ERROR)
        # JSON/structured callers must not depend on stderr for the diagnosis.
        self.assertEqual(err.getvalue(), "")

    def test_corrupt_manifest_makes_doctor_exit_nonzero(self):
        _install(self)
        self._write_manifest("{bad")
        findings = build_doctor_findings(self.destination, _fake_toolcheck_runner([]))
        self.assertEqual(exit_code(findings), 1)
        # The manifest diagnostic is emitted exactly once across the invocation.
        manifest_findings = [f for f in findings if f.id == "doctor.install.manifest"]
        self.assertEqual(len(manifest_findings), 1)


def _fake_toolcheck_runner(results):
    payload = json.dumps({"os": "darwin", "results": results})

    def runner(command, cwd):
        if any("raven-tool-check.py" in part for part in command):
            return RunResult(
                ok=True, code=0, stdout=payload, stderr="", found=True, timed_out=False
            )
        return RunResult(ok=True, code=0, stdout="1.0\n", stderr="", found=True, timed_out=False)

    return runner


class DoctorToolchainTests(RavenTestCase):
    def _config(self):
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "python"\n', encoding="utf-8"
        )

    def test_available_tool_is_ok(self):
        from raven_lib.doctor import toolchain_findings
        from raven_lib.findings import Severity

        self._config()
        results = [
            {
                "id": "rg",
                "name": "ripgrep",
                "available": True,
                "purpose": "search",
                "optionalWhen": None,
            }
        ]
        findings = toolchain_findings(self.destination, _fake_toolcheck_runner(results))
        match = next(f for f in findings if f.id == "doctor.tool.rg")
        self.assertEqual(match.severity, Severity.OK)

    def test_missing_tool_is_warn_never_error(self):
        from raven_lib.doctor import toolchain_findings
        from raven_lib.findings import Severity

        self._config()
        results = [
            {"id": "fd", "name": "fd", "available": False, "purpose": "find", "optionalWhen": None}
        ]
        findings = toolchain_findings(self.destination, _fake_toolcheck_runner(results))
        match = next(f for f in findings if f.id == "doctor.tool.fd")
        self.assertEqual(match.severity, Severity.WARN)
        self.assertFalse(any(f.severity == Severity.ERROR for f in findings))

    def test_missing_optional_tool_is_still_flagged_but_annotated_optional(self):
        from raven_lib.doctor import toolchain_findings
        from raven_lib.findings import Severity

        self._config()
        results = [
            {
                "id": "jq",
                "name": "jq",
                "available": False,
                "purpose": "json",
                "optionalWhen": "no JSON is parsed",
            },
            {"id": "fd", "name": "fd", "available": False, "purpose": "f", "optionalWhen": None},
        ]
        findings = {
            f.id: f for f in toolchain_findings(self.destination, _fake_toolcheck_runner(results))
        }
        self.assertEqual(findings["doctor.tool.jq"].title, "jq missing [optional]")
        self.assertEqual(findings["doctor.tool.jq"].severity, Severity.WARN)
        self.assertEqual(findings["doctor.tool.fd"].title, "fd missing")

    def test_code_index_tool_reports_one_of_four_states(self):
        import json as _json

        from raven_lib.doctor import toolchain_findings
        from raven_lib.findings import Severity

        self._config()
        cases = [
            # (installed, configured, title, severity)
            (True, True, "CodeGraph in use", Severity.OK),
            (True, False, "CodeGraph installed, not configured", Severity.INFO),
            (False, True, "CodeGraph missing (configured but not installed)", Severity.WARN),
            (False, False, "CodeGraph not used", Severity.INFO),
        ]
        for installed, configured, title, severity in cases:
            with self.subTest(installed=installed, configured=configured):
                servers = {"semgrep": {}, **({"codegraph": {}} if configured else {})}
                (self.destination / ".mcp.json").write_text(
                    _json.dumps({"mcpServers": servers}), encoding="utf-8"
                )
                results = [
                    {
                        "id": "codegraph",
                        "name": "CodeGraph",
                        "available": installed,
                        "purpose": "graph",
                        "optionalWhen": "grep is enough",
                    }
                ]
                findings = toolchain_findings(self.destination, _fake_toolcheck_runner(results))
                match = next(f for f in findings if f.id == "doctor.tool.codegraph")
                self.assertEqual((match.title, match.severity), (title, severity))

    def test_gofmt_present_is_ok_despite_unsupported_version_flag(self):
        # gofmt has no --version flag: it exits 2 with "flag provided but not
        # defined: -version" even when the binary is installed and working.
        from raven_lib.doctor import toolchain_findings
        from raven_lib.findings import Severity

        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "go"\n', encoding="utf-8"
        )
        payload = json.dumps({"os": "darwin", "results": []})

        def runner(command, cwd):
            if any("raven-tool-check.py" in part for part in command):
                return RunResult(
                    ok=True, code=0, stdout=payload, stderr="", found=True, timed_out=False
                )
            if command[0] == "gofmt":
                return RunResult(
                    ok=False,
                    code=2,
                    stdout="",
                    stderr="flag provided but not defined: -version",
                    found=True,
                    timed_out=False,
                )
            return RunResult(
                ok=True, code=0, stdout="1.0\n", stderr="", found=True, timed_out=False
            )

        findings = toolchain_findings(self.destination, runner)
        match = next(f for f in findings if f.id == "doctor.gate-tool.gofmt")
        self.assertEqual(match.severity, Severity.OK)

    def test_non_object_json_returns_degraded_warning(self):
        """Test that invalid top-level JSON (non-object) returns degraded path with warning."""
        from raven_lib.doctor import toolchain_findings

        self._config()

        # Test cases: (raw_json_string, description)
        test_cases = [
            ("[]", "list"),
            ('"a string"', "string"),
            ("123", "number"),
            ("true", "boolean"),
            ("null", "null"),
            ('{"results": "notalist"}', "object with non-list results"),
        ]

        for raw_json, description in test_cases:
            with self.subTest(json_type=description):

                def runner(command, cwd, _raw_json=raw_json):
                    if any("raven-tool-check.py" in part for part in command):
                        return RunResult(
                            ok=True,
                            code=0,
                            stdout=_raw_json,
                            stderr="",
                            found=True,
                            timed_out=False,
                        )
                    return RunResult(
                        ok=True,
                        code=0,
                        stdout="1.0\n",
                        stderr="",
                        found=True,
                        timed_out=False,
                    )

                # Should not raise AttributeError
                findings = toolchain_findings(self.destination, runner)

                # Should contain the degraded warning
                warning_findings = [f for f in findings if f.id == "doctor.tool.script"]
                self.assertEqual(len(warning_findings), 1, f"Failed for {description}")
                self.assertEqual(
                    warning_findings[0].severity,
                    Severity.WARN,
                    f"Failed for {description}",
                )
                self.assertEqual(
                    warning_findings[0].title,
                    "Tool-check script unavailable",
                    f"Failed for {description}",
                )


class MissingGateToolsTests(RavenTestCase):
    """#242 -- `missing_gate_tools` is the probe `raven install`/`raven upgrade`
    reuse to warn before the push gate they just wired up finds a missing
    tool the hard way.
    """

    def _config(self, template="python"):
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            f'schema = 1\ntemplate = "{template}"\n', encoding="utf-8"
        )
        return load_config(self.destination)

    def test_all_tools_present_reports_none_missing(self):
        from raven_lib.doctor import missing_gate_tools

        config = self._config()

        def runner(command, cwd):
            return RunResult(
                ok=True, code=0, stdout="1.0\n", stderr="", found=True, timed_out=False
            )

        self.assertEqual(missing_gate_tools(config, self.destination, runner), [])

    def test_a_tool_absent_from_path_is_reported_missing(self):
        # The exact shape #242 observed: pytest resolves on no PATH at all,
        # not merely a failing invocation.
        from raven_lib.doctor import missing_gate_tools

        config = self._config()

        def runner(command, cwd):
            if command[0] == "pytest":
                return RunResult(
                    ok=False, code=127, stdout="", stderr="", found=False, timed_out=False
                )
            return RunResult(
                ok=True, code=0, stdout="1.0\n", stderr="", found=True, timed_out=False
            )

        self.assertEqual(missing_gate_tools(config, self.destination, runner), ["pytest"])

    def test_a_tool_found_but_erroring_is_reported_missing(self):
        # #242's actual observed shape on a machine where a version manager's
        # shim resolves the name but exits non-zero because nothing is
        # actually installed for the active version (shutil.which alone would
        # have missed this).
        from raven_lib.doctor import missing_gate_tools

        config = self._config()

        def runner(command, cwd):
            if command[0] == "pytest":
                return RunResult(
                    ok=False,
                    code=127,
                    stdout="",
                    stderr="pyenv: pytest: command not found",
                    found=True,
                    timed_out=False,
                )
            return RunResult(
                ok=True, code=0, stdout="1.0\n", stderr="", found=True, timed_out=False
            )

        self.assertEqual(missing_gate_tools(config, self.destination, runner), ["pytest"])

    def test_gofmt_present_is_not_missing_despite_unsupported_version_flag(self):
        from raven_lib.doctor import missing_gate_tools

        config = self._config(template="go")

        def runner(command, cwd):
            if command[0] == "gofmt":
                return RunResult(
                    ok=False,
                    code=2,
                    stdout="",
                    stderr="flag provided but not defined: -version",
                    found=True,
                    timed_out=False,
                )
            return RunResult(
                ok=True, code=0, stdout="1.0\n", stderr="", found=True, timed_out=False
            )

        self.assertNotIn("gofmt", missing_gate_tools(config, self.destination, runner))

    def test_template_with_no_gate_spec_reports_no_missing_tools(self):
        from raven_lib.doctor import missing_gate_tools

        config = self._config(template="dotfiles")

        def runner(command, cwd):
            return RunResult(ok=False, code=127, stdout="", stderr="", found=False, timed_out=False)

        self.assertEqual(missing_gate_tools(config, self.destination, runner), [])


class DoctorProberPathTests(RavenTestCase):
    """`components.claude.scripts` and `components.codex.scripts` toggle
    independently, so the prober can live under either adapter directory.
    Doctor used to look only under `.claude/`, which turned a Codex-only
    install's entire toolchain section into one warning telling the reader to
    reinstall a script that was already there.
    """

    def _config(self):
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "python"\n', encoding="utf-8"
        )

    def _install_prober(self, adapter):
        scripts = self.destination / adapter / "scripts"
        scripts.mkdir(parents=True)
        (scripts / "raven-tool-check.py").write_text("", encoding="utf-8")

    def _recording_runner(self):
        seen = []
        payload = json.dumps({"os": "darwin", "results": []})

        def runner(command, cwd):
            seen.append(command)
            return RunResult(
                ok=True, code=0, stdout=payload, stderr="", found=True, timed_out=False
            )

        return runner, seen

    def _prober_argument(self, seen):
        for command in seen:
            for part in command:
                if "raven-tool-check.py" in part:
                    return part
        raise AssertionError(f"no tool-check invocation in {seen!r}")

    def test_codex_only_install_runs_the_codex_prober(self):
        from raven_lib.doctor import toolchain_findings

        self._config()
        self._install_prober(".codex")
        runner, seen = self._recording_runner()

        findings = toolchain_findings(self.destination, runner)

        self.assertIn(".codex", self._prober_argument(seen))
        self.assertEqual([f for f in findings if f.id == "doctor.tool.script"], [])

    def test_claude_wins_when_both_adapters_are_installed(self):
        from raven_lib.doctor import toolchain_findings

        self._config()
        self._install_prober(".claude")
        self._install_prober(".codex")
        runner, seen = self._recording_runner()

        toolchain_findings(self.destination, runner)

        self.assertIn(".claude", self._prober_argument(seen))

    def test_real_codex_only_install_leaves_doctor_a_prober_to_run(self):
        """End-to-end: the config toggle really does produce the layout above.

        The three tests around this one build the adapter tree by hand, so they
        prove the resolver without proving the layout is reachable. This one
        runs a real install with `[components.claude] scripts = false` and
        checks both halves -- that `.claude/scripts/` is absent while the
        prober is present under `.codex/`, and that doctor then runs it.
        """
        from raven_lib.doctor import toolchain_findings

        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "python"\n\n[components.claude]\nscripts = false\n',
            encoding="utf-8",
        )
        _install(self)

        self.assertFalse((self.destination / ".claude" / "scripts").exists())
        self.assertTrue(
            (self.destination / ".codex" / "scripts" / "raven-tool-check.py").exists(),
            "codex scripts stay installed when only the claude toggle is off",
        )

        runner, seen = self._recording_runner()
        findings = toolchain_findings(self.destination, runner)

        self.assertIn(".codex", self._prober_argument(seen))
        self.assertEqual([f for f in findings if f.id == "doctor.tool.script"], [])

    def test_warning_names_the_path_that_was_tried(self):
        from raven_lib.doctor import toolchain_findings

        self._config()
        self._install_prober(".codex")

        def runner(command, cwd):
            return RunResult(ok=False, code=1, stdout="", stderr="", found=True, timed_out=True)

        findings = toolchain_findings(self.destination, runner)

        warning = next(f for f in findings if f.id == "doctor.tool.script")
        # Naming `.claude/` here is what made the old warning unactionable on a
        # Codex install: the reader checks that path, finds nothing, and the
        # suggested `raven install` restores a file that is already present.
        self.assertIn(".codex/scripts/raven-tool-check.py", warning.detail)
        self.assertNotIn(".claude", warning.detail)


class DoctorHookManagerTests(RavenTestCase):
    def _git_init(self):
        subprocess.run(["git", "init", str(self.destination)], capture_output=True, check=True)

    def test_hook_manager_finding_for_husky(self):
        from raven_lib.doctor import hook_manager_findings

        self._git_init()
        (self.destination / ".husky" / "_").mkdir(parents=True)
        subprocess.run(
            ["git", "-C", str(self.destination), "config", "core.hooksPath", ".husky/_"],
            capture_output=True,
            check=True,
        )
        findings = hook_manager_findings(self.destination)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].id, "doctor.hooks.manager")
        self.assertEqual(findings[0].severity, Severity.INFO)
        self.assertIn("husky", findings[0].title)

    def test_hook_manager_finding_absent_for_normal_repo(self):
        from raven_lib.doctor import hook_manager_findings

        self._git_init()
        self.assertEqual(hook_manager_findings(self.destination), [])

    def test_hook_manager_finding_for_external_hooks_path(self):
        from raven_lib.doctor import hook_manager_findings

        self._git_init()
        global_hooks = self.destination.parent / "global-githooks-doctor"
        global_hooks.mkdir()
        self.addCleanup(shutil.rmtree, global_hooks, True)
        subprocess.run(
            ["git", "-C", str(self.destination), "config", "core.hooksPath", str(global_hooks)],
            capture_output=True,
            check=True,
        )
        findings = hook_manager_findings(self.destination)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].id, "doctor.hooks.manager")
        self.assertEqual(findings[0].severity, Severity.INFO)
        self.assertIn("external-hooks-path", findings[0].title)


class DoctorHookIntegrityTests(RavenTestCase):
    """#222 -- doctor stayed silent when Raven's own hooks were missing or dangling."""

    def _git_init(self):
        subprocess.run(["git", "init", str(self.destination)], capture_output=True, check=True)

    def _write_hook(self, name: str, content: str = "#!/bin/sh\n", executable: bool = True) -> Path:
        src_dir = self.destination / ".raven" / "git-hooks"
        src_dir.mkdir(parents=True, exist_ok=True)
        hook = src_dir / name
        hook.write_text(content, encoding="utf-8")
        hook.chmod(0o755 if executable else 0o644)
        return hook

    def test_empty_when_no_git_hooks_src_dir(self):
        self._git_init()
        self.assertEqual(hook_integrity_findings(self.destination), [])

    def _with_hook_manager(self):
        self._git_init()
        (self.destination / ".husky" / "_").mkdir(parents=True)
        subprocess.run(
            ["git", "-C", str(self.destination), "config", "core.hooksPath", ".husky/_"],
            capture_output=True,
            check=True,
        )
        return self._write_hook("pre-commit")

    def test_hook_manager_reports_vendored_hooks_as_inert(self):
        """Silence here read as "hooks are fine" when nothing Raven ships runs."""
        self._with_hook_manager()
        findings = hook_integrity_findings(self.destination)
        ids = {f.id for f in findings}
        self.assertIn("doctor.hooks.vendored_inert", ids)
        inert = next(f for f in findings if f.id == "doctor.hooks.vendored_inert")
        self.assertEqual(inert.severity, Severity.INFO)
        self.assertIn("pre-commit", inert.detail)

    def test_a_leftover_symlink_under_a_hook_manager_warns(self):
        """The state observed downstream: .git/hooks/commit-msg -> .raven/git-hooks/,
        inert because core.hooksPath points elsewhere, and the first thing anyone
        inspecting "the commit-msg hook" reads.
        """
        hook_src = self._with_hook_manager()
        hooks_dir = self.destination / ".git" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "pre-commit").symlink_to(hook_src)
        findings = hook_integrity_findings(self.destination)
        stale = next(f for f in findings if f.id == "doctor.hooks.inert_symlink")
        self.assertEqual(stale.severity, Severity.WARN)
        self.assertIn("pre-commit", stale.detail)

    def test_no_stale_warning_without_a_leftover_symlink(self):
        self._with_hook_manager()
        ids = {f.id for f in hook_integrity_findings(self.destination)}
        self.assertNotIn("doctor.hooks.inert_symlink", ids)

    def test_a_leftover_shim_under_a_hook_manager_warns(self):
        """Raven installs shim scripts, not symlinks; a leftover shim is just as inert."""
        from raven_lib.git_hooks import hook_shim_text

        self._with_hook_manager()
        hooks_dir = self.destination / ".git" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "pre-commit").write_text(hook_shim_text("pre-commit"), encoding="utf-8")
        findings = hook_integrity_findings(self.destination)
        stale = next(f for f in findings if f.id == "doctor.hooks.inert_symlink")
        self.assertEqual(stale.severity, Severity.WARN)
        self.assertIn("pre-commit", stale.detail)

    def test_a_foreign_hook_file_under_a_hook_manager_is_not_flagged(self):
        self._with_hook_manager()
        hooks_dir = self.destination / ".git" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "pre-commit").write_text("#!/bin/sh\nexec make lint\n", encoding="utf-8")
        ids = {f.id for f in hook_integrity_findings(self.destination)}
        self.assertNotIn("doctor.hooks.inert_symlink", ids)

    def test_ok_when_hook_correctly_symlinked(self):
        self._git_init()
        hook_src = self._write_hook("pre-commit")
        hooks_dir = self.destination / ".git" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "pre-commit").symlink_to(os.path.relpath(hook_src, hooks_dir))

        findings = hook_integrity_findings(self.destination)

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].id, "doctor.hooks.pre-commit")
        self.assertEqual(findings[0].severity, Severity.OK)

    def test_warn_when_hook_missing_from_hooks_dir(self):
        self._git_init()
        self._write_hook("pre-commit")

        findings = hook_integrity_findings(self.destination)

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].severity, Severity.WARN)
        self.assertIn("not installed", findings[0].title)
        self.assertEqual(findings[0].fix, "raven install")

    def test_warn_when_hook_link_dangling(self):
        self._git_init()
        self._write_hook("pre-commit")
        hooks_dir = self.destination / ".git" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "pre-commit").symlink_to("../../.raven/git-hooks/does-not-exist")

        findings = hook_integrity_findings(self.destination)

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].severity, Severity.WARN)
        self.assertIn("dangling", findings[0].title)

    def test_ok_when_hook_is_the_current_shim(self):
        from raven_lib.git_hooks import hook_shim_text

        self._git_init()
        self._write_hook("pre-commit")
        hooks_dir = self.destination / ".git" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        shim = hooks_dir / "pre-commit"
        shim.write_text(hook_shim_text("pre-commit"), encoding="utf-8")
        shim.chmod(0o755)

        findings = hook_integrity_findings(self.destination)

        self.assertEqual([f.severity for f in findings], [Severity.OK])

    def test_warn_when_shim_is_out_of_date(self):
        self._git_init()
        self._write_hook("pre-commit")
        hooks_dir = self.destination / ".git" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "pre-commit").write_text("#!/bin/sh\n# raven-git-hook-shim: old\n")

        findings = hook_integrity_findings(self.destination)

        self.assertEqual(findings[0].severity, Severity.WARN)
        self.assertIn("out of date", findings[0].title)
        self.assertEqual(findings[0].fix, "raven install")

    def test_dangling_link_into_a_removed_worktree_names_the_shim_fix(self):
        self._git_init()
        self._write_hook("pre-commit")
        hooks_dir = self.destination / ".git" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "pre-commit").symlink_to("../../../removed-wt/.raven/git-hooks/pre-commit")

        findings = hook_integrity_findings(self.destination)

        self.assertEqual(findings[0].severity, Severity.WARN)
        self.assertIn("dangling", findings[0].title)
        self.assertIn("shim", findings[0].detail)
        self.assertEqual(findings[0].fix, "raven install")

    def test_warn_when_hook_points_into_another_worktree(self):
        self._git_init()
        self._write_hook("pre-commit")
        other = self.destination.parent / (self.destination.name + "-other")
        (other / ".raven" / "git-hooks").mkdir(parents=True)
        self.addCleanup(shutil.rmtree, other, True)
        other_hook = other / ".raven" / "git-hooks" / "pre-commit"
        other_hook.write_text("#!/bin/sh\n", encoding="utf-8")
        other_hook.chmod(0o755)
        hooks_dir = self.destination / ".git" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "pre-commit").symlink_to(other_hook)

        findings = hook_integrity_findings(self.destination)

        self.assertEqual(findings[0].severity, Severity.WARN)
        self.assertIn("another worktree", findings[0].title)
        self.assertEqual(findings[0].fix, "raven install")

    def test_warn_when_hook_resolves_elsewhere(self):
        self._git_init()
        self._write_hook("pre-commit")
        hooks_dir = self.destination / ".git" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        other = self.destination / "elsewhere.sh"
        other.write_text("#!/bin/sh\n", encoding="utf-8")
        other.chmod(0o755)
        (hooks_dir / "pre-commit").symlink_to(other)

        findings = hook_integrity_findings(self.destination)

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].severity, Severity.WARN)
        self.assertIn("resolves outside", findings[0].title)

    def test_warn_when_hook_replaced_by_regular_file(self):
        self._git_init()
        self._write_hook("pre-commit")
        hooks_dir = self.destination / ".git" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "pre-commit").write_text("# not raven's\n", encoding="utf-8")

        findings = hook_integrity_findings(self.destination)

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].severity, Severity.WARN)
        self.assertIn("is not Raven's hook", findings[0].title)

    def _hooks_path_at_raven(self) -> None:
        """Git runs `.raven/git-hooks/` directly, with no shim in between (#546)."""
        self._git_init()
        subprocess.run(
            ["git", "-C", str(self.destination), "config", "core.hooksPath", ".raven/git-hooks"],
            capture_output=True,
            check=True,
        )

    def test_hooks_git_runs_in_place_are_installed(self):
        self._hooks_path_at_raven()
        self._write_hook("pre-commit", "#!/bin/sh\njust check-fast\n")

        findings = hook_integrity_findings(self.destination)

        self.assertEqual([f.severity for f in findings], [Severity.OK])
        self.assertIsNone(findings[0].fix)

    def test_warn_when_a_hook_run_in_place_is_not_executable(self):
        self._hooks_path_at_raven()
        self._write_hook("pre-commit", executable=False)

        findings = hook_integrity_findings(self.destination)

        self.assertEqual([f.severity for f in findings], [Severity.WARN])
        self.assertIn("not executable", findings[0].title)
        self.assertEqual(findings[0].fix, "raven install")

    def test_install_keeps_hooks_git_runs_in_place(self):
        self._hooks_path_at_raven()
        text = "#!/bin/sh\njust check-fast\n"
        hook = self._write_hook("pre-commit", text, executable=False)

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            installed = raven.install_git_hooks(self.destination)

        self.assertEqual(installed, ["pre-commit"])
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(hook.read_text(encoding="utf-8"), text)
        self.assertTrue(os.access(hook, os.X_OK))

    def test_warn_when_hook_target_not_executable(self):
        self._git_init()
        hook_src = self._write_hook("pre-commit", executable=False)
        hooks_dir = self.destination / ".git" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "pre-commit").symlink_to(os.path.relpath(hook_src, hooks_dir))

        findings = hook_integrity_findings(self.destination)

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].severity, Severity.WARN)
        self.assertIn("not executable", findings[0].title)

    def test_included_in_build_doctor_findings(self):
        self._git_init()
        self._write_hook("pre-commit")
        config_dir = self.destination / ".raven"
        config_dir.mkdir(parents=True, exist_ok=True)

        findings = build_doctor_findings(self.destination)

        self.assertTrue(any(f.id == "doctor.hooks.pre-commit" for f in findings))


class DoctorLegacyVerifiedStampTests(RavenTestCase):
    """#442 -- a customized justfile kept the pre-#382 `check true` stamp line."""

    _ID = "doctor.hooks.legacy_verified_stamp"

    def _finding_ids(self):
        findings = build_doctor_findings(self.destination, _fake_toolcheck_runner([]))
        return {f.id: f for f in findings}

    def test_shipped_justfile_is_not_flagged(self):
        _install(self)
        self.assertNotIn(self._ID, self._finding_ids())

    def test_legacy_check_line_is_flagged(self):
        _install(self)
        justfile = self.destination / "justfile"
        text = justfile.read_text(encoding="utf-8")
        current = 'sh "$h" --finish check "$PPID"'
        self.assertIn(current, text)
        justfile.write_text(
            text.replace(current, "sh .raven/git-hooks/lib/with-verified-cache.sh check true"),
            encoding="utf-8",
        )

        finding = self._finding_ids()[self._ID]

        self.assertEqual(finding.severity, Severity.WARN)
        self.assertIn("_verify-begin", finding.fix or "")


class DoctorCheckStagedTests(RavenTestCase):
    """The pre-commit hook skips a missing `check-staged` silently, so doctor names it."""

    _ID = "doctor.hooks.check_staged"

    def _findings(self):
        findings = build_doctor_findings(self.destination, _fake_toolcheck_runner([]))
        return {f.id: f for f in findings}

    def _drop_recipe(self):
        justfile = self.destination / "justfile"
        text = justfile.read_text(encoding="utf-8")
        self.assertIn("\ncheck-staged:", text)
        justfile.write_text(text.replace("\ncheck-staged:", "\nrenamed:"), encoding="utf-8")

    def test_shipped_justfile_is_not_flagged(self):
        _install(self)
        self.assertNotIn(self._ID, self._findings())

    def test_missing_recipe_is_flagged_with_where_to_copy_it_from(self):
        _install(self)
        self._drop_recipe()

        finding = self._findings()[self._ID]

        self.assertEqual(finding.severity, Severity.WARN)
        self.assertIn("python/justfile", finding.fix or "")

    def test_no_justfile_is_not_flagged(self):
        _install(self)
        (self.destination / "justfile").unlink()
        self.assertNotIn(self._ID, self._findings())

    def test_no_raven_pre_commit_hook_is_not_flagged(self):
        _install(self)
        self._drop_recipe()
        (self.destination / ".raven" / "git-hooks" / "pre-commit").unlink()
        self.assertNotIn(self._ID, self._findings())


# ---------------------------------------------------------------------------
# #177 -- doctor reported "0 errors" against a .codex tree whose hooks and
# scripts were placeholder text, because nothing checked symlink-ness. Two
# checks: the Raven checkout doctor is running from, and the destination.
# ---------------------------------------------------------------------------
class DoctorFlattenedSymlinkTests(RavenTestCase):
    def _ids(self, findings):
        return {f.id: f for f in findings}

    def test_healthy_checkout_and_install_report_no_symlink_errors(self):
        _install(self)
        ids = self._ids(build_doctor_findings(self.destination, _fake_toolcheck_runner([])))
        self.assertNotIn("doctor.checkout.symlinks", ids)
        self.assertNotIn("doctor.install.flattened", ids)
        self.assertEqual(exit_code(list(ids.values())), 0)

    def test_flattened_symlink_in_the_checkout_is_an_error(self):
        _install(self)
        before = self._ids(integrity_findings(self.destination))
        self.assertNotIn("doctor.checkout.symlinks", before)

        # A stand-in Raven checkout whose common/.claude/skills is a regular
        # file holding its target text -- exactly what git writes when the
        # checkout cannot create symlinks. CLAUDE.md is deliberately not used
        # here (#253): it is a plain @AGENTS.md import file, not a symlink,
        # so it can no longer be "flattened" this way.
        fake_root = self.destination.parent / "fake-raven-checkout"
        (fake_root / "common").mkdir(parents=True)
        (fake_root / "common" / ".claude").mkdir()
        (fake_root / "common" / ".claude" / "skills").write_text(
            "../.agents/skills\n", encoding="utf-8"
        )
        self.addCleanup(shutil.rmtree, fake_root, True)

        with mock.patch("raven_lib.doctor.REPO_ROOT", fake_root):
            findings = integrity_findings(self.destination)

        ids = self._ids(findings)
        self.assertIn("doctor.checkout.symlinks", ids)
        finding = ids["doctor.checkout.symlinks"]
        self.assertEqual(finding.severity, Severity.ERROR)
        self.assertIn(".claude/skills", finding.detail)
        assert finding.fix is not None
        self.assertIn("core.symlinks", finding.fix)

    def test_flattened_installed_symlink_is_an_error(self):
        # A fresh install now plants no symlink in a destination at all
        # (CLAUDE.md since #253, `.claude/skills` since #274), so this
        # exercises `_flattened_install_findings`' generic handling of any
        # KIND_SYMLINK manifest entry directly, with a fabricated record
        # rather than a real installed path. The legacy `.claude/skills`
        # case has its own test below.
        _install(self)
        before = self._ids(build_doctor_findings(self.destination, _fake_toolcheck_runner([])))
        self.assertNotIn("doctor.install.flattened", before)
        self.assertEqual(exit_code(list(before.values())), 0)

        relative = "fake-flattened-symlink.txt"
        manifest_path = self.destination / ".raven" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["files"][relative] = {
            "kind": "symlink",
            "target": "somewhere-else.txt",
            "sourceSha256": "0" * 64,
            "installedSha256": "0" * 64,
        }
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        # The manifest says symlink, but the file on disk is a regular file
        # holding the target text -- exactly what a symlink-unaware copy does.
        (self.destination / relative).write_text("somewhere-else.txt\n", encoding="utf-8")

        findings = build_doctor_findings(self.destination, _fake_toolcheck_runner([]))
        ids = self._ids(findings)
        self.assertIn("doctor.install.flattened", ids)
        self.assertEqual(ids["doctor.install.flattened"].severity, Severity.ERROR)
        self.assertIn(relative, ids["doctor.install.flattened"].detail)
        self.assertEqual(exit_code(findings), 1)

    def test_flattened_legacy_skills_symlink_is_an_error(self):
        # A pre-#274 install recorded `.claude/skills` as a symlink. Clone
        # that repo on Windows without symlink support and git writes a
        # regular file holding the target text in its place -- the exact
        # shape #274 stops creating, and the one doctor still has to name for
        # a repo that has not upgraded yet.
        _install(self)
        skills = self.destination / ".claude" / "skills"
        self.assertFalse(skills.is_symlink())
        shutil.rmtree(skills)
        skills.write_text("../.agents/skills\n", encoding="utf-8")
        manifest_path = self.destination / ".raven" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["files"][".claude/skills"] = {
            "kind": "symlink",
            "target": "../.agents/skills",
            "sourceSha256": "0" * 64,
            "installedSha256": "0" * 64,
        }
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        ids = self._ids(build_doctor_findings(self.destination, _fake_toolcheck_runner([])))
        self.assertIn("doctor.install.flattened", ids)
        self.assertIn(".claude/skills", ids["doctor.install.flattened"].detail)

    def test_deleted_symlink_is_missing_drift_not_a_flattening_error(self):
        # An absent path is already reported as missing drift; reporting it as
        # corruption too would double-count and offer the wrong fix.
        _install(self)
        (self.destination / "CLAUDE.md").unlink()

        ids = self._ids(build_doctor_findings(self.destination, _fake_toolcheck_runner([])))
        self.assertNotIn("doctor.install.flattened", ids)
        self.assertIn("doctor.drift.missing", ids)


class DoctorPluginRegistryTests(RavenTestCase):
    """`detect_plugin` reads Claude Code's installed-plugin registry.

    Every case writes a real registry file into the temp directory and passes
    its path. Nothing here patches ``Path.home`` or the environment: the path
    is a parameter precisely so it does not have to be.
    """

    def _registry(self, text):
        path = self.destination / "installed_plugins.json"
        path.write_text(text, encoding="utf-8")
        return path

    def _registry_json(self, payload):
        return self._registry(json.dumps(payload))

    def _one_record(self, install_path="/plugins/superpowers/6.3.0", version="6.3.0", scope="user"):
        return {
            "scope": scope,
            "installPath": install_path,
            "version": version,
        }

    def test_registry_absent_is_undeterminable_not_missing(self):
        # The distinction the whole check rests on: a machine with no registry
        # tells Raven nothing, and answering "not installed" there would be a
        # confident wrong answer.
        status = detect_plugin(self.destination / "nope.json", "superpowers")
        self.assertEqual(status.state, UNDETERMINABLE)
        self.assertNotEqual(status.state, NOT_FOUND)

    def test_registry_that_is_a_directory_is_undeterminable(self):
        # Portable stand-in for an unreadable file: chmod is a no-op as root
        # and meaningless on Windows, a directory is neither.
        path = self.destination / "installed_plugins.json"
        path.mkdir()
        self.assertEqual(detect_plugin(path, "superpowers").state, UNDETERMINABLE)

    def test_registry_with_invalid_json_is_undeterminable(self):
        path = self._registry("{not json")
        self.assertEqual(detect_plugin(path, "superpowers").state, UNDETERMINABLE)

    def test_registry_with_non_dict_root_is_undeterminable(self):
        path = self._registry_json([1, 2, 3])
        self.assertEqual(detect_plugin(path, "superpowers").state, UNDETERMINABLE)

    def test_registry_with_non_dict_plugins_is_undeterminable(self):
        path = self._registry_json({"version": 1, "plugins": ["superpowers"]})
        self.assertEqual(detect_plugin(path, "superpowers").state, UNDETERMINABLE)

    def test_registry_without_the_plugin_is_not_found(self):
        path = self._registry_json(
            {"version": 1, "plugins": {"other@market": [self._one_record()]}}
        )
        self.assertEqual(detect_plugin(path, "superpowers").state, NOT_FOUND)

    def test_registry_with_one_record_is_found_with_version_and_path(self):
        path = self._registry_json(
            {"version": 1, "plugins": {"superpowers@claude-plugins-official": [self._one_record()]}}
        )
        status = detect_plugin(path, "superpowers")
        self.assertEqual(status.state, FOUND)
        self.assertEqual(status.versions, ("6.3.0",))
        self.assertEqual(status.install_paths, (Path("/plugins/superpowers/6.3.0"),))
        self.assertEqual(status.registry, path)

    def test_registry_with_three_records_reports_all_of_them(self):
        # A plugin installed at several scopes gets no tie-break: every
        # recorded installPath is a place worth looking.
        records = [
            self._one_record("/a", "6.1.0", "user"),
            self._one_record("/b", "6.2.0", "project"),
            self._one_record("/c", "6.3.0", "local"),
        ]
        path = self._registry_json({"version": 1, "plugins": {"superpowers@market": records}})
        status = detect_plugin(path, "superpowers")
        self.assertEqual(status.state, FOUND)
        self.assertEqual(status.versions, ("6.1.0", "6.2.0", "6.3.0"))
        self.assertEqual(status.install_paths, (Path("/a"), Path("/b"), Path("/c")))

    def test_registry_version_unknown_is_found_and_carried_verbatim(self):
        path = self._registry_json(
            {"version": 1, "plugins": {"superpowers@market": [self._one_record(version="unknown")]}}
        )
        status = detect_plugin(path, "superpowers")
        self.assertEqual(status.state, FOUND)
        self.assertEqual(status.versions, ("unknown",))

    def test_registry_key_without_a_marketplace_suffix_still_matches(self):
        path = self._registry_json({"version": 1, "plugins": {"superpowers": [self._one_record()]}})
        self.assertEqual(detect_plugin(path, "superpowers").state, FOUND)

    def test_registry_key_prefix_must_match_whole_segment(self):
        path = self._registry_json(
            {"version": 1, "plugins": {"superpowers-x@m": [self._one_record()]}}
        )
        self.assertEqual(detect_plugin(path, "superpowers").state, NOT_FOUND)


class ClaudeConfigDirTests(unittest.TestCase):
    """`claude_config_dir` is the one place `raven_lib` reads CLAUDE_CONFIG_DIR."""

    def test_env_override_is_used_when_set(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": "/tmp/claude-elsewhere"}):
            self.assertEqual(claude_config_dir(), Path("/tmp/claude-elsewhere"))

    def test_empty_env_value_falls_back_to_the_home_default(self):
        # An empty value in a shell profile means "unset", not "the filesystem
        # root". Asserted by shape, so no test has to patch ``Path.home``.
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": ""}):
            self.assertEqual(claude_config_dir().name, ".claude")

    def test_doctor_module_reads_no_environment_of_its_own(self):
        source = (Path(__file__).resolve().parents[1] / "scripts/raven_lib/doctor.py").read_text()
        self.assertNotIn("os.environ", source)
        self.assertNotIn("expanduser", source)
        self.assertNotIn("Path.home", source)


class DoctorSourcesTests(RavenTestCase):
    """The `Sources` section: one status finding per declared source.

    Fixtures are hand-built rather than installed: `sources_findings` reads a
    `.claude/` directory, a config object, and a registry path, so a real
    install would add cost without adding coverage.
    """

    def setUp(self):
        super().setUp()
        self.dest = self.destination / "dest"
        (self.dest / ".claude").mkdir(parents=True)

    def _config(self, required=False, name="superpowers"):
        return raven.build_config(
            {"sources": {name: {"kind": "claude-plugin", "required": required}}}, exists=True
        )

    def _registry_with(self, *, plugin="superpowers", install_path="/plugins/sp/6.3.0"):
        path = self.destination / "installed_plugins.json"
        path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "plugins": {
                        f"{plugin}@claude-plugins-official": [
                            {"scope": "user", "installPath": install_path, "version": "6.3.0"}
                        ]
                    },
                }
            ),
            encoding="utf-8",
        )
        return path

    def _missing_registry(self):
        return self.destination / "absent.json"

    def _empty_registry(self):
        path = self.destination / "empty.json"
        path.write_text(json.dumps({"version": 1, "plugins": {}}), encoding="utf-8")
        return path

    def test_sources_installed_source_is_ok(self):
        findings = sources_findings(self.dest, self._config(), registry=self._registry_with())
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].id, "doctor.sources.superpowers")
        self.assertEqual(findings[0].severity, Severity.OK)
        self.assertEqual(findings[0].category, "Sources")
        self.assertIn("6.3.0", findings[0].title)

    def test_sources_missing_source_is_warn_when_not_required(self):
        findings = sources_findings(self.dest, self._config(), registry=self._empty_registry())
        self.assertEqual([f.severity for f in findings], [Severity.WARN])
        self.assertEqual(exit_code(findings), 0)

    def test_sources_missing_required_source_is_error(self):
        findings = sources_findings(
            self.dest, self._config(required=True), registry=self._empty_registry()
        )
        self.assertEqual([f.severity for f in findings], [Severity.ERROR])
        self.assertEqual(exit_code(findings), 1)

    def test_sources_undeterminable_stays_warn_even_when_required(self):
        # "Raven cannot tell" is not "the dependency is missing". A machine
        # whose registry Raven could not read must not fail a build over it.
        findings = sources_findings(
            self.dest, self._config(required=True), registry=self._missing_registry()
        )
        self.assertEqual([f.severity for f in findings], [Severity.WARN])
        self.assertIn("undeterminable", findings[0].title)
        self.assertIn(str(self._missing_registry()), findings[0].detail)

    def test_sources_codex_only_destination_gets_no_section(self):
        codex_only = self.destination / "codex-only"
        (codex_only / ".codex").mkdir(parents=True)
        self.assertEqual(
            sources_findings(codex_only, self._config(), registry=self._registry_with()), []
        )

    def test_sources_undeclared_config_gets_no_section(self):
        empty = raven.build_config({}, exists=True)
        self.assertEqual(sources_findings(self.dest, empty, registry=self._registry_with()), [])

    def test_sources_two_declared_sources_get_one_status_finding_each(self):
        config = raven.build_config(
            {
                "sources": {
                    "superpowers": {"kind": "claude-plugin"},
                    "other": {"kind": "claude-plugin"},
                }
            },
            exists=True,
        )
        findings = sources_findings(self.dest, config, registry=self._registry_with())
        self.assertEqual(
            [f.id for f in findings],
            ["doctor.sources.superpowers", "doctor.sources.other"],
        )

    def test_sources_wording_never_claims_the_plugin_is_active(self):
        # An installed plugin can still be blocklisted or disabled per project,
        # neither of which Raven reads. "session" is the specific word to keep
        # out of these strings.
        registries = [self._registry_with(), self._empty_registry(), self._missing_registry()]
        for registry in registries:
            with self.subTest(registry=registry.name):
                for finding in sources_findings(self.dest, self._config(), registry=registry):
                    text = f"{finding.title} {finding.detail} {finding.fix or ''}".lower()
                    self.assertNotIn("active", text)
                    self.assertNotIn("session", text)
                    self.assertNotIn("available", text)

    def test_sources_section_appears_in_a_real_doctor_run(self):
        _install(self)
        config_path = self.destination / CONFIG_PATH
        config_path.write_text(
            config_path.read_text(encoding="utf-8")
            + '\n[sources.superpowers]\nkind = "claude-plugin"\n',
            encoding="utf-8",
        )
        findings = build_doctor_findings(self.destination, _fake_toolcheck_runner([]))
        sources = [f for f in findings if f.category == "Sources"]
        # Exactly one *status* finding. Collisions share the category and are
        # machine-dependent (they need the plugin actually installed here), so
        # this asserts the status half only.
        status_ids = [f.id for f in sources if not f.id.startswith("doctor.sources.collision.")]
        self.assertEqual(status_ids, ["doctor.sources.superpowers"])


class DoctorCollisionTests(RavenTestCase):
    """`LANE_CLAIMS` rows become INFO findings when both skills are installed.

    The fixture builds all three halves of a collision -- the Raven skill
    directory, the upstream skill directory under a temp installPath, and the
    config declaration -- so each can be removed independently.
    """

    def setUp(self):
        super().setUp()
        self.dest = self.destination / "dest"
        (self.dest / ".claude").mkdir(parents=True)
        self.install_path = self.destination / "plugins" / "superpowers" / "6.3.0"

    def _raven_skill(self, name="raven-write-tests"):
        (self.dest / ".agents" / "skills" / name).mkdir(parents=True, exist_ok=True)

    def _upstream_skill(self, name="test-driven-development"):
        (self.install_path / "skills" / name).mkdir(parents=True, exist_ok=True)

    def _registry(self, *, install_paths=None):
        paths = [self.install_path] if install_paths is None else install_paths
        path = self.destination / "installed_plugins.json"
        path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "plugins": {
                        "superpowers@claude-plugins-official": [
                            {"scope": "user", "installPath": str(p), "version": "6.3.0"}
                            for p in paths
                        ]
                    },
                }
            ),
            encoding="utf-8",
        )
        return path

    def _declared(self):
        return raven.build_config(
            {"sources": {"superpowers": {"kind": "claude-plugin"}}}, exists=True
        )

    def _collisions(self, config=None, registry=None):
        findings = sources_findings(
            self.dest,
            self._declared() if config is None else config,
            registry=self._registry() if registry is None else registry,
        )
        return [f for f in findings if f.id.startswith("doctor.sources.collision.")]

    def test_collision_reported_when_both_skills_are_installed(self):
        self._raven_skill()
        self._upstream_skill()
        collisions = self._collisions()
        self.assertEqual([f.id for f in collisions], ["doctor.sources.collision.testing"])
        finding = collisions[0]
        self.assertEqual(finding.severity, Severity.INFO)
        self.assertEqual(finding.category, "Sources")
        self.assertIn("raven-write-tests", finding.title)
        self.assertIn("test-driven-development", finding.title)
        self.assertIn("testing", finding.title)
        self.assertIn("raven", finding.detail)

    def test_collision_absent_without_the_raven_skill_directory(self):
        self._upstream_skill()
        self.assertEqual(self._collisions(), [])

    def test_collision_absent_without_the_upstream_skill_directory(self):
        self._raven_skill()
        self.assertEqual(self._collisions(), [])

    def test_collision_absent_when_the_source_is_undeclared(self):
        # The table is machine-global; the report is not. A repo that never
        # opted in gets nothing, however many plugins the machine has.
        self._raven_skill()
        self._upstream_skill()
        self.assertEqual(self._collisions(config=raven.build_config({}, exists=True)), [])

    def test_collision_absent_when_the_plugin_is_not_installed(self):
        self._raven_skill()
        self._upstream_skill()
        empty = self.destination / "empty.json"
        empty.write_text(json.dumps({"version": 1, "plugins": {}}), encoding="utf-8")
        self.assertEqual(self._collisions(registry=empty), [])

    def test_collision_absent_when_the_registry_is_undeterminable(self):
        self._raven_skill()
        self._upstream_skill()
        self.assertEqual(self._collisions(registry=self.destination / "absent.json"), [])

    def test_collision_found_under_any_recorded_install_path(self):
        # Several install records get no tie-break: every recorded path is a
        # place worth looking, and the upstream tree sits under only one here.
        self._raven_skill()
        self._upstream_skill()
        other = self.destination / "plugins" / "superpowers" / "6.2.0"
        other.mkdir(parents=True)
        registry = self._registry(install_paths=[other, self.install_path])
        self.assertEqual(
            [f.id for f in self._collisions(registry=registry)],
            ["doctor.sources.collision.testing"],
        )

    def test_collision_reports_every_matching_lane_in_table_order(self):
        for claim in LANE_CLAIMS:
            self._raven_skill(claim.raven_skill)
            self._upstream_skill(claim.upstream_skill)
        self.assertEqual(
            [f.id for f in self._collisions()],
            [f"doctor.sources.collision.{claim.lane}" for claim in LANE_CLAIMS],
        )

    def test_collision_never_fails_a_gate(self):
        for claim in LANE_CLAIMS:
            self._raven_skill(claim.raven_skill)
            self._upstream_skill(claim.upstream_skill)
        findings = sources_findings(self.dest, self._declared(), registry=self._registry())
        self.assertEqual(exit_code(findings), 0)

    def test_collision_suppressed_entirely_on_a_codex_only_destination(self):
        codex_only = self.destination / "codex-only"
        (codex_only / ".codex").mkdir(parents=True)
        (codex_only / ".agents" / "skills" / "raven-write-tests").mkdir(parents=True)
        self._upstream_skill()
        self.assertEqual(
            sources_findings(codex_only, self._declared(), registry=self._registry()), []
        )

    def test_collision_opens_no_file_inside_either_skill_directory(self):
        # Directory existence is the whole test: an empty directory on both
        # sides still collides, so nothing can be reading SKILL.md.
        self._raven_skill()
        self._upstream_skill()
        self.assertEqual(list((self.dest / ".agents/skills/raven-write-tests").iterdir()), [])
        self.assertEqual([f.id for f in self._collisions()], ["doctor.sources.collision.testing"])


class LaneClaimsTableTests(unittest.TestCase):
    def test_prefer_is_one_of_exactly_two_values(self):
        for claim in LANE_CLAIMS:
            self.assertIn(claim.prefer, ("raven", "upstream"), claim.lane)

    def test_lane_slugs_are_unique(self):
        lanes = [claim.lane for claim in LANE_CLAIMS]
        self.assertEqual(sorted(lanes), sorted(set(lanes)))


class ComponentScopingTests(RavenTestCase):
    """A component check must grade what this template ships, not the union of all of them.

    `COMPONENT_PATHS["tool_configs"]` lists every template's starter tool
    config, so a template shipping none can never satisfy the check and
    reports a correct install as incomplete with a fix that restores nothing
    (#226).
    """

    def _install(self, language):
        ns = argparse.Namespace(
            destination=str(self.destination),
            language=language,
            args=None,
            overrides=[],
            dry_run=False,
            include_readme=False,
            adopt=[],
            platform=None,
        )
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(raven.cmd_install(ns), 0)

    def _tool_configs_finding(self):
        return next(
            (
                f
                for f in integrity_findings(self.destination)
                if f.id == "doctor.install.component.tool_configs"
            ),
            None,
        )

    def test_template_shipping_no_tool_config_is_not_reported_absent(self):
        self._install("dotfiles")
        self.assertIsNone(self._tool_configs_finding())

    def test_template_shipping_a_tool_config_is_satisfied_by_it(self):
        self._install("python")
        self.assertTrue((self.destination / "pyproject.toml").exists())
        self.assertIsNone(self._tool_configs_finding())

    def test_a_deleted_tool_config_is_still_reported(self):
        # The scoping must not silence the case the check exists for: this
        # template did ship one, and it is gone.
        self._install("python")
        (self.destination / "pyproject.toml").unlink()
        finding = self._tool_configs_finding()
        self.assertIsNotNone(finding)
        assert finding is not None
        self.assertEqual(finding.severity, Severity.WARN)

    def test_the_detail_names_only_the_paths_this_template_ships(self):
        self._install("python")
        (self.destination / "pyproject.toml").unlink()
        finding = self._tool_configs_finding()
        assert finding is not None
        self.assertIn("pyproject.toml", finding.detail)
        self.assertNotIn(".rubocop.yml", finding.detail)

    def test_an_empty_manifest_keeps_the_unscoped_check(self):
        # A manifest with no file record is a broken install, not a template
        # that ships nothing; scoping there would silence every component.
        self._install("python")
        (self.destination / "pyproject.toml").unlink()
        manifest = self.destination / ".raven" / "manifest.json"
        data = json.loads(manifest.read_text(encoding="utf-8"))
        data["files"] = {}
        manifest.write_text(json.dumps(data), encoding="utf-8")
        self.assertIsNotNone(self._tool_configs_finding())


class DoctorPlatformCoherenceTests(RavenTestCase):
    """`doctor.config.platform` grades `[issue_tracker] platform` against the origin remote.

    Every downstream repo checked while dogfooding tracked its work in GitHub
    issues with `platform` unset or "none", which an install in that state
    cannot notice on its own.
    """

    def _config(self, platform=None):
        (self.destination / ".raven").mkdir(parents=True, exist_ok=True)
        text = 'schema = 1\ntemplate = "python"\n'
        if platform is not None:
            text += f'\n[issue_tracker]\nplatform = "{platform}"\n'
        (self.destination / CONFIG_PATH).write_text(text, encoding="utf-8")

    def _git_init(self) -> None:
        subprocess.run(["git", "init", str(self.destination)], capture_output=True, check=True)

    def _origin(self, url: str) -> None:
        self._git_init()
        subprocess.run(
            ["git", "-C", str(self.destination), "remote", "add", "origin", url],
            capture_output=True,
            check=True,
        )

    def _finding(self):
        return {f.id: f for f in integrity_findings(self.destination)}.get("doctor.config.platform")

    def test_github_remote_with_unset_platform_warns(self):
        self._config()
        self._origin("git@github.com:acme/widgets.git")
        finding = self._finding()
        assert finding is not None
        self.assertEqual(finding.severity, Severity.WARN)
        self.assertIn("github.com", finding.detail)
        self.assertIn("no issue tracker", finding.detail)
        assert finding.fix is not None
        self.assertIn("raven upgrade --platform github", finding.fix)
        self.assertIn("[issue_tracker]", finding.fix)

    def test_github_remote_with_platform_none_warns(self):
        # An explicit "none" is the other half of the state found downstream,
        # and is just as wrong for a repo whose issues live on github.com.
        self._config("none")
        self._origin("https://github.com/acme/widgets.git")
        finding = self._finding()
        assert finding is not None
        self.assertEqual(finding.severity, Severity.WARN)
        self.assertIn("no issue tracker", finding.detail)

    def test_gitlab_remote_with_unset_platform_warns(self):
        self._config()
        self._origin("git@gitlab.example.com:acme/widgets.git")
        finding = self._finding()
        assert finding is not None
        self.assertEqual(finding.severity, Severity.WARN)
        self.assertIn("no issue tracker", finding.detail)
        assert finding.fix is not None
        self.assertIn("raven upgrade --platform gitlab", finding.fix)

    def test_platform_disagreeing_with_the_remote_warns(self):
        self._config("gitlab")
        self._origin("https://github.com/acme/widgets.git")
        finding = self._finding()
        assert finding is not None
        self.assertEqual(finding.severity, Severity.WARN)
        self.assertIn("'gitlab'", finding.detail)
        self.assertIn("github.com", finding.detail)
        assert finding.fix is not None
        self.assertIn("raven upgrade --platform github", finding.fix)

    def test_consistent_platform_reports_ok(self):
        # Reported even when healthy, so the check is visible rather than
        # only existing as a warning nobody has seen fire.
        self._config("github")
        self._origin("https://github.com/acme/widgets.git")
        finding = self._finding()
        assert finding is not None
        self.assertEqual(finding.severity, Severity.OK)
        self.assertIn("github.com", finding.detail)

    def test_repo_without_a_remote_reports_nothing(self):
        self._config()
        self._git_init()
        self.assertIsNone(self._finding())

    def test_non_repository_reports_nothing(self):
        self._config()
        self.assertIsNone(self._finding())

    def test_remote_on_an_unrelated_host_reports_nothing(self):
        # A self-hosted GitHub Enterprise or GitLab behind a company domain is
        # indistinguishable from any other git host: "cannot tell" must never
        # be reported as "misconfigured".
        self._config()
        self._origin("git@git.example.com:acme/widgets.git")
        self.assertIsNone(self._finding())


def _python_runner(versions, calls=None):
    """A runner whose interpreters report `versions[name]`; a missing name is not found.

    Each launched name is appended to `calls` when a list is given.
    """

    def runner(command, cwd):
        if calls is not None:
            calls.append(command[0])
        stdout = versions.get(command[0])
        if stdout is None:
            return RunResult(ok=False, code=127, stdout="", stderr="", found=False, timed_out=False)
        return RunResult(ok=True, code=0, stdout=stdout, stderr="", found=True, timed_out=False)

    return runner


class DoctorHookInterpreterTests(RavenTestCase):
    def _install_markers(self, *relatives):
        for relative in relatives:
            path = self.destination / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("", encoding="utf-8")

    def _findings(self, versions):
        from raven_lib.doctor import hook_interpreter_findings

        calls: list[str] = []
        runner = _python_runner(versions, calls)
        return hook_interpreter_findings(self.destination, runner), calls

    def test_python3_below_the_floor_is_a_warning_naming_the_version(self):
        self._install_markers(".claude/hooks/raven-run-hook.sh")

        findings, _ = self._findings({"python3": "3 9\n"})

        self.assertEqual([f.id for f in findings], ["doctor.python.python3"])
        self.assertEqual(findings[0].severity, Severity.WARN)
        self.assertIn("Python 3.9", findings[0].title)
        self.assertIn("3.11", findings[0].title)

    def test_an_interpreter_at_or_above_the_floor_reports_nothing(self):
        self._install_markers(".raven/git-hooks/pre-commit", ".codex/hooks.json")

        findings, calls = self._findings({"python3": "3 11\n", "python": "2 7\n"})

        self.assertEqual(findings, [])
        self.assertEqual(calls, ["python3"], "python3 is picked first and probed once")

    def test_one_old_interpreter_shared_by_two_launchers_is_one_finding(self):
        self._install_markers(".raven/git-hooks/pre-commit", ".codex/hooks.json")

        findings, _ = self._findings({"python3": "3 10\n"})

        self.assertEqual([f.id for f in findings], ["doctor.python.python3"])
        self.assertIn("the git hooks and the Codex hooks", findings[0].detail)

    @unittest.skipIf(os.name == "nt", "Codex on Windows launches `python` only")
    def test_codex_falls_back_to_python_and_reports_it_when_old(self):
        self._install_markers(".codex/hooks.json")

        findings, calls = self._findings({"python": "2 7\n"})

        self.assertEqual([f.id for f in findings], ["doctor.python.python"])
        self.assertIn("Codex", findings[0].detail)
        self.assertEqual(calls, ["python3", "python"])

    def test_an_unreadable_version_reports_nothing(self):
        self._install_markers(".raven/git-hooks/pre-commit", ".codex/hooks.json")

        findings, _ = self._findings({"python3": "Python 3.9.6\n"})

        self.assertEqual(findings, [])

    def test_no_interpreter_at_all_is_a_warning_per_fail_open_launcher(self):
        self._install_markers(
            ".raven/git-hooks/pre-commit", ".codex/hooks.json", ".claude/hooks/raven-run-hook.sh"
        )

        findings, _ = self._findings({})

        self.assertEqual(
            [f.id for f in findings],
            [
                "doctor.python.missing.git",
                "doctor.python.missing.agent",
                "doctor.python.missing.codex",
            ],
        )
        self.assertTrue(all(f.severity is Severity.WARN for f in findings))
        self.assertIn("cannot start", findings[0].title)

    @unittest.skipIf(os.name == "nt", "the probe order differs on Windows")
    def test_git_hooks_with_no_interpreter_are_a_warning(self):
        self._install_markers(".raven/git-hooks/pre-commit")

        findings, calls = self._findings({})

        self.assertEqual([f.id for f in findings], ["doctor.python.missing.git"])
        self.assertEqual(calls, ["python3", "python"])

    @unittest.skipIf(os.name == "nt", "the probe order differs on Windows")
    def test_git_hooks_with_only_python_are_fine(self):
        self._install_markers(".raven/git-hooks/pre-commit")

        findings, _ = self._findings({"python": "3 12\n"})

        self.assertEqual(findings, [])

    def test_doctor_includes_the_interpreter_warning(self):
        (self.destination / ".raven").mkdir()
        self._install_markers(".raven/git-hooks/pre-commit")

        findings = build_doctor_findings(self.destination, _python_runner({"python3": "3 9\n"}))

        self.assertIn("doctor.python.python3", [f.id for f in findings])


if __name__ == "__main__":
    unittest.main()
