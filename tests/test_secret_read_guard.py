"""The Read secret guard: the 21 `Read()` deny rules, moved into a hook (#260)."""

from __future__ import annotations

import json
import subprocess
import sys

from helpers import REPO_ROOT, RavenTestCase, load_script_module

HOOK = REPO_ROOT / "common" / ".claude" / "hooks" / "raven-pre-read-secret-guard.py"
SECRETS_LIB = REPO_ROOT / "common" / ".raven" / "git-hooks" / "lib" / "raven_secrets.py"
AGY_HOOK = REPO_ROOT / "common" / ".agents" / "hooks" / "raven-agy-hook.py"


def _module():
    return load_script_module("raven_secrets", SECRETS_LIB)


class MatchTests(RavenTestCase):
    def test_every_ported_rule_still_matches_something(self):
        module = _module()
        cases = {
            "*.pem": "certs/server.pem",
            "*.key": "certs/server.key",
            "*.p12": "bundle.p12",
            "*.pfx": "bundle.pfx",
            "*.crt": "ca.crt",
            "*.cer": "ca.cer",
            ".env": ".env",
            ".env.*": ".env.production",
            ".envrc": ".envrc",
            "secrets.*": "secrets.yaml",
            "credentials.*": "credentials.json",
        }
        for rule, path in cases.items():
            with self.subTest(rule=rule):
                self.assertEqual(module.matches(path), rule)

    def test_ssh_keys_and_credential_dotfiles_are_covered(self):
        module = _module()
        for path in (
            "id_rsa",
            "id_ed25519",
            "id_ecdsa",
            "home/.ssh/id_rsa",
            "ID_RSA",
            ".netrc",
            ".git-credentials",
            ".pypirc",
        ):
            with self.subTest(path=path):
                self.assertIsNotNone(module.matches(path))

    def test_public_keys_stay_readable(self):
        module = _module()
        for path in ("id_rsa.pub", "home/.ssh/id_ed25519.pub", "ID_RSA.PUB"):
            with self.subTest(path=path):
                self.assertIsNone(module.matches(path))

    def test_npmrc_is_a_token_file_not_a_hard_deny(self):
        module = _module()
        self.assertIsNone(module.matches(".npmrc"))
        self.assertTrue(module.is_token_file("pkg/.npmrc"))
        self.assertFalse(module.is_token_file("pkg/foo.npmrc"))

    def test_depth_is_still_covered(self):
        # The whole point of the gitignore-style rules being kept: a nested
        # .env was covered without a `**/` entry, and still is.
        self.assertEqual(_module().matches("packages/api/.env"), ".env")

    def test_container_directories_are_covered(self):
        module = _module()
        self.assertEqual(module.matches("secrets/deploy.yaml"), "secrets/**")
        self.assertEqual(module.matches("app/credentials/aws.json"), "credentials/**")

    def test_only_the_named_example_files_are_exempt(self):
        # Listing the templates rather than the secret-bearing variants keeps an
        # unlisted variant covered (#558).
        module = _module()
        for path in (".env.example", "packages/api/.env.sample", ".ENV.TEMPLATE"):
            with self.subTest(path=path):
                self.assertIsNone(module.matches(path))
        for path, rule in (
            (".env.prod", ".env.*"),
            (".env.example.local", ".env.*"),
            ("secrets/.env.example", "secrets/**"),
        ):
            with self.subTest(path=path):
                self.assertEqual(module.matches(path), rule)

    def test_case_and_windows_name_aliases_are_covered(self):
        # macOS and Windows filesystems are case-insensitive, and Windows
        # drops trailing dots and spaces, so these all open the secret (#390).
        module = _module()
        cases = {
            ".ENV": ".env",
            ".Env.local": ".env.*",
            "SERVER.PEM": "*.pem",
            "CREDENTIALS": "credentials",
            ".env ": ".env",
            ".env.": ".env",
            "Secrets/x.yml": "secrets/**",
            "app/CREDENTIAL /x.json": "credential/**",
        }
        for path, rule in cases.items():
            with self.subTest(path=path):
                self.assertEqual(module.matches(path), rule)

    def test_ordinary_paths_pass(self):
        module = _module()
        for path in ("README.md", "src/app.py", "certs/README.md", "environment.py", "keyboard.ts"):
            with self.subTest(path=path):
                self.assertIsNone(module.matches(path))


class TargetPathTests(RavenTestCase):
    def test_target_path_reads_file_path_or_path(self):
        target = load_script_module("raven_pre_read_secret_guard", HOOK)._target_path
        self.assertEqual(target({"tool_name": "Read", "tool_input": {"file_path": "a"}}), "a")
        self.assertEqual(target({"tool_name": "Read", "tool_input": {"path": "b"}}), "b")
        self.assertIsNone(target({"tool_name": "Read", "tool_input": "x"}))


