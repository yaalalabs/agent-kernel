---
status: Accepted
date: 2026-09-07
issue: 882
source: "`ak-dev-architecture`, *House Patterns for New Features* 2, added by pull request #702; recorded on 2026-12-09"
applies_to: "`AKConfig` (`ak-py/src/agentkernel/core/config.py`), or a driver, transport or adapter that reads configuration"
---

# A feature reuses existing configuration before it adds a field

## Context

`AKConfig` is the single configuration surface, and its shape is part of the product: users write it in YAML, in JSON and in `AK_*` environment variables.

## Decision

- A feature that needs a queue, a response store or a database connection reuses the existing config model whole, or subclasses it when only defaults differ.
- When a feature makes sense exactly when a component is already configured, that configuration enables it. A `schedule` block is enabled by being present. A `thread` block has no `enabled` flag either: mounting a thread handler turns threads on.
- An `enabled` flag is added only when the feature has a cost or a behaviour change that a user must choose (`sandbox.enabled`, `trace.enabled`, `guardrail.enabled`, `multimodal.enabled`).
- Every new field has a caller that reads it, a description, and a default that keeps existing YAML and environment variables working.
- Stores and factories read the section they own. Drivers, transports and adapters take constructor parameters and do not call `AKConfig.get()`.

## Rejected

- A second config model that copies the fields of an existing one.
- An `enabled` flag or a second `type` field where existing configuration already makes the choice.
- A field added for flexibility that no code reads.

## Consequences

- A design names the config models it reuses and gives a reason for each new field. "No new configuration" is a valid result.
- A review treats a duplicated block or an unused field as a finding.
