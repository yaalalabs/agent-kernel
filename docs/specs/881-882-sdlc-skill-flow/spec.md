# #881 and #882: One development flow from issue to merged PR, implementation spec

- **Issues:** #881, #882
- **Follows:** `design.md`, approved 2026-12-09 (first approved 2026-12-08, then amended with DD14 to DD18, which the approval covers)
- **Readers:** the agent that implements it, then a maintainer spot-checking.

This spec turns `design.md` into exact file changes. It adds four skills under `.agents/skills/`, moves the spec
templates into files, rewrites parts of `ak-dev-write-spec` and `ak-dev-review-pr`, restructures the five issue
templates and the PR template, and updates the pages that describe the flow. The only Python change is one
message string in `scripts/changelog_fragments.py`.

Line numbers are those of commit `bd7375605`, the branch point. Text in code blocks is exact. Text in bullets is
normative: every clause must appear in the file, and the wording may be tightened to fit a word cap.

## Design

### File map

| Path | Action |
|---|---|
| `.agents/skills/ak-dev-sdlc/SKILL.md` | create |
| `.agents/skills/ak-dev-sdlc/develop-sync.md`, `routing.md`, `token-use.md` | create |
| `.agents/skills/ak-dev-create-issue/SKILL.md` | create |
| `.agents/skills/ak-dev-implement-issue/SKILL.md` | create |
| `.agents/skills/ak-dev-raise-pr/SKILL.md` | create |
| `.agents/skills/ak-dev-write-spec/templates/design.md`, `spec.md`, `plan.md` | create |
| `.agents/skills/ak-dev-write-spec/SKILL.md` | modify |
| `.agents/skills/ak-dev-review-pr/SKILL.md` | modify |
| `.agents/skills/ak-dev-review-pr/review-format.md` | create |
| `.github/ISSUE_TEMPLATE/bug_report.md`, `documentation.md`, `feature_request.md`, `performance.md`, `task.md` | modify |
| `.github/pull_request_template.md` | modify |
| `AGENTS.md`, `CONTRIBUTING.md`, `DEVELOPER_GUIDE.md`, `docs/docs/agent-skills.md` | modify |
| `ak-py/README.md` | modify, one line (found by the docs sync of iteration 8) |
| `.agents/skills/ak-dev-code-quality/SKILL.md`, `.agents/skills/ak-dev-sync-changelog-from-branch/SKILL.md` | modify |
| the 12 `.agents/skills/ak-dev-new-*/SKILL.md` | modify, one line each; the description of 11 (SD36); the citations of 4 (SD35) |
| `.agents/skills/ak-dev-architecture/SKILL.md`, `.agents/skills/ak-dev-testing-conventions/SKILL.md` | modify: the long sections move out (SD35), the description is cut (SD36) |
| `.agents/skills/ak-dev-architecture/references/` (17 files), `.agents/skills/ak-dev-testing-conventions/test-files.md`, `ci-workflows.md` | create, from the moved sections (SD35) |
| `.agents/skills/ak-dev-sync-skills-from-branch/SKILL.md`, `.agents/skills/ak-dev-sync-skills-and-docs-from-commit/SKILL.md`, `.github/workflows/auto-sync-skills-docs.yaml` | modify: reference files and the description rule (SD35, SD36) |
| `docs/adr/README.md`, `template.md`, eight records named `<issue>-<slug>.md` | create (SD37, SD38, SD39) |
| `.agents/skills/ak-dev-write-spec/templates/design.md` | modify, one line (SD37) |
| `changelog.d/README.md` | modify, one line |
| `scripts/changelog_fragments.py` | modify, one message string |

No file is deleted. `.claude/skills` is a tracked symlink to `.agents/skills`, so a new skill folder needs no
registration. `.github/skills` is a local link that git ignores (`.gitignore:8`).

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
9. `wc -w SKILL.md` prints 1,500 or fewer for a stage skill and 1,700 or fewer for `ak-dev-sdlc`, and `wc -w`
   prints 500 or fewer for `develop-sync.md`, 400 or fewer for `routing.md` and 300 or fewer for `token-use.md`.
   When a draft is over, explanation is cut before rules. If the
   rules alone do not fit, stop and report: that is a design-level deviation (D1).
10. The phrase "no issue" is not used in any skill except for automation PRs, because D10 greps for it. Write
    "none is found" or "no linked issue".

### `ak-dev-sdlc` (new)

Description:

```text
The software development life cycle (SDLC) for Open Agent Kernel: the flow from a GitHub issue to
a merged pull request, and the rules every stage shares. Use this skill to find which stage an
issue is in and which skill runs next, and load it whenever ak-dev-create-issue,
ak-dev-write-spec, ak-dev-implement-issue, ak-dev-raise-pr or ak-dev-review-pr cites one of its
sections.
```

H1: `# The Development Flow: From Issue to Merged Pull Request`

H2 sections, in order: `The Flow`, `Issue Gate`, `Paths and Branch`, `Review Stops and Questions`,
`Definition of Done and IDs`, `Develop Sync`, `Consistency`, `Writing Rules`, `Git and GitHub Writes`,
`Handover Block`.

The folder also holds three reference files. `develop-sync.md` is the merge procedure, and a stage skill reads it
only at a sync point (SD17). `routing.md` finds the stage of an issue, and it is read only when a run starts
without a handover block (SD24). `token-use.md` holds the rules that keep a run small, and it is read from the
steps that load a long skill or fetch from GitHub (SD34).
The item formats and the standard items line are not repeated in it: the templates hold them (SD19).

The rule text below is the text of the four files as written, with each H2 name shown in bold.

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

A stage report names the next skill in its handover block. To find the stage of an issue without one, follow
`routing.md`, beside this file. Token rules: `token-use.md`, beside this file.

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
5. The body has no filled `R` item under `## Requirements`, or no filled `D` item under `## Definition of done`:
   run `ak-dev-create-issue` to complete it.
6. Several issues may share one branch and one spec folder. `<issue>` in a name is then their numbers in ascending
   order, joined by `-`, and every issue the name lists is read. The path is full, and review stops are on, when
   that holds for any of them. `Issue:` in the handover block lists them all (`#881, #882`). When two of them use
   the same ID, a reference carries the issue number (`#881 D1`).

**Paths and Branch**

1. The path is the value of the issue's `Spec set:` line. `required` is the full path. `not required` is the short
   path, which skips stages 2 to 4.
2. A missing line, or one that still holds both values as the template wrote it, counts as `required` when any of
   these holds, and as `not required` otherwise: the change adds or changes a public surface (API, config key, CLI
   flag); it adds a component or adapter; it changes behaviour users notice; it crosses packages.
3. The branch is `<type>/<issue>-<slug>`: `feature` for a `feat` change, otherwise the Conventional Commits type,
   then a lowercase kebab-case slug of the issue title. An existing branch is a line of `git branch -a
   --format='%(refname:short)'` that matches `/([0-9]+-)*<n>-`, for any one issue number `<n>` (a local line and
   its `origin/` copy are one branch). The spec folder is the `docs/specs/*/` path that matches the same pattern,
   read on that branch, or on `origin/develop` without one. When there is no branch, the first stage that writes a
   file creates it, with `git fetch origin develop && git switch -c <branch> --no-track origin/develop`.

**Review Stops and Questions**

1. Review stops are the value of the issue's `Review stops:` line, `none` or `each step`. A missing line, or one
   that still holds both values, means `none`. What the requester says in the session overrides the line for that
   session.
2. `none`: the flow runs from the issue to the PR, where a person reviews the documents and the code.
3. `each step`: the stage skill ends with `State: waiting-for-human` after each of `design.md`, `spec.md` and
   `plan.md`, and after each plan iteration. It continues on the requester's word; a person starting the next run
   is that word, except after `design.md`, which needs the approval of rule 4.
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
5. The definition of done has one text: the issue holds it, `design.md` holds an identical copy (tick marks aside)
   when a spec set exists, and the PR lists the same items with evidence.

**Develop Sync**

1. It runs at three points: after `plan.md` is written; at the start of implementation; before the PR is raised.
2. The procedure is in `develop-sync.md`, beside this file. Read it at a sync point and follow it in order.

**Consistency**

1. A downstream change that alters an upstream fact updates the upstream artifact in the same pass.
2. `ak-dev-raise-pr` runs the consistency pass and `ak-dev-review-pr` repeats it. The pass checks these pairs and,
   for each mismatch, names the stale artifact and the edit to make:
   1. the issue's `R`, `T` and `D` items against the Requirements and Definition of done of `design.md`;
   2. `design.md` against `spec.md` (every requirement covered), `plan.md` (every `D` in exactly one iteration, or
      under After the pull request) and `docs/adr/` (each decision with an `ADR:` line has its record and index
      row);
   3. `spec.md` against the code (names, config keys, behaviours, tests);
   4. the docs and changelog fragments against the code;
   5. the PR title and description against the diff and the issue.
3. At merge all five agree.

**Writing Rules**

These apply to everything a skill writes for people: the issue, the spec documents, the PR description, a review.

1. Plain beats short. A bullet is a complete sentence, or a label followed by one or by a plain list. A size limit
   is met by moving detail down a level, never by compressing the wording.
2. A file, class or setting is named with what it is on first mention, as in "`auth.py` (the login code)". Text
   inside `spec.md` and `plan.md` is exempt.
3. A rule that keeps being broken gets one bad and good example pair, at most one pair per rule.

**Git and GitHub Writes**

1. Each stage skill lists its git and GitHub writes on the `Writes:` line of its `Output`, and makes no other. A
   skill that it starts (the gate starts `ak-dev-create-issue`) makes the writes of its own line, under the same
   rules.
2. In an interactive session the git rules of `AGENTS.md` hold: tell the person and get confirmation before each
   commit, merge commit included, and before creating or editing an issue. Asking for `ak-dev-raise-pr` is the
   request to push the branch and open its PR.
3. An automation harness that starts a stage skill authorises the writes on that line and nothing else. A session
   is interactive unless the prompt that started it says that it runs unattended.
4. No skill force-pushes, rebases pushed history, stashes, approves a PR, merges a PR, or commits on `develop`.

**Handover Block**

1. The work is thorough. The report holds only what its reader must act on.
2. Every stage report ends with this block, in a fenced code block, with every field present:

   ```text
   Stage: <issue | design | spec | plan | code | pull-request | review>
   Issue: <#n, or none>
   Branch: <branch, or none>
   Wrote: <paths or URLs, comma separated, or none>
   State: <done | waiting-for-human | blocked>
   Next: <skill name, or none>
   Needs human: <what the person must do, or none>
   ```

3. `State` is `done` when the stage finished, `waiting-for-human` when it reached a review stop and a person must
   review or approve, and `blocked` when it cannot continue without a decision or a fix. `Next` is the skill to run
   once `Needs human` is cleared.

