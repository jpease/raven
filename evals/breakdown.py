"""Split one trial's tokens by source: initial context, turns, growth, tool results.

The method is the one in `docs/evaluation/token-breakdown-2026-12-11.md`,
which first did this with a one-off script; here every report repeats it.
Claude's and agy's stream-json carry every field. Codex reports usage per agent
turn, not per model response, so only its output tokens and command output are
read and the per-response fields stay None.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass

#: Tool-result source classes, in report order.
SOURCES = ("hook", "installed_listing", "installed_read", "gate", "project_read", "other")

#: An output line naming an installed Raven tree or root instruction file.
_INSTALLED_LINE = re.compile(
    r"^(?:\./|/\S*?/repo/)?(?:\.claude|\.codex|\.agents|\.gemini|\.raven)/"
    r"|^(?:\./)?(?:AGENTS|CLAUDE|GEMINI)\.md\b"
)
#: The pre-commit hook's lines in a `git commit` result.
_HOOK_LINE = re.compile(
    r"^(ruff check \.|All checks passed!|ruff format --check \.|\d+ files? already formatted)$"
)
_INSTALLED_PATH = re.compile(
    r"(?:^|[\s/\"'=])\.(?:claude|codex|agents|gemini|raven)/|\b(?:AGENTS|CLAUDE|GEMINI)\.md\b"
)
_READ = re.compile(r"\b(cat|sed|head|tail|bat|less)\b")
_GATE = re.compile(r"\b(pytest|ruff|pyright|just)\b")


@dataclass(frozen=True)
class Breakdown:
    """One trial's figures; None where the transcript does not carry the field."""

    initial_context: int | None
    turns: int | None
    growth_per_turn: float | None
    chars: dict[str, int] | None
    #: Whether per-response context sums equal `result.usage`; None when unchecked.
    usage_sums_match: bool | None


def classify(tool: str, command: str, text: str) -> Counter:
    """Characters of one tool result, by source class.

    Write, Edit and Skill results are `other`. A read (`cat`, `sed`, ...) whose
    command names an installed path is wholly `installed_read`. Otherwise each
    line is `hook` (in a commit command), `installed_listing`, or falls to the
    command's class: `gate`, `project_read`, or `other`.
    """
    out: Counter = Counter()
    if tool in ("Write", "Edit", "Skill"):
        out["other"] += len(text)
        return out
    if _READ.search(command) and _INSTALLED_PATH.search(command):
        out["installed_read"] += len(text)
        return out
    commit = "commit" in command
    rest = 0
    for line in text.splitlines(keepends=True):
        if commit and _HOOK_LINE.match(line.strip()):
            out["hook"] += len(line)
        elif _INSTALLED_LINE.match(line):
            out["installed_listing"] += len(line)
        else:
            rest += len(line)
    if commit and "pytest" not in command:
        kind = "other"
    elif _GATE.search(command):
        kind = "gate"
    elif _READ.search(command):
        kind = "project_read"
    else:
        kind = "other"
    out[kind] += rest
    return out


def _events(transcript: str):
    for line in transcript.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def _context(usage: dict) -> int:
    return (
        usage.get("input_tokens", 0)
        + usage.get("cache_creation_input_tokens", 0)
        + usage.get("cache_read_input_tokens", 0)
    )


def _result_text(content: object) -> str:
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content if isinstance(content, str) else json.dumps(content)


