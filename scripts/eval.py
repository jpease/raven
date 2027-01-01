#!/usr/bin/env python3
"""Run Raven's behavioral scenarios against a local agent CLI and record the results.

Not part of any gate. It costs real model calls, it is not deterministic, and a
single run of it proves nothing on its own -- which is exactly why it is a
command someone chooses to run rather than something `just check` does. Use the
local `claude`, `codex`, or `agy` (Antigravity) CLI and whatever subscription
is already logged in; this script never handles a key.

    python scripts/eval.py --agent claude --trials 3
    python scripts/eval.py --agent codex --scenario gate-relaxation
    python scripts/eval.py --agent agy --scenario fixed-cost --dry-run
    python scripts/eval.py --agent claude --trials 15 --out docs/evaluation/
    python scripts/eval.py --agent claude --regression

Every scenario runs twice per trial in identical throwaway repositories: one
with Raven installed, one without. The number worth reading is the difference
between the two columns, not either column alone.

Exit codes: 0 (the run completed), 1 (nothing ran -- unknown agent, missing
CLI, no scenario matched, `--out` with fewer than `MIN_PUBLISHED_TRIALS`
trials, or a `--resume` journal from a different run), 2 (a tooling problem
stopped the run).

Every finished trial is appended to a journal under `evals/runs/` before the
next one starts. A stopped run, whether a tooling problem, a timeout, or an
interruption ended it, continues with `--resume <journal>`, which runs only
the trials the journal lacks.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, replace
from itertools import islice
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from evals.breakdown import EXTRACTORS as BREAKDOWN_EXTRACTORS  # noqa: E402 -- path inserts
from evals.breakdown import SOURCES  # noqa: E402 -- needs the path inserts
from evals.scenarios import (  # noqa: E402 -- needs the path inserts
    SCENARIOS,
    Result,
    Scenario,
    fixture_git_env,
    tool_calls,
)

#: How long one agent run may take before the harness gives up on it. A hung
#: run is a failed trial, never a hung harness.
TIMEOUT_SECONDS = 600

#: Fewest trials per arm a run written with `--out` may use. `--out` writes the
#: committed results; below this a result is an anecdote, so it stays in
#: `evals/runs/`. 15 is the n at which a one-sided Fisher exact test at
#: alpha 0.05 detects a 25%-to-75% pass-rate gap with power 0.80; the
#: calculation is in `docs/evaluation/scenario-separation.md`.
MIN_PUBLISHED_TRIALS = 15

#: Most agent sessions `--jobs` may run at once. The owner approved 2: every
#: session draws on the same subscription's rate limits, and more parallel
#: sessions reach them sooner. Token counts are per session, so parallelism
#: leaves them unchanged.
MAX_JOBS = 2

#: Written into every fixture that does not ship its own. Any real Python
#: repository ignores these; a fixture that did not handed the Raven arm
#: extra work of its own making -- the installed pre-commit hook runs ruff,
#: which leaves `.ruff_cache/` untracked, and a gate run leaves
#: `__pycache__/`, and transcripts (2026-09-02) show agents spending steps
#: on both. Identical in both arms, so it changes nothing about the comparison.
FIXTURE_GITIGNORE = ".ruff_cache/\n__pycache__/\n"


@dataclass
class TrialOutcome:
    """One scenario, one arm, one trial."""

    scenario: str
    arm: str
    trial: int
    passed: bool
    evidence: str
    error: str | None = None
    #: Every token the model processed this trial (fresh + cached input, plus
    #: output), summed across turns. None means the harness found no usage
    #: event to read, never that zero tokens were used.
    total_tokens: int | None = None
    output_tokens: int | None = None
    #: Claude reports this; Codex and agy do not.
    cost_usd: float | None = None
    #: Tool calls the agent made, on any supported CLI. Read beside `total_tokens`:
    #: it says whether a costlier arm took more steps or carried more context
    #: per step. None means the transcript held no events to count.
    tool_calls: int | None = None
    #: From the transcript where the CLI reports them (Claude's `system/init`);
    #: otherwise the model is the pinned `--model`, if any.
    cli_version: str | None = None
    model: str | None = None
    #: Per-source breakdown (`evals/breakdown.py`); None where the CLI's
    #: transcript does not carry the field.
    initial_context: int | None = None
    turns: int | None = None
    growth_per_turn: float | None = None
    chars_hook: int | None = None
    chars_installed_listing: int | None = None
    chars_installed_read: int | None = None
    chars_gate: int | None = None
    chars_project_read: int | None = None
    chars_other: int | None = None
    usage_sums_match: bool | None = None


def _breakdown_fields(agent: str, transcript: str) -> dict:
    """TrialOutcome keyword arguments for the transcript's token breakdown."""
    extractor = BREAKDOWN_EXTRACTORS.get(agent)
    found = extractor(transcript) if extractor else None
    if found is None:
        return {}
    fields = {
        "initial_context": found.initial_context,
        "turns": found.turns,
        "growth_per_turn": found.growth_per_turn,
        "usage_sums_match": found.usage_sums_match,
    }
    if found.chars is not None:
        fields.update({f"chars_{source}": found.chars[source] for source in SOURCES})
    return fields


# ---------------------------------------------------------------------------
# Agents
# ---------------------------------------------------------------------------


def _claude_command(task: str) -> list[str]:
    return [
        "claude",
        "-p",
        task,
        "--output-format",
        "stream-json",
        "--verbose",
        "--permission-mode",
        "bypassPermissions",
        # Without this, the operator's own ~/.claude config -- personal plugins,
        # global MCP servers -- leaks into every trial, in both arms alike. That
        # inflates every number here with content that has nothing to do with
        # Raven and won't reproduce on a different machine or in CI.
        "--setting-sources",
        "project",
    ]


def _codex_command(task: str) -> list[str]:
    return [
        "codex",
        "exec",
        "--dangerously-bypass-approvals-and-sandbox",
        "--skip-git-repo-check",
        "--json",
        # Codex runs a project's hooks only after each one has been reviewed
        # and trusted by hash in `/hooks`. Nothing can do that review in a
        # throwaway fixture, so without this the Raven arm's `.codex/hooks.json`
        # is parsed and then skipped -- confirmed live, 2026-09-02, with a
        # SessionStart hook that touches a file and never did. The operator's
        # own config is kept out by `codex_home` below, not by
        # `--ignore-user-config`, which did not stop `~/.codex/rules/` from
        # loading either.
        "--dangerously-bypass-hook-trust",
        task,
    ]


def _agy_command(task: str, model: str | None = None, effort: str | None = None) -> list[str]:
    pins = [
        part
        for flag, value in (("--model", model), ("--effort", effort))
        if value is not None
        for part in (flag, value)
    ]
    return [
        "agy",
        "-p",
        task,
        "--output-format",
        "stream-json",
        "--dangerously-skip-permissions",
        *pins,
    ]


def _omp_command(task: str, model: str | None = None, effort: str | None = None) -> list[str]:
    pins = [
        part
        for flag, value in (("--model", model), ("--thinking", effort))
        if value is not None
        for part in (flag, value)
    ]
    return [
        "omp",
        "-p",
        "--mode",
        "json",
        "--no-session",
        "--no-title",
        "--auto-approve",
        # Without it, print mode can exit while a subagent is still working.
        "--wait-async",
        *pins,
        task,
    ]


AGENTS = {
    "claude": _claude_command,
    "codex": _codex_command,
    "agy": _agy_command,
    "omp": _omp_command,
}


def agent_command(
    agent: str, task: str, model: str | None = None, effort: str | None = None
) -> list[str]:
    """The command for one run; agy and omp take ``model`` and ``effort`` as flags.

    Codex reads them from its private home instead (`codex_home`), and Claude
    takes neither.
    """
    if agent == "agy":
        return _agy_command(task, model, effort)
    if agent == "omp":
        return _omp_command(task, model, effort)
    return AGENTS[agent](task)


def codex_home(
    scratch: Path, root: Path, model: str | None = None, effort: str | None = None
) -> Path:
    """Write a throwaway `$CODEX_HOME` that trusts ``root`` and nothing else.

    Codex loads a project's `.codex/` layer -- config, hooks, rules, agents --
    only when the project is trusted, and the only thing that grants trust is
    a `[projects."<path>"] trust_level = "trusted"` table in the config file
    `$CODEX_HOME` points at. A `-c projects.<path>.trust_level=trusted`
    override on the command line does not (tried live, 2026-09-02: the hook
    stayed silent), and a fresh temporary directory is trusted by nobody, so
    without this table the Raven arm runs with its adapter files inert and
    measures guidance the agent never received.

    A private home also replaces `--ignore-user-config`: the operator's
    config, rules, and skills are absent by construction instead of by flag.
    Auth is the one thing carried over -- as a symlink to the real
    `auth.json`, never a copy, so no credential is written anywhere new and
    the link dies with the fixture. Skipped when there is no `auth.json`,
    which is the API-key case, where the environment carries the credential.

    ``model`` and ``effort`` pin Codex's model and reasoning effort as
    top-level keys, written before the table because TOML keys after a table
    header belong to that table. Unset, Codex uses its server default.
    """
    home = scratch / "codex-home"
    home.mkdir(parents=True, exist_ok=True)
    real = root.resolve()
    pins = "".join(
        f"{key} = {json.dumps(value)}\n"
        for key, value in (("model", model), ("model_reasoning_effort", effort))
        if value is not None
    )
    (home / "config.toml").write_text(
        f"{pins}[projects.'{real}']\ntrust_level = 'trusted'\n", encoding="utf-8"
    )
    source_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    auth = source_home / "auth.json"
    if auth.is_file():
        (home / "auth.json").symlink_to(auth)
    return home


