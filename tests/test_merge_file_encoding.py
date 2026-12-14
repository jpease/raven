"""#397: non-UTF-8 merge-only files must not abort an install mid-apply."""

from __future__ import annotations

import contextlib
import io
import unittest

from helpers import RavenTestCase, raven

MERGE_FILES = (".gitignore", ".gitattributes", ".ignore")


class MergeFileEncodingTests(RavenTestCase):
    def _install(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = raven._run(
                self.destination, raven.load_config(self.destination), "python", False, False, []
            )
        return rc, out.getvalue(), err.getvalue()

    def test_latin1_bytes_are_preserved_and_manifest_written(self):
        for name in MERGE_FILES:
            with self.subTest(name=name):
                self.setUp()
                original = b"# caf\xe9\nbuild/\n"
                (self.destination / name).write_bytes(original)
                rc, out, err = self._install()
                self.assertEqual(rc, 0, out + err)
                data = (self.destination / name).read_bytes()
                self.assertTrue(data.startswith(original), data)
                self.assertTrue((self.destination / ".raven/manifest.json").is_file())

    def test_utf16_file_is_warned_about_and_left_untouched(self):
        for name in MERGE_FILES:
            with self.subTest(name=name):
                self.setUp()
                original = "# note\nbuild/\n".encode("utf-16")
                (self.destination / name).write_bytes(original)
                rc, out, err = self._install()
                self.assertEqual(rc, 0, out + err)
                self.assertEqual((self.destination / name).read_bytes(), original)
                self.assertIn(name, err)
                self.assertTrue((self.destination / ".raven/manifest.json").is_file())


if __name__ == "__main__":
    unittest.main()
