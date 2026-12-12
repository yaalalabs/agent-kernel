---
name: ak-dev-reconcile-pr
description: >
  Bring a stale pull request back in line before it merges: audit its issue against what landed on
  develop since the branch last synced and update the issue when the ground moved, merge develop and
  resolve the conflicts by both sides' intent, fix what the new develop breaks, then hand back to
  ak-dev-raise-pr. Use this skill when a PR conflicts with develop or waited while develop moved on,
  e.g. "reconcile PR 1042" or "which open PRs are stale?".
license: Apache-2.0
metadata:
  author: yaalalabs
  category: developer
---

# Reconcile a Stale Pull Request

While a pull request waits to merge, other pull requests land on `develop`. It then conflicts with `develop`, or `develop` changes the code under it until it no longer builds, passes, or does what its issue asks. This skill brings an Open Agent Kernel (OAK) pull request back in line with the latest `develop` and with its issue. Load `ak-dev-sdlc` first. This skill cites its sections by name and does not repeat them.

## Inputs

- **The pull request** (optional): its number or URL. The default is the open pull request of the current branch.
- **`list`** (optional): list the stale open pull requests and stop (Step 1). A run without a pull request, on a branch that has none, does the same.

## Preconditions

1. The pull request is open and its base is `develop`. Otherwise stop with `State: blocked` and name its state and base.
2. Its issues are the ones its description names on `Fixes` and `Relates to` lines, or else the ones `ak-dev-sdlc`, *Issue Gate* resolves. A pull request opened by automation skips Step 3.
3. Its head branch takes a push: `isCrossRepository` is false, or `maintainerCanModify` is true. Otherwise stop with `State: blocked` and `Needs human: the author merges develop into the fork`.
4. `git status --porcelain` prints nothing. Otherwise report `State: blocked` and list the files. This skill never stashes.
5. `gh auth status` succeeds. Otherwise report `State: blocked` with `Needs human: run gh auth login`.

## Steps

1. **Find the stale pull requests.** A pull request is stale when `mergeable` is `CONFLICTING`, or when `develop` has changed, since the merge base, a file the pull request changes. In `list` mode, find them and stop:

   ```bash
   gh pr list --state open --base develop --limit 1000 --json number,title,author,headRefOid,mergeable,files \
     --jq '.[] | {number, title, author: .author.login, head: .headRefOid, mergeable, files: [.files[].path]}'
   # per pull request: commits behind, the merge base date, and the files develop changed since then
   gh api repos/{owner}/{repo}/compare/<head>...develop --jq '{behind: .ahead_by, since: .merge_base_commit.commit.committer.date, files: [.files[].filename]}'
   ```

   `UNKNOWN` means GitHub has not computed `mergeable` yet: run the list again. Report a table of number, author, commits behind, merge base date, shared files and conflict, oldest merge base first.

2. **Check out and measure** the pull request:

   ```bash
   gh pr view <n> --json number,author,headRefName,isCrossRepository,maintainerCanModify,mergeable,body
   gh pr checks <n> --json name,bucket --jq '.[] | select(.bucket=="fail") | .name'
   git fetch origin develop
   gh pr checkout <n>
   BASE=$(git merge-base HEAD origin/develop)
   git rev-list --count HEAD..origin/develop    # 0: report "Reconcile: up to date", stop with Next: none
   comm -12 <(git diff --name-only "$BASE" origin/develop | sort) <(git diff --name-only "$BASE" HEAD | sort)    # the shared files
   ```

   When `author.login` is not the current user (`gh api user --jq .login`), say so: the push of `ak-dev-raise-pr` lands on the author's branch, and the author pulls before their next commit.

3. **Audit the issue.** Run the *Freshness Audit* of `ak-dev-implement-issue`, with these changes:
   - The window starts at the merge base (`git log -1 --format=%cI "$BASE"`), not at the issue's `createdAt`: the issue was checked when its work started.
   - The merge has not run yet, so `develop` is read at `origin/develop` (`git show origin/develop:<path>`), beside this pull request's diff (`git diff "$BASE" HEAD`).
   - This pull request is left out of the open pull requests the audit checks.
   - A stop "before writing code" is a stop before the merge.

4. **Merge `develop`.** Run `ak-dev-sdlc`, *Develop Sync*. Resolve each conflicted file (`git diff --name-only --diff-filter=U`) this way:
   1. Find why each side changed it. `git log --format='%h %s' "$BASE"..origin/develop -- <file>` names the pull requests that changed it on `develop` (a squash commit ends with `(#<m>)`); read each intent with `gh pr view <m> --json title,body --jq '.title, .body'`. `git log --format='%h %s' "$BASE"..HEAD -- <file>` and the issue give this pull request's intent.
   2. Keep both intents: the result does what the `develop` change does and what this pull request's change does. When `develop` renamed, moved or deleted the code this pull request edits, the edit moves with it.
   3. A lock file (`uv.lock`) takes the `develop` side and is regenerated with `uv lock` in its directory.
   4. When both intents cannot hold (`develop` removed what this pull request builds on, or both sides changed one behaviour in different ways), do not choose. Run `git merge --abort` and stop with `State: blocked`, the file, the two intents, and `Needs human: which intent wins`.
   5. Before the merge commit, `git grep -nE '^(<<<<<<<|>>>>>>>)' -- <the conflicted files>` prints nothing.

5. **Fix what `develop` breaks.** A merge without conflicts can still break the pull request: `develop` renamed or removed a name it uses, changed a signature or a default, or added an abstract method to a class it extends.
   - Grep this pull request's files (`git diff --name-only "$BASE" HEAD`) for each name that the incoming diff (`git diff "$BASE" origin/develop`) removes or renames.
   - Run the checks of rule 5 of `develop-sync.md` (`ak-dev-sdlc`), and the checks that failed in Step 2. A check that also fails on `develop` (`gh run list --branch develop --limit 5 --json workflowName,conclusion`) is not this pull request's: name it and leave it.
   - Fix each failure the merge caused, within what the issue asks. After three failed runs with the same cause, stop with `State: blocked` and include the output.
   - Commit the fixes with a Conventional Commits message that ends with the issue number, as in `fix(session): follow the renamed store API from develop (#492)`.

6. **Name the next collisions.** The open pull requests the audit found on the same files conflict with this one once either merges, and the second to merge needs this skill. List them in the report.

## Output

- The reports of the freshness audit and the develop sync, then:

  ```text
  Reconcile: PR #<n> by <author>, <n> commits behind since <merge base date>, <conflicting | merged cleanly>
  Conflicts: <file: how both intents were kept, comma separated; or none>
  Breakage fixed: <check or name: the fix; or none>
  Not this PR's: <checks that also fail on develop; or none>
  Next collisions: <#m, comma separated; or none>
  ```

- `ak-dev-raise-pr` puts this report under `Additional Notes` in the pull request description.
- `Writes:` a checkout of the pull request branch; one merge commit; commits of its own fixes. The audit's issue edits and follow-up issues are made by `ak-dev-create-issue`, on the requester's word. This skill does not push and does not edit the pull request: `ak-dev-raise-pr` does both. `list` mode writes nothing.
- The report ends with the handover block (`ak-dev-sdlc`, *Handover Block*), with `Stage: reconcile`.

## Next

`ak-dev-raise-pr` after a merge: it pushes, verifies the done items again against the new `develop`, and refreshes the description; `ak-dev-review-pr` follows it. The `Next` the audit names when it changed the issue. `none` when the pull request was up to date. In `list` mode, this skill on the pull request the requester picks.
