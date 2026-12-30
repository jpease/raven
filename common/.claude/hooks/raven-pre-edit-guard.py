#!/usr/bin/env python3
"""PreToolUse hook: deny edits to secret-like paths, ask about edits to the files that define
Raven's checks, and warn (without blocking) on high-churn paths.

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


_STRING = r""""(?:[^"\\]|\\.)*"|'[^']*'"""
_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"|\'([^\']*)\'')
#: A whole array of strings on one line, the shape the line reader can read.
_ONE_LINE_ARRAY = re.compile(rf"\[\s*(?:(?:{_STRING})\s*(?:,\s*(?:{_STRING})\s*)*(?:,\s*)?)?\]")
_PROTECTED_KEY = re.compile(r"\bprotected_paths\b")


def _decision(table: dict) -> str:
    decision = str(table.get("protected_paths_decision", "")).strip().strip("\"'").lower()
    return decision if decision in {"ask", "warn"} else "ask"


def parse_protected_paths(text: str) -> tuple[list[str], str, str]:
    """``[edit_guard]`` from raw config text: (patterns, decision, problem).

    ``protected_paths`` is a TOML array of strings; each is an ``fnmatch``
    glob against the edited path relative to the repository root, where ``*``
    crosses directory separators, so ``migrations/*`` covers the whole tree
    beneath it. ``protected_paths_decision`` is ``"ask"`` (default) or
    ``"warn"``. ``problem`` says why a ``protected_paths`` value could not be
    read, and is empty otherwise. The Pause-And-Ask categories in ``AGENTS.md``
    are prose, and this is the backstop for the ones a project can spell as
    paths.

    ``tomllib`` reads the file. Where it is missing (before Python 3.11) or
    rejects the text, the shared line reader recovers the decision and any
    one-line array.
    """
    try:
        import tomllib

        data = tomllib.loads(text)
    except ImportError:
        parsed, why = False, "this Python has no TOML parser; 3.11 or later has one"
    except ValueError as exc:
        parsed, why = False, f"invalid TOML: {exc}"
    else:
        parsed, why = True, "it is not an array of strings"

    try:
        raven_config = _raven_config_module()
    except (ImportError, OSError):
        raven_config = None
    strip = raven_config.strip_comment if raven_config else str.strip
    mentioned = any(_PROTECTED_KEY.search(strip(line)) for line in text.splitlines())

    if parsed:
        table = data.get("edit_guard", {})
        if not isinstance(table, dict):
            return [], "ask", why if mentioned else ""
        value = table.get("protected_paths", [])
        items = value if isinstance(value, list) else []
        patterns = [item for item in items if isinstance(item, str) and item]
        readable = isinstance(value, list) and all(isinstance(item, str) for item in items)
        return patterns, _decision(table), "" if readable else why

    table = raven_config.parse_config_text(text).get("edit_guard", {}) if raven_config else {}
    raw = table.get("protected_paths", "")
    complete = _ONE_LINE_ARRAY.fullmatch(raw) is not None
    patterns = [a or b for a, b in _QUOTED.findall(raw) if a or b] if complete else []
    # Without a parser a complete array is all there is to read; invalid TOML
    # is reported even then.
    readable = not mentioned or (complete and why.startswith("this Python"))
    return patterns, _decision(table), "" if readable else why


def read_protected_paths() -> tuple[list[str], str, str]:
    """``parse_protected_paths`` of the install's ``.raven/config.toml``; empty when absent."""
    try:
        text = (_project_root() / ".raven" / "config.toml").read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError):
        return [], "ask", ""
    except (OSError, UnicodeDecodeError) as exc:
        return [], "ask", f"the file could not be opened: {exc}"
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


