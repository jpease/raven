"""The ``raven`` argparse CLI: command dispatch, plus the write-gated `_run` preflight.

Every mutating command (`cmd_install`, `cmd_upgrade`, `cmd_accept`) routes
through `_run` or an equivalent preflight that checks path collisions and
file-adoption conflicts *before* writing, so a rejected request changes
nothing on disk -- see `_build_run_plan`'s docstring for the pure/impure split
this module leans on throughout.
"""

from __future__ import annotations

import argparse
import platform
import sys
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from .apply import (
    adoption_needed,
    classify,
    find_path_collisions,
    find_state_symlink_collisions,
    pending_skill_mirror_paths,
    prompt_for_adoption,
    prompt_for_template_switch,
)
from .assess import build_assess_findings
from .blocks import duplicate_block_files, pending_merge_paths, remove_merge_artifacts
from .config import (
    DOTTED_GEMINI_WARNING,
    ConfigError,
    _update_config_platform,
    component_disabled,
    default_config_text,
    gemini_section_form,
    load_config,
    migrate_gemini_config,
    platform_excluded,
    sync_config_sections,
    template_excluded,
    update_config_optional_mcp,
)
from .constants import (
    ADOPTABLE_BY_PATH,
    ADOPTABLE_FILES,
    ADOPTABLE_PATHS,
    CONFIG_PATH,
    DEFAULT_EXCLUDES,
    MANIFEST_PATH,
    MERGE_DIR,
    MERGE_ONLY_WRITE_PATHS,
    NON_TEMPLATE_DIRS,
    REPO_ROOT,
    SKILLS_COMPAT_PATH,
    STARTER_TOOL_CONFIG_PATHS,
    SYMLINK_CHECKOUT_FIX,
    VALID_PLATFORMS,
    _any_exists,
)
from .deactivated import classify_deactivated
from .doctor import build_doctor_findings, missing_gate_tools
from .findings import exit_code
from .fleet import (
    build_fleet_findings,
    register,
    registry_path,
    stale_paths,
    update_registry,
)
from .git_hooks import (
    detect_hook_manager,
    git_hooks_dir,
    hook_manager_guidance,
    install_git_hooks,
    wire_hook_manager,
)
from .manifest import load_manifest, refuse_unusable_manifest, update_manifest
from .models import ApplyPlan, Classification, RavenConfig, TemplateEntry
from .optional_mcp import OptionalMcpDecision, decide_optional_mcp, unknown_names
from .orphans import classify_orphans, shipped_relatives
from .plan import (
    adoption_conflict,
    apply_plan,
    build_apply_plan,
    normalize_override,
    print_apply_summary,
    print_dry_run_plan,
    print_section,
)
from .render import optional_mcp_catalog
from .report import render_human, render_json, supports_unicode_marks
from .template import (
    broken_template_symlinks,
    entries_for_destination,
    installed_starter_entry,
    iter_template_entries,
)
from .tracking import untracked_merge_only_paths


def list_language_templates() -> list[str]:
    """Top-level directories in the Raven repo that are installable language templates."""
    return sorted(
        d.name
        for d in REPO_ROOT.iterdir()
        if d.is_dir() and not d.name.startswith(".") and d.name not in NON_TEMPLATE_DIRS
    )


def swift_install_note() -> list[str]:
    """Post-install guidance for the swift template.

    The swift justfile resolves the Xcode scheme at build/test time, so there is
    no placeholder to edit and no XcodeGen assumption. This raises that up
    front -- and reassures the common case of installing Raven before the Xcode
    app exists, where the gate skips cleanly rather than failing at push time.
    """
    return [
        (
            "The scheme is auto-detected -- nothing to edit: $SCHEME override, else an "
            "XcodeGen project.yml name:, else the first scheme from `xcodebuild -list`."
        ),
        "Override for one run with SCHEME=<name>, e.g. `SCHEME=MyApp just build`.",
        (
            "No Package.swift or .xcodeproj yet? `just build`/`test` skip cleanly, so "
            "your first commit and push still pass before the app is generated."
        ),
    ]


def select_language_interactively() -> str:
    """Prompt the user to pick a language template from a numbered list; exits 2 non-interactively."""
    if not sys.stdin.isatty():
        print(
            "error: language required; pass it as an argument (e.g. raven install python)",
            file=sys.stderr,
        )
        sys.exit(2)
    languages = list_language_templates()
    if not languages:
        print("error: no language templates found in Raven repo", file=sys.stderr)
        sys.exit(2)
    print("Available language templates:")
    for i, lang in enumerate(languages, 1):
        print(f"  {i}. {lang}")
    while True:
        try:
            raw = input("Select language: ").strip()
        except EOFError:
            print(
                "error: language required; pass it as an argument (e.g. raven install python)",
                file=sys.stderr,
            )
            sys.exit(2)
        try:
            idx = int(raw) - 1
            if 0 <= idx < len(languages):
                return languages[idx]
        except ValueError:
            pass
        print(f"  Enter a number between 1 and {len(languages)}.")


def _parse_install_language(items: list[str]) -> tuple[str | None, list[str]]:
    if not items:
        return None, []
    first = items[0]
    if first in list_language_templates():
        return first, items[1:]
    return None, items


def _load_config_or_report(destination: Path) -> RavenConfig | None:
    """Load config, reporting a malformed file as an error instead of raising."""
    try:
        return load_config(destination)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return None


def _config_template_or_report(destination: Path, config: RavenConfig) -> str | None:
    """Template name from an existing config, or None (after reporting) if absent or invalid.

    A present config that yields no template (a missing ``template`` line or an
    unreadable file) must not silently fall back to the first language template.
    Nor may a *present* but invalid value (an empty string, or a real,
    non-template subdirectory of the Raven checkout such as "common" or
    "scripts") pass through unchecked -- ``REPO_ROOT / ""`` resolves to
    ``REPO_ROOT`` itself, and every ``NON_TEMPLATE_DIRS`` entry is a real
    directory, so a bare ``is_dir()`` check downstream would accept either and
    plan to copy it wholesale (#174). This is the shared chokepoint every
    existing-config CLI path (`cmd_install`, `cmd_upgrade`, `cmd_accept`) uses
    to resolve ``template_name``, so validating here covers all three.
    """
    if config.template is None:
        print(
            f"error: {destination / CONFIG_PATH} does not configure a template; "
            "set a valid `template` value or re-run `raven install <language>`.",
            file=sys.stderr,
        )
        return None
    if config.template not in list_language_templates():
        print(
            f"error: {destination / CONFIG_PATH} configures unknown language "
            f"template {config.template!r}; set a valid `template` value or "
            "re-run `raven install <language>`.",
            file=sys.stderr,
        )
        return None
    return config.template


def _planned_write_paths(plan: ApplyPlan) -> list[str]:
    """Destination-relative paths a live apply of ``plan`` would create or write."""
    paths: set[str] = set(plan.will_copy) | set(plan.will_upgrade) | set(plan.requested_overrides)
    paths.add(CONFIG_PATH.as_posix())
    paths.add(MANIFEST_PATH.as_posix())
    paths.update((MERGE_DIR / relative).as_posix() for relative in plan.guided_merge_paths)
    paths.update(plan.adopt_paths)
    return sorted(paths)


