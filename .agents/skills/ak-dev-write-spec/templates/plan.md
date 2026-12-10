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
their types, by the type table of ak-dev-sync-changelog-from-branch: one per user-visible item in the spec's
"Behavioural changes"; internal items need none.>

## After the pull request

<!-- Only for a done item that can be checked only once the PR is open (a review trial, a CI result).
It is not an iteration and has no Progress line. Delete this section when there is no such item. -->
- **D<n>:** <the check, run by ak-dev-raise-pr when the PR is open>
