---
name: ak-dev-create-issue
description: >
  Create the GitHub issue for an Open Agent Kernel change, or complete an existing one, in the
  standard structure that the rest of the development flow runs from. Use this skill when a developer
  describes a feature, bug, task or improvement that has no GitHub issue yet, when another flow skill
  finds none for the work, or when an existing issue lacks requirements, a definition of done or an
  estimate.
license: Apache-2.0
metadata:
  author: yaalalabs
  category: developer
---

# Create or Complete a GitHub Issue

Turn a request into a GitHub issue that the rest of the Open Agent Kernel (OAK) development flow can run from: numbered requirements, technical requirements, a checkable definition of done, a story-point estimate and its dependencies. Load `ak-dev-sdlc` first. This skill cites its sections by name and does not repeat them.

## Inputs

- **The request** (required): the requester's words, notes, an error, a link.
- **An issue number** (optional): the issue to complete. Without one, the skill creates an issue unless its audit finds one.
- **The kind** (optional): bug, performance, documentation, feature or task. Without it, Step 2 picks the kind.
- **The milestone** (optional): an open milestone, or `standalone`. Without it, Step 8 asks.

## Preconditions

1. `gh auth status` succeeds. Otherwise report `State: blocked` with `Needs human: run gh auth login`.
2. `gh repo view --json nameWithOwner --jq .nameWithOwner` prints the repository of the `origin` remote. Otherwise report `State: blocked` and name the remote.
3. `gh auth status` lists the `project` scope, which Step 9 needs to set the estimate on the project. Otherwise the issues are still created with the estimate in their body, and the report says `Needs human: run gh auth refresh -s project`.

## Steps

1. **Audit the open issues for a duplicate.** Skip this step when the requester gave an issue number. Search the open issues at least three times, each with a different set of 3 to 6 keywords: the outcome the requester wants, the component or setting it touches, and, for a bug, the error text or symptom.

   ```bash
   gh issue list --state open --search "<keywords> in:title,body" --limit 20 --json number,title,url
   ```

   - Read the body of each likely hit with `gh issue view <n> --json title,body,url`.
   - An open issue matches when it asks for the same outcome in other words, when it already covers the request as one of its parts, or when it overlaps the request in part.
   - On any match, **stop before drafting or writing anything.** List each match with its number, title, URL and one line on how it overlaps. Ask the requester to choose: complete that issue (Step 10), create a new issue anyway, or stop. Continue only on their answer.
   - With no person present, end with `State: blocked` and `Needs human: choose between #<n> and a new issue`.
   - A closed issue on the same change is not a match. The new issue lists it under `References`.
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
   - `Estimate`: by Step 5. `Dependencies`: by Step 7.
   - `Out of scope`, `Open questions`, `References`. A section with nothing to say holds "None.".
5. **Estimate the story points.** Story points measure how big the work itself is, relative to other work, never how long it takes.
   - Use only these values. The size in brackets is the value of the project's `Size` field.

     | Points | Size | The work is |
     |---|---|---|
     | 1 | `XS` | trivial: a config value or a wording fix |
     | 2 | `S` | small and well understood |
     | 3 | `M` | the baseline: a typical small change the team knows well |
     | 5 | `L` | moderately complex, or has some unknowns |
     | 8 | `XL` | large: spans several components or integrations |

   - Size the work against the 3-point baseline: smaller, about the same, or how many times larger.
   - Weigh four factors and write one line for each under `Estimate`. **Complexity:** how hard the work is and how many parts move. **Uncertainty:** what is still unknown, and what waits on others. **Volume:** how much work there is even when it is simple; the same edit in 50 files scores above one edit. **Risk:** how likely the change breaks something else.
   - Size the work, not the person or the tool. Never convert points to hours or days. Never lower the points because AI tools make the work faster.
   - Write `Story points: <n> (<size>)`. The number is a proposal; the team confirms or changes it when it plans the work.
6. **Split work above 8 points.** One issue may be large, but never above 8 points.
   - When the estimate is above 8, split the work into the fewest issues that each come to 8 points or less. Aim for pieces of 3 to 8 points. Do not cut the work into 1- or 2-point fragments unless a piece is naturally that small.
   - Split by outcome, not by layer. Each piece delivers one result a user or caller can see, has its own `R` and `D` items, tests and docs, and can merge on its own. "Write the code", "write the tests" and "update the docs" as three issues is not a valid split.
   - When no split brings every piece to 8 or less, unknowns remain. Put them under `Open questions` and ask the requester; with no person present, end with `State: blocked`.
   - Create one parent issue of type `Epic`, with the title prefix `[EPIC] `. It holds `Summary`, `Problem`, `Out of scope`, `References` and the ordered list of its pieces. It has no estimate of its own: its size is the sum of its pieces. Specs, branches and pull requests run on the pieces, never on the Epic.
   - Each piece is a normal issue from its own template (Steps 2 to 5), attached to the Epic as a sub-issue in Step 9. A piece that needs another piece first lists it under `Dependencies` (Step 7).
7. **Find the dependencies.** A dependency is work this issue cannot be finished without: code, an API, infrastructure or a decision that does not exist yet. Work that is only related goes under `References`, not here.
   - For each dependency, search the open issues as in Step 1. An open issue that covers it is linked as it is.
   - When no open issue covers it and the work belongs in this repository, draft an issue for it with Steps 2 to 7, so it gets its own kind, estimate, split and dependencies. It is created in the same pass as this issue. Work already drafted in the pass is linked, never drafted twice, and a loop of dependencies goes under `Open questions`.
   - Work outside this repository (another team, an upstream library) gets no issue here. Name it under `Dependencies` with its link.
   - List each dependency under `Dependencies` as `- Blocked by #<n>: <why>`. Step 9 also links it on GitHub.
