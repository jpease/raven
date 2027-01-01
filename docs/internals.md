# Raven Internals

Notes for people changing Raven itself. The shipped docs under `common/.claude/docs/` describe behavior a destination repository can see; this file keeps the source paths, test names and investigation records behind that behavior, which a destination does not have.

## Unified adapter files

A file that is byte-identical across harnesses is stored once, under `common/.claude/`. The `.codex/` and `.agents/` entries are symlinks spelled to climb back in through `common/`, for example `common/.codex/scripts/raven-session.py -> ../../../common/.claude/scripts/raven-session.py`.

`should_preserve_symlink` in `scripts/raven_lib/template.py` dereferences a symlink, copying real content into the destination, only when its target matches `(\.\./)+common/`. Any other spelling is installed as a symlink. `.claude/scripts` and `.codex/scripts` are separate components, so a destination-level link from one adapter into the other would dangle in a Codex-only install. The shorter `../../.claude/scripts/<name>` resolves to the same file in this repository and is an easy wrong simplification.

`tests/test_claude_script_symlinks.py` pins the spelling and the dereference, and `tests/test_apply.py` installs a Claude-disabled destination to prove real files arrive. The manifest records these files as `KIND_FILE`. `KIND_SYMLINK` remains only for reading an older manifest whose `.claude/skills` was a link.

A unified script cannot embed its adapter directory. `raven-tool-check.py` derives it from its install path (`_adapter_directory_from_install_layout`) without resolving symlinks, and `raven-session-checkpoint.py` and `raven-pre-edit-guard.py` do the same.

When adding an adapter file, classify it in the table in `raven-agent-asymmetries.md`. A unified file is edited once, under `common/.claude/`; a schema-translated file is edited in every tree it exists in. A new file that is byte-identical across every harness that ships it should be unified.

`test_read_guard_has_no_codex_counterpart` and `test_bash_truncator_has_no_codex_counterpart` in `tests/test_claude_script_symlinks.py` keep the intentionally asymmetric hooks (`raven-skeleton-read-guard.py`, `raven-post-bash-truncate.py`) from being swept into a unification. The decision to keep Codex at advisory skeleton guidance is in `docs/research/hook-read-interception.md` and the [skeleton-first reads plan](https://github.com/jpease/raven/blob/08d18adfb76c6cf54eeb25f873df335d8393df9e/docs/superpowers/plans/2026-06-18-skeleton-first-reads.md).

## Codex `hooks.json` launcher

Commit `aa4ec79` replaced a `git rev-parse` wrapper with the inline Python expression each Codex hook repeats. The drift guard in `tests/test_agent_hooks.py` fails when one copy differs.

## Codex `PostToolUse` replacement under Code Mode

A first capture on codex-cli 0.172.0 (2026-11-24) saw the truncator hook fire while the model still received all 400 lines. Every model in the catalog declares `tool_mode: "code_mode_only"`, so the model writes a JavaScript `exec` cell that calls `tools.exec_command(...)`. The hook fires on that nested call, but `PostToolUseFeedbackOutput::code_mode_result` returns `self.original` (`codex-rs/core/src/tools/registry.rs`, near line 391).

Source, identical across rust-v0.172.0, main and rust-v0.174.0-alpha.1: `parse_post_tool_use` (`codex-rs/hooks/src/engine/output_parser.rs`, near line 207) accepts `continue: false` plus `reason`; `events/post_tool_use.rs` (near lines 217-231) turns them into a feedback message; `registry.rs` (near lines 1085-1100) swaps the model-visible `to_response_item` for that text, or returns an error for `decision: "block"`. Every shell path reports `tool_name: "Bash"` (`handlers/unified_exec.rs`).

Live captures used a `seq 1 400` command and a scratch hook keeping 40 lines, with an isolated `CODEX_HOME`, `--dangerously-bypass-hook-trust` and `web_search=disabled`. With a catalog copy setting `tool_mode: "direct"`, codex-cli 0.172.0 and 0.174.0-alpha.5 both delivered the replacement. With the default catalog, 0.174.0-alpha.5 gave the model all 400 lines.

## Bash guard

Every rule in `raven-pre-bash-guard.py` runs through `_find_destructive_rule`, which follows nested payloads (`sh -c`, `eval`, herestrings, `ssh`, `xargs`) to `_MAX_NESTING_DEPTH` and applies every rule at every level. A rule added elsewhere, such as a second pass over top-level segments, misses nested commands.

`main` scans each command twice: with backslash-continued lines joined, as the shell reads them, and split at every newline. The second scan keeps a wrong join from hiding a command. `_comment_start` finds comments because `shlex` takes a `#` inside a word for one.

Irreversible commands are a second walk of the same function with `_irreversible_rule`, made only when no deny rule matched, so a deny always wins.

Secret reads are asked then too. `_printed_paths` follows the same payloads and also tracks `cd` per subshell, and `raven_secrets.py` judges each path it yields. To cover another program that prints files, add it to `_READERS` with the options that take a value and the ones that make it print no content. A missing value option turns the search pattern into a file name and refuses ordinary searches.

Slice a nested payload out of the original tokens with `_first_operand_index`. Rebuilding it from normalized positionals drops its flags (`xargs rm -rf /` becomes `rm /`). Reassemble the slice the way the program treats its argv: `ssh` space-joins its arguments for the remote shell, and `xargs` execs its argv, so its payload is re-quoted with `shlex.join`. `_VALUE_TAKING_OPTIONS` keeps an option value such as `ssh -p 2222` from hiding the payload.

## Native deny rules and their tests

`common/.claude/settings.json` holds `permissions.deny`. `tests/test_permissions_deny.py` keeps it in step with the hooks:

- `ProgramOptionBearingCoverageTests` pins each gap the native layer cannot close with `expect_covered=False`, so broadening a rule to close one fails.
- `permissions.deny` ships the spellings in the `DENIED_BASH_COMMANDS` fixture (`tests/test_agent_hooks.py`), and every one must be covered.
- No `Read(...)` rule may return; `_read_rule_matches` models gitignore-style matching for the old rules.
- `NoCautionOrEditRuleAdditionsSlippedIntoDenyTests` keeps `Edit(...)`/`Write(...)` and caution-tier patterns out.
- `PipeToShellIsHookOnlyTests` asserts no `curl`/`wget` entry ships.
- Every edit-guard `BLOCKED` sample must trip the secret-read guard.

## Append-only merges

`blocks.ensure_gitattributes_lines` reads the `eol=lf` lines from `common/.gitattributes` and appends the missing ones to a destination's `.gitattributes`. `blocks.ensure_ignore_lines` does the same for `.ignore`. Both template files are in `MERGE_ONLY_TEMPLATE_PATHS` (`scripts/raven_lib/constants.py`), which keeps them out of the normal template walk so neither becomes a `will_copy` or `will_upgrade` entry.

## Skills and `model:`

`tests/test_skills.py::SkillModelOverrideTests` fails when a shipped skill sets `model:` without a registered reason.

## Freshness markers

`scripts/self-check.py` warns when a third-party setup doc's `Last verified:` date is missing or older than its window.
