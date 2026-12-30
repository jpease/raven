#!/usr/bin/env python3
r"""Shared, minimal ``.raven/config.toml`` text parsing for Raven's shipped scripts.

A second, smaller reader beside the installer's ``scripts/raven_lib/config.py``,
which parses the same file with ``tomllib`` and rejects invalid TOML. Shipped
scripts run inside a destination repository as standalone files, so they cannot
import ``raven_lib``. They cannot use ``tomllib`` either, because hooks run on
interpreters older than the one that added it.

Comment stripping understands single- and double-quoted strings, including an
escaped ``\\"`` inside a double-quoted one, so a quoted value containing ``#``
or ``'`` survives. Dotted keys and quoted headers or keys name the same table
and key as their bare spelling. The rest of TOML (multi-line arrays, inline
tables, typed values, errors on invalid input) is left out: callers need a raw
string per key, and a hook that raised on a config the installer would reject
could block a commit over a problem the installer already reports.

Entry points:

``parse_config_text(text)`` -- a pure function from raw config text to
``{section_name: {key: raw_value_string}}``, with pre-``[section]`` keys under
``""``. Values come back exactly as written, still quoted if they were quoted;
each caller does its own coercion. It never raises: a line that is neither a
``[section]`` header nor a ``key = value`` assignment is skipped, so the parser
stays usable on files with constructs beyond this subset, such as
``.codex/config.toml``.

``iter_assignments(text)`` -- the line walk under ``parse_config_text``, for a
caller that applies its own precedence to repeated keys.

``read_config(path)`` -- the file-reading wrapper. A missing file returns
``None``. A file that exists but cannot be read raises `RavenConfigError`; a
caller that fails closed lets it propagate, one that fails open catches it and
returns its own default.

``parse_bool(value)`` is a small typed-coercion helper on top. String
unquoting and section-header filtering stay in the callers that need them.

``resolve_repo_root(start)``, a shared parent-directory walk to find a project
root, also lives here because this module is the one sibling every hook
component already imports. See its docstring for why it is a pure filesystem
walk rather than a ``git rev-parse`` wrapper. ``hook_repo_root(start,
environ)`` prefers the root a git hook names in ``RAVEN_REPO_ROOT``.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Iterator, Mapping
from pathlib import Path

#: Set by the shipped git hooks to the worktree git is committing in. A linked
#: worktree can run the main checkout's hook scripts, and a script's own path
#: then points at the wrong tree.
REPO_ROOT_ENV = "RAVEN_REPO_ROOT"


class RavenConfigError(Exception):
    """A present config file could not be read.

    Raised only by `read_config`, only when the file exists but
    ``path.read_text()`` itself fails (permissions, a bad encoding). A missing
    file is not an error -- see `read_config`'s ``None`` return -- and
    `parse_config_text` never raises, so this is never raised for malformed
    *content*, only for a file this process could not read at all.
    """


def strip_comment(line: str) -> str:
    r"""Strip a trailing ``#`` comment from one config line, respecting quotes.

    Tracks single- and double-quoted spans independently and only treats a
    ``#`` as a comment starter when it appears outside both. A ``\\"`` inside a
    double-quoted string does not close it (single-quoted strings have no
    escape processing, matching TOML).
    """
    in_double = False
    in_single = False
    escaped = False
    result = []
    for char in line:
        if escaped:
            result.append(char)
            escaped = False
            continue
        if char == "\\" and in_double:
            result.append(char)
            escaped = True
            continue
        if char == "'" and not in_double:
            in_single = not in_single
            result.append(char)
            continue
        if char == '"' and not in_single:
            in_double = not in_double
            result.append(char)
            continue
        if char == "#" and not in_double and not in_single:
            break
        result.append(char)
    return "".join(result).strip()


#: One part of a TOML key: bare, or a quoted string.
_KEY_PART = r""""(?:[^"\\]|\\.)*"|'[^']*'|[A-Za-z0-9_-]+"""
_KEY = re.compile(rf"\s*(?:{_KEY_PART})(?:\s*\.\s*(?:{_KEY_PART}))*\s*")
_KEY_PARTS = re.compile(_KEY_PART)
_QUOTED_BARE_NAME = re.compile(r"""(["'])([A-Za-z0-9_-]+)\1""")


def _key_parts(key: str) -> list[str]:
    """The parts of a dotted key, unquoting a part that could have been written bare.

    A quoted part holding a ``.`` or a space keeps its quotes, so it cannot be
    mistaken for two parts. Text that is no TOML key comes back whole.
    """
    if not _KEY.fullmatch(key):
        return [key.strip()]
    return [_QUOTED_BARE_NAME.sub(r"\2", part) for part in _KEY_PARTS.findall(key)]


def iter_assignments(text: str) -> Iterator[tuple[str, str | None, str]]:
    """Yield ``(section, key, raw_value)`` per assignment, in file order.

    A ``[section]`` header yields ``(section, None, "")``. A dotted key counts
    toward the table it names: ``a.b = 1`` yields ``("a", "b", "1")``. Keys
    before any header have the section ``""``. Any other line is skipped.
    """
    section = ""
    for raw_line in text.splitlines():
        line = strip_comment(raw_line)
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            section = ".".join(_key_parts(line[1:-1].strip()))
            yield section, None, ""
            continue
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        *tables, name = _key_parts(key.strip())
        if tables:
            yield ".".join([section, *tables] if section else tables), name, value.strip()
        else:
            yield section, name, value.strip()


