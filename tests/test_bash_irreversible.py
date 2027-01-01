"""The Bash guard asks before a command that publishes or deletes something remote."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from helpers import REPO_ROOT, RavenTestCase

COMMON = REPO_ROOT / "common"
CLAUDE_GUARD = COMMON / ".claude" / "hooks" / "raven-pre-bash-guard.py"
CODEX_GUARD = COMMON / ".codex" / "hooks" / "raven-pre-bash-guard.py"
AGY_HOOK = COMMON / ".agents" / "hooks" / "raven-agy-hook.py"
AGY_GUARD = ".agents/hooks/raven-pre-bash-guard.py"

IRREVERSIBLE = (
    "npm publish",
    "npm --registry https://example.test publish",
    "npm unpublish pkg@1.0.0",
    "pnpm -r publish",
    "yarn npm publish",
    "bun publish",
    "cargo publish",
    "cargo +nightly publish",
    "cargo --color never publish",
    "uv publish",
    "poetry publish",
    "gem push pkg-1.0.0.gem",
    "mix hex.publish",
    "twine upload dist/*",
    "python3 -m twine upload dist/*",
    "gh release delete v1.0.0",
    "gh -R owner/repo release delete v1.0.0",
    "gh repo delete owner/repo --yes",
    "git push origin --delete topic",
    "git push -d origin topic",
    "git push origin :topic",
    "git -C sub push --prune origin",
    # Forms the guard already follows.
    "sh -c 'npm publish'",
    "env A=1 timeout 5 cargo publish",
    "ssh host gem push pkg.gem",
    "npm test && npm publish",
    # A dry run elsewhere on the line covers nothing.
    "npm publish --dry-run && npm publish",
)

ORDINARY = (
    "npm publish --dry-run",
    "cargo publish -n",
    "cargo publish --dry-run",
    "npm publish --help",
    "git push origin main",
    "git push origin topic:topic",
    "git push --dry-run origin --delete topic",
    "git branch -d merged",
    "npm install",
    "npm run publish-docs",
    "cargo build",
    "gem install pkg",
    "mix hex.info",
    "twine check dist/*",
    "gh release view v1.0.0",
    "gh repo view owner/repo",
    "gh pr merge 1 --rebase --delete-branch",
    "echo 'npm publish'",
    "git commit -m 'run npm publish'",
)


class IrreversibleCommandTests(RavenTestCase):
    def setUp(self):
        super().setUp()
        self.repo = Path(self.destination) / "repo"
        self.repo.mkdir()
        (self.repo / ".git").mkdir()

    def _hook(self, argv: list[str], payload: dict) -> dict:
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        result = subprocess.run(
            [sys.executable, *argv],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=False,
            cwd=self.repo,
            env=env,
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        return json.loads(result.stdout) if result.stdout else {}

    def _run(self, command: str, guard=CLAUDE_GUARD) -> dict:
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "cwd": str(self.repo),
        }
        return self._hook([str(guard)], payload).get("hookSpecificOutput", {})

    def _run_agy(self, command: str) -> dict:
        payload = {
            "hookEventName": "PreToolUse",
            "cwd": str(self.repo),
            "toolCall": {"name": "run_command", "args": {"CommandLine": command}},
        }
        return self._hook([str(AGY_HOOK), AGY_GUARD], payload)

    def _configure(self, text: str) -> None:
        (self.repo / ".raven").mkdir(exist_ok=True)
        (self.repo / ".raven" / "config.toml").write_text(text, encoding="utf-8")

    def _assert_warns(self, output: dict) -> None:
        self.assertNotIn("permissionDecision", output)
        self.assertIn("cannot be undone", output.get("additionalContext", ""))

    def test_irreversible_commands_ask_by_default(self):
        for command in IRREVERSIBLE:
            with self.subTest(command=command):
                output = self._run(command)
                self.assertEqual(output.get("permissionDecision"), "ask")
                self.assertIn("cannot be undone", output["permissionDecisionReason"])

    def test_dry_runs_and_ordinary_commands_are_silent(self):
        for command in ORDINARY:
            with self.subTest(command=command):
                self.assertEqual(self._run(command), {})

    def test_antigravity_asks_and_codex_warns(self):
        self.assertEqual(self._run_agy("npm publish")["decision"], "ask")
        self._assert_warns(self._run("npm publish", CODEX_GUARD))

    def test_warn_setting_replaces_the_prompt_with_context(self):
        self._configure('[hooks]\nirreversible_commands_decision = "warn"\n')
        self._assert_warns(self._run("npm publish"))

    def test_an_unknown_value_asks_and_names_the_setting(self):
        self._configure('[hooks]\nirreversible_commands_decision = "off"\n')
        output = self._run("npm publish")
        self.assertEqual(output.get("permissionDecision"), "ask")
        self.assertIn(".raven/config.toml", output["permissionDecisionReason"])
        self.assertIn("irreversible_commands_decision", output["permissionDecisionReason"])

    def test_a_denied_command_stays_denied(self):
        self._configure('[hooks]\nirreversible_commands_decision = "warn"\n')
        for command in (
            "npm publish && git reset --hard",
            "git push --force origin --delete topic",
            "npm publish; cat .env",
        ):
            with self.subTest(command=command):
                self.assertEqual(self._run(command).get("permissionDecision"), "deny")

    def test_a_token_file_ask_survives_a_warn_setting(self):
        self._configure('[hooks]\nirreversible_commands_decision = "warn"\n')
        output = self._run("cat .npmrc && npm publish")
        self.assertEqual(output.get("permissionDecision"), "ask")
        self.assertIn(".npmrc", output["permissionDecisionReason"])
        self.assertIn("cannot be undone", output["permissionDecisionReason"])
