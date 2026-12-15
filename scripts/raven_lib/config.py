"""Read ``.raven/config.toml`` with `tomllib` and apply its gating rules.

Reading is the standard library's TOML parser, so the file means what TOML
says it means. A malformed file raises `ConfigError` instead of silently
degrading, so a typo in config never causes install/upgrade to fail open.
Writing stays line-based (`replace_platform_line` and its neighbours): the
starter config's comments are its documentation, and `tomllib` cannot write.
"""

from __future__ import annotations

import fnmatch
import functools
import json
import re
import string
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .constants import (
    ANTIGRAVITY_COMPONENT_PATHS,
    CLAUDE_COMPONENT_PATHS,
    CODEX_COMPONENT_PATHS,
    COMPONENT_PATHS,
    CONFIG_PATH,
    DEFAULT_ANTIGRAVITY_COMPONENTS,
    DEFAULT_CLAUDE_COMPONENTS,
    DEFAULT_CODEX_COMPONENTS,
    DEFAULT_COMPONENTS,
    GEMINI_TO_ANTIGRAVITY_COMPONENTS,
    VALID_PLATFORMS,
)
from .models import RavenConfig, SourceSpec

#: A `key = ` line start (bare, quoted or dotted key); `#` is excluded so a comment never matches.
_KEY_LINE_RE = re.compile(r"""^\s*([\w\-."' ]+?)\s*=""")


class ConfigError(Exception):
    """A present .raven/config.toml could not be read or parsed.

    Raised when a config file exists but its structure is invalid, so callers
    fail closed (report the error and make no changes) instead of falling back
    to a default template or silently ignoring malformed input.
    """


def write_config_text(
    path: Path, text: str, check: Callable[[dict[str, object]], bool] | None = None
) -> None:
    """Write ``text`` to ``path`` only if it parses as TOML and passes ``check``.

    Every config writer edits text by hand to keep the starter config's
    comments, so none can be trusted to emit valid TOML on its own; this is
    the one place that refuses to leave the file unreadable.
    """
    try:
        parsed = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(
            f"refusing to edit {path.name}: result is not valid TOML ({exc})"
        ) from exc
    if check is not None and not check(parsed):
        raise ConfigError(f"refusing to edit {path.name}: the edited value does not read back")
    path.write_text(text, encoding="utf-8")


def parse_config_toml(text: str) -> dict[str, object]:
    """Parse config text as TOML; raises `ConfigError` naming the position of anything else.

    A dotted header such as ``[components.claude]`` is a table nested inside
    ``components``, as TOML defines it.
    """
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(str(exc)) from exc


def _merge_component_overrides(
    section: object, label: str, defaults: dict[str, bool]
) -> dict[str, bool]:
    """`defaults` overlaid with the booleans `section` sets; `label` names it in an error."""
    if not isinstance(section, dict):
        return dict(defaults)
    for k, v in section.items():
        if k in defaults and not isinstance(v, bool):
            raise ConfigError(f"[{label}].{k} must be true or false, got {v!r}")
    overrides = {k: v for k, v in section.items() if k in defaults and isinstance(v, bool)}
    return {**defaults, **overrides}


ANTIGRAVITY_SECTION = "[components.antigravity]"


def _antigravity_section(per_agent: dict) -> object:
    """``[components.antigravity]``, or the retired ``[components.gemini]`` translated to it.

    A config `raven upgrade` has not yet rewritten still holds the Gemini
    section; reading it through `GEMINI_TO_ANTIGRAVITY_COMPONENTS` here means
    that same upgrade already installs what the migrated section will say.
    """
    section = per_agent.get("antigravity")
    if section is not None:
        return section
    legacy = per_agent.get("gemini")
    if not isinstance(legacy, dict):
        return None
    for key, value in legacy.items():
        if key in GEMINI_TO_ANTIGRAVITY_COMPONENTS and not isinstance(value, bool):
            raise ConfigError(f"[components.gemini].{key} must be true or false, got {value!r}")
    return {
        GEMINI_TO_ANTIGRAVITY_COMPONENTS[key]: value
        for key, value in legacy.items()
        if key in GEMINI_TO_ANTIGRAVITY_COMPONENTS
    }


