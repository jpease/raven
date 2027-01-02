#!/usr/bin/env python3
"""Decide whether a commit may proceed on a machine with no secret scanner.

The pre-commit hook runs this only when neither Betterleaks nor gitleaks can run. The commit is
refused unless `[git_hooks] require_secret_scan = false` in `.raven/config.toml`
opts the repository out, in which case one line says the scan did not run. An
unset key, a value other than true or false, and a config that cannot be read
all count as required.

The repository root is `RAVEN_REPO_ROOT` when the hook sets it, so a linked
worktree running the main checkout's hook still reads its own config.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path

INSTALL_URL = "https://github.com/betterleaks/betterleaks#installation"


def _raven_config_module():
    path = Path(__file__).resolve().parent / "raven_config.py"
    loader = SourceFileLoader("raven_config_for_secret_scan", str(path))
    spec = importlib.util.spec_from_file_location(loader.name, path, loader=loader)
    if spec is None:
        raise ImportError(f"could not load raven_config from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


def _required(raven_config, root: Path) -> bool:
    try:
        parsed = raven_config.read_config(root / ".raven" / "config.toml")
    except raven_config.RavenConfigError as exc:
        print(f"raven: {exc}", file=sys.stderr)
        return True
    raw = (parsed or {}).get("git_hooks", {}).get("require_secret_scan")
    return raw is None or raven_config.parse_bool(raw) is not False


def main() -> int:
    """Return 1 when the missing scan blocks the commit, 0 when the config opts out."""
    raven_config = _raven_config_module()
    root = raven_config.hook_repo_root(Path(__file__).resolve().parents[3], os.environ)
    if not _required(raven_config, root):
        print(
            "raven: no secret scanner is installed, so this commit was not scanned for secrets",
            file=sys.stderr,
        )
        return 0
    print(
        "raven: neither betterleaks nor gitleaks is installed, so this commit cannot be "
        "scanned for secrets.\n"
        f"  Install it: {INSTALL_URL}\n"
        "  Or let this repository commit without the scan: set `require_secret_scan = false` "
        "under [git_hooks] in .raven/config.toml.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
