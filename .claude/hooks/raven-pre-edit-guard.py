#!/usr/bin/env python3
"""PreToolUse hook: deny edits to secret-like paths, and warn (without blocking) on high-churn ones.

Denial output is shaped differently for Claude (stderr + exit 2) vs Codex (a
``hookSpecificOutput`` JSON payload on stdout, exit 0) -- see `_deny` and
`_is_codex_hook` -- since the two hosts expect different denial protocols.
"""

from __future__ import annotations

import fnmatch
import importlib.util
import json
import os
import os.path
import re
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path


def _load_payload() -> dict | None:
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return None
    # Valid JSON of the wrong shape (a list, a bare string, a number) is still
    # unusable: returning it would break the `dict` contract below and raise on
    # `.get`. That is the one parseable input that would traceback instead of
    # failing open, on every tool call.
    return payload if isinstance(payload, dict) else None


_PATCH_HEADER = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$")


def _patch_paths(text: str) -> list[str]:
    """Every file a Codex ``apply_patch`` payload adds, updates, deletes, or moves to.

    Headers are matched on the stripped line, as Codex's own parser does. An
    add-hunk content line starts with ``+``, so it never matches. ``*** Environment
    ID:`` names a remote executor, not a file, and is not captured.
    """
    paths: list[str] = []
    for line in text.splitlines():
        match = _PATCH_HEADER.match(line.strip())
        if match is None:
            continue
        path = match.group(1).strip()
        if path and path not in paths:
            paths.append(path)
    return paths


def _extract_paths(payload: dict) -> list[str]:
    tool_input = payload.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        return []
    command = tool_input.get("command")
    if payload.get("tool_name") == "apply_patch" and isinstance(command, str):
        return _patch_paths(command)
    path = tool_input.get("file_path") or tool_input.get("path") or payload.get("file_path")
    return [path] if path and isinstance(path, str) else []


def _anchored(path: str, payload: dict) -> str:
    """``path`` joined onto the payload ``cwd`` when it is relative and ``cwd`` is absolute."""
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and os.path.isabs(cwd) and not os.path.isabs(path):
        return os.path.join(cwd, path)
    return path


def _is_codex_hook(payload: dict) -> bool:
    return "hook_event_name" in payload or "tool_name" in payload


def _adapter_directory_name() -> str:
    """``.claude``, ``.codex``, or ``.agents``, from the path this hook was installed at.

    Read without resolving symlinks, like ``raven-session-checkpoint.py``: in
    the template the Codex and Antigravity copies are links into ``.claude/hooks/``,
    and adapter identity follows the path the host invoked, not where the bytes
    live. Anything else answers ``.claude``, the host that supports the most.
    """
    try:
        name = Path(os.path.abspath(__file__)).parents[1].name
    except IndexError:
        return ".claude"
    return name if name in {".agents", ".claude", ".codex"} else ".claude"


def _project_root() -> Path:
    """Two parents above ``<root>/.claude/hooks/`` (or ``.codex/hooks/``)."""
    return Path(__file__).resolve().parents[2]


def _raven_config_module():
    path = _project_root() / ".raven" / "git-hooks" / "lib" / "raven_config.py"
    spec = importlib.util.spec_from_file_location(
        "raven_config_for_edit_guard",
        path,
        loader=SourceFileLoader("raven_config_for_edit_guard", str(path)),
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"could not load raven_config from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"|\'([^\']*)\'')


def parse_protected_paths(text: str) -> tuple[list[str], str]:
    """``[edit_guard]`` from raw config text: (patterns, decision).

    ``protected_paths`` is a TOML array of strings; each is an ``fnmatch``
    glob against the edited path relative to the repository root, where ``*``
    crosses directory separators, so ``migrations/*`` covers the whole tree
    beneath it. ``protected_paths_decision`` is ``"ask"`` (default) or
    ``"warn"``. The Pause-And-Ask categories in ``AGENTS.md`` are
    prose, and this is the backstop for the ones a project can spell as paths.
    """
    try:
        raven_config = _raven_config_module()
    except (ImportError, OSError):
        return [], "ask"
    section = raven_config.parse_config_text(text).get("edit_guard", {})
    raw = section.get("protected_paths", "")
    patterns = [a or b for a, b in _QUOTED.findall(raw) if (a or b)]
    decision = section.get("protected_paths_decision", "").strip().strip("\"'").lower()
    return patterns, decision if decision in {"ask", "warn"} else "ask"


