# Upgrading and Merges

How `raven upgrade` decides what to touch, what happens when a file already
exists, and how to settle a conflict for good. For command syntax, see
[Commands](commands.md).

## What an upgrade changes

`raven upgrade --dry-run` sorts every file into one of these buckets:

- Will copy new Raven files
- Will upgrade unchanged Raven-managed files
- Already up to date; will not copy
- Manual merge required (locally modified Raven-managed files; will be left
  untouched)
- Manual merge required (existing files Raven does not manage; template ships
  its own version)
- Locally customized; template unchanged, so left untouched (no merge needed)
- Needs consent to adopt as Raven-managed (existing file Raven does not yet
  own; left untouched, no merge artifact -- see `--adopt <path>`)

The last two only appear when there is something to report in them. After
the buckets it lists the files it would remove and the ones it keeps because
you edited them, both for files the template dropped and for files a config
change deactivated (see [Removing files the template
dropped](#removing-files-the-template-dropped)).

Raven overwrites two things and nothing else: paths you named explicitly on
the command line, and managed files whose current content still matches the
hash in `.raven/manifest.json` from the last install. Project-owned content
survives by default. Some destination states, such as an unreadable
`.raven/manifest.json` or a symlinked `.gitignore`, make `install`, `upgrade`
(including `--dry-run`) and `accept` exit 2 and change nothing; [When install,
upgrade or accept refuses](commands.md#when-install-upgrade-or-accept-refuses)
lists them.

### Removing files the template dropped

An upgrade also deletes Raven-managed files the template no longer ships, but
only when the file still matches its recorded baseline exactly. Edit it and
Raven reports it and leaves it alone. Starter tool configs such as
`pyproject.toml` are never removed.

Raven also removes only paths it could have shipped: anything under
`.raven/`, a `raven-*` or `raven.*` path under `.agents/`, `.claude/`,
`.codex/`, `.antigravity/` or `.gemini/`, a retired root file such as
`GEMINI.md`, or a file some current Raven template ships. For a manifest entry
naming any other path, Raven prints a warning and keeps the file.

Turning off a `[components.antigravity]` entry in `.raven/config.toml` works
the same way: its files are removed if untouched, reported and kept if not.
Turning off any other component, or adding an `exclude_paths` entry, stops
Raven installing and upgrading those files but leaves existing copies in
place; delete them by hand if you want them gone.

`[exclude]` also covers `.gitignore`, `.gitattributes` and `.ignore`, which
Raven otherwise adds lines to on every upgrade. With `.gitignore` excluded,
ignore `.raven/merge/`, `__pycache__/` and `.claude/settings.local.json` some
other way, such as `.git/info/exclude`.

Raven no longer ships a Gemini CLI adapter; its replacement is the Antigravity
CLI (`agy`) one. On the first upgrade, Raven rewrites `[components.gemini]` as
`[components.antigravity]`: `hooks`, `scripts` and `subagents` keep their
values, `settings` becomes `mcp`, and `rules` and `root_instructions` are
dropped, since agy has no command-policy file and reads `AGENTS.md` itself.
The `raven-*` files and `raven.toml` Raven installed under `.gemini/`, and
`GEMINI.md`, are removed like any other file the template stopped shipping;
any you edited are kept and reported. `.gemini/settings.json` is outside
Raven's namespace, so Raven warns about it and keeps it; delete it by hand if
you no longer use Gemini CLI.

Raven migrates the `[components.gemini]` header in any spelling TOML allows,
such as `[ components.gemini ]` or `[components."gemini"]`. A `gemini` table
written as dotted keys (`gemini.hooks = true` under `[components]`) is not
rewritten: Raven leaves `.raven/config.toml` unchanged and prints a warning
telling you to move the keys under `[components.antigravity]` by hand. A
`--dry-run` prints the same warning.

### Switching templates

Changing `template` in `.raven/config.toml` swaps the entire shipped file set,
so Raven refuses the upgrade until you confirm:

```sh
raven upgrade --confirm-template-switch
```

### `.gitattributes` and line endings

`.gitattributes` is append-only, not managed as a whole file. Raven adds the
`eol=lf` lines its shipped hooks and scripts need — so a Windows checkout of a
`#!`-invoked file is not corrupted with CRLF — and adds only the lines that are
missing. It never reorders or removes a line outside Raven's own labeled block.
Inside that block it removes one line an earlier release shipped, the blanket
`* text=auto`, which overrode a repository's own `-text` and `binary` rules.
This runs on
every install and upgrade, so a line added by a later Raven release still
reaches a repository that installed earlier.

Git applies `eol=lf` at checkout time, so a working tree checked out before
Raven added those lines keeps the line endings it already has. On Windows, or
anywhere else you need the shipped hooks renormalized in an existing clone, do
it once after upgrading:

```sh
git rm --cached -r . && git reset --hard
```

Raven does not run this for you.

### `.ignore` and searchable guidance

`.ignore` is append-only on the same terms. `rg`, `fd` and `ast-grep` read it
through the same `ignore` crate, and all three skip a dot-directory unless
something un-hides it — so without this file the `.agents/`, `.claude/`,
`.codex/` and `.raven/` guidance Raven just installed is invisible to the tools
`AGENTS.md` tells an agent to reach for first, and the search comes back empty
rather than reporting that it skipped anything.

Raven appends one `!` negation per directory and nothing else. A negation can
only un-ignore, so the merge cannot hide a path you were already searching, and
a negation for a directory you do not have is inert. Git does not read
`.ignore` at all. Delete the lines if you want them gone; the only effect is
that the guidance stops turning up in a default search.

The home directory itself is the one destination Raven skips: there
`.claude/` is Claude Code's runtime state rather than shipped guidance, and
un-hiding it would pull gigabytes of transcripts and caches into every search
from `$HOME`. A repository *under* your home directory is unaffected.

## `.raven/config.toml` is read as TOML

Raven reads `.raven/config.toml` with Python's standard TOML parser. Earlier
releases used a looser reader, so a config that worked before can now stop a
command with `... is not valid Raven config`, followed by the line and column.
Four things the old reader accepted are errors now:

- an unquoted string, `template = python`; write `template = "python"`
- a section header that appears twice, such as a second `[exclude]` added at
  the end of the file; merge the keys into the first one
- a key assigned twice in one section
- a boolean in any other case than `true` or `false`

A source whose name contains a dot needs quotes: `[sources."a.b"]`.

The hooks installed in your repository keep their own lenient reader and are
unaffected.

## Requiring the secret scan

Raven's pre-commit hook scans staged changes with
[Betterleaks](https://github.com/betterleaks/betterleaks) 2.0.3 or a later 2.x,
and with gitleaks where that is absent. With neither, it refuses the commit,
unless `.raven/config.toml` opts out:

```toml
[git_hooks]
require_secret_scan = false
```

The key applies only when neither is installed; an installed one always scans. Unset counts as `true`, and new installs ship `true`.

Betterleaks runs with the rules in `.raven/git-hooks/lib/`: its provider rules
plus gitleaks' rules. It checks no found value with its provider. Unlike
gitleaks, it reads no `.gitleaks.toml`. A project that has one, or a
`.gitleaksignore`, stays on gitleaks until it has a `.betterleaks.toml`, which
`scripts/build-secret-rules.py --project <dir>` in a Raven checkout writes from
the `.gitleaks.toml`.

`raven upgrade` asks once, while the key is unset, and writes your answer.
Answering yes with neither installed prints where to get Betterleaks; Raven installs nothing.

- `--require-secret-scan` or `--no-require-secret-scan` answers without the
  prompt, and replaces an earlier answer.
- Without a terminal, as in CI, nothing is recorded, and the upgrade says that
  commits will fail on a machine with neither scanner.
- `--dry-run` only reports that the decision is pending.
- `--sync-config` writes your answer into a `[git_hooks]` section it appends, or
  leaves the key commented out when there is no answer.
- A repository whose config keeps Raven's pre-commit hook out is not asked.

If you edited `.raven/git-hooks/pre-commit`, the upgrade leaves it alone, and it
keeps its old behavior until you merge the new version from `.raven/merge/` and
run `raven accept`. Under husky or another hook manager Raven's hook does not run
at all; add `gitleaks git --staged --redact` to the manager's pre-commit hook to
scan there. `raven doctor` warns in both cases while the scan is required, until
the active hook mentions betterleaks or gitleaks.

The pre-commit framework writes its own `.git/hooks/pre-commit`, which Raven
leaves alone, so Raven's scan does not run there either. `raven doctor` reports
that file and the settings it disables.

## When a file already exists

### Guided merge

For a locally modified Raven-managed file, or an existing file Raven does not
track yet, Raven leaves your file alone and writes review artifacts under
`.raven/merge/`:

- `<file>.raven` — the current template version
- `<file>.diff` — a review-only diff from your file to the template
- `<file>.instructions.md` — how to merge

### Adoption

Raven can take over four files outright: `CLAUDE.md`, `.claude/settings.json`,
`.mcp.json` and `.codex/config.toml`. For those it asks for consent and writes
no merge artifact; see [Adopting a file Raven owns](#adopting-a-file-raven-owns).
`AGENTS.md` is never adopted, only merged.

## `AGENTS.md` and `CLAUDE.md`

Raven treats `AGENTS.md` as canonical and normally installs `CLAUDE.md` as a
plain one-line file containing the Claude Code import directive `@AGENTS.md`
(not a symlink — a symlink breaks on a Windows checkout without symlink
support, since git materializes it as a regular file holding the literal
target text instead).

When either file already exists, Raven writes merge artifacts under
`.raven/merge/`:

- `AGENTS.md.raven` or `CLAUDE.md.raven` — the suggested content
- `*.instructions.md` — a short merge note for the project owner
- `*.patch` — an append-only patch, when the suggestion is safe to express as
  text

For an existing `CLAUDE.md`:

- Raven leaves it alone by default.
- To take Raven's version instead, answer `Y` at the prompt or run with
  `--adopt CLAUDE.md`.
- Adoption moves your file to `CLAUDE.md.bak`.
- If that backup already exists, Raven fails rather than overwrite it.

The generated `AGENTS.md` patch wraps Raven's guidance in a marked block with
a content hash. Apply that block unedited, and later upgrades update only the
block, not the rest of your `AGENTS.md`. Edit
inside the block and the next upgrade reports it as needing a manual merge.

## `.claude/settings.json`

Raven owns `.claude/settings.json` as managed content. It upgrades in place
like any other template file, with no merge artifact.

`.claude/settings.local.json` is Claude Code's own local-overrides layer — put
your personal preferences there. Raven never manages it, and gitignores it the
first time it installs or adopts `settings.json`.

List-type settings in `settings.json` — `permissions.allow`/`deny`, `hooks`,
`env` — merge across scopes, so Raven's copy can only add to what a developer
already approved personally, never take it away. Scalars (`model`, `theme`,
`effortLevel`) don't merge: the highest-precedence scope wins outright, and
`.claude/settings.json` outranks a developer's own `~/.claude/settings.json`.
Since Raven upgrades this file in place across every install, a scalar added
here would silently override that personal preference for everyone on the
next upgrade. Put a personal
preference in `settings.local.json` or `~/.claude/settings.json`.

- On a clean install Raven writes `.claude/settings.json` immediately, and
  later upgrades update it in place.
- If the repository already has a hand-written `.claude/settings.json` that
  Raven does not track, Raven leaves it alone and reports that it needs
  adoption consent.
- To adopt it, answer `Y` at the prompt or run with
  `--adopt .claude/settings.json`.
- Adoption moves your file to `.claude/settings.json.bak` first.
- If that backup already exists, Raven fails rather than overwrite it.
- Once adopted or freshly installed, it is tracked in the manifest and
  upgrades like any other managed file.

## MCP servers

Raven no longer supports GitNexus. An upgrade takes its server out of
`.mcp.json`, `.codex/config.toml` and `.agents/plugins/raven/mcp_config.json`
when you have not edited those files. A `[mcp]` section in
`.raven/config.toml` no longer does anything, so you can delete it.

In a file you have edited, the guided merge shows your own additions as
removals, because the diff runs from your file to the template. A server you
added yourself appears as a deleted line. Remove only what you no longer want,
then run `raven accept <file>`.

For a code-intelligence index such as CodeGraph, `raven doctor` says which of
four things is true:

| Installed | Configured | Reported as | Level |
| --- | --- | --- | --- |
| yes | yes | in use | ok |
| yes | no | installed, not configured | info |
| no | yes | missing (configured but not installed) | warning |
| no | no | not used | info |

Any other missing tool that has an "optional when" note is still reported as a
warning, labelled `[optional]`.

## Adopting a file Raven owns

Adoption is the same one-flag deal for every file Raven owns wholesale rather
than hand-merges:

| Path | What Raven puts there |
| --- | --- |
| `CLAUDE.md` | one-line `@AGENTS.md` import |
| `.claude/settings.json` | Raven-owned Claude Code settings |
| `.codex/config.toml` | rendered from Raven's MCP server definitions |
| `.mcp.json` | rendered from Raven's MCP server definitions |

```sh
raven upgrade --adopt .mcp.json --adopt .codex/config.toml
raven upgrade --adopt all        # every one that needs it
```

`--adopt` is repeatable, accepts `all`, and only ever acts on a file that
actually needs consent — naming one Raven already owns, or one this template
does not ship, does nothing. Every adoption moves your file to
`<path>.bak` first and fails rather than overwrite an existing backup. A
file Raven already tracks and you then edited is *not* adoptable: that is a
local edit, and it keeps the guided-merge path.

## Finishing a merge with `raven accept`

After you merge the template's changes by hand, record the result so future
upgrades stop re-prompting:

```sh
raven accept            # everything pending under .raven/merge/
raven accept .mcp.json  # or specific paths
raven accept --dry-run  # preview
```

`accept` records your merged file as the new baseline — its current content
plus the template version it was merged against — and removes the merge
artifacts. Later upgrades report the file as up to date until Raven's template
changes again, at which point it comes back for merge instead of being
overwritten.
