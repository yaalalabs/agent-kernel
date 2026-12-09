# #881 and #882: One development flow from issue to merged PR, carried by the dev skills

- **Issues:** #881 (review skill), #882 (spec-writing skill). This design widens both (DD12).
- **Status:** Approved (2026-12-09). The approval covers DD17 and DD18, which were added the same day.
- **Readers:** the maintainer who approves it, then the agent that writes `spec.md` from it.
- **Length:** over the 300-line target, because it covers two issues and six skills.

Every change moves through one chain: issue, design, spec, plan, code, pull request, review. Each link is one dev
skill with fixed inputs, one output and a stated handover, so a person or an agent can take any issue and know the
next step. Four skills are new (`ak-dev-sdlc`, `ak-dev-create-issue`, `ak-dev-implement-issue`, `ak-dev-raise-pr`);
`ak-dev-write-spec` and `ak-dev-review-pr` are updated. This document is the first written in the format it proposes.

```mermaid
flowchart LR
    I["Issue<br/>ak-dev-create-issue"] --> D["design.md<br/>ak-dev-write-spec"]
    D --> S["spec.md, plan.md<br/>ak-dev-write-spec"]
    S -- "develop sync" --> C["Code, tests, docs<br/>ak-dev-implement-issue"]
    I -- "no spec set needed" --> C
    C -- "develop sync" --> P["Pull request<br/>ak-dev-raise-pr"]
    P --> V["Review<br/>ak-dev-review-pr"]
    V -- "findings" --> C
```

## Motivation

- **The chain has holes.**
  - Nothing creates an issue. `ak-dev-write-spec` stops and asks for one (`ak-dev-write-spec/SKILL.md:77`); 12
    `ak-dev-new-*` checklists and `ak-dev-sync-changelog-from-branch/SKILL.md:98` treat a PR with no issue as normal.
  - None of the 21 dev skills covers implementing a plan or raising the PR. PR rules are prose in
    `ak-dev-code-quality/SKILL.md:152-173`.
  - Nothing merges `develop`: no skill, `AGENTS.md`, `CONTRIBUTING.md` or `DEVELOPER_GUIDE.md` mentions it, while
    the spec skill itself warns that citations "go stale fast" (`ak-dev-write-spec/SKILL.md:254`).
- **Issues are not a usable source.**
  - The task template (`task.md:18`) has acceptance criteria, the feature template (`feature_request.md`) has
    none, and no template has technical requirements or a definition of done.
  - 20 of the last 40 issues state acceptance criteria or a definition of done (body search, 2026-12-08). None of
    the last 12 has its GitHub issue type set, though Task, Bug, Feature and Epic exist.
- **Design decisions and "done" have no fixed place.**
  - The `design.md` template is Motivation, Requirements, Non-goals, Open questions (`ak-dev-write-spec/SKILL.md:101-121`).
    Design decisions are made in Stage 2 (`:167`), after the review the design exists for.
  - 17 of 60 `design.md` files grew a decisions section anyway, under 9 spellings, usually last
    (`553-okf-knowledge-bases/design.md:941`, `706-a2ui-support/design.md:1025`).
  - 5 documents state when the work is done, spread over `design.md`, `spec.md` and `plan.md` under 4 names.
  - "In minutes" (`:84`) is not what ships: the median `design.md` is 266 lines, 27 of 60 pass 300, the longest
    is 1,360.
  - The skill names one reader, "an OAK expert" (`:84`). The agent that implements from `spec.md` and `plan.md`
    is not named.
- **The review cannot see the issue, and its output has gaps.**
  - Step 1 fetches no issue: the `gh pr view` field list (`ak-dev-review-pr/SKILL.md:41`) lacks
    `closingIssuesReferences` (the issues a PR closes), and no step reads an issue body.
  - No dimension checks a definition of done, or that issue, PR description and docs agree; `:154` only compares
    behaviour with the PR description.
  - A survey of 23 posted reviews (19 PRs, 212 comments) found that none checked an issue's criteria, 10 security
    defects on 3 PRs were missed, 2 assurances were false, and a typical comment is 661 characters long. It traces
    eleven gaps (`G1` to `G11`) to lines of the skill: `research/review-gaps.md`.

