# #<issue-number>: <one-line summary of the change>

- **Issues:** #<issue-number>
- **Status:** In review
- **Readers:** the maintainer who approves it, then the agent that writes `spec.md` from it.
<!-- Add "- **Length:** <reason>" only when the document passes 300 lines. -->

<Two or three sentences: what changes, where, and the one-sentence design idea.>

<!-- One Mermaid diagram, only when it clarifies how the parts relate. -->

## Motivation

- <Link to the issue's Problem. Add only code evidence found during design, each with `path:line`.>

## Design decisions

<!-- One per choice a reviewer could have made differently.
Bad:  We will use a factory because it is more flexible.
Good: **DD2: Backends are selected by a factory.** Chosen: `StoreFactory.create(type)`.
      Rejected: an `if/else` in the runner (the core would name backends).
A decision with no second option has a Why line alone. -->
- **DD1: <the decision in one sentence>.**
  - Chosen: <what was chosen>.
  - Rejected: <the option> (<why not>).
  - Why: <the reason, when the two lines above do not already say it>.
  - ADR: <`docs/adr/<issue>-<slug>.md`, only when the decision also has a record there>.

## Requirements

### <Area or component>

- <Requirement, concrete enough to test> (R1, T2)
  - <Sub-requirement, constraint or value>

## Definition of done

<!-- The issue's checklist, copied as it is.
Bad:  The store handles connection failures robustly.
Good: The store retries 3 times with a 2-second delay and re-raises the last error;
      `uv run pytest tests/core/test_store.py -k retry` passes. -->
- [ ] **D1:** <checkable by a command, a test or an observable result>
- [ ] **Standard items:** tests; `make lint-check-all`; docs; dev skills; bundled skills; changelog; example; migration note

## Non-goals

- <What this change deliberately does not do>

## Open questions

<!-- "None." when every question is answered. An answered question becomes a design decision. -->
- **Q1: <the question>.**
  - Recommended: <the answer the author would pick, and why>.