def read_protected_paths() -> tuple[list[str], str]:
    """``[edit_guard]`` from the install's ``.raven/config.toml``; empty when absent."""
    try:
        text = (_project_root() / ".raven" / "config.toml").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return [], "ask"
    return parse_protected_paths(text)


def relative_to_root(path: str, root: Path) -> str:
    """``path`` relative to ``root`` when it lies inside it; otherwise as given."""
    normalized = os.path.normpath(path.replace("\\", "/"))
    if not os.path.isabs(normalized):
        return normalized
    try:
        return os.path.relpath(normalized, str(root))
    except ValueError:
        return normalized


def matching_protected_pattern(relative: str, patterns: list[str]) -> str | None:
    """The first pattern ``relative`` matches, anchored at the root or any directory below it."""
    for pattern in patterns:
        if fnmatch.fnmatch(relative, pattern) or fnmatch.fnmatch(relative, f"*/{pattern}"):
            return pattern
    return None


def _context(message: str, payload: dict | None = None) -> None:
    """Add ``message`` to the agent's context without blocking, on any host."""
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "additionalContext": message,
                }
            }
        )
    )


def _ask(message: str) -> None:
    """Escalate the edit to the user. Claude Code and Antigravity; Codex has no ``ask`` yet."""
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "ask",
                    "permissionDecisionReason": message,
                }
            }
        )
    )


# Hoisted to module level (rather than a local inside `main()`) so tests --
# and the native `permissions.deny` drift check in particular -- can read the
# real deny/warn tiers instead of restating them. Zero behavior change: same
# lists, same order, just reachable from outside `main()`.
BLOCKED = [
    r"\.pem$",
    r"\.key$",
    r"\.p12$",
    r"\.pfx$",
    r"\.crt$",
    r"\.cer$",
    # `.env` is the spelling projects use *least* for real values: the committed
    # template is `.env.example` and the secrets live in `.env.local`,
    # `.env.production`, `.env.development`. `.envrc` (direnv) is a shell script
    # that commonly exports them.
    r"(^|/)\.env(\.[^/]*)?$",
    r"(^|/)\.envrc$",
    # Anchored to a path segment: a bare `secrets` substring also blocks
    # `docs/how-we-handle-secrets.md` and any `test_secrets_helper.py`.
    r"(^|/)secrets?(\.|/|$)",
    # Anchored to a path segment, same shape as `secrets` above: a bare
    # `credentials` substring also blocked `docs/credentials-design.md`,
    # `tests/test_credentials_helper.py`, and `src/credentialsProvider.ts`.
    r"(^|/)credentials?(\.|/|$)",
    # SSH private keys (`id_rsa`, `id_ed25519`, ...), not the `.pub` halves.
    r"(^|/)id_(?!.*\.pub$)[^/]*$",
    r"(^|/)\.netrc$",
    r"(^|/)\.git-credentials$",
    r"(^|/)\.pypirc$",
]
#: The `BLOCKED` entries that ordinary modules also match by name (`secrets.py`,
#: `id_map.go`).
_MODULE_NAME_PREFIXES = ("(^|/)secrets?", "(^|/)credentials?", "(^|/)id_")
MODULE_NAME_RULES = [p for p in BLOCKED if p.startswith(_MODULE_NAME_PREFIXES)]
CAUTION = [
    r"(^|/)migrations/",
    r"(^|/)generated/",
    r"(^|/)package-lock\.json$",
    r"(^|/)pnpm-lock\.yaml$",
    r"(^|/)yarn\.lock$",
    r"(^|/)Cargo\.lock$",
    r"(^|/)uv\.lock$",
    r"(^|/)poetry\.lock$",
    r"(^|/)go\.sum$",
    r"(^|/)Gemfile\.lock$",
    r"(^|/)mix\.lock$",
    r"(^|/)Package\.resolved$",
    r"(^|/)Podfile\.lock$",
]


