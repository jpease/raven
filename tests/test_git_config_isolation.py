"""The suite runs git without the developer's config, and can still plant one on purpose (#563)."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import fixture_git_env, lagging_host_file_monitor


def _file_monitor(env: dict[str, str] | None = None) -> str:
    """The `core.fsmonitor` git sees outside any repository."""
    with tempfile.TemporaryDirectory() as directory:
        return subprocess.run(
            ["git", "config", "--get", "core.fsmonitor"],
            cwd=directory,
            capture_output=True,
            text=True,
            check=False,
            env=env,
        ).stdout.strip()


class GitConfigIsolationTests(unittest.TestCase):
    def test_a_test_that_isolates_nothing_does_not_see_the_developers_config(self):
        with tempfile.TemporaryDirectory() as home:
            (Path(home) / ".gitconfig").write_text("[core]\n\tfsmonitor = true\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"HOME": home}):
                self.assertEqual(_file_monitor(), "")

    def test_a_planted_host_config_reaches_git_unless_the_fixture_shuts_it_out(self):
        with lagging_host_file_monitor():
            self.assertNotEqual(_file_monitor(), "")
            self.assertEqual(_file_monitor(fixture_git_env()), "")
