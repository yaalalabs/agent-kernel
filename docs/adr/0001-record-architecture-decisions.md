# ADR-0001: Decisions that later changes must follow are kept as records in `docs/adr/`

- **Status:** Accepted
- **Date:** 2026-12-09
- **Source:** #882, `docs/specs/881-882-sdlc-skill-flow/design.md` (DD18)
- **Applies to:** a change to how decisions are recorded: `docs/adr/`, the `design.md` template

## Context

Each change records its decisions in its own spec folder, as `DD` items in `design.md`. The repository has 65 spec folders, and a decision that later changes must follow can only be found by knowing which folder made it. The standing rules in the `ak-dev-architecture` skill say what to do, and not what was rejected or why.

## Decision

A decision that later, unrelated changes must follow gets one short record in `docs/adr/`, with a row in the index of `docs/adr/README.md`. The design stage (`ak-dev-write-spec`) reads the index and writes new records. The review (`ak-dev-review-pr`) checks a change against them. A merged record is not edited: a decision that changes is a new record that supersedes the old one.

## Rejected

- Decisions kept only in the spec folders: a design would have to read old designs to find them, and most of their decisions are local to one change.
- The reasons added to `ak-dev-architecture`: that skill describes the code as it is and is rewritten as the code changes, so a past decision and its rejected options would not stay as written.

## Consequences

- A design reads the index, one row per record, and only the records that apply to it.
- A change that departs from a record names the record in a design decision. A departure that no decision names is a review finding.
- Most changes write no record: only a decision that meets the three conditions of `docs/adr/README.md` gets one.
