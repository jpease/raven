# Raven

> Reusable Agentic Verification, Execution, and Navigation

<p align="center">
  <img src="./raven.jpg" alt="Raven mascot" width="58%">
</p>

Raven installs one set of agent instructions — `AGENTS.md`, skills, subagents,
hooks, and rules — into your repositories, then upgrades them in place without
overwriting what you changed. It is for anyone maintaining more than one repo
who would rather not hand-copy the same guidance into each.

**Status:** no tagged release. Installs pin to a commit sha recorded in
`.raven/manifest.json`, and the template file set changes between commits.

## Quick Start

Raven needs Python 3.11 or later, both for the installer and for the hooks it
installs. The system `python3` on macOS is older; install a current Python and
put it first on `PATH`. An older interpreter gets a one-line notice from the
hook launchers, and its hooks can stop working without further warning.
The git hooks use the first of `python3`, `python` or `py -3` that runs (the
Windows order is reversed), so a python.org install on Windows works.

Clone this repository somewhere and note where you put it. Then, from the
repository you want Raven installed into:

```sh
RAVEN_PATH=/path/to/raven
export PATH="$RAVEN_PATH/scripts:$PATH"

cd /path/to/destination-repo
raven install python --dry-run
raven install python
```

Replace `python` with `typescript`, `go`, `rust`, `swift`, `elixir`, `lua`,
`ruby`, or `dotfiles`. For a repo with no language stack — a static site, a docs
tree, an infrastructure repo — use `generic`, which installs the shared guidance
and no gates. Rather not touch `PATH`? Use `"$RAVEN_PATH/scripts/raven"` in
place of `raven`.

To change anything before installing — say, the Claude Code adapter but not
the Codex one — run `raven init <language>` first to write
`.raven/config.toml`, then edit it. Omit the language and Raven prompts for it.

> **NOTE: Your checkout has to preserve symlinks.**
> 
> Raven's templates share files through symlinks, and a checkout that cannot
> create them stores each one as a regular file holding the target path — including
> two Codex security hooks, which would then do nothing.
> 
> `install`, `upgrade`, and `accept` refuse that shape outright, and `raven doctor`
> reports it as an error.
>
> Fix it with `git config --global core.symlinks true` and a fresh clone; a
> flattened checkout cannot be repaired in place.
>
> On Windows, first enable Developer Mode or run git from an elevated shell
> so it is allowed to create symlinks.

## Why Raven

