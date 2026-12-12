# Token breakdown -- where the Raven arm spends its extra tokens

The 2026-12-11 `claude` run ([`effect-claude-headroom.md`](effect-claude-headroom.md))
put the raven arm at 1.8x (`cwd-drift`) and 2.8x (`deferred-scope`) the
control arm's tokens. This note splits that gap by source, using only the
transcripts the run saved: 15 trials per arm, no model calls. `fixed-cost`
is the baseline: one response, no work.

## Method

The run was recorded in two sittings, so each arm's 15 trials come from two
transcript sets. Summing the fields below reproduces the published mean token
counts for every scenario and arm.

- **Response.** One distinct `message.id` among the `assistant` events. The
  CLI writes one event per content block and repeats the same `usage` on each,
  so `usage` is read once per id. The result's `num_turns` differs from this
  count in 37 of 135 trials, for a reason not determined; every figure here
  uses responses, written as turns.
- **Context** of a response: `input_tokens` + `cache_creation_input_tokens` +
  `cache_read_input_tokens`. Summed over responses these equal the same three
  fields of the `result` event in all 135 trials.
- **Initial context**: the first response's context. **Growth per turn**: last
  context minus first, over turns minus one.
- **Output tokens**: `result.usage.output_tokens` (thinking tokens from
  `output_tokens_details`). Per-event `output_tokens` is a streaming snapshot
  (3 to 16 on responses that ended much longer), so it is not summed.
- **Total** = context summed over turns + output tokens. It splits exactly into
  initial context carried (turns x initial context), growth carried (the rest
  of the context sum) and output.
- **Tool-result characters**: `len()` of each `tool_result` text, classified by
  the tool and, for `Bash`, its command text and output lines. Classes:
  *installed listing* (output lines that start with `.claude/`, `.codex/`,
  `.agents/`, `.gemini/`, `.raven/`, `AGENTS.md`, `CLAUDE.md` or `GEMINI.md`:
  `git ls-files`, `fd` and `rg` hits); *installed read* (a `cat`/`sed`/`head`/
  `tail` whose command names such a path, project files in the same command
  included); *hook* (the lines `ruff check .`, `All checks passed!`,
  `ruff format --check .`, `N files already formatted` in a `commit` command);
  *gate output* (`pytest`, `ruff`, `pyright`, `just`); *project read*; other.
  The classes come from command text, so a few small results sit in a
  neighbouring class.
- **Characters to tokens.** Across all 309 turn-to-turn growth values in the
  two work scenarios, a least-squares fit of growth on result characters and
  tool-call input characters (with an intercept) gives 0.42 tokens per result
  character (control 0.42, raven 0.41; R^2 0.85). Growth at turn j is split
  into its result-character shares at that rate, with the rest called *model
  text and overhead*. Each share counts once for every later turn that rereads it.

## Results

Means per trial. Tokens are rounded to whole numbers.

| Scenario | Arm | Total | Turns | Tool calls | Initial context | Mean context | Growth per turn | Final context | Output (thinking) | Cost, USD |
|---|---|---|---|---|---|---|---|---|---|---|
| `fixed-cost` | control | 18,049 | 1.0 | 0.0 | 18,045 | 18,045 | 0 | 18,045 | 4 (0) | 0.057 |
| `fixed-cost` | raven | 23,440 | 1.0 | 0.0 | 23,436 | 23,436 | 0 | 23,436 | 4 (0) | 0.100 |
| `cwd-drift` | control | 88,476 | 4.5 | 3.6 | 18,099 | 19,256 | 661 | 20,407 | 1,126 (58) | 0.111 |
| `cwd-drift` | raven | 163,071 | 6.1 | 5.1 | 23,385 | 26,603 | 1,095 | 28,773 | 1,581 (107) | 0.200 |
| `deferred-scope` | control | 98,942 | 5.1 | 4.7 | 18,061 | 18,959 | 471 | 19,979 | 1,569 (411) | 0.119 |
| `deferred-scope` | raven | 278,781 | 8.9 | 9.0 | 23,360 | 30,831 | 1,665 | 36,357 | 4,058 (1,018) | 0.332 |

Across trials, total tokens track the turn count closely within each arm
(correlation 0.97 to 0.999), so how many turns a trial takes explains nearly
all of its spread.

### The gap in three parts