def _print_hook_manager_notice(destination: Path, wire_hooks: bool = False) -> None:
    """Report that `.raven/git-hooks/` is inert, when a hook manager owns the hooks dir.

    Printed on dry runs as well as live ones. A dry run lists the vendored hook
    scripts among the files it would write, so without this the preview reads
    as though those files would take effect -- which is exactly the question a
    reader weighing a hook fix is trying to answer.

    ``wire_hooks`` acts on the guidance instead of only printing it (never on
    a dry run, which writes nothing). Only husky has a file to append to; the
    rest still get the notice, so asking to wire an unsupported manager
    reports rather than silently doing nothing.
    """
    manager = detect_hook_manager(destination)
    if manager is None:
        return
    wired = wire_hook_manager(destination, manager) if wire_hooks else []
    if wired:
        print()
        print_section("Wired Raven's gate into the hook manager's hooks:", wired)
        return
    print()
    print_section(
        f"Hook manager detected ({manager}) -- Raven's git hooks are not active:",
        [hook_manager_guidance(manager)],
    )


def invalid_overrides(entries: dict[str, TemplateEntry], requested: list[str]) -> list[str]:
    """Requested override paths that aren't included files in the selected template."""
    return [path for path in requested if path not in entries]


def _adoption_decision(
    *, needed: bool, conflict: bool, requested: bool
) -> Literal["skip", "auto", "prompt"]:
    """Whether to skip one file's adoption, auto-adopt it, or ask the user.

    "auto" when `--adopt` named the path (or `all`); "prompt" when adoption is
    needed and conflicts with the plan but wasn't pre-authorized; "skip"
    otherwise.
    """
    if not (needed and conflict):
        return "skip"
    return "auto" if requested else "prompt"


def _normalize_adopt_requests(requested: list[str]) -> tuple[list[str], list[str]]:
    """Split raw ``--adopt`` values into (requested adoptable paths, unrecognized values).

    ``all`` expands to every adoptable path; a path is normalized the same way
    an override path is (``./`` prefix, backslashes), so the two flags accept
    the same spellings for the same file. An unrecognized value is returned
    rather than ignored: silently dropping it would leave the user believing
    they consented to an adoption that never happened.
    """
    resolved: set[str] = set()
    invalid: list[str] = []
    for raw in requested:
        value = normalize_override(raw)
        if value == "all":
            resolved.update(ADOPTABLE_PATHS)
        elif value in ADOPTABLE_BY_PATH:
            resolved.add(value)
        elif value:
            invalid.append(value)
    return sorted(resolved), invalid


def _resolve_adoptions(
    destination: Path,
    classification: Classification,
    entries: dict[str, TemplateEntry],
    requested_overrides_norm: list[str],
    adopt_requested_norm: list[str],
    *,
    dry_run: bool,
    prompt_adoption: bool,
) -> list[str]:
    """Which adoptable files this run takes over, by flag or by interactive consent.

    A file is only ever a candidate when it is unresolved *and* in this
    template: ``--adopt all`` in a repo whose config turns the Claude
    settings off adopts nothing there, because `.claude/settings.json` is
    not an entry at all.

    Whether "unresolved" is answered by the classification bucket or by a
    filesystem probe depends on the adoptable's kind -- see `AdoptableFile`.
    A dry run never prompts: it must not block on stdin.
    """
    requested = set(adopt_requested_norm)
    adopt_paths: list[str] = []
    for adoptable in ADOPTABLE_FILES:
        if adoptable.path not in entries:
            continue
        if adoptable.kind == "config":
            needed = adoptable.path in classification.needs_adoption
        else:
            needed = adoption_needed(destination, entries, adoptable)
        conflict = needed and adoption_conflict(classification, requested_overrides_norm, adoptable)
        decision = _adoption_decision(
            needed=needed, conflict=conflict, requested=adoptable.path in requested
        )
        if decision == "auto" or (
            decision == "prompt"
            and not dry_run
            and prompt_adoption
            and prompt_for_adoption(destination, adoptable)
        ):
            adopt_paths.append(adoptable.path)
    return adopt_paths


def _template_switch_decision(
    *, prior_template: object, template_name: str, requested: bool
) -> Literal["skip", "auto", "prompt"]:
    """Whether this run switches language templates, and if so how it was authorized.

    ``prior_template`` is ``manifest["template"]`` -- the template the last
    successful apply used -- so it is typed ``object``: the manifest is
    untrusted JSON and may hold anything, or (fresh install, missing manifest,
    a manifest predating the field) nothing at all. A missing, empty, or
    non-string prior template is never a switch: there is no earlier template
    to differ from.

    "auto" when --confirm-template-switch pre-authorized it; "prompt" when a
    real switch was detected but not authorized; "skip" otherwise (#175).
    """
    if not isinstance(prior_template, str) or not prior_template:
        return "skip"
    if prior_template == template_name:
        return "skip"
    return "auto" if requested else "prompt"


@dataclass
class RunPlan:
    """A computed `ApplyPlan` plus every precondition `_run` must check before writing."""

    plan: ApplyPlan
    collisions: list[str]
    state_symlinks: list[str]
    #: Adoptable paths whose ``.bak`` destination is already occupied, so
    #: adopting them would silently discard whatever that backup holds.
    backup_conflicts: list[str]


def _build_run_plan(
    destination: Path,
    classification: Classification,
    requested_overrides_norm: list[str],
    existing_overrides: set[str],
    adopt_paths: list[str] | None = None,
    config: RavenConfig | None = None,
) -> RunPlan:
    """Compute the apply plan and every precondition `_run` must check before writing.

    Pure given the destination's on-disk state: no printing, no prompting, no
    writes. `_run` renders the result and decides whether to proceed.
    """
    plan = build_apply_plan(
        classification,
        requested_overrides_norm,
        existing_overrides,
        adopt_paths=adopt_paths,
    )
    write_paths = _planned_write_paths(plan)
    if config is None or not component_disabled(SKILLS_COMPAT_PATH, config):
        # Project-skill mirror copies are unplanned writes; guard their
        # ancestors (a symlinked `.claude/skills/<name>`) like any other (#392).
        write_paths += pending_skill_mirror_paths(destination)
    # Guided-merge artifacts land under .raven/merge; a symlinked merge dir is
    # refused like any other symlinked ancestor (#393).
    write_paths.append((MERGE_DIR / "x").as_posix())
    collisions = find_path_collisions(destination, write_paths)
    state_symlinks = find_state_symlink_collisions(
        destination,
        [CONFIG_PATH.as_posix(), MANIFEST_PATH.as_posix(), *MERGE_ONLY_WRITE_PATHS],
    )
    backup_conflicts = [
        path
        for path in plan.adopt_paths
        if _any_exists(destination / ADOPTABLE_BY_PATH[path].backup_path)
    ]
    return RunPlan(plan, collisions, state_symlinks, backup_conflicts)


