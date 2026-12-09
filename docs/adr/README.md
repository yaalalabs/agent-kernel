# Architecture Decision Records

A record (ADR) holds one decision that later, unrelated changes must follow, with the reason and the options that were rejected. The spec folder of a change (`docs/specs/`) holds every decision of that change. A record holds the few that outlive it.

## How to Use the Records

Read the index below, then only the records whose `Applies to` matches the change that is made or designed. A change follows every record that applies to it, or departs from one by rule 3.

## When to Write One

A design decision (`DD` in `design.md`) also gets a record when all three hold:

1. It sets a rule for changes other than its own: a pattern, a boundary, a default or a process.
2. A reviewer could reasonably have decided otherwise.
3. Going back on it later would mean rework in more than one package or document.

A decision that only applies an existing record gets no record of its own.

## Rules

1. One decision per file, named `docs/adr/NNNN-<slug>.md` and written from `template.md`. A new record takes the next free number. When `develop` takes that number first, the unmerged record is renumbered at the next develop sync. A merged number is never reused.
2. A merged record is not edited, except for its `Status` line. A decision that changes gets a new record, and the old one gets `Superseded by ADR-NNNN`.
3. A change that does not follow a record says so in a design decision that names the record and gives the reason. That is an exception, and the record stands. A change that replaces the rule for later changes as well supersedes the record in the same pull request (rule 2). A departure that no design decision names is a review finding.
4. The file of a record has 300 words at most. Detail stays in the spec folder that its `Source` line names. `Date` is the day the decision was made.
5. The index has one row per record, in number order.
6. A record is written with `Status: Accepted`: the pull request that merges it is its review. Until that merge it holds only for its own pull request.

## Index

| ADR | Decision | Status | Applies to |
|---|---|---|---|
| [0001](0001-record-architecture-decisions.md) | Decisions that later changes must follow are kept as records in `docs/adr/` | Accepted | a change to how decisions are recorded: `docs/adr/`, the `design.md` template |
| [0002](0002-framework-agnostic-core.md) | The core never depends on a framework, an integration, a deployment adapter or an API layer | Accepted | code under `ak-py/src/agentkernel/core/` or `pipeline/` |
| [0003](0003-pluggable-by-default.md) | Every touchpoint with an external system is an interface with thin adapters behind a factory | Accepted | a new backend, provider, store, transport or integration |
| [0004](0004-reuse-configuration-before-new-fields.md) | A feature reuses existing configuration before it adds a field | Accepted | `AKConfig` (`ak-py/src/agentkernel/core/config.py`) |
| [0005](0005-classes-not-scripts.md) | Feature logic is written as classes, not as script-style functions | Accepted | a new component (class, module or entry point) under `ak-py/src/agentkernel/` |
| [0006](0006-changelog-from-fragments.md) | The changelog is built from one fragment file per change | Accepted | `changelog.d/`, `CHANGELOG.md`, `.github/workflows/publish.yaml` |
| [0007](0007-one-flow-from-issue-to-pull-request.md) | Every change starts from a GitHub issue and follows one flow, with one skill per stage | Accepted | a change to the flow: `ak-dev-sdlc`, a stage skill, the issue or pull request templates |
