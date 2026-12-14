# Research: Gemini CLI adapter surfaces

Historical: Antigravity CLI replaced Gemini CLI on 2026-12-13; the current adapter is described in `common/.claude/docs/raven-agent-compatibility.md`.

Verifies every Gemini CLI behavior issue #263 lists, ahead of the template work in #262's
child issues. Follows the verification shape `raven-agent-compatibility.md` uses for Codex:
an upstream URL per claim, and a live-run note wherever the docs were silent or ambiguous.

**Gemini CLI version:** `main` branch docs and source, `package.json` reporting
`0.62.0-nightly` at research time; `npm view @google/gemini-cli version` resolves the latest
published (non-nightly) release as `0.60.0`, which is also what `npx -y
@google/gemini-cli@latest` installed for the live runs below.
**Research date:** 2026-09-17.

None of Gemini CLI's docs pages carry their own "as of version X" stamp, so every claim
below is anchored to that date and to the exact file/commit fetched, not to a release note.
Re-verify against the source if this ages past the doc-freshness window noted in
`raven-agent-compatibility.md`.

**Correction (2026-09-18):** the Hooks section originally concluded that workspace folder
trust does not yet gate project-level hook loading, based on a TODO comment scoped more
narrowly than that conclusion assumed. A follow-up live run plus a direct read of
`hookRegistry.ts` found the opposite: folder trust does gate project-level hook loading
today. See "Project-level hooks are gated by folder trust" below.

