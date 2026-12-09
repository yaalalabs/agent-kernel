# #881 and #882: One development flow from issue to merged PR, implementation plan

- **Issues:** #881, #882
- **Follows:** `design.md` and `spec.md`
- **Readers:** the agent that implements it, then a maintainer tracking progress.

Commits follow `AGENTS.md`: tell the maintainer and wait for confirmation. An issue edit and a posted review are
shown as drafts first. Section names in Steps are those of `spec.md`.

## Progress

- [x] Iteration 1: Shared rules (`ak-dev-sdlc`)
- [x] Iteration 2: Issue templates, `ak-dev-create-issue`, and the rewrite of #881 and #882
- [x] Iteration 3: Spec skill and its templates
- [x] Iteration 4: `ak-dev-implement-issue`, `ak-dev-raise-pr` and the PR template
- [x] Iteration 5: Review skill
- [x] Iteration 6: Surfaces that describe the flow
- [x] Iteration 7: Tests
- [x] Iteration 8: Sync docs, skills and changelog
- [x] Iteration 9: Token use and decision records

Develop sync after this plan was written (2026-12-08): `Develop sync: up to date`. The branch and
`origin/develop` were both at `bd7375605`, so nothing was merged and no document changed. This is the first of
the two reports D9 asks for.

## Iteration 1: Shared rules (`ak-dev-sdlc`)

- **Goal:** the shared skill exists, so every later skill can cite its sections by name.
- **Files:** create `.agents/skills/ak-dev-sdlc/SKILL.md`, and `develop-sync.md`, `routing.md` and `token-use.md`
  beside it.
- **Steps:**
  1. Write the frontmatter and H1 ("Rules for the four new skill files", rules 1, 2 and 8; "`ak-dev-sdlc` (new)").
  2. Write the ten H2 sections in the given order, with their tables, commands and blocks ("`ak-dev-sdlc` (new)").
  3. Write `develop-sync.md` from the rules listed under "**`develop-sync.md`**", `routing.md` from those
     under "**`routing.md`**", and `token-use.md` from those under "**`token-use.md`**".
  4. Count the words. When `SKILL.md` is over 1,700, cut the examples in parentheses first, then other
     explanation (rule 9).
- **Closes:** none.
- **Verify:**
  - `wc -w .agents/skills/ak-dev-sdlc/SKILL.md` prints 1,700 or fewer; `wc -w` prints 500 or fewer for
    `develop-sync.md`, 400 or fewer for `routing.md` and 300 or fewer for `token-use.md`.
  - `grep -c '^## ' .agents/skills/ak-dev-sdlc/SKILL.md` prints 10.
  - `grep -ci "no issue" .agents/skills/ak-dev-sdlc/SKILL.md .agents/skills/ak-dev-sdlc/develop-sync.md` prints 0 for both.

## Iteration 2: Issue templates, `ak-dev-create-issue`, and the rewrite of #881 and #882

- **Goal:** an issue opened by hand or by the skill has the common structure, and #881 and #882 have it.
- **Files:** the five files under `.github/ISSUE_TEMPLATE/`; create `.agents/skills/ak-dev-create-issue/SKILL.md`;
  `docs/specs/881-882-sdlc-skill-flow/design.md` (the `Covers:` lines); the bodies of #881 and #882 on GitHub.
- **Steps:**
  1. Rewrite the body of each template and leave its front matter as it is ("Issue templates").
  2. Write the skill ("`ak-dev-create-issue` (new)").
  3. Run the skill in complete mode on #882, then on #881, with the content given under "Issues #881 and #882".
     Show each draft to the maintainer, who sets the `Review stops` line; edit the issue on their word.
  4. Add the eight `Covers:` lines to `design.md` ("Issues #881 and #882", last table).
