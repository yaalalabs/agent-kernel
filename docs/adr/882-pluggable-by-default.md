---
status: Accepted
date: 2026-09-07
issue: 882
source: "`ak-dev-architecture`, *House Patterns for New Features* 1, added by pull request #702; recorded on 2026-12-09"
applies_to: "a new backend, provider, store, transport or integration"
---

# Every touchpoint with an external system is an interface with thin adapters behind a factory

## Context

OAK talks to session stores, queue brokers, sandboxes, tracing backends, identity providers and more, and users run it with backends that OAK does not ship.

## Decision

- The contract is an abstract base class in the package that owns it. The core uses only that class.
- A factory in the shape of `core/util/factory.py` selects the backend: `if/elif` branches with real imports for the built-in names, `require_extra` around optional SDK imports, and a dotted-path branch for a user's own class.
- This holds even when only one backend ships first.
- An adapter wraps the native object or API as it is and raises `NotImplementedError` where the backend has no native mapping.
- When the interface has behaviour worth testing for conformance, a contract test suite ships beside the base class, and every backend subclasses it.

## Rejected

- `if/else` chains on a backend name in the core: the core would name its backends.
- A first backend that is the only possible one: the second backend would then reshape the core.
- An extra abstraction layer added so that all adapters behave alike: adapters share a shape (file location, factory branch, config block, contract test, example), not a behaviour.

## Consequences

- A new backend adds a file, a factory branch, a config block, a contract test subclass and an example, and changes no core logic.
- Behaviour that all adapters need (retries, health checks, expiry) lives in one shared component, not in each adapter.