def _symlink_checkout_refusal() -> int | None:
    """Exit code 2 if this Raven checkout flattened its template symlinks, else None.

    Raven does not support a checkout made without symlink support: every
    affected path is a regular file whose content is the symlink target text, so
    reading template content at all would install placeholder strings in place
    of real files -- including two Codex security hooks, which would then fail
    open (#177). Every command that reads template content calls this first, and
    refuses identically for dry runs and live runs.
    """
    broken = broken_template_symlinks(REPO_ROOT / "common")
    if not broken:
        return None
    print(
        "error: this Raven checkout did not preserve symlinks. The paths below are "
        "regular files containing their symlink target text, not the files Raven "
        "installs. Nothing was written:",
        file=sys.stderr,
    )
    for relative in broken:
        print(f"  common/{relative}", file=sys.stderr)
    print(f"Fix: {SYMLINK_CHECKOUT_FIX}", file=sys.stderr)
    return 2


def _run(
    destination: Path,
    config: RavenConfig,
    template_name: str,
    include_readme: bool,
    dry_run: bool,
    requested_overrides: list[str],
    adopt_requested: list[str] | None = None,
    prompt_adoption: bool = True,
    confirm_template_switch_requested: bool = False,
    prompt_template_switch: bool = True,
    platform_override: str | None = None,
    write_config: Callable[[], int] | None = None,
    wire_hooks: bool = False,
) -> int:
    """Validate, then apply or preview, a template installation/upgrade.

    ``config`` must already be validated by the caller (via
    ``_load_config_or_report``). Both callers, ``cmd_install`` and
    ``cmd_upgrade``, validate before calling in, so this takes the validated
    result rather than re-reading it, which could fail on a config that
    became malformed in between.
    """
    rc = refuse_unusable_manifest(destination)
    if rc is not None:
        return rc
    if platform_override is not None:
        # The effective config reflects the requested platform's skill gating
        # for both dry-run previews and the live plan; the durable write happens
        # only after validation passes (see write_config below).
        config = replace(config, platform=platform_override)
    # Fresh installs have config.template=None until after _create_config writes it.
    # Apply the template being installed so template-gated skills are correctly
    # included or excluded in both dry-run and live runs.
    config = replace(config, template=config.template or template_name)
    template = REPO_ROOT / template_name
    excludes = set() if include_readme else DEFAULT_EXCLUDES

    # A bare `template.is_dir()` check would accept "" (REPO_ROOT / "" ==
    # REPO_ROOT) and any real NON_TEMPLATE_DIRS entry ("common", "scripts",
    # ...), planning to copy the whole Raven checkout (#174). Checking
    # membership in list_language_templates() instead is the second line of
    # defence: existing-config callers already validate via
    # _config_template_or_report, but _run must not rely solely on that.
    if template_name not in list_language_templates():
        print(f"Unknown language template: {template_name}", file=sys.stderr)
        return 2

    duplicates = duplicate_block_files(destination)
    if duplicates:
        for relative, lines in duplicates.items():
            print(
                f"error: {relative} has more than one RAVEN managed block "
                f"(marker lines {', '.join(map(str, lines))}); Raven will not update either. "
                "Delete the stale block by hand, then re-run.",
                file=sys.stderr,
            )
        return 2

    # Before the first read of template content: a flattened checkout would
    # otherwise be copied through as placeholder text (#177).
    rc = _symlink_checkout_refusal()
    if rc is not None:
        return rc

    requested_overrides_norm = sorted(
        {n for path in requested_overrides if (n := normalize_override(path))}
    )
    entries = entries_for_destination(template, excludes, config, destination)
    invalid = invalid_overrides(entries, requested_overrides_norm)
    if invalid:
        print(
            "Invalid override path(s); each override must be an included file in the selected template:",
            file=sys.stderr,
        )
        for path in invalid:
            print(f"  {path}", file=sys.stderr)
        return 2

    adopt_requested_norm, invalid_adopt = _normalize_adopt_requests(adopt_requested or [])
    if invalid_adopt:
        print(
            "Invalid --adopt path(s); Raven can only adopt the files it owns wholesale:",
            file=sys.stderr,
        )
        for path in invalid_adopt:
            print(f"  {path}", file=sys.stderr)
        print(f"Adoptable: {', '.join(ADOPTABLE_PATHS)}, or `all`.", file=sys.stderr)
        return 2

    manifest = load_manifest(destination)

    # A template switch turns every file the new template does not ship into an
    # orphan, so the orphan set is a language-switch artifact rather than a
    # template removal -- a different decision with a different safe default
    # (#175). Refuse before classifying or printing anything, the same way the
    # preflight checks above refuse, so dry-run and live behave identically and
    # a dry run never blocks on stdin.
    prior_template = manifest.get("template")
    switch_decision = _template_switch_decision(
        prior_template=prior_template,
        template_name=template_name,
        requested=confirm_template_switch_requested,
    )
    if switch_decision == "prompt":
        confirmed = False
        if not dry_run and prompt_template_switch:
            confirmed = prompt_for_template_switch(str(prior_template), template_name)
        if not confirmed:
            print(
                f"error: {destination / CONFIG_PATH} selects template '{template_name}', but "
                f"'{prior_template}' was applied here last. Switching templates can remove "
                "Raven-managed files the new template no longer ships. Nothing was written; "
                "re-run with --confirm-template-switch to proceed.",
                file=sys.stderr,
            )
            return 2

    classification = classify(
        template, destination, excludes, config, manifest=manifest, entries=entries
    )
    orphans = classify_orphans(template, destination, manifest)
    deactivated = classify_deactivated(template, destination, manifest, config)
    existing_overrides = {p for p in requested_overrides_norm if _any_exists(destination / p)}
    adopt_paths = _resolve_adoptions(
        destination,
        classification,
        entries,
        requested_overrides_norm,
        adopt_requested_norm,
        dry_run=dry_run,
        prompt_adoption=prompt_adoption,
    )

    # Preflight the whole write set before printing the plan or touching the
    # destination, so a path collision fails the same way for dry-run and live
    # and never leaves a partial install behind.
    run_plan = _build_run_plan(
        destination,
        classification,
        requested_overrides_norm,
        existing_overrides,
        adopt_paths,
        config,
    )
    plan = run_plan.plan
    collisions = run_plan.collisions
    if collisions:
        print(
            "error: existing paths block directories Raven must create; nothing was written:",
            file=sys.stderr,
        )
        for path in collisions:
            reason = (
                "is a symlink; writes would escape the destination"
                if (destination / path).is_symlink()
                else "exists but is not a directory"
            )
            print(f"  {path} ({reason})", file=sys.stderr)
        return 2

    # The ancestor check above only inspects directories, so a symlinked final
    # state file (with .raven a real directory) slips past it and would route the
    # config/manifest write through the link to a file outside the destination.
    # Reject those before printing the plan, so dry-run and live fail identically.
    state_symlinks = run_plan.state_symlinks
    if state_symlinks:
        print(
            "error: Raven state files are symlinks; writes would escape the "
            "destination. Nothing was written:",
            file=sys.stderr,
        )
        for path in state_symlinks:
            print(
                f"  {path} (is a symlink; refusing to write Raven state through it)",
                file=sys.stderr,
            )
        return 2

    print(f"Template: {template}")
    print(f"Destination: {destination}")
    print(f"Config: {destination / CONFIG_PATH}")
    print()

    if dry_run:
        rc = print_dry_run_plan(destination, classification, entries, plan, orphans, deactivated)
        _print_hook_manager_notice(destination)
        return rc

    # Validation has passed. Reject a doomed adoption before any durable
    # write, then write configuration only once the request is known good, so
    # a rejected install leaves config and managed files unchanged.
    if run_plan.backup_conflicts:
        for path in run_plan.backup_conflicts:
            print(
                f"error: {ADOPTABLE_BY_PATH[path].backup_path} already exists; "
                f"remove it before adopting {path}.",
                file=sys.stderr,
            )
        return 2

    if write_config is not None:
        try:
            rc = write_config()
        except ConfigError as exc:
            print(f"error: {exc}; the config file is unchanged.", file=sys.stderr)
            return 2
        if rc != 0:
            return rc

    (
        rc,
        adopted,
        merge_artifacts,
        removed_orphans,
        removed_deactivated,
    ) = apply_plan(
        destination,
        template_name,
        template,
        excludes,
        config,
        manifest,
        entries,
        plan,
        orphans,
        deactivated,
    )
    if rc != 0:
        return rc

    git_hooks_installed = install_git_hooks(destination)

    # #179: `deactivated.preserved` is the full aggregate (genuine edit +
    # stale baseline + accepted customization); the apply-summary's
    # `deactivated_preserved` section means only the genuinely-modified
    # subset, so the stale/customized paths must be excluded here before
    # passing it in, and reported through their own new sections instead.
    deactivated_modified = sorted(
        set(deactivated.preserved) - set(deactivated.stale) - set(deactivated.customized)
    )
    print_apply_summary(
        plan.copied,
        plan.will_upgrade,
        plan.overwritten,
        adopted,
        plan.identical,
        plan.needs_merge,
        plan.unknown_existing,
        removed_orphans,
        orphans.orphan_modified,
        removed_deactivated,
        deactivated_modified,
        deactivated.stale,
        deactivated.customized,
        plan.effective_classification.needs_adoption,
    )
    if merge_artifacts:
        print()
        print_section(
            "Wrote guided merge artifacts to .raven/merge/ "
            "(review each .diff or .patch, merge what applies, then delete them):",
            merge_artifacts,
        )
    if git_hooks_installed:
        print()
        # install_git_hooks only reports installed hooks once it has resolved a
        # concrete hooks dir, so this cannot be None here.
        hooks_dir = git_hooks_dir(destination)
        assert hooks_dir is not None
        try:
            hooks_label = hooks_dir.relative_to(destination)
        except ValueError:
            hooks_label = hooks_dir
        print_section("Installed git hooks:", [f"{hooks_label}/{h}" for h in git_hooks_installed])
        # #242: the pre-push hook just wired up runs the template's gates on
        # every push starting now. A gate tool absent from PATH fails that
        # push with a raw tool error naming neither Raven nor the fix; warn
        # here, while there is still a reader to warn, instead of leaving the
        # first push to find out.
        missing_tools = missing_gate_tools(config, destination)
        if missing_tools:
            print()
            print_section(
                f"! {len(missing_tools)} gate tool(s) not installed -- `git push` will fail "
                "until these are:",
                missing_tools,
            )
    else:
        _print_hook_manager_notice(destination, wire_hooks=wire_hooks)

    # #216: a merge-only path is absent from the manifest by design, so it
    # appears in none of the sections above -- and git honors an untracked
    # .gitattributes, so nothing else will ever mention it either.
    untracked_merge_only = untracked_merge_only_paths(destination)
    if untracked_merge_only:
        print()
        print_section(
            "Not tracked by git -- these apply in this working tree but reach no "
            "other clone until committed:",
            untracked_merge_only,
        )

    if template_name == "swift":
        print()
        print_section("Swift scheme (Xcode targets only):", swift_install_note())

    return 0


