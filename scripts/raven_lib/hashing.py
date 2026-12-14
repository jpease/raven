"""Content fingerprints for files and symlinks, used to detect drift and dedupe copies.

A symlink's "content" is its target string, not the bytes it resolves to, so a
symlink and a regular file can never fingerprint as equal even if their targets
happen to coincide byte-for-byte with a file's contents -- ``kind`` is always part
of the identity, not just the hash.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from .constants import KIND_FILE, KIND_SYMLINK
from .models import Fingerprint, TemplateEntry


def sha256_bytes(value: bytes) -> str:
    """Hex sha256 digest of raw bytes."""
    return hashlib.sha256(value).hexdigest()


def file_sha256(path: Path) -> str:
    """Hex sha256 digest of a file's contents, streamed in 1 MiB chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_text_bytes(data: bytes) -> bool:
    """Git's own binary heuristic: content with a NUL byte is binary, anything else text."""
    return b"\0" not in data


def fold_crlf(data: bytes) -> bytes:
    """``data`` with CRLF folded to LF when it is text; binary passes through exact."""
    if b"\r\n" in data and is_text_bytes(data):
        return data.replace(b"\r\n", b"\n")
    return data


def content_sha256_bytes(data: bytes) -> str:
    """Hex sha256 of ``data`` with CRLF folded to LF (text only), so a Windows checkout compares equal."""
    return sha256_bytes(fold_crlf(data))


def content_sha256(path: Path) -> str:
    """`content_sha256_bytes` of a file on disk."""
    return content_sha256_bytes(path.read_bytes())


def detect_eol(path: Path) -> bytes:
    """CRLF when the text file at ``path`` is wholly CRLF, else LF (as bytes).

    A missing, binary, symlinked or mixed-ending file reports LF, so callers
    only convert when the existing copy is unambiguously CRLF.
    """
    if path.is_symlink() or not path.is_file():
        return b"\n"
    data = path.read_bytes()
    if not is_text_bytes(data) or b"\r\n" not in data:
        return b"\n"
    return b"\r\n" if data.count(b"\n") == data.count(b"\r\n") else b"\n"


def apply_eol(data: bytes, eol: bytes) -> bytes:
    """Re-encode LF text ``data`` with ``eol`` line endings; shebang scripts and binary stay LF."""
    if eol == b"\n" or data.startswith(b"#!") or not is_text_bytes(data):
        return data
    return fold_crlf(data).replace(b"\n", eol)


def _symlink_fingerprint(target: str) -> Fingerprint:
    return Fingerprint(
        kind=KIND_SYMLINK,
        target=target,
        sha256=sha256_bytes(f"symlink:{target}".encode()),
    )


def entry_fingerprint(entry: TemplateEntry) -> Fingerprint:
    """Fingerprint a template entry as it would be copied: its symlink target or file hash."""
    if entry.rendered_content is not None:
        return Fingerprint(kind=KIND_FILE, sha256=content_sha256_bytes(entry.rendered_content))
    if entry.copy_as_symlink:
        return _symlink_fingerprint(os.readlink(entry.source))
    return Fingerprint(kind=KIND_FILE, sha256=content_sha256(entry.source))


def destination_fingerprint(path: Path) -> Fingerprint | None:
    """Fingerprint whatever is on disk at ``path``, or None if nothing is there."""
    if path.is_symlink():
        return _symlink_fingerprint(os.readlink(path))
    if path.is_file():
        return Fingerprint(kind=KIND_FILE, sha256=content_sha256(path))
    return None


def same_content(entry: TemplateEntry, target: Path) -> bool:
    """Whether ``target`` already holds the same content the template entry would install.

    Compares symlink targets directly rather than hashing, and hashes regular files with
    CRLF folded to LF (text only), so a Windows checkout of identical content matches.
    """
    if entry.rendered_content is not None:
        if target.is_symlink() or not target.is_file():
            return False
        return content_sha256_bytes(entry.rendered_content) == content_sha256(target)
    if entry.copy_as_symlink:
        return target.is_symlink() and os.readlink(target) == os.readlink(entry.source)
    if not target.is_file():
        return False
    return content_sha256(entry.source) == content_sha256(target)
