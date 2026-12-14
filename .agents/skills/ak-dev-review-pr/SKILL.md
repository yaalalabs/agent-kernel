---
name: ak-dev-review-pr
description: >
  Review a GitHub pull request against its linked issue, its spec documents, and Open Agent Kernel's
  architecture, code quality, testing and security rules, then post the findings to the PR as one
  review. Use this skill when given a PR number or URL to review, e.g. "review PR 342" or "run a
  review on https://github.com/yaalalabs/agent-kernel/pull/342".
license: Apache-2.0
metadata:
  author: yaalalabs
  category: developer
---

# Review a Pull Request Against Open Agent Kernel Practices

Use this skill to review a pull request given by number or URL. It fetches the PR with `gh`, reviews the delta against Open Agent Kernel's documented practices, and posts the verified findings as one review.

This skill reviews any pull request, the author's own included. It is not for uncommitted working-tree changes. Load `ak-dev-sdlc` for the sections this skill cites.

## Goal

Produce a thorough, low-noise review that the author can act on, without duplicating feedback that is already on the PR.

## Inputs

- **PR identifier** (required): a number (`342`), a URL, or `owner/repo#number`. If only a number is given, resolve the repository from the `origin` remote of the current checkout.
- **Optional scope hints**: the requester may narrow the review ("focus on the session store changes"). Honor them, but still flag anything clearly dangerous outside that scope.

## Preconditions

1. A PR identifier resolves. Otherwise stop and ask for one. Do not guess.
2. `gh auth status` succeeds. Otherwise report `State: blocked` and `Needs human: run gh auth login`.

## Step 1: Fetch the PR Context

Gather everything first:

```bash
# The time, kept as <T> for Step 6
date -u +%Y-%m-%dT%H:%M:%SZ

# Metadata, with the linked issues
gh pr view <N> --json number,title,body,author,baseRefName,headRefName,headRefOid,state,isDraft,additions,deletions,changedFiles,closingIssuesReferences,url

# The changed files with their status (`gh pr view` lists 100 at most)
gh api repos/{owner}/{repo}/pulls/<N>/files --paginate --jq '.[] | "\(.status) \(.filename)"'

# Discussion, inline comments, earlier reviews. STRIP drops HTML comments, pictures and a bot's `<details>` blocks.
STRIP='def clean: (.user.type == "Bot") as $b | .body | gsub("<!--[\\s\\S]*?-->|<picture>[\\s\\S]*?</picture>"; "") | if $b then gsub("(^|\\n)<details>[\\s\\S]*?</details>"; "") else . end;'
gh api repos/{owner}/{repo}/issues/<N>/comments --paginate --jq "$STRIP .[] | {user: .user.login, body: clean}"
gh api repos/{owner}/{repo}/pulls/<N>/comments --paginate --jq "$STRIP .[] | {id, review: .pull_request_review_id, user: .user.login, path, line: (.line // .original_line), commit_id, body: clean}"
gh api repos/{owner}/{repo}/pulls/<N>/reviews --paginate --jq "$STRIP .[] | select(.body != \"\") | {id, user: .user.login, commit_id, body: clean}"

# CI: each failed job, and a count of those still running. No output: all passed. The review does not wait.
gh pr checks <N> --json name,bucket --jq '[.[] | select(.bucket != "pass" and .bucket != "skipping")] | group_by(.bucket)[] | if .[0].bucket == "pending" then "pending \(length) jobs" else .[] | "\(.bucket) \(.name)" end'
```

These calls return only the fields the review uses (`ak-dev-sdlc`, `token-use.md`).

The linked issues are the numbers in `closingIssuesReferences` plus each `#<n>` in the PR body that follows `Fixes`, `Closes`, `Resolves`, `Relates to` or `Related to` (any case). Read each with `gh issue view <n> --json number,title,body,state`, before any code. `Relates to` marks a partial PR, which claims only the done items its description ticks.

Then make the PR head readable locally **without touching the developer's working tree**, and take the diff from the merge base with the base branch (`baseRefName`):

```bash
git fetch origin pull/<N>/head:refs/remotes/pr/<N>
git fetch origin <base>
BASE=$(git merge-base origin/<base> pr/<N>)
git diff "$BASE" pr/<N> --diff-filter=a      # the diff, without the added files
git show pr/<N>:<path>                       # any file at the PR head
git diff --name-only "$BASE" origin/<base>   # what the base branch changed since
```

Never run `gh pr checkout`: it would switch the developer's branch. A file in both the last list and the PR's file list is a stale file.