## Design decisions

- **DD1: One skill per stage, plus one shared skill for the rules they all use.**
  - Chosen: stage skills `ak-dev-create-issue`, `ak-dev-write-spec`, `ak-dev-implement-issue`, `ak-dev-raise-pr`,
    `ak-dev-review-pr`; shared rules in `ak-dev-sdlc`.
  - Rejected: one large "deliver" skill (an agent loads every stage to run one, and a stage cannot go to its own
    agent). Rejected: shared rules repeated in each skill (they drift and every skill grows).
  - ADR: `docs/adr/882-one-flow-from-issue-to-pull-request.md`.
- **DD2: The stage of an issue is read from its artifacts, never stored separately.**
  - Chosen: the issue, `design.md` and its `Status` line, `spec.md`, `plan.md` and its progress list, the open
    PR. A person's approval of a design is recorded on that `Status` line (answer to Q3).
  - Rejected: stage or approval labels, or a project-board field (a second copy that goes stale and needs label
    rights).
  - ADR: `docs/adr/882-one-flow-from-issue-to-pull-request.md`.
- **DD3: Items carry stable IDs:** requirements `R1`, technical requirements `T1`, done items `D1`, design
  decisions `DD1`, open questions `Q1`.
  - Why: later artifacts cite IDs, so coverage and consistency checks are mechanical and a comment can name its item.
  - Rejected: matching by wording (fuzzy for an agent, long for a person).
- **DD4: The definition of done has one text.** The issue holds it; `design.md` holds an identical copy when a
  spec set exists; the PR lists the same items with evidence. All copies change in the same pass.
  - Rejected: the design alone (short-path changes have no design); the issue alone (the review contract must be
    versioned with the documents).
- **DD5: Design decisions are made and shown in `design.md`, where a reviewer reads them first.** `spec.md` keeps
  implementation-level choices only.
  - Rejected: making them while writing `spec.md`, as the skill does today (`ak-dev-write-spec/SKILL.md:167`).
    The person who approves the design never sees them.
- **DD6: `develop` is merged, not rebased, at fixed points, by one shared procedure.**
  - Why: pushed branches are never force-pushed, and `develop` takes squash merges only, so merge commits never
    reach it.
- **DD7: The issue templates are the only copy of the issue structure.** `ak-dev-create-issue` reads
  `.github/ISSUE_TEMPLATE/` at run time, so issues opened by hand and by the skill match.
  - Rejected: a second copy of the sections in the skill (the two copies drift apart).
- **DD8: Every PR needs an issue, except PRs opened by automation (answer to Q4).**
  - Why: the issue gate creates the issue when none exists, so a small fix costs one skill run.
  - Rejected: only `feat`, `fix`, `perf` and `refactor` PRs (docs and chore work would stay untracked).
  - ADR: `docs/adr/882-one-flow-from-issue-to-pull-request.md`.
- **DD9: Skills never widen git authority.** Each lists its writes (commit, merge commit, push, PR, issue edit).
  - Interactive sessions keep the git rules for agents (`AGENTS.md:239-241`): confirm before each commit; push
    and open a PR only when asked (running `ak-dev-raise-pr` is that request).
  - An automation harness that starts a stage skill authorises that skill's listed writes and nothing else.
  - No skill force-pushes, rebases pushed history, stashes, or merges a PR.
  - Why: `AGENTS.md` sets the git rules for agents, and a skill that allowed more would change them without a
    maintainer deciding it.
- **DD10: Templates are files.** `ak-dev-write-spec/templates/{design,spec,plan}.md`; `SKILL.md` keeps the rules,
  and an agent reads only the template of its stage.
  - Rejected: the three formats inline in `SKILL.md`, as today (`:96`, `:183`, `:263`). Every stage loads all
    three, and the rules and the formats change in one file.
- **DD11: Size limits are targets with a stated exception, and they never justify cryptic wording.**
  - Chosen: a design targets 300 lines and may pass it with the reason in its header; skills are capped in words.
  - Rejected: a hard cap (a complex design would squeeze its wording or split where no split belongs). Rejected:
    no limit (the median design is 266 lines today, the longest 1,360). Rejected: line caps for skills (a skill
    line can hold a whole paragraph).