**Addendum (2026-09-18, for #270):** the Skills section originally covered discovery and
format only. Added the `activate_skill` tool-call finding below, needed to state the
correct per-harness skill-invocation cost in `AGENTS.md`.

## 1. Instructions: `GEMINI.md` and `@import`

**A bare `@AGENTS.md` resolves identically to `@./AGENTS.md`.** Confirmed two ways:

- Source: the import scanner (`findImports` in
  [`packages/core/src/utils/memoryImportProcessor.ts`](https://github.com/google-gemini/gemini-cli/blob/main/packages/core/src/utils/memoryImportProcessor.ts))
  accepts an import path starting with `.`, `/`, or any letter — `AGENTS.md` passes the same
  validation as `./AGENTS.md` — and then resolves it with `path.resolve(fileBasePath,
  importPath)`. Node's `path.resolve` treats a bare relative segment and a `./`-prefixed one
  identically, so the two spellings produce the same resolved path.
- Live run: a scratch project with `GEMINI.md` containing only `@AGENTS.md` and a sibling
  `AGENTS.md` loaded without error — debug output logged
  `[MemoryDiscovery] Successfully read and processed imports: <path>/GEMINI.md`, with a
  processed length reflecting the inlined `AGENTS.md` content. No `ENOENT` or unresolved-
  import warning appeared for that import (a real `ENOENT` did appear in the same run, for an
  unrelated `@MainActor` import inside this machine's pre-existing global `~/.gemini/GEMINI.md`,
  which confirms the tool does report a failed import distinctly rather than silently
  swallowing it).

**Imports are recursive/transitive.** Per
[`docs/reference/memport.md`](https://github.com/google-gemini/gemini-cli/blob/main/docs/reference/memport.md):
imported files may themselves contain `@path` imports, processed to a default max depth of 5
(configurable), with automatic circular-import detection, and `@`-shaped text inside a code
block or inline code span is excluded from import scanning. Resolution is relative to the
*importing file's own directory* (`basePath`), not the cwd or the invocation root — so a
chain `GEMINI.md` → `docs/a.md` → `@b.md` resolves `b.md` against `docs/`, not the project
root.

Path format: `docs/reference/memport.md` and
[`docs/cli/gemini-md.md`](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/gemini-md.md)
only show `./`, `../`, and absolute-path examples; no restriction to `.md` files is stated,
though every example is Markdown.

Default context filename is `GEMINI.md`; `context.fileName` in `settings.json` accepts a
single string or a string array (`docs/reference/configuration.md`), so a Raven install could
in principle set `context.fileName: ["AGENTS.md"]` instead of shipping a `GEMINI.md` stub —
out of scope for this research task, but relevant to #264/#266.

## 2. Skills

**Gemini CLI reads `.agents/skills/` directly — no `.gemini/skills` symlink is needed.**
Per [`docs/cli/skills.md`](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/skills.md):

- Discovery precedence, lowest to highest: built-in skills → extension skills → user skills
  (`~/.gemini/skills/` or the `~/.agents/skills/` alias) → workspace skills (`.gemini/skills/`
  or `.agents/skills/`).
- Within a tier, `.agents/skills/` takes precedence over `.gemini/skills/` when both exist —
  the reverse of "check `.gemini` first."
- Required format: a `SKILL.md` file with `name` and `description` frontmatter — the same
  shape Raven already ships at `.agents/skills/raven-*/SKILL.md` for Codex.

This mirrors the Codex finding in `raven-agent-compatibility.md`: the canonical skills
directory is live for a third harness with zero adapter file needed. Unlike Codex (which the
compatibility doc says reads `.agents/skills` with no alternate path), Gemini CLI's own
directory is `.gemini/skills`, and `.agents/skills` is documented as an explicit
compatibility alias — so this is a deliberate cross-tool interop point on Gemini's side, not
an incidental scan.

**Skill invocation is a discrete tool call, not a bare file read.** Per
[`docs/cli/skills.md`](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/skills.md)
("How it works"): at session start Gemini CLI injects only each skill's `name` and
`description` into the system prompt (discovery); when a task matches, the model calls the
`activate_skill` tool (activation), the user is shown a consent prompt naming the skill and
the directory it will gain access to, and only on approval is the `SKILL.md` body added to
conversation history and its directory added to the agent's allowed file paths. This is
Claude Code's `Skill`-tool-call model, not Codex's bare directory scan — a skill costs a
step on Gemini CLI, the same class of cost as on Claude Code, not a file read the way it is
on Codex.

## 3. Hooks

**Gemini CLI has a hooks system**, documented at
[`docs/hooks/reference.md`](https://github.com/google-gemini/gemini-cli/blob/main/docs/hooks/reference.md)
and [`docs/hooks/writing-hooks.md`](https://github.com/google-gemini/gemini-cli/blob/main/docs/hooks/writing-hooks.md).

- **Events:** `BeforeTool`, `AfterTool` (tool lifecycle); `BeforeAgent`, `AfterAgent`;
  `BeforeModel`, `BeforeToolSelection`, `AfterModel`; `SessionStart`, `SessionEnd`,
  `Notification`, `PreCompress`.
- **Stdin payload:** every event gets `{session_id, transcript_path, cwd, hook_event_name,
  timestamp}`. `BeforeTool`/`AfterTool` add `tool_name`, `tool_input`, `mcp_context`,
  `original_request_name`; `AfterTool` adds `tool_response`; `SessionStart` adds `source`
  (`"startup" | "resume" | "clear"`); `SessionEnd` adds `reason`.
- **Tool-name matcher values:** discrete built-in names, not bundled categories — e.g.
  `read_file`, `run_shell_command`; MCP tools are `mcp_<server>_<tool>`. Matchers support
  regex (`read_.*`). Verified 2026-11-24 against
  [`docs/reference/tools.md`](https://github.com/google-gemini/gemini-cli/blob/main/docs/reference/tools.md)
  and `packages/core/src/tools/definitions/base-declarations.ts`: edit tools are `write_file` and
  `replace`; read and search tools are `read_file`, `list_directory`, `glob`, `grep_search`;
  shell is `run_shell_command`; MCP tools are `mcp_<server>_<tool>`. `read_many_files` is listed
  in `tools.md` but only runs for user `@path` expansion: `Config.createToolRegistry` in
  `packages/core/src/config/config.ts` never registers it as a model tool.
- **Output schema:** `decision` (`"allow" | "deny"`, alias `"block"`), `reason` (required to
  deny), `systemMessage`, `continue` (false ends the agent loop), `suppressOutput`,
  `stopReason`; plus `hookSpecificOutput.*` per event — `tool_input` override on `BeforeTool`,
  `additionalContext` (additive) or `tailToolCallRequest: {name, args}` (runs a replacement
  tool call) on `AfterTool`. `SessionStart` accepts `hookSpecificOutput.additionalContext`
  (injected as the first history turn); its `systemMessage` is shown to the user only.
- **Exit codes:** `0` success (stdout parsed as JSON), `2` "System Block" (stderr text becomes
  the rejection/replacement reason), anything else is a non-fatal warning and the CLI
  continues.
- **Can `AfterTool` replace the tool's output entirely?** Yes — closer to Claude Code's
  `updatedToolOutput` than to Codex, whose documented `continue: false` replacement reaches the model only
  for direct calls, not under Code Mode (see `.claude/docs/raven-agent-compatibility.md`). `decision: "deny"` +
  `reason` replaces the result text sent to the model; `tailToolCallRequest` replaces it with
  another tool call's result outright. This answers the acceptance-criteria question that
  motivated `raven-post-bash-truncate.py`'s status: Gemini CLI has a real
  counterpart mechanism, and Codex's is documented but bypassed by Code Mode.
- Live run: registering a `SessionStart` hook in a trusted scratch project produced `Hook
  registry initialized with 1 hook entries`, `Expanding hook command: ... (cwd: <project
  dir>)`, and `Hook execution for SessionStart: 1 hooks executed successfully` in debug
  output — the hook fired and its shell command ran with the project directory as its cwd.

### Hook working directory

**Gemini CLI does set a project-directory environment variable: `GEMINI_PROJECT_DIR`.**
Neither hooks doc names it in a dedicated "environment variables" section — it appears only
inside one Node.js example script in `writing-hooks.md` — so this was flagged for live
verification rather than trusted as documented. Live run confirms it's real: the same
`SessionStart` hook, run with `echo $GEMINI_PROJECT_DIR`, printed the project root exactly.
This is Gemini's equivalent of Claude Code's `$CLAUDE_PROJECT_DIR`, and unlike Codex — which
`raven-agent-compatibility.md` documents as having no such variable at all, forcing the
`hooks.json` launcher to parse stdin for the project root before any relative path resolves.
Not independently verified: whether `GEMINI_PROJECT_DIR` stays correct if Gemini CLI is
invoked with a working directory outside the project (the test above ran from inside the
project root, the common case); low priority to chase further unless a template design
depends on the answer.

### Project-level hooks are gated by folder trust (corrected 2026-09-18)

An earlier pass of this research read a `// TODO: loading of hooks based on workspace trust`
comment in
[`packages/cli/src/config/config.ts`](https://github.com/google-gemini/gemini-cli/blob/main/packages/cli/src/config/config.ts)
(directly above `enableHooks: settings.hooksConfig.enabled`) and concluded that workspace
folder trust does not yet gate project-level hook loading. That overgeneralized from a TODO
scoped to the coarse, top-level `enableHooks` flag. **The actual gate lives one layer down,
already shipped, and is both live- and source-confirmed:**

- Live run: a `SessionStart` hook that appends a marker line to a file fired correctly in a
  project explicitly marked `TRUST_FOLDER` (via an isolated `GEMINI_CLI_TRUSTED_FOLDERS_PATH`
  override, so the user's real trust store was never touched) — the marker file was written,
  with debug output showing `Hook execution for SessionStart: 1 hooks executed successfully`.
  The identical hook, same project, with the trust entry set to `DO_NOT_TRUST` or removed
  entirely, never wrote the marker file at all; the run instead logged `Project hooks
  disabled because the folder is not trusted.` and exited before hook registration. Headless
  invocation of the untrusted case refuses even earlier (see §5) and never reaches hook
  initialization either way.
- Source:
  [`packages/core/src/hooks/hookRegistry.ts`](https://github.com/google-gemini/gemini-cli/blob/main/packages/core/src/hooks/hookRegistry.ts),
  `processHooksFromConfig()`:

  ```js
  if (this.config.isTrustedFolder()) {
    this.processHooksConfiguration(configHooks, ConfigSource.Project);
  } else {
    debugLogger.warn('Project hooks disabled because the folder is not trusted.');
  }
  ```

  When untrusted, `processHooksConfiguration` — the call that actually registers
  project-level hooks — is never invoked. This is a real gate, not a warning-only path.

Separately, hooks also pass through a narrower per-hook trust mechanism in
[`packages/core/src/hooks/trustedHooks.ts`](https://github.com/google-gemini/gemini-cli/blob/main/packages/core/src/hooks/trustedHooks.ts):
each hook is individually tracked by a `name:command` key in a global
`~/.gemini/trusted_hooks.json` (`{[projectPath]: string[]}`) — structurally similar to
Codex's per-hook-hash review in `/hooks`. This layers on top of folder trust, not instead of
it: a hook still needs the project folder trusted before this per-hook check is even
reached.

## 4. Command approval / policy engine

**Yes — a TOML rule engine, structurally the closer analog to Codex's `.rules` file than
anything in `settings.json`.** Source:
[`docs/reference/policy-engine.md`](https://github.com/google-gemini/gemini-cli/blob/main/docs/reference/policy-engine.md).

Workspace tier re-verified 2026-11-24 against v0.71.1, still disabled
([#18186](https://github.com/google-gemini/gemini-cli/issues/18186) open).

- Files: `~/.gemini/policies/*.toml` (User tier); admin tier at OS-specific system
  directories, or via `--admin-policy`/`adminPolicyPaths`. **Workspace-tier policy
  (`.gemini/policies/*.toml` at the project level) is documented as currently non-functional**
  — see [issue #18186](https://github.com/google-gemini/gemini-cli/issues/18186) — so Raven's
  adapter cannot ship a project-scoped policy file that actually applies yet.
- Rule shape (`[[rule]]` blocks): `toolName` (string/wildcard, e.g. `*`, `mcp_*`,
  `mcp_<server>_*`), `mcpName`, `subagent`, `commandPrefix` XOR `commandRegex` (shell string
  match), `argsPattern` (regex against serialized tool args), `interactive` (bool),
  `toolAnnotations`, `decision` (`"allow" | "deny" | "ask_user"`), `priority` (0–999),
  `denyMessage`, `modes` (approval-mode filter), `allowRedirection`.
- Precedence: `final_priority = tier_base + (toml_priority / 1000)`, tiers Admin(5) >
  User(4) > Workspace(3, disabled today) > Extension(2) > Default(1); highest final priority
  wins.
- `ask_user` degrades to `deny` in non-interactive (headless) mode — relevant to #269's eval
  harness, since a policy rule that prompts interactively will simply block a headless run.
- A separate, simpler mechanism lives in `settings.json` (`docs/reference/configuration.md`):
  `tools.allowed` (array, e.g. `"run_shell_command(git)"`, bypasses confirmation),
  `tools.confirmationRequired` (always prompts, overrides `tools.allowed`), `tools.core`
  (allowlist restricting which built-in tools are even available), plus
  `tools.sandbox`/`sandboxAllowedPaths`/`sandboxNetworkAccess`. `tools.exclude` is documented
  as deprecated in favor of policy-engine `deny` rules.
- [Issue #15383](https://github.com/google-gemini/gemini-cli/issues/15383) records a past
  doc/behavior mismatch in the policy engine — worth a spot-check before Raven hard-codes
  exact semantics into a template.

## 5. Trust

- **File:** `~/.gemini/trustedFolders.json` (override via `GEMINI_CLI_TRUSTED_FOLDERS_PATH`).
  Confirmed live — a fresh scratch directory with no matching entry in this file behaved as
  untrusted by default. The folder-trust feature itself is **disabled by default**, enabled
  via `{"security": {"folderTrust": {"enabled": true}}}` in `settings.json`
  ([`docs/cli/trusted-folders.md`](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/trusted-folders.md)).
- **Schema:** the docs page only describes the three choices in prose ("Trust folder", "Trust
  parent folder", "Don't trust"); the literal enum lives in source —
  [`packages/core/src/utils/trust.ts`](https://github.com/google-gemini/gemini-cli/blob/main/packages/core/src/utils/trust.ts)
  defines `enum TrustLevel { TRUST_FOLDER = 'TRUST_FOLDER', TRUST_PARENT = 'TRUST_PARENT',
  DO_NOT_TRUST = 'DO_NOT_TRUST' }`. The exact per-entry record shape of `trustedFolders.json`
  itself (a flat `{path: TrustLevel}` map vs. something richer) wasn't pinned down from source
  in this pass — low-risk gap, since Raven doesn't need to write this file, only document its
  effect.
- **What's disabled when untrusted (interactive "Don't trust" choice), per
  `trusted-folders.md`:** workspace `.gemini/settings.json` is not loaded; `.env` files are
  not loaded; extension install/update/uninstall is restricted; tool auto-acceptance is
  disabled (always prompts); automatic memory loading is disabled; MCP servers do not
  connect; custom `.toml` commands (project and user) are not loaded.
- **Hooks are scanned for in the pre-trust discovery dialog but not named in that numbered
  disabled-features list** — a doc organization gap, not a functional one. See the Hooks
  section above for the source-confirmed gate (`hookRegistry.ts`) that does disable
  project-level hooks when the folder is untrusted.
- **Headless mode does not have a degraded "untrusted but running" state at all.** Live run:
  in an untrusted scratch directory, headless (`-p`) invocation refused outright — `Gemini CLI
  is not running in a trusted directory. To proceed, either use --skip-trust, set the
  GEMINI_CLI_TRUST_WORKSPACE=true environment variable, or trust this directory in
  interactive mode` — and exited before any hook, memory, or MCP loading occurred. So the
  interactive "Don't trust → restricted mode" behavior above does not apply to headless/CI
  invocation; there it's binary (trusted-and-fully-functional, or refuse to start).
  `--skip-trust` and `GEMINI_CLI_TRUST_WORKSPACE=true` both bypass this for automation.

## 6. Subagents

**Supported.** Source:
[`docs/core/subagents.md`](https://github.com/google-gemini/gemini-cli/blob/main/docs/core/subagents.md).

- Format: Markdown with YAML frontmatter; the body is the subagent's system prompt.
- Locations: project `.gemini/agents/*.md`, user `~/.gemini/agents/*.md`.
- Frontmatter: required `name` (slug), `description` (used for auto-delegation); optional
  `kind` (`local`/`remote`), `tools` (array, wildcards `*`/`mcp_*`/`mcp_<server>_*`; omitted =
  inherits all parent tools), `mcp_servers` (inline, isolated to the subagent; upstream's doc says `mcpServers`, but the strict
  schema rejects it), `model`
  (default `inherit`), `temperature` (default `1`), `max_turns` (default `30`), `timeout_mins`
  (default `10`).
- Invocation: automatic (main agent matches `description`) or explicit `@subagent_name ...` at
  the start of a prompt.
- Built-ins enabled by default: `codebase_investigator`, `cli_help`, `generalist`;
  `browser_agent` is disabled by default. Subagents cannot call other subagents — no
  recursive delegation even through a `*` tool wildcard.
- Management: `/agents` (and `/agents reload`) interactively, or `agents.overrides` /
  `modelConfigs.overrides` in `settings.json`; disable globally via
  `experimental.enableAgents: false`. Policy-engine rules can scope by `subagent` name (see
  §4).
- Loader (verified 2026-11-24, `packages/core/src/agents/agentLoader.ts`): the frontmatter schema
  is strict with no denylist key, so an unknown key fails the whole file. One invalid `tools`
  entry (for example Claude-style `mcp__lsp__edit_file`) fails the whole agent.
- Runtime (`packages/core/src/agents/local-executor.ts`): `tools` names not registered in the
  parent registry are skipped without an error; `complete_task` is always added.
  `agents.overrides.<name>.tools` in `settings.json` replaces the frontmatter list.
- Subagent tool calls go through the same scheduler (`agent-scheduler.ts`), so project
  `BeforeTool` hooks run for them.
- Shell limit: there is no per-subagent shell restriction while the workspace policy tier is
  disabled, so `run_shell_command` stays writable wherever it is granted.
- A separate Agent2Agent (A2A) remote-subagent mechanism exists (`docs/core/remote-agents.md`,
  not read in this pass) — flag for follow-up only if a Raven template needs remote agents.

## 7. Headless / non-interactive mode

Source: [`docs/cli/headless.md`](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/headless.md),
[`docs/cli/tutorials/automation.md`](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/tutorials/automation.md).

- Invocation: `gemini -p "prompt"` (`--prompt`) forces non-interactive; also triggered
  automatically when stdin/stdout aren't a TTY. Piped stdin is appended to the `-p` prompt.
  `-i`/`--prompt-interactive` runs one prompt then drops into interactive mode (not headless).
  No separate `run` subcommand.
- Output format: `--output-format`/`-o`, values `text` (default), `json`, `stream-json`.
  `json` returns one object: `response` (final text), `stats` (token usage, API latency),
  `error` (present only on failure). `stream-json` emits JSONL events: `init` (session id,
  model), `message`, `tool_use`, `tool_result`, `error` (non-fatal), `result` (final
  aggregated stats). Not independently verified live — every live invocation in this pass hit
  `IneligibleTierError` during auth (this machine's cached Gemini credential is on a tier the
  CLI no longer serves), before reaching a JSON-formattable response. Debug logging up to that
  point matched the docs (memory discovery, hook init, MCP handshake all ran normally); the
  eval harness work in #269 should re-check the exact `json`/`stream-json` field names against
  a real authenticated run rather than trusting this doc summary verbatim.
- Approval/sandbox defaults: docs do not say headless mode changes `--approval-mode` or
  `--sandbox` defaults — both flags behave the same regardless of TTY. `ask_user` policy rules
  degrade to `deny` headless (§4), which is the practical mechanism that makes headless runs
  non-interactive rather than a separate approval default.
- Exit codes (`headless.md`): `0` success, `1` general/API error, `42` input error (invalid
  prompt/arguments), `53` turn-limit exceeded. No other codes documented.

## 8. MCP configuration

Source: [`docs/tools/mcp-server.md`](https://github.com/google-gemini/gemini-cli/blob/main/docs/tools/mcp-server.md),
[`docs/reference/configuration.md`](https://github.com/google-gemini/gemini-cli/blob/main/docs/reference/configuration.md).

- Location: `mcpServers` object in `settings.json`, at either `~/.gemini/settings.json`
  (user) or `.gemini/settings.json` (project). Full merge order across every settings tier —
  system defaults → user → project → system overrides → environment variables → CLI
  arguments, lower overridden by higher — is documented in `configuration.md`.
- Each server entry needs exactly one of `command` (stdio process), `url` (SSE), or `httpUrl`
  (streamable HTTP) to pick its transport. Fields: `command`, `args` (string[]), `env`
  (object), `cwd`, `url`, `httpUrl`, `headers` (object), `timeout` (ms), `trust` (bool —
  bypasses all confirmation for that server's tools), `description`, `includeTools` (allow-
  list), `excludeTools` (takes precedence over `includeTools`).
- This is materially richer than what `raven-agent-compatibility.md` documents for Codex's
  `.codex/config.toml` MCP block, and directly relevant to #265's per-language settings.json
  renderer.

## Open items for live-run follow-up (not blocking, ranked by relevance to the epic)

1. Superseded 2026-12-13: Gemini CLI was replaced by Antigravity CLI (`agy`), and the eval
   harness now drives `agy` instead. Its `stream-json` parsers were checked against a live
   agy 1.5.30 capture, kept as `tests/fixtures/agy-stream.jsonl`. Adapter gaps are #371.
2. Resolved 2026-11-24 — see §3 and §6.
3. `trustedFolders.json`'s literal per-entry record shape.
4. `GEMINI_PROJECT_DIR` correctness when Gemini CLI is invoked from outside the project root.
5. A2A remote-subagent config, only if a template ends up needing it.

## Full source list

- <https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/gemini-md.md>
- <https://github.com/google-gemini/gemini-cli/blob/main/docs/reference/memport.md>
- <https://github.com/google-gemini/gemini-cli/blob/main/packages/core/src/utils/memoryImportProcessor.ts>
- <https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/skills.md>
- <https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/using-agent-skills.md>
- <https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/creating-skills.md>
- <https://github.com/google-gemini/gemini-cli/blob/main/docs/hooks/reference.md>
- <https://github.com/google-gemini/gemini-cli/blob/main/docs/hooks/writing-hooks.md>
- <https://github.com/google-gemini/gemini-cli/blob/main/packages/core/src/hooks/trustedHooks.ts>
- <https://github.com/google-gemini/gemini-cli/blob/main/packages/core/src/hooks/hookRegistry.ts>
- <https://github.com/google-gemini/gemini-cli/blob/main/packages/core/src/services/FolderTrustDiscoveryService.ts>
- <https://github.com/google-gemini/gemini-cli/blob/main/packages/cli/src/config/config.ts>
- <https://github.com/google-gemini/gemini-cli/blob/main/docs/reference/policy-engine.md>
- <https://github.com/google-gemini/gemini-cli/blob/main/docs/reference/configuration.md>
- <https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/trusted-folders.md>
- <https://github.com/google-gemini/gemini-cli/blob/main/packages/cli/src/config/trustedFolders.ts>
- <https://github.com/google-gemini/gemini-cli/blob/main/packages/core/src/utils/trust.ts>
- <https://github.com/google-gemini/gemini-cli/blob/main/docs/core/subagents.md>
- <https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/headless.md>
- <https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/tutorials/automation.md>
- <https://github.com/google-gemini/gemini-cli/blob/main/docs/tools/mcp-server.md>
- <https://github.com/google-gemini/gemini-cli/blob/main/docs/reference/tools.md>
- <https://github.com/google-gemini/gemini-cli/blob/main/packages/core/src/tools/definitions/base-declarations.ts>
- <https://github.com/google-gemini/gemini-cli/blob/main/packages/core/src/tools/tool-names.ts>
- <https://github.com/google-gemini/gemini-cli/blob/main/packages/core/src/agents/agentLoader.ts>
- <https://github.com/google-gemini/gemini-cli/blob/main/packages/core/src/agents/local-executor.ts>
- <https://github.com/google-gemini/gemini-cli/blob/main/packages/core/src/agents/agent-scheduler.ts>
- <https://github.com/google-gemini/gemini-cli/issues/18186>
- <https://github.com/google-gemini/gemini-cli/issues/15383>
- <https://github.com/google-gemini/gemini-cli/issues/13125>
