# Raven Commands

Every command runs from the root of the repository you are installing Raven
into. See the [README](../README.md) for setup and `PATH` notes.

## Running against another repository

`-d`/`--destination` is a global option, placed before the subcommand, that
points any command at a repository other than the current directory:

```sh
raven --destination /path/to/other-repo doctor
raven -d /path/to/other-repo install python
```

Defaults to `.`. `raven fleet` is the one command this does not apply to --
it never runs against a single repository; see below.

## `raven init <language>`

Writes `.raven/config.toml` and nothing else.

```sh
raven init rust
```

Optional — `install` writes the same file if it is missing. Run `init` first
when you want to change something before installation, such as installing the
Claude Code adapter but not the Codex one.

Omit the language and Raven prompts for it.

`--platform {github,gitlab,none}` sets `[issue_tracker].platform` in the
config this writes, which tells agents where issues live (default: `none`).
The same flag on `install` updates it in an existing config too. Without it,
edit `.raven/config.toml` by hand.

`.raven/config.toml` documents its own options inline. One worth knowing up
front: Raven installs starter formatter and linter config files when the
language template ships them and the destination path does not already exist.
To skip them:

```toml
[components]
tool_configs = false
```

## `raven install <language>`

Copies the template into the current repository and records what it wrote in
`.raven/manifest.json`.

```sh
raven install python --dry-run   # list every file first
raven install python
```

The language argument is optional once `.raven/config.toml` exists. `--platform`
works the same way it does on `init`, above.