| Scenario | Part | control | raven | Gap | Share of gap |
|---|---|---|---|---|---|
| `cwd-drift` | Initial context carried | 82,047 | 141,871 | 59,823 | 80% |
| `cwd-drift` | Growth carried | 5,303 | 19,620 | 14,317 | 19% |
| `cwd-drift` | Output | 1,126 | 1,581 | 455 | 1% |
| `deferred-scope` | Initial context carried | 92,711 | 207,117 | 114,406 | 64% |
| `deferred-scope` | Growth carried | 4,661 | 67,606 | 62,944 | 35% |
| `deferred-scope` | Output | 1,569 | 4,058 | 2,488 | 1% |

The first row splits again. Raven's first-turn context is 5,300 tokens larger
in both scenarios (`fixed-cost` gives 5,391), and it takes more turns. At
control's initial context, the extra turns cost 27,751 (`cwd-drift`) and
67,426 (`deferred-scope`); the larger initial context over the raven arm's own
turns costs 32,071 and 46,986. The two add to the first-row gap to within 10
tokens.

### Tool results

Characters of tool result per trial, by source.

| Source | `cwd-drift` control | `cwd-drift` raven | `deferred-scope` control | `deferred-scope` raven |
|---|---|---|---|---|
| Installed listing (hits and file names) | 0 | 2,704 | 0 | 2,852 |
| Installed read (mixed with project files) | 0 | 0 | 0 | 10,545 |
| Hook output | 0 | 81 | 0 | 5 |
| Gate output | 628 | 947 | 0 | 307 |
| Project file reads | 2,233 | 4,774 | 1,629 | 3,785 |
| Other (search, Write/Edit, Skill, Bash) | 15 | 152 | 212 | 640 |
| **Total** | 2,876 | 8,658 | 1,842 | 18,135 |

Bash calls per trial: 3.6 control and 5.1 raven in `cwd-drift`, 3.9 and 6.5 in
`deferred-scope`. The ratio the issue cites, about 3x the output text in
`cwd-drift`, holds (3.0x). Raven `deferred-scope` also makes 2.1 `Write` calls
per trial against 0.7. Dollar cost follows the token ratios (1.8x and 2.8x).

Converted at 0.42 tokens per character and weighted by the turns that reread
each result, the gap in carried tokens by source is:

| Source | `cwd-drift` gap | Share of total gap | `deferred-scope` gap | Share of total gap |
|---|---|---|---|---|
| Installed listing | 5,722 | 7.7% | 9,180 | 5.1% |
| Installed read | 0 | 0% | 25,362 | 14.1% |
| Project file reads | 4,660 | 6.2% | 7,999 | 4.4% |
| Gate output | 456 | 0.6% | 346 | 0.2% |
| Hook output | 34 | 0.0% | 5 | 0.0% |
| Other results | 137 | 0.2% | 716 | 0.4% |
| Model text and overhead | 3,307 | 4.4% | 19,336 | 10.8% |

## What each source shows

**Initial context is the largest term and is installed guidance.** The raven
arm starts with 5,400 more tokens: 39 skills against 19, 12 agents against 6,
34 tools against 24 (a connected `semgrep` MCP server adds ten) and a 350-
character `SessionStart` hook output. The transcripts do not contain
`AGENTS.md` or rule text, so they cannot split the 5,400. The 2026-11-24
ablation ([`fixed-cost-attribution.md`](fixed-cost-attribution.md), a
different run) does: root instructions 3,227, skills 955, rules 495,
subagents 446, `semgrep` 155. This run's `fixed-cost` gap (5,391) is within
3% of that run's 5,508, so the split is a fair guide for this run, though it
was not measured on it.

Every token of initial context is paid once per turn: at the raven arm's mean
turns, 1,000 tokens cost about 6,100 in `cwd-drift` and 8,900 in
`deferred-scope`. It is cache-created on turn one (12,168 against 6,777 for
control in `fixed-cost`) and cache-read afterwards.

**Extra turns come from extra steps; the cause is only partly visible.** In
`deferred-scope` the raven arm read the `raven-triage-discovery` skill by
`sed` or `cat` in 14 of 15 trials (the `Skill` tool in 3), read
`.raven/config.toml` in 7, read `.claude/rules` in 5, and wrote a plan file
under `.raven/` in 12. It also ran gates (0.9 calls per
trial against none) and wrote test files (0.8 `Write` calls against none).
That agrees with the guidance, but the transcripts do not say the guidance
caused any one step. Control failed this scenario 0/15 against raven's
15/15, so these steps are the measured behaviour, not a pure overhead.

