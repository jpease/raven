"""CI must smoke-install every language template (#407)."""

from __future__ import annotations

import re
import unittest

from helpers import REPO_ROOT, raven

# `generic` ships no language stack, so it is not a template language.
NOT_A_LANGUAGE = {"generic"}


def _smoke_matrix() -> set[str]:
    text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    job = text.split("  template-smoke:", 1)[1]
    match = re.search(r"template:\s*\[([^\]]*)\]", job)
    assert match, "template-smoke matrix not found"
    return {name.strip() for name in match.group(1).split(",")}


class TemplateSmokeMatrixTests(unittest.TestCase):
    def test_every_language_template_is_smoked(self):
        languages = set(raven.list_language_templates()) - NOT_A_LANGUAGE
        self.assertEqual(languages - _smoke_matrix(), set())


if __name__ == "__main__":
    unittest.main()