Read every changed source file in full at the PR head, not just the diff hunks. An added file is read once: its full text is its diff. On a re-review (Step 6), the diff and the files to read are those of its item 2. When that is not possible, record the files or directories left unread for the summary.

While listing the changed files, check whether the PR includes spec documents: any added or modified `design.md`, `spec.md`, or `plan.md` under `docs/specs/<issue-number>-<short-title>/` (case-insensitive; also match a bare `spec.md` elsewhere from before the staged layout). If any exists, Step 3 is mandatory and runs before any code is reviewed.

## Step 2: Load the Standards to Review Against

Load these skills and use them as the review rubric. Do not review from memory. A rubric skill that the PR itself changes is read from the base branch.

1. **`ak-dev-code-quality`**, always: formatting, typing, logging, Python style, commit conventions, PR guidelines.
2. **`ak-dev-architecture`** and **`ak-dev-testing-conventions`**, when the PR changes a file that is not Markdown under `ak-py/`, `examples/` or `ak-deployment/`. The first holds the design principles and the **House Patterns for New Features** that every new feature is reviewed against; the second holds the test patterns. Each says which of its reference files to read for the change.
3. A PR with spec documents and no such file: `ak-dev-architecture` without its reference files, for its **House Patterns for New Features** section.

Then take the file list from Step 1 and load every specialized skill whose paths the PR touches:

| Changed paths (under `ak-py/src/agentkernel/` unless noted) | Skill to load |
| --- | --- |
| `framework/<name>/` | `ak-dev-new-framework-integration` |
| `guardrail/` | `ak-dev-new-guardrail-provider` |
| `knowledgebase/` | `ak-dev-new-knowledgebase-integration` |
| `integration/<platform>/` | `ak-dev-new-messaging-integration` |
| `core/multimodal/` | `ak-dev-new-multimodal-storage` |
| `trace/` | `ak-dev-new-tracing-provider` |
| `sandbox/` | `ak-dev-new-sandbox-provider` |
| `pipeline/transport/` | `ak-dev-new-queue-transport` |
| `identity/provider/` | `ak-dev-new-identity-provider` |
| `identity/authz/` | `ak-dev-new-authorizer` |
| `secret/` | `ak-dev-new-secret-provider` |
| `cost/gateway/` | `ak-dev-new-llm-gateway` |
| `test/core/evaluator/` | `ak-dev-new-evaluator-provider` |
| `docs/` except `docs/specs/`, `README.md`, `ak-py/README.md`, deployment/example READMEs (repo root) | `ak-dev-sync-docs-from-branch`: use its docs-surface map, the React landing and features pages included |
| `changelog.d/` (repo root) | `ak-dev-sync-changelog-from-branch` |
| `.agents/skills/` or `ak-py/src/agentkernel/skills/` (user skills) | `ak-dev-sync-skills-from-branch`: use its conventions to judge skill content and placement |

When the PR touches an area only incidentally, a skim of the skill's checklist is enough. When it *adds or substantially modifies* that kind of component, walk the guide's checklist step by step and flag every step the PR skipped.

A finding in one of these areas cites the checklist step or convention of the loaded skill.

## Step 3: Review the Spec Documents First (When the PR Contains Any)

Load `ak-dev-write-spec`: its per-document rules are the rubric.

**Judge each document at its own stage's altitude**: do not demand implementation detail from a design spec or re-litigate approved design in a plan.

- **`design.md`**: it is point-form and complete, so prose paragraphs, implementation detail and silent decisions on open questions are findings.
- **`spec.md`**: the full completeness rubric applies, and a deviation from `design.md` that is not called out is a finding.
- **`plan.md`**: it orders the spec without restating it, and restated spec content or a missing tests or sync iteration is a finding.

Then run these checks:

1. Format: a `design.md` with no `- **Status:**` line, or a `spec.md` or `plan.md` with no `- **Follows:**` line, predates the current format. A spec set with such a document is judged by the altitude rules above and the three items below only: checks 2 to 6 are skipped, and the summary rows that depend on them say `n/a: predates the format`.
2. `Status`: when the issue says `Review stops: each step`, a `spec.md` beside a `design.md` that is not `Approved` is a finding. Otherwise an unapproved design is a row in the summary table, not a finding.
3. Decisions: each design decision has a `Rejected` line, or a `Why` line when it had no second option. Decisions marked `(assumed)` are listed in the summary for the person who approves. A decision that meets the three conditions of `docs/adr/README.md` and has no record there is a `[suggestion]`.
4. Done items: each done item is checkable, and the list is identical to the issue's, tick marks aside. Issues that share a design are compared as one list.
5. Length: a `design.md` over 300 lines with no `Length` line in its header is a `[suggestion]`.
6. IDs trace end to end: each issue `R` and `T` is cited by a requirement in `design.md`; each `D` is in the spec's Done map and in exactly one plan iteration, or under After the pull request.