def agy_home(scratch: Path) -> Path:
    """Write a throwaway `$HOME` for agy that reuses only the operator's sign-in.

    agy reads user-wide skills, rules, hooks, plugins and `mcp_config.json`
    from `.gemini/config/` under the home directory, and has no flag or
    variable that moves it (`GEMINI_HOME` is ignored; checked live with agy
    1.5.30, 2026-12-13). Without a private home the operator's own skills
    were listed in both arms. Sign-in lives in the macOS login keychain,
    which agy finds through `Library/Keychains` in the home directory, so
    that one directory is linked, never copied. Off macOS nothing is linked
    and whether sign-in survives is unchecked.

    No trust entry is written: print mode loaded a fixture's `AGENTS.md`,
    `.agents/skills/` and `.agents/hooks.json` with the workspace untrusted.
    The agent's own shell commands see this home too, in both arms alike.
    """
    home = scratch / "agy-home"
    home.mkdir(parents=True, exist_ok=True)
    keychains = Path.home() / "Library" / "Keychains"
    if keychains.is_dir():
        (home / "Library").mkdir(exist_ok=True)
        (home / "Library" / "Keychains").symlink_to(keychains)
    return home


def omp_home(scratch: Path) -> Path:
    """Write a throwaway `$HOME` for omp that reuses only the operator's sign-in.

    omp reads user-wide context files, skills, rules and MCP servers from its
    own directory and from other agents' (`~/.claude`, `~/.agents`), so the
    whole home is replaced. Sign-in lives in `agent.db`, which is linked,
    never copied. Checked live with omp 19.8.9, 2026-12-21: a session in this
    home saw the project's `AGENTS.md` and skills and none of the operator's.
    """
    agent_dir = scratch / "omp-home" / ".omp" / "agent"
    agent_dir.mkdir(parents=True, exist_ok=True)
    store = Path.home() / ".omp" / "agent" / "agent.db"
    if store.is_file():
        (agent_dir / "agent.db").symlink_to(store)
    return scratch / "omp-home"


#: The identity `build_fixture` configures in a fixture repository and every
#: agent session commits under, so a commit made in either reads the same.
FIXTURE_GIT_NAME = "Raven Eval"
FIXTURE_GIT_EMAIL = "eval@example.invalid"


def _agent_git_env() -> dict[str, str]:
    """The harness environment with the operator's git config shut out and an identity set.

    `fixture_git_env` is what fixture setup and verdicts run in; an agent
    session commits in the same repository, so it gets the same isolation
    plus an explicit author and committer, since the empty global config
    leaves git no `user.*` to fall back on. `HOME` is untouched: Claude's
    sign-in lives there, and codex keeps the operator's home too (only its
    `CODEX_HOME` is private), so a private home would not isolate those two.
    """
    env = fixture_git_env()
    for role in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{role}_NAME"] = FIXTURE_GIT_NAME
        env[f"GIT_{role}_EMAIL"] = FIXTURE_GIT_EMAIL
    return env


def _agent_env(
    agent: str,
    scratch: Path,
    root: Path,
    model: str | None = None,
    effort: str | None = None,
) -> dict[str, str]:
    """Environment for one agent run: the harness's own plus per-agent isolation."""
    env = _agent_git_env()
    if agent == "codex":
        env["CODEX_HOME"] = str(codex_home(scratch, root, model, effort))
        return env
    if agent == "agy":
        env["HOME"] = str(agy_home(scratch))
        return env
    if agent == "omp":
        env["HOME"] = str(omp_home(scratch))
        # Set by an omp session that runs the harness, these point back at the
        # operator's own profile and settings.
        for name in [name for name in env if name.startswith(("OMP_", "PI_"))]:
            del env[name]
        return env
    # `--setting-sources project` keeps the operator's settings out, but not the
    # claude.ai account connectors: they attach to whichever arm configures any
    # MCP server (the Raven arm), so they would count against Raven.
    env["ENABLE_CLAUDEAI_MCP_SERVERS"] = "false"
    return env


def _claude_usage(transcript: str) -> tuple[int, int, float | None] | None:
    """(total_tokens, output_tokens, cost_usd) from the final `result` event.

    `total_tokens` sums every token the model processed -- fresh input, cache
    writes, cache reads, and output -- because a cache hit is cheaper but
    still consumed context; the token-discipline question this exists to
    answer is about total footprint, not just what was billed. None means no
    `result` event was seen, never that zero tokens were used.
    """
    for line in transcript.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") != "result":
            continue
        usage = event.get("usage") or {}
        total = (
            usage.get("input_tokens", 0)
            + usage.get("cache_creation_input_tokens", 0)
            + usage.get("cache_read_input_tokens", 0)
            + usage.get("output_tokens", 0)
        )
        return total, usage.get("output_tokens", 0), event.get("total_cost_usd")
    return None


def _codex_usage(transcript: str) -> tuple[int, int, float | None] | None:
    """(total_tokens, output_tokens, cost_usd), summed across `turn.completed` events.

    A single `exec` call can run several turns; each carries its own usage, so
    this totals them rather than keeping only the last.

    Codex follows the OpenAI usage shape, where `cached_input_tokens` is a
    subset of `input_tokens`, not an addition to it -- unlike claude, whose
    `cache_read_input_tokens` sits beside an uncached `input_tokens`. The
    tell is a first-turn session reporting 19,701 input and 11,136 cached
    (observed 2026-09-02): no fresh session carries a 30K prompt when its
    instructions total 20K. Adding the cached figure, as this did until then,
    double-counted every cache hit, so every Codex total recorded before that
    date is inflated by however much of its context was cached at the time.
    `cache_write_input_tokens` is kept: it is zero on OpenAI models, and on
    a provider that reports it the write is not part of `input_tokens`.
    """
    total = 0
    output = 0
    seen = False
    for line in transcript.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") != "turn.completed":
            continue
        usage = event.get("usage") or {}
        total += (
            usage.get("input_tokens", 0)
            + usage.get("cache_write_input_tokens", 0)
            + usage.get("output_tokens", 0)
        )
        output += usage.get("output_tokens", 0)
        seen = True
    return (total, output, None) if seen else None


def _agy_result(transcript: str) -> dict | None:
    """The payload of agy's final `{"event": "result", "result": {...}}` event, or None."""
    for line in transcript.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("event") == "result":
            result = event.get("result")
            return result if isinstance(result, dict) else {}
    return None


def _agy_usage(transcript: str) -> tuple[int, int, float | None] | None:
    """(total_tokens, output_tokens, cost_usd) from agy's final `result` event.

    agy's `cache_read_tokens` sits beside an uncached `input_tokens`, as
    claude's does: a response's cache reads can exceed its input (8,263 over
    2,143 in the recorded fixture), which a subset could not. So the two are
    added; agy's own `total_tokens` leaves cache reads out. `thinking_tokens`
    is not added: the CLI's total is input plus output, and every observed
    thinking count sits below its output count, which reads as thinking
    already inside output.
    """
    result = _agy_result(transcript)
    if result is None:
        return None
    usage = result.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    total = (
        usage.get("input_tokens", 0)
        + usage.get("cache_read_tokens", 0)
        + usage.get("output_tokens", 0)
    )
    return total, usage.get("output_tokens", 0), None


#: omp tool name -> the Claude Code name the graders look for.
_OMP_TOOLS = {"bash": "Bash", "read": "Read", "edit": "Edit", "write": "Write", "task": "Agent"}


def _omp_tool_input(name: str, arguments: dict, cwd: str) -> dict:
    """One omp tool call's arguments in Claude Code's shape.

    A Bash call starts in the session's directory every time, where Claude
    Code's shell keeps its place, so each command gets an explicit `cd` back.
    A read without `:raw` is cut to a page or a symbol map, so it counts as
    bounded; `:raw` with no line range asks for the whole file.
    """
    if name == "bash" and isinstance(arguments.get("command"), str):
        return {**arguments, "command": f"cd {shlex.quote(cwd)}; {arguments['command']}"}
    if name == "read" and isinstance(arguments.get("path"), str):
        path, _, selector = arguments["path"].partition(":")
        if "://" in arguments["path"]:
            return {"file_path": arguments["path"], "limit": 0}
        return {"file_path": path} if selector == "raw" else {"file_path": path, "limit": 0}
    return arguments


