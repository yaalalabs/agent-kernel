---
name: ak-dev-write-spec
description: >
  Write the spec documents for a planned Open Agent Kernel change under
  docs/specs/<issue-number>-<short-title>/ from its GitHub issue, in three ordered stages: a design
  spec (design.md), an implementation spec (spec.md) and an implementation plan (plan.md). Use this
  skill when asked to write or update a design, spec, plan, or research notes for a feature,
  refactor, or fix before it is implemented, e.g. "write a design spec for issue #492".
license: Apache-2.0
metadata:
  author: yaalalabs
  category: developer
---

# Write a Spec for a Planned Change

Use this skill when asked to produce spec documents for Open Agent Kernel work before (or instead of) implementing it. Load `ak-dev-sdlc` first. This skill cites its sections by name and does not repeat them.

A change is specified in **three documents, written in strict order**, all in one folder under `docs/specs/` (named in Inputs):

| Stage | File | What it is | Written when |
|---|---|---|---|
| 1 | `design.md` | Concise, point-form, hierarchical requirements: what changes and why | First |
| 2 | `spec.md` | Detailed design and implementation components, following the design | After `design.md` (after its approval when review stops are on) |
| 3 | `plan.md` | Concise breakdown of the implementation into iterations/steps | After `spec.md` |

The same folder may also hold an optional `research/` subfolder with the investigation behind the design (see Optional: `research/`).

This skill is for **writing these documents**, not for implementing the change they describe.

## Readers

Each document is written for its first reader: what that reader does not know, what they need, and what the document leaves out.

| Document | Readers, first then second | The first reader does not know | Needs | Leaves out |
|---|---|---|---|---|
| `design.md` | maintainer who approves, then the agent writing `spec.md` | the current state of the code touched; the options that were dropped | decisions with rejected options, requirements, done items | code, implementation detail |
| `spec.md` | agent that implements, then a maintainer spot-checking | the design discussion; anything the spec set does not say | exact paths, names, signatures, defaults, errors, tests | rationale already in `design.md` |
| `plan.md` | agent that implements, then a maintainer tracking progress | what earlier sessions finished | order, a verify command per iteration, done items closed | spec content |

## Inputs

- **Issue:** the issue is the source. Run `ak-dev-sdlc`, *Issue Gate*, then read the issue.
- **Output directory:** the documents go in `docs/specs/<issue>-<slug>/`, or in `docs/specs/<n1>-<n2>-<slug>/` for two issues. The slug is a short lowercase kebab-case title of the change, as in `docs/specs/492-shared-database-drivers/`.
- **Issue items:** Requirements cite `R` and `T` IDs. An issue item that the design does not cover is named under Non-goals, never dropped silently.

## Preconditions

1. The issue gate passed.
2. The branch is not `develop`. On `develop`, create the branch first (`ak-dev-sdlc`, *Paths and Branch*).
3. The path is full. On the short path, stop with `Next: ak-dev-implement-issue`.

## Which Stage Are You In?

Route from what the requester asked for and what already exists in the output directory:

- No `design.md` yet, or the request is "write a spec/design for X" → **Stage 1**: write `design.md`.
- `design.md` exists and `spec.md` does not, or the requester asks for the implementation spec → **Stage 2**: write `spec.md`.
- `design.md` and `spec.md` exist and `plan.md` does not, or the requester asks for the plan/breakdown → **Stage 3**: write `plan.md`.
- Asked to update an existing document → update that document; if the update changes requirements in `design.md`, flag that downstream `spec.md`/`plan.md` need re-alignment.
- All three documents exist and an issue item (`R`, `T` or `D`) differs from `design.md`, because the issue changed after the spec set was written → **realign**: update `design.md` (its Requirements and Definition of done, with `Status: In review`), then `spec.md`, then `plan.md` (a changed item's iteration is unticked), each for the changed items only. Implementation resumes once all three match the issue.
- Asked to capture or record research (a provider survey, a prior-art comparison, a benchmark, a spike) → write it under `research/`. This can happen before `design.md` exists and does not, on its own, start Stage 1.

With review stops off, continue to the next stage in the same run. With review stops on, stop after each document (`ak-dev-sdlc`, *Review Stops and Questions*).

## Why These Documents Are Held to a High Bar

The spec set is the contract the implementation PR is reviewed against: `ak-dev-review-pr` reviews any spec in a PR *before* reading code, extracts every must/should statement into a requirements checklist, and flags silent omissions and deviations in the implementation. A vague or unverified spec therefore produces noisy reviews and undetectable regressions. Two properties matter most:

1. **Every factual claim about the current code is verified, not remembered.** File paths, line numbers, config defaults, "this appears in N places" counts, and behavior descriptions will be re-checked by reviewers against the base branch. One wrong claim taints trust in all the others.
2. **Every requirement is concrete enough to test.** "Must retry 3 times with a 2-second delay and re-raise the last error" is checkable; "must handle connection failures robustly" is not.

## Optional: `research/`

Some changes need investigation before the design is credible: a provider survey, a prior-art comparison, a benchmark, or a throwaway spike. Preserve that work in a `research/` subfolder of the output directory instead of losing it or inlining it into `design.md`:

```
docs/specs/<issue>-<slug>/
├── research/            # optional, written before or alongside design.md
│   ├── README.md        # optional index: each file's one-line takeaway and status
│   └── <topic>.md       # one file per topic
├── design.md
├── spec.md
└── plan.md
```

- **Optional, and not a stage.** Skip it for changes that need no investigation. It is never generated after `plan.md` to backfill.
- **What goes in it.** It holds the raw material behind the design's decisions: surveys, prior-art comparisons, benchmark results, spike findings, decision logs, and notes from external sources.
- **`design.md` distills; `research/` backs.** The design states the decision and *cites* the research file it leans on (e.g. "per-session is the default, see `research/lifecycle-survey.md`"). Do not paste long surveys into `design.md`.
- **A different bar.** Research is held to the *claims-are-true* bar (property 1 above): verified code citations, and external claims marked as verified or not. It is not held to the point-form, concise, review-cycle bar of `design.md`, so it may be long-form and exploratory, and it is not rewritten every review cycle.
- **Not requirements.** `ak-dev-review-pr` does not extract requirements from `research/` or hold it to the spec rubric. Reviewers may consult it for context.
- **Large or reusable research** may instead live as its own research-companion dev skill under `.agents/skills/`. Use `research/` for change-scoped material, and promote it to a skill only when it is a durable reference in its own right.

---

## Stage 1: `design.md`, the Design Spec

`design.md` tells the maintainer who approves it **what is changing and why**, in minutes, not an afternoon. It is point form throughout: bullets, not paragraphs, kept hierarchical (a parent point with indented sub-points), with every point atomic enough for a reviewer to comment on it alone.

### Prepare

1. Load **`ak-dev-architecture`**, and the reference files its table names for the change: the design must fit the documented architecture (coupling direction, adapter pattern, config via `AKConfig`, pluggable interfaces), not re-derive it. Its **House Patterns for New Features** section is the rubric every design is held to: pluggable by default (ABC + factory + dotted-path BYO, even when one backend ships first), reuse of existing configuration over new knobs (existing config implicitly enables the feature where it applies), and classes over script-style functions. A design that departs from one of them says so in an explicit point with the reason; a silent departure is a review finding. When the change adds a component of a kind covered by an `ak-dev-new-*` skill (the path table of `ak-dev-review-pr`, Step 2, lists them), load that skill too: its checklist defines what "complete" means for the requirements.
2. Do a **scoped evidence pass**: read the code the change touches well enough that every point you write is verified, and record `path:line` for the claims that motivate the change. The document stays point-form, but the points must still be true.
3. If a `research/` folder exists (or you just did investigation worth keeping), draw the Motivation and decisions from it. If the investigation is worth preserving but isn't captured yet, write it under `research/` first (see Optional: `research/`).
4. Read the index of the architecture decision records in `docs/adr/README.md`, then each accepted record whose `applies_to` matches the change, as that file defines it. The design follows them. A departure is a design decision whose `Why` line names the record, by rule 3 of that file.

### Make the Design Decisions

Design decisions are made here. Design within the documented rules, and when the change unifies or refactors existing behavior, decide deliberately:

- **Coupling direction**: core never imports from `framework/`, `integration/`, `deployment/`, or `api/`. Shared code consumed by both core and deployment lives under `core/` (e.g. `core/util/`), and must not read deployment-specific config.
- **Config-driven, explicitly**: new knobs go through `AKConfig`; shared low-level components take explicit constructor parameters and leave config reading to the stores/factories that own a config section.
- **Adapter conventions**: wrap, don't abstract over; no feature-forcing; consistent shape with siblings in the same category.
- **Pluggable by default**: any touchpoint with an external system, backend, or provider is an ABC plus thin adapters selected by a factory in the `core/util/factory.py` shape (`if/elif` real imports for built-ins, `require_extra`, `resolve_dotted` for BYO). Core consumes only the ABC; no `if/else` on backend names outside the factory. Shared lifecycle behavior (retries, health checks, TTLs) lives in one reused component, not per adapter.
- **Config reuse before new fields**: for every configuration need, first find the existing `AKConfig` model that expresses it and reuse it whole (the way `sandbox.broker.queue` reuses `_QueuesConfig`) or subclass it to change defaults only. Let already-configured components enable the feature implicitly where that is unambiguous (the session backend providing the WebSocket connection store is the model). Add a field only when nothing existing can be derived from, and record the reason next to the field in the spec.
- **Classes, not scripts**: components are classes with one responsibility each and instance-held state; module-level functions are justified individually as small, stateless, shared utilities. When two classes would share logic, the spec names the base class or shared component that holds it.
- **When unifying divergent copies**: for each divergence the evidence pass found, state which behavior wins and why. These become the Behavioural changes section of `spec.md`. A unification that doesn't enumerate its behavior changes is describing a different change than the one that will ship.

Record one design decision for each choice a reviewer could have made differently, in the template's form. Write `Why` only when `Chosen` and `Rejected` do not already say it. A decision with no second option has a `Why` line alone.

A decision that meets the three conditions of `docs/adr/README.md` also gets a record: write `docs/adr/<issue>-<slug>.md` from `docs/adr/template.md`, add its row to the index, and end the decision with its `ADR:` line.

### Write the Document

1. Start from `templates/design.md` (the three templates are beside this file). Remove a template's HTML comments from the document you write; this holds for all three.
2. `Status` is `In review` when the stage ends. `Draft` is only for a document saved unfinished. `Approved` follows `ak-dev-sdlc`, *Review Stops and Questions*.
3. Motivation links to the issue's Problem and adds only code evidence found during design, each with `path:line`.
4. Requirements follow these rules:
   - **Pluggability is a requirement, not an afterthought**: when the change touches an external system, backend, or provider, the Requirements name the ABC, the factory (built-in short names, `require_extra` on optional SDKs, the dotted-path bring-your-own branch), and the contract test suite the backends subclass. One backend shipping first is fine; one backend being the only possible one is not.
   - **Configuration points are explicit about reuse**: a `### Configuration` area (or equivalent) states which existing `AKConfig` models and blocks the feature reuses or subclasses (`_QueuesConfig`, `_ResponseStoreConfig`, the `_RedisConfig`/`_DynamoDBConfig`/... connection models, presence-enabled blocks such as `thread`/`schedule`), whether already-configured components implicitly enable the feature, and every *new* field with a one-line reason it cannot be derived from existing config. "No new configuration" is a valid and preferred outcome; write it down so reviewers can confirm it. Do not add an `enabled` flag or a duplicate `type` selector when existing configuration can stand in for that decision.
   - **Components are classes**: name the classes the change introduces (ABC, backends, factory, orchestrating manager/handler/runner, Pydantic models) and their single responsibility. A design whose components are module-level functions is redesigned before review, not after.
   - **Component diagram**: add **one** simple diagram (Mermaid) only if it genuinely clarifies how components relate. Do not add more diagrams, sequence charts, or decoration: an over-diagrammed design is harder to review, not easier.
   - **Complete but concise**: every requirement is present, with no prose padding and no implementation detail (that belongs in `spec.md`). A point that needs a paragraph to explain is probably an implementation detail: push it down to Stage 2 or split it.
   - **Testable**: each requirement is concrete enough to test (see the high bar above). Point form is a format constraint, not a precision discount.
5. Definition of done is the issue's checklist copied as it is, IDs kept, the standard items line last. For several issues it is their checklists as one list: an ID that two of them use carries the issue number (`#881 D1`), and the standard items line appears once when the issues' lines are equal, and once per issue with its number when they differ.
6. Each open question carries a recommendation. An answered question becomes a design decision and leaves the section, which then reads "None.". `Approved` needs zero open questions.
7. Length: the target is 300 lines. Detail moves to `spec.md` or `research/` first. A design that is still longer adds `- **Length:** <reason>` to its header.
8. The rules of `ak-dev-sdlc`, *Writing Rules*, apply.

---

## Stage 2: `spec.md`, the Implementation Spec

`spec.md` details **how** the design is built: the detailed design and the implementation components.

### Step 1: Load the Standards to Design Against

Load these skills before writing, so the spec fits the documented architecture instead of re-deriving it:

1. **`ak-dev-architecture`** (always), with the reference files its table names for the change: design principles, house patterns, core abstractions, directory structure.
2. **`ak-dev-code-quality`** (always): the conventions the implementation must follow (typing, logging, formatting, commit/PR rules).
3. **`ak-dev-testing-conventions`** (always): testing requirements must use real patterns (pytest, async, monkeypatching config, existing test files and their patch targets).

Then route from the areas the change touches to the specialized `ak-dev-new-*` skills, exactly as `ak-dev-review-pr` Step 2 does. When the change adds a component of one of those kinds, the skill's checklist (factory registration, config section, optional-dependency extra, exports, tests, example) defines what "complete" means.

### Step 2: Investigate the Current Code (the Evidence Pass)

Before writing a word of detailed design, read the code the change touches and collect evidence:

- Read **every file** that will be created, modified, or deleted, fully, not just the region you expect to change.
- For each claim the spec will make, record `path:line` at the time of writing. Verify counts by enumerating: if you write "this logic appears in seven places", list the seven places.
- Check the supporting surfaces that specs routinely get wrong:
  - **Config**: read the actual Pydantic classes in `ak-py/src/agentkernel/core/config.py` for field names, types, defaults, descriptions, and which sections are `Optional` (a missing block may raise `AttributeError`, `ValueError`, or nothing, depending on the default).
  - **Optional dependencies**: check which extras in `ak-py/pyproject.toml` cover which imports, and which factory paths actually have `try/except ImportError` (only some do, so verify per path).
  - **Factories and wiring**: for `SessionStoreBuilder`, `AttachmentStorageManager`, `ResponseStoreFactory` and the framework/provider factories, record what selects the component and what error behavior each has.
  - **Existing tests**: find which test files cover the area and what they monkeypatch. `plan.md` must name the patch targets that move.
  - **Dev skills**: grep `.agents/skills/` for references to classes/files the change moves or renames. The plan's final iteration updates them.
- Note behavior asymmetries between the copies/paths you touch (e.g. one swallows errors where its twin propagates, one checks config where another doesn't). Each asymmetry forces a decision that the spec set must make explicitly.

### Step 3: Make the Implementation Decisions

Only implementation-level decisions are made here. Record each as `SD<n>` in the `Chosen`, `Rejected`, `Why` form. A design-level decision found now goes back to `design.md`, as in the `design` row of `ak-dev-sdlc`, *Develop Sync* (the table in its `develop-sync.md`).

### Step 4: Write the Spec

1. Start from `templates/spec.md`. Omit a section only when it is genuinely empty, never to save effort.
2. The implementer chooses nothing: every path, name, signature, default, error message and test name is given. "TBD", "etc." and "or similar" do not appear.
3. The Done map lists every `D` with the test, command or check that proves it.
4. The spec does not restate rationale that `design.md` holds.

### Step 5: Cover the Details Specs Routinely Omit

Walk this checklist before calling the spec done. These are the gaps reviews find in otherwise-strong specs:

- **Exception scope**: any retry/error-handling behavior states *which exception types* it catches. When existing copies differ (one catches `RedisError`, another bare `Exception`), unifying silently changes behavior, so pick and document.
- **Concurrency contract**: for any component shared across threads (ECS consumer threads, `ThreadRunner` tasks) or event loops, state the thread-safety expectation. Lazy init and check-then-act reconnects that are fine per-event-loop can race in multi-threaded consumers.
- **Per-operation cost**: if the design adds work to every operation (a health-check ping, an extra round trip), name it on the hot paths it lands on and accept or mitigate it explicitly.
- **Naming consistency**: within one new package, one concept gets one name. Don't rename a method on one backend and keep the old name on its sibling.
- **Riskiest consumer gets a test**: the Testing section must cover the consumer whose code changes shape the most, not only the shiny new component. If that consumer has no existing test file, the plan adds one.
- **Absolute claims audited**: every "all", "only", "never", "each" claim gets checked against each instance it quantifies over. Where reality is "some", write "some" and name which.
- **Config compatibility**: field names, types, and defaults before vs after; effect on existing YAML and env vars; what happens to field *descriptions* (they surface in generated docs).
- **Config reuse audited**: every new `AKConfig` field was checked against the existing models (`grep "class _" ak-py/src/agentkernel/core/config.py`); anything that duplicates an existing shape is replaced by reuse or a defaults-only subclass; no `enabled`/`type` field was added where already-configured components can enable or select the feature; every surviving field has a named reader in the spec.
- **Pluggability complete**: ABC, factory branch(es), `require_extra` on optional SDKs, dotted-path BYO, and the contract test are all named; the first backend is not hard-wired anywhere in core.
- **Class structure**: each component is a class with a single responsibility; each module-level function is listed with its justification; shared logic between classes has a named home (base class or shared component).
- **Data compatibility**: state, either way, whether data written before the change is read back identically after it.

### Step 6: Self-Review Against the Review Rubric

`ak-dev-review-pr` Step 3 will judge the spec set on completeness, consistency with the architecture skills, internal consistency, and testability. Pre-empt it:

1. Extract your own requirements checklist from `design.md` and `spec.md`. Every requirement must map to a spec section (and later a plan iteration); anything that doesn't is either missing or shouldn't be stated as a requirement.
2. Re-verify each `path:line` citation and quoted default against the current base branch (they go stale fast on an active repo).
3. Check for undefined terms, contradictory requirements, and references to components that don't exist.

---

## Stage 3: `plan.md`, the Implementation Plan

`plan.md` breaks the implementation into **iterations**: it says *in what order* the spec gets built, not *how* (that detail already lives in `spec.md`). Keep it concise, simple, and easily understandable; do not restate spec content.

1. Start from `templates/plan.md`.
2. `Progress` has one line per iteration. A line is ticked when that iteration's Verify passes.
3. Each iteration has `Goal`, `Files`, `Steps`, `Closes` and `Verify`. `Closes` names the `D` items the iteration completes. Every `D` appears in exactly one iteration. The exception is a `D` that can be checked only once the PR is open (a review trial, a CI result): it goes under `## After the pull request`, which is not an iteration and has no `Progress` line.
4. Each iteration leaves the branch in a working, testable state.
5. Every `spec.md` component appears in exactly one iteration.
6. The Tests iteration and the "Sync docs, skills and changelog" iteration are never omitted.

---

## After plan.md

1. Commit the documents, because the sync needs a clean tree.
2. Run `ak-dev-sdlc`, *Develop Sync*.
3. Edit each issue of the spec set once: add the spec folder under References, and apply any item change the requester agreed to in the issue that holds the item. To do it, fetch the body with `gh issue view <n> --json body --jq .body > <file>`, edit the file, and send it with `gh issue edit <n> --body-file <file>`.

## Output

Report back to the requester:

1. Which stage you completed, the document path(s), and a summary of the key decisions.
2. Open questions you could not resolve from the code: decisions the requester must make, listed explicitly (these also appear in `design.md`).
3. For Stage 2+: behavioural changes the design implies, so nobody discovers them in review.
4. For Stage 3: which `ak-dev-*` skills and docs surfaces the implementation will need to update (from the plan's final iteration).

Writes: files under docs/specs/ and docs/adr/; commits of them; one merge commit; one edit of each issue of the spec set.

The report ends with the handover block (`ak-dev-sdlc`, *Handover Block*). `Stage` is `design`, `spec` or `plan`.

## Next

- With review stops on, the next skill is this one again, for the next document, after the requester's word.
- After `plan.md`, the next skill is `ak-dev-implement-issue`.