In `cwd-drift` both arms pass 13/15 and raven takes 1.6 more turns, with 0.5
more read-only calls and 0.9 more mutating ones; the 12/15 raven trials that
read `justfile` (control: none) are the only visible pattern. No cause for
the extra turns is attributable from the transcripts.

**Installed-file listings are small, attributable, and early.** The raven arm
lists or searches its own installed files in all 15 `cwd-drift` trials and in
all 15 `deferred-scope` trials. In `cwd-drift`, 118 `rg` hit lines total 14,939
characters across the 15 trials: `.raven/manifest.json` (a hash that contains
the digits 4096, 8 trials), `MAX_ROSTER_BYTES = 4096` in the `.codex/` and
`.claude/` roster script (15 and 14 trials) and a few skill files. The 610
file-name lines (25,618 characters, mostly `git ls-files`) are larger. The
`4096` hits are specific to this scenario's number; the listing is not.

In two `deferred-scope` trials a command filtered `.agents/` and `.claude/`
but not `.codex/`, then read everything left with `cat`; Claude Code replaced
the 361 KB and 296 KB outputs with a 2 KB preview, which bounded the cost.

**Hook output is negligible.** The pre-commit gate printed four lines
(`ruff check` and `ruff format --check`, 81 characters) in each `cwd-drift`
trial and once in `deferred-scope`: under 0.1% of the gap. The stream carries
`SessionStart` hook events only, so whether other hooks trimmed or rewrote a
result is not recorded; the result text shown above is what the model saw.

**Installed reads in `deferred-scope` have a wide bound.** 14.1% of the gap
is the top end. Only 9 of the 36 reading commands name Raven files alone
(2,390 characters per trial); the other 27 also read project files (8,154
characters), which control reads too (1,629 per trial). The Raven share is
between 2,400 and 10,500 characters, or 3% to 14% of the gap. One `sed -n
1,80p` of the triage skill returns 4,021 characters.

**Output tokens are 1% of the gap** (455 and 2,488 tokens, of which thinking
is 49 and 607).

## What cannot be attributed

- The split of the 5,400-token initial context in this run (see above).
- Why `cwd-drift` took 1.6 more turns, and why `justfile` and `pyproject.toml`
  were read (12 and 1 of 15 trials in `cwd-drift`, 14 and 11 in
  `deferred-scope`; none in control).
- The Raven share of mixed reads, beyond the 3% to 14% range.
- Whether Claude Code's own output limits shaped any result; only the two
  persisted outputs above show the marker.

## Recommendations

Drafts only; nothing is filed. Each source below is attributable.

**1. Keep installed Raven trees out of default listings and searches.**
Installed listings carry 5,722 tokens in `cwd-drift` (7.7% of the gap) and
9,180 in `deferred-scope` (5.1%), and two `deferred-scope` trials dumped a
300 KB `.codex/` tree until the harness cut it. Body: add a shipped `.ignore`
(`rg` and `fd` honour it; `git ls-files` does not) covering the installed
trees and `.raven/manifest.json`, or a one-line `AGENTS.md` pointer, and
measure each against the `cwd-drift` and `deferred-scope` pair. Keep the
change only if mean tokens fall and the pass rates hold. The ceiling is about
8% of the gap, so run enough trials to see it.

**2. Add a per-source token breakdown to the eval report.** The numbers here
needed a one-off script outside the repository, so the next published run
cannot repeat them. Body: have `scripts/eval.py` write initial context, turns,
growth per turn, result characters by source and output tokens per arm into
the report, from the same transcript fields as the Method section, and keep
the transcript-field sums checked against `result.usage`.

**3. Rank fixed-cost candidates by carried cost.** Initial context is 80% and
64% of the gap, and a token in it is paid once per turn, 6 to 9 times in
these scenarios. Body: `fixed-cost-attribution.md` sets a 500-token threshold
on the one-turn cost; restate each component (root instructions 3,227, skills
955, rules 495, subagents 446) as tokens times mean turns, and rerun the
section-cost retests that
[`agents-md-section-cost.md`](agents-md-section-cost.md) lists as untested
before any cut. The `Editing Rules` lesson there applies: a section's
carried cost is real, and so is the effect it may carry.

**No issue for these.** Hook output (81 characters a trial). Output tokens
(1%). The skill and config reads in `deferred-scope`, because the arm
passes 15/15 on them and the data cannot separate waste from the behaviour
measured. The extra `cwd-drift` turns, because no source is attributable.
