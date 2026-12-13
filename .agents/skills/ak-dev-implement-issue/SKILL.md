---
name: ak-dev-implement-issue
description: >
  Implement a GitHub issue on its branch: follow the plan iteration by iteration when a spec set
  exists, or work from the issue's requirements when it does not, verify each step, then run the
  end-of-branch docs, skills and changelog syncs. Use this skill when asked to implement, build or fix
  an issue, or to continue one, e.g. "implement #492" or "continue iteration 3 of #603".
license: Apache-2.0
metadata:
  author: yaalalabs
  category: developer
---

# Implement an Issue

Build what an Open Agent Kernel (OAK) issue asks for, on its branch, and leave every done item checked. Load `ak-dev-sdlc` first. This skill cites its sections by name and does not repeat them.

## Inputs

- **The issue** (required): its number, or enough for the issue gate to resolve it.
- **The iteration to start from** (optional). Without it, the skill takes the first unticked line of the plan.

## Preconditions

1. `ak-dev-sdlc`, *Issue Gate* passes. When it resolves nothing, the gate itself names the skill to run.
2. On the full path, `design.md`, `spec.md` and `plan.md` exist. Otherwise stop with `Next: ak-dev-write-spec`.
3. On the full path with review stops on, `design.md` says `Status: Approved`. Otherwise report `State: waiting-for-human`.
4. The current branch is the issue's branch. On `develop`, create the branch (`ak-dev-sdlc`, *Paths and Branch*).
5. The working tree holds no uncommitted change that belongs to other work. Otherwise report `State: blocked` and list the files. This skill never stashes.

## Steps

1. Run `ak-dev-sdlc`, *Develop Sync*.
2. Load `ak-dev-architecture`, `ak-dev-code-quality` and `ak-dev-testing-conventions`, and the `ak-dev-new-*` skill of each area the change touches. The path table in `ak-dev-review-pr`, Step 2, says which skill covers which path.
3. **Full path.** For the iteration the requester named, or otherwise the first unticked line of `Progress` in `plan.md`:
   1. Read the `spec.md` sections the iteration cites.
   2. Implement the iteration.
   3. Run its `Verify`. On failure, fix and run it again. After three failed runs with the same cause, stop with `State: blocked` and include the output.
   4. Tick the line (`- [x]`).
   5. Commit the iteration, the tick included, with a Conventional Commits message that ends with the issue number, as in `feat(scope): what the iteration delivers (#492)`.
   6. With review stops on (`ak-dev-sdlc`, *Review Stops and Questions*), stop with `State: waiting-for-human`. Otherwise take the next line.
4. The Tests iteration runs the full suite (`cd ak-py && uv run pytest`) and `make lint-check-all` when the branch changes a file under `ak-py/` or `examples/` that is not Markdown. Every other iteration runs only its own `Verify`.
5. **Short path.** Implement from the issue: one step per `R`, inside the limits each `T` sets, with tests written by `ak-dev-testing-conventions`. Then run `make lint-check-all` on the condition of step 4.
6. **Review findings.** When the branch has an open pull request (`gh pr list --head <branch> --state open --json number`) whose review has open findings, they are the work. Read the newest review of `ak-dev-review-pr` and its inline comments. The rest of the discussion is read only when the requester names it:

   ```bash
   # the newest review (the API lists the oldest first), then its inline comments
   gh api repos/{owner}/{repo}/pulls/<n>/reviews --paginate --jq '.[] | select(.body | test("^\\*\\*(Ready|Not ready)")) | {id, commit_id, body}' | tail -n 1
   gh api repos/{owner}/{repo}/pulls/<n>/comments --paginate --jq '.[] | select(.pull_request_review_id == <id>) | {path, line: (.line // .original_line), body}'
   # a finding that the summary links: #discussion_r<id> is an inline comment, #issuecomment-<id> a comment on the pull request, #pullrequestreview-<id> the summary of an earlier review
   gh api repos/{owner}/{repo}/pulls/comments/<id> --jq '{path, line: (.line // .original_line), body}'
   gh api repos/{owner}/{repo}/issues/comments/<id> --jq .body
   gh api repos/{owner}/{repo}/pulls/<n>/reviews/<id> --jq .body
   ```

   Fix each finding, run the checks of the code it touches, and commit with a message in the form of step 3. A finding that is wrong is not fixed: the report says why, for the requester to answer on the pull request. A round that fixes nothing, because every open finding is wrong, names `ak-dev-review-pr` as next: a review of the same head withdraws what the answers reject.
7. **Deviations.** When the code must differ from `spec.md` at implementation level (a name, a path, a signature, a default), write the change into `spec.md` and `plan.md` in the same commit and list it in the report. A design-level deviation follows the `design` row of the develop sync procedure.
8. **End of branch**, which on the full path is the last plan iteration: run `ak-dev-sync-docs-from-branch`, `ak-dev-sync-skills-from-branch` and `ak-dev-sync-changelog-from-branch`. On the short path the one commit follows them, with a message in the form of step 3.
9. **Self-check each `D`** with the check the Done map of `spec.md` names, or with the item's own command on the short path. A `D` that fails is fixed and checked again, with the three-run limit of step 3, and the fix is committed with a message in the form of step 3. A `D` listed under After the pull request in `plan.md` is left to `ak-dev-raise-pr`.

## Output

- The iterations completed, the deviations, and a table of each `D` with pass or fail.
- `Writes:` one commit per plan iteration, or one on the short path; one commit per round of review fixes; one commit per fix of step 9; one merge commit; an edit of the issue only to add a `T`, a `D` or an open question. This skill does not push and does not open a pull request.
- To edit the issue, fetch the body with `gh issue view <n> --json body --jq .body > <file>`, edit the file, and send it with `gh issue edit <n> --body-file <file>`.
- The report ends with the handover block (`ak-dev-sdlc`, *Handover Block*), with `Stage: code`.

## Next

`ak-dev-raise-pr` when every `D` checked in step 9 passes, and after a round of review fixes, so that the fixes reach the pull request. `ak-dev-review-pr` after a round that fixed nothing (step 6). Otherwise this skill again.
