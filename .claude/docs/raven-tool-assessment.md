# Tool Assessment

Last verified: 2026-08-24

This template intentionally separates tool roles. No single retrieval tool should replace all others.

## Recommended Tool Roles

| Tool | Best suited for | Notes |
|---|---|---|
| `rg` | Exact strings, symbols, error messages, config keys, exhaustive confirmation | Usually the cheapest first step. Claude Code usually includes ripgrep; install separately if search fails. |
| `fd` | File discovery by name, extension, type, or pattern | Faster and friendlier than `find`. Use to locate files before reading them. |
| `just` | Consistent task runner for test, lint, format, typecheck, and hook installation | Use `just --list` to discover available recipes. Prefer `just check` over invoking tools directly. |
| LSP | Definitions, references, hover/type info, diagnostics, rename safety | Best once a symbol is known. Prefer client-native LSP integrations when available; otherwise use `mcp-language-server` plus the relevant language server. |
| CodeGraph | Pre-indexed exploration and caller lookup (`mcp__codegraph__codegraph_explore`; CLI `codegraph explore\|impact\|callers\|callees\|affected`) | Recommended optional exploration aid. The index auto-syncs. Telemetry is on by default; turn it off with `CODEGRAPH_TELEMETRY=0`. Its `upgrade` command can rewrite a global `AGENTS.md` outside its markers ([codegraph#2506](https://github.com/colbymchenry/codegraph/issues/2506)), so run it with care. Output is discovery and needs verification before it counts as proof. |
| GitNexus | Architecture, dependency, call-path, and blast-radius reasoning | Optional alternative. Raven does not ship it as a default MCP server; opt in with `[mcp] optional = ["gitnexus"]` in `.raven/config.toml`. Treat it as a graph/static-analysis layer; it does not replace LSP. Add `.gitnexusrc` with `{"skipContextFiles": true}` so `gitnexus analyze` does not inject a MUST-style block into `AGENTS.md`. License: PolyForm Noncommercial License 1.0.0 (per the LICENSE file in its repository); check it fits your use. Disk footprint reaches hundreds of MB even for small repos, is gitignored (not committed), and regenerates fully on reindex rather than updating incrementally. Contributors on constrained disk may leave it unconfigured and rely on the `rg`+LSP fallback documented in the retrieval ladder. |
| ast-grep | Syntax-aware search and mechanical rewrites | Best when code shape matters more than raw text. A structural edit is reviewable because `-r` without `-U` prints the diff and leaves the file alone; `-U` then applies it to every match with no diff and no prompt, and `-i` confirms match by match in a full-screen TUI that needs a human at a terminal. |
| Semgrep | Security, policy, and multi-language static-analysis rules | Best for finding risky patterns and enforcing rules across codebases. Heavier than ast-grep for simple rewrites. |
| Gitleaks | Deterministic secret scanning | Best for checking staged changes with `gitleaks git --staged` (gitleaks >= 8.19) or `gitleaks protect --staged` (older releases) and repository history with `gitleaks git` / `gitleaks detect`. |
| OSV-Scanner | Known advisories in dependency lockfiles | Backs `just audit`, which is report-only and never part of `check`. One binary covers npm, PyPI, crates.io, Go, Hex, Maven, RubyGems and more; it reads no Swift or Lua manifest. |
| `jq` | Structured JSON reads and transformations | Use for JSON output when a purpose-built parser is not already available. It transforms data; it is no retrieval source. |
| `yq` | Structured YAML reads and transformations | Use for YAML output when a purpose-built parser is not already available. It transforms data; it is no retrieval source. |
| RTK | Compressing noisy command output before it enters model context | Best for tests, builds, logs, and large CLI output. Bypass it when exact output is required. |

## Search Caveats

- `rg` is recursive by default. `-r` is its `--replace` and takes an argument, unlike grep's `-r`.
- `rg`, `fd`, and `ast-grep` skip dot-directories. Raven's `.ignore` re-admits `.agents/`, `.claude/`, `.codex/`, and `.raven/` where it is installed. Elsewhere, an empty result proves nothing until you re-run with `--hidden` (`--no-ignore hidden` for ast-grep) or `git grep`.
- Run ast-grep by full name as `ast-grep --lang <lang> -p '<pattern>'`, never the `sg` alias. An empty result is not absence until `--debug-query=ast` shows the pattern parsed as intended.
- `raven-skeleton.py <file>`, in the agent's scripts directory (`.claude/scripts/`, `.codex/scripts/` or `.agents/scripts/`), prints one declaration per line with its line range. It uses ast-grep, or a rough `rg` scan whose end lines are guesses, and says which.
- GitNexus tools are spelled `mcp__gitnexus__<tool>`. Take parameter names from the tool schema. A subagent with Bash and no MCP grant reaches the same operations through the CLI: `gitnexus query|context|impact|trace|detect-changes`.
- An index query never proves absence; `rg` does.

## Cross-Platform Availability

| Tool | macOS | Linux | Windows native | Windows WSL |
|---|---:|---:|---:|---:|
| Claude Code | Yes | Yes | Yes | Yes |
| `rg` | Yes | Yes | Yes | Yes |
| `fd` | Yes | Yes | Yes | Yes |
| `just` | Yes | Yes | Yes | Yes |
| `mcp-language-server` LSP bridge | Yes, requires Go and language server | Yes, requires Go and language server | Likely, validate PATH/toolchain behavior | Yes |
| CodeGraph | Validate locally | Validate locally | Validate locally | Validate locally |
| GitNexus | Validate locally | Validate locally | Validate locally | Validate locally |
| ast-grep | Yes | Yes | Yes | Yes |
| Semgrep | Yes | Yes | Supported, but confirm current CLI behavior | Yes |
| Gitleaks | Yes | Yes | Yes | Yes |
| OSV-Scanner | Yes | Yes | Yes | Yes |
| `jq` | Yes | Yes | Yes | Yes |
| `yq` | Yes | Yes | Yes | Yes |
| RTK | Yes | Yes | Yes, via prebuilt binary | Yes |

## Practical Guidance

- Prefer WSL for Windows projects that need Linux parity, sandboxing, or POSIX-heavy scripts.
- Prefer native Windows when the project itself is Windows-native and uses Windows toolchains.
- Raven's hooks are Python in every template; `raven-run-hook.sh` finds `python3`, `python`, or (on Windows) `py`.
- Use `mcp-language-server` as Raven's default general-purpose LSP-over-MCP fallback when a client-native LSP integration is unavailable.
- Keep `.mcp.json` editable. The language templates provide reasonable defaults, but PATH and language-server installation remain local machine concerns.
- Use `.claude/docs/raven-lsp-mcp.md` for LSP bridge setup and per-language defaults.
- Use `.claude/docs/raven-semgrep.md` for Semgrep community and Pro edition setup. Raven defaults to the community edition via the `.mcp.json` MCP server entry; do not enable the `semgrep@claude-plugins-official` plugin unless you have a Semgrep AppSec Platform account.
- Use `just --list` to discover available project recipes before invoking tools directly. Prefer `just test`, `just lint`, `just check`, and `just install-hooks` over raw tool commands when a justfile is present.
- Check tool presence before relying on optional tools. If an optional tool is unavailable, fall back to the retrieval ladder.
- Use `jq` and `yq` for structured JSON/YAML transformations instead of brittle line-oriented parsing.
- Use Gitleaks as the deterministic secret scan when the project has no stronger local policy; Raven's optional pre-commit hook runs `gitleaks git --staged` only when Gitleaks is installed, and falls back to `gitleaks protect --staged` when the installed Gitleaks predates 8.19 and lacks the `git` subcommand (its "unknown command" failure would otherwise look identical to a detected leak).
- Use `just audit` (OSV-Scanner) to surface known advisories in dependency lockfiles. It is deliberately not part of `check`: an audit's result changes when a database is published to, even while the tree stays the same, so as a gate it would fail commits that cannot fix it. Treat findings as evidence to classify — see the Advisory Triage section of the `raven-dependency-update` skill. Do not treat them as a build break.
- Use `.claude/scripts/raven-tool-check.py` to print recommended-tool status. Agent workflows may use `--write` to cache checked results in `~/.raven/tool-memory.json`.
- `raven-tool-check.py` checks only that a tool is on `PATH`; it does not run it.

## Retrieval Discipline

The order of tools is in `AGENTS.md` Retrieval Discipline. Notes specific to these tools:

- Invoke ast-grep by its full name, as `ast-grep --lang <lang> -p '<pattern>'`. Never the `sg` alias: on some Linux systems `/usr/bin/sg` is the unrelated setgroups utility, which is why `.claude/scripts/raven-tool-check.py` refuses to probe that name.
- `ast-grep run` exits 1 on zero matches, the grep convention. Read that as "ran fine, matched nothing". It is neither a failed command nor proof the shape is absent. `rg` is what proves absence.
- Before believing an empty ast-grep result, print the parse with `--debug-query=ast`. It requires `--lang` explicitly and hard-errors without it: `error: the following required arguments were not provided: --lang <LANG>`. Add `--inspect summary` for scanned and skipped file counts on stderr, which changes no results.
- `rg`, `fd`, and ast-grep all skip dot-directories by default, and Raven's installed `.ignore` re-admits `.agents/`, `.claude/`, `.codex/`, and `.raven/`. Two trees it does not cover: one Raven never installed into, and `$HOME`, where the installer deliberately writes nothing because `.claude/` there is Claude Code's runtime state rather than shipped guidance. In those, pass `--hidden`, or `--no-ignore hidden` for ast-grep. Its other `--no-ignore` values are `dot`, `exclude`, `global`, `parent`, and `vcs`; `dot` does not affect dot-name filtering.
- Treat token-reduction claims as retrieval-efficiency claims unless validated end-to-end in the local coding workflow.

## Evidence on code-intelligence indexes

- In agent-task runs on Sonnet, caller-listing accuracy was equal with and without a graph tool, and grep-only was cheapest.
- For exploration questions, CodeGraph cut cost about 43% against grep-only.
- Static caller recall varied by language and repo layout. A Go module nested below the repo root cut CodeGraph recall, and so did pnpm workspace packages whose `main`/`exports` point at build output.
- An outside evaluation of GitNexus ([GitNexus#3500](https://github.com/abhigyanpatwari/GitNexus/issues/3500)) found no accuracy gain and usually higher cost.

## Using CodeGraph

Raven does not install CodeGraph or write its MCP server for you. To use it in a repository:

- Run `codegraph init` once in each clone or worktree. The MCP server never builds the index; without one, CodeGraph reports that no index exists and the agent falls back to `rg` and file reads.
- Keep the index out of git. Add `.codegraph/` to `.gitignore`; `codegraph init` also writes a `.codegraph/.gitignore` that ignores everything but itself.
- Add the server to `.mcp.json` (Claude Code reads that file) with `CODEGRAPH_TELEMETRY=0` in its `env`. Codex and Antigravity need the same server in their own configs. Raven renders those files from its own catalog, which has no CodeGraph entry, so a hand edit makes the file "locally modified": finish it with `raven accept .mcp.json`.
- A server launched through `npx` works, but `raven doctor` probes `codegraph --version` on `PATH`, so it reports that setup as "missing (configured but not installed)". Install the CLI to clear it.
- After the first `init` the index updates itself while an agent session has the server connected: a file watcher re-indexes changed files after about two seconds, and a tool response that touches a still-pending file carries a warning to read that file directly. Edits made while no session is running are picked up when the next one starts. `codegraph sync` forces an update, and `codegraph status` lists pending files.
- Ask it exploration questions ("how does X reach Y"), where it saves reads. For a complete caller list, use LSP references or `rg`: in Raven's evaluation runs an index added cost and no accuracy there.

## Sources

The platform table above rests on each project's install documentation:

- Claude Code platforms: <https://code.claude.com/docs/en/setup>
- RTK prebuilt binaries: <https://github.com/rtk-ai/rtk/blob/master/INSTALL.md>
- ast-grep packages (npm, pip, cargo, Homebrew, Scoop): <https://ast-grep.github.io/guide/quick-start.html>
- Semgrep platforms: <https://semgrep.dev/docs/getting-started/quickstart>
- Gitleaks: <https://github.com/gitleaks/gitleaks>. Releases from 8.19 replace `detect`/`protect` with `gitleaks git`; Raven's pre-commit hook falls back to `gitleaks protect --staged` when `git` is an unknown command.
- OSV-Scanner: <https://google.github.io/osv-scanner/>. Exit codes are 0 (clean), 1–126 (findings), 127 (general error), 128 (nothing scannable) and 129–255 (other errors); Raven's `audit` recipe classifies them and always exits 0. It reads no Swift (`Package.resolved`) or LuaRocks input, so those two templates ship an `audit` recipe that reports the gap.
- jq: <https://jqlang.org/download/>; yq: <https://github.com/mikefarah/yq>
- `mcp-language-server`: <https://github.com/isaacphi/mcp-language-server>
