"""Classify manifest-tracked skills the current config no longer selects.

An orphan (see ``orphans.py``) means the template stopped shipping a file at
all. A *deactivated* skill is a different, narrower situation: the template
still ships the file -- it would appear in ``shipped_relatives`` -- but this
destination's ``.raven/config.toml`` no longer selects it for installation,
via either of two independent config-gated-skill axes: the platform gate
(``config.platform_excluded``) or the template gate
(``config.template_excluded``). Switching ``platform`` from ``"github"`` to
``"gitlab"`` is the canonical platform example: ``raven-github-issues`` is
still part of every template, it is just no longer the active choice for
this repository. Switching ``template`` away from ``"dotfiles"`` is the
template example: ``raven-dotfiles`` ships in every language tree (via the
``common/`` symlink), but is only selected for install when ``template ==
"dotfiles"``.

This module is deliberately its own classification path, not a variant of
``classify_orphans``: folding config-gated files into the orphan set would
make every config toggle look like a template removal, so a platform/template
typo or a transient config-read failure could delete user-visible files. The
only thing shared with ``orphans.py`` is the safety mechanism --
``unmodified_baseline`` -- that gates automatic removal; the shipped/orphan
sets themselves stay separate.

Scope is deliberately limited to these two finite, hardcoded gates, matching
issues #160 and #169: arbitrary ``config_excluded`` exclusions (component
toggles, ``exclude_paths`` globs) are not covered here, and folding them in
would let a much wider config change drive file removal -- see
``_config_gated`` below for the boundary this module holds against
``config_excluded``.
"""

from __future__ import annotations

from pathlib import Path

from .config import antigravity_component_excluded, platform_excluded, template_excluded
from .hashing import destination_fingerprint, same_content
from .manifest import parse_record
from .models import DeactivatedClassification, RavenConfig
from .orphans import _safe_relative, shipped_relatives, unmodified_baseline
from .template import entries_for_destination


def _platform_gated(relative: str, config: RavenConfig) -> bool:
    """Whether ``relative`` is currently excluded by the platform gate.

    Fires only when ``config.platform`` is an explicit value (including the
    explicit string ``"none"``); an unset platform (``None`` -- a config that
    predates ``[issue_tracker]``, a config missing ``platform``, or an absent
    config file entirely) must never drive deactivation, even though
    ``platform_excluded`` itself keeps treating unset like "none" for its own
    install-time purposes (#173).

    One of two axes ``_config_gated`` combines; see that function's docstring
    for the narrowness boundary this module holds against ``config.
    config_excluded``.
    """
    if config.platform is None:
        return False
    return platform_excluded(relative, config)


def _template_gated(relative: str, config: RavenConfig) -> bool:
    """Whether ``relative`` is currently excluded by the template gate.

    One of two axes ``_config_gated`` combines; see that function's docstring
    for the narrowness boundary this module holds against ``config.
    config_excluded``.
    """
    return template_excluded(relative, config)


def _antigravity_gated(relative: str, config: RavenConfig) -> bool:
    """Whether ``relative`` is an Antigravity adapter path currently disabled by config."""
    return antigravity_component_excluded(relative, config)


def _config_gated(relative: str, config: RavenConfig) -> bool:
    """Whether ``relative`` is currently excluded by the platform, template, or Antigravity gate.

    Deliberately narrower than ``config.config_excluded``: it covers only the
    two finite, hardcoded gated-skill dictionaries (``_platform_gated`` and
    ``_template_gated``) plus opt-in Antigravity components (``_antigravity_gated``),
    never arbitrary component toggles or arbitrary ``exclude_paths`` globs.
    Those match much wider path sets, so folding them in here would let a
    much wider config change drive file removal -- an ``exclude_paths`` edit
    or a component toggle would then start deleting files, which is a much
    larger and riskier behavior than gate-driven deactivation.
    """
    return (
        _platform_gated(relative, config)
        or _template_gated(relative, config)
        or _antigravity_gated(relative, config)
    )


def classify_deactivated(
    template: Path, destination: Path, manifest: dict, config: RavenConfig
) -> DeactivatedClassification:
    """Bucket manifest-tracked files the template still ships but this config no longer selects.

    The candidate set is the intersection of three things: manifest-tracked
    keys, still shipped by the template (``shipped_relatives``), and currently
    gated by config -- platform or template (``_config_gated``). This is the
    deliberate complement of the orphan set -- it is never derived by
    subtracting the shipped set from the tracked set, which is exactly the
    ``classify_orphans`` computation this function must not duplicate or feed
    into.

    Each candidate then goes through the same baseline-hash safety gate
    ``classify_orphans`` uses (via the shared ``unmodified_baseline``): an
    exact, non-customized match is safely removable by ``upgrade``; anything
    else -- a local edit, a customized baseline, a legacy record with no
    trustworthy ``sourceSha256``, or a baseline that is simply stale -- is
    reported and preserved, never deleted. Every preserved candidate is
    further, informationally, checked for *why* it failed the gate (#179):
    ``DeactivatedClassification.stale`` for a baseline that no longer matches
    disk but whose on-disk content still matches the *current* template
    source exactly (nothing was actually edited -- the recorded hash is just
    out of date), and ``.customized`` for a record that itself declares a
    customization. Both are subsets of ``preserved``, not replacements for
    it. An absent file only needs its stale manifest record pruned.

    Callers are trusted to have already validated ``config``: every call site
    in this codebase loads config through a path that reports and aborts on
    ``ConfigError`` before reaching here (``cli._load_config_or_report`` and
    ``doctor.build_doctor_findings`` both short-circuit on a config read
    failure), so a config that fails to parse never reaches this function and
    can never be misread as "everything is deactivated". A malformed
    ``manifest["files"]`` (not a dict) degrades to an empty classification
    rather than raising, matching ``classify_orphans``.
    """
    tracked = manifest.get("files", {})
    if not isinstance(tracked, dict):
        return DeactivatedClassification([], [], [], stale=[], customized=[])
    shipped = shipped_relatives(template, destination)
    candidates = sorted(key for key in tracked if key in shipped and _config_gated(key, config))
    # Policy-neutral, matching shipped_relatives' own derivation: a gated
    # path is excluded from entries_for_destination under the real config by
    # definition, so config=None is required here to resolve a TemplateEntry
    # for it at all (empty excludes for the same reason).
    entries = entries_for_destination(template, set(), None, destination)

    removable: list[str] = []
    preserved: list[str] = []
    absent: list[str] = []
    stale: list[str] = []
    customized: list[str] = []
    for relative in candidates:
        target = _safe_relative(destination, relative)
        if target is None:
            continue
        record = parse_record(tracked.get(relative))
        fingerprint = destination_fingerprint(target)
        if fingerprint is None:
            absent.append(relative)
        elif record is not None and unmodified_baseline(record, fingerprint):
            removable.append(relative)
        else:
            preserved.append(relative)
            # Precedence: an explicitly-recorded customization always wins
            # over an incidental content match -- the record's own intent is
            # trusted over a coincidence.
            if (
                record is not None
                and record.source_sha256 is not None
                and (record.installed_sha256 != record.source_sha256)
            ):
                customized.append(relative)
            else:
                entry = entries.get(relative)
                if entry is not None and same_content(entry, target):
                    stale.append(relative)
                # else: genuinely modified -- stays in `preserved` only.
    return DeactivatedClassification(
        removable, preserved, absent, stale=stale, customized=customized
    )
