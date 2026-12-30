"""Project-declared protected paths in the edit guard (issue #247).

`AGENTS.md`'s Pause-And-Ask categories are prose. `[edit_guard]
protected_paths` in `.raven/config.toml` is the mechanical backstop for the
ones a project can spell as paths: on Claude Code a matching edit escalates to
a permission prompt, on Codex it adds a warning to context. End-to-end tests
copy the hook into an installed layout under each adapter directory, because
the hook reads both its config and its adapter identity from where it lives.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from unittest import mock

from helpers import REPO_ROOT, RavenTestCase, load_script_module

HOOK = REPO_ROOT / "common" / ".claude" / "hooks" / "raven-pre-edit-guard.py"
RAVEN_CONFIG = REPO_ROOT / "common" / ".raven" / "git-hooks" / "lib" / "raven_config.py"


def _module():
    return load_script_module("raven_pre_edit_guard", HOOK)


class ParseTests(RavenTestCase):
    def test_absent_section_means_no_patterns_and_ask(self):
        self.assertEqual(_module().parse_protected_paths("[skeleton]\n"), ([], "ask", ""))

    def test_reads_an_array_in_either_quote_style(self):
        text = "[edit_guard]\nprotected_paths = [\"migrations/*\", 'infra/*.tf']\n"
        self.assertEqual(
            _module().parse_protected_paths(text), (["migrations/*", "infra/*.tf"], "ask", "")
        )

    def test_decision_warn_is_honored_and_garbage_falls_back_to_ask(self):
        module = _module()
        base = '[edit_guard]\nprotected_paths = ["a/*"]\n'
        self.assertEqual(
            module.parse_protected_paths(base + 'protected_paths_decision = "warn"\n')[1],
            "warn",
        )
        self.assertEqual(
            module.parse_protected_paths(base + 'protected_paths_decision = "block"\n')[1],
            "ask",
        )

    def test_a_commented_out_example_declares_nothing(self):
        text = '[edit_guard]\n# protected_paths = ["migrations/*"]\n'
        self.assertEqual(_module().parse_protected_paths(text), ([], "ask", ""))


FORMS = {
    "multi-line array": '[edit_guard]\nprotected_paths = [\n  "migrations/*",  # schema\n]\n',
    "dotted key": 'edit_guard.protected_paths = ["migrations/*"]\n',
    "quoted header": '["edit_guard"]\nprotected_paths = ["migrations/*"]\n',
}
UNREADABLE = {
    "invalid TOML": '[edit_guard]\nprotected_paths = ["migrations/*"\n',
    "a string": '[edit_guard]\nprotected_paths = "migrations/*"\n',
    "a non-string item": '[edit_guard]\nprotected_paths = ["migrations/*", 3]\n',
    "edit_guard is no table": '[[edit_guard]]\nprotected_paths = ["migrations/*"]\n',
}


class SpellingTests(RavenTestCase):
    def test_every_toml_spelling_lists_the_paths(self):
        for name, text in FORMS.items():
            with self.subTest(name):
                self.assertEqual(
                    _module().parse_protected_paths(text), (["migrations/*"], "ask", "")
                )

    def test_every_spelling_of_the_decision_is_honored(self):
        for text in (
            'edit_guard.protected_paths_decision = "warn"\n',
            '["edit_guard"]\nprotected_paths_decision = "warn"\n',
            'edit_guard = { protected_paths_decision = "warn" }\n',
        ):
            with self.subTest(text):
                self.assertEqual(_module().parse_protected_paths(text)[1], "warn")

    def test_a_value_it_cannot_read_is_a_problem(self):
        for name, text in UNREADABLE.items():
            with self.subTest(name):
                self.assertTrue(_module().parse_protected_paths(text)[2])

    def test_invalid_toml_keeps_the_configured_decision(self):
        text = UNREADABLE["invalid TOML"] + 'protected_paths_decision = "warn"\n'
        self.assertEqual(_module().parse_protected_paths(text)[1], "warn")

    def test_invalid_toml_without_the_key_is_not_a_problem(self):
        text = "[edit_guard]\nprotected_paths_decision = warn\n"
        self.assertEqual(_module().parse_protected_paths(text), ([], "warn", ""))


class NoTomlParserTests(RavenTestCase):
    """Interpreters older than 3.11 have no ``tomllib``."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(sys.modules, {"tomllib": None})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_one_line_arrays_still_protect(self):
        for text in (
            '[edit_guard]\nprotected_paths = ["migrations/*",]\n',
            FORMS["dotted key"],
            FORMS["quoted header"],
        ):
            with self.subTest(text):
                self.assertEqual(
                    _module().parse_protected_paths(text), (["migrations/*"], "ask", "")
                )

    def test_a_value_it_cannot_read_is_a_problem(self):
        for text in (
            FORMS["multi-line array"],
            UNREADABLE["a string"],
            UNREADABLE["a non-string item"],
            'edit_guard = { protected_paths = ["a"] }\n',
        ):
            with self.subTest(text):
                self.assertTrue(_module().parse_protected_paths(text)[2])

    def test_a_config_without_the_key_is_not_a_problem(self):
        text = '[edit_guard]\nprotected_paths_decision = "warn"\n'
        self.assertEqual(_module().parse_protected_paths(text), ([], "warn", ""))