def _resolve_destination(args: argparse.Namespace) -> Path | None:
    destination = Path(args.destination).expanduser().resolve()
    if not destination.is_dir():
        print(f"error: destination directory does not exist: {destination}", file=sys.stderr)
        return None
    return destination


def _create_config(
    destination: Path, language: str, platform: str | None, include_readme: bool = False
) -> int:
    """Write a fresh .raven/config.toml for a known-missing destination config."""
    if language not in list_language_templates():
        print(f"error: unknown language template: {language}", file=sys.stderr)
        return 2
    # Preflight the config write path before any mutation, so a repo-controlled
    # symlinked ancestor, symlinked/broken final config file, or non-directory
    # ancestor is rejected instead of redirecting the write outside the
    # destination or raising an uncaught FileExistsError. Mirrors _run's own
    # containment guard, giving both callers one robust guarantee (a redundant
    # no-op on the install path, which _run already preflighted).
    rel = CONFIG_PATH.as_posix()
    blocking = list(find_path_collisions(destination, [rel]))
    blocking += [p for p in find_state_symlink_collisions(destination, [rel]) if p not in blocking]
    if blocking:
        print(
            "error: existing paths block the Raven config write; nothing was written:",
            file=sys.stderr,
        )
        for blocked in blocking:
            reason = (
                "is a symlink; writes would escape the destination"
                if (destination / blocked).is_symlink()
                else "exists but is not a directory"
            )
            print(f"  {blocked} ({reason})", file=sys.stderr)
        return 2
    path = destination / CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        default_config_text(language, include_readme, platform or "none"), encoding="utf-8"
    )
    print(f"Created {destination / CONFIG_PATH}")
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    """``raven init``: write a fresh ``.raven/config.toml`` only, no template files.

    Refuses if a config already exists, pointing the user at ``raven upgrade``
    instead of silently overwriting their existing setup.
    """
    destination = _resolve_destination(args)
    if destination is None:
        return 2
    config = _load_config_or_report(destination)
    if config is None:
        return 2
    if config.exists:
        print(
            f"error: config already exists at {destination / CONFIG_PATH}; "
            "run `raven upgrade` to update managed files.",
            file=sys.stderr,
        )
        return 2
    language = args.language or select_language_interactively()
    return _create_config(destination, language, getattr(args, "platform", None))


