# Review Format

The request, the comment shape and the summary shape for a review, read from `ak-dev-review-pr`, Step 7.

## The request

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

## A comment

A comment covers one problem. It has a first line, then at most four labelled lines, each one sentence, with no nested bullets:

```markdown
**[blocker]** <what goes wrong and for whom, in plain words, 120 characters at most>

- When: <one concrete case: the input and the wrong result>
- Why: <the cause> (`path:line`)
- Fix: <the change to make>
- Also at: <other locations with the same problem>
```

- The first line states the effect, not the mechanism, and holds at most one code name. The 120 characters do not count the tag.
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

## The summary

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

- The first line says `Not ready` when a `[blocker]` is open, from this review, an earlier one or another reviewer, and names what blocks it.
- Otherwise it says `Ready`, followed by what is left: `no findings`, or the count by tag (`2 suggestions, 1 nit`). The count includes earlier findings still open and findings skipped as duplicates.
- A row may add a short reason after its value (`n/a: the issue predates the done-item structure`).
