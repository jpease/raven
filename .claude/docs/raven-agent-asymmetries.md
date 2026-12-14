# Raven Agent Asymmetries

Where the Claude Code, Codex, and Antigravity CLI adapters differ, and why. The per-adapter file layout and the maintenance rules live in `raven-agent-compatibility.md`.

## Adapter File Classification

Every adapter file under `.claude/`, `.codex/`, and `.agents/` falls into one of three
categories. Check this table before "fixing" an apparent inconsistency between the
trees — all three are deliberate.

| Category | Meaning | Files |
|---|---|---|
| **Byte-identical (unified)** | One real file under `common/.claude/`; the `.codex/` and `.agents/` paths are template-internal symlinks to it. Nothing to keep in sync. | `scripts/raven-capability-roster.py`, `scripts/raven-debloat-history.py`, `scripts/raven-review-prose.py`, `scripts/raven-session.py`, `scripts/raven-skeleton.py`, `scripts/raven-tool-check.py`, `hooks/raven-run-hook.sh` (Claude and Antigravity), `hooks/raven-post-bash-summarize.py`, `hooks/raven-post-edit-format.py`, `hooks/raven-pre-bash-guard.py`, `hooks/raven-pre-bash-test-scope.py`, `hooks/raven-pre-edit-guard.py` (reads its adapter directory from its install path to pick `ask` on Claude and Antigravity and a context warning on Codex), `hooks/raven-session-checkpoint.py` (computes its own adapter directory at runtime, same pattern as `raven-tool-check.py`, instead of hardcoding one), `hooks/raven-pre-read-secret-guard.py` (Claude and Antigravity), `hooks/raven-skeleton-read-guard.py` (Claude and Antigravity) |
| **Schema-translated** | Same role, different file format required by the harness. Not comparable line-by-line. | `.claude/agents/raven-*.md` ↔ `.codex/agents/raven-*.toml` ↔ `.agents/agents/raven-*.md`; `.claude/settings.json` ↔ `.codex/hooks.json` ↔ `.agents/hooks.json`; `.claude/skills` as a per-file copy of `.agents/skills` ↔ Codex and Antigravity reading `.agents/skills` directly; `.mcp.json` ↔ the MCP server tables in `.codex/config.toml` ↔ `.agents/plugins/raven/mcp_config.json`, each rendered at install time from the `.raven/mcp.json` definitions (the agy copy keeps the `lsp` bridge, as Codex does, and rewrites its `.` workspace argument to the repository root) |
| **Intentionally asymmetric** | Exists for one harness only, because the underlying capability does not exist in the other. See Known Asymmetries below. | `hooks/raven-skeleton-read-guard.py`, `hooks/raven-pre-read-secret-guard.py` (Claude and Antigravity only), `hooks/raven-post-bash-truncate.py`, `hooks/raven-post-bash-summarize.py` and `hooks/raven-pre-bash-test-scope.py` (no Antigravity wiring) and `hooks/raven-post-bash-cwd.py` (Claude only; see Known Asymmetries); `.codex/config.toml` apart from its MCP server tables (Codex-only); `.agents/hooks/raven-agy-hook.py` (Antigravity-only: translates agy's hook payload for the shared hooks and hosts `subagent-mcp-guard`) and `.agents/plugins/raven/plugin.json` (Antigravity-only: agy reads a workspace `mcp_config.json` only from a plugin) |

### How the unified files stay unified

The `.codex/` and `.agents/` entries are symlinks spelled to climb back in through `common/`, e.g.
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

Some adapter files intentionally exist for only some harnesses because the underlying agent
capability is missing elsewhere, not because of an oversight. Recorded here so audits don't
re-flag them:

- **`raven-skeleton-read-guard.py`** (the rung-2 skeleton-first read gate, wired to the
  `Read` matcher in `.claude/settings.json` and the `read_file` matcher in
  `.agents/hooks.json`) is byte-identical across `.claude/hooks/` and `.agents/hooks/`
  (symlinked, see the classification table above) but has no `.codex/hooks/` counterpart
  and no entry in `.codex/hooks.json`. Codex has no discrete, universally matchable `Read`
  tool — its `PreToolUse` hook coverage is `Bash`, `apply_patch`, and MCP calls only, so
  there is nothing to gate the same way. Antigravity has a discrete, matchable `read_file`
  tool with `PreToolUse` interception, so it gets the real gate. See `docs/research/hook-read-interception.md`
  for the Claude/Codex capability comparison and the
  [skeleton-first reads plan](https://github.com/jpease/raven/blob/08d18adfb76c6cf54eeb25f873df335d8393df9e/docs/superpowers/plans/2026-06-18-skeleton-first-reads.md)
  for the decision to keep Codex at advisory guidance (rung 0/1) instead of a deny gate.

  Unifying the byte-identical hook scripts must not sweep this one along: giving it a
  `.codex/hooks/` counterpart would wire a gate Codex cannot fire. Its continued absence is
  asserted by `test_deliberately_unlinked_codex_hooks_stay_real_files`, so the asymmetry
  fails loudly if it is ever erased by a well-meaning cleanup rather than a decision.

- **`raven-post-bash-truncate.py`** (the Bash result truncator, wired to the `Bash` matcher
  under `PostToolUse` in `.claude/settings.json`) has no Codex or Antigravity counterpart.
  Claude Code replaces a result through `hookSpecificOutput.updatedToolOutput`. agy's
  `PostToolUse` can replace a result with `overwriteResult` but is not given the result, so
  there is nothing to shrink. The Codex hooks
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

- **`subagent-mcp-guard`** (a mode of `.agents/hooks/raven-agy-hook.py`, wired in
  `.agents/hooks.json`) is Antigravity-only. Claude keeps its subagents off the MCP write
  tools with `disallowedTools` frontmatter in `.claude/agents/raven-*.md`. agy has no
  per-agent tool denylist, and an agent with `inheritMcp: true` receives the write tools
  along with the read tools it needs. The guard therefore denies LSP `edit_file`, LSP
  `rename_symbol`, and GitNexus `rename` to every subagent call, recognized by a
  `conversationId` that differs from the payload's `rootConversationId`.

  agy's payload does not say which subagent is calling, so the guard cannot limit itself to
  Raven's agents: a subagent the user defines loses those three tools too. A main
  conversation keeps them.