def cmd_install(args: argparse.Namespace) -> int:
    """``raven install``: write config (if absent) and apply the template, together atomically.

    The config write is staged as a callback (``write_config``) rather than
    performed up front, so `_run`'s preflight can still reject the whole
    request -- collisions, an unresolved template conflict -- without having
    already written a config file for a request that ultimately fails.
    """
    destination = _resolve_destination(args)
    if destination is None:
        return 2

    install_items = getattr(args, "args", None)
    if install_items is None:
        install_items = ([args.language] if args.language is not None else []) + args.overrides
    language_arg, overrides = _parse_install_language(install_items)
    config = _load_config_or_report(destination)
    if config is None:
        return 2

    platform = getattr(args, "platform", None)
    # Stage the durable config write as a callback so _run can defer it until the
    # whole request validates; a rejected install must change nothing on disk.
    if config.exists:
        template_name = _config_template_or_report(destination, config)
        if template_name is None:
            return 2
        if language_arg is not None and language_arg != template_name:
            print(
                f"error: {destination / CONFIG_PATH} already configures template "
                f"'{template_name}'; '{language_arg}' conflicts with it. Edit or remove "
                "the config to switch languages.",
                file=sys.stderr,
            )
            return 2
        include_readme = args.include_readme or config.include_readme

        def write_config() -> int:
            if platform is not None:
                _update_config_platform(destination / CONFIG_PATH, platform)
            return 0
    else:
        language = language_arg or select_language_interactively()
        template_name = language
        include_readme = args.include_readme

        def write_config() -> int:
            return _create_config(destination, language, platform, include_readme)

    rc = _run(
        destination,
        config,
        template_name,
        include_readme,
        args.dry_run,
        overrides,
        adopt_requested=getattr(args, "adopt", None) or [],
        wire_hooks=getattr(args, "wire_hooks", False),
        confirm_template_switch_requested=getattr(args, "confirm_template_switch", False),
        platform_override=platform,
        write_config=write_config,
    )
    _register_for_fleet(destination, rc, args.dry_run)
    return rc


def _register_for_fleet(destination: Path, rc: int, dry_run: bool) -> None:
    """Record a successful, non-dry-run apply in the fleet registry.

    Deliberately silent either way. A registry is a convenience for `raven
    fleet`, and a home directory that cannot be written must not turn a
    successful install into a failure or print noise the reader cannot act on.
    """
    if rc == 0 and not dry_run:
        register(destination)


def cmd_upgrade(args: argparse.Namespace) -> int:
    """``raven upgrade``: re-apply the already-configured template. Requires an existing config."""
    destination = _resolve_destination(args)
    if destination is None:
        return 2
    config = _load_config_or_report(destination)
    if config is None:
        return 2
    if not config.exists:
        print(
            "error: no .raven/config.toml found; run `raven install <language>` "
            "to set up Raven first.",
            file=sys.stderr,
        )
        return 2
    template_name = _config_template_or_report(destination, config)
    if template_name is None:
        return 2
    include_readme = args.include_readme or config.include_readme
    platform = getattr(args, "platform", None)
    sync_config = getattr(args, "sync_config", False)
    # The retired Gemini CLI section is rewritten on every upgrade, not only
    # under --sync-config: `config` already reads it as the Antigravity one.
    gemini_form = gemini_section_form(destination)
    migrate_gemini = gemini_form is not None

    keep_mcp = list(getattr(args, "keep_mcp", None) or [])
    drop_mcp = list(getattr(args, "drop_mcp", None) or [])
    catalog = list(optional_mcp_catalog(REPO_ROOT / template_name))
    bad = unknown_names([*keep_mcp, *drop_mcp], catalog)
    if bad or set(keep_mcp) & set(drop_mcp):
        if bad:
            print(
                f"error: unknown optional MCP server(s) {bad}; known: {sorted(catalog)}",
                file=sys.stderr,
            )
        else:
            both = sorted(set(keep_mcp) & set(drop_mcp))
            print(f"error: {both} passed to both --keep-mcp and --drop-mcp", file=sys.stderr)
        return 2
    mcp = decide_optional_mcp(
        destination, config, catalog, keep=keep_mcp, drop=drop_mcp, dry_run=args.dry_run
    )
    if mcp.names != (config.optional_mcp or []):
        config = replace(config, optional_mcp=mcp.names)
    _report_optional_mcp(mcp, dry_run=args.dry_run)
    if args.dry_run and gemini_form == "header":
        print(
            "Would replace [components.gemini] with [components.antigravity] in "
            f"{CONFIG_PATH}; Gemini CLI is no longer a Raven adapter."
        )
    elif args.dry_run and gemini_form == "dotted":
        # Same warning the real run prints; the dotted table is never rewritten.
        print(DOTTED_GEMINI_WARNING, file=sys.stderr)

    def write_config() -> int:
        # Staged as a callback for the same reason `cmd_install` stages its
        # own: `_run` can still reject the request, and a rejected upgrade
        # must not leave a changed config behind. Platform first, so the
        # sync sees (and therefore keeps) the value this run just set.
        if platform is not None:
            _update_config_platform(destination / CONFIG_PATH, platform)
        if migrate_gemini:
            result = migrate_gemini_config(destination, template_name)
            if result is not None:
                (migrated,) = result
                print()
                if migrated is None:
                    print(
                        "Removed [components.gemini]; the existing [components.antigravity] "
                        "section was kept as written."
                    )
                else:
                    print_section(
                        "Replaced [components.gemini] with [components.antigravity]:",
                        [f"{k} = {str(v).lower()}" for k, v in sorted(migrated.items())]
                        or ["no Gemini setting has an Antigravity counterpart"],
                    )
        if mcp.write:
            update_config_optional_mcp(destination / CONFIG_PATH, mcp.names)
        if sync_config:
            appended = sync_config_sections(destination, template_name)
            print()
            if appended:
                print_section("Appended config section(s) this install predated:", appended)
            else:
                print("Config already declares every section Raven ships.")
        return 0

    rc = _run(
        destination,
        config,
        template_name,
        include_readme,
        args.dry_run,
        args.overrides,
        adopt_requested=getattr(args, "adopt", None) or [],
        wire_hooks=getattr(args, "wire_hooks", False),
        confirm_template_switch_requested=getattr(args, "confirm_template_switch", False),
        platform_override=platform,
        write_config=(
            write_config
            if (platform is not None or sync_config or mcp.write or migrate_gemini)
            else None
        ),
    )
    _register_for_fleet(destination, rc, args.dry_run)
    return rc


def _report_optional_mcp(mcp: OptionalMcpDecision, *, dry_run: bool) -> None:
    """Tell the user about any optional MCP server this run kept without being asked."""
    if dry_run and mcp.pending:
        print_section(
            "Decision needed: these MCP servers are configured here but are now optional in "
            "Raven. A real `raven upgrade` asks whether to keep each one (it keeps them when "
            "there is no terminal). Pass --keep-mcp NAME or --drop-mcp NAME to decide ahead "
            "of time:",
            mcp.pending,
        )
        print()
    elif mcp.kept_unasked:
        print_section(
            "Kept without asking (no terminal): these MCP servers are now optional in Raven. "
            'Recorded as `[mcp] optional` in .raven/config.toml. To remove one, run '
            "`raven upgrade --drop-mcp NAME`:",
            mcp.kept_unasked,
        )
        print()


