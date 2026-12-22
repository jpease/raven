---
name: raven-task-complete
description: Use when reporting that a unit of work is finished, blocked, or stopped, to write the final report in the form a reviewer needs.
---

# Task Complete

## Skip When

- The change is docs-only, config-only, or a one-line edit with no behavior change.

## Terminal States

A unit of work ends in one of three states. Name which one before handing off.

| State | What it means | Test |
|---|---|---|
| Success | The capability works on the real path, and the case that motivated the work behaves differently now. | Run what was asked for and show the output. |
| Progression | One blocker is removed and the next is isolated. This is a success condition. Do not report it as a partial failure. | The report carries the blocker removed, the next blocker, and the evidence isolating it: a failing command, a stack frame, a diff that moves the symptom. |
| Stop | Further work needs scope the task does not have, a patch over the cause instead of a fix, or logic that can no longer be followed. | One trip condition holds: the same test failed after three consecutive fixes aimed at it; a fix needs code the task did not scope; the diff grows while the failing signal does not change. |

## Process

1. **Disposition discovered work.** List anything found during this unit that falls outside its acceptance criteria, including findings from subagents, and assign each a disposition per `raven-triage-discovery`.
2. **State design intent that the diff cannot show:** the constraint that forced this design, the alternative rejected, or a non-obvious behavior. Tag its source: `user-stated`, `repo-derived` (cite the file or doc), or `inferred`. An inferred reason is a guess until the user confirms it.
3. **Name what needs human eyes.** Rank the parts of the diff a reviewer should read, and say why: it is hard to undo, it touches stored data or a public contract, or it rests on a judgment the gates cannot check.
4. **Offer a lessons pass.** Skippable and short. List owner corrections, commands that failed until fixed, and rules the owner repeated. Propose one home for each: a precedent entry, a project doc, a check or hook, a skill, or nothing. Prefer a check when one can enforce the lesson. Write nothing without approval, as in `.claude/docs/raven-precedents.md`.

When using `raven-project-lifecycle`, do this before `raven-session.py --complete <unit>` (`.claude/scripts/` for Claude Code, `.codex/scripts/` for Codex, `.agents/scripts/` for Antigravity CLI).

## Output

Always:

> State: [Success | Progression | Stop] — [the test from `Terminal States` that puts it there].

On success, naming the exact scope that ran:

> Verified: [test command and result]. Diff scoped to [N files]. Gates run at commit and push.

When gaps exist:

> Gap: [what was not verified and why]. Residual risk: [what remains unchecked].

Always:

> Intent: [the constraint, the rejected alternative, or the behavior a future reader would trip on]. Source: [user-stated | repo-derived | inferred]. If none: `Intent: none — mechanical rename, no design decision.`

Always:

> Discovered work: [each item's disposition per `raven-triage-discovery`]. If none: `Discovered work: none.`

Always, as the last line, so it cannot scroll out of view:

> Needs review: [the parts a human should read, most consequential first, each with the reason]. If none: `Needs review: none — the gates cover this diff.`
