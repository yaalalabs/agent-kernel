# #881 and #882: One development flow from issue to merged PR, implementation spec

- **Issues:** #881, #882
- **Follows:** `design.md`, approved 2026-12-08
- **Readers:** the agent that implements it, then a maintainer spot-checking.

This spec turns `design.md` into exact file changes. It adds four skills under `.agents/skills/`, moves the spec
templates into files, rewrites parts of `ak-dev-write-spec` and `ak-dev-review-pr`, restructures the five issue
templates and the PR template, and updates the pages that describe the flow. No Python code changes.

Line numbers are those of commit `bd7375605`, the branch point. Text in code blocks is exact. Text in bullets is
normative: every clause must appear in the file, and the wording may be tightened to fit a word cap.

## Design

### File map

| Path | Action |
|---|---|
| `.agents/skills/ak-dev-sdlc/SKILL.md` | create |
| `.agents/skills/ak-dev-sdlc/develop-sync.md` | create |
| `.agents/skills/ak-dev-create-issue/SKILL.md` | create |
| `.agents/skills/ak-dev-implement-issue/SKILL.md` | create |
| `.agents/skills/ak-dev-raise-pr/SKILL.md` | create |
| `.agents/skills/ak-dev-write-spec/templates/design.md`, `spec.md`, `plan.md` | create |
| `.agents/skills/ak-dev-write-spec/SKILL.md` | modify |
| `.agents/skills/ak-dev-review-pr/SKILL.md` | modify |
| `.github/ISSUE_TEMPLATE/bug_report.md`, `documentation.md`, `feature_request.md`, `performance.md`, `task.md` | modify |
| `.github/pull_request_template.md` | modify |
| `AGENTS.md`, `CONTRIBUTING.md`, `DEVELOPER_GUIDE.md`, `docs/docs/agent-skills.md` | modify |
| `ak-py/README.md` | modify, one line (found by the docs sync of iteration 8) |
| `.agents/skills/ak-dev-code-quality/SKILL.md`, `.agents/skills/ak-dev-sync-changelog-from-branch/SKILL.md` | modify |
| the 12 `.agents/skills/ak-dev-new-*/SKILL.md` | modify, one line each |

No file is deleted. `.claude/skills` and `.github/skills` are symlinks to `.agents/skills`, so a new skill folder
needs no registration.

### Rules for the four new skill files

1. Frontmatter has exactly these keys, in this order, as the existing dev skills have them:

   ```yaml
   ---
   name: <folder name>
   description: >
     <text given below for each skill>
   license: Apache-2.0
   metadata:
     author: yaalalabs
     category: developer
   ---
   ```

2. One H1 title, then one or two sentences on what the skill is for, then the H2 sections named below, in the
   order given. H2 names are exact.
3. A stage skill (`ak-dev-create-issue`, `ak-dev-implement-issue`, `ak-dev-raise-pr`) has exactly these H2
   sections: `Inputs`, `Preconditions`, `Steps`, `Output`, `Next`. Its first sentence after the purpose is:
   "Load `ak-dev-sdlc` first. This skill cites its sections by name and does not repeat them."
4. A citation of a shared rule is written as: `ak-dev-sdlc`, *Section Name*.
5. `Preconditions` is a numbered list. Each item says what is checked and what the skill does when it fails
   (which state it reports and which skill it names).
6. `Output` has one line that starts with `Writes:` and lists every git and GitHub write the skill makes. It
   ends by saying that the report closes with the handover block (`ak-dev-sdlc`, *Handover Block*) and gives the
   `Stage` value the skill writes.
7. Each rule is stated once in the file. There is no "Common Pitfalls" section.
8. The product is "Open Agent Kernel" on first mention and "OAK" after (`AGENTS.md`, *Naming and brand*).
9. `wc -w SKILL.md` prints 1,500 or fewer for a stage skill and 1,700 or fewer for `ak-dev-sdlc`, and
   `wc -w develop-sync.md` prints 500 or fewer. When a draft is over, explanation is cut before rules. If the
   rules alone do not fit, stop and report: that is a design-level deviation (D1).
10. The phrase "no issue" is not used in any skill except for automation PRs, because D10 greps for it. Write
    "none is found" or "no linked issue".

### `ak-dev-sdlc` (new)

Description:

```text
The software development life cycle (SDLC) for Open Agent Kernel: the flow from a GitHub issue to a
merged pull request, and the rules every stage shares (issue gate, paths, review stops, definition of
done, develop sync, consistency, writing rules, git and GitHub writes, handover block). Use this skill
to find which stage an issue is in and which skill runs next, and load it whenever
ak-dev-create-issue, ak-dev-write-spec, ak-dev-implement-issue, ak-dev-raise-pr or ak-dev-review-pr
cites one of its sections.
```

H1: `# The Development Flow: From Issue to Merged Pull Request`

H2 sections, in order: `The Flow`, `Issue Gate`, `Paths and Branch`, `Review Stops and Questions`,
`Definition of Done and IDs`, `Develop Sync`, `Consistency`, `Writing Rules`, `Git and GitHub Writes`,
`Handover Block`.

The folder also holds `develop-sync.md`, the merge procedure. A stage skill reads it only at a sync point (SD17).
The item formats and the standard items line are not repeated in it: the templates hold them (SD19).

The rule text below is the text of the two files as written, with each H2 name shown in bold.

**The Flow**

| Stage | Skill | Reads | Produces | Done when |
|---|---|---|---|---|
| 1 Issue | `ak-dev-create-issue` | the request, the code | a GitHub issue | the issue has Requirements and Definition of done |
| 2 Design | `ak-dev-write-spec` | the issue | `design.md` | its `Status` is `In review` or `Approved` |
| 3 Spec | `ak-dev-write-spec` | `design.md` | `spec.md` | the file exists |
| 4 Plan | `ak-dev-write-spec` | `spec.md` | `plan.md` | the file exists |
| 5 Code | `ak-dev-implement-issue` | the issue, the spec set | code, tests, docs, skills, changelog | every plan iteration is ticked |
| 6 Pull request | `ak-dev-raise-pr` | the branch | the PR, the issue update | the PR is open |
| 7 Review | `ak-dev-review-pr` | the PR, the issue, the spec set | one review | the review is posted |

The first rule that matches names the stage. `<dir>` is `docs/specs/<issue>-*/`. Rules 2 to 5 apply on the full
path only and rule 6 on the short path only (Paths and Branch).

1. The issue gate resolves nothing, or an issue that `ak-dev-create-issue` must complete: stage 1.
2. `<dir>/design.md` is missing: stage 2.
3. `<dir>/spec.md` is missing: stage 3.
4. `<dir>/plan.md` is missing: stage 4.
5. The `Progress` list in `plan.md` has an unticked line: stage 5.
6. The branch does not exist, or has no commit ahead of `origin/develop`: stage 5.
7. `gh pr list --head <branch> --state open --json number` returns nothing: stage 6.
8. Otherwise: stage 7.

An issue closed by its merged PR is finished: no stage runs. With review stops on, a `design.md` that is not
`Approved` means `waiting-for-human`, not stage 3.

**Issue Gate**

Every PR needs an issue. The one exemption is a PR opened by automation (`author.is_bot` is true).