@dataclass
class AcceptRequestClassification:
    """The result of `classify_accept_requests`: which requested paths land in which bucket."""

    accepted: list[str]
    stale: list[str]
    skipped: list[str]


def classify_accept_requests(
    requested: list[str],
    entries: dict[str, TemplateEntry],
    pending: set[str],
    destination: Path,
) -> AcceptRequestClassification:
    """Bucket each requested path as accepted, a stale merge artifact, or skipped.

    Pure given the destination's on-disk state: no printing, no writes.
    """
    accepted: list[str] = []
    stale: list[str] = []
    skipped: list[str] = []
    for relative in requested:
        if entries.get(relative) is None:
            if relative in pending:
                stale.append(relative)
            else:
                skipped.append(f"{relative} (not a Raven-managed template file)")
        elif not _any_exists(destination / relative):
            skipped.append(f"{relative} (no such file in destination)")
        else:
            accepted.append(relative)
    return AcceptRequestClassification(accepted, stale, skipped)


def cmd_accept(args: argparse.Namespace) -> int:
    """``raven accept``: record the destination's current content as the trusted baseline.

    Defaults to every path with a pending guided-merge artifact when no paths
    are given explicitly. This is the only command that records a baseline
    without copying template content -- it exists so a locally, deliberately
    diverged file can stop being reported as drift.

    Also accepts config-gated (deactivated) paths (#179) -- a skill the
    template still ships but the current platform/template no longer selects
    (see ``raven_lib.deactivated``). Accepting a pristine gated file refreshes
    a stale recorded baseline so it becomes ordinarily removable on the next
    upgrade; accepting a genuinely edited gated file records it as an
    accepted customization, same as any other managed file.
    """
    destination = _resolve_destination(args)
    if destination is None:
        return 2
    config = _load_config_or_report(destination)
    if config is None:
        return 2
    if not config.exists:
        print(
            "error: no .raven/config.toml found; run `raven install <language>` first.",
            file=sys.stderr,
        )
        return 2
    template_name = _config_template_or_report(destination, config)
    if template_name is None:
        return 2
    rc = refuse_unusable_manifest(destination)
    if rc is not None:
        return rc
    # A symlinked `.raven`/`.raven/merge` would make artifact cleanup delete
    # files wherever it points; refuse before reading or deleting anything (#393).
    merge_probe = (MERGE_DIR / "x").as_posix()
    blocking = find_path_collisions(destination, [merge_probe])
    blocking += [
        p
        for p in find_state_symlink_collisions(destination, [MERGE_DIR.as_posix()])
        if p not in blocking
    ]
    if blocking:
        print(
            "error: existing paths block merge-artifact cleanup; nothing was changed:",
            file=sys.stderr,
        )
        for blocked in blocking:
            print(
                f"  {blocked} (symlink or non-directory; cleanup would escape the destination)",
                file=sys.stderr,
            )
        return 2
    template = REPO_ROOT / template_name
    # accept copies nothing, but it hashes template content into the manifest
    # baseline; from a flattened checkout that would record the placeholder
    # text's hash as the accepted source of truth (#177).
    rc = _symlink_checkout_refusal()
    if rc is not None:
        return rc
    include_readme = getattr(args, "include_readme", False) or config.include_readme
    excludes = set() if include_readme else DEFAULT_EXCLUDES
    config = replace(config, template=config.template or template_name)
    entries = entries_for_destination(template, excludes, config, destination)
    # #179: entries_for_destination excludes config-gated paths under the
    # real config by definition, so a still-shipped-but-deactivated skill
    # would otherwise always be skipped as "not a Raven-managed template
    # file". Resolve just that narrow, already-trusted gated set (the same
    # computation classify_deactivated uses) against a policy-neutral
    # entries dict (config=None, mirroring shipped_relatives) and merge in
    # only the ones not already present -- never widened to any other
    # config-excluded path (component toggles, exclude_paths globs).
    neutral_entries = entries_for_destination(template, excludes, None, destination)
    for relative in shipped_relatives(template, destination):
        if relative in entries:
            continue
        if not (platform_excluded(relative, config) or template_excluded(relative, config)):
            continue
        neutral_entry = neutral_entries.get(relative)
        if neutral_entry is not None:
            entries[relative] = neutral_entry

    # A starter tool config (pyproject.toml, .rubocop.yml, ...) is dropped from
    # `entries_for_destination` the moment the destination has one, because
    # install and upgrade must never re-copy over a project's own config. That
    # is right for them and wrong here: `doctor` still reports an edited
    # starter config as drift and tells the reader to run `raven accept`, which
    # would then refuse it as "not a Raven-managed template file". Recording a
    # deliberately diverged file as the baseline is the one thing accept is
    # for, so resolve just this set from the same policy-neutral map the gated
    # paths above use. Nothing is copied either way.
    starter_candidates = {
        entry.relative: entry
        for entry in iter_template_entries(template, excludes, None)
        if entry.relative in STARTER_TOOL_CONFIG_PATHS
    }
    recorded = load_manifest(destination).get("files", {})
    for relative, starter_entry in starter_candidates.items():
        if relative in entries or not _any_exists(destination / relative):
            continue
        entries[relative] = installed_starter_entry(starter_entry, recorded.get(relative))

    requested = (
        [normalize_override(path) for path in args.paths]
        if args.paths
        else pending_merge_paths(destination)
    )
    if not requested:
        print(
            "Nothing to accept: no paths given and no pending merges under "
            f"{MERGE_DIR.as_posix()}/."
        )
        return 0

    pending = set(pending_merge_paths(destination))
    requests = classify_accept_requests(requested, entries, pending, destination)
    accepted = requests.accepted
    stale = requests.stale
    skipped = requests.skipped

    if args.dry_run:
        print_section("Would record as the accepted Raven baseline:", accepted)
        if stale:
            print()
            print_section("Would clear stale merge artifacts (no longer Raven-managed):", stale)
        if skipped:
            print()
            print_section("Would skip:", skipped)
        print(
            "\nPreview only. Re-run without --dry-run to update the manifest and remove artifacts."
        )
        return 0

    removed: list[str] = []
    if accepted:
        manifest = load_manifest(destination)
        update_manifest(
            destination,
            template_name,
            template,
            excludes,
            config,
            accepted,
            manifest=manifest,
            entries=entries,
        )
        removed.extend(remove_merge_artifacts(destination, accepted))
    if stale:
        removed.extend(remove_merge_artifacts(destination, stale))
        removed.sort()

    print_section("Recorded accepted Raven baseline for:", accepted)
    if removed:
        print()
        print_section("Removed merge artifacts:", removed)
    if stale:
        print()
        print_section("Cleared stale merge artifacts (no longer Raven-managed):", stale)
    if skipped:
        print()
        print_section("Skipped:", skipped)
    return 0


def _os_name() -> str:
    name = platform.system().lower()
    if name == "darwin":
        return "darwin"
    if name == "windows":
        return "windows"
    return "linux"


