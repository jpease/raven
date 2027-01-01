from __future__ import annotations

import contextlib
import io
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import (
    add_fake_gitleaks,
    attribution_line,
    fixture_git_env,
    install_ns,
    install_raven_config_lib,
    lagging_host_file_monitor,
    push_plan_line,
    raven,
    upgrade_ns,
)
from raven_lib.git_hooks import HookLinkAction, hook_link_action, hook_shim_text

_HAVE_JUST = shutil.which("just") is not None


def _isolate_git_env(case: unittest.TestCase) -> None:
    """Run the test's git commands, and every process it launches, under `fixture_git_env`.

    A hook-driven run exports GIT_DIR/GIT_INDEX_FILE, which would point git at
    the outer repository, and the developer's own git config (commit signing, a
    file monitor, a global hooksPath) would make the outcome depend on the
    machine. The identity is explicit for the same reason. A test about hook
    installation sets its `core.hooksPath` in the fixture repository, where this
    leaves it.
    """
    env = fixture_git_env()
    env.update(
        GIT_AUTHOR_NAME="Raven Test",
        GIT_AUTHOR_EMAIL="raven@example.com",
        GIT_COMMITTER_NAME="Raven Test",
        GIT_COMMITTER_EMAIL="raven@example.com",
    )
    patcher = mock.patch.dict(os.environ, env, clear=True)
    patcher.start()
    case.addCleanup(patcher.stop)


