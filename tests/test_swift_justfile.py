import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SWIFT_JUSTFILE = ROOT / "swift" / "justfile"

# Records its argv, one word per line, and prints nothing else: enough to show
# which scheme string reached xcodebuild and that no shell parsed it first.
FAKE_XCODEBUILD = '#!/bin/sh\nfor a in "$@"; do printf \'%s\\n\' "$a"; done > "$ARGV_LOG"\n'


@unittest.skipUnless(shutil.which("just"), "just not installed")
class SwiftDestinationRecipeTests(unittest.TestCase):
    def run_destination(self, scheme: str) -> tuple[Path, subprocess.CompletedProcess, Path]:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        work = tmp / "work"
        work.mkdir()
        (work / "justfile").write_text(SWIFT_JUSTFILE.read_text())
        bindir = tmp / "bin"
        bindir.mkdir()
        fake = bindir / "xcodebuild"
        fake.write_text(FAKE_XCODEBUILD)
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        log = tmp / "argv.log"
        env = {
            **os.environ,
            "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
            "ARGV_LOG": str(log),
            "GIT_CONFIG_GLOBAL": os.devnull,
        }
        env.pop("DESTINATION", None)
        proc = subprocess.run(
            ["just", "_destination", scheme],
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
        )
        return work, proc, log

    def test_shell_metacharacters_in_scheme_are_not_executed(self):
        work, _proc, log = self.run_destination("x$(touch INJECTED)")
        self.assertFalse((work / "INJECTED").exists())
        self.assertIn("x$(touch INJECTED)", log.read_text().splitlines())

    def test_scheme_with_spaces_arrives_as_one_argument(self):
        _work, _proc, log = self.run_destination("My App")
        self.assertIn("My App", log.read_text().splitlines())


if __name__ == "__main__":
    unittest.main()