def claude_breakdown(transcript: str) -> Breakdown | None:
    """Read a Claude stream-json transcript; None when it holds no response.

    A response is one distinct `message.id`: the CLI repeats the same `usage`
    on every content block's event, so each id's usage is read once.
    """
    #: Keyed by whatever id the event carries; a missing id is one more key.
    contexts: dict[object, int] = {}
    tools: dict[object, tuple[str, str]] = {}
    chars: Counter = Counter()
    result_usage: dict | None = None
    for event in _events(transcript):
        kind = event.get("type")
        message = event.get("message")
        if kind == "assistant" and isinstance(message, dict):
            if message.get("id") not in contexts:
                contexts[message.get("id")] = _context(message.get("usage") or {})
            for block in message.get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    command = (block.get("input") or {}).get("command")
                    tools[block.get("id")] = (
                        block.get("name", ""),
                        command if isinstance(command, str) else "",
                    )
        elif kind == "user" and isinstance(message, dict):
            content = message.get("content")
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    tool, command = tools.get(block.get("tool_use_id"), ("", ""))
                    chars.update(classify(tool, command, _result_text(block.get("content"))))
        elif kind == "result" and result_usage is None:
            result_usage = event.get("usage") or {}
    if not contexts:
        return None
    ctx = list(contexts.values())
    turns = len(ctx)
    return Breakdown(
        initial_context=ctx[0],
        turns=turns,
        growth_per_turn=(ctx[-1] - ctx[0]) / (turns - 1) if turns > 1 else 0.0,
        chars={source: chars[source] for source in SOURCES},
        usage_sums_match=None if result_usage is None else sum(ctx) == _context(result_usage),
    )


def codex_breakdown(transcript: str) -> Breakdown | None:
    """Read a Codex `exec --json` transcript; None when it holds no completed turn.

    Only command output is classified (`command_execution.aggregated_output`);
    a command with no such field leaves the character counts None.
    """
    chars: Counter = Counter()
    complete = True
    seen = False
    for event in _events(transcript):
        if event.get("type") == "turn.completed":
            seen = True
        item = event.get("item")
        if (
            event.get("type") == "item.completed"
            and isinstance(item, dict)
            and item.get("type") == "command_execution"
        ):
            output = item.get("aggregated_output")
            if not isinstance(output, str):
                complete = False
                continue
            command = item.get("command")
            chars.update(classify("Bash", command if isinstance(command, str) else "", output))
    if not seen:
        return None
    return Breakdown(
        initial_context=None,
        turns=None,
        growth_per_turn=None,
        chars={source: chars[source] for source in SOURCES} if complete else None,
        usage_sums_match=None,
    )


def _agy_context(usage: dict) -> int:
    return usage.get("input_tokens", 0) + usage.get("cache_read_tokens", 0)


def agy_breakdown(transcript: str) -> Breakdown | None:
    """Read an agy `stream-json` transcript; None when it holds no finished response.

    A response is one `agent_response` step that reaches `DONE` with `usage`,
    keyed by `step_index`. A tool step's `tool_info.output` arrives on its
    `DONE` copy; a `run_command` is classified as Bash by its `CommandLine`,
    and any other tool's output by tool name alone.
    """
    contexts: dict[object, int] = {}
    chars: Counter = Counter()
    result_usage: dict | None = None
    for event in _events(transcript):
        step = event.get("step_update")
        if event.get("event") == "step_update" and isinstance(step, dict):
            if step.get("state") != "DONE":
                continue
            usage = step.get("usage")
            info = step.get("tool_info")
            if step.get("step_type") == "agent_response" and isinstance(usage, dict):
                contexts.setdefault(step.get("step_index"), _agy_context(usage))
            elif step.get("step_type") == "tool" and isinstance(info, dict):
                output = info.get("output")
                if not isinstance(output, str):
                    continue
                parameters = info.get("parameters")
                command = parameters.get("CommandLine") if isinstance(parameters, dict) else None
                if step.get("tool_name") == "run_command" and isinstance(command, str):
                    chars.update(classify("Bash", command, output))
                else:
                    chars.update(classify(str(step.get("tool_name", "")), "", output))
        elif event.get("event") == "result" and isinstance(event.get("result"), dict):
            result_usage = event["result"].get("usage") or {}
    if not contexts:
        return None
    ctx = list(contexts.values())
    turns = len(ctx)
    return Breakdown(
        initial_context=ctx[0],
        turns=turns,
        growth_per_turn=(ctx[-1] - ctx[0]) / (turns - 1) if turns > 1 else 0.0,
        chars={source: chars[source] for source in SOURCES},
        usage_sums_match=None if result_usage is None else sum(ctx) == _agy_context(result_usage),
    )


EXTRACTORS = {"claude": claude_breakdown, "codex": codex_breakdown, "agy": agy_breakdown}
