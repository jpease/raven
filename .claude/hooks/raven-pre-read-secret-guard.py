#!/usr/bin/env python3
"""PreToolUse hook: deny a ``Read`` or ``read_file`` of a secret-bearing path.

Secret-path denial lives in a hook rather than in ``Read(...)`` entries in
``permissions.deny``. Nothing can carry an exception to a deny rule, so those
would refuse ``pkg/secrets.py`` and ignore ``block_secret_reads``. In the Claude
Code sandbox they also bind every program a command starts, so an application
could not load its own ``.env``.

The hook covers Claude ``Read`` and Antigravity ``read_file``, which
``.agents/hooks/raven-agy-hook.py`` hands it as a ``Read``.
``raven-pre-bash-guard.py`` covers a read through Bash (``cat .env``). Codex has
no Read tool, so this hook is not wired there.

The paths, the exemptions and the config switch are in
``.raven/git-hooks/lib/raven_secrets.py``, which both guards load.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path


def _load_payload() -> dict | None:
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return None
    return payload if isinstance(payload, dict) else None


def _raven_secrets_module():
    """Import the shared ``raven_secrets.py`` that ships in the same hooks component."""
    path = Path(__file__).resolve().parents[2] / ".raven" / "git-hooks" / "lib" / "raven_secrets.py"
    name = "raven_secrets_for_read_guard"
    spec = importlib.util.spec_from_file_location(
        name, path, loader=SourceFileLoader(name, str(path))
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"could not load raven_secrets from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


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


def _target_path(payload: dict) -> str | None:
    """Return the path a read names."""
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    return tool_input.get("file_path") or tool_input.get("path")


def main() -> int:
    """Deny a Read whose target the shared secret policy covers."""
    payload = _load_payload()
    if payload is None:
        return 0
    file_path = _target_path(payload)
    if not isinstance(file_path, str) or not file_path:
        return 0

    secrets = _raven_secrets_module()
    cwd = payload.get("cwd")
    start = Path(cwd) if isinstance(cwd, str) and cwd else Path.cwd()
    finding = secrets.find_secret(file_path, start)
    if finding is None or not secrets.enabled(start):
        return 0
    if finding.rule is None:
        print(json.dumps(secrets.token_file_output(finding, secrets.token_decision(start))))
        return 0
    return _deny(secrets.deny_reason(finding))


if __name__ == "__main__":
    raise SystemExit(main())