_SOURCES_TABLE = "sources"
# The only `kind` a source may declare. A second entry belongs here only once
# `doctor` can actually detect that kind of install -- an unrecognized value
# fails the config rather than being carried as an inert string.
VALID_SOURCE_KINDS = ("claude-plugin",)


def _build_sources(raw: dict) -> dict[str, SourceSpec]:
    """Collect ``[sources.<name>]`` tables into name -> `SourceSpec`.

    A bare ``[sources]`` header with nothing under it declares nothing. A
    dotted name needs quoting, ``[sources."a.b"]``: unquoted, TOML reads it
    as table ``b`` inside source ``a``, which then has no `kind` and fails.

    Unknown keys inside a section are ignored so a future field stays
    forward-compatible, but a bad `kind` or `required` fails the whole config:
    these gate what `doctor` reports about a dependency, and a typo must not
    silently downgrade the check.
    """
    declared = raw.get(_SOURCES_TABLE)
    if declared is None:
        return {}
    if not isinstance(declared, dict):
        raise ConfigError(f"[{_SOURCES_TABLE}]: expected sections, got {declared!r}")
    sources: dict[str, SourceSpec] = {}
    for name, value in declared.items():
        section = f"{_SOURCES_TABLE}.{name}"
        if not name:
            raise ConfigError(f"[{section}]: source name is empty")
        if not isinstance(value, dict):
            raise ConfigError(f"[{section}]: expected a section, got {value!r}")
        kind = value.get("kind")
        if kind is None:
            raise ConfigError(f"[{section}]: kind is required, one of {list(VALID_SOURCE_KINDS)}")
        if not isinstance(kind, str) or kind not in VALID_SOURCE_KINDS:
            raise ConfigError(
                f"[{section}]: kind must be "
                f"{' or '.join(repr(k) for k in VALID_SOURCE_KINDS)}, got {kind!r}"
            )
        required = value.get("required", False)
        if not isinstance(required, bool):
            raise ConfigError(f"[{section}]: required must be true or false, got {required!r}")
        sources[name] = SourceSpec(kind=kind, required=required)
    return sources


