import contextlib
import io
import json
import tempfile
import tomllib
import unittest
from pathlib import Path
from typing import ClassVar
from unittest import mock

from helpers import (
    REPO_ROOT,
    UNIFIED_ADAPTER_HOOKS,
    UNIFIED_ADAPTER_SCRIPTS,
    RavenTestCase,
    install_ns,
    raven,
    upgrade_ns,
)
from raven_lib.cli import (
    _adoption_decision,
    _build_run_plan,
    _normalize_adopt_requests,
    invalid_overrides,
)

# Which byte-identical files each adapter subdirectory unifies (issue #165).
UNIFIED_BY_SUBDIR = {
    "scripts": set(UNIFIED_ADAPTER_SCRIPTS),
    "hooks": set(UNIFIED_ADAPTER_HOOKS),
}


class ApplyTests(RavenTestCase):
    def test_classifies_missing_identical_and_unknown_existing_files(self):
        (self.destination / "AGENTS.md").write_text(
            (self.template / "AGENTS.md").read_text(), encoding="utf-8"
        )
        (self.destination / "CLAUDE.md").write_text("custom\n", encoding="utf-8")

        classification = raven.classify(
            self.template,
            self.destination,
            self.excludes,
        )

        self.assertIn(".claude/scripts/raven-tool-check.py", classification.will_copy)
        self.assertIn("AGENTS.md", classification.identical)
        self.assertIn("CLAUDE.md", classification.unknown_existing)
        self.assertEqual(classification.needs_merge, [])
        self.assertEqual(classification.excluded, ["README.md"])

    def test_read_only_source_installs_writable_and_upgrades(self):
        # #403: copy2 carried a read-only source's 0444 into the install, so the
        # next upgrade's overwrite raised PermissionError mid-apply.
        rel = ".claude/scripts/raven-tool-check.py"
        source = self.template / rel
        original = source.stat().st_mode
        self.addCleanup(source.chmod, original)
        source.chmod(0o555)

        raven.copy_paths(self.template, self.destination, [rel])
        target = self.destination / rel
        mode = target.stat().st_mode
        self.assertTrue(mode & 0o200, "installed copy must be user-writable")
        self.assertTrue(mode & 0o100, "exec bit must survive")

        raven.copy_paths(self.template, self.destination, [rel])
        self.assertEqual(target.read_bytes(), source.read_bytes())

    def test_upgrade_overwrites_a_legacy_read_only_install(self):
        rel = ".claude/scripts/raven-tool-check.py"
        raven.copy_paths(self.template, self.destination, [rel])
        target = self.destination / rel
        target.write_bytes(b"old\n")
        target.chmod(0o444)

        raven.copy_paths(self.template, self.destination, [rel])
        self.assertEqual(target.read_bytes(), (self.template / rel).read_bytes())

    def test_upgrade_rewrites_a_read_only_rendered_file(self):
        # #448: a rendered file left 0444 (e.g. by a prior install) made the
        # upgrade's write_bytes raise PermissionError.
        rel = ".mcp.json"
        entries = raven.entries_for_destination(
            self.template, self.excludes, raven.load_config(self.destination), self.destination
        )
        target = self.destination / rel
        target.write_bytes(b"old\n")
        target.chmod(0o444)

        raven.copy_paths(self.template, self.destination, [rel], entries=entries)

        self.assertEqual(target.read_bytes(), entries[rel].rendered_content)
        self.assertTrue(target.stat().st_mode & 0o200, "rendered copy must be owner-writable")

    def test_apply_installs_the_skills_compat_dir_as_real_files(self):
        # #274: the template's `.claude/skills` symlink never reaches a
        # destination -- it expands into per-file copies, so a checkout
        # without symlink support still finds the skills.
        paths = [
            ".agents/skills/raven-tool-bootstrap/SKILL.md",
            ".claude/skills/raven-tool-bootstrap/SKILL.md",
            "CLAUDE.md",
        ]

        raven.copy_paths(self.template, self.destination, paths)

        claude_skills = self.destination / ".claude" / "skills"
        claude_md = self.destination / "CLAUDE.md"

        self.assertTrue(
            (
                self.destination / ".agents" / "skills" / "raven-tool-bootstrap" / "SKILL.md"
            ).is_file()
        )
        self.assertFalse(claude_skills.is_symlink())
        self.assertTrue(claude_skills.is_dir())
        copied = claude_skills / "raven-tool-bootstrap" / "SKILL.md"
        self.assertFalse(copied.is_symlink())
        self.assertEqual(
            copied.read_text(encoding="utf-8"),
            (self.template / ".agents" / "skills" / "raven-tool-bootstrap" / "SKILL.md").read_text(
                encoding="utf-8"
            ),
        )
        # CLAUDE.md is a plain @AGENTS.md import file, not a symlink (#253).
        self.assertFalse(claude_md.is_symlink())
        self.assertEqual(claude_md.read_text(encoding="utf-8").strip(), "@AGENTS.md")

    def test_override_path_can_overwrite_one_changed_file(self):
        target = self.destination / ".claude" / "scripts" / "raven-tool-check.py"
        target.parent.mkdir(parents=True)
        target.write_text("custom\n", encoding="utf-8")

        raven.copy_paths(self.template, self.destination, [".claude/scripts/raven-tool-check.py"])

        self.assertEqual(
            target.read_text(encoding="utf-8"),
            (self.template / ".claude" / "scripts" / "raven-tool-check.py").read_text(
                encoding="utf-8"
            ),
        )

    def test_config_can_disable_components_and_exclude_paths(self):
        config_path = self.destination / ".raven" / "config.toml"
        config_path.parent.mkdir()
        config_path.write_text(
            """
schema = 1
template = "python"

[components]
hooks = false
mcp = false

[exclude]
paths = [".claude/agents/raven-security-reviewer.md"]
""".strip()
            + "\n",
            encoding="utf-8",
        )

        config = raven.load_config(self.destination)
        entries = [
            entry.relative
            for entry in raven.iter_template_entries(self.template, self.excludes, config)
        ]

        self.assertNotIn(".mcp.json", entries)
        self.assertFalse(any(path.startswith(".claude/hooks/") for path in entries))
        self.assertNotIn(".claude/agents/raven-security-reviewer.md", entries)
        self.assertIn(".claude/agents/raven-test-debugger.md", entries)

    def test_disabling_adapter_hooks_keeps_adapter_scripts(self):
        # Adapter helper scripts (raven-session.py, raven-skeleton.py,
        # raven-tool-check.py) are called by skills, not only by hooks, so
        # turning hook enforcement off must not silently remove them. They have
        # their own `scripts` switch; see config.toml.tmpl.
        config_path = self.destination / ".raven" / "config.toml"
        config_path.parent.mkdir()
        config_path.write_text(
            """
schema = 1
template = "python"

[components.claude]
hooks = false

[components.codex]
hooks = false
""".strip()
            + "\n",
            encoding="utf-8",
        )

        config = raven.load_config(self.destination)
        entries = [
            entry.relative
            for entry in raven.iter_template_entries(self.template, self.excludes, config)
        ]

        self.assertFalse(any(path.startswith(".claude/hooks/") for path in entries))
        self.assertFalse(any(path.startswith(".codex/hooks/") for path in entries))
        self.assertTrue(any(path.startswith(".claude/scripts/") for path in entries))
        self.assertTrue(any(path.startswith(".codex/scripts/") for path in entries))

    def test_config_can_disable_adapter_scripts_independently(self):
        config_path = self.destination / ".raven" / "config.toml"
        config_path.parent.mkdir()
        config_path.write_text(
            """
schema = 1
template = "python"

[components.claude]
scripts = false

[components.codex]
scripts = false
""".strip()
            + "\n",
            encoding="utf-8",
        )

        config = raven.load_config(self.destination)
        entries = [
            entry.relative
            for entry in raven.iter_template_entries(self.template, self.excludes, config)
        ]

        self.assertFalse(any(path.startswith(".claude/scripts/") for path in entries))
        self.assertFalse(any(path.startswith(".codex/scripts/") for path in entries))
        self.assertTrue(any(path.startswith(".claude/hooks/") for path in entries))
        self.assertTrue(any(path.startswith(".codex/hooks/") for path in entries))

    def _assert_codex_subdir_materializes_alone(self, subdir: str) -> None:
        """Install `.codex/<subdir>` with the Claude counterpart switched off.

        The regression the issue #165 design exists to prevent. The two adapters
        now share one copy of each byte-identical file, linked inside the
        template -- but `.claude/<subdir>` and `.codex/<subdir>` are
        independently toggleable components, so a Codex-only destination must
        receive real files, never symlinks into a `.claude/<subdir>/` that was
        never installed. See helpers.codex_symlink_target.
        """
        config_path = self.destination / ".raven" / "config.toml"
        config_path.parent.mkdir(exist_ok=True)
        config_path.write_text(
            f"""
schema = 1
template = "python"

[components.claude]
{subdir} = false
""".strip()
            + "\n",
            encoding="utf-8",
        )

        config = raven.load_config(self.destination)
        entries = [
            entry.relative
            for entry in raven.iter_template_entries(self.template, self.excludes, config)
        ]
        codex_paths = sorted(path for path in entries if path.startswith(f".codex/{subdir}/"))
        self.assertTrue(codex_paths, f"expected the Codex {subdir} to still install")
        self.assertFalse(any(path.startswith(f".claude/{subdir}/") for path in entries))

        raven.copy_paths(self.template, self.destination, codex_paths)

        self.assertFalse(
            (self.destination / ".claude" / subdir).exists(),
            f"the Claude {subdir} component was disabled; nothing may install it",
        )
        unified = UNIFIED_BY_SUBDIR[subdir]
        self.assertTrue(
            unified.issubset({Path(path).name for path in codex_paths}),
            "a unified file stopped installing under the Codex adapter",
        )
        for relative in codex_paths:
            name = Path(relative).name
            with self.subTest(path=relative):
                installed = self.destination / relative
                self.assertFalse(
                    installed.is_symlink(),
                    f"{relative} installed as a symlink; it would dangle here",
                )
                self.assertTrue(installed.is_file())
                if name not in unified:
                    # A non-unified file (e.g. the Claude-only read guard) has
                    # no canonical cross-adapter copy, so only the unified
                    # ones can be compared byte-for-byte with it.
                    continue
                canonical = raven.REPO_ROOT / "common" / ".claude" / subdir / name
                self.assertEqual(installed.read_bytes(), canonical.read_bytes())

    def test_codex_scripts_materialize_without_the_claude_adapter(self):
        self._assert_codex_subdir_materializes_alone("scripts")

    def test_codex_hooks_materialize_without_the_claude_adapter(self):
        self._assert_codex_subdir_materializes_alone("hooks")

    def test_config_can_disable_agent_specific_components(self):
        config_path = self.destination / ".raven" / "config.toml"
        config_path.parent.mkdir()
        config_path.write_text(
            """
schema = 1
template = "python"

[components.claude]
settings = false
hooks = false
scripts = false
subagents = false
rules = false

[components.codex]
config = false
hooks = false
scripts = false
subagents = false
rules = false
""".strip()
            + "\n",
            encoding="utf-8",
        )

        config = raven.load_config(self.destination)
        entries = [
            entry.relative
            for entry in raven.iter_template_entries(self.template, self.excludes, config)
        ]

        self.assertNotIn(".claude/settings.json", entries)
        self.assertFalse(any(path.startswith(".claude/hooks/") for path in entries))
        self.assertFalse(any(path.startswith(".claude/scripts/") for path in entries))
        self.assertFalse(any(path.startswith(".claude/agents/") for path in entries))
        self.assertFalse(any(path.startswith(".claude/rules/") for path in entries))
        self.assertNotIn(".codex/config.toml", entries)
        self.assertNotIn(".codex/hooks.json", entries)
        self.assertFalse(any(path.startswith(".codex/hooks/") for path in entries))
        self.assertFalse(any(path.startswith(".codex/scripts/") for path in entries))
        self.assertFalse(any(path.startswith(".codex/agents/") for path in entries))
        self.assertFalse(any(path.startswith(".codex/rules/") for path in entries))
        self.assertIn(".agents/skills/raven-tool-bootstrap/SKILL.md", entries)

    def test_excludes_generated_files_anywhere(self):
        template = self.destination / "template"
        template.mkdir()
        (template / "keep.txt").write_text("keep\n", encoding="utf-8")
        (template / ".DS_Store").write_text("ignore\n", encoding="utf-8")
        cache = template / "pkg" / "__pycache__"
        cache.mkdir(parents=True)
        (cache / "ignored.pyc").write_text("ignore\n", encoding="utf-8")
        ruff_cache = template / ".ruff_cache"
        ruff_cache.mkdir()
        (ruff_cache / "ignored").write_text("ignore\n", encoding="utf-8")

        entries = raven.iter_template_entries(template, set())

        self.assertEqual([entry.relative for entry in entries], ["keep.txt"])

    def test_conflict_fixture_preserves_existing_files_and_writes_guidance(self):
        (self.destination / "AGENTS.md").write_text("# Existing AGENTS\n", encoding="utf-8")
        (self.destination / "CLAUDE.md").write_text("# Existing CLAUDE\n", encoding="utf-8")
        existing_skill = self.destination / ".claude" / "skills" / "existing-skill"
        existing_skill.mkdir(parents=True)
        (existing_skill / "SKILL.md").write_text("existing skill\n", encoding="utf-8")
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            rc = raven._run(
                self.destination,
                raven.load_config(self.destination),
                "python",
                False,
                False,
                [],
                adopt_requested=[],
                prompt_adoption=False,
            )

        self.assertEqual(rc, 0, output.getvalue())
        self.assertEqual(
            (self.destination / "AGENTS.md").read_text(encoding="utf-8"), "# Existing AGENTS\n"
        )
        self.assertEqual(
            (self.destination / "CLAUDE.md").read_text(encoding="utf-8"), "# Existing CLAUDE\n"
        )
        self.assertEqual(
            (existing_skill / "SKILL.md").read_text(encoding="utf-8"), "existing skill\n"
        )
        self.assertTrue(
            (
                self.destination / ".claude" / "skills" / "raven-tool-bootstrap" / "SKILL.md"
            ).is_file()
        )
        self.assertTrue((self.destination / ".raven" / "merge" / "AGENTS.md.patch").is_file())
        self.assertTrue((self.destination / ".raven" / "merge" / "CLAUDE.md.raven").is_file())
        self.assertIn("Manual merge still required", output.getvalue())


