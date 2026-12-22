---
name: raven-triage-discovery
description: Use when work outside the current issue's scope is discovered mid-task and needs an explicit disposition, or before filing any new issue.
---

# Triage Discovery

Work found mid-task that falls outside the current issue's acceptance criteria needs a disposition; a mention is not enough. This skill assigns one.

## Skip When

- The finding is already covered by the current issue's stated acceptance criteria.
- An open issue already owns the finding, by the search in `Before Filing`. Add what is new there and move on.

## Required Constraints

- Every finding outside current scope gets exactly one disposition: FOLD IN, DEFER, FILE, or DROP.
- A comment on the current issue or its epic is not a disposition. It is legitimate only as a pointer to a filed issue, never as the terminal record of new work.
- When the choice between FILE and DROP is unclear, file. A closable issue costs less than an invisible one.
- State every disposition to the user. An unstated DROP is indistinguishable from having forgotten.

## Dispositions

| Disposition | Applies when | Required action |
|---|---|---|
| FOLD IN | The finding is inside the current issue's stated scope | Fix it in this diff; name it in the completion summary |
| FILE | The finding is real work outside current scope | Create a new issue linked to the parent or epic |
| DROP | The finding was considered and rejected | State the reason to the user in the completion summary |
| DEFER | A later sibling unit or existing child issue is planned to cover it | Write the item and rationale into that unit's record: its child issue body or a comment there, else the unit's entry in the plan under `.raven/plans/` |

## Before Filing

Look for an existing owner first. The duplicate that slips through is work already listed as an unchecked acceptance criterion inside another open issue, where no title matches.

1. Search on the server instead of listing every issue: `gh issue list --state open --search "<keyword>"`, or `glab issue list --search "<keyword>" --in title,description`.
2. Read the full body of each likely match, of the parent and its other children, and of any issue they reference: `gh issue view <n> --json body`, or `glab issue view <n>`.
3. If an unchecked criterion already covers the work, comment on that issue with what you learned. Do not file a second one.
4. If a duplicate turns up later, move its evidence to the owner, then close it with a link there.

## Filing

- File as a child of the parent so the parent shows it: `gh issue create --parent <n>`, or on GitLab `glab work-items create --type task --parent <n>`.
- Where child linkage is unavailable (gh older than 2.94, or a tracker without it), add a task-list checkbox to the parent body instead.
- A deferral lives in the sibling's record, not only in this unit's summary, so it survives if that unit never picks it up. `raven-project-lifecycle` wrap-up checks every recorded deferral was resolved.
- With no tracker configured, record the item in the repository's durable planning location, such as `.raven/plans/`, and state it in the completion summary. Never chat-only.
- Title the issue with the problem. Body carries the evidence: file, symbol, and what you observed. State in the body that the agent found it and no human has confirmed it is wanted.

## Rationalization Check

| Thought | Reality |
|---|---|
| "The epic already mentions this area" | An area is not an issue. Nothing schedules an area. |
| "I'll just fix it while I'm here" | That is FOLD IN only if it is in scope. Otherwise it is silent scope expansion. |

## Output

State the disposition of every finding before declaring the unit of work done:

> Discovered work: [N] item(s). FOLD IN: [what, now in this diff]. DEFERRED -> [unit or #num]: [what — why]. FILED: [#num — title]. DROPPED: [what — why].

When there is none:

> Discovered work: none.