1. Resolve the issue in this order and stop at the first hit:
   1. a number the requester gave;
   2. every leading number in the branch name (`chore/881-882-review` names #881 and #882);
   3. the leading numbers of a `docs/specs/<n>-*/` folder the branch changes;
   4. a search: `gh issue list --state all --search "<3 to 6 keywords> in:title,body" --limit 10 --json
      number,title,state`.
2. An issue found by search counts only when it describes the same change. If it is closed, it is not reused: a new
   one is created and lists it under References.
3. None is found: run `ak-dev-create-issue`.
4. Read the issue with `gh issue view <n> --json number,title,state,body,labels,url`.
5. The body has no `## Requirements` heading or no `## Definition of done` heading: run `ak-dev-create-issue` to
   complete it.
6. Several issues may share one branch and one spec folder. Read each. `<issue>` in a name is then their numbers in
   ascending order, joined by `-`. The path is full, and review stops are on, when that holds for any of them.
   `Issue:` in the handover block lists them all (`#881, #882`).

**Paths and Branch**

1. The path is the value of the issue's `Spec set:` line. `required` is the full path. `not required` is the short
   path, which skips stages 2 to 4.
2. A missing line, or one that still holds both values as the template wrote it, counts as `required` when any of
   these holds, and as `not required` otherwise: the change adds or changes a public surface (API, config key, CLI
   flag); it adds a component or adapter; it changes behaviour users notice; it crosses packages.
3. The branch is `<type>/<issue>-<slug>`: `feature` for a `feat` change, otherwise the Conventional Commits type,
   then a lowercase kebab-case slug of the issue title. An existing branch is found with `git branch -a --list
   '*/<issue>-*'`. When there is none, the first stage that writes a file creates it, with `git fetch origin
   develop && git switch -c <branch> --no-track origin/develop`.

**Review Stops and Questions**

1. Review stops are the value of the issue's `Review stops:` line, `none` or `each step`. A missing line, or one
   that still holds both values, means `none`. What the requester says in the session overrides the line for that
   session.
2. `none`: the flow runs from the issue to the PR, where a person reviews the documents and the code.
3. `each step`: the stage skill ends with `State: waiting-for-human` after each of `design.md`, `spec.md` and
   `plan.md`, and after each plan iteration. It continues on the requester's word; a person starting the next run
   is that word.
4. Only a person approves a design. `Status: Approved (YYYY-MM-DD)` is written on the requester's explicit word.
5. An issue item (`R`, `T` or `D`) is changed or dropped only on the requester's word: in either mode the skill
   stops with `State: blocked` and asks. A skill may add a `T` or `D` item it finds necessary; it adds the item to
   the issue in the same pass and names it in its report.
6. A question the skill can answer: with review stops off it takes its own recommendation, records it where a spec
   set exists as a `DD` or `SD` whose title ends with `(assumed)`, and the PR lists it. With review stops on it
   stays an open question for the requester.
7. A question the skill cannot answer (it changes an issue item, or no option is safe to assume) goes into the Open
   questions of `design.md`, or of the issue on the short path, and the state is `blocked`.

**Definition of Done and IDs**

1. Items carry IDs: `R` (requirement), `T` (technical requirement) and `D` (done item) in the issue; `DD` (design
   decision) and `Q` (open question) in `design.md`; `SD` (implementation decision) in `spec.md`. The issue and
   spec templates show the format of each.
2. An ID is never renumbered or reused. A dropped item stays, struck through, with the reason: `- ~~**D3:** text~~
   (dropped: reason)`.
3. Each done item is checkable by a command, a test or an observable result. Each `R` has at least one `D`.
4. The last done item is the `Standard items` line of the issue template. Each of its items is followed by what was
   done, or by `n/a (reason)`.
5. The definition of done has one text: the issue holds it, `design.md` holds an identical copy when a spec set
   exists, and the PR lists the same items with evidence.

**Develop Sync**

1. It runs at three points: after `plan.md` is written; at the start of implementation; before the PR is raised.
2. The procedure is in `develop-sync.md`, beside this file. Read it at a sync point and follow it in order.

**Consistency**

1. A downstream change that alters an upstream fact updates the upstream artifact in the same pass.
2. `ak-dev-raise-pr` runs the consistency pass and `ak-dev-review-pr` repeats it. The pass checks these pairs and,
   for each mismatch, names the stale artifact and the edit to make:
   1. the issue's `R`, `T` and `D` items against the Requirements and Definition of done of `design.md`;
   2. `design.md` against `spec.md` (every requirement covered) and `plan.md` (every `D` in exactly one iteration);
   3. `spec.md` against the code (names, config keys, behaviours, tests);
   4. the docs and changelog fragments against the code;
   5. the PR title and description against the diff.
3. At merge all five agree.

**Writing Rules**

These apply to everything a skill writes for people: the issue, the spec documents, the PR description, a review.

1. Plain beats short. A bullet is a complete sentence, or a label followed by one or by a plain list. A size limit
   is met by moving detail down a level, never by compressing the wording.
2. A file, class or setting is named with what it is on first mention, as in "`auth.py` (the login code)".
   `spec.md` and `plan.md` are exempt.
3. A rule that keeps being broken gets one bad and good example pair, at most one pair per rule.

**Git and GitHub Writes**

1. Each stage skill lists its git and GitHub writes on the `Writes:` line of its `Output`, and makes no other.
2. In an interactive session the git rules of `AGENTS.md` hold: tell the person and get confirmation before each
   commit, merge commit included, and before creating or editing an issue. Asking for `ak-dev-raise-pr` is the
   request to push the branch and open its PR.
3. An automation harness that starts a stage skill authorises the writes on that line and nothing else. A session
   is interactive unless its harness says otherwise.
4. No skill force-pushes, rebases pushed history, stashes, approves a PR, merges a PR, or commits on `develop`.

**Handover Block**

1. The work is thorough. The report holds only what its reader must act on.
2. Every stage report ends with this block, in a fenced code block, with every field present:

   ```text
   Stage: <issue | design | spec | plan | code | pull-request | review>
   Issue: #<n>
   Branch: <branch, or none>
   Wrote: <paths or URLs, comma separated, or none>
   State: <done | waiting-for-human | blocked>
   Next: <skill name, or none>
   Needs human: <what the person must do, or none>
   ```

3. `State` is `done` when the stage finished, `waiting-for-human` when it reached a review stop and a person must
   review or approve, and `blocked` when it cannot continue without a decision or a fix. `Next` is the skill to run
   once `Needs human` is cleared.

**`develop-sync.md`** (the reference file: H1 `# Develop Sync`, no frontmatter)

The shared procedure for merging `develop` into a working branch, read from `ak-dev-sdlc`, *Develop Sync*. Follow
the rules in order.

1. Commands, in order:

   ```bash
   git fetch origin develop
   git rev-list --count HEAD..origin/develop    # 0: report the one line "Develop sync: up to date", go to rule 5
   git status --porcelain                       # any output: stop, State: blocked, list the files
   OLD_BASE=$(git merge-base HEAD origin/develop)
   git merge origin/develop                     # interactive session: ask first, it makes a merge commit
   git diff --name-only "$OLD_BASE" origin/develop    # the incoming files
   git diff --name-only origin/develop HEAD           # the files the branch changed
   ```

2. Resolve a merge conflict when both sides' intent is clear. Otherwise run `git merge --abort`, report the
   conflicting files, and stop with `State: blocked`.
3. The impact set is the incoming files that are also (a) cited or planned in `design.md`, `spec.md` or `plan.md`,
   or (b) changed by the branch; plus (c) files added on `develop` in a directory whose contents the spec set lists
   (`git diff --name-only --diff-filter=A "$OLD_BASE" origin/develop -- <that directory>`).
4. Re-read each file in the impact set and class it:

   | Class | Meaning | Action |
   |---|---|---|
   | citation | only line numbers moved | fix the citation |
   | implementation | a name, path, signature or default changed | update `spec.md`, `plan.md` or code; list it in the report |
   | design | an `R`, `T`, `DD` or `D` no longer holds, or `develop` already delivers it | update `design.md` and set `Status: In review`; a change to an issue item (`R`, `T` or `D`) is written there as an open question and is not made. Report it. Stop with `State: waiting-for-human` when review stops are on, and with `State: blocked` whenever an issue item is affected |

5. Before a PR, also run `cd ak-py && uv run pytest tests/<pkg>` for each `ak-py/src/agentkernel/<pkg>/` the branch
   changed, and `make lint-check-all` when the branch changes `ak-py/` or `examples/`. A branch that changes
   neither runs neither.
6. The report goes into the stage report and, before a PR, into the PR description. After a merge it has the first
   four lines below, where `Files hit` is the impact set. Before a PR the `Checks` line follows, also after the
   one-line report of rule 1:

   ```text
   Develop sync: <old base>..<new origin/develop>, <n> commits
   Files hit: <paths, or none>
   Edits: <document or code path: what changed; or none>
   Needs a decision: <items, or none>
   Checks: <each command of rule 5 and its result, or none needed>
   ```

   A run that stops says why and lists the files instead.

### `ak-dev-create-issue` (new)

Description:

```text
Capture the requirements for a change and create or complete its GitHub issue in the standard
structure: summary, problem, numbered requirements, design and technical requirements, and a
checkable definition of done. Use this skill when a developer describes a feature, bug, task or
improvement that has no GitHub issue yet, when another flow skill finds none for the work, or when an
existing issue lacks requirements or a definition of done.
```

H1: `# Create or Complete a GitHub Issue`

**Inputs:** the request (words, notes, an error, a link); optionally an issue number to complete; optionally
the kind.

**Preconditions**

1. `gh auth status` succeeds. Otherwise `State: blocked`, `Needs human: run gh auth login`.
2. The repository resolves from the `origin` remote.

**Steps**

1. Search for an existing issue with the search of `ak-dev-sdlc`, *Issue Gate*. An open hit switches the skill to
   complete mode on that issue.
2. Pick the kind, then read its template from `.github/ISSUE_TEMPLATE/` at run time. The front matter gives the
   title prefix, the labels and the assignees. The body gives the sections and their order. The skill holds no
   copy of the structure.

   | Kind | When | Template | Issue type |
   |---|---|---|---|
   | Bug | existing behaviour is wrong | `bug_report.md` | `Bug` |
   | Performance | behaviour is right but too slow or too heavy | `performance.md` | `Task` |
   | Documentation | only documentation changes | `documentation.md` | `Task` |
   | Feature | users get a new capability | `feature_request.md` | `Feature` |
   | Task | everything else (refactor, tooling, skills, chores) | `task.md` | `Task` |

3. Evidence pass: read the code the request touches and record `path:line` for each fact in Problem.
4. Fill every section in point form:
   - `Summary`: what and why, three sentences at most.
   - `Problem`: evidence, plus the kind-specific sub-sections of the template.
   - `Requirements`: one testable point per item, written as what must be true for the user or caller.
   - `Design and technical requirements`: the `Spec set:` line and the `Review stops:` line edited to one value
     each (`ak-dev-sdlc`, *Paths and Branch*, *Review Stops and Questions*), then constraints on the solution.
   - `Definition of done`: per `ak-dev-sdlc`, *Definition of Done and IDs*.
   - `Out of scope`, `Open questions`, `References`. A section with nothing to say holds "None.".
5. Ask the requester one batch of questions at most, only for what neither the request nor the code answers.
   With no person present, each unanswered point goes under `Open questions`.
6. Write the body to a file from `mktemp`. In an interactive session show the draft and create on the
   requester's word. Create with:

   ```bash
   gh issue create --title "<prefix><title>" --body-file <file> --type <type> --label <label> --assignee <login>
   ```

   - The title is the template prefix followed by one line that states the outcome, with no final period.
   - `--label` is passed once per template label that exists in `gh label list --limit 200 --json name`. A
     label that does not exist is skipped and named in the report.
   - `--assignee` is passed once per assignee in the template front matter.
   - When `--type` is rejected (issue types are not set up for the repository), create without it and say so in
     the report.
7. Complete mode: map the existing text into the sections, add what is missing, and update with
   `gh issue edit <n> --body-file <file>`, adding `--type <type>` when the type is unset. When the issue's
   author is not the current user (`gh api user --jq .login`), the original body is kept at the end:

   ```markdown
   <details><summary>Original description</summary>

   <the original body, unchanged>

   </details>
   ```

**Output:** the issue number and URL, the path (`full` or `short`), the review-stop setting, skipped labels.
`Writes: one issue created or edited.` `Stage: issue`.

**Next:** `ak-dev-write-spec` on the full path, `ak-dev-implement-issue` on the short path.

### Issue templates

The front matter of each template is unchanged. Each body becomes the common body below, with the per-template
differences that follow.

```markdown
## Summary
<!-- What and why, three sentences at most. -->

## Problem
<!-- Point form. Evidence: path:line, error text, links. -->

## Requirements
<!-- What must be true for the user or caller. One testable point each. -->
- **R1:**

## Design and technical requirements
<!-- Constraints on the solution: areas touched, config, compatibility, performance, security, a known design direction. -->
Spec set: required | not required (reason)
Review stops: none | each step
- **T1:**

## Definition of done
<!-- Each item is checkable by a command, a test or an observable result. Every requirement has at least one. -->
- [ ] **D1:**
- [ ] **Standard items:** tests; `make lint-check-all`; docs; dev skills; bundled skills; changelog; example; migration note

## Out of scope

## Open questions

## References
<!-- Related issues. The spec folder and pull requests are added as they appear. -->
```

| Template | Difference from the common body |
|---|---|
| `bug_report.md` | Under `## Problem`, these H3 sub-sections replace the comment: `### Steps to reproduce` (the numbered list at `:13-15`), `### Expected behaviour`, `### Actual behaviour`, `### Environment` (the four bullets at `:24-27`), `### Screenshots or logs`. |
| `performance.md` | Under `## Problem`: `### Current metrics` (the four bullets at `:13-16`), `### Expected performance`, `### Reproduction steps`, `### Environment` (the four bullets at `:25-28`), `### Profiling data`. The comment under `## Design and technical requirements` ends with "Include a suggested optimization if you have one." |
| `feature_request.md` | Under `## Problem`: `### Use case` after the comment. Under `## Design and technical requirements`: `### Proposed solution` and `### Alternatives considered` after the `T1` line. |
| `documentation.md` | Under `## Problem`: `### Location` after the comment. The `Spec set` line reads `Spec set: not required (documentation only)`. |
| `task.md` | None. |

### Issues #881 and #882 (rewritten with `ak-dev-create-issue`)

Both issues were opened by another maintainer and have no label and no issue type (checked 2026-12-08). The skill
runs on each in complete mode with the `task.md` template and issue type `Task`, and keeps the original body
under "Original description". The `task` label does not exist and is skipped (SD3). IDs are unique across the two
issues (SD15).

| | #882 | #881 |
|---|---|---|
| Title | `[TASK] One development flow from issue to pull request, carried by the dev skills` | unchanged |
| `Spec set` | `required` | `required` |
| `Review stops` | the draft says `none`; the requester sets it when the draft is shown | the same |
| Requirements | R1 to R7 | R8 to R11 |
| Technical requirements | T1 to T3 | T4 |
| Done items | D1, D2, D5, D6, D7, D9, D10, D11 | D3, D4, D8 |
| Out of scope | the seven Non-goals of `design.md` | "Approving or merging PRs" |
| References | #881, `docs/specs/881-882-sdlc-skill-flow/` | #882, the same folder |

The done items are copied from `design.md` word for word. Each issue ends its list with the standard items line
of `design.md`. `Summary` and `Problem` are drawn from the summary and Motivation of `design.md`. `Open questions`
is "None.". The requirement texts are:

- **R1:** Any issue can be taken through one flow (issue, design, spec, plan, code, pull request, review), and one
  skill says which stage an issue is in and which skill runs next.
- **R2:** No change is implemented without a GitHub issue. A skill creates the issue, or completes one that lacks
  requirements or a definition of done, in one fixed structure.
- **R3:** The spec skill writes from the issue. `design.md` holds the design decisions and the definition of done,
  and each document is written for its named readers: the person who approves and the agent that implements.
- **R4:** One skill implements an issue, from its plan or, when no spec set is needed, from its requirements.
- **R5:** One skill raises the pull request, after it has verified every done item with evidence.
- **R6:** `develop` is merged after the plan is written and before the pull request is raised, and the documents
  and the code are updated when the merge affects them.
- **R7:** At merge, the issue, the pull request description, the spec documents, the docs and the code agree.
- **R8:** The review reads the linked issue and checks its requirements and its definition of done.
- **R9:** The review checks that the issue, the pull request description, the spec documents, the docs and the
  code agree.
- **R10:** The gaps `G1` to `G11` listed in `research/review-gaps.md` are closed in the skill.
- **R11:** A review comment is understood by a reader who has not read the spec or the rest of the review, and it
  is not made longer to get there.
- **T1:** The skills stay short enough to automate: each new stage skill is 1,500 words at most and the shared
  skill 1,700, `ak-dev-write-spec` stays at or under 4,216 words, and every stage skill has the same five parts
  and ends with the handover block.
- **T2:** No skill widens git authority: commits are confirmed, nothing is force-pushed, rebased or stashed, and
  no pull request is approved or merged.
- **T3:** The flow runs from the issue to the pull request without stopping, unless the requester opts in to
  review stops.
- **T4:** `ak-dev-review-pr` stays at or under 3,794 words and still posts one review with `event: COMMENT`.

After both issues are updated, each Requirements area of `design.md` gains one line under its heading (SD16):

| Area of `design.md` | Line |
|---|---|
| Shared rules | `Covers: R1, R6, R7, T1, T2, T3.` |
| Issue | `Covers: R2.` |
| Spec set | `Covers: R3, T1.` |
| Implementation | `Covers: R4.` |
| Pull request | `Covers: R5, R6.` |
| Review | `Covers: R8, R9, R10, R11, T4.` |
| Surfaces that describe the flow | `Covers: R7.` |

### `ak-dev-write-spec` (updated) and its templates

The skill keeps its file and its three stages. The changes, by section of today's file:

| Today | Change |
|---|---|
| Frontmatter description (`:3-12`) | Replace with the description below. |
| Intro and stage table (`:21-33`) | Keep the table. "Written when" becomes: `design.md` first; `spec.md` after `design.md` (after its approval when review stops are on); `plan.md` after `spec.md`. Delete the "Do not skip ahead" paragraph (`:29`). Add: "Load `ak-dev-sdlc` first. This skill cites its sections by name and does not repeat them." |
| (new) `## Readers` | Add after the intro: the readers table of `design.md`, *Spec set*, with its five columns. |
| `## Inputs` (`:75-78`) | Replace. The issue is the source: run `ak-dev-sdlc`, *Issue Gate*, then read the issue. The output directory is `docs/specs/<issue>-<slug>/`, or `docs/specs/<n1>-<n2>-<slug>/` for two issues. Requirements cite `R` and `T` IDs. An issue item that the design does not cover is named under Non-goals, never dropped silently. |
| (new) `## Preconditions` | Add after Inputs: (1) the issue gate passed; (2) the branch is not `develop` (`ak-dev-sdlc`, *Paths and Branch*); (3) the path is full: on the short path stop with `Next: ak-dev-implement-issue`. |
| `## Which Stage Are You In?` (`:35-45`) | Keep the routing by what exists. Replace `:45` with: with review stops off, continue to the next stage in the same run; with review stops on, stop after each document (`ak-dev-sdlc`, *Review Stops and Questions*). |
| `## Why These Documents Are Held to a High Bar` (`:47-52`) | Keep. |
| `## Optional: research/` (`:54-73`) | Keep every rule; tighten to about 250 words. |
| `## Stage 1` (`:82-135`) | Rewrite as specified below. |
| `## Stage 2` (`:139-255`) | Step 3 (`:167-177`) moves to Stage 1. The template (`:183-229`) moves to `templates/spec.md`. The rest as specified below. |
| `## Stage 3` (`:259-294`) | The template (`:263-291`) moves to `templates/plan.md`. The rest as specified below. |
| (new) `## After plan.md` | Add: commit the documents, because the sync needs a clean tree; run `ak-dev-sdlc`, *Develop Sync*; then edit the issue once: add the spec folder under References, and apply any item change the requester agreed to. |
| `## PR Guidance` (`:298-308`) | Delete. Its rules move to `ak-dev-raise-pr`. |
| `## Output Expectations` (`:310-320`) | Rename to `## Output`. Keep items 1 to 4. Replace item 5 and `:320` with: the line `Writes: files under docs/specs/; commits of them; one merge commit; one issue edit.`; the report ends with the handover block; `Stage` is `design`, `spec` or `plan`. |
| (new) `## Next` | With review stops on: the same skill for the next document, after the requester's word. After `plan.md`: `ak-dev-implement-issue`. |
| `## Common Pitfalls` (`:322-339`) | Delete (SD7). |

Description:

```text
Write the spec documents for a planned Open Agent Kernel change under
docs/specs/<issue-number>-<short-title>/ from its GitHub issue, in three ordered stages: a design
spec (design.md) with the design decisions and the definition of done, then an implementation spec
(spec.md) written for the agent that implements it, then an implementation plan (plan.md) with a
progress list, plus an optional research/ subfolder holding the supporting research behind the
design. Use this skill when asked to write or update a design, spec, plan, or research notes for a
feature, refactor, or fix before it is implemented, e.g. "write a design spec for issue #492" or
"spec out the shared driver extraction".
```

**Stage 1 rules** (the Prepare steps at `:86-90` stay):

1. Start from `templates/design.md`. Remove a template's HTML comments from the written document; this holds for
   all three templates.
2. `Status` is `In review` when the stage ends. `Draft` is only for a document saved unfinished. `Approved`
   follows `ak-dev-sdlc`, *Review Stops and Questions*.
3. Motivation links to the issue's Problem and adds only code evidence found during design, each with `path:line`.
4. Design decisions are made here. The decision checklist of today's Stage 2 Step 3 (`:167-177`: coupling
   direction, config-driven, adapter conventions, pluggable by default, config reuse before new fields, classes
   not scripts, unifying divergent copies) moves here unchanged in content.
