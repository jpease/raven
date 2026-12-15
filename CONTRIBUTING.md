# Contributing to Raven

Raven maintainers' internal notes are in [docs/internals.md](docs/internals.md).

## Getting Started

```sh
git clone https://github.com/jpease/raven
cd raven
```

Raven's runtime is stdlib-only; developing Raven needs `pytest` and `pytest-xdist`, run through
[`uv`](https://docs.astral.sh/uv/) for a reproducible environment:

```sh
just test
```

`just test` resolves and runs `uv run --group dev python -m pytest` --
no manual venv or `pip install` needed. `uv` isn't required to *run* Raven,
only for this documented verification path; if you don't use `uv`, install
the dev group into your own interpreter and override the launcher:

```sh
python -m pip install --group dev
just PYTHON='python' test        # or: RAVEN_PYTHON=python just test
```

## Development Workflow

Raven uses itself as a live testbed. After changing template files or the installer (`scripts/raven.py`, `scripts/raven_lib/`):

```sh
uv run --group dev python scripts/self-check.py
```

This validates the installed shape, runs `upgrade --dry-run`, applies `upgrade`, then runs the unit tests. If you do not have Raven installed in this repo yet, run `python scripts/raven.py install python` (or your preferred language) first.

## Project Structure

| Path | Purpose |
|---|---|
| `common/` | Shared, canonical template content installed into every destination repo |
| `python/`, `go/`, `rust/`, `typescript/`, `swift/`, `elixir/`, `lua/`, `ruby/`, `dotfiles/` | Per-language template trees |
| `generic/` | Language-neutral template: the shared guidance with no language gates |
| `scripts/raven.py`, `scripts/raven_lib/` | CLI entry point, and the installer and upgrade engine |
| `scripts/self-check.py` | Self-test harness for this repo |
| `tests/` | Unit tests |
| `evals/`, `scripts/eval.py` | On-demand behavioral evaluation of the shipped guidance (see `docs/evaluation.md`) |
| `project-skills/` | Maintenance skills for working in this repo (not shipped to users) |

### Template composition (symlinks)

`common/` is the single source of truth for shared content. Each language tree
**symlinks** its shared paths back to `common/` rather than holding its own copy:
everything except the per-language files listed below. `find <tree> -type l`
prints the current set; for `python/` it is `.agents/{agents,hooks,hooks.json,plugins,scripts,skills}`,
`.claude/{hooks,scripts,settings.json,skills}`, the `raven-*` files under
`.claude/agents`, `.claude/docs` and `.claude/rules`,
`.codex/{agents,hooks,hooks.json,rules,scripts}`, `.raven/git-hooks` and `AGENTS.md`.

To change shared content, **edit the file under `common/` only** — every language
tree inherits it through the symlink. Do **not** copy into a per-language path such
as `python/.agents/skills/...`; that path is a symlink, so the write either no-ops
through to `common/` or breaks the link. Check with `ls -l <tree>/<path>` first.

Files that differ per language are real files: `justfile`, `.raven/mcp.json`
(Raven renders `.mcp.json` and `.codex/config.toml` from it), `CLAUDE.md`,
`README.md`, starter tool configs such as `pyproject.toml`,
`.claude/rules/raven-<lang>.md`, and `.claude/docs/raven-<lang>-quality.md`.

## Making Changes

- **Shared template files** (under `common/`): update the source in `common/`, then run `self-check.py` to verify the installed shape is correct.
- **Per-language files** (`justfile`, `.raven/mcp.json`, `raven-<lang>` rule/quality docs): update the file in each language tree that needs it.
- **Installer** (`scripts/raven.py`, `scripts/raven_lib/`): add or update tests in `tests/` alongside logic changes. The self-check will also exercise upgrade behavior end-to-end.
- **Docs** (`common/.claude/docs/`): edit the `common/` copy only. `self-check.py` fails if a language tree's copy drifts from it, and refreshes the root `.claude/docs/` mirror.

## Pull Requests

- Open an issue first for significant changes so we can discuss the approach.
- Keep PRs focused — one concern per PR.
- Ensure `just check` passes before opening.
- Follow the existing code style (type hints required in Python).

## Reporting Bugs

Open a GitHub issue with steps to reproduce, expected behavior, and actual behavior. For security issues, see [SECURITY.md](SECURITY.md).