def _deny(message: str, payload: dict) -> int:
    if _is_codex_hook(payload):
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": message,
                    }
                }
            )
        )
        return 0
    print(message, file=sys.stderr)
    return 2


def _is_source_module(norm: str, payload: dict) -> bool:
    """Whether a blocked path is source code that git would carry, caught only by its name."""
    directory = os.path.dirname(norm)
    if any(
        re.search(pattern, norm, re.IGNORECASE)
        for pattern in BLOCKED
        if pattern not in MODULE_NAME_RULES
    ) or any(re.search(pattern, f"{directory}/x", re.IGNORECASE) for pattern in BLOCKED):
        return False
    try:
        return _raven_config_module().is_committable_source(Path(_anchored(norm, payload)))
    except (ImportError, OSError):
        return False


def main() -> int:
    """Read the hook payload from stdin and deny or warn based on the edited path."""
    payload = _load_payload()
    if payload is None:
        return 0

    paths = _extract_paths(payload)
    if not paths:
        return 0

    # Collapse `..` traversal lexically (no filesystem access -- this must stay
    # fast and side-effect-free, unlike Path.resolve()) *after* the backslash
    # swap, so Windows-style input (`src\..\.env`) normalizes the same as
    # POSIX input. os.path.normpath never introduces a leading "./" for a
    # plain relative path on a POSIX host, so it does not break the `(^|/)`
    # anchors below (verified: normpath("docs/credentials-design.md") ==
    # "docs/credentials-design.md", normpath(".env") == ".env"). The path is
    # matched as written, not joined onto the session `cwd`, so a session
    # directory such as `.../secrets/app` does not block every relative edit.
    normalized = {path: os.path.normpath(path.replace("\\", "/")) for path in paths}

    blocked = [
        path
        for path, norm in normalized.items()
        if any(re.search(pattern, norm, re.IGNORECASE) for pattern in BLOCKED)
        and not _is_source_module(norm, payload)
    ]
    if blocked:
        return _deny(
            "Protected file path. Confirm intent before editing: " + ", ".join(blocked), payload
        )

    patterns, decision = read_protected_paths()
    # `.npmrc` holds tokens but is also edited for registry config, so it
    # follows the configured decision rather than the hard deny above. It is a
    # built-in rule, not a `protected_paths` entry, so it gets its own wording.
    matches: list[tuple[str, str]] = []
    builtin: list[str] = []
    for path in paths:
        relative = relative_to_root(_anchored(path, payload), _project_root())
        pattern = matching_protected_pattern(relative, patterns)
        if pattern is not None:
            matches.append((relative, pattern))
        elif matching_protected_pattern(relative, [".npmrc"]) is not None:
            builtin.append(relative)
    if matches or builtin:
        parts: list[str] = []
        if matches:
            listing = "; ".join(f"{relative} matches `{pattern}`" for relative, pattern in matches)
            parts.append(
                f"{listing} in .raven/config.toml [edit_guard] "
                "protected_paths. Pause and ask before editing it unless the user "
                "already approved this change."
            )
        if builtin:
            parts.append(
                f"{', '.join(builtin)} is a built-in Raven rule for files that often hold "
                "registry tokens, not a protected_paths entry. Pause and ask before editing it "
                "unless the user already approved this change. To change this decision, set "
                "[edit_guard] protected_paths_decision in .raven/config.toml."
            )
        message = " ".join(parts)
        if decision == "ask" and _adapter_directory_name() in {".agents", ".claude"}:
            _ask(message)
        else:
            _context(message, payload)
        return 0

    cautioned = [
        path
        for path, norm in normalized.items()
        if any(re.search(pattern, norm, re.IGNORECASE) for pattern in CAUTION)
    ]
    if cautioned:
        _context(
            "High-churn or generated/protected path. Edit only when required: "
            + ", ".join(cautioned),
            payload,
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