class MatchTests(RavenTestCase):
    def test_relative_paths_inside_the_root(self):
        module = _module()
        root = Path("/repo")
        self.assertEqual(module.relative_to_root("/repo/src/auth/x.py", root), "src/auth/x.py")
        self.assertEqual(module.relative_to_root("src/auth/x.py", root), "src/auth/x.py")
        self.assertEqual(module.relative_to_root("src\\auth\\x.py", root), "src/auth/x.py")

    def test_star_crosses_directories(self):
        module = _module()
        patterns = ["migrations/*", "infra/*.tf"]
        self.assertEqual(
            module.matching_protected_pattern("migrations/0001_init.py", patterns), "migrations/*"
        )
        self.assertEqual(
            module.matching_protected_pattern("migrations/2024/0002.py", patterns), "migrations/*"
        )
        self.assertEqual(
            module.matching_protected_pattern("infra/prod/main.tf", patterns), "infra/*.tf"
        )
        self.assertIsNone(module.matching_protected_pattern("src/app.py", patterns))


class _InstalledGuard(RavenTestCase):
    def _install(self, adapter: str, config: str) -> Path:
        hooks = self.destination / adapter / "hooks"
        hooks.mkdir(parents=True, exist_ok=True)
        shutil.copy(HOOK, hooks / HOOK.name)
        lib = self.destination / ".raven" / "git-hooks" / "lib"
        lib.mkdir(parents=True, exist_ok=True)
        shutil.copy(RAVEN_CONFIG, lib / RAVEN_CONFIG.name)
        (self.destination / ".raven" / "config.toml").write_text(config, encoding="utf-8")
        return hooks / HOOK.name

    def _run_patch(
        self, hook: Path, *paths: str, cwd: Path | None = None
    ) -> subprocess.CompletedProcess:
        headers = "".join(f"*** Update File: {path}\n@@\n-a\n+b\n" for path in paths)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "apply_patch",
            "tool_input": {"command": f"*** Begin Patch\n{headers}*** End Patch"},
        }
        if cwd is not None:
            payload["cwd"] = str(cwd)
        return subprocess.run(
            [sys.executable, str(hook)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=self.destination,
            check=False,
        )

    def _run(self, hook: Path, path: str) -> subprocess.CompletedProcess:
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Edit",
            "tool_input": {"file_path": path},
        }
        return subprocess.run(
            [sys.executable, str(hook)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=self.destination,
            check=False,
        )

    def _decision(self, result: subprocess.CompletedProcess) -> str | None:
        self.assertEqual(result.returncode, 0, result.stderr)
        if not result.stdout:
            return None
        return json.loads(result.stdout)["hookSpecificOutput"].get("permissionDecision")


class EndToEndTests(_InstalledGuard):
    PROTECTED = '[edit_guard]\nprotected_paths = ["migrations/*"]\n'

    def test_claude_escalates_a_protected_edit_to_a_prompt(self):
        hook = self._install(".claude", self.PROTECTED)
        result = self._run(hook, str(self.destination / "migrations" / "0001.py"))
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(output["permissionDecision"], "ask")
        self.assertIn("migrations/*", output["permissionDecisionReason"])
        self.assertIn("Pause and ask", output["permissionDecisionReason"])

    def test_builtin_npmrc_prompt_names_the_built_in_rule_not_protected_paths(self):
        hook = self._install(".claude", "[skeleton]\n")
        result = self._run(hook, "pkg/.npmrc")
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(output["permissionDecision"], "ask")
        reason = output["permissionDecisionReason"]
        self.assertIn("built-in Raven rule", reason)
        self.assertIn("[edit_guard] protected_paths_decision", reason)
        self.assertNotIn("protected_paths. Pause", reason)
        self.assertNotIn("matches `", reason)

    def test_configured_prompt_keeps_the_protected_paths_wording(self):
        hook = self._install(".claude", self.PROTECTED)
        result = self._run(hook, "migrations/0001.py")
        reason = json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("in .raven/config.toml [edit_guard] protected_paths.", reason)
        self.assertNotIn("built-in", reason)

    def test_warn_decision_adds_context_instead(self):
        hook = self._install(".claude", self.PROTECTED + 'protected_paths_decision = "warn"\n')
        result = self._run(hook, "migrations/0001.py")
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertNotIn("permissionDecision", output)
        self.assertIn("migrations/*", output["additionalContext"])

    def test_codex_gets_context_because_it_has_no_ask(self):
        hook = self._install(".codex", self.PROTECTED)
        result = self._run_patch(hook, "migrations/0001.py")
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertNotIn("permissionDecision", output)
        self.assertIn("migrations/*", output["additionalContext"])

    def test_codex_patch_lists_every_protected_path(self):
        hook = self._install(".codex", self.PROTECTED)
        result = self._run_patch(hook, "migrations/0001.py", "src/app.py", "migrations/0002.py")
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertIn("migrations/0001.py", output["additionalContext"])
        self.assertIn("migrations/0002.py", output["additionalContext"])
        self.assertNotIn("src/app.py", output["additionalContext"])

    def test_codex_patch_path_is_resolved_against_payload_cwd(self):
        hook = self._install(".codex", self.PROTECTED)
        sub = self.destination / "sub"
        sub.mkdir()
        result = self._run_patch(hook, "../migrations/0001.py", cwd=sub)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertIn("migrations/0001.py", output["additionalContext"])

    def _run_agy(self, hook: Path, tool: str, args: dict) -> dict:
        translator = REPO_ROOT / "common" / ".agents" / "hooks" / "raven-agy-hook.py"
        shutil.copy(translator, hook.parent / translator.name)
        payload = {"hookEventName": "PreToolUse", "toolCall": {"name": tool, "args": args}}
        result = subprocess.run(
            [sys.executable, str(hook.parent / translator.name), f".agents/hooks/{hook.name}"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=self.destination,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_antigravity_escalates_a_protected_edit_to_a_prompt(self):
        hook = self._install(".agents", self.PROTECTED)
        data = self._run_agy(hook, "write_file", {"Path": "migrations/0001.py", "Content": "x"})
        self.assertEqual(data["decision"], "ask")
        self.assertIn("migrations/*", data["reason"])

    def test_antigravity_denies_secret_paths(self):
        hook = self._install(".agents", '[edit_guard]\nprotected_paths = ["*"]\n')
        data = self._run_agy(hook, "edit_file", {"Path": ".env", "Target": "a", "Replacement": "b"})
        self.assertEqual(data["decision"], "deny")
        self.assertIn("Protected file path", data["reason"])

    def test_an_unlisted_path_passes_silently(self):
        hook = self._install(".claude", self.PROTECTED)
        result = self._run(hook, "src/app.py")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_no_config_section_changes_nothing(self):
        hook = self._install(".claude", "[skeleton]\n")
        self.assertEqual(self._run(hook, "src/app.py").stdout, "")

    def test_secret_paths_are_still_denied_ahead_of_the_list(self):
        hook = self._install(".claude", '[edit_guard]\nprotected_paths = ["*"]\n')
        result = self._run(hook, ".env")
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(output["permissionDecision"], "deny")

    def test_the_caution_tier_now_reaches_the_model(self):
        # It used to print to stderr on exit 0, which Claude Code writes to
        # the debug log and never shows the model.
        hook = self._install(".claude", "[skeleton]\n")
        result = self._run(hook, "package-lock.json")
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertIn("High-churn", output["additionalContext"])
        self.assertEqual(result.stderr, "")


class ConfigFormEndToEndTests(_InstalledGuard):
    def _output(self, config: str | bytes, path: str) -> dict:
        hook = self._install(".claude", "")
        data = config.encode() if isinstance(config, str) else config
        (self.destination / ".raven" / "config.toml").write_bytes(data)
        result = self._run(hook, path)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)["hookSpecificOutput"]

    def test_each_spelling_protects_the_listed_path(self):
        for name, config in FORMS.items():
            with self.subTest(name):
                output = self._output(config, "migrations/0001.py")
                self.assertEqual(output["permissionDecision"], "ask")
                self.assertIn("matches `migrations/*`", output["permissionDecisionReason"])

    def test_an_unreadable_value_asks_and_names_the_config(self):
        for name, config in {**UNREADABLE, "not UTF-8": b"\xff\n"}.items():
            with self.subTest(name):
                output = self._output(config, "src/app.py")
                self.assertEqual(output["permissionDecision"], "ask")
                self.assertIn(".raven/config.toml", output["permissionDecisionReason"])
                self.assertIn("could not be read", output["permissionDecisionReason"])

    def test_an_unreadable_value_warns_when_configured_to(self):
        config = 'edit_guard.protected_paths = 1\nedit_guard.protected_paths_decision = "warn"\n'
        output = self._output(config, "src/app.py")
        self.assertNotIn("permissionDecision", output)
        self.assertIn("could not be read", output["additionalContext"])


class EnforcementFileTests(_InstalledGuard):
    """Files that define Raven's checks ask by default, at a checkout root only."""

    GUARDED = (
        ".raven/config.toml",
        ".raven/git-hooks/pre-commit",
        ".raven/git-hooks/lib/raven_config.py",
        ".claude/settings.json",
        ".claude/settings.local.json",
        ".claude/hooks/raven-pre-bash-guard.py",
        ".claude/scripts/raven-capability-roster.py",
        ".claude/scripts/raven-tool-check.py",
        ".claude/scripts/raven-session.py",
        ".codex/config.toml",
        ".codex/hooks.json",
        ".codex/hooks/raven-pre-edit-guard.py",
        ".codex/rules/raven.rules",
        ".codex/scripts/raven-capability-roster.py",
        ".agents/hooks.json",
        ".agents/hooks/raven-agy-hook.py",
        ".agents/scripts/raven-capability-roster.py",
    )
    ORDINARY = (
        "common/.claude/hooks/raven-pre-bash-guard.py",
        "common/.raven/config.toml",
        "pkg/.claude/settings.json",
        "docs/.raven/git-hooks/pre-commit",
        ".claude/docs/raven-guardrails.md",
        ".claude/scripts/raven-skeleton.py",
        ".agents/skills/raven-commit/SKILL.md",
        ".raven/plans/plan.md",
    )

    def test_each_enforcement_file_asks_by_default(self):
        hook = self._install(".claude", "[skeleton]\n")
        for path in self.GUARDED:
            for spelled in (path, str(self.destination / path)):
                with self.subTest(path=spelled):
                    self.assertEqual(self._decision(self._run(hook, spelled)), "ask")

    def test_nested_lookalikes_and_neighbours_pass_silently(self):
        hook = self._install(".claude", "[skeleton]\n")
        for path in self.ORDINARY:
            for spelled in (path, str(self.destination / path)):
                with self.subTest(path=spelled):
                    self.assertEqual(self._run(hook, spelled).stdout, "")

    def test_case_variants_are_guarded(self):
        hook = self._install(".claude", "[skeleton]\n")
        swapped = str(self.destination).swapcase() + "/.Raven/Config.TOML"
        for path in (".RAVEN/config.toml", ".Claude/Settings.json", swapped):
            with self.subTest(path=path):
                self.assertEqual(self._decision(self._run(hook, path)), "ask")

    def test_symlinks_to_an_enforcement_file_are_guarded(self):
        hook = self._install(".claude", "[skeleton]\n")
        (self.destination / "tools").mkdir()
        (self.destination / "tools" / "guard.py").symlink_to(hook)
        adapter = self.destination / ".codex" / "hooks"
        adapter.mkdir(parents=True)
        (adapter / hook.name).symlink_to(hook)
        alias = self.destination / "alias"
        alias.symlink_to(self.destination, target_is_directory=True)
        for path in ("tools/guard.py", f".codex/hooks/{hook.name}", f"{alias}/.raven/config.toml"):
            with self.subTest(path=path):
                self.assertEqual(self._decision(self._run(hook, path)), "ask")

    def test_codex_patch_warns_about_the_guarded_file_only(self):
        hook = self._install(".codex", "[skeleton]\n")
        result = self._run_patch(hook, "src/app.py", ".raven/config.toml")
        self.assertIsNone(self._decision(result))
        context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn(".raven/config.toml", context)
        self.assertNotIn("src/app.py", context)

    def test_warn_decision_applies_to_the_built_in_list(self):
        hook = self._install(".claude", '[edit_guard]\nprotected_paths_decision = "warn"\n')
        result = self._run(hook, ".raven/config.toml")
        self.assertIsNone(self._decision(result))
        context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("built-in Raven rule", context)

    def test_linked_worktrees_of_the_project_are_guarded(self):
        hook = self._install(".claude", "[skeleton]\n")

        def git(*args: str) -> None:
            identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
            subprocess.run(
                ["git", "-C", str(self.destination), *identity, *args],
                capture_output=True,
                check=True,
            )

        git("init", "-q")
        git("commit", "-q", "--allow-empty", "--no-verify", "-m", "init")
        nested = self.destination / ".claude" / "worktrees" / "topic"
        git("worktree", "add", "-q", "--detach", str(nested))

        self.assertEqual(
            self._decision(self._run(hook, str(nested / ".raven" / "config.toml"))), "ask"
        )
        self.assertEqual(self._run(hook, str(nested / "src" / "app.py")).stdout, "")

        # A session inside the worktree runs the hook installed there.
        inner = nested / ".claude" / "hooks"
        inner.mkdir(parents=True)
        shutil.copy(HOOK, inner / HOOK.name)
        main_config = str(self.destination / ".raven" / "config.toml")
        self.assertEqual(self._decision(self._run(inner / HOOK.name, main_config)), "ask")
