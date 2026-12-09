# Routing

How to find the stage of an issue, read from `ak-dev-sdlc`, *The Flow*. It is for a start without a handover block: a stage report names the next skill itself.

The first rule that matches names the stage. `<dir>` is the issue's spec folder and `<branch>` its branch (`ak-dev-sdlc`, *Paths and Branch*). Rules 2 to 4 and 7 apply on the full path only, and rule 8 on the short path only. When the current branch is another, a file of `<dir>` is read with `git show <branch>:<path>`.

1. The issue gate resolves nothing, or an issue that `ak-dev-create-issue` must complete: stage 1.
2. `<dir>/design.md` is missing: stage 2.
3. `<dir>/spec.md` is missing: stage 3.
4. `<dir>/plan.md` is missing: stage 4.
5. A PR is open for the branch and no review by `ak-dev-review-pr` covers its head commit: stage 7.
6. A PR is open, its head commit is reviewed, and the first line of that review says `Not ready` or counts a suggestion: stage 5, to fix the findings. When the branch already has a commit that the PR head lacks, the fixes are made: stage 6, to push them.
7. The `Progress` list in `plan.md` has an unticked line: stage 5.
8. The branch does not exist, or has no commit ahead of `origin/develop`: stage 5.
9. No PR is open for the branch: stage 6.
10. Otherwise the PR is open and its head commit is reviewed. When its description has an unticked done item: stage 6, to verify it and refresh the PR. When it has none, no stage runs: a person merges the PR.

How each fact is read:

- The open PR: `gh pr list --head <branch> --state open --json number,headRefOid`.
- A review by `ak-dev-review-pr`: an entry of `gh api repos/{owner}/{repo}/pulls/<number>/reviews` whose `body` opens with `**Ready` or `**Not ready`. It covers the head commit when its `commit_id` equals `headRefOid`.
- A commit that the PR head lacks: `git rev-list --count <headRefOid>..<branch>` prints more than 0.

Two cases stand outside the rules:

- An issue closed by its merged PR is finished: no stage runs.
- With review stops on, a `design.md` that is not `Approved` means `waiting-for-human`, not stage 3.