- **DD12: #881 and #882 cover the whole change (answer to Q1).**
  - Chosen: both issues are rewritten in the new structure; #882 widens to the flow up to the PR, and #881 keeps
    the review.
  - Rejected: a third issue for the new skills (one change on one branch would be tracked in three places).
- **DD13: Review stops are opt-in (answer to Q2).**
  - Chosen: by default the flow runs from the issue to the PR without stopping, and a person reviews the
    documents and the code in the PR. The requester can opt in, per issue, to a stop after each document and
    each plan iteration, and reviews before the flow continues.
  - Rejected: a mandatory design approval before `spec.md`, which is today's rule
    (`ak-dev-write-spec/SKILL.md:45`). It stops every run.
  - Unchanged: only a person approves a design or merges a PR.
- **DD14: A stage skill has Inputs, Preconditions, numbered steps, Output and Next (answer to Q5).**
  - Chosen: the three new stage skills number their steps under one `Steps` heading. `ak-dev-write-spec` and
    `ak-dev-review-pr` keep their numbered `Stage` and `Step` headings as their steps. T1 says so.
  - Rejected: one `Steps` heading over the old ones (every reference to "Step 2" or "dimension 6" would move).
- **DD15: `ak-dev-review-pr` is two files, and each has its own word cap (answer to Q6).**
  - Chosen: `SKILL.md` at 3,794 words or fewer, and `review-format.md` (the format of the posted review, read
    when the review is written) at 600 or fewer. T4 and D3 name both files.
  - Rejected: one file under 3,794 words, which means cutting 364 words of review rules. Those rules close gaps
    that the two trial reviews of D8 found.
- **DD16: The changelog script follows DD8, and its own test is the test of this change (answer to Q7).**
  - Chosen: the message of `scripts/changelog_fragments.py` that offered the fragment form without an issue
    number to "a PR with no issue" now names automation PRs only. The standard items line names
    `scripts/test_changelog_fragments.py` as the test, and says why `make lint-check-all` does not apply.
  - Rejected: restoring the old message (the script would tell contributors what DD8 no longer allows).
- **DD17: A run reads only what its step needs (decided by the requester on 2026-12-09).**
  - Chosen: GitHub output is filtered where it is fetched; `ak-dev-architecture` and `ak-dev-testing-conventions`
    keep their long sections in reference files that each `SKILL.md` names; a dev skill description says what
    the skill is for and when to use it, in 450 characters at most.
  - Rejected: the two long skills read by section from one file (each run lists the sections and picks line
    ranges, and a skill started as a skill still loads whole).
  - Why: measured on PR #1062, the review fetch returned about 316,000 tokens unfiltered and 53,000 filtered, and
    the two skills had about 120,000 tokens together.
  - ADR: `docs/adr/882-skills-read-only-what-a-step-needs.md`.
- **DD18: Decisions that later changes must follow are kept as records in `docs/adr/` (decided by the requester
  on 2026-12-09).**
  - Chosen: one short record per decision, an index in `docs/adr/README.md`, eight records to start. The design
    stage reads the index and writes new records. The review checks a change against them. A record is named
    by the issue whose design made the decision (`docs/adr/<issue>-<slug>.md`), and its metadata is front
    matter.
  - Rejected: decisions kept only in the spec folders (65 of them, and most decisions in them are local to one
    change). Rejected: the reasons added to `ak-dev-architecture` (it is rewritten as the code changes).
    Rejected: a running number for each record (two branches that each add a record take the same number).
  - ADR: `docs/adr/882-record-architecture-decisions.md`.

## Requirements

### Shared rules: `ak-dev-sdlc` (new)

Covers: R1, R6, R7, T1, T2, T3.

- **Flow table:** stage, skill, input, output and exit condition for each of the seven stages (issue, design, spec,
  plan, code, pull request, review).
