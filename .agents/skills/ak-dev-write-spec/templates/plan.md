# #<issue-number>: <one-line summary>, implementation plan

- **Issues:** #<issue-number>
- **Follows:** `design.md` and `spec.md`
- **Readers:** the agent that implements it, then a maintainer tracking progress.

## Progress

- [ ] Iteration 1: <name>
- [ ] Iteration 2: <name>

## Iteration 1: <name>

<!-- Bad:  Verify: check that it works.
Good: Verify: `cd ak-py && uv run pytest tests/core/test_store.py` passes. -->
- **Goal:** <what is working at the end of this iteration>
- **Files:** <files created or edited>
- **Steps:** <short numbered steps, each citing a spec.md section>
- **Closes:** <the D items this iteration completes, or none>
- **Verify:** <the command or check that proves the iteration done>

## Iteration N-1: Tests

<From the Testing section of spec.md: new test files, changed patch targets, the command to run the suite.>

## Iteration N: Sync docs, skills and changelog

<Which `.agents/skills/` files and docs surfaces the change invalidates, by file and line. State and verify
when a surface needs no update. Run ak-dev-sync-docs-from-branch, ak-dev-sync-skills-from-branch and
ak-dev-sync-changelog-from-branch. Name the changelog fragment files (`changelog.d/<issue>.<type>.md`) and
their types: each user-visible item in the spec's "Behavioural changes" needs a `breaking` or `changed`
fragment, or `fixed` when it corrects a bug users could hit; internal items need none.>