5. One design decision is recorded for each choice a reviewer could have made differently, in the template's
   form. `Why` is written only when `Chosen` and `Rejected` do not already say it.
6. Requirements keep today's rules (`:126-131`: pluggability, configuration reuse, components are classes, one
   diagram at most, complete but concise, testable).
7. Definition of done is the issue's checklist copied as it is, IDs kept, the standard items line last.
8. Each open question carries a recommendation. An answered question becomes a design decision and leaves the
   section, which then reads "None.". `Approved` needs zero open questions.
9. Length: the target is 300 lines. Detail moves to `spec.md` or `research/` first. A design that is still
   longer adds `- **Length:** <reason>` to its header.
10. The writing rules of `ak-dev-sdlc` apply.

**Stage 2 rules** (Steps 1, 2, 5 and 6 at `:143-165` and `:233-255` stay, tightened):

1. Start from `templates/spec.md`.
2. The implementer chooses nothing: every path, name, signature, default, error message and test name is given.
   "TBD", "etc." and "or similar" do not appear.
3. Only implementation-level decisions are made here, in a Step 3 renamed "Make the Implementation Decisions",
   each recorded as `SD<n>` in the `Chosen`, `Rejected`, `Why` form. A design-level decision found now goes back to `design.md` as in the `design` row of
   `ak-dev-sdlc`, *Develop Sync*.