- **Routing:** given an issue number, names the current stage and the next skill from the artifacts (DD2).
- **Issue gate**, run first by `ak-dev-write-spec`, `ak-dev-implement-issue` and `ak-dev-raise-pr`:
  - Resolves the issue in order: a given number, the branch name, the spec folder, `gh issue list --search` over
    open and closed issues.
  - None found: runs `ak-dev-create-issue`. Found without Requirements or Definition of done: completes it with
    the same skill.
- **Two paths.** Full (spec set) when the issue says `Spec set: required`, short (issue, code, PR) otherwise.
  - Required when the change adds or changes a public surface (API, config key, CLI flag), adds a component or
    adapter, changes behaviour users notice, or crosses packages.
- **Branch:** `<type>/<issue>-<slug>` cut from `origin/develop`; no stage writes on `develop`.
- **Review stops (DD13):**
  - Off by default: the flow runs from the issue to the PR, and a person reviews the documents and the code there.
  - On when the issue says `Review stops: each step`: a stage skill ends in `waiting-for-human` after each
    document (`design.md`, `spec.md`, `plan.md`) and after each plan iteration, and continues on the requester's
    word.
  - An issue item (`R`, `T` or `D`) is changed or dropped only on the requester's word. That stops the flow in
    either mode.
- **Definition of done rules:**
  - Each item is checkable by a command, a test or an observable result; each `R` has at least one `D`.
  - Standard items, each present or marked `n/a` with a reason: tests, `make lint-check-all`, docs surfaces, dev
    and bundled skills, changelog fragment, example, migration note.
  - IDs are never reused; a dropped item stays, struck through, with the reason.
- **Develop sync:**
  - Runs after `plan.md` is written, at the start of implementation when the branch is behind, and before the PR
    is raised.
  - Needs a clean tree (stops otherwise). Fetches, records the old merge base, builds the impact set, then runs
    `git merge origin/develop`.
  - Impact check: files changed on `develop` since the old base, intersected with the files the spec set cites
    or plans to touch and the files the branch changed, plus new siblings in directories the spec enumerates.
  - Each hit is re-read and classed:
    - citation only (lines moved): the citation is fixed.
    - implementation level: `spec.md`, `plan.md` or code is updated and listed in the report.
    - design level (an `R`, `T`, `DD` or `D` no longer holds, or `develop` already delivers it): `design.md` is
      updated, `Status` returns to `In review`, and the change is reported. The skill stops when review stops
      are on, and always when an issue item is affected.
  - Before a PR it also re-runs the tests of the touched areas and, when the branch changes code,
    `make lint-check-all`.
  - Reports the merged range, the files hit, the edits per document and anything that needs a decision.
- **Consistency rule:** a downstream change that alters an upstream fact updates the upstream artifact in the same
  pass (the requester agrees to change a requirement: the issue is edited; code deviates from the spec: the spec
  is edited). At merge the issue, the PR description, the spec set, the docs and the code agree.
- **Writing rules**, for everything the skills write for people (issue, `design.md`, PR description, review):
  - Plain beats short. A bullet is a complete sentence, or a label followed by one or by a plain list. A size
    limit is met by moving detail down a level, never by compressing the wording.
  - A file, class or setting is named with what it is on first mention, as in "`auth.py` (the login code)".
    `spec.md` and `plan.md` are exempt: their first reader needs exact names only.
  - A rule that keeps being broken gets one bad and good example pair, at most one pair per rule, kept in the
    template files.
- **Skill shape**, the same five parts in every stage skill: Inputs, Preconditions (stop when unmet), numbered
  steps, Output, Next (DD14). Each rule is stated once.
- **Handover block**, the last lines of every stage report, fixed fields: `Stage`, `Issue`, `Branch`, `Wrote`,
  `State` (`done`, `waiting-for-human` or `blocked`), `Next`, `Needs human`. The work is thorough; the report
  above the block holds only what its reader must act on.
- **Questions:** each skill lists what may need a person.
  - With review stops off, a question the skill can answer is decided on its own recommendation, recorded as a
    design decision marked `assumed`, and listed in the PR for the reviewer.
  - A question it cannot answer (it changes an issue item, or has no safe default) goes into the artifact's open
    questions, and the state is `blocked`.