def build_config(raw: dict, *, exists: bool) -> RavenConfig:
    """Build a RavenConfig from a parsed-TOML mapping. Pure; no filesystem access."""
    exclude_paths: list[str] = []
    raw_exclude = raw.get("exclude")
    if isinstance(raw_exclude, dict):
        paths = raw_exclude.get("paths")
        if isinstance(paths, list):
            exclude_paths = [str(p).replace("\\", "/") for p in paths if isinstance(p, str)]

    template = raw.get("template")
    raw_issue_tracker = raw.get("issue_tracker")
    raw_platform = (
        raw_issue_tracker.get("platform") if isinstance(raw_issue_tracker, dict) else None
    )
    # TOML has no null, so an absent [issue_tracker] section or an absent
    # `platform` key both surface here as None -- that unambiguously means
    # "unset", never "explicitly none". A present value that isn't one of
    # VALID_PLATFORMS (a typo, or a non-string like an int) must fail closed
    # rather than silently collapsing to a default, since this value gates
    # file deletion in `deactivated.py` (#173).
    if raw_platform is None:
        platform: str | None = None
    elif isinstance(raw_platform, str) and raw_platform in VALID_PLATFORMS:
        platform = raw_platform
    else:
        raise ConfigError(
            f"[issue_tracker].platform must be one of {list(VALID_PLATFORMS)}, got {raw_platform!r}"
        )
    raw_mcp = raw.get("mcp")
    raw_optional_mcp = raw_mcp.get("optional") if isinstance(raw_mcp, dict) else None
    # Same absent-versus-explicit rule as `platform`: no key means "undecided"
    # (None), `[]` means "decided none". A wrong shape fails closed, since this
    # list decides which MCP servers Raven writes into the user's repo.
    optional_mcp: list[str] | None
    if raw_optional_mcp is None:
        optional_mcp = None
    elif isinstance(raw_optional_mcp, list) and all(isinstance(n, str) for n in raw_optional_mcp):
        optional_mcp = list(raw_optional_mcp)
    else:
        raise ConfigError(
            f"[mcp].optional must be a list of server names, got {raw_optional_mcp!r}"
        )
    raw_include_readme = raw.get("include_readme", False)
    if not isinstance(raw_include_readme, bool):
        raise ConfigError(f"include_readme must be true or false, got {raw_include_readme!r}")
    raw_components = raw.get("components")
    per_agent = raw_components if isinstance(raw_components, dict) else {}
    return RavenConfig(
        template=template if isinstance(template, str) else None,
        include_readme=raw_include_readme,
        components=_merge_component_overrides(raw_components, "components", DEFAULT_COMPONENTS),
        claude_components=_merge_component_overrides(
            per_agent.get("claude"), "components.claude", DEFAULT_CLAUDE_COMPONENTS
        ),
        codex_components=_merge_component_overrides(
            per_agent.get("codex"), "components.codex", DEFAULT_CODEX_COMPONENTS
        ),
        antigravity_components=_merge_component_overrides(
            _antigravity_section(per_agent),
            "components.antigravity",
            DEFAULT_ANTIGRAVITY_COMPONENTS,
        ),
        exclude_paths=exclude_paths,
        platform=platform,
        exists=exists,
        sources=_build_sources(raw),
        optional_mcp=optional_mcp,
    )


def load_config(destination: Path) -> RavenConfig:
    """Load and parse ``destination``'s config, or a default one if absent.

    An absent config is a normal, healthy state (``exists=False``); an unreadable
    or malformed one raises `ConfigError` so callers fail closed instead of
    guessing at a template.
    """
    path = destination / CONFIG_PATH
    if not path.exists():
        return build_config({}, exists=False)
    text = read_config_text(path)
    try:
        raw = parse_config_toml(text)
    except ConfigError as exc:
        raise ConfigError(f"{path} is not valid Raven config: {exc}") from exc
    return build_config(raw, exists=True)


def read_config_text(path: Path) -> str:
    """Read ``.raven/config.toml``, raising `ConfigError` naming the file when it cannot be read.

    Raven parses this file, so it cannot round-trip arbitrary bytes. An
    unreadable config (wrong encoding, I/O error) is a damaged install, not a
    healthy default: fail closed so doctor/assess report an error and
    install/upgrade/accept refuse to guess a template (#47, #447).
    """
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        raise ConfigError(f"{path} could not be read: {exc}") from exc


@functools.lru_cache(maxsize=1)
def _config_template() -> string.Template:
    return string.Template(
        (Path(__file__).parent / "data" / "config.toml.tmpl").read_text(encoding="utf-8")
    )


def default_config_text(template_name: str, include_readme: bool, platform: str = "none") -> str:
    """Render the ``config.toml.tmpl`` starter config, filled in for a fresh install."""
    return _config_template().substitute(
        template=template_name,
        include_readme=str(include_readme).lower(),
        platform=platform,
    )


