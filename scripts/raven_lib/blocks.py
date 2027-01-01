"""Detect, hash, update, and guided-merge the ``RAVEN:BEGIN``/``RAVEN:END`` managed block.

Three content-normalization strengths are deliberately kept distinct --
``normalized_block_content`` (line endings/trailing whitespace only),
``identity_block_content`` (also formatter-invariant table restyling), and
``comparison_block_content`` (also whitespace-collapsed) -- each is exactly as
permissive as its caller needs and no more, since over-normalizing risks
silently treating an edit as unmodified.
"""

from __future__ import annotations

import difflib
import os
import re
import sys
from contextlib import suppress
from pathlib import Path
from typing import Literal

from .constants import (
    GITATTRIBUTES_PATH,
    IGNORE_PATH,
    MERGE_DIR,
    RAVEN_BLOCK_BEGIN_RE,
    RAVEN_BLOCK_END,
    REPO_ROOT,
    ROOT_INSTRUCTION_FILES,
    SKILLS_COMPAT_PATH,
    SKILLS_SOURCE_PATH,
    _any_exists,
)
from .hashing import detect_eol, sha256_bytes
from .models import RavenBlock, TemplateEntry

BlockState = Literal["identical", "upgradeable", "modified"]


def normalized_block_content(text: str) -> str:
    """Normalize line endings and trailing whitespace; the weakest of the three block normalizers."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).strip("\n")


def _is_markdown_table_separator_cell(cell: str) -> bool:
    stripped = cell.strip()
    if len(stripped) < 3:
        return False
    inner = stripped.strip(":")
    return bool(inner) and set(inner) == {"-"}


def _normalize_markdown_table_separator(line: str) -> str | None:
    stripped = line.strip()
    if not stripped.startswith("|") or not stripped.endswith("|"):
        return None
    cells = stripped.strip("|").split("|")
    if not cells or not all(_is_markdown_table_separator_cell(cell) for cell in cells):
        return None
    normalized_cells: list[str] = []
    for cell in cells:
        value = cell.strip()
        left = ":" if value.startswith(":") else ""
        right = ":" if value.endswith(":") else ""
        normalized_cells.append(f"{left}---{right}")
    return "|" + "|".join(normalized_cells) + "|"


def _normalize_markdown_table_row(line: str) -> str | None:
    """Fold a markdown table row to one-space cell padding, or None if not a row.

    "Is a table row" uses exactly the pipe-delimiter judgment
    ``_normalize_markdown_table_separator`` already makes: the stripped line
    must both begin and end with ``|``. Prose that merely *contains* a pipe --
    a shell pipeline in a code span, a regex alternation -- is not delimited
    that way and is left alone. A bare ``|`` is not a row either.

    Only whitespace adjacent to a delimiter is touched. Cell text is
    ``strip()``ed, never collapsed, so ``| a b |`` and ``| a  b |`` stay
    distinct while ``|  a  |`` and ``| a |`` converge.
    """
    stripped = line.strip()
    if len(stripped) < 2 or not stripped.startswith("|") or not stripped.endswith("|"):
        return None
    cells = stripped.strip("|").split("|")
    return "| " + " | ".join(cell.strip() for cell in cells) + " |"


def identity_block_content(text: str) -> str:
    r"""Normalize a block for *identity* hashing (issue #118).

    ``normalized_block_content`` plus per-line markdown-table folding -- both
    separator style and cell padding -- with newlines preserved. That middle
    strength is the point:

    - Table restyling (``| --- |`` vs ``|---|``, ``| Need     |`` vs
      ``| Need |``) is a downstream formatter's doing, not an edit, so it must
      not change a block's identity. Hashing ``normalized_block_content`` alone
      made every prettier-formatted block read as hand-edited, blocking commits
      and producing permanent "will upgrade" noise.
    - It is deliberately *not* ``comparison_block_content``, which additionally
      joins every line into one space-separated string. That form cannot tell
      ``"- alpha\\n- beta"`` from ``"- alpha - beta"``; hashing it would quietly
      retire issue #26's token-boundary guarantee, which today survives only
      because the declared sha in the BEGIN marker differs.
    """
    normalized_lines: list[str] = []
    for line in normalized_block_content(text).split("\n"):
        # Separator first: its canonical form is `|---|`, not the `| --- |` the
        # generic row folder would produce.
        folded = _normalize_markdown_table_separator(line)
        if folded is None:
            folded = _normalize_markdown_table_row(line)
        normalized_lines.append(folded if folded is not None else line)
    return "\n".join(normalized_lines)


def comparison_block_content(text: str) -> str:
    """Normalize a block for the more permissive "is this upgradeable?" check.

    Collapses all whitespace, newlines included -- strictly more permissive
    than ``identity_block_content``, which it is derived from so that invariant
    cannot drift. Unlike the identity hash this is always evaluated against a
    known template, so a false match cannot silently launder an edit into
    "unmodified"; the worst case is an in-place block rewrite.
    """
    return " ".join(identity_block_content(text).split())


def block_content_matches(left: str, right: str) -> bool:
    """Whether two blocks are the same under the permissive "upgradeable" comparison."""
    return comparison_block_content(left) == comparison_block_content(right)


def raven_block_sha256(text: str) -> str:
    """The current identity hash for a block's content, declared in a fresh BEGIN marker."""
    return sha256_bytes(identity_block_content(text).encode("utf-8"))


def legacy_raven_block_sha256(text: str) -> str:
    """The pre-#118 block hash, over ``normalized_block_content``.

    Every managed block already written into a destination repo declares one of
    these. Read paths accept it so those blocks keep reading as untouched;
    nothing writes it any more.
    """
    return sha256_bytes(normalized_block_content(text).encode("utf-8"))


def raven_block_begin_for(text: str) -> str:
    """The BEGIN marker line declaring ``text``'s current identity hash."""
    return f"<!-- RAVEN:BEGIN sha256={raven_block_sha256(text)} -->"


def raven_managed_block(text: str) -> str:
    """Wrap ``text`` in a fresh, hash-stamped BEGIN/END block, led by a blank separator line."""
    content = normalized_block_content(text)
    return "\n".join(["", raven_block_begin_for(content), *content.splitlines(), RAVEN_BLOCK_END])


def _lines(text: str) -> list[str]:
    """``text`` split on LF only, without a trailing empty entry.

    Never ``str.splitlines()``: it also breaks on form feed, U+2028 and other
    separators that are ordinary characters in a user's file (#395). A CRLF
    file keeps its CR on each line; callers that compare strip it.
    """
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def _lines_keepends(text: str) -> list[str]:
    """Like `_lines`, but each line keeps its own LF or CRLF terminator."""
    return re.findall(r"[^\n]*\n|[^\n]+", text)


def _read_text_raw(path: Path) -> str:
    """UTF-8 text of ``path`` ("" if absent) with line endings untranslated."""
    return path.read_bytes().decode("utf-8") if path.exists() else ""


def _in_eol(text: str, eol: bytes) -> str:
    """LF ``text`` re-spelled with ``eol`` line endings."""
    return text.replace("\n", "\r\n") if eol == b"\r\n" else text


def find_raven_block(text: str) -> RavenBlock | None:
    """Locate the first BEGIN/END managed block in ``text``, or None if there isn't one.

    A BEGIN with no matching END is treated as no block found at all, not a
    parse error -- callers fall back to their unknown/missing-block handling
    rather than raising on a hand-edited or truncated marker.
    """
    lines = _lines(text)
    for start, line in enumerate(lines):
        match = RAVEN_BLOCK_BEGIN_RE.fullmatch(line.strip())
        if not match:
            continue
        for end in range(start + 1, len(lines)):
            if lines[end].strip() == RAVEN_BLOCK_END:
                return RavenBlock(
                    start=start,
                    end=end,
                    content="\n".join(line.removesuffix("\r") for line in lines[start + 1 : end]),
                    declared_sha256=match.group(1),
                )
        return None
    return None


def duplicate_block_lines(text: str) -> list[int]:
    """1-based line numbers of every managed-block marker when ``text`` holds more than one block.

    ``find_raven_block`` only sees the first block, so a second one (bad merge,
    copy-paste) would never be rewritten and would keep feeding stale guidance.
    Empty means at most one BEGIN and one END, i.e. nothing ambiguous.
    """
    begins: list[int] = []
    ends: list[int] = []
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if RAVEN_BLOCK_BEGIN_RE.fullmatch(stripped):
            begins.append(number)
        elif stripped == RAVEN_BLOCK_END:
            ends.append(number)
    if len(begins) < 2 and len(ends) < 2:
        return []
    return sorted(begins + ends)


def duplicate_block_files(destination: Path) -> dict[str, list[int]]:
    """Root instruction files under ``destination`` with duplicate managed blocks, by marker lines."""
    found: dict[str, list[int]] = {}
    for relative in sorted(ROOT_INSTRUCTION_FILES):
        path = destination / relative
        if path.is_symlink() or not path.is_file():
            continue
        try:
            lines = duplicate_block_lines(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
        if lines:
            found[relative] = lines
    return found


def raven_block_sha_is_current(block: RavenBlock) -> bool:
    """True when the declared sha was produced by the current algorithm.

    Distinct from ``raven_block_is_unchanged``, which also accepts the legacy
    hash. A block that is unchanged but not current still needs one marker
    rewrite to migrate; see ``block_managed_state``.
    """
    return block.declared_sha256 == raven_block_sha256(block.content)


def raven_block_is_unchanged(block: RavenBlock) -> bool:
    """True when the declared sha still vouches for the block's own content.

    Accepts the legacy hash as well as the current one (issue #118). Without
    that, changing the identity algorithm would make every managed block
    already written downstream read as hand-edited at once.

    Known residual gap: a block that still declares a legacy sha *and* has
    since been table-restyled by a formatter matches neither hash and reads as
    tampered. It self-heals on the next ``raven upgrade``, which rewrites the
    marker with the current, restyle-invariant hash.
    """
    if block.declared_sha256 is None:
        return False
    return block.declared_sha256 in (
        raven_block_sha256(block.content),
        legacy_raven_block_sha256(block.content),
    )


def block_managed_state(entry: TemplateEntry, target: Path) -> BlockState | None:
    """Classify a root instruction file's managed block against the template, or None if not applicable.

    None covers every case where there is nothing to classify: the entry is not
    a root instruction file, it is installed as a symlink, the *destination*
    is currently a symlink, the target is not a plain file, the target is
    unreadable, or the target has no managed block at all. Otherwise returns
    "identical" (current hash, content matches), "upgradeable" (safe to
    rewrite -- includes the legacy-hash migration case), or "modified" (user
    edits Raven must not overwrite).

    The destination-is-a-symlink check is independent of ``entry.copy_as_
    symlink``: a repo installed when CLAUDE.md was still a symlink (see #253)
    keeps that symlink on disk until its next upgrade, even though the current
    template entry for CLAUDE.md is now a plain file. ``target.is_file()`` and
    ``target.read_text()`` both transparently follow a symlink, so without this
    guard a still-symlinked CLAUDE.md reads as *AGENTS.md's own content* (the
    symlink's resolved target) -- which then spuriously parses as a managed
    block matching AGENTS.md and, if updated in place, would splice AGENTS.md's
    text into CLAUDE.md. Routing this case to None instead sends it through
    classify()'s ordinary kind-aware fingerprint/reconcile path, which compares
    the destination's own symlink identity against the template's file
    identity and correctly resolves it as a plain overwrite.
    """
    if (
        entry.relative not in ROOT_INSTRUCTION_FILES
        or entry.copy_as_symlink
        or target.is_symlink()
        or not target.is_file()
    ):
        return None
    try:
        target_text = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        # An unreadable or non-UTF-8 destination file has no managed block we can
        # detect. Report "no block state" rather than crash; classify() falls back
        # to its hash-based/unknown_existing path for a file like this.
        return None
    block = find_raven_block(target_text)
    if block is None:
        return None
    source_text = normalized_block_content(entry.source.read_text(encoding="utf-8"))
    block_text = normalized_block_content(block.content)
    if identity_block_content(block_text) == identity_block_content(source_text):
        # Byte-for-byte the template, or the template as a markdown formatter
        # restyled it -- the same block either way (#118). "identical" needs the
        # *current* hash, not merely a valid one, so a marker still declaring the
        # legacy hash classifies "upgradeable" exactly once; the rewrite makes it
        # current and every later run reports "identical".
        return "identical" if raven_block_sha_is_current(block) else "upgradeable"
    if block_content_matches(block_text, source_text):
        return "upgradeable"
    if not raven_block_is_unchanged(block):
        return "modified"
    return "upgradeable"


def update_raven_block(entry: TemplateEntry, target: Path) -> None:
    """Rewrite ``target``'s managed block in place with the template's current content.

    Raises rather than overwriting when the block is missing or has diverged
    from both the current and legacy identity hash *and* doesn't content-match
    the template -- callers must route a genuinely modified block through the
    guided-merge path instead of calling this directly.
    """
    eol = detect_eol(target)
    text = _read_text_raw(target)
    block = find_raven_block(text)
    source_text = normalized_block_content(entry.source.read_text(encoding="utf-8"))
    if block is None or (
        not raven_block_is_unchanged(block)
        and not block_content_matches(block.content, source_text)
    ):
        raise ValueError(f"cannot safely update modified or missing Raven block: {entry.relative}")
    lines = text.split("\n")
    cr = "\r" if eol == b"\r\n" else ""
    replacement = [
        line + cr
        for line in raven_managed_block(entry.source.read_text(encoding="utf-8")).split("\n")[1:]
    ]
    updated = lines[: block.start] + replacement + lines[block.end + 1 :]
    if target.is_symlink():
        target.unlink()
    target.write_bytes("\n".join(updated).encode("utf-8"))


def template_entry_text(entry: TemplateEntry) -> str:
    """The text a merge artifact for ``entry`` should contain.

    A symlink entry has no text of its own to offer as merge material, so this
    substitutes an explanatory stub telling the user what Raven would normally
    have done, rather than dumping the symlink target's raw bytes.
    """
    if entry.rendered_content is not None:
        return entry.rendered_content.decode("utf-8")
    if entry.copy_as_symlink:
        target = os.readlink(entry.source)
        return (
            f"# Raven suggested handling for `{entry.relative}`\n\n"
            f"Raven normally installs `{entry.relative}` as a symlink to `{target}`.\n\n"
            "Because this file already exists in the destination repository, Raven did not replace it. "
            "Review the existing file and decide whether to keep it, merge guidance from AGENTS.md, "
            "or manually convert it to the symlink/pointer your agent tooling expects.\n"
        )
    return entry.source.read_text(encoding="utf-8")


def append_patch_text(relative: str, existing_text: str, raven_text: str) -> str:
    """Build a ``patch``-appliable hunk that installs the current Raven block.

    If the file already contains a managed block, the hunk **replaces** that block
    in place; appending a second one would leave two ``RAVEN:BEGIN`` blocks (#55).
    Only a file with no block yet gets an append hunk.

    The hunk itself comes from ``difflib.unified_diff`` over the whole
    reconstructed before/after file (``n=0``, no context lines, matching this
    function's long-standing zero-context output) rather than a hand-written
    ``@@`` header -- diffing the *whole* file, not just the changed region, is
    what lets difflib compute correct line numbers on its own; since the two
    sides are identical outside the changed region, SequenceMatcher's LCS
    naturally isolates the hunk(s) to that region and leaves surrounding
    content (before or after the block) out of the diff entirely.
    """
    # Every line gets a trailing "\n" here regardless of the destination
    # file's actual line endings -- the same LF-normalizing assumption the
    # previous hand-rolled hunk made via `"\n".join(...)`.
    existing_lines = [line + "\n" for line in _lines(existing_text)]
    block = find_raven_block(existing_text)
    if block is not None:
        # Replace the existing block region (BEGIN..END inclusive) in place. Drop
        # the leading blank separator that ``raven_managed_block`` prepends -- the
        # blank already precedes the existing block in the file.
        new_block_lines = raven_managed_block(raven_text).splitlines()[1:]
        replacement = [line + "\n" for line in new_block_lines]
        new_lines = existing_lines[: block.start] + replacement + existing_lines[block.end + 1 :]
    else:
        appended = [line + "\n" for line in raven_managed_block(raven_text).splitlines()]
        new_lines = existing_lines + appended
    diff = difflib.unified_diff(
        existing_lines,
        new_lines,
        fromfile=f"a/{relative}",
        tofile=f"b/{relative}",
        n=0,
    )
    return "".join(diff)


def unified_diff_text(relative: str, existing_text: str, template_text: str) -> str:
    """Build a review-only unified diff from the local file to the template version.

    Unlike ``append_patch_text``, this is informational: it shows how the existing
    file differs from the Raven template version. It is not meant to be applied
    with ``patch`` -- arbitrary JSON/TOML/etc. files have no managed block to
    append to, so the user merges by hand.
    """
    diff = difflib.unified_diff(
        existing_text.splitlines(keepends=True),
        template_text.splitlines(keepends=True),
        fromfile=f"{relative} (your version)",
        tofile=f"{relative} (Raven template)",
    )
    return "".join(diff)


_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_FENCE_RE = re.compile(r"^(`{3,}|~{3,})")
_HEADING_TRAILING_PUNCT_RE = re.compile(r"[\s:.]+$")


def top_level_headings(text: str, levels: tuple[str, ...] = ("#", "##")) -> list[str]:
    """Whitespace-collapsed ATX heading text for the given marker depths.

    Skips headings inside fenced code blocks (``` or ~~~): a ``## `` line shown
    as example markdown syntax is not a real section, so counting it as one
    would produce false "duplicate heading" positives. Fence detection is a
    simple open/close toggle on any line whose stripped content starts with 3+
    backticks or tildes -- it does not require the opening and closing fence
    characters or lengths to match, which is enough for well-formed markdown
    and errs toward *not* treating content as a heading when unsure.

    ``levels`` is exposed because the two call sites in this module want
    different depths for the same document shape: the Raven template's own
    guardrail sections are always written ``##``, while a hand-written
    destination file's structural sections are just as often flat ``#``.
    Depths past ``###`` are never returned regardless of ``levels`` -- deeper
    headings are far more likely to be incidental subsection titles than a
    duplicate of a whole guardrail topic, which would make overlap detection
    noisier without making it more useful.
    """
    headings: list[str] = []
    in_fence = False
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if _FENCE_RE.match(stripped):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = _HEADING_RE.match(stripped)
        if match and len(match.group(1)) <= 3 and match.group(1) in levels:
            headings.append(" ".join(match.group(2).split()))
    return headings


def _normalize_heading_text(text: str) -> str:
    """Fold heading text to a comparison key: casefold, trim trailing punctuation.

    Deliberately not a fuzzy or word-subset match -- see
    ``duplicated_template_headings`` for why -- so this only absorbs trivial
    formatting differences (case, a trailing colon or period), never wording
    differences.
    """
    return _HEADING_TRAILING_PUNCT_RE.sub("", text).casefold()


def duplicated_template_headings(existing_text: str, raven_text: str) -> list[str]:
    """Template ``##`` section headings the existing file already has, by name.

    Used only to warn about an append-only instruction-file merge (no managed
    block yet): if ``existing_text`` already has, in the destination's own
    words, a section titled the same as one of Raven's, appending the template
    block verbatim leaves two write-ups of that guardrail.

    Matching is exact modulo case and trailing punctuation -- not a fuzzy or
    word-subset match. That is a precision-over-recall choice: this result
    drives a *recommendation to delete* the destination's existing section, so
    a false positive is actively harmful advice, while a false negative
    (missing, say, "## Safety" as a partial match for "## Safety Rules") just
    leaves the plain append-and-review advice in place. Real heading reuse -- someone adopting a convention
    that happens to coincide with Raven's own section names -- is normally a
    near-verbatim copy, so this still catches the common case the issue is
    about.

    Only the template's ``##`` headings are checked (not its own leading ``#``
    title): the template's title line is not a guardrail topic, so matching it
    against a destination file's own, similarly-named title would be a false
    positive that has nothing to do with duplicated guidance. The destination
    side stays permissive (``#`` and ``##``) since a hand-written file's
    structural sections are just as often flat ``#``.

    Returned in the template's own heading order, using the template's
    original heading text (not the destination's) since that is the name used
    in the merge instructions and the template docs.
    """
    existing_normalized = {_normalize_heading_text(h) for h in top_level_headings(existing_text)}
    return [
        heading
        for heading in top_level_headings(raven_text, levels=("##",))
        if _normalize_heading_text(heading) in existing_normalized
    ]


def guided_merge_instructions(
    relative: str,
    suggestion: str,
    patch: str | None,
    diff: str | None = None,
    *,
    replaces_block: bool = False,
    overlapping_headings: tuple[str, ...] = (),
) -> str:
    """Build the guided-merge instructions body for an existing file.

    Pure. At most one of ``patch``/``diff`` is set:
    ``patch`` is the relative path of a managed-block patch (instruction files
    only); ``diff`` is the relative path of a review-only unified diff (all other
    files); both ``None`` means only a fully manual merge is possible.
    ``replaces_block`` is True when the file already has a managed block the patch
    replaces in place (vs appending a new one).
    ``overlapping_headings`` names template guardrail sections (see
    ``duplicated_template_headings``) that the existing file already covers
    under the same heading, in its own words. Meaningful only when
    ``replaces_block`` is False: a file that already has a managed block is
    updated in place, so there is no new duplication risk to warn about, and
    the value is ignored in that case.
    """
    header = (
        f"# Guided Raven merge for `{relative}`\n\n"
        f"Raven found an existing `{relative}` and did not modify it.\n\n"
    )
    if patch is None and diff is not None:
        return (
            header + f"- Existing file: `{relative}`\n"
            f"- Raven template version for review: `{suggestion}`\n"
            f"- What differs from the template: `{diff}`\n\n"
            "## Manual merge\n\n"
            f"`{relative}` is not a managed-block instruction file, so Raven cannot apply an "
            "automatic patch. Review the diff to see exactly what changed:\n\n"
            f"```sh\ncat {diff}\n```\n\n"
            f"Then copy whatever applies from `{suggestion}` into `{relative}` manually.\n\n"
            f"When done, run `raven accept {relative}` (or `raven accept` to accept every "
            "pending merge). This records your merged file as the new baseline and removes "
            "these artifacts, so future upgrades will not prompt again until the template "
            "changes.\n\n"
            "Read the diff direction carefully: it runs from your file to the template, so a "
            "server, setting, or line you added yourself shows up as a removal. Keep those; "
            "only take the changes you want from the template.\n\n"
            "Do not apply the template blindly if the repository already has stronger local settings.\n"
        )
    if patch is not None:
        patch_label = "Block-update patch" if replaces_block else "Append-only patch"
        effect = (
            "This replaces the existing `RAVEN:BEGIN` / `RAVEN:END` managed block in place."
            if replaces_block
            else "This appends a `RAVEN:BEGIN` / `RAVEN:END` managed block to the existing file."
        )
        if overlapping_headings and not replaces_block:
            heading_list = ", ".join(f"`{h}`" for h in overlapping_headings)
            return (
                header + f"- Existing file: `{relative}`\n"
                f"- Raven suggestion for review: `{suggestion}`\n"
                f"- {patch_label}: `{patch}`\n"
                f"- Headings `{relative}` already has that the Raven template also covers: "
                f"{heading_list}\n\n"
                "## Heads up: likely duplicate guardrails\n\n"
                f"`{relative}` already has its own section for {heading_list}. A dry run of the "
                "patch will succeed regardless of that -- for an append-only patch it almost "
                "always does -- so it only proves the patch *applies*, not that the result is "
                "*desirable*. If those sections already say what Raven's template says, just in "
                "different words, applying the patch as-is leaves two write-ups of each "
                "guardrail.\n\n"
                "## Recommended: apply the patch, then delete the now-redundant sections\n\n"
                "Raven only owns the `RAVEN:BEGIN` / `RAVEN:END` region it manages; everything "
                "outside that region is preserved untouched by future upgrades. So you can have "
                "auto-upgrading guardrails without duplication:\n\n"
                f"```sh\npatch -p1 < {patch}\n```\n\n"
                f"Then open `{relative}`, compare your original {heading_list} sections against "
                "the new block, and delete whatever the block now covers just as well -- keeping "
                "any genuinely local guidance that does not overlap.\n\n"
                "## Other options\n\n"
                f"- Apply the patch and leave the duplication for later: `patch -p1 < {patch}`. "
                f"{effect} Future Raven upgrades can update that block automatically as long as "
                "it is not edited directly, but you will have two write-ups of the same guardrail "
                "until you deduplicate by hand.\n"
                f"- Skip the patch and merge manually instead: review `{suggestion}` and copy "
                "only the guidance that applies. Without the managed block markers, Raven will "
                "not be able to upgrade that content automatically later.\n\n"
                f"Whichever you choose, run `raven accept {relative}` (or `raven accept`) "
                "afterwards to remove these artifacts.\n"
            )
        return (
            header + f"- Existing file: `{relative}`\n"
            f"- Raven suggestion for review: `{suggestion}`\n"
            f"- {patch_label}: `{patch}`\n\n"
            "## Recommended automatic merge\n\n"
            "From the destination repository root, inspect the patch first:\n\n"
            f"```sh\npatch --dry-run -p1 < {patch}\n```\n\n"
            "If the dry run succeeds and the Raven guidance is appropriate, apply it:\n\n"
            f"```sh\npatch -p1 < {patch}\n```\n\n"
            f"{effect} "
            "Future Raven upgrades can update that block automatically as long as it is not edited directly.\n\n"
            "## Manual merge option\n\n"
            f"Review `{suggestion}` and copy only the guidance that applies. If you do this without "
            "the managed block markers, "
            "Raven will not be able to upgrade that content automatically later.\n\n"
            f"Either way, run `raven accept {relative}` (or `raven accept`) afterwards to remove "
            "these artifacts.\n\n"
            "Do not apply the suggestion blindly if the repository already has stronger local instructions.\n"
        )
    return (
        header + f"- Existing file: `{relative}`\n"
        f"- Raven suggestion for review: `{suggestion}`\n\n"
        "Raven could not generate an automatic text patch for this file. Review the suggestion "
        "and manually merge the guidance that applies.\n\n"
        "Do not apply the suggestion blindly if the repository already has stronger local instructions.\n"
    )


def _existing_ignore_patterns(text: str) -> set[str]:
    """Effective ignore patterns from .gitignore text.

    Compares by exact pattern, not substring, so a comment or a longer path
    that merely contains an entry does not count as the entry (see #43).
    """
    patterns = set()
    for raw in _lines(text):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        patterns.add(line)
    return patterns


_WIDE_BOMS = (b"\xff\xfe", b"\xfe\xff", b"\xef\xbb\xbf\x00")


def _read_merge_text(path: Path) -> str | None:
    """Read a merge-only file so any user bytes round-trip, or None to skip it.

    Decodes with ``surrogateescape`` (write back the same way via
    `_write_merge_text`/`_append_merge_text`) so a Latin-1 byte survives
    untouched. A UTF-16/32 file (BOM or NUL bytes) cannot be appended to as
    ASCII without corrupting it: warn and return None (#397). A missing file
    reads as "".
    """
    if not path.exists():
        return ""
    data = path.read_bytes()
    if data.startswith(_WIDE_BOMS) or b"\x00" in data:
        print(
            f"warning: {path.name} is not ASCII-compatible text (UTF-16/32?); "
            "left untouched. Convert it to UTF-8 so Raven can manage its entries.",
            file=sys.stderr,
        )
        return None
    return data.decode("utf-8", errors="surrogateescape")


def _write_merge_text(path: Path, text: str) -> None:
    path.write_bytes(text.encode("utf-8", errors="surrogateescape"))


def _append_merge_text(path: Path, text: str) -> None:
    """Append LF ``text`` to ``path``, spelling its newlines like the file's own endings (#395)."""
    with path.open("ab") as f:
        f.write(_in_eol(text, detect_eol(path)).encode("utf-8", errors="surrogateescape"))


def _ensure_gitignored(destination: Path, entry: str, comment: str) -> None:
    """Idempotently append ``entry`` to the destination's .gitignore, under ``comment``.

    Shared append-once-only safety logic: an exact-pattern comparison (not
    substring, see `_existing_ignore_patterns`) so a comment merely mentioning
    the path never counts as the real rule, plus correct handling of a
    .gitignore missing a trailing newline. Both `_ensure_merge_dir_gitignored`
    and `ensure_settings_local_gitignored` (#200) call this rather than each
    reimplementing it.
    """
    gitignore = destination / ".gitignore"
    existing = _read_merge_text(gitignore)
    if existing is None:
        return
    if entry in _existing_ignore_patterns(existing):
        return
    prefix = "" if not existing or existing.endswith("\n") else "\n"
    block = f"{prefix}\n# {comment}\n{entry}\n"
    _append_merge_text(gitignore, block)


def _ensure_merge_dir_gitignored(destination: Path) -> None:
    """Ignore MERGE_DIR in the destination's .gitignore.

    Guided-merge scratch artifacts are transient review material, not
    something meant to be committed. Without this, a broad `git add` run
    before `raven accept` picks them up as ordinary untracked files.
    """
    _ensure_gitignored(
        destination, f"{MERGE_DIR.as_posix()}/", "Raven guided-merge scratch artifacts"
    )


def ensure_settings_local_gitignored(destination: Path) -> None:
    """Ignore ``.claude/settings.local.json`` in the destination's .gitignore.

    Called only when Raven first installs or adopts ``.claude/settings.json``
    as managed content (#200), not on every apply. ``settings.local.json`` is
    Claude Code's own local-overlay file -- documented as the place for the
    user's own overrides now that Raven owns settings.json -- and is never
    something Raven ships or expects committed.
    """
    _ensure_gitignored(
        destination,
        ".claude/settings.local.json",
        "Raven: your local Claude Code settings overlay (see .claude/settings.json)",
    )


def ensure_hook_bytecode_gitignored(destination: Path) -> None:
    """Ignore the bytecode CPython writes beside Raven's Python hooks and scripts.

    Raven's git hooks, agent hooks, and helper scripts are Python, and
    importing any of them leaves a `__pycache__/` directory next to it --
    under `.raven/git-hooks/lib/`, `.claude/scripts/`, `.codex/scripts/`,
    and `.agents/scripts/`. A Python project ignores that already; a Swift,
    Rust, Lua, TypeScript, or Elixir one has no reason to, so Raven's own
    machinery would leave untracked junk a broad `git add` can commit.

    One conventional `__pycache__/` line rather than four path-specific
    ones: it covers every location Raven puts a Python file in, now and
    later, and a repository that wants bytecode tracked does not exist.
    """
    _ensure_gitignored(
        destination,
        "__pycache__/",
        "Raven's hooks and helper scripts are Python; CPython writes bytecode beside them",
    )


def ensure_skill_mirrors_gitignored(destination: Path, skills: list[str]) -> None:
    """Ignore each mirrored `.claude/skills/<skill>/` copy, in one .gitignore block.

    Called for the skills whose `.agents/skills` source git already ignores
    (#274). Mirroring makes a machine-local skill visible to Claude Code,
    which reads only `.claude/skills`; without this the copy would land on a
    tracked path and the next broad `git add` would publish a skill the
    project deliberately kept untracked.

    One block for all of them, rather than `_ensure_gitignored` per skill: a
    tool that installs a dozen local skills would otherwise write a dozen
    comment headers into every destination's .gitignore. Already-present
    entries are skipped, so the block only ever names what is new.
    """
    gitignore = destination / ".gitignore"
    existing_text = _read_merge_text(gitignore)
    if existing_text is None:
        return
    existing = _existing_ignore_patterns(existing_text)
    missing = [
        entry for skill in skills if (entry := f"{SKILLS_COMPAT_PATH}/{skill}/") not in existing
    ]
    if not missing:
        return
    prefix = "" if not existing_text or existing_text.endswith("\n") else "\n"
    body = "\n".join(missing)
    comment = (
        f"# Raven: mirrors of untracked {SKILLS_SOURCE_PATH} entries "
        f"({SKILLS_COMPAT_PATH} is what Claude Code reads)"
    )
    _append_merge_text(gitignore, f"{prefix}\n{comment}\n{body}\n")


def _gitattributes_required_lines() -> list[str]:
    """Non-comment, non-blank lines from the shipped ``common/.gitattributes`` template.

    Read directly from ``common/.gitattributes`` via ``REPO_ROOT`` rather than
    through a per-language-tree symlink: git refuses to follow a symlink when
    reading a ``.gitattributes`` file (a VCS-reserved filename, hardened the
    same way ``.gitmodules``/``.mailmap`` are), so unlike every other shared
    path in ``_TREE_SYMLINKS_TO_COMMON`` in ``self-check.py``,
    ``.gitattributes`` cannot use that symlink shape at all -- git prints
    "Too many levels of symbolic links" and silently ignores the file on any
    tree where it tries. Reading straight from ``common/`` sidesteps the
    restriction entirely (#206). Returns an empty list -- a silent no-op for
    ``ensure_gitattributes_lines`` -- if ``common/.gitattributes`` is missing,
    rather than raising, since a caller might reasonably run against a
    stripped-down ``common/`` in a test fixture.
    """
    source = REPO_ROOT / "common" / GITATTRIBUTES_PATH
    if not source.exists():
        return []
    lines = []
    for raw in source.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        lines.append(line)
    return lines


def _existing_gitattributes_patterns(text: str) -> set[str]:
    """Effective attribute lines from ``.gitattributes`` text.

    Deliberately parallel to ``_existing_ignore_patterns``: compares by exact
    line, not substring, so a comment merely mentioning a pattern is never
    counted as the real rule. Kept as its own small function rather than
    reusing ``_existing_ignore_patterns`` directly -- despite the identical
    body -- so its name does not imply gitignore-specific semantics to a
    future reader; both files share the same ``#``-comment syntax, which is
    the only reason the logic happens to match.
    """
    patterns = set()
    for raw in _lines(text):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        patterns.add(line)
    return patterns


_GITATTRIBUTES_BLOCK_HEADER = "# Raven: normalize shipped hook/script line endings (see README.md)"

# Lines earlier Raven releases shipped but no longer does. Removed on upgrade,
# only from inside Raven's own labeled block (header through the next blank or
# comment line), never from lines the user wrote elsewhere (#383).
_RETIRED_GITATTRIBUTES_LINES = frozenset({"* text=auto"})


def _drop_retired_gitattributes_lines(text: str) -> str:
    out: list[str] = []
    in_block = False
    for raw in _lines_keepends(text):
        line = raw.strip()
        if line == _GITATTRIBUTES_BLOCK_HEADER:
            in_block = True
        elif not line or line.startswith("#"):
            in_block = False
        elif in_block and line in _RETIRED_GITATTRIBUTES_LINES:
            continue
        out.append(raw)
    return "".join(out)


def _fold_repeated_gitattributes_headers(text: str) -> str:
    """Join a Raven block to the one before it when only blank lines part them."""
    out: list[str] = []
    in_block = False
    for raw in _lines_keepends(text):
        line = raw.strip()
        if line == _GITATTRIBUTES_BLOCK_HEADER:
            if in_block:
                while not out[-1].strip():
                    out.pop()
                continue
            in_block = True
        elif line.startswith("#") or (line and out and not out[-1].strip()):
            in_block = False
        out.append(raw)
    return "".join(out)


def _add_to_gitattributes_block(text: str, lines: list[str], eol: str) -> str | None:
    """``text`` with ``lines`` at the end of Raven's last block, or None if it has none."""
    existing = _lines_keepends(text)
    headers = [i for i, raw in enumerate(existing) if raw.strip() == _GITATTRIBUTES_BLOCK_HEADER]
    if not headers:
        return None
    end = headers[-1] + 1
    while end < len(existing) and existing[end].strip() and not existing[end].startswith("#"):
        end += 1
    if not existing[end - 1].endswith("\n"):
        existing[end - 1] += eol
    existing[end:end] = [line + eol for line in lines]
    return "".join(existing)


def ensure_gitattributes_lines(destination: Path) -> None:
    """Idempotently add Raven's required ``.gitattributes`` lines under one labeled header.

    Mirrors ``_ensure_gitignored``'s shape (exact-line dedup, append-only,
    correct handling of a file missing its trailing newline) but merges into
    ``.gitattributes`` instead of ``.gitignore``, and reads its required lines
    from the shipped ``common/.gitattributes`` template rather than a
    hardcoded string, since ``.gitattributes`` (#206) -- unlike the single
    fixed ``.gitignore`` entry ``_ensure_gitignored`` was built for -- ships a
    real, evolving template file. Never touches, reorders, or removes an
    existing line: most destination repos already have their own
    ``.gitattributes`` for reasons unrelated to Raven (binary handling, diff
    drivers, language-specific normalization), unlike ``.claude/settings.json``
    (#200), which Raven owns outright (see
    ``common/.claude/docs/raven-namespace.md``).
    """
    required = _gitattributes_required_lines()
    if not required:
        return
    gitattributes = destination / GITATTRIBUTES_PATH
    existing = _read_merge_text(gitattributes)
    if existing is None:
        return
    cleaned = _fold_repeated_gitattributes_headers(_drop_retired_gitattributes_lines(existing))
    if cleaned != existing:
        _write_merge_text(gitattributes, cleaned)
        existing = cleaned
    existing_patterns = _existing_gitattributes_patterns(existing)
    missing = [line for line in required if line not in existing_patterns]
    if not missing:
        return
    eol = "\r\n" if detect_eol(gitattributes) == b"\r\n" else "\n"
    extended = _add_to_gitattributes_block(existing, missing, eol)
    if extended is not None:
        _write_merge_text(gitattributes, extended)
        return
    # Two distinct newlines, both conditional (#217). `terminator` closes an
    # existing final line that lacks its own "\n"; `separator` is the blank
    # line that visually detaches Raven's block from whatever precedes it.
    # Neither applies when the file is being created from nothing, where an
    # unconditional separator left the generated file opening on a blank line.
    terminator = "" if not existing or existing.endswith("\n") else "\n"
    separator = "\n" if existing else ""
    body = "\n".join(missing)
    block = f"{terminator}{separator}{_GITATTRIBUTES_BLOCK_HEADER}\n{body}\n"
    _append_merge_text(gitattributes, block)


def _ignore_required_lines() -> list[str]:
    """Non-comment, non-blank lines from the shipped ``common/.ignore`` template.

    Read from ``common/`` via ``REPO_ROOT`` for the same reason
    ``_gitattributes_required_lines`` is: a merge-only path is excluded from
    the template walk, so no language tree carries a copy or a symlink to read
    instead. Returns an empty list -- a silent no-op for
    ``ensure_ignore_lines`` -- if ``common/.ignore`` is missing, rather than
    raising, since a caller might reasonably run against a stripped-down
    ``common/`` in a test fixture.
    """
    source = REPO_ROOT / "common" / IGNORE_PATH
    if not source.exists():
        return []
    lines = []
    for raw in source.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        lines.append(line)
    return lines


def _is_home_directory(destination: Path) -> bool:
    """Whether ``destination`` is the user's home directory itself.

    Both sides are resolved, so a path that reaches home by a different
    spelling still matches. ``Path.home()`` raises when no home can be
    determined (no ``HOME`` set); that is answered False -- "not home" -- since
    the caller's fail-safe direction is to write the file, and refusing to
    install over a missing environment variable would be worse than the risk
    the check exists for.

    Exact equality only. A *subdirectory* of home is the normal case -- nearly
    every repository lives under one -- and must keep getting the file.
    """
    try:
        home = Path.home().resolve()
    except (RuntimeError, OSError):
        return False
    try:
        return destination.resolve() == home
    except OSError:
        return False


# (copy directory, canonical directory): the installer writes each `raven-*`
# entry of the first as a byte-identical copy of the same name in the second.
_MIRROR_COPY_DIRS = (
    (".codex/hooks", ".claude/hooks"),
    (".codex/scripts", ".claude/scripts"),
    (".agents/hooks", ".claude/hooks"),
    (".agents/scripts", ".claude/scripts"),
    (SKILLS_COMPAT_PATH, SKILLS_SOURCE_PATH),
)
_IGNORE_TEMPLATE_HEADER = (
    "# Raven: keep installed guidance searchable by rg/fd/ast-grep, except "
    "its machine-written manifest (see README.md)"
)
_IGNORE_COPIES_HEADER = (
    "# Raven: per-agent copies of guidance searchable elsewhere; hidden so a "
    "search lists each file once (regenerated by raven upgrade)"
)


def _tree_files(root: Path) -> dict[Path, Path]:
    return {
        path.relative_to(root): path
        for path in root.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }


def _identical(copy: Path, canonical: Path) -> bool:
    """Whether ``copy`` (a file or a directory) matches ``canonical`` byte for byte."""
    if copy.is_symlink() or canonical.is_symlink():
        return False
    if copy.is_file():
        return canonical.is_file() and copy.read_bytes() == canonical.read_bytes()
    if not (copy.is_dir() and canonical.is_dir()):
        return False
    copy_files = _tree_files(copy)
    canonical_files = _tree_files(canonical)
    return copy_files.keys() == canonical_files.keys() and all(
        path.read_bytes() == canonical_files[relative].read_bytes()
        for relative, path in copy_files.items()
    )


def _mirror_copy_ignore_lines(destination: Path) -> list[str]:
    """Ignore lines for the installed per-agent entries that duplicate a canonical copy.

    Read from the filesystem, not the config: a copy is hidden only while its
    canonical twin is present and identical, so a Codex-only install, an
    ``exclude_paths`` entry or a hand-edited copy all leave the copy
    searchable. One ``raven-*`` glob covers a directory whose every entry is a
    copy; otherwise each identical entry gets its own line.
    """
    lines: list[str] = []
    for copy_rel, canonical_rel in _MIRROR_COPY_DIRS:
        copy_dir = destination / copy_rel
        if copy_dir.is_symlink() or not copy_dir.is_dir():
            continue
        entries = sorted(copy_dir.glob("raven-*"))
        same = [p for p in entries if _identical(p, destination / canonical_rel / p.name)]
        if same and len(same) == len(entries):
            lines.append(f"{copy_rel}/raven-*")
        else:
            lines.extend(f"{copy_rel}/{p.name}{'/' if p.is_dir() else ''}" for p in same)
    return lines


def _is_generated_copy_line(line: str) -> bool:
    """Whether ``line`` has the shape `_mirror_copy_ignore_lines` emits."""
    return any(line.startswith(f"{copy_rel}/raven-") for copy_rel, _ in _MIRROR_COPY_DIRS)


def _split_ignore_copies_block(text: str) -> tuple[str, list[str]]:
    """Remove Raven's copies block from ``text``; return the rest and the block's lines.

    The block is the header line plus the lines under it that Raven could
    have generated (see `_is_generated_copy_line`), along with the one blank
    separator line Raven wrote above it. The first other line ends the block
    and is kept, so a line a user appends after it survives (#396).
    """
    lines = _lines_keepends(text)
    try:
        start = next(i for i, line in enumerate(lines) if line.strip() == _IGNORE_COPIES_HEADER)
    except StopIteration:
        return text, []
    end = start + 1
    while end < len(lines) and _is_generated_copy_line(lines[end].strip()):
        end += 1
    block = [line.strip() for line in lines[start + 1 : end]]
    if start and not lines[start - 1].strip():
        start -= 1
    return "".join(lines[:start] + lines[end:]), block


def _append_ignore_block(text: str, header: str, lines: list[str], eol: bytes) -> str:
    # Both newlines conditional, as in `ensure_gitattributes_lines` (#217):
    # `terminator` closes an existing final line lacking its own "\n",
    # `separator` detaches Raven's block from what precedes it, and neither
    # applies when the file is created from nothing.
    terminator = "" if not text or text.endswith("\n") else "\n"
    separator = "\n" if text else ""
    body = "\n".join(lines)
    return text + _in_eol(f"{terminator}{separator}{header}\n{body}\n", eol)


def ensure_ignore_lines(destination: Path) -> None:
    """Idempotently merge Raven's required ``.ignore`` lines under labeled headers.

    ripgrep, fd and ast-grep all read ``.ignore`` through the same ``ignore``
    crate, and all three skip a dot-directory unless something un-hides it. The
    guidance Raven installs lives entirely under ``.agents/``, ``.claude/``,
    ``.codex/`` and ``.raven/``, so an installed project cannot
    search its own instructions with the tools Raven's retrieval ladder names
    first -- the search returns nothing and reads as clean (#238).

    Writes nothing when ``destination`` is the home directory itself. The
    ``dotfiles`` template's target "may be ``~/.config``, a ``dotfiles/``
    repository, or any home-directory config layout", so ``$HOME`` is a
    reachable destination -- and there ``.claude/`` is not shipped guidance but
    Claude Code's runtime state: conversation transcripts, job output,
    plugins, security data, file history, caches, measured in gigabytes.
    Un-hiding it would make every search from the home directory drag through
    all of it. Negating only Raven's own subpaths does not help: the
    hidden-file filter drops ``.claude/`` before its children are considered,
    so ``!.claude/docs/`` alone matches nothing. A user who does want this at
    ``$HOME`` should add the negations by hand, scoped to the directories they
    actually want searchable. Only ``$HOME`` exactly is skipped -- a
    subdirectory of home is the ordinary case and still gets the file.

    Two blocks. The template lines (the negations, then ``.raven/manifest.json``)
    merge like ``ensure_gitattributes_lines``: exact-line dedup, append-only,
    never touching what the destination already had. The manifest line names
    one machine-written file, so it hides nothing a user searched before.

    The second block hides per-agent copies (#350), so a search over the
    guidance lists each file once. It is regenerated on every apply from
    ``_mirror_copy_ignore_lines`` and kept last, after the negations, so its
    lines win under last-match semantics. Regenerating means a line goes away
    when its canonical copy is deleted or diverges. Turning a component off
    leaves its files (see ``deactivated._config_gated``), so a disabled
    ``.claude/hooks`` keeps the Codex copies hidden only while they match it;
    the first upgrade that changes them makes them searchable again. Only the
    block under Raven's own header is rewritten.
    """
    if _is_home_directory(destination):
        return
    ignore_file = destination / IGNORE_PATH
    existing = _read_merge_text(ignore_file)
    if existing is None:
        return
    eol = detect_eol(ignore_file)
    base, current_copies = _split_ignore_copies_block(existing)
    # `.ignore` uses gitignore syntax, so `_existing_ignore_patterns` reads it
    # with the right semantics rather than by coincidence.
    existing_patterns = _existing_ignore_patterns(base)
    missing = [line for line in _ignore_required_lines() if line not in existing_patterns]
    copies = _mirror_copy_ignore_lines(destination)
    if not missing and current_copies == copies:
        return
    text = base
    if missing:
        text = _append_ignore_block(text, _IGNORE_TEMPLATE_HEADER, missing, eol)
    if copies:
        text = _append_ignore_block(text, _IGNORE_COPIES_HEADER, copies, eol)
    _write_merge_text(ignore_file, text)


def _write_merge_artifact(path: Path, text: str) -> None:
    """Write a merge artifact, replacing a symlink in place.

    A merge-state path that is a symlink would route the write outside the
    destination. Unlinking it first keeps every guided-merge write inside
    ``.raven/merge/``.
    """
    if path.is_symlink():
        path.unlink()
    path.write_text(text, encoding="utf-8")


def write_guided_merge_artifacts(
    destination: Path,
    entries: dict[str, TemplateEntry],
    paths: list[str],
    *,
    gitignore: bool = True,
) -> list[str]:
    """Write ``.raven/merge/<path>.raven`` plus a patch/diff for every path needing a guided merge.

    Skips a path silently when its entry is missing from ``entries`` or the
    destination file doesn't exist -- both mean there is nothing meaningful to
    merge against. Returns the destination-relative paths of every artifact
    actually written, for the caller to report. ``gitignore=False`` leaves
    `.gitignore` alone, for a config that excludes it.
    """
    written: list[str] = []
    merge_dir = destination / MERGE_DIR
    for relative in sorted(set(paths)):
        entry = entries.get(relative)
        target = destination / relative
        if entry is None or not _any_exists(target):
            continue
        raven_path = merge_dir / f"{relative}.raven"
        raven_path.parent.mkdir(parents=True, exist_ok=True)
        raven_text = template_entry_text(entry)
        _write_merge_artifact(raven_path, raven_text)
        written.append(raven_path.relative_to(destination).as_posix())

        suggestion = raven_path.relative_to(destination).as_posix()
        patch_rel: str | None = None
        diff_rel: str | None = None
        replaces_block = False
        overlapping_headings: tuple[str, ...] = ()
        existing_text: str | None = None
        if not entry.copy_as_symlink and target.is_file():
            try:
                existing_text = target.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                # Unreadable or non-UTF-8 existing file: fall through to the
                # manual-merge-only instructions below rather than crash mid-apply.
                existing_text = None
        if existing_text is not None:
            # Instruction files use RAVEN managed blocks, so a managed-block patch
            # merges cleanly. Any other file gets a review-only diff instead --
            # appending a managed block would corrupt arbitrary JSON/TOML/etc.
            if relative in ROOT_INSTRUCTION_FILES:
                # A file that already has a block gets a replace patch, not an
                # append (which would duplicate the block, #55).
                replaces_block = find_raven_block(existing_text) is not None
                patch_path = merge_dir / f"{relative}.patch"
                _write_merge_artifact(
                    patch_path, append_patch_text(relative, existing_text, raven_text)
                )
                patch_rel = patch_path.relative_to(destination).as_posix()
                if not replaces_block:
                    # Duplication is only a risk for an append: a file that already
                    # has a block is updated in place, not doubled up (#133).
                    overlapping_headings = tuple(
                        duplicated_template_headings(existing_text, raven_text)
                    )
            else:
                diff_path = merge_dir / f"{relative}.diff"
                _write_merge_artifact(
                    diff_path, unified_diff_text(relative, existing_text, raven_text)
                )
                diff_rel = diff_path.relative_to(destination).as_posix()

        instructions_path = merge_dir / f"{relative}.instructions.md"
        body = guided_merge_instructions(
            relative,
            suggestion,
            patch_rel,
            diff_rel,
            replaces_block=replaces_block,
            overlapping_headings=overlapping_headings,
        )
        _write_merge_artifact(instructions_path, body)
        written.append(instructions_path.relative_to(destination).as_posix())
        if patch_rel:
            written.append(patch_rel)
        if diff_rel:
            written.append(diff_rel)
    if written and gitignore:
        _ensure_merge_dir_gitignored(destination)
    return written


_MERGE_ARTIFACT_SUFFIXES = (".raven", ".diff", ".patch", ".instructions.md")


def pending_merge_paths(destination: Path) -> list[str]:
    """Destination-relative paths with guided-merge artifacts awaiting acceptance.

    Each merged file has exactly one ``<path>.instructions.md`` artifact, so the
    instruction files are the canonical record of what is still pending.
    """
    merge_dir = destination / MERGE_DIR
    if not merge_dir.is_dir():
        return []
    suffix = ".instructions.md"
    paths = [
        (Path(root) / name).relative_to(merge_dir).as_posix()[: -len(suffix)]
        for root, _dirs, names in os.walk(merge_dir, followlinks=False)
        for name in names
        if name.endswith(suffix) and not (Path(root) / name).is_symlink()
    ]
    return sorted(paths)


def _has_symlink_between(base: Path, target: Path) -> bool:
    """True if any directory strictly between ``base`` and ``target`` is a symlink."""
    return any(
        parent.is_symlink()
        for parent in target.parents
        if parent != base and base in parent.parents
    )


def remove_merge_artifacts(destination: Path, paths: list[str]) -> list[str]:
    """Delete the guided-merge artifacts for ``paths`` and prune empty dirs.

    Never follows a symlink: a link inside the merge dir cannot redirect deletion
    (#393). Callers refuse a symlinked ``.raven/merge`` itself before calling.
    """
    merge_dir = destination / MERGE_DIR
    removed: list[str] = []
    for relative in paths:
        for suffix in _MERGE_ARTIFACT_SUFFIXES:
            artifact = merge_dir / f"{relative}{suffix}"
            if _has_symlink_between(merge_dir, artifact):
                continue
            if artifact.exists() or artifact.is_symlink():
                artifact.unlink()
                removed.append(artifact.relative_to(destination).as_posix())
    if merge_dir.is_dir() and not merge_dir.is_symlink():
        for root, _dirs, _names in os.walk(merge_dir, topdown=False, followlinks=False):
            with suppress(OSError):
                Path(root).rmdir()
    return sorted(removed)