4. The Done map lists every `D` with the test, command or check that proves it.
5. The spec does not restate rationale that `design.md` holds.

**Stage 3 rules:**

1. Start from `templates/plan.md`.
2. `Progress` has one line per iteration. A line is ticked when that iteration's Verify passes.
3. Each iteration has `Goal`, `Files`, `Steps`, `Closes` and `Verify`. `Closes` names the `D` items the
   iteration completes. Every `D` appears in exactly one iteration.
4. Today's rules stay: an iteration leaves the branch working; every spec component is in exactly one iteration;
   the Tests iteration and the "Sync docs, skills and changelog" iteration are never omitted (`:293-294`).

**`templates/design.md`**

```markdown
# #<issue-number>: <one-line summary of the change>

- **Issues:** #<issue-number>
- **Status:** In review
- **Readers:** the maintainer who approves it, then the agent that writes `spec.md` from it.
<!-- Add "- **Length:** <reason>" only when the document passes 300 lines. -->

<Two or three sentences: what changes, where, and the one-sentence design idea.>

<!-- One Mermaid diagram, only when it clarifies how the parts relate. -->

## Motivation

- <Link to the issue's Problem. Add only code evidence found during design, each with `path:line`.>

## Design decisions

<!-- One per choice a reviewer could have made differently.
Bad:  We will use a factory because it is more flexible.
Good: **DD2: Backends are selected by a factory.** Chosen: `StoreFactory.create(type)`.
      Rejected: an `if/else` in the runner (the core would name backends). -->
- **DD1: <the decision in one sentence>.**
  - Chosen: <what was chosen>.
  - Rejected: <the option> (<why not>).
  - Why: <the reason, when the two lines above do not already say it>.

## Requirements

### <Area or component>

- <Requirement, concrete enough to test> (R1, T2)
  - <Sub-requirement, constraint or value>

## Definition of done

<!-- The issue's checklist, copied as it is.
Bad:  The store handles connection failures robustly.
Good: The store retries 3 times with a 2-second delay and re-raises the last error;
      `uv run pytest tests/core/test_store.py -k retry` passes. -->
- [ ] **D1:** <checkable by a command, a test or an observable result>
- [ ] **Standard items:** tests; `make lint-check-all`; docs; dev skills; bundled skills; changelog; example; migration note

## Non-goals

- <What this change deliberately does not do>

## Open questions

<!-- "None." when every question is answered. An answered question becomes a design decision. -->
- **Q1: <the question>.**
  - Recommended: <the answer the author would pick, and why>.
```

**`templates/spec.md`**

```markdown
# #<issue-number>: <one-line summary>, implementation spec

- **Issues:** #<issue-number>
- **Follows:** `design.md`, approved <date>
- **Readers:** the agent that implements it, then a maintainer spot-checking.
<!-- With review stops off and no approval yet, the second line reads: `design.md`, in review -->

<Lead paragraph: what changes, where, and the one-sentence design idea.>

## Design

### <One subsection per new or changed component>

<!-- Bad:  Add a retry helper somewhere in core.
Good: Create `ak-py/src/agentkernel/core/util/retry.py` with
      `class Retry: def __init__(self, attempts: int = 3, delay_s: float = 2.0)`. -->
<Directory layout for new packages. Interface sketches as code blocks: signatures and one-line comments, not
full implementations. For each pluggable component: the ABC, the factory branch and built-in names, the
dotted-path bring-your-own branch, and the contract test the backends subclass. Governing rules as numbered
rules. Every component named here is a class; module-level functions are listed separately with a one-line
justification each.>

### Consumer changes

<Per consumer: what is deleted, what changes, what is verified unchanged.>

### Config changes

<Exact class and field changes. Which existing models are reused whole or subclassed, and which
already-configured components implicitly enable the feature. For every new field: the reason it cannot be
derived from existing config, its default, and its description. What happens to YAML files and AK_* env vars
written before the change. "No config changes" is a valid body when true.>

### Behavioural changes

<Numbered, exhaustive, each marked intentional with its justification. Then **Non-changes**: data layouts,
public exports and signatures that stay fixed.>

## Implementation decisions

- **SD1: <the decision in one sentence>.**
  - Chosen: <what was chosen>.
  - Rejected: <the option> (<why not>).

## Error handling

<Failure modes and what surfaces where: connection failures, missing config, missing optional dependencies.>

## Testing

<New test files and what they assert; existing test files with the exact patch targets and assertions that
change; the command to run the suite.>

## Done map

| Done item | Proved by |
|---|---|
| D1 | <test name, command or check> |
```

**`templates/plan.md`**

```markdown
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
```

Word budget for `SKILL.md` (today 4,216, cap 4,216): the three templates leave (about 560 words), `PR Guidance`
leaves (172), `Common Pitfalls` leaves (325), `research/` loses about 130. The additions (Readers, Inputs,
Preconditions, the Stage rules above, After plan.md, Next) take about 900.

### `ak-dev-implement-issue` (new)

Description:

```text
Implement a GitHub issue on its branch: follow the plan iteration by iteration when a spec set
exists, or work from the issue's requirements when it does not, verify each step, then run the
end-of-branch docs, skills and changelog syncs. Use this skill when asked to implement, build or fix
an issue, or to continue one, e.g. "implement #492" or "continue iteration 3 of #603".
```

H1: `# Implement an Issue`

**Inputs:** the issue number, or enough for the issue gate to resolve it; optionally the iteration to start from.

**Preconditions**

1. `ak-dev-sdlc`, *Issue Gate* passes.
2. Full path: `design.md`, `spec.md` and `plan.md` exist. Otherwise stop with `Next: ak-dev-write-spec`.
3. Full path with review stops on: `design.md` has `Status: Approved`. Otherwise `State: waiting-for-human`.
4. The current branch is the issue's branch. On `develop`, create the branch (`ak-dev-sdlc`, *Paths and Branch*).
5. The working tree has no uncommitted change that belongs to other work. Otherwise `State: blocked`, listing
   the files. The skill never stashes.

**Steps**

1. Run `ak-dev-sdlc`, *Develop Sync*.
2. Load `ak-dev-architecture`, `ak-dev-code-quality` and `ak-dev-testing-conventions`, and the `ak-dev-new-*`
   skill of each area touched, chosen with the path table in `ak-dev-review-pr`, Step 2.
3. Full path. For the first unticked line of `Progress` in `plan.md`:
   1. Read the spec sections the iteration cites.
   2. Implement the iteration.
   3. Run its `Verify`. On failure, fix and run again. After three failed runs with the same cause, stop with
      `State: blocked` and the output.
   4. Tick the line (`- [x]`).
   5. Commit the iteration, the tick included, with a Conventional Commits message that ends with the issue
      number, as in `feat(scope): what the iteration delivers (#492)`.
   6. With review stops on (`ak-dev-sdlc`, *Review Stops and Questions*), stop with `State: waiting-for-human`.
      Otherwise take the next line.
4. The Tests iteration runs the full suite (`cd ak-py && uv run pytest`) and `make lint-check-all`. The other
   iterations run only their own `Verify`.
5. Short path. Implement from the issue: one step per `R`, within each `T`, with tests by
   `ak-dev-testing-conventions`. Then run `make lint-check-all` when the branch changes `ak-py/` or `examples/`.
6. Review findings. When the branch has an open PR whose review has open findings, they are the work. Read the
   review and its inline comments (`gh api repos/{owner}/{repo}/pulls/<n>/reviews` and `.../pulls/<n>/comments`),
   fix each finding, run the checks of the code it touches, and commit with a message in the form of step 3. A
   finding that is wrong is not fixed: the report says why, for the requester to answer on the PR.
7. A deviation from `spec.md` that is implementation level is written into `spec.md` (and `plan.md`) in the same
   commit and listed in the report. A design-level one follows the `design` row of `ak-dev-sdlc`, *Develop Sync*.
8. End of branch (the last plan iteration on the full path): run `ak-dev-sync-docs-from-branch`,
   `ak-dev-sync-skills-from-branch` and `ak-dev-sync-changelog-from-branch`. On the short path the one commit
   follows them, with a message in the form of step 3.
