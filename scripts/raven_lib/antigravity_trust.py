"""Read whether Antigravity CLI (agy) trusts a repository, from agy's user settings.

Interactive agy asks for folder trust in a repository it does not trust, and
the session in which the user accepts loads no workspace hooks; the next
session does (verified live, agy 1.5.30). Trust is recorded as an absolute
path in the ``trustedWorkspaces`` list of ``.gemini/antigravity-cli/settings.json``
under the user's home directory, and matches that exact path only:
trusting a parent directory did not cover the repository. Print mode
(``agy -p``) needs no trust.
"""

from __future__ import annotations

import json
from pathlib import Path


def antigravity_settings_path() -> Path:
    """The user settings file of agy, which holds ``trustedWorkspaces``."""
    return Path.home() / ".gemini" / "antigravity-cli" / "settings.json"


def workspace_trusted(root: Path, settings_path: Path | None = None) -> bool:
    """True when ``trustedWorkspaces`` lists ``root`` as given or resolved, exactly.

    A missing, unreadable, or malformed settings file trusts nothing.
    """
    path = settings_path if settings_path is not None else antigravity_settings_path()
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return False
    entries = settings.get("trustedWorkspaces") if isinstance(settings, dict) else None
    if not isinstance(entries, list):
        return False
    return not {str(root.absolute()), str(root.resolve())}.isdisjoint(
        entry for entry in entries if isinstance(entry, str)
    )
