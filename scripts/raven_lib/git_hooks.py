"""Resolve Git's effective hooks directory and install Raven's hook shims into it.

Detects when another hook manager (husky) or an external ``core.hooksPath`` owns
that directory and defers to it instead of installing -- Raven's hooks are then
written to ``.raven/git-hooks/`` but left unexecuted, with guidance printed on how
to wire them through the other manager.
"""

from __future__ import annotations

import os
import subprocess
import sys
from enum import StrEnum
from pathlib import Path

#: Filename of the shipped blanket-suppression checker under
#: ``.raven/git-hooks/lib/``, and the file extensions it has a detector for.
#: Deliberately a second copy of that script's own ``COVERED_SUFFIXES`` rather
#: than an import: the script ships into a destination repository, so reading
#: its table would mean importing destination code into the installer's own
#: process. ``test_doctor_copy_of_the_suffix_table_matches_the_shipped_one``
#: pins the two together, the same way the AI-attribution scanner's copied
#: patterns are pinned. `doctor.gate_relaxation_findings` is the only reader.
GATE_RELAXATION_SCRIPT = "check-gate-relaxation.py"
GATE_RELAXATION_SUFFIXES = (
    ".cts",
    ".ex",
    ".exs",
    ".go",
    ".js",
    ".jsx",
    ".lua",
    ".mts",
    ".py",
    ".pyi",
    ".rake",
    ".rb",
    ".rs",
    ".swift",
    ".ts",
    ".tsx",
)


def clean_git_env() -> dict[str, str]:
    """Environment with GIT_* removed.

    An inherited ``GIT_DIR``/``GIT_INDEX_FILE``/``GIT_WORK_TREE`` -- which git
    exports whenever it runs a hook -- takes precedence over ``git -C
    <destination>`` and would point discovery at the *outer* repository. Without
    this, ``install_git_hooks`` invoked from inside a hook (e.g. a pre-commit
    running the test suite) could install into the wrong repo's ``.git/hooks``.
    Stripping GIT_* makes the explicit ``destination`` authoritative.
    """
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def git_hooks_dir(destination: Path) -> Path | None:
    """Resolve Git's effective hooks directory for ``destination``.

    Honors ``core.hooksPath`` and the shared common Git directory used by linked
    worktrees, so callers inspect the same path Git itself uses. Returns ``None``
    when ``destination`` is not a usable Git repository.
    """
    hooks_dir, _ = _resolve_hooks_dir(destination)
    return hooks_dir


def _resolve_hooks_dir(destination: Path) -> tuple[Path | None, bool]:
    """Resolve the hooks dir and whether ``core.hooksPath`` escapes the repo.

    The second element is True only when an explicit ``core.hooksPath`` resolves
    outside the repo's toplevel (e.g. a user-global hooks dir) -- callers use this
    to avoid writing Raven's hooks where they would affect other repositories.
    """
    git_env = clean_git_env()
    try:
        # core.hooksPath overrides the default hooks location entirely.
        result = subprocess.run(
            ["git", "-C", str(destination), "config", "--get", "core.hooksPath"],
            capture_output=True,
            text=True,
            check=False,
            env=git_env,
        )
        if result.returncode == 0:
            hooks_path = result.stdout.strip()
            if hooks_path:
                # Git tilde-expands path-type config values; do the same, since an
                # unexpanded "~/..." is relative in Python's eyes and would
                # otherwise be joined onto the repo toplevel instead.
                p = Path(hooks_path).expanduser()
                toplevel_result = subprocess.run(
                    ["git", "-C", str(destination), "rev-parse", "--show-toplevel"],
                    capture_output=True,
                    text=True,
                    check=False,
                    env=git_env,
                )
                toplevel = (
                    Path(toplevel_result.stdout.strip()).resolve()
                    if toplevel_result.returncode == 0
                    else None
                )
                if not p.is_absolute():
                    if toplevel is None:
                        return None, False
                    p = toplevel / p
                resolved = p.resolve()
                outside_repo = toplevel is not None and not resolved.is_relative_to(toplevel)
                return resolved, outside_repo

        # Fall back to the common git directory, which is shared across linked worktrees.
        result = subprocess.run(
            ["git", "-C", str(destination), "rev-parse", "--git-common-dir"],
            capture_output=True,
            text=True,
            check=True,
            env=git_env,
        )
        git_common_dir = result.stdout.strip()
        hooks_dir = (destination / git_common_dir / "hooks").resolve()
        return (hooks_dir, False) if hooks_dir.parent.is_dir() else (None, False)
    except subprocess.CalledProcessError:
        return None, False


def _hooks_dir_manager(hooks_dir: Path) -> str | None:
    """Name of the hook manager that owns ``hooks_dir``, or None.

    Husky v9+ sets ``core.hooksPath`` to ``.husky/_``; husky v5-v8 (``husky
    install``) sets it to ``.husky`` directly. Either way that directory is
    husky's, not Raven's. This is the single seam where other managers can be
    recognized.
    """
    if hooks_dir.name == "_" and hooks_dir.parent.name == ".husky":
        return "husky"
    if hooks_dir.name == ".husky":
        return "husky"
    return None


