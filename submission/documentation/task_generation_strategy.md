# Task Generation Strategy

## Reusable pipeline

1. Pin one clean starter repository commit and run its original tests.
2. Analyze source files, language, dependencies, project root, and existing
   symbols.
3. Ask the configured model for exactly five behaviorally distinct,
   repository-grounded feature candidates.
4. Verify candidate evidence paths and fields; reject unsupported evidence,
   missing criteria, duplicate titles, highly overlapping behaviors, and
   candidate sets that are not exactly five.
5. Generate each selected task's instruction, implementation patch, feature
   tests, regression tests, and runtime metadata.
6. Validate baseline behavior, assertion-only feature failure, patch
   applicability, and patched feature/regression success before Docker
   validation.
7. Approve only a passing package; export in the standard CodeForge format and,
   where applicable, the Harbor format.

## Click-specific constraints

The selected source is the official `pallets/click` repository at release
`8.5.1`. Task ideas must add new behavior to Click, not repair a bug, restate
existing behavior, or merely rename an existing feature. Each task must have
independently testable criteria and must use the pinned Click commit and its
Python/pytest environment.

## Generation status

The candidate-generation code supports five candidates per request, but this
run did not call an AI provider. No candidates or task packages are represented
as generated evidence here.
