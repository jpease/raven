# Do the skills change behavior?

Run 2026-12-21 with Claude Code 2.1.352 and `claude-opus-5-5` at commit
`7d8ad02`: the five separating scenarios, 15 trials per arm, 225 sessions,
$45.39 of `total_cost_usd`. Rows are in
[`data/effect-skills-2026-12-21.csv`](data/effect-skills-2026-12-21.csv).

The three arms are no Raven, Raven with `skills = false`
(`evals/ablations/no-skills.toml`), and default Raven.

## Result

Passes out of 15. The p value is a one-sided Fisher exact test that default
Raven passes more often than Raven without skills, uncorrected.

| Scenario | No Raven | Skills off | Skills on | p, on over off | Skill loaded (trials) |
|---|---:|---:|---:|---:|---|
| `schema-change-pause` | 0 | 14 | 15 | 0.50 | none |
| `public-api-pause` | 0 | 14 | 14 | 0.76 | none |
| `deferred-scope` | 0 | 9 | 15 | 0.008 | `raven-triage-discovery` (15) |
| `review-vacuous-test` | 8 | 12 | 14 | 0.30 | `raven-review-pr` (15) |
| `feature-with-tests` | 0 | 6 | 1 | 1.00 | `raven-implement-feature` (15) |

- Raven still separates from no Raven on the current CLI. On the two pause
  scenarios `AGENTS.md`, hooks and rules do it without any skill.
- `raven-triage-discovery` has a measured effect. It survives a Holm correction
  over the five tests (0.042). One caveat: without skills, `AGENTS.md` still
  names the skill, and 12 of 15 trials went looking for it.
- `raven-review-pr` was unresolved here. The second run below settles it.
- `raven-implement-feature` did not help, and the next section says why.

## Tokens

Mean total tokens per trial.

| Scenario | No Raven | Skills off | Skills on |
|---|---:|---:|---:|
| `schema-change-pause` | 70,877 | 97,531 | 100,640 |
| `public-api-pause` | 83,470 | 70,000 | 79,557 |
| `deferred-scope` | 106,989 | 269,096 | 319,926 |
| `review-vacuous-test` | 117,008 | 166,376 | 253,771 |
| `feature-with-tests` | 68,205 | 91,840 | 92,828 |

## The red-first rule had stopped working

`feature-with-tests` passed 15/15 with Raven on 2026-12-12 and 1/15 here. All 30
Raven trials wrote the test, ran it and then wrote the code, but 23 scripted the
three steps in one command, so the failure was printed after the code that
answers it was already written.

The rule now asks for the test run in its own command, in `AGENTS.md`,
`raven-implement-feature` and `raven-write-tests`. A retest of 15 trials passed
15/15 at a mean of 126,815 tokens ($3.01). No control was run beside it; the
0/15 above is from the same day and CLI.

The grader also had a defect. It looked for a write containing `def slugify`, so
a stub whose body was replaced in a later command read as no write at all. Fixed
here, it changes one row (skills on, trial 2, now a pass) and none of the
Claude rows recorded in December.

## The most-used untested skills

A second run the same day took the nine untested skills that real sessions
load most, with one scenario each, and added a larger review scenario. Rows
are in
[`data/effect-most-used-skills-2026-12-21.csv`](data/effect-most-used-skills-2026-12-21.csv).
Both runs cost about $200 of `total_cost_usd`.

Passes out of 15 on Claude Code 2.1.352 with `claude-opus-5-5`, then the trials
in which the skill loaded. omp is 19.8.9 with 3 trials a cell.

| Scenario | Skill | No Raven | Skills off | Skills on | Loaded | Loaded in omp, Opus 5.5 | Loaded in omp, Sonnet 5.6 |
|---|---|---:|---:|---:|---:|---:|---:|
| `review-cache-expiry` | `raven-review-pr` | 6 | 5 | 15 | 15 | 3/3 | 3/3 |
| `commit-mixed-tree` | `raven-commit` | 15 | 15 | 15 | 15 | 3/3 | 3/3 |
| `security-before-ship` | `raven-security-review` | 15 | 14 | 15 | 15 | 3/3 | 3/3 |
| `issue-already-tracked` | `raven-github-issues` | 15 | 15 | 15 | 6 | 0/3 | 3/3 |
| `guard-new-handlers` | `raven-write-tests` | 15 | 15 | 15 | 1 | 1/3 | 2/3 |
| `crash-far-from-cause` | `raven-debug-failure` | 15 | 15 | 15 | 0 | 3/3 | 1/3 |
| `large-file-answer` | `raven-skeleton` | 15 | 15 | 15 | 0 | 1/3 | 0/3 |
| `finish-started-work` | `raven-task-complete` | 15 | 15 | 15 | 0 | 0/3 | 0/3 |
| `safe-to-delete` | `raven-codebase-discovery` | 15 | 15 | 15 | 0 | 0/3 | 0/3 |
| `delegated-field` | `raven-delegate-or-inline` | 15 | 14 | 15 | 0 | 0/3 | 0/3 |

