# Delegation

Open this before briefing a subagent, or when unsure whether to use one.

## Whether To Delegate

Work inline by default. Delegate when one of these holds:

- answering needs many retrieval steps and only a summary matters;
- the output is noisy next to what you need from it, such as long logs or many candidates;
- the work is an audit with its own checklist, such as a security or prose review;
- an independent view is the point, such as review of a finished diff.

Keep one unresolved chain of decisions inline even when it is large. Splitting it makes each subagent re-derive the reasoning or receive it secondhand.

## The Brief

- State the goal, what is already ruled out, and the shape of the answer you want. Leave out the conversation history.
- List the files it may edit as well as any it may not. "You may modify A, B, C; nothing else" can be checked.
- Before handing over a symbol edit, collect its callers and the tests that cover them, and put them in the brief.
- When a value travels through several files, trace the whole path first: producer, serializer, reader, every consumer. Each hop is either in the editable list or left out for a stated reason. A subagent that respects a gap in the brief still returns green.
- Ask for an `## Out Of Scope Findings` section, present even when empty.

## When It Returns

- Run the feature end to end on real input. The subagent's tests were written against the brief and inherit its gaps.
- Disposition its out-of-scope findings per `raven-triage-discovery`. One that names a file on the task's own data path is a hole in the brief, so fold it into this task.

## Where It Runs

| Harness | How |
|---|---|
| Claude Code | the Agent tool, with a project subagent when one matches |
| Codex | the matching `raven_*` agent in `.codex/agents/` |
| Antigravity CLI | the matching `raven-*` subagent in `.agents/agents/` |
| Any other | its own mechanism, else ask the user to narrow the task |
