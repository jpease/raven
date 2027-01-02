"""The Betterleaks rules Raven ships, and the translation of a project's gitleaks config."""

from __future__ import annotations

import random
import shutil
import string
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import REPO_ROOT, load_script_module

GENERATOR = REPO_ROOT / "scripts" / "build-secret-rules.py"


def _version() -> tuple[int, ...]:
    if shutil.which("betterleaks") is None:
        return (0,)
    out = subprocess.run(["betterleaks", "--version"], capture_output=True, text=True).stdout
    return tuple(int(part) for part in out.split()[-1].lstrip("v").split("-")[0].split("."))


def _token(length: int) -> str:
    return "".join(random.choice(string.ascii_letters + string.digits) for _ in range(length))


@unittest.skipIf(sys.version_info < (3, 11), "the generator reads TOML with tomllib")
class ShippedRulesTests(unittest.TestCase):
    def test_the_shipped_file_is_what_the_generator_writes(self):
        module = load_script_module("build_secret_rules", GENERATOR)
        source = module.tomllib.loads(module.SOURCE.read_text(encoding="utf-8"))

        self.assertEqual(module.SHIPPED.read_text(encoding="utf-8"), module.shipped_rules(source))
        self.assertGreater(len(source["rules"]), 200)


@unittest.skipUnless((2, 0, 3) <= _version() < (3,), "needs Betterleaks 2.0.3 or a later 2.x")
class BetterleaksScanTests(unittest.TestCase):
    """Real scans, with the rules installed where a project has them."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name)
        self.module = load_script_module("build_secret_rules_scan", GENERATOR)
        lib = self.project / ".raven" / "git-hooks" / "lib"
        lib.mkdir(parents=True)
        shutil.copyfile(self.module.SHIPPED, lib / "betterleaks-gitleaks.toml")

    def _found(self, path: str, line: str, config: str) -> bool:
        diff = (
            f"diff --git a/{path} b/{path}\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+{line}\n"
        )
        result = subprocess.run(
            [
                "betterleaks",
                "stdin",
                "--git-diff",
                "--config",
                config,
                "--validate=false",
                "--analyze=false",
                "--redact",
                "--no-banner",
            ],
            cwd=self.project,
            input=diff,
            capture_output=True,
            text=True,
        )
        self.assertIn(result.returncode, (0, 1), result.stderr)
        return result.returncode == 1

    def test_the_shipped_rules_catch_a_generic_secret_and_a_provider_token(self):
        config = ".raven/git-hooks/lib/betterleaks-gitleaks.toml"
        random.seed(1)
        self.assertTrue(self._found("a.py", f'api_secret = "{_token(32)}"', config))
        self.assertTrue(self._found("a.py", f'token = "ghp_{_token(36)}"', config))
        self.assertFalse(self._found("a.py", "greeting = 'hello'", config))

    def test_the_installed_rules_file_does_not_flag_itself(self):
        config = ".raven/git-hooks/lib/betterleaks-gitleaks.toml"
        lines = self.module.SHIPPED.read_text(encoding="utf-8").splitlines()
        added = "".join(f"+{line}\n" for line in lines)
        diff = f"diff --git a/{config} b/{config}\n--- /dev/null\n+++ b/{config}\n@@ -0,0 +1,{len(lines)} @@\n{added}"
        result = subprocess.run(
            [
                "betterleaks",
                "stdin",
                "--git-diff",
                "--config",
                config,
                "--validate=false",
                "--analyze=false",
                "--redact",
                "--no-banner",
            ],
            cwd=self.project,
            input=diff,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout[-600:])

    def test_a_translated_project_config_keeps_its_allowlists(self):
        (self.project / ".gitleaks.toml").write_text(
            "[extend]\nuseDefault = true\n"
            "[[rules]]\nid = \"generic-api-key\"\n[rules.allowlist]\npaths = ['''^hashes/''']\n"
            "[[allowlists]]\nregexTarget = \"secret\"\nregexes = ['''^canary''']\n"
            "[[allowlists]]\npaths = ['''^fixtures/''']\n",
            encoding="utf-8",
        )
        self.assertEqual(self.module.main(["--project", str(self.project)]), 0)
        random.seed(2)
        secret = f'api_secret = "{_token(32)}"'

        self.assertTrue(self._found("src/a.py", secret, ".betterleaks.toml"))
        self.assertFalse(self._found("hashes/a.json", secret, ".betterleaks.toml"))
        self.assertFalse(self._found("fixtures/a.py", secret, ".betterleaks.toml"))
        self.assertFalse(
            self._found("src/a.py", f'api_secret = "canary{_token(32)}"', ".betterleaks.toml")
        )