def detect_hook_manager(destination: Path) -> str | None:
    """The hook manager owning ``destination``'s effective hooks dir, or None."""
    hooks_dir, outside_repo = _resolve_hooks_dir(destination)
    if hooks_dir is None:
        return None
    manager = _hooks_dir_manager(hooks_dir)
    if manager is not None:
        return manager
    return "external-hooks-path" if outside_repo else None


def hook_manager_guidance(manager: str) -> str:
    """Human guidance for wiring Raven's gate through ``manager``."""
    if manager == "husky":
        return (
            "Detected husky (core.hooksPath). Raven does not install its own git "
            "hooks under a hook manager, so the scripts in .raven/git-hooks/ are "
            "written and upgraded but never executed -- fixes landing there take "
            "effect only once something invokes them. To run Raven's gate, add "
            "`just check-fast` to .husky/pre-commit and `just check` to "
            ".husky/pre-push. Your hooks were left untouched."
        )
    if manager == "external-hooks-path":
        return (
            "core.hooksPath points outside this repository (a shared/global hooks "
            "directory). Raven does not install its own git hooks there, since "
            "that would affect every repository using that hooksPath. The scripts "
            "in .raven/git-hooks/ are still written and upgraded, but nothing "
            "executes them. To run Raven's gate, add `just check-fast` and `just "
            "check` to your hooks in that directory."
        )
    return ""


#: The gate each husky hook must invoke, in husky's own file-per-hook layout.
HUSKY_GATE_COMMANDS = {"pre-commit": "just check-fast", "pre-push": "just check"}


def wire_hook_manager(destination: Path, manager: str | None) -> list[str]:
    """Append Raven's gate to a husky hook file, and report the files changed.

    Opt-in (`--wire-hooks`), because these are the project's files, not
    Raven's: half the repositories Raven is installed into run a hook
    manager, which leaves `.raven/git-hooks/` written, upgraded, and never
    executed. Guidance alone has not closed that -- `hook_manager_guidance`
    has printed the exact two lines all along.

    Append-only and idempotent, the same contract the `.gitattributes` and
    `.ignore` merges follow: an existing hook keeps everything it does and
    gains one line, and a hook that already runs the gate is left untouched.
    Husky only. The pre-commit framework configures hooks through
    `.pre-commit-config.yaml`, where the equivalent is a repo entry rather
    than an appended line, so it is reported rather than guessed at.
    """
    if manager != "husky":
        return []
    husky = destination / ".husky"
    if not husky.is_dir():
        return []
    wired: list[str] = []
    for hook, command in HUSKY_GATE_COMMANDS.items():
        path = husky / hook
        # Edited in place, so undecodable bytes round-trip via surrogateescape (#447).
        existing = (
            path.read_text(encoding="utf-8", errors="surrogateescape") if path.is_file() else ""
        )
        if any(line.strip() == command for line in existing.splitlines()):
            continue
        prefix = "" if not existing or existing.endswith("\n") else "\n"
        path.write_text(
            f"{existing}{prefix}{command}\n", encoding="utf-8", errors="surrogateescape"
        )
        path.chmod(path.stat().st_mode | 0o111)
        wired.append(f".husky/{hook}")
    return wired


#: Stable marker on the line after the shebang of every shim Raven installs, so
#: install, upgrade and doctor can tell a Raven shim from a user's own hook.
HOOK_SHIM_MARKER = "# raven-git-hook-shim"


def hook_shim_text(name: str) -> str:
    """POSIX ``sh`` shim for hook ``name``, installed into the shared hooks dir.

    A linked worktree shares the main checkout's hooks directory, so a symlink
    from there into one checkout's ``.raven/git-hooks/`` dangles once that
    worktree is removed, and makes every other worktree run that one's scripts.
    The shim instead resolves the worktree git is running in and execs that
    worktree's own script, ``"$@"`` and stdin (pre-push reads it) intact.
    A worktree with no script of its own, such as one on a branch from before
    Raven was installed, runs the main checkout's. That script finds its
    helpers from its own path and checks the worktree it runs in. With neither,
    the hook fails open with a notice, like ``raven-run-hook.sh``.
    """
    rel = f".raven/git-hooks/{name}"
    return (
        "#!/bin/sh\n"
        f"{HOOK_SHIM_MARKER}: runs this worktree's {rel}; managed by raven, do not edit\n"
        f'hook="$(git rev-parse --show-toplevel 2>/dev/null)/{rel}"\n'
        'if [ -x "$hook" ]; then\n'
        '    exec "$hook" "$@"\n'
        "fi\n"
        'main="$(git worktree list --porcelain 2>/dev/null | sed -n \'1s/^worktree //p\')"\n'
        f'hook="$main/{rel}"\n'
        'if [ -n "$main" ] && [ -x "$hook" ]; then\n'
        '    exec "$hook" "$@"\n'
        "fi\n"
        f'echo "raven: {rel} is missing or not executable in this worktree; '
        f'skipping the {name} hook" >&2\n'
        "exit 0\n"
    )