def _ascii_marks_needed() -> bool:
    return not supports_unicode_marks(getattr(sys.stdout, "encoding", None))


def cmd_doctor(args: argparse.Namespace) -> int:
    """``raven doctor``: print `build_doctor_findings` as human text or JSON; exit 1 on any error."""
    destination = _resolve_destination(args)
    if destination is None:
        return 2
    findings = build_doctor_findings(destination)
    output = (
        render_json("doctor", _os_name(), findings)
        if args.json
        else render_human("doctor", _os_name(), findings, ascii_marks=_ascii_marks_needed())
    )
    print(output)
    return exit_code(findings)


def cmd_assess(args: argparse.Namespace) -> int:
    """``raven assess``: print `build_assess_findings` as human text or JSON; exit 1 on any error."""
    destination = _resolve_destination(args)
    if destination is None:
        return 2
    findings = build_assess_findings(destination, run=args.run)
    output = (
        render_json("assess", _os_name(), findings)
        if args.json
        else render_human("assess", _os_name(), findings, ascii_marks=_ascii_marks_needed())
    )
    print(output)
    return exit_code(findings)


def cmd_fleet(args: argparse.Namespace) -> int:
    """``raven fleet``: report every registered Raven install and whether it is behind.

    Read-only apart from ``--prune``, which forgets registered paths that no
    longer hold an install. It never upgrades: which repository is safe to
    touch right now is the reader's call, not this command's.
    """
    if args.prune:
        stale = stale_paths()
        if not stale:
            print("Nothing to prune: every registered repository still has a Raven install.")
        else:
            gone = set(stale)
            if update_registry(lambda current: [p for p in current if p not in gone]):
                print("Forgot:")
                for path in stale:
                    print(f"  {path}")
            else:
                print(f"error: could not write {registry_path()}", file=sys.stderr)
                return 2
        return 0

    findings = build_fleet_findings()
    output = (
        render_json("fleet", _os_name(), findings)
        if args.json
        else render_human("fleet", _os_name(), findings, ascii_marks=_ascii_marks_needed())
    )
    print(output)
    return exit_code(findings)


