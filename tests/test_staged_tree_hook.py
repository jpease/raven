"""The pre-commit hook's `check-staged` run judges the commit, not the working tree."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import venv
from pathlib import Path

from tests.helpers import add_fake_gitleaks, raven

HOOKS_SRC = raven.REPO_ROOT / "common" / ".raven" / "git-hooks"

#: Each recipe passes only when `value` and `user` agree in the tree it sees.
_CHECK_FAST = """\
check-fast:
    @cmp value user
"""
_JUSTFILE = f"""\
{_CHECK_FAST}
check-staged:
    @cmp value user
    @test -f "$RAVEN_CHECKOUT_DIR/value"
    @pwd > "$RAVEN_CHECKOUT_DIR/.git/staged-tree"
"""


@unittest.skipUnless(shutil.which("just"), "just is not installed")
class StagedTreeHookTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.repo.mkdir()
        bin_dir = Path(tmp.name) / "bin"
        bin_dir.mkdir()
        add_fake_gitleaks(bin_dir)
        self.env = {
            "PATH": os.pathsep.join([str(bin_dir), os.environ["PATH"]]),
            "HOME": tmp.name,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        }
        self._git("init", "-q")
        self._write("justfile", _JUSTFILE)
        self._write("value", "one\n")
        self._write("user", "one\n")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "base")
        hook = self.repo / ".git" / "hooks" / "pre-commit"
        shutil.copy2(HOOKS_SRC / "pre-commit", hook)
        hook.chmod(0o755)
        lib = self.repo / ".raven" / "git-hooks" / "lib"
        lib.mkdir(parents=True)
        shutil.copy2(HOOKS_SRC / "lib" / "resolve-python.sh", lib)

    def _write(self, name: str, text: str) -> None:
        (self.repo / name).write_text(text, encoding="utf-8")

    def _git(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *args], cwd=self.repo, env=self.env, capture_output=True, text=True
        )

    def test_partial_commit_needing_its_unstaged_half_is_blocked(self) -> None:
        self._write("value", "two\n")
        self._write("user", "two\n")
        self._git("add", "user")
        result = self._git("commit", "-m", "half")
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.repo / "value").read_text(encoding="utf-8"), "two\n")

    def test_whole_commit_passes_despite_broken_unstaged_work(self) -> None:
        self._write("value", "two\n")
        self._write("user", "two\n")
        self._git("add", "value", "user")
        self._write("value", "broken\n")
        result = self._git("commit", "-m", "whole")
        self.assertEqual(result.returncode, 0, result.stderr)
        exported = (self.repo / ".git" / "staged-tree").read_text(encoding="utf-8").strip()
        self.assertFalse(Path(exported).exists())

    def test_pathspec_commit_is_judged_by_its_private_index(self) -> None:
        self._write("value", "two\n")
        self._write("user", "two\n")
        self._git("add", "value", "user")
        result = self._git("commit", "-m", "half", "--", "user")
        self.assertNotEqual(result.returncode, 0, result.stderr)

    def test_without_the_recipe_check_fast_still_gates_the_commit(self) -> None:
        self._write("justfile", _CHECK_FAST)
        self._git("add", "justfile")
        passing = self._git("commit", "-m", "drop the recipe")
        self.assertEqual(passing.returncode, 0, passing.stderr)
        self._write("user", "two\n")
        self._git("add", "user")
        self.assertNotEqual(self._git("commit", "-m", "mismatch").returncode, 0)


@unittest.skipUnless(
    all(shutil.which(tool) for tool in ("just", "ruff", "pyright")),
    "needs just, ruff and pyright",
)
class PythonCheckStagedTest(unittest.TestCase):
    """The shipped Python recipe, run on a tree as the hook exports it."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tree = Path(tmp.name)
        for name in ("justfile", "pyproject.toml"):
            shutil.copy2(raven.REPO_ROOT / "python" / name, self.tree / name)

    def _check_staged(self, checkout: Path | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["just", "check-staged"],
            cwd=self.tree,
            env={**os.environ, "RAVEN_CHECKOUT_DIR": str(checkout or self.tree)},
            capture_output=True,
            text=True,
        )

    def test_an_import_missing_from_the_commit_fails_until_it_is_added(self) -> None:
        (self.tree / "a.py").write_text("from b import Y\n\nprint(Y)\n", encoding="utf-8")
        missing = self._check_staged()
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn('Import "b" could not be resolved', missing.stdout)

        (self.tree / "b.py").write_text("Y = 1\n", encoding="utf-8")
        whole = self._check_staged()
        self.assertEqual(whole.returncode, 0, whole.stdout + whole.stderr)

    def test_an_editable_install_does_not_supply_the_missing_module(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        checkout = Path(tmp.name).resolve()
        venv.create(checkout / ".venv", symlinks=True)
        (site,) = (checkout / ".venv").glob("lib/python*/site-packages")
        (site / "installed.py").write_text("Z = 1\n", encoding="utf-8")
        (site / "__editable__.pkg.pth").write_text(f"{checkout}/src\n", encoding="utf-8")
        for root in (checkout, self.tree):
            package = root / "src" / "pkg"
            package.mkdir(parents=True)
            (package / "__init__.py").touch()
            (package / "a.py").write_text(
                "from installed import Z\n\nfrom pkg.b import Y\n\nprint(Y, Z)\n", encoding="utf-8"
            )
        (checkout / "src" / "pkg" / "b.py").write_text("Y = 1\n", encoding="utf-8")

        missing = self._check_staged(checkout)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn('Import "pkg.b" could not be resolved', missing.stdout)
        self.assertNotIn('"installed"', missing.stdout)

    def test_a_tree_with_no_python_files_passes(self) -> None:
        result = self._check_staged()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


@unittest.skipUnless(
    all(shutil.which(tool) for tool in ("just", "ruff", "pyright")),
    "needs just, ruff and pyright",
)
class PythonInstallCommitTest(unittest.TestCase):
    """The first commits after installing into a project with its own `pyproject.toml`."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.repo.mkdir()
        self.env = {
            **{key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        }
        self._run("git", "init", "-q")

    def _run(self, *argv: str) -> subprocess.CompletedProcess:
        return subprocess.run(argv, cwd=self.repo, env=self.env, capture_output=True, text=True)

    def _install(self, pyproject: str) -> None:
        (self.repo / "pyproject.toml").write_text(pyproject, encoding="utf-8")
        config = self.repo / ".raven" / "config.toml"
        config.parent.mkdir()
        config.write_text(
            'schema = 1\ntemplate = "python"\n\n'
            "[components.antigravity]\nhooks = true\nscripts = true\n\n"
            "[git_hooks]\nrequire_secret_scan = false\n",
            encoding="utf-8",
        )
        script = str(raven.REPO_ROOT / "scripts" / "raven.py")
        installed = self._run(sys.executable, script, "install", "python")
        self.assertEqual(installed.returncode, 0, installed.stdout + installed.stderr)

    def _commit(self, name: str, text: str) -> subprocess.CompletedProcess:
        (self.repo / name).write_text(text, encoding="utf-8")
        self._run("git", "add", "-A")
        return self._run("git", "commit", "-m", f"feat: add {name}")

    def test_only_the_projects_own_files_can_fail_the_hook(self) -> None:
        for label, pyproject in {
            "no ruff table": '[tool.pytest.ini_options]\npythonpath = ["."]\n',
            "ruff table without the exclude": '[tool.ruff.lint]\nselect = ["F", "PLW1510"]\n',
        }.items():
            with self.subTest(label):
                if (self.repo / ".raven").exists():
                    self.setUp()
                self._install(pyproject)

                clean = self._commit("app.py", "VALUE = 1\n")
                self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
                self.assertTrue((self.repo / ".agents" / "hooks").is_dir())
                kept = (self.repo / "pyproject.toml").read_text(encoding="utf-8")
                self.assertEqual(kept, pyproject)

                broken = self._commit("bad.py", "import os\n")
                self.assertNotEqual(broken.returncode, 0)
                self.assertIn("bad.py", broken.stdout + broken.stderr)


if __name__ == "__main__":
    unittest.main()
