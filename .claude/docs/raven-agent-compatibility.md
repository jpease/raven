# Raven Agent Compatibility

Raven keeps one source of truth and adds thin compatibility layers for individual agent clients.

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
- `.claude/rules/raven-*.md`: Claude Code rules. `raven-comments.md` and `raven-prose.md` load at launch; a language rule carries `paths:` frontmatter and loads when Claude reads or edits a matching file. Codex and Gemini do not load `.claude/rules/`; `AGENTS.md` points them at the language rule and carries the security rules itself.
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

- `.codex/config.toml`: Codex project config, including subagent concurrency defaults and MCP servers. `agents.max_concurrent_threads_per_session` is pinned deliberately, so Raven's behavior stays stable across Codex releases instead of drifting silently if Codex changes its own default — not an oversight to "clean up" as redundant. It replaced `max_threads`, now a legacy alias that is reported to error under Codex's `multi_agent_v2`, and `max_depth`, which V2 ignores (both verified against the Codex config reference, 2026-09-02).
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
never ran; the same hook in a trusted tree did. `raven doctor` cannot see Codex's trust
store, so this is the one adapter-level failure it does not report.

Codex reads `.agents/skills` directly, so Raven does not install a `.codex/skills` copy.
Per the Codex skills documentation, "Codex scans `.agents/skills` in every directory from
your current working directory up to the repository root," loading each subdirectory that
contains a `SKILL.md` with `name` and `description` frontmatter — the exact shape Raven
ships at `.agents/skills/raven-*/SKILL.md`. The canonical skills are therefore live for
Codex, not inert files, and the shared `AGENTS.md` can safely instruct every harness to
invoke `raven-*` skills — Gemini CLI reads `.agents/skills` the same direct way (see the
Gemini CLI Adapter section below).

- Source: <https://developers.openai.com/codex/skills>
- Last verified: 2026-07-02 (Codex CLI skills GA; feature present in the 2026-06-22
  changelog, v0.142.0). Re-verify against the source if this ages past the doc-freshness
  window in `scripts/self-check.py`.

## Gemini CLI Adapter

Gemini-specific files:

