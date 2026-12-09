# Swift Quality Reference

Use this reference for Swift, SwiftUI, SwiftData, and Apple-platform implementation work when the task touches architecture, security, accessibility, localization, persistence, sync, or user-facing behavior.

For language-neutral guidance such as clarity over cleverness, dependency restraint, comments, and maintainability, use `.claude/docs/raven-coding-principles.md`.

For changes that touch security-sensitive boundaries, run the `raven-security-review` skill before shipping.

## Public Contracts

- Treat public functions, types, protocols, and module interfaces as compatibility surfaces.
- Before changing a public API, identify callers, tests, docs, and downstream dependencies.
- Prefer additive changes when compatibility matters. Mark deprecated APIs with `@available(*, deprecated, renamed:)` before removal.
- Update documentation comments and examples when public behavior changes.
- Use `public` and `internal` access modifiers deliberately; default to the narrowest access that satisfies the design.

## Architecture

- Keep business logic separate from UI rendering, persistence, network calls, and platform APIs.
- Prefer value types (`struct`, `enum`) for domain data and state transfer where mutation is not required.
- Use protocols and dependency injection to keep business logic testable without real infrastructure.
- Keep SwiftUI views focused on presentation. Move persistence, sync, and service logic into dedicated service or model layers.
- Parse input at the boundary — network responses, file contents, user input, CloudKit records — into domain types. Pass only those types internally.
- A synthesized `Decodable` conformance checks shape only. Where a type has invariants (a non-empty name, a range, two fields that have to agree), write `init(from:)` or decode a raw DTO and convert it with a throwing initializer.
- A `mutating func` on a value type changes only the caller's own copy, so it belongs in the core. Reference types (`class`, `actor`, `@Model`, `@Observable`) are shell: compute the next value in the core and assign it there.
- Pass `Date`, `Calendar`, `Locale`, and random values in. A domain function that reads `Date()` or `Calendar.current` makes its tests depend on the machine.
- Avoid global mutable state. Prefer passing dependencies explicitly or through the SwiftUI environment.

## Error Design

- Use typed errors (`Error`-conforming enums) for library and service boundaries so callers can handle specific failure modes.
- Do not use `try!` or `try?` in contexts where silent failure or a crash would be worse than explicit handling.
- Propagate errors with `throws` rather than returning sentinel values or optional results where the failure reason matters.
- For recoverable failures, consider `Result<Success, Failure>` when the caller needs to handle the error asynchronously or pass it across boundaries without rethrowing.
- Preserve error context. Do not replace specific errors with generic strings.

## Async And Concurrency

- Prefer structured concurrency (`async`/`await`, `async let`, `TaskGroup`) over callbacks and completion handlers.
- Keep UI-bound state and view-facing work on `@MainActor`. Annotate explicitly rather than relying on implicit dispatch.
- Do not pass `@Model` objects or `ModelContext` across actor boundaries in SwiftData. Use Sendable value types or DTOs for cross-actor communication.
- Treat Swift 6 strict concurrency warnings as correctness issues, not style warnings.
- Avoid `Task.detached` unless the work must outlive the current scope and you have accounted for cancellation and ownership.
- Prefer `async`/`await` over `DispatchQueue` for new code. Only reach for `DispatchQueue` when interoperating with Objective-C APIs or existing callback-based code.

## Testing Strategy

- Prefer Swift Testing (`@Suite`, `@Test`, `#expect`, `#require`) for new test code.
- Maintain existing XCTest coverage; do not migrate it unless the project requires it.
- Test public behavior, not implementation details.
- For SwiftData tests, use isolated stores per the project convention. Prefer unique temp SQLite stores over shared in-memory state when concurrent persistence tests are flaky.
- Cover backup/import, CloudKit, and sync round-trips when changing persisted fields that participate in those flows.
- Add a regression test for every bug fix when the failure can be reproduced deterministically.

## Dependency And License Hygiene

- Prefer native Apple frameworks and the standard library before adding dependencies.
- Before adding a Swift package, check maintenance status, license compatibility, security posture, and whether the project already has an approved alternative.
- Do not copy or translate code from sources with incompatible licenses.
- Keep `Package.resolved` or `Podfile.lock` committed so dependency versions are reproducible.
- Review transitive dependencies when adding packages; surface license or security concerns before committing.

## Performance And Benchmarks

- Prefer simple code until measurement shows a problem. Use Instruments or `swift-metrics` to confirm before broad optimization.
- Keep SwiftUI views simple enough to render predictably; split large views when state, layout, or conditional logic becomes hard to scan.
- Prefer value types for data transfer and immutable state; they avoid unexpected sharing.
- Avoid unnecessary work on the main thread. Move computation off `@MainActor` where practical.
- Do not make performance claims from a single local run. Record the device, OS version, dataset, and conditions for any benchmark comparison.

## Security

- Store sensitive local secrets in Keychain Services.
- Use file protection (`NSFileProtectionComplete` or equivalent) for sensitive local files when appropriate.
- Use environment-aware configuration through `.xcconfig`, build settings, or plist values. Do not hardcode secrets.
- Use `weak` or `unowned` references in closures and delegate patterns when needed to avoid retain cycles.
- Treat compiler warnings and strict concurrency warnings as correctness issues.

## Custom Lint Rules

- SwiftLint custom rules match via single-line regex with no visibility into surrounding lines — a preceding doc comment, an attribute on the line above, a multi-line signature. A rule conditional on that context can silently degrade in one of two shapes: it matches nothing (never fires), or it matches everything (fires on every occurrence, forcing enough suppressions that it's effectively disabled). Both shapes report the linter as green while enforcing nothing.
- For a check that needs multi-line or structural context, use a dedicated script invoked from the project's own gate (a `just` recipe or equivalent) instead of a SwiftLint custom rule. Treat "never matches" and "matches everything" as the signal that a regex-based rule has outlived its usefulness.

## Platform Alignment

- Prefer native Apple frameworks and system controls before adding dependencies.
- Follow Apple's Human Interface Guidelines for interaction patterns and platform conventions.
- Use SF Symbols where they fit the UI.
- Support Dark Mode and Dynamic Type unless the project explicitly scopes them out.
- Account for right-to-left layout when building reusable UI or user-facing flows.
- Use semantic colors and text styles (`Color.primary`, `.tint`, `.font(.headline)`). A hard-coded color or point size opts out of Dark Mode, Dynamic Type, and Increase Contrast at once.
- Prefer standard containers (`List`, `Form`, `Section`, `LabeledContent`) to hand-built cards; they carry platform spacing and behavior.
- Gate non-essential animation on `accessibilityReduceMotion`, and keep motion for a change of state.
- A label built from an enum's `rawValue` shows users an internal name. Give the case a localized display string.

## Accessibility

- Add labels, hints, traits, and values for interactive controls where the default accessibility output is insufficient.
- Ensure color choices have adequate contrast and do not carry meaning alone.
- Check text scaling and truncation for important UI.
- Use VoiceOver or Accessibility Inspector for meaningful accessibility changes when feasible.

## Localization

- Keep user-facing strings localizable from the start when the project supports localization.

## Privacy

- Default to local-first behavior when the product has a privacy promise.
- Make export, HealthKit, analytics, telemetry, and network behavior explicit and user-controlled.
- Keep HealthKit access optional, granular, and revocable.
- Avoid logging user-derived or linkable values publicly.