Raven's guidance costs tokens before an agent does any work. A session that
makes no tool calls uses about 5,500 more tokens on Claude Code, 3,700 more on
Codex and 4,800 more on agy than the same session without Raven (mean of 5
trials per agent). The `fixed-cost` eval scenario fails when that difference
passes a per-agent ceiling; [Fixed-cost ceilings](docs/evaluation.md#fixed-cost-ceilings)
lists each figure and its ceiling.

The guidance tries to win those tokens back. It has agents search with `rg`,
LSP or a code index before reading whole files and send noisy commands through
RTK, and on Claude Code a hook cuts oversized command output down to its head,
its tail and a path to the full text. Whether that makes a whole task cheaper
is what `scripts/eval.py` measures, and it has not shown that yet.

`AGENTS.md` and `.agents/skills/` hold the instructions every agent reads.
Claude Code and Codex get thin adapter files on top, and the Antigravity CLI
(`agy`) adapter is opt-in. Raven names the skills, subagents, hooks, rules and
docs it ships `raven-*`, so your own can keep plain names.

## What Raven Installs

Reusable agent guidance, plus the state needed to upgrade it safely:

- `.raven/config.toml`: human-edited configuration with inline documentation.
- `.raven/manifest.json`: machine-written install state used for safe upgrades.
- `AGENTS.md`: canonical agent instructions, or a guided merge artifact if the file already exists.
- `.agents/skills/`: canonical reusable skills.
- `.claude/settings.json`: managed like any other template file, upgraded in place. Ships with `includeCoAuthoredBy: false` and `attribution.sessionUrl: false`, so Claude Code never writes a `Co-Authored-By`/`Claude-Session` trailer in the first place — the `commit-msg` hook below strips one anyway if it shows up some other way. To allow attribution again, either edit those two keys directly in `.claude/settings.json` (Raven tracks the edit and flags it on the next upgrade instead of overwriting it) or override them in `.claude/settings.local.json`, your own local-overrides layer that Raven never manages.
- `.gitattributes`: append-only. Raven adds the `eol=lf` lines its shipped hooks and scripts need and leaves everything else alone.
- `.ignore`: append-only. Raven adds a `!` negation for each directory it installs guidance into, so `rg`, `fd` and `ast-grep` — which skip dot-directories by default — search the guidance without `--hidden`. Removing the lines only makes that guidance harder to find; it hides nothing else. Skipped when the destination is your home directory itself, where `.claude/` is Claude Code's runtime state rather than shipped guidance.
- Git hooks: `commit-msg`, `pre-commit` and `pre-push`, as small `sh` shims in git's effective hooks directory (`.git/hooks/` normally) that run the current worktree's own `.raven/git-hooks/` scripts, so they survive `git worktree remove`. With a justfile, every commit runs `just check-fast` (lint and format) and every push runs `just check` (adding typecheck and test). With or without one, both block AI-attribution text, `pre-commit` runs more of Raven's checks, and `commit-msg` strips AI-agent attribution trailers. A hook manager such as husky that owns `core.hooksPath` keeps git from running them; `--wire-hooks` adds Raven's gate to husky's. [Git hooks](docs/commands.md#git-hooks) lists every check and its off switch. To remove them, delete the three shims.
- `.gitignore`: append-only, the same way as `.gitattributes` and `.ignore` above — entries for `.raven/merge/` and `.claude/settings.local.json`.
- Claude Code and Codex adapter files, on by default. Codex loads a project's `.codex/` layer — config, hooks, rules, and agents — only after you trust the project, and runs each hook only after you review it once in `/hooks`. Until both are done the Codex files are installed but inert. `raven doctor` reports a project Codex has not trusted; it cannot see whether you reviewed the hooks.
- Antigravity CLI (`agy`) adapter files, off by default — enable with `[components.antigravity]` in `.raven/config.toml` (every entry defaults `false`; set the ones you want `true`, such as `hooks = true`). They go where agy looks: hook wiring in `.agents/hooks.json`, subagents in `.agents/agents/`, and the MCP servers in a workspace plugin under `.agents/plugins/raven/`. agy reads `AGENTS.md` and `.agents/skills/` without any of them. Raven replaced its Gemini CLI adapter with this one; `raven upgrade` rewrites `[components.gemini]` and removes the `raven-*` and `raven.toml` files under `.gemini/` and the `GEMINI.md` it installed, keeping any you edited. It leaves `.gemini/settings.json` in place with a warning; delete it by hand.
- Starter tool configuration files when the language template ships them and the destination path does not already exist.

## Commands

| Command | Does |
| --- | --- |
| [`raven init <language>`](docs/commands.md#raven-init-language) | Write `.raven/config.toml` so you can configure before installing. |
| [`raven install <language>`](docs/commands.md#raven-install-language) | Copy the template in and record what it wrote. |
| [`raven upgrade`](docs/commands.md#raven-upgrade) | Re-apply the template over an existing install. |
| [`raven accept`](docs/commands.md#raven-accept) | Record a merge you finished by hand. |
| [`raven doctor`](docs/commands.md#raven-doctor) | Read-only health check of the Raven install. |
| [`raven assess`](docs/commands.md#raven-assess) | Grade the project against its template's quality gates. |
| [`raven fleet`](docs/commands.md#raven-fleet) | List every repository Raven is installed in and which are behind. |

`install`, `upgrade`, and `accept` take `--dry-run`. `doctor`, `assess` and
`fleet` change nothing in the repository, and `init` writes only
`.raven/config.toml`. Full reference: [docs/commands.md](docs/commands.md).

## When a File Already Exists

Raven does not overwrite files you own. On upgrade it only replaces a managed
file whose content still matches the hash recorded at install time; anything
you edited is reported and left in place, with review artifacts written under
`.raven/merge/` for you to merge by hand. `raven accept` records the
result so later upgrades don't pester you about it.

A few files — `CLAUDE.md`, `.claude/settings.json` — Raven can take over
outright instead, and asks for consent rather than writing a merge artifact.

See [docs/upgrading.md](docs/upgrading.md) for the full rules, including
removal of dropped files, template switching, and line-ending handling.

## More Than One Repository

Every other command runs inside one repository. `raven fleet` runs from
anywhere and reports every repository Raven has been installed into, which
template each uses, and which are behind this checkout.

```sh
raven fleet
```

`install` and `upgrade` record the repository they ran in, so the list builds
itself. It stores paths only -- everything else is read live from each
repository's manifest. See [docs/commands.md](docs/commands.md#raven-fleet).

## Optional Tooling

Raven's templates recommend `rg`, `fd`, `just`, ast-grep, Semgrep,
Gitleaks, OSV-Scanner, Vale, `jq`, `yq`, RTK, and a language server over MCP,
but require none of them. Run `raven doctor` after installing; its Toolchain
section reports which ones you have.

Raven ships Semgrep (and the language server bridge where applicable) as MCP
defaults. A code-intelligence index such as CodeGraph or GitNexus is optional;
opt into a GitNexus MCP server with `[mcp] optional = ["gitnexus"]` in
`.raven/config.toml`. An index's output is discovery, not proof: `rg` and LSP
come first.

**RTK**, named directly in the installed guidance, is a CLI proxy that
compresses noisy command output before it reaches the model. It is optional;
without it the hint that suggests it stays silent. Install commands and the
per-language LSP defaults are in [docs/tooling.md](docs/tooling.md).

## External Skill Libraries

A repository can also depend on a skill library installed outside it, such as a
Claude Code plugin. Declare it and `raven doctor` checks that it is installed,
then lists every lane where one of its skills and a Raven skill claim the same
kind of work:

```toml
[sources.superpowers]
kind = "claude-plugin"
```

Raven neither installs nor vendors the library, and retires none of its own
skills in response. Use the report to decide which skill to keep in each lane.
Details are in [docs/commands.md](docs/commands.md#raven-doctor).

## Repository Layout

Raven-managed paths use `raven-*` wherever possible.

- `common/`: shared policy, skills, subagents, hooks, docs, rules, scripts, and MCP examples.
- `python/`, `swift/`, `rust/`, `typescript/`, `go/`, `elixir/`, `lua/`, `ruby/`, `dotfiles/`: templates that assemble common guidance with stack-specific Raven rules.
- `generic/`: the common-only template for repos with no language stack — shared guidance, no rules file, no gate, no language server.
- `scripts/raven`: executable CLI wrapper for the commands above.
- `scripts/raven.py` and `scripts/raven_lib/`: Python implementation for the CLI.
- `tests/`: applicator tests.
- `evals/` and `scripts/eval.py`: on-demand behavioral evaluation of the shipped guidance.
- `project-skills/`: maintenance-only skills for this repository; not copied into destination repos.

## Developing Raven

Raven's runtime (`scripts/raven.py` + `scripts/raven_lib/`) is stdlib-only, so
*using* Raven needs no dependencies. Developing Raven needs `pytest` and `pytest-xdist`,
plus [`uv`](https://docs.astral.sh/uv/) to run them reproducibly:

```sh
just test                             # uv run --group dev python -m pytest, via the justfile
uv run --group dev python scripts/self-check.py
```

The suite runs on 4 xdist workers; for a one-off serial run, use
`uv run --group dev python -m pytest -p no:xdist`.

`just test` and `just check` resolve their own `uv`-managed dev environment
by default (see `[dependency-groups]` in `pyproject.toml` and the committed
`uv.lock`) -- no manual venv setup needed. Not using `uv`? Install the dev
group into your own interpreter (`python -m pip install --group dev`, pip 25.1
or newer) and
override the launcher: `RAVEN_PYTHON=python just test` or
`just PYTHON='python' test`.

Running `raven install`, `raven upgrade`, or `scripts/self-check.py` from a
linked worktree is safe: the git hooks it installs are worktree-agnostic shims
that run each checkout's own `.raven/git-hooks/` scripts, so they do not point
into that worktree or dangle after `git worktree remove`. `raven doctor` flags
a hook symlink left by an older version, dangling or into another worktree;
`raven install` fixes it.

`scripts/eval.py` is the other half, and the one the unit tests cannot cover:
it runs task scenarios through the local `claude`, `codex`, or `agy` CLI, once with
Raven installed and once without, and grades what each run left behind. It
costs real model calls, so it is on-demand and never part of a gate. See
[docs/evaluation.md](docs/evaluation.md) for the method and its limits.

Use `scripts/self-check.py` for the dogfood workflow: it validates this repo's
installed Raven shape, runs self-upgrade dry-run/apply, and then runs the unit
tests. It requires Raven to already be installed here (`.raven/config.toml`
must exist); on a fresh clone run `python scripts/raven.py install <language>`
first.

## How Raven Is Built

Raven is developed with AI coding agents (Claude Code and Codex) working under Raven's own guidance. A maintainer reviews and commits every change. Commits carry no vendor attribution trailers: the `commit-msg` hook Raven installs strips them here as it does in any repo that uses it.

## License

MIT. See [LICENSE](LICENSE).
