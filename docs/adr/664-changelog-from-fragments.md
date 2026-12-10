---
status: Accepted
date: 2026-11-25
issue: 664
source: "`docs/specs/664-changelog/design.md`, merged by pull request #1012"
applies_to: "a change to how the changelog is built (`towncrier.toml`, `scripts/changelog_fragments.py`, `.github/workflows/publish.yaml`, `.github/workflows/changelog-check.yaml`), or an edit of `CHANGELOG.md`"
---

# The changelog is built from one fragment file per change

## Context

One shared `CHANGELOG.md` breaks under concurrent pull requests. Two that add a line under the same heading conflict on the second merge, and one opened before a release and merged after it can put its entry under the version that already shipped.

## Decision

- A pull request with a change that users notice adds `changelog.d/<issue>.<type>.md`, written for users of OAK.
- `CHANGELOG.md` is written only by the publish workflow, which compiles the fragments with towncrier into a version section at release and deletes them.
- The Changelog Check fails a pull request whose title type needs a fragment and has none. It passes one that a bot opened, or that carries the `no-changelog` label a maintainer adds.

## Rejected

- An edit of `CHANGELOG.md` in each pull request: the conflicts and misplaced entries described under Context.

## Consequences

- No pull request edits `CHANGELOG.md`. A maintainer edits it only to correct an entry that is already released.
- A title marked breaking (`!`) needs a `breaking` fragment, with the same two exemptions, and a pending `breaking` fragment keeps a release from shipping as a patch.
