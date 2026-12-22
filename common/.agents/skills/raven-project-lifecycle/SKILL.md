---
name: raven-project-lifecycle
description: Use for multi-session or multi-unit tasks where you need brownfield detection, work scoping, and session state. Skip for single-unit tasks, one-off fixes, or doc-only changes.
---

# Project Lifecycle

Lightweight session orchestration for tasks that span multiple units or sessions. Scopes work, tracks progress, and delegates execution to appropriate Raven skills. Does not replace AI-DLC or full lifecycle frameworks — use those when you need phased requirements, NFR design, or structured approval workflows.

For projects with an external issue tracker, check `[issue_tracker].platform` in `.raven/config.toml`:

- `github` or `gitlab`: the issue holds the scope, acceptance criteria and status, through `gh` or `glab`; this skill tracks the local session. Update the issue when the plan changes or work stops partway
- `none`: this skill is the sole task tracker

When an issue excludes something without saying where the line falls, read the issue on the other side of it before choosing a design.

## Skip When

- The task is a single unit completable in one session with no context-loss risk
- The user has already scoped and decomposed the work explicitly
- The task is a one-off fix, doc change, or isolated refactor

## Required Constraints

- Never implement code directly; always delegate to the appropriate Raven execution skill
- The session helper ships per adapter: `.claude/scripts/raven-session.py` (Claude Code), `.codex/scripts/raven-session.py` (Codex), or `.agents/scripts/raven-session.py` (Antigravity CLI). Steps below write it as `raven-session.py`; run it with `python <that path>`
- Always call `raven-session.py --status` before beginning Phase 3 to confirm the current unit
- Always call `raven-session.py --complete <unit>` at the end of each unit — the checkpoint hook will validate before allowing it

## Phase 1 — Workspace Detection

1. Check for existing `.raven/session.md`:
   - If found: run `raven-session.py --status` and jump to Phase 3
2. Scan for brownfield signals: source files, dependency manifests, git history, existing configs
3. Classify: **greenfield** (no existing code) or **brownfield** (existing codebase)
4. If brownfield: map the architecture before scoping, with the `raven-codebase-cartographer` subagent when it would take many searches

## Phase 2 — Scoping

1. Decompose the work into ordered, named units — each completable in a single session and small enough to review. Review attention is the limit: a unit expected to exceed roughly 1,000 changed lines, tests included, gets split again, recursively, so each diff can pass `raven-task-complete`'s Needs review step
2. Name units with kebab-case (e.g., `add-auth-middleware`, `write-auth-tests`)
3. Run: `raven-session.py --init <greenfield|brownfield> <unit-1> <unit-2> ...`
   - If the parent task is a tracked issue and `[issue_tracker].platform` is set, add `--parent <issue-number>`
   - After `--init`, create child issues manually using `gh issue create` or `glab issue create`, then record each with `raven-session.py --link <unit> <issue>` — do not hand-edit `session.md`
4. Present the unit plan to the user and wait for confirmation before proceeding

## Phase 3 — Execution Loop _(repeats per unit)_

1. Run `raven-session.py --status` — confirm the current unit
2. Select the appropriate Raven execution skill:
   - New feature or behavior → `raven-implement-feature`
   - Rename, move, or API change → `raven-safe-refactor`
   - Test coverage gap → `raven-write-tests`
   - Red check in CI → `.claude/docs/raven-ci-failures.md`
3. Execute that skill for the current unit
4. Run `raven-session.py --complete <unit-name>`
   - The checkpoint hook validates this before allowing it to succeed
5. If the context block in `session.md` grows large, the script will warn — run `--archive` after user confirmation
6. Advance to the next unit

## Phase 4 — Wrap-up

1. Run `raven-session.py --status` to confirm all units complete
2. Re-read the parent task's original acceptance criteria (issue or plan) and check each item against what shipped. Confirm every deferral recorded per `raven-triage-discovery` was resolved. An unmet item becomes a new unit or a filed issue, never a silent close
3. Summarize changes across all units and files touched
4. Suggest next steps: PR, review, deploy
