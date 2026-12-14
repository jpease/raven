# Raven Agent Compatibility

Raven keeps one source of truth and adds thin compatibility layers for individual agent clients. This doc lists each adapter's files and the maintenance rules; `raven-agent-asymmetries.md` classifies every adapter file and records the deliberate gaps between harnesses.

## Canonical Files

These files are agent-neutral and should remain the source of truth:

- `AGENTS.md`: root instructions loaded by compatible agents.
- `.agents/skills/raven-*/`: reusable skills loaded on demand.
- `.claude/docs/raven-*.md`: shared Raven reference documents. The path is Claude-shaped today, but the content is intended to be reusable across agents.

Do not duplicate canonical guidance into agent-specific files unless the target client requires a different schema.

## Claude Code Adapter

Claude-specific files:

- `CLAUDE.md`: a plain one-line file importing `AGENTS.md` (`@AGENTS.md`), not a symlink — a symlink breaks on a Windows checkout without symlink support.
- `.claude/skills`: a per-file copy of `.agents/skills`, for the same reason. The same skill therefore exists at two paths: `.agents/skills` is the one to edit, and `raven upgrade` refreshes the `.claude/skills` copy from it — editing the copy does not change `.agents/skills`.
- `.claude/agents/raven-*.md`: Claude Code subagents.
- `.claude/hooks/raven-*.py`: Claude Code hook scripts.
- `.claude/rules/raven-*.md`: Claude Code rules. `raven-comments.md` and `raven-prose.md` load at launch; a language rule carries `paths:` frontmatter and loads when Claude reads or edits a matching file. Codex and Antigravity do not load `.claude/rules/`; `AGENTS.md` points them at the language rule and carries the security rules itself.
- `.claude/settings.json`: Claude Code hook wiring.

### Why no shipped skill pins `model:`

Claude Code's `model:` skill frontmatter is **turn-scoped, not skill-scoped**: "The override
applies for the rest of the current turn and is not saved to settings; the session model
resumes on your next prompt" (`code.claude.com/docs/en/skills.md`, fetched 2026-08-13).

So `model: haiku` on a skill does not buy a cheap skill — it downgrades every step that
follows it in the same turn. For Raven's skills that is precisely backwards: they are
procedures that precede work rather than conclude it. Even the end-of-unit skills are
not terminal — a commit is routinely followed by more work in the same turn. The field
is removed from every shipped skill, and `tests/test_skills.py::SkillModelOverrideTests`
fails if one reappears without a registered reason.

A skill that genuinely wants a smaller model should use `context: fork`, which scopes the
model to a forked subagent instead of the caller's turn. This is a Claude-only field —
Codex reads the same `SKILL.md` and ignores it, so pinning a model here also made the two
harnesses behave differently for no stated reason.

## Codex Adapter

Codex-specific files:

- `.codex/config.toml`: Codex project config, including subagent concurrency defaults and MCP servers. `agents.max_concurrent_threads_per_session` is pinned deliberately, so Raven's behavior does not drift when Codex changes its own default. It replaced `max_threads`, now a legacy alias that is reported to error under Codex's `multi_agent_v2`, and `max_depth`, which V2 ignores (both verified against the Codex config reference, 2026-09-02).
- `.codex/agents/raven-*.toml`: Codex custom agents. A custom agent runs with the parent session's sandbox and approval settings, and its file cannot make it read-only. Raven's Codex reviewers avoid edits through their instructions and the `raven-pre-edit-guard` hook. `raven-prose-reviewer` also sets `features.shell_tool = false`. See the [Codex subagents docs](https://developers.openai.com/codex/subagents).
- `.codex/hooks.json`: Codex hook wiring.
- `.codex/hooks/raven-*.py`: Codex hook scripts.
- `.codex/rules/raven.rules`: Codex command approval rules.
- `.codex/scripts/raven-*.py`: Codex helper scripts.

Every file under `.codex/` is inert until the project is trusted. Codex loads a project's
`.codex/` layer — config, hooks, rules, and custom agents — only for a project whose
`[projects."<path>"] trust_level = "trusted"` entry exists in the user's `config.toml`, which
the TUI writes when the user accepts the trust prompt; a `-c projects.<path>.trust_level`
command-line override does not grant it. `AGENTS.md` and `.agents/skills` load regardless of trust.

Each hook additionally needs a one-time review in `/hooks`, keyed on the hook's hash, so an
upgraded `hooks.json` goes back to skipped until reviewed again. Verified live against
codex-cli 0.152.1 on 2026-09-02: a SessionStart hook in an untrusted throwaway repository
never ran; the same hook in a trusted tree did. `raven doctor` checks trust
(`doctor.codex.untrusted`) but cannot see the hook review.

Codex reads `.agents/skills` directly, so Raven does not install a `.codex/skills` copy.
Per the Codex skills documentation, "Codex scans `.agents/skills` in every directory from
your current working directory up to the repository root," loading each subdirectory that
contains a `SKILL.md` with `name` and `description` frontmatter. The canonical skills are
therefore live for Codex, not inert files, and the shared `AGENTS.md` can safely instruct
every harness to invoke `raven-*` skills; Antigravity CLI reads `.agents/skills` the same way.

- Source: <https://developers.openai.com/codex/skills>
- Last verified: 2026-07-02 (Codex CLI skills GA; feature present in the 2026-06-22
  changelog, v0.142.0). Re-verify against the source if this ages past the doc-freshness
  window in `scripts/self-check.py`.

## Antigravity CLI Adapter

Antigravity CLI (`agy`) replaced Gemini CLI. Its contract is the `agy-customizations` builtin skill shipped with agy 1.5.30. agy reads `AGENTS.md` and `.agents/skills` itself, so Raven installs no `GEMINI.md` and no skills copy. Every file below is off by default under `[components.antigravity]`:

- `.agents/hooks.json`: hook wiring; agy runs each command from `.agents/`.
- `.agents/hooks/raven-agy-hook.py`: the only agy-specific hook code. It turns agy's payload into Claude Code's, runs the shared hook, and returns `decision`/`reason` or `injectSteps`. It never returns `allow`, which would skip agy's prompt, and it fails open.
- `.agents/hooks/raven-*.py`, `raven-run-hook.sh` and `.agents/scripts/raven-*.py`: symlinks into `common/.claude/`.
- `.agents/agents/raven-*.md`: subagents with a pinned `tools:` list, since agy has no denylist field. Agents that use LSP or a code index set `inheritMcp: true`, which also exposes MCP write tools. So `raven-agy-hook.py subagent-mcp-guard` denies a subagent the MCP tools in Claude's `disallowedTools`: LSP `edit_file` and `rename_symbol`, GitNexus `rename`. agy names no subagent, but a subagent's `conversationId` differs from its `rootConversationId`.
- `.agents/plugins/raven/`: a workspace plugin whose `mcp_config.json` is rendered at install time. agy reads `mcp_config.json` only globally or from a plugin, and namespaces the servers (`raven_semgrep`).

Not ported: the command policy file (`raven-pre-bash-guard.py` covers the same commands), the Bash output truncator and RTK hint (agy's `PostToolUse` input carries no tool result), and every context-only warning, since agy's `PreToolUse` has no context channel: the test-scope nudge and the edit guard's `warn` tiers (lockfiles and other high-churn paths, `protected_paths_decision = "warn"`).

Interactive agy runs workspace hooks only in a folder whose exact path is in `trustedWorkspaces`, from the session after the one accepting trust; `raven doctor` warns otherwise (`doctor.antigravity.untrusted`). Print mode needs no trust.

## Maintenance Rules

- Keep `AGENTS.md` and `.agents/skills` canonical.
- Keep adapter files as schema translations, not independent policy documents.
- When a Claude, Codex, and Antigravity adapter describe the same role, update all three in the same Raven change.
- Check the classification table in `raven-agent-asymmetries.md` first. A **unified** file is edited once, under
  `common/.claude/`; a **path-transformed** (schema-translated) file must be edited in
  every tree it exists in. Adding a new adapter file means classifying it — and if it is
  byte-identical across every harness that ships it, unifying it.
- Prefer project config switches over deleting Raven files by hand.
- If a destination project has stronger local guidance, preserve it and merge Raven guidance into the managed block or local agent adapter as appropriate.