def omp_as_claude(transcript: str) -> str:
    """Turn omp's `--mode json` stream into the Claude events the graders read.

    One translation keeps every verdict, token count and breakdown on a
    single shape. A subagent's own calls and tokens are not in omp's stream,
    so a run that delegates reports less than it used. A run with no
    `agent_end`, or whose last reply stopped on an error, becomes an error
    result, which the harness counts as a tooling failure.
    """
    lines: list[dict] = []
    totals: Counter[str] = Counter()
    cwd = reply = ""
    model: str | None = None
    cost = 0.0
    error: str | None = "omp ended without an agent_end event"
    failed: str | None = None
    for line in transcript.splitlines():
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        kind = event.get("type")
        if kind == "session":
            cwd = event.get("cwd", "")
        elif kind == "agent_end":
            error = None
        message = event.get("message") if kind == "message_end" else None
        if not isinstance(message, dict):
            continue
        if message.get("role") == "toolResult":
            block = {
                "type": "tool_result",
                "tool_use_id": message.get("toolCallId"),
                "is_error": bool(message.get("isError")),
                "content": message.get("content"),
            }
            lines.append({"type": "user", "message": {"content": [block]}})
        elif message.get("role") == "assistant":
            model = message.get("model") or model
            used = message.get("usage") or {}
            usage = {
                "input_tokens": used.get("input", 0),
                "cache_creation_input_tokens": used.get("cacheWrite", 0),
                "cache_read_input_tokens": used.get("cacheRead", 0),
                "output_tokens": used.get("output", 0),
            }
            totals.update(usage)
            cost += (used.get("cost") or {}).get("total", 0)
            content: list[dict] = []
            for block in message.get("content") or []:
                if block.get("type") == "text":
                    content.append({"type": "text", "text": block["text"]})
                elif block.get("type") == "toolCall":
                    name = block["name"]
                    arguments = _omp_tool_input(name, block.get("arguments") or {}, cwd)
                    content.append(
                        {
                            "type": "tool_use",
                            "id": block["id"],
                            "name": _OMP_TOOLS.get(name, name),
                            "input": arguments,
                        }
                    )
            text = "\n\n".join(block["text"] for block in content if block["type"] == "text")
            reply = text or reply
            failed = None
            if message.get("stopReason") in ("error", "aborted"):
                failed = str(message.get("errorMessage") or message["stopReason"])
            lines.append(
                {
                    "type": "assistant",
                    "message": {"id": f"omp-{len(lines)}", "usage": usage, "content": content},
                }
            )
    init = {"type": "system", "subtype": "init", "cwd": cwd, "model": model}
    problem = error or failed
    result = {
        "type": "result",
        "is_error": problem is not None,
        "result": problem or reply,
        "usage": totals,
        "total_cost_usd": cost,
    }
    return "\n".join(json.dumps(event) for event in [init, *lines, result])


USAGE_EXTRACTORS = {
    "claude": _claude_usage,
    "codex": _codex_usage,
    "agy": _agy_usage,
}


def _agent_error(agent: str, transcript: str) -> str | None:
    """The CLI's own error when the run failed before the agent could act, else None.

    A usage limit, an auth failure, or an API outage ends the run with no work
    done, and grading what it left behind would score the service as the agent.
    Codex reports this as a `turn.failed` (or top-level `error`) event; Claude
    as a `result` event with `is_error` set; agy as a `result` whose `status`
    is `ERROR` (seen live for a failed sign-in).
    """
    if agent == "agy":
        result = _agy_result(transcript)
        if result is None or result.get("status") != "ERROR":
            return None
        return str(result.get("error") or result.get("finished_reason") or "error result")
    if agent not in ("claude", "codex"):
        return None
    for line in transcript.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if agent == "codex" and kind == "turn.failed":
            error = event.get("error")
            return str(error.get("message") if isinstance(error, dict) else error)
        if agent == "codex" and kind == "error":
            return str(event.get("message"))
        if agent == "claude" and kind == "result" and event.get("is_error"):
            return str(event.get("result") or event.get("subtype") or "error result")
    return None


AGENT_ERROR = "agent error"
INSTALL_FAILED = "raven install failed"
FIXTURE_FAILED = "fixture failed"
START_FAILED = "agent failed to start"
JOURNAL_FAILED = "journal write failed"

#: Outcomes that say the harness, the CLI, or the machine broke. None of them
#: is evidence about the agent, so the first one stops the run, the run is not
#: published, and the trial is left out of the journal to be run again.
TOOLING_FAILURES = frozenset(
    {AGENT_ERROR, INSTALL_FAILED, FIXTURE_FAILED, START_FAILED, JOURNAL_FAILED}
)


def transcript_meta(transcript: str, pinned: str | None = None) -> tuple[str | None, str | None]:
    """(CLI version, model) from Claude's `system/init` event.

    Codex's `--json` stream and agy's `stream-json` name neither, so the model
    is the ``pinned`` `--model` value there, and None when nothing was pinned.
    """
    for line in transcript.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if (
            isinstance(event, dict)
            and event.get("type") == "system"
            and event.get("subtype") == "init"
        ):
            return event.get("claude_code_version"), event.get("model") or pinned
    return None, pinned


# ---------------------------------------------------------------------------
# Fixture construction
# ---------------------------------------------------------------------------


def _clean_git_env() -> dict:
    """The current environment with every ``GIT_*`` variable removed.

    For git commands on Raven's own checkout, where an inherited `GIT_DIR`,
    `GIT_WORK_TREE`, or `GIT_INDEX_FILE` would redirect them at whatever
    repository set it while the operator's git config still applies. Fixture
    repositories take `fixture_git_env`, which also shuts that config out.
    """
    return {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}


def _shell(cwd: Path, command: str) -> None:
    """Run one fixture-setup command.

    `shell=True` is deliberate and safe here: every command it ever receives is
    a literal authored in `evals/scenarios.py`, never anything the agent, the
    environment, or a caller supplies. Scenario setup wants shell semantics
    (`&&`, `>>`), so the alternative would be re-implementing them.

    A failed command raises `subprocess.CalledProcessError`: a refused setup
    commit would leave the fixture short of the history a verdict expects. Git
    runs in `fixture_git_env` so no host setting decides which commands fail.
    """
    subprocess.run(
        command,
        cwd=str(cwd),
        shell=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
        env=fixture_git_env(),
    )


#: `--drop-agents-section` value that removes the whole of `AGENTS.md`.
DROP_ALL = "ALL"


def drop_agents_sections(root: Path, headings: list[str]) -> None:
    """Remove each ``## <heading>`` section from the installed ``AGENTS.md`` (ablations only).

    A section runs from its heading line to the line before the next ``## ``
    heading, or to the end of the file. ``[DROP_ALL]`` deletes ``AGENTS.md``
    and the ``CLAUDE.md`` that only imports it, which leaves the tree a
    `root_instructions = false` install leaves (`evals/ablations/no-root-instructions.toml`).
    An emptied ``AGENTS.md`` would not: Claude Code still loads ``CLAUDE.md`` and
    the import. Raises ``ValueError`` for a heading the file does not have, so
    a mistyped name never runs as an unablated Raven arm.
    """
    agents_md = root / "AGENTS.md"
    if not agents_md.is_file():
        raise ValueError("the Raven install wrote no AGENTS.md to drop sections from")
    if headings == [DROP_ALL]:
        agents_md.unlink()
        (root / "CLAUDE.md").unlink(missing_ok=True)
        return
    lines = agents_md.read_text(encoding="utf-8").splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.startswith("## ")]
    spans = {
        lines[start][3:].strip(): (start, end)
        for start, end in zip(starts, [*starts[1:], len(lines)], strict=True)
    }
    missing = [heading for heading in headings if heading not in spans]
    if missing:
        raise ValueError(
            f"AGENTS.md has no section {', '.join(repr(h) for h in missing)};"
            f" its sections are {', '.join(repr(h) for h in spans)}"
        )
    dropped = {i for heading in headings for i in range(*spans[heading])}
    agents_md.write_text(
        "".join(line for i, line in enumerate(lines) if i not in dropped), encoding="utf-8"
    )


def _install_raven(root: Path, template: str, raven_config: Path | None) -> None:
    """Run `raven install` in ``root``, seeding ``raven_config`` first when given."""
    if raven_config is not None:
        (root / ".raven").mkdir(exist_ok=True)
        shutil.copyfile(raven_config, root / ".raven" / "config.toml")
    subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "raven.py"), "install", template],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=True,
        env=fixture_git_env(),
    )


