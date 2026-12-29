# Guardrails

Guardrails are checks and procedures that make agent work more reliable. Prefer deterministic guardrails over instruction-only guardrails when the behavior can be checked mechanically.

## Guardrail Levels

| Level         | Examples                                                     | Use when                                                  |
| ------------- | ------------------------------------------------------------ | --------------------------------------------------------- |
| Deterministic | tests, linters, type checks, hooks, scripts, dry-run tools   | A machine can verify the condition.                       |
| Procedural    | skills with required discovery, edit, and verification steps | The agent must follow a repeatable workflow.              |
| Instructional | `AGENTS.md`, scoped rules, review guidance                   | The behavior is contextual and cannot be fully automated. |
| Manual        | user approval, code review, explicit override paths          | Judgment or risk acceptance is required.                  |

## Current Deterministic Guardrails

- `raven upgrade --dry-run` previews template application; `raven upgrade` classifies identical files, protects changed files, and routes conflicts to a guided merge.
- `.claude/scripts/raven-tool-check.py` checks recommended local tools. Workflows may record tool availability or reminder preferences outside the repository.
- `.claude/hooks/raven-pre-bash-guard.py` blocks clearly destructive shell commands.
- `.claude/hooks/raven-pre-edit-guard.py` blocks edits to protected secret-like files and warns on high-churn paths. For enforcement files and paths a project lists under `[edit_guard] protected_paths` in `.raven/config.toml`, it asks on Claude Code and Antigravity CLI and warns on Codex. On Codex it checks every path an `apply_patch` touches and denies the whole patch if one is blocked. Shell writes such as `echo x > .env` or `apply_patch <<'EOF'` bypass this guard.
- Enforcement files, matched at the project root and linked worktrees: `.raven/config.toml`, `.raven/git-hooks/`, `.claude/settings*.json`, `.claude/hooks/`, `.codex/config.toml`, `.codex/hooks.json`, `.codex/hooks/`, `.codex/rules/`, `.agents/hooks.json`, `.agents/hooks/`, and the `raven-capability-roster.py`, `raven-session.py` and `raven-tool-check.py` scripts of each adapter. `protected_paths_decision = "warn"` only warns.
- `.claude/hooks/raven-pre-read-secret-guard.py` denies a Claude `Read` or Antigravity `read_file` of a secret-bearing path. See "`Read(...)` pattern depth, and the `.env` family" below.
- `.claude/hooks/raven-pre-bash-test-scope.py` advises once when the session's first test command covers the whole suite.
- `.claude/hooks/raven-post-bash-summarize.py` nudges noisy commands toward RTK when exact raw output is not required.
- `.claude/hooks/raven-post-bash-truncate.py` (Claude Code only; Antigravity's `PostToolUse` input carries no tool result) replaces a Bash result longer than `[bash_output] max_lines` with its head, its tail, and the path of a file holding all of it. Every later turn re-reads a tool result, so a shorter one saves tokens on every turn. Codex documents a `continue: false` replacement, but codex-cli 0.172.0 does not reach the model under its default Code Mode, so Codex relies on its own `tool_output_token_limit`.
- `.claude/hooks/raven-post-bash-cwd.py` (Claude Code only) warns when the Bash shell leaves the project root.
- `.claude/hooks/raven-post-edit-format.py` formats the edited file with ruff, prettier, swift-format, gofmt, rustfmt, mix format, stylua or rubocop when installed, capped at 10 s per formatter and 20 s per call.
- `.claude/settings.json`'s `permissions.deny` block adds a native, host-enforced layer over the same blocked-tier surface as the bash and edit guards. See "Two-Layer Enforcement" below.
- Git hooks are `sh` shims that run the current worktree's `.raven/git-hooks/` scripts. A linked worktree without them, such as one on a branch from before Raven, runs the main checkout's scripts against its own index and config.
- `.raven/git-hooks/lib/check-gate-relaxation.py` blocks a commit that stages a suppression naming no rule — a bare `# noqa`, `@ts-ignore`, `//nolint`, `#[allow(warnings)]`, `rubocop:disable all` — in the eight languages Raven ships gates for. See "Blanket Suppressions" below.
- `.raven/git-hooks/lib/check-prose-contrast.py` blocks a commit that adds an `X, not Y` or `X — not Y` contrast to a Markdown file, unless the negated half is code. A `raven-hygiene: allow` line passes, and `[git_hooks] block_prose_contrast = false` turns the check off. The script's docstring lists what else it skips.

## Blanket Suppressions At Commit Time

A blanket suppression turns a gate off for a line, a file, or a whole crate without naming a rule. It is the cheapest way to make a red gate green. `.claude/rules/raven-python.md`, `.claude/docs/raven-python-quality.md`, `raven-write-tests`, `raven-dependency-update`, and this file all ask for the narrowest scoped suppression instead; this check is the part an agent cannot edit around.

Each of the nine detectors was checked against the real linter. A harmless syntax gets no detector; a bare `rubocop:disable` names no cop and suppresses nothing.

Only a staged suppression with no committed counterpart is a finding, so one that moved, was reindented, or travelled through a rename stays silent; a second copy does not. A line carrying `raven-hygiene: allow` is skipped on both sides, so deleting the marker from a still-blanket suppression reports it.

What it leaves alone, and where each is caught instead:

- **A rule code with no reason beside it.** Only Python has a settled place for a reason. Review catches this; `.claude/scripts/raven-capability-roster.py` shows the shape that passes.
- **A linter config edited to check less.** `raven assess` reports the standing state: a ruff family selected and then wholly ignored, a `per-file-ignores` keyed on `*`, an `exclude` covering the tree, a `typeCheckingMode` below the `standard` floor. It parses Python configs only.
- **A deleted or unconditionally skipped test.** Not checked: `def test_` is Python, and the other toolchains need their own detection. The observable form is a diff that leaves a file with fewer test functions.

`[git_hooks] block_gate_relaxation = false` in `.raven/config.toml` turns the check off, the same shape `block_ai_attribution_content` uses. Make that change as a reviewed repository-level decision, never as a step in landing a suppression the check refused.

## Two-Layer Enforcement: Native `permissions.deny` + Guard Hooks

`.claude/settings.json`'s `permissions.deny` mirrors the **blocked** tier of `raven-pre-bash-guard.py` and `raven-pre-edit-guard.py`, never the warn-only **caution** tier. Each layer covers cases the other misses:

| Layer | Enforced by | Precision | Coverage |
| --- | --- | --- | --- |
| Native (`permissions.deny`) | Claude Code host, before the tool call is even dispatched | Glob/prefix matching only | Claude only — Codex has no `permissions` equivalent |
| Hook (`raven-pre-bash-guard.py`, `raven-pre-edit-guard.py`) | A Python process Claude Code, Codex, and Antigravity CLI all spawn per tool call | Tokenizes the command: normalizes option clusters, resolves wrappers, follows nested payloads | Every host |

**Do not remove or weaken the hooks in favor of the native rules.** `raven assess` reports a hook whose body does nothing as not installed, and one that never reaches `check` as ungated. Two reasons:

1. **Codex has no `permissions` equivalent.** Its hook coverage (Bash, `apply_patch`, MCP calls) is the *only* enforcement it gets.
2. **The hooks are more precise than a glob.** `raven-pre-bash-guard.py` normalizes option clusters (`-rf`, `-fr`, `--recursive --force`), skips an option's value operand (`git -c core.pager=cat clean -fdx` reads as `clean`), and matches at the program position.

The bash guard follows nested payloads (`sh -c …`, `bash -lc …`, `eval`, herestrings, `ssh`, `xargs`, `docker exec`), looks past `env`, `sudo` and shell keywords such as `then` and `do`, and applies every rule at every level, so `sh -c 'rm -rf ~'` is denied like `rm -rf ~`. A forced recursive `rm` is also denied on a mount point, on another user's home, and on any directory that contains the project.

The destructive-git set (`reset --hard`, `clean` outside a dry run, forced `checkout`/`restore`/`switch`, `stash clear`/`drop`, `branch -D`, forced `push` including `+refspec` and `--mirror`, `filter-branch`, `update-ref -d`, `reflog expire`) is matched on the subcommand **plus the flag that makes it destructive**: `git checkout main`, `git stash`, `git branch -d merged` and `git push origin main` are ordinary work. `git restore .` and `git checkout -- .` are denied because they discard every change; undoing one named file stays allowed. `--force-with-lease` stays allowed on purpose. It refuses to overwrite unseen work, and denying it would push people toward plain `--force`.

### What the native layer cannot catch

These gaps come from glob/prefix matching. Broadening a native rule to close one denies ordinary work, so the hook covers them.

- **Arbitrary flag reordering/clustering.** The hook denies every `git clean` but a dry run. `permissions.deny` ships common exact spellings, such as `git clean -fd`, each also as `git * clean ...`; a pathspec or another ordering is hook-only, since a trailing `*` would deny `-fn`. `rm -v -rf /` is hook-only too.
- **Substring-anywhere-in-argument matching.** The SQL "drop database" check (`psql`, `mysql`, `mariadb`, `sqlite3`) has no program-position or subcommand shape: the hook lowercases every argument and looks for a `"drop database"` substring anywhere. `permissions.deny` ships the literal upper- and lower-case spellings only (`Bash(psql *DROP DATABASE*)`, `Bash(psql *drop database*)`); mixed case (`Drop Database`) is not covered natively.
- **Compound commands ARE covered.** Claude Code splits on `&&`, `||`, `;`, `|`, `|&`, `&`, and newlines and matches each part, so `safe-cmd && rm -rf /` does not bypass `Bash(rm -rf /)`. It strips a fixed set of wrappers (`timeout`, `time`, `nice`, `nohup`, `stdbuf`, `command`/`builtin`, `noglob`, flagless `xargs`) but not `direnv exec`, `devbox run`, `mise exec`, `npx`, `docker exec`, `watch`, `setsid`, `ionice`, `flock`, or `find -exec`/`-delete`. `Bash(rm *)` misses `docker exec ctr rm -rf /`. The hook follows the command each of these runs, plus `docker compose exec` and `podman exec`; it does not look inside `docker run`.
- **A destructive command reached over `ssh`.** The hook follows the remote command: `ssh -p 2222 host "kubectl delete pod web"` and `ssh host rm -rf /` are both denied, and an option value such as `-p 2222` or `-o Key=value` does not hide the payload. Natively the remote command has no anchorable shape, and a rule seeing inside it (`Bash(ssh * delete *)`) would deny ordinary remote work, so none ships.
- **Secret reads.** `permissions.deny` ships no `Read(...)` rules; `raven-pre-read-secret-guard.py` covers secret-bearing paths (next section). Writes to those paths are the edit guard's `BLOCKED` list, and `permissions.deny` carries no `Edit(...)`/`Write(...)` rules.
- **Piping a fetched URL into an interpreter.** `curl -sSL URL | sh` spans two subcommands, and a rule broad enough to reach it (`Bash(curl *)`, `Bash(sh)`) would deny ordinary work, so no `curl`/`wget` entry ships. The hook denies the piped form and the `sh -c "$(curl ...)"` form, for shells and for `python3 -`/`node`/`ruby`/`perl` reading stdin. It is a speed bump: fetching to a file and running it in two steps still works, by design.
- **`git checkout -f` with no pathspec.** The shipped rules need an operand (`Bash(git checkout -f *)`), because a trailing `" *"` needs a real argument. The hook denies the bare form too: `-f` on `checkout`/`restore` always discards the worktree.
- **Claude Code's own circuit breaker** for `rm -rf /` and `rm -rf ~` (including through `$(...)`, backtick, and `<(...)` substitution) is active even in `bypassPermissions` mode and cannot be configured. It does not replace the shipped rules: `git reset --hard`, `git clean -fdx`, `dropdb`, and `kubectl delete` have no built-in breaker.

### `Read(...)` pattern depth, and the `.env` family

`.claude/hooks/raven-pre-read-secret-guard.py` enforces 25 secret-path patterns against the concrete path a Claude `Read` or Antigravity `read_file` names; `[hooks] block_secret_reads = false` in `.raven/config.toml` turns it off. `raven-sandbox.md` covers Bash reads.

They do not ship as `Read(...)` deny rules, although those would also refuse `cat .env`. Nothing can except a deny rule, so they would refuse a committed `pkg/secrets.py` and ignore `block_secret_reads`. In the Claude Code sandbox they would also stop an application loading its own `.env`.

The hook matches basenames and directory segments, as the deny rules did. Read and Edit rules use gitignore syntax, where a **bare filename with no slash matches at any depth** (`Read(.env)` equals `Read(**/.env)`, except in the sandbox), so `packages/api/.env` was covered without a `**/` entry ([Claude Code permissions](https://code.claude.com/docs/en/permissions.md)). A directory segment like `secrets/**` also matches at any depth *in a deny rule*; an allow rule anchors it.

Four decisions behind the secret-path entries:

- **A module named like a secret is allowed when git would carry it.** `pkg/secrets.py`, `credentials.ts` and `id_map.go` are readable and editable unless git ignores them or they sit in a `secrets/` directory. An ignored `secrets.py`, a link, a data or shell file, and any file outside a repository stay denied, in both guards.
- **`.env.*` deliberately catches `.env.example` too.** Exempting the template would mean listing secret-bearing variants and missing an unlisted one (`.env.prod`). The cost is small: the guard covers file-read tools only, so `cat .env.example` through Bash still works.
- **Keys and dotfiles.** `id_*` (not `*.pub`), `.netrc`, `.git-credentials`, `.pypirc` are denied for reads and edits. `.npmrc` follows `[edit_guard] protected_paths_decision` (`ask`, or `warn`).
- **`.envrc` is in scope.** direnv's file is a shell script that commonly exports the same secrets.

`raven-pre-edit-guard.py`'s `BLOCKED` list carries the `.env`, `.envrc`, `id_*`, `.netrc`, `.git-credentials` and `.pypirc` patterns for edits on every host.

## A Reported Status Is Not The Outcome

- **A background or piped command's exit status can lie about the real command's outcome.** A backgrounded script ending in `echo "done"` or a wrapper's own final line reports that line's exit code. A pipeline reports its last stage, so in `some-command | tail -f` an upstream failure reads as success. Check the real command's own status (`PIPESTATUS[0]` in bash, `$pipestatus[1]` in fish).
- **Some shapes report zero by design:** a gate script running each check as `check || true`, and a wrapper returning empty output for a command it does not understand. Empty output with a zero exit is an unanswered question. Read the line that decides the result (`N tests run`, `Checks failed:`, `PASS`), and re-run through `rtk proxy` when RTK's summary is empty.
- **For backgrounded work, verify the durable artifact** (a changed file, a commit, a pushed ref) rather than a completion notification that reflects the launcher's exit code.
- **A hard-killed write-heavy command can destroy files.** A commit, build, or migration killed mid-write can leave partial, reverted, or deleted files. Check the affected files before treating a timeout as harmless, and prefer a generous timeout.

## Pause-And-Ask Enforcement Is Prose-Only

`AGENTS.md`'s Pause And Ask categories (auth/secret handling, destructive operations, schema/migration changes, dependency additions, etc.) depend on the agent recognizing a match; no hook checks a diff against them. Literal protected paths a project adds in `CLAUDE.md`/`AGENTS.md` share that gap. For path-expressible categories, list the globs under `[edit_guard] protected_paths` in `.raven/config.toml`, and `raven-pre-edit-guard.py` escalates or warns on a matching edit.

## Local Hooks Validate Ambient State

Local pre-commit and pre-push hooks run in the contributor's warmed-up shell; CI starts from scratch. A bug that appears only when ambient state (an exported variable, a cached file, an installed tool) is *absent* stays invisible locally while a clean checkout hits it every time; retargeting the hook's interpreter does not reach it. Pair ambient hooks with a periodic clean-environment check, such as an `env -i`-style invocation or a CI-only step.

## Override Rules

- Destructive commands require explicit user approval.
- Template overwrites of a locally changed file require explicit consent (`raven install --adopt <path>` or `raven accept <path>`).
- Missing-tool reminder suppression requires explicit user approval and must be recorded through `.claude/scripts/raven-tool-check.py --no-reminder`.
- Optional tools must not become hard requirements unless the repository documents them as required.

## Maintenance

- Add deterministic checks when a repeated agent failure can be detected mechanically.
- Add or update skills when the failure is procedural.
- Keep root instructions short; move detailed guardrail explanations into this file or a skill.
