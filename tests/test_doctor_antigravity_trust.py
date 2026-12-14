"""`raven doctor` reports whether interactive agy will run the installed hooks.

agy records folder trust as exact absolute paths in ``trustedWorkspaces``; an
untrusted repository runs none of Raven's workspace hooks interactively.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from helpers import RavenTestCase
from raven_lib.doctor import antigravity_trust_findings, build_doctor_findings
from raven_lib.findings import Severity


class DoctorAntigravityTrustTests(RavenTestCase):
    def setUp(self):
        super().setUp()
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)
        self.settings = self.home / "settings.json"
        patcher = mock.patch(
            "raven_lib.doctor.antigravity_settings_path", return_value=self.settings
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.repo = self.destination / "repo"
        self.repo.mkdir()
        self.link = self.home / "link"
        self.link.symlink_to(self.repo, target_is_directory=True)

    def _install(self, hooks=True):
        (self.repo / ".raven").mkdir()
        (self.repo / ".raven" / "config.toml").write_text(
            'schema = 1\ntemplate = "python"\n[components.antigravity]\n'
            f"hooks = {'true' if hooks else 'false'}\nscripts = true\n",
            encoding="utf-8",
        )

    def _trust(self, *paths):
        self.settings.write_text(
            json.dumps({"trustedWorkspaces": [str(p) for p in paths]}), encoding="utf-8"
        )

    def _ids(self, root):
        return {f.id: f for f in antigravity_trust_findings(root)}

    def test_trusted_given_path_is_ok(self):
        self._install()
        self._trust(self.link)
        findings = self._ids(self.link)
        self.assertEqual(findings["doctor.antigravity.trusted"].severity, Severity.OK)
        self.assertNotIn("doctor.antigravity.untrusted", findings)

    def test_trusted_resolved_path_covers_a_symlinked_checkout(self):
        self._install()
        self._trust(self.repo.resolve())
        self.assertIn("doctor.antigravity.trusted", self._ids(self.link))

    def test_untrusted_repository_warns_with_the_restart_fix(self):
        self._install()
        self._trust(Path("/somewhere/else"))
        finding = self._ids(self.repo)["doctor.antigravity.untrusted"]
        self.assertEqual(finding.severity, Severity.WARN)
        self.assertIn("agy -p", finding.detail)
        self.assertIn("restart", finding.fix or "")

    def test_trusted_parent_does_not_cover_the_repository(self):
        self._install()
        self._trust(self.repo.parent, self.repo.resolve().parent)
        self.assertIn("doctor.antigravity.untrusted", self._ids(self.repo))

    def test_missing_or_malformed_settings_warn(self):
        self._install()
        self.assertIn("doctor.antigravity.untrusted", self._ids(self.repo))
        self.settings.write_text("{not json", encoding="utf-8")
        self.assertIn("doctor.antigravity.untrusted", self._ids(self.repo))

    def test_hooks_component_off_reports_nothing(self):
        self._install(hooks=False)
        self.assertEqual(antigravity_trust_findings(self.repo), [])

    def test_full_doctor_report_carries_the_check(self):
        self._install()
        ids = {f.id for f in build_doctor_findings(self.repo)}
        self.assertIn("doctor.antigravity.untrusted", ids)