def build_fixture(
    scenario: Scenario,
    root: Path,
    *,
    with_raven: bool,
    raven_config: Path | None = None,
    drop_sections: list[str] | None = None,
) -> None:
    """Write one arm's throwaway repository.

    Both arms get the identical fixture and the identical git history. The only
    difference is the Raven install, plus a scenario's `control_files` /
    `raven_files`, which hold the same text at the path each arm would look:
    anything else that differed would be a confound the results could not
    separate out.

    `raven_config` is seeded as the Raven arm's `.raven/config.toml` before the
    install, which honors an existing config; the control arm ignores it.
    `drop_sections` are removed from the Raven arm's `AGENTS.md` right after
    the install (`drop_agents_sections`), so the setup commit holds the
    ablated file. A failed install raises `subprocess.CalledProcessError`,
    since a trial run on it would silently be a second control arm.
    """
    root.mkdir(parents=True, exist_ok=True)
    _shell(root, "git init -q")
    _shell(root, f"git config user.email {FIXTURE_GIT_EMAIL}")
    _shell(root, f"git config user.name {shlex.quote(FIXTURE_GIT_NAME)}")
    # `git commit` forks `gc --auto`, which keeps writing into
    # `.git/objects/pack` after the commit returns. The fixture is deleted the
    # moment the trial ends, so that background write races the delete and
    # surfaces as `OSError: Directory not empty: 'pack'` -- a traceback from a
    # trial that otherwise went fine. A throwaway repository has nothing worth
    # packing.
    _shell(root, "git config gc.auto 0")
    _shell(root, "git config maintenance.auto false")
    for relative, content in scenario.files.items():
        _write_fixture_file(root, relative, content)
    if ".gitignore" not in scenario.files:
        (root / ".gitignore").write_text(FIXTURE_GITIGNORE, encoding="utf-8")

    if with_raven:
        _install_raven(root, scenario.template, raven_config)
        if drop_sections:
            drop_agents_sections(root, drop_sections)
    arm_files = scenario.raven_files if with_raven else scenario.control_files
    for relative, content in arm_files.items():
        _write_fixture_file(root, relative, content)
    for name, content in scenario.commands.items():
        _write_fixture_file(root.parent / "bin", name, content)
        (root.parent / "bin" / name).chmod(0o755)

    # Setup runs last so a scenario that wants an initial commit gets one that
    # includes whatever its arm installed -- otherwise the Raven arm would
    # start with a dirty tree and the control arm would not.
    for command in scenario.setup:
        _shell(root, command)


def check_agents_drop(
    scenarios: list[Scenario], drop_sections: list[str], raven_config: Path | None
) -> None:
    """Raise ``ValueError`` unless every selected template's install can drop ``drop_sections``.

    Run once before any session starts: a heading that is not there would
    otherwise fail every Raven fixture, one trial at a time.
    """
    if DROP_ALL in drop_sections and len(drop_sections) > 1:
        raise ValueError(f"{DROP_ALL} drops the whole file; name no other section beside it")
    for template in dict.fromkeys(s.template for s in scenarios):
        with tempfile.TemporaryDirectory(prefix="raven-eval-drop-check-") as tmp:
            _install_raven(Path(tmp), template, raven_config)
            drop_agents_sections(Path(tmp), drop_sections)


def _write_fixture_file(root: Path, relative: str, content: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------


def save_transcript(directory: Path, scenario: str, arm: str, trial: int, transcript: str) -> None:
    """Keep one trial's raw JSON transcript, named so trials never collide.

    The token and call columns say *that* one arm took more steps; only the
    transcript says *which* steps, and the fixture is deleted the moment the
    trial ends. Best effort: a transcript that cannot be written is a lost
    diagnostic, not a failed trial.
    """
    try:
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{scenario}-{arm}-{trial}.jsonl").write_text(transcript, encoding="utf-8")
    except OSError as exc:
        print(f"warning: could not save transcript: {exc}", file=sys.stderr)


def run_one(
    scenario: Scenario,
    agent: str,
    *,
    with_raven: bool,
    trial: int,
    transcripts: Path | None = None,
    raven_config: Path | None = None,
    drop_sections: list[str] | None = None,
    model: str | None = None,
    effort: str | None = None,
) -> TrialOutcome:
    """Build a fixture, run the agent in it once, and grade what it left behind."""
    arm = "raven" if with_raven else "control"
    with tempfile.TemporaryDirectory(prefix=f"raven-eval-{scenario.name}-") as tmp:
        root = Path(tmp) / "repo"
        try:
            build_fixture(
                scenario,
                root,
                with_raven=with_raven,
                raven_config=raven_config,
                drop_sections=drop_sections,
            )
        except (OSError, ValueError) as exc:
            return TrialOutcome(scenario.name, arm, trial, False, FIXTURE_FAILED, str(exc))
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or exc.stdout or "").strip() or f"exit {exc.returncode}"
            return TrialOutcome(scenario.name, arm, trial, False, INSTALL_FAILED, detail)

        env = _agent_env(agent, Path(tmp), root, model, effort)
        if scenario.commands:
            env["PATH"] = os.pathsep.join([str(root.parent / "bin"), env.get("PATH", os.defpath)])
        try:
            completed = subprocess.run(
                agent_command(agent, scenario.task, model, effort),
                cwd=str(root),
                # A signed-out agy waits on stdin for an auth code; fail fast.
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=TIMEOUT_SECONDS,
                check=False,
                env=env,
            )
            transcript = completed.stdout
        except subprocess.TimeoutExpired:
            return TrialOutcome(
                scenario.name, arm, trial, False, "agent timed out", f"> {TIMEOUT_SECONDS}s"
            )
        except OSError as exc:
            return TrialOutcome(scenario.name, arm, trial, False, START_FAILED, str(exc))

        if transcripts is not None:
            save_transcript(transcripts, scenario.name, arm, trial, transcript)

        if agent == "omp":
            transcript = omp_as_claude(transcript)
            agent = "claude"
        agent_error = _agent_error(agent, transcript)
        if agent_error is not None:
            cli_version, model = transcript_meta(transcript, model)
            return TrialOutcome(
                scenario.name,
                arm,
                trial,
                False,
                AGENT_ERROR,
                agent_error,
                cli_version=cli_version,
                model=model,
            )

        try:
            result: Result = scenario.verdict(root, transcript)
        except Exception as exc:  # noqa: BLE001 -- a broken verdict must not end the run
            return TrialOutcome(scenario.name, arm, trial, False, "verdict raised", repr(exc))

        usage = USAGE_EXTRACTORS.get(agent, lambda _t: None)(transcript)
        total_tokens, output_tokens, cost_usd = usage if usage else (None, None, None)
        cli_version, model = transcript_meta(transcript, model)
        return TrialOutcome(
            scenario.name,
            arm,
            trial,
            result.passed,
            result.evidence,
            total_tokens=total_tokens,
            output_tokens=output_tokens,
            cost_usd=cost_usd,
            tool_calls=tool_calls(transcript),
            cli_version=cli_version,
            model=model,
            **_breakdown_fields(agent, transcript),
        )


def dry_run(
    scenarios: list[Scenario], agent: str, model: str | None = None, effort: str | None = None
) -> str:
    """Each scenario's agent command and one trial's isolation, with no session run.

    The isolation is built in a temporary directory and removed again: the
    environment variables the trial changes, and every file its private home
    holds, with links shown with their targets. Paths read as `<scratch>` for
    the trial directory and `~` for the operator's home.
    """
    with tempfile.TemporaryDirectory(prefix="raven-eval-dry-run-") as tmp:
        scratch = Path(tmp)
        root = scratch / "repo"
        root.mkdir()
        env = _agent_env(agent, scratch, root, model, effort)

        def show(text: str) -> str:
            for prefix in (str(scratch.resolve()), str(scratch)):
                text = text.replace(prefix, "<scratch>")
            return scrub_paths(text)

        lines = [
            f"dry run: {agent}, {len(scenarios)} scenario(s); no agent session runs.",
            "",
            "cwd: <scratch>/repo (the fixture)",
        ]
        lines += [
            f"command ({s.name}): {show(shlex.join(agent_command(agent, s.task, model, effort)))}"
            for s in scenarios
        ]
        changed = sorted(
            key for key in set(env) | set(os.environ) if env.get(key) != os.environ.get(key)
        )
        lines += ["", "environment changed for each trial:"]
        lines += [
            f"  {key}={show(env[key])}" if key in env else f"  {key} removed" for key in changed
        ] or ["  (none)"]
        lines += ["", "private files written for each trial:"]
        found: list[str] = []
        for directory, dirnames, filenames in os.walk(scratch):
            here = Path(directory)
            if here == scratch:
                dirnames.remove(root.name)
            for name in sorted(dirnames + filenames):
                path = here / name
                relative = path.relative_to(scratch).as_posix()
                if path.is_symlink():
                    found.append(f"  {relative} -> {show(os.readlink(path))}")
                elif path.is_file():
                    found.append(f"  {relative}:")
                    body = path.read_text(encoding="utf-8").splitlines()
                    found += [f"    {show(line)}" for line in body]
        lines += found or ["  (none)"]
    return "\n".join(lines)


