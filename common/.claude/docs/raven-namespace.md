# Raven Namespace

Raven-owned files use the `raven-*` namespace wherever the host tool allows it. This leaves destination repositories free to use ordinary names for project-specific guidance without causing update conflicts.

## Raven-Owned Paths

These paths are owned by the Raven template:

- `.agents/skills/raven-*/`
- `.agents/agents/raven-*.md`
- `.agents/hooks/raven-*.py` and `.agents/hooks/raven-run-hook.sh`
- `.agents/scripts/raven-*.py`
- `.agents/plugins/raven/`
- `.claude/rules/raven-*.md`
- `.claude/docs/raven-*.md`
- `.claude/agents/raven-*.md`
- `.claude/hooks/raven-*.py`
- `.claude/scripts/raven-*.py`
- `.codex/agents/raven-*.toml`
- `.codex/hooks/raven-*.py`
- `.codex/rules/raven.rules`
- `.codex/scripts/raven-*.py`
- `.raven/config.toml` (feature flags and platform config; tracked in git)
- `.raven/manifest.json` (machine-written record of installed files and their hashes)
- `.raven/git-hooks/` (the pre-commit and pre-push hooks)
- `.raven/mcp.json` and `.raven/mcp-optional.json` (MCP server definitions the adapter configs are rendered from)
- `.raven/plans/` (the default location `raven-plan` writes durable plans to)
- `.raven/session.md` (gitignored; per-project lifecycle state)
- `.raven/session.lock` (transient; never committed)
- `.raven/session-archive.md` (gitignored; completed unit history)

These integration files are also template-managed, but they cannot be fully namespaced because agents and tools expect these names:

- `AGENTS.md`
- `CLAUDE.md`
- `.mcp.json`
- `.claude/settings.json`
- `.codex/config.toml`
- `.codex/hooks.json`
- `.agents/hooks.json`

Four of these are Raven-owned wholesale: `CLAUDE.md`, `.claude/settings.json`, `.codex/config.toml`, and `.mcp.json`. Each upgrades in place with no guided merge, and a pre-existing hand-written copy takes one-time adoption consent first -- `raven install --adopt <path>` (repeatable, or `--adopt all`), which moves the existing file to `<path>.bak`. `.claude/settings.local.json` is the user's own local-overrides layer and is never touched or shipped by Raven.

`.gitattributes` is a third shape, neither of the above: append-only, never whole-file owned or guided-merged. Most destination repos already have their own `.gitattributes` for reasons unrelated to Raven (binary handling, diff drivers, language-specific normalization), so overwriting it wholesale the way `.claude/settings.json` is overwritten would destroy pre-existing content -- but routing a pre-existing copy through the guided-merge path, the way any file Raven does not own goes, would force a manual merge for a file that is safe to reconcile automatically.

Instead, Raven appends only the `eol=lf` lines missing from the destination's own `.gitattributes`, under a Raven-labeled comment header, on every install and upgrade -- never touching or reordering a line it did not add. The one removal: a retired line (the old blanket `* text=auto`) is dropped from inside Raven's own labeled block on upgrade. Raven pins `eol=lf` only on its shipped paths and never sets a blanket rule, since the last matching line wins and would override the destination's own `-text`/`binary` rules.

`.ignore` is merged the same append-only way. It carries one negation per directory Raven installs guidance into — `.agents/`, `.claude/`, `.codex/`, `.raven/` — because ripgrep, fd and ast-grep share the `ignore` crate and skip a dot-directory unless something un-hides it, so without the file an installed project cannot search its own instructions with the tools this repository's retrieval ladder names first. The one positive line, `.raven/manifest.json`, names a machine-written file, so the merge cannot hide a path the destination was searching before Raven arrived.

A second Raven-labeled block hides per-agent copies: each `raven-*` entry under `.codex/` or `.agents/` hooks and scripts that is byte-identical to its `.claude/` twin, and each `.claude/skills` entry identical to its `.agents/skills` source. The installer regenerates this block from the files on disk at every apply and keeps it last, so a copy whose canonical twin is absent or different stays searchable. Turning a component off leaves its installed files, so a disabled `.claude/` copy keeps its twins hidden until an upgrade changes them; one identical copy stays searchable either way.

Unlike `.gitattributes`, the `.ignore` merge is not gated on a component: the four directories span every component, and `.raven/` exists in any installation. The one destination skipped entirely is the home directory itself, where `.claude/` holds Claude Code's runtime state -- transcripts, job output, plugins, caches -- and un-hiding it would make every search from `$HOME` drag through gigabytes; a subdirectory of home is the ordinary case and still gets the file.

## Rules

- Do not put project-specific guidance in `raven-*` files.
- Project repositories may use ordinary names for their own skills, rules, docs, agents, hooks, and scripts.
- Use nested `AGENTS.md` when the guidance applies only to a directory.
- If project guidance conflicts with template guidance, prefer the more specific project guidance for its scope.
- When reapplying the template, manually merge only files that the apply script reports as changed existing files.
- Use `.claude/docs/raven-agent-compatibility.md` to distinguish canonical Raven content from Claude, Codex, and Antigravity adapter files, and `.claude/docs/raven-agent-asymmetries.md` to check whether an adapter file is unified, schema-translated, or deliberately missing from a harness.

## AGENTS.md Authoring Rules

Use these rules when writing project-specific agent instructions:

- Write operational instructions for agents. Do not write broad human-facing documentation here.
- Place guidance at the most specific directory that fully owns it; move it upward only when shared.
- Keep instructions concise. Every always-loaded line must earn its place by citing the failure it was observed to prevent — a correction someone had to make, a guardrail an agent worked around — never a failure it might prevent.
- Use descriptive, search-friendly prose and stable names instead of brittle path-heavy references.
- Keep content text-only and easy to search. Avoid diagrams, binary content, and formatting that interferes with parsing.
- Prefer default-no: if most tasks in the scope do not need the information, move it to a skill, scoped rule, or reference document.