def _classification(**overrides):
    fields = {
        "will_copy": [],
        "will_upgrade": [],
        "identical": [],
        "needs_merge": [],
        "unknown_existing": [],
        "excluded": [],
    }
    fields.update(overrides)
    return raven.Classification(**fields)


class BuildApplyPlanTests(unittest.TestCase):
    def test_claude_adoption_conflict_respects_overrides(self):
        claude = raven.ADOPTABLE_BY_PATH["CLAUDE.md"]
        classification = _classification(needs_merge=["CLAUDE.md", "AGENTS.md"])
        self.assertTrue(raven.adoption_conflict(classification, [], claude))
        # An explicit override for CLAUDE.md removes it from the conflict set.
        self.assertFalse(raven.adoption_conflict(classification, ["CLAUDE.md"], claude))

    def test_config_adoption_conflict_reads_the_needs_adoption_bucket(self):
        settings = raven.ADOPTABLE_BY_PATH[".claude/settings.json"]
        # A config adoptable in needs_merge is a local edit of Raven-owned
        # content, not an adoption question: only needs_adoption counts.
        self.assertFalse(
            raven.adoption_conflict(
                _classification(needs_merge=[".claude/settings.json"]), [], settings
            )
        )
        self.assertTrue(
            raven.adoption_conflict(
                _classification(needs_adoption=[".claude/settings.json"]), [], settings
            )
        )

    def test_build_apply_plan_is_pure_and_routes_overrides(self):
        classification = _classification(
            will_copy=["a.md"], will_upgrade=["b.md"], needs_merge=["c.md"]
        )
        plan = raven.build_apply_plan(
            classification,
            ["c.md"],
            existing_overrides={"c.md"},
        )
        self.assertEqual(plan.will_copy, ["a.md"])
        self.assertEqual(plan.overwritten, ["c.md"])
        self.assertEqual(plan.needs_merge, [])  # removed by override
        self.assertEqual(plan.adopt_paths, [])

    def test_build_apply_plan_adopts_claude_symlink_when_decided(self):
        classification = _classification(needs_merge=["CLAUDE.md"])
        plan = raven.build_apply_plan(
            classification, [], existing_overrides=set(), adopt_paths=["CLAUDE.md"]
        )
        self.assertEqual(plan.adopt_paths, ["CLAUDE.md"])
        self.assertNotIn("CLAUDE.md", plan.needs_merge)

    def test_build_apply_plan_keeps_config_adoptable_on_the_merge_path(self):
        # Kind-keyed removal: naming a config adoptable must never pull it out
        # of needs_merge, where it means a genuine local edit to hand-merge.
        classification = _classification(needs_merge=[".mcp.json"])
        plan = raven.build_apply_plan(
            classification, [], existing_overrides=set(), adopt_paths=[".mcp.json"]
        )
        self.assertIn(".mcp.json", plan.needs_merge)
        self.assertIn(".mcp.json", plan.guided_merge_paths)

    def test_build_apply_plan_drops_adopted_config_from_needs_adoption(self):
        classification = _classification(needs_adoption=[".codex/config.toml"])
        plan = raven.build_apply_plan(
            classification, [], existing_overrides=set(), adopt_paths=[".codex/config.toml"]
        )
        self.assertEqual(plan.effective_classification.needs_adoption, [])

    def test_local_only_files_get_no_guided_merge(self):
        classification = _classification(local_only=["notes.md"], needs_merge=["real.md"])
        plan = raven.build_apply_plan(classification, [], existing_overrides=set())
        # local_only is left untouched: it carries no merge artifact, while a
        # genuine needs_merge file still does.
        self.assertNotIn("notes.md", plan.guided_merge_paths)
        self.assertIn("real.md", plan.guided_merge_paths)
        self.assertEqual(plan.effective_classification.local_only, ["notes.md"])


