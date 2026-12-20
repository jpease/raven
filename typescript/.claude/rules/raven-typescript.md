---
paths:
  - "**/*.{ts,tsx,mts,cts}"
  - "**/*.{js,jsx,mjs,cjs}"
  - "**/package.json"
  - "**/tsconfig*.json"
  - "**/eslint.config.*"
  - "**/prettier.config.*"
---
# TypeScript Rules

## Applicability

Use these rules for TypeScript projects, monorepos, Node.js services, React applications, CLI tools, and libraries.

Project-specific `AGENTS.md`, nested `AGENTS.md`, local docs, and existing task-runner commands override this file when they are more specific.

Use `.claude/docs/raven-typescript-quality.md` for detailed TypeScript quality guidance when the task touches type system design, error handling patterns, React architecture, module structure, async and concurrency, testing strategy, dependency policy, or performance.

## Setup And Commands

- Prefer the repository's task runner such as `turbo`, `just`, `make`, or `nx` before inventing raw `tsc` or package-manager command sequences.
- Do not assume every project uses the same toolchain; the session roster and the task runner say what this one uses.
- In monorepos and project-reference layouts, editor-injected `cannot find module` diagnostics are often false positives (one root `tsserver` over a solution-style `tsconfig`); the build/typecheck gate wins on disagreement.

## Additional Pause And Ask Triggers

In addition to the guardrails in AGENTS.md, ask before changing:

- Serialization formats, persisted data, or API contracts.

## TypeScript Safety

- Maintain `strict: true` and do not weaken TypeScript configuration.
- `any` is forbidden in application and domain code. Use `unknown` and parse it into a typed value.
- Avoid `as SomeType` casts outside the one function that parses or brands a value. Prefer `satisfies` for configuration objects.
- Do not use `// @ts-ignore`. Use `// @ts-expect-error` only with a reason comment.
- Prefer `import type { ... }` for type-only imports.
- Use discriminated unions over boolean flags for multi-state values.
- Use branded types for domain identifiers where mixing raw primitives would create bugs.
- Parse untrusted input once, with the project's schema library or a function returning the typed value or an error. Downstream signatures take the inferred or branded type. The compiler does not check a type predicate (`x is User`) against its body, so treat one as a cast and test it.

## Error Handling

- Prefer typed errors or `Result`-like patterns in domain and application code.
- Preserve error context when wrapping; do not replace useful errors with generic strings.

## Architecture

- Preserve existing module and package boundaries unless the task is explicitly architectural.
- Keep pure domain logic separate from I/O, network calls, time, and randomness.
- Domain functions take `now`, generated IDs, config, and fetched data as parameters and return new values. `Date.now()`, `Math.random()`, `process.env`, and `fetch` stay in the layer that calls them.
- Prefer `import type` boundaries between packages when only types cross the boundary.

## Async And Concurrency

- Always handle Promise rejections. Unhandled rejections are errors. Do not treat them as warnings.
- Do not spawn unbounded parallel async work in server contexts; batch or queue concurrent operations.

## Testing

- Inspect nearby tests and fixtures before adding new patterns.
- Unit-test pure functions and domain logic at high volume.
- Use integration tests for API routes, repositories, and service layers.
- Do not delete or weaken tests to make a change pass unless explicitly requested.
- Add regression tests for bug fixes when the failure can be reproduced deterministically.
- Avoid brittle sleeps, timing assumptions, and oversized snapshots unless the codebase already relies on them.

## Dependencies

- Resolve peer dependency warnings; track accepted exceptions explicitly.
- Use `--frozen-lockfile` (or equivalent) in CI to prevent drift.

## Performance And Benchmarks

- Profile before broad optimization; do not make performance claims from a single local run.

## Quality Gates

- The pre-commit and pre-push hooks Raven installs run the formatter, linter, type check, and test suite. Do not run them by hand before committing; run the narrowest test for the change and let the hooks own the rest.
- Fix a gate failure the hook reports in touched code rather than suppressing it.
- Do not add broad `eslint-disable` comments. Prefer fixing the code or using the narrowest scoped disable with a reason comment.
