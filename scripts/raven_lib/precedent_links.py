"""Advisory `raven assess` findings for links between precedent entries and code.

A precedent entry may carry a `Location` field naming the repo-relative path
(optionally `path:symbol`) it protects, and code may carry a
`raven-precedent: <entry-slug>` marker naming the entry. This reports a
`Location` path that no longer exists and a committed marker whose slug names
no entry. The pre-commit side lives in the shipped
`.raven/git-hooks/lib/check-precedent-links.py`; the slug rule and marker
pattern are copied here, since destination code is never imported, and
`tests/test_precedent_links.py` pins the copies together.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .findings import Finding, Severity
from .git_hooks import clean_git_env

PRECEDENT_LOG = ".claude/docs/raven-precedents.md"
MARKER_RE = re.compile(r"raven-precedent:\s*([a-z0-9][a-z0-9-]*)")
_HEADING_RE = re.compile(r"^###\s+(.+?)\s*#*\s*$")
_SECTION_RE = re.compile(r"^#{1,2}\s")
_LOCATION_RE = re.compile(r"^\s*[-*]\s+(?:\*\*)?Location(?:\*\*)?\s*:\s*(.+?)\s*$")
_CATEGORY = "Precedent links"


@dataclass
class PrecedentEntry:
    """One `### ` entry of the precedent log and its optional `Location` values."""

    name: str
    slug: str
    locations: list[str] = field(default_factory=list)


def entry_slug(heading: str) -> str:
    """Slug for a `### ` heading: lowercase, non-alphanumeric runs become one hyphen."""
    return re.sub(r"[^a-z0-9]+", "-", heading.lower()).strip("-")


def parse_entries(log_text: str) -> list[PrecedentEntry]:
    """Entries of a precedent log; an entry without `Location` has an empty list."""
    entries: list[PrecedentEntry] = []
    current: PrecedentEntry | None = None
    for line in log_text.splitlines():
        heading = _HEADING_RE.match(line)
        if heading:
            name = heading.group(1)
            current = PrecedentEntry(name=name, slug=entry_slug(name))
            entries.append(current)
            continue
        if _SECTION_RE.match(line):
            current = None
            continue
        location = _LOCATION_RE.match(line)
        if current is not None and location:
            current.locations.append(location.group(1).strip("`"))
    return entries


def location_path(value: str) -> str:
    """The path part of a `path` or `path:symbol` Location value."""
    return value.split(":", 1)[0].strip()


def _committed_markers(destination: Path) -> list[tuple[str, str]]:
    """(path:line, slug) for each marker in tracked files, via `git grep`."""
    result = subprocess.run(
        ["git", "-C", str(destination), "grep", "-n", "-I", "-e", "raven-precedent:"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=clean_git_env(),
    )
    found = []
    for line in result.stdout.splitlines():
        path, _, rest = line.partition(":")
        if path == PRECEDENT_LOG:
            continue
        lineno, _, content = rest.partition(":")
        found.extend((f"{path}:{lineno}", slug) for slug in MARKER_RE.findall(content))
    return found


def precedent_link_findings(destination: Path) -> list[Finding]:
    """Report stale `Location` fields and dangling committed markers; silent with no log."""
    log_path = destination / PRECEDENT_LOG
    if not log_path.is_file():
        return []
    entries = parse_entries(log_path.read_text(encoding="utf-8", errors="replace"))
    slugs = {entry.slug for entry in entries}
    findings = [
        Finding(
            id="assess.precedents.stale_location",
            severity=Severity.WARN,
            category=_CATEGORY,
            title=f"precedent `{entry.name}` names a missing Location",
            detail=f"{location} does not exist",
            fix="update the entry's Location, or ask the owner to retire the entry",
        )
        for entry in entries
        for location in entry.locations
        if not (destination / location_path(location)).exists()
    ]
    markers = _committed_markers(destination)
    findings.extend(
        Finding(
            id="assess.precedents.dangling_marker",
            severity=Severity.WARN,
            category=_CATEGORY,
            title=f"marker names no precedent entry: {slug}",
            detail=f"{where} references `{slug}`, which matches no `### ` heading in {PRECEDENT_LOG}",
            fix="correct the slug, or ask the owner to record the precedent",
        )
        for where, slug in markers
        if slug not in slugs
    )
    if not findings and (markers or any(entry.locations for entry in entries)):
        findings.append(
            Finding(
                id="assess.precedents.links",
                severity=Severity.OK,
                category=_CATEGORY,
                title="precedent links resolve",
                detail="every Location exists and every marker names an entry",
            )
        )
    return findings
