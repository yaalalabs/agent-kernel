---
name: ak-dev-implement-issue
description: >
  Implement a GitHub issue on its branch: first audit the issue against the latest develop, open pull
  requests and recent changes, and bring a stale issue up to date (with ak-dev-create-issue) before
  any code is written; then follow the plan iteration by iteration when a spec set exists, or work
  from the issue's requirements when it does not, verify each step, and run the end-of-branch docs,
  skills and changelog syncs. Use this skill when asked to implement, build or fix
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

1. Run `ak-dev-sdlc`, *Develop Sync*, so the branch holds the latest `develop`. Then, when the work starts, run the *Freshness Audit* below. The work starts when no `Progress` line of `plan.md` is ticked (full path), or when the branch has no commit ahead of `origin/develop` (short path).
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

## Freshness Audit

An issue can sit in the backlog long after it was written, and the code moves on under it. Before any code is written, check that what the issue asks for still holds, and bring the issue up to date when it does not. The audit window runs from the issue's `createdAt` to now.

1. **Gather the evidence.** Use every source below that bears on the issue, and put independent reads in one call (`ak-dev-sdlc`, `token-use.md`).
   - The issue: its body, its comments, and the state of every issue it links (blocked-by, sub-issues, `References`).
   - The code on the branch, which now matches the latest `develop`: every `path:line` the issue cites, and the code each `R` and `T` touches. For a bug, run its reproduction, or a failing test when one is cheap to write.
   - The commits on `develop` since the issue was opened that touch those paths, and the pull requests merged on the same topic in that time.
   - The open pull requests that reference the issue, touch the same files, or aim at the same outcome. Any of them may already do this work or change the ground under it.
   - The open issues on the same topic opened since, found with the search of `ak-dev-create-issue`, Step 1.
   - The decision records in `docs/adr/` and the spec folders in `docs/specs/` for the same area.
   - The developer, for what none of these settle: the intent behind an item, or a decision made outside GitHub.

   ```bash
   gh issue view <n> --json createdAt,body,comments --jq '{createdAt, body, comments: [.comments[] | {author: .author.login, createdAt, body}]}'
   gh api repos/{owner}/{repo}/issues/<n>/dependencies/blocked_by --jq '.[] | {number, state, title}'
   # issues and pull requests that mention this issue
   gh api repos/{owner}/{repo}/issues/<n>/timeline --paginate --jq '.[] | select(.event=="cross-referenced") | .source.issue | {number, state, title, pr: (.pull_request != null)}'
   git log --since=<createdAt> --oneline origin/develop -- <the paths the issue cites or touches>
   gh pr list --state merged --search "<keywords> merged:>=<createdAt date>" --limit 20 --json number,title,mergedAt
   # open pull requests that touch the same files
   gh pr list --state open --limit 100 --json number,title,url,files --jq '.[] | select(any(.files[]; .path | test("<path regex>"))) | {number, title, url}'
   ```

2. **Judge each item.** Give each `R`, `T` and `D`, and each fact under `Problem`, one verdict:

   | Verdict | Meaning |
   |---|---|
   | holds | still true and still needed as written; a moved line number alone still holds |
   | reworded | still needed, but a name, path, behaviour or limit in it has changed |
   | delivered | `develop` already does it |
   | obsolete | no longer needed, or what it rests on is gone |
   | taken | an open pull request already does it |
   | new | work the issue misses, which the audit found |

3. **Act on the verdicts.**
   - Every item holds: report the one line `Freshness audit: the issue holds` and continue with Step 2.
   - An item is `taken`, or the whole issue is `delivered` or `obsolete`: stop before writing code. Name the pull request or commit, and ask the developer whether to continue, narrow the issue or close it.
   - Items are `reworded`, `delivered` or `obsolete`: show the developer each one before and after, with its evidence. On their word, run `ak-dev-create-issue` on the issue (its Step 10) to apply the changes. A `delivered` or `obsolete` item is struck through with its reason (`ak-dev-sdlc`, *Definition of Done and IDs*, rule 2). The estimate is redone and, above 8 points, the issue is split.
   - `new` work that serves this issue's outcome is added to the issue the same way. Work outside that outcome becomes a follow-up issue made with `ak-dev-create-issue`, listed under `References`, or under `Dependencies` when this issue cannot finish without it.
   - On the full path, any change to an issue item leaves the spec set stale: stop with `State: blocked` and `Next: ak-dev-write-spec`. On the short path, continue from the updated issue.
4. **Stop and ask when the choice is not clear.** When the evidence does not settle a verdict, or no option is safe to take, stop and ask the developer: name what is unclear, what was checked, and the options. Never guess an issue item. With no person present, write the findings and the proposed changes under `Open questions` of the issue, and end with `State: blocked` and `Needs human: <the decision>`.
5. **Report the audit** in the stage report:

   ```text
   Freshness audit: since <createdAt date>, <n> commits on the issue's paths, <n> open pull requests checked
   Verdicts: <item: verdict, comma separated; or all hold>
   Issue changes: <applied, proposed, or none>
   Follow-up issues: <#n, comma separated; or none>
   ```

## Output

- The freshness audit report, the iterations completed, the deviations, and a table of each `D` with pass or fail.
- `Writes:` one commit per plan iteration, or one on the short path; one commit per round of review fixes; one commit per fix of step 9; one merge commit; an edit of the issue only to add a `T`, a `D` or an open question. After the freshness audit, `ak-dev-create-issue` makes the issue edits and follow-up issues of its own `Writes:` line, on the developer's word. This skill does not push and does not open a pull request.
- To edit the issue, fetch the body with `gh issue view <n> --json body --jq .body > <file>`, edit the file, and send it with `gh issue edit <n> --body-file <file>`.
- The report ends with the handover block (`ak-dev-sdlc`, *Handover Block*), with `Stage: code`.

## Next

`ak-dev-raise-pr` when every `D` checked in step 9 passes, and after a round of review fixes, so that the fixes reach the pull request. `ak-dev-review-pr` after a round that fixed nothing (step 6). Otherwise this skill again.