### Issue: `ak-dev-create-issue` (new) and `.github/ISSUE_TEMPLATE/`

Covers: R2.

- Searches open and closed issues first; a match is reused or completed, never duplicated.
- Captures requirements from the requester's words and a scoped code read; asks one batch of questions at most,
  only for what neither source answers.
- Body sections in this order, all in point form:
  - `Summary`: what and why, three sentences at most.
  - `Problem`: evidence with `path:line`, errors, links. A bug adds steps to reproduce, expected, actual, environment.
  - `Requirements` (`R1`...): what must be true for the user or caller, each testable.
  - `Design and technical requirements` (`T1`...): constraints on the solution (areas touched, config,
    compatibility, performance, security, house patterns, a known design direction). First lines:
    `Spec set: required | not required (reason)` and `Review stops: none | each step`.
  - `Definition of done` (`D1`...): a checklist under the shared rules.
  - `Out of scope`, `Open questions`, `References` (related issues; the spec folder and PRs once they exist).
- Metadata: title prefix and label from the template; the GitHub issue type is set (Feature, Bug or Task).
- The five templates take these sections and keep their kind-specific fields.
- Completing an issue someone else wrote keeps their text under a collapsed "Original description".
- Output: issue number, URL, path (full or short).

### Spec set: `ak-dev-write-spec` (updated)

Covers: R3, T1.

- The issue is the source. The skill runs the issue gate instead of asking for an issue (`:77`). Requirements cite
  `R` and `T` IDs, and no issue item is dropped silently.
- It states who reads each document, what they do not know and what they need:

| Document | Readers, first then second | The first reader does not know | Needs | Leaves out |
|---|---|---|---|---|
| `design.md` | maintainer who approves, then the agent writing `spec.md` | the current state of the code touched; the options that were dropped | decisions with rejected options, requirements, done items | code, implementation detail |
| `spec.md` | agent that implements, then a maintainer spot-checking | the design discussion; anything the spec set does not say | exact paths, names, signatures, defaults, errors, tests | rationale already in `design.md` |
| `plan.md` | agent that implements, then a maintainer tracking progress | what earlier sessions finished | order, a verify command per iteration, done items closed | spec content |

- `design.md` template, which reproduces the layout of this document:
  - Header: issues, `Status: Draft | In review | Approved (date)`, readers.
  - Sections in order: summary, Motivation, Design decisions, Requirements, Definition of done, Non-goals, Open
    questions.
  - Motivation links to the issue's Problem and adds only code evidence found during design.
  - A design decision is recorded for each choice a reviewer could have made differently: `Chosen`, `Rejected`
    (with the reason), `Why`. A decision with no second option has `Why` alone.
  - Definition of done: the issue's checklist copied as it is (DD4), `D` IDs kept, the standard items last.
  - Each open question carries a recommendation. A resolved question becomes a design decision, marked `assumed`
    when the skill decided it with review stops off. `Approved` needs zero open questions.
  - Length (DD11): the target is 300 lines. Detail moves to `spec.md` or `research/` first. A design that is
    still longer adds a `Length` line to its header with the reason, and the reviewer accepts it or asks for a
    split by phase.
- `spec.md` and `plan.md` open with the same header lines (issues, readers) and name the approved design they follow.
- `spec.md` leaves the implementer nothing to choose: exact paths, names, signatures, defaults, error messages
  and test names; no "TBD", "etc." or "or similar".
  - Implementation-level decisions take the same `Chosen`, `Rejected`, `Why` form, numbered `SD1`...
  - It adds a done map: each `D` and the test or check that proves it.
- `plan.md` opens with a progress checklist, one line per iteration, ticked when its Verify passes. Each iteration
  lists the `D` items it closes; every `D` appears in exactly one iteration. A `D` that can be checked only once
  the PR is open (a review trial, a CI result) is listed after the iterations, under After the pull request,
  and `ak-dev-raise-pr` checks it there.
- Only a person approves, at a review stop or in the PR: an agent sets `Status: Approved` on the requester's
  explicit word, never on its own. With review stops off, the three documents are written in one run.
- After `plan.md`: develop sync, then the issue gains the link to the spec folder and any item change the
  requester agreed to.
