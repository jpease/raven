"""Advisory `raven assess` findings over the instruction text a repository owner wrote.

Owner text is everything in `OWNER_GUIDANCE_FILES` outside Raven's managed
block. Two signals are deterministic enough to report: a long sentence stated
in more than one of those files, and a path or `just` recipe named in
backticks that the repository no longer has. Findings are warnings that never
change the exit code, and the files are only read.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath

from .blocks import find_raven_block
from .findings import Finding, Severity
from .gates import recipe_present
from .prose import parse_markdown, prose_lines, sentence_keys

#: Owner-written instruction files, repo-relative, in the order a repeat is attributed.
OWNER_GUIDANCE_FILES = (
    "AGENTS.md",
    "CLAUDE.md",
    "CLAUDE.local.md",
    ".claude/docs/raven-precedents.md",
)

_CATEGORY = "Owner guidance"
_FIX = "update or remove the reference"
_CODE_SPAN_RE = re.compile(r"`([^`\n]+)`")
_JUST_RECIPE_RE = re.compile(r"just\s+([A-Za-z_][A-Za-z0-9_-]*)(?:\s.*)?")
_JUST_ALIAS_RE = re.compile(r"^alias\s+([A-Za-z_][A-Za-z0-9_-]*)\s*:=", re.MULTILINE)
# Recipes pulled in by `import` or `mod` live in files this check does not follow.
_JUST_INCLUDE_RE = re.compile(r"^(?:import|mod)\b", re.MULTILINE)
_LOCATION_SUFFIX_RE = re.compile(r"(?::\d+)+$")
# Placeholders, globs, variables, URLs, and shell syntax mark a token as no path.
_NOT_A_PATH_RE = re.compile(r"[\s<>{}\[\]*?$~|;&=,()\"'\\:]")
_PATH_EXTENSIONS = frozenset(
    [
        ".cfg",
        ".go",
        ".ini",
        ".java",
        ".js",
        ".json",
        ".jsonc",
        ".kt",
        ".lock",
        ".md",
        ".mjs",
        ".py",
        ".rb",
        ".rs",
        ".sh",
        ".swift",
        ".toml",
        ".ts",
        ".txt",
        ".yaml",
        ".yml",
    ]
)
#: Directories too large or too generated to hold a file that guidance names.
_SKIPPED_DIRS = frozenset({".git", "node_modules", ".venv", "venv", "__pycache__", "target"})


def owner_guidance_findings(destination: Path) -> list[Finding]:
    """Repeated sentences and stale path or recipe references in owner-written guidance."""
    docs = _owner_docs(destination)
    return _repeat_findings(docs) + _stale_reference_findings(destination, docs)


def _owner_docs(destination: Path) -> list[tuple[str, str]]:
    """(repo-relative path, owner text) for each guidance file present.

    A `CLAUDE.md` symlinked to `AGENTS.md` is the same text, so it is read once.
    """
    docs: list[tuple[str, str]] = []
    seen: set[Path] = set()
    for rel in OWNER_GUIDANCE_FILES:
        path = destination / rel
        real = path.resolve()
        if not path.is_file() or real in seen:
            continue
        seen.add(real)
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        docs.append((rel, _owner_text(text)))
    return docs


def _owner_text(text: str) -> str:
    """Blank each managed block's lines, keeping line numbers, so Raven's text is not the owner's."""
    lines = text.splitlines()
    while (block := find_raven_block("\n".join(lines))) is not None:
        lines[block.start : block.end + 1] = [""] * (block.end - block.start + 1)
    return "\n".join(lines)


def _repeat_findings(docs: list[tuple[str, str]]) -> list[Finding]:
    """A sentence of eight or more words that an earlier guidance file already states."""
    first_seen: dict[str, str] = {}
    findings: list[Finding] = []
    for rel, text in docs:
        local: dict[str, int] = {}
        for line_no, key in sentence_keys(parse_markdown(text).texts):
            local.setdefault(key, line_no)
        for key, line_no in local.items():
            where = f"{rel}:{line_no}"
            if key not in first_seen:
                first_seen[key] = where
                continue
            preview = key if len(key) <= 60 else f"{key[:57]}..."
            findings.append(
                Finding(
                    id="assess.guidance.repeat",
                    severity=Severity.WARN,
                    category=_CATEGORY,
                    title="Owner guidance repeats a sentence",
                    detail=f"{where} repeats {first_seen[key]}: {preview!r}",
                    fix="keep the sentence in one file and remove the other copy",
                )
            )
    return findings