def parse_config_text(text: str) -> dict[str, dict[str, str]]:
    """Parse ``text`` into ``{section_name: {key: raw_value_string}}``.

    Keys that appear before any ``[section]`` header live under the empty
    string key ``""``. A ``[section]`` header with no keys under it still
    produces an (empty) entry, so a caller that only cares whether a section
    was declared -- the Codex MCP server table-header lookup -- can see it.
    Re-opening the same section later merges into the same dict rather than
    resetting it, and a key assigned more than once (whether in one block or
    across a re-opened section) keeps the last assignment. TOML rejects both;
    this reader accepts them because it never raises.

    Never raises: a line that is neither a section header nor a
    ``key = value`` assignment (after comment stripping) is skipped, not
    rejected. See the module docstring for why this reader is lenient where
    the installer's is strict.
    """
    data: dict[str, dict[str, str]] = {"": {}}
    for section, key, value in iter_assignments(text):
        table = data.setdefault(section, {})
        if key is not None:
            table[key] = value
    return data


def read_config(path: Path) -> dict[str, dict[str, str]] | None:
    """Read and parse ``path`` as this module's TOML subset.

    Returns ``None`` when ``path`` does not exist. Raises `RavenConfigError`
    when it exists but cannot be read (permissions, a bad encoding);
    `parse_config_text` itself never raises, so this is the only way this
    function can fail once the file is confirmed to exist.
    """
    if not path.exists():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise RavenConfigError(f"{path} could not be read: {exc}") from exc
    return parse_config_text(text)


def parse_bool(value: str) -> bool | None:
    """Parse a raw config value as a boolean literal, case-insensitively.

    Returns ``True``/``False`` for ``true``/``false`` (whitespace-trimmed,
    matched case-insensitively -- ``TRUE``, ``False``, etc. all count), or
    ``None`` for anything else -- a caller decides what "not a recognized
    boolean" means for it (keep a prior value, fall back to a default, warn
    and fail safe), so this never raises and never guesses.

    Case-insensitive on purpose, even though real TOML booleans are
    lowercase-only: the commit-msg hook matches ``true``/``false`` with
    ``re.IGNORECASE``, so a config with an uppercase value must keep working.
    """
    stripped = value.strip().lower()
    if stripped == "true":
        return True
    if stripped == "false":
        return False
    return None


#: Extensions that hold program source. Shell, Elixir script and config formats
#: are left out: `secrets.sh` and `config/secrets.exs` conventionally hold values.
_SOURCE_SUFFIXES = frozenset(
    {
        *(".c", ".cc", ".cpp", ".cs", ".ex", ".go", ".java", ".kt", ".lua"),
        *(".cjs", ".cts", ".js", ".jsx", ".mjs", ".mts", ".ts", ".tsx"),
        *(".py", ".pyi", ".rb", ".rs", ".swift"),
    }
)


def is_committable_source(path: Path) -> bool:
    """Whether ``path`` is a source file that git would carry.

    The secret guards match names, and ``secrets.py`` is both an ordinary module
    and a common place to keep credentials. Git tells the two apart: a file that
    holds credentials is ignored. Anything this cannot establish (no repository,
    no git, a symbolic link) answers False, so the guard still refuses it.
    """
    if path.suffix.lower() not in _SOURCE_SUFFIXES or path.is_symlink():
        return False
    directory = path.parent
    while not directory.is_dir() and directory != directory.parent:
        directory = directory.parent
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    try:
        result = subprocess.run(
            ["git", "-C", str(directory), "check-ignore", "-q", "--", str(path)],
            capture_output=True,
            check=False,
            env=env,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    # 0 is ignored, 1 is not ignored, and 128 is an error such as no repository.
    return result.returncode == 1


def resolve_repo_root(start: Path) -> Path:
    """Walk up from ``start`` to the nearest enclosing project root.

    A directory counts as a root when ``.git`` exists there, as a file or a
    directory (a linked worktree's ``.git`` is a file and already sits at the
    worktree's own logical root), or when ``.raven`` is a directory (a checkout
    that vendors Raven's guidance without being its own git checkout).

    Returns the first of ``start`` or its ancestors that matches, or ``start``
    itself if none do. Never raises and never returns ``None``.

    A pure filesystem walk, not a ``git rev-parse --show-toplevel`` wrapper:
    that subprocess trusts ``GIT_DIR``, ``GIT_WORK_TREE`` and ``GIT_INDEX_FILE``,
    and a stale inherited value corrupts its answer. The installer strips those
    in ``_clean_git_env()``, which is unavailable to a standalone shipped file.
    A parent walk agrees with ``rev-parse`` in every uncorrupted worktree and
    submodule case, since ``.git`` sits at the true logical root in both.

    ``start`` is taken exactly as given, neither defaulted from ``Path.cwd()``
    nor resolved here: each caller has chosen its own start and handles its own
    ``Path.resolve()`` errors.
    """
    for candidate in (start, *start.parents):
        if (candidate / ".git").exists() or (candidate / ".raven").is_dir():
            return candidate
    return start


def hook_repo_root(start: Path, environ: Mapping[str, str]) -> Path:
    """The root ``RAVEN_REPO_ROOT`` names when it is a directory, else ``resolve_repo_root(start)``.

    The hooks set the variable from ``git rev-parse --show-toplevel`` after
    clearing ``GIT_DIR`` and the rest, so it carries none of the staleness the
    parent walk avoids. A caller outside a hook passes its own path as
    ``start`` and gets the walk.
    """
    named = environ.get(REPO_ROOT_ENV, "")
    if named and Path(named).is_dir():
        return resolve_repo_root(Path(named))
    return resolve_repo_root(start)