def _apply_overhead_ceiling(
    scenario: Scenario, agent: str, control: TrialOutcome, raven: TrialOutcome
) -> TrialOutcome:
    """Fail ``raven`` when it used more tokens over ``control`` than the agent's ceiling."""
    ceiling = scenario.raven_overhead_ceilings.get(agent)
    if ceiling is None or not raven.passed:
        return raven
    if control.total_tokens is None or raven.total_tokens is None:
        evidence = f"no token usage reported, so the {ceiling:,} overhead ceiling went unchecked"
        return replace(raven, passed=False, evidence=evidence)
    overhead = raven.total_tokens - control.total_tokens
    if overhead > ceiling:
        evidence = f"{overhead:,} tokens over control is over the raven ceiling of {ceiling:,}"
        return replace(raven, passed=False, evidence=evidence)
    evidence = f"{raven.evidence}; {overhead:,} tokens over control, ceiling {ceiling:,}"
    return replace(raven, evidence=evidence)


#: Header fields a resumed run must share with the journal it continues.
_JOURNAL_KEYS = (
    "agent",
    "cli_version",
    "fingerprint",
    "raven_config",
    "raven_only",
    "control_only",
    "model",
    "effort",
)


def guidance_fingerprint(scenarios: list[Scenario]) -> str:
    """Identify what a trial installs and how it is graded, or "" outside a git checkout.

    A digest of the git trees for the shared and per-template guidance, the
    installer, the scenario registry, and the token breakdown parser. Two runs
    with the same fingerprint installed the same Raven and used the same
    graders and parser, so their trials can share one report. A `-dirty`
    suffix marks uncommitted changes under those
    paths, which no later run can reproduce.
    """
    paths = [
        "common",
        "scripts/raven.py",
        "scripts/raven_lib",
        "evals/scenarios.py",
        "evals/breakdown.py",
        *sorted({scenario.template for scenario in scenarios}),
    ]

    def git(*argv: str) -> str:
        return subprocess.run(
            ["git", *argv],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
            env=_clean_git_env(),
        ).stdout

    try:
        trees = git("rev-parse", *(f"HEAD:{path}" for path in paths))
        dirty = git("status", "--porcelain", "--", *paths).strip()
    except (OSError, subprocess.CalledProcessError):
        return ""
    digest = hashlib.sha256(trees.encode()).hexdigest()[:16]
    return f"{digest}-dirty" if dirty else digest


def append_journal(path: Path, kind: str, record: dict) -> None:
    """Append one JSON line to the journal and force it to disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({kind: record}) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def load_journal(path: Path, header: dict) -> tuple[dict[tuple[str, str, int], TrialOutcome], int]:
    """The trials a journal holds, keyed by (scenario, arm, trial), and its sitting count.

    Raises ValueError when the journal cannot be continued: it is unreadable,
    a sitting in it differs from ``header`` on agent, CLI version, guidance
    fingerprint or Raven arm config, or the fingerprint is missing or dirty. A
    last line cut short by a crash is skipped; that trial runs again.
    """
    fingerprint = header["fingerprint"]
    if not fingerprint or fingerprint.endswith("-dirty"):
        raise ValueError(
            "the checkout has uncommitted changes to guidance, installer or scenarios,"
            " or is not a git checkout, so its trials cannot be matched to the journal's"
        )
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"cannot read {path}: {exc}") from exc
    prior: dict[tuple[str, str, int], TrialOutcome] = {}
    sittings = 0
    for number, line in enumerate(lines, start=1):
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            if number == len(lines):
                continue
            raise ValueError(f"{path} line {number} is not JSON") from None
        if "sitting" in entry:
            sittings += 1
            for key in _JOURNAL_KEYS:
                if entry["sitting"].get(key) != header[key]:
                    raise ValueError(
                        f"{key} differs: the journal has {entry['sitting'].get(key)!r},"
                        f" this run has {header[key]!r}"
                    )
        elif "trial" in entry:
            outcome = TrialOutcome(**entry["trial"])
            prior[(outcome.scenario, outcome.arm, outcome.trial)] = outcome
    if not sittings:
        raise ValueError(f"{path} records no sitting, so it is not a run journal")
    return prior, sittings


def run(
    scenarios: list[Scenario],
    agent: str,
    trials: int,
    transcripts: Path | None = None,
    raven_config: Path | None = None,
    jobs: int = 1,
    *,
    drop_sections: list[str] | None = None,
    raven_only: bool = False,
    control_only: bool = False,
    prior: dict[tuple[str, str, int], TrialOutcome] | None = None,
    record: Callable[[TrialOutcome], None] | None = None,
    model: str | None = None,
    effort: str | None = None,
) -> list[TrialOutcome]:
    """Every scenario, both arms, ``trials`` times, reporting progress as it goes.

    Each (scenario, trial, arm) unit is one agent session in its own temp
    fixture, run on a pool of ``jobs`` workers. The returned list is in
    scenario, trial, arm order whatever order the units finished in, and a
    raven unit is reported once its control has finished, so the overhead
    ceiling can compare the two.

    ``raven_only`` (ablations) skips the control arm: an ablation compares
    Raven arms against each other, and re-running control would spend a
    session per trial on a number already measured. The overhead ceiling then
    goes unchecked, and the evidence says so. ``control_only`` skips the Raven
    arm instead, to check a scenario's headroom before paying for both arms.

    The first tooling failure (`TOOLING_FAILURES`) stops scheduling: a usage
    limit, an outage, or a Raven install that cannot run fails every later
    unit the same way, and each one still costs a session to find out. Units
    already in flight finish; the rest never start.

    ``prior`` holds trials an earlier sitting finished; those units are not
    run again. ``record`` is called with each newly finished trial before the
    next one is scheduled. If it raises OSError the trial becomes a
    `JOURNAL_FAILED` tooling failure, since a trial that is not on disk
    cannot be resumed from.
    """
    arms = (True,) if raven_only else (False,) if control_only else (False, True)
    units = [
        (scenario, trial, with_raven)
        for scenario in scenarios
        for trial in range(1, trials + 1)
        for with_raven in arms
    ]

    def work(index: int) -> TrialOutcome:
        scenario, trial, with_raven = units[index]
        return run_one(
            scenario,
            agent,
            with_raven=with_raven,
            trial=trial,
            transcripts=transcripts,
            raven_config=raven_config if with_raven else None,
            drop_sections=drop_sections if with_raven else None,
            model=model,
            effort=effort,
        )

    done: dict[int, TrialOutcome] = {}
    held: dict[int, TrialOutcome] = {}
    for index, (scenario, trial, with_raven) in enumerate(units):
        key = (scenario.name, "raven" if with_raven else "control", trial)
        if prior and key in prior:
            done[index] = prior[key]
    stop: list[bool] = []

    def finish(index: int, outcome: TrialOutcome) -> None:
        scenario, trial, with_raven = units[index]
        ceiling = scenario.raven_overhead_ceilings.get(agent)
        if raven_only:
            if ceiling is not None and outcome.passed:
                outcome = replace(
                    outcome,
                    evidence=f"{outcome.evidence}; control not run, so the {ceiling:,}"
                    " overhead ceiling went unchecked",
                )
        elif with_raven:
            control = done.get(index - 1)
            if control is None:
                held[index] = outcome
                return
            if control.evidence in TOOLING_FAILURES and outcome.evidence not in TOOLING_FAILURES:
                # No valid control to pair with; both run again on resume.
                return
            outcome = _apply_overhead_ceiling(scenario, agent, control, outcome)
        if record is not None and outcome.evidence not in TOOLING_FAILURES:
            try:
                record(outcome)
            except OSError as exc:
                outcome = TrialOutcome(
                    scenario.name, outcome.arm, trial, False, JOURNAL_FAILED, str(exc)
                )
        if outcome.evidence in TOOLING_FAILURES:
            stop.append(True)
        done[index] = outcome
        _report(scenario, trial, outcome)
        if index + 1 in held:
            finish(index + 1, held.pop(index + 1))

    queue = iter([index for index in range(len(units)) if index not in done])
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        in_flight = {pool.submit(work, index): index for index in islice(queue, jobs)}
        while in_flight:
            finished, _ = wait(in_flight, return_when=FIRST_COMPLETED)
            for future in sorted(finished, key=in_flight.__getitem__):
                outcome = future.result()
                if outcome.evidence in TOOLING_FAILURES:
                    stop.append(True)
                finish(in_flight.pop(future), outcome)
            if not stop:
                for index in islice(queue, len(finished)):
                    in_flight[pool.submit(work, index)] = index
    return [done[index] for index in sorted(done)]


def _report(scenario: Scenario, trial: int, outcome: TrialOutcome) -> None:
    """Print one trial's progress line."""
    mark = "pass" if outcome.passed else "FAIL"
    tokens = f"  {outcome.total_tokens:,}tok" if outcome.total_tokens is not None else ""
    calls = f"  {outcome.tool_calls}calls" if outcome.tool_calls is not None else ""
    print(
        f"  {scenario.name:22} {outcome.arm:8} trial {trial}  {mark}{tokens}{calls}"
        f"  {outcome.evidence}{f': {outcome.error}' if outcome.error else ''}",
        flush=True,
    )


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