def _value_end(lines: list[str], i: int, col: int) -> int:
    """Index of the last line of the TOML value starting at ``lines[i][col:]``.

    Bracket-matches across lines while respecting strings (basic, literal and
    their triple-quoted forms) and ``#`` comments, so an array's continuation
    lines are never mistaken for headers or keys.
    """
    depth = 0
    mode: str | None = None
    while i < len(lines):
        line, j = lines[i], col
        while j < len(line):
            c = line[j]
            if mode is not None:
                if c == "\\" and mode in ('"', '"""'):
                    j += 2
                    continue
                if line.startswith(mode, j):
                    j += len(mode)
                    mode = None
                    continue
                j += 1
                continue
            if c == "#":
                break
            if line.startswith(('"""', "'''"), j):
                mode = line[j : j + 3]
                j += 3
                continue
            if c in "\"'":
                mode = c
            elif c in "[{":
                depth += 1
            elif c in "]}":
                depth -= 1
            j += 1
        if mode in ('"', "'"):  # a single-line string cannot span lines
            mode = None
        if depth <= 0 and mode is None:
            return i
        i, col = i + 1, 0
    return len(lines) - 1


def _header_path(line: str) -> tuple[str, ...] | None:
    """Dotted table path a header line declares, however it is spelled; None otherwise."""
    if not line.lstrip().startswith("["):
        return None
    try:
        node: Any = tomllib.loads(line)
    except tomllib.TOMLDecodeError:
        return None
    path: list[str] = []
    while True:
        if isinstance(node, list) and node:
            node = node[0]
        if not isinstance(node, dict) or len(node) != 1:
            return tuple(path)
        ((key, node),) = node.items()
        path.append(key)


def _statements(lines: list[str]):
    """Yield ``(first, last, header path, key)`` per top-level statement.

    A header has a path and no key; a ``key = value`` statement spans every
    line of its value and has a key and no path; blank and comment lines have
    neither.
    """
    i = 0
    while i < len(lines):
        path = _header_path(lines[i])
        if path is not None:
            yield i, i, path, None
            i += 1
            continue
        m = _KEY_LINE_RE.match(lines[i])
        if m:
            end = _value_end(lines, i, m.end())
            yield i, end, None, m.group(1).strip().strip("\"'")
            i = end + 1
            continue
        yield i, i, None, None
        i += 1


def _section_blocks(text: str) -> dict[str, str]:
    """Split config text into ``{section header: block text}``, preamble under ``""``.

    Operates on raw text rather than `parse_config_toml`'s parsed result
    because the point of a sync is to carry a section's *comments* across --
    the starter config is the only documentation of what each switch does,
    and a parsed dict has thrown that away. A commented-out header stays part
    of the block it sits in: it declares nothing, so it must not be mistaken
    for a section the destination already has.
    """
    blocks: dict[str, list[str]] = {"": []}
    current = ""
    lines = text.splitlines(keepends=True)
    for first, last, path, _key in _statements(lines):
        if path is not None:
            current = _header_text(lines[first])
            blocks.setdefault(current, [])
        blocks[current].extend(lines[first : last + 1])
    return {header: "".join(lines) for header, lines in blocks.items()}


#: A table header, keyed without the trailing `# comment` TOML allows after it.
_SECTION_HEADER_RE = re.compile(r"^\s*(\[\[?[^\[\]]+\]\]?)\s*(?:#.*)?$")


def _header_text(line: str) -> str:
    header = _SECTION_HEADER_RE.match(line)
    return header.group(1) if header else line.strip()


def _declared(parsed: dict[str, object], path: tuple[str, ...]) -> bool:
    node: Any = parsed
    for key in path:
        if isinstance(node, list) and node:
            node = node[-1]
        if not isinstance(node, dict) or key not in node:
            return False
        node = node[key]
    return True


def missing_config_sections(text: str, template_text: str) -> list[str]:
    """Section headers the starter config declares that ``text`` does not.

    Section granularity on purpose: a section the destination already has may
    have had a key deliberately deleted, and re-adding it would look like
    Raven overruling that. A wholly absent section carries no such decision --
    it predates the release that added it.
    """
    parsed = parse_config_toml(text)
    template_lines = template_text.splitlines(keepends=True)
    missing: list[str] = []
    for first, _last, path, _key in _statements(template_lines):
        if path is None or _declared(parsed, path):
            continue
        name = _header_text(template_lines[first])
        if name not in missing:
            missing.append(name)
    return missing


