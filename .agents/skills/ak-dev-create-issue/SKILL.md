---
name: ak-dev-create-issue
description: >
  Capture the requirements for a change and create or complete its GitHub issue in the standard
  structure: summary, problem, numbered requirements, design and technical requirements, and a
  checkable definition of done. Use this skill when a developer describes a feature, bug, task or
  improvement that has no GitHub issue yet, when another flow skill finds none for the work, or when an
  existing issue lacks requirements or a definition of done.
license: Apache-2.0
metadata:
  author: yaalalabs
  category: developer
---

# Create or Complete a GitHub Issue

Turn a request into a GitHub issue that the rest of the Open Agent Kernel (OAK) development flow can run from: numbered requirements, technical requirements and a checkable definition of done. Load `ak-dev-sdlc` first. This skill cites its sections by name and does not repeat them.

## Inputs

- **The request** (required): the requester's words, notes, an error, a link.
- **An issue number** (optional): the issue to complete. Without one, the skill creates an issue unless its search finds one.
- **The kind** (optional): bug, performance, documentation, feature or task. Without it, Step 2 picks the kind.

## Preconditions

1. `gh auth status` succeeds. Otherwise report `State: blocked` with `Needs human: run gh auth login`.
2. `gh repo view --json nameWithOwner --jq .nameWithOwner` prints the repository of the `origin` remote. Otherwise report `State: blocked` and name the remote.

## Steps

1. **Search first.** Run the search of `ak-dev-sdlc`, *Issue Gate*. An open issue that describes the same change is completed (Step 7), never duplicated.
2. **Pick the kind and read its template** from `.github/ISSUE_TEMPLATE/` at run time. The front matter gives the title prefix, the labels and the assignees. The body gives the sections, their order and the format of each item. This skill holds no copy of that structure.

   | Kind | When | Template | Issue type |
   |---|---|---|---|
   | Bug | existing behaviour is wrong | `bug_report.md` | `Bug` |
   | Performance | behaviour is right but too slow or too heavy | `performance.md` | `Task` |
   | Documentation | only documentation changes | `documentation.md` | `Task` |
   | Feature | users get a new capability | `feature_request.md` | `Feature` |
   | Task | everything else (refactor, tooling, skills, chores) | `task.md` | `Task` |

3. **Evidence pass.** Read the code the request touches and record `path:line` for each fact that goes under Problem.
4. **Fill every section, in point form**, by `ak-dev-sdlc`, *Writing Rules*:
   - `Summary`: what and why, three sentences at most.
   - `Problem`: the evidence, under the sub-headings the template gives.
   - `Requirements`: one testable point per item, written as what must be true for the user or caller.
   - `Design and technical requirements`: first the `Spec set:` and `Review stops:` lines, each edited to one value (`ak-dev-sdlc`, *Paths and Branch* and *Review Stops and Questions*), then the constraints on the solution.
   - `Definition of done`: by `ak-dev-sdlc`, *Definition of Done and IDs*.
   - `Out of scope`, `Open questions`, `References`. A section with nothing to say holds "None.".
5. **Ask at most one batch of questions**, only for what neither the request nor the code answers. With no person present, each unanswered point goes under `Open questions`.
6. **Create the issue.** Write the body to a file from `mktemp`. In an interactive session, show the draft and create or edit the issue on the requester's word.

   ```bash
   # the labels that exist
   gh label list --limit 200 --json name --jq '.[].name'
   # the issue types that exist (prints nothing when the repository has none)
   gh api graphql -F owner='{owner}' -F name='{repo}' -f query='query($owner:String!,$name:String!){repository(owner:$owner,name:$name){issueTypes(first:20){nodes{name}}}}' --jq '.data.repository.issueTypes.nodes[]?.name'
   gh issue create --title "<prefix><title>" --body-file <file> --type <type> --label <label> --assignee <login>
   ```

   - The title is the template's prefix followed by one line that states the outcome, with no final period.
   - Pass `--label` once per template label that the first command lists. Skip a label that it does not list and name it in the report.
   - Pass `--assignee` once per assignee in the template's front matter.
   - Pass `--type` only when the second command lists the type. Otherwise create without it and say so in the report.
   - When the create call still fails on `--type`, run the search of Step 1 first: the failed call may already have created the issue. Complete that one (Step 7). Otherwise create without `--type`.
7. **Complete an existing issue.** Read it with `gh issue view <n> --json title,body,author,issueType,labels`. Map its text into the sections, add what is missing, and update it with `gh issue edit <n> --body-file <file>`, adding `--type <type>` when `issueType` is null and the second command of Step 6 lists the type. When `author.login` is not the current user (`gh api user --jq .login`), keep the original body at the end:

   ```markdown
   <details><summary>Original description</summary>

   <the original body, unchanged>

   </details>
   ```

## Output

- The issue number and URL, the path (`full` or `short`), the review-stop setting, and any label that was skipped.
- `Writes:` one issue created or edited.
- The report ends with the handover block (`ak-dev-sdlc`, *Handover Block*), with `Stage: issue`.

## Next

`ak-dev-write-spec` on the full path, `ak-dev-implement-issue` on the short path.
