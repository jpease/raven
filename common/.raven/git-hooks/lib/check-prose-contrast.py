#!/usr/bin/env python3
"""Block a staged Markdown line that adds the rhetorical contrast "X, not Y".

A contrast is a comma or em dash (also `&mdash;`, `&#8212;`, `&#x2014;`),
then `not`, then a word, within one paragraph. It passes when the negated half
is code, an identifier correction such as "use `cwd`, not `PWD`", or opens with
only, just, yet, all, every, always, necessarily, merely or simply.

Only `.md`, `.mdx` and `.markdown` files are read. Plain `.txt` is left out
because it mixes prose with config such as `CMakeLists.txt`. Fenced and
indented code blocks, inline code and HTML comments are masked first, so a
span or comment wrapped across lines stays masked.

A finding needs a line the commit adds: one new against `HEAD` and, during a
merge, also against `MERGE_HEAD`, so prose merged in from another branch is not
charged to this commit. Renames and copies are paired with their source, and
the diff runs as text, so a `-diff` attribute does not hide a file. A line
carrying a `raven-hygiene: allow` comment passes.
`[git_hooks] block_prose_contrast = false` in `.raven/config.toml` turns the
check off.

The repository root is `RAVEN_REPO_ROOT` when the hook sets it, so a linked
worktree running the main checkout's hook still reads its own index and config.
"""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from collections.abc import Iterable
from importlib.machinery import SourceFileLoader
from pathlib import Path

ALLOW_MARKER = "raven-hygiene: allow"
SUFFIXES = (".md", ".mdx", ".markdown")
EXEMPT_WORDS = ("only", "just", "yet", "all", "every", "always", "necessarily", "merely", "simply")

_GAP = r"[^\S\n]*(?:\n[^\S\n]*)?"
_CONTRAST = re.compile(
    rf"(?:,|—|&mdash;|&#8212;|&#x2014;){_GAP}not(?=\s){_GAP}"
    rf"(?!(?:{'|'.join(EXEMPT_WORDS)})\b|`|<code\b)\S",
    re.IGNORECASE,
)
_NO_BLANK = r"(?:(?!\n[^\S\n]*\n)[\s\S])"
_INLINE_CODE = re.compile(rf"(`+)(?!`){_NO_BLANK}*?(?<!`)\1(?!`)")
_HTML_CODE = re.compile(
    rf"<(code|kbd|samp)\b[^>]*>{_NO_BLANK}*?</\1\s*>|<pre\b[^>]*>[\s\S]*?</pre\s*>",
    re.IGNORECASE,
)
_HTML_COMMENT = re.compile(r"<!--[\s\S]*?-->")
_FENCE = re.compile(r"^([ \t]*)(`{3,}|~{3,})(.*)$")
_HEADING = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
_LIST_ITEM = re.compile(r"^ {0,3}(?:[-*+]|\d{1,9}[.)])(?:[ \t]|$)")
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13}
#: Paths per `git diff` call, so a large docs move stays under the
#: command-line limit Windows sets.
_PATHS_PER_DIFF = 200


def _blank_out(match: re.Match[str]) -> str:
    """Replace a span with spaces, keeping its newlines so line numbers hold."""
    return re.sub(r"[^\n]", " ", match.group(0))


def _code_sentinel(match: re.Match[str]) -> str:
    """Replace inline code with one backtick, which the contrast pattern exempts."""
    return "`" + re.sub(r"[^\n]", " ", match.group(0)[1:])


def _fence_marker(line: str, in_list: bool) -> tuple[str, str] | None:
    """The fence run and info string of a fence line, else None.

    A fence is indented at most three columns, except inside a list item,
    where it follows the item's own indentation.
    """
    marker = _FENCE.match(line)
    if marker is None or (len(marker[1].expandtabs(4)) > 3 and not in_list):
        return None
    return marker[2], marker[3]


def _mask_blocks(lines: list[str]) -> list[str]:
    """Blank fenced and indented code blocks; other lines are returned as given."""
    masked: list[str] = []
    fence = ""
    fence_in_list = False
    previous_blank = True
    previous_heading = False
    in_list = False
    in_indented_code = False
    for line in lines:
        blank = not line.strip()
        if fence:
            marker = _fence_marker(line, fence_in_list)
            if marker and marker[0][0] == fence[0] and len(marker[0]) >= len(fence):
                fence = "" if not marker[1].strip() else fence
            masked.append("")
            continue
        marker = _fence_marker(line, in_list)
        if marker and not (marker[0][0] == "`" and "`" in marker[1]):
            fence, fence_in_list = marker[0], in_list
            masked.append("")
            previous_blank = previous_heading = in_indented_code = False
            continue
        indented = line.startswith(("    ", "\t"))
        if in_indented_code and (indented or blank):
            masked.append("")
            continue
        if indented and (previous_blank or previous_heading) and not in_list:
            in_indented_code = True
            masked.append("")
            continue
        in_indented_code = False
        if _LIST_ITEM.match(line):
            in_list = True
        elif not blank and previous_blank and not line.startswith(" "):
            in_list = False
        masked.append(line)
        previous_blank = blank
        previous_heading = bool(_HEADING.match(line))
    return masked


def contrasts(text: str) -> list[tuple[int, int]]:
    """First and last 1-based line of each rhetorical contrast in Markdown ``text``."""
    lines = [line.removesuffix("\r") for line in text.split("\n")]
    prose = "\n".join(_mask_blocks(lines))
    prose = _HTML_COMMENT.sub(_blank_out, prose)
    prose = _HTML_CODE.sub(_code_sentinel, prose)
    prose = _INLINE_CODE.sub(_code_sentinel, prose)
    found = []
    for match in _CONTRAST.finditer(prose):
        first = prose.count("\n", 0, match.start()) + 1
        last = first + match.group(0).count("\n")
        allowed = any(
            ALLOW_MARKER in _INLINE_CODE.sub("", lines[n - 1]) for n in range(first, last + 1)
        )
        if not allowed:
            found.append((first, last))
    return found


