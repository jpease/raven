# Repo Anti-Pattern Registry

A record of anti-patterns *this repository* keeps producing. Raven ships it
almost empty because the content is repo-specific.

It lives in `.claude/docs/` so it loads on demand: a registry that grows should
not cost every session's context budget.

## When To Add An Entry

Add an entry only when two instances of the same pattern are demonstrable in
the same review, cited by file and line at recording time. A single
instance stays an ordinary review comment and is never recorded on its own.

This registry keeps no memory across sessions. A pattern whose two instances
land months apart, in different reviews, is never recorded; the alternative is a
growing list of unconfirmed sightings.

## Entry Format

Each entry is a level-3 heading (the pattern's short name) with four fields:

- **Status**: `observed` | `promoted to <check-name>` | `retired`
- **Pattern**: what it looks like — concrete, code-shape description, plus
  the two cited instances (file:line) that justified recording it
- **Why**: why it is wrong *here* — repo-specific; a general style opinion does not qualify
- **Instead**: what to do instead

## Status Lifecycle

1. `observed` — recorded once two cited instances exist in the same review.
   Reviewers may cite this entry in future findings instead of
   re-explaining the issue each time.
2. `promoted to <check>` — once the pattern is mechanically detectable,
   recommend a Semgrep rule (or the project's existing static-analysis
   equivalent) wired into the gate, naming the check. Writing the rule and
   wiring the gate is separate, authorized implementation work per Pause
   And Ask; the reviewer does not do it directly. Update the status to
   name the check once that work lands — a promoted entry should stop
   consuming reviewer attention, since the gate catches it now.
3. `retired` — the motivating conditions are gone (code refactored away, check
   removed, pattern stopped recurring). Delete retired entries the next time
   this file is edited.

## Semgrep Is Optional

Promotion assumes the pattern is mechanically detectable, and does not require
Semgrep specifically. If Semgrep is not configured for this repo, promote to
whatever deterministic check the project already uses (linter rule, ast-grep
rule, custom CI script), or leave the entry at `observed` indefinitely. Never
block recording an entry on Semgrep availability.

## Template Entry (illustrative only — replace or delete)

### Example: placeholder pattern name

- Status: observed
- Pattern: describe the concrete code shape here. Raven leaves this blank.
- Why: describe why it is wrong for *this* codebase. Raven leaves this blank.
- Instead: describe the preferred alternative. Raven leaves this blank.
