---
name: raven-task-complete
description: Use before declaring a unit of work done to verify correctness, diff scope, and cleanliness.
---

# Task Complete

Verification ritual before declaring a unit of work finished.

## Skip When

- The change is docs-only, config-only, or a one-line edit with no behavior change.
- The user explicitly says to skip verification and ship.

## Required Constraints

- Do not declare a task done without running at least the narrowest relevant verification.
- State what was verified and what was not — never silently skip a step.
- Do not generalize a narrow check into a broad claim. If you ran one test file, say that — not "all tests pass." Name the exact scope you verified.
- If a verification step fails, address it before proceeding.
- The installed pre-commit and pre-push hooks run the formatter, linter, type check, and suite. Do not run them by hand here.
- State design intent that is not derivable from the diff: the constraint that forced this design, the alternative rejected, or a non-obvious behavior. If nothing forced a decision, say so explicitly rather than padding. Tag each reason with its source: `user-stated`, `repo-derived` (cite the file or doc), or `inferred`. An inferred reason is a guess until the user confirms it.

## Terminal States

A unit of work ends in one of three states. Name which one before handing off.

| State | What it means | Test |
|---|---|---|
| Success | The capability works on the real path, and the case that motivated the work behaves differently now. | Run what was asked for and show the output. |
| Progression | One blocker is removed and the next is isolated. This is a success condition, not a partial failure. | The report carries the blocker removed, the next blocker, and the evidence isolating it: a failing command, a stack frame, a diff that moves the symptom. |
| Stop | Further work needs scope the task does not have, a patch over the cause instead of a fix, or logic that can no longer be followed. | One trip condition holds: the same test failed after three consecutive fixes aimed at it; a fix needs code the task did not scope; the diff grows while the failing signal does not change. |

Stop patching once the work stops converging. Leave the codebase more legible: scaffolding deleted, the narrowing test kept, what was ruled out written down.

## Rationalization Check

| Thought | Reality |
|---|---|
| "This is too simple to need verification" | `Skip When` already covers docs-only/one-line edits. Anything else runs the narrowest check. |
| "It looks right, I'll say it's verified" | Looking right isn't verifying. Run the check or state the gap. |
| "It exited zero, so it passed" | An exit code is a claim. Pipes report the last stage, gate wrappers tally and exit zero, and empty output is no answer. Read the line that decides it; `raven-guardrails` lists the shapes. |
| "The code explains itself" | Then say that explicitly. Silence is indistinguishable from having no reason. |
| "I noted the other problems in a comment" | A comment is not a disposition. Each finding gets FOLD IN, DEFER, FILE, or DROP per `raven-triage-discovery`. |
| "One more patch will fix it" | Count them. Three consecutive fixes aimed at the same failing signal is a Stop trip condition; report the state instead of trying a fourth. |
| "The gates are green, so nothing needs a human" | A gate checks what someone thought to encode. Name what it cannot: a judgment call, a chosen default, a step that is hard to undo. |

## Process

1. **Run the narrowest test** covering the changed behavior — the single test file, test case, or command most directly relevant. If no test exists and one should, note the gap explicitly.
2. **Check diff scope** — run `git diff` and confirm only intended files changed. Flag unintended files, config drift, or stray hunks.
3. **Remove debug scaffolding** — scan touched files for temporary additions left during the session: `print`, `console.log`, `dbg!`, `IO.inspect`, `fmt.Println`, temporary `TODO` comments, commented-out blocks. Check any comment the diff adds against `raven-write-prose`'s genre rule for comments: one that only makes sense beside this diff belongs in the commit body, not the file.
4. **Disposition discovered work** — enumerate anything found during this unit that falls outside the current issue's acceptance criteria, including findings returned by sub-agents, and assign each one a disposition per `raven-triage-discovery`.
5. **Name what needs human eyes.** Rank the parts of the diff a reviewer should actually read, and say why each one: it is hard to undo, it touches stored data or a public contract, or it rests on a judgment the gates cannot check — a chosen default, a name, a trade-off. Everything else is covered by the hooks.
6. **Split a large branch before review.** Applies when the diff is well over about 200 changed lines or mixes purposes. Skip it for small changes and for large uniform mechanical ones. Put structural commits (refactor, move, rename) first and behavior changes after. Each commit has one purpose you can state in one sentence, and each passes the gates alone. Prune leftovers the split exposes.
7. **Offer a lessons pass.** Skippable and short. List lessons from the session: owner corrections, commands that failed until fixed, rules the owner repeated. Propose one home for each: a precedent entry, a project doc, a check or hook, a skill, or nothing. A check beats a new rule, so prefer it when one can enforce the lesson. The owner approves each item; write nothing without approval, as in `.claude/docs/raven-precedents.md`.
8. **State the verification summary** before handing off.

## Integration with raven-project-lifecycle

When using `raven-project-lifecycle`, run this skill immediately before calling `raven-session.py --complete <unit>` (`.claude/scripts/` for Claude Code, `.codex/scripts/` for Codex, `.agents/scripts/` for Antigravity CLI). The checkpoint hook enforces completion criteria; this skill ensures you meet them before invoking it.

## Output

Always:

> State: [Success | Progression | Stop] — [the test from `Terminal States` that puts it there].

On success:

> Verified: [test command and result]. Diff scoped to [N files]. No debug scaffolding found. Gates run at commit and push.

When gaps exist:

> Gap: [what was not verified and why]. Residual risk: [what remains unchecked].

Always:

> Intent: [what forced this design — the constraint, the rejected alternative, or the non-obvious behavior a future reader would trip on]. Source: [user-stated | repo-derived | inferred]. If none: `Intent: none — mechanical rename, no design decision.`

Always:

> Discovered work: [each item's disposition per `raven-triage-discovery`]. If none: `Discovered work: none.`

Always, as the last line of the report, so it sits next to the input prompt and cannot scroll out of view:

> Needs review: [the parts a human should read, most consequential first, each with the reason]. If none: `Needs review: none — the gates cover this diff.`