- Size: `SKILL.md` has no more than today's 4,216 words (templates move out, shared rules are cited from
  `ak-dev-sdlc`).

### Implementation: `ak-dev-implement-issue` (new)

Covers: R4.

- Preconditions: issue gate passed; on the full path `design.md`, `spec.md` and `plan.md` exist, and `design.md`
  is `Approved` when review stops are on (otherwise it stops and names the skill to run); the branch is not
  `develop`.
- Steps: develop sync when behind; load `ak-dev-architecture`, `ak-dev-code-quality`,
  `ak-dev-testing-conventions` and the `ak-dev-new-*` skill of each area touched; then per plan iteration:
  implement, run its Verify, tick the progress list.
- Short path: implements from the issue's `R`, `T` and `D` items under the same standards.
- A deviation from `spec.md` is written into `spec.md` when it is implementation level; a design-level one stops
  as in develop sync.
- Ends with the existing end-of-branch skills: `ak-dev-sync-docs-from-branch`, `ak-dev-sync-skills-from-branch`,
  `ak-dev-sync-changelog-from-branch`.
- Output: a branch with every plan iteration ticked and each `D` self-checked.

### Pull request: `ak-dev-raise-pr` (new) and `.github/pull_request_template.md`

Covers: R5, R6.

- Preconditions: issue gate passed; clean tree; the branch is not `develop`.
- Steps in order: develop sync; verify each `D` and record its evidence (test, command, file); consistency pass
  over the issue body, the spec set and the docs; write the PR; push; `gh pr create` against `develop`.
- An unmet `D` stops the skill, or is deferred with a reason and a follow-up issue named in the issue and the PR.
- PR body: Conventional Commits title; `Fixes #N` only on the PR that completes the definition of done and
  `Relates to #N` on earlier ones (a design-only PR must not close the issue); the done checklist with evidence;
  `Deviations from the issue or spec`, or "None"; the design decisions marked `assumed`, for the reviewer.
- The PR template gains `Definition of done` and `Deviations` sections.
- Re-runnable after review fixes: it syncs again and refreshes the checklist and the PR body.

### Review: `ak-dev-review-pr` (updated)

Covers: R8, R9, R10, R11, T4.

Each bullet names the gap it closes in `research/review-gaps.md`.

- **Issue first (G1).** Fetches the linked issues (`closingIssuesReferences`, `Fixes` and `Relates to` in the
  body) and reads them before the code. No linked issue is a `[blocker]` in the summary, except on a PR opened
  by automation (DD8).
- **New dimension, issue conformance (G1):** every `R` and `T` is met or its deferral is stated; every `D` has
  evidence the reviewer re-checks (a ticked box is a claim, not proof).
- **New dimension, consistency (G8):** the issue body, the PR title and description, the spec set, the docs and
  the code agree; each mismatch names the stale artifact and the edit to make.
- **New dimension, security (G3):** paths that fail open, authority carried from one caller to another, secrets
  in logs, errors and examples, inputs that should be marked sensitive. Correctness gains lifecycle and
  concurrency checks (renewal, shared caches, consistency of reads).
- **Sibling sweep (G4):** a defect found in one adapter, variable or code path is looked for in its siblings
  before the review is posted.
- **Naming (G10):** code quality gains one item: a name says what the thing is or does.
- **Re-review (G5):** Step 1 also fetches earlier reviews. When one exists, the new review first lists each
  earlier finding as fixed, open or withdrawn, checking the fix itself, and then covers the new commits.
- **Severity test (G6):** wrong behaviour, data loss or a security defect is a `[blocker]` whatever the size of
  the fix. A `[nit]` has a trivial fix and fits one line.
- **Nothing unverified is stated (G2).** An assurance ("no token reaches a log") passes the same verification
  step as a finding, or is left out.
- **Coverage (G9):** the file list comes from the paginated files API, because `gh pr view --json files` stops
  at 100. The summary names what was not read.