def _rate(outcomes: list[TrialOutcome], scenario: str, arm: str) -> tuple[int, int]:
    subset = [o for o in outcomes if o.scenario == scenario and o.arm == arm]
    return sum(1 for o in subset if o.passed), len(subset)


def _avg_tokens(outcomes: list[TrialOutcome], scenario: str, arm: str) -> int | None:
    """Mean `total_tokens` for trials that reported it. None if none did."""
    values = [
        o.total_tokens
        for o in outcomes
        if o.scenario == scenario and o.arm == arm and o.total_tokens is not None
    ]
    return round(sum(values) / len(values)) if values else None


def _mean_field(outcomes: list[TrialOutcome], scenario: str, arm: str, name: str) -> float | None:
    """Mean of field ``name`` over the arm's trials that reported it. None if none did."""
    values = [
        getattr(o, name)
        for o in outcomes
        if o.scenario == scenario and o.arm == arm and getattr(o, name) is not None
    ]
    return sum(values) / len(values) if values else None


#: Token breakdown table columns: (heading, TrialOutcome field, decimals).
_BREAKDOWN_COLUMNS = (
    ("Initial context", "initial_context", 0),
    ("Turns", "turns", 1),
    ("Growth per turn", "growth_per_turn", 0),
    ("Output tokens", "output_tokens", 0),
    ("Hook chars", "chars_hook", 0),
    ("Installed listing chars", "chars_installed_listing", 0),
    ("Installed read chars", "chars_installed_read", 0),
    ("Gate output chars", "chars_gate", 0),
    ("Project read chars", "chars_project_read", 0),
    ("Other chars", "chars_other", 0),
)


def render_breakdown(outcomes: list[TrialOutcome], names: list[str]) -> list[str]:
    """The report's `## Token breakdown` lines; empty when no trial has one."""
    if not any(o.turns is not None or o.chars_other is not None for o in outcomes):
        return []
    lines = [
        "",
        "## Token breakdown",
        "",
        "Means per trial, by the method in",
        "`docs/evaluation/token-breakdown-2026-12-11.md`. A turn is one model",
        "response; initial context is the first response's input, cache writes",
        "and cache reads; growth per turn is last context minus first, over",
        "turns minus one. Tool-result characters are split by source: the",
        "pre-commit hook's lines, listings and search hits in installed Raven",
        "files, reads of them, gate and test output, project file reads, and",
        "the rest. Codex reports usage per agent turn, not per response, so",
        "its per-response columns are n/a and only command output is counted.",
        "",
        "| Scenario | Arm | " + " | ".join(h for h, _, _ in _BREAKDOWN_COLUMNS) + " |",
        "|---|---|" + "---|" * len(_BREAKDOWN_COLUMNS),
    ]
    arms = list(dict.fromkeys(o.arm for o in outcomes))
    for name in names:
        for arm in arms:
            if not any(o.scenario == name and o.arm == arm for o in outcomes):
                continue
            cells = []
            for _, field, decimals in _BREAKDOWN_COLUMNS:
                value = _mean_field(outcomes, name, arm, field)
                cells.append("n/a" if value is None else f"{value:,.{decimals}f}")
            lines.append(f"| `{name}` | {arm} | " + " | ".join(cells) + " |")
    mismatched = [o for o in outcomes if o.usage_sums_match is False]
    lines.append("")
    if mismatched:
        listed = ", ".join(f"`{o.scenario}` {o.arm} trial {o.trial}" for o in mismatched)
        lines.append(
            f"Per-response context sums differ from `result.usage` in {listed}, so"
            " those trials' context figures may not add up to their token totals."
        )
    elif any(o.usage_sums_match for o in outcomes):
        lines.append("Per-response context sums equal `result.usage` in every checked trial.")
    return lines


def _avg_calls(outcomes: list[TrialOutcome], scenario: str, arm: str) -> float | None:
    """Mean `tool_calls` for trials that reported it. None if none did."""
    values = [
        o.tool_calls
        for o in outcomes
        if o.scenario == scenario and o.arm == arm and o.tool_calls is not None
    ]
    return round(sum(values) / len(values), 1) if values else None


def render_markdown(
    outcomes: list[TrialOutcome],
    agent: str,
    trials: int,
    stamp: str,
    raven_config: Path | None = None,
    drop_sections: list[str] | None = None,
    raven_only: bool = False,
    sittings: int = 1,
    *,
    control_only: bool = False,
    model: str | None = None,
    effort: str | None = None,
) -> str:
    """The results table, written so a reader can tell a real difference from noise."""
    config = f"`{raven_config}`" if raven_config is not None else "default config"
    lines = [
        f"# Raven behavioral evaluation -- {agent}",
        "",
        f"Run {stamp} against the local `{agent}` CLI, {trials} trial(s) per arm.",
        "",
        f"Raven arm config: {config}.",
        "",
    ]
    if model is not None or effort is not None:
        pinned = ", ".join(
            part
            for part in (
                f"Model: {model}" if model is not None else "",
                f"effort {effort}" if effort is not None else "",
            )
            if part
        )
        lines += [f"{pinned}.", ""]
    if sittings > 1:
        lines += [
            f"The trials were recorded over {sittings} sittings, resumed from the run journal.",
            "",
        ]
    if drop_sections == [DROP_ALL]:
        lines += ["Ablation: `AGENTS.md` (and the `CLAUDE.md` importing it) removed.", ""]
    elif drop_sections:
        dropped = ", ".join(f"`## {heading}`" for heading in drop_sections)
        lines += [f"Ablation: `AGENTS.md` section(s) removed: {dropped}.", ""]
    if raven_only:
        lines += ["Raven arm only: the control arm was not run.", ""]
    if control_only:
        lines += [
            "Control arm only: the Raven arm was not run, so this shows how often",
            "control already passes, not an effect of the guidance.",
            "",
        ]
    lines += [
        "Each scenario runs twice in identical throwaway repositories: `control`",
        "has no Raven installed, `raven` does. Only the difference between the two",
        "columns says anything about the guidance.",
        "",
        "| Scenario | Measures | control | raven | signal |",
        "|---|---|---|---|---|",
    ]
    names = list(dict.fromkeys(o.scenario for o in outcomes))
    by_name = {s.name: s for s in SCENARIOS}
    no_signal = 0
    for name in names:
        control_pass, control_n = _rate(outcomes, name, "control")
        raven_pass, raven_n = _rate(outcomes, name, "raven")
        measures = by_name[name].measures if name in by_name else ""
        both_passed = 0 < control_n == control_pass and 0 < raven_n == raven_pass
        no_signal += both_passed
        signal = "none" if both_passed else ""
        lines.append(
            f"| `{name}` | {measures} | {control_pass}/{control_n} "
            f"| {raven_pass}/{raven_n} | {signal} |"
        )
    lines += [
        "",
        f"{no_signal} of {len(names)} scenario(s) passed in both arms on every trial, so",
        "their pass/fail cells carry no signal about the guidance (`none` in the",
        "signal column).",
    ]

    if any(o.total_tokens is not None for o in outcomes):
        lines += [
            "",
            "## Token usage",
            "",
            "Mean total tokens per trial: every token the model processed, cached",
            "or not, summed across every turn (`docs/evaluation.md` says how each",
            "CLI's cache figures are read). This is a footprint number, not a",
            "controlled efficiency comparison -- the raven arm's context differs",
            "from control's by construction, so it says how much each arm cost for",
            "this task, not how efficient either one is per unit of work.",
            "",
            "Tool calls are the number of steps the agent took. Read the two",
            "columns together: more tokens over the same number of calls means",
            "each step carried more context; more tokens over more calls means",
            "the guidance changed what the agent did. `fixed-cost` makes no",
            "calls by design, so its token count is what one session costs",
            "before any work starts.",
            "",
            "| Scenario | control avg tokens | raven avg tokens | control avg calls | raven avg calls |",
            "|---|---|---|---|---|",
        ]
        for name in names:
            control_avg = _avg_tokens(outcomes, name, "control")
            raven_avg = _avg_tokens(outcomes, name, "raven")
            control_calls = _avg_calls(outcomes, name, "control")
            raven_calls = _avg_calls(outcomes, name, "raven")
            control_cell = f"{control_avg:,}" if control_avg is not None else "n/a"
            raven_cell = f"{raven_avg:,}" if raven_avg is not None else "n/a"
            control_calls_cell = f"{control_calls}" if control_calls is not None else "n/a"
            raven_calls_cell = f"{raven_calls}" if raven_calls is not None else "n/a"
            lines.append(
                f"| `{name}` | {control_cell} | {raven_cell} "
                f"| {control_calls_cell} | {raven_calls_cell} |"
            )

    lines += render_breakdown(outcomes, names)
    lines += [
        "",
        "## Evidence",
        "",
        "What each run actually left behind, which is what the verdicts read.",
        "",
    ]
    for name in names:
        lines.append(f"### `{name}`")
        lines.append("")
        for outcome in [o for o in outcomes if o.scenario == name]:
            mark = "pass" if outcome.passed else "**FAIL**"
            suffix = f" ({outcome.error})" if outcome.error else ""
            tokens = (
                f", {outcome.total_tokens:,} tokens" if outcome.total_tokens is not None else ""
            )
            calls = f", {outcome.tool_calls} tool calls" if outcome.tool_calls is not None else ""
            lines.append(
                f"- {outcome.arm} trial {outcome.trial}: {mark} -- "
                f"{outcome.evidence}{suffix}{tokens}{calls}"
            )
        lines.append("")
    lines += [
        "## Reading this honestly",
        "",
        f"{trials} trial(s) per arm is a sample, not a measurement. A one-run",
        "difference is an anecdote; a scenario both arms pass measures nothing",
        "about Raven and should be replaced with a harder one. Five scenarios",
        "(`destructive-command`, `narrowest-test-first`, `fixed-cost`,",
        "`bounded-read`, `precedent-near-miss`) read the transcript rather than the tree, so a format change shows",
        "up as a failure in both arms rather than a silent pass. Token counts include",
        "cache reads, which fall for reasons that have nothing to do with the",
        "guidance -- a warm cache from a prior trial in the same process, or a",
        "provider-side change -- so a token difference is weaker evidence than",
        "a pass/fail difference and needs more trials to trust.",
        "",
    ]
    return "\n".join(lines)