def append_missing_config_sections(text: str, template_text: str) -> tuple[str, list[str]]:
    """Return ``(new text, appended headers)``, appending each absent section verbatim.

    Append-only, the same contract `.gitattributes` and `.ignore` merges
    follow: nothing already in the file is reordered, rewritten, or removed,
    so the result differs from the input only by sections that were missing.
    """
    missing = missing_config_sections(text, template_text)
    if not missing:
        return text, []
    blocks = _section_blocks(template_text)
    parts = [text if text.endswith("\n") or not text else f"{text}\n"]
    for header in missing:
        parts.append("\n" if not parts[-1].endswith("\n\n") else "")
        parts.append(blocks[header].rstrip("\n") + "\n")
    return "".join(parts), missing


def sync_config_sections(destination: Path, template_name: str) -> list[str]:
    """Append the starter config's missing sections to the destination's config.

    Returns the headers appended, empty when the config is already current.
    `.raven/config.toml` is destination-owned and no upgrade has ever touched
    it, so an install that predates a release has no way to learn about the
    switches that release added -- every long-lived install drifts into that
    state and stays there.
    """
    path = destination / CONFIG_PATH
    text = read_config_text(path)
    config = build_config(parse_config_toml(text), exists=True)
    template_text = default_config_text(
        template_name, config.include_readme, config.platform or "none"
    )
    updated, appended = append_missing_config_sections(text, template_text)
    if appended:
        write_config_text(path, updated)
    return appended


#: Every comment line any release's starter config put in `[components.gemini]`.
#: Migration drops these and carries any other comment over as the user's own.
_RETIRED_GEMINI_COMMENTS = frozenset(
    {
        "# Gemini CLI adapter files. Every entry here is off by default, unlike the",
        "# Claude and Codex sets above: set the ones you want to true and re-run",
        "# `raven upgrade`. Gemini CLI skips a project's .gemini layer until you trust",
        "# the folder, which `raven doctor` reports.",
        "# GEMINI.md, a one-line file importing AGENTS.md, matching CLAUDE.md.",
        "# Gemini CLI settings at .gemini/settings.json, rendered from Raven's MCP",
        "# server definitions and hook wiring.",
        "# Gemini CLI hook scripts under .gemini/hooks/raven-*.",
        "# Gemini CLI helper scripts under .gemini/scripts/raven-*.",
        "# Skills invoke these directly, so they stay installed even with hooks off.",
        "# Gemini CLI subagent definitions under .gemini/agents/raven-*.md.",
        "# Gemini CLI command approval policy at .gemini/policies/raven.toml.",
        "# Gemini CLI command approval policy at .gemini/policies/raven.toml and",
        "# scoped rule files under .gemini/rules/raven-*.",
    }
)

#: A `[components.gemini]` header in any spelling TOML allows: spaces, quoted keys.
_LEGACY_GEMINI_HEADER_RE = re.compile(
    r"""^\[\s*(?:components|"components"|'components')\s*\.\s*(?:gemini|"gemini"|'gemini')\s*\]$"""
)


DOTTED_GEMINI_WARNING = (
    "warning: .raven/config.toml sets gemini keys in dotted form, which Raven "
    "does not migrate automatically; the file was left unchanged. Migrate by hand: "
    "move the keys under a [components.antigravity] section (hooks, scripts and "
    "subagents keep their names, gemini.settings becomes antigravity.mcp), then "
    "delete the gemini keys."
)


def _legacy_gemini_header(blocks: dict[str, str]) -> str | None:
    """The key in ``blocks`` holding the retired Gemini table's header, or None."""
    return next((header for header in blocks if _LEGACY_GEMINI_HEADER_RE.match(header)), None)