9. Self-check each `D` with the check in the spec's Done map, or with the item's own command on the short path.

**Output:** the iterations completed, the deviations, a table of each `D` with pass or fail.
`Writes: one commit per plan iteration, or one on the short path; one commit per round of review fixes; one merge commit; an edit of the issue only to add a T, a D or an open question.`
`Stage: code`. The skill does not push and does not open a PR.

**Next:** `ak-dev-raise-pr` when every `D` passes; otherwise this skill again.

### `ak-dev-raise-pr` (new) and the PR template

Description:

```text
Raise the pull request for a finished branch: merge develop and re-check the work against it, verify
every definition-of-done item with evidence, bring the issue, the spec documents and the docs in line
with what was built, then push and open the PR against develop with a complete description. Use this
skill when asked to raise, open or create the pull request for a branch or an issue, or to refresh a
pull request after review fixes.
```

H1: `# Raise a Pull Request`

**Inputs:** the issue number or the branch (default: the current branch); optionally `partial`, for a PR that
does not complete the issue (a spec-only PR, or one phase). `partial` is assumed on the full path when `plan.md`
is missing or its `Progress` list has an unticked line.

**Preconditions**

1. `ak-dev-sdlc`, *Issue Gate* passes.
2. The branch is not `develop` and has at least one commit ahead of `origin/develop`. Otherwise stop with
   `Next: ak-dev-implement-issue`.
3. `git status --porcelain` prints nothing. Otherwise `State: blocked`, listing the files.
4. `gh auth status` succeeds.

**Steps**

1. Run `ak-dev-sdlc`, *Develop Sync*. Keep its report.
2. Verify the definition of done. For each `D`, run or read its check and record the evidence: a test name and
   its result, a command and its exit status, or a file path. A `partial` PR checks only the `D` items that
   its ticked plan iterations name under `Closes`. A spec-only PR has none.
3. A `D` with no evidence stops the skill with `Next: ak-dev-implement-issue`. It is deferred only on the
   requester's word (`ak-dev-sdlc`, *Review Stops and Questions*): create a follow-up issue with
   `ak-dev-create-issue`, and mark the item in the issue as `(deferred to #<m>)`.
4. Run the consistency pass (`ak-dev-sdlc`, *Consistency*) and fix each stale artifact, a missing changelog
   fragment included (`ak-dev-sync-changelog-from-branch`). In the issue, tick the done items that passed.
5. Commit the changes of steps 1 to 4.
6. Write the title: Conventional Commits, `type(scope): description`, with `!` for a breaking change. A
   spec-only PR is titled `docs: add <documents> for #<n> <short title>`, where `<documents>` names what it adds:
   `design spec`, `implementation spec`, `plan`.
7. Write the body to a file from `mktemp`, by filling `.github/pull_request_template.md`, read at run time:
   - `Related Issues`: `Fixes #<n>` only when this PR completes every `D`; otherwise `Relates to #<n>`. The
     unused line is removed.
   - `Definition of Done`: each done item, ticked when verified and followed by "Evidence:" and its evidence.
     In a `partial` PR the items not checked stay unticked and say "not in this pull request".
   - `Deviations from the Issue or Spec`: each deviation, and each design decision marked `(assumed)`; or "None".
   - `Additional Notes`: the develop sync report.
   - A checklist or testing item that does not apply says so; it is not left unticked without a word.
   - A spec-only PR ticks "Documentation update" and says that the implementation follows in a later PR. A
     `research/` folder ships with the `design.md` it backs.
8. Changelog label: when the branch adds no fragment under `changelog.d/` and the title type is `feat`, `fix`,
   `perf`, `refactor`, `build` or `chore`, the Changelog Check fails until a maintainer adds the `no-changelog`
   label: the skill asks for it under `Needs human`. (A fragment that is missing is written in step 4, so that
   step 5 commits it.)
9. Push with `git push -u origin <branch>`. A rejected push stops the skill with `State: blocked`; it never forces.
10. When `gh pr list --head <branch> --state open --json number` returns a PR, refresh it with
    `gh pr edit <number> --title "<title>" --body-file <file>`. Otherwise create it with
    `gh pr create --base develop --head <branch> --title "<title>" --body-file <file>`.
11. Add the PR URL under References in the issue.

After the steps the skill says that it can be run again after review fixes: it syncs again and refreshes the
done list and the body.

**Output:** the PR URL, the done items with their evidence, the deviations.
`Writes: one merge commit; commits of its own fixes; a push of the branch; one PR created or edited; edits of the issue.`
`Stage: pull-request`. The skill never approves or merges.

**Next:** `ak-dev-review-pr`.

**`.github/pull_request_template.md`**

1. The comment at `:22` becomes:
   `<!-- Every PR needs an issue. Keep "Fixes" only when this PR completes the issue's definition of done; otherwise keep "Relates to". -->`
2. This block is inserted after the `## Changes Made` list (after `:32`), before `## Testing`:

   ```markdown
   ## Definition of Done
   <!-- Copy the done items from the issue. Tick each one and give its evidence (a test, a command or a file). -->

   - [ ] **D1:**

   ## Deviations from the Issue or Spec
   <!-- List each deviation, and each design decision marked "(assumed)". Write "None" when there are none. -->

   ```

### `ak-dev-review-pr` (updated)

The skill keeps its `## Step N` headings as its steps. The changes, by section of today's file:

| Today | Change |
|---|---|
| Frontmatter description (`:3-11`) | Replace with the description below. |
| Scope sentence (`:22`) | Replace with: "This skill reviews any pull request, the author's own included. It is not for uncommitted working-tree changes." Add: "Load `ak-dev-sdlc` for the sections this skill cites." |
| `## Inputs` (`:28-33`) | Keep. Move its last line into a new `## Preconditions`: (1) a PR identifier resolves, otherwise stop and ask; (2) `gh auth status` succeeds. |
| Step 1 (`:35-65`) | Change as specified below. |
| Step 2 (`:67-92`) | The docs row (`:87`) is cut to: "`ak-dev-sync-docs-from-branch`: use its docs-surface map, the React landing and features pages included". The path table gains four rows (SD20). |
| Step 3 (`:94-121`) | Change as specified below. |
| Step 4 (`:123-186`) | Dimensions 1 to 6 keep their numbers. Additions to 2 and 3, cuts in 5, and new dimensions 7, 8 and 9, as specified below. |
| Step 5 (`:188-196`) | Add the three checks specified below. |
| Step 6 (`:198-200`) | Add the re-review rules specified below. |
| Step 7 (`:202-237`) | Replace the comment rules, the severity definitions and the summary rule as specified below. |
| `## Output Expectations` (`:239-248`) | Rename to `## Output`. Keep items 1 to 6; item 3 adds the status of earlier findings. The CI status belongs here and not in the posted review. Add the line `Writes: one review.` End with the handover block; `Stage: review`. |
| (new) `## Next` | `ak-dev-implement-issue` when a finding is open; otherwise `none`. |
| `## Common Pitfalls` (`:250-269`) | Delete (SD7). |

Description:

```text
Review a GitHub pull request against its linked issue (requirements and definition of done), its
spec documents, and Open Agent Kernel's architecture, code quality, testing and security rules, check
that the issue, the PR description, the docs and the code agree, then post the findings to the PR as
one review with short, plainly worded comments. When the PR contains spec documents (design.md,
spec.md, or plan.md under docs/specs/), they are reviewed first, each at its own stage's altitude,
and any implementation is checked against them. Use this skill when given a PR number or URL to
review, e.g. "review PR 342" or "run a review on
https://github.com/yaalalabs/agent-kernel/pull/342".
```

**Step 1**

1. The metadata call becomes:
   `gh pr view <N> --json number,title,body,author,baseRefName,headRefName,headRefOid,state,isDraft,additions,deletions,changedFiles,closingIssuesReferences,url`
2. The file list comes from `gh api repos/{owner}/{repo}/pulls/<N>/files --paginate --jq '.[].filename'`. The
   `files` field of `gh pr view` stops at 100 and is not used.
3. Earlier reviews are fetched with `gh api repos/{owner}/{repo}/pulls/<N>/reviews --paginate`.
4. The linked issues are the numbers in `closingIssuesReferences` plus each `#<n>` in the PR body that follows
   `Fixes`, `Closes`, `Resolves`, `Relates to` or `Related to` (any case). Each is read with
   `gh issue view <n> --json number,title,body,state`, before any code.
5. Freshness: after fetching the PR head, run `git fetch origin <base>`,
   `BASE=$(git merge-base origin/<base> pr/<N>)` and `git diff --name-only "$BASE" origin/<base>`. A file in
   both that list and the PR's file list is a stale file.
6. Coverage: every changed source file is read in full. When that is not possible, the files or directories
   left unread are recorded for the summary.

**Step 3** (spec documents). The per-document rules are those of `ak-dev-write-spec`; the altitude paragraph
(`:100-104`) is cut to one sentence per document. Added checks:

1. Format: a `design.md` with no `- **Status:**` line, or a `spec.md` or `plan.md` with no `- **Follows:**` line,
   predates this format. No finding is raised for a missing Design decisions, Definition of done, Done map,
   Progress or `Closes` in such a document.
2. `Status`: when the issue says `Review stops: each step`, a `spec.md` beside a `design.md` that is not
   `Approved` is a finding. Otherwise an unapproved design is a row in the summary table, not a finding.
3. Each design decision has `Chosen` and `Rejected`. Decisions marked `(assumed)` are listed in the summary for
   the person who approves.
4. Each done item is checkable, and the list is identical to the issue's.
5. Length: a `design.md` over 300 lines with no `Length` line in its header is a `[suggestion]`.
6. IDs trace end to end: each issue `R` and `T` is cited by a requirement in `design.md`; each `D` is in the
   spec's Done map and in exactly one plan iteration.

