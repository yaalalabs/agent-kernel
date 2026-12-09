# ADR-0007: Every change starts from a GitHub issue and follows one flow, with one skill per stage

- **Status:** Accepted
- **Date:** 2026-12-09
- **Source:** #882, `docs/specs/881-882-sdlc-skill-flow/design.md` (DD1, DD2, DD8)
- **Applies to:** a change to the flow: `ak-dev-sdlc`, a stage skill, the issue or pull request templates

## Context

The dev skills covered writing a spec and reviewing a pull request, and nothing in between: no skill created an issue, implemented a plan or raised the pull request, and a pull request with no issue was treated as normal.

## Decision

- A change moves through seven stages: issue, design, spec, plan, code, pull request, review. Each stage has one skill, and `ak-dev-sdlc` holds the rules they share.
- Every pull request has an issue. The one exception is a pull request opened by automation.
- The stage of an issue is read from its artifacts: the issue, `design.md` and its `Status` line, `spec.md`, `plan.md` and its progress list, the open pull request.

## Rejected

- One large skill for the whole flow: an agent would load every stage to run one, and a stage could not go to its own agent.
- The shared rules repeated in each stage skill: they drift, and every skill grows.
- Stage or approval labels, or a project-board field: a second copy of the state that goes stale.
- An issue only for `feat`, `fix`, `perf` and `refactor` pull requests: docs and chore work would stay untracked.

## Consequences

- A small fix costs one run of `ak-dev-create-issue` before it starts.
- An agent can be given one stage: it loads that stage's skill and `ak-dev-sdlc`, and reports the next skill in its handover block.
