"""Markdown prose shape and sentence keys, shared by `check-prose.py` and `raven assess`.

`parse_markdown` splits a file into paragraphs and heading sections, and
`sentence_keys` normalizes each long sentence so a restated rule matches
across punctuation, case, and inline code.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field

#: A repeated sentence shorter than this is a stock phrase, not a restated rule.
REPEAT_MIN_WORDS = 8

_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)")
_LIST_ITEM_RE = re.compile(r"^\s*([-*+]|\d+[.)])\s+")
_QUOTE_RE = re.compile(r"^\s*(>\s?)+")
_RULE_RE = re.compile(r"[-*_]{3,}")
INLINE_CODE_RE = re.compile(r"`[^`]*`")
URL_LINK_RE = re.compile(r"\[[^\]]*\]\(https?://[^)]*\)")
_CONTRAST_RE = re.compile(r"[^\s,], not \S")
ISSUE_REF_RE = re.compile(r"(?<![\w&/#])#\d+\b|\b[Ii]ssues? #?\d+\b")
_WORD_RE = re.compile(r"\S+")
# Hyphen guards keep a description like `MUST-style` from counting as shouting.
_EMPHASIS_RE = re.compile(
    r"(?<![\w-])(MUST|NEVER|ALWAYS|IMPORTANT|CRITICAL|REQUIRED|SHALL|DO NOT)(?![\w-])"
)
_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+")
_NON_WORD_RE = re.compile(r"[^\w\s]")


@dataclass
class Section:
    """Text under one heading, up to the next heading of any level."""

    title: str
    line: int
    level: int
    words: int = 0
    contrasts: list[int] = field(default_factory=list)


@dataclass
class MarkdownShape:
    """What the budgets measure in one Markdown file."""

    paragraphs: list[tuple[list[int], int]] = field(default_factory=list)
    sections: list[Section] = field(default_factory=list)
    words: int = 0
    issue_refs: list[tuple[int, str]] = field(default_factory=list)
    emphasis: list[tuple[int, str]] = field(default_factory=list)
    #: (first line, paragraph text with inline code masked) for repeat detection.
    texts: list[tuple[int, str]] = field(default_factory=list)


def prose_lines(lines: list[str]) -> Iterator[tuple[int, str]]:
    """(line_no, text) for lines outside fences and YAML front matter."""
    in_fence = False
    in_front_matter = bool(lines) and lines[0].strip() == "---"
    for line_no, line in enumerate(lines, start=1):
        if in_front_matter:
            if line_no > 1 and line.strip() == "---":
                in_front_matter = False
            continue
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if not in_fence:
            yield line_no, line


def parse_markdown(text: str) -> MarkdownShape:
    """Split prose into paragraphs (a list item is its own) and heading sections."""
    shape = MarkdownShape()
    section = Section(title="(top)", line=1, level=0)
    shape.sections.append(section)
    block_lines: list[int] = []
    block_words = 0
    block_text: list[str] = []

    def flush() -> None:
        nonlocal block_lines, block_words, block_text
        if block_lines:
            shape.paragraphs.append((block_lines, block_words))
            shape.texts.append((block_lines[0], " ".join(block_text)))
        block_lines, block_words, block_text = [], 0, []

    for line_no, raw in prose_lines(text.splitlines()):
        line = _QUOTE_RE.sub("", raw)
        stripped = line.strip()
        words = len(_WORD_RE.findall(stripped))
        shape.words += words
        heading = _HEADING_RE.match(stripped)
        if heading:
            flush()
            section = Section(heading.group(2).strip(), line_no, len(heading.group(1)))
            shape.sections.append(section)
            continue
        section.words += words
        code_free = INLINE_CODE_RE.sub("`x`", stripped)
        section.contrasts.extend(line_no for _ in _CONTRAST_RE.finditer(code_free))
        unlinked = URL_LINK_RE.sub("", code_free)
        shape.issue_refs.extend((line_no, m.group(0)) for m in ISSUE_REF_RE.finditer(unlinked))
        shape.emphasis.extend((line_no, m.group(0)) for m in _EMPHASIS_RE.finditer(unlinked))
        if not stripped or stripped.startswith(("|", "<")) or _RULE_RE.fullmatch(stripped):
            flush()
            continue
        if _LIST_ITEM_RE.match(line):
            flush()
        block_lines.append(line_no)
        block_words += words
        block_text.append(_LIST_ITEM_RE.sub("", code_free))
    flush()
    return shape


def sentence_keys(texts: list[tuple[int, str]]) -> Iterator[tuple[int, str]]:
    """(first line of paragraph, normalized sentence) for each sentence of REPEAT_MIN_WORDS+ words."""
    for line_no, text in texts:
        for sentence in _SENTENCE_END_RE.split(text):
            key = " ".join(_NON_WORD_RE.sub("", sentence).lower().split())
            if len(key.split()) >= REPEAT_MIN_WORDS:
                yield line_no, key
