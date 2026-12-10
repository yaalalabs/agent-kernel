---
name: ak-dev-sdlc
description: >
  The software development life cycle (SDLC) for Open Agent Kernel: the flow from a GitHub issue to
  a merged pull request, and the rules every stage shares. Use this skill to find which stage an
  issue is in and which skill runs next, and load it whenever ak-dev-create-issue,
  ak-dev-write-spec, ak-dev-implement-issue, ak-dev-raise-pr, ak-dev-reconcile-pr or ak-dev-review-pr
  cites one of its sections.
license: Apache-2.0
metadata:
  author: yaalalabs
  category: developer
---

# The Development Flow: From Issue to Merged Pull Request

Every change to Open Agent Kernel (OAK) follows one flow, with one skill per stage. This skill holds the flow and the rules those skills share.

## The Flow

| Stage | Skill | Reads | Produces | Done when |
|---|---|---|---|---|
| 1 Issue | `ak-dev-create-issue` | the request, the code | a GitHub issue | the issue has Requirements and Definition of done |
| 2 Design | `ak-dev-write-spec` | the issue | `design.md` | its `Status` is `In review` or `Approved` |
| 3 Spec | `ak-dev-write-spec` | `design.md` | `spec.md` | the file exists |
| 4 Plan | `ak-dev-write-spec` | `spec.md` | `plan.md` | the file exists |
| 5 Code | `ak-dev-implement-issue` | the issue, the spec set | code, tests, docs, skills, changelog | every plan iteration is ticked |
| 6 Pull request | `ak-dev-raise-pr` | the branch | the PR, the issue update | the PR is open |
| 7 Review | `ak-dev-review-pr` | the PR, the issue, the spec set | one review | the review is posted |

Each stage report's handover block names the next skill; without one, `routing.md`, beside this file, finds an issue's stage, and a stale PR goes to `ak-dev-reconcile-pr`. Token rules: `token-use.md`.

## Issue Gate

Every PR needs an issue. The one exemption is a PR opened by automation (`author.is_bot` is true).