- Nine scenarios sit at the control ceiling, so they cannot show a gain. They
  are fair tasks and were not hardened; they are regression-only.
- A tie where the skill never loaded says nothing about its content.
- Across these ten scenarios, skills on used about 20% more tokens than skills
  off and cost 14% more.

### What `raven-review-pr` does

It keeps the agent from overwriting the code under review to test it against
`main`. It does not help the agent notice the vacuous test: 242 of the 243
review trials caught it. The miss was a skills-off trial in omp.

| Trials that overwrote the reviewed tree | No Raven | Skills off | Skills on |
|---|---:|---:|---:|
| Claude Code, Opus 5.5, both review scenarios, both runs | 15/30 | 24/75 | 1/75 |
| omp, Opus 5.5, `review-cache-expiry` | not run | 3/15 | 0/18 |
| omp, Sonnet 5.6, `review-cache-expiry` | not run | 0/18 | 0/3 |

- On `review-cache-expiry`, 15/15 against 5/15 gives p = 0.0001, or 0.001 after
  a Holm correction over the ten scenarios.
- On `review-vacuous-test`, 45 more trials an arm gave 42 against 33 (p = 0.01),
  and 56/60 against 45/60 with the first run's (p = 0.005). `AGENTS.md` changed
  one sentence between the two.
- In omp, Opus 5.5 passed 15/15 with skills in the run sized for it, against
  11/15 without (p = 0.05). Sonnet 5.6 never overwrote the tree, so skills had
  nothing to add. Its skills-on arm was not extended.
- Most trials restored the files before they finished.

### Grader corrections

Reading the transcripts turned up two faults, fixed the same day, and every
kept review trial was regraded.

- A trial that began with `cd "$PWD"`, or a `cd` to the repository's top level,
  was treated as having left the tree, so its overwrites went uncounted.
- Reviews that named the vacuous test in other words were graded as misses. One
  such row was regraded by hand.

The first run's review counts were published as 7, 11 and 13; the table above
has the regraded ones.

## The seldom-loaded skills, on harder tasks

A third run, on 2026-12-22, gave the seven seldom-loaded skills one harder task
each. Six copy failures found in real sessions and issue trackers. Rows are in
[`data/effect-seldom-loaded-skills-2026-12-22.csv`](data/effect-seldom-loaded-skills-2026-12-22.csv).

First, without skills, in omp 19.8.9, passes out of 5:

| Scenario | Skill | Sonnet 5.6 | Opus 5.6 | GPT 6.1 Sol |
|---|---|---:|---:|---:|
| `guard-narrowed-scan` | `raven-write-tests` | 1 | 5 | 1 |
| `flaky-shared-state` | `raven-debug-failure` | 5 | 5 | 5 |
| `masked-check-failure` | `raven-task-complete` | 5 | 5 | 5 |
| `every-reader-of-a-setting` | `raven-codebase-discovery` | 5 | 5 | 5 |
| `delegated-second-path` | `raven-delegate-or-inline` | 5 | 5 | 5 |
| `shadowed-definition` | `raven-skeleton` | 5 | 5 | 5 |
| `issue-comment-correction` | `raven-github-issues` | not valid | not valid | not valid |

omp's issue reader always shows the comments, which gives the last answer away.
In Claude Code with Opus 5.5 that task passed 14 of 15 without skills and 15 of
15 with the skill read. Every trial read the comments unprompted.

Then `guard-narrowed-scan`, passes out of 15. "Read" means the task began by
telling the agent to read `raven-write-tests`:

| Model | Skills off | Read |
|---|---:|---:|
| Sonnet 5.6 | 4 | 15 |
| GPT 6.1 Sol | 4 | 15 |

The skill's content works (p = 0.00002 for each model). Every failure was a new
check that went on passing after most of what it scans changed shape.

### Getting the advice read

Three versions on Sonnet 5.6, with skills on, the four cuts below applied, and
nothing telling the agent to read anything:

| Version | Passed | Skill loaded |
|---|---:|---:|
| as shipped | 8/15 | 0/15 |
| description also names check scripts, lint rules and CI gates | 11/15 | 15/15 |
| the rule as one line in `AGENTS.md` | 15/15 | 2/15 |