- `GEMINI.md`: a plain one-line file importing `AGENTS.md` (`@AGENTS.md`), not a symlink, matching `CLAUDE.md`.
- `.gemini/agents/raven-*.md`: Gemini CLI subagents. Each file declares a `tools:` allowlist, because Gemini CLI gives an unlisted subagent every parent tool and has no denylist field. Edit and rename tools are left out, and `run_shell_command` stays wherever the Claude Code counterpart keeps Bash. A user-added MCP server needs `agents.overrides.<agent>.tools` in user settings, per the [subagent docs](https://github.com/google-gemini/gemini-cli/blob/main/docs/core/subagents.md).
- `.gemini/hooks/raven-*.py` and `raven-run-hook.sh`: Gemini CLI hook scripts (symlinks into `common/.claude/hooks/`).
- `.gemini/policies/raven.toml`: Gemini CLI command approval policy. Gemini CLI currently ignores workspace-tier policy files (https://github.com/google-gemini/gemini-cli/issues/18186), so the `BeforeTool` hooks enforce and the file applies only once upstream enables the tier or a user copies it into `~/.gemini/policies/`.
- `.gemini/scripts/raven-*.py`: Gemini CLI helper scripts (symlinks into `common/.claude/scripts/`).
- `.gemini/settings.json`: rendered at install time from `common/.gemini/settings.json` (hook wiring) and language-template MCP definitions.

Gemini CLI reads `.agents/skills` directly, so Raven does not install a `.gemini/skills` copy (verified against `docs/cli/skills.md`, 2026-09-17).

## Adapter File Classification

Every file that exists under `.claude/`, `.codex/`, and `.gemini/` falls into one of three
categories. Check this table before "fixing" an apparent inconsistency between the
trees — all three are deliberate.

| Category | Meaning | Files |
|---|---|---|
| **Byte-identical (unified)** | One real file under `common/.claude/`; the `.codex/` and `.gemini/` paths are template-internal symlinks to it. Nothing to keep in sync. | `scripts/raven-capability-roster.py`, `scripts/raven-debloat-history.py`, `scripts/raven-review-prose.py`, `scripts/raven-session.py`, `scripts/raven-skeleton.py`, `scripts/raven-tool-check.py`, `hooks/raven-run-hook.sh` (Claude and Gemini), `hooks/raven-post-bash-summarize.py`, `hooks/raven-post-edit-format.py`, `hooks/raven-pre-bash-guard.py`, `hooks/raven-pre-bash-test-scope.py`, `hooks/raven-pre-edit-guard.py` (reads its adapter directory from its install path to pick `ask` on Claude and a context warning on Codex), `hooks/raven-session-checkpoint.py` (computes its own adapter directory at runtime, same pattern as `raven-tool-check.py`, instead of hardcoding one), `hooks/raven-post-bash-truncate.py` (Claude and Gemini), `hooks/raven-pre-read-secret-guard.py` (Claude and Gemini), `hooks/raven-skeleton-read-guard.py` (Claude and Gemini) |
| **Schema-translated** | Same role, different file format required by the harness. Not comparable line-by-line. | `.claude/agents/raven-*.md` ↔ `.codex/agents/raven-*.toml` ↔ `.gemini/agents/raven-*.md`; `.claude/settings.json` ↔ `.codex/hooks.json` ↔ `.gemini/settings.json`; `.claude/skills` as a per-file copy of `.agents/skills` ↔ Codex reading `.agents/skills` directly ↔ Gemini reading `.agents/skills` directly; `CLAUDE.md` ↔ `GEMINI.md` |
| **Intentionally asymmetric** | Exists for one harness only, because the underlying capability does not exist in the other. See Known Asymmetries below. | `hooks/raven-skeleton-read-guard.py`, `hooks/raven-pre-read-secret-guard.py` and `hooks/raven-post-bash-truncate.py` (Claude and Gemini only) and `hooks/raven-post-bash-cwd.py` (Claude only; see Known Asymmetries); `.codex/config.toml` (Codex-only) |

### How the unified files stay unified

The `.codex/` and `.gemini/` entries are symlinks spelled to climb back in through `common/`, e.g.
`common/.codex/scripts/raven-session.py -> ../../../common/.claude/scripts/raven-session.py`.

That spelling is what `should_preserve_symlink` in `scripts/raven_lib/template.py` reads: it
dereferences a symlink — copying real content into the destination — only when the target
matches `(\.\./)+common/`. Any other spelling is preserved *as a symlink* at the
destination. Because `.claude/scripts` and `.codex/scripts` are independently toggleable
components (`[components.claude] scripts = false`), a destination-level link from one
adapter into the other would dangle in exactly the configuration that most needs those
files — a Codex-only install. The shorter `../../.claude/scripts/<name>` resolves to the
same file in the repo and is therefore an easy "simplification" to make by mistake; it is
wrong. Tests in `tests/test_claude_script_symlinks.py` pin both the spelling and the
dereference behavior, and `tests/test_apply.py` installs a Claude-disabled destination to
prove real files arrive.

Consequently these links never reach a destination, so `.raven/manifest.json` records the
installed files as `KIND_FILE`, not `KIND_SYMLINK`. The same holds for the whole template
walk: `.claude/skills` is expanded into per-file copies instead of being installed as a
link, so a destination receives no symlink from the template at all and needs no symlink
support to use what it receives.

`CLAUDE.md` ships as a plain `@AGENTS.md` import so it survives a destination-repo checkout
without symlink support, and `.claude/skills` is copied for the same reason: on such a
checkout git materializes a symlink as a regular file holding the literal target text,
which leaves Claude Code finding no skills at all. The Codex hook and script links were
never in this category: they are template-internal and dereferenced into real files on the
way in. `KIND_SYMLINK` remains only for reading an older manifest; `raven upgrade` unlinks
that legacy `.claude/skills` symlink and prunes its record.

Runtime-derived adapter identity: because one file serves every harness, a unified script
cannot embed its own adapter directory as a literal. `raven-tool-check.py` derives it from
its install layout (`_adapter_directory_from_install_layout`) for both the project root and
the directory named in `--help` and remediation text. Deliberately *not* symlink-resolving:
adapter identity follows the path the script was invoked through rather than where its bytes live.

### Why `.codex/hooks.json` repeats its launcher per hook

It cannot be hoisted into a shared file; this has already been tried. Codex can invoke
a hook with a process cwd outside the project, so the launcher must parse the JSON payload
on stdin to find the project root *before* any relative path resolves — so no relative
path to a shim script resolves either, and Codex offers no project-directory variable
(`$CLAUDE_PROJECT_DIR` is Claude-only, which is why Codex needs the expression at all).

Commit `aa4ec79` replaced a `git rev-parse` wrapper with the inline expression for this
reason. One copy per hook is irreducible without generating `hooks.json` at install time;
the drift guard in `tests/test_agent_hooks.py` makes a missed copy fail loudly instead.
Do not re-file this as duplication to clean up.

On macOS and Linux Codex runs the command as `$SHELL -lc`, so the user's login shell
parses it. The command therefore only asks that shell to start `/bin/sh` with two
single-quoted arguments, a short script and the Python expression, and neither may contain
a single quote. Inside `sh` the script picks `python3`, then `python`, and with neither
prints one line and exits 0. Windows has no `sh`, so each hook also carries
`commandWindows`, the same expression under a bare `python`.

- Source: <https://learn.chatgpt.com/docs/hooks> (`commandWindows`) and
  `codex-rs/hooks/src/engine/command_runner.rs` in `openai/codex` (shell selection).
- Last verified: 2026-12-09, Codex CLI 0.175.0.

## Known Asymmetries

Some Claude and Gemini CLI adapter files intentionally have no Codex counterpart because
the underlying agent capability does not exist in Codex, not because of an oversight.
Recorded here so audits don't re-flag them:

- **`raven-skeleton-read-guard.py`** (the rung-2 skeleton-first read gate, wired to the
  `Read` matcher in `.claude/settings.json` and the `read_file` matcher in
  `.gemini/settings.json`) is byte-identical across `.claude/hooks/` and `.gemini/hooks/`
  (symlinked, see the classification table above) but has no `.codex/hooks/` counterpart
  and no entry in `.codex/hooks.json`. Codex has no discrete, universally matchable `Read`
  tool — its `PreToolUse` hook coverage is `Bash`, `apply_patch`, and MCP calls only, so
  there is nothing to gate the same way. Gemini CLI has a discrete, matchable `read_file`
  tool with `BeforeTool` interception, so it gets the real gate
  (`docs/research/gemini-cli-adapter.md` §3). See `docs/research/hook-read-interception.md`
  for the Claude/Codex capability comparison and the
  [skeleton-first reads plan](https://github.com/jpease/raven/blob/08d18adfb76c6cf54eeb25f873df335d8393df9e/docs/superpowers/plans/2026-06-18-skeleton-first-reads.md)
  for the decision to keep Codex at advisory guidance (rung 0/1) instead of a deny gate.

  Unifying the byte-identical hook scripts must not sweep this one along: giving it a
  `.codex/hooks/` counterpart would wire a gate Codex cannot fire. Its continued absence is
  asserted by `test_deliberately_unlinked_codex_hooks_stay_real_files`, so the asymmetry
  fails loudly if it is ever erased by a well-meaning cleanup rather than a decision.

- **`raven-post-bash-truncate.py`** (the Bash result truncator, wired to the `Bash` matcher
  under `PostToolUse` in `.claude/settings.json` and the `run_shell_command` matcher under
  `AfterTool` in `.gemini/settings.json`) has no Codex counterpart. Claude Code replaces a
  result through `hookSpecificOutput.updatedToolOutput`; Gemini CLI through
  `decision: "deny"` + `reason` (`docs/research/gemini-cli-adapter.md` §3). The Codex hooks
  reference (<https://developers.openai.com/codex/hooks>, read 2026-11-24) says a `PostToolUse`
  hook printing `{"continue": false, "stopReason": ..., "reason": ...}` replaces the result.

  Cause of the earlier miss (2026-11-24). A capture on codex-cli 0.172.0 saw the hook fire and
  the turn continue while the model still received all 400 lines, and recorded "not applied".
  The setup was at fault. Every model in the current catalog declares
  `tool_mode: "code_mode_only"`, so the model never calls `exec_command` directly. It writes a
  JavaScript `exec` cell that calls `tools.exec_command(...)`. The hook still fires on that
  nested call, but Codex returns the original result to the script
  (`PostToolUseFeedbackOutput::code_mode_result` returns `self.original`, in
  `codex-rs/core/src/tools/registry.rs`, near line 391).

  Source evidence, identical across rust-v0.172.0, main and rust-v0.174.0-alpha.1.
  `parse_post_tool_use` (`codex-rs/hooks/src/engine/output_parser.rs`, near line 207) accepts
  `continue: false` plus `reason`. `events/post_tool_use.rs` (near lines 217-231) turns them
  into a feedback message: `reason`, else `stopReason`. `registry.rs` (near lines 1085-1100)
  swaps the model-visible `to_response_item` for that text, or returns an error for
  `decision: "block"`. Both `exec_command` and the other shell paths report
  `tool_name: "Bash"` (`handlers/unified_exec.rs`, `HookToolName::bash()`).

  Live captures (one session each, a `seq 1 400` command, a scratch hook keeping 40 lines).
  The first used an isolated `CODEX_HOME`, `--dangerously-bypass-hook-trust`,
  `web_search=disabled` and a catalog copy setting `tool_mode: "direct"`. Both codex-cli 0.172.0
  (stable) and 0.174.0-alpha.5 delivered the replacement: the model reported 40 lines and the
  rollout's `function_call_output` held only the hook's text. With the default catalog
  (`code_mode_only`) the same run on 0.174.0-alpha.5 gave the model all 400 lines through the
  `exec` cell.

  Conclusion: Raven does not wire the truncator on Codex. Default Code Mode returns the
  original output to the script, so a Codex hook would do nothing for current models. Codex
  relies on its own `tool_output_token_limit`. Revisit if Codex stops defaulting to Code Mode
  or applies the replacement to nested calls. Asserted the same way as the read guard.

## Maintenance Rules

- Keep `AGENTS.md` and `.agents/skills` canonical.
- Keep adapter files as schema translations, not independent policy documents.
- When a Claude, Codex, and Gemini adapter describe the same role, update all three in the same Raven change.
- Check the classification table first. A **unified** file is edited once, under
  `common/.claude/`; a **path-transformed** (schema-translated) file must be edited in
  every tree it exists in. Adding a new adapter file means classifying it — and if it is
  byte-identical across every harness that ships it, unifying it.
- Prefer project config switches over deleting Raven files by hand.
- If a destination project has stronger local guidance, preserve it and merge Raven guidance into the managed block or local agent adapter as appropriate.

- **`.gemini/policies/raven.toml`** is inert today: Gemini CLI disables the Workspace policy tier (https://github.com/google-gemini/gemini-cli/issues/18186), so the file has no effect, while `.codex/rules/raven.rules` and `.claude/rules/raven-security.md` are live. On Gemini the `BeforeTool` hooks in `.gemini/settings.json` carry the enforcement. Do not read the schema-translated pairing as parity.
