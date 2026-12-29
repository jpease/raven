"""How the Bash guard reads a command's lines: continuations and comments (#561)."""

from __future__ import annotations

import json
import subprocess
import sys

from helpers import REPO_ROOT, RavenTestCase

COMMON = REPO_ROOT / "common"
AGY = [
    str(COMMON / ".agents" / "hooks" / "raven-agy-hook.py"),
    ".agents/hooks/raven-pre-bash-guard.py",
]

DENIED = (
    "git reset \\\n  --hard",
    "rm \\\n  -rf ~",
    "kubectl \\\n  delete pod x",
    "git \\\n  -C /srv/repo \\\n  reset \\\n  --hard",
    "git re\\\nset --hard",
    "bash -c 'git reset \\\n  --hard'",
    # Neither a comment nor an escaped backslash continues, so the next line runs.
    "# note \\\nrm -rf ~",
    "ls # note \\\nrm -rf ~",
    "echo a\\\\\nrm -rf ~",
    # A line that does not continue ahead of one that does.
    "# note \\\ngit reset \\\n  --hard",
    "echo a\\\\\ngit reset \\\n  --hard",
    "echo '#' \\\n  && git reset \\\n  --hard",
    # The heredoc body starts after the whole continued line.
    "cat <<EOF \\\n  && git reset --hard\nbody\nEOF",
    "bash <<EOF\ngit reset \\\n  --hard\nEOF",
    # `#` starts a comment only at the start of a word.
    "echo a#b; git reset --hard",
    "git checkout fix#5 && git reset --hard",
    "curl https://example.com/#top; git reset --hard",
    "echo \\#; git reset --hard",
    "echo '# x'; git reset --hard",
)

ALLOWED = (
    "docker run \\\n  --rm \\\n  -v a:b \\\n  image",
    "git log \\\n  --oneline",
    "ls # git reset --hard",
    "# git reset \\\n# --hard",
    "true;# git reset --hard",
    "git commit \\\n  -m 'explain git reset --hard'",
    "python3 - <<'EOF'\ngit reset \\\n  --hard\nEOF",
    # A body line ending in a backslash does not swallow the delimiter.
    "cat > notes.md <<'EOF'\ngit reset --hard \\\nEOF\nls",
)


class BashGuardLineTests(RavenTestCase):
    def _decision(self, argv: list[str], payload: dict) -> str | None:
        result = subprocess.run(
            [sys.executable, *argv],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        output = json.loads(result.stdout) if result.stdout else {}
        return output.get("decision") or output.get("hookSpecificOutput", {}).get(
            "permissionDecision"
        )

    def _every_host(self, command: str) -> dict[str, str | None]:
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": command},
        }
        agy = {
            "hookEventName": "PreToolUse",
            "toolCall": {"name": "run_command", "args": {"CommandLine": command}},
        }
        guard = "hooks/raven-pre-bash-guard.py"
        return {
            "claude": self._decision([str(COMMON / ".claude" / guard)], payload),
            "codex": self._decision([str(COMMON / ".codex" / guard)], payload),
            "agy": self._decision(AGY, agy),
        }

    def test_a_destructive_command_is_denied_however_its_lines_break(self):
        for command in DENIED:
            with self.subTest(command=command):
                self.assertEqual(set(self._every_host(command).values()), {"deny"})

    def test_ordinary_commands_and_data_stay_allowed(self):
        for command in ALLOWED:
            with self.subTest(command=command):
                self.assertEqual(set(self._every_host(command).values()), {None})
