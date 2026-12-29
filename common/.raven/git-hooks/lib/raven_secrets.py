"""Which paths hold secrets, and what Raven answers when an agent reads one.

Shared by ``raven-pre-read-secret-guard.py`` (Claude ``Read``, Antigravity
``read_file``) and ``raven-pre-bash-guard.py`` (``cat .env``) so both follow one
policy. It lives here because every host installs this directory, while the read
guard is not installed for Codex, which has no Read tool.

``[hooks] block_secret_reads = false`` in ``.raven/config.toml`` turns both off,
the same shape ``block_gate_relaxation`` uses: a repository-level decision made
in the open and reviewable as a config change.
"""

from __future__ import annotations

import fnmatch
import importlib.util
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path
from typing import NamedTuple

# Lowercase only: `matches()` casefolds the path before comparing. Matched
# against the path's basename.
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

#: Templates that are meant to be committed. Listed by exact name, so a variant
#: that holds real values, such as `.env.prod`, still matches `.env.*`.
_EXAMPLE_FILES = frozenset({".env.example", ".env.sample", ".env.template"})

#: Files that often hold a token but are also legitimately edited (`.npmrc`
#: carries registry config). They follow `[edit_guard] protected_paths_decision`
#: (`ask` by default, `warn`) instead of a hard deny.
_TOKEN_FILE_GLOBS = (".npmrc",)

#: Directory names whose contents are all treated as secret.
_SECRET_DIRS = frozenset({"secret", "secrets", "credential", "credentials"})

#: Rules that ordinary modules also match by name (`secrets.py`, `id_map.go`).
_MODULE_NAME_RULES = frozenset({"secret.*", "secrets.*", "credential.*", "credentials.*", "id_*"})


class Finding(NamedTuple):
    """A path the policy covers. ``rule`` is None for a token file, which asks instead of denying."""

    path: str
    rule: str | None


def _fold(segment: str) -> str:
    """Casefold and drop trailing dots/spaces: Windows resolves `.env.` and `.env ` to `.env`."""
    return segment.rstrip(" .").casefold()


def matches(file_path: str) -> str | None:
    """The rule a path trips, or None. A secrets directory anywhere in the path counts.

    Matching is case-insensitive: macOS and Windows filesystems are, so `.ENV`
    opens `.env`. Every glob and directory name above must stay lowercase.
    """
    path = Path(file_path)
    name = _fold(path.name)
    if name not in _EXAMPLE_FILES:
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


def is_token_file(file_path: str) -> bool:
    """Whether the path is a file that follows the configured decision mode, not a hard deny."""
    name = _fold(Path(file_path).name)
    return any(fnmatch.fnmatchcase(name, glob) for glob in _TOKEN_FILE_GLOBS)


def find_secret(file_path: str, start: Path) -> Finding | None:
    """What the policy says about reading ``file_path``, resolved against ``start``."""
    rule = matches(file_path)
    if rule is not None:
        return None if _is_source_module(file_path, rule, start) else Finding(file_path, rule)
    return Finding(file_path, None) if is_token_file(file_path) else None


def _is_source_module(file_path: str, rule: str, start: Path) -> bool:
    """Whether a name rule caught source code that git would carry, outside a secrets directory."""
    if rule not in _MODULE_NAME_RULES or any(
        _fold(segment) in _SECRET_DIRS for segment in Path(file_path).parts[:-1]
    ):
        return False
    try:
        return _raven_config_module().is_committable_source(start / file_path)
    except (ImportError, OSError):
        return False


def _raven_config_module():
    """Import the ``raven_config.py`` sibling shipped in this same directory."""
    path = Path(__file__).resolve().parent / "raven_config.py"
    name = "raven_config_for_secrets"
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


def enabled(start: Path) -> bool:
    """Whether `[hooks] block_secret_reads` is on. Fails closed: only an explicit false disables."""
    values = _config_values(start)
    if values is None:
        return True
    value = values.get("hooks", {}).get("block_secret_reads")
    return not (isinstance(value, str) and _raven_config_module().parse_bool(value) is False)


def token_decision(start: Path) -> str:
    """`[edit_guard] protected_paths_decision`: `ask` (default) or `warn`."""
    values = _config_values(start)
    raw = (values or {}).get("edit_guard", {}).get("protected_paths_decision", "")
    decision = raw.strip().strip("\"'").lower() if isinstance(raw, str) else ""
    return decision if decision in {"ask", "warn"} else "ask"


def deny_reason(finding: Finding) -> str:
    """Why a read was refused. Names no other way to read the file."""
    return (
        f"{finding.path} matches the secret-file rule `{finding.rule}`. Raven blocks reading "
        "credential material into the transcript. Stop and tell the user which file was blocked; "
        "do not read it through another tool or command. If the file holds no secrets (an example "
        "or fixture), the user can rename it or set `block_secret_reads = false` under `[hooks]` "
        "in `.raven/config.toml`."
    )


def token_file_output(finding: Finding, decision: str) -> dict:
    """The hook answer for a token file: ``ask``, or context when ``decision`` is ``warn``."""
    reason = (
        f"{finding.path} often holds a registry auth token. Raven asks before reading it into the "
        "transcript; if the user has not approved this, stop and ask rather than reading it "
        "through another tool or command."
    )
    output = {"hookEventName": "PreToolUse"}
    if decision == "warn":
        output["additionalContext"] = reason
    else:
        output["permissionDecision"] = "ask"
        output["permissionDecisionReason"] = reason
    return {"hookSpecificOutput": output}