class GitHookInstallerTests(unittest.TestCase):
    def setUp(self):
        _isolate_git_env(self)

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.destination = Path(self.tmp.name)
        subprocess.run(
            ["git", "init", str(self.destination)],
            capture_output=True,
            check=True,
        )
        self.git_hooks_src = self.destination / ".raven" / "git-hooks"
        self.git_hooks_src.mkdir(parents=True)
        # The hooks source this lib, as in a real install.
        (self.git_hooks_src / "lib").mkdir()
        shutil.copy2(
            raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "lib" / "resolve-python.sh",
            self.git_hooks_src / "lib" / "resolve-python.sh",
        )
        # Not part of what a test commits: several need the tree to read as clean.
        with (self.destination / ".git" / "info" / "exclude").open("a", encoding="utf-8") as f:
            f.write("/.raven/git-hooks/lib/resolve-python.sh\n")
        self.git_hooks_dir = self.destination / ".git" / "hooks"
        self.git_hooks_dir.mkdir(exist_ok=True)

    def _write_hook(self, name: str, content: str = "#!/bin/sh\n") -> Path:
        hook = self.git_hooks_src / name
        hook.write_text(content, encoding="utf-8")
        hook.chmod(0o644)
        return hook

    def _hook_env(self, bin_dir: Path) -> dict[str, str]:
        # Build a PATH where bin_dir (the chosen `git` plus any fake `just`) wins,
        # but the system dirs a wrapper-style `git` needs stay resolvable. With
        # only bin_dir on PATH, a `git` that shells out to `/usr/bin/env bash`
        # (e.g. Apple's `/usr/bin/git` -> `xcrun`) fails `rev-parse`, so the hook
        # short-circuits via `|| exit 0` before ever reaching `just` -- making the
        # failing-`just` tests pass for the wrong reason (issue #54). `just` does
        # not live in /usr/bin or /bin, so the "just missing" tests still see it
        # absent, and bin_dir-first keeps a fake `just` ahead of any system one.
        env = {k: v for k, v in os.environ.items() if k != "PATH"}
        env["PATH"] = os.pathsep.join([str(bin_dir), "/usr/bin", "/bin"])
        if not (bin_dir / "gitleaks").exists():
            add_fake_gitleaks(bin_dir)
        return env

    def _write_justfile(self) -> None:
        """Give the fixture repo the justfile a real install would ship.

        Since #225 the hooks skip the `just` gate when no justfile resolves, so
        a fixture that means to exercise the gate has to have one. The fake
        `just` on PATH is still what runs, so these recipe bodies never execute.
        Deliberately not written in setUp: the with-verified-cache.sh tests
        commit with --allow-empty and assert a clean tree, which an untracked
        justfile would spoil.
        """
        (self.destination / "justfile").write_text(
            "check-fast:\n    @true\n\ncheck:\n    @true\n", encoding="utf-8"
        )

    def _prepare_verified_repo(self, just_exit: int):
        # Make an initial commit so HEAD resolves, and put the fake `git`/`just`
        # in a bin dir OUTSIDE the repo so they do not show up as untracked files
        # that would dirty the tree (the skip path requires a clean tree). Returns
        # (env, head_sha, stamp_path).
        #
        # The hook resolves the shared cache script relative to the repo root,
        # exactly as an installed project's `.raven/git-hooks/lib/` sibling
        # would -- materialize and commit it here (before HEAD is captured) so
        # a real (just_exit=0) hook run can find and execute it without an
        # untracked file dirtying the tree it is about to check as clean.
        self._write_justfile()
        lib_dir = self.git_hooks_src / "lib"
        lib_dir.mkdir(parents=True, exist_ok=True)
        cache_script = lib_dir / "with-verified-cache.sh"
        cache_script.write_text(self._cache_script().read_text(encoding="utf-8"), encoding="utf-8")
        cache_script.chmod(0o755)
        subprocess.run(
            ["git", "-C", str(self.destination), "add", "-A"],
            capture_output=True,
            check=True,
        )
        subprocess.run(
            [
                "git",
                "-C",
                str(self.destination),
                "-c",
                "user.email=raven@example.com",
                "-c",
                "user.name=Raven Test",
                "commit",
                "--allow-empty",
                "-m",
                "init",
            ],
            capture_output=True,
            check=True,
        )
        head = self._head()
        env = self._fake_just_env(just_exit)
        stamp = self.destination / ".git" / "verified-check"
        return env, head, stamp

    def _head(self) -> str:
        return subprocess.run(
            ["git", "-C", str(self.destination), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    def _fake_just_env(self, just_exit: int) -> dict[str, str]:
        bin_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(bin_tmp.cleanup)
        bin_dir = Path(bin_tmp.name)
        git_path = subprocess.run(
            ["which", "git"], capture_output=True, text=True, check=True
        ).stdout.strip()
        (bin_dir / "git").symlink_to(git_path)
        fake_just = bin_dir / "just"
        fake_just.write_text(f"#!/bin/sh\nexit {just_exit}\n", encoding="utf-8")
        fake_just.chmod(0o755)
        return self._hook_env(bin_dir)

    def test_installs_hook_as_executable_shim_in_git_hooks(self):
        self._write_hook("commit-msg")

        installed = raven.install_git_hooks(self.destination)

        link = self.git_hooks_dir / "commit-msg"
        self.assertEqual(installed, ["commit-msg"])
        self.assertFalse(link.is_symlink())
        self.assertEqual(link.read_text(encoding="utf-8"), hook_shim_text("commit-msg"))
        self.assertTrue(link.stat().st_mode & 0o111)

    def test_extra_file_in_git_hooks_is_not_wired(self):
        extra = self._write_hook("post-checkout")
        before = extra.stat().st_mode

        installed = raven.install_git_hooks(self.destination)

        self.assertEqual(installed, [])
        self.assertFalse((self.git_hooks_dir / "post-checkout").exists())
        self.assertEqual(extra.stat().st_mode, before)

    def test_symlinked_hook_is_not_wired_or_chmodded(self):
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside)
        target = outside / "target.sh"
        target.write_text("#!/bin/sh\n", encoding="utf-8")
        target.chmod(0o644)
        (self.git_hooks_src / "pre-commit").symlink_to(target)

        installed = raven.install_git_hooks(self.destination)

        self.assertEqual(installed, [])
        self.assertFalse((self.git_hooks_dir / "pre-commit").exists())
        self.assertEqual(target.stat().st_mode & 0o777, 0o644)

    def test_makes_hook_file_executable(self):
        self._write_hook("commit-msg")

        raven.install_git_hooks(self.destination)

        hook_src = self.git_hooks_src / "commit-msg"
        self.assertTrue(hook_src.stat().st_mode & 0o111)

    def test_returns_empty_when_no_git_hooks_src_dir(self):
        shutil.rmtree(self.git_hooks_src)

        installed = raven.install_git_hooks(self.destination)

        self.assertEqual(installed, [])

    def test_returns_empty_when_not_a_git_repo(self):
        non_git = self.destination / "sub"
        non_git.mkdir()
        (non_git / ".raven" / "git-hooks").mkdir(parents=True)
        self._write_hook("commit-msg")

        installed = raven.install_git_hooks(non_git)

        self.assertEqual(installed, [])

    def test_does_not_overwrite_existing_regular_file(self):
        self._write_hook("commit-msg")
        existing = self.git_hooks_dir / "commit-msg"
        existing.write_text("# user hook\n", encoding="utf-8")
        stderr = io.StringIO()

        with contextlib.redirect_stderr(stderr):
            installed = raven.install_git_hooks(self.destination)

        self.assertEqual(installed, [])
        self.assertEqual(existing.read_text(encoding="utf-8"), "# user hook\n")
        self.assertIn("already exists as a regular file", stderr.getvalue())

    def test_idempotent_when_shim_already_installed(self):
        self._write_hook("commit-msg")
        raven.install_git_hooks(self.destination)

        installed = raven.install_git_hooks(self.destination)

        self.assertEqual(installed, ["commit-msg"])

    def test_replaces_stale_symlink_with_shim(self):
        self._write_hook("commit-msg")
        stale_target = self.git_hooks_src.parent / "old-commit-msg"
        stale_target.write_text("# stale\n", encoding="utf-8")
        link = self.git_hooks_dir / "commit-msg"
        link.symlink_to(str(stale_target))

        installed = raven.install_git_hooks(self.destination)

        self.assertEqual(installed, ["commit-msg"])
        self.assertFalse(link.is_symlink())
        self.assertEqual(link.read_text(encoding="utf-8"), hook_shim_text("commit-msg"))

    def test_installs_into_custom_core_hooks_path(self):
        custom_hooks = self.destination / ".githooks"
        custom_hooks.mkdir()
        subprocess.run(
            ["git", "-C", str(self.destination), "config", "core.hooksPath", ".githooks"],
            check=True,
        )
        self._write_hook("commit-msg")

        installed = raven.install_git_hooks(self.destination)

        self.assertEqual(installed, ["commit-msg"])
        link = custom_hooks / "commit-msg"
        self.assertEqual(link.read_text(encoding="utf-8"), hook_shim_text("commit-msg"))
        self.assertFalse((self.git_hooks_dir / "commit-msg").exists())

    def test_linked_worktree_installs_into_shared_hooks_dir(self):
        self._write_hook("commit-msg")
        # A linked worktree branches from a commit; create one (with an inline
        # identity so the test does not depend on global git config) so
        # `worktree add` does not race on an unborn HEAD. If git still cannot
        # create the worktree here, skip with a clear reason rather than failing.
        subprocess.run(
            [
                "git",
                "-C",
                str(self.destination),
                "-c",
                "user.email=raven@example.com",
                "-c",
                "user.name=Raven Test",
                "commit",
                "--allow-empty",
                "-m",
                "init",
            ],
            capture_output=True,
            check=True,
        )
        worktree_dir = self.destination.parent / "linked-wt"
        added = subprocess.run(
            ["git", "-C", str(self.destination), "worktree", "add", str(worktree_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        if added.returncode != 0:
            self.skipTest(f"git could not create a linked worktree here: {added.stderr.strip()}")
        self.addCleanup(
            lambda: subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.destination),
                    "worktree",
                    "remove",
                    "--force",
                    str(worktree_dir),
                ],
                capture_output=True,
            )
        )
        wt_hooks_src = worktree_dir / ".raven" / "git-hooks"
        wt_hooks_src.mkdir(parents=True)
        (wt_hooks_src / "commit-msg").write_text("#!/bin/sh\n", encoding="utf-8")

        installed = raven.install_git_hooks(worktree_dir)

        shared_link = self.git_hooks_dir / "commit-msg"
        self.assertEqual(installed, ["commit-msg"])
        self.assertEqual(shared_link.read_text(encoding="utf-8"), hook_shim_text("commit-msg"))

    def test_raven_git_hooks_path_included_in_hooks_component(self):
        self.assertIn(".raven/git-hooks", raven.COMPONENT_PATHS["hooks"])

    def test_gitleaks_pre_commit_hook_is_optional_when_opted_out(self):
        hook = raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-commit"
        git_path = subprocess.run(
            ["which", "git"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        bin_dir = self.destination / "bin"
        bin_dir.mkdir()
        (bin_dir / "git").symlink_to(git_path)

        for name in ("check-secret-scan-required.py", "raven_config.py"):
            shutil.copy2(hook.parent / "lib" / name, self.git_hooks_src / "lib" / name)
        (self.destination / ".raven" / "config.toml").write_text(
            "[git_hooks]\nrequire_secret_scan = false\n", encoding="utf-8"
        )

        env = self._hook_env(bin_dir)
        (bin_dir / "gitleaks").unlink()
        result = subprocess.run(
            ["/bin/sh", str(hook)],
            cwd=self.destination,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("not scanned for secrets", result.stderr)

    def _run_hook_with_python(self, hook_name: str, version_probe_exit: int):
        """Run a shipped hook with a `python3` whose `-c` version probe exits as given."""
        hook = raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / hook_name
        bin_dir = self._bin_dir_with_git()
        fake_python = bin_dir / "python3"
        fake_python.write_text(
            "#!/bin/sh\n"
            f'if [ "$2" != "" ]; then exit {version_probe_exit}; fi\n'
            f'exec {shlex.quote(sys.executable)} "$@"\n',
            encoding="utf-8",
        )
        fake_python.chmod(0o755)
        return subprocess.run(
            ["/bin/sh", str(hook), "origin"],
            cwd=self.destination,
            env=self._hook_env(bin_dir),
            input="",
            capture_output=True,
            text=True,
            check=False,
        )

    def test_hooks_name_a_python_below_the_floor_and_still_run(self):
        for hook_name in ("pre-commit", "pre-push"):
            with self.subTest(hook=hook_name):
                result = self._run_hook_with_python(hook_name, version_probe_exit=1)

                self.assertIn("python3 is older than the 3.11", result.stderr)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_hooks_say_nothing_about_a_python_at_the_floor(self):
        for hook_name in ("pre-commit", "pre-push"):
            with self.subTest(hook=hook_name):
                result = self._run_hook_with_python(hook_name, version_probe_exit=0)

                self.assertNotIn("older than", result.stderr)
                self.assertEqual(result.returncode, 0, result.stderr)

    def _bin_dir_with_git(self) -> Path:
        git_path = subprocess.run(
            ["which", "git"], capture_output=True, text=True, check=True
        ).stdout.strip()
        bin_dir = self.destination / "bin"
        bin_dir.mkdir(exist_ok=True)
        if not (bin_dir / "git").exists():
            (bin_dir / "git").symlink_to(git_path)
        return bin_dir

    def test_pre_commit_hook_falls_back_to_protect_on_pre_8_19_gitleaks(self):
        # gitleaks < 8.19 has no `git` subcommand (added in 8.19; issue #81).
        # The hook decides the subcommand up front from `gitleaks version`,
        # so a pre-8.19 gitleaks must be routed straight to `protect` without
        # ever invoking `git` at all (issue #198). The `git` branch below
        # still answers with the classic cobra "unknown command" error so
        # that a regression back to always trying `git` first is caught.
        bin_dir = self._bin_dir_with_git()
        fake_gitleaks = bin_dir / "gitleaks"
        fake_gitleaks.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "version" ]; then\n'
            '    echo "8.18.4"\n'
            "    exit 0\n"
            'elif [ "$1" = "git" ]; then\n'
            '    echo \'Error: unknown command "git" for "gitleaks"\' >&2\n'
            "    exit 1\n"
            'elif [ "$1" = "protect" ]; then\n'
            "    exit 0\n"
            "fi\n"
            "exit 1\n",
            encoding="utf-8",
        )
        fake_gitleaks.chmod(0o755)

        env = self._hook_env(bin_dir)
        result = subprocess.run(
            ["/bin/sh", str(raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-commit")],
            cwd=self.destination,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_pre_commit_hook_blocks_on_detected_leak_with_modern_gitleaks(self):
        # A real leak from a modern (>= 8.19) gitleaks -- selected via
        # `gitleaks version`, not by sniffing `git`'s error text -- must
        # still block the commit. The `protect` branch below reports clean;
        # if the hook regressed to choosing `protect` for a modern version,
        # the leak would go unreported and this test would catch it.
        bin_dir = self._bin_dir_with_git()
        fake_gitleaks = bin_dir / "gitleaks"
        fake_gitleaks.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "version" ]; then\n'
            '    echo "8.24.0"\n'
            "    exit 0\n"
            'elif [ "$1" = "git" ]; then\n'
            "    echo 'leak detected' >&2\n"
            "    exit 1\n"
            'elif [ "$1" = "protect" ]; then\n'
            "    exit 0\n"
            "fi\n"
            "exit 1\n",
            encoding="utf-8",
        )
        fake_gitleaks.chmod(0o755)

        env = self._hook_env(bin_dir)
        result = subprocess.run(
            ["/bin/sh", str(raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-commit")],
            cwd=self.destination,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertNotEqual(result.returncode, 0)

    def test_pre_commit_hook_blocks_on_detected_leak_with_pre_8_19_gitleaks(self):
        # A real leak from a pre-8.19 gitleaks, found via `protect` (the
        # only scanning subcommand that version has), must still block the
        # commit. The `git` branch below reports clean; if the hook
        # regressed to trying `git` for a pre-8.19 version, the leak would
        # go unreported and this test would catch it.
        bin_dir = self._bin_dir_with_git()
        fake_gitleaks = bin_dir / "gitleaks"
        fake_gitleaks.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "version" ]; then\n'
            '    echo "8.18.4"\n'
            "    exit 0\n"
            'elif [ "$1" = "protect" ]; then\n'
            "    echo 'leak detected' >&2\n"
            "    exit 1\n"
            'elif [ "$1" = "git" ]; then\n'
            "    exit 0\n"
            "fi\n"
            "exit 1\n",
            encoding="utf-8",
        )
        fake_gitleaks.chmod(0o755)

        env = self._hook_env(bin_dir)
        result = subprocess.run(
            ["/bin/sh", str(raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-commit")],
            cwd=self.destination,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertNotEqual(result.returncode, 0)

    def test_pre_commit_hook_does_not_block_on_pre_8_19_gitleaks_with_unrelated_git_error(self):
        # Issue #198: the old fallback sniffed `git`'s error text for the
        # substring "unknown command"; a differently worded (or unrelated)
        # failure from `git` on a pre-8.19 binary was indistinguishable from
        # a real leak and blocked every commit. The new hook decides the
        # subcommand purely from `gitleaks version`, so a gitleaks that
        # reports itself as < 8.19 must never even invoke `git` -- whatever
        # `git` would have said is irrelevant.
        bin_dir = self._bin_dir_with_git()
        fake_gitleaks = bin_dir / "gitleaks"
        fake_gitleaks.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "version" ]; then\n'
            '    echo "8.18.4"\n'
            "    exit 0\n"
            'elif [ "$1" = "git" ]; then\n'
            "    echo 'some unrelated failure, not a leak' >&2\n"
            "    exit 1\n"
            'elif [ "$1" = "protect" ]; then\n'
            "    exit 0\n"
            "fi\n"
            "exit 1\n",
            encoding="utf-8",
        )
        fake_gitleaks.chmod(0o755)

        env = self._hook_env(bin_dir)
        result = subprocess.run(
            ["/bin/sh", str(raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-commit")],
            cwd=self.destination,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_pre_commit_hook_treats_empty_gitleaks_version_as_modern_and_blocks_leak(self):
        # `gitleaks version` producing no output at all is unparseable. The
        # hook must fail closed to the modern `git` subcommand -- an
        # unrecognized gitleaks is more likely to be newer than 8.19 (which
        # shipped a long time ago) than older -- and a real leak reported
        # via `git` must still block the commit.
        bin_dir = self._bin_dir_with_git()
        fake_gitleaks = bin_dir / "gitleaks"
        fake_gitleaks.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "version" ]; then\n'
            "    printf ''\n"
            "    exit 0\n"
            'elif [ "$1" = "git" ]; then\n'
            "    echo 'leak detected' >&2\n"
            "    exit 1\n"
            "fi\n"
            "exit 1\n",
            encoding="utf-8",
        )
        fake_gitleaks.chmod(0o755)

        env = self._hook_env(bin_dir)
        result = subprocess.run(
            ["/bin/sh", str(raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-commit")],
            cwd=self.destination,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertNotEqual(result.returncode, 0)

    def test_pre_commit_hook_treats_unrecognized_gitleaks_version_string_as_modern_and_blocks_leak(
        self,
    ):
        # A version string that fails to parse as N.N (not "no output at
        # all", but output that still doesn't look like a version) must be
        # treated the same as no version output: fail closed to `git`, and a
        # real leak reported via `git` must still block the commit.
        bin_dir = self._bin_dir_with_git()
        fake_gitleaks = bin_dir / "gitleaks"
        fake_gitleaks.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "version" ]; then\n'
            '    echo "unknown"\n'
            "    exit 0\n"
            'elif [ "$1" = "git" ]; then\n'
            "    echo 'leak detected' >&2\n"
            "    exit 1\n"
            "fi\n"
            "exit 1\n",
            encoding="utf-8",
        )
        fake_gitleaks.chmod(0o755)

        env = self._hook_env(bin_dir)
        result = subprocess.run(
            ["/bin/sh", str(raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-commit")],
            cwd=self.destination,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertNotEqual(result.returncode, 0)

    def test_install_targets_destination_despite_inherited_git_dir(self):
        # Reproduces the corruption: running inside another repo's hook exports
        # GIT_DIR/GIT_INDEX_FILE. install_git_hooks must still target the passed
        # destination, never the repo named by the ambient environment.
        self._write_hook("pre-commit", "#!/bin/sh\njust check\n")
        decoy_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(decoy_tmp.cleanup)
        decoy = Path(decoy_tmp.name)
        subprocess.run(["git", "init", str(decoy)], capture_output=True, check=True)
        os.environ["GIT_DIR"] = str(decoy / ".git")
        os.environ["GIT_INDEX_FILE"] = str(decoy / ".git" / "index")
        self.addCleanup(os.environ.pop, "GIT_DIR", None)
        self.addCleanup(os.environ.pop, "GIT_INDEX_FILE", None)

        installed = raven.install_git_hooks(self.destination)

        self.assertEqual(installed, ["pre-commit"])
        self.assertEqual(
            (self.destination / ".git" / "hooks" / "pre-commit").read_text(encoding="utf-8"),
            hook_shim_text("pre-commit"),
        )
        # The decoy repo named by GIT_DIR must be left untouched.
        self.assertFalse((decoy / ".git" / "hooks" / "pre-commit").exists())

    def test_pre_commit_hook_blocks_when_just_check_fails(self):
        hook = raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-commit"
        git_path = subprocess.run(
            ["which", "git"], capture_output=True, text=True, check=True
        ).stdout.strip()
        bin_dir = self.destination / "bin"
        bin_dir.mkdir()
        (bin_dir / "git").symlink_to(git_path)
        self._write_justfile()
        # A `just` that fails must abort the commit -- the whole point of running
        # `just check` in the hook.
        fake_just = bin_dir / "just"
        fake_just.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        fake_just.chmod(0o755)

        env = self._hook_env(bin_dir)
        result = subprocess.run(
            ["/bin/sh", str(hook)],
            cwd=self.destination,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertNotEqual(result.returncode, 0)

    def test_hook_division_pre_commit_is_fast_pre_push_is_full(self):
        # The split is the whole point: pre-commit runs only the fast subset so
        # the commit loop stays quick, while pre-push runs the full gate so the
        # expensive tests run exactly once before code leaves the machine.
        hooks = raven.REPO_ROOT / "common" / ".raven" / "git-hooks"
        pre_commit = (hooks / "pre-commit").read_text(encoding="utf-8")
        pre_push = (hooks / "pre-push").read_text(encoding="utf-8")
        self.assertIn("just check-fast", pre_commit)
        self.assertNotIn("just check ", pre_commit)
        self.assertIn("just check", pre_push)
        self.assertNotIn("just check-fast", pre_push)

    # A normal push: one ref with a non-zero local SHA. The all-zero remote SHA
    # (new branch) is irrelevant -- only the local SHA decides if work is leaving.
    _PUSH_STDIN = (
        "refs/heads/main 1111111111111111111111111111111111111111 "
        "refs/heads/main 0000000000000000000000000000000000000000\n"
    )
    # A delete-only push: git sends "(delete)" with an all-zero local SHA.
    _DELETE_STDIN = (
        "(delete) 0000000000000000000000000000000000000000 "
        "refs/heads/old 2222222222222222222222222222222222222222\n"
    )

    @staticmethod
    def _push_stdin(local_sha: str) -> str:
        # Same shape as _PUSH_STDIN but with a caller-chosen local SHA, so tests
        # can assert on whether that SHA does or does not match HEAD.
        return (
            f"refs/heads/main {local_sha} "
            "refs/heads/main 0000000000000000000000000000000000000000\n"
        )

    def test_pre_push_hook_is_optional_when_just_missing(self):
        hook = raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-push"
        git_path = subprocess.run(
            ["which", "git"], capture_output=True, text=True, check=True
        ).stdout.strip()
        bin_dir = self.destination / "bin"
        bin_dir.mkdir()
        (bin_dir / "git").symlink_to(git_path)

        env = self._hook_env(bin_dir)
        result = subprocess.run(
            ["/bin/sh", str(hook)],
            cwd=self.destination,
            env=env,
            input=self._PUSH_STDIN,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_pre_push_hook_blocks_when_just_check_fails(self):
        hook = raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-push"
        git_path = subprocess.run(
            ["which", "git"], capture_output=True, text=True, check=True
        ).stdout.strip()
        bin_dir = self.destination / "bin"
        bin_dir.mkdir()
        (bin_dir / "git").symlink_to(git_path)
        self._write_justfile()
        # A failing `just check` must abort the push -- the last gate before code
        # leaves the machine.
        fake_just = bin_dir / "just"
        fake_just.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        fake_just.chmod(0o755)

        env = self._hook_env(bin_dir)
        result = subprocess.run(
            ["/bin/sh", str(hook)],
            cwd=self.destination,
            env=env,
            input=self._PUSH_STDIN,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertNotEqual(result.returncode, 0)

    def test_pre_push_hook_skips_heavy_checks_for_delete_only_push(self):
        # A delete-only push (all local SHAs zero) ships no code, so the hook must
        # exit 0 without ever running `just check` -- even one rigged to fail.
        hook = raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-push"
        git_path = subprocess.run(
            ["which", "git"], capture_output=True, text=True, check=True
        ).stdout.strip()
        bin_dir = self.destination / "bin"
        bin_dir.mkdir()
        (bin_dir / "git").symlink_to(git_path)
        fake_just = bin_dir / "just"
        fake_just.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        fake_just.chmod(0o755)

        env = self._hook_env(bin_dir)
        result = subprocess.run(
            ["/bin/sh", str(hook)],
            cwd=self.destination,
            env=env,
            input=self._DELETE_STDIN,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_pre_push_hook_skips_heavy_checks_when_nothing_to_push(self):
        # Empty stdin (no refs in the push range) must also short-circuit before
        # the gate runs.
        hook = raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-push"
        git_path = subprocess.run(
            ["which", "git"], capture_output=True, text=True, check=True
        ).stdout.strip()
        bin_dir = self.destination / "bin"
        bin_dir.mkdir()
        (bin_dir / "git").symlink_to(git_path)
        fake_just = bin_dir / "just"
        fake_just.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        fake_just.chmod(0o755)

        env = self._hook_env(bin_dir)
        result = subprocess.run(
            ["/bin/sh", str(hook)],
            cwd=self.destination,
            env=env,
            input="",
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_pre_push_skips_when_head_verified_and_tree_clean(self):
        # Stamp records the current HEAD and the tree is clean, and the pushed
        # ref *is* that HEAD, so the hook must skip the gate entirely -- even a
        # `just` rigged to fail is never run.
        hook = raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-push"
        env, head, stamp = self._prepare_verified_repo(just_exit=1)
        stamp.write_text(head + "\n", encoding="utf-8")

        result = subprocess.run(
            ["/bin/sh", str(hook)],
            cwd=self.destination,
            env=env,
            input=self._push_stdin(head),
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_pre_push_reruns_when_tree_dirty_despite_matching_stamp(self):
        # Stamp matches HEAD, but an uncommitted (untracked) change dirties the
        # tree, so the cached pass is invalid and the failing gate must run.
        hook = raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-push"
        env, head, stamp = self._prepare_verified_repo(just_exit=1)
        stamp.write_text(head + "\n", encoding="utf-8")
        (self.destination / "scratch.txt").write_text("dirty\n", encoding="utf-8")

        result = subprocess.run(
            ["/bin/sh", str(hook)],
            cwd=self.destination,
            env=env,
            input=self._push_stdin(head),
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertNotEqual(result.returncode, 0)

    def test_pre_push_reruns_when_head_differs_from_stamp(self):
        # Stamp holds a different SHA (e.g. a new commit since verification), so
        # the failing gate must run rather than skip.
        hook = raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-push"
        env, head, stamp = self._prepare_verified_repo(just_exit=1)
        stamp.write_text("0" * 40 + "\n", encoding="utf-8")

        result = subprocess.run(
            ["/bin/sh", str(hook)],
            cwd=self.destination,
            env=env,
            input=self._push_stdin(head),
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertNotEqual(result.returncode, 0)

    def test_pre_push_reruns_when_pushed_sha_does_not_match_head(self):
        # Regression for issue #80: a stamp that matches THIS worktree's HEAD
        # must not vouch for a push whose local SHA is a different commit (e.g.
        # `git push origin feature` from a worktree sitting on `main`, or a
        # commit made in another worktree sharing this git dir). The failing
        # gate must run rather than skip, even though the stamp and tree are
        # otherwise valid.
        hook = raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-push"
        env, head, stamp = self._prepare_verified_repo(just_exit=1)
        stamp.write_text(head + "\n", encoding="utf-8")
        other_sha = "3" * 40
        self.assertNotEqual(other_sha, head)

        result = subprocess.run(
            ["/bin/sh", str(hook)],
            cwd=self.destination,
            env=env,
            input=self._push_stdin(other_sha),
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertNotEqual(result.returncode, 0)

    def test_pre_push_writes_stamp_after_clean_pass(self):
        # A clean tree and a passing gate must record HEAD in the stamp so the
        # next push of the same commit can skip.
        hook = raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-push"
        env, head, stamp = self._prepare_verified_repo(just_exit=0)
        self.assertFalse(stamp.exists())

        result = subprocess.run(
            ["/bin/sh", str(hook)],
            cwd=self.destination,
            env=env,
            input=self._PUSH_STDIN,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(stamp.exists())
        self.assertEqual(stamp.read_text(encoding="utf-8").strip(), head)

    def test_pre_push_does_not_write_stamp_when_gate_fails(self):
        # A failing gate must not stamp -- a cached "pass" would let unverified
        # code push on the next attempt.
        hook = raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-push"
        env, _head, stamp = self._prepare_verified_repo(just_exit=1)

        result = subprocess.run(
            ["/bin/sh", str(hook)],
            cwd=self.destination,
            env=env,
            input=self._PUSH_STDIN,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(stamp.exists())

    # ---- pre-push attribution scan over the actual push plan (issue #126) ----
    #
    # These use their own fixture rather than _prepare_verified_repo, which
    # deliberately installs only with-verified-cache.sh (leaving pre-push's
    # `[ -f "$attribution_check" ]` guard false, so the scanner is skipped in
    # every stamp test). Here the real scanner IS installed and `just` is kept
    # off PATH, so the scanner alone decides the hook's exit status.

    _ZERO_SHA = "0" * 40

    def _prepare_attribution_repo(self, scanner_body: str | None = None) -> dict[str, str]:
        # Materialize the scanner where pre-push resolves it (repo-root
        # relative), and put `git` in a bin dir OUTSIDE the repo with no `just`
        # so the heavy gate is skipped. `scanner_body` swaps in a stand-in
        # script for tests that need to observe whether it ran at all.
        lib_dir = self.git_hooks_src / "lib"
        lib_dir.mkdir(parents=True, exist_ok=True)
        install_raven_config_lib(self.destination)
        scanner = lib_dir / "check-ai-attribution-content.py"
        if scanner_body is None:
            source = (
                raven.REPO_ROOT
                / "common"
                / ".raven"
                / "git-hooks"
                / "lib"
                / "check-ai-attribution-content.py"
            )
            scanner_body = source.read_text(encoding="utf-8")
        scanner.write_text(scanner_body, encoding="utf-8")
        scanner.chmod(0o755)

        bin_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(bin_tmp.cleanup)
        bin_dir = Path(bin_tmp.name)
        git_path = subprocess.run(
            ["which", "git"], capture_output=True, text=True, check=True
        ).stdout.strip()
        (bin_dir / "git").symlink_to(git_path)
        return self._hook_env(bin_dir)

    def _repo_git(self, *args: str) -> str:
        result = subprocess.run(
            [
                "git",
                "-C",
                str(self.destination),
                "-c",
                "user.email=raven@example.com",
                "-c",
                "user.name=Raven Test",
                *args,
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout.strip()

    def _repo_commit(self, path: str, content: str, message: str) -> str:
        (self.destination / path).write_text(content, encoding="utf-8")
        self._repo_git("add", "--", path)
        self._repo_git("commit", "-q", "-m", message)
        return self._repo_git("rev-parse", "HEAD")

    def _run_pre_push(self, env: dict[str, str], plan: str, remote: str = "origin"):
        hook = raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-push"
        return subprocess.run(
            ["/bin/sh", str(hook), remote, f"https://example.invalid/{remote}.git"],
            cwd=self.destination,
            env=env,
            input=plan,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_a_host_file_monitor_that_is_behind_does_not_hide_a_recommitted_file(self):
        # A host core.fsmonitor that is behind makes `git add` skip a file
        # rewritten since the index was written, so the second commit would
        # have nothing to record (#499).
        with lagging_host_file_monitor() as behind:
            _isolate_git_env(self)
            self._repo_commit("notes.txt", "one\n", "first")
            behind.touch()
            self._repo_commit("notes.txt", "two\n", "second")

            self.assertEqual(self._repo_git("show", "HEAD:notes.txt"), "two")

    def test_pre_push_blocks_attribution_content_on_non_checked_out_branch(self):
        # Regression for issue #126: the scan must follow the refs Git is
        # actually pushing, not the checked-out branch's upstream range. With
        # `main` checked out, `git push origin feature` used to scan
        # origin/main..HEAD (i.e. main), find nothing, and let the content ship.
        env = self._prepare_attribution_repo()
        base = self._repo_commit("README.md", "# repo\n", "init")
        default_branch = self._repo_git("rev-parse", "--abbrev-ref", "HEAD")
        self._repo_git("update-ref", f"refs/remotes/origin/{default_branch}", base)
        self._repo_git("checkout", "-q", "-b", "feature")
        feature = self._repo_commit(
            "notes.py",
            attribution_line("Copilot", verb="Implemented", prep="with") + "print('hi')\n",
            "feature work",
        )
        self._repo_git("checkout", "-q", default_branch)

        result = self._run_pre_push(
            env, push_plan_line("refs/heads/feature", feature, self._ZERO_SHA)
        )

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Forbidden AI attribution content", result.stderr)

    def test_pre_push_allows_clean_content_on_non_checked_out_branch(self):
        # The mirror of the regression: a clean pushed ref must not be blocked.
        env = self._prepare_attribution_repo()
        base = self._repo_commit("README.md", "# repo\n", "init")
        default_branch = self._repo_git("rev-parse", "--abbrev-ref", "HEAD")
        self._repo_git("update-ref", f"refs/remotes/origin/{default_branch}", base)
        self._repo_git("checkout", "-q", "-b", "feature")
        feature = self._repo_commit("notes.py", "print('hi')\n", "feature work")
        self._repo_git("checkout", "-q", default_branch)

        result = self._run_pre_push(
            env, push_plan_line("refs/heads/feature", feature, self._ZERO_SHA)
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_pre_push_scans_every_ref_of_a_multi_ref_push(self):
        # `git push --all` sends several updates; a hit on any of them must
        # fail the push, including one that is not the first line.
        env = self._prepare_attribution_repo()
        base = self._repo_commit("README.md", "# repo\n", "init")
        default_branch = self._repo_git("rev-parse", "--abbrev-ref", "HEAD")
        self._repo_git("update-ref", f"refs/remotes/origin/{default_branch}", base)
        self._repo_git("checkout", "-q", "-b", "clean-branch")
        clean = self._repo_commit("clean.py", "print('ok')\n", "clean work")
        self._repo_git("checkout", "-q", default_branch)
        self._repo_git("checkout", "-q", "-b", "dirty-branch")
        dirty = self._repo_commit(
            "dirty.py", attribution_line("Gemini") + "print('hi')\n", "dirty work"
        )
        self._repo_git("checkout", "-q", default_branch)

        plan = push_plan_line("refs/heads/clean-branch", clean, self._ZERO_SHA) + push_plan_line(
            "refs/heads/dirty-branch", dirty, self._ZERO_SHA
        )
        result = self._run_pre_push(env, plan)

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Gemini", result.stderr)

    def test_pre_push_new_branch_push_blocks_new_attribution_content(self):
        # All-zero remote SHA (new branch) must still be scanned, not skipped.
        env = self._prepare_attribution_repo()
        base = self._repo_commit("README.md", "# repo\n", "init")
        default_branch = self._repo_git("rev-parse", "--abbrev-ref", "HEAD")
        self._repo_git("update-ref", f"refs/remotes/origin/{default_branch}", base)
        self._repo_git("checkout", "-q", "-b", "brand-new")
        new_sha = self._repo_commit(
            "notes.py", attribution_line("Claude") + "print('hi')\n", "new work"
        )

        result = self._run_pre_push(
            env, push_plan_line("refs/heads/brand-new", new_sha, self._ZERO_SHA)
        )

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Claude", result.stderr)

    def test_pre_push_new_branch_push_does_not_rescan_already_pushed_history(self):
        # Boundedness: a new branch has no remote SHA to diff from, so a naive
        # implementation walks back to the root commit and flags every historical
        # mention. The scan must stop at commits the remote already has.
        env = self._prepare_attribution_repo()
        self._repo_commit("README.md", "# repo\n", "init")
        published = self._repo_commit(
            "legacy.py",
            attribution_line("Gemini") + "print('legacy')\n",
            "historical mention",
        )
        default_branch = self._repo_git("rev-parse", "--abbrev-ref", "HEAD")
        self._repo_git("update-ref", f"refs/remotes/origin/{default_branch}", published)
        self._repo_git("checkout", "-q", "-b", "brand-new")
        new_sha = self._repo_commit("clean.py", "print('ok')\n", "clean work")

        result = self._run_pre_push(
            env, push_plan_line("refs/heads/brand-new", new_sha, self._ZERO_SHA)
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("Gemini", result.stderr)

    def test_pre_push_bounds_new_branch_push_by_the_named_remote(self):
        # The remote name comes from Git's first hook argument; bounding must use
        # it rather than a hard-coded `origin`. Here only `fork` has tracking
        # refs, so a hard-coded origin lookup would leave the scan unbounded and
        # flag the already-pushed historical mention.
        env = self._prepare_attribution_repo()
        self._repo_commit("README.md", "# repo\n", "init")
        published = self._repo_commit(
            "legacy.py",
            attribution_line("Gemini") + "print('legacy')\n",
            "historical mention",
        )
        default_branch = self._repo_git("rev-parse", "--abbrev-ref", "HEAD")
        self._repo_git("update-ref", f"refs/remotes/fork/{default_branch}", published)
        self._repo_git("checkout", "-q", "-b", "brand-new")
        clean = self._repo_commit("clean.py", "print('ok')\n", "clean work")

        clean_result = self._run_pre_push(
            env, push_plan_line("refs/heads/brand-new", clean, self._ZERO_SHA), remote="fork"
        )
        self.assertEqual(clean_result.returncode, 0, clean_result.stdout + clean_result.stderr)
        self.assertNotIn("Gemini", clean_result.stderr)

        flagged = self._repo_commit(
            "notes.py", attribution_line("Claude") + "print('hi')\n", "new work"
        )
        blocked = self._run_pre_push(
            env, push_plan_line("refs/heads/brand-new", flagged, self._ZERO_SHA), remote="fork"
        )
        self.assertNotEqual(blocked.returncode, 0, blocked.stdout + blocked.stderr)
        self.assertIn("Claude", blocked.stderr)

    def test_pre_push_force_push_scans_rewritten_commits(self):
        # A force-push's remote SHA is not an ancestor of the local SHA. The
        # rewritten commits are new objects entering the remote's history, so
        # they must be scanned.
        env = self._prepare_attribution_repo()
        base = self._repo_commit("README.md", "# repo\n", "init")
        default_branch = self._repo_git("rev-parse", "--abbrev-ref", "HEAD")
        published = self._repo_commit("notes.py", "print('hi')\n", "original work")
        self._repo_git("update-ref", f"refs/remotes/origin/{default_branch}", published)
        self._repo_git("reset", "-q", "--hard", base)
        rewritten = self._repo_commit(
            "notes.py",
            attribution_line("Claude") + "print('hi')\n",
            "rewritten work",
        )
        self.assertNotEqual(rewritten, published)

        result = self._run_pre_push(
            env, push_plan_line(f"refs/heads/{default_branch}", rewritten, published)
        )

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Claude", result.stderr)

    def test_pre_push_fast_forward_push_scans_only_the_new_commits(self):
        # The ordinary case: remote SHA is an ancestor, so the scan covers the
        # commits being added and nothing already on the remote.
        env = self._prepare_attribution_repo()
        self._repo_commit("README.md", "# repo\n", "init")
        published = self._repo_commit(
            "legacy.py",
            attribution_line("Gemini") + "print('legacy')\n",
            "historical mention",
        )
        default_branch = self._repo_git("rev-parse", "--abbrev-ref", "HEAD")
        self._repo_git("update-ref", f"refs/remotes/origin/{default_branch}", published)
        added = self._repo_commit("notes.py", "print('hi')\n", "new work")

        result = self._run_pre_push(
            env, push_plan_line(f"refs/heads/{default_branch}", added, published)
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("Gemini", result.stderr)

    def test_pre_push_unresolvable_pushed_sha_lets_the_push_proceed(self):
        # Fail-open: a local SHA this repo cannot resolve (e.g. an alternate-object
        # or partial-clone oddity) cannot be evaluated, so the scan must skip it
        # rather than block. It must also NOT silently fall back to a
        # HEAD-relative range -- HEAD here carries content that would be flagged.
        env = self._prepare_attribution_repo()
        base = self._repo_commit("README.md", "# repo\n", "init")
        default_branch = self._repo_git("rev-parse", "--abbrev-ref", "HEAD")
        self._repo_git("update-ref", f"refs/remotes/origin/{default_branch}", base)
        self._repo_commit("notes.py", attribution_line("Claude") + "print('hi')\n", "work")

        result = self._run_pre_push(env, self._PUSH_STDIN)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_pre_push_delete_only_push_never_invokes_the_attribution_scan(self):
        # The delete-only short-circuit must still fire ahead of the scan: a
        # stand-in scanner rigged to fail must never run.
        marker = self.destination / "scanner-ran"
        env = self._prepare_attribution_repo(
            scanner_body=(
                "#!/usr/bin/env python3\n"
                "from pathlib import Path\n"
                f"Path({str(marker)!r}).write_text('ran')\n"
                "raise SystemExit(1)\n"
            )
        )
        self._repo_commit("README.md", "# repo\n", "init")

        result = self._run_pre_push(env, self._DELETE_STDIN)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(marker.exists())

    def test_pre_push_feeds_the_push_plan_to_the_attribution_scan(self):
        # The plan Git writes on stdin must reach the scanner intact -- both ref
        # updates and the remote name -- and stdin must survive being consumed by
        # the hook's own delete-only/refs_match_head loop.
        record = self.destination / "scanner-args"
        env = self._prepare_attribution_repo(
            scanner_body=(
                "#!/usr/bin/env python3\n"
                "import sys\n"
                "from pathlib import Path\n"
                f"Path({str(record)!r}).write_text(repr(sys.argv[1:]) + '\\n' + sys.stdin.read())\n"
            )
        )
        head = self._repo_commit("README.md", "# repo\n", "init")
        plan = push_plan_line("refs/heads/one", head, self._ZERO_SHA) + push_plan_line(
            "refs/heads/two", head, "2" * 40
        )

        result = self._run_pre_push(env, plan, remote="upstream")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        recorded = record.read_text(encoding="utf-8")
        self.assertIn("upstream", recorded)
        self.assertIn(f"refs/heads/one {head} refs/heads/one {self._ZERO_SHA}", recorded)
        self.assertIn(f"refs/heads/two {head} refs/heads/two {'2' * 40}", recorded)

    def _justfiles_with_install_hooks(self):
        root = raven.REPO_ROOT
        candidates = [root / "justfile", *sorted(root.glob("*/justfile"))]
        return [
            p
            for p in candidates
            if p.is_file() and "install-hooks:" in p.read_text(encoding="utf-8")
        ]

    @staticmethod
    def _extract_recipe(text: str, name: str) -> str:
        # Capture the recipe header plus its indented body up to the first blank
        # line (the install-hooks body is a single shell block with no internal
        # blank lines).
        out: list[str] = []
        capturing = False
        for line in text.splitlines():
            if line.startswith(f"{name}:"):
                capturing = True
                out.append(line)
                continue
            if capturing:
                if line.strip() == "":
                    break
                out.append(line)
        return "\n".join(out)

    def test_install_hooks_recipe_honors_core_hooks_path(self):
        # The recipe must resolve Git's effective hooks dir (which honors
        # core.hooksPath) rather than hard-coding .git/hooks, so hooks land where
        # Git will actually run them. Guards all language justfiles against drift.
        justfiles = self._justfiles_with_install_hooks()
        self.assertGreaterEqual(len(justfiles), 8, [str(p) for p in justfiles])
        for jf in justfiles:
            recipe = self._extract_recipe(jf.read_text(encoding="utf-8"), "install-hooks")
            self.assertIn("git rev-parse --git-path hooks", recipe, str(jf))
            self.assertNotIn(".git/hooks/", recipe, f"{jf} still hard-codes .git/hooks/")

    def test_just_install_hooks_writes_into_custom_hooks_path(self):
        # End-to-end: with core.hooksPath set, `just install-hooks` must write the
        # hooks into that directory, not the ignored .git/hooks default.
        if shutil.which("just") is None:
            self.skipTest("just not installed")
        justfile = raven.REPO_ROOT / "python" / "justfile"
        (self.destination / "justfile").write_text(
            justfile.read_text(encoding="utf-8"), encoding="utf-8"
        )
        subprocess.run(
            ["git", "-C", str(self.destination), "config", "core.hooksPath", ".githooks"],
            capture_output=True,
            check=True,
        )

        result = subprocess.run(
            ["just", "install-hooks"],
            cwd=self.destination,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.destination / ".githooks" / "pre-commit").is_file())
        self.assertTrue((self.destination / ".githooks" / "pre-push").is_file())
        self.assertFalse((self.destination / ".git" / "hooks" / "pre-commit").exists())

    def _set_husky(self):
        (self.destination / ".husky" / "_").mkdir(parents=True)
        subprocess.run(
            ["git", "-C", str(self.destination), "config", "core.hooksPath", ".husky/_"],
            capture_output=True,
            check=True,
        )

    def test_wire_hook_manager_round_trips_undecodable_husky_bytes(self):
        from raven_lib.git_hooks import wire_hook_manager

        self._set_husky()
        hook = self.destination / ".husky" / "pre-commit"
        hook.write_bytes(b"# caf\xe9\nnpm test\n")
        wire_hook_manager(self.destination, "husky")
        data = hook.read_bytes()
        self.assertTrue(data.startswith(b"# caf\xe9\nnpm test\n"))

    def test_detect_hook_manager_identifies_husky(self):
        self._set_husky()
        self.assertEqual(raven.detect_hook_manager(self.destination), "husky")

    def test_detect_hook_manager_none_for_normal_and_githooks(self):
        self.assertIsNone(raven.detect_hook_manager(self.destination))
        (self.destination / ".githooks").mkdir()
        subprocess.run(
            ["git", "-C", str(self.destination), "config", "core.hooksPath", ".githooks"],
            capture_output=True,
            check=True,
        )
        self.assertIsNone(raven.detect_hook_manager(self.destination))

    def test_install_skips_and_writes_nothing_under_husky(self):
        self._write_hook("pre-push", "#!/bin/sh\njust check\n")
        self._set_husky()

        installed = raven.install_git_hooks(self.destination)

        self.assertEqual(installed, [])
        self.assertFalse((self.destination / ".husky" / "_" / "pre-push").exists())

    def test_hook_manager_guidance_husky_names_husky_hooks(self):
        text = raven.hook_manager_guidance("husky")
        self.assertIn(".husky/pre-commit", text)
        self.assertIn(".husky/pre-push", text)

    def _set_husky_v5_v8(self):
        # husky install (v5-v8) sets core.hooksPath directly to .husky, not
        # .husky/_ (that wrapper subdirectory is a v9+ convention).
        (self.destination / ".husky").mkdir(parents=True)
        subprocess.run(
            ["git", "-C", str(self.destination), "config", "core.hooksPath", ".husky"],
            capture_output=True,
            check=True,
        )

    def test_detect_hook_manager_identifies_husky_v5_v8_direct_layout(self):
        self._set_husky_v5_v8()
        self.assertEqual(raven.detect_hook_manager(self.destination), "husky")

    def test_install_skips_and_writes_nothing_under_husky_v5_v8_direct_layout(self):
        self._write_hook("pre-push", "#!/bin/sh\njust check\n")
        self._set_husky_v5_v8()

        installed = raven.install_git_hooks(self.destination)

        self.assertEqual(installed, [])
        self.assertFalse((self.destination / ".husky" / "pre-push").exists())

    def test_install_creates_missing_nested_parent_for_in_repo_hooks_path(self):
        # An in-repo core.hooksPath whose parent directories do not exist yet
        # must not crash -- Raven should create them, same as it would for the
        # top-level hooks dir.
        subprocess.run(
            [
                "git",
                "-C",
                str(self.destination),
                "config",
                "core.hooksPath",
                "nested/missing/hooks",
            ],
            capture_output=True,
            check=True,
        )
        self._write_hook("commit-msg")

        installed = raven.install_git_hooks(self.destination)

        self.assertEqual(installed, ["commit-msg"])
        link = self.destination / "nested" / "missing" / "hooks" / "commit-msg"
        self.assertEqual(link.read_text(encoding="utf-8"), hook_shim_text("commit-msg"))

    def test_install_skips_hooks_path_outside_repo(self):
        # A user-global core.hooksPath (e.g. set via --global) must not be
        # written into -- doing so would affect every repo using that path.
        global_hooks = self.destination.parent / "global-githooks"
        global_hooks.mkdir()
        self.addCleanup(shutil.rmtree, global_hooks, True)
        subprocess.run(
            ["git", "-C", str(self.destination), "config", "core.hooksPath", str(global_hooks)],
            capture_output=True,
            check=True,
        )
        self._write_hook("commit-msg")

        installed = raven.install_git_hooks(self.destination)

        self.assertEqual(installed, [])
        self.assertFalse((global_hooks / "commit-msg").exists())

    def test_install_does_not_crash_on_missing_global_hooks_path_parent(self):
        # Reproduces the reported crash: an absolute core.hooksPath whose
        # parent does not exist on disk must degrade gracefully, not traceback.
        missing_global_hooks = self.destination.parent / "does-not-exist-yet" / "githooks"
        self.addCleanup(shutil.rmtree, missing_global_hooks.parent, True)
        subprocess.run(
            [
                "git",
                "-C",
                str(self.destination),
                "config",
                "core.hooksPath",
                str(missing_global_hooks),
            ],
            capture_output=True,
            check=True,
        )
        self._write_hook("commit-msg")

        installed = raven.install_git_hooks(self.destination)

        self.assertEqual(installed, [])
        self.assertFalse(missing_global_hooks.exists())

    def test_detect_hook_manager_identifies_external_hooks_path(self):
        global_hooks = self.destination.parent / "global-githooks-detect"
        global_hooks.mkdir()
        self.addCleanup(shutil.rmtree, global_hooks, True)
        subprocess.run(
            ["git", "-C", str(self.destination), "config", "core.hooksPath", str(global_hooks)],
            capture_output=True,
            check=True,
        )

        self.assertEqual(raven.detect_hook_manager(self.destination), "external-hooks-path")

    def test_hook_manager_guidance_external_hooks_path_names_gate_commands(self):
        text = raven.hook_manager_guidance("external-hooks-path")
        self.assertIn("just check-fast", text)
        self.assertIn("just check", text)

    def test_git_hooks_dir_reports_actual_custom_path(self):
        custom_hooks = self.destination / ".githooks"
        custom_hooks.mkdir()
        subprocess.run(
            ["git", "-C", str(self.destination), "config", "core.hooksPath", ".githooks"],
            check=True,
        )

        self.assertEqual(raven.git_hooks_dir(self.destination), custom_hooks.resolve())

    def test_regular_file_warning_points_to_wiring(self):
        self._write_hook("pre-commit")
        existing = self.git_hooks_dir / "pre-commit"
        existing.write_text("#!/bin/sh\nmy own hook\n", encoding="utf-8")
        stderr = io.StringIO()

        with contextlib.redirect_stderr(stderr):
            installed = raven.install_git_hooks(self.destination)

        self.assertEqual(installed, [])
        msg = stderr.getvalue()
        self.assertIn("already exists as a regular file", msg)  # preserved substring
        self.assertIn("add `just check`", msg)  # no longer just "remove it"

    # -- shared with-verified-cache.sh script (crediting manual `just check` runs) --

    _CACHE_SCRIPT = "common/.raven/git-hooks/lib/with-verified-cache.sh"
    # A wrapped command that passes. Not `true`: that is the pre-#382 recipe
    # line, which the script refuses to credit (#442).
    _PASSING = ("sh", "-c", "exit 0")

    def _cache_script(self) -> Path:
        return raven.REPO_ROOT / self._CACHE_SCRIPT

    def test_cache_script_writes_stamp_when_head_resolves_and_tree_clean(self):
        # The wrapper mode pre-push uses must record HEAD after a clean pass.
        script = self._cache_script()
        subprocess.run(
            [
                "git",
                "-C",
                str(self.destination),
                "-c",
                "user.email=raven@example.com",
                "-c",
                "user.name=Raven Test",
                "commit",
                "--allow-empty",
                "-m",
                "init",
            ],
            capture_output=True,
            check=True,
        )
        head = subprocess.run(
            ["git", "-C", str(self.destination), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        stamp = self.destination / ".git" / "verified-check"
        self.assertFalse(stamp.exists())

        result = subprocess.run(
            ["/bin/sh", str(script), "check", *self._PASSING],
            cwd=self.destination,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(stamp.exists())
        self.assertEqual(stamp.read_text(encoding="utf-8").strip(), head)

    def test_cache_script_does_not_write_when_tree_dirty(self):
        # A cached pass must never vouch for uncommitted work -- same invariant
        # the pre-push hook itself enforces before writing.
        script = self._cache_script()
        subprocess.run(
            [
                "git",
                "-C",
                str(self.destination),
                "-c",
                "user.email=raven@example.com",
                "-c",
                "user.name=Raven Test",
                "commit",
                "--allow-empty",
                "-m",
                "init",
            ],
            capture_output=True,
            check=True,
        )
        (self.destination / "scratch.txt").write_text("dirty\n", encoding="utf-8")
        stamp = self.destination / ".git" / "verified-check"

        result = subprocess.run(
            ["/bin/sh", str(script), "check", *self._PASSING],
            cwd=self.destination,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(stamp.exists())

    def test_cache_script_does_not_write_without_a_resolvable_head(self):
        # An unborn HEAD (no commits yet) must not produce a stamp file.
        script = self._cache_script()
        stamp = self.destination / ".git" / "verified-check"

        result = subprocess.run(
            ["/bin/sh", str(script), "check", *self._PASSING],
            cwd=self.destination,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(stamp.exists())

    def test_cache_script_skips_and_reports_on_cache_hit(self):
        # A cache hit must not re-run the wrapped command, and should say so on
        # stderr so a skipped run is visible rather than silently identical to
        # a real one.
        script = self._cache_script()
        subprocess.run(
            [
                "git",
                "-C",
                str(self.destination),
                "-c",
                "user.email=raven@example.com",
                "-c",
                "user.name=Raven Test",
                "commit",
                "--allow-empty",
                "-m",
                "init",
            ],
            capture_output=True,
            check=True,
        )
        stamp = self.destination / ".git" / "verified-check"
        first = subprocess.run(
            ["/bin/sh", str(script), "check", *self._PASSING],
            cwd=self.destination,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertTrue(stamp.exists())

        second = subprocess.run(
            ["/bin/sh", str(script), "check", "sh", "-c", "exit 1"],
            cwd=self.destination,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("skipping", second.stderr)

    def test_cache_script_force_always_runs_but_still_writes_stamp(self):
        # --force is what pre-push uses when refs_match_head=0: the cache must
        # never satisfy a skip, but a real success is still worth recording.
        script = self._cache_script()
        subprocess.run(
            [
                "git",
                "-C",
                str(self.destination),
                "-c",
                "user.email=raven@example.com",
                "-c",
                "user.name=Raven Test",
                "commit",
                "--allow-empty",
                "-m",
                "init",
            ],
            capture_output=True,
            check=True,
        )
        stamp = self.destination / ".git" / "verified-check"
        marker = self.destination / "ran.txt"

        subprocess.run(
            ["/bin/sh", str(script), "check", *self._PASSING],
            cwd=self.destination,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertTrue(stamp.exists())

        result = subprocess.run(
            ["/bin/sh", str(script), "--force", "check", "sh", "-c", f"touch {marker}"],
            cwd=self.destination,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(marker.exists(), "the wrapped command must still run under --force")

    def test_pre_push_skips_after_manual_check_stamps_same_head(self):
        # A manual `just check` run (simulated here by the `--begin`/`--finish`
        # pair the `check` recipe runs around its gates) must earn the same
        # push-time skip as a run triggered by the hook itself.
        hook = raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-push"
        env, head, stamp = self._prepare_verified_repo(just_exit=1)
        self.assertFalse(stamp.exists())

        for mode in ("--begin", "--finish"):
            manual_check = subprocess.run(
                ["/bin/sh", str(self._cache_script()), mode, "check", "4242"],
                cwd=self.destination,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(manual_check.returncode, 0, manual_check.stderr)
        self.assertTrue(stamp.exists())

        # `just` is rigged to exit 1 here -- if the hook actually invoked it,
        # this push would fail. A 0 means the hook trusted the manual stamp.
        push_result = subprocess.run(
            ["/bin/sh", str(hook)],
            cwd=self.destination,
            env=env,
            input=self._push_stdin(head),
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(push_result.returncode, 0, push_result.stderr)

    # The `check` recipe templates shipped before #382, which a customized
    # justfile can still carry because upgrade does not overwrite it.
    _LEGACY_CHECK_RECIPE = (
        "check: check-fast typecheck test\n"
        "    [ -f .raven/git-hooks/lib/with-verified-cache.sh ] && "
        "sh .raven/git-hooks/lib/with-verified-cache.sh check true || true"
    )

    def _prepare_just_check_repo(self, check_recipes: str | None = None) -> dict[str, str]:
        """Commit the shipped `_verify-begin` and `check` recipes over stub gates.

        The stub `test` gate fails when FAIL_TEST is set, and commits when
        RACE_COMMIT is set: a deterministic stand-in for a commit made while a
        backgrounded `just check` is still running. `check_recipes` replaces
        the shipped recipes. Returns the env for `just`.
        """
        if check_recipes is None:
            shipped = (raven.REPO_ROOT / "python" / "justfile").read_text(encoding="utf-8")
            check_recipes = (
                self._extract_recipe(shipped, "_verify-begin")
                + "\n\n"
                + self._extract_recipe(shipped, "check")
            )
        (self.destination / "justfile").write_text(
            "check-fast:\n    @true\n\ntypecheck:\n    @true\n\ntest:\n"
            '    [ -z "${FAIL_TEST:-}" ]\n'
            '    if [ -n "${RACE_COMMIT:-}" ]; then git commit -q --allow-empty -m B; fi\n\n'
            + check_recipes
            + "\n",
            encoding="utf-8",
        )
        lib_dir = self.git_hooks_src / "lib"
        lib_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy(self._cache_script(), lib_dir / "with-verified-cache.sh")
        for args in (
            ["config", "user.email", "raven@example.com"],
            ["config", "user.name", "Raven Test"],
            ["add", "-A"],
            ["commit", "-q", "-m", "A"],
        ):
            subprocess.run(
                ["git", "-C", str(self.destination), *args], capture_output=True, check=True
            )
        return dict(os.environ)

    def _just(self, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["just", *args],
            cwd=self.destination,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def _pre_push(self, env: dict[str, str], local_sha: str) -> subprocess.CompletedProcess[str]:
        hook = raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-push"
        return subprocess.run(
            ["/bin/sh", str(hook)],
            cwd=self.destination,
            env=env,
            input=self._push_stdin(local_sha),
            capture_output=True,
            text=True,
            check=False,
        )

    @unittest.skipUnless(_HAVE_JUST, "just not installed")
    def test_just_check_on_clean_tree_stamps_head_and_pre_push_skips(self):
        env = self._prepare_just_check_repo()
        stamp = self.destination / ".git" / "verified-check"

        result = self._just(env, "check")

        self.assertEqual(result.returncode, 0, result.stderr)
        head = self._head()
        self.assertEqual(stamp.read_text(encoding="utf-8").strip(), head)
        # The fake `just` fails, so a 0 means the hook trusted the stamp.
        self.assertEqual(self._pre_push(self._fake_just_env(1), head).returncode, 0)

    @unittest.skipUnless(_HAVE_JUST, "just not installed")
    def test_commit_made_during_just_check_is_not_stamped(self):
        # The check ran on A; crediting B would let pre-push skip B's gate.
        env = self._prepare_just_check_repo()
        stamp = self.destination / ".git" / "verified-check"
        before = self._head()

        result = self._just({**env, "RACE_COMMIT": "1"}, "check")

        self.assertEqual(result.returncode, 0, result.stderr)
        head = self._head()
        self.assertNotEqual(head, before)
        self.assertFalse(stamp.exists())
        self.assertEqual(self._pre_push(self._fake_just_env(1), head).returncode, 1)

    @unittest.skipUnless(_HAVE_JUST, "just not installed")
    def test_just_no_deps_check_writes_no_stamp(self):
        # The failed run leaves its start marker behind; a later `--no-deps`
        # run, which runs no gate, must not be able to consume it.
        env = self._prepare_just_check_repo()
        stamp = self.destination / ".git" / "verified-check"
        self.assertNotEqual(self._just({**env, "FAIL_TEST": "1"}, "check").returncode, 0)

        result = self._just(env, "--no-deps", "check")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(stamp.exists())

    @unittest.skipUnless(_HAVE_JUST, "just not installed")
    def test_legacy_check_recipe_line_leaves_pre_push_gate_running(self):
        # #442: the pre-#382 line stamps from the recipe's last line, so it
        # cannot tell which commit the gates ran on. It must credit nothing,
        # say what to change, and leave `just check` passing.
        env = self._prepare_just_check_repo(self._LEGACY_CHECK_RECIPE)
        stamp = self.destination / ".git" / "verified-check"

        result = self._just(env, "check")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(stamp.exists())
        self.assertIn("_verify-begin", result.stderr)
        self.assertIn("--finish check", result.stderr)
        # The fake `just` fails, so a 1 means the hook ran the gate itself.
        self.assertEqual(self._pre_push(self._fake_just_env(1), self._head()).returncode, 1)

    @unittest.skipUnless(_HAVE_JUST, "just not installed")
    def test_just_check_in_linked_worktree_falls_back_to_main_checkout_helper(self):
        # `.raven/` is gitignored, so a new worktree has no helper of its own.
        env = self._prepare_just_check_repo()
        (self.destination / ".gitignore").write_text(".raven/\n", encoding="utf-8")
        git = ["git", "-C", str(self.destination)]
        for args in (
            ["rm", "-r", "-q", "--cached", ".raven"],
            ["add", ".gitignore"],
            ["commit", "-q", "-m", "ignore .raven"],
        ):
            subprocess.run([*git, *args], capture_output=True, check=True)
        wt_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(wt_tmp.cleanup)
        wt = Path(wt_tmp.name) / "wt"
        subprocess.run(
            [*git, "worktree", "add", "-q", str(wt), "-b", "wt"], capture_output=True, check=True
        )

        def in_wt(*cmd: str) -> str:
            result = self._run_in(wt, env, *cmd)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.strip()

        git_dir = Path(in_wt("git", "rev-parse", "--absolute-git-dir"))
        stamp = git_dir / "verified-check"
        stubs = "".join(
            f"{gate}:\n    @true\n\n"
            for gate in ("check-fast", "typecheck", "test", "vet", "build")
        )
        justfiles = [raven.REPO_ROOT / "justfile", *raven.REPO_ROOT.glob("*/justfile")]
        for shipped_path in justfiles:
            with self.subTest(justfile=shipped_path.relative_to(raven.REPO_ROOT)):
                shipped = shipped_path.read_text(encoding="utf-8")
                (wt / "justfile").write_text(
                    stubs
                    + self._extract_recipe(shipped, "_verify-begin")
                    + "\n\n"
                    + self._extract_recipe(shipped, "check")
                    + "\n",
                    encoding="utf-8",
                )
                in_wt("git", "commit", "-q", "--allow-empty", "-am", "recipes")

                in_wt("just", "check")

                self.assertEqual(
                    stamp.read_text(encoding="utf-8").strip(), in_wt("git", "rev-parse", "HEAD")
                )

        # A worktree with its own helper uses that one.
        own = wt / ".raven" / "git-hooks" / "lib" / "with-verified-cache.sh"
        own.parent.mkdir(parents=True)
        own.write_text('echo "own $1" >&2\n', encoding="utf-8")
        result = self._run_in(wt, env, "just", "check")
        self.assertIn("own --begin", result.stderr)
        self.assertIn("own --finish", result.stderr)

        # No helper in either place: `check` still passes.
        own.unlink()
        (self.git_hooks_src / "lib" / "with-verified-cache.sh").unlink()
        stamp.unlink()
        in_wt("just", "check")
        self.assertFalse(stamp.exists())

    @staticmethod
    def _run_in(cwd: Path, env: dict[str, str], *cmd: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, check=False)

    def test_cache_script_legacy_true_command_writes_no_stamp(self):
        # Same form without `just`, under both wrapper modes.
        self._prepare_just_check_repo()
        stamp = self.destination / ".git" / "verified-check"

        for args in (("check", "true"), ("--force", "check", "true")):
            result = subprocess.run(
                ["/bin/sh", str(self._cache_script()), *args],
                cwd=self.destination,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("_verify-begin", result.stderr)
            self.assertFalse(stamp.exists(), args)

    def test_cache_script_does_not_stamp_when_head_moves_during_command(self):
        # pre-push wraps `just check` in the script directly; a commit made
        # while that runs must not be credited either.
        self._prepare_just_check_repo()
        stamp = self.destination / ".git" / "verified-check"

        result = subprocess.run(
            [
                "/bin/sh",
                str(self._cache_script()),
                "check",
                "git",
                "commit",
                "-q",
                "--allow-empty",
                "-m",
                "B",
            ],
            cwd=self.destination,
            env=dict(os.environ),
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(stamp.exists())

    def test_check_recipes_bracket_the_gate_with_the_shared_cache_script(self):
        # Only the full-gate `check` target may credit the stamp; narrower
        # targets like `check-fast` must not, since they are not a full
        # verification pass. Every template starts `check` with the same
        # `_verify-begin` and ends it with the same line, so the binding the
        # tests above exercise on the python template holds for all of them.
        root = raven.REPO_ROOT
        candidates = [root / "justfile", *sorted(root.glob("*/justfile"))]
        justfiles = [
            p for p in candidates if p.is_file() and "check:" in p.read_text(encoding="utf-8")
        ]
        self.assertGreaterEqual(len(justfiles), 8, [str(p) for p in justfiles])
        reference = (root / "python" / "justfile").read_text(encoding="utf-8")
        begin = self._extract_recipe(reference, "_verify-begin")
        check_body = self._extract_recipe(reference, "check").splitlines()[1:]
        self.assertIn("--begin check", begin)
        self.assertIn("--finish check", "\n".join(check_body))
        for jf in justfiles:
            text = jf.read_text(encoding="utf-8")
            check_recipe = self._extract_recipe(text, "check").splitlines()
            check_fast_recipe = self._extract_recipe(text, "check-fast")
            self.assertEqual(self._extract_recipe(text, "_verify-begin"), begin, str(jf))
            self.assertEqual(check_recipe[0].split()[1], "_verify-begin", str(jf))
            self.assertEqual(check_recipe[1:], check_body, str(jf))
            self.assertNotIn("with-verified-cache.sh", check_fast_recipe, str(jf))

    def test_pre_push_comment_notes_stamp_may_originate_from_manual_run(self):
        pre_push = (raven.REPO_ROOT / "common" / ".raven" / "git-hooks" / "pre-push").read_text(
            encoding="utf-8"
        )
        self.assertIn("manual", pre_push.lower())


class HookManagerNoticeTests(unittest.TestCase):
    """What `install` and `upgrade` tell the user when a hook manager owns the hooks dir.

    Under husky or an out-of-repo `core.hooksPath`, Raven still writes
    `.raven/git-hooks/` but installs no symlinks, so nothing ever executes
    those scripts. The notice has to say that, on every run that reports what
    a template does -- including `--dry-run`, which is the run someone makes
    while deciding whether a hook fix is worth taking.
    """

    def setUp(self):
        _isolate_git_env(self)

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.destination = Path(self.tmp.name)
        subprocess.run(["git", "init", str(self.destination)], capture_output=True, check=True)
        (self.destination / ".husky" / "_").mkdir(parents=True)
        subprocess.run(
            ["git", "-C", str(self.destination), "config", "core.hooksPath", ".husky/_"],
            capture_output=True,
            check=True,
        )

    def _run_cmd(self, command, namespace) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = command(namespace)
        self.assertEqual(rc, 0, out.getvalue())
        return out.getvalue()

    def _install(self) -> str:
        return self._run_cmd(raven.cmd_install, install_ns(self.destination))

    def _assert_notice(self, output: str) -> None:
        self.assertIn("husky", output)
        self.assertIn(".raven/git-hooks", output)

    def test_guidance_husky_names_the_inert_vendored_hooks(self):
        text = raven.hook_manager_guidance("husky")
        self.assertIn(".raven/git-hooks", text)

    def test_guidance_external_hooks_path_names_the_inert_vendored_hooks(self):
        text = raven.hook_manager_guidance("external-hooks-path")
        self.assertIn(".raven/git-hooks", text)

    def test_install_reports_hook_manager(self):
        self._assert_notice(self._install())

    def test_install_dry_run_reports_hook_manager(self):
        self._assert_notice(
            self._run_cmd(raven.cmd_install, install_ns(self.destination, dry_run=True))
        )

    def test_upgrade_reports_hook_manager(self):
        self._install()
        self._assert_notice(self._run_cmd(raven.cmd_upgrade, upgrade_ns(self.destination)))

    def test_upgrade_dry_run_reports_hook_manager(self):
        self._install()
        self._assert_notice(
            self._run_cmd(raven.cmd_upgrade, upgrade_ns(self.destination, dry_run=True))
        )

    def test_no_notice_without_a_hook_manager(self):
        subprocess.run(
            ["git", "-C", str(self.destination), "config", "--unset", "core.hooksPath"],
            capture_output=True,
            check=True,
        )
        output = self._run_cmd(raven.cmd_install, install_ns(self.destination, dry_run=True))
        self.assertNotIn("Hook manager detected", output)


class MissingGateToolNoticeTests(unittest.TestCase):
    """#242 -- the pre-push hook `install`/`upgrade` just wired up starts
    gating every push immediately. A missing gate tool must be named before
    that first push, not discovered from a raw tool error naming neither
    Raven nor the fix.
    """

    def setUp(self):
        _isolate_git_env(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.destination = Path(self.tmp.name)
        subprocess.run(["git", "init", str(self.destination)], capture_output=True, check=True)

    def _run_cmd(self, command, namespace) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = command(namespace)
        self.assertEqual(rc, 0, out.getvalue())
        return out.getvalue()

    def test_install_names_a_missing_gate_tool(self):
        with mock.patch("raven_lib.cli.missing_gate_tools", return_value=["pytest"]):
            output = self._run_cmd(raven.cmd_install, install_ns(self.destination))
        self.assertIn("gate tool(s) not installed", output)
        self.assertIn("pytest", output)
        self.assertIn("git push", output)

    def test_install_is_silent_when_all_gate_tools_are_present(self):
        with mock.patch("raven_lib.cli.missing_gate_tools", return_value=[]):
            output = self._run_cmd(raven.cmd_install, install_ns(self.destination))
        self.assertNotIn("gate tool(s) not installed", output)

    def test_upgrade_also_names_a_missing_gate_tool(self):
        with mock.patch("raven_lib.cli.missing_gate_tools", return_value=[]):
            self._run_cmd(raven.cmd_install, install_ns(self.destination))
        with mock.patch("raven_lib.cli.missing_gate_tools", return_value=["pyright"]):
            output = self._run_cmd(raven.cmd_upgrade, upgrade_ns(self.destination))
        self.assertIn("gate tool(s) not installed", output)
        self.assertIn("pyright", output)

    def test_no_notice_when_a_hook_manager_owns_the_hooks_dir(self):
        # Raven's own pre-push never runs here, so there is nothing for a
        # missing gate tool to block yet -- warning would misattribute a gate
        # this install did not wire up.
        (self.destination / ".husky" / "_").mkdir(parents=True)
        subprocess.run(
            ["git", "-C", str(self.destination), "config", "core.hooksPath", ".husky/_"],
            capture_output=True,
            check=True,
        )
        with mock.patch("raven_lib.cli.missing_gate_tools", return_value=["pytest"]):
            output = self._run_cmd(raven.cmd_install, install_ns(self.destination))
        self.assertNotIn("gate tool(s) not installed", output)


class WorktreeHookShimTests(unittest.TestCase):
    """Hooks installed from a linked worktree must outlive it and stay per-worktree.

    Linked worktrees share one hooks directory. A symlink from there into one
    worktree's `.raven/git-hooks/` dangles when that worktree is removed (git then
    skips the hook silently) and makes every other worktree run its scripts.
    """

    def setUp(self):
        _isolate_git_env(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.main = root / "main"
        self.log = root / "hook.log"
        self.main.mkdir()
        self._git(self.main, "init")
        self._write_script(self.main, "main")
        self._git(self.main, "add", "-A")
        self._commit(self.main)

    def _git(self, cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True
        )

    def _commit(self, cwd: Path) -> subprocess.CompletedProcess[str]:
        return self._git(
            cwd,
            "-c",
            "user.email=raven@example.com",
            "-c",
            "user.name=Raven Test",
            "commit",
            "--allow-empty",
            "-m",
            "x",
        )

    def _write_script(self, checkout: Path, tag: str) -> None:
        script = checkout / ".raven" / "git-hooks" / "pre-commit"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(f'#!/bin/sh\necho "{tag}" >> "{self.log}"\n', encoding="utf-8")
        script.chmod(0o755)

    def _add_worktree(self, name: str) -> Path:
        wt = self.main.parent / name
        self._git(self.main, "worktree", "add", "-q", str(wt), "-b", name)
        return wt

    def _ran(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").split() if self.log.exists() else []

    def test_hook_survives_removal_of_the_worktree_that_installed_it(self):
        wt = self._add_worktree("wt-a")
        raven.install_git_hooks(wt)
        self._git(self.main, "worktree", "remove", "--force", str(wt))
        self.assertFalse(wt.exists())

        self._commit(self.main)

        self.assertEqual(self._ran(), ["main"])

    def test_each_worktree_runs_its_own_hook_script(self):
        wt = self._add_worktree("wt-b")
        self._write_script(wt, "wt-b")
        raven.install_git_hooks(self.main)

        self._commit(self.main)
        self._commit(wt)

        self.assertEqual(self._ran(), ["main", "wt-b"])

    def test_staged_prose_gate_falls_back_in_a_linked_worktree(self):
        wt = self._add_worktree("wt-prose")
        hooks = self.main / ".raven" / "git-hooks"
        shipped = raven.REPO_ROOT / "common" / ".raven" / "git-hooks"
        shutil.copy2(shipped / "pre-commit", hooks)
        shutil.copytree(shipped / "lib", hooks / "lib")
        raven.install_git_hooks(self.main)
        (wt / ".raven" / "git-hooks" / "pre-commit").unlink()
        self._git(wt, "update-index", "--assume-unchanged", ".raven/git-hooks/pre-commit")
        self._git(wt, "config", "commit.gpgsign", "false")
        (wt / ".raven" / "config.toml").write_text(
            "[git_hooks]\nrequire_secret_scan = false\n", encoding="utf-8"
        )

        doc = wt / "guide.md"
        for contrast in (
            "## Islands, not server rendering\n",
            "Use islands — not a server.\n",
            "Use islands,\nnot a server.\n",
        ):
            with self.subTest(contrast=contrast):
                doc.write_text(contrast, encoding="utf-8")
                self._git(wt, "add", "guide.md")
                doc.write_text("Islands render locally.\n", encoding="utf-8")
                with self.assertRaises(subprocess.CalledProcessError) as blocked:
                    self._commit(wt)
                self.assertIn("guide.md:1: x-not-y", blocked.exception.stderr)

        doc.write_text(
            "Use `cwd`, not `PWD`.\nUse <code>cwd</code> — not <code>PWD</code>.\n"
            "It runs locally, not necessarily in CI.\n\n"
            "```text\nIslands, not server rendering\n```\n",
            encoding="utf-8",
        )
        self._git(wt, "add", "guide.md")
        doc.write_text("## Islands, not server rendering\n", encoding="utf-8")
        self._commit(wt)

    def test_fallback_hook_checks_the_linked_worktree_not_the_main_checkout(self):
        # A worktree on a branch from before the suppression existed stages a
        # file the main checkout already committed. Checked against the main
        # checkout's HEAD, it would count as grandfathered and pass.
        wt = self._add_worktree("wt-gate")
        line = "y = 2  # no" + "qa\n"
        (self.main / "c.py").write_text(line, encoding="utf-8")
        self._git(self.main, "add", "c.py")
        self._commit(self.main)
        hooks = self.main / ".raven" / "git-hooks"
        shipped = raven.REPO_ROOT / "common" / ".raven" / "git-hooks"
        shutil.copy2(shipped / "pre-commit", hooks)
        shutil.copytree(shipped / "lib", hooks / "lib")
        raven.install_git_hooks(self.main)
        (wt / ".raven" / "git-hooks" / "pre-commit").unlink()
        self._git(wt, "update-index", "--assume-unchanged", ".raven/git-hooks/pre-commit")
        self._git(wt, "config", "commit.gpgsign", "false")
        (wt / "c.py").write_text(line, encoding="utf-8")
        self._git(wt, "add", "c.py")

        with self.assertRaises(subprocess.CalledProcessError) as blocked:
            self._commit(wt)

        self.assertIn("c.py:1:", blocked.exception.stderr)
        self.assertIn("suppression", blocked.exception.stderr)

    def _install_shipped_hooks(self) -> None:
        """Put the shipped hook scripts in the main checkout and install the shims."""
        hooks = self.main / ".raven" / "git-hooks"
        shipped = raven.REPO_ROOT / "common" / ".raven" / "git-hooks"
        for name in ("pre-commit", "pre-push", "commit-msg"):
            shutil.copy2(shipped / name, hooks)
        shutil.copytree(shipped / "lib", hooks / "lib", dirs_exist_ok=True)
        raven.install_git_hooks(self.main)

    def test_fallback_commit_msg_reads_the_linked_worktrees_config(self):
        wt = self._add_worktree("wt-msg")
        self._install_shipped_hooks()
        (wt / ".raven" / "config.toml").write_text(
            "[git_hooks]\nstrip_ai_attribution = false\n", encoding="utf-8"
        )
        trailer = "Co-Authored-By: Claude Sonnet 4.6 <noreply@anthropic.com>"

        identity = ("-c", "user.email=raven@example.com", "-c", "user.name=Raven Test")
        self._git(wt, *identity, "commit", "--allow-empty", "-m", f"x\n\n{trailer}")

        self.assertIn(trailer, self._git(wt, "log", "-1", "--format=%B").stdout)

    def test_fallback_pre_push_reads_the_linked_worktrees_config(self):
        wt = self._add_worktree("wt-push")
        self._install_shipped_hooks()
        remote = self.main.parent / "remote.git"
        self._git(self.main.parent, "init", "-q", "--bare", str(remote))
        (wt / ".raven" / "config.toml").write_text(
            "[git_hooks]\nblock_ai_attribution_content = false\n", encoding="utf-8"
        )
        (wt / "note.txt").write_text("Generated " + "with Claude\n", encoding="utf-8")
        self._git(wt, "add", "note.txt")
        self._commit(wt)

        self._git(wt, "push", "-q", str(remote), "wt-push")

        self.assertIn("wt-push", self._git(remote, "branch", "--list", "wt-push").stdout)

    def test_legacy_symlinks_are_migrated_and_foreign_hooks_kept(self):
        hooks = self.main / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        for name in ("pre-push", "commit-msg"):
            (self.main / ".raven" / "git-hooks" / name).write_text("#!/bin/sh\n", encoding="utf-8")
        live = hooks / "pre-commit"
        live.symlink_to("../../.raven/git-hooks/pre-commit")
        dangling = hooks / "pre-push"
        dangling.symlink_to("../../../gone-worktree/.raven/git-hooks/pre-push")
        foreign = hooks / "commit-msg"
        foreign.write_text("#!/bin/sh\necho mine\n", encoding="utf-8")
        self.assertTrue(dangling.is_symlink() and not dangling.exists())
        stderr = io.StringIO()

        with contextlib.redirect_stderr(stderr):
            installed = raven.install_git_hooks(self.main)

        self.assertEqual(installed, ["pre-commit", "pre-push"])
        for link, name in ((live, "pre-commit"), (dangling, "pre-push")):
            self.assertFalse(link.is_symlink(), name)
            self.assertEqual(link.read_text(encoding="utf-8"), hook_shim_text(name))
        self.assertEqual(foreign.read_text(encoding="utf-8"), "#!/bin/sh\necho mine\n")
        self.assertEqual(
            (self.main / ".raven" / "git-hooks" / "pre-commit").read_text(encoding="utf-8"),
            f'#!/bin/sh\necho "main" >> "{self.log}"\n',
        )

    def test_shim_forwards_arguments_and_stdin_to_the_worktree_script(self):
        out = self.log.parent / "args.txt"
        script = self.main / ".raven" / "git-hooks" / "pre-push"
        script.write_text(f'#!/bin/sh\necho "$@" > "{out}"\ncat >> "{out}"\n', encoding="utf-8")
        script.chmod(0o755)
        raven.install_git_hooks(self.main)

        subprocess.run(
            [str(self.main / ".git" / "hooks" / "pre-push"), "origin", "url"],
            cwd=self.main,
            input="refs/heads/x abc refs/heads/x def\n",
            text=True,
            check=True,
        )

        self.assertEqual(
            out.read_text(encoding="utf-8"), "origin url\nrefs/heads/x abc refs/heads/x def\n"
        )

    def test_shim_fails_open_with_a_notice_when_the_script_is_missing(self):
        raven.install_git_hooks(self.main)
        (self.main / ".raven" / "git-hooks" / "pre-commit").unlink()

        result = subprocess.run(
            [str(self.main / ".git" / "hooks" / "pre-commit")],
            cwd=self.main,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertEqual(len(result.stderr.strip().splitlines()), 1)
        self.assertTrue(result.stderr.startswith("raven:"), result.stderr)

    def test_shim_is_posix_sh_compatible_for_windows_git_bash(self):
        """Git for Windows runs hooks through its own sh: LF endings, no bashisms."""
        raven.install_git_hooks(self.main)
        shim = self.main / ".git" / "hooks" / "pre-commit"
        raw = shim.read_bytes()

        self.assertTrue(raw.startswith(b"#!/bin/sh\n"))
        self.assertNotIn(b"\r", raw)
        for bashism in ("[[", "local ", "function ", "<(", "=~", "source "):
            self.assertNotIn(bashism, raw.decode("utf-8"))
        for shell in ("sh", "dash"):
            exe = shutil.which(shell)
            if exe:
                result = subprocess.run([exe, "-n", str(shim)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, f"{shell}: {result.stderr}")


class HookLinkActionTests(unittest.TestCase):
    """The decision `install_git_hooks` makes for each hook path.

    This chooses when to unlink a file inside the user's `.git` directory, so
    every case is asserted directly rather than inferred from the handful of
    end-to-end installs above.
    """

    SHIM = "#!/bin/sh\n# raven-git-hook-shim: current\n"

    def test_nothing_present_is_created(self):
        self.assertIs(
            hook_link_action(
                exists=False, is_symlink=False, content=None, expected_content=self.SHIM
            ),
            HookLinkAction.CREATE,
        )

    def test_current_shim_is_left_alone(self):
        self.assertIs(
            hook_link_action(
                exists=True, is_symlink=False, content=self.SHIM, expected_content=self.SHIM
            ),
            HookLinkAction.ALREADY_INSTALLED,
        )

    def test_out_of_date_shim_is_rewritten(self):
        self.assertIs(
            hook_link_action(
                exists=True,
                is_symlink=False,
                content="#!/bin/sh\n# raven-git-hook-shim: older\n",
                expected_content=self.SHIM,
            ),
            HookLinkAction.REWRITE_SHIM,
        )

    def test_any_symlink_is_replaced(self):
        # A legacy Raven link into a worktree, or a stale foreign link.
        self.assertIs(
            hook_link_action(
                exists=True, is_symlink=True, content=None, expected_content=self.SHIM
            ),
            HookLinkAction.REPLACE_SYMLINK,
        )

    def test_regular_file_is_never_touched(self):
        # Someone else's hook. Raven warns and leaves it; overwriting it would
        # silently discard hook logic the user wrote.
        self.assertIs(
            hook_link_action(
                exists=True,
                is_symlink=False,
                content="#!/bin/sh\necho mine\n",
                expected_content=self.SHIM,
            ),
            HookLinkAction.LEAVE_REGULAR_FILE,
        )

    def test_broken_symlink_is_replaced_not_treated_as_empty(self):
        # `exists` follows symlinks, so a dangling link reports exists=False.
        # It must still be unlinked before the shim is written -- treating it
        # as an empty slot would make the write follow the link or fail.
        self.assertIs(
            hook_link_action(
                exists=False, is_symlink=True, content=None, expected_content=self.SHIM
            ),
            HookLinkAction.REPLACE_SYMLINK,
        )


if __name__ == "__main__":
    unittest.main()