**`develop-sync.md`** (a reference file: H1 `# Develop Sync`, no frontmatter)

The procedure for merging `develop` into a working branch, read from `ak-dev-sdlc`, *Develop Sync*.

1. Commands, in order:

   ```bash
   git fetch origin develop
   git rev-list --count HEAD..origin/develop    # 0: report the one line "Develop sync: up to date", go to rule 5
   git status --porcelain                       # any output: stop, State: blocked, list the files
   OLD_BASE=$(git merge-base HEAD origin/develop)
   git diff --name-only "$OLD_BASE" origin/develop    # the incoming files
   git diff --name-only "$OLD_BASE" HEAD              # the files the branch changed
   ```

2. Build the impact set (rule 3) and class each file in it (rule 4) before merging, reading the incoming version
   with `git show origin/develop:<path>`. Then run `git merge origin/develop -m "Merge develop into <branch>
   (impact: <paths, or none>)"` and make the edits of rule 4. In an interactive session, ask first: the merge makes
   a commit. Resolve a merge conflict when both sides' intent is clear. Otherwise run `git merge --abort`, report
   the conflicting files, and stop with `State: blocked`.
3. The impact set is the incoming files that are also (a) cited or planned in `design.md`, `spec.md` or `plan.md`,
   or (b) changed by the branch; plus (c) files added on `develop` in a directory whose contents the spec set lists
   (`git diff --name-only --diff-filter=A "$OLD_BASE" origin/develop -- <that directory>`).
4. The classes. A file that fits no class needs no action:

   | Class | Meaning | Action |
   |---|---|---|
   | citation | only line numbers moved | fix the citation |
   | implementation | a name, path, signature or default changed | update `spec.md`, `plan.md` or code; list it in the report |
   | design | an `R`, `T`, `DD` or `D` no longer holds, or `develop` already delivers it | update `design.md` and set `Status: In review`; a change to an issue item (`R`, `T` or `D`) is written there as an open question (on the short path, in the issue) and is not made. After every file's action, commit the edits and stop with `State: waiting-for-human` when review stops are on, and with `State: blocked` and `Next: ak-dev-write-spec` (`ak-dev-create-issue` on the short path) whenever an issue item is affected: that skill applies the requester's answer |

5. Before a PR, also run the full suite (`cd ak-py && uv run pytest`) when the branch changes a file under `ak-py/`
   that is not Markdown, and `make lint-check-all` when it changes such a file under `ak-py/` or `examples/`.
6. The report goes into the stage report and, before a PR, the PR description. After a merge it has the first four
   lines, where `Files hit` is the impact set. Before a PR the `Checks` line follows, also after the one-line
   report of rule 1:

   ```text
   Develop sync: <old base>..<new origin/develop>, <n> commits
   Files hit: <paths, or none>
   Edits: <document or code path: what changed; or none>
   Needs a decision: <items, or none>
   Checks: <each command of rule 5 and its result, or none needed>
   ```

   A run that stops says why and lists the files instead.

**`routing.md`** (a reference file: H1 `# Routing`, no frontmatter)

How to find the stage of an issue, read from `ak-dev-sdlc`, *The Flow*. It is for a start without a handover block:
a stage report names the next skill itself.

The first rule that matches names the stage. `<dir>` is the issue's spec folder and `<branch>` its branch
(`ak-dev-sdlc`, *Paths and Branch*). Rules 6 to 9 apply on the full path only, and rule 10 on the short path only.
A file of `<dir>` is read with `git show <branch>:<path>`, or from `origin/develop` when the branch is gone.

An issue closed by its merged PR is finished, and no stage runs. Otherwise:

1. The issue gate resolves nothing, or an issue that `ak-dev-create-issue` must complete: stage 1.

A PR is open for the branch. When the local branch has a commit that the PR head lacks, the stage is 6, to push it.
Otherwise:

2. No review by `ak-dev-review-pr` covers its head commit: stage 7.
3. The first line of the newest review that covers it says `Not ready` or counts a suggestion (`**Ready: 2
   suggestions, 1 nit.**`): stage 5, to fix the findings.
4. Its description has an unticked done item that is not marked "not in this pull request": stage 6, to verify it
   and refresh the PR.
5. Otherwise no stage runs: a person merges the PR. What the PR leaves for later (a missing document, an unticked
   plan iteration) starts after the merge.

No PR is open:

6. `<dir>/design.md` is missing: stage 2.
7. `<dir>/spec.md` is missing: stage 3. With review stops on, a `design.md` that is not `Approved` waits for a
   person's approval instead, and no stage runs.
8. `<dir>/plan.md` is missing: stage 4.
9. The `Progress` list in `plan.md` has an unticked line: stage 5.
10. The branch does not exist, or has no commit ahead of `origin/develop`: stage 5.
11. Otherwise: stage 6.

How each fact is read:

- The open PR: `gh pr list --head <branch> --state open --json number,headRefOid`.
- The reviews by `ak-dev-review-pr`, newest last: `gh api repos/{owner}/{repo}/pulls/<number>/reviews --paginate
  --jq '.[] | select(.body | test("^\\*\\*(Ready|Not ready)")) | {commit_id, line: (.body | split("\n")[0])}'`. One
  covers the head commit when its `commit_id` equals `headRefOid`.
- A commit that the PR head lacks: `git rev-list --count <headRefOid>..<branch>` prints more than 0.
- The description of the PR: `gh pr view <number> --json body --jq .body`.

**`token-use.md`** (a reference file: H1 `# Token Use`, no frontmatter)

Rules that keep a run small, read from the stage skills. Whatever a run reads early is paid for again on every
later call of that run.

1. **A reference file of a skill is read only when the skill says so.** `ak-dev-architecture` and
   `ak-dev-testing-conventions` keep their long parts in reference files, about 75,000 and 36,000 tokens. Each
   `SKILL.md` says which file to read for which change. The catalogue of test files is searched, never read whole.
2. **GitHub output is filtered where it is fetched.** A `gh` call names the fields it needs with `--json` or
   `--jq`. Unfiltered API output is not read: one inline review comment has about 3,000 tokens of it.
3. **The diff of a PR starts at the merge base. A diff between two commits of its branch is limited to the files of
   the PR**, and a hunk that the base branch made in one of them is skipped: the diff otherwise includes what a
   merge of the base branch brought in.
4. **An added file is read once**, in full. Its diff is the same text again.
5. **Independent read commands go into one call.**
6. **What the run already holds is not fetched again** (a file, an issue body, a command output), unless a step
   says to.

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
2. `gh repo view --json nameWithOwner --jq .nameWithOwner` prints the repository of the `origin` remote.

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
   # the labels that exist
   gh label list --limit 200 --json name --jq '.[].name'
   # the issue types that exist (prints nothing when the repository has none)
   gh api graphql -F owner='{owner}' -F name='{repo}' -f query='query($owner:String!,$name:String!){repository(owner:$owner,name:$name){issueTypes(first:20){nodes{name}}}}' --jq '.data.repository.issueTypes.nodes[]?.name'
   gh issue create --title "<prefix><title>" --body-file <file> --type <type> --label <label> --assignee <login>
   ```

   - The title is the template prefix followed by one line that states the outcome, with no final period.
   - `--label` is passed once per template label that the first command lists. A label that it does not list
     is skipped and named in the report.
   - `--assignee` is passed once per assignee in the template front matter.
   - `--type` is passed only when the second command lists the type. Otherwise the issue is created without
     it, and the report says so.
   - When the create call still fails on `--type`, run the search of Step 1 first: the failed call may already
     have created the issue. Complete that one (Step 7). Otherwise create without `--type`.
7. Complete mode: read the issue with `gh issue view <n> --json title,body,author,issueType,labels`, map the
   existing text into the sections, add what is missing, and update with
   `gh issue edit <n> --body-file <file>`, adding `--type <type>` when `issueType` is null and the second command of Step 6
   lists the type. When `author.login` is not the current user (`gh api user --jq .login`), the original body is kept at the end:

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
| Requirements | R1 to R7, R12 | R8 to R11 |
| Technical requirements | T1 to T3, T5 | T4 |
| Done items | D1, D2, D5, D6, D7, D9, D10, D11, D12, D13 | D3, D4, D8 |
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
- **R12:** A decision that later changes must follow is kept as a record in `docs/adr/`, and the design and
  review skills read the records.
- **T1:** The skills stay short enough to automate: each new stage skill is 1,500 words at most and the shared
  skill 1,700, `ak-dev-write-spec` stays at or under 4,216 words, and every stage skill has Inputs,
  Preconditions, numbered steps, Output and Next, and ends with the handover block.
- **T2:** No skill widens git authority: commits are confirmed, nothing is force-pushed, rebased or stashed, and
  no pull request is approved or merged.
- **T3:** The flow runs from the issue to the pull request without stopping, unless the requester opts in to
  review stops.
- **T4:** `ak-dev-review-pr/SKILL.md` stays at or under 3,794 words and its reference file `review-format.md` at
  or under 600, and the skill still posts one review with `event: COMMENT`.
- **T5:** A run reads only what its step needs: GitHub output is filtered where it is fetched, the long parts of
  `ak-dev-architecture` and `ak-dev-testing-conventions` are reference files read by an index, and a dev skill
  description is 450 characters at most.

R12, T5, D12 and D13 were added to #882 on the requester's word on 2026-12-09 (SD35 to SD37).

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
| Token use and decision records | `Covers: R12, T5.` |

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
| (new) `## After plan.md` | Add: commit the documents, because the sync needs a clean tree; run `ak-dev-sdlc`, *Develop Sync*; then edit each issue of the spec set once: add the spec folder under References, and apply any item change the requester agreed to in the issue that holds the item. The step gives the two commands of SD30. |
| `## PR Guidance` (`:298-308`) | Delete. Its rules move to `ak-dev-raise-pr`. |
| `## Output Expectations` (`:310-320`) | Rename to `## Output`. Keep items 1 to 4. Replace item 5 and `:320` with: the line `Writes: files under docs/specs/ and docs/adr/; commits of them; one merge commit; one edit of each issue of the spec set.`; the report ends with the handover block; `Stage` is `design`, `spec` or `plan`. |
| (new) `## Next` | With review stops on: the same skill for the next document, after the requester's word. After `plan.md`: `ak-dev-implement-issue`. |
| `## Common Pitfalls` (`:322-339`) | Delete (SD7). |

Description:

```text
Write the spec documents for a planned Open Agent Kernel change under
docs/specs/<issue-number>-<short-title>/ from its GitHub issue, in three ordered stages: a design
spec (design.md), an implementation spec (spec.md) and an implementation plan (plan.md). Use this
skill when asked to write or update a design, spec, plan, or research notes for a feature,
refactor, or fix before it is implemented, e.g. "write a design spec for issue #492".
```

