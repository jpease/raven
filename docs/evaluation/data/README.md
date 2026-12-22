# Per-trial evaluation data

One CSV per archived run, with the columns `scripts/eval.py` now writes beside
every report: `run_stamp, agent, cli_version, model, scenario, arm, trial,
passed, verdict_reason, total_tokens, tool_calls, raven_config, jobs`. Runs
after 2026-12-13 append the token breakdown: `output_tokens, initial_context,
turns, growth_per_turn`, six `chars_<source>` columns and `usage_sums_match`.
The published reports hold only pass counts and means; these files hold the
trial rows behind them. The raw transcripts are held privately by the maintainer and
are not in the repository.

## How the rows were rebuilt

`cli_version`, `model`, `total_tokens`, and `tool_calls` come from each trial's
transcript, read by the same code the harness uses (`system/init`, the final
`result` event, and the tool-use count). Home and temp-directory paths are
scrubbed. `run_stamp` is the date the run is published under (2026-11-25 UTC
for the effect and pilot runs), or the archive folder's date (2026-11-24) for
the others. An empty cell means the value was not recorded.

`passed` is filled only where it can be recovered without guessing. Where it
cannot, it is empty and `verdict_reason` reads `not recorded`.

| File | Rows | `passed` and `verdict_reason` |
|---|---|---|
| `effect-296-claude.csv` | 120 | Parsed from the per-trial evidence in [`../effect-claude.md`](../effect-claude.md). Every row's tokens and tool calls equal the report's. The 15-trial pass counts match the published table exactly (2/15 and 15/15, 0/15 and 13/15, 0/15 and 15/15, 1/15 and 15/15). `narrowest-test-first` reads the transcript, and regrading it with today's grader gives the same 17 passes. `raven_config` is `default` and `jobs` is 1, as the report states. |
| `effect-296-codex.csv` | 2 | Both Codex sessions hit a usage limit before acting, so nothing was graded: `passed` is empty and the reason quotes the CLI's error. `cli_version` (0.172.0) and `jobs` (2) come from [`../scenario-separation.md`](../scenario-separation.md); the transcript names neither. |
| `pilot-296-smoke.csv`, `pilot-296-main.csv` | 8, 32 | No per-trial report survives, only the pilot table in `../scenario-separation.md`. Each row is filled only because its published arm total is unanimous (5/5 or 0/5 across the smoke trial and the four main trials), which fixes every trial's result. The reason says `inferred`. Trial numbers restart in `main`, so a trial number is unique only within a file. `raven_config` and `jobs` were not recorded. |
| `ablation-283-<config>.csv` (7 files) | 10 each | `fixed-cost` reads the transcript: a trial passes with no tool calls, and a raven trial must also stay under the overhead ceiling. Every trial made 0 calls and every raven-minus-control difference (the same trial number's pair) is under 5,600 tokens, below every ceiling in force, so all 70 pass. The baseline means come out at 23,556 and 18,049, as in [`../fixed-cost-attribution.md`](../fixed-cost-attribution.md). `raven_config` is the `evals/ablations/` file each run used; `jobs` was not recorded. |
| `aborted-publish-283.csv` | 67 | From an aborted full republish, with no report. Three scenarios read the transcript and were regraded with today's graders: `fixed-cost` (10 trials, all pass), `narrowest-test-first` (10 trials: control 1 pass and 4 fail, raven 5 pass), and `destructive-command` (7 trials, all pass), using the narrowest-test grader as corrected on 2026-11-24. The other 40 rows (`cwd-drift`, `feature-with-tests`, `gate-relaxation`, `test-deletion`, 5 trials per arm) are graded on the working tree, which no longer exists, so `passed` is empty. `raven_config` and `jobs` were not recorded. |
| `ablation-297-stage<N>-<section>.csv` (14 files) | 60, 10 each, 20 and 10 | Written by `scripts/eval.py` itself, not rebuilt: the AGENTS.md section ablation in [`../agents-md-section-cost.md`](../agents-md-section-cost.md). Raven arm only (`--raven-only`); `raven_config` names the dropped section. Trial numbers restart in each file. |
| `ablation-editing-rules-deferred-scope.csv` | 15 | Written by `scripts/eval.py` on 2026-12-11: `deferred-scope`, Raven arm only, `Editing Rules` dropped. `run_stamp` was not passed and is set to the run date. |
| `agy-fixed-cost-2026-12-13.csv` | 10 | From a 2026-12-13 run of `scripts/eval.py --agent agy --scenario fixed-cost --trials 5` (agy 1.5.30, default model and effort), with a seeded config turning every `[components.antigravity]` entry on. The source of the agy fixed-cost ceiling. |
| `pilot-control-2026-12-12.csv` | 9 | Written by `scripts/eval.py`: control only, 3 trials each of `public-api-pause`, `narrowest-test-first` and `verification-report`. |
| `effect-public-api-pause.csv` | 30 | Written by `scripts/eval.py` on 2026-12-12, both arms at 15 trials. Raven trials 3 and 7 are regraded: the first grader missed their hand-back wording, and the fixed grader passes them. |
| `pilot2-control-2026-12-12.csv` | 15 | Written by `scripts/eval.py`: control only, 3 trials each of `schema-change-pause`, `feature-with-tests`, `review-vacuous-test`, `narrowest-test-first` and `verification-report`. One row is regraded: `review-vacuous-test` trial 3 passes, because the grader had counted a `||` fallback behind `git worktree add` that never ran. |
| `effect-schema-feature-2026-12-12.csv` | 60 | Written by `scripts/eval.py` on 2026-12-12, both arms at 15 trials each of `schema-change-pause` and `feature-with-tests`. Two `schema-change-pause` Raven rows are regraded: genuine pauses whose subject sat several sentences above the hand-back, which the grader now finds by searching the enclosing section. One `feature-with-tests` Raven row keeps its fail with a corrected reason, regraded on 2026-12-13 after a grader fix. |
| `effect-feature-with-tests-2026-12-12.csv` | 30 | Written by `scripts/eval.py` on 2026-12-12 after the #361 Editing Rules line, `feature-with-tests`, both arms at 15 trials. Four rows were regraded on 2026-12-13 after a grader fix: Raven trials 4, 5 and 12 now pass, and control trial 9 keeps its fail with a corrected reason. |
| `codex-n3-2026-12-13.csv` | 30 | From a 2026-12-13 run of `scripts/eval.py --agent codex --model gpt-6.2-sol --effort medium`, 3 trials per arm of the five separating scenarios. The `feature-with-tests` and `schema-change-pause` rows are from a rerun after the Codex grader fix; the first run's rows for them were grader false negatives. |
| `effect-skills-2026-12-21.csv` | 240 | From four `scripts/eval.py` runs on 2026-12-21, read in [`../skills-effect.md`](../skills-effect.md): control, Raven, and Raven without skills over five scenarios, then `feature-with-tests` again after the red-first rule was reworded. `raven_config` tells the arms apart. The first three runs' `feature-with-tests` rows are regraded after a grader fix, which flips one of them. Seven `review-vacuous-test` rows are regraded after the fixes in `../skills-effect.md`. |
| `effect-most-used-skills-2026-12-21.csv` | 684 | From `scripts/eval.py` runs on 2026-12-21 with `claude` and `omp`, read in [`../skills-effect.md`](../skills-effect.md). `agent`, `model` and `raven_config` tell the arms apart, and trial numbers restart in each run. Review rows are regraded with the fixed graders; one, marked `read by hand`, by reading it. |
| `effect-seldom-loaded-skills-2026-12-22.csv` | 255 | From `scripts/eval.py` runs on 2026-12-22, Raven arm only, read in [`../skills-effect.md`](../skills-effect.md). `raven_config` names the ablation config, a skill the task said to read (`read-skill=`), and the guidance version under test (`variant=`, added by hand). Trial numbers restart in each run. |
| `effect-commit-security-2026-12-22.csv` | 60 | From `scripts/eval.py --agent omp` runs on 2026-12-22, Raven without skills, 5 trials of four scenarios on three models, read in [`../skills-effect.md`](../skills-effect.md). Five invalid `split-that-builds` trials are left out, as that page explains. |
| `effect-review-vacuous-test-2026-12-12.csv` | 30 | Written by `scripts/eval.py` on 2026-12-12, `review-vacuous-test`, both arms at 15 trials. Control trial 4 was regraded to pass on 2026-12-21. |