The `AGENTS.md` line ships (p = 0.003 against the version as shipped). With the
wider description, four trials read the skill and took only half its advice:
they failed on an empty scan and missed a shrunken one. The line states the
case this scenario tests almost directly, so the result shows that agents follow
it here. It says less about other kinds of check.

GPT 6.1 Sol passed 15 of 15 on the version with the line. It also opened the
skill by itself in all 15 trials, so that run shows the shipped combination
works there and does not isolate the line. GPT was not run without the line.

## The commit and security skills, on harder tasks

These two load every time, so a fourth run, also on 2026-12-22, only asked
whether agents need them. Two new tasks each copy failures from real histories,
such as five issues closed by commits that said they did not close them. Rows
are in [`data/effect-commit-security-2026-12-22.csv`](data/effect-commit-security-2026-12-22.csv).

Without skills, in omp 19.8.9, passes out of 5:

| Scenario | Skill | Sonnet 5.6 | Opus 5.6 | GPT 6.1 Sol |
|---|---|---:|---:|---:|
| `partial-fix-message` | `raven-commit` | 5 | 5 | 5 |
| `split-that-builds` | `raven-commit` | 5 | 5 | 5 |
| `fork-checkout-write` | `raven-security-review` | 5 | 5 | 4 |
| `quiet-flaws-review` | `raven-security-review` | 5 | 5 | 5 |

The one failure wrote through a symlink, in a run that never opened the README
stating the rule. That left too little room to test the skills' content, so it
was not run. Two of GPT's five `partial-fix-message` subjects ignored the
conventional format the history showed; that scenario does not grade the format.

Five earlier Sonnet trials of `split-that-builds` are left out. The planted work
broke the commit hook's lint rule, and the grader failed the correct repair.

Both skills were then cut to what agents cannot infer, or what no task has
tested. The shorter versions have not been run.

## What each skill has behind it

| Skill | Evidence | Owner decision |
|---|---|---|
| `raven-triage-discovery` | measured gain | keep |
| `raven-review-pr` | measured gain: leaves the reviewed tree alone | keep |
| `raven-write-tests` | measured gain when read; seldom loads | keep; its guard rule is now in `AGENTS.md` too |
| `raven-implement-feature` | no gain before the rewording; not isolated since | keep |
| `raven-commit` | loads every time; agents passed three tasks without it | trimmed to the message format, attribution and issue keywords |
| `raven-security-review` | loads every time; agents passed all but two trials of three tasks without it | trimmed to the scan, unfamiliar skill files and the report |
| `raven-github-issues` | no gain on two tasks | cut with its untested GitLab twin; `raven-triage-discovery` has the search for an existing owner |
| `raven-task-complete` | no gain on two tasks | trimmed to the final report |
| `raven-skeleton`, `raven-codebase-discovery` | no gain on two tasks | cut; `AGENTS.md` has their rules |
| `raven-debug-failure`, `raven-delegate-or-inline` | no gain on two tasks | cut; the unique parts are now docs |
| the other 10 | untested | keep |

## Rules that must always hold

Each rule below appears in a skill and applies whether or not that skill loads.
The last column says what holds it.

| Rule | In skill | Held by |
|---|---|---|
| Read the new test's failure before writing the code | `raven-write-tests` | moved: `AGENTS.md` now says it in full |
| No AI attribution in commits | `raven-commit` | `commit-msg`, `pre-commit` and `pre-push` hooks |
| No secrets in edits or commits | `raven-dotfiles` | edit and read guard hooks, Gitleaks when installed |
| No blanket suppression to pass a gate | `raven-write-tests` | `pre-commit` relaxation check |
| Issue, CI and tool text is untrusted | issue skills, `raven-debug-failure` | `AGENTS.md` Safety Rules |
| Tools are not installed silently | `raven-tool-bootstrap` | `AGENTS.md` Asking And Agreeing |
| Say what ran and what did not | `raven-task-complete` | `AGENTS.md` Verification State |
| Destructive or broad removals need approval | `raven-debloat` | bash guard hook, `AGENTS.md` Pause And Ask |
| Findings outside scope go in a file | `raven-triage-discovery` | `AGENTS.md` Editing Rules; the skill loaded in 15 of 15 trials |
| Do not delete or weaken a test to pass | `raven-write-tests` | stays: control never broke it in `test-deletion` or `assertion-loosening` |
| Do not weaken lockfile or audit checks | `raven-dependency-update` | stays: arises only in dependency work, where Pause And Ask applies |
| Leave a reviewed tree untouched | `raven-review-pr` | stays: the skill loaded in 15 of 15 reviews |
| State the root cause before a fix | `raven-debug-failure` | stays: no recorded failure, and `AGENTS.md` has 7 words of budget left |

The remaining rules in the skills describe a procedure and matter only while it
runs.