**Stage 1 rules** (the Prepare steps at `:86-90` stay; step 1 also reads the reference files that the table of
`ak-dev-architecture` names, SD35, and a step 4 reads the decision records, SD37):

1. Start from `templates/design.md`. Remove a template's HTML comments from the written document; this holds for
   all three templates.
2. `Status` is `In review` when the stage ends. `Draft` is only for a document saved unfinished. `Approved`
   follows `ak-dev-sdlc`, *Review Stops and Questions*.
3. Motivation links to the issue's Problem and adds only code evidence found during design, each with `path:line`.
4. Design decisions are made here. The decision checklist of today's Stage 2 Step 3 (`:167-177`: coupling
   direction, config-driven, adapter conventions, pluggable by default, config reuse before new fields, classes
   not scripts, unifying divergent copies) moves here unchanged in content.
5. One design decision is recorded for each choice a reviewer could have made differently, in the template's
   form. `Why` is written only when `Chosen` and `Rejected` do not already say it. A decision with no second
   option has a `Why` line alone (SD27).
   A decision that meets the three conditions of `docs/adr/README.md` also gets a record there, written from
   `docs/adr/template.md`, with its row in the index, and the decision ends with its `ADR:` line (SD37).
6. Requirements keep today's rules (`:126-131`: pluggability, configuration reuse, components are classes, one
   diagram at most, complete but concise, testable).
7. Definition of done is the issue's checklist copied as it is, IDs kept, the standard items line last. For
   several issues it is their checklists as one list: an ID that two of them use carries the issue number
   (`#881 D1`), and the standard items line appears once when the issues' lines are equal, and once per issue
   with its number when they differ (SD40).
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
   iteration completes. Every `D` appears in exactly one iteration. The exception is a `D` that can be checked
   only once the PR is open (a review trial, a CI result): it goes under `## After the pull request`, which is
   not an iteration and has no `Progress` line (SD25).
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
      Rejected: an `if/else` in the runner (the core would name backends).
A decision with no second option has a Why line alone. -->
- **DD1: <the decision in one sentence>.**
  - Chosen: <what was chosen>.
  - Rejected: <the option> (<why not>).
  - Why: <the reason, when the two lines above do not already say it>.
  - ADR: <`docs/adr/<issue>-<slug>.md`, only when the decision also has a record there>.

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

<!-- A decision with no second option has a Why line alone. -->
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
their types, by the type table of ak-dev-sync-changelog-from-branch: one per user-visible item in the spec's
"Behavioural changes"; internal items need none.>

## After the pull request

<!-- Only for a done item that can be checked only once the PR is open (a review trial, a CI result).
It is not an iteration and has no Progress line. Delete this section when there is no such item. -->
- **D<n>:** <the check, run by ak-dev-raise-pr when the PR is open>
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
3. Full path. For the iteration the requester named, or otherwise the first unticked line of `Progress` in
   `plan.md`:
   1. Read the spec sections the iteration cites.
   2. Implement the iteration.
   3. Run its `Verify`. On failure, fix and run again. After three failed runs with the same cause, stop with
      `State: blocked` and the output.
   4. Tick the line (`- [x]`).
   5. Commit the iteration, the tick included, with a Conventional Commits message that ends with the issue
      number, as in `feat(scope): what the iteration delivers (#492)`.
   6. With review stops on (`ak-dev-sdlc`, *Review Stops and Questions*), stop with `State: waiting-for-human`.
      Otherwise take the next line.
4. The Tests iteration runs the full suite (`cd ak-py && uv run pytest`) and `make lint-check-all` when the
   branch changes a file under `ak-py/` or `examples/` that is not Markdown. The other iterations run only their
   own `Verify`.
5. Short path. Implement from the issue: one step per `R`, within each `T`, with tests by
   `ak-dev-testing-conventions`. Then run `make lint-check-all` on the condition of step 4.
6. Review findings. When the branch has an open PR (`gh pr list --head <branch> --state open --json number`)
   whose review has open findings, they are the work. Read the newest review of `ak-dev-review-pr` and its
   inline comments. The rest of the discussion is read only when the requester names it. The step gives five
   filtered commands (SD34, SD39):

   ```bash
   # the newest review (the API lists the oldest first), then its inline comments
   gh api repos/{owner}/{repo}/pulls/<n>/reviews --paginate --jq '.[] | select(.body | test("^\\*\\*(Ready|Not ready)")) | {id, commit_id, body}' | tail -n 1
   gh api repos/{owner}/{repo}/pulls/<n>/comments --paginate --jq '.[] | select(.pull_request_review_id == <id>) | {path, line: (.line // .original_line), body}'
   # a finding that the summary links: #discussion_r<id> is an inline comment, #issuecomment-<id> a comment on the pull request, #pullrequestreview-<id> the summary of an earlier review
   gh api repos/{owner}/{repo}/pulls/comments/<id> --jq '{path, line: (.line // .original_line), body}'
   gh api repos/{owner}/{repo}/issues/comments/<id> --jq .body
   gh api repos/{owner}/{repo}/pulls/<n>/reviews/<id> --jq .body
   ```

   Fix each finding, run the checks of the code it touches, and commit with a message in the form of step 3. A
   finding that is wrong is not fixed: the report says why, for the requester to answer on the PR. A round
   that fixes nothing, because every open finding is wrong, names `ak-dev-review-pr` as next: a review of the
   same head withdraws what the answers reject.
7. A deviation from `spec.md` that is implementation level is written into `spec.md` (and `plan.md`) in the same
   commit and listed in the report. A design-level one follows the `design` row of `ak-dev-sdlc`, *Develop Sync*.
8. End of branch (the last plan iteration on the full path): run `ak-dev-sync-docs-from-branch`,
   `ak-dev-sync-skills-from-branch` and `ak-dev-sync-changelog-from-branch`. On the short path the one commit
   follows them, with a message in the form of step 3.
9. Self-check each `D` with the check in the spec's Done map, or with the item's own command on the short path.
   A `D` that fails is fixed and checked again, with the three-run limit of step 3, and the fix is committed with
   a message in the form of step 3. A `D` listed under After the
   pull request in `plan.md` is left to `ak-dev-raise-pr` (SD25).

**Output:** the iterations completed, the deviations, a table of each `D` with pass or fail.
`Writes: one commit per plan iteration, or one on the short path; one commit per round of review fixes; one commit per fix of step 9; one merge commit; an edit of the issue only to add a T, a D or an open question.`
`Stage: code`. The skill does not push and does not open a PR. A second bullet gives the two commands that
edit the issue (SD30).

**Next:** `ak-dev-raise-pr` when every `D` checked in step 9 passes, and after a round of review fixes, so that
the fixes reach the PR; otherwise this skill again.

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
   its ticked plan iterations name under `Closes`. A spec-only PR has none. A `D` listed under After the pull
   request in `plan.md` is checked once the PR is open: the first run leaves it unticked and says "checked once
   the pull request is open", and a later run verifies it (SD25).
3. A `D` that step 2 checked and whose check fails, or that has no evidence, stops the skill with
   `Next: ak-dev-implement-issue`. The
   exception is a `D` listed under After the pull request: it stays unticked, the description says what is still
   open, and the run goes on. A `D` is deferred only on the
   requester's word (`ak-dev-sdlc`, *Review Stops and Questions*): create a follow-up issue with
   `ak-dev-create-issue`, and mark the item in the issue as `(deferred to #<m>)`.
4. Run the consistency pass (`ak-dev-sdlc`, *Consistency*) and fix each stale artifact, a missing changelog
   fragment included (`ak-dev-sync-changelog-from-branch`). In each issue of the branch, tick its done items that
   passed:
   fetch the body with `gh issue view <n> --json body --jq .body > <file>`, edit the file, and send it with
   `gh issue edit <n> --body-file <file>`. Steps 3 and 11 edit an issue the same way.
5. Commit the changes of steps 1 to 4.
6. Write the title: Conventional Commits, `type(scope): description`, with `!` for a breaking change. A
   spec-only PR is titled `docs: add <documents> for #<n> <short title>`, where `<documents>` names what it adds:
   `design spec`, `implementation spec`, `plan`.
7. Write the body to a file from `mktemp`, by filling `.github/pull_request_template.md`, read at run time:
   - `Related Issues`: one line per issue of the branch, `Fixes #<n>` only when this PR completes every `D` of
     that issue; otherwise `Relates to #<n>`. The
     unused line is removed.
   - `Definition of Done`: each done item, ticked when verified and followed by "Evidence:" and its evidence.
     In a `partial` PR the items not checked stay unticked and say "not in this pull request".
   - `Deviations from the Issue or Spec`: each deviation, and each design decision marked `(assumed)`; or "None".
   - `Additional Notes`: the develop sync report.
   - A checklist or testing item that does not apply says so; it is not left unticked without a word.
   - A spec-only PR ticks "Documentation update" and says that the implementation follows in a later PR. A
     `research/` folder ships with the `design.md` it backs.
8. Changelog label: when the branch adds or changes no fragment under `changelog.d/` and the title type is `feat`, `fix`,
   `perf`, `refactor`, `build` or `chore`, the Changelog Check fails until a maintainer adds the `no-changelog`
   label: the skill asks for it under `Needs human`. When the PR exists,
   `gh pr view <number> --json labels --jq '.labels[].name'` shows whether the label is already set. When it
   is, nothing is asked. (A fragment that is missing is written in step 4, so that step 5 commits it.)
9. Push with `git push -u origin <branch>`. A rejected push stops the skill with `State: blocked`; it never forces.
10. When `gh pr list --head <branch> --state open --json number` returns a PR, refresh it with
    `gh pr edit <number> --title "<title>" --body-file <file>`. Otherwise create it with
    `gh pr create --base develop --head <branch> --title "<title>" --body-file <file>`.
11. Add the PR URL under References in each issue of the branch.

After the steps the skill says that it can be run again after review fixes: it syncs again and refreshes the
done list and the body.

**Output:** the PR URL, the done items with their evidence, the deviations.
`Writes: one merge commit; commits of its own fixes; a push of the branch; one PR created or edited; edits of the issue.`
`Stage: pull-request`. The skill never approves or merges.

**Next:** `ak-dev-review-pr`; `none` when the run pushed no new commit and the head commit already has its
review: a person merges the PR.

**`.github/pull_request_template.md`**

1. The comment at `:22` becomes:
   `<!-- Every PR needs an issue, except a PR opened by automation. Keep "Fixes" only when this PR completes the issue's definition of done; otherwise keep "Relates to". -->`