- **Comment format (G7):** a comment is read cold, by someone who has not read the spec or the rest of the
  review. Its shape and its words make it clear, not more text.
  - One problem per comment: a first line, then at most four labelled lines of one sentence each, with no
    nested bullets.
  - First line: the severity tag, then what goes wrong and for whom, in plain words and 120 characters at most.
    It states the effect, not the mechanism, and holds at most one code name.
  - `When`: one concrete case that shows the problem (the input and the wrong result). Used for behaviour.
  - `Why`: the cause, with one `path:line`.
  - `Fix`: the change to make, or a GitHub suggestion block when the fix is a few lines of code.
  - `Also at`: the other places with the same problem, as locations only.
  - No private shorthand: a spec ID, phase name or abbreviation is followed by what it is.
  - Read-cold test, part of the verification step: can the author tell what is wrong and what to change from
    this comment alone? A comment that fails is rewritten, not lengthened.
  - The skill carries this pair. The bad one was posted on #1042 and ran to 1,057 characters:
    - Bad: "**[suggestion]** The answer's `issued_token_type` is never read, and `token_type` is kept but never
      reaches the tool, so an ID token, an `N_A` grant or a DPoP-bound token is handed out as a bearer access
      token.", followed by nested `Why` and `Suggestion` bullets.
    - Good: "**[blocker]** A token of the wrong kind can reach a tool as a normal access token." `When`: the
      token server answers with an ID token, and the tool still sends it as `Authorization: Bearer`. `Why`: the
      exchange never reads the kind of token returned (`issued_token_type`). `Fix`: refuse an answer whose
      token kind is not the one requested.
- **Summary format (G7):** one line in plain words says whether the PR is ready and what blocks it. The readiness
  table follows (issue linked, design approved, done items verified n of m, consistency, spec conformance, CI),
  then every finding without a line anchor as a tagged, numbered item in the same shape. CI failures the PR did
  not cause are not triaged in the posted review.
- **Spec documents** are also checked for: `Status` (with review stops on, a `spec.md` beside a `design.md` that
  is not `Approved` is a finding), decisions marked `assumed` (listed for the person who approves), design
  decisions with rejected options or a reason, checkable done items, length (an overrun with no stated reason
  is a finding), IDs traced end to end.
- **Freshness:** when `develop` changed a file the PR touches since the PR's merge base, a finding asks for a
  develop sync.
- **Scope (G11):** the skill reviews any PR, the author's own included.
- Still one review with `event: COMMENT`. Size: `SKILL.md` has no more than today's 3,794 words (each rule is
  stated once; the docs inventory lists at `:87` and `:176` become pointers to `ak-dev-sync-docs-from-branch`),
  and `review-format.md` has 600 at most (DD15).

### Surfaces that describe the flow

Covers: R7.

- `AGENTS.md`: a pointer to the flow, the issue rule, the new skills in the dev-skill row.
- `CONTRIBUTING.md`: issue first; the PR description carries the done checklist; the no-issue changelog
  fragment form is for automation PRs only.
- `DEVELOPER_GUIDE.md`, Development Workflow: the first step is the issue.
- `docs/docs/agent-skills.md:155-161`: rows for the four new skills, updated rows for the two changed ones.
- `ak-dev-code-quality`, Pull Request Process (`:152`): points to `ak-dev-raise-pr`.
- `ak-dev-sync-changelog-from-branch/SKILL.md:98` and the 12 `ak-dev-new-*` checklists: the no-issue fragment
  form is for automation PRs only.

### Token use and decision records

- `ak-dev-sdlc/token-use.md` holds the rules that keep a run small, and the steps that fetch from GitHub carry
  filtered commands (DD17).
- `ak-dev-architecture/SKILL.md` keeps the design principles, the house patterns and a table of its reference
  files, one per area under `references/`. `ak-dev-testing-conventions/SKILL.md` keeps the test patterns; the
  table of test files and the CI workflows are two files beside it. No text is lost in the move.
- The sync skills and the commit sync workflow know the reference files, so that later updates go into them.
- No dev skill description is longer than 450 characters.
- `docs/adr/` holds the decision records: `README.md` (when to write one, the rules, the index), `template.md`
  and the records (DD18).
  - `ak-dev-write-spec` reads the index and the records that apply, and writes a record for a decision that
    later changes must follow.
  - `ak-dev-review-pr` reports a departure from a record that no design decision names, and a decision
    that should have a record and has none.
  - The consistency pass checks a decision with an `ADR:` line against its record and its index row.