**Step 4**

1. Dimension 2 (Correctness) gains: lifecycle (expiry and renewal during a live session, cleanup on every exit
   path) and shared state (a cache or store shared between callers, a read that must see its own write).
2. Dimension 3 (Code quality) gains: "A name says what the thing is or does." and "Formatting or annotation
   style that `black`, `isort` or `ruff` would fix is one `[nit]` in the summary (\"run `make lint`\"), never
   individual comments."
3. Dimension 5 (Docs and examples): the changelog bullet (`:175`) is cut to what a reviewer checks (a fragment
   is present when users would notice the change; its type is right; it is written for users; `CHANGELOG.md` is
   not edited) with a pointer to `ak-dev-sync-changelog-from-branch`. The landing-page bullet (`:176`) is cut
   to a pointer to the surface map in `ak-dev-sync-docs-from-branch`, naming the React landing and features pages.
4. New `### 7. Security`:
   - Fail-open paths: a missing config block, an absent header, an exception or an unknown value denies; it
     never allows.
   - Authority between callers: a token, session or credential issued for one caller is never returned to another.
   - Secrets: none in logs, error messages, `repr` output, examples or docs. A log line carries the exception
     type, not the exception.
   - An input that holds a secret is marked sensitive (a Terraform variable has `sensitive = true`).
   - Every new entry point (route, tool, handler) passes the same authentication and authorisation as its siblings.
5. New `### 8. Issue conformance`:
   - Every `R` and `T` of each linked issue is met, or its deferral is stated in the PR description.
   - Every `D` is re-checked by reading: the test exists and asserts the behaviour, the file exists, CI ran the
     command and passed. A ticked item that states no evidence is a `[suggestion]`. A ticked item whose evidence
     does not hold is a `[blocker]`.
   - A PR that says `Fixes #<n>` and leaves a `D` unmet is a `[blocker]`: merging would close the issue early.
   - No linked issue is a `[blocker]` in the summary, unless `author.is_bot` is true.
   - An issue with no `R` or `D` items predates the structure: the PR is checked against its stated
     requirements or acceptance criteria, and the summary says so. That is not a finding.
6. New `### 9. Consistency`: the pairs of `ak-dev-sdlc`, *Consistency*. Each mismatch is a finding that names
   the stale artifact and the edit to make. A title type that does not match the change (a `docs:` title on a
   behaviour change) and a description that lists changes the diff does not contain are findings.
7. A stale file from Step 1 is one `[suggestion]` in the summary that asks for a develop sync and lists the files.

**Step 5** gains three checks, run before posting:

1. Sibling sweep: for each finding, look for the same defect in the sibling adapters, variables and code paths,
   and list each hit in the comment's `Also at` line.
2. Assurances: a statement that something is safe, covered or absent passes the same verification as a finding,
   or is removed from the review.
3. Read-cold test: can the author tell what is wrong and what to change from this comment alone? A comment
   that fails is rewritten, not lengthened.

**Step 6** gains re-review. An earlier review whose body opens with `**Ready` or `**Not ready`, or whose inline
comments open with a severity tag, is an earlier pass of this skill. When one exists:

1. Each earlier finding gets one status: `fixed` (the code at the head no longer has the problem, verified by
   reading it and not by the author's reply), `open`, or `withdrawn` (the reply shows the finding was wrong).
2. The new review covers `git diff <commit_id of the earlier review> pr/<N>` in full, on every dimension.
3. An `open` finding is not posted again. The summary lists it with its link.

**Step 7**

1. Severity, replacing `:230-234`:
   - `[blocker]`: wrong behaviour, data loss, a security defect, a clear architecture violation, or no linked
     issue, whatever the size of the fix.
   - `[suggestion]`: should change, does not block merging.
   - `[nit]`: a trivial fix. The comment is its first line only, with a suggestion block when one fits.
   - `[question]`: one question the author can answer in a line. The first line is the question.
2. Comment shape, replacing `:235-236`. A comment covers one problem and has a first line, then at most four
   labelled lines, each one sentence, with no nested bullets:

   ```markdown
   **[blocker]** <what goes wrong and for whom, in plain words, 120 characters at most>

   - When: <one concrete case: the input and the wrong result>
   - Why: <the cause> (`path:line`)
   - Fix: <the change to make>
   - Also at: <other locations with the same problem>
   ```

   - The first line states the effect, not the mechanism, and holds at most one code name.
   - `When` is used for behaviour problems. `Also at` is used only when the sibling sweep finds hits.
   - `Fix` is a GitHub suggestion block instead of a sentence when the fix replaces exactly the commented lines.
   - No private shorthand: a spec ID, phase name or abbreviation is followed by what it is.
   - The writing rules of `ak-dev-sdlc` apply.
3. The skill carries this one example pair, placed after the comment shape:

   ```markdown
   Bad: **[suggestion]** The answer's `issued_token_type` is never read, and `token_type` is kept but never
   reaches the tool, so an ID token, an `N_A` grant or a DPoP-bound token is handed out as a bearer access
   token. (followed by nested Why and Suggestion bullets, 1,057 characters in all)

   Good: **[blocker]** A token of the wrong kind can reach a tool as a normal access token.

   - When: the token server answers with an ID token, and the tool still sends it as `Authorization: Bearer`.
   - Why: the exchange never reads the kind of token returned (`issued_token_type`).
   - Fix: refuse an answer whose token kind is not the one requested.
   ```

4. The `body` strings in the JSON example (`:212` and `:218`) take the new summary and comment shapes.
5. Summary body, replacing the description at `:212`. Sections with nothing to say are left out, except the
   first line, the table and `Not reviewed`:

   ```markdown
   **<Ready | Not ready>: <what blocks it, or "no findings">.**

   | Check | Result |
   |---|---|
   | Issue linked | <#n, or none> |
   | Design approved | <yes, no, or no spec set> |
   | Done items verified | <n of m, or n/a> |
   | Consistency | <ok, or n mismatches> |
   | Spec conformance | <ok, n deviations, or n/a> |
   | CI | <passing, or failing: job names> |

   **Findings without a line anchor**

   1. **[suggestion]** <first line, in the comment shape>
      - Why: <...>
      - Fix: <...>

   **Earlier findings:** <n fixed, n open (links), n withdrawn>

   **Assumed decisions:** <DD ids, for the approver>

   **Not reviewed:** <files or areas, or "nothing: every changed file was read">
   ```

6. The first line says `Not ready` when a `[blocker]` is open, from this review or an earlier one, and `Ready`
   otherwise (SD21).
7. CI failures the PR did not cause are not triaged in the posted review. The `CI` row names the failing jobs.
8. Unchanged: one review, `event: COMMENT`, line anchoring rules (`:228-229`, `:237`).

Word budget (today 3,794, cap 3,794), by section, as targets:

| Section | Today | Target | As built |
|---|---|---|---|
| Frontmatter, title, intro, Goal, Inputs, Preconditions | 284 | 270 | 310 |
| Step 1 | 189 | 290 | 282 |
| Step 2 | 421 | 370 | 280 |
| Step 3 | 694 | 520 | 435 |
| Step 4 | 1,174 | 1,330 | 1,296 |
| Step 5 | 80 | 170 | 151 |
| Step 6 | 48 | 130 | 149 |
| Step 7 | 354 | 520 | 721 |
| Output, Next | 131 | 110 | 166 |
| Common Pitfalls | 419 | 0 | 0 |
| Total | 3,794 | 3,710 | 3,790 |

When the file is over the cap, cut in this order: restated rules in Step 3, explanation in Step 2, explanation
in dimension 1. No rule of this spec is dropped to fit.

As built, Step 7 is over its target because the comment shape, the example pair and the summary skeleton are
kept whole. The words came from the three places above. Beyond the change table, these clauses of today's file
are gone, each because another rule now owns it:

1. The staging check of Step 3 (a `spec.md` beside a never-reviewed `design.md` is a `[question]`): replaced by
   added check 2.
2. "Behavior matches the PR description" in dimension 2: dimension 9 checks the description against the diff.
3. "a spec whose claims all verify deserves saying so in the summary" (Step 3) and "saying the change looks
   consistent with OAK conventions" (Output, item 6): both invite an assurance that Step 5 check 2 would remove.
4. The first sentence of Step 3 (review the documents before any code): the heading and the last line of Step 1
   state it.
5. The list of checklist steps in parentheses at the end of Step 2: the loaded skill lists its own steps.

Gap map (D4). Every gap of `research/review-gaps.md` is addressed; none is left open.

| Gap | Closed by |
|---|---|
| G1 | Step 1 item 4 (linked issues are read first); dimension 8 |
| G2 | Step 5 check 2 (assurances) |
| G3 | dimension 7; the additions to dimension 2 |
| G4 | Step 5 check 1 (sibling sweep) |
| G5 | Step 1 item 3 (earlier reviews); Step 6 re-review |
| G6 | Step 7 item 1 (severity) |
| G7 | Step 7 items 2 to 7; Step 5 check 3 (read-cold test) |
| G8 | dimension 9 |
| G9 | Step 1 items 2 and 6; the `Not reviewed` line of the summary |
| G10 | the naming rule added to dimension 3 |
| G11 | the scope sentence |

### Consumer changes

**`AGENTS.md`**

1. Row `:14`, Purpose cell: after "code quality," insert "the development flow from issue to pull request,".
2. Insert this section before `## Setup, build, lint, test` (`:115`):

   ```markdown
   ## Development flow

   Every change follows one chain, and each link is a dev skill: issue (`ak-dev-create-issue`), design, spec
   and plan (`ak-dev-write-spec`), code (`ak-dev-implement-issue`), pull request (`ak-dev-raise-pr`), review
   (`ak-dev-review-pr`). `ak-dev-sdlc` holds the flow and the rules the stages share; load it to find which
   stage an issue is in and which skill runs next.

   - **Every PR needs an issue.** Only PRs opened by automation are exempt. When work has none, create it with
     `ak-dev-create-issue` before writing a spec or code.
   - **The flow runs from the issue to the PR without stopping**, unless the issue says
     `Review stops: each step`. A person always reviews the PR, and no skill approves or merges one.
   - **Requirements and done items belong to the requester.** Change or drop one only on their word.
   ```

3. Line `:241` becomes: "- Don't push, force-push, or open PRs unless explicitly asked. Asking for
   `ak-dev-raise-pr` is a request to push the branch and open its PR, never to force-push."

**`CONTRIBUTING.md`**

1. Under `### Before Submitting` (`:35`) insert a new item 1 and renumber the five existing items to 2 to 6:
   "1. **Start from an issue**: every pull request needs a GitHub issue that states the requirements and a
   definition of done. Open one from the [issue templates](.github/ISSUE_TEMPLATE/), or let your coding
   assistant create it with the `ak-dev-create-issue` skill. Only pull requests opened by automation are exempt."
2. `:106-107`: "A PR with no issue uses" becomes "A PR opened by automation with no issue uses".
3. `:159` becomes: "- **Related issues**: `Fixes #123` when the PR completes the issue's definition of done,
   otherwise `Relates to #123`". A bullet is added after it: "- **Definition of done**: copy the issue's done
   items into the PR description and tick each one with its evidence (a test, a command or a file)".

**`DEVELOPER_GUIDE.md`**, `### Development Workflow` (`:149`)

1. Insert a new step 1 and renumber the seven existing steps to 2 to 8: "1. **Start from an issue**" with the
   body "Every pull request needs a GitHub issue with requirements and a definition of done; see
   [CONTRIBUTING.md](CONTRIBUTING.md#before-submitting)."
2. `feature/your-feature-name` becomes `feature/<issue-number>-your-feature-name` in all three places of the
   file, and in the push step of `CONTRIBUTING.md` (`:150`).

**`docs/docs/agent-skills.md`**

1. `:135`: "twenty-one developer skills" becomes "twenty-five developer skills".
2. The rows for `ak-dev-write-spec` (`:158`) and `ak-dev-review-pr` (`:159`) are replaced, and four rows are
   added, so that the six rows read, in this order:

   ```markdown
   | `ak-dev-sdlc` | The development flow from a GitHub issue to a merged pull request: which stage an issue is in and which skill runs next, plus the rules every stage shares (issue gate, review stops, definition of done, develop sync, consistency, writing rules, handover block) |
   | `ak-dev-create-issue` | How to capture the requirements for a change and create or complete its GitHub issue in the standard structure: summary, problem, numbered requirements, design and technical requirements, and a checkable definition of done |
   | `ak-dev-write-spec` | How to spec a planned change under `docs/specs/<issue-number>-<short-title>/` from its issue, in three ordered stages: a design spec (`design.md`) with the design decisions and the definition of done, an implementation spec (`spec.md`) written for the agent that implements it, and an iteration-by-iteration plan (`plan.md`) with a progress list, plus an optional `research/` subfolder for the investigation the design cites |
   | `ak-dev-implement-issue` | How to implement an issue on its branch: follow the plan iteration by iteration (or the issue's requirements when no spec set is needed), verify each iteration, then run the docs, skills and changelog syncs |
   | `ak-dev-raise-pr` | How to raise the pull request for a finished branch: merge `develop` and re-check the work, verify every definition-of-done item with evidence, bring the issue and the spec documents in line with what was built, then push and open the PR with a complete description |
   | `ak-dev-review-pr` | Given a PR number or URL, fetch it and its linked issue with the GitHub CLI, review the delta against the issue's requirements and definition of done, the spec documents, and the architecture, code-quality, testing and security rules, check that issue, PR description, docs and code agree, and post a single batched review with short, plainly worded inline comments |
   ```

3. Under `### How Contributors Benefit`, add one bullet after the existing five: `- *"Take issue #123 to a pull
   request"* → The assistant loads `ak-dev-sdlc`, finds the stage the issue is in, and runs the next skill:
   spec, implementation, then the pull request.`

**`.agents/skills/ak-dev-code-quality/SKILL.md`**

1. `:149` becomes: "- Reference the issue number: `feat: add telegram integration (#123)`".
2. After the heading `## Pull Request Process` (`:152`) insert: "Use `ak-dev-raise-pr` to raise a PR. It merges
   `develop`, verifies the issue's definition of done, and fills the PR template by the rules below. Every PR
   needs an issue (`ak-dev-sdlc`, *Issue Gate*)."
3. `:173` becomes: "- **Fill in the PR template**: description, type of change, the definition of done with
   evidence, deviations, testing done".

**`.agents/skills/ak-dev-sync-changelog-from-branch/SKILL.md`**

1. `:38-39`: "If there is no issue, the fragment is an orphan (Step 5)." becomes "Every PR has an issue
   (`ak-dev-sdlc`, *Issue Gate*); only a PR opened by automation can lack one, and its fragment is then an
   orphan (Step 5)."
2. `:98`: "- No issue:" becomes "- No issue (automation PRs only):".

**The 12 `ak-dev-new-*` checklists**

1. In the ten files that carry it, the text "(`+<short-slug>.added.md` when the PR has no issue; " becomes "(":
   `ak-dev-new-guardrail-provider:308`, `-evaluator-provider:260`, `-multimodal-storage:384`,
   `-framework-integration:543`, `-knowledgebase-integration:386`, `-identity-provider:253`,
   `-tracing-provider:394`, `-messaging-integration:360`, `-sandbox-provider:342`, `-secret-provider:202`.
2. `ak-dev-new-authorizer:399`: the text " (`+<short-slug>.added.md` when the PR has no issue)" is removed.
3. `ak-dev-new-queue-transport:184-185`: the text "(`+<short-slug>.added.md` when the PR has\n  no issue) " is
   removed and the bullet is rewrapped.

**`ak-py/README.md`** (found by the docs sync of iteration 8)

1. Under `## Contributing`, "Contributions are welcome! Please feel free to submit a Pull Request." becomes:
   "Contributions are welcome. Every change starts from a GitHub issue:
   [CONTRIBUTING.md](https://github.com/yaalalabs/agent-kernel/tree/develop/CONTRIBUTING.md) covers the workflow
   from the issue to the pull request."

Verified unchanged: `ak-dev-sync-skills-from-branch` and `ak-dev-sync-skills-and-docs-from-commit` name no
individual flow skill; `ak-dev-architecture/SKILL.md:40` stays true; `auto-sync-skills-docs.yaml`,
`changelog-check.yaml`, `pr-title-check.yaml` and `scripts/changelog_fragments.py` read none of the changed text;
`scripts/update_skills_version.py` scans `SKILL.md` and `evals.json` only, so the template files and
`develop-sync.md` do not affect it; no test under `ak-py/tests` reads `.agents/skills/`.

### Config changes

No config changes.

### Behavioural changes

All intentional.

1. `ak-dev-write-spec` creates or completes the issue through the issue gate instead of asking for one (DD8).
2. `ak-dev-write-spec` no longer stops after `design.md` unless the issue or the requester turns review stops
   on (DD13).
3. Design decisions are made in Stage 1, not Stage 2 (DD5).
4. New spec documents have the new headers and sections. Documents that predate the format are reviewed by the
   old sections (SD4).
5. The spec templates are files, not blocks in `SKILL.md` (DD10).
6. The spec-only PR rules move from `ak-dev-write-spec` to `ak-dev-raise-pr`.
7. `ak-dev-review-pr` reads the linked issue first and raises a `[blocker]` when a PR not opened by automation
   has none (DD8).
8. Review comments take the fixed shape; the summary takes the fixed skeleton; CI failures the PR did not cause
   are not triaged in the posted review.
9. A bug or a security defect is a `[blocker]` whatever the size of its fix.
10. `ak-dev-review-pr` states that it reviews the author's own PR too.
11. Issues opened from the web templates get the new sections. The PR template has two more sections.
12. The docs call the no-issue changelog fragment form an automation-only form.

**Non-changes:** the `docs/specs/` location and folder naming; the file names `design.md`, `spec.md`, `plan.md`
and `research/`; the 60 existing spec folders; the severity tag names; one review with `event: COMMENT`; the
front matter of the issue templates; every CI workflow and script; `scripts/changelog_fragments.py` still
accepts `+<slug>` fragments; the bundled skills under `ak-py/src/agentkernel/skills/`.

## Implementation decisions

- **SD1: The issue templates stay markdown templates.**
  - Chosen: `.md` templates with front matter, as today.
  - Rejected: YAML issue forms (a form renders its own body, so the skill could not read the sections from the
    file and fill them through `--body-file`).
- **SD2: Five templates map to three issue types.**
  - Chosen: Bug to `Bug`, Feature to `Feature`, Task, Performance and Documentation to `Task`.
  - Rejected: `Epic` for large features (the skill cannot tell an epic from a feature by rule).
- **SD3: A template label that does not exist in the repository is skipped and reported.**
  - Why: `task` and `performance` are named by `task.md` and `performance.md` but do not exist as labels
    (checked 2026-12-08), and `gh issue create --label` fails on an unknown label.
  - Rejected: creating the label from the skill (a repository setting, outside a skill's writes).
- **SD4: A spec document is in the new format when its header has a `Status` line (`design.md`) or a `Follows`
  line (`spec.md`, `plan.md`).**
  - Why: the 60 existing folders are not rewritten, and the review must not flag them for missing sections.
- **SD5: Stage skills cite shared rules by section name and load `ak-dev-sdlc` first.**
  - Rejected: links with anchors (a skill is loaded as text, not browsed).
- **SD6: The two existing skills keep their `## Step N` and `## Stage N` headings as their steps**, and gain
  `Preconditions`, `Output` and `Next` around them.
  - Rejected: one `## Steps` section with H3 steps (every cross-reference to "Step 2" or "dimension 6" would move).
- **SD7: Both "Common Pitfalls" sections are deleted.**
  - `ak-dev-write-spec`: each of the 16 bullets (`:324-339`) restates a rule that stays in the body or moves
    with its section (bullet 11 moves to `ak-dev-raise-pr` with PR Guidance; bullets 1 and 10 are replaced by
    the review-stop and question rules).
  - `ak-dev-review-pr`: 17 of the 18 bullets (`:252-269`) restate a rule in Steps 1 to 7. Bullet 7 (formatter
    nits become one summary note) has no rule in the body and becomes the dimension 3 rule above.
- **SD8: New branches are created with `--no-track`.**
  - Why: without it the branch tracks `origin/develop`, and a plain `git push` is refused or aimed at `develop`.
- **SD9: Example pairs: four in the templates, one in the review skill.**
  - Chosen: design decision and done item (`templates/design.md`), exact instruction (`templates/spec.md`),
    Verify line (`templates/plan.md`), review comment (`ak-dev-review-pr`, which has no template file).
- **SD10: `DEVELOPER_GUIDE.md` and `CONTRIBUTING.md:106-107` are added to the surfaces.**
  - Why: both tell a contributor how to start work or name a PR with no issue; `design.md` now lists them.
- **SD11: The new review dimensions are numbered 7, 8 and 9.**
  - Rejected: placing Security after Correctness (the references to "dimension 6" would all change).
- **SD12: The develop sync counts the commits behind before it checks for a clean tree.**
  - Why: a branch that is up to date needs no merge, so uncommitted work is no obstacle.
- **SD13: A merge conflict that needs a decision ends with `git merge --abort`.**
  - Rejected: leaving the merge in progress (a later run, or a person, would find a half-merged tree).
- **SD14: On the short path, stage 6 decides whether stage 5 is finished** (routing rule 7).
  - Why: with no `plan.md` there is no artifact that says the code is complete; the done-item check is the test.
- **SD15: IDs are unique across #881 and #882, and each issue holds its own subset.**
  - Chosen: the split in the table under "Issues #881 and #882"; the `D` IDs and texts are those of `design.md`.
  - Rejected: each issue numbering from 1 (`design.md` and the PR would need "#881 D1" everywhere, and the `D`
    IDs of the approved design would change).
- **SD16: `design.md` of this folder cites the issue IDs once per Requirements area**, in a `Covers:` line.
  - Why: the issues get their IDs after the design was approved, and each `R` maps to a whole area.
  - Rejected: a citation on every requirement bullet (about 90 bullets, for the same information).
- **SD17: The develop sync procedure is a reference file, `ak-dev-sdlc/develop-sync.md`.**
  - Why: it is about 380 words that are needed at three points only. `SKILL.md` keeps when the sync runs and
    where the procedure is.
  - Rejected: one file of about 2,000 words. Rejected: compressing the wording (against the writing rules).
  - The cap for `ak-dev-sdlc` is 1,700 words, raised from 1,500 by the requester on 2026-12-08: a cold-read
    test of the 1,499-word draft found gaps whose fixes took it to 1,631.
- **SD18: Each skill lists its own writes; `ak-dev-sdlc` holds no table of them.**
  - Why: DD9 says each skill lists its writes, and a second list in the shared skill would state the rule twice.
- **SD19: The item formats and the standard items line are in the templates only.**
  - Chosen: `ak-dev-sdlc` names the IDs and points at the issue and spec templates for their format.
  - Why: DD7 and DD10 make the templates the only copy of each structure, and a second copy in the shared skill
    put it over its word cap.
- **SD20: The path table in Step 2 of `ak-dev-review-pr` gains four rows.**
  - Chosen: `identity/provider/` to `ak-dev-new-identity-provider`, `identity/authz/` to `ak-dev-new-authorizer`,
    `secret/` to `ak-dev-new-secret-provider`, `test/core/evaluator/` to `ak-dev-new-evaluator-provider`.
  - Why: `ak-dev-implement-issue` step 2 sends its reader to this table, and the table covered 8 of the 12
    `ak-dev-new-*` skills.
- **SD21: A `[blocker]` decides the first line of the review summary.**
  - Chosen: `Not ready` when a `[blocker]` is open, from this review or an earlier one; `Ready` otherwise.
  - Why: the skeleton offers both words and `design.md` does not say which findings choose between them.
  - Rejected: `Not ready` on any finding (a `[nit]` would then block the same way a defect does).
- **SD22: `ak-dev-implement-issue` fixes review findings (its step 6).**
  - Why: the flow of `design.md` sends findings from the review back to the code stage, and the review skill
    names `ak-dev-implement-issue` as `Next`, but no step said what that skill does with them.
  - A finding that is wrong is not fixed and not answered by the skill: a reply on the PR is a GitHub write that
    no `Writes:` line lists.
- **SD23: The skills were read cold by a fresh agent against 18 scenarios on 2026-12-08, and the gaps it found
  were closed in the skill text.**
  - Closed: how an existing branch is found; when a session counts as interactive; `partial` inferred from the
    plan, and what it verifies; the short-path commit placed after the end-of-branch syncs; the changelog
    fragment written before the commit of `ak-dev-raise-pr` and not after it; the PR body file; the `Checks` line
    of the develop sync report; a design-level change to an issue item written as an open question and not made;
    an earlier summary-only review recognised by its first line.
  - Left as designed: one commit ends the short-path code stage (SD14); an open PR always routes to the review
    stage, and the handover block of the last run names the next skill.

## Error handling

| Condition | Skill | Result |
|---|---|---|
| `gh auth status` fails | any | `State: blocked`; `Needs human: run gh auth login` |
| None is found and the requester declines to create an issue | gate | `State: blocked` |
| Uncommitted changes when a merge is needed | develop sync | `State: blocked`; the files are listed; nothing is stashed |
| A merge conflict needs a decision | develop sync | `git merge --abort`; `State: blocked`; the files are listed |
| A design-level change with review stops on | develop sync, implement | `Status: In review`; `State: waiting-for-human` |
| A design-level change that affects an issue item | develop sync, implement | the change is written as an open question in `design.md` and not made; `Status: In review`; `State: blocked` |
| `design.md` is not `Approved` and review stops are on | implement | `State: waiting-for-human` |
| The same Verify fails three times | implement | `State: blocked`; the output is in the report |
| A done item has no evidence | raise-pr | `State: blocked`; `Next: ak-dev-implement-issue` |
| A push is rejected | raise-pr | `State: blocked`; no force-push |
| An open PR already exists for the branch | raise-pr | the PR is refreshed with `gh pr edit` |
| A template label does not exist | create-issue | the label is skipped and named in the report |
| `--type` is rejected | create-issue | the issue is created without a type; the report says so |
| No PR identifier resolves | review | the skill stops and asks, as today |

## Testing

No Python code changes, so there are no unit tests. Verification is by command and by trial.

1. Word caps: `wc -w` on the six `SKILL.md` files (1,700 for `ak-dev-sdlc`; 1,500 for each new stage skill;
   4,216 and 3,794 for the two updated ones) and on `ak-dev-sdlc/develop-sync.md` (500).
2. Shape: `grep -c -E '^## (Inputs|Preconditions|Steps|Output|Next)$'` prints 5 for each of the three new stage
   skills; `grep -c -E '^## (Inputs|Preconditions|Output|Next)$'` prints 4 for the two updated skills;
   `grep -c "Common Pitfalls"` prints 0 for all six.
3. Frontmatter: for each new skill, the `name` value equals the folder name.
4. `grep -rni "no issue" .agents/skills` returns one line, in `ak-dev-sync-changelog-from-branch/SKILL.md`,
   which names automation PRs.
5. `ls .agents/skills | wc -l` prints 25, and `docs/docs/agent-skills.md` says "twenty-five".
6. Docs build: `cd docs && npm run build` passes (it fails on broken links and bad MDX).
7. Trials: D6, D7, D8 and D9 in the Done map.

## Done map

| Done item | Proved by |
|---|---|
| D1 | The four folders exist; Testing 1, 2 and 3 pass for them; each stage skill names the handover block and cites *Review Stops and Questions*. |
| D2 | `## Readers` and the three template files exist; `diff` of this folder's section headings against the templates shows the same order; Testing 1. |
| D3 | The Step 1 call lists `closingIssuesReferences` and the `reviews` call; headings `### 7. Security`, `### 8. Issue conformance`, `### 9. Consistency` exist; the summary skeleton is present; Testing 1. |
| D4 | Each row of the gap map in this spec names a rule that is present in the skill; the PR description carries the same table. |
| D5 | Each of the five templates has the eight common headings and both lines (`Spec set:`, `Review stops:`); the PR template has `## Definition of Done` and `## Deviations from the Issue or Spec`. |
| D6 | #881 and #882 show the eight common sections with the items listed under "Issues #881 and #882"; each keeps its original text under "Original description". |
| D7 | The three documents of this folder have the headers and sections of the templates. |
| D8 | Two posted reviews, linked in the PR; a script over their comments finds no first line over 120 characters and no nested bullet; the maintainer marks no comment unclear. |
| D9 | Two develop sync reports in the PR description, under Additional Notes. |
| D10 | Testing 4, 5 and 6; each edit under Consumer changes is present. |
| D11 | The consistency pass of `ak-dev-raise-pr` reports no mismatch between #881, #882, the PR description and the skills. |
| Standard items | The PR description states each item as done or `n/a` with the reason given in `design.md`. |