def unquote_path(name: str) -> str:
    """A diff header path with git's C-style quoting undone."""
    if len(name) < 2 or name[0] != '"' or name[-1] != '"':
        return name
    raw = name[1:-1].encode("utf-8", errors="surrogateescape")
    out = bytearray()
    index = 0
    while index < len(raw):
        if raw[index] == 0x5C and index + 1 < len(raw):
            escaped = chr(raw[index + 1])
            if escaped in "01234567":
                out.append(int(raw[index + 1 : index + 4], 8) & 0xFF)
                index += 4
                continue
            out.append(_C_ESCAPES.get(escaped, raw[index + 1]))
            index += 2
            continue
        out.append(raw[index])
        index += 1
    return out.decode("utf-8", errors="surrogateescape")


def added_by_path(diff: str) -> dict[str, set[int]]:
    """1-based new-side line numbers each file in a ``--unified=0`` diff adds."""
    added: dict[str, set[int]] = {}
    path = ""
    in_hunk = False
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            path, in_hunk = "", False
        elif not in_hunk and line.startswith("+++ "):
            path = unquote_path(line[4:].rstrip("\t")).removeprefix("b/")
        elif (hunk := _HUNK.match(line)) is not None:
            in_hunk = True
            start, count = int(hunk[1]), int(hunk[2] or "1")
            added.setdefault(path, set()).update(range(start, start + count))
    return added


def findings(text: str, added: Iterable[int]) -> list[int]:
    """First line of each contrast in ``text`` that touches a line in ``added``."""
    new = set(added)
    return [first for first, last in contrasts(text) if new.intersection(range(first, last + 1))]


def _raven_config_module():
    path = Path(__file__).resolve().parent / "raven_config.py"
    loader = SourceFileLoader("raven_config_for_prose_contrast", str(path))
    spec = importlib.util.spec_from_file_location(loader.name, path, loader=loader)
    if spec is None:
        raise ImportError(f"could not load raven_config from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


def _enabled(raven_config, root: Path) -> bool:
    """Whether ``[git_hooks] block_prose_contrast`` leaves the check on; unclear means on."""
    try:
        parsed = raven_config.read_config(root / ".raven" / "config.toml")
    except raven_config.RavenConfigError:
        return True
    raw = (parsed or {}).get("git_hooks", {}).get("block_prose_contrast")
    value = None if raw is None else raven_config.parse_bool(raw)
    return True if value is None else value


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False)


def _staged_markdown(root: Path) -> list[tuple[str, str]]:
    """``(path, source)`` per staged Markdown file; ``source`` names a rename or copy origin."""
    result = _git(root, "diff", "--cached", "--name-status", "-z", "-M", "-C", "--diff-filter=ACMR")
    fields = result.stdout.decode("utf-8", errors="surrogateescape").split("\0")
    entries = []
    index = 0
    while index < len(fields) and fields[index]:
        if fields[index][0] in "RC":
            source, path = fields[index + 1], fields[index + 2]
            index += 3
        else:
            source, path = "", fields[index + 1]
            index += 2
        if path.lower().endswith(SUFFIXES):
            entries.append((path, source))
    return entries


def _added_against(root: Path, entries: list[tuple[str, str]], base: str) -> dict[str, set[int]]:
    added: dict[str, set[int]] = {}
    for start in range(0, len(entries), _PATHS_PER_DIFF):
        chunk = entries[start : start + _PATHS_PER_DIFF]
        pathspecs = [f":(literal){p}" for pair in chunk for p in pair if p]
        diff = _git(
            root,
            "diff",
            "--cached",
            "-M",
            "-C",
            "--text",
            "--unified=0",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            *([base] if base else []),
            "--",
            *pathspecs,
        )
        added.update(added_by_path(diff.stdout.decode("utf-8", errors="replace")))
    return added


def _added_by_commit(
    root: Path, entries: list[tuple[str, str]], bases: list[str]
) -> dict[str, set[int]]:
    """Lines new against every base: ``HEAD``, and ``MERGE_HEAD`` during a merge."""
    per_base = [_added_against(root, entries, base) for base in bases]
    return {
        path: set.intersection(*(added.get(path, set()) for added in per_base))
        for path, _ in entries
    }


def main() -> int:
    """Report each staged contrast and return 1 when there is one."""
    raven_config = _raven_config_module()
    root = raven_config.hook_repo_root(Path(__file__).resolve().parents[3], os.environ)
    if not _enabled(raven_config, root):
        return 0
    merge = _git(root, "rev-parse", "-q", "--verify", "MERGE_HEAD")
    bases = [""] + ([merge.stdout.decode().strip()] if merge.returncode == 0 else [])
    status = 0
    entries = _staged_markdown(root)
    added = _added_by_commit(root, entries, bases)
    for path, _ in entries:
        blob = _git(root, "show", f":{path}").stdout
        if b"\0" in blob:
            continue
        for line in findings(blob.decode("utf-8", errors="replace"), added[path]):
            print(f"{path}:{line}: x-not-y: state the claim directly", file=sys.stderr)
            status = 1
    if status:
        print(
            "raven-prose-contrast: rewrite each line as a direct claim. Put a literal "
            "in the negated half in backticks, or mark a reviewed line with a "
            f"`{ALLOW_MARKER}` comment.",
            file=sys.stderr,
        )
    return status


if __name__ == "__main__":
    sys.exit(main())