A failed check 3, 4 or 6 is a `[suggestion]`.

Then, across whichever documents the PR contains:

1. **Verify the documents' factual claims against the merge base** (`$BASE` of Step 1): file:line citations, config defaults, "appears in N places" counts, and described behaviors. A claim that turns out false is a finding.
2. **Review each document itself**:
   - Consistency with OAK: the design it describes passes the checks of dimension 1. A departure from a house pattern (its last three checks) that the document does not state is a finding; one stated with a reason is a `[question]` at most.
   - Internal consistency: no contradictory requirements, undefined terms, or references to components that don't exist.
   - Testability: are the stated behaviors concrete enough to verify?
3. **Extract a requirements checklist** from the documents: every "must/should/will" statement, config key, interface, and named behavior, from `design.md` and `spec.md`.

A gap between spec and implementation anchors to the implementation line where the deviation lives, or to the spec line if nothing was implemented.

## Step 4: Review Dimensions

Evaluate the delta on each dimension. For each finding, record: file, line (in the PR head), severity, what is wrong, and why, citing the specific principle or convention it violates.

A stale file from Step 1 is one `[suggestion]` in the summary that asks for a develop sync and lists the files.

### 1. Architecture & design

- **Framework-agnostic core**: no framework-specific import or logic in `ak-py/src/agentkernel/core/`, and no module-level import there of an integration, a deployment adapter or an API layer.
- **Decision records**: read the index in `docs/adr/README.md`, at the PR head, and the records that apply to the change the PR makes or designs. A departure from a record that no design decision names is a `[blocker]`.
- **Adapter pattern**: new framework/provider code implements the established base interfaces (`Agent`, `Runner`, `Module`, `AttachmentStore`, `BaseTrace`, guardrail hooks) rather than inventing parallel abstractions.
- **Config-driven behavior**: new knobs go through `AKConfig` (Pydantic, YAML/env with `AK_` prefix), not module-level constants or ad-hoc `os.environ` reads.
- **Session lifecycle correctness**: session state mutations happen inside the session context; transient per-request data uses `v_cache`, cross-request data uses `nv_cache`; no state stored on module globals.
- **Plugin interfaces**: pluggable components are registered through the existing factories/builders.
- **Config surface cohesion**: when a component already has a canonical settings surface (an object-typed Terraform variable such as `rest_service`, an `AKConfig` section, a settings dataclass, builder kwargs), new config for it belongs there, not on a disconnected sibling variable, parameter or env var. Check every layer the PR touches: the root module and the submodule it calls each have such a surface. A flat sibling is a finding unless the PR or spec states a concrete reason it cannot be a nested field.
- **Pluggable by default**: a new touchpoint with an external system, backend, or provider ships as an ABC plus adapters behind a factory in the `core/util/factory.py` shape. A single hard-wired implementation with no interface or bring-your-own path, or core code branching on backend names, is a `[blocker]` unless the spec or PR description justifies it.
- **Config reuse, no excessive knobs**: flag a new `AKConfig` block that duplicates an existing model instead of reusing or subclassing it; an `enabled` flag or `type` selector added where already-configured components could enable or select the feature implicitly; and any field with no reader in the PR. Every surviving field needs a real `description` and a default that keeps existing YAML and `AK_*` env vars valid.
- **Classes, not scripts**: feature logic is in classes with one responsibility each, with state on instances. A chain of module-level functions passing state through arguments, a `main()`-style wiring function, or mutable module globals is a finding; small stateless shared utilities and the plain tool functions bound by tool builders are the accepted exceptions.

### 2. Correctness

- Async correctness: no blocking I/O in async paths, no forgotten `await`, no unguarded shared state.
- Error handling: failures surface meaningfully; no silent `except: pass`; resources cleaned up in `finally`.
- Concurrency: anything touching `Runtime`, session stores, or streaming respects the locking model described in `ak-dev-architecture`.
- Edge cases in the changed logic (empty inputs, missing config, store misses) are handled.
- Lifecycle: expiry and renewal during a live session are handled, and cleanup runs on every exit path.
- Shared state: a cache or store shared between callers is correct for each of them, and a read that must see its own write does.