def _stale_reference_findings(destination: Path, docs: list[tuple[str, str]]) -> list[Finding]:
    """A backticked path or `just` recipe that the repository does not have."""
    has_recipe = _recipe_checker(destination)
    tree = _TreeNames(destination)
    missing: list[tuple[str, str]] = []
    findings: list[Finding] = []
    for rel, text in docs:
        for line_no, token in _code_spans(text):
            where = f"{rel}:{line_no}"
            recipe = _JUST_RECIPE_RE.fullmatch(token)
            if recipe is not None:
                if has_recipe is not None and not has_recipe(recipe.group(1)):
                    findings.append(_recipe_finding(where, recipe.group(1)))
                continue
            path = _path_token(token)
            if path is not None and _is_missing(destination, rel, path, tree):
                missing.append((where, path))
    ignored = _git_ignored(destination, sorted({path for _, path in missing}))
    findings.extend(_path_finding(where, path) for where, path in missing if path not in ignored)
    return findings


def _code_spans(text: str) -> Iterator[tuple[int, str]]:
    """(line_no, token) for each inline code span outside fenced blocks."""
    for line_no, line in prose_lines(text.splitlines()):
        for match in _CODE_SPAN_RE.finditer(line):
            yield line_no, match.group(1).strip()


def _recipe_checker(destination: Path) -> Callable[[str], bool] | None:
    """Whether the justfile declares a recipe; None when there is no justfile to judge by."""
    try:
        text = (destination / "justfile").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    if _JUST_INCLUDE_RE.search(text):
        return None
    aliases = set(_JUST_ALIAS_RE.findall(text))
    return lambda recipe: recipe in aliases or recipe_present(text, recipe)


def _path_token(token: str) -> str | None:
    """The repo path a token names, or None when it does not look like one.

    A path holds a slash or ends in a known file extension. A trailing slash
    names a directory, often one a rule says to create, so it is left alone.
    A bare name counts only as Markdown: a bare `ruff.toml` or `Cargo.toml`
    usually names a tool's config file in general.
    """
    if token.startswith(("/", "-", "@")):
        return None
    path = _LOCATION_SUFFIX_RE.sub("", token.split("#", 1)[0]).removeprefix("./")
    if not path or path.endswith("/") or _NOT_A_PATH_RE.search(path):
        return None
    parts = PurePosixPath(path)
    if ".." in parts.parts:
        return None
    if "/" not in path and parts.suffix.lower() != ".md":
        return None
    return path


def _is_missing(destination: Path, rel: str, path: str, tree: _TreeNames) -> bool:
    """True when the repository has no such path, read from its root or from the naming file.

    A bare file name may live anywhere in the tree. A slash path with no known
    extension counts only when its parent exists, which keeps `owner/repo`
    slugs and `read/write` pairs out.
    """
    if "/" not in path:
        return not (destination / path).exists() and path not in tree
    candidates = [destination / path, (destination / rel).parent / path]
    if any(candidate.exists() for candidate in candidates):
        return False
    if PurePosixPath(path).suffix.lower() in _PATH_EXTENSIONS:
        return True
    return any(candidate.parent.is_dir() for candidate in candidates)


class _TreeNames:
    """File names anywhere under the repository, collected on first lookup."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._names: set[str] | None = None

    def __contains__(self, name: str) -> bool:
        if self._names is None:
            self._names = set()
            for _dirpath, dirnames, filenames in os.walk(self._root):
                dirnames[:] = [d for d in dirnames if d not in _SKIPPED_DIRS]
                self._names.update(filenames)
        return name in self._names


def _git_ignored(destination: Path, paths: list[str]) -> set[str]:
    """The paths git ignores: a local file such as `CLAUDE.local.md` may be absent from a clone."""
    if not paths:
        return set()
    try:
        result = subprocess.run(
            ["git", "-C", str(destination), "check-ignore", "--stdin"],
            input="".join(f"{path}\n" for path in paths),
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return set()
    return set(result.stdout.splitlines()) if result.returncode == 0 else set()


def _path_finding(where: str, path: str) -> Finding:
    return Finding(
        id="assess.guidance.path",
        severity=Severity.WARN,
        category=_CATEGORY,
        title="Owner guidance names a missing path",
        detail=f"{where} names `{path}`, which is not in the repository",
        fix=_FIX,
    )


def _recipe_finding(where: str, recipe: str) -> Finding:
    return Finding(
        id="assess.guidance.recipe",
        severity=Severity.WARN,
        category=_CATEGORY,
        title="Owner guidance names a missing recipe",
        detail=f"{where} names `just {recipe}`, which justfile does not declare",
        fix=_FIX,
    )
