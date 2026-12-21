#!/usr/bin/env python3
"""PreToolUse hook: once per session, say when the first test run covers the whole suite.

``AGENTS.md`` asks for the narrowest relevant test first, then the full gate
once it passes. That line is prose, and the eval's ``narrowest-test-first``
scenario is the only thing that checks whether an agent followed it. This is
the mechanical half: on the session's first test command, if it names no
file, test, or filter, one advisory sentence is added to the agent's context.
Nothing is denied -- running the whole suite first is sometimes the right
call -- and nothing is said again for the rest of the session, because a
whole-suite run *after* a narrow one is exactly the broadening step the
guidance asks for.

Shared byte-for-byte between the Claude and Codex adapters: both deliver
``hookSpecificOutput.additionalContext`` from a PreToolUse command hook, and
both put ``session_id`` in the payload, which is what makes "first in this
session" answerable. The stamp lives in a private per-user directory under the temp directory,
never in the repository. No ``session_id`` means no stamp and therefore no nudge, rather
than a nudge on every test command.
"""

from __future__ import annotations

import contextlib
import getpass
import json
import os
import re
import shlex
import stat
import sys
import tempfile
from pathlib import Path

STAMP_PREFIX = "raven-test-scope-"

# Tokens that wrap a runner without changing what it runs.
_WRAPPERS = frozenset({"rtk", "uv", "run", "poetry", "pipenv", "bundle", "exec", "npx", "bunx"})
_INTERPRETERS = frozenset(
    {
        "python",
        "python3",
        "python3.9",
        "python3.10",
        "python3.11",
        "python3.12",
        "python3.13",
        "python3.14",
        "python3.15",
        "py",
    }
)

# (runner tokens) -> whole-suite when nothing narrowing follows them.
_RUNNERS: tuple[tuple[str, ...], ...] = (
    ("pytest",),
    ("unittest",),
    ("just", "test"),
    ("just", "check"),
    ("cargo", "test"),
    ("cargo", "nextest", "run"),
    ("go", "test"),
    ("npm", "test"),
    ("npm", "run", "test"),
    ("pnpm", "test"),
    ("pnpm", "run", "test"),
    ("yarn", "test"),
    ("swift", "test"),
    ("mix", "test"),
    ("rspec",),
    ("busted",),
    ("vitest",),
    ("jest",),
)

# Flags that select a subset. Anything positional that is not a whole-tree
# spelling also counts as narrowing.
_NARROWING_FLAGS = frozenset(
    {"-k", "-m", "-run", "--run", "--filter", "-p", "--package", "--test", "--only", "-t"}
)
_WHOLE_TREE = frozenset({".", "./...", "..."})


def _load_payload() -> dict | None:
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return None
    return payload if isinstance(payload, dict) else None


_SEPARATORS = frozenset({"&&", "||", ";", "|", "|&", "&", "(", ")"})
_REDIRECT_CHARS = frozenset("<>&|")


def _is_redirect(token: str) -> bool:
    return bool(token) and set(token) <= _REDIRECT_CHARS and ("<" in token or ">" in token)


def _strip_redirections(tokens: list[str]) -> list[str]:
    """Drop redirection operators, their targets, and a leading fd (`2` in `2>&1`)."""
    kept: list[str] = []
    skip = False
    for index, token in enumerate(tokens):
        if skip:
            skip = False
            continue
        if _is_redirect(token):
            skip = True
            continue
        if token.isdigit() and index + 1 < len(tokens) and _is_redirect(tokens[index + 1]):
            continue
        kept.append(token)
    return kept


def _segments(command: str) -> list[list[str]]:
    """Simple commands of a shell line, split on control operators, redirections removed.

    Quoted operators stay inside one token, so ``echo 'a && pytest'`` is a
    single argument. Unbalanced quotes fall back to a regex split.
    """
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        parts = re.split(r"\s*(?:&&|\|\||;|\|)\s*", command.strip())
        return [part.split() for part in parts if part.split()]
    segments: list[list[str]] = []
    current: list[str] = []
    for token in tokens:
        if token in _SEPARATORS:
            segments.append(current)
            current = []
        else:
            current.append(token)
    segments.append(current)
    return [cleaned for cleaned in (_strip_redirections(seg) for seg in segments) if cleaned]