#: The files that switch Raven's checks on and off, or are those checks, for each
#: adapter. Matched against the whole path below a checkout root, ignoring case
#: (macOS file names are case-insensitive). The scripts listed are the ones a
#: hook runs or imports.
_HOOK_SCRIPTS = ("raven-capability-roster.py", "raven-session.py", "raven-tool-check.py")
ENFORCEMENT_PATHS = [
    ".raven/config.toml",
    ".raven/git-hooks/*",
    ".claude/settings*.json",
    ".claude/hooks/*",
    ".codex/config.toml",
    ".codex/hooks.json",
    ".codex/hooks/*",
    ".codex/rules/*",
    ".agents/hooks.json",
    ".agents/hooks/*",
    *(f"{a}/scripts/{name}" for a in (".agents", ".claude", ".codex") for name in _HOOK_SCRIPTS),
]


def _checkout_roots(root: Path) -> list[Path]:
    """``root``, plus the main checkout and linked worktrees of its repository.

    Read from git's own metadata, so no subprocess runs. Without readable
    metadata the answer is ``root`` alone.
    """
    roots = [root]
    try:
        common = root / ".git"
        if common.is_file():
            gitdir = common.read_text(encoding="utf-8").partition("gitdir:")[2].strip()
            private = root / gitdir
            common = private / (private / "commondir").read_text(encoding="utf-8").strip()
        common = common.resolve()
        if common.name == ".git":
            roots.append(common.parent)
        for pointer in common.glob("worktrees/*/gitdir"):
            linked = pointer.parent / pointer.read_text(encoding="utf-8").strip()
            roots.append(linked.resolve().parent)
    except (OSError, UnicodeDecodeError):
        pass
    return roots


def _folded(path: str | Path) -> str:
    return str(path).replace("\\", "/").casefold()


def is_enforcement_file(path: str, root: Path) -> bool:
    """Whether ``path``, or the file it links to, is on ``ENFORCEMENT_PATHS`` in a checkout."""
    joined = os.path.join(root, path.replace("\\", "/"))
    targets = {_folded(os.path.normpath(joined)), _folded(os.path.realpath(joined))}
    # Cheap test at any depth first; only a candidate costs the worktree lookup.
    candidates = [
        target
        for target in targets
        if any(fnmatch.fnmatchcase(target, f"*/{pattern}") for pattern in ENFORCEMENT_PATHS)
    ]
    if not candidates:
        return False
    prefixes = [_folded(checkout).rstrip("/") + "/" for checkout in _checkout_roots(root)]
    return any(
        fnmatch.fnmatchcase(target[len(prefix) :], pattern)
        for target in candidates
        for prefix in prefixes
        if target.startswith(prefix)
        for pattern in ENFORCEMENT_PATHS
    )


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

    patterns, decision, problem = read_protected_paths()
    # Enforcement files and `.npmrc` (tokens, but also registry config) are
    # edited for good reasons too, so they follow the configured decision rather
    # than the hard deny above. They are built-in rules, not `protected_paths`
    # entries, so they get their own wording.
    matches: list[tuple[str, str]] = []
    enforcement: list[str] = []
    builtin: list[str] = []
    root = _project_root()
    for path in paths:
        anchored = _anchored(path, payload)
        relative = relative_to_root(anchored, root)
        pattern = matching_protected_pattern(relative, patterns)
        if pattern is not None:
            matches.append((relative, pattern))
        elif is_enforcement_file(anchored, root):
            enforcement.append(relative)
        elif matching_protected_pattern(relative, [".npmrc"]) is not None:
            builtin.append(relative)
    if matches or enforcement or builtin or problem:
        parts: list[str] = []
        if problem:
            parts.append(
                "[edit_guard] protected_paths in .raven/config.toml could not be read "
                f"({problem}), so paths listed there may be unprotected. Pause and ask before "
                "editing until the setting is fixed."
            )
        if matches:
            listing = "; ".join(f"{relative} matches `{pattern}`" for relative, pattern in matches)
            parts.append(
                f"{listing} in .raven/config.toml [edit_guard] "
                "protected_paths. Pause and ask before editing it unless the user "
                "already approved this change."
            )
        if enforcement:
            parts.append(
                f"{', '.join(enforcement)} is a built-in Raven rule for the files that define "
                "Raven's checks. Pause and ask before editing it unless the user already "
                "approved this change. To change this decision, set [edit_guard] "
                "protected_paths_decision in .raven/config.toml."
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
