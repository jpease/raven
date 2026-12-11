#!/usr/bin/env python3
"""PostToolUse hook: warn when the persistent Bash shell has left the project root.

Claude Code keeps one shell for a session's Bash calls, so after
``cd vendor/parser && pytest`` every later call starts in ``vendor/parser``.
A root ``pytest`` or ``git commit`` then runs against the wrong tree, often
without an error. The hook payload's ``cwd`` follows the shell; the project
root is ``$CLAUDE_PROJECT_DIR``. When they differ after realpath, the hook adds
one short sentence of context. It never blocks, and it stays silent when either
value is missing or the input does not parse.

Claude Code only (https://code.claude.com/docs/en/hooks).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def _load_payload() -> dict | None:
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return None
    return payload if isinstance(payload, dict) else None


def drift_message(cwd: str, project: str) -> str | None:
    """The warning for a shell in ``cwd`` when the root is ``project``, or None."""
    here = Path(os.path.realpath(cwd))
    root = Path(os.path.realpath(project))
    if here == root:
        return None
    if here.is_relative_to(root):
        where = f"`{here.relative_to(root).as_posix()}` inside the project"
    else:
        where = f"`{here.as_posix()}`, outside the project"
    return (
        f"The Bash shell is now in {where}, and later Bash calls run there. "
        "`cd` back to the project root, or wrap a `cd` in a subshell: `( cd dir && ... )`."
    )


def main() -> int:
    """Read the hook payload and print the drift warning, if any."""
    payload = _load_payload()
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    cwd = payload.get("cwd") if payload else None
    if not project or not isinstance(cwd, str) or not cwd:
        return 0
    message = drift_message(cwd, project)
    if message:
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PostToolUse",
                        "additionalContext": message,
                    }
                }
            )
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