### 3. Code quality

- Type hints on all function signatures; Pydantic `BaseModel` for data models; `ABC`/`@abstractmethod` for interfaces.
- Logging via `logging.getLogger("ak.<module>")` at appropriate levels: no `print`, no root logger.
- Formatting consistent with `black`/`isort` config (line length 150 in `ak-py`, 120 in examples), and annotations in the modern style from `ak-dev-code-quality` (`list[...]`, `X | None`, `collections.abc`), which `make lint-check` enforces with ruff.
- No dead code, commented-out blocks, leftover debug output, or unrelated drive-by changes.
- No secrets, tokens, or hardcoded credentials in code, tests, or example configs.
- A name says what the thing is or does.
- Formatting or annotation style that `black`, `isort` or `ruff` would fix is one `[nit]` in the summary ("run `make lint`"), never individual comments.

### 4. Testing

- New features have tests under `ak-py/tests/`; bug fixes have a regression test.
- Tests follow the conventions skill: pytest patterns, async tests, mocking style, no real network calls.
- Existing tests were updated rather than deleted or skipped to make CI pass.

### 5. Docs & examples

- User-facing changes update the relevant docs surfaces (`README.md`, `ak-py/README.md`, `docs/docs/`, deployment/example READMEs).
- New capabilities that warrant an example include or update one under `examples/`.
- New config keys are documented where configuration is described.
- Changelog: a fragment (`changelog.d/<issue>.<type>.md`) is present when users would notice the change, its type is right, it is written for users, and `CHANGELOG.md` is not edited. The rules are in `ak-dev-sync-changelog-from-branch`.
- A change to an inventory (frameworks, integrations, providers, transports, deployment targets, headline capabilities) also updates the React landing and features pages: use the surface map in `ak-dev-sync-docs-from-branch`.

### 6. Spec conformance (when the PR contains implementation code covered by spec documents)

Walk the requirements checklist of Step 3. When the spec documents are not in this PR, they are on the base branch under `docs/specs/<issue-number>-<short-title>/` for the issue this PR implements: extract the checklist from them first (Step 3, item 3). Skip this dimension for spec-only PRs.

- Every requirement in `design.md`/`spec.md` is implemented in this PR, or its deferral is explicitly stated in the PR description or covered by a later `plan.md` iteration. Silent omissions are findings.
- The implementation matches the spec's stated behavior, naming, config keys, and interfaces. Deviations are findings even when the deviation looks reasonable, phrased as `[question]` if the code might be right and the spec stale.
- Behavior implemented beyond the spec is flagged as a `[question]`: either the spec should grow or the code should shrink.
- When a `plan.md` exists, the PR maps to its iterations. A PR that implements half of one iteration and a third of another warrants a `[question]` about the intended slicing.
- Tests exercise the behaviors the spec promises, not just the code that happens to exist.

### 7. Security

- Fail-open paths: a missing config block, an absent header, an exception or an unknown value denies; it never allows.
- Authority between callers: a token, session or credential issued for one caller is never returned to another.
- Secrets: none appear in logs, error messages, `repr` output, examples or docs. A log line carries the exception type, not the exception.
- Sensitive inputs: an input that holds a secret is marked sensitive (a Terraform variable has `sensitive = true`).
- Entry points: every new entry point (route, tool, handler) passes the same authentication and authorisation as its siblings.

### 8. Issue conformance

- Every `R` and `T` of each linked issue is met, or its deferral is stated in the PR description.
- Every `D` that the PR ticks is re-checked by reading: the test exists and asserts the behaviour, the file exists, CI ran the command and passed. `Done items verified` counts those. A ticked item that states no evidence is a `[suggestion]`. A ticked item whose evidence does not hold is a `[blocker]`.
- A PR that says `Fixes #<n>` and leaves a `D` unmet is a `[blocker]`: merging would close the issue early.
- A PR with no linked issue is a `[blocker]` in the summary, unless `author.is_bot` is true.
- An issue with no `R` or `D` items predates the structure: the PR is checked against its stated requirements or acceptance criteria, and the summary says so. That is not a finding.

### 9. Consistency

Check the pairs of `ak-dev-sdlc`, *Consistency*. Each mismatch is a finding that names the stale artifact and the edit to make. A title type that does not match the change (a `docs:` title on a behaviour change) and a description that lists changes the diff does not contain are findings.

## Step 5: Verify Findings