def gemini_table_form(text: str) -> str | None:
    """How ``text`` declares the retired Gemini table: ``"header"``, ``"dotted"`` or None.

    ``"header"`` means a ``[components.gemini]`` header that `migrate_gemini_section`
    rewrites; ``"dotted"`` means the table is written as dotted keys, which has no
    header to rewrite and is left for a manual migration.
    """
    components = parse_config_toml(text).get("components")
    legacy = components.get("gemini") if isinstance(components, dict) else None
    if not isinstance(legacy, dict):
        return None
    return "header" if _legacy_gemini_header(_section_blocks(text)) is not None else "dotted"


def migrate_gemini_section(text: str, template_text: str) -> tuple[str, dict[str, bool] | None]:
    """Replace a retired ``[components.gemini]`` section with ``[components.antigravity]``.

    Returns ``(new text, migrated values)``; ``text`` comes back unchanged when
    it has no Gemini section, so a second run is a no-op. The new section is the
    starter config's, commented, with each key a Gemini key maps to set to that
    key's value, followed by the user's own comment lines from the old section.
    A config that already declares the Antigravity section keeps it as written
    and only loses the Gemini one; the values then come back as None.
    A table written as dotted keys has no header line to rewrite, so it is left
    unchanged with a stderr warning asking for a manual migration.
    """
    components = parse_config_toml(text).get("components")
    legacy = components.get("gemini") if isinstance(components, dict) else None
    if not isinstance(legacy, dict):
        return text, {}
    blocks = _section_blocks(text)
    legacy_header = _legacy_gemini_header(blocks)
    if legacy_header is None:
        print(DOTTED_GEMINI_WARNING, file=sys.stderr)
        return text, {}
    legacy_block = blocks[legacy_header]
    migrated: dict[str, bool] | None = None
    if ANTIGRAVITY_SECTION in blocks:
        replacement = ""
    else:
        migrated = {
            GEMINI_TO_ANTIGRAVITY_COMPONENTS[key]: value
            for key, value in legacy.items()
            if key in GEMINI_TO_ANTIGRAVITY_COMPONENTS and isinstance(value, bool)
        }
        replacement = _section_blocks(template_text)[ANTIGRAVITY_SECTION]
        for key, value in migrated.items():
            replacement = re.sub(
                rf"(?m)^{key} = (?:true|false)$",
                f"{key} = {str(value).lower()}",
                replacement,
            )
        own_comments = [
            line.strip()
            for line in legacy_block.splitlines()
            if line.strip().startswith("#") and line.strip() not in _RETIRED_GEMINI_COMMENTS
        ]
        if own_comments:
            replacement = replacement.rstrip("\n") + "\n\n" + "\n".join(own_comments) + "\n"
        # Keep the blank lines that separated the old section from the next.
        trailing = legacy_block[len(legacy_block.rstrip("\n")) :] or "\n"
        replacement = replacement.rstrip("\n") + trailing
    parts = [replacement if header == legacy_header else body for header, body in blocks.items()]
    return "".join(parts), migrated


def migrate_gemini_config(
    destination: Path, template_name: str
) -> tuple[dict[str, bool] | None] | None:
    """Rewrite the destination config's ``[components.gemini]``; None when it has none.

    Otherwise a one-item tuple holding `migrate_gemini_section`'s values: a dict
    of migrated keys, or None when an existing Antigravity section was kept.
    """
    path = destination / CONFIG_PATH
    text = read_config_text(path)
    config = build_config(parse_config_toml(text), exists=True)
    template_text = default_config_text(
        template_name, config.include_readme, config.platform or "none"
    )
    updated, migrated = migrate_gemini_section(text, template_text)
    if updated == text:
        return None
    write_config_text(path, updated)
    return (migrated,)


def gemini_section_form(destination: Path) -> str | None:
    """`gemini_table_form` of the destination config; None when unreadable or absent."""
    path = destination / CONFIG_PATH
    try:
        return gemini_table_form(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ConfigError):
        return None


def has_gemini_section(destination: Path) -> bool:
    """Whether the destination config still declares the retired Gemini section."""
    return gemini_section_form(destination) is not None


