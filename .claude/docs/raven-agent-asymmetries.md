# Raven Agent Asymmetries

Where the Claude Code, Codex, and Antigravity CLI adapters differ, and why. The per-adapter file layout and the maintenance rules live in `raven-agent-compatibility.md`.

## Adapter File Classification

Every adapter file under `.claude/`, `.codex/`, and `.agents/` falls into one of three
categories. Check this table before "fixing" an apparent inconsistency between the
trees — all three are deliberate.

| Category | Meaning | Files |
|---|---|---|
| **Byte-identical (unified)** | The same bytes under `.claude/`, `.codex/` and `.agents/`, each installed as a real file. Nothing to keep in sync. | `scripts/raven-capability-roster.py`, `scripts/raven-debloat-history.py`, `scripts/raven-review-prose.py`, `scripts/raven-session.py`, `scripts/raven-skeleton.py`, `scripts/raven-tool-check.py`, `hooks/raven-run-hook.sh` (Claude and Antigravity), `hooks/raven-post-bash-summarize.py`, `hooks/raven-post-edit-format.py`, `hooks/raven-pre-bash-guard.py`, `hooks/raven-pre-bash-test-scope.py`, `hooks/raven-pre-edit-guard.py` (reads its adapter directory from its install path to pick `ask` on Claude and Antigravity and a context warning on Codex), `hooks/raven-session-checkpoint.py` (computes its own adapter directory at runtime, same pattern as `raven-tool-check.py`, instead of hardcoding one), `hooks/raven-pre-read-secret-guard.py` (Claude and Antigravity), `hooks/raven-skeleton-read-guard.py` (Claude and Antigravity) |
| **Schema-translated** | Same role, different file format required by the harness. Not comparable line-by-line. | `.claude/agents/raven-*.md` ↔ `.codex/agents/raven-*.toml` ↔ `.agents/agents/raven-*.md`; `.claude/settings.json` ↔ `.codex/hooks.json` ↔ `.agents/hooks.json`; `.claude/skills` as a per-file copy of `.agents/skills` ↔ Codex and Antigravity reading `.agents/skills` directly; `.mcp.json` ↔ the MCP server tables in `.codex/config.toml` ↔ `.agents/plugins/raven/mcp_config.json`, each rendered at install time from the `.raven/mcp.json` definitions (the agy copy keeps the `lsp` bridge, as Codex does, and rewrites its `.` workspace argument to the repository root) |
| **Intentionally asymmetric** | Exists for one harness only, because the underlying capability does not exist in the other. See Known Asymmetries below. | `hooks/raven-skeleton-read-guard.py`, `hooks/raven-pre-read-secret-guard.py` (Claude and Antigravity only), `hooks/raven-post-bash-truncate.py`, `hooks/raven-post-bash-summarize.py` and `hooks/raven-pre-bash-test-scope.py` (no Antigravity wiring) and `hooks/raven-post-bash-cwd.py` (Claude only; see Known Asymmetries); `.codex/config.toml` apart from its MCP server tables (Codex-only); `.agents/hooks/raven-agy-hook.py` (Antigravity-only: translates agy's hook payload for the shared hooks and hosts `subagent-mcp-guard`) and `.agents/plugins/raven/plugin.json` (Antigravity-only: agy reads a workspace `mcp_config.json` only from a plugin) |

### No symlinks in a destination

Raven installs no symlinks. Each adapter directory gets real copies, so turning off
`.claude/` (`[components.claude] scripts = false`) leaves a Codex-only install with working
files. `CLAUDE.md` ships as a plain `@AGENTS.md` import and `.claude/skills` as per-file
copies because on a checkout without symlink support, git materializes a
symlink as a regular file holding the literal target text, which leaves Claude Code finding
no skills at all. `raven upgrade` unlinks a legacy `.claude/skills` symlink.

Because one file serves every harness, a unified script derives its adapter directory from
the path it was invoked through, so `.codex/scripts/raven-tool-check.py` names `.codex/` in
its help and remediation text.

### Why `.codex/hooks.json` repeats its launcher per hook

It cannot be hoisted into a shared file; this has already been tried. Codex can invoke
a hook with a process cwd outside the project, so the launcher must parse the JSON payload
on stdin to find the project root *before* any relative path resolves — so no relative
path to a shim script resolves either, and Codex offers no project-directory variable
(`$CLAUDE_PROJECT_DIR` is Claude-only, which is why Codex needs the expression at all).

One copy per hook is irreducible without generating `hooks.json` at install time.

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
capability is missing elsewhere; none of them is an oversight. Recorded here so audits don't
re-flag them:

- **`raven-skeleton-read-guard.py`** (the rung-2 skeleton-first read gate, wired to the
  `Read` matcher in `.claude/settings.json` and the `read_file` matcher in
  `.agents/hooks.json`) is byte-identical across `.claude/hooks/` and `.agents/hooks/`
  (symlinked, see the classification table above) but has no `.codex/hooks/` counterpart
  and no entry in `.codex/hooks.json`. Codex has no discrete, universally matchable `Read`
  tool — its `PreToolUse` hook coverage is `Bash`, `apply_patch`, and MCP calls only, so
  there is nothing to gate the same way. Antigravity has a discrete, matchable `read_file`
  tool with `PreToolUse` interception, so it gets the real gate. Codex stays at advisory
  guidance (rung 0/1). Giving the guard a `.codex/hooks/` counterpart would wire a gate
  Codex cannot fire.

- **`raven-post-bash-truncate.py`** (the Bash result truncator, wired to the `Bash` matcher
  under `PostToolUse` in `.claude/settings.json`) has no Codex or Antigravity counterpart.
  Claude Code replaces a result through `hookSpecificOutput.updatedToolOutput`. agy's
  `PostToolUse` can replace a result with `overwriteResult` but is not given the result, so
  there is nothing to shrink. The Codex hooks
  reference (<https://developers.openai.com/codex/hooks>, read 2026-11-24) says a `PostToolUse`
  hook printing `{"continue": false, "stopReason": ..., "reason": ...}` replaces the result.
  Under Codex's default Code Mode (codex-cli 0.172.0 through 0.174.0-alpha.5) the model runs
  shell commands from a script cell, and Codex returns the original result to that script, so
  the replacement never reaches the model.

  Raven does not wire the truncator on Codex; Codex relies on its own
  `tool_output_token_limit`. Revisit if Codex stops defaulting to Code Mode or applies the
  replacement to nested calls.

- **`subagent-mcp-guard`** (a mode of `.agents/hooks/raven-agy-hook.py`, wired in
  `.agents/hooks.json`) is Antigravity-only. Claude keeps its subagents off the MCP write
  tools with `disallowedTools` frontmatter in `.claude/agents/raven-*.md`. agy has no
  per-agent tool denylist, and an agent with `inheritMcp: true` receives the write tools
  along with the read tools it needs. The guard therefore denies LSP `edit_file` and
  LSP `rename_symbol` to every subagent call, recognized by a
  `conversationId` that differs from the payload's `rootConversationId`.

  agy's payload does not say which subagent is calling, so the guard cannot limit itself to
  Raven's agents: a subagent the user defines loses those three tools too. A main
  conversation keeps them.

## Claude Code Cloud Sessions And Project Threads

A cloud session starts from a fresh clone, and how much of Raven runs there depends on how it
was started. "Project thread" here means a cloud thread; one run on your own computer uses that
machine's settings, hooks and permission rules.

| Raven piece | Cloud session, one repository | Cloud session, several repositories | Project thread |
|---|---|---|---|
| `CLAUDE.md` | Loaded | Loaded | Loaded |
| `.claude/settings.json` hooks: the guards, the formatter, the session roster | Run | Do not run | Do not run |
| `permissions.deny` and `ask` | Apply | Do not apply | Do not apply |
| `permissions.allow` | Does not apply | Does not apply | Does not apply |
| Git hooks | Installed at session start | Not installed | Not installed |
| `~/.claude/settings.json` on your machine | Not read | Not read | Not read |

- Adding a second repository to a running session drops it to the several-repositories column.
- The table describes Anthropic-hosted environments. A self-hosted one can differ.
- Sources: <https://code.claude.com/docs/en/cloud-environments#what-carries-over-from-your-setup>,
  <https://code.claude.com/docs/en/settings#settings-in-cloud-sessions> and
  <https://code.claude.com/docs/en/claude-projects#what-threads-pick-up-from-your-repositories>.
- Last verified: 2026-12-28, from the documentation. A one-repository session on Claude Code
  2.1.358 was also observed to run the roster and the Bash guard, with every hook slot empty
  before the install above existed. On 2026-12-29 a new one reported installing all three shims,
  and a Project thread had no roster and no shims, and ran `git reset --hard HEAD` unblocked. Its
  `AGENTS.md`, skills and subagents did load. The several-repositories column is unobserved.

### Git hooks in a fresh clone

Git never clones `.git/hooks/`. When `CLAUDE_CODE_REMOTE` is `true`,
`raven-capability-roster.py` writes Raven's shim into each empty hook slot at session start and
says so in the roster. It leaves an existing hook alone, and any `core.hooksPath` such as
husky's. On your own machine it reports missing hooks and writes nothing.

Where settings hooks do not run, nothing installs the shims, and `AGENTS.md` tells the agent to
do it. Before the first commit, run
`CLAUDE_CODE_REMOTE=true python3 .claude/scripts/raven-capability-roster.py < /dev/null` from
the repository root.

The `pre-commit` and `pre-push` hooks skip the `just` gates where `just` is not installed. The
checks under `.raven/git-hooks/lib/` still run. Install `just` in the environment's setup script
to get the rest.
