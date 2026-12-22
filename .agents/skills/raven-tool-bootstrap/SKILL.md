---
name: raven-tool-bootstrap
description: Use when the Raven tool check reports missing tools, or when the user asks to check, install, remember, or stop reminding about recommended tools.
---

# Tool Bootstrap

Goal: respond to Raven tool availability checks without repeated tool discovery.

## Skip When

- No tool check was requested or reported.
- The task can proceed using installed baseline tools.

## Required Constraints

- Do not install tools silently.
- Do not suppress future reminders without explicit user approval.
- Treat `.mcp.json` tools as optional local capabilities until verified.
- If the SessionStart hook reports missing tools, ask whether the user wants installation, instructions, a later reminder, or no future reminders.

## Reading The Roster's `Absent` And `Optional` Lines

The session capability roster (`raven-capability-roster.py`) splits missing tools into two lines:

- `Absent` — a tool with no fallback. Always worth raising: nothing else in the session covers the gap it names.
- `Optional` — a name-only list of tools where something else already covers the work (another approved control, a platform default). Worth mentioning only when the current task actually needs that tool; the reasoning for why each one is optional is not in the roster output — look it up in the prober's `TOOLS` table (`raven-tool-check.py`) if the user asks why.

## Commands

The tool-check helper ships per adapter: `.claude/scripts/raven-tool-check.py` (Claude Code), `.codex/scripts/raven-tool-check.py` (Codex), or `.agents/scripts/raven-tool-check.py` (Antigravity CLI). Use the one your agent installed.

After tools are installed or verified, update Raven's local tool-check cache so SessionStart does not repeat the same prompt:

```sh
python <scripts-dir>/raven-tool-check.py --write
```

If the user chooses not to be reminded:

```sh
python <scripts-dir>/raven-tool-check.py --no-reminder
```

Use `python3`, `py -3`, or the active virtual environment if `python` is not the correct launcher.

## Issue-Tracker CLI Tools

These are checked only when `[issue_tracker].platform` is set in `.raven/config.toml`:

| Platform | CLI    | Install                                                 |
| -------- | ------ | ------------------------------------------------------- |
| `github` | `gh`   | `brew install gh` / https://cli.github.com              |
| `gitlab` | `glab` | `brew install glab` / https://gitlab.com/gitlab-org/cli |

If `platform = "github"` and `gh` is missing, or `platform = "gitlab"` and `glab` is missing, ask the user whether to install, get instructions, remind later, or stop reminding — same flow as other missing tools.

Sub-issues (`gh issue create --parent`, used by `raven-triage-discovery`) need gh 2.94 or later; check with `gh --version`. On older gh, add task-list checkboxes to the parent issue body by hand. `raven-session.py --init --parent` only records the parent number and never calls gh.
