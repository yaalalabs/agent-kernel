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