def is_raven_shim_text(text: str) -> bool:
    """True when ``text`` is a Raven hook shim (any version)."""
    return HOOK_SHIM_MARKER in text


def is_raven_hook_symlink_target(target: str, name: str) -> bool:
    """True when a symlink target ends in ``.raven/git-hooks/<name>``.

    Raven's pre-shim installs wrote such symlinks. Separators are normalized so
    a link written on Windows reads the same.
    """
    parts = target.replace("\\", "/").split("/")
    return parts[-3:] == [".raven", "git-hooks", name]


class HookLinkAction(StrEnum):
    """What to do about one hook path in the git hooks directory."""

    ALREADY_INSTALLED = "already-installed"
    LEAVE_REGULAR_FILE = "leave-regular-file"
    REPLACE_SYMLINK = "replace-symlink"
    REWRITE_SHIM = "rewrite-shim"
    CREATE = "create"


def hook_link_action(
    *,
    exists: bool,
    is_symlink: bool,
    content: str | None,
    expected_content: str,
) -> HookLinkAction:
    """Decide what to do about one hook path, given what is already there.

    Pure: the caller performs the filesystem queries and passes the answers in
    (``content`` is the text of a regular file, else None). The cases are easy to
    get subtly wrong -- in particular ``exists`` follows symlinks, so a *broken*
    symlink reports ``exists=False`` and must still be replaced rather than
    treated as an empty slot -- and this is code that unlinks files in the
    user's ``.git`` directory. Separating the decision from the mutation lets
    every case be asserted without creating one.

    Any symlink is replaced (a legacy Raven link into a worktree, or a stale
    foreign one, as before); a regular file is left alone unless it is a Raven
    shim, which is rewritten when out of date.
    """
    if is_symlink:
        return HookLinkAction.REPLACE_SYMLINK
    if exists:
        if content == expected_content:
            return HookLinkAction.ALREADY_INSTALLED
        if content is not None and is_raven_shim_text(content):
            return HookLinkAction.REWRITE_SHIM
        return HookLinkAction.LEAVE_REGULAR_FILE
    return HookLinkAction.CREATE


#: The hooks Raven ships; only these are ever wired into the git hooks dir.
SHIPPED_HOOKS = ("commit-msg", "pre-commit", "pre-push")


def _read_hook_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _write_shim(path: Path, text: str) -> None:
    # Bytes, not write_text: a CRLF shebang line breaks `sh` on Windows.
    path.write_bytes(text.encode("utf-8"))
    path.chmod(0o755)


def install_git_hooks(destination: Path) -> list[str]:
    """Install a shim for each shipped hook in .raven/git-hooks/ into the effective hooks dir.

    Returns the installed hook names.
    """
    git_hooks_src = destination / ".raven" / "git-hooks"
    if not git_hooks_src.is_dir():
        return []
    hooks_dir, outside_repo = _resolve_hooks_dir(destination)
    if hooks_dir is None:
        return []
    if outside_repo or _hooks_dir_manager(hooks_dir) is not None:
        # A hook manager (e.g. husky) owns this directory, or it lives outside
        # the repo (a user-global hooksPath); do not install into it.
        return []
    try:
        hooks_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(
            f"warning: could not create hooks directory {hooks_dir}: {exc}. "
            "Git hooks were not installed.",
            file=sys.stderr,
        )
        return []
    runs_in_place = hooks_dir.resolve() == git_hooks_src.resolve()
    installed: list[str] = []
    for name in SHIPPED_HOOKS:
        hook_src = git_hooks_src / name
        if hook_src.is_symlink() or not hook_src.is_file():
            continue
        hook_src.chmod(hook_src.stat().st_mode | 0o111)
        if runs_in_place:
            # `core.hooksPath` names `.raven/git-hooks`; a shim here would replace the hook.
            installed.append(name)
            continue
        hook_link = hooks_dir / hook_src.name
        shim = hook_shim_text(hook_src.name)
        is_symlink = hook_link.is_symlink()
        exists = hook_link.exists()
        action = hook_link_action(
            exists=exists,
            is_symlink=is_symlink,
            content=_read_hook_text(hook_link) if exists and not is_symlink else None,
            expected_content=shim,
        )
        if action is HookLinkAction.ALREADY_INSTALLED:
            hook_link.chmod(0o755)
            installed.append(hook_src.name)
            continue
        if action is HookLinkAction.LEAVE_REGULAR_FILE:
            print(
                f"warning: {hook_link} already exists as a regular file and was left "
                "untouched. To run Raven's gate, add `just check` / `just check-fast` "
                "to it, or remove it to let Raven manage the hook.",
                file=sys.stderr,
            )
            continue
        if action is HookLinkAction.REPLACE_SYMLINK:
            hook_link.unlink()
        _write_shim(hook_link, shim)
        installed.append(hook_src.name)
    return installed
