"""Ask a repository once, on `raven upgrade`, whether commits require the secret scan.

Raven's pre-commit hook used to skip the scan silently on a machine without
a scanner. It now refuses the commit unless `[git_hooks] require_secret_scan` is
false. An absent key means nobody has answered: the hook treats that as
required, and only that case prompts. The starter config ships the key, so a new
install is never asked.
"""

from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

from .config import config_excluded
from .constants import CONFIG_PATH
from .git_hooks import detect_hook_manager
from .models import RavenConfig

BETTERLEAKS_INSTALL_URL = "https://github.com/betterleaks/betterleaks#installation"
PRE_COMMIT_PATH = ".raven/git-hooks/pre-commit"
#: The lib script the pre-commit hook runs when no scanner is installed. A hook that
#: never names it predates the requirement and skips the scan silently.
SECRET_SCAN_SCRIPT = "check-secret-scan-required.py"
_FLAGS = "`raven upgrade --require-secret-scan` or `--no-require-secret-scan`"


def betterleaks_supported(version_output: str) -> bool:
    """Whether `betterleaks --version` names a release the pre-commit hook uses."""
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", version_output)
    return match is not None and (2, 0, 3) <= tuple(map(int, match.groups())) < (3,)


def scanner_installed() -> bool:
    """Whether the pre-commit hook would find a secret scanner on this PATH."""
    return shutil.which("betterleaks") is not None or shutil.which("gitleaks") is not None


def secret_scan_undecided(config: RavenConfig) -> bool:
    """Whether Raven ships its pre-commit hook here and no answer is recorded."""
    return config.require_secret_scan is None and not config_excluded(PRE_COMMIT_PATH, config)


def prompt_for_secret_scan(destination: Path) -> bool | None:
    """Ask whether to require the scan; None, recording nothing, without an answer.

    Enter means yes, which is what the hook does with the key unset. Checks
    ``stdin.isatty()`` up front so a non-interactive run neither hangs on
    `input()` nor reads piped data as an answer.
    """
    if not sys.stdin.isatty():
        return None
    print(
        "Raven's pre-commit hook scans staged changes for secrets with Betterleaks or "
        "gitleaks. Without either installed a commit used to pass unscanned; now it fails, unless this "
        "repository opts out."
    )
    manager = detect_hook_manager(destination)
    if manager is not None:
        print(
            f"Raven's hooks do not run here ({manager}), so the answer takes effect only in a "
            "clone where they do."
        )
    while True:
        try:
            answer = input("Require the secret scan for every commit? [Y/n]: ").strip().lower()
        except EOFError:
            print()
            return None
        if answer in {"", "y", "yes"}:
            return True
        if answer in {"n", "no"}:
            return False
        print("  Enter y or n.")


def report_secret_scan_dry_run(requested: bool | None, config: RavenConfig) -> None:
    """Say what a real upgrade would record or ask; silent when neither."""
    if requested is not None:
        if requested is not config.require_secret_scan:
            print(
                f"\nWould set [git_hooks] require_secret_scan = {str(requested).lower()} "
                f"in {CONFIG_PATH}."
            )
    elif secret_scan_undecided(config):
        print(
            "\nDecision needed: [git_hooks] require_secret_scan is not set. A real `raven "
            "upgrade` asks whether commits require the secret scan; "
            f"{_FLAGS} answers ahead of time."
        )


def report_secret_scan_answer(answer: bool | None) -> None:
    """Say what an upgrade recorded, or what leaving the key unset means."""
    if answer is None:
        print(
            "\n[git_hooks] require_secret_scan is not set and nobody answered at a terminal, so "
            "nothing was recorded: a commit through Raven's pre-commit hook fails on a machine "
            f"with neither Betterleaks nor gitleaks. To answer, run {_FLAGS}."
        )
    else:
        print(
            f"\nRecorded [git_hooks] require_secret_scan = {str(answer).lower()} in {CONFIG_PATH}."
        )
        if answer and not scanner_installed():
            print(
                "No secret scanner is installed here, and Raven does not install one. Until you "
                f"do, commits fail: {BETTERLEAKS_INSTALL_URL}"
            )
