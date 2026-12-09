# Coding Principles

These language-neutral principles apply across templates. Language-specific rules may add stronger constraints.

## Clarity Over Cleverness

- Favor clear naming and explicit logic over clever shortcuts.
- Prefer readable control flow, early exits, and small helpers over deeply nested conditionals.
- Do not add abstraction unless it removes real complexity, matches local patterns, or creates a useful boundary for tests.
- Write code that can be understood locally without forcing readers to chase unnecessary indirection.

## Maintainability

- Keep functions, methods, and modules focused on one responsibility.
- Prefer composition and dependency injection over inheritance-heavy or globally coupled designs.
- Preserve existing architecture and local conventions unless the task explicitly calls for changing them.
- Use the type system to make invalid states harder to represent.
- Use comments for intent, constraints, tradeoffs, or surprising behavior. Avoid comments that restate the code.
- Use documentation comments for public APIs and reusable framework-like code.
- A procedure run by hand a second time becomes a script or task-runner recipe in the repository, where it can be reviewed and rerun.

## Parse, Don't Validate

- A validator checks a value and hands back the same loose type, so every later reader trusts that the check ran or repeats it. A parser returns a narrower type or an error, and holding the type is the proof.
- Parse untrusted input once, where it enters: request bodies, CLI arguments, environment and config files, file contents, database rows, and responses from other services.
- Give the parsed value a type only the parser can produce: a private constructor, a newtype, a branded or opaque type, a frozen record. Code past the boundary takes that type in its signature and never the raw string, map, or decoded JSON.
- A failed parse is a returned error or a typed exception the caller handles. A boolean `is_valid(raw)` leaves the caller holding the raw value and free to use it.
- A check repeated downstream of a parser means the type is too wide or the caller holds an unparsed value. Narrow the type or move the parse; do not add a third check.
- Finish parsing before the first side effect. Input found malformed halfway through a batch of writes leaves partial state behind.

## Functional Core, Imperative Shell

- Put decisions in pure functions: the same arguments give the same result, with no I/O and no hidden inputs such as the clock, environment variables, random numbers, or mutable globals.
- The shell around them stays thin: gather inputs (read, fetch, take the time), call the core, then act on what it returns (write, send, log).
- Pass the current time, random values, configuration, and fetched data in as arguments. Where the outcome is an effect, return a description of it (a new state, a list of commands, a diff) and let the shell carry it out.
- For a destructive or bulk operation, show that description to the user first (a dry run or plan), then execute the plan that was shown. Recomputing it at apply time can do something nobody reviewed.
- Pure means no effect the caller can observe. A local accumulator, an in-place sort of a list the function built, or a mutable binding that never escapes is still pure; write it the way the language reads best.
- The core's tests need no mock, fake clock, temp directory, or network stub. A decision that cannot be tested without one has an effect inside it.
- A conditional in the shell that a test would want to cover is a business rule; move it into the core.

## Where These Two Apply

- Both are the default for new code, and for a boundary or decision function the task already changes.
- Code the task does not touch keeps its shape. I/O mixed into logic there, or a raw value passed deep into a module, is an out-of-scope finding recorded per `raven-triage-discovery`.
- Where the repository already has its own shape for boundaries or layering, follow it and state where it departs from the above.

## Error Handling

- A fallible check has three outcomes: yes, no, and could not ask. `except: return False`, `.catch(() => false)`, and `if err != nil { return false }` collapse the third into the second.
- Model the unknown case and route it to the conservative path when the negative branch is destructive: a liveness probe that could not send must not authorize deleting the socket, a lock probe that could not stat must not report unlocked, a cache read error is not a miss to evict on. The two ways of being wrong rarely cost the same; weigh them before choosing which one the ambiguous case gets.

## Dependencies

- Prefer standard library and platform-native capabilities before adding dependencies.
- Add dependencies only when they remove meaningful complexity, are maintained, and fit the project’s risk profile.
- Ask before adding dependencies when repository instructions require approval.

## Security And Privacy

- Do not hardcode secrets.
- Treat user-derived, linkable, or sensitive values as private by default.
- Parse external input at the boundary where malformed values could cause crashes, invalid state, injection, or data corruption.
- Avoid logging sensitive values unless the repository explicitly allows it and the log level/privacy treatment is appropriate.

## Performance

- Keep hot paths simple and avoid unnecessary work.
- Defer expensive object creation when it is not needed on the common path.
- Use caching only when the invalidation and correctness story is clear.
- Prefer measuring or reproducing performance issues before broad optimization.

## User-Facing Quality

- Build accessible, localizable user-facing UI when the product supports it.
- Do not rely on color alone to communicate state.
- Use locale-aware formatting for dates, times, numbers, measurements, and lists.
- Avoid layout assumptions that break with longer localized strings or right-to-left languages.
- Interface text is about the user's task. Keep the tech stack, the architecture, the client's brief, and instructions given to you out of headings, labels, and messages. The same holds for CLI output, error messages, and READMEs.
- Name a control for what the person gets. A label lifted from a field name, or a status phrased from the server's side (`queued`), makes them translate.
- Each animation, gradient, border, badge, or decorative label has to convey state, hierarchy, or the next action. One added because the screen looked plain comes out.
- A status indicator marks an exception. A state that is normal and permanent gets none, and motion is for work in flight.
- Write interface copy literally: the thing or the action, in words the user would use. Cut promotional phrasing and any helper sentence that repeats its control.
- Take color, type, spacing, and icons from the project's design system. With none, state the palette, typeface, and icon set before building; a stock template look and its fashionable opposite are both defaults nobody chose.
- Keep emoji out of controls and headings unless the product already uses them. An icon comes from one set and stays only where it adds meaning.

## Interfaces People Use

For a command, flag, config file, or public function:

- Write the invocation a user types for the common task before the internals, and keep it stable while the implementation changes. One short command for the common case; options for the rest.
- It works with no configuration. Every setting has a default that suits most users, and a required setting needs a reason.
- Config and output read well for a person, with a machine form (`--json`, a documented schema) whose shape is stable. Scripts should never have to parse prose.
- The tool explains itself: help text comes from the same definitions that drive behavior, and an error says what was wrong, where, and what to do next.