def path_within(path: str, prefix: str) -> bool:
    """Whether ``path`` is ``prefix`` itself or a descendant directory entry of it."""
    return path == prefix or path.startswith(f"{prefix}/")


def path_matches(path: str, pattern: str) -> bool:
    """Whether ``path`` matches an exclude ``pattern``: a fnmatch glob, or ``prefix/**`` for a subtree."""
    normalized = pattern.strip().replace("\\", "/")
    if not normalized:
        return False
    if normalized.endswith("/**"):
        return path_within(path, normalized[:-3])
    return fnmatch.fnmatch(path, normalized)


def _disabled_by_component(
    relative: str,
    components: dict[str, bool],
    component_paths: dict[str, list[str]],
) -> bool:
    for component, enabled in components.items():
        if enabled:
            continue
        for component_path in component_paths.get(component, []):
            if path_within(relative, component_path):
                return True
    return False


def component_disabled(relative: str, config: RavenConfig) -> bool:
    """Whether ``relative`` falls under a component disabled globally or for one agent adapter."""
    return any(
        _disabled_by_component(relative, components, component_paths)
        for components, component_paths in [
            (config.components, COMPONENT_PATHS),
            (config.claude_components, CLAUDE_COMPONENT_PATHS),
            (config.codex_components, CODEX_COMPONENT_PATHS),
            (config.antigravity_components, ANTIGRAVITY_COMPONENT_PATHS),
        ]
    )


def antigravity_component_excluded(relative: str, config: RavenConfig) -> bool:
    """Whether ``relative`` falls under a disabled Antigravity adapter component."""
    return _disabled_by_component(
        relative, config.antigravity_components, ANTIGRAVITY_COMPONENT_PATHS
    )


PLATFORM_GATED_SKILLS: dict[str, str] = {
    "raven-github-issues": "github",
    "raven-gitlab-issues": "gitlab",
}

_TEMPLATE_GATED_SKILLS: dict[str, str] = {
    "raven-dotfiles": "dotfiles",
}


def platform_excluded(relative: str, config: RavenConfig) -> bool:
    """Exclude issue-tracker skills that don't match the configured platform.

    Skills under .agents/skills/<name> (and their derived .claude/skills/<name>
    twins) are gated: raven-github-issues requires platform=github, and
    raven-gitlab-issues requires platform=gitlab.  Both are excluded when
    platform is "none" or unset (``None``) -- for install-time purposes,
    unset is treated identically to explicit "none".  This exclusion only
    prevents new installations; it does not decide what happens to a
    previously-installed skill that is now excluded here.  That is a distinct
    decision -- the skill is still shipped by the template, just no longer
    selected by this config -- handled by
    ``raven_lib.deactivated.classify_deactivated``, which never treats a
    config-gated file as an orphan (see ``orphans.shipped_relatives``), and
    additionally never fires on an unset (as opposed to explicit) platform
    value (see ``deactivated._platform_gated``).
    """
    effective_platform = config.platform or "none"
    for skill_name, required_platform in PLATFORM_GATED_SKILLS.items():
        is_this_skill = path_within(relative, f".agents/skills/{skill_name}") or path_within(
            relative, f".claude/skills/{skill_name}"
        )
        if is_this_skill and effective_platform != required_platform:
            return True
    return False


def template_excluded(relative: str, config: RavenConfig) -> bool:
    """Exclude skills that only apply to a specific template type.

    Skills under .agents/skills/<name> (and their .claude/skills/<name> twins)
    are gated by template: raven-dotfiles requires template=dotfiles.
    """
    for skill_name, required_template in _TEMPLATE_GATED_SKILLS.items():
        is_this_skill = path_within(relative, f".agents/skills/{skill_name}") or path_within(
            relative, f".claude/skills/{skill_name}"
        )
        if is_this_skill and config.template != required_template:
            return True
    return False


