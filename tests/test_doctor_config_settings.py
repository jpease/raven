"""`raven doctor` names each `.raven/config.toml` setting that takes no effect."""

import re
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from helpers import RavenTestCase
from raven_lib.constants import CONFIG_KEYS, CONFIG_PATH, REPO_ROOT
from raven_lib.doctor import build_doctor_findings
from raven_lib.findings import Severity
from raven_lib.runner import RunResult
from test_doctor import _install

UNKNOWN = "doctor.config.unknown"
UNENFORCED = "doctor.config.protected_paths"
AGY_WARN = "doctor.config.warn_decision"
UNWIRED = "doctor.config.git_hooks_unwired"
HOOK_OFF = "doctor.config.hook_off"


def _runner(cmd, cwd):
    return RunResult(ok=False, code=127, stdout="", stderr="", found=False, timed_out=False)


class DoctorConfigSettingsTests(RavenTestCase):
    def setUp(self):
        super().setUp()
        subprocess.run(["git", "init", str(self.destination)], capture_output=True, check=True)
        _install(self)
        self.config = self.destination / CONFIG_PATH

    def _findings(self):
        return {f.id: f for f in build_doctor_findings(self.destination, _runner)}

    def _sub(self, section, old, new):
        """Replace the line ``old`` with ``new`` inside ``[section]``."""
        text = self.config.read_text(encoding="utf-8")
        head, header, tail = text.partition(f"\n[{section}]\n")
        self.assertTrue(header and old in tail, f"[{section}] {old}")
        self.config.write_text(head + header + tail.replace(old, new, 1), encoding="utf-8")

    def _append(self, toml):
        with self.config.open("a", encoding="utf-8") as handle:
            handle.write(toml)

    def test_default_install_reports_no_setting(self):
        findings = self._findings()
        for finding_id in (UNKNOWN, UNENFORCED, AGY_WARN, UNWIRED, HOOK_OFF):
            self.assertNotIn(finding_id, findings)

    def test_unknown_keys_and_sections_are_named(self):
        self._sub("edit_guard", '# protected_paths_decision = "ask"', 'protected_path = ["a/*"]')
        self._sub("components.claude", "settings = true", "setings = true")
        self._append(
            '\n[edit_gaurd]\nx = 1\n\n[sources.lib]\nkind = "claude-plugin"\nreqired = 1\n'
        )
        finding = self._findings()[UNKNOWN]
        self.assertEqual(finding.severity, Severity.WARN)
        for name in (
            "[edit_guard] protected_path",
            "[components.claude] setings",
            "[edit_gaurd]",
            "[sources.lib] reqired",
        ):
            self.assertIn(name, finding.detail)

    def test_every_accepted_form_is_known(self):
        self._sub("edit_guard", "# protected_paths =", "protected_paths =")
        self._sub("bash_output", "# max_lines", "max_lines")
        self._sub("skeleton", "# read_gate = true", "read_gate = true")
        self._sub("skeleton", "# read_gate_threshold_lines", "read_gate_threshold_lines")
        self._append(
            "\n[hooks]\nblock_secret_reads = false\n"
            "\n[components.gemini]\nroot_instructions = false\nrules = false\n"
            "settings = false\nhooks = false\n"
            '\n[sources."a.b"]\nkind = "claude-plugin"\nrequired = false\n'
        )
        self.assertNotIn(UNKNOWN, self._findings())

    def _protect(self):
        self._sub("edit_guard", "# protected_paths =", "protected_paths =")

    def test_protected_paths_enforced_by_a_default_install(self):
        self._protect()
        self.assertNotIn(UNENFORCED, self._findings())

    def test_protected_paths_with_hooks_disabled(self):
        self._protect()
        self._sub("components", "hooks = true", "hooks = false")
        finding = self._findings()[UNENFORCED]
        self.assertEqual(finding.severity, Severity.WARN)
        self.assertIn("[edit_guard] protected_paths", finding.detail)

    def test_protected_paths_with_the_guard_not_installed(self):
        self._protect()
        (self.destination / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
        (self.destination / ".codex" / "hooks" / "raven-pre-edit-guard.py").unlink()
        self.assertIn(UNENFORCED, self._findings())

    def test_one_wired_adapter_is_enough(self):
        self._protect()
        (self.destination / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
        self.assertNotIn(UNENFORCED, self._findings())

    def _turn_hook_settings_on(self):
        self._sub("bash_output", "# max_lines", "max_lines")
        self._sub("skeleton", "# read_gate = true", "read_gate = true")

    def test_hook_settings_enforced_by_a_default_install(self):
        self._turn_hook_settings_on()
        self.assertNotIn(HOOK_OFF, self._findings())

    def test_hook_settings_with_hooks_disabled(self):
        self._turn_hook_settings_on()
        self._sub("components", "hooks = true", "hooks = false")
        finding = self._findings()[HOOK_OFF]
        self.assertEqual(finding.severity, Severity.WARN)
        for name in (
            "[lifecycle] checkpoint_enforcement",
            "[skeleton] read_gate",
            "[bash_output] max_lines",
        ):
            self.assertIn(name, finding.detail)

    def test_hook_settings_name_only_the_unwired_hook(self):
        self._turn_hook_settings_on()
        for adapter in (".claude", ".codex"):
            (self.destination / adapter / "hooks" / "raven-session-checkpoint.py").unlink()
        finding = self._findings()[HOOK_OFF]
        self.assertIn("[lifecycle] checkpoint_enforcement", finding.detail)
        self.assertNotIn("[skeleton]", finding.detail)
        self.assertNotIn("[bash_output]", finding.detail)

    def test_hook_settings_turned_off_need_no_hook(self):
        self._sub("lifecycle", "checkpoint_enforcement = true", "checkpoint_enforcement = false")
        self._sub("bash_output", "# max_lines = 150", "max_lines = 0")
        self._sub("components", "hooks = true", "hooks = false")
        self.assertNotIn(HOOK_OFF, self._findings())

    def test_warn_for_irreversible_commands_with_antigravity_hooks(self):
        self._sub(
            "hooks",
            '# irreversible_commands_decision = "ask"',
            'irreversible_commands_decision = "warn"',
        )
        self.assertNotIn(AGY_WARN, self._findings())
        self._sub("components.antigravity", "hooks = false", "hooks = true")
        self.assertIn("irreversible_commands_decision", self._findings()[AGY_WARN].detail)

    def test_warn_decision_with_antigravity_hooks(self):
        self._sub(
            "edit_guard", '# protected_paths_decision = "ask"', 'protected_paths_decision = "warn"'
        )
        self.assertNotIn(AGY_WARN, self._findings())
        self._sub("components.antigravity", "hooks = false", "hooks = true")
        finding = self._findings()[AGY_WARN]
        self.assertEqual(finding.severity, Severity.WARN)
        self.assertIn("[edit_guard] protected_paths_decision", finding.detail)

    def test_git_hook_settings_without_the_vendored_hooks(self):
        for hook in ("commit-msg", "pre-commit", "pre-push"):
            (self.destination / ".raven" / "git-hooks" / hook).unlink()
        self._sub("git_hooks", "block_prose_contrast = true", "block_prose_contrast = false")
        finding = self._findings()[UNWIRED]
        self.assertEqual(finding.severity, Severity.WARN)
        self.assertIn("[git_hooks] strip_ai_attribution", finding.detail)
        self.assertNotIn("block_prose_contrast", finding.detail)

    def test_unlinked_hook_finding_names_its_settings_once(self):
        (self.destination / ".git" / "hooks" / "commit-msg").unlink()
        findings = self._findings()
        self.assertIn(
            "[git_hooks] strip_ai_attribution", findings["doctor.hooks.commit-msg"].detail
        )
        self.assertNotIn(UNWIRED, findings)

    def test_hook_manager_finding_names_the_settings(self):
        subprocess.run(
            ["git", "-C", str(self.destination), "config", "core.hooksPath", ".husky/_"],
            capture_output=True,
            check=True,
        )
        findings = self._findings()
        self.assertIn(
            "[git_hooks] block_gate_relaxation", findings["doctor.hooks.vendored_inert"].detail
        )
        self.assertNotIn(UNWIRED, findings)


def _template_keys():
    """``(section, key)`` for every setting the starter config shows, commented ones too."""
    text = (REPO_ROOT / "scripts" / "raven_lib" / "data" / "config.toml.tmpl").read_text(
        encoding="utf-8"
    )
    section = ""
    for line in text.splitlines():
        if header := re.match(r"(?:# )?\[([\w.]+)\]$", line):
            section = header[1]
        elif setting := re.match(r"(?:# )?(\w+) = ", line):
            yield section, setting[1]


def _reader_keys():
    """``(section, key)`` for every setting a shipped script reads, by its access idiom."""
    found = set()
    sources = [
        path
        for root in (".claude", ".raven")
        for path in (REPO_ROOT / "common" / root).rglob("*.py")
    ]
    for path in sources:
        text = path.read_text(encoding="utf-8")
        # table.get("section", {}).get("key")
        found.update(re.findall(r'\.get\("(\w*)", \{\}\)\.get\(\s*"(\w+)"', text))
        # read_bool(config, "section", "key", ...)
        found.update(re.findall(r'\(config, "(\w+)", "(\w+)"', text))
        # table = ....get("section", {}), then table.get("key")
        for name, section in re.findall(r'(\w+) = [^\n]*\.get\("(\w+)", \{\}\)\n', text):
            found.update((section, key) for key in re.findall(rf'\b{name}\.get\("(\w+)"', text))
        # line scanners: `section != "name"`, then `key == "name"` comparisons
        if scan := re.search(r'section != "(\w+)"(.*?)(?=\n(?:def|class) |\Z)', text, re.DOTALL):
            found.update((scan[1], key) for key in re.findall(r'key [!=]= "(\w+)"', scan[2]))
    # raven-tool-check's JSON preferences file, which the first idiom also matches.
    found.discard(("preferences", "doNotRemind"))
    return found


class ConfigKeyRegistryTests(unittest.TestCase):
    def _known(self, section, key):
        if section.startswith("sources."):
            section = "sources"
        return key in CONFIG_KEYS.get(section, ())

    def test_every_starter_config_setting_is_known(self):
        self.assertEqual([pair for pair in _template_keys() if not self._known(*pair)], [])

    def test_every_shipped_reader_key_is_known(self):
        read = _reader_keys()
        self.assertEqual([pair for pair in sorted(read) if not self._known(*pair)], [])
        # The scan has to see each reader, or the assertion above checks nothing.
        script_sections = (
            "bash_output",
            "edit_guard",
            "git_hooks",
            "hooks",
            "lifecycle",
            "skeleton",
        )
        unseen = {(s, k) for s in script_sections for k in CONFIG_KEYS[s]} - read
        self.assertEqual(unseen, set())


if __name__ == "__main__":
    unittest.main()
