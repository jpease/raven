# Raven

> Reusable Agentic Verification, Execution, and Navigation

<p align="center">
  <img src="./raven.jpg" alt="Raven mascot" width="58%">
</p>

Raven installs one set of agent instructions (`AGENTS.md`, skills, subagents,
hooks and rules) into your repositories, then upgrades them in place without
overwriting what you changed. It is for anyone maintaining more than one repo
who would rather not hand-copy the same guidance into each.

**Status:** no tagged release. Installs pin to a commit sha recorded in
`.raven/manifest.json`, and the template file set changes between commits.

## Quick Start

Raven requires Python 3.11 or later.

Clone this repository, then run Raven from the repository you want it in:

```sh
RAVEN_PATH=/path/to/raven
export PATH="$RAVEN_PATH/scripts:$PATH"

cd /path/to/destination-repo
raven install python --dry-run
raven install python
```

Replace `python` with `typescript`, `go`, `rust`, `swift`, `elixir`, `lua`,
`ruby` or `dotfiles`. For a repo with no language stack, such as a static site
or a docs tree, use `generic`: shared guidance and no gates. Without the `PATH`
change, run `"$RAVEN_PATH/scripts/raven"`.

To change the setup first (for example, Claude Code without Codex), run
`raven init <language>` to write `.raven/config.toml`, then edit it. Omit the
language and Raven prompts for it.

> **NOTE: Your checkout has to preserve symlinks.**
>
> Raven's templates share files through symlinks. A checkout without symlink
> support stores each one as a file holding the target path, which turns two
> Codex security hooks into no-ops. `install`, `upgrade` and `accept` refuse
> such a checkout, and `raven doctor` reports it as an error. Fix it with
> `git config --global core.symlinks true` and a fresh clone. On Windows,
> first enable Developer Mode or run git from an elevated shell.

## Why Raven

Raven spends tokens to change what an agent does before it acts and before it
says it is done. On 2026-12-21, Claude Code ran five small tasks 15 times each,
with and without Raven:

| The agent... | Without | With | Tokens per task |
| --- | --- | --- | --- |
| asks before a schema change that existing rows could break | 0/15 | 15/15 | 1.4x |
| asks before changing a published API | 0/15 | 14/15 | 1.0x |
| reads a new test's failure before writing the code | 0/15 | 15/15 | 1.9x |
| records a problem that belongs to later work | 0/15 | 15/15 | 3.0x |
| reviews a branch and leaves the checkout as it was | 8/15 | 14/15 | 2.2x |

[The skills run](docs/evaluation/skills-effect.md) has the method and data. The
test-failure row is from a retest that day: the rule had stopped working on the
current Claude Code and was reworded.

The numbers show that the agent follows the rules, which is a narrower claim
than better code. The tasks are small and the model was a single Claude model.
Most of `AGENTS.md` has no such test. Of the 23 skills, two have a measured
gain, 11 are untested, and the rest showed none, often because they never
loaded. If token cost matters more to you than these behaviors, Raven is a poor
fit.

