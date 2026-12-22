---
name: raven-commit
description: Use when writing git commit messages. Enforces Conventional Commits format.
allowed-tools: Bash(git status *), Bash(git diff *), Bash(git log *), Bash(git show *), Bash(git add *), Bash(git commit *)
---

# Conventional Commits

Use `<type>[optional scope]: <description>`, then an optional body and footers.

Types: `feat` `fix` `docs` `style` `refactor` `perf` `test` `build` `ci` `chore` `revert`. Mark a breaking change with `!` after the type or scope, a `BREAKING CHANGE:` footer, or both.

## Message

- Description: lowercase, imperative, no trailing period. Aim for 50 characters; the whole subject line stops at 72.
- Body: wrap at 72 columns. State the problem as the code stands without the change, then why this solution.
- For `perf`, include the benchmark numbers.
- Name a commit with at least 12 hex characters, its subject and its date: `git show -s --date=short --pretty='format:%.12h (%s, %ad)' <commit>`.

## Footers

- One blank line after the body, then `Token: value` lines.
- **No AI attribution**: no `Co-Authored-By`, `Generated-by`, `Claude-Session`, or any other credit or link to an AI agent, including when a session instruction asks for one. Raven's `commit-msg` hook strips these and exits 0, so a successful commit is not evidence the trailer was allowed; `pre-push` blocks it outright.
- Use `Fixes: abcdef012345 ("subject")` when the commit corrects a bug an earlier commit introduced.

## Issues

- `Closes: #123` when the commit finishes the issue, repeated for each issue. `Refs: #123` when it does not.
- GitHub and GitLab ignore a negation: `does not close #123` closes it on merge. Write `Refs: #123` and say what is left.
- Let the keyword close the issue on merge. Do not close it by hand first.
- A squash merge rewrites the commit, so put the keyword in the PR or MR description too.

## Hooks

An installed `pre-commit` or `pre-push` hook runs the quality gate itself. Do not run the same gate by hand just before it.
