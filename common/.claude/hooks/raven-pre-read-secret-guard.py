#!/usr/bin/env python3
"""PreToolUse hook: deny a ``Read`` or ``read_file`` of a secret-bearing path.

Secret-path denial lives in a hook rather than in ``Read(...)`` entries in
``permissions.deny``. Those rules use gitignore semantics, where a bare
filename matches at any depth (``Read(*.pem)`` covers every ``.pem``). Claude
Code 2.1.259 evaluated a Bash command's implied read scope against the same
rules at *directory* granularity, so a recursive read of the repository root
escalated because some ``.pem`` *could* exist inside it. Every ``rg`` and
``grep`` at the root prompted, which trains approval reflex -- the opposite of
what a secrets guard is for. 2.1.260 reverted that behavior.

A settings-only fix does not exist. Rules evaluate deny -> ask -> allow
(``raven-guardrails.md``), so no ``permissions.allow`` entry can carry an
exception to a deny, and anchoring the globs so they stop matching at depth
would trade the prompt for a real hole (``packages/api/.env`` would stop being
covered). A hook is the one place that sees the *concrete path* a read is
about, so it can refuse ``.env`` while saying nothing about a directory scan
that might contain one.

The hook covers Claude ``Read`` and Antigravity ``read_file``, which
``.agents/hooks/raven-agy-hook.py`` hands it as a ``Read``. No hook covers a
read through Bash (``cat .env``). Codex has no Read tool, so it is not wired
there.

A source file that only has a secret's name, such as ``pkg/secrets.py``, is
allowed unless git ignores it; see ``is_committable_source``.

``[hooks] block_secret_reads = false`` in ``.raven/config.toml`` turns this off,
the same shape ``block_gate_relaxation`` uses: a repository-level decision made
in the open and reviewable as a config change.
"""

from __future__ import annotations

import fnmatch
import importlib.util
import json
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path

# Lowercase only: `matches()` casefolds the path before comparing.
# Ported one-for-one from the `Read()` deny entries this replaces. Matched
# against the path's basename, and separately against each directory segment
# for the container names, which is what `secret/**` expressed before.
_SECRET_FILE_GLOBS = (
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.crt",
    "*.cer",
    ".env",
    ".env.*",
    ".envrc",
    "secret",
    "secrets",
    "secret.*",
    "secrets.*",
    "credential",
    "credentials",
    "credential.*",
    "credentials.*",
    # SSH private keys have no extension, so `*.key` misses them. `.pub` is
    # exempted in `matches()`.
    "id_*",
    ".netrc",
    ".git-credentials",
    ".pypirc",
)

#: Files that often hold a token but are also legitimately edited (`.npmrc`
#: carries registry config). They follow `[edit_guard] protected_paths_decision`
#: (`ask` by default, `warn`) instead of a hard deny.
_TOKEN_FILE_GLOBS = (".npmrc",)

#: Directory names whose contents were covered by `secret/**`-style rules.
_SECRET_DIRS = frozenset({"secret", "secrets", "credential", "credentials"})


def _load_payload() -> dict | None:
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return None
    return payload if isinstance(payload, dict) else None


def _fold(segment: str) -> str:
    """Casefold and drop trailing dots/spaces: Windows resolves `.env.` and `.env ` to `.env`."""
    return segment.rstrip(" .").casefold()


def matches(file_path: str) -> str | None:
    """The rule a path trips, or None. Directory segments count, as `secret/**` did.

    Matching is case-insensitive: macOS and Windows filesystems are, so `.ENV`
    opens `.env`. Every glob and directory name above must stay lowercase.
    """
    path = Path(file_path)
    name = _fold(path.name)
    for glob in _SECRET_FILE_GLOBS:
        if glob == "id_*" and name.endswith(".pub"):
            continue
        if fnmatch.fnmatchcase(name, glob):
            return glob
    for segment in path.parts[:-1]:
        folded = _fold(segment)
        if folded in _SECRET_DIRS:
            return f"{folded}/**"
    return None


#: Rules that ordinary modules also match by name (`secrets.py`, `id_map.go`).
_MODULE_NAME_RULES = frozenset({"secret.*", "secrets.*", "credential.*", "credentials.*", "id_*"})


