"""Read whether Codex trusts a project, from Codex's own user config.

Codex loads a project's ``.codex/`` layer -- config, hooks, rules, custom
agents -- only for a project it trusts, and the only record of that trust is a
``[projects.'<path>'] trust_level = 'trusted'`` table in ``$CODEX_HOME/config.toml``
(verified live against codex-cli 0.152.1, 2026-09-02: a ``-c`` override on the
command line grants nothing, and an untrusted project's hooks are parsed and
then skipped without a word). Raven installs that layer; nothing on either side
says when it is inert. This module is what lets `raven doctor` say so.

Codex's config is Codex's file: it holds arrays, inline tables, and sections
Raven has no use for. This module parses it with `tomllib` and reads the
``projects`` table only.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

TRUSTED = "trusted"
UNTRUSTED = "untrusted"


def codex_home() -> Path:
    """Where Codex keeps its user-level state, honoring ``CODEX_HOME``.

    An empty value is treated as unset, for the same reason
    `constants.claude_config_dir` treats ``CLAUDE_CONFIG_DIR=""`` that way.
    """
    override = os.environ.get("CODEX_HOME")
    if override:
        return Path(override)
    return Path.home() / ".codex"


def trust_entries(text: str) -> dict[str, str]:
    """``{project path: trust_level}`` for every ``[projects.<path>]`` table in ``text``.

    The path is returned as TOML reads it; the caller decides how to compare
    it. A ``[projects.<path>]`` table with no ``trust_level`` string is
    recorded with an empty value, so "present but unset" and "absent" stay
    distinguishable. Text that is not TOML yields nothing.
    """
    try:
        projects = tomllib.loads(text).get("projects")
    except tomllib.TOMLDecodeError:
        return {}
    if not isinstance(projects, dict):
        return {}
    entries: dict[str, str] = {}
    for path, table in projects.items():
        level = table.get("trust_level") if isinstance(table, dict) else None
        entries[path] = level if isinstance(level, str) else ""
    return entries


def _same_path(a: Path, b: Path) -> bool:
    return os.path.normcase(str(a)) == os.path.normcase(str(b))


def project_trust(root: Path, config_path: Path | None = None) -> str | None:
    """Codex's recorded trust for ``root``, or None when Codex has no config at all.

    Returns ``"trusted"``, ``"untrusted"``, or ``""`` for a project no entry
    covers. An entry for an ancestor directory covers the project -- observed
    live: a repository under a trusted home directory runs its hooks -- and
    the nearest entry wins, so an explicit ``untrusted`` on the project itself
    is not overridden by a trusted parent. That last rule is this module's
    reading, not documented Codex behavior; it is the conservative one, since
    the cost of a wrong ``untrusted`` here is a warning, and the cost of a
    wrong ``trusted`` is silence about an inert install.
    """
    path = config_path if config_path is not None else codex_home() / "config.toml"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    entries = trust_entries(text)
    if not entries:
        return ""
    resolved = {Path(key).expanduser().resolve(): value for key, value in entries.items()}
    target = root.resolve()
    for candidate in (target, *target.parents):
        for entry, value in resolved.items():
            if _same_path(entry, candidate):
                return value
    return ""
