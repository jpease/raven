#!/usr/bin/env python3
"""Report rhetorical contrasts added to staged Markdown or plain-text prose."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from collections.abc import Iterator

_CONTRAST = re.compile(
    r"(?:,|—|&mdash;|&#8212;|&#x2014;)\s*not\s+"
    r"(?!(?:only|just|yet|all|every|always|necessarily|merely|simply)\b|`|<code\b)\S",
    re.IGNORECASE,
)
_INLINE_CODE = re.compile(r"(`+)(?!`).*?(?<!`)\1(?!`)|<code\b[^>]*>.*?</code\s*>", re.I)
_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})(.*)$")
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)")


def staged_contrasts(diff: str) -> Iterator[tuple[str, int]]:
    """Yield the location of a contrast whose match touches an added line."""
    path = ""
    line_no = 0
    fence = ""
    previous = ""
    previous_added = False
    in_hunk = False
    managed_block = False
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            in_hunk = False
        elif not in_hunk and line.startswith("+++ "):
            path = line[4:].rstrip("\t")
            if path.startswith('"'):
                path = path[1:-1]
            path = path.removeprefix("b/")
        elif (hunk := _HUNK.match(line)) is not None:
            in_hunk = True
            line_no = int(hunk[1]) - 1
            fence = previous = ""
            previous_added = managed_block = False
        elif in_hunk and line.startswith(("+", " ")):
            line_no += 1
            added = line.startswith("+")
            text = line[1:]
            marker = _FENCE.match(text)
            if marker and not fence:
                fence = marker[1]
            elif marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            if not fence and text.startswith("<!-- RAVEN:BEGIN "):
                managed_block = True
            if text == "<!-- RAVEN:END -->":
                managed_block = False
            if (
                managed_block
                or marker
                or fence
                or text.startswith(("    ", "\t"))
                or not text.strip()
            ):
                previous = ""
                previous_added = False
                continue
            # Keep a code sentinel so an identifier correction stays exempt.
            prose = _INLINE_CODE.sub("`", text)
            if added and _CONTRAST.search(prose):
                yield path, line_no
            elif previous and (added or previous_added):
                joined = previous + "\n" + prose
                if any(m.start() < len(previous) < m.end() for m in _CONTRAST.finditer(joined)):
                    yield path, line_no if added else line_no - 1
            previous, previous_added = prose, added


def _staged_blob(path: str) -> bytes | None:
    result = subprocess.run(["git", "show", f":./{path}"], capture_output=True, check=False)
    return result.stdout if result.returncode == 0 else None


def _managed_hashes() -> dict[str, str]:
    blob = _staged_blob(".raven/manifest.json")
    if blob is None:
        return {}
    try:
        manifest: object = json.loads(blob)
    except (ValueError, UnicodeError):
        return {}
    if not isinstance(manifest, dict) or not isinstance(files := manifest.get("files"), dict):
        return {}
    return {
        path: digest
        for path, entry in files.items()
        if isinstance(path, str)
        and isinstance(entry, dict)
        and isinstance(digest := entry.get("installedSha256"), str)
    }


def main() -> int:
    """Check the staged index and report each affected line."""
    diff = subprocess.run(
        [
            "git",
            "diff",
            "--cached",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "--unified=2147483647",
            "--diff-filter=ACMR",
            "--",
            ":(icase,glob)**/*.md",
            ":(icase,glob)**/*.mdx",
            ":(icase,glob)**/*.markdown",
            ":(icase,glob)**/*.txt",
        ],
        stdout=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if diff.returncode:
        return diff.returncode
    status = 0
    managed = _managed_hashes()
    pristine: dict[str, bool] = {}
    for path, line_no in staged_contrasts(diff.stdout):
        if path in managed:
            if path not in pristine:
                blob = _staged_blob(path)
                pristine[path] = (
                    blob is not None and hashlib.sha256(blob).hexdigest() == managed[path]
                )
            if pristine[path]:
                continue
        print(f"{path}:{line_no}: x-not-y: state the claim directly", file=sys.stderr)
        status = 1
    return status


if __name__ == "__main__":
    sys.exit(main())