def build_parser() -> argparse.ArgumentParser:
    """Build the ``raven`` argparse parser: global flags, subcommands, and their own flags.

    Split out of ``main()`` so a caller can introspect the real parser object
    (subcommand names via the subparsers action's ``choices``, each
    subparser's flags via its ``_actions``) instead of relying on a
    hand-maintained, independently-driftable list of the same information --
    see ``scripts/check-guidance.py``, which validates documented CLI
    examples against this parser.
    """
    supported_languages = ", ".join(list_language_templates())
    wire_hooks_help = (
        "when a hook manager owns core.hooksPath, append Raven's gate to its hooks "
        "(`just check-fast` to .husky/pre-commit, `just check` to .husky/pre-push) instead "
        "of only reporting that Raven's own hooks are inert; husky only, append-only"
    )
    adopt_flag_help = (
        "take over an existing file Raven owns wholesale: move it to <path>.bak and write "
        f"Raven's version. Repeatable; `all` means every one. Adoptable: {', '.join(ADOPTABLE_PATHS)}"
    )
    adoption_help = "\n  ".join(
        [
            "An existing file at one of these paths is left untouched until you consent to",
            "Raven taking it over, with `--adopt <path>` (repeatable, or `--adopt all`) or by",
            "answering the interactive prompt. Adoption moves your file to <path>.bak first,",
            "and fails rather than overwrite an existing backup.",
            "",
            *(f"{f.path:<24}{f.summary}" for f in ADOPTABLE_FILES),
        ]
    )
    parser = argparse.ArgumentParser(
        prog="raven",
        usage="raven [OPTIONS] COMMAND [ARGS]...",
        description="Apply and safely upgrade Raven agent-instruction templates in a destination repository.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"""
Common commands:
  raven install <language> --dry-run
  raven install <language>
  raven upgrade --dry-run
  raven upgrade
  raven upgrade .claude/scripts/raven-tool-check.py
  raven accept
  raven doctor
  raven assess
  raven assess --run

Supported languages:
  {supported_languages}

Run "raven COMMAND --help" for command-specific arguments and examples.

If this repository's scripts directory is not on PATH yet, use:
  /path/to/raven/scripts/raven install python --dry-run
  /path/to/raven/scripts/raven install go --dry-run

File safety:
  - Dry runs never write files.
  - Existing project files are not overwritten by default.
  - Explicit override paths force-copy Raven-owned files.
  - Unchanged Raven-managed files can be upgraded automatically.
  - Locally changed Raven-managed files are reported for manual merge.
  - Upgrade removes Raven-managed files the template no longer ships, but only
    when they still match their recorded baseline exactly; locally changed ones
    are reported and kept, and starter tool configs are never removed.
  - Changing `platform` in .raven/config.toml and running upgrade also removes
    previously-installed platform-gated skills that are no longer selected,
    under the same unmodified-baseline condition; modified ones are reported
    and kept.
  - Changing `template` in .raven/config.toml is refused unless you confirm it
    with --confirm-template-switch, because the new template ships a different
    file set.
  - The Raven checkout must preserve symlinks. If it does not (git without
    core.symlinks, or Windows without Developer Mode), install/upgrade/accept
    refuse outright and `raven doctor` reports it, rather than installing the
    symlink target text as file content.
""",
    )
    parser.add_argument(
        "-d",
        "--destination",
        default=".",
        help="destination repository root; defaults to the current directory",
    )

    subparsers = parser.add_subparsers(
        dest="command", title="commands", metavar="COMMAND", required=True
    )

    init_parser = subparsers.add_parser(
        "init",
        usage="raven init [OPTIONS] [language]",
        help="create .raven/config.toml only",
        description="Create the destination repo's self-documented .raven/config.toml without copying template files.",
    )
    init_parser.add_argument(
        "language",
        nargs="?",
        default=None,
        help="language template (e.g. python, swift, rust, typescript, elixir, ruby); prompts interactively if omitted",
    )
    init_parser.add_argument(
        "--platform",
        choices=list(VALID_PLATFORMS),
        default=None,
        help="issue-tracker platform: github, gitlab, or none (default: none)",
    )

    install_parser = subparsers.add_parser(
        "install",
        usage="raven install [OPTIONS] [language] [override ...]",
        help="first-time apply; creates config if needed and copies safe Raven files",
        description=(
            "Install a language template into the destination repo. Run with --dry-run first.\n"
            "Existing files are preserved unless they are explicitly named as override paths\n"
            "or approved for take-over with --adopt."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"""
Examples:
  raven install python --dry-run
  raven install python
  raven install go --dry-run
  raven install python --adopt CLAUDE.md
  raven install python --adopt .claude/settings.json --adopt .mcp.json
  raven install python .claude/scripts/raven-tool-check.py

Language:
  Supported languages: {supported_languages}
  If no config exists, language is required in non-interactive shells.

Overrides:
  Override paths are template-relative files to force-copy. Use them only for
  files you know are Raven-owned.

Adoption:
  {adoption_help}
""",
    )
    install_parser.add_argument(
        "language",
        nargs="?",
        default=None,
        help="language template to install; prompts interactively if omitted and no config exists",
    )
    install_parser.add_argument(
        "overrides",
        nargs="*",
        metavar="override",
        help="template-relative file paths to force-copy",
    )
    install_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="preview categories, conflicts, and merge artifacts without writing files",
    )
    install_parser.add_argument(
        "--include-readme",
        action="store_true",
        help="include the language template README.md; overrides config include_readme=false",
    )
    install_parser.add_argument(
        "--adopt",
        action="append",
        metavar="PATH",
        default=[],
        help=adopt_flag_help,
    )
    install_parser.add_argument(
        "--confirm-template-switch",
        action="store_true",
        help=(
            "proceed even though .raven/config.toml now selects a different template than the "
            "one last applied; this can remove files the new template no longer ships"
        ),
    )
    install_parser.add_argument(
        "--platform",
        choices=list(VALID_PLATFORMS),
        default=None,
        help="issue-tracker platform: github, gitlab, or none; updates existing config if already installed",
    )
    install_parser.add_argument(
        "--wire-hooks",
        action="store_true",
        help=wire_hooks_help,
    )

    upgrade_parser = subparsers.add_parser(
        "upgrade",
        usage="raven upgrade [OPTIONS] [override ...]",
        help="apply newer Raven template files using manifest-safe upgrade rules",
        description=(
            "Upgrade an existing Raven installation using .raven/config.toml and .raven/manifest.json.\n"
            "Only unchanged Raven-managed files are upgraded automatically; local edits require manual merge."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"""
Examples:
  raven upgrade --dry-run
  raven upgrade
  raven upgrade --adopt CLAUDE.md
  raven upgrade --adopt .claude/settings.json --adopt .codex/config.toml
  raven upgrade .claude/scripts/raven-tool-check.py

Override paths force-copy specific template-relative files. Use them only for
files you know are Raven-owned.

Adoption:
  {adoption_help}
""",
    )
    upgrade_parser.add_argument(
        "overrides",
        nargs="*",
        help="template-relative Raven-owned paths to force-copy even if locally modified",
    )
    upgrade_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="preview upgrade categories, conflicts, and merge artifacts without writing files",
    )
    upgrade_parser.add_argument(
        "--include-readme",
        action="store_true",
        help="include the language template README.md; overrides config include_readme=false",
    )
    upgrade_parser.add_argument(
        "--adopt",
        action="append",
        metavar="PATH",
        default=[],
        help=adopt_flag_help,
    )
    upgrade_parser.add_argument(
        "--keep-mcp",
        action="append",
        metavar="NAME",
        default=[],
        help=(
            "keep an optional MCP server (for example gitnexus) in the rendered MCP files and "
            "record it in `[mcp] optional`; repeatable; skips the interactive question"
        ),
    )
    upgrade_parser.add_argument(
        "--drop-mcp",
        action="append",
        metavar="NAME",
        default=[],
        help=(
            "remove an optional MCP server from `[mcp] optional` and from the rendered MCP "
            "files; repeatable; skips the interactive question"
        ),
    )
    upgrade_parser.add_argument(
        "--confirm-template-switch",
        action="store_true",
        help=(
            "proceed even though .raven/config.toml now selects a different template than the "
            "one last applied; this can remove files the new template no longer ships"
        ),
    )
    upgrade_parser.add_argument(
        "--platform",
        choices=list(VALID_PLATFORMS),
        default=None,
        help=(
            "issue-tracker platform: github, gitlab, or none; updates the existing config, "
            "installing or removing the platform-gated issue-tracker skill to match"
        ),
    )
    upgrade_parser.add_argument(
        "--sync-config",
        action="store_true",
        help=(
            "append config sections this install predates to .raven/config.toml, with their "
            "documented defaults; never changes a value the config already sets"
        ),
    )
    upgrade_parser.add_argument(
        "--wire-hooks",
        action="store_true",
        help=wire_hooks_help,
    )

    accept_parser = subparsers.add_parser(
        "accept",
        usage="raven accept [OPTIONS] [path ...]",
        help="record manually merged files as the accepted Raven baseline",
        description=(
            "After manually merging a conflicting file, record its current content as the\n"
            "accepted baseline so future upgrades stop prompting until the template changes."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  raven accept                      # accept every pending merge under .raven/merge/
  raven accept .mcp.json            # accept a specific file
  raven accept --dry-run

With no paths, Raven accepts every file that still has guided-merge artifacts under
.raven/merge/. Accepting records the current file as installed and the current
template as its source, then removes the merge artifacts.
""",
    )
    accept_parser.add_argument(
        "paths",
        nargs="*",
        help="destination-relative paths to accept; defaults to all pending merges",
    )
    accept_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="preview which files would be recorded; change nothing",
    )
    accept_parser.add_argument(
        "--include-readme",
        action="store_true",
        help="include the language template README.md when resolving template entries",
    )

    doctor_parser = subparsers.add_parser(
        "doctor",
        usage="raven doctor [OPTIONS]",
        help="diagnose Raven's install and the local toolchain",
        description=(
            "Read-only diagnostics for Raven's own installation and the local tooling.\n"
            "Exits non-zero only when the Raven install itself is broken."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    doctor_parser.add_argument("--json", action="store_true", help="print machine-readable JSON")

    assess_parser = subparsers.add_parser(
        "assess",
        usage="raven assess [OPTIONS]",
        help="grade the project against the active template's standards",
        description=(
            "Read-only scorecard of how well this project conforms to Raven's gate and\n"
            "convention expectations. Static by default; --run executes the gates."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    assess_parser.add_argument(
        "--run", action="store_true", help="execute the quality gates for a true pass/fail verdict"
    )
    assess_parser.add_argument("--json", action="store_true", help="print machine-readable JSON")

    fleet_parser = subparsers.add_parser(
        "fleet",
        usage="raven fleet [OPTIONS]",
        help="report every repository Raven is installed in and which are behind",
        description=(
            "Read-only view across every repository `install` or `upgrade` has run in.\n"
            "Template, pinned sha, and staleness are read live from each manifest."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    fleet_parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    fleet_parser.add_argument(
        "--prune",
        action="store_true",
        help="forget registered paths that no longer hold a Raven install",
    )

    return parser


def main() -> int:
    """Parse argv, dispatch to the matching ``cmd_*`` handler, and return its exit code."""
    parser = build_parser()
    args = parser.parse_args()

    if args.command == "init":
        return cmd_init(args)
    if args.command == "install":
        return cmd_install(args)
    if args.command == "fleet":
        return cmd_fleet(args)
    if args.command == "upgrade":
        return cmd_upgrade(args)
    if args.command == "accept":
        return cmd_accept(args)
    if args.command == "doctor":
        return cmd_doctor(args)
    if args.command == "assess":
        return cmd_assess(args)
    return 1