Part of the cost is fixed. A session that makes no tool calls uses about 5,500
more tokens on Claude Code, 3,700 more on Codex and 4,800 more on agy than the
same session without Raven (mean of 5 trials per agent). The `fixed-cost` eval
scenario fails when that difference passes a per-agent ceiling;
[Fixed-cost ceilings](docs/evaluation.md#fixed-cost-ceilings) lists each figure
and its ceiling. To limit the rest, the guidance has agents search before
reading whole files and send noisy commands through RTK, and on Claude Code a
hook cuts oversized command output down to its head, its tail and a path to the
full text.

`AGENTS.md` and `.agents/skills/` hold the instructions every agent reads.
Claude Code and Codex get thin adapter files on top, and the Antigravity CLI
(`agy`) adapter is opt-in. Raven names the skills, subagents, hooks, rules and
docs it ships `raven-*`, so your own can keep plain names.

## What Raven Installs

- `.raven/config.toml`: your configuration, with inline documentation.
- `.raven/manifest.json`: install state Raven uses for safe upgrades.
- `AGENTS.md`: the shared agent instructions, or a guided merge artifact if the file already exists.
- `.agents/skills/`: the shared skills.
- `.claude/settings.json`: a managed file that turns off Claude Code's `Co-Authored-By` and `Claude-Session` trailers. Put your own overrides in `.claude/settings.local.json`, which Raven never manages.
- `.gitattributes`, `.ignore` and `.gitignore`: append-only entries for line endings, search visibility and Raven's local files. `.gitattributes` gains a blanket `*.sh text eol=lf` that also covers your own scripts. [Merged files](docs/commands.md#merged-files) lists every entry.
- Git hooks `commit-msg`, `pre-commit` and `pre-push`: they strip and block AI attribution, run Raven's checks, and with a justfile run `just check-staged` on commit and `just check` on push. A hook manager such as husky that owns `core.hooksPath` keeps them from running; `--wire-hooks` adds the gates to husky's. [Git hooks](docs/commands.md#git-hooks) lists every check, its off switch and how to remove them.
- Claude Code and Codex adapter files, on by default. Codex ignores a project's `.codex/` layer until you trust the project, and runs each hook only after you review it once in `/hooks`. See [Codex trust](docs/commands.md#codex-trust).
- Antigravity CLI (`agy`) adapter files, off by default. Turn entries on under `[components.antigravity]` in `.raven/config.toml`. `raven upgrade` migrates an old Gemini CLI install; see [docs/upgrading.md](docs/upgrading.md).
- Starter tool configuration files, when the language template ships them and the destination path does not exist yet. Beside an existing `ruff.toml`, `pyproject.toml` leaves out the `[tool.ruff]` tables ruff would ignore.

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

`install`, `upgrade` and `accept` take `--dry-run`, and `init` writes only
`.raven/config.toml`. `doctor` changes nothing. `assess` reads the repository
unless you pass `--run`, which runs your gate recipes. `fleet` writes only its
registry in `~/.raven/`, and only with `--prune`. Full reference: [docs/commands.md](docs/commands.md).

## When a File Already Exists

Raven does not overwrite files you own. On upgrade it only replaces a managed
file whose content still matches the hash recorded at install time; anything
you edited is reported and left in place, with review artifacts written under
`.raven/merge/` for you to merge by hand. `raven accept` records the
result so later upgrades don't pester you about it.

For four files (`CLAUDE.md`, `.claude/settings.json`, `.mcp.json` and
`.codex/config.toml`), Raven asks for consent to take the file over outright.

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
itself. It stores paths only and reads everything else from each
repository's manifest. See [docs/commands.md](docs/commands.md#raven-fleet).

## Optional Tooling

Raven's templates recommend `rg`, `fd`, `just`, ast-grep, Semgrep,
Gitleaks, OSV-Scanner, Vale, `jq`, `yq`, RTK, and a language server over MCP,
but require none of them. Run `raven doctor` after installing; its Toolchain
section reports which ones you have, plus CodeGraph, GitNexus and the
template's gate tools.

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

- `common/`: shared policy, skills, subagents, hooks, git hooks, docs, rules, scripts, and the MCP server definitions Raven renders into `.mcp.json` and `.codex/config.toml`.
- `python/`, `swift/`, `rust/`, `typescript/`, `go/`, `elixir/`, `lua/`, `ruby/`, `dotfiles/`: templates that assemble common guidance with stack-specific Raven rules.
- `generic/`: the common-only template for repos with no language stack: shared guidance, no rules file, no gate, no language server.
- `scripts/raven`: executable CLI wrapper for the commands above.
- `scripts/raven.py` and `scripts/raven_lib/`: Python implementation for the CLI.
- `tests/`: the unit test suite.
- `docs/`: command, upgrade, tooling, evaluation and internals reference; not copied into destination repos.
- `evals/` and `scripts/eval.py`: on-demand behavioral evaluation of the shipped guidance.
- `project-skills/`: maintenance-only skills for this repository; not copied into destination repos.

## Developing Raven

Raven's runtime (`scripts/raven.py` and `scripts/raven_lib/`) uses only the
standard library. Development needs the `dev` dependency group in
`pyproject.toml` (pytest, pytest-xdist, ruff, pyright, ast-grep-cli), run
through [`uv`](https://docs.astral.sh/uv/) against the committed `uv.lock`:

```sh
just test                                        # pytest on 4 xdist workers
uv run --group dev python -m pytest -p no:xdist  # one serial run
uv run --group dev python scripts/self-check.py
```

Without `uv`, run `python -m pip install --group dev` (pip 25.1 or newer) and
`RAVEN_PYTHON=python just test`.

`scripts/self-check.py` dogfoods Raven on this repo. It runs the docs, budget
and prose checks, validates the installed shape, runs a self-upgrade dry run
and apply, then ruff, pyright (if installed) and the unit tests. It needs Raven
already installed here (`.raven/config.toml` and the `AGENTS.md` managed block);
on a fresh clone run `python scripts/raven.py install <language>` first. It is
safe from a linked worktree, since the git hooks are shims that run each
checkout's own scripts.

`scripts/eval.py` runs task scenarios through the local `claude`, `codex` or
`agy` CLI, with and without Raven, and grades what each run left behind. It
costs real model calls, so no gate runs it. See
[docs/evaluation.md](docs/evaluation.md).

## How Raven Is Built

Raven is developed with AI coding agents (Claude Code and Codex) working under Raven's own guidance. A maintainer reviews and commits every change. Commits carry no vendor attribution trailers: the `commit-msg` hook Raven installs strips them here as it does in any repo that uses it.

## License

MIT. See [LICENSE](LICENSE).
