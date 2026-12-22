"""A python project whose ruff settings live in `ruff.toml`, which ruff reads alone."""

from __future__ import annotations

import argparse
import contextlib
import io
import tomllib

from helpers import RavenTestCase, raven
from raven_lib.assess import wiring_findings
from raven_lib.doctor import build_doctor_findings
from raven_lib.findings import Severity
from raven_lib.gate_config import read_project_settings

OVERRIDDEN = "doctor.install.ruff_config_overridden"


class StandaloneRuffConfigTests(RavenTestCase):
    def _install(self):
        config = self.destination / ".raven" / "config.toml"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(raven.default_config_text("python", False, "none"), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            raven._run(
                self.destination, raven.load_config(self.destination), "python", False, False, []
            )

    def _write(self, name: str, text: str) -> None:
        (self.destination / name).write_text(text, encoding="utf-8")

    def _pyproject(self) -> str:
        return (self.destination / "pyproject.toml").read_text(encoding="utf-8")

    def _doctor(self):
        return {f.id: f for f in build_doctor_findings(self.destination)}

    def _assert_no_pyproject_drift(self):
        for finding in self._doctor().values():
            if finding.id.startswith("doctor.drift."):
                self.assertNotIn("pyproject.toml", finding.detail or "", finding.id)

    def test_install_leaves_out_the_tables_ruff_would_ignore(self):
        for name in ("ruff.toml", ".ruff.toml"):
            with self.subTest(name=name):
                self.setUp()
                self._write(name, "line-length = 100\n")
                self._install()
                text = self._pyproject()
                self.assertEqual(set(tomllib.loads(text)["tool"]), {"pyright"})
                self.assertNotIn("ruff", text)
                self._assert_no_pyproject_drift()
                self.assertNotIn(OVERRIDDEN, self._doctor())

    def test_install_without_one_keeps_the_tables(self):
        self._install()
        self.assertIn("ruff", tomllib.loads(self._pyproject())["tool"])
        self._assert_no_pyproject_drift()

    def test_removing_the_ruff_toml_later_is_not_drift(self):
        self._write("ruff.toml", "line-length = 100\n")
        self._install()
        (self.destination / "ruff.toml").unlink()
        self._assert_no_pyproject_drift()

    def test_accepting_an_edit_keeps_the_installed_variant(self):
        self._write("ruff.toml", "line-length = 100\n")
        self._install()
        self._write("pyproject.toml", self._pyproject() + "# local\n")
        args = argparse.Namespace(
            destination=str(self.destination),
            paths=["pyproject.toml"],
            dry_run=False,
            include_readme=False,
        )
        before = raven.load_manifest(self.destination)["files"]["pyproject.toml"]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(raven.cmd_accept(args), 0)
        after = raven.load_manifest(self.destination)["files"]["pyproject.toml"]
        self.assertEqual(after["sourceSha256"], before["sourceSha256"])
        self.assertNotEqual(after["installedSha256"], before["installedSha256"])

    def test_a_ruff_toml_added_later_is_reported_without_drift(self):
        self._install()
        self._write("ruff.toml", "line-length = 100\n")
        self._assert_no_pyproject_drift()
        finding = self._doctor()[OVERRIDDEN]
        self.assertEqual(finding.severity, Severity.WARN)
        self.assertIn("ruff.toml", finding.detail or "")

    def test_a_ruff_toml_that_extends_pyproject_uses_both(self):
        self._install()
        self._write("ruff.toml", 'extend = "pyproject.toml"\nline-length = 90\n')
        self.assertNotIn(OVERRIDDEN, self._doctor())
        settings = read_project_settings(self.destination)
        self.assertEqual(settings["ruff.line-length"], "90")
        self.assertIn("ruff.lint.select", settings)

    def test_assess_accepts_the_standalone_file_as_the_ruff_config(self):
        self._write("ruff.toml", "line-length = 100\n")
        self._install()
        config = [
            f for f in wiring_findings(self.destination) if f.id.startswith("assess.wiring.config.")
        ]
        self.assertEqual([f.severity for f in config], [Severity.OK])
        self.assertIn("ruff.toml", config[0].title)