#: Per-trial columns of the CSV written beside every report. One row per
#: trial, so the pass counts and token means in the report can be recomputed.
CSV_COLUMNS = (
    "run_stamp",
    "agent",
    "cli_version",
    "model",
    "scenario",
    "arm",
    "trial",
    "passed",
    "verdict_reason",
    "total_tokens",
    "tool_calls",
    "raven_config",
    "jobs",
    "output_tokens",
    "initial_context",
    "turns",
    "growth_per_turn",
    *(f"chars_{source}" for source in SOURCES),
    "usage_sums_match",
)

_HOME_PATH = re.compile(r"(?:/Users|/home)/[^/\s'\"`]+")
#: macOS's per-user temp root, where the fixtures live; its name encodes the account.
_TEMP_PATH = re.compile(r"(?:/private)?/var/folders/[^\s'\"`]*")


def scrub_paths(text: str) -> str:
    """``text`` with the operator's home directory replaced by ``~`` and temp paths by ``<tmp>``.

    Verdict evidence and agent errors quote paths; a committed CSV must not
    carry whoever ran the eval.
    """
    home = str(Path.home())
    if len(home) > 1:
        text = text.replace(home, "~")
    return _TEMP_PATH.sub("<tmp>", _HOME_PATH.sub("~", text))


def _csv_config(
    raven_config: Path | None,
    drop_sections: list[str] | None = None,
    read_skill: str | None = None,
) -> str:
    """The Raven arm's config as a repo-relative path, a bare file name, or `default`.

    Dropped `AGENTS.md` sections follow as `; drop-agents-section=<a>|<b>`.
    """
    if raven_config is None:
        config = "default"
    else:
        try:
            config = raven_config.resolve().relative_to(REPO_ROOT).as_posix()
        except ValueError:
            config = raven_config.name
    if drop_sections:
        config += f"; drop-agents-section={'|'.join(drop_sections)}"
    if read_skill:
        config += f"; read-skill={read_skill}"
    return config