8. **Ask one batch of questions.**
   - Always ask whether the work belongs to a milestone. List the open milestones and offer `standalone`:

     ```bash
     gh api 'repos/{owner}/{repo}/milestones?state=open' --jq '.[].title'
     ```

   - Add only the points that neither the request nor the code answers.
   - With no person present, the issues are standalone, and each unanswered point goes under `Open questions`.
9. **Create the issues.** In an interactive session, show the whole draft first: every issue to create (this one, the Epic and its pieces, new dependency issues), each with its title, story points, size, milestone and links. Create them on the requester's word. Write each body to a file from `mktemp`. Create blocking issues first, so their numbers exist when the others refer to them.

   ```bash
   # the labels that exist
   gh label list --limit 200 --json name --jq '.[].name'
   # the issue types that exist (prints nothing when the repository has none)
   gh api graphql -F owner='{owner}' -F name='{repo}' -f query='query($owner:String!,$name:String!){repository(owner:$owner,name:$name){issueTypes(first:20){nodes{name}}}}' --jq '.data.repository.issueTypes.nodes[]?.name'
   gh issue create --title "<prefix><title>" --body-file <file> --type <type> --label <label> --assignee <login> --milestone "<milestone>"
   ```

   - The title is the template's prefix followed by one line that states the outcome, with no final period.
   - Pass `--label` once per template label that the first command lists. Skip a label that it does not list and name it in the report.
   - Pass `--assignee` once per assignee in the template's front matter.
   - Pass `--milestone` on every issue of the pass, the Epic included, unless the answer was `standalone`.
   - Pass `--type` only when the second command lists the type. Otherwise create without it and say so in the report.
   - When the create call still fails on `--type`, run the search of Step 1 first: the failed call may already have created the issue. Complete that one (Step 10). Otherwise create without `--type`.

   Then put each issue on the project with its estimate, and add the links:

   ```bash
   # the projects linked to the repository: use the one whose fields include Estimate and Size
   gh api graphql -F owner='{owner}' -F name='{repo}' -f query='query($owner:String!,$name:String!){repository(owner:$owner,name:$name){projectsV2(first:10){nodes{id number title owner{login}}}}}' --jq '.data.repository.projectsV2.nodes[]'
   gh project field-list <number> --owner <login> --format json --jq '.fields[] | select(.name=="Estimate" or .name=="Size")'
   # add the issue to the project and set both fields
   item=$(gh project item-add <number> --owner <login> --url <issue-url> --format json --jq .id)
   gh project item-edit --id "$item" --project-id <project-id> --field-id <estimate-field-id> --number <points>
   gh project item-edit --id "$item" --project-id <project-id> --field-id <size-field-id> --single-select-option-id <size-option-id>
   # links take the database id of the other issue
   id=$(gh api repos/{owner}/{repo}/issues/<m> --jq .id)
   gh api -X POST repos/{owner}/{repo}/issues/<n>/dependencies/blocked_by -F issue_id="$id"   # #<n> is blocked by #<m>
   gh api -X POST repos/{owner}/{repo}/issues/<epic>/sub_issues -F sub_issue_id="$id"        # #<m> is a piece of the Epic
   ```

   - The Epic goes on the project without `Estimate` or `Size`.
   - When no linked project has both fields, skip the project calls and name that in the report.
   - When a project or link call fails, the issue stays as created. Name the failed call in the report.
10. **Complete an existing issue.** Read it with `gh issue view <n> --json title,body,author,issueType,labels`. An Epic (`issueType.name` is `Epic`, or the title starts with `[EPIC] `) is never completed or estimated: list its pieces with `gh api repos/{owner}/{repo}/issues/<n>/sub_issues --jq '.[] | {number, state, title}'` and end as on a split (Output). Otherwise, map its text into the sections, add what is missing, and update it with `gh issue edit <n> --body-file <file>`, adding `--type <type>` when `issueType` is null and the second command of Step 9 lists the type. When `author.login` is not the current user (`gh api user --jq .login`), keep the original body at the end:

    ```markdown
    <details><summary>Original description</summary>

    <the original body, unchanged>

    </details>
    ```

    - With no estimate, or one that the changed items no longer fit, estimate again (Step 5) and set the project fields (Step 9).
    - With an estimate above 8, propose the split of Step 6 and apply it only on the requester's word (`ak-dev-sdlc`, *Review Stops and Questions*, rule 5). The existing issue becomes the Epic, so its number, discussion and links stay: `--type Epic` (when the second command of Step 9 lists it), the `[EPIC] ` title prefix, the Epic's sections, and its former body in the `Original description` block above, whoever wrote it. Only the pieces are new issues.
    - Add any missing dependency (Step 7).

## Output

- Each issue's number, URL, story points and size; on a split, the Epic and its pieces in order.
- The milestone or `standalone`, the dependencies linked, the path (`full` or `short`), the review-stop setting, and any label, type or project field that was skipped.
- `Writes:` the issues created or edited (on a split, an Epic and its sub-issues; any new dependency issue), their project items with `Estimate` and `Size`, their milestone, and their sub-issue and blocked-by links.
- The report ends with the handover block (`ak-dev-sdlc`, *Handover Block*), with `Stage: issue`. On a split, or for an Epic (Step 10), `Issue:` names the piece to start with: the first open one with no open blocker.

## Next

`ak-dev-write-spec` on the full path, `ak-dev-implement-issue` on the short path.