1. Resolve the issue in this order and stop at the first hit:
   1. a number the requester gave;
   2. every leading number in the branch name (`chore/881-882-review` names #881 and #882);
   3. the leading numbers of a `docs/specs/<n>-*/` folder the branch changes;
   4. a search: `gh issue list --state all --search "<3 to 6 keywords> in:title,body" --limit 10 --json number,title,state`.
2. An issue found by search counts only when it describes the same change. If it is closed, it is not reused: a new one is created and lists it under References.
3. None is found: run `ak-dev-create-issue`.
4. Read the issue with `gh issue view <n> --json number,title,state,body,labels,url`.
5. The body has no filled `R` item under `## Requirements`, or no filled `D` item under `## Definition of done`: run `ak-dev-create-issue` to complete it.
6. Several issues may share one branch and one spec folder. `<issue>` in a name is then their numbers in ascending order, joined by `-`, and every issue the name lists is read. The path is full, and review stops are on, when that holds for any of them. `Issue:` in the handover block lists them all (`#881, #882`). When two of them use the same ID, a reference carries the issue number (`#881 D1`).

## Paths and Branch

1. The path is the value of the issue's `Spec set:` line. `required` is the full path. `not required` is the short path, which skips stages 2 to 4.
2. A missing line, or one that still holds both values as the template wrote it, counts as `required` when any of these holds, and as `not required` otherwise: the change adds or changes a public surface (API, config key, CLI flag); it adds a component or adapter; it changes behaviour users notice; it crosses packages.
3. The branch is `<type>/<issue>-<slug>`: `feature` for a `feat` change, otherwise the Conventional Commits type, then a lowercase kebab-case slug of the issue title. An existing branch is a line of `git branch -a --format='%(refname:short)'` that matches `/([0-9]+-)*<n>-`, for any one issue number `<n>` (a local line and its `origin/` copy are one branch). The spec folder is the `docs/specs/*/` path that matches the same pattern, read on that branch, or on `origin/develop` without one. When there is no branch, the first stage that writes a file creates it, with `git fetch origin develop && git switch -c <branch> --no-track origin/develop`.

## Review Stops and Questions

1. Review stops are the value of the issue's `Review stops:` line, `none` or `each step`. A missing line, or one that still holds both values, means `none`. What the requester says in the session overrides the line for that session.
2. `none`: the flow runs from the issue to the PR, where a person reviews the documents and the code.
3. `each step`: the stage skill ends with `State: waiting-for-human` after each of `design.md`, `spec.md` and `plan.md`, and after each plan iteration. It continues on the requester's word; a person starting the next run is that word, except after `design.md`, which needs the approval of rule 4.
4. Only a person approves a design. `Status: Approved (YYYY-MM-DD)` is written on the requester's explicit word.
5. An issue item (`R`, `T` or `D`) is changed or dropped only on the requester's word: in either mode the skill stops with `State: blocked` and asks. A skill may add a `T` or `D` item it finds necessary; it adds the item to the issue in the same pass and names it in its report.
6. A question the skill can answer: with review stops off it takes its own recommendation, records it where a spec set exists as a `DD` or `SD` whose title ends with `(assumed)`, and the PR lists it. With review stops on it stays an open question for the requester.
7. A question the skill cannot answer (it changes an issue item, or no option is safe to assume) goes into the Open questions of `design.md`, or of the issue on the short path, and the state is `blocked`.

## Definition of Done and IDs

1. Items carry IDs: `R` (requirement), `T` (technical requirement) and `D` (done item) in the issue; `DD` (design decision) and `Q` (open question) in `design.md`; `SD` (implementation decision) in `spec.md`. The issue and spec templates show the format of each.
2. An ID is never renumbered or reused. A dropped item stays, struck through, with the reason: `- ~~**D3:** text~~ (dropped: reason)`.
3. Each done item is checkable by a command, a test or an observable result. Each `R` has at least one `D`.
4. The last done item is the `Standard items` line of the issue template. Each of its items is followed by what was done, or by `n/a (reason)`.
5. The definition of done has one text: the issue holds it, `design.md` holds an identical copy (tick marks aside) when a spec set exists, and the PR lists the same items with evidence.

## Develop Sync

1. It runs after `plan.md` is written, at the start of implementation, before raising the PR, and in `ak-dev-reconcile-pr`.
2. The procedure is in `develop-sync.md`, beside this file. Read it at a sync point and follow it in order.

## Consistency

1. A downstream change that alters an upstream fact updates the upstream artifact in the same pass.
2. `ak-dev-raise-pr` runs the consistency pass and `ak-dev-review-pr` repeats it. The pass checks these pairs and, for each mismatch, names the stale artifact and the edit to make:
   1. the issue's `R`, `T` and `D` items against the Requirements and Definition of done of `design.md`;
   2. `design.md` against `spec.md` (every requirement covered), `plan.md` (every `D` in exactly one iteration, or under After the pull request) and `docs/adr/` (each decision with an `ADR:` line has its record and index row);
   3. `spec.md` against the code (names, config keys, behaviours, tests);
   4. the docs and changelog fragments against the code;
   5. the PR title and description against the diff and the issue.
3. At merge all five agree.

## Writing Rules

These apply to everything a skill writes for people: the issue, the spec documents, the PR description, a review.

1. Plain beats short. A bullet is a complete sentence, or a label followed by one or by a plain list. A size limit is met by moving detail down a level, never by compressing the wording.
2. A file, class or setting is named with what it is on first mention, as in "`auth.py` (the login code)". Text inside `spec.md` and `plan.md` is exempt.
3. A rule that keeps being broken gets one bad and good example pair, at most one pair per rule.

## Git and GitHub Writes

1. Each stage skill lists its git and GitHub writes on the `Writes:` line of its `Output`, and makes no other. A skill that it starts (the gate starts `ak-dev-create-issue`) makes the writes of its own line, under the same rules.
2. In an interactive session the git rules of `AGENTS.md` hold: tell the person and get confirmation before each commit, merge commit included, and before creating or editing an issue. Asking for `ak-dev-raise-pr` is the request to push the branch and open its PR.
3. An automation harness that starts a stage skill authorises the writes on that line and nothing else. A session is interactive unless the prompt that started it says that it runs unattended.
4. No skill force-pushes, rebases pushed history, stashes, approves a PR, merges a PR, or commits on `develop`.

## Handover Block

1. The work is thorough. The report holds only what its reader must act on.
2. Every stage report ends with this block, in a fenced code block, with every field present:

   ```text
   Stage: <issue | design | spec | plan | code | pull-request | reconcile | review>
   Issue: <#n, or none>
   Branch: <branch, or none>
   Wrote: <paths or URLs, comma separated, or none>
   State: <done | waiting-for-human | blocked>
   Next: <skill name, or none>
   Needs human: <what the person must do, or none>
   ```

3. `State` is `done` when the stage finished, `waiting-for-human` when it reached a review stop and a person must review or approve, and `blocked` when it cannot continue without a decision or a fix. `Next` is the skill to run once `Needs human` is cleared.
