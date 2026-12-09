---
status: Accepted
date: 2026-12-09
issue: 882
source: "`ak-dev-architecture`, *Design Principles* 1, 2 and 6; the rule is older than this record"
applies_to: "code under `ak-py/src/agentkernel/core/` or `ak-py/src/agentkernel/pipeline/`"
---

# The core never depends on a framework, an integration, a deployment adapter or an API layer

## Context

Open Agent Kernel (OAK) runs agents written for eight agent frameworks behind one runtime, and serves them through several API layers, messaging integrations and deployment targets. If the core named any of them, each addition would change the core.

## Decision

- The core abstractions (`Session`, `Agent`, `Tool`, `Runner`, `Module`, `Runtime`) are framework-independent.
- Framework-specific logic lives only in the adapter modules under `framework/`. Each framework subclasses `Agent`, `Runner` and `Module` around its own native objects.
- Integrations, deployment adapters and API layers depend on the core. The core never imports from `framework/`, `integration/`, `deployment/` or `api/`.
- The queue pipeline (`pipeline/`) imports only `core`, `api` and `secret`, and `deployment/` imports `pipeline`.

## Rejected

- An import of a framework, an integration, a deployment adapter or an API layer inside `core/`: the core would then name the things it is meant to be independent of.

## Consequences

- A new framework, integration or deployment target is added without a change to the core abstractions.
- Code that both the core and a deployment use lives under `core/` (for example `core/util/`) and reads no deployment-specific configuration.