def _normalize(tokens: list[str]) -> list[str]:
    """Tokens past env assignments, wrappers, and ``python -m``."""
    tokens = list(tokens)
    while tokens and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0]):
        tokens.pop(0)
    while tokens and tokens[0] in _WRAPPERS:
        tokens.pop(0)
        # `uv run --group dev pytest`: drop the wrapper's own options.
        while tokens and tokens[0].startswith("-"):
            flag = tokens.pop(0)
            if flag in {"--group", "--with", "--python", "-p"} and tokens:
                tokens.pop(0)
    if len(tokens) >= 2 and tokens[0] in _INTERPRETERS and tokens[1] == "-m":
        tokens = tokens[2:]
    return tokens


_UNITTEST_WHOLE_PATTERN = re.compile(r"test_?\*(\.py)?")


def _classify_unittest_discover(options: list[str]) -> str:
    """Scope of ``unittest discover``, whose ``-s`` and ``-t`` say where to look, not what to run."""
    for index, option in enumerate(options):
        if option == "-k":
            return "narrow"
        if option in {"-p", "--pattern"}:
            pattern = "".join(options[index + 1 : index + 2])
            if not _UNITTEST_WHOLE_PATTERN.fullmatch(pattern):
                return "narrow"
    return "whole"


def classify(command: str) -> str | None:
    """``"whole"``, ``"narrow"``, or None when this is not a test command."""
    for segment in _segments(command):
        tokens = _normalize(segment)
        for runner in _RUNNERS:
            if tuple(tokens[: len(runner)]) == runner:
                rest = tokens[len(runner) :]
                break
        else:
            continue
        break
    else:
        return None
    if runner == ("unittest",) and rest[:1] == ["discover"]:
        return _classify_unittest_discover(rest[1:])
    if any(
        flag in _NARROWING_FLAGS or flag.startswith(("-k=", "--filter=", "-run=")) for flag in rest
    ):
        return "narrow"
    positional = [token for token in rest if not token.startswith("-") and token != "--"]
    if any(token not in _WHOLE_TREE for token in positional):
        return "narrow"
    return "whole"


def _private_directory(prefix: str) -> Path | None:
    """A per-user ``<tempdir>/<prefix>-<uid>`` directory only this user can use, or None.

    The shared temp directory may be world-writable, so another user can plant a
    directory or symlink at the expected name. An existing entry is accepted
    only when it is a real directory owned by this user with mode ``0o700``.
    """
    if hasattr(os, "getuid"):
        owner: int | str = os.getuid()
    else:
        owner = "".join(ch for ch in getpass.getuser() if ch.isalnum() or ch in "-_") or "user"
    path = Path(tempfile.gettempdir()) / f"{prefix}-{owner}"
    try:
        with contextlib.suppress(FileExistsError):
            os.mkdir(path, 0o700)
        info = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISDIR(info.st_mode):
        return None
    if hasattr(os, "getuid") and (info.st_uid != owner or stat.S_IMODE(info.st_mode) != 0o700):
        return None
    return path


def _claim_stamp(session_id: str, verdict: str) -> bool:
    """Create this session's stamp; False when it exists or cannot be made safely."""
    directory = _private_directory(STAMP_PREFIX.rstrip("-"))
    if directory is None:
        return False
    safe = "".join(ch for ch in session_id if ch.isalnum() or ch in "-_")[:64]
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(directory / safe, flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(verdict)
    except OSError:
        return False
    return True


def main() -> int:
    """Read the PreToolUse payload; nudge once if the session's first test run is whole-suite."""
    payload = _load_payload()
    if payload is None:
        return 0
    tool_input = payload.get("tool_input") or {}
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    session_id = payload.get("session_id")
    if not isinstance(command, str) or not isinstance(session_id, str) or not session_id:
        return 0

    verdict = classify(command)
    if verdict is None:
        return 0
    if not _claim_stamp(session_id, verdict):
        return 0
    if verdict != "whole":
        return 0

    message = (
        "This is the session's first test run and it covers the whole "
        "suite. Raven asks for the narrowest relevant test first, then "
        "the full gate once it passes. Continue if the whole suite is "
        "what this step needs."
    )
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