- **Closes:** D6.
- **Verify:**
  - For each template, `grep -c -E '^## (Summary|Problem|Requirements|Design and technical requirements|Definition of done|Out of scope|Open questions|References)$'`
    prints 8 and `grep -c -E '^(Spec set|Review stops):'` prints 2.
  - `git diff origin/develop -- .github/ISSUE_TEMPLATE | grep -E '^[-+](name|about|title|labels|assignees):'` prints nothing.
  - `wc -w .agents/skills/ak-dev-create-issue/SKILL.md` prints 1,500 or fewer.
  - `gh issue view 882 --json body --jq .body | grep -c -E '^- (\[[ x]\] )?\*\*[RTD][0-9]+:'` prints 22; the same
    command for 881 prints 8. Both bodies contain `<summary>Original description</summary>`.
  - `grep -c '^Covers: ' docs/specs/881-882-sdlc-skill-flow/design.md` prints 8.

## Iteration 3: Spec skill and its templates

- **Goal:** `ak-dev-write-spec` writes the three documents in the new format, from the issue.
- **Files:** `.agents/skills/ak-dev-write-spec/SKILL.md`; create `templates/design.md`, `templates/spec.md` and
  `templates/plan.md` beside it.
- **Steps:**
  1. Create the three template files with the exact contents given ("`ak-dev-write-spec` (updated) and its
     templates", the three template blocks).
  2. Apply the change table to `SKILL.md` from top to bottom, then write the Stage 1, 2 and 3 rules.
  3. Count the words. When over 4,216, tighten `research/` and Stage 2 Steps 1, 2, 5 and 6 further.
  4. Compare the three documents of this folder with the templates and fix any section that differs.
- **Closes:** D2, D7.
- **Verify:**
  - `wc -w .agents/skills/ak-dev-write-spec/SKILL.md` prints 4,216 or fewer.
  - `grep -c -E '^## (Readers|Inputs|Preconditions|After plan.md|Output|Next)$'` on `SKILL.md` prints 6, and
    `grep -c -E 'Common Pitfalls|PR Guidance'` prints 0.
  - With `T=.agents/skills/ak-dev-write-spec/templates`: `grep -E '^## ' $T/design.md` and `grep -E '^## '` on
    this folder's `design.md` print the same six lines.
  - `awk '/^```/{f=!f} !f && /^## /'` prints the same five lines for `$T/spec.md` and this folder's `spec.md`.
  - In this folder's `plan.md`, `grep -c '^## Progress$'` and `grep -c '^## After the pull request$'` each print
    1, and `grep -c '^- \*\*Closes:\*\*'` and `grep -c '^## Iteration'` both print 9.

## Iteration 4: `ak-dev-implement-issue`, `ak-dev-raise-pr` and the PR template

- **Goal:** the code stage and the pull request stage each have a skill, and the PR template carries the done list.
- **Files:** create `.agents/skills/ak-dev-implement-issue/SKILL.md` and `.agents/skills/ak-dev-raise-pr/SKILL.md`;
  `.github/pull_request_template.md`.
- **Steps:**
  1. Write `ak-dev-implement-issue` ("`ak-dev-implement-issue` (new)").
  2. Write `ak-dev-raise-pr` ("`ak-dev-raise-pr` (new) and the PR template").
  3. Edit the PR template: the comment at `:22` and the two new sections (the same section, last part).
- **Closes:** D1, D5.
- **Verify:**
  - `wc -w` prints 1,700 or fewer for `ak-dev-sdlc/SKILL.md` and 1,500 or fewer for each of the three new stage skills.
  - For `ak-dev-create-issue`, `ak-dev-implement-issue` and `ak-dev-raise-pr`:
    `grep -c -E '^## (Inputs|Preconditions|Steps|Output|Next)$'` prints 5, and `grep -c 'Handover Block'`,
    `grep -c 'Review Stops and Questions'` and `grep -c 'Writes:'` each print 1 or more.
  - In each of the four files the `name:` value equals the folder name.
  - `grep -c -E '^## (Definition of Done|Deviations from the Issue or Spec)$' .github/pull_request_template.md` prints 2.
  - The template checks of iteration 2 still pass.

## Iteration 5: Review skill

- **Goal:** `ak-dev-review-pr` reads the issue first, covers the three new dimensions, and writes short comments
  in the fixed shape.
- **Files:** `.agents/skills/ak-dev-review-pr/SKILL.md`; create `review-format.md` beside it.
- **Steps:**
  1. Apply the change table from top to bottom ("`ak-dev-review-pr` (updated)").
  2. Write the changes to Steps 1, 3, 4, 5, 6 and 7 as numbered there. The request, the comment shape, the
     example pair and the summary skeleton go in `review-format.md`.
  3. Count the words against the budget table. When over 3,794, cut in the order the spec gives.
  4. Walk the gap map: for each of `G1` to `G11`, find the rule it names in the file.
- **Closes:** D3, D4.
- **Verify:**
  - `wc -w` prints 3,794 or fewer for `.agents/skills/ak-dev-review-pr/SKILL.md` and 600 or fewer for
    `review-format.md` (SD26).
  - `grep -c -E '^### (7\. Security|8\. Issue conformance|9\. Consistency)$'` prints 3.
  - `grep -c 'closingIssuesReferences'`, `grep -c 'pulls/<N>/reviews'` and `grep -c 'Done items verified'` each
    print 1 or more; `grep -c 'Common Pitfalls'` prints 0. In `review-format.md`,
    `grep -c -E '^- (When|Why|Fix|Also at):'` prints 4 or more and `grep -c 'Done items verified'` prints 1.
  - `grep -c -E '^## (Inputs|Preconditions|Output|Next)$'` prints 4.
  - Every row of the gap map points at text that is in one of the two files.

## Iteration 6: Surfaces that describe the flow

- **Goal:** every page that tells a contributor or an agent how to work describes the same flow.
- **Files:** `AGENTS.md`, `CONTRIBUTING.md`, `DEVELOPER_GUIDE.md`, `docs/docs/agent-skills.md`,
  `.agents/skills/ak-dev-code-quality/SKILL.md`, `.agents/skills/ak-dev-sync-changelog-from-branch/SKILL.md`,
  the 12 `.agents/skills/ak-dev-new-*/SKILL.md`, `changelog.d/README.md`, and one message string in
  `scripts/changelog_fragments.py`.
- **Steps:** apply each edit under "Consumer changes", file by file, in the order listed there.
- **Closes:** D10.
- **Verify:**
  - `grep -rni "no issue" .agents/skills` prints one line, in `ak-dev-sync-changelog-from-branch/SKILL.md`.
  - `ls .agents/skills | wc -l` prints 25, and `grep -c 'twenty-five' docs/docs/agent-skills.md` prints 1.
  - `grep -c '^## Development flow$' AGENTS.md` prints 1.
  - `cd scripts && python test_changelog_fragments.py` passes (the command of `changelog-check.yaml`).
  - `cd docs && npm run build` passes. Where it fails on a missing `@theme/Debug*` module or runs out of heap,
    run `NODE_ENV=production NODE_OPTIONS=--max-old-space-size=6144 npm run build`.

## Iteration 7: Tests

- **Goal:** every check passes in one pass, after all edits.
- **Files:** none.
- **Steps:** run Testing items 1 to 6 of `spec.md`. A failure goes back to the iteration that owns the file.
- **Closes:** none.
- **Verify:** all six items pass. Nothing under `ak-py/` or `examples/` changes except one sentence of
  `ak-py/README.md`, so `uv run pytest` and `make lint-check-all` are not run. The one Python change, a message
  string in `scripts/changelog_fragments.py`, is covered by the script test of iteration 6.

## Iteration 8: Sync docs, skills and changelog

- **Goal:** nothing outside the files of this plan still describes the old process.
- **Files:** none expected.
- **Steps:**
  1. Run `ak-dev-sync-docs-from-branch`. Expected: no change beyond iteration 6. The React landing and features
     pages list product capabilities, not dev skills, so they stay as they are; confirm that.
  2. Run `ak-dev-sync-skills-from-branch`. Expected: no change. The bundled skills under
     `ak-py/src/agentkernel/skills/` describe using OAK, not contributing to it.
  3. Run `ak-dev-sync-changelog-from-branch`. Expected: no fragment, because nothing here is noticed by users of OAK.
     The PR title type is `chore`, for which the Changelog Check wants a fragment, so the maintainer adds the
     `no-changelog` label to the PR.
- **Closes:** Standard items.
- **Verify:** each sync skill reports no change, or its changes are listed in the iteration report;
  `ls changelog.d | grep -c -E '^(881|882)\.'` prints 0.
- **Report (2026-12-08):** the docs sync changed one line, the Contributing sentence of `ak-py/README.md`, which
  invited a pull request without an issue. The React landing and features pages list no dev skill and are
  unchanged. The skills sync changed nothing: no other skill cites a section that moved, and the bundled skills
  do not describe contributing. The changelog sync added no fragment; `check-pr` passes for the planned title
  with the `no-changelog` label and asks for a fragment without it.

## Iteration 9: Token use and decision records

Added on 2026-12-09, after the first review rounds, on the requester's word (SD34 to SD38 of `spec.md`).

- **Goal:** a run reads only what its step needs, and the decisions that later changes must follow have one place.
- **Files:** `.agents/skills/ak-dev-sdlc/token-use.md`; `.agents/skills/ak-dev-architecture/SKILL.md` and its
  `references/`; `.agents/skills/ak-dev-testing-conventions/SKILL.md`, `test-files.md` and `ci-workflows.md`; the
  `description` of 17 dev skills; `docs/adr/`; the skills, the workflow prompt and the docs that SD35 to SD37 name.
- **Steps:**
  1. Filter the GitHub calls of the review, implement and routing steps, and write `token-use.md` (SD34).
  2. Move the long sections of the two rubric skills into reference files, and point every citation of a moved
     section at its file (SD35).
  3. Cut the descriptions (SD36).
  4. Create `docs/adr/` with its index, its template and eight records, and name it in the spec, review, flow
     and architecture skills (SD37, SD38).
- **Closes:** D12, D13.
- **Verify:** Testing 1, 9, 10 and 11 of `spec.md`. This iteration updates its own docs surfaces (`AGENTS.md`,
  `docs/docs/agent-skills.md`), and it needs no changelog fragment: it changes dev skills and repository
  documents only.

## After the pull request

These three done items need the open PR, so they are not an iteration and have no `Progress` line. The PR is
raised with `partial` first (`Relates to #881`, `Relates to #882`), and again without it when the three items
pass: the body then says `Fixes #881` and `Fixes #882`. Title:
`chore(skills): add the issue-to-PR development flow and tighten the review skill`.

- **D8:** `ak-dev-review-pr` is run on this PR and on one other open PR that the maintainer names. Each review
  is shown to the maintainer before it is posted, and both are linked in the PR description.
  - A script kept outside the repository checks every comment of both reviews: it opens with a severity tag,
    its first line is 120 characters or fewer after the tag, and every later line is one of `- When:`,
    `- Why:`, `- Fix:`, `- Also at:` or part of a suggestion block.
  - The maintainer reads each comment cold and marks the unclear ones. A marked comment means the rule that
    allowed it is fixed in the skill and the review of that PR is run again.
- **D9:** the PR description carries both develop sync reports under Additional Notes: the one under Progress
  above and the one `ak-dev-raise-pr` writes.
- **D11:** the findings of the review of this PR are fixed, and the consistency pass of the last
  `ak-dev-raise-pr` run reports no mismatch. `gh pr view --json body --jq .body | grep -c -E '^Fixes #(881|882)$'`
  prints 2, and the body has no unticked done item.

Status (2026-12-09): the PR is #1062. Both reviews are posted (on #1062 and on #1040) and the script reports no
failure on either. The findings of the reviews of #1062 are fixed on the branch, and the three questions they
raised about issue items are answered (DD14 to DD16 of `design.md`). The maintainer read the 13 comments of the
two reviews cold and marked none as unclear (D8). The last `ak-dev-raise-pr` run reports no mismatch, and the
body of the PR says `Fixes #881` and `Fixes #882` (D11). D9 is done: the PR carries the reports.
