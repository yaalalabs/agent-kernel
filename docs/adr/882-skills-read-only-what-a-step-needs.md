---
status: Accepted
date: 2026-12-09
issue: 882
source: "`docs/specs/881-882-sdlc-skill-flow/design.md` (DD17)"
applies_to: "a change to a dev skill under `.agents/skills/`"
---

# A run of a dev skill reads only what its step needs

## Context

What a run of a dev skill reads early is paid for again on every later call. Measured on pull request #1062, the review fetch returned about 316,000 tokens unfiltered and 53,000 filtered, and the two long rubric skills (`ak-dev-architecture`, `ak-dev-testing-conventions`) had about 120,000 tokens together. Sizes are characters divided by 3.5.

## Decision

- A step that fetches from GitHub carries its command, and the command names the fields it needs (`--json`, `--jq`).
- Long material of a skill lives in a reference file beside `SKILL.md`. The skill says which file to read for which change, and a catalogue is searched, never read whole.
- A skill `description` says what the skill is for and when to use it, in 450 characters at most. It does not list what the skill covers: every session loads every description.
- The rules a run follows are in `.agents/skills/ak-dev-sdlc/token-use.md`.

## Rejected

- The long skills read by section from one file: each run lists the sections and picks line ranges, and a skill started as a skill still loads whole.
- One reference file for all areas of a skill: a change in one area would load the others.
- A cap of 300 characters for a description: the triggers of two flow skills would lose their examples.

## Consequences

- A fact about one area goes into that area's reference file, not into `SKILL.md`. The sync skills and the commit sync workflow follow the same rule.
- A description over the cap is cut, and its detail goes under the skill's headings.
