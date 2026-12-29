"""Session-wide test isolation shared by every test module.

Two things on the developer's machine are shut out of every test.

`raven_lib.fleet.raven_home` honors ``RAVEN_HOME`` to redirect Raven's
user-level state -- currently just the fleet registry, ``repos.json`` -- away
from the real ``~/.raven``. Only `tests/test_fleet.py` pinned it locally; any
other module that drives a real `cmd_install` or `cmd_upgrade` against a
throwaway destination registered that throwaway path into the developer's
actual registry on every test run (#240). Pin it here, once, for the whole
suite, so a module added later inherits the isolation instead of having to
remember it. A module (like `test_fleet.py`) that needs its own dedicated
temp directory per test still layers its own `RAVEN_HOME` override on top of
this one; nothing here should be removed to do that.

The developer's git config, and any `GIT_DIR` a git hook exports, are shut out
the same way, with the environment `fixture_git_env` defines. A global
`core.fsmonitor` that falls behind makes `git add` skip a rewritten file, so
tests that restage one failed at random, and each file was fixed only after it
had flaked (#492, #499, #563). A test about the host's config plants one with
`helpers.host_git_environ`, which overrides this pin.
"""

from __future__ import annotations

import os
import tempfile
from unittest import mock

import pytest
from helpers import fixture_git_env


@pytest.fixture(autouse=True, scope="session")
def _shut_out_the_developers_machine_for_the_whole_suite():
    with tempfile.TemporaryDirectory() as home:
        env = {**fixture_git_env(), "RAVEN_HOME": home}
        with mock.patch.dict(os.environ, env, clear=True):
            yield