2. This block is inserted after the `## Changes Made` list (after `:32`), before `## Testing`:

   ```markdown
   ## Definition of Done
   <!-- Copy the done items from the issue. Tick each one that is verified and give its evidence (a test, a command or a file). Leave an item that this PR does not cover unticked and say so. -->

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
| Step 2 (`:67-92`) | The docs row (`:87`) is cut to: "`ak-dev-sync-docs-from-branch`: use its docs-surface map, the React landing and features pages included". The path table gains four rows (SD20) and a `changelog.d/` row. The rubric skills are loaded by what the PR changes, as specified below (SD28). |
| Step 3 (`:94-121`) | Change as specified below. |
| Step 4 (`:123-186`) | Dimensions 1 to 6 keep their numbers. Additions to 2 and 3, cuts in 5, and new dimensions 7, 8 and 9, as specified below. |
| Step 5 (`:188-196`) | Add the three checks specified below. |
| Step 6 (`:198-200`) | Add the re-review rules specified below. |
| Step 7 (`:202-237`) | Replace the comment rules, the severity definitions and the summary rule as specified below. The request, the comment shape and the summary shape move to `review-format.md` (SD26). |
| `## Output Expectations` (`:239-248`) | Rename to `## Output`. Keep items 1 to 6; item 3 adds the status of earlier findings. The CI status belongs here and not in the posted review. Add the line `Writes: one review.` End with the handover block; `Stage: review`, the review URL under `Wrote`, and an open `[question]` under `Needs human`. |
| (new) `## Next` | `ak-dev-implement-issue` when a `[blocker]` or a `[suggestion]` is open; otherwise `none`. |
| `## Common Pitfalls` (`:250-269`) | Delete (SD7). |

Description:

```text
Review a GitHub pull request against its linked issue, its spec documents, and Open Agent Kernel's
architecture, code quality, testing and security rules, then post the findings to the PR as one
review. Use this skill when given a PR number or URL to review, e.g. "review PR 342" or "run a
review on https://github.com/yaalalabs/agent-kernel/pull/342".
```

**Step 1**

1. The metadata call becomes:
   `gh pr view <N> --json number,title,body,author,baseRefName,headRefName,headRefOid,state,isDraft,additions,deletions,changedFiles,closingIssuesReferences,url`
2. The file list comes from
   `gh api repos/{owner}/{repo}/pulls/<N>/files --paginate --jq '.[] | "\(.status) \(.filename)"'`, which gives
   each file with its status (`added`, `modified`, `removed`, `renamed`). The `files` field of `gh pr view` stops
   at 100 and is not used.
3. Earlier reviews, inline comments and the discussion are fetched with three filtered calls (SD34). Each names
   the fields the review uses. `STRIP` removes HTML comments and `<picture>` blocks from every body, and the
   `<details>` blocks that start a line from a bot's body only: a person's `<details>` block can hold the
   finding itself (SD39). An inline comment carries `review`, the id of its review. A review with an empty
   body is left out. `gh pr view <N> --comments` is not used. Before these calls the step records the time
   as `<T>`, with `date -u +%Y-%m-%dT%H:%M:%SZ`, for Step 6.

   ```bash
   STRIP='def clean: (.user.type == "Bot") as $b | .body | gsub("<!--[\\s\\S]*?-->|<picture>[\\s\\S]*?</picture>"; "") | if $b then gsub("(^|\\n)<details>[\\s\\S]*?</details>"; "") else . end;'
   gh api repos/{owner}/{repo}/issues/<N>/comments --paginate --jq "$STRIP .[] | {user: .user.login, body: clean}"
   gh api repos/{owner}/{repo}/pulls/<N>/comments --paginate --jq "$STRIP .[] | {id, review: .pull_request_review_id, user: .user.login, path, line: (.line // .original_line), commit_id, body: clean}"
   gh api repos/{owner}/{repo}/pulls/<N>/reviews --paginate --jq "$STRIP .[] | select(.body != \"\") | {id, user: .user.login, commit_id, body: clean}"
   ```
4. The linked issues are the numbers in `closingIssuesReferences` plus each `#<n>` in the PR body that follows
   `Fixes`, `Closes`, `Resolves`, `Relates to` or `Related to` (any case). Each is read with
   `gh issue view <n> --json number,title,body,state`, before any code.
5. Diff and freshness: after fetching the PR head, run `git fetch origin <base>` and
   `BASE=$(git merge-base origin/<base> pr/<N>)`. The diff is `git diff "$BASE" pr/<N> --diff-filter=a`, which
   leaves out the added files: an added file is read once, in full, with `git show pr/<N>:<path>`, because its
   diff is the same text again. `gh pr diff <N>` is not used. `git diff --name-only "$BASE" origin/<base>` lists
   what the base branch changed since, and a file in both that list and the PR's file list is a stale file.
6. Coverage: every changed source file is read in full. When that is not possible, the files or directories
   left unread are recorded for the summary.
7. CI: `gh pr checks <N> --json name,bucket --jq '[.[] | select(.bucket != "pass" and .bucket != "skipping")] | group_by(.bucket)[] | if .[0].bucket == "pending" then "pending \(length) jobs" else .[] | "\(.bucket) \(.name)" end'`
   prints each failed job and one count of the jobs still running, and nothing when all passed. The review
   does not wait for them (SD39).
8. `Relates to` marks a partial PR, which claims only the done items its description ticks.

**Step 2**

1. `ak-dev-code-quality` is loaded always. `ak-dev-architecture` and `ak-dev-testing-conventions` are loaded
   when the PR changes a file that is not Markdown under `ak-py/`, `examples/` or `ak-deployment/` (SD39). A PR
   with spec documents and no
   such file loads `ak-dev-architecture` without its reference files, for its House Patterns for New Features
   section (SD28, SD35).
2. A rubric skill that the PR itself changes is read from the base branch. The two rubric skills say which of
   their reference files to read for the change (SD35).
3. New row in the path table: `changelog.d/` (repo root) to `ak-dev-sync-changelog-from-branch`.
4. The docs row matches `docs/` except `docs/specs/`: a spec document alone does not load the docs sync skill.

**Step 3** (spec documents). The per-document rules are those of `ak-dev-write-spec`; the altitude paragraph
(`:100-104`) is cut to one sentence per document. Added checks:

1. Format: a `design.md` with no `- **Status:**` line, or a `spec.md` or `plan.md` with no `- **Follows:**` line,
   predates this format. A spec set with such a document is judged by the altitude rules and by the three items
   that follow these checks (claims, the document itself, the requirements checklist) only: checks 2 to 6 are
   skipped, and the summary rows that depend on them say `n/a: predates the format`.
2. `Status`: when the issue says `Review stops: each step`, a `spec.md` beside a `design.md` that is not
   `Approved` is a finding. Otherwise an unapproved design is a row in the summary table, not a finding.
3. Each design decision has a `Rejected` line, or a `Why` line when it had no second option (SD27). Decisions
   marked `(assumed)` are listed in the summary for the person who approves.
4. Each done item is checkable, and the list is identical to the issue's, tick marks aside. Issues that share a
   design are compared as one list.
5. Length: a `design.md` over 300 lines with no `Length` line in its header is a `[suggestion]`.
6. IDs trace end to end: each issue `R` and `T` is cited by a requirement in `design.md`; each `D` is in the
   spec's Done map and in exactly one plan iteration, or under After the pull request.

A failed check 3, 4 or 6 is a `[suggestion]`. The factual claims of the documents are verified against the merge
base (`$BASE` of Step 1), not against the PR head.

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
   - Every `D` that the PR ticks is re-checked by reading: the test exists and asserts the behaviour, the file
     exists, CI ran the command and passed. `Done items verified` counts those. A ticked item that states no
     evidence is a `[suggestion]`. A ticked item whose evidence does not hold is a `[blocker]`.
   - A PR that says `Fixes #<n>` and leaves a `D` unmet is a `[blocker]`: merging would close the issue early.
   - No linked issue is a `[blocker]` in the summary, unless `author.is_bot` is true.
   - An issue with no `R` or `D` items predates the structure: the PR is checked against its stated
     requirements or acceptance criteria, and the summary says so. That is not a finding.
6. New `### 9. Consistency`: the pairs of `ak-dev-sdlc`, *Consistency*. Each mismatch is a finding that names
   the stale artifact and the edit to make. A title type that does not match the change (a `docs:` title on a
   behaviour change) and a description that lists changes the diff does not contain are findings.
7. A stale file from Step 1 is one `[suggestion]` in the summary that asks for a develop sync and lists the files.
8. Dimension 6 (Spec conformance): when the spec documents are not in the PR, they are on the base branch under
   `docs/specs/<issue-number>-<short-title>/` for the issue the PR implements, and the requirements checklist
   is extracted from them first.

**Step 5** gains three checks, run before posting:

1. Sibling sweep: for each finding, look for the same defect in the sibling adapters, variables and code paths,
   and list each hit in the comment's `Also at` line.
2. Assurances: a statement that something is safe, covered or absent passes the same verification as a finding,
   or is removed from the review.
3. Read-cold test: can the author tell what is wrong and what to change from this comment alone? A comment
   that fails is rewritten, not lengthened.

**Step 6** runs the three comment and review calls of Step 1 again, with
`.[] | select((.updated_at // .submitted_at) > "<T>")` in place of `.[]`, and its checks call: other reviewers
post and CI finishes while a review is written, and only what changed since `<T>` is new (SD39). A skipped
finding is still open, also when its thread is resolved: it counts under its tag for the
first line of the summary, and the summary links it under `Open from other reviewers`.

It also gains re-review. An earlier review whose body opens with `**Ready` or `**Not ready`, or whose inline
comments open with a severity tag, is an earlier pass of this skill. When one exists:

1. Each earlier finding gets one status: `fixed` (the code at the head no longer has the problem, verified by
   reading it and not by the author's reply), `open`, or `withdrawn` (the reply shows the finding was wrong).
2. The new review covers `git diff <E> pr/<N> -- <the file list of Step 1>` in full, on every dimension, where
   `<E>` is the `commit_id` of the earlier review. Without the file list, a merge of the base branch since that
   review enters the diff. Inside a file of the PR, a hunk that
   `git diff $(git merge-base <E> "$BASE") "$BASE" -- <file>` also shows came in with such a merge and is not
   the PR's (SD39). Step 1 says that on a re-review the diff and the files to read are these.
3. An `open` finding is not posted again. The summary lists it with its link.

**Step 7**

1. Severity, replacing `:230-234`:
   - `[blocker]`: wrong behaviour, data loss, a security defect, a clear architecture violation, or no linked
     issue, whatever the size of the fix.
   - `[suggestion]`: should change, does not block merging.
   - `[nit]`: a trivial fix. The comment is its first line only, with a suggestion block when one fits.
   - `[question]`: one question the author can answer in a line. The first line is the question.
2. The request example (`:208-224`), the comment rules (`:235-236`) and the description of the summary (`:212`)
   leave `SKILL.md`. In their place: the request is written to a file from `mktemp` and submitted with
   `gh api repos/{owner}/{repo}/pulls/<N>/reviews --input <file>`, followed by the sentence "The request, the
   shape of a comment with its example, and the shape of the summary are in `review-format.md`, beside this
   file. Read it before writing the first comment." (SD26)
3. A CI failure that the PR did not cause, or whose cause is not known, is not triaged in the posted review. The
   `CI` row names the failing jobs.
4. Unchanged: one review, `event: COMMENT`, line anchoring rules (`:228-229`, `:237`).

**`review-format.md`** (a reference file: H1 `# Review Format`, no frontmatter). It holds the one example pair of
the review skill (SD9), and its first-line rules follow SD21.

The text below is the text of `review-format.md` as written, with each H2 name shown in bold.

The request, the comment shape and the summary shape for a review, read from `ak-dev-review-pr`, Step 7.

**The request**

```json
{
  "commit_id": "<the commit that was read: git rev-parse pr/<N>>",
  "event": "COMMENT",
  "body": "<the summary, in the shape below>",
  "comments": [
    {
      "path": "ak-py/src/agentkernel/core/session/redis.py",
      "line": 42,
      "side": "RIGHT",
      "body": "**[blocker]** <first line>\n\n- When: <case>\n- Why: <cause> (`path:line`)\n- Fix: <change>"
    }
  ]
}
```

**A comment**

A comment covers one problem. It has a first line, then at most four labelled lines, each one sentence, with no
nested bullets:

```markdown
**[blocker]** <what goes wrong and for whom, in plain words, 120 characters at most>

- When: <one concrete case: the input and the wrong result>
- Why: <the cause> (`path:line`)
- Fix: <the change to make>
- Also at: <other locations with the same problem>
```

- The first line states the effect, not the mechanism, and holds at most one code name. The 120 characters do not
  count the tag.
- `When` is used for behaviour problems. `Also at` is used only when the sibling sweep finds hits.
- `Fix` is a GitHub suggestion block instead of a sentence when the fix replaces exactly the commented lines.
- A `[nit]` is its first line only, with a suggestion block when one fits. A `[question]` may add a `Why` line.
- No private shorthand: a spec ID, phase name or abbreviation is followed by what it is.
- The rules of `ak-dev-sdlc`, *Writing Rules*, apply.

Example:

```markdown
Bad: **[suggestion]** The answer's `issued_token_type` is never read, and `token_type` is kept but never
reaches the tool, so an ID token, an `N_A` grant or a DPoP-bound token is handed out as a bearer access
token. (followed by nested Why and Suggestion bullets, 1,057 characters in all)

Good: **[blocker]** A token of the wrong kind can reach a tool as a normal access token.

- When: the token server answers with an ID token, and the tool still sends it as `Authorization: Bearer`.
- Why: the exchange never reads the kind of token returned (`issued_token_type`).
- Fix: refuse an answer whose token kind is not the one requested.
```

**The summary**

Sections with nothing to say are left out, except the first line, the table and `Not reviewed`:

```markdown
**<Ready | Not ready>: <what blocks it, or what is left>.**

| Check | Result |
|---|---|
| Issue linked | <#n, or none> |
| Design approved | <yes, no, no spec set, or n/a: predates the format> |
| Done items verified | <n of m, or n/a> |
| Consistency | <ok, or n mismatches> |
| Spec conformance | <ok, n deviations, or n/a> |
| CI | <passing, pending, or failing: job names> |

**Findings without a line anchor**

1. **[suggestion]** <first line, in the comment shape>
   - Why: <...>
   - Fix: <...>

**Earlier findings:** <n fixed, n open (links), n withdrawn>

**Open from other reviewers:** <links to the findings that this review skipped as duplicates>

**Assumed decisions:** <DD ids, for the approver>

**Not reviewed:** <files or areas, or "nothing: every changed file was read">
```

- The first line says `Not ready` when a `[blocker]` is open, from this review, an earlier one or another reviewer,
  and names what blocks it.
- Otherwise it says `Ready`, followed by what is left: `no findings`, or the count by tag (`2 suggestions, 1 nit`).
  The count includes earlier findings still open and findings skipped as duplicates.
- A row may add a short reason after its value (`n/a: the issue predates the done-item structure`).

Word budget for `SKILL.md` (today 3,794, cap 3,794), by section, as targets:

| Section | Today | Target | As built |
|---|---|---|---|
| Frontmatter, title, intro, Goal, Inputs, Preconditions | 284 | 270 | 250 |
| Step 1 | 189 | 290 | 476 |
| Step 2 | 421 | 370 | 331 |
| Step 3 | 694 | 520 | 513 |
| Step 4 | 1,174 | 1,330 | 1,343 |
| Step 5 | 80 | 170 | 151 |
| Step 6 | 48 | 130 | 262 |
| Step 7 | 354 | 520 | 290 |
| Output, Next | 131 | 110 | 177 |
| Common Pitfalls | 419 | 0 | 0 |
| Total | 3,794 | 3,710 | 3,793 |

`review-format.md` has 599 words against a cap of 600, so the two files have 4,392 together, 598 more than the
one file had. The filtered commands (SD34) added 160 words to Steps 1, 2 and 6. Steps 1 and 6 are over their targets,
and the room left by Steps 3 and 7 pays for it. The decision records (SD37) added 55 words to Steps 3 and 4, and
the shorter description (SD36) took 52 from the frontmatter. The fixes of SD39 added 79 words to Steps 1 and 6
and cut 35 from the intro, Steps 2 and 4 and Output, which leaves one word under the cap. The rules added after the trial reviews (SD29) took `SKILL.md` past its cap with the format inside
it, and the format moved out (SD26). T4 and D3 cap each file on its own (DD15 of `design.md`, decided when
the two files had 4,158 words, 364 more).

When `SKILL.md` is over the cap, cut in this order: restated rules in Step 3, explanation in Step 2, explanation
in dimension 1. No rule of this spec is dropped to fit.

Beyond the change table, these clauses of today's file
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
| G7 | the comment and summary shapes of `review-format.md`; Step 7 item 3 (CI failures); Step 5 check 3 (read-cold test) |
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
   items into the PR description and tick each verified one with its evidence (a test, a command or a file). In
   a PR that says `Relates to`, an item it does not cover stays unticked and says so".

**`DEVELOPER_GUIDE.md`**, `### Development Workflow` (`:149`)

1. Insert a new step 1 and renumber the seven existing steps to 2 to 8: "1. **Start from an issue**" with the
   body "Every pull request needs a GitHub issue with requirements and a definition of done (pull requests
   opened by automation excepted); see [CONTRIBUTING.md](CONTRIBUTING.md#before-submitting)."
2. `feature/your-feature-name` becomes `feature/123-your-feature-name` in all three places of the file, and in
   the push step of `CONTRIBUTING.md` (`:150`). The two `git checkout -b` lines end with the comment
   `# 123 is the issue number`. A placeholder in angle brackets would be read by the shell as a redirection.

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

1. `:149` becomes: "- Reference the issue number: `feat: add telegram integration (#123)`. A PR opened by
   automation may have none".
2. After the heading `## Pull Request Process` (`:152`) insert: "Use `ak-dev-raise-pr` to raise a PR. It merges
   `develop`, verifies the issue's definition of done, and fills the PR template by the rules below. Every PR
   needs an issue, except one opened by automation (`ak-dev-sdlc`, *Issue Gate*)."
3. `:173` becomes: "- **Fill in the PR template**: description, type of change, the definition of done with
   evidence, deviations, testing done".

**`.agents/skills/ak-dev-sync-changelog-from-branch/SKILL.md`**

1. `:38-39`: "If there is no issue, the fragment is an orphan (Step 5)." becomes "Every PR has an issue
   (`ak-dev-sdlc`, *Issue Gate*); only a PR opened by automation can lack one, and its fragment is then an
   orphan (Step 5)."
2. `:98`: "- No issue:" becomes "- No issue (automation PRs only):".
3. `:37`: "the issue the PR fixes (`Fixes #N` in the PR body)" becomes "the issue the PR fixes or relates to
   (`Fixes #N` or `Relates to #N` in the PR body)".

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

**`changelog.d/README.md`** and **`scripts/changelog_fragments.py`** (found by the review of the PR; DD16)

1. `changelog.d/README.md:13`: "- A PR with no issue uses" becomes "- A PR opened by automation that has no
   issue uses".
2. `scripts/changelog_fragments.py:179`, in the message the Changelog Check prints when a fragment is missing:
   "a PR with no issue uses" becomes "a PR opened by automation that has no issue uses". No
   logic changes, and `scripts/test_changelog_fragments.py` passes as it is.

Verified unchanged: `changelog-check.yaml` and `pr-title-check.yaml` read none of the changed text; the first
paragraph of *House Patterns for New Features* in `ak-dev-architecture` stays true; `scripts/update_skills_version.py`
scans `SKILL.md` and `evals.json` under `ak-py/src/agentkernel/skills/` only, so the template files and the reference
files of the dev skills do not affect it; no test under `ak-py/tests` reads `.agents/skills/`. The two sync skills and
the prompt of `auto-sync-skills-docs.yaml` name no individual flow skill. They change only where SD35 and SD36 say.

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
12. The docs call the no-issue changelog fragment form an automation-only form, and so does the message the
    Changelog Check prints when a fragment is missing.
13. A plan may list done items under After the pull request. Such an item is in no iteration, and
    `ak-dev-raise-pr` verifies it once the PR is open (SD25).
14. `ak-dev-review-pr` loads the architecture and testing rubric skills only for a PR that changes code (SD28),
    and reads a rubric skill that the PR changes from the base branch.

**Non-changes:** the `docs/specs/` location and folder naming; the file names `design.md`, `spec.md`, `plan.md`
and `research/`; the 60 existing spec folders; the severity tag names; one review with `event: COMMENT`; the
front matter of the issue templates; every CI workflow; the logic of `scripts/changelog_fragments.py`, which
still accepts `+<slug>` fragments; the bundled skills under `ak-py/src/agentkernel/skills/`.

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
  - T1 said "the same five parts" and was reworded on 2026-12-09 to name numbered steps (DD14 of `design.md`).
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
    Verify line (`templates/plan.md`), review comment (`ak-dev-review-pr/review-format.md`).
- **SD10: `DEVELOPER_GUIDE.md` and `CONTRIBUTING.md:106-107` are added to the surfaces.**
  - Why: both tell a contributor how to start work or name a PR with no issue; `design.md` now lists them.
- **SD11: The new review dimensions are numbered 7, 8 and 9.**
  - Rejected: placing Security after Correctness (the references to "dimension 6" would all change).
- **SD12: The develop sync counts the commits behind before it checks for a clean tree.**
  - Why: a branch that is up to date needs no merge, so uncommitted work is no obstacle.
- **SD13: A merge conflict that needs a decision ends with `git merge --abort`.**
  - Rejected: leaving the merge in progress (a later run, or a person, would find a half-merged tree).
- **SD14: On the short path, stage 6 decides whether stage 5 is finished** (rules 10 and 11 of `routing.md`).
  - Why: with no `plan.md` there is no artifact that says the code is complete; the done-item check is the test.
- **SD15: IDs are unique across #881 and #882, and each issue holds its own subset.**
  - Chosen: the split in the table under "Issues #881 and #882"; the `D` IDs and texts are those of `design.md`.
  - Rejected: each issue numbering from 1 (`design.md` and the PR would need "#881 D1" everywhere, and the `D`
    IDs of the approved design would change).
- **SD16: `design.md` of this folder cites the issue IDs once per Requirements area**, in a `Covers:` line.
  - Why: the issues get their IDs after the design was approved, and each `R` maps to a whole area.
  - Rejected: a citation on every requirement bullet (about 90 bullets, for the same information).
- **SD17: The develop sync procedure is a reference file, `ak-dev-sdlc/develop-sync.md`.**
  - Why: it is about 500 words that are needed at three points only. `SKILL.md` keeps when the sync runs and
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
  - Chosen: `Not ready` when a `[blocker]` is open, from this review, an earlier one or another reviewer;
    `Ready` otherwise, followed by `no findings` or the count of findings by tag.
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
  - Left as designed: one commit ends the short-path code stage (SD14). The other point left then, that an open
    PR always routes to the review stage, changed on 2026-12-09 (SD24).
- **SD24: Routing is a reference file, `ak-dev-sdlc/routing.md`.**
  - Chosen: eleven rules. Rule 1 is the issue gate. Rules 2 to 5 apply when a PR is open, and are read before
    the documents: an unreviewed head commit routes to the review stage; a head whose review says `Not ready`
    or counts a suggestion routes to the code stage, or to the pull request stage when the fixes are committed
    and not pushed; a reviewed PR with an unticked done item that is not marked "not in this pull request"
    routes to the pull request stage; any other reviewed PR routes to no stage (a person merges it). Rules 6
    to 11 apply when no PR is open (SD31).
  - Why: a stage report names the next skill in its handover block, so the rules are read only when a run
    starts from an issue number alone. With the three rules above they no longer fit under the 1,700-word cap
    of `SKILL.md`.
  - Rejected: an open PR always routes to the review stage (a head that is already reviewed would be reviewed
    again, and nothing would route to the fixes).
- **SD25: A done item that needs the open PR is listed under `## After the pull request` in `plan.md`.**
  - Chosen: the section is not an iteration and has no `Progress` line. `ak-dev-implement-issue` leaves its
    items alone. `ak-dev-raise-pr` leaves them unticked on the run that opens the PR and verifies them on a
    later run.
  - Rejected: an iteration after the sync iteration, as the plan of this change had. Its `Progress` line could
    not be ticked before the PR existed, and `ak-dev-raise-pr` treats a plan with an unticked line as `partial`.
- **SD26: The format of the posted review is a reference file, `ak-dev-review-pr/review-format.md`.**
  - Chosen: the request, the comment shape with its example pair, and the summary skeleton with its first-line
    rules, capped at 600 words. `SKILL.md` keeps the posting rules and the severity tags.
  - Why: the format is read once, when the review is written, and the rules of SD29 took `SKILL.md` past 3,794
    words with the format inside it.
  - Rejected: cutting about 360 words of review rules to stay in one file. T4 and D3 named one file and were
    reworded on 2026-12-09 to name both (DD15 of `design.md`).
- **SD27: The review checks a design decision for a `Rejected` line, or for a `Why` line when it had no second
  option.**
  - Why: the decision sentence states what was chosen, so a `Chosen` line is not required, and some decisions
    had no second option to reject.
  - Rejected: `Chosen` and `Rejected` on every decision (a decision with one option would invent a rejected one).
- **SD28: `ak-dev-review-pr` loads its rubric skills by what the PR changes.**
  - Chosen: `ak-dev-code-quality` always; `ak-dev-architecture` and `ak-dev-testing-conventions` when the PR
    changes a file under `ak-py/`, `examples/` or `ak-deployment/`; the House Patterns section alone for a PR
    of spec documents with no such file.
  - Why: the two skills have 34,756 and 19,344 words, and a PR of skills, docs or workflows uses neither.
  - Rejected: all three for every PR, as today.
- **SD29: The skills were run on two PRs on 2026-12-09 (#1062, the PR of this change, and #1040), and the gaps
  found were closed in the skill text.** The sources are the two reviews, what the two reviewing agents reported
  about the skill, and the automated review on #1062.
  - `ak-dev-sdlc`: an issue is found by any one number of a shared branch or folder name; every issue of a
    shared name is read, and an ID that two of them use is cited with its issue number; an issue with no `R` or
    no `D` item is completed; a new run does not stand for the approval of `design.md`; the done list is
    identical "tick marks aside"; the PR description is also checked against the issue; a skill that the gate
    starts makes its own listed writes; a session is interactive unless its harness says otherwise; the
    handover block can say `Issue: none`; routing (SD24).
  - `develop-sync.md`: the impact set is built and classed before the merge, and the merge message names it; on
    the short path an open question goes into the issue; the test command selects by package name (replaced by
    the full suite, SD31); `make
    lint-check-all` runs only when the branch changes code.
  - `ak-dev-create-issue`: a rejected `--type` is followed by a search, because the failed call may have
    created the issue.
  - `ak-dev-implement-issue`: the requester can name the iteration; a failed `D` is fixed and checked again;
    `Next` is `ak-dev-raise-pr` after a round of review fixes.
  - `ak-dev-raise-pr`: a changed fragment counts for the changelog label; After the pull request (SD25).
  - `ak-dev-write-spec` and its templates: SD25 and SD27; the plan template names the changelog types by the
    type table of `ak-dev-sync-changelog-from-branch`.
  - `ak-dev-review-pr`: SD26 to SD28; CI that is still running is reported as pending; a `Relates to` PR is
    partial; a document that predates the format skips the format checks; claims are verified against the merge
    base; the specs of an implementation PR are read from the base branch; only the done items the PR ticks are
    counted; comments are fetched again before posting, and a blocker of another reviewer counts for the first
    line; the request file comes from `mktemp`.
  - Surfaces: the automation exception is stated wherever "every PR needs an issue" is (the PR template,
    `DEVELOPER_GUIDE.md`, `ak-dev-code-quality`); `changelog.d/README.md` and the Changelog Check message name
    automation PRs; the PR template and `CONTRIBUTING.md` say that an item a PR does not cover stays unticked.
  - Left as they are: the 12 `ak-dev-new-*` checklists do not get the automation-only fragment form back (a
    person following a checklist always has an issue), and `ak-py/README.md` does not state the automation
    exception (its reader is a contributor, not automation).
  - A second cold read, by a fresh agent against ten scenarios on the changed rules, led to these: the lint
    condition reads one way only ("a file under `ak-py/` or `examples/` that is not Markdown"); a file of the
    impact set that fits no class needs no action; a local branch line and its `origin/` copy are one branch,
    and the spec folder is read on that branch; a session is unattended when the prompt that started it says so;
    the rule for a reviewed head in `routing.md` as in SD24; the words for an unticked After the pull request item and the `none`
    value of `Next` in `ak-dev-raise-pr`; the docs row of the review excludes `docs/specs/`; one document that
    predates the format switches the format checks off for its whole spec set; a `[nit]` may carry a suggestion
    block. Left as they are: a `Not ready` line names what blocks it and carries no count, and a `Why` line
    alone does not forbid a `Chosen` line.
- **SD30: A step that reads or writes GitHub carries its `gh` command** (asked for by the maintainer on
  2026-12-09, so that a run does not spend calls on working a command out).
  - Chosen: the command is written in the step that uses it, with the exact fields. Added: the repository check,
    the list of issue types and the read of an existing issue in `ak-dev-create-issue`; the lookup of the open
    PR and `--paginate` on its reviews and comments in `ak-dev-implement-issue` (a page holds 30 entries); the
    label check in `ak-dev-raise-pr`; and, wherever a skill edits an issue body, the pair
    `gh issue view <n> --json body --jq .body > <file>` and `gh issue edit <n> --body-file <file>`
    (`ak-dev-write-spec`, `ak-dev-implement-issue`, `ak-dev-raise-pr`).
  - `ak-dev-create-issue` lists the issue types before it creates, and passes `--type` only for a type in the
    list. The search after a rejected `--type` stays for a call that fails all the same.
  - Each command was run against the repository on 2026-12-09 (the read ones), or checked against
    `gh <command> --help` of gh 2.96.0 (the write ones).
  - Unchanged: `ak-dev-review-pr`, `ak-dev-sdlc` and `routing.md` already give a command for each GitHub step.
  - Rejected: one command sheet in `ak-dev-sdlc` (it is 8 words under its cap, and a step would point to a
    second place). The pair is repeated in three skills because it is a command, not a rule.
- **SD31: The automated review of commit `2acee113c` (2026-12-09) raised eleven findings. Each was checked
  against the files, each holds, and each is fixed.**
  - `routing.md`: the rules for an open PR come before the rules for missing documents, so a PR that holds
    only `design.md` is reviewed before `spec.md` is written. A reviewed PR whose open done items are all marked
    "not in this pull request" routes to no stage: a person merges it, and the later documents or iterations
    start after the merge or on the requester's word. Before, an unticked plan iteration sent a reviewed
    partial PR back to the code stage.
  - `develop-sync.md`: the stop of the `design` class comes once every file has had its action, because the
    next run finds `develop` up to date and would skip what was left. Before a PR the full suite runs when the
    branch changes a file under `ak-py/` that is not Markdown. Selecting with `-k <pkg>` (SD29) missed tests
    whose names do not hold the package name, such as `ak-py/tests/test_sqs_handler.py` for `deployment`.
  - `ak-dev-review-pr`: the request carries `commit_id`, the commit that was read, because GitHub binds a
    review without it to the newest head and `routing.md` would take an unread commit as reviewed. A finding
    skipped as a duplicate counts under its tag for the first line, whatever its grade and also when its
    thread is resolved. Before, only a blocker did, and the line could say `Ready` over open suggestions.
  - `ak-dev-create-issue`: an edit adds `--type` only for a type the repository lists.
  - `ak-dev-sdlc`, *Issue Gate*: an `R` or `D` item counts when it is filled. The templates ship an empty `R1`
    and `D1` line, which the gate took for an item. This closes a thread of the first automated review that
    was still open.
  - `ak-dev-implement-issue`: a fix made by the self-check of step 9 is committed, so that `ak-dev-raise-pr`
    finds a clean tree.
  - `ak-dev-raise-pr`: the stop for a `D` without evidence applies to the items the run checked. An After
    the pull request item that is still open stays unticked with what is open, and the PR is refreshed.
  - `DEVELOPER_GUIDE.md` and `CONTRIBUTING.md`: the branch examples are runnable (`feature/123-your-feature-name`).
  - `changelog.d/README.md` and the Changelog Check message: the form without an issue number is for an
    automation PR that has no issue.
- **SD32: A step that edits "the issue" edits each issue of the branch** (three findings of the automated review
  of commit `d00139a0b`, 2026-12-09; each holds).
  - `ak-dev-raise-pr` ticks the done items in the issue that holds them, writes one `Fixes` or `Relates to` line
    per issue, by the done items of that issue, and adds the PR URL to each issue.
  - `ak-dev-write-spec` adds the spec folder to each issue of the spec set, and an agreed item change goes into
    the issue that holds the item.
  - Why here and not in `ak-dev-sdlc`, *Issue Gate*, which says that every issue of the branch is read: that
    file is 6 words under its cap.
- **SD33: A fresh agent applied the reordered `routing.md` to 14 scenarios on 2026-12-09 and named the intended
  stage in each.** Its report led to these wording changes:
  - The two cases that stood after the rules are now read in order: a closed issue is checked before rule 1,
    and the wait for a design approval is part of rule 7.
  - Rule 3 names the newest review that covers the head, shows a first line that counts a suggestion, and says
    that the commit the PR head lacks is on the local branch.
  - Rule 5 no longer says "or earlier on the requester's word": no rule named the stage for that case, and a
    requester who wants an iteration early names it.
  - Left as they are: on the short path one commit ahead routes to the pull request stage, where the done
    items are checked (SD14); an After the pull request item that waits for a person routes to the pull
    request stage on every run, which reports what is needed.
- **SD34: The token rules are a reference file, `ak-dev-sdlc/token-use.md`, and the commands that fetch the most
  are filtered in the step that runs them.** Measured on 2026-12-09 as characters divided by 3.5. No tokenizer
  was run, so each size is approximate and the ratios are reliable.
  - The flow skills are small: no stage loads more than 11,000 tokens of them (the plan stage).
  - The two long rubric skills are the fixed cost of a stage. `ak-dev-architecture` has about 79,000 tokens and
    `ak-dev-testing-conventions` about 41,000, of which its `Test File Organization` catalogue has 33,000.
    Loaded whole, they bring the design stage to 89,000 tokens of skill text, the spec stage and the review of
    a code PR to 135,000, and the code stage to 141,000. Read by section (rule 1 of the file), the two have
    about 25,000.
  - The review fetch is the largest cost that varies. On PR #1062 the calls of Step 1 returned about 316,000
    tokens unfiltered and about 53,000 filtered: inline comments 152,000 against 7,900; reviews 35,000 against
    5,400; `gh pr view --comments` 25,000 against 400 for the issue comments; `gh pr diff` 99,000 against 39,000
    for the diff without the added files; `gh pr checks` 4,900 against 35.
  - A re-review diff between two commits of that branch spans 242 files and 15 MB, because `develop` was merged
    in between. Limited to the files of the PR it has 25 files and 180 KB.
  - Chosen: one reference file of six rules, cited from each step that loads a long skill; the filtered commands
    written into `ak-dev-review-pr` Steps 1 and 6, `ak-dev-implement-issue` step 6 and `routing.md`.
  - Rejected: the rules as a section of `ak-dev-sdlc`, which is at its cap. Also rejected for this change:
    splitting the two long skills into a short `SKILL.md` and reference files. Other skills cite their sections
    by name and neither issue asks for it, so it was left for an issue of its own. The requester asked for it the same day: SD35.
  - The newest review in `ak-dev-implement-issue` step 6 is taken with `| tail -n 1` and not with `last` inside
    the jq filter: `--paginate` applies the filter to each page, so a PR with more than 30 review records (a
    reply in a thread is one) would print one result per page.
  - Each command was run on PR #1062 as the file has it.
  - A fresh agent applied the file and the changed steps to six scenarios on 2026-12-09 and named the intended
    reads and commands in each. For a fix in one package it read about 32,000 tokens of the two long
    skills, 28,000 under the final wording, against 120,000 for the two whole. Its report led to these wording changes: `Directory Structure` is read for an added file that is not
    a test; a section is matched by a changed file, a folder that holds one, or the subject of the change; the
    catalogue of test files is read only at the lines a search for the folder prints; rule 3 names the two
    diffs apart; the re-review diff takes its file list from Step 1; the commands of the implement step cover a
    linked finding that is a comment on the PR.
- **SD35: `ak-dev-architecture` and `ak-dev-testing-conventions` keep their long sections in reference files
  (on the requester's word, 2026-12-09; DD17 of `design.md`).**
  - `ak-dev-architecture/SKILL.md` keeps the design principles, the house patterns, a pointer to the decision
    records and a table of its reference files: about 4,000 tokens, from 78,700. The other 17 sections are 17
    files under `references/`, one per section, with *Request/Reply Model*, *Tools* and *Hooks* in one file. The
    table gives each file's content and the change that calls for it.
  - `ak-dev-testing-conventions/SKILL.md` keeps the test patterns: about 5,300 tokens, from 41,400. The table
    of test files (32,000 tokens) is `test-files.md`, which a run searches and never reads whole, and the
    *CI/CD Workflows* section is `ci-workflows.md`.
  - The text moved as it was. A script compared every line of the two files at commit `f979248a7` with the new
    files: none is missing. Five sentences changed, each a pointer to a section that is now a file.
  - Rule 1 of `token-use.md` is now one sentence about reference files, and the pointers to it in
    `ak-dev-implement-issue`, `ak-dev-write-spec` and `ak-dev-review-pr` Step 2 are gone: each rubric skill says
    itself what to read. With rule 1 as SD34 had it, a run listed the sections and chose line ranges each time,
    and a skill started as a skill still loaded whole.
  - Citations that named a moved section now name its file: `ak-dev-new-queue-transport`,
    `ak-dev-new-authorizer`, `ak-dev-new-identity-provider`, `ak-dev-new-secret-provider`.
  - So that the files stay split, `ak-dev-sync-skills-from-branch`, `ak-dev-sync-skills-and-docs-from-commit`
    and the prompt of `auto-sync-skills-docs.yaml` list the reference files and say that a fact about one area
    goes into that area's file. `docs/docs/agent-skills.md` says that a skill may have reference files.
  - Rejected: one reference file for all areas (a change in one area would load the others). Rejected: a
    split of *Core Abstractions* (14,100 tokens) and *Identity and Access* (17,900) into smaller files in this
    change: their parts refer to each other, so a split needs rewording, not a move.
  - Cost: while this PR is open, a change on `develop` to a section that moved conflicts with it at the next
    develop sync, and is applied to the reference file by hand.
- **SD36: A dev skill description says what the skill is for and when to use it, in 450 characters or fewer
  (on the requester's word, 2026-12-09; DD17 of `design.md`).**
  - Every session loads the 25 descriptions. They had 12,238 characters (about 3,500 tokens) and have 8,062
    (about 2,300).
  - Changed: `ak-dev-architecture` (1,465 to 316 characters: it no longer lists what the skill covers, SD39), the 11 `ak-dev-new-*` skills that had a sentence
    starting "Covers" (the sentence is cut and nothing else, except one clause of `ak-dev-new-authorizer`),
    `ak-dev-testing-conventions`, `ak-dev-sdlc`, `ak-dev-write-spec`, `ak-dev-review-pr` and
    `ak-dev-sync-changelog-from-branch`.
  - The rule is in the authoring rules of the two sync skills, so that the commit sync keeps to it.
  - Rejected: a lower cap of 300 characters (the triggers of `ak-dev-create-issue` and `ak-dev-raise-pr`, 443
    and 437 characters, would lose their examples).
- **SD37: Decisions that later changes must follow are records in `docs/adr/` (on the requester's word,
  2026-12-09; DD18 of `design.md`).**
  - `docs/adr/README.md` holds the three conditions for a record, six rules and the index. `template.md` gives
    the form: front matter (SD38), then Context, Decision, Rejected, Consequences.
  - Eight records to start (seven at first, and the record for DD17 after the review, SD39): this decision, the framework-agnostic core and the three house patterns (taken
    from `ak-dev-architecture`), the changelog fragments (#664) and the flow of this change (DD1, DD2 and
    DD8). Each states only what its source states.
  - Left out: a record for the queue pipeline of #495. Issue #959 (remove direct mode) is open, so that
    decision is still moving and its record belongs to that change.
  - Wiring: `ak-dev-write-spec` Stage 1 reads the index and the records that apply (Prepare, step 4) and writes
    a record for a decision that meets the conditions; the `design.md` template has the `ADR:` line;
    `ak-dev-review-pr` treats a departure that no design decision names as a `[blocker]` (dimension 1) and
    a missing record as a `[suggestion]` (Step 3); pair 2 of `ak-dev-sdlc`, *Consistency*, checks the record
    and its index row; `ak-dev-architecture` and `AGENTS.md` point to the index.
  - A fresh agent applied the split and the records to seven scenarios on 2026-12-09 and named the intended
    files and findings in each: a fix in one package reads `SKILL.md` of the two rubric skills and one
    reference file, and searches the table of test files. Its report led to these changes: a one-off
    exception to a record is a design decision that names it, and only a change of the rule supersedes it
    (rule 3); `applies_to` of five records names what a change touches, so that a bug fix reads none of them;
    the numbering rule covered two branches that take the same number (SD38 removes the number); a decision
    that only applies a record
    gets none of its own; the review reads the records at the PR head. `ak-dev-write-spec` no longer carries
    its own list of the `ak-dev-new-*` kinds, which had fallen four behind: it points to the path table of
    the review skill.
  - Rejected: a `Proposed` status (the PR that merges a record is its review). Rejected:
    records written at merge by a separate step (the design that makes the decision is where a reviewer reads
    it first, as DD5 says).
- **SD38: A record is named by its issue, `docs/adr/<issue>-<slug>.md`, and its metadata is front matter (on
  the requester's word, 2026-12-09; DD18 of `design.md`).**
  - Before, a record took the next free number (`0001` to `0007`). Two branches that each add a record take
    the same number, and the later one is renamed together with every reference to it. An issue number needs
    no coordination, and it is also the name of the spec folder that holds the detail.
  - `<issue>` is the issue whose design made the decision: 664 for the changelog fragments, 882 for this
    decision and for the flow. A rule that no design made takes the issue that records it: the
    framework-agnostic core and the three house patterns, which pull request #702 added to
    `ak-dev-architecture`, carry 882. Two records of one issue differ by slug.
  - The front matter has `status`, `date`, `issue`, `source` and `applies_to`, in place of four bullet lines
    under the title, and the title no longer carries a number. It is a form that a script can read.
  - Rule 2 of `docs/adr/README.md` now allows an edit to the front matter of a merged record: `status` when
    it is superseded, `applies_to` when the files it names move. The body stays as merged.
  - The index stays a table kept by hand, in the order of issue number and then name.
  - Not in this change: path globs in the front matter, a script that matches records to the changed files,
    and an index generated from the front matter. They pay off when there are enough records for the index
    to cost something, and they belong to an issue of their own.
  - A fresh agent applied the new rules to nine scenarios on 2026-12-09 and named the intended files in each:
    two branches that each add a record rename nothing, a one-off exception changes no file under
    `docs/adr/`, and a fix in one sandbox file reads no record. Its report led to these changes: the file
    says when `applies_to` matches (a path alone, against "a new component under a path"), and that only
    accepted records are read; `<issue>` is one number also when the spec folder carries several; the slug,
    the order of the index and its `Decision` column are defined; a departure is named on the `Why` line of
    a design decision; spelling and links of a merged record may be corrected; the change that moves a file
    updates `applies_to`; a dropped decision gets `status: Withdrawn`; `date` and `source` say what an older
    rule puts there. The changelog record no longer matches every change that adds a fragment: it names the
    files that build the changelog.
  - Left as it is: a decision that should have a record and has none is a `[suggestion]` in the review. The
    design skill asks for the record, and the miss does not block a merge.
  - Rejected: the running number kept beside the issue number (the counter is the part that collides).
    Rejected: a date as the name (it does not say where the detail is).
- **SD39: The review of commit `369e60b36` and 17 bot threads led to one round of fixes (2026-12-09).**
  - Each finding was checked against the files before any edit. The review had nine new findings and the bot
    threads 17. All but one were right.
  - `ak-dev-review-pr`, from the review:
    - The two code rubric skills load for a file that is not Markdown under `ak-py/`, `examples/` or
      `ak-deployment/`. A README edit loaded both.
    - The count on the first line of the summary includes earlier findings that are still open. A re-review
      could say `Ready: no findings` with a suggestion open.
    - In a re-review, a hunk that the base branch made in a file of the PR is skipped, and Step 6 gives the
      command that shows such a hunk. Rule 3 of `token-use.md` says the same.
    - The checks call prints one count of the jobs still running in place of every name.
    - Step 1 records the time, and Step 6 fetches only what changed since then, with the checks call again.
    - An inline comment carries the id of its review.
  - `ak-dev-review-pr`, from a bot thread: `STRIP` drops a `<details>` block only from a bot's body and only
    where the block starts a line. Before, a person's comment that named the tag lost the text up to the next
    closing tag.
  - `ak-dev-implement-issue`, step 6: the inline comments of a review come from `/pulls/<n>/comments`, selected
    by review id, because `/pulls/<n>/reviews/<id>/comments` returns no `line`; a link to an earlier review
    (`#pullrequestreview-<id>`) is read with a command of its own; a round that fixes nothing names
    `ak-dev-review-pr` as next, so that rejected findings are withdrawn and the flow does not loop.
  - `ak-dev-raise-pr`, step 3: a `D` whose check fails stops the skill, as one without evidence does.
  - `develop-sync.md`: the edits are committed before the stop, so the next run starts on a clean tree.
  - `routing.md` and *Paths and Branch*: a spec folder is read from `origin/develop` when its branch is gone.
  - `ak-dev-write-spec`: the `Writes:` line says one edit of each issue of the spec set.
  - `ak-dev-architecture`: the description no longer lists what the skill covers; principle 6 says what the
    code does (no module-level import in `core/`, one in-method import in `core/tool.py`, and a pipeline that
    reaches `integration/` through in-method imports); house pattern 2 gives the `schedule` block as its
    example and says how threads are enabled; the table names the AG-UI tools of `core/tool.py`; a stale pointer
    in `references/core-abstractions.md` is corrected.
  - Records: four were corrected against the code while the PR is open, when rule 2 of `docs/adr/README.md`
    does not bind them yet. The core record states the module-level rule and its one exception. The
    reuse-configuration record also applies to a driver, transport or adapter that reads configuration, and
    its `thread` example is right. The pluggable record asks for a config block only when the backend needs
    one. The changelog record names the two exemptions (a bot author, the `no-changelog` label).
  - An eighth record, `docs/adr/882-skills-read-only-what-a-step-needs.md`, holds DD17, on the requester's
    word (2026-12-09). D13 says eight records, in #882 and in `design.md`.
  - The requester confirmed that the approval of `design.md` covers DD17 and DD18. Its `Status` line says so.
  - `plan.md`: step 4 of iteration 2 names the eight `Covers:` lines, and the status no longer lists D9 as
    open.
  - Declined: a bot thread asked step 6 of `ak-dev-implement-issue` to read the reviews of people as well.
    Rule 2 of `routing.md` runs `ak-dev-review-pr` before a fix round, and its summary links each open
    finding of another reviewer under `Open from other reviewers`. The step follows those links.
  - Left as it is: Step 2 of the review reads a rubric skill that the PR changes from the base branch, and
    Step 3 does not say the same for `ak-dev-write-spec`. It matters only for a PR that changes that skill and
    adds spec documents, as this one does.
- **SD40: Four bot threads had a part still open after the fixes, and three of them led to a change
  (2026-12-09).**
  - `routing.md`: with an open PR, a local branch that has a commit the PR head lacks goes to stage 6 before
    any other rule. Before, only rule 3 checked it, so rule 5 could send a person to merge a head that lacked
    a local commit, and rule 2 could review it. The thread had two findings, and SD39 covered the first only.
  - `develop-sync.md`: a sync that stops because an issue item is affected names the skill that applies the
    requester's answer, `ak-dev-write-spec`, or `ak-dev-create-issue` on the short path. Before, the stop named
    no next skill, and a second run of the stage found `develop` up to date and went on without the answer.
  - `ak-dev-write-spec`, Stage 1: the definition of done of a design that several issues share is their
    checklists as one list, with the issue number on an ID that two of them use, and one standard items line
    when the issues' lines are equal.
  - Declined: the issue gate does not judge whether a done item is checkable. The gate runs at the start of
    every stage and stays a check that two runs answer the same way. An item that nothing can check is caught
    where its check is named: by the Done map of `spec.md` on the full path, by step 9 of
    `ak-dev-implement-issue` on the short path, and by Step 3 of the review.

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
| A done item fails its check or has no evidence | raise-pr | `State: blocked`; `Next: ak-dev-implement-issue` |
| A push is rejected | raise-pr | `State: blocked`; no force-push |
| An open PR already exists for the branch | raise-pr | the PR is refreshed with `gh pr edit` |
| A template label does not exist | create-issue | the label is skipped and named in the report |
| `--type` is rejected | create-issue | the skill searches for an issue the failed call created and completes it; otherwise it creates the issue without a type; the report says so |
| A done item is listed under After the pull request | raise-pr | unticked on the run that opens the PR; verified on a later run |
| CI checks are still running | review | the `CI` row says pending; the review does not wait |
| No PR identifier resolves | review | the skill stops and asks, as today |

## Testing

The one Python change is a message string, so there are no new unit tests. Verification is by command and by
trial.

1. Word caps: `wc -w` on the six `SKILL.md` files (1,700 for `ak-dev-sdlc`; 1,500 for each new stage skill;
   4,216 and 3,794 for the two updated ones) and on the four reference files (`ak-dev-sdlc/develop-sync.md`
   500, `ak-dev-sdlc/routing.md` 400, `ak-dev-sdlc/token-use.md` 300, `ak-dev-review-pr/review-format.md` 600).
2. Shape: `grep -c -E '^## (Inputs|Preconditions|Steps|Output|Next)$'` prints 5 for each of the three new stage
   skills; `grep -c -E '^## (Inputs|Preconditions|Output|Next)$'` prints 4 for the two updated skills;
   `grep -c "Common Pitfalls"` prints 0 for all six.
3. Frontmatter: for each new skill, the `name` value equals the folder name.
4. `grep -rni "no issue" .agents/skills` returns one line, in `ak-dev-sync-changelog-from-branch/SKILL.md`,
   which names automation PRs.
5. `ls .agents/skills | wc -l` prints 25, and `docs/docs/agent-skills.md` says "twenty-five".
6. Docs build: `cd docs && npm run build` passes (it fails on broken links and bad MDX).
7. Trials: D6, D7, D8 and D9 in the Done map.
8. `cd scripts && python test_changelog_fragments.py` passes.
9. The rubric skills: `wc -w` prints 2,000 or fewer for `ak-dev-architecture/SKILL.md` and 2,400 or fewer for
   `ak-dev-testing-conventions/SKILL.md`; `ls .agents/skills/ak-dev-architecture/references | wc -l` prints 17, and
   each of the 17 names is in the table of `SKILL.md`.
10. Descriptions: no `description` in `.agents/skills/*/SKILL.md` is longer than 450 characters, counted with
    the folded lines joined by one space.
11. Decision records: `ls docs/adr/[0-9]*.md | wc -l` prints 8, each starts with front matter that has `status`,
    `date`, `issue`, `source` and `applies_to`, each has a row in the index of `docs/adr/README.md`,
    and `wc -w` prints 300 or fewer for each.

## Done map

| Done item | Proved by |
|---|---|
| D1 | The four folders exist; Testing 1, 2 and 3 pass for them; each stage skill names the handover block and cites *Review Stops and Questions*. |
| D2 | `## Readers` and the three template files exist; `diff` of this folder's section headings against the templates shows the same order; Testing 1. |
| D3 | The Step 1 call lists `closingIssuesReferences` and the `reviews` call; headings `### 7. Security`, `### 8. Issue conformance`, `### 9. Consistency` exist; the summary skeleton is present in `review-format.md`; Testing 1. |
| D4 | Each row of the gap map in this spec names a rule that is present in the skill; the PR description carries the same table. |
| D5 | Each of the five templates has the eight common headings and both lines (`Spec set:`, `Review stops:`); the PR template has `## Definition of Done` and `## Deviations from the Issue or Spec`. |
| D6 | #881 and #882 show the eight common sections with the items listed under "Issues #881 and #882"; each keeps its original text under "Original description". |
| D7 | The three documents of this folder have the headers and sections of the templates. |
| D8 | Two posted reviews, linked in the PR; a script over their comments finds no first line over 120 characters and no nested bullet; the maintainer marks no comment unclear. Listed under After the pull request in `plan.md`, as are D9 and D11. |
| D9 | Two develop sync reports in the PR description, under Additional Notes. |
| D10 | Testing 4, 5 and 6; each edit under Consumer changes is present. |
| D12 | Testing 9 and 10. |
| D13 | Testing 11; `grep -l 'docs/adr/README.md'` finds `ak-dev-write-spec/SKILL.md`, `ak-dev-review-pr/SKILL.md` and `ak-dev-architecture/SKILL.md`. |
| D11 | The consistency pass of `ak-dev-raise-pr` reports no mismatch between #881, #882, the PR description and the skills. |
| Standard items | The PR description states each item as done or `n/a` with the reason given in `design.md`. |