Files that already exist are not overwritten. Depending on the file, Raven
either leaves it alone and writes a merge artifact, or asks to adopt it — see
[Upgrading and Merges](upgrading.md). `--adopt <path>` gives that consent up
front; repeat it, or pass `--adopt all`
([Adopting a file Raven owns](upgrading.md#adopting-a-file-raven-owns)).
`--confirm-template-switch` lets the run go ahead when `.raven/config.toml`
names a different template from the one last applied
([Switching templates](upgrading.md#switching-templates)).

`--include-readme` installs the language template's own `README.md`, which is
excluded by default. It also works on `upgrade` and `accept`, below; on
`accept` it only changes which template entries are recognized as
Raven-managed, since `accept` never copies files.

### Git hooks

`install` also writes three git hooks, `commit-msg`, `pre-commit` and
`pre-push`, as small `sh` shims in git's effective hooks directory
(`.git/hooks/` normally). Each runs the current worktree's own
`.raven/git-hooks/` script, so they survive `git worktree remove`. A linked
worktree with no such script, such as one on a branch from before Raven was
installed, runs the main checkout's script, which checks the linked worktree's
index and reads its config. To remove Raven's hooks, delete the three shims.

A fresh clone has no shims. The Claude Code, Codex and Antigravity CLI session
roster names the missing ones. In a Claude Code cloud session it installs them,
unless a slot already holds a hook or `core.hooksPath` is set.

- `commit-msg` strips AI-agent attribution trailers such as `Co-Authored-By`
  from the message. It never blocks.
- `pre-commit` runs `just check-staged` in a temporary export of the staged
  files, so unstaged work can neither hide a broken commit nor block a good one.
  The recipe covers lint and format, plus a type check or compile where the
  language has one. Lua and Ruby have none, so an import the commit leaves out
  passes there. The export has no untracked files or submodule contents.

  A justfile without that recipe gets `just check-fast` on the working tree.
  `upgrade` leaves your justfile alone, so `raven doctor` warns until you copy
  the recipe from your language's template.

  With or without a justfile, the hook then blocks a commit
  whose staged content credits an AI tool as its author, edits text inside an
  `AGENTS.md` managed block, adds a blanket lint suppression, names a
  `raven-precedent:` slug the precedent log lacks, or adds an `X, not Y`
  contrast to a Markdown file. A contrast whose negated half is code passes,
  as does a line with a `raven-hygiene: allow` comment.

  Last, gitleaks scans the staged change for secrets. Without gitleaks the
  commit fails, unless the repository [opts
  out](upgrading.md#requiring-the-secret-scan).
- `pre-push` scans the commits being pushed for AI-attribution content, then
  runs `just check` (lint, format, typecheck and test) when a justfile is
  present. It skips `just check` when the pushed commit is HEAD and HEAD
  already passed `just check` on a clean tree, whether the hook or you ran it.
  A new commit, an amend or an uncommitted edit makes it run again.

Any failure blocks the commit or push. Under `[git_hooks]` in
`.raven/config.toml`, `block_ai_attribution_content = false` turns off both
attribution scans, `block_gate_relaxation = false` turns off the suppression
check, `block_prose_contrast = false` turns off the contrast check,
`require_secret_scan = false` lets a commit through without gitleaks, and
`strip_ai_attribution = false` keeps the trailers.

A justfile whose `check` recipe still ends with `with-verified-cache.sh check
true` never records a pass, so `pre-push` always reruns it; `raven doctor`
warns and names the recipe shape to switch to.

When a hook manager such as husky owns `core.hooksPath`, git never runs
Raven's hooks, and `install` and `upgrade` say so. `--wire-hooks` appends
`just check-fast` to `.husky/pre-commit` and `just check` to
`.husky/pre-push`, leaving the rest of each file alone. It supports husky only,
and Raven's other checks, [the secret scan
among them](upgrading.md#requiring-the-secret-scan), still do not run.

### Merged files

Raven appends to `.gitattributes`, `.ignore` and `.gitignore` and leaves your
own lines alone.

- `.gitattributes`: `*.sh text eol=lf`, which also covers your own shell
  scripts, plus `text eol=lf` for each file under `.raven/git-hooks/`.
- `.ignore`: `!.agents/`, `!.claude/`, `!.codex/` and `!.raven/`, so `rg`,
  `fd` and `ast-grep` search the guidance without `--hidden`. It hides
  `.raven/manifest.json`, and a block rewritten on each upgrade hides
  per-agent copies such as `.claude/skills/raven-*`. Skipped when the
  destination is your home directory.
- `.gitignore`: `.claude/settings.local.json`, `__pycache__/` for the Python
  hooks, `.raven/merge/` once a guided merge writes there, and any skill mirror
  whose source git already ignores.

## `raven upgrade`

Re-applies the current template over an existing installation.

```sh
raven upgrade --dry-run
raven upgrade
```

Raven only overwrites a managed file whose content still matches the hash
recorded at install time. Anything you edited is reported and left in place.
[Upgrading and Merges](upgrading.md) covers the rules in full, including
removal of files the template no longer ships and switching templates.

`upgrade` takes the `--platform`, `--adopt`, `--confirm-template-switch`,
`--wire-hooks` and `--include-readme` flags `install` takes. These are
upgrade-only:

- `--sync-config` appends config sections this install predates to
  `.raven/config.toml`, with their documented defaults. It never changes a
  value the config already sets.
- `--require-secret-scan` and `--no-require-secret-scan` answer [the secret-scan
  question](upgrading.md#requiring-the-secret-scan) without a prompt.

An upgrade also [migrates](upgrading.md#removing-files-the-template-dropped) a
`[components.gemini]` table left by the retired Gemini CLI adapter, and
`--dry-run` says what it would replace.

### Restoring one file

By default Raven will not overwrite a file you edited, even a Raven-managed
one. Pass a template-relative path to force that single file back to the
template version:

```sh
raven upgrade .claude/scripts/raven-tool-check.py
```

Everything else is untouched. You can name several paths in one command. The
path has to match the template layout exactly — run `raven upgrade --dry-run`
first if you are unsure of the spelling.

Use `install` instead when `.raven/config.toml` does not exist yet:

```sh
raven install python .claude/scripts/raven-tool-check.py
```

## `raven accept`

Records a merge you finished by hand so later upgrades stop re-prompting.

```sh
raven accept --dry-run  # preview
raven accept            # accept everything under .raven/merge/
raven accept .mcp.json  # or named paths only
```

See [Upgrading and Merges](upgrading.md#finishing-a-merge-with-raven-accept)
for what "accept" records and when the file shows up again.

## When `install`, `upgrade` or `accept` refuses

These commands check the destination before writing anything. When a check
fails they print the paths involved, change nothing and exit 2, on a
`--dry-run` too:

- `.raven/manifest.json` is malformed JSON or not UTF-8. Restore it from
  version control, or delete it to rebuild the baseline.
- A directory Raven writes into, `.raven/merge/` among them, is a symlink or a
  regular file. That includes a `.claude/skills` symlink to anywhere but
  `../.agents/skills`; that one link, left by older installs, Raven replaces
  with a real directory.
- `.raven/config.toml`, `.raven/manifest.json`, `.gitignore`,
  `.gitattributes` or `.ignore` is a symlink, dangling or not. Replace it with
  a regular file.
- `AGENTS.md` holds more than one RAVEN managed block. The error names every
  marker line; delete the stale block by hand. `raven doctor` reports the same
  problem as `doctor.install.duplicate_block`.
- The Raven checkout stored its symlinks as plain files; see the symlink note
  in the [README](../README.md#quick-start).

`accept` runs only the manifest, `.raven/merge/` and checkout checks.

## `raven doctor`

Read-only health check of Raven's own installation in this repository: config,
manifest, files that drifted from it, enabled components, the `AGENTS.md` root
instruction file and any second managed block in it, the installed git hooks,
Codex and agy trust, optional MCP servers, declared external sources, and the
local toolchain. The hook checks report a hook manager that owns
`core.hooksPath`, hooks git cannot run, and a `check` recipe that still uses
the old verified-stamp line. They also report a secret scan left undecided or
unenforced. The toolchain checks include whether the Python that Raven's hooks run under is present and 3.11 or later.

```sh
raven doctor          # human-readable report
raven doctor --json   # machine-readable
```

Exit `1` means at least one `error` finding. Exit `0` means only warnings or
OK findings — a missing optional tool is a warning, not a failure.

Doctor warns about config settings with no effect (`doctor.config.*`).

### Codex trust

Codex loads a project's `.codex/` layer — config, hooks, rules, custom agents —
only for a project you have trusted, and skips it silently otherwise. Doctor
reads Codex's own `$CODEX_HOME/config.toml`. The nearest `[projects]` entry
for this repository or one of its parents decides. Doctor reports
`doctor.codex.untrusted` as a warning when that entry is not `trusted` or no
entry covers the repository, `doctor.codex.unconfigured` as info when Codex
has no readable config on the machine, and an OK finding when the project is
trusted.

Each hook also needs a one-time review in Codex's `/hooks`; that state lives
outside the config file, so doctor names it but cannot check it. Doctor skips
the whole check when the repository has no `.codex/` directory or every Codex
component is off in `.raven/config.toml`.

### Antigravity trust

Interactive Antigravity CLI (`agy`) asks to trust a folder it has not seen, and
runs the installed `.agents/hooks.json` only in a trusted one. The session in
which you accept trust still runs none of Raven's hooks, so restart `agy` once
after accepting. Doctor reads `trustedWorkspaces` in agy's user settings,
`.gemini/antigravity-cli/settings.json` under your home directory, and reports
`doctor.antigravity.untrusted` as a warning when it does not list this
repository's exact path, given or symlink-resolved; a trusted parent directory
does not count, and a missing settings file counts as untrusted. A trusted
repository gets an OK finding. Print mode (`agy -p`) needs no trust. Skipped
unless `[components.antigravity] hooks` is on.

### Sources

A repository can declare a skill library that is installed outside it, such as
a Claude Code plugin:

```toml
[sources.superpowers]
kind = "claude-plugin"
required = false
```

Doctor reports whether that plugin is installed, reading Claude Code's own
plugin registry, and then lists every lane where one of its skills and a Raven
skill claim the same kind of work — naming both skills and which one Raven
prefers. Raven neither installs nor vendors the library; declaring it only asks
for the check.

Collisions are informational and never change the exit code. `required = true`
turns a missing source into an `error`, for a repository whose workflow depends
on it. A registry Raven cannot read stays a warning either way, because "cannot
tell" is a weaker claim than "not installed". A repository with no `.claude/`
directory can reach no Claude plugin, and the whole section is skipped.

## `raven fleet`

Reports every repository Raven has been installed into, and which of them are
behind this checkout.

```sh
raven fleet          # human-readable report
raven fleet --json   # machine-readable
raven fleet --prune  # forget paths that no longer hold a Raven install
```

Repositories needing action are listed last, `--json` included.

`fleet` runs from anywhere. `install` and `upgrade` record the repository they
ran in, in `~/.raven/repos.json`, and `fleet` reads that list.
Set `RAVEN_HOME` to move the file.

The registry stores paths and nothing else. Template, pinned sha, and
staleness are read live from each repository's own `.raven/manifest.json`, so
the only thing it can be wrong about is which directories to look in --
`--prune` fixes that, and a registered path that has gone away is reported as
a warning rather than silently dropped.

`fleet` never upgrades anything. A repository that is behind reports the
command to run and where to run it; `fleet` cannot tell whether that
repository is safe to upgrade now. Being behind is not an error, so like
`doctor` it exits non-zero only on an `error` finding.

A repository installed before this command existed is not in the registry
until its next `install` or `upgrade`.

If `repos.json` cannot be read, or holds a schema this checkout does not know,
Raven leaves it untouched: `install` and `upgrade` stop recording
repositories in it, and `fleet` lists none. Fix or delete the file to start
recording again.

## `raven assess`

Grades the project against its template's quality-gate expectations: justfile
recipe wiring, tool-config signals, the pre-commit hook, and template fit.
Static checks only unless you pass `--run`.

A declared recipe is graded separately from a gated one. `pre-commit` runs
`just check-staged` or `just check-fast`, and `pre-push` runs `just check`,
which includes `check-fast` in every template, so a recipe `check` never reaches is one no
commit and no push can fail on, and `assess.wiring.check` reports how many
declared gate recipes the push gate actually runs. A template that keeps
`test` out of `check` deliberately — swift does, because an Xcode UI suite is
too heavy for every push — reports that exclusion as `info` instead of grading
it as a defect.

A recipe can also run its tool and throw the exit status away. `assess`
reports a gate recipe whose body swallows failure — `|| true`, just's `-` line
prefix, or a trailing `exit 0` — because no run reveals it: the tool prints its
findings and the recipe still exits 0. Only the template's declared gate
recipes are graded, which is what keeps the report-only `audit` recipe, whose
`exit 0` is deliberate, out of the check.

A gate that `--run` executes is graded on its output as well as its exit code.
A tool that runs, finds nothing to look at, and exits 0 reports the same green
as one that checked every file — so `ruff` warning that it found no Python
files, or `go test` reporting `[no test files]` for every package, is graded
`warn` ("passed without checking anything") rather than `ok`. The warning names
the evidence and leaves the exit code alone. Only tools whose no-work output
has been verified have a detector; `pyright` prints
`0 errors, 0 warnings, 0 informations` either way, so a silent gate is still
graded `ok`.

`assess` also reads the instruction text the owner wrote: `AGENTS.md` and
`CLAUDE.md` outside the managed block, `CLAUDE.local.md`, and the precedent log
in `.claude/docs/raven-precedents.md`. It warns when a sentence of eight or more
words appears in two of those files, and when a backticked path or `just`
recipe names something the repository lacks. Each warning gives the file and
line of both places, or of the mention and the missing target. Raven's own
managed text, fenced code, and gitignored paths are left out, and the files are
never edited.

```sh
raven assess          # static wiring checks, runs nothing
raven assess --run    # execute the lint, format, typecheck, and test gates
raven assess --json   # machine-readable, combines with --run
```

Exit `1` when a gate fails or a required config is missing, `0` otherwise.
