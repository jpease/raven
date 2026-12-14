"""The shipped hooks must not pass git's exported environment down to the gate.

Git sets `GIT_DIR` (and friends) for every hook it runs. Neither `git -C <dir>`
nor `cd` overrides an exported `GIT_DIR`, so anything the hook invokes inherits
a pointer at the real repository. A gate whose test suite builds throwaway git
fixtures then has its `git -C "$sandbox" config user.email ...` land in the real
`.git/config`. Observed downstream as ~50 commits authored by a fixture identity
with commit signing silently disabled, and durable: a linked worktree shares the
same config file.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from helpers import REPO_ROOT, RavenTestCase

HOOKS_SRC = REPO_ROOT / "common" / ".raven" / "git-hooks"
_GUARDED = ("pre-commit", "pre-push")
_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
)


class GuardPresenceTests(unittest.TestCase):
    def test_both_gate_hooks_unset_the_inherited_git_environment(self):
        for name in _GUARDED:
            text = (HOOKS_SRC / name).read_text(encoding="utf-8")
            with self.subTest(hook=name):
                for var in _VARS:
                    self.assertIn(var, text, f"{name} does not unset {var}")

    def test_the_unset_precedes_the_first_git_invocation(self):
        # Unsetting after the hook has already shelled out to git would leave
        # that first call redirected, which is the whole failure mode.
        for name in _GUARDED:
            text = (HOOKS_SRC / name).read_text(encoding="utf-8")
            lines = [ln for ln in text.splitlines() if not ln.strip().startswith("#")]
            unset_at = next(i for i, ln in enumerate(lines) if ln.startswith("unset GIT_DIR"))
            git_at = next(
                (i for i, ln in enumerate(lines) if "git " in ln and not ln.startswith("unset")),
                len(lines),
            )
            with self.subTest(hook=name):
                self.assertLess(unset_at, git_at, f"{name} calls git before unsetting GIT_DIR")


# Assembled at runtime so the relaxation gate does not flag this file itself.
_BLANKET_NOQA = "x = 1  # " + "noqa\n"


@unittest.skipUnless(shutil.which("git"), "git is required")
class PoisonedEnvironmentTests(RavenTestCase):
    """End-to-end: a poisoned GIT_DIR must not reach the gate the hook runs."""

    def _run_hook(self, name: str, extra_env: dict) -> str:
        repo = self.destination
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "justfile").write_text("check-fast:\n    @true\n", encoding="utf-8")

        bin_dir = Path(self.destination).parent / "bin"
        bin_dir.mkdir(exist_ok=True)
        seen = bin_dir / "seen.txt"
        # A fake `just` that records whatever git environment reached it.
        (bin_dir / "just").write_text(
            f'#!/bin/sh\nprintf "GIT_DIR=[%s] GIT_INDEX_FILE=[%s] CFG=[%s%s%s%s]\\n" '
            f'"${{GIT_DIR-}}" "${{GIT_INDEX_FILE-}}" "${{GIT_CONFIG_PARAMETERS-}}" '
            f'"${{GIT_CONFIG_COUNT-}}" "${{GIT_CONFIG_KEY_0-}}" "${{GIT_CONFIG_VALUE_0-}}" '
            f'> {seen}\nexit 0\n',
            encoding="utf-8",
        )
        (bin_dir / "just").chmod(0o755)

        hook = repo / "hook"
        hook.write_text((HOOKS_SRC / name).read_text(encoding="utf-8"), encoding="utf-8")
        hook.chmod(0o755)
        lib_dir = repo / ".raven" / "git-hooks" / "lib"
        lib_dir.mkdir(parents=True)
        shutil.copy2(HOOKS_SRC / "lib" / "resolve-python.sh", lib_dir)

        env = {k: v for k, v in os.environ.items() if k != "PATH"}
        env["PATH"] = os.pathsep.join([str(bin_dir), "/usr/bin", "/bin"])
        env.update(extra_env)
        subprocess.run(
            ["sh", str(hook)],
            cwd=repo,
            env=env,
            input="",
            capture_output=True,
            text=True,
            check=False,
        )
        return seen.read_text(encoding="utf-8") if seen.exists() else ""

    def test_pre_commit_does_not_forward_a_poisoned_git_dir(self):
        decoy = str(Path(self.destination).parent / "someone-elses.git")
        observed = self._run_hook("pre-commit", {"GIT_DIR": decoy})
        self.assertIn("GIT_DIR=[]", observed, f"gate saw a git environment: {observed!r}")

    def test_pre_commit_keeps_the_commit_index_away_from_the_gate(self):
        # The captured index goes to the index readers only; a test suite run
        # by `just check-fast` must not see it.
        decoy = str(Path(self.destination).parent / "next-index.lock")
        observed = self._run_hook("pre-commit", {"GIT_INDEX_FILE": decoy})
        self.assertIn("GIT_INDEX_FILE=[]", observed, f"gate saw the index: {observed!r}")

    def test_pre_commit_does_not_forward_injected_git_config(self):
        observed = self._run_hook(
            "pre-commit",
            {
                "GIT_CONFIG_PARAMETERS": "'some.key=val'",
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "some.key",
                "GIT_CONFIG_VALUE_0": "val",
            },
        )
        self.assertIn("CFG=[]", observed, f"gate saw injected config: {observed!r}")

    def test_both_hooks_clear_the_injected_config_variables(self):
        for name in _GUARDED:
            text = (HOOKS_SRC / name).read_text(encoding="utf-8")
            with self.subTest(hook=name):
                for var in ("GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_"):
                    self.assertIn(var, text)


@unittest.skipUnless(shutil.which("git"), "git is required")
class CommitIndexTests(RavenTestCase):
    """`commit -a`, `-i` and pathspec commits hand the hook a private index.

    The hook's checks have to read that index, not `.git/index`, which git
    updates only after the hook returns.
    """

    def setUp(self):
        super().setUp()
        self.repo = self.destination / "repo"
        bin_dir = self.destination / "bin"
        bin_dir.mkdir()
        # python3 must be 3.11+ for the lib checks; `just` stays off PATH so
        # only the hook's own index readers run.
        (bin_dir / "python3").symlink_to(sys.executable)
        gitleaks = shutil.which("gitleaks")
        if gitleaks:
            (bin_dir / "gitleaks").symlink_to(gitleaks)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "PATH"}
        self.env["PATH"] = os.pathsep.join([str(bin_dir), "/usr/bin", "/bin"])
        self.env["GIT_CONFIG_GLOBAL"] = os.devnull
        self.env["GIT_CONFIG_NOSYSTEM"] = "1"
        self._git("init", "-q", str(self.repo), cwd=self.destination)
        self._git("config", "user.email", "fixture@example.com")
        self._git("config", "user.name", "Fixture")
        shutil.copytree(HOOKS_SRC, self.repo / ".raven" / "git-hooks")
        with (self.repo / ".git" / "info" / "exclude").open("a", encoding="utf-8") as fh:
            fh.write(".raven/\n")
        shim = self.repo / ".git" / "hooks" / "pre-commit"
        shim.write_text(
            '#!/bin/sh\nexec "$(git rev-parse --show-toplevel)/.raven/git-hooks/pre-commit" "$@"\n',
            encoding="utf-8",
        )
        shim.chmod(0o755)
        (self.repo / ".raven" / "git-hooks" / "pre-commit").chmod(0o755)
        (self.repo / "a.py").write_text("x = 1\n", encoding="utf-8")
        self._git("add", "a.py")
        self._git("commit", "-qm", "init")

    def _git(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *args],
            cwd=cwd or self.repo,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

    def _head(self) -> str:
        return self._git("rev-parse", "HEAD").stdout.strip()

    def _assert_blocked(self, *commit_args: str) -> None:
        before = self._head()
        result = self._git("commit", "-q", "-m", "change", *commit_args)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self._head(), before, "a commit was created")

    def test_commit_all_with_a_blanket_noqa_is_blocked(self):
        (self.repo / "a.py").write_text(_BLANKET_NOQA, encoding="utf-8")
        self._assert_blocked("-a")

    def test_pathspec_commit_with_a_blanket_noqa_is_blocked(self):
        (self.repo / "a.py").write_text(_BLANKET_NOQA, encoding="utf-8")
        self._assert_blocked("a.py")

    def test_include_commit_with_a_blanket_noqa_is_blocked(self):
        (self.repo / "a.py").write_text(_BLANKET_NOQA, encoding="utf-8")
        self._assert_blocked("-i", "a.py")

    @unittest.skipUnless(shutil.which("gitleaks"), "gitleaks is not installed")
    def test_commit_all_with_a_secret_is_blocked_by_gitleaks(self):
        # Assembled at runtime so this file holds no literal token.
        token = "ghp_" + "8mR2kQ7vXw4Lp9Tn3Bz6Hc1Yd5Fj0Ga2Ks7E"
        (self.repo / "a.py").write_text(f'x = 1\nTOKEN = "{token}"\n', encoding="utf-8")
        self._assert_blocked("-a")
