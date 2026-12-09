# Go Quality Reference

Use this reference for Go implementation work when the task touches public APIs, architecture, concurrency, unsafe/cgo code, security, dependencies, testing strategy, or performance claims.

For language-neutral guidance such as clarity over cleverness, dependency restraint, comments, and maintainability, use `.claude/docs/raven-coding-principles.md`.

For changes that touch security-sensitive boundaries, run the `raven-security-review` skill before shipping.

## Public Contracts

- Treat public APIs, build tags, module paths, serialized formats, config files, and CLI behavior as compatibility surfaces.
- Before changing a compatibility surface, identify callers, tests, docs, and migration needs.
- Prefer additive changes when compatibility matters.
- Update docs and examples when public behavior changes.

## Types And Invariants

- Use the type system to encode domain rules where it improves correctness.
- Prefer named types for identifiers, units, and validated values when plain primitives are ambiguous.
- Keep constructors and parsers responsible for validation so invalid states are hard to create.
- A named type over a primitive (`type Email string`) can be produced by conversion from any package. Where that matters, use a struct with an unexported field and export only the parsing constructor.
- The zero value is always obtainable (`var e Email`). Make it valid or detectably unset, and say which in the doc comment.
- Implement `encoding.TextUnmarshaler` or `json.Unmarshaler` on a parsed type so decoding runs the same constructor.
- Document invariants on public types and unsafe/cgo-adjacent abstractions.

## Error Design

- Libraries should expose errors callers can reason about.
- Binaries can add human-oriented context at the boundary where errors are reported.
- Preserve error chains with `%w` when wrapping errors.
- Avoid panics in reusable code unless violating the invariant means the caller already broke the API contract.

## Architecture

- Keep decisions in functions over plain values and structs. `main`, HTTP handlers, and adapter packages read files, the network, `time.Now()`, and the environment, then call them.
- Pass `time.Time` and config values in before reaching for an interface. A one-method `Clock` interface earns its place only when the core has to ask for the time repeatedly.
- A function that fills and returns its own slice or map is pure to its caller. Mutating a slice or map argument is an effect the caller can see, so return a new value or name the function for the mutation.
- Table-driven tests over the core need no fakes; a test double is for the adapter layer.

## Unsafe, Cgo, And FFI

- Prefer no unsafe or cgo code.
- If unsafe is already part of the project, keep unsafe blocks small and document the safety requirements at the block or abstraction boundary.
- Validate pointer, lifetime, aliasing, alignment, initialization, thread-safety, and ownership assumptions.
- Add tests around the safe wrapper, not only the unsafe implementation detail.
- For FFI, keep Go-side ownership and error translation explicit.

## Concurrency

- Use `context.Context` for cancellation and deadlines across I/O, process, network, and request boundaries.
- Use bounded channels, cancellation, and timeouts where unbounded work could accumulate.
- Keep shared state small and intentionally synchronized.
- Make task ownership and shutdown behavior explicit.
- Avoid goroutine leaks by defining who closes channels and how workers exit.
- Run `go test -race` for touched concurrency code when practical.

## Lint Policy

- Follow the repository's configured `golangci-lint`, `go vet`, and lint profile; do not replace it with a generic command when a project-specific command exists.
- Treat configured linters and CI lint settings as part of the quality gate when the repository enables them.
- Fix lint causes before adding suppressions.
- If a lint suppression is genuinely appropriate, use the narrowest scope and include a short reason.
- Do not add broad package-level suppressions, workspace-level suppressions, or global lint relaxations without explicit approval.
- Keep tests, examples, and benches lint-clean when they are included in the repository's configured lint targets.
- If a lint failure remains, do not call the work complete; report the exact lint, why it remains, and what decision is needed.

## Testing Strategy

- Start with nearby test patterns and fixtures.
- Test public behavior rather than private implementation details.
- Unit-test pure logic and use integration tests for package boundaries, CLI behavior, I/O, or service behavior.
- Use examples for public APIs when they add confidence and remain maintainable.
- For bug fixes, add a regression test that fails before the fix when feasible.
- For golden/reference outputs, review diffs and record why the output changed.

## Dependency And License Hygiene

- Prefer existing dependencies and the standard library.
- Before adding a module, check maintenance, license compatibility, security posture, transitive dependency impact, and whether the project already has an approved alternative.
- Do not copy or translate code from sources with incompatible licenses.
- For algorithm implementations, work from specifications, papers, or independently written explanations. Record sources for constants, formulas, and expected behavior when useful.

## Security

- Treat command execution, filesystem writes/deletes, path handling, deserialization, network calls, auth/authz, cryptography, and secret handling as high-risk areas.
- Parse untrusted input into a checked type before it reaches filesystem, shell, network, or persistence boundaries.
- Do not log secrets, tokens, private paths, or user-derived identifiers unless the project explicitly permits it.
- Use dependency audit tooling configured by the repository. Accepted findings should have documented rationale and a review date.

## Performance And Benchmarks

- Prefer simple code until measurement shows a problem.
- Benchmark with a quiet environment, stable inputs, and sequential before/after runs when practical.
- Record command, dataset, machine context, and relevant build tags for performance claims.
- Treat benchmark changes as evidence, not proof, unless the method is repeatable and representative.
- If performance budgets exist, do not relax them without explicit rationale.

## Workspace Hygiene

- Use workspace-level commands when the change crosses package or module boundaries.
- Keep `go.mod`, `go.sum`, workspace files, and build scripts aligned with the repository's dependency policy.
- Do not reformat unrelated files.
- Do not introduce generated files unless the repository expects them to be committed.
- Keep docs and examples synchronized with behavior that agents are expected to treat as canonical.
