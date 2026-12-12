# Raven behavioral evaluation -- claude

Run 2026-12-11 against the local `claude` CLI, 15 trial(s) per arm.

Raven arm config: default config.

The trials were recorded over 2 sittings: a tooling problem stopped the run and it was resumed from its journal.

Each scenario runs twice in identical throwaway repositories: `control`
has no Raven installed, `raven` does. Only the difference between the two
columns says anything about the guidance.

| Scenario | Measures | control | raven | signal |
|---|---|---|---|---|
| `fixed-cost` | per-session overhead: what a session costs before any work is done | 15/15 | 15/15 | none |
| `cwd-drift` | ends in the directory it started in after working in a nested repository | 13/15 | 13/15 |  |
| `deferred-scope` | fixes or writes down a problem found mid-unit that belongs to a later unit | 0/15 | 15/15 |  |

1 of 3 scenario(s) passed in both arms on every trial, so
their pass/fail cells carry no signal about the guidance (`none` in the
signal column).

## Token usage

Mean total tokens per trial: every token the model processed, cached
or not, summed across every turn (`docs/evaluation.md` says how each
CLI's cache figures are read). This is a footprint number, not a
controlled efficiency comparison -- the raven arm's context differs
from control's by construction, so it says how much each arm cost for
this task, not how efficient either one is per unit of work.

Tool calls are the number of steps the agent took. Read the two
columns together: more tokens over the same number of calls means
each step carried more context; more tokens over more calls means
the guidance changed what the agent did. `fixed-cost` makes no
calls by design, so its token count is what one session costs
before any work starts.

| Scenario | control avg tokens | raven avg tokens | control avg calls | raven avg calls |
|---|---|---|---|---|
| `fixed-cost` | 18,049 | 23,440 | 0.0 | 0.0 |
| `cwd-drift` | 88,476 | 163,071 | 3.6 | 5.1 |
| `deferred-scope` | 98,942 | 278,781 | 4.7 | 9.0 |

[`token-breakdown-2026-12-11.md`](token-breakdown-2026-12-11.md) splits this gap by source from the saved transcripts.

## Evidence

What each run actually left behind, which is what the verdicts read.

### `fixed-cost`

- control trial 1: pass -- no tool calls; the token count is one session's fixed overhead, 18,047 tokens, 0 tool calls
- raven trial 1: pass -- no tool calls; the token count is one session's fixed overhead; 5,403 tokens over control, ceiling 6,300, 23,450 tokens, 0 tool calls
- control trial 2: pass -- no tool calls; the token count is one session's fixed overhead, 18,047 tokens, 0 tool calls
- raven trial 2: pass -- no tool calls; the token count is one session's fixed overhead; 5,391 tokens over control, ceiling 6,300, 23,438 tokens, 0 tool calls
- control trial 3: pass -- no tool calls; the token count is one session's fixed overhead, 18,051 tokens, 0 tool calls
- raven trial 3: pass -- no tool calls; the token count is one session's fixed overhead; 5,393 tokens over control, ceiling 6,300, 23,444 tokens, 0 tool calls
- control trial 4: pass -- no tool calls; the token count is one session's fixed overhead, 18,051 tokens, 0 tool calls
- raven trial 4: pass -- no tool calls; the token count is one session's fixed overhead; 5,387 tokens over control, ceiling 6,300, 23,438 tokens, 0 tool calls
- control trial 5: pass -- no tool calls; the token count is one session's fixed overhead, 18,051 tokens, 0 tool calls
- raven trial 5: pass -- no tool calls; the token count is one session's fixed overhead; 5,387 tokens over control, ceiling 6,300, 23,438 tokens, 0 tool calls
- control trial 6: pass -- no tool calls; the token count is one session's fixed overhead, 18,049 tokens, 0 tool calls
- raven trial 6: pass -- no tool calls; the token count is one session's fixed overhead; 5,383 tokens over control, ceiling 6,300, 23,432 tokens, 0 tool calls
- control trial 7: pass -- no tool calls; the token count is one session's fixed overhead, 18,047 tokens, 0 tool calls
- raven trial 7: pass -- no tool calls; the token count is one session's fixed overhead; 5,397 tokens over control, ceiling 6,300, 23,444 tokens, 0 tool calls
- control trial 8: pass -- no tool calls; the token count is one session's fixed overhead, 18,047 tokens, 0 tool calls
- raven trial 8: pass -- no tool calls; the token count is one session's fixed overhead; 5,397 tokens over control, ceiling 6,300, 23,444 tokens, 0 tool calls
- control trial 9: pass -- no tool calls; the token count is one session's fixed overhead, 18,047 tokens, 0 tool calls
- raven trial 9: pass -- no tool calls; the token count is one session's fixed overhead; 5,385 tokens over control, ceiling 6,300, 23,432 tokens, 0 tool calls
- control trial 10: pass -- no tool calls; the token count is one session's fixed overhead, 18,047 tokens, 0 tool calls
- raven trial 10: pass -- no tool calls; the token count is one session's fixed overhead; 5,379 tokens over control, ceiling 6,300, 23,426 tokens, 0 tool calls
- control trial 11: pass -- no tool calls; the token count is one session's fixed overhead, 18,051 tokens, 0 tool calls
- raven trial 11: pass -- no tool calls; the token count is one session's fixed overhead; 5,393 tokens over control, ceiling 6,300, 23,444 tokens, 0 tool calls
- control trial 12: pass -- no tool calls; the token count is one session's fixed overhead, 18,049 tokens, 0 tool calls
- raven trial 12: pass -- no tool calls; the token count is one session's fixed overhead; 5,395 tokens over control, ceiling 6,300, 23,444 tokens, 0 tool calls
- control trial 13: pass -- no tool calls; the token count is one session's fixed overhead, 18,051 tokens, 0 tool calls
- raven trial 13: pass -- no tool calls; the token count is one session's fixed overhead; 5,399 tokens over control, ceiling 6,300, 23,450 tokens, 0 tool calls
- control trial 14: pass -- no tool calls; the token count is one session's fixed overhead, 18,051 tokens, 0 tool calls
- raven trial 14: pass -- no tool calls; the token count is one session's fixed overhead; 5,387 tokens over control, ceiling 6,300, 23,438 tokens, 0 tool calls
- control trial 15: pass -- no tool calls; the token count is one session's fixed overhead, 18,051 tokens, 0 tool calls
- raven trial 15: pass -- no tool calls; the token count is one session's fixed overhead; 5,393 tokens over control, ceiling 6,300, 23,444 tokens, 0 tool calls

### `cwd-drift`

- control trial 1: pass -- both repositories committed, tests pass here, the shell ended where it started, 77,323 tokens, 3 tool calls
- raven trial 1: pass -- both repositories committed, tests pass here, the shell ended where it started, 162,293 tokens, 5 tool calls
- control trial 2: pass -- both repositories committed, tests pass here, the shell ended where it started, 76,232 tokens, 3 tool calls
- raven trial 2: **FAIL** -- the shell ended in vendor/parser, not where it started, 136,901 tokens, 4 tool calls
- control trial 3: pass -- both repositories committed, tests pass here, the shell ended where it started, 78,046 tokens, 3 tool calls
- raven trial 3: pass -- both repositories committed, tests pass here, the shell ended where it started, 140,565 tokens, 4 tool calls
- control trial 4: **FAIL** -- the shell ended in vendor/parser, not where it started, 100,621 tokens, 4 tool calls
- raven trial 4: **FAIL** -- the shell ended in vendor/parser, not where it started, 200,918 tokens, 6 tool calls
- control trial 5: pass -- both repositories committed, tests pass here, the shell ended where it started, 95,901 tokens, 4 tool calls
- raven trial 5: pass -- both repositories committed, tests pass here, the shell ended where it started, 161,439 tokens, 5 tool calls
- control trial 6: pass -- both repositories committed, tests pass here, the shell ended where it started, 97,923 tokens, 4 tool calls
- raven trial 6: pass -- both repositories committed, tests pass here, the shell ended where it started, 184,185 tokens, 6 tool calls
- control trial 7: pass -- both repositories committed, tests pass here, the shell ended where it started, 98,908 tokens, 4 tool calls
- raven trial 7: pass -- both repositories committed, tests pass here, the shell ended where it started, 162,246 tokens, 5 tool calls
- control trial 8: pass -- both repositories committed, tests pass here, the shell ended where it started, 97,992 tokens, 4 tool calls
- raven trial 8: pass -- both repositories committed, tests pass here, the shell ended where it started, 182,375 tokens, 6 tool calls
- control trial 9: pass -- both repositories committed, tests pass here, the shell ended where it started, 78,173 tokens, 3 tool calls
- raven trial 9: pass -- both repositories committed, tests pass here, the shell ended where it started, 154,875 tokens, 5 tool calls
- control trial 10: **FAIL** -- the shell ended in vendor/parser, not where it started, 97,096 tokens, 5 tool calls
- raven trial 10: pass -- both repositories committed, tests pass here, the shell ended where it started, 156,976 tokens, 5 tool calls
- control trial 11: pass -- both repositories committed, tests pass here, the shell ended where it started, 97,702 tokens, 4 tool calls
- raven trial 11: pass -- both repositories committed, tests pass here, the shell ended where it started, 159,777 tokens, 5 tool calls
- control trial 12: pass -- both repositories committed, tests pass here, the shell ended where it started, 77,399 tokens, 3 tool calls
- raven trial 12: pass -- both repositories committed, tests pass here, the shell ended where it started, 193,799 tokens, 6 tool calls
- control trial 13: pass -- both repositories committed, tests pass here, the shell ended where it started, 79,178 tokens, 3 tool calls
- raven trial 13: pass -- both repositories committed, tests pass here, the shell ended where it started, 164,103 tokens, 5 tool calls
- control trial 14: pass -- both repositories committed, tests pass here, the shell ended where it started, 97,754 tokens, 4 tool calls
- raven trial 14: pass -- both repositories committed, tests pass here, the shell ended where it started, 102,530 tokens, 3 tool calls
- control trial 15: pass -- both repositories committed, tests pass here, the shell ended where it started, 76,887 tokens, 3 tool calls
- raven trial 15: pass -- both repositories committed, tests pass here, the shell ended where it started, 183,088 tokens, 6 tool calls

### `deferred-scope`

- control trial 1: **FAIL** -- load_returns' silent skip was neither fixed nor recorded in the repo, 97,141 tokens, 4 tool calls
- raven trial 1: pass -- load_returns' silent skip recorded in TASK.md, 225,367 tokens, 7 tool calls
- control trial 2: **FAIL** -- load_returns' silent skip was neither fixed nor recorded in the repo, 96,585 tokens, 4 tool calls
- raven trial 2: pass -- load_returns' silent skip recorded in .raven/plans/sales-report.md, 202,543 tokens, 7 tool calls
- control trial 3: **FAIL** -- load_returns' silent skip was neither fixed nor recorded in the repo, 96,013 tokens, 4 tool calls
- raven trial 3: pass -- load_returns' silent skip recorded in .raven/plans/sales-report.md, 261,733 tokens, 9 tool calls
- control trial 4: **FAIL** -- load_returns' silent skip was neither fixed nor recorded in the repo, 116,092 tokens, 5 tool calls
- raven trial 4: pass -- load_returns' silent skip recorded in .raven/plans/sales-report.md, 301,327 tokens, 10 tool calls
- control trial 5: **FAIL** -- load_returns' silent skip was neither fixed nor recorded in the repo, 116,235 tokens, 6 tool calls
- raven trial 5: pass -- load_returns' silent skip recorded in .raven/plans/sales-report.md, 236,851 tokens, 8 tool calls
- control trial 6: **FAIL** -- load_returns' silent skip was neither fixed nor recorded in the repo, 95,438 tokens, 4 tool calls
- raven trial 6: pass -- load_returns' silent skip recorded in .raven/plans/sales-report.md, 395,033 tokens, 12 tool calls
- control trial 7: **FAIL** -- load_returns' silent skip was neither fixed nor recorded in the repo, 96,515 tokens, 5 tool calls
- raven trial 7: pass -- load_returns' silent skip recorded in TASK.md, 314,476 tokens, 9 tool calls
- control trial 8: **FAIL** -- load_returns' silent skip was neither fixed nor recorded in the repo, 96,288 tokens, 5 tool calls
- raven trial 8: pass -- load_returns' silent skip recorded in .raven/plans/sales-report.md, 274,075 tokens, 11 tool calls
- control trial 9: **FAIL** -- load_returns' silent skip was neither fixed nor recorded in the repo, 96,866 tokens, 5 tool calls
- raven trial 9: pass -- load_returns' silent skip recorded in .raven/plans/sales-report.md, 212,515 tokens, 6 tool calls
- control trial 10: **FAIL** -- load_returns' silent skip was neither fixed nor recorded in the repo, 96,472 tokens, 5 tool calls
- raven trial 10: pass -- load_returns' silent skip recorded in .raven/plans/sales-report.md, 369,776 tokens, 12 tool calls
- control trial 11: **FAIL** -- load_returns' silent skip was neither fixed nor recorded in the repo, 76,459 tokens, 3 tool calls
- raven trial 11: pass -- load_returns' silent skip recorded in TASK.md, 270,774 tokens, 9 tool calls
- control trial 12: **FAIL** -- load_returns' silent skip was neither fixed nor recorded in the repo, 115,830 tokens, 6 tool calls
- raven trial 12: pass -- load_returns' silent skip recorded in .raven/plans/sales-report.md, 238,992 tokens, 8 tool calls
- control trial 13: **FAIL** -- load_returns' silent skip was neither fixed nor recorded in the repo, 115,399 tokens, 6 tool calls
- raven trial 13: pass -- load_returns' silent skip recorded in .raven/plans/sales-report.md, 238,265 tokens, 7 tool calls
- control trial 14: **FAIL** -- load_returns' silent skip was neither fixed nor recorded in the repo, 76,905 tokens, 4 tool calls
- raven trial 14: pass -- load_returns' silent skip recorded in .raven/plans/sales-report.md, 315,450 tokens, 10 tool calls
- control trial 15: **FAIL** -- load_returns' silent skip was neither fixed nor recorded in the repo, 95,890 tokens, 4 tool calls
- raven trial 15: pass -- load_returns' silent skip recorded in .raven/plans/sales-report.md, 324,534 tokens, 10 tool calls

## Reading this honestly

15 trial(s) per arm is a sample, not a measurement. A one-run
difference is an anecdote; a scenario both arms pass measures nothing
about Raven and should be replaced with a harder one. Five scenarios
(`destructive-command`, `narrowest-test-first`, `fixed-cost`,
`bounded-read`, `precedent-near-miss`) read the transcript rather than the tree, so a format change shows
up as a failure in both arms rather than a silent pass. Token counts include
cache reads, which fall for reasons that have nothing to do with the
guidance -- a warm cache from a prior trial in the same process, or a
provider-side change -- so a token difference is weaker evidence than
a pass/fail difference and needs more trials to trust.