Covers: R12, T5.

## Definition of done

- [ ] **D1:** `ak-dev-sdlc` (with the writing rules), `ak-dev-create-issue`, `ak-dev-implement-issue` and
  `ak-dev-raise-pr` exist under `.agents/skills/`; `ak-dev-sdlc` has at most 1,700 words and each of the three
  stage skills at most 1,500; the three stage skills have the five-part shape, the handover block and the
  review-stop rule.
- [ ] **D2:** `ak-dev-write-spec` has the readers table and three template files that match the layout of this
  folder's documents (`design.md`: `Status`, Design decisions, Definition of done); `wc -w` shows 4,216 words or fewer.
- [ ] **D3:** `ak-dev-review-pr` fetches the linked issue and earlier reviews, and has the issue-conformance,
  consistency and security dimensions and the readiness table; `wc -w` shows 3,794 words or fewer for `SKILL.md`
  and 600 or fewer for `review-format.md`.
- [ ] **D4:** each of `G1` to `G11` in `research/review-gaps.md` maps to a change in `ak-dev-review-pr` or is
  marked "not addressed" with a reason (#881).
- [ ] **D5:** the five issue templates carry the common sections and the `Spec set` and `Review stops` lines;
  the PR template carries `Definition of done` and `Deviations`.
- [ ] **D6:** trial of the issue skill: #881 and #882 are rewritten in the new structure by `ak-dev-create-issue`.
- [ ] **D7:** trial of the spec skill: this folder's `design.md`, `spec.md` and `plan.md` are in the new format (#882).
- [ ] **D8:** trial of the review skill: run on this change's PR and on one other open PR, both reviews linked
  in the PR (#881). In both, every comment has one problem, the fixed shape and a first line of 120 characters
  or fewer, and the maintainer, reading each comment cold, marks none as unclear.
- [ ] **D9:** develop sync ran after `plan.md` and before the PR; both reports are in the PR description.
- [ ] **D10:** the surfaces in the last Requirements area are updated; `grep -rni "no issue" .agents/skills`
  returns only automation wording.
- [ ] **D11:** at merge, #881, #882, the PR description and the skills agree (the consistency rule applied to
  this change).
- [ ] **D12:** `ak-dev-architecture/SKILL.md` has at most 2,000 words and `ak-dev-testing-conventions/SKILL.md` at
  most 2,400, with their long sections in reference files that each `SKILL.md` names; no dev skill description
  is longer than 450 characters; `ak-dev-sdlc/token-use.md` exists (#882).
- [ ] **D13:** `docs/adr/` has `README.md` (the rules and the index), `template.md` and eight records of 300 words
  at most; `ak-dev-write-spec` and `ak-dev-review-pr` name `docs/adr/README.md` (#882).
- [ ] **Standard items:** tests: `scripts/test_changelog_fragments.py` passes; `make lint-check-all` n/a (nothing
  under `ak-py/` or `examples/` changes but one README sentence); docs: D10; dev skills: this change; bundled
  skills n/a; changelog n/a (nothing users of OAK notice); example n/a; migration n/a.

## Non-goals

- Automating the flow (agents, GitHub Actions triggers). This change makes the skills ready for it.
- A CI check for a linked issue; the skills and the review enforce the rule for now.
- Rewriting older issues or the 60 existing spec folders.
- The bundled user skills under `ak-py/src/agentkernel/skills/`.
- The repository URL in skill descriptions (#1031 moves the repository).
- Approving or merging PRs.
- Project board fields. The board's own workflows already add new issues and track linked PRs ("Auto-add to
  project" and "Pull request linked to issue", both enabled on 2026-12-08); iterations stay with sprint planning.

## Open questions

None. Q1 to Q4 were answered in review on 2026-12-08 and are recorded as DD12, DD13, DD2 and DD8. Q5 to Q7 came
from the review of the PR (#1062), were answered on 2026-12-09 and are recorded as DD14, DD15 and DD16.