# raven-hygiene: allow -- tests for the retired Gemini CLI adapter
class EndToEndTests(RavenTestCase):
    def _run(self, file_path: str, cwd: str | None = None) -> str:
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Read",
            "tool_input": {"file_path": file_path},
            "cwd": cwd or str(self.destination),
        }
        result = subprocess.run(
            [sys.executable, str(HOOK)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def _run_agy(self, file_path: str) -> dict:
        """The guard as `.agents/hooks.json` runs it: through the agy translator."""
        payload = {
            "hookEventName": "PreToolUse",
            "cwd": str(self.destination),
            "toolCall": {"name": "read_file", "args": {"Path": file_path}},
        }
        result = subprocess.run(
            [sys.executable, str(AGY_HOOK), ".agents/hooks/raven-pre-read-secret-guard.py"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def _write_config(self, text: str) -> None:
        (self.destination / ".raven").mkdir(exist_ok=True)
        (self.destination / ".raven" / "config.toml").write_text(text, encoding="utf-8")

    def test_npmrc_decision_reads_dotted_and_quoted_spellings(self):
        for text in (
            'edit_guard.protected_paths_decision = "warn"\n',
            '["edit_guard"]\nprotected_paths_decision = "warn"\n',
        ):
            with self.subTest(text):
                self._write_config(text)
                output = json.loads(self._run(".npmrc"))["hookSpecificOutput"]
                self.assertNotIn("permissionDecision", output)

    def test_npmrc_asks_by_default_and_warns_when_configured(self):
        ask = json.loads(self._run(".npmrc"))["hookSpecificOutput"]
        self.assertEqual(ask["permissionDecision"], "ask")
        self._write_config('[edit_guard]\nprotected_paths_decision = "warn"\n')
        warn = json.loads(self._run(".npmrc"))["hookSpecificOutput"]
        self.assertNotIn("permissionDecision", warn)
        self.assertIn("additionalContext", warn)

    def test_npmrc_is_silent_when_the_guard_is_off(self):
        self._write_config("[hooks]\nblock_secret_reads = false\n")
        self.assertEqual(self._run(".npmrc"), "")

    def test_agy_read_file_of_a_secret_is_denied_with_the_rule_named(self):
        for path in (".env", "secrets/api.key"):
            with self.subTest(path=path):
                output = self._run_agy(path)
                self.assertEqual(output["decision"], "deny")
                self.assertIn("`", output["reason"])

    def test_agy_ordinary_read_is_silent(self):
        self.assertEqual(self._run_agy("src/app.py"), {})

    def test_deny_reasons_do_not_teach_a_bypass(self):
        claude = json.loads(self._run(".env"))["hookSpecificOutput"]["permissionDecisionReason"]
        agy = self._run_agy(".env")["reason"]
        for reason in (claude, agy):
            self.assertNotIn("does not tool-Read", reason)
            self.assertIn("tell the user", reason)
            self.assertIn("do not read it through another tool or command", reason)

    def test_block_secret_reads_outside_hooks_table_is_ignored(self):
        self._write_config("[other]\nblock_secret_reads = false\n")
        self.assertNotEqual(self._run(".env"), "")

    def test_trailing_comment_still_disables(self):
        self._write_config("[hooks]\nblock_secret_reads = false  # note\n")
        self.assertEqual(self._run(".env"), "")

    def test_quoted_false_does_not_disable(self):
        self._write_config('[hooks]\nblock_secret_reads = "false"\n')
        self.assertNotEqual(self._run(".env"), "")

    def test_unreadable_config_fails_closed(self):
        (self.destination / ".raven").mkdir(exist_ok=True)
        (self.destination / ".raven" / "config.toml").write_bytes(
            b"[hooks]\nblock_secret_reads = false\n\xff\xfe"
        )
        self.assertNotEqual(self._run(".env"), "")

    def test_dotdot_path_is_denied(self):
        self.assertNotEqual(self._run("src/../.env"), "")

    def test_a_secret_read_is_denied_with_the_rule_named(self):
        output = json.loads(self._run(".env"))["hookSpecificOutput"]
        self.assertEqual(output["permissionDecision"], "deny")
        self.assertIn("`.env`", output["permissionDecisionReason"])

    def test_an_ordinary_read_is_silent(self):
        self.assertEqual(self._run("src/app.py"), "")

    def test_config_can_turn_it_off(self):
        (self.destination / ".raven").mkdir(exist_ok=True)
        (self.destination / ".raven" / "config.toml").write_text(
            "[hooks]\nblock_secret_reads = false\n", encoding="utf-8"
        )
        self.assertEqual(self._run(".env"), "")

    def test_config_absent_defaults_to_enabled(self):
        self.assertNotEqual(self._run(".env"), "")

    def test_malformed_payload_is_silent(self):
        result = subprocess.run(
            [sys.executable, str(HOOK)],
            input="not json",
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")


class SettingsParityTests(RavenTestCase):
    def test_no_read_deny_rules_remain_in_shipped_settings(self):
        # A deny rule takes no exception, so it would override the hook's
        # source-module exemption and `block_secret_reads` (#554).
        settings = json.loads(
            (REPO_ROOT / "common" / ".claude" / "settings.json").read_text(encoding="utf-8")
        )
        offenders = [r for r in settings["permissions"]["deny"] if r.startswith("Read(")]
        self.assertEqual(offenders, [])

    def test_the_hook_is_wired_on_the_read_matcher(self):
        settings = json.loads(
            (REPO_ROOT / "common" / ".claude" / "settings.json").read_text(encoding="utf-8")
        )
        commands = [
            hook["command"]
            for group in settings["hooks"]["PreToolUse"]
            if group.get("matcher") == "Read"
            for hook in group["hooks"]
        ]
        self.assertTrue(
            any("raven-pre-read-secret-guard.py" in c for c in commands),
            commands,
        )

    def test_the_hook_is_wired_on_agy_read_file(self):
        wiring = json.loads(
            (REPO_ROOT / "common" / ".agents" / "hooks.json").read_text(encoding="utf-8")
        )
        groups = wiring["raven-pre-read-secret-guard"]["PreToolUse"]
        self.assertEqual([g["matcher"] for g in groups], ["read_file"])
        self.assertIn("raven-pre-read-secret-guard.py", groups[0]["hooks"][0]["command"])
