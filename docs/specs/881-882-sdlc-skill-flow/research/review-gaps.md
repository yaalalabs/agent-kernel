# Review gaps: where `ak-dev-review-pr` reviews fall short

Supporting research for #881 ("gaps in the current review output are listed"). Surveyed 2026-12-08.

**Takeaway:** the reviews are strong on spec, docs and cross-file design and are almost always actionable. They
miss local security and concurrency defects, never check the linked issue, state assurances nobody verified, and
are long: a typical comment is 660 characters and a quarter pass 1,000.

## Method

- Sample: 19 PRs (#918, #937, #962, #983, #987, #988, #989, #990, #994, #1011, #1012, #1013, #1018, #1022, #1023,
  #1029, #1042, #1054, #1055), carrying 23 reviews posted by the skill and 212 inline comments.
- A skill review is recognised by its signature: a `COMMENT` review from a person's account, a summary body over
  1,000 characters, inline comments that open with `**[blocker]**`, `**[suggestion]**`, `**[nit]**` or
  `**[question]**`.
- Baseline for "missed": CodeRabbit, Copilot and human comments on the same PR. The strict cases are the four PRs
  where CodeRabbit reviewed the same commit within minutes (#994, #1012, #1018, #1023), so deduplication cannot
  explain a gap.
- How far each claim was checked:
  - **Recomputed** from the raw API data by a second script: every count and length in "Numbers".
  - **Spot-checked** against the raw comment or review body: the nine items marked (checked).
  - **Reported**: everything else, as the survey found it.

## Numbers (recomputed)

- 23 reviews, 212 inline comments: 16 blocker (8%), 122 suggestion (58%), 55 nit (26%), 19 question (9%).
- Comment length: median 661 characters, 52 of 212 (25%) over 1,000, longest 2,394.
- First line of a comment: median 119 characters, 27 (13%) over 200, longest 387.
- 6 of 19 PRs have a closing issue reference (#962, #987, #989, #1012, #1013, #1022).
- 8 of 19 PRs return exactly 100 entries from `gh pr view --json files`, the field's cap (#918, #937, #983, #988,
  #1011, #1022, #1042, #1054).
- Reported: 19 of the 23 reviews were run by the PR's own author.

## Missed issues

- **M1. Security: fail-open paths and secret handling** (10 findings on 3 PRs, mostly in files the skill review
  left without a comment).
  - #1018: a local smolagents code agent could run a denied tool
    ([comment](https://github.com/yaalalabs/agent-kernel/pull/1018#discussion_r4704040566), checked; the author
    confirmed and fixed it). Same PR: a tool authorised under another tool's sanitised name, LangGraph dedup, the
    realtime filter.
  - #1023: a cached credential could carry one caller's authority to another
    ([comment](https://github.com/yaalalabs/agent-kernel/pull/1023#discussion_r4706462753)), in a file the skill
    review did comment on.
  - #1054: an example with no `authorization` block let one user reuse another's session; two Terraform API-key
    variables without `sensitive`.
- **M2. The linked issue's acceptance criteria** (7 items on 2 PRs). CodeRabbit runs a linked-issue check; the
  skill has none.
  - #989: a timeout did not return the protocol error #932 requires
    ([comment](https://github.com/yaalalabs/agent-kernel/pull/989#discussion_r4697708240), checked).
  - #1013: a criterion of #933 was proven by unit tests only. The skill summary noted the fact and raised nothing.
- **M3. Edge cases and lifecycle** (about 6 on 4 PRs): credential renewal during a live session (#1023), a
  framework's task-completion tool (#1018), a URL fragment kept without its page (#994), raw filenames in a diff
  (#1012).
- **M4. One instance found, siblings not swept** (2 cases): gate ordering found on one framework adapter and
  missed on another (#1018); a collision check asked for one variable and not its twin (#989).
- **M5. Naming** (4 comments on #1022, by a human reviewer, all accepted). The 15 skill comments had none.
- **M6. Data consistency and startup validation** (3 on #1023): a read that needed strong consistency, a guard a
  dotted-path store bypassed, a store built and never used.
- **M7. Wrong statements in changelog or skill text** (about 5 on 2 PRs): on #1012 the skill filed a nit on a
  fragment and missed that the fragment's claim was false
  ([comment](https://github.com/yaalalabs/agent-kernel/pull/1012#discussion_r4691381880), checked).
- Tally on the four same-commit PRs: CodeRabbit raised 30 findings, about 21 real ones the skill did not raise;
  the skill raised 25, about 4 of them shared. The two reviewers are complementary.

## Noise

- **N1. Assurances nobody verified** (2, both checked). The most damaging kind: the summary tells the author a
  risk is absent.
  - #1023: the summary said no log line carries a token; a log call with `{error!r}` did, on the same commit
    ([review](https://github.com/yaalalabs/agent-kernel/pull/1023#pullrequestreview-6071799569),
    [finding](https://github.com/yaalalabs/agent-kernel/pull/1023#discussion_r4706462783)).
  - #1018: the summary said the smolagents gates "do not fail open"; M1 shows one did
    ([review](https://github.com/yaalalabs/agent-kernel/pull/1018#pullrequestreview-6068731638)).
- **N2. Wrong diagnosis or unsound fix** (4 of 185 answered threads, about 2%): #983, #988, #990 and #1055
  ([example](https://github.com/yaalalabs/agent-kernel/pull/1055#discussion_r4836636531), checked).
- **N3. Severity too low** (4 cases on 3 PRs): bugs and security findings filed as `[nit]` or `[suggestion]`.
  - #937: a `[nit]` for "refusing a foreign thread still writes the attachments first"
    ([comment](https://github.com/yaalalabs/agent-kernel/pull/937#discussion_r4546357552), checked).
  - #1023: a `[suggestion]` for a run that still gets a token after its credential is gone.
- **N4. Nit volume:** 55 of 212 (26%), 37 of them over 300 characters. None was rejected, so this is volume, not
  proven noise.
- **N5. Duplicates:** little evidence (3 cross-referencing pairs in 212).
- Not counted: the survey listed a #1042 `[blocker]` as too high. Its reply confirms the finding (checked), so it
  is left out.

## Unclear comments

- No author asked what a comment meant (0 of 185 answered threads), and nearly every comment names a fix.
- **U1. Length:** see Numbers. 33 comments have 8 or more bullets.
- **U2. The first line is not one line:** see Numbers.
- **U3. One thread, many places:** 15 comments cite 4 or more files (one cites 13); 6 add an unrelated second
  problem ("While here: ...").
- **U4. The summary is hard to act on.**
  - 1,515 to 6,472 characters. 17 of 23 include triage of CI failures unrelated to the PR.
  - 13 of 23 carry findings only in the summary, some as untagged prose. They cannot be answered in a thread:
    authors replied in separate PR comments on #1012, #1022 and #1054, and one such nit on #1042 was never
    answered or fixed.
  - No summary says what was not reviewed, though 8 PRs change more than 100 files.

## Process gaps

- **P1. No review checked the issue's criteria** (0 of 23). 5 of the 6 linked issues carry checkbox criteria.
- **P2. The PR description is checked ad hoc:** clearly in 3 PRs, partly in 9, not in 7.
- **P3. Re-review is rare and unspecified.** All 19 PRs got commits after their last skill review; 3 were
  reviewed again. Each of those listed the earlier findings with their status, which the skill does not ask for.
- **P4. Fixes go unverified:** on #1042 another reviewer found the fix for a skill suggestion incomplete.
- **P5. A missing issue link is rarely flagged:** 13 of 19 PRs have no closing reference; 2 reviews said so.
- **P6. The file list is cut at 100** (see Numbers) and the skill has no rule for large PRs.
- **P7. The stated scope does not match use:** the skill says it reviews "someone else's PR"; 19 of 23 runs were
  on the author's own.

## Gaps traced to the skill text

Line numbers are `ak-dev-review-pr/SKILL.md` at `bd7375605`.

| # | Gap | Where | Evidence |
|---|---|---|---|
| G1 | No linked-issue step | `:40-41` (field list has no `closingIssuesReferences`); no dimension in Step 4 | M2, P1, P5 |
| G2 | Positive statements are never verified | Step 5 (`:188-196`) covers findings only; `:110` and `:212` invite assurances | N1 |
| G3 | Correctness is thin, security is absent | Dimension 2 (`:149-154`) has 4 bullets against 10 for architecture; security only at `:162` and `:231` | M1, M3, M6 |
| G4 | No sibling sweep | No rule in Step 4 or Step 5 | M4 |
| G5 | No re-review or fix check | Step 6 (`:198-200`) only dedupes; Step 1 (`:46-48`) never fetches earlier reviews | P3, P4 |
| G6 | Severity has no decision test | `:230-234`; the nit rule (`:233`) has no size or volume limit | N3, N4 |
| G7 | Comment and summary format is loose | `:212`, `:218`, `:236`; no rule keeps CI triage out of the posted body (`:243` asks for the CI status in the report to the requester only, yet 17 of the 23 surveyed reviews carry it) | U1 to U4 |
| G8 | PR description check is one clause | `:154` | P2 |
| G9 | Large PRs | `:41` (`files` stops at 100), `:63` (no coverage rule) | P6 |
| G10 | No naming or readability item | Code quality (`:156-162`) | M5 |
| G11 | Scope line does not match use | `:22` | P7 |

## Caveats

- 19 PRs, 13 by one author, one spec-only (#1055). Conclusions about spec-only reviews rest on that one PR.
- Acceptance is a weak signal: on 19 of 23 reviews the replies come from the reviewer's own account.
- "Missed" is strict only for the four same-commit PRs and the items checked at the reviewed commit (#989,
  #1054). Later bot findings on other PRs may concern code added afterwards and are not counted.
- Counts of multi-file and two-problem comments come from pattern matching and are approximate.
- Raw data was not kept in the repository.
