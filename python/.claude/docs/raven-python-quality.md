# Python Quality Reference

Use this reference for Python implementation work when the task touches public APIs, architecture, error design, async behavior, testing strategy, security, dependencies, or performance.

For language-neutral guidance such as clarity over cleverness, dependency restraint, comments, and maintainability, use `.claude/docs/raven-coding-principles.md`.

For changes that touch security-sensitive boundaries, run the `raven-security-review` skill before shipping.

## Public Contracts

- Treat public functions, classes, and module interfaces as compatibility surfaces.
- Before changing a public API, identify callers, tests, docs, and downstream packages.
- Prefer additive changes when compatibility matters. Use deprecation warnings before removal.
- Update docstrings and examples when public behavior changes.
- Use `__all__` to declare the intended public surface of a module.

## Types And Invariants

- Use type hints on all new functions and classes in typed codebases.
- Do not weaken `mypy` or `pyright` configuration to satisfy a type error. Fix the code instead. `raven assess` reports a `typecheck` gate configured below the template's floor, so a lowered `typeCheckingMode` shows up in the report rather than only in review.
- Avoid `Any`; use `object` or a narrower type. Parse into the narrower type at the boundary, before the value is used.
- Use `TypedDict`, `dataclass`, or a validation library (e.g., Pydantic, attrs) for structured data. Avoid raw `dict[str, Any]` as a domain object.
- Use `NewType` or single-field dataclasses for important domain identifiers where mixing raw primitives would create bugs.
- Use discriminated unions or tagged data structures for multi-state values rather than optional fields and booleans.
- Use `assert` to document internal invariants. Do not use it for input validation at public boundaries.

## Error Design

- Define a custom exception hierarchy for library and service boundaries so callers can handle specific failure modes without catching `Exception`.
- Catch specific exception types. Avoid bare `except:` or `except Exception` at application level unless the intent is explicit (e.g., a global handler that logs and re-raises).
- Do not silently swallow exceptions. Log or re-raise.
- Preserve exception context: `raise AppError("...") from original`.
- For domain and application code that crosses service or thread boundaries, consider returning typed result values (`Result`, `tuple`, named alternatives) when explicit error handling by the caller is more important than raising.

## Architecture

### Functional Core, Imperative Shell

Keep business logic pure and testable. Separate:

- **Domain / core layer**: pure functions, domain types, business rules, state transitions — no I/O.
- **Application / service layer**: use-cases that orchestrate domain logic with persistence, messaging, and external calls.
- **Infrastructure / adapter layer**: database, network, email, external APIs, time, randomness, filesystem.
- **Entry layer**: CLI entrypoints, HTTP routes, WSGI/ASGI adapters, argument parsing.

Domain code must not import infrastructure modules. Violations make the domain untestable without real infrastructure.

Idioms that keep the split cheap:

- A parser is a function or classmethod such as `Order.parse(raw: Mapping[str, object]) -> Order` that raises a domain error or returns the frozen object. `__post_init__` holds the invariants every construction path has to meet.
- Core functions read no module-level state. `def is_due(invoice: Invoice, today: date) -> bool` is tested with two literals; the same function calling `date.today()` needs a patch.
- Comprehensions, generators, and a local list built and returned are fine in the core. Use `sorted(xs)` over `xs.sort()` when `xs` came from the caller.

### Dependency Injection

- Pass collaborators (repositories, clients, config) into functions and classes rather than importing singletons directly.
- This makes components testable without patching module globals.
- Framework-level injection (e.g., FastAPI `Depends`, Django settings) is acceptable at the entry layer.

### Module Boundaries

- Parse untrusted input at the boundary — HTTP requests, CLI arguments, env config, file contents, external API responses — into domain types. Pass only those types internally.
- Do not create circular imports. Reorganize modules or introduce an interface layer rather than working around the cycle.

## Async And Concurrency

- Move blocking work off the event loop with `asyncio.to_thread` or a thread-pool executor.
- Keep shared mutable state narrow. Prefer `asyncio.Queue` or structured concurrency patterns over shared variables protected by locks when practical.
- Do not share mutable state between `asyncio` tasks and threads; hand values across with `asyncio.to_thread` or `loop.call_soon_threadsafe`, and prefer one concurrency model per boundary.

## Testing Strategy

### Test Pyramid

The tooling column assumes `pytest`; a project on another runner keeps it.

| Layer | Focus | Tooling |
|---|---|---|
| Unit | Pure functions, domain logic | pytest |
| Service | Use-cases, repositories, routes | pytest + fakes |
| Integration | Real DB, real external services | pytest |
| E2E | CLI or HTTP flows end-to-end | pytest / subprocess |

### Unit And Service Tests

- Test observable behavior. Do not assert on implementation details or over-mock internals.
- Share setup through the runner's own mechanism, such as `pytest` fixtures and `parametrize`, rather than duplicating it across tests.
- Domain code should have high branch coverage; it is pure and fast to test.
- For service tests, use fakes or in-memory implementations over heavy mocks of infrastructure.

### Integration Tests

- Use real database instances where feasible (e.g., Docker-based Postgres in CI).
- Isolate test data with transactions, unique prefixes, or dedicated test schemas.

### Regression Tests

- Add a regression test for every bug fix when the failure can be reproduced deterministically.
- Do not delete or weaken existing tests to make a change pass. A diff that removes more test functions than it adds, or that adds an unconditional skip, is the observable form of both.

## Dependency And License Hygiene

- Prefer the standard library and existing dependencies.
- Before adding a package, check: maintenance status, license compatibility, security posture, and whether the project already has an approved alternative.
- Do not copy or translate code from sources with incompatible licenses.
- Run the project's advisory check (`just audit` where the recipe exists) and classify findings per the Advisory Triage section of `raven-dependency-update`.
- In CI, use `--frozen` (or equivalent) for reproducible installs.

## Security

- Parse all input into a checked type before it reaches the filesystem, shell, network, parser, or persistence layer.
- Use parameterized queries for database access; never interpolate user values into SQL strings.
- Do not use `subprocess` with `shell=True` and untrusted input. Use argument lists.
- Do not deserialize untrusted data with formats that allow arbitrary code execution; prefer JSON or other safe formats for external data exchange.
- Secrets must not be hardcoded or logged. Use environment variables or a secrets manager.
- Use file permissions and safe temp-file APIs (`tempfile` module) for sensitive file operations.

## Performance And Benchmarks

- Prefer simple code until measurement shows a problem.
- Avoid loading large datasets into memory when iteration or streaming is feasible.
- Use generators and lazy evaluation for large sequences.
- Profile before broad optimization; do not make performance claims from a single local run.
- On the default (GIL) build, CPU-bound threads do not run in parallel; use `multiprocessing`, a C extension, or a free-threaded build.
- For I/O-bound work, prefer async or thread pools over busy-waiting.