Before anything is posted, re-check every finding against the full file at the PR head (`git show pr/<N>:<path>`):

- Is the "missing" handling actually present elsewhere in the file or a caller?
- Is the flagged pattern already established convention in neighboring code?
- Would the suggested change actually work in this codebase?

Drop anything that does not survive verification.

Then run three more checks before posting:

1. Sibling sweep: for each finding, look for the same defect in the sibling adapters, variables and code paths, and list each hit in the comment's `Also at` line.
2. Assurances: a statement that something is safe, covered or absent passes the same verification as a finding, or is removed from the review.
3. Read-cold test: can the author tell what is wrong and what to change from this comment alone? A comment that fails is rewritten, not lengthened.

## Step 6: Deduplicate Against Existing Feedback

Run the three comment and review calls of Step 1 again with `.[] | select((.updated_at // .submitted_at) > "<T>")` in place of `.[]`, and its checks call: others post and CI finishes while a review is written. Compare surviving findings against everything fetched (resolved threads included). Skip any finding that a human or previous automated review has already raised on the same code, even if worded differently. A skipped finding is still open, also when its thread is resolved: it counts under its tag for the first line of the summary, and the summary links it under `Open from other reviewers`.

An earlier review whose body opens with `**Ready` or `**Not ready`, or whose inline comments open with a severity tag, is an earlier pass of this skill. When one exists:

1. Each earlier finding gets one status: `fixed` (the code at the head no longer has the problem, verified by reading it and not by the author's reply), `open`, or `withdrawn` (the reply shows the finding was wrong).
2. The new review covers `git diff <E> pr/<N> -- <the file list of Step 1>` in full, on every dimension, where `<E>` is the `commit_id` of the earlier review. The file list keeps a merge of the base branch since that review out of the diff, and a hunk that `git diff $(git merge-base <E> "$BASE") "$BASE" -- <file>` also shows came in with one: it is not the PR's.
3. An `open` finding is not posted again. The summary lists it with its link.

## Step 7: Post the Review to the PR

Post **one** review containing all inline comments plus a summary body, never a stream of individual comments. Write the request to a file from `mktemp` and submit it:

```bash
gh api repos/{owner}/{repo}/pulls/<N>/reviews --input <file>
```

The request, the shape of a comment with its example, and the shape of the summary are in `review-format.md`, beside this file. Read it before writing the first comment.

Rules for the posted review:

- **Always use `event: COMMENT`.** Never `APPROVE` or `REQUEST_CHANGES`: approval decisions belong to human maintainers.
- Inline comments can only anchor to lines present in the diff. `line` is the line number in the head version, with `side: RIGHT` (use `start_line` + `line` for multi-line comments). For a finding about a *deleted* line use `side: LEFT`. For findings that cannot be anchored to a diff line (e.g. "missing tests", "docs not updated"), put them in the summary body instead.
- If posting fails on a specific comment (usually a line-anchoring error), move that finding into the summary body and retry rather than dropping it.

Each comment opens with one severity tag:

- `[blocker]`: wrong behaviour, data loss, a security defect, a clear architecture violation, or no linked issue, whatever the size of the fix.
- `[suggestion]`: the code should change, but it does not block merging.
- `[nit]`: the fix is trivial. The comment is its first line only, with a suggestion block when one fits.
- `[question]`: one question the author can answer in a line. The first line is the question.

A CI failure that the PR did not cause, or whose cause is not known, is not triaged in the posted review. The `CI` row names the failing jobs.

## Output

After posting, report back to the requester:

1. The PR reviewed (number, title, link) and its CI status. CI detail belongs here, not in the posted review.
2. If the PR contained spec documents: the spec verdict first, which documents were reviewed (`design.md`/`spec.md`/`plan.md`) and the findings on each; then, if the PR also contains implementation, which requirements are implemented, deferred, missing, or deviated from. For a spec-only PR, state which stage it advances and that dimension 6 was skipped.
3. A findings summary grouped by severity, each with `file:line` and a one-line description, and the status of each earlier finding.
4. Which findings were skipped as duplicates of existing PR feedback.
5. A link to the posted review.
6. With **no** findings, still post the summary-only review and say so.

Writes: one review.

The report closes with the handover block (`ak-dev-sdlc`, *Handover Block*), with `Stage: review` and the review URL under `Wrote`. An open `[question]` goes under `Needs human`.

## Next

`Next` is `ak-dev-implement-issue` when a `[blocker]` or a `[suggestion]` is open, and `none` otherwise.
