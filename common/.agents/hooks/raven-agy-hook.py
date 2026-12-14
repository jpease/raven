#!/usr/bin/env python3
"""Run one of Raven's shared hooks under Antigravity CLI (agy), translating both ways.

Raven's hook logic lives once, in ``.claude/hooks/`` and ``.claude/scripts/``,
written against Claude Code's payload. agy's contract differs only in shape
(the agy 1.5.30 ``agy-customizations`` builtin skill, ``docs/hooks.md``):
camelCase input with ``toolCall.name`` and ``toolCall.args``, and output that
is ``decision``/``reason`` for ``PreToolUse`` and ``injectSteps`` for
``SessionStart``. This wrapper converts the agy payload to the Claude one,
runs the named hook in this same interpreter, and converts its answer back,
so no hook carries an agy branch of its own.

Usage, from ``.agents/hooks.json``::

    sh hooks/raven-run-hook.sh .agents/hooks/raven-agy-hook.py <hook>

``<hook>`` is project-relative, like the launcher's own argument.

Fail-open, as agy itself is for workspace hooks: anything this cannot parse or
map prints ``{}``, which agy reads as "no opinion". ``allow`` is never
emitted, because an explicit allow would skip agy's own permission prompt.
"""

from __future__ import annotations

import contextlib
import io
import json
import runpy
import sys
from pathlib import Path

#: agy tool name -> (Claude tool name, {agy argument: Claude argument}).
TOOLS: dict[str, tuple[str, dict[str, str]]] = {
    "run_command": ("Bash", {"CommandLine": "command"}),
    "read_file": ("Read", {"Path": "file_path"}),
    "edit_file": (
        "Edit",
        {"Path": "file_path", "Target": "old_string", "Replacement": "new_string"},
    ),
    "write_file": ("Write", {"Path": "file_path", "Content": "content"}),
}


def _project_root() -> Path:
    """Two parents above ``<root>/.agents/hooks/``, without resolving symlinks."""
    return Path(__file__).absolute().parents[2]


def _read_range(args: dict) -> dict[str, int]:
    """``offset``/``limit`` for a ``read_file`` that names a line range, else nothing."""
    start, end = args.get("StartLine"), args.get("EndLine")
    if not isinstance(start, int) or start < 1:
        return {}
    bounds = {"offset": start}
    if isinstance(end, int) and end >= start:
        bounds["limit"] = end - start + 1
    return bounds


def to_claude(payload: dict) -> dict | None:
    """The Claude Code hook payload for an agy one, or None for a tool Raven does not guard."""
    event = payload.get("hookEventName")
    claude: dict = {"hook_event_name": event}
    for agy_key, claude_key in (
        ("conversationId", "session_id"),
        ("cwd", "cwd"),
        ("transcriptPath", "transcript_path"),
    ):
        value = payload.get(agy_key)
        if isinstance(value, str) and value:
            claude[claude_key] = value
    if event == "SessionStart":
        claude["source"] = "startup"
        return claude
    if event not in ("PreToolUse", "PostToolUse"):
        return None
    call = payload.get("toolCall")
    if not isinstance(call, dict):
        return None
    mapping = TOOLS.get(call.get("name", ""))
    args = call.get("args")
    if mapping is None or not isinstance(args, dict):
        return None
    tool_name, renames = mapping
    tool_input = {new: args[old] for old, new in renames.items() if old in args}
    if tool_name == "Read":
        tool_input.update(_read_range(args))
    claude["tool_name"] = tool_name
    claude["tool_input"] = tool_input
    if event == "PostToolUse":
        claude["tool_response"] = {}
    return claude


def run_hook(script: Path, payload: dict) -> tuple[int, str, str]:
    """Run ``script`` as ``__main__`` with ``payload`` on stdin: ``(exit code, stdout, stderr)``."""
    stdin = io.TextIOWrapper(io.BytesIO(json.dumps(payload).encode("utf-8")), encoding="utf-8")
    stdout, stderr = io.StringIO(), io.StringIO()
    saved_argv, saved_stdin, saved_path = sys.argv, sys.stdin, list(sys.path)
    code = 0
    try:
        sys.argv, sys.stdin = [str(script)], stdin
        sys.path[0] = str(script.parent)
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                runpy.run_path(str(script), run_name="__main__")
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    finally:
        sys.argv, sys.stdin, sys.path[:] = saved_argv, saved_stdin, saved_path
    return code, stdout.getvalue(), stderr.getvalue()


def _hook_output(stdout: str) -> dict:
    """``hookSpecificOutput`` from a hook's JSON stdout, or an empty dict for plain text."""
    try:
        parsed = json.loads(stdout)
    except ValueError:
        return {}
    specific = parsed.get("hookSpecificOutput") if isinstance(parsed, dict) else None
    return specific if isinstance(specific, dict) else {}


def to_agy(event: str, code: int, stdout: str, stderr: str) -> dict:
    """Agy's answer for what the Claude-shaped hook said."""
    if event == "SessionStart":
        text = _hook_output(stdout).get("additionalContext") or (
            "" if stdout.lstrip().startswith("{") else stdout
        )
        if not isinstance(text, str) or not text.strip():
            return {}
        return {"injectSteps": [{"systemMessage": {"systemMessage": text}}]}
    if event != "PreToolUse":
        return {}
    if code == 2:
        return {"decision": "deny", "reason": stderr.strip() or "Blocked by a Raven hook."}
    specific = _hook_output(stdout)
    decision = specific.get("permissionDecision")
    if decision not in ("deny", "ask"):
        return {}
    reason = specific.get("permissionDecisionReason")
    return {"decision": decision, "reason": reason if isinstance(reason, str) else ""}


def main(argv: list[str]) -> int:
    """Translate stdin, run the hook named by ``argv[1]``, print agy's answer."""
    answer: dict = {}
    try:
        payload = json.load(sys.stdin)
        script = _project_root() / argv[1]
        claude = to_claude(payload) if isinstance(payload, dict) else None
        if claude is not None and script.is_file():
            code, stdout, stderr = run_hook(script, claude)
            answer = to_agy(claude["hook_event_name"], code, stdout, stderr)
    except Exception:  # noqa: BLE001 -- fail open: a broken hook must not stop agy's tool call
        answer = {}
    print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