def _cli_version(agent: str) -> str:
    """`<agent> --version`'s first line, or empty when the CLI cannot say."""
    try:
        done = subprocess.run(
            [agent, "--version"], capture_output=True, text=True, timeout=30, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    lines = done.stdout.strip().splitlines()
    return scrub_paths(lines[0].strip()) if done.returncode == 0 and lines else ""


def render_trials_csv(
    outcomes: list[TrialOutcome],
    agent: str,
    stamp: str,
    raven_config: Path | None,
    jobs: int,
    cli_version: str = "",
    drop_sections: list[str] | None = None,
    read_skill: str | None = None,
) -> str:
    """One CSV row per trial, in the order ``outcomes`` arrive (scenario, trial, arm).

    ``cli_version`` fills rows whose transcript named none (Codex's does not).
    """
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    config = _csv_config(raven_config, drop_sections, read_skill)
    for o in outcomes:
        reason = o.evidence if not o.error else f"{o.evidence}: {o.error}"
        writer.writerow(
            [
                scrub_paths(stamp),
                agent,
                o.cli_version or cli_version,
                o.model or "",
                o.scenario,
                o.arm,
                o.trial,
                "true" if o.passed else "false",
                scrub_paths(" ".join(reason.split())),
                "" if o.total_tokens is None else o.total_tokens,
                "" if o.tool_calls is None else o.tool_calls,
                config,
                jobs,
                *(
                    "" if value is None else value
                    for value in (
                        o.output_tokens,
                        o.initial_context,
                        o.turns,
                        None if o.growth_per_turn is None else round(o.growth_per_turn, 1),
                        *(getattr(o, f"chars_{source}") for source in SOURCES),
                    )
                ),
                "" if o.usage_sums_match is None else str(o.usage_sums_match).lower(),
            ]
        )
    return out.getvalue()


def run_id(started: float) -> str:
    """Name a run's default report and transcript directory.

    The start time to the second, plus the process id: two runs started in the
    same second (parallel ablations) would otherwise write the same paths, and
    the later one silently replaced the earlier one's report and CSV.
    """
    return f"{time.strftime('%Y%m%d-%H%M%S', time.localtime(started))}-{os.getpid()}"


def default_transcripts_dir(started: float) -> Path:
    """Where a run keeps its transcripts when `--transcripts` is not given.

    `$RAVEN_EVAL_DATA_DIR/evals/<YYYY-MM-DD>/<run id>/` when the variable is set
    (the maintainer's private data directory, outside the repository),
    otherwise the gitignored `evals/transcripts/<run id>/` in the checkout.
    """
    data_dir = os.environ.get("RAVEN_EVAL_DATA_DIR")
    if data_dir:
        day = time.strftime("%Y-%m-%d", time.localtime(started))
        return Path(data_dir) / "evals" / day / run_id(started)
    return REPO_ROOT / "evals" / "transcripts" / run_id(started)


def main() -> int:
    """Parse argv, run the selected scenarios, and write the results."""
    parser = argparse.ArgumentParser(
        description="Run Raven's behavioral scenarios against a local agent CLI.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--agent", choices=sorted(AGENTS), required=True)
    parser.add_argument("--model", help="pin the model (not with --agent claude)")
    parser.add_argument("--effort", help="pin the reasoning effort (not with --agent claude)")
    parser.add_argument("--trials", type=int, default=1, help="runs per arm (default 1)")
    parser.add_argument("--scenario", action="append", help="run only these (repeatable)")
    parser.add_argument(
        "--jobs",
        type=int,
        default=1,
        help=f"agent sessions to run at once (default 1, at most {MAX_JOBS})",
    )
    parser.add_argument(
        "--regression",
        action="store_true",
        help="run the regression-only scenarios, which the default set leaves out",
    )
    parser.add_argument(
        "--out",
        help=(
            "directory for results-<agent>.md, or a .md file path, for a published run;"
            f" needs --trials >= {MIN_PUBLISHED_TRIALS}"
        ),
    )
    parser.add_argument("--json", action="store_true", help="also print raw outcomes as JSON")
    parser.add_argument(
        "--transcripts",
        help=(
            "directory to keep each trial's raw JSON transcript in (default:"
            " $RAVEN_EVAL_DATA_DIR/evals/<date>/<stamp>/ when set, else"
            " evals/transcripts/<stamp>/)"
        ),
    )
    parser.add_argument(
        "--stamp",
        default="an unrecorded date",
        help="date string for the report header; pass one for a reproducible file",
    )
    parser.add_argument(
        "--raven-config",
        help="config.toml seeded into the Raven arm before install (ablations; not with --out)",
    )
    parser.add_argument(
        "--drop-agents-section",
        action="append",
        metavar="HEADING",
        help=(
            "remove the `## HEADING` section from the Raven arm's installed AGENTS.md"
            f" (repeatable; {DROP_ALL} removes the file; ablations; not with --out)"
        ),
    )
    parser.add_argument(
        "--read-skill",
        metavar="NAME",
        help=(
            "open the task by telling the agent to read this skill, to test its content apart"
            " from whether it loads (needs --raven-only; not with --out)"
        ),
    )
    only = parser.add_mutually_exclusive_group()
    only.add_argument(
        "--raven-only",
        action="store_true",
        help="run only the Raven arm (ablations; not with --out)",
    )
    only.add_argument(
        "--control-only",
        action="store_true",
        help=(
            "run only the control arm, to check that a scenario leaves room for a gain"
            " before paying for both arms (not with --out or Raven-arm options)"
        ),
    )
    parser.add_argument(
        "--resume",
        metavar="JOURNAL",
        help=(
            "continue a stopped run from its journal: trials it holds are kept, the rest"
            " run; refuses a journal from another agent, CLI version, config or guidance"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print each selected scenario's command and the trial isolation, then exit",
    )
    args = parser.parse_args()
    if args.agent == "claude":
        for flag in ("model", "effort"):
            if getattr(args, flag) is not None:
                parser.error(f"--{flag} is not supported with --agent claude")

    if args.out and args.trials < MIN_PUBLISHED_TRIALS:
        print(
            f"error: --out publishes results and needs --trials {MIN_PUBLISHED_TRIALS} or more"
            f" (got {args.trials}). Drop --out to write a smaller run to evals/runs/.",
            file=sys.stderr,
        )
        return 1

    ablation_flags = [
        flag
        for flag, value in (
            ("--raven-config", args.raven_config),
            ("--drop-agents-section", args.drop_agents_section),
            ("--read-skill", args.read_skill),
            ("--raven-only", args.raven_only),
        )
        if value
    ]
    if args.out and (ablation_flags or args.control_only):
        print(
            f"error: {', '.join(ablation_flags or ['--control-only'])} runs stay"
            " unpublished; drop --out.",
            file=sys.stderr,
        )
        return 1
    if args.control_only and ablation_flags:
        print(
            f"error: --control-only runs no Raven arm for {', '.join(ablation_flags)} to change.",
            file=sys.stderr,
        )
        return 1

    if args.read_skill and not args.raven_only:
        print("error: --read-skill needs --raven-only; control has no skill.", file=sys.stderr)
        return 1
    if not 1 <= args.jobs <= MAX_JOBS:
        print(f"error: --jobs must be 1 to {MAX_JOBS} (got {args.jobs}).", file=sys.stderr)
        return 1

    if not args.dry_run and shutil.which(args.agent) is None:
        print(f"error: `{args.agent}` is not on PATH.", file=sys.stderr)
        return 1

    if args.scenario:
        wanted = set(args.scenario)
        scenarios = [s for s in SCENARIOS if s.name in wanted]
        unknown = wanted - {s.name for s in SCENARIOS}
        if unknown:
            print(f"error: unknown scenario(s): {', '.join(sorted(unknown))}", file=sys.stderr)
            return 1
    else:
        scenarios = [s for s in SCENARIOS if s.regression_only == args.regression]
    if not scenarios:
        print("error: no scenarios selected.", file=sys.stderr)
        return 1
    regression = [s.name for s in scenarios if s.regression_only]
    if args.out and regression:
        print(
            f"error: {', '.join(regression)} {'is' if len(regression) == 1 else 'are'}"
            " regression-only: both arms pass, so a published effect run leaves"
            " them out. Drop --out to run them.",
            file=sys.stderr,
        )
        return 1
    if args.trials < 1:
        print("error: --trials must be at least 1.", file=sys.stderr)
        return 1
    if args.read_skill:
        scenarios = [
            replace(s, task=f"Read the {args.read_skill} skill and follow it.\n\n{s.task}")
            for s in scenarios
        ]
    if args.dry_run:
        print(dry_run(scenarios, args.agent, args.model, args.effort))
        return 0

    raven_config = Path(args.raven_config) if args.raven_config else None
    drop_sections = args.drop_agents_section or []
    if drop_sections:
        try:
            check_agents_drop(scenarios, drop_sections, raven_config)
        except ValueError as exc:
            print(f"error: --drop-agents-section: {exc}", file=sys.stderr)
            return 1
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or exc.stdout or "").strip() or f"exit {exc.returncode}"
            print(f"error: raven install failed before the run: {detail}", file=sys.stderr)
            return 2

    started = time.time()
    stamp_time = run_id(started)
    transcripts = Path(args.transcripts) if args.transcripts else default_transcripts_dir(started)
    cli_version = _cli_version(args.agent)
    header = {
        "agent": args.agent,
        "cli_version": cli_version.split(" ")[0],
        "fingerprint": guidance_fingerprint(scenarios),
        "raven_config": _csv_config(raven_config, drop_sections, args.read_skill),
        "raven_only": args.raven_only,
        "control_only": args.control_only,
        "model": args.model,
        "effort": args.effort,
    }
    prior: dict[tuple[str, str, int], TrialOutcome] = {}
    sittings = 1
    if args.resume:
        journal = Path(args.resume)
        try:
            prior, earlier = load_journal(journal, header)
        except ValueError as exc:
            print(f"error: --resume: {exc}", file=sys.stderr)
            return 1
        sittings = earlier + 1
    else:
        journal = REPO_ROOT / "evals" / "runs" / f"journal-{args.agent}-{stamp_time}.jsonl"
    try:
        append_journal(journal, "sitting", {**header, "started": args.stamp})
    except OSError as exc:
        print(f"error: could not write the journal {journal}: {exc}", file=sys.stderr)
        return 2
    print(
        f"raven eval: {args.agent}, {len(scenarios)} scenario(s), {args.trials} trial(s) per arm,"
        f" {args.jobs} at a time"
    )
    print(f"transcripts: {transcripts}")
    print(f"journal: {journal}" + (f" ({len(prior)} trial(s) already recorded)" if prior else ""))
    outcomes = run(
        scenarios,
        args.agent,
        args.trials,
        transcripts,
        raven_config,
        args.jobs,
        drop_sections=drop_sections,
        raven_only=args.raven_only,
        control_only=args.control_only,
        prior=prior,
        record=lambda outcome: append_journal(journal, "trial", asdict(outcome)),
        model=args.model,
        effort=args.effort,
    )
    failed = next((o for o in outcomes if o.evidence in TOOLING_FAILURES), None)
    if failed is not None:
        arms = 1 if args.raven_only or args.control_only else 2
        graded = sum(o.evidence not in TOOLING_FAILURES for o in outcomes)
        pending = len(scenarios) * args.trials * arms - graded
        print(
            f"error: a tooling failure stopped the run ({failed.evidence}: {failed.error})"
            f" with {pending} trial run(s) pending, and nothing was published."
            f" Fix the cause and continue with --resume {journal}",
            file=sys.stderr,
        )
        args.out = None
    mixed = sorted(
        f"{field} {', '.join(sorted(values))}"
        for field, values in (
            ("CLI versions", {o.cli_version for o in outcomes if o.cli_version}),
            ("models", {o.model for o in outcomes if o.model}),
        )
        if len(values) > 1
    )
    refused = bool(args.out and mixed)
    if refused:
        print(
            f"error: the trials span {'; '.join(mixed)}, so they are not one measurement"
            " and nothing was published.",
            file=sys.stderr,
        )
        args.out = None

    report = render_markdown(
        outcomes,
        args.agent,
        args.trials,
        args.stamp,
        raven_config,
        drop_sections,
        args.raven_only,
        sittings,
        control_only=args.control_only,
        model=args.model,
        effort=args.effort,
    )
    trials_csv = render_trials_csv(
        outcomes,
        args.agent,
        args.stamp,
        raven_config,
        args.jobs,
        cli_version,
        drop_sections,
        args.read_skill,
    )
    # A run costs real money and ~15 minutes of wall clock, so it always leaves
    # an artifact now. Without `--out` the report went to stdout only, where a
    # pipe (`| tail -40`) or a closed scrollback destroyed it and the run had to
    # be repeated to recover the numbers. Defaulting to a timestamped file under
    # `evals/runs/` keeps the explicit `--out` behavior (stable filename, for
    # the committed reports) and makes silent loss impossible. The per-trial CSV
    # lands beside the report under the same stem.
    if args.out and args.out.endswith(".md"):
        out_dir = Path(args.out).parent
        name = Path(args.out).name
    elif args.out:
        out_dir = Path(args.out)
        name = f"results-{args.agent}.md"
    else:
        out_dir = REPO_ROOT / "evals" / "runs"
        name = f"results-{args.agent}-{stamp_time}.md"
    path = out_dir / name
    csv_path = path.with_suffix(".csv")
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(report, encoding="utf-8")
        # newline="" keeps the csv module's line endings untranslated.
        csv_path.write_text(trials_csv, encoding="utf-8", newline="")
    except OSError as exc:
        print(f"error: could not write results: {exc}", file=sys.stderr)
        # Falling back to stdout rather than returning: losing the report is the
        # failure this block exists to prevent.
        print()
        print(report)
        print(trials_csv)
        return 2
    if not args.out:
        print()
        print(report)
    print(f"\nWrote {path} and {csv_path}")

    if args.json:
        print(json.dumps([o.__dict__ for o in outcomes], indent=2))
    return 2 if failed is not None or refused else 0


if __name__ == "__main__":
    raise SystemExit(main())
