"""Shared path, component-map, and marker constants for the installer/upgrader.

Values here are the single source of truth other modules read from -- for example
``COMPONENT_PATHS`` drives both what `apply`/`plan` copy and what `config` gates --
so a path or component name that needs to change belongs here, not re-typed at the
call site.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Literal, NamedTuple

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EXCLUDES = {"README.md"}
# The complete set of valid `[issue_tracker].platform` config values, and the
# only values `--platform` accepts. Both `cli.py`'s two `--platform`
# `choices=` argparse definitions and `config.py`'s config-value validation
# import this rather than duplicating the set (#173).
VALID_PLATFORMS = ("github", "gitlab", "none")
EXCLUDED_NAMES = {".DS_Store", ".ruff_cache", "__pycache__"}
CONFIG_PATH = Path(".raven") / "config.toml"
MANIFEST_PATH = Path(".raven") / "manifest.json"
MERGE_DIR = Path(".raven") / "merge"
ROOT_INSTRUCTION_FILES = {"AGENTS.md", "CLAUDE.md"}
CLAUDE_PATH = "CLAUDE.md"
SETTINGS_JSON_PATH = ".claude/settings.json"
MCP_JSON_PATH = ".mcp.json"
CODEX_CONFIG_PATH = ".codex/config.toml"
#: Antigravity CLI (`agy`) reads MCP servers only from its global config or
#: from a plugin, so Raven's servers ship in a workspace plugin under
#: `.agents/plugins/`. Its `plugin.json` is a static template file; the
#: `mcp_config.json` beside it is rendered at install time.
ANTIGRAVITY_PLUGIN_DIR = ".agents/plugins/raven"
ANTIGRAVITY_PLUGIN_MANIFEST_PATH = f"{ANTIGRAVITY_PLUGIN_DIR}/plugin.json"
ANTIGRAVITY_MCP_CONFIG_PATH = f"{ANTIGRAVITY_PLUGIN_DIR}/mcp_config.json"
#: Where skills live, and the Claude Code compatibility copy of them. The
#: template ships `.claude/skills` as a symlink to `.agents/skills`, but a
#: destination never receives that link: `entries_for_destination` expands it
#: into a per-file copy of every skill (#274). A symlink here is the shape a
#: Windows checkout without symlink support flattens into a regular file
#: holding the literal target text, which leaves Claude Code finding no skills
#: at all -- the same failure #253 removed from CLAUDE.md.
SKILLS_SOURCE_PATH = ".agents/skills"
SKILLS_COMPAT_PATH = ".claude/skills"


class AdoptableFile(NamedTuple):
    """A destination file Raven can take over outright instead of hand-merging.

    Adoption (#200, #272, #273) moves a pre-existing hand-written file to
    ``backup_path`` and writes Raven's version in its place, on one explicit
    ``--adopt <path>`` consent (or its interactive prompt). It exists because
    a guided merge is the wrong shape for these files: each is either a
    one-line import or a config Raven renders wholesale, so there is nothing
    to hand-merge -- only a "whose file is this?" question.

    ``kind`` decides which classification state adoption resolves, and the two
    are deliberately not interchangeable:

    * ``root_instructions`` (CLAUDE.md) are ordinary managed
      template files, so a pre-existing copy classifies as ``unknown_existing``
      and a diverged tracked one as ``needs_merge``. Adoption covers both --
      the tracked-but-diverged case is how a pre-#253 install's leftover
      symlink is migrated to the plain ``@AGENTS.md`` file.
    * ``config`` files get their own ``needs_adoption`` bucket, which only ever
      holds an *untracked* existing file. A tracked one that diverged is a real
      local edit of content Raven owns, and keeps the guided-merge path.
    """

    path: str
    kind: Literal["root_instructions", "config"]
    #: What Raven puts at this path, said to the user at the consent point.
    summary: str

    @property
    def backup_path(self) -> str:
        """Where adoption moves the user's existing file. Uniform ``.bak`` suffix."""
        return f"{self.path}.bak"


#: Every file `--adopt` accepts, in the order reports list them.
ADOPTABLE_FILES: tuple[AdoptableFile, ...] = (
    AdoptableFile(
        CLAUDE_PATH,
        "root_instructions",
        "Raven installs CLAUDE.md as a one-line file that imports AGENTS.md (`@AGENTS.md`).",
    ),
    AdoptableFile(
        SETTINGS_JSON_PATH,
        "config",
        "Raven owns .claude/settings.json outright; your own local overrides belong in "
        ".claude/settings.local.json, which Raven never touches.",
    ),
    AdoptableFile(
        CODEX_CONFIG_PATH,
        "config",
        "Raven renders .codex/config.toml from its MCP server definitions.",
    ),
    AdoptableFile(
        MCP_JSON_PATH,
        "config",
        "Raven renders .mcp.json from its MCP server definitions.",
    ),
)
ADOPTABLE_BY_PATH: dict[str, AdoptableFile] = {f.path: f for f in ADOPTABLE_FILES}
ADOPTABLE_PATHS: tuple[str, ...] = tuple(f.path for f in ADOPTABLE_FILES)
#: The subset `classify` routes to the `needs_adoption` bucket (see `AdoptableFile`).
ADOPTABLE_CONFIG_PATHS: frozenset[str] = frozenset(
    f.path for f in ADOPTABLE_FILES if f.kind == "config"
)
# .gitattributes and .ignore ship real template files under common/, but are
# never whole-file copied: destination repos usually carry their own for
# reasons unrelated to Raven. Kept out of DEFAULT_EXCLUDES because
# --include-readme toggles that off and would re-enable whole-file copy.
# `is_excluded` checks these unconditionally; `blocks.ensure_gitattributes_lines`
# and `blocks.ensure_ignore_lines` merge their required lines into the
# destination's file, the idempotent-append shape `_ensure_gitignored` uses.
GITIGNORE_PATH = ".gitignore"
GITATTRIBUTES_PATH = ".gitattributes"
IGNORE_PATH = ".ignore"
MERGE_ONLY_TEMPLATE_PATHS = {GITATTRIBUTES_PATH, IGNORE_PATH}
# Root files Raven edits in place without shipping them as template entries.
# Each is merged through its final path, so none may be a symlink. `[exclude]`
# in the config turns off the merge into any of them.
MERGE_ONLY_WRITE_PATHS = (GITIGNORE_PATH, GITATTRIBUTES_PATH, IGNORE_PATH)
# Internal template assets used as input to install-time renderers (e.g. MCP
# server definitions) that must never be copied to the destination repository.
MCP_DEFINITION_PATH = ".raven/mcp.json"
INTERNAL_TEMPLATE_PATHS = {MCP_DEFINITION_PATH}
RAVEN_BLOCK_BEGIN = "<!-- RAVEN:BEGIN -->"
RAVEN_BLOCK_BEGIN_RE = re.compile(r"<!-- RAVEN:BEGIN(?: sha256=([a-f0-9]{64}))? -->")
RAVEN_BLOCK_END = "<!-- RAVEN:END -->"
DEFAULT_COMPONENTS = {
    "root_instructions": True,
    "skills": True,
    "agents": True,
    "hooks": True,
    "rules": True,
    "docs": True,
    "scripts": True,
    "mcp": True,
    "settings": True,
    "tool_configs": True,
}
DEFAULT_CLAUDE_COMPONENTS = {
    "settings": True,
    "hooks": True,
    "scripts": True,
    "subagents": True,
    "rules": True,
}
DEFAULT_CODEX_COMPONENTS = {
    "config": True,
    "hooks": True,
    "scripts": True,
    "subagents": True,
    "rules": True,
}
DEFAULT_ANTIGRAVITY_COMPONENTS = {
    "hooks": False,
    "scripts": False,
    "subagents": False,
    "mcp": False,
}
COMPONENT_PATHS = {
    "root_instructions": ["AGENTS.md", "CLAUDE.md"],
    "skills": [".agents/skills", ".claude/skills"],
    "agents": [".agents/agents", ".claude/agents", ".codex/agents"],
    "hooks": [
        ".agents/hooks",
        ".agents/hooks.json",
        ".claude/hooks",
        ".codex/hooks",
        ".codex/hooks.json",
        ".gitattributes",
        ".raven/git-hooks",
    ],
    "rules": [".claude/rules", ".codex/rules"],
    "docs": [".claude/docs"],
    "scripts": [".agents/scripts", ".claude/scripts", ".codex/scripts"],
    "mcp": [ANTIGRAVITY_PLUGIN_DIR, ".mcp.json"],
    "settings": [
        ".claude/settings.json",
        ".codex/config.toml",
    ],
    "tool_configs": [
        ".credo.exs",
        ".formatter.exs",
        ".golangci.yml",
        ".luacheckrc",
        ".prettierignore",
        ".rubocop.yml",
        ".swift-format",
        ".swiftlint.yml",
        "eslint.config.mjs",
        "prettier.config.mjs",
        "pyproject.toml",
        "rustfmt.toml",
        "stylua.toml",
    ],
}
STARTER_TOOL_CONFIG_PATHS = set(COMPONENT_PATHS["tool_configs"])
# Adapter helper scripts get their own switch rather than riding along with
# `hooks`: skills call them directly (see raven-project-lifecycle,
# raven-tool-bootstrap), so a repo that declines hook enforcement
# still needs the scripts those skills invoke.
CLAUDE_COMPONENT_PATHS = {
    "settings": [".claude/settings.json"],
    "hooks": [".claude/hooks"],
    "scripts": [".claude/scripts"],
    "subagents": [".claude/agents"],
    "rules": [".claude/rules"],
}
CODEX_COMPONENT_PATHS = {
    "config": [".codex/config.toml"],
    "hooks": [".codex/hooks", ".codex/hooks.json"],
    "scripts": [".codex/scripts"],
    "subagents": [".codex/agents"],
    "rules": [".codex/rules"],
}
# Antigravity has no command-policy file and reads AGENTS.md itself, so it has
# no `rules` or `root_instructions` switch. Its `mcp` switch covers the whole
# Raven plugin, whose only content is the MCP server config.
ANTIGRAVITY_COMPONENT_PATHS = {
    "hooks": [".agents/hooks", ".agents/hooks.json"],
    "scripts": [".agents/scripts"],
    "subagents": [".agents/agents"],
    "mcp": [ANTIGRAVITY_PLUGIN_DIR],
}
#: Each `[git_hooks]` toggle and the shipped hooks that act on it.
GIT_HOOK_SETTINGS = {
    "strip_ai_attribution": ("commit-msg",),
    "block_ai_attribution_content": ("pre-commit", "pre-push"),
    "block_gate_relaxation": ("pre-commit",),
    "block_prose_contrast": ("pre-commit",),
    "require_secret_scan": ("pre-commit",),
    "warn_negated_closing_keyword": ("commit-msg",),
}
#: `[components.gemini]` key -> `[components.antigravity]` key, for the keys
#: that have a counterpart. `raven upgrade` rewrites the retired Gemini CLI
#: section through this map; `rules` and `root_instructions` have none.
GEMINI_TO_ANTIGRAVITY_COMPONENTS = {
    "hooks": "hooks",
    "scripts": "scripts",
    "subagents": "subagents",
    "settings": "mcp",
}
#: Every `.raven/config.toml` setting something reads, by table; "" is the top level.
#: `sources` lists the keys of each `[sources.<name>]` table. `doctor` reports
#: anything else, so a new reader's key belongs here.
CONFIG_KEYS = {
    "": frozenset({"schema", "template", "include_readme"}),
    "components": frozenset(DEFAULT_COMPONENTS),
    "components.claude": frozenset(DEFAULT_CLAUDE_COMPONENTS),
    "components.codex": frozenset(DEFAULT_CODEX_COMPONENTS),
    "components.antigravity": frozenset(DEFAULT_ANTIGRAVITY_COMPONENTS),
    # The retired Gemini CLI section, which upgrade still migrates.
    "components.gemini": frozenset(
        {*GEMINI_TO_ANTIGRAVITY_COMPONENTS, "rules", "root_instructions"}
    ),
    "exclude": frozenset({"paths"}),
    "lifecycle": frozenset({"checkpoint_enforcement"}),
    "edit_guard": frozenset({"protected_paths", "protected_paths_decision"}),
    "bash_output": frozenset({"max_lines"}),
    "skeleton": frozenset({"read_gate", "read_gate_threshold_lines"}),
    "issue_tracker": frozenset({"platform"}),
    "git_hooks": frozenset(GIT_HOOK_SETTINGS),
    "hooks": frozenset({"block_secret_reads", "irreversible_commands_decision"}),
    "sources": frozenset({"kind", "required"}),
}
#: Top-level directories that are part of Raven itself rather than an
#: installable template. `list_language_templates` walks the repo root, so a
#: new directory here is offered as a language until it is listed.
NON_TEMPLATE_DIRS = {"common", "docs", "evals", "project-skills", "scripts", "tests"}
KIND_FILE = "file"
KIND_SYMLINK = "symlink"
# Every symlink the template tree under `common/` ships, as `common/`-relative
# POSIX paths. A checkout without symlink support (git for Windows without
# Developer Mode, or `core.symlinks=false`) turns each into a regular file
# holding the target path, which the walk would copy as content; two are Codex
# security hooks that would then fail open. `broken_template_symlinks` turns
# this into an install/upgrade/accept preflight and a `doctor` check; re-cloning
# with symlinks enabled beats guessing at security-hook contents.
# Language templates reach these through directory symlinks, so `common/`
# covers all. Pinned by hand: `test_template.py`'s canary fails until a new
# `common/` symlink is added here.
EXPECTED_TEMPLATE_SYMLINKS = frozenset(
    {
        ".claude/skills",
        ".codex/hooks/raven-post-bash-summarize.py",
        ".codex/hooks/raven-post-edit-format.py",
        ".codex/hooks/raven-pre-bash-guard.py",
        ".codex/hooks/raven-pre-bash-test-scope.py",
        ".codex/hooks/raven-pre-edit-guard.py",
        ".codex/hooks/raven-session-checkpoint.py",
        ".codex/scripts/raven-capability-roster.py",
        ".codex/scripts/raven-debloat-history.py",
        ".codex/scripts/raven-review-prose.py",
        ".codex/scripts/raven-session.py",
        ".codex/scripts/raven-skeleton.py",
        ".codex/scripts/raven-tool-check.py",
        ".agents/hooks/raven-post-edit-format.py",
        ".agents/hooks/raven-pre-bash-guard.py",
        ".agents/hooks/raven-pre-edit-guard.py",
        ".agents/hooks/raven-pre-read-secret-guard.py",
        ".agents/hooks/raven-run-hook.sh",
        ".agents/hooks/raven-session-checkpoint.py",
        ".agents/hooks/raven-skeleton-read-guard.py",
        ".agents/scripts/raven-capability-roster.py",
        ".agents/scripts/raven-debloat-history.py",
        ".agents/scripts/raven-review-prose.py",
        ".agents/scripts/raven-session.py",
        ".agents/scripts/raven-skeleton.py",
        ".agents/scripts/raven-tool-check.py",
    }
)
# The two-line remedy for a flattened checkout, shared verbatim by the CLI
# preflight and the `doctor` finding so a user cannot be told two different
# things about the same condition.
SYMLINK_CHECKOUT_FIX = (
    "re-clone Raven with symlinks enabled: `git config --global core.symlinks true`, "
    "then clone again (an existing flattened checkout cannot be repaired in place). "
    "On Windows, first enable Developer Mode or run git from an elevated shell so it "
    "is permitted to create symbolic links."
)


class LaneClaim(NamedTuple):
    """One lane a Raven skill and an upstream skill both claim.

    ``prefer`` is one of exactly two values, ``"raven"`` or ``"upstream"``.
    There is no third state on purpose: a lane whose owner is unclear does not
    belong in the table yet.
    """

    lane: str
    raven_skill: str
    source: str
    upstream_skill: str
    prefer: str
    reason: str


# Lanes claimed by both a Raven skill and a skill from a declared source.
#
# Declared, never inferred. Name and description similarity would miss the
# cases that matter -- `raven-task-complete` and `verification-before-completion`
# share no tokens -- and invent ones that do not. A
# row here is an opinion Raven is willing to state and a test can check.
#
# This is data: adding a row requires no code change. A row is evaluated only
# when its `source` is declared in the destination's `.raven/config.toml`, so
# the table being machine-global does not make the report machine-global.
LANE_CLAIMS = (
    LaneClaim(
        "planning",
        "raven-plan",
        "superpowers",
        "writing-plans",
        "raven",
        "durable artifact, interrogation, fresh-context check",
    ),
    LaneClaim(
        "testing",
        "raven-write-tests",
        "superpowers",
        "test-driven-development",
        "raven",
        "repo guards and duplicate-check funnel",
    ),
    LaneClaim(
        "completion",
        "raven-task-complete",
        "superpowers",
        "verification-before-completion",
        "raven",
        "lifecycle checkpoint integration",
    ),
    LaneClaim(
        "review",
        "raven-review-pr",
        "superpowers",
        "requesting-code-review",
        "raven",
        "antipattern registry and Semgrep promotion",
    ),
)


def claude_config_dir() -> Path:
    """Where Claude Code keeps its user-level state, honoring ``CLAUDE_CONFIG_DIR``.

    The single place in ``raven_lib`` that reads that variable: `doctor` looks
    up the plugin registry beneath this directory, and keeping the lookup here
    means a test can point `doctor` at a temp registry by passing a path
    instead of patching the environment or ``Path.home``.

    An empty value is treated as unset -- ``CLAUDE_CONFIG_DIR=""`` in a shell
    profile means "I did not set this", not "resolve against the filesystem
    root".
    """
    override = os.environ.get("CLAUDE_CONFIG_DIR")
    if override:
        return Path(override)
    return Path.home() / ".claude"


def _any_exists(p: Path) -> bool:
    return p.exists() or p.is_symlink()