def _entries(*relatives):
    return {rel: raven.TemplateEntry(rel, Path("/nonexistent") / rel) for rel in relatives}


class InvalidOverridesTests(unittest.TestCase):
    """`invalid_overrides` decides which override paths `_run` must reject."""

    def test_no_requested_overrides_are_all_valid(self):
        self.assertEqual(invalid_overrides(_entries("AGENTS.md"), []), [])

    def test_only_paths_absent_from_entries_are_invalid(self):
        entries = _entries("AGENTS.md", ".mcp.json")
        self.assertEqual(
            invalid_overrides(entries, [".mcp.json", "nope.md", "AGENTS.md", "docs/gone.md"]),
            ["nope.md", "docs/gone.md"],
        )

    def test_empty_entries_make_every_request_invalid(self):
        self.assertEqual(invalid_overrides({}, ["AGENTS.md"]), ["AGENTS.md"])


class SymlinkAdoptionDecisionTests(unittest.TestCase):
    """The per-file adoption decision, separated from the prompt."""

    def test_skips_when_adoption_is_not_needed(self):
        for requested in (False, True):
            for conflict in (False, True):
                self.assertEqual(
                    _adoption_decision(needed=False, conflict=conflict, requested=requested),
                    "skip",
                )

    def test_skips_when_needed_but_no_conflict(self):
        for requested in (False, True):
            self.assertEqual(
                _adoption_decision(needed=True, conflict=False, requested=requested),
                "skip",
            )

    def test_auto_adopts_when_pre_authorized(self):
        self.assertEqual(_adoption_decision(needed=True, conflict=True, requested=True), "auto")

    def test_prompts_when_needed_and_conflicting_but_not_pre_authorized(self):
        self.assertEqual(_adoption_decision(needed=True, conflict=True, requested=False), "prompt")


class BuildRunPlanTests(RavenTestCase):
    """`_build_run_plan` computes every precondition `_run` checks before writing."""

    def _plan(self, adopt_paths=None):
        return _build_run_plan(
            self.destination,
            _classification(will_copy=["AGENTS.md"]),
            [],
            set(),
            adopt_paths,
        )

    def test_clean_destination_has_no_blocking_preconditions(self):
        run_plan = self._plan()

        self.assertEqual(run_plan.collisions, [])
        self.assertEqual(run_plan.state_symlinks, [])
        self.assertEqual(run_plan.backup_conflicts, [])
        self.assertEqual(run_plan.plan.will_copy, ["AGENTS.md"])

    def test_reports_ancestor_collision_for_state_writes(self):
        (self.destination / ".raven").write_text("not a directory\n", encoding="utf-8")

        self.assertEqual(self._plan().collisions, [".raven"])

    def test_reports_symlinked_state_files(self):
        (self.destination / ".raven").mkdir()
        (self.destination / ".raven" / "config.toml").symlink_to("/outside/config.toml")

        run_plan = self._plan()

        self.assertEqual(run_plan.collisions, [])
        self.assertEqual(run_plan.state_symlinks, [".raven/config.toml"])

    def test_backup_conflict_only_when_adopting_over_an_existing_backup(self):
        (self.destination / "CLAUDE.md.bak").write_text("old\n", encoding="utf-8")

        self.assertEqual(self._plan().backup_conflicts, [])
        self.assertEqual(self._plan(adopt_paths=["CLAUDE.md"]).backup_conflicts, ["CLAUDE.md"])

    def test_no_backup_conflict_when_adopting_without_a_backup(self):
        self.assertEqual(self._plan(adopt_paths=["CLAUDE.md"]).backup_conflicts, [])

    def test_backup_conflicts_report_each_adopted_path(self):
        (self.destination / "CLAUDE.md.bak").write_text("old\n", encoding="utf-8")
        (self.destination / ".mcp.json.bak").write_text("old\n", encoding="utf-8")

        run_plan = self._plan(adopt_paths=["CLAUDE.md", ".mcp.json"])

        self.assertEqual(sorted(run_plan.backup_conflicts), [".mcp.json", "CLAUDE.md"])


class SettingsJsonClassificationTests(RavenTestCase):
    """#200: a pre-existing hand-written .claude/settings.json needs adoption
    consent instead of falling into the generic unknown_existing/guided-merge
    path that every other untracked file (e.g. .mcp.json) still uses.
    """

    def test_pre_existing_untracked_settings_json_needs_adoption(self):
        (self.destination / ".claude").mkdir(parents=True)
        (self.destination / ".claude" / "settings.json").write_text(
            '{"custom": true}\n', encoding="utf-8"
        )

        classification = raven.classify(self.template, self.destination, self.excludes)

        self.assertIn(".claude/settings.json", classification.needs_adoption)
        self.assertNotIn(".claude/settings.json", classification.unknown_existing)
        self.assertNotIn(".claude/settings.json", classification.needs_merge)

    def test_settings_json_content_identical_to_template_is_identical(self):
        template_settings = (self.template / ".claude" / "settings.json").read_text(
            encoding="utf-8"
        )
        (self.destination / ".claude").mkdir(parents=True)
        (self.destination / ".claude" / "settings.json").write_text(
            template_settings, encoding="utf-8"
        )

        classification = raven.classify(self.template, self.destination, self.excludes)

        self.assertIn(".claude/settings.json", classification.identical)
        self.assertNotIn(".claude/settings.json", classification.needs_adoption)

    def test_missing_settings_json_still_will_copy(self):
        classification = raven.classify(self.template, self.destination, self.excludes)

        self.assertIn(".claude/settings.json", classification.will_copy)
        self.assertNotIn(".claude/settings.json", classification.needs_adoption)


