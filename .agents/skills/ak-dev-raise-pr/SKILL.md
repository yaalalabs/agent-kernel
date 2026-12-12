---
name: ak-dev-raise-pr
description: >
  Raise the pull request for a finished branch: merge develop and re-check the work against it, verify
  every definition-of-done item with evidence, bring the issue, the spec documents and the docs in line
  with what was built, then push and open the PR against develop with a complete description. Use this
  skill when asked to raise, open or create the pull request for a branch or an issue, or to refresh a
  pull request after review fixes.
license: Apache-2.0
metadata:
  author: yaalalabs
  category: developer
---

# Raise a Pull Request

Take a finished Open Agent Kernel (OAK) branch to an open pull request whose description proves the issue's definition of done. Load `ak-dev-sdlc` first. This skill cites its sections by name and does not repeat them.

## Inputs

- **The issue or the branch** (optional): the default is the current branch.
- **`partial`** (optional): the pull request does not complete the issue, for example a spec-only pull request or one phase of the plan. It is assumed on the full path when `plan.md` is missing or its `Progress` list has an unticked line.

## Preconditions

1. `ak-dev-sdlc`, *Issue Gate* passes.
2. The branch is not `develop` and has at least one commit ahead of `origin/develop`. Otherwise stop with `Next: ak-dev-implement-issue`.
3. `git status --porcelain` prints nothing. Otherwise report `State: blocked` and list the files.
4. `gh auth status` succeeds. Otherwise report `State: blocked` with `Needs human: run gh auth login`.

## Steps

1. Run `ak-dev-sdlc`, *Develop Sync*, and keep its report.
2. **Verify the definition of done.** For each `D`, run or read its check and record the evidence: a test name and its result, a command and its exit status, or a file path. A `partial` pull request checks only the `D` items that its ticked plan iterations name under `Closes`. A spec-only pull request has none. A `D` listed under After the pull request in `plan.md` is checked once the pull request is open: the first run leaves it unticked and says "checked once the pull request is open", and a later run verifies it.
3. A `D` that step 2 checked and whose check fails, or that has no evidence, stops the skill with `Next: ak-dev-implement-issue`. The exception is a `D` listed under After the pull request: it stays unticked, the description says what is still open, and the run goes on. A `D` is deferred only on the requester's word (`ak-dev-sdlc`, *Review Stops and Questions*): create a follow-up issue with `ak-dev-create-issue`, and mark the item in the issue as `(deferred to #<m>)`.
4. Run the consistency pass (`ak-dev-sdlc`, *Consistency*) and fix each stale artifact, a missing changelog fragment included (`ak-dev-sync-changelog-from-branch`). In each issue of the branch, tick its done items that passed: fetch the body with `gh issue view <n> --json body --jq .body > <file>`, edit the file, and send it with `gh issue edit <n> --body-file <file>`. Steps 3 and 11 edit an issue the same way.
5. Commit the changes of steps 1 to 4.
6. **Write the title** in Conventional Commits form, `type(scope): description`, with `!` for a breaking change. A spec-only pull request is titled `docs: add <documents> for #<n> <short title>`, where `<documents>` names what it adds: `design spec`, `implementation spec`, `plan`.
7. **Write the body** to a file from `mktemp`, by filling `.github/pull_request_template.md`, read at run time:
   - `Related Issues`: one line per issue of the branch, `Fixes #<n>` only when this pull request completes every `D` of that issue, otherwise `Relates to #<n>`. Remove a template line that is not used.
   - `Definition of Done`: each done item, ticked when verified and followed by "Evidence:" and its evidence. In a `partial` pull request the items not checked stay unticked and say "not in this pull request".
   - `Deviations from the Issue or Spec`: each deviation and each decision marked `(assumed)`, or "None".
   - `Additional Notes`: the develop sync report, and the reconcile report when `ak-dev-reconcile-pr` handed over to this run.
   - A testing or checklist item that does not apply says so. It is not left unticked without a word.
   - A spec-only pull request ticks "Documentation update" and says that the implementation follows in a later pull request. A `research/` folder ships with the `design.md` it backs.
8. **Changelog label.** When the branch adds or changes no fragment under `changelog.d/` and the title type is `feat`, `fix`, `perf`, `refactor`, `build` or `chore`, the Changelog Check fails until a maintainer adds the `no-changelog` label: ask for it under `Needs human`. When the pull request exists, `gh pr view <number> --json labels --jq '.labels[].name'` shows whether the label is already set. When it is, nothing is asked.
9. Push with `git push -u origin <branch>`. A rejected push stops the skill with `State: blocked`. It never forces.
10. When `gh pr list --head <branch> --state open --json number` returns a pull request, refresh it with `gh pr edit <number> --title "<title>" --body-file <file>`. Otherwise create it with `gh pr create --base develop --head <branch> --title "<title>" --body-file <file>`.
11. Add the pull request URL under References in each issue of the branch.

The skill can be run again after review fixes: it syncs again and refreshes the done list and the body.

## Output

- The pull request URL, the done items with their evidence, and the deviations.
- `Writes:` one merge commit; commits of its own fixes; a push of the branch; one pull request created or edited; edits of the issue. This skill never approves or merges a pull request.
- The report ends with the handover block (`ak-dev-sdlc`, *Handover Block*), with `Stage: pull-request`.

## Next

`ak-dev-review-pr`. `none` when the run pushed no new commit and the head commit already has its review: a person merges the pull request.
