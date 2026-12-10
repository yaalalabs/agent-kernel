# Routing

How to find the stage of an issue when no handover block names the next skill, read from `ak-dev-sdlc`, *The Flow*.

The first rule that matches names the stage. `<dir>` is the issue's spec folder and `<branch>` its branch (`ak-dev-sdlc`, *Paths and Branch*). Rules 6 to 9 apply on the full path only, and rule 10 on the short path only. A file of `<dir>` is read with `git show <branch>:<path>`, or from `origin/develop` when the branch is gone.

An issue closed by its merged PR is finished, and no stage runs. Otherwise:

1. The issue gate resolves nothing, or an issue that `ak-dev-create-issue` must complete: stage 1.

A PR is open for the branch. When the local branch has a commit that the PR head lacks, the stage is 6, to push it. When the PR is stale (`ak-dev-reconcile-pr`, Step 1), that skill runs. Otherwise:

2. No review by `ak-dev-review-pr` covers its head commit: stage 7.
3. The first line of the newest review that covers it says `Not ready` or counts a suggestion (`**Ready: 2 suggestions, 1 nit.**`): stage 5, to fix the findings.
4. Its description has an unticked done item that is not marked "not in this pull request": stage 6, to verify it and refresh the PR.
5. Otherwise no stage runs: a person merges the PR. What the PR leaves for later (a missing document, an unticked plan iteration) starts after the merge.

No PR is open:

6. `<dir>/design.md` is missing: stage 2.
7. `<dir>/spec.md` is missing: stage 3. With review stops on, a `design.md` that is not `Approved` waits for a person's approval instead, and no stage runs.
8. `<dir>/plan.md` is missing: stage 4.
9. The `Progress` list in `plan.md` has an unticked line: stage 5.
10. The branch does not exist, or has no commit ahead of `origin/develop`: stage 5.
11. Otherwise: stage 6.

How each fact is read:

- The open PR: `gh pr list --head <branch> --state open --json number,headRefOid`.
- The reviews by `ak-dev-review-pr`, newest last: `gh api repos/{owner}/{repo}/pulls/<number>/reviews --paginate --jq '.[] | select(.body | test("^\\*\\*(Ready|Not ready)")) | {commit_id, line: (.body | split("\n")[0])}'`. One covers the head commit when its `commit_id` equals `headRefOid`.
- A commit that the PR head lacks: `git rev-list --count <headRefOid>..<branch>` prints more than 0.
- The description of the PR: `gh pr view <number> --json body --jq .body`.
