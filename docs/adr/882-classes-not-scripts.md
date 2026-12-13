---
status: Accepted
date: 2026-09-07
issue: 882
source: "`ak-dev-architecture`, *House Patterns for New Features* 3, added by pull request #702, and `ak-dev-code-quality`; recorded on 2026-12-09"
applies_to: "a new component (class, module or entry point) under `ak-py/src/agentkernel/`"
---

# Feature logic is written as classes, not as script-style functions

## Context

Deployments extend OAK by subclassing or composing its entry points and components. Logic written as module-level functions that pass state around as arguments can only be copied.

## Decision

- A component is a class with one responsibility: a base class for a contract, subclasses for backends, a `*Factory` for selection, a `*Manager`, `*Handler` or `*Runner` for orchestration, a Pydantic `BaseModel` for data.
- Mutable state belongs to instances, or to class-level state where a design calls for sharing across the process.
- An entry point is a class with a `run` method (`RESTAPI.run()`, `IOHandler.run()`).

## Rejected

- Procedural module-level functions that hold the logic of a feature.
- Module globals for state.
- A `main()` function that orchestrates inside the package: a deployment would copy it instead of subclassing.

## Consequences

- Module-level functions remain for small, stateless, shared utilities (`resolve_dotted`, `require_extra`) and for the tool functions that the framework tool builders bind.
- Logic that two classes share moves into a base class or a shared component.