class SettingsJsonAdoptionUnitTests(RavenTestCase):
    """Unit tests for `adopt_file` on .claude/settings.json, mirroring `ClaudeSymlinkTests`."""

    adoptable = raven.ADOPTABLE_BY_PATH[".claude/settings.json"]

    def _entries(self):
        return raven.entries_for_destination(
            self.template, self.excludes, raven.load_config(self.destination), self.destination
        )

    def test_first_install_writes_template_with_no_backup(self):
        entries = self._entries()

        changed = raven.adopt_file(self.destination, entries, self.adoptable)

        self.assertEqual(changed, [".claude/settings.json"])
        self.assertFalse((self.destination / ".claude" / "settings.json.bak").exists())
        self.assertEqual(
            (self.destination / ".claude" / "settings.json").read_text(encoding="utf-8"),
            (self.template / ".claude" / "settings.json").read_text(encoding="utf-8"),
        )

    def test_backs_up_existing_file_byte_for_byte(self):
        (self.destination / ".claude").mkdir(parents=True)
        original = '{"custom": "hand-written", "keep": [1, 2, 3]}\n'
        (self.destination / ".claude" / "settings.json").write_text(original, encoding="utf-8")
        entries = self._entries()

        changed = raven.adopt_file(self.destination, entries, self.adoptable)

        self.assertEqual(changed, [".claude/settings.json.bak", ".claude/settings.json"])
        # Byte-for-byte: the backup must be provably lossless.
        self.assertEqual(
            (self.destination / ".claude" / "settings.json.bak").read_bytes(),
            original.encode("utf-8"),
        )
        self.assertEqual(
            (self.destination / ".claude" / "settings.json").read_text(encoding="utf-8"),
            (self.template / ".claude" / "settings.json").read_text(encoding="utf-8"),
        )

    def test_refuses_to_overwrite_existing_backup(self):
        (self.destination / ".claude").mkdir(parents=True)
        (self.destination / ".claude" / "settings.json").write_text(
            '{"custom": true}\n', encoding="utf-8"
        )
        (self.destination / ".claude" / "settings.json.bak").write_text(
            "existing backup\n", encoding="utf-8"
        )
        entries = self._entries()

        with self.assertRaises(FileExistsError):
            raven.adopt_file(self.destination, entries, self.adoptable)

        self.assertEqual(
            (self.destination / ".claude" / "settings.json").read_text(encoding="utf-8"),
            '{"custom": true}\n',
        )
        self.assertEqual(
            (self.destination / ".claude" / "settings.json.bak").read_text(encoding="utf-8"),
            "existing backup\n",
        )

    def test_already_matching_template_is_a_noop(self):
        (self.destination / ".claude").mkdir(parents=True)
        (self.destination / ".claude" / "settings.json").write_text(
            (self.template / ".claude" / "settings.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        entries = self._entries()

        changed = raven.adopt_file(self.destination, entries, self.adoptable)

        self.assertEqual(changed, [])
        self.assertFalse((self.destination / ".claude" / "settings.json.bak").exists())


class SettingsJsonAdoptionRunTests(RavenTestCase):
    """`_run`-level integration for .claude/settings.json adoption (#200)."""

    def test_run_leaves_pre_existing_settings_json_untouched_without_consent(self):
        (self.destination / "AGENTS.md").write_text("# Existing AGENTS\n", encoding="utf-8")
        (self.destination / ".claude").mkdir(parents=True)
        original = '{"custom": true}\n'
        (self.destination / ".claude" / "settings.json").write_text(original, encoding="utf-8")
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            rc = raven._run(
                self.destination,
                raven.load_config(self.destination),
                "python",
                False,
                False,
                [],
                prompt_adoption=False,
            )

        self.assertEqual(rc, 0)
        self.assertEqual(
            (self.destination / ".claude" / "settings.json").read_text(encoding="utf-8"), original
        )
        self.assertFalse((self.destination / ".claude" / "settings.json.bak").exists())
        # No merge artifact for this path: adoption, not guided merge, is the fix.
        self.assertFalse(
            (self.destination / ".raven" / "merge" / ".claude" / "settings.json.diff").exists()
        )
        self.assertIn("--adopt .claude/settings.json", output.getvalue())

    def test_run_with_adopt_settings_json_backs_up_and_installs_template(self):
        (self.destination / "AGENTS.md").write_text("# Existing AGENTS\n", encoding="utf-8")
        (self.destination / ".claude").mkdir(parents=True)
        original = '{"custom": true}\n'
        (self.destination / ".claude" / "settings.json").write_text(original, encoding="utf-8")
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            rc = raven._run(
                self.destination,
                raven.load_config(self.destination),
                "python",
                False,
                False,
                [],
                adopt_requested=[".claude/settings.json"],
                prompt_adoption=False,
            )

        self.assertEqual(rc, 0)
        self.assertEqual(
            (self.destination / ".claude" / "settings.json.bak").read_text(encoding="utf-8"),
            original,
        )
        self.assertEqual(
            (self.destination / ".claude" / "settings.json").read_text(encoding="utf-8"),
            (self.template / ".claude" / "settings.json").read_text(encoding="utf-8"),
        )
        self.assertIn("Adopted as Raven-managed", output.getvalue())
        self.assertIn(".claude/settings.json.bak", output.getvalue())
        manifest = raven.load_manifest(self.destination)
        self.assertIn(".claude/settings.json", manifest.get("files", {}))

    def test_run_with_adopt_settings_json_fails_if_backup_exists(self):
        (self.destination / "AGENTS.md").write_text("# Existing AGENTS\n", encoding="utf-8")
        (self.destination / ".claude").mkdir(parents=True)
        (self.destination / ".claude" / "settings.json").write_text(
            '{"custom": true}\n', encoding="utf-8"
        )
        (self.destination / ".claude" / "settings.json.bak").write_text(
            "existing backup\n", encoding="utf-8"
        )
        output = io.StringIO()

        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            rc = raven._run(
                self.destination,
                raven.load_config(self.destination),
                "python",
                False,
                False,
                [],
                adopt_requested=[".claude/settings.json"],
                prompt_adoption=False,
            )

        self.assertEqual(rc, 2)
        self.assertEqual(
            (self.destination / ".claude" / "settings.json").read_text(encoding="utf-8"),
            '{"custom": true}\n',
        )
        self.assertEqual(
            (self.destination / ".claude" / "settings.json.bak").read_text(encoding="utf-8"),
            "existing backup\n",
        )
        self.assertIn("settings.json.bak already exists", output.getvalue())

    def test_dry_run_with_adopt_settings_json_reports_without_writing(self):
        (self.destination / "AGENTS.md").write_text("# Existing AGENTS\n", encoding="utf-8")
        (self.destination / ".claude").mkdir(parents=True)
        original = '{"custom": true}\n'
        (self.destination / ".claude" / "settings.json").write_text(original, encoding="utf-8")
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            rc = raven._run(
                self.destination,
                raven.load_config(self.destination),
                "python",
                False,
                True,
                [],
                adopt_requested=[".claude/settings.json"],
                prompt_adoption=False,
            )

        self.assertEqual(rc, 0)
        self.assertEqual(
            (self.destination / ".claude" / "settings.json").read_text(encoding="utf-8"), original
        )
        self.assertFalse((self.destination / ".claude" / "settings.json.bak").exists())
        self.assertIn("Would adopt as Raven-managed", output.getvalue())
        self.assertIn(".claude/settings.json.bak", output.getvalue())

    def test_clean_install_writes_settings_json_as_managed_no_merge_artifact(self):
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            rc = raven._run(
                self.destination, raven.load_config(self.destination), "python", False, False, []
            )

        self.assertEqual(rc, 0)
        self.assertTrue((self.destination / ".claude" / "settings.json").is_file())
        manifest = raven.load_manifest(self.destination)
        self.assertIn(".claude/settings.json", manifest.get("files", {}))
        self.assertFalse((self.destination / ".raven" / "merge").exists())

    def test_first_install_gitignores_settings_local_json(self):
        with contextlib.redirect_stdout(io.StringIO()):
            raven._run(
                self.destination, raven.load_config(self.destination), "python", False, False, []
            )

        gitignore = (self.destination / ".gitignore").read_text(encoding="utf-8")
        self.assertIn(".claude/settings.local.json", gitignore.splitlines())

    def test_adoption_gitignores_settings_local_json(self):
        (self.destination / "AGENTS.md").write_text("# Existing AGENTS\n", encoding="utf-8")
        (self.destination / ".claude").mkdir(parents=True)
        (self.destination / ".claude" / "settings.json").write_text(
            '{"custom": true}\n', encoding="utf-8"
        )

        with contextlib.redirect_stdout(io.StringIO()):
            raven._run(
                self.destination,
                raven.load_config(self.destination),
                "python",
                False,
                False,
                [],
                adopt_requested=[".claude/settings.json"],
                prompt_adoption=False,
            )

        gitignore = (self.destination / ".gitignore").read_text(encoding="utf-8")
        self.assertIn(".claude/settings.local.json", gitignore.splitlines())

    def test_upgrade_after_local_hand_edit_uses_reconcile_state_not_new_code(self):
        # Decision #4: once adopted, reconcile_state's existing 3-way logic
        # must own this file on every subsequent run -- a local hand-edit after
        # adoption with the template unchanged is `local_only`, exactly like
        # any other Raven-managed file, with no #200-specific code involved.
        (self.destination / "AGENTS.md").write_text("# Existing AGENTS\n", encoding="utf-8")
        (self.destination / ".claude").mkdir(parents=True)
        (self.destination / ".claude" / "settings.json").write_text(
            '{"custom": true}\n', encoding="utf-8"
        )
        with contextlib.redirect_stdout(io.StringIO()):
            raven._run(
                self.destination,
                raven.load_config(self.destination),
                "python",
                False,
                False,
                [],
                adopt_requested=[".claude/settings.json"],
                prompt_adoption=False,
            )

        (self.destination / ".claude" / "settings.json").write_text(
            '{"hand-edited-after-adoption": true}\n', encoding="utf-8"
        )

        classification = raven.classify(self.template, self.destination, self.excludes)

        self.assertIn(".claude/settings.json", classification.local_only)
        self.assertNotIn(".claude/settings.json", classification.unknown_existing)
        self.assertNotIn(".claude/settings.json", classification.needs_adoption)
        self.assertNotIn(".claude/settings.json", classification.needs_merge)

    def test_second_run_after_adoption_is_identical_never_unknown_existing_or_re_prompted(self):
        # Decision #4 / judgment call #4: prove the second `raven upgrade`
        # after adoption classifies the file as identical (upgrade-clean, like
        # any other template file), never re-prompts, and never double-backs-up.
        (self.destination / "AGENTS.md").write_text("# Existing AGENTS\n", encoding="utf-8")
        (self.destination / ".claude").mkdir(parents=True)
        original = '{"custom": true}\n'
        (self.destination / ".claude" / "settings.json").write_text(original, encoding="utf-8")

        with contextlib.redirect_stdout(io.StringIO()):
            first_rc = raven._run(
                self.destination,
                raven.load_config(self.destination),
                "python",
                False,
                False,
                [],
                adopt_requested=[".claude/settings.json"],
                prompt_adoption=False,
            )
        self.assertEqual(first_rc, 0)

        classification = raven.classify(self.template, self.destination, self.excludes)
        self.assertIn(".claude/settings.json", classification.identical)
        self.assertNotIn(".claude/settings.json", classification.unknown_existing)
        self.assertNotIn(".claude/settings.json", classification.needs_adoption)

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            second_rc = raven._run(
                self.destination,
                raven.load_config(self.destination),
                "python",
                False,
                False,
                [],
                # No --adopt request and no prompt override: if the second run
                # still needed consent, a non-interactive test process answers
                # "no" to any prompt reached, which would then surface as a
                # spurious re-adoption request in the output.
            )

        self.assertEqual(second_rc, 0)
        self.assertNotIn("Adopted as Raven-managed", output.getvalue())
        self.assertNotIn("--adopt .claude/settings.json", output.getvalue())
        # The original backup from the first adoption is untouched -- no
        # second backup was ever attempted.
        self.assertEqual(
            (self.destination / ".claude" / "settings.json.bak").read_text(encoding="utf-8"),
            original,
        )


class BuildApplyPlanSettingsJsonTests(unittest.TestCase):
    """`build_apply_plan`'s settings.json adoption branch, isolated from the filesystem."""

    def test_adopts_settings_json_when_decided(self):
        classification = _classification(needs_adoption=[".claude/settings.json"])
        plan = raven.build_apply_plan(
            classification,
            [],
            existing_overrides=set(),
            adopt_paths=[".claude/settings.json"],
        )
        self.assertEqual(plan.adopt_paths, [".claude/settings.json"])
        self.assertNotIn(".claude/settings.json", plan.effective_classification.needs_adoption)

    def test_leaves_needs_adoption_when_not_decided(self):
        classification = _classification(needs_adoption=[".claude/settings.json"])
        plan = raven.build_apply_plan(
            classification,
            [],
            existing_overrides=set(),
        )
        self.assertEqual(plan.adopt_paths, [])
        self.assertIn(".claude/settings.json", plan.effective_classification.needs_adoption)

    def test_override_removes_settings_json_from_needs_adoption(self):
        classification = _classification(needs_adoption=[".claude/settings.json"])
        plan = raven.build_apply_plan(
            classification,
            [".claude/settings.json"],
            existing_overrides={".claude/settings.json"},
        )
        self.assertNotIn(".claude/settings.json", plan.effective_classification.needs_adoption)
        self.assertIn(".claude/settings.json", plan.overwritten)

    def test_override_wins_over_an_adopt_request_for_the_same_path(self):
        # An explicit override already force-copies the file; counting it as
        # an adoption too would back the file up for a write that happens
        # anyway.
        classification = _classification(needs_adoption=[".claude/settings.json"])
        plan = raven.build_apply_plan(
            classification,
            [".claude/settings.json"],
            existing_overrides={".claude/settings.json"},
            adopt_paths=[".claude/settings.json"],
        )
        self.assertEqual(plan.adopt_paths, [])


class NormalizeAdoptRequestsTests(unittest.TestCase):
    """`--adopt` value parsing: what the flag accepts and what it rejects."""

    def test_all_expands_to_every_adoptable_path(self):
        resolved, invalid = _normalize_adopt_requests(["all"])
        self.assertEqual(resolved, sorted(raven.ADOPTABLE_PATHS))
        self.assertEqual(invalid, [])

    def test_paths_are_normalized_like_override_paths(self):
        resolved, invalid = _normalize_adopt_requests(["./CLAUDE.md", ".claude\\settings.json"])
        self.assertEqual(resolved, [".claude/settings.json", "CLAUDE.md"])
        self.assertEqual(invalid, [])

    def test_repeats_collapse_and_unknown_values_are_reported(self):
        resolved, invalid = _normalize_adopt_requests([".mcp.json", ".mcp.json", "justfile"])
        self.assertEqual(resolved, [".mcp.json"])
        self.assertEqual(invalid, ["justfile"])


class RenderedFileAdoptionTests(RavenTestCase):
    """#273: `.mcp.json` and `.codex/config.toml` are rendered at install time.

    Their `TemplateEntry.source` need not exist on disk at all, so adoption
    must write `rendered_content` -- copying the source path would raise or
    install the wrong bytes.
    """

    def _entries(self):
        return raven.entries_for_destination(
            self.template, self.excludes, raven.load_config(self.destination), self.destination
        )

    def test_adopting_mcp_json_writes_rendered_content(self):
        (self.destination / ".mcp.json").write_text('{"local": true}\n', encoding="utf-8")
        entries = self._entries()

        changed = raven.adopt_file(self.destination, entries, raven.ADOPTABLE_BY_PATH[".mcp.json"])

        self.assertEqual(changed, [".mcp.json.bak", ".mcp.json"])
        self.assertEqual(
            (self.destination / ".mcp.json.bak").read_text(encoding="utf-8"), '{"local": true}\n'
        )
        written = (self.destination / ".mcp.json").read_bytes()
        self.assertEqual(written, entries[".mcp.json"].rendered_content)
        self.assertIn("mcpServers", json.loads(written))

    def test_adopting_codex_config_writes_rendered_content(self):
        (self.destination / ".codex").mkdir(parents=True)
        (self.destination / ".codex" / "config.toml").write_text("local = true\n", encoding="utf-8")
        entries = self._entries()

        changed = raven.adopt_file(
            self.destination, entries, raven.ADOPTABLE_BY_PATH[".codex/config.toml"]
        )

        self.assertEqual(changed, [".codex/config.toml.bak", ".codex/config.toml"])
        self.assertEqual(
            (self.destination / ".codex" / "config.toml").read_bytes(),
            entries[".codex/config.toml"].rendered_content,
        )

    def test_run_adopting_a_rendered_file_tracks_it_in_the_manifest(self):
        (self.destination / "AGENTS.md").write_text("# Existing AGENTS\n", encoding="utf-8")
        (self.destination / ".mcp.json").write_text('{"local": true}\n', encoding="utf-8")

        with contextlib.redirect_stdout(io.StringIO()):
            rc = raven._run(
                self.destination,
                raven.load_config(self.destination),
                "python",
                False,
                False,
                [],
                adopt_requested=[".mcp.json"],
                prompt_adoption=False,
            )

        self.assertEqual(rc, 0)
        self.assertIn(".mcp.json", raven.load_manifest(self.destination).get("files", {}))
        # Adoption replaces the guided merge, never runs alongside it.
        self.assertFalse((self.destination / ".raven" / "merge" / ".mcp.json.diff").exists())


class GeminiAdapterRetirementTests(RavenTestCase):
    """`raven upgrade` retires an install's Gemini CLI adapter for the Antigravity one.

    The config section is migrated in place, the `.gemini/` files and GEMINI.md
    Raven installed become orphans, and only the untouched ones are removed.
    """

    _LEGACY: ClassVar[dict[str, str]] = {
        "GEMINI.md": "@AGENTS.md\n",
        ".gemini/hooks/raven-pre-bash-guard.py": "print('guard')\n",
        ".gemini/agents/raven-test-debugger.md": "---\nname: raven-test-debugger\n---\n",
    }
    _EDITED = ".gemini/agents/raven-test-debugger.md"

    def _upgrade(self) -> tuple[int, str]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            rc = raven.cmd_upgrade(upgrade_ns(self.destination))
        return rc, buf.getvalue()

    def _old_gemini_install(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(raven.cmd_install(install_ns(self.destination)), 0)
        config = self.destination / ".raven" / "config.toml"
        text = config.read_text(encoding="utf-8")
        start = text.index("[components.antigravity]")
        end = text.index("[exclude]")
        config.write_text(
            text[:start]
            + "[components.gemini]\nroot_instructions = true\nsettings = true\n"
            + "hooks = true\nscripts = false\nsubagents = true\nrules = true\n\n"
            + text[end:],
            encoding="utf-8",
        )
        manifest_path = self.destination / ".raven" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for relative, content in self._LEGACY.items():
            target = self.destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            sha = raven.file_sha256(target)
            manifest["files"][relative] = {
                "kind": "file",
                "installedSha256": sha,
                "sourceSha256": sha,
            }
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        (self.destination / self._EDITED).write_text("my own agent\n", encoding="utf-8")

    def test_upgrade_migrates_config_and_installs_the_antigravity_counterparts(self) -> None:
        self._old_gemini_install()
        rc, output = self._upgrade()
        self.assertEqual(rc, 0)

        parsed = tomllib.loads(
            (self.destination / ".raven" / "config.toml").read_text(encoding="utf-8")
        )
        self.assertNotIn("gemini", parsed["components"])
        self.assertEqual(
            parsed["components"]["antigravity"],
            {"hooks": True, "scripts": False, "subagents": True, "mcp": True},
        )
        self.assertIn("Replaced [components.gemini] with [components.antigravity]", output)
        self.assertTrue((self.destination / ".agents" / "hooks.json").is_file())
        self.assertTrue((self.destination / ".agents/agents/raven-test-debugger.md").is_file())
        self.assertTrue((self.destination / ".agents/plugins/raven/mcp_config.json").is_file())
        self.assertFalse((self.destination / ".agents" / "scripts").exists())

    def test_upgrade_removes_untouched_gemini_files_and_keeps_edited_ones(self) -> None:
        self._old_gemini_install()
        rc, output = self._upgrade()
        self.assertEqual(rc, 0)

        self.assertFalse((self.destination / "GEMINI.md").exists())
        self.assertFalse((self.destination / ".gemini" / "hooks").exists())
        self.assertEqual(
            (self.destination / self._EDITED).read_text(encoding="utf-8"), "my own agent\n"
        )
        self.assertIn("left in place because you modified them", output)
        self.assertIn(self._EDITED, output)
        files = raven.load_manifest(self.destination)["files"]
        self.assertNotIn("GEMINI.md", files)
        self.assertNotIn(".gemini/hooks/raven-pre-bash-guard.py", files)

    def test_upgrade_says_an_existing_antigravity_section_was_kept(self) -> None:
        self._old_gemini_install()
        config = self.destination / ".raven" / "config.toml"
        config.write_text(
            config.read_text(encoding="utf-8") + "\n[components.antigravity]\nhooks = false\n",
            encoding="utf-8",
        )
        rc, output = self._upgrade()
        self.assertEqual(rc, 0)
        self.assertIn("existing [components.antigravity] section was kept as written", output)
        self.assertNotIn("no Gemini setting has an Antigravity counterpart", output)
        parsed = tomllib.loads(config.read_text(encoding="utf-8"))
        self.assertNotIn("gemini", parsed["components"])
        self.assertFalse(parsed["components"]["antigravity"]["hooks"])

    def test_dry_run_announces_the_replace_for_a_header_table(self) -> None:
        self._old_gemini_install()
        config = self.destination / ".raven" / "config.toml"
        before = config.read_bytes()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            rc = raven.cmd_upgrade(upgrade_ns(self.destination, dry_run=True))
        self.assertEqual(rc, 0)
        self.assertIn(
            "Would replace [components.gemini] with [components.antigravity]", buf.getvalue()
        )
        self.assertEqual(config.read_bytes(), before)

    def test_dry_run_warns_for_a_dotted_gemini_table_and_writes_nothing(self) -> None:
        self._old_gemini_install()
        config = self.destination / ".raven" / "config.toml"
        text = config.read_text(encoding="utf-8")
        head, tail = text[: text.index("[components")], text[text.index("[exclude]") :]
        config.write_text(head + "[components]\ngemini.hooks = true\n\n" + tail, encoding="utf-8")
        before = config.read_bytes()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = raven.cmd_upgrade(upgrade_ns(self.destination, dry_run=True))
        self.assertEqual(rc, 0)
        self.assertNotIn("Would replace", out.getvalue())
        self.assertNotIn("Replaced [components.gemini]", out.getvalue())
        self.assertIn("dotted form", err.getvalue())
        self.assertEqual(config.read_bytes(), before)

    def test_second_upgrade_changes_nothing_more(self) -> None:
        self._old_gemini_install()
        self.assertEqual(self._upgrade()[0], 0)
        config = self.destination / ".raven" / "config.toml"
        migrated = config.read_text(encoding="utf-8")

        rc, output = self._upgrade()
        self.assertEqual(rc, 0)
        self.assertEqual(config.read_text(encoding="utf-8"), migrated)
        self.assertNotIn("Replaced [components.gemini]", output)
        self.assertTrue((self.destination / self._EDITED).is_file())


class AntigravityComponentLifecycleTests(RavenTestCase):
    """The opt-in [components.antigravity] set installs, and turning it off removes untouched files."""

    def setUp(self) -> None:
        super().setUp()
        self._fake_repo_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._fake_repo_tmp.cleanup)
        self.fake_repo_root = Path(self._fake_repo_tmp.name)
        self.template_dir = self.fake_repo_root / "lang"
        files = {
            "AGENTS.md": "# Agents\n",
            ".agents/hooks.json": "{}\n",
            ".agents/hooks/test-hook.py": 'print("hook")\n',
            ".agents/agents/test-agent.md": "---\nname: test\n---\n",
        }
        for relative, content in files.items():
            (self.template_dir / relative).parent.mkdir(parents=True, exist_ok=True)
            (self.template_dir / relative).write_text(content, encoding="utf-8")
        patcher = mock.patch("raven_lib.cli.REPO_ROOT", self.fake_repo_root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _write_config(self, extra: str = "") -> None:
        (self.destination / ".raven").mkdir(parents=True, exist_ok=True)
        (self.destination / ".raven" / "config.toml").write_text(
            f'schema = 1\ntemplate = "lang"\n{extra}', encoding="utf-8"
        )

    def _install(self) -> int:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return raven.cmd_install(install_ns(self.destination, "lang"))

    def _upgrade(self) -> tuple[int, str]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            rc = raven.cmd_upgrade(upgrade_ns(self.destination))
        return rc, buf.getvalue()

    def test_default_install_and_upgrade_leave_out_the_antigravity_files(self) -> None:
        self.assertEqual(self._install(), 0)
        self.assertTrue((self.destination / "AGENTS.md").exists())
        self.assertFalse((self.destination / ".agents").exists())
        manifest = raven.load_manifest(self.destination)
        self.assertFalse(any(k.startswith(".agents/") for k in manifest["files"]))

        rc, _ = self._upgrade()
        self.assertEqual(rc, 0)
        self.assertFalse((self.destination / ".agents").exists())

    def test_enable_then_disable_removes_untouched_and_keeps_edited(self) -> None:
        self._write_config("\n[components.antigravity]\nhooks = true\nsubagents = true\n")
        self.assertEqual(self._install(), 0)
        for relative in (".agents/hooks.json", ".agents/hooks/test-hook.py"):
            self.assertTrue((self.destination / relative).is_file(), relative)
        edited = self.destination / ".agents" / "agents" / "test-agent.md"
        edited.write_text("---\nname: mine\n---\n", encoding="utf-8")

        self._write_config()
        rc, _ = self._upgrade()
        self.assertEqual(rc, 0)

        self.assertFalse((self.destination / ".agents" / "hooks.json").exists())
        self.assertFalse((self.destination / ".agents" / "hooks" / "test-hook.py").exists())
        self.assertEqual(edited.read_text(encoding="utf-8"), "---\nname: mine\n---\n")
        files = raven.load_manifest(self.destination)["files"]
        self.assertIn(".agents/agents/test-agent.md", files)
        self.assertNotIn(".agents/hooks.json", files)


class AntigravityMcpConfigRendererTests(RavenTestCase):
    """The Raven plugin's `mcp_config.json` is rendered at install time, like `.mcp.json`."""

    _CONFIG = 'schema = 1\ntemplate = "python"\n\n[components.antigravity]\nmcp = true\n'
    _RENDERED = ".agents/plugins/raven/mcp_config.json"

    def setUp(self) -> None:
        super().setUp()
        self._fake_repo_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._fake_repo_tmp.cleanup)
        self.fake_repo_root = Path(self._fake_repo_tmp.name)
        self.common_dir = self.fake_repo_root / "common"
        self.template_dir = self.fake_repo_root / "python"
        (self.common_dir / ".raven").mkdir(parents=True, exist_ok=True)
        (self.common_dir / ".raven" / "mcp.json").write_text(
            json.dumps({"mcpServers": {"semgrep": {"command": "semgrep", "args": ["mcp"]}}}),
            encoding="utf-8",
        )
        (self.template_dir / ".raven").mkdir(parents=True, exist_ok=True)
        (self.template_dir / ".raven" / "mcp.json").write_text(
            json.dumps({"mcpServers": {"lsp": {"command": "mcp-language-server", "args": []}}}),
            encoding="utf-8",
        )
        (self.template_dir / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
        plugin = self.template_dir / ".agents" / "plugins" / "raven"
        plugin.mkdir(parents=True)
        (plugin / "plugin.json").write_text('{\n  "name": "raven"\n}\n', encoding="utf-8")
        patcher = mock.patch("raven_lib.cli.REPO_ROOT", self.fake_repo_root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _install(self) -> int:
        (self.destination / ".raven").mkdir(parents=True, exist_ok=True)
        (self.destination / ".raven" / "config.toml").write_text(self._CONFIG, encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return raven.cmd_install(install_ns(self.destination))

    def _upgrade(self, dry_run: bool = False) -> tuple[int, str]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            rc = raven.cmd_upgrade(upgrade_ns(self.destination, dry_run=dry_run))
        return rc, buf.getvalue()

    def test_render_is_deterministic_and_keeps_the_lsp_bridge(self) -> None:
        from raven_lib.render import render_antigravity_mcp_config

        run1 = render_antigravity_mcp_config(self.template_dir, common_root=self.common_dir)
        self.assertEqual(
            render_antigravity_mcp_config(self.template_dir, common_root=self.common_dir), run1
        )
        self.assertEqual(list(json.loads(run1)["mcpServers"]), ["lsp", "semgrep"])

    def test_lsp_workspace_resolves_to_the_repo_root_from_the_plugin_dir(self) -> None:
        # agy starts plugin MCP servers with the plugin directory as cwd.
        from raven_lib.render import render_antigravity_mcp_config

        for language in ("python", "elixir", "go"):
            with self.subTest(language=language):
                rendered = render_antigravity_mcp_config(REPO_ROOT / language)
                args = json.loads(rendered)["mcpServers"]["lsp"]["args"]
                workspace = args[args.index("--workspace") + 1]
                plugin_dir = self.destination / ".agents" / "plugins" / "raven"
                self.assertEqual((plugin_dir / workspace).resolve(), self.destination.resolve())
                self.assertNotIn(".", args)

    def test_install_renders_the_plugin_config_and_records_it(self) -> None:
        self.assertEqual(self._install(), 0)
        rendered = self.destination / self._RENDERED
        self.assertTrue(rendered.is_file())
        self.assertTrue((self.destination / ".agents/plugins/raven/plugin.json").is_file())
        self.assertEqual(
            set(json.loads(rendered.read_text(encoding="utf-8"))["mcpServers"]), {"lsp", "semgrep"}
        )
        record = raven.load_manifest(self.destination)["files"][self._RENDERED]
        self.assertEqual(record["installedSha256"], raven.file_sha256(rendered))

        rc, output = self._upgrade()
        self.assertEqual(rc, 0)
        self.assertNotIn("Upgraded", output)

    def test_mcp_component_off_installs_no_plugin(self) -> None:
        self._CONFIG = 'schema = 1\ntemplate = "python"\n'
        self.assertEqual(self._install(), 0)
        self.assertFalse((self.destination / ".agents" / "plugins").exists())

    def test_user_edit_to_rendered_config_gets_a_guided_merge(self) -> None:
        self.assertEqual(self._install(), 0)
        rendered = self.destination / self._RENDERED
        rendered.write_text('{"mcpServers": {}}\n', encoding="utf-8")
        (self.common_dir / ".raven" / "mcp.json").write_text(
            json.dumps({"mcpServers": {"semgrep": {"command": "semgrep", "args": ["serve"]}}}),
            encoding="utf-8",
        )
        rc, output = self._upgrade()
        self.assertEqual(rc, 0)
        self.assertIn("Manual merge still required", output)
        self.assertEqual(rendered.read_text(encoding="utf-8"), '{"mcpServers": {}}\n')


class McpAndCodexConfigRendererTests(RavenTestCase):
    """Acceptance tests for Issue #271: render `.mcp.json`/`.codex/config.toml` at install time."""

    def _install(self) -> int:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return raven.cmd_install(install_ns(self.destination))

    def _upgrade(self, dry_run: bool = False) -> tuple[int, str]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            rc = raven.cmd_upgrade(upgrade_ns(self.destination, dry_run=dry_run))
        return rc, buf.getvalue()

    def test_render_mcp_json_excludes_lsp_for_a_plugin_covered_language(self) -> None:
        from raven_lib.render import render_mcp_json

        run1 = json.loads(render_mcp_json(self.template))
        run2 = render_mcp_json(self.template)
        self.assertEqual(render_mcp_json(self.template), run2)  # deterministic

        servers = run1["mcpServers"]
        self.assertIn("semgrep", servers)
        # self.template is "python", which ships an official Claude Code
        # pyright-lsp plugin -- the bridge must not duplicate it (#271).
        self.assertNotIn("lsp", servers)

    def test_render_codex_config_toml_always_includes_the_lsp_bridge(self) -> None:
        from raven_lib.render import render_codex_config_toml

        run1 = render_codex_config_toml(self.template)
        self.assertEqual(render_codex_config_toml(self.template), run1)  # deterministic

        config = raven.parse_config_toml(run1)
        servers = config["mcp_servers"]
        assert isinstance(servers, dict)
        self.assertIn("semgrep", servers)
        # Unlike .mcp.json, Codex has no plugin alternative and always wants
        # the bridge, even for python (#271).
        lsp = servers["lsp"]
        assert isinstance(lsp, dict)
        self.assertEqual(lsp["command"], "mcp-language-server")
        self.assertIn("pyright-langserver", lsp["args"])

    def test_install_records_rendered_files_in_manifest(self) -> None:
        rc = self._install()
        self.assertEqual(rc, 0)

        mcp_path = self.destination / ".mcp.json"
        codex_path = self.destination / ".codex" / "config.toml"
        self.assertTrue(mcp_path.is_file())
        self.assertFalse(mcp_path.is_symlink())
        self.assertTrue(codex_path.is_file())
        self.assertFalse(codex_path.is_symlink())

        manifest = raven.load_manifest(self.destination)
        for relative, path in ((".mcp.json", mcp_path), (".codex/config.toml", codex_path)):
            record = manifest["files"][relative]
            self.assertEqual(record["kind"], "file")
            self.assertEqual(record["installedSha256"], raven.file_sha256(path))
            self.assertEqual(record["sourceSha256"], raven.file_sha256(path))

    #: The real `python/.mcp.json` and `python/.codex/config.toml` content
    #: this issue deleted (pinned from git history, not re-derived from the
    #: renderer under test -- the whole point is to catch the renderer
    #: silently drifting from what a real pre-#271 install has on disk).
    _PRE_271_MCP_JSON = (
        '{\n  "mcpServers": {\n    "semgrep": {\n      "command": "semgrep",\n'
        '      "args": [\n        "mcp"\n      ]\n    },\n    "gitnexus": {\n'
        '      "command": "gitnexus",\n      "args": [\n        "mcp"\n'
        "      ]\n    }\n  }\n}\n"
    )
    _PRE_271_CODEX_CONFIG = (
        "# Raven Codex project configuration for Python repositories.\n"
        "# Project-local Codex config loads only after the project .codex layer is trusted.\n"
        "\n[agents]\nmax_concurrent_threads_per_session = 4\n\n"
        '[mcp_servers.semgrep]\ncommand = "semgrep"\nargs = ["mcp"]\n\n'
        '[mcp_servers.gitnexus]\ncommand = "gitnexus"\nargs = ["mcp"]\n\n'
        '[mcp_servers.lsp]\ncommand = "mcp-language-server"\n'
        'args = ["--workspace", ".", "--lsp", "pyright-langserver", "--", "--stdio"]\n'
    )

    def _install_with_retired_server(self) -> tuple[Path, Path]:
        """An install as an older Raven left it: unedited files with a GitNexus server."""
        self.assertEqual(self._install(), 0)
        mpath = self.destination / ".raven" / "manifest.json"
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
        paths = []
        for relative, text in (
            (".mcp.json", self._PRE_271_MCP_JSON),
            (".codex/config.toml", self._PRE_271_CODEX_CONFIG),
        ):
            path = self.destination / relative
            path.write_text(text, encoding="utf-8")
            sha = raven.sha256_bytes(text.encode("utf-8"))
            manifest["files"][relative]["installedSha256"] = sha
            manifest["files"][relative]["sourceSha256"] = sha
            paths.append(path)
        mpath.write_text(json.dumps(manifest), encoding="utf-8")
        config = self.destination / ".raven" / "config.toml"
        config.write_text(
            config.read_text(encoding="utf-8") + '\n[mcp]\noptional = ["gitnexus"]\n',
            encoding="utf-8",
        )
        return paths[0], paths[1]

    def test_upgrade_removes_only_the_retired_server_from_unedited_files(self) -> None:
        mcp_path, codex_path = self._install_with_retired_server()
        rc, _ = self._upgrade()
        self.assertEqual(rc, 0)
        self.assertEqual(
            json.loads(mcp_path.read_text(encoding="utf-8")),
            {"mcpServers": {"semgrep": {"command": "semgrep", "args": ["mcp"]}}},
        )
        # Everything else stays byte-identical, so no install sees a spurious change (#271).
        retired = '[mcp_servers.gitnexus]\ncommand = "gitnexus"\nargs = ["mcp"]\n\n'
        self.assertEqual(
            codex_path.read_text(encoding="utf-8"),
            self._PRE_271_CODEX_CONFIG.replace(retired, ""),
        )
        self.assertFalse((self.destination / ".raven" / "merge").exists())

    def test_upgrade_leaves_a_file_the_user_edited_alone(self) -> None:
        mcp_path, _ = self._install_with_retired_server()
        edited = json.loads(mcp_path.read_text(encoding="utf-8"))
        edited["mcpServers"]["mine"] = {"command": "mine"}
        mcp_path.write_text(json.dumps(edited), encoding="utf-8")
        self._upgrade()
        self.assertEqual(json.loads(mcp_path.read_text(encoding="utf-8")), edited)

    def test_merge_instructions_warn_that_local_additions_look_like_removals(self) -> None:
        from raven_lib.blocks import guided_merge_instructions

        body = guided_merge_instructions(
            ".mcp.json", ".raven/merge/.mcp.json.raven", None, ".raven/merge/.mcp.json.diff"
        )
        self.assertIn("shows up as a removal", body)


class AntigravityTemplateShipmentTests(RavenTestCase):
    """The real templates ship the Antigravity adapter as real files, and no Gemini one."""

    def test_antigravity_only_destination_installs_real_files(self) -> None:
        (self.destination / ".raven").mkdir(parents=True, exist_ok=True)
        (self.destination / ".raven" / "config.toml").write_text(
            """schema = 1
template = "python"

[components.claude]
settings = false
hooks = false
scripts = false
subagents = false
rules = false

[components.codex]
config = false
hooks = false
scripts = false
subagents = false
rules = false

[components.antigravity]
hooks = true
scripts = true
subagents = true
mcp = true
""",
            encoding="utf-8",
        )
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(raven.cmd_install(install_ns(self.destination)), 0)

        agents = self.destination / ".agents"
        expected = [
            "hooks.json",
            "plugins/raven/plugin.json",
            "plugins/raven/mcp_config.json",
            *(
                f"agents/{name}.md"
                for name in (
                    "raven-code-reviewer",
                    "raven-codebase-cartographer",
                    "raven-prose-reviewer",
                    "raven-refactor-reviewer",
                    "raven-security-reviewer",
                    "raven-test-debugger",
                )
            ),
            *(
                f"hooks/{name}"
                for name in (
                    "raven-agy-hook.py",
                    "raven-run-hook.sh",
                    "raven-pre-bash-guard.py",
                    "raven-pre-edit-guard.py",
                    "raven-session-checkpoint.py",
                    "raven-post-edit-format.py",
                    "raven-pre-read-secret-guard.py",
                    "raven-skeleton-read-guard.py",
                )
            ),
            *(
                f"scripts/{name}.py"
                for name in (
                    "raven-capability-roster",
                    "raven-debloat-history",
                    "raven-review-prose",
                    "raven-session",
                    "raven-skeleton",
                    "raven-tool-check",
                )
            ),
        ]
        for relative in expected:
            path = agents / relative
            with self.subTest(path=relative):
                self.assertTrue(path.is_file())
                self.assertFalse(path.is_symlink())

        # Every script hooks.json names was installed beside it.
        wiring = json.loads((agents / "hooks.json").read_text(encoding="utf-8"))
        for name, events in wiring.items():
            for groups in events.values():
                for group in groups:
                    for handler in group.get("hooks", [group]):
                        # Tokens after the runner: scripts, then an optional mode word.
                        scripts = [
                            token
                            for token in handler["command"].split()[2:]
                            if token.endswith((".py", ".sh"))
                        ]
                        with self.subTest(hook=name):
                            self.assertTrue(scripts, handler["command"])
                            for script in scripts:
                                self.assertTrue((self.destination / script).is_file(), script)

        self.assertFalse((self.destination / "GEMINI.md").exists())
        self.assertFalse((self.destination / ".gemini").exists())
        self.assertFalse((self.destination / ".claude" / "hooks").exists())
        self.assertFalse((self.destination / ".codex").exists())


if __name__ == "__main__":
    unittest.main()