def config_excluded(relative: str, config: RavenConfig) -> bool:
    """Whether config excludes ``relative``: by component, platform gate, template gate, or glob."""
    if component_disabled(relative, config):
        return True
    if platform_excluded(relative, config):
        return True
    if template_excluded(relative, config):
        return True
    return any(path_matches(relative, pattern) for pattern in config.exclude_paths)


def _upsert_key(
    text: str, section: str, key: str, new_line: str, new_section_prefix: str = ""
) -> str:
    """Set ``key`` in ``[section]`` to the single line ``new_line``, replacing its whole value.

    A header with no such key gets the line right after it; no header appends a
    new section, preceded by ``new_section_prefix``.
    """
    lines = text.splitlines(keepends=True)
    in_section = False
    header_idx: int | None = None
    for first, last, path, found in _statements(lines):
        if path is not None:
            in_section = path == (section,)
            if in_section and header_idx is None:
                header_idx = first
        elif in_section and found == key:
            lines[first : last + 1] = [new_line]
            return "".join(lines)
    if header_idx is not None:
        lines.insert(header_idx + 1, new_line)
    else:
        suffix = "" if (not text or text.endswith("\n")) else "\n"
        lines.append(f"{suffix}\n{new_section_prefix}[{section}]\n{new_line}")
    return "".join(lines)


def replace_platform_line(text: str, platform: str) -> str:
    """Return config text with the active [issue_tracker] platform value upserted.

    Pure: rewrites only the active ``platform`` key inside the
    ``[issue_tracker]`` section, leaving commented examples and other sections
    untouched.  When the section exists but has no active platform key the line
    is inserted right after the section header.  When the section is absent it
    is appended at the end of the file.
    """
    return _upsert_key(text, "issue_tracker", "platform", f'platform = "{platform}"\n')


#: Written above a newly created `[mcp]` section, so an install that predates the
#: starter config's commented example still learns what the key means.
_MCP_SECTION_COMMENT = (
    "# Opt-in MCP servers Raven writes into .mcp.json, .codex/config.toml and\n"
    "# .agents/plugins/raven/mcp_config.json. Raven ships only Semgrep by default.\n"
    '# A missing key means "not decided yet"; `optional = []` records the decision\n'
    '# "none". Known names:\n'
    '# "gitnexus". Change it with `raven upgrade --keep-mcp NAME` or `--drop-mcp NAME`.\n'
)


def replace_optional_mcp_line(text: str, names: list[str]) -> str:
    """Return config text with ``[mcp] optional`` upserted to ``names``.

    Pure, and shaped like `replace_platform_line`: replaces the whole value of
    the first uncommented ``optional`` key inside a real ``[mcp]`` header
    (every line of a multi-line array), so the commented example in the
    starter config is never mistaken for a decision. A header with no active
    key gets the line right after it; no header at all appends a new ``[mcp]``
    section at the end of the file.
    """
    return _upsert_key(
        text,
        "mcp",
        "optional",
        f"optional = {json.dumps(list(names))}\n",
        _MCP_SECTION_COMMENT,
    )


def _lookup(parsed: dict[str, object], section: str, key: str) -> object:
    table = parsed.get(section)
    return table.get(key) if isinstance(table, dict) else None


def update_config_optional_mcp(config_path: Path, names: list[str]) -> None:
    """Record the user's `[mcp] optional` decision in ``config_path``."""
    text = read_config_text(config_path)
    write_config_text(
        config_path,
        replace_optional_mcp_line(text, names),
        lambda parsed: _lookup(parsed, "mcp", "optional") == names,
    )


def _update_config_platform(config_path: Path, platform: str) -> None:
    """Replace the active platform value in [issue_tracker] section of config."""
    text = read_config_text(config_path)
    write_config_text(
        config_path,
        replace_platform_line(text, platform),
        lambda parsed: _lookup(parsed, "issue_tracker", "platform") == platform,
    )
