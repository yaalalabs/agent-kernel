# Architecture Decision Records

A record (ADR) holds one decision that later, unrelated changes must follow, with the reason and the options that were rejected. The spec folder of a change (`docs/specs/`) holds every decision of that change. A record holds the few that outlive it.

## How to Use the Records

Read the index below, then only the records with status `Accepted` whose `applies_to` matches the change that is made or designed. `applies_to` is read as written: a path alone matches a change that adds or edits a file under it, and "a new component under `<path>`" matches only a change that adds one. A change follows every record that matches it, or departs from one by rule 3.

## When to Write One

A design decision (`DD` in `design.md`) also gets a record when all three hold:

1. It sets a rule for changes other than its own: a pattern, a boundary, a default or a process.
2. A reviewer could reasonably have decided otherwise.
3. Going back on it later would mean rework in more than one package or document.

A decision that only applies an existing record gets no record of its own.

## Rules

1. One decision per file, named `docs/adr/<issue>-<slug>.md` and written from `template.md`. `<issue>` is one issue number: the issue whose design made the decision. On a branch with several issues it is the one that holds the requirement behind the decision, or the lowest number when no single one does. A rule that no design made takes the issue that records it. `<slug>` is a few lowercase words of the decision, joined by `-`, and two records of one issue differ by it. The name of a merged record is never changed or reused.
2. The body of a merged record is not edited, except to correct spelling or a link. Its front matter is kept current by the change that causes the edit: `applies_to` when the files it names move, `status` when the decision changes. A decision that is replaced gets a new record, and the old one gets `status: Superseded by <file name of the new record>`. A decision that is dropped gets `status: Withdrawn`.
3. A change that does not follow a record says so in a design decision whose `Why` line names the record and gives the reason. That is an exception, and the record stands. A change that replaces the rule for later changes as well supersedes the record in the same pull request (rule 2). A departure that no design decision names is a review finding.
4. A record starts with front matter: `status`, `date` (the day the decision was made, or the day it was recorded when that is not known), `issue`, `source` (the design decision that made it, or for an older rule the place that states it) and `applies_to` (the paths or the kind of change it binds). The file has 300 words at most, counted with `wc -w`. Detail stays in what `source` names.
5. The index has one row per record, ordered by issue number as a number and then by file name. `Decision` is the title of the record, and `Status` and `Applies to` are its `status` and `applies_to`.
6. A record is written with `status: Accepted`: the pull request that merges it is its review. Until that merge it holds only for its own pull request.

## Index

| ADR | Decision | Status | Applies to |
|---|---|---|---|
| [664-changelog-from-fragments](664-changelog-from-fragments.md) | The changelog is built from one fragment file per change | Accepted | a change to how the changelog is built (`towncrier.toml`, `scripts/changelog_fragments.py`, `.github/workflows/publish.yaml`, `.github/workflows/changelog-check.yaml`), or an edit of `CHANGELOG.md` |
| [882-classes-not-scripts](882-classes-not-scripts.md) | Feature logic is written as classes, not as script-style functions | Accepted | a new component (class, module or entry point) under `ak-py/src/agentkernel/` |
| [882-framework-agnostic-core](882-framework-agnostic-core.md) | The core never depends on a framework, an integration, a deployment adapter or an API layer | Accepted | code under `ak-py/src/agentkernel/core/` or `ak-py/src/agentkernel/pipeline/` |
| [882-one-flow-from-issue-to-pull-request](882-one-flow-from-issue-to-pull-request.md) | Every change starts from a GitHub issue and follows one flow, with one skill per stage | Accepted | a change to the flow: `ak-dev-sdlc`, a stage skill, the issue or pull request templates |
| [882-pluggable-by-default](882-pluggable-by-default.md) | Every touchpoint with an external system is an interface with thin adapters behind a factory | Accepted | a new backend, provider, store, transport or integration |
| [882-record-architecture-decisions](882-record-architecture-decisions.md) | Decisions that later changes must follow are kept as records in `docs/adr/` | Accepted | a change to how decisions are recorded: `docs/adr/`, the `design.md` template |
| [882-reuse-configuration-before-new-fields](882-reuse-configuration-before-new-fields.md) | A feature reuses existing configuration before it adds a field | Accepted | `AKConfig` (`ak-py/src/agentkernel/core/config.py`), or a driver, transport or adapter that reads configuration |
| [882-skills-read-only-what-a-step-needs](882-skills-read-only-what-a-step-needs.md) | A run of a dev skill reads only what its step needs | Accepted | a change to a dev skill under `.agents/skills/` |
