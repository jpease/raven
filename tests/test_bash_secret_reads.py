"""The Bash guard refuses a command that prints a secret-bearing file (#558)."""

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

DENIED = (
    "cat .env",
    "head packages/api/.env",
    "tail -n 5 .env.production",
    "cat README.md .env",
    "cat < .env",
    "base64 -i .env",
    "dd if=.env",
    "diff .env .env.example",
    "cat .env*",
    "cat certs/*",
    "cat \\\n  .env",
    "ls # list \\\ncat .env",
    # A search or script argument comes before the file, unless an option gives it.
    "grep KEY .env",
    "grep -rnA 3 KEY .env",
    "grep -e KEY .env",
    "grep --regexp=KEY .env",
    "rg KEY .env",
    "rg KEY -g .env",
    "grep -r KEY --include=.env .",
    "sed -n 1,5p .env",
    "sed -n -e 1p .env",
    "awk -F= '{print $1}' .env",
    "jq --arg a b .key credentials.json",
    "jq . < credentials.json",
    "yq eval .key secrets.yaml",
    # Directory changes.
    "cd packages/api && cat .env",
    "cd secrets && cat prod.json",
    "cd secrets; cd nested; cat prod.json",
    "(cd secrets && cat prod.json)",
    # Wrappers and nested commands the guard already follows.
    "sudo cat .env",
    "env A=1 timeout 5 cat .env",
    "rtk read .env",
    "bash -c 'cat .env'",
    "cd secrets && sh -c 'cat prod.json'",
    "ssh host cat /srv/app/.env",
    "docker exec web cat .env",
    "find . -maxdepth 1 -exec cat .env ;",
    "if true; then cat .env; fi",
    # A substitution prints when echo or printf shows its result.
    "echo $(cat .env)",
    'echo "$(cat .env)"',
    "printf '%s' `cat .env`",
    "cat <(cat .env)",
)

ALLOWED = (
    # Naming the path without printing the file.
    "ls -la .env",
    "test -f .env",
    "wc -l .env",
    "git diff -- pkg/secrets.py",
    "git add pkg/secrets.py",
    "chmod 600 .env",
    "cp .env.example .env",
    "cat .env.example > .env",
    "cat >> .env <<'EOF'\nKEY=value\nEOF",
    "git commit -m 'stop cat .env from working'",
    "echo 'run cat .env'",
    # Loading the file into a program.
    "source .env && npm start",
    "set -a; . ./.env; set +a",
    "docker run --env-file .env web",
    "export $(grep -v '^#' .env | xargs)",
    "KEY=$(grep KEY .env | cut -d= -f2) npm test",
    # Answering yes or no, a count, or a file name.
    "grep -q '^KEY=' .env",
    "grep -c KEY .env",
    "grep -rl KEY .env",
    "rg --files-with-matches KEY .env",
    "diff -q .env .env.example",
    "sed -i.bak s/a/b/ .env",
    # The secret-looking word is the pattern, the script or an option value.
    "grep .env README.md",
    "grep -rn secrets .",
    "grep -A 3 secrets README.md",
    "grep -rnA 3 secrets .",
    "rg credentials src",
    "rg --glob '!.env' KEY",
    "jq .env package.json",
    "yq eval .env config.yml",
    "sed s/.env/x/ README.md",
    "while read secret; do echo hi; done",
    # Recursive searches.
    "grep -rn KEY .",
    "rg KEY",
    "grep -n KEY *",
    # Example files, public keys and committed modules.
    "cat .env.example",
    "cat packages/api/.env.sample",
    "head .env.template",
    "cat id_rsa.pub",
    "cat pkg/secrets.py",
    # A directory change ends with its subshell, and `..` leaves the directory.
    "(cd secrets && ls); cat README.md",
    "cd secrets && cat ../README.md",
)


class BashSecretReadTests(RavenTestCase):
    def setUp(self):
        super().setUp()
        self.repo = Path(self.destination) / "repo"
        files = (
            ".env",
            "README.md",
            "certs/server.key",
            "packages/api/.env",
            "pkg/secrets.py",
            "secrets/prod.json",
        )
        for name in files:
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("KEY=fake\n", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True, env=env)

    def _hook(self, argv: list[str], payload: dict, project: Path | None) -> dict:
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        if project is not None:
            env["CLAUDE_PROJECT_DIR"] = str(project)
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

    def _run(self, command: str, guard=CLAUDE_GUARD, cwd=None, project=None) -> dict:
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "cwd": str(cwd or self.repo),
        }
        return self._hook([str(guard)], payload, project).get("hookSpecificOutput", {})

    def _run_agy(self, command: str) -> dict:
        payload = {
            "hookEventName": "PreToolUse",
            "cwd": str(self.repo),
            "toolCall": {"name": "run_command", "args": {"CommandLine": command}},
        }
        return self._hook([str(AGY_HOOK), AGY_GUARD], payload, None)

    def _configure(self, text: str) -> None:
        (self.repo / ".raven").mkdir(exist_ok=True)
        (self.repo / ".raven" / "config.toml").write_text(text, encoding="utf-8")

    def test_printing_a_secret_file_is_denied(self):
        for command in DENIED:
            with self.subTest(command=command):
                output = self._run(command)
                self.assertEqual(output.get("permissionDecision"), "deny")
                self.assertIn("secret-file rule", output["permissionDecisionReason"])

    def test_ordinary_commands_are_silent(self):
        for command in ALLOWED:
            with self.subTest(command=command):
                self.assertEqual(self._run(command), {})

    def test_every_host_denies(self):
        self.assertEqual(self._run("cat .env", CODEX_GUARD)["permissionDecision"], "deny")
        self.assertEqual(self._run_agy("cat .env")["decision"], "deny")

    def test_a_session_already_inside_a_secrets_directory_is_covered(self):
        output = self._run("cat prod.json", cwd=self.repo / "secrets", project=self.repo)
        self.assertEqual(output.get("permissionDecision"), "deny")

    def test_a_checkout_under_a_secret_named_parent_stays_usable(self):
        project = self.repo / "secrets"
        self.assertEqual(self._run("cat README.md", cwd=project, project=project), {})

    def test_npmrc_follows_the_configured_decision(self):
        self.assertEqual(self._run("cat .npmrc")["permissionDecision"], "ask")
        self.assertEqual(self._run_agy("cat .npmrc")["decision"], "ask")
        # Codex has no `ask`.
        codex = self._run("cat .npmrc", CODEX_GUARD)
        self.assertNotIn("permissionDecision", codex)
        self.assertIn(".npmrc", codex["additionalContext"])
        self._configure('[edit_guard]\nprotected_paths_decision = "warn"\n')
        warned = self._run("cat .npmrc")
        self.assertNotIn("permissionDecision", warned)
        self.assertIn(".npmrc", warned["additionalContext"])

    def test_a_denied_file_outranks_a_token_file(self):
        self.assertEqual(self._run("cat .npmrc .env")["permissionDecision"], "deny")

    def test_config_turns_off_only_the_secret_check(self):
        self._configure("[hooks]\nblock_secret_reads = false\n")
        self.assertEqual(self._run("cat .env"), {})
        self.assertEqual(self._run("cat .npmrc"), {})
        self.assertEqual(self._run("git reset --hard")["permissionDecision"], "deny")

    def test_an_ignored_module_with_a_secret_name_is_denied(self):
        (self.repo / ".gitignore").write_text("pkg/secrets.py\n", encoding="utf-8")
        self.assertEqual(self._run("cat pkg/secrets.py").get("permissionDecision"), "deny")