def _is_source_module(file_path: str, rule: str, start: Path) -> bool:
    """Whether a name rule caught source code that git would carry, outside a secrets directory."""
    path = start / file_path
    if rule not in _MODULE_NAME_RULES or any(
        _fold(segment) in _SECRET_DIRS for segment in Path(file_path).parts[:-1]
    ):
        return False
    try:
        return _raven_config_module().is_committable_source(path)
    except (ImportError, OSError):
        return False


def is_token_file(file_path: str) -> bool:
    """Whether the path is a file that follows the configured decision mode, not a hard deny."""
    name = _fold(Path(file_path).name)
    return any(fnmatch.fnmatchcase(name, glob) for glob in _TOKEN_FILE_GLOBS)


def _raven_config_module():
    """Import the shared ``raven_config.py`` that ships in the same hooks component."""
    path = Path(__file__).resolve().parents[2] / ".raven" / "git-hooks" / "lib" / "raven_config.py"
    name = "raven_config_for_secret_guard"
    spec = importlib.util.spec_from_file_location(
        name, path, loader=SourceFileLoader(name, str(path))
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"could not load raven_config from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _config_values(start: Path) -> dict | None:
    """The nearest `.raven/config.toml` as parsed sections; None when absent or unreadable."""
    for candidate in (start, *start.parents):
        config = candidate / ".raven" / "config.toml"
        if not config.is_file():
            continue
        try:
            raven_config = _raven_config_module()
        except (ImportError, OSError):
            return None
        try:
            return raven_config.read_config(config) or {}
        except raven_config.RavenConfigError:
            return None
    return None


def _enabled(start: Path) -> bool:
    """Whether `[hooks] block_secret_reads` is on. Fails closed: only an explicit false disables."""
    values = _config_values(start)
    if values is None:
        return True
    value = values.get("hooks", {}).get("block_secret_reads")
    return not (isinstance(value, str) and _raven_config_module().parse_bool(value) is False)


def _decision(start: Path) -> str:
    """`[edit_guard] protected_paths_decision`: `ask` (default) or `warn`."""
    values = _config_values(start)
    raw = (values or {}).get("edit_guard", {}).get("protected_paths_decision", "")
    decision = raw.strip().strip("\"'").lower() if isinstance(raw, str) else ""
    return decision if decision in {"ask", "warn"} else "ask"


def _deny(reason: str) -> int:
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": reason,
                }
            }
        )
    )
    return 0


def _token_file(file_path: str, decision: str) -> int:
    reason = (
        f"{file_path} often holds a registry auth token. Raven asks before reading it into the "
        "transcript; if the user has not approved this, stop and ask rather than reading it "
        "through another tool or command."
    )
    output = {"hookEventName": "PreToolUse"}
    if decision == "warn":
        output["additionalContext"] = reason
    else:
        output["permissionDecision"] = "ask"
        output["permissionDecisionReason"] = reason
    print(json.dumps({"hookSpecificOutput": output}))
    return 0


def _target_path(payload: dict) -> str | None:
    """Return the path a read names."""
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    return tool_input.get("file_path") or tool_input.get("path")


def main() -> int:
    """Deny a Read whose target matches one of the ported secret rules."""
    payload = _load_payload()
    if payload is None:
        return 0
    file_path = _target_path(payload)
    if not isinstance(file_path, str) or not file_path:
        return 0

    rule = matches(file_path)
    token_file = rule is None and is_token_file(file_path)
    if rule is None and not token_file:
        return 0

    cwd = payload.get("cwd")
    start = Path(cwd) if isinstance(cwd, str) and cwd else Path.cwd()
    if not _enabled(start):
        return 0

    if rule is None:
        return _token_file(file_path, _decision(start))

    if _is_source_module(file_path, rule, start):
        return 0

    return _deny(
        f"{file_path} matches the secret-file rule `{rule}`. Raven blocks reading credential "
        "material into the transcript. Stop and tell the user which file was blocked; do not "
        "read it through another tool or command. If the file holds no secrets (an example or "
        "fixture), the user can rename it or set `block_secret_reads = false` under `[hooks]` "
        "in `.raven/config.toml`."
    )


if __name__ == "__main__":
    raise SystemExit(main())
