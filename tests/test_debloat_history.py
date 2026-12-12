import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import REPO_ROOT, RavenTestCase

SCRIPT = REPO_ROOT / "common" / ".claude" / "scripts" / "raven-debloat-history.py"


class DebloatHistoryTests(RavenTestCase):
    def git(self, repo, *args, date="2024-01-01T12:00:00"):
        env = {
            **os.environ,
            "GIT_AUTHOR_DATE": date,
            "GIT_COMMITTER_DATE": date,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
        }
        subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True)

    def commit(self, repo, files, n):
        for name, body in files.items():
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body)
        self.git(repo, "add", "-A")
        self.git(
            repo,
            "-c",
            "user.name=T",
            "-c",
            "user.email=t@example.com",
            "commit",
            "-q",
            "-m",
            f"c{n}",
            date=f"2024-01-{n:02d}T12:00:00",
        )

    def run_script(self, cwd, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        )

    def make_repo(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = Path(tmp.name)
        self.git(repo, "init", "-q")
        n = 0
        for i in range(5):
            n += 1
            self.commit(repo, {"hot.py": "x = 1\n" * (100 + i)}, n)
        for i in range(4):
            n += 1
            self.commit(repo, {"a.py": f"a = {i}\n", "b.py": f"b = {i}\n"}, n)
        n += 1
        self.commit(repo, {"decoy1.py": "d\n" * 500, "decoy2.py": "d\n" * 500}, n)
        n += 1
        self.commit(repo, {f"bulk/f{i}.py": "z\n" for i in range(30)}, n)
        return repo

    def test_hotspot_and_coupled_pair_listed_decoys_not(self):
        repo = self.make_repo()
        result = self.run_script(repo, "--months", "480")
        self.assertEqual(result.returncode, 0, result.stderr)
        hot, coupled = result.stdout.split("Change coupling")
        self.assertIn("hot.py", hot)
        self.assertNotIn("decoy", hot)
        self.assertIn("a.py", coupled)
        self.assertIn("b.py", coupled)
        self.assertNotIn("decoy", coupled)
        self.assertNotIn("bulk/", coupled)

    def test_top_bounds_output(self):
        repo = self.make_repo()
        result = self.run_script(repo, "--months", "480", "--top", "1", "--min-changes", "1")
        hot = result.stdout.split("Change coupling")[0]
        rows = [line for line in hot.splitlines() if line.startswith("  ") and ".py" in line]
        self.assertEqual(len(rows), 1)

    def test_outside_git_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(Path(tmp).parent)}
            result = subprocess.run(
                [sys.executable, str(SCRIPT)],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.returncode, 2)
        self.assertIn("not inside a git repository", result.stderr)

    def test_repository_without_commits(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.git(Path(tmp), "init", "-q")
            result = self.run_script(tmp)
        self.assertEqual(result.returncode, 2)
        self.assertIn("no commits", result.stderr)


if __name__ == "__main__":
    unittest.main()
