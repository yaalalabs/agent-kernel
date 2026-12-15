# #1031: Move OAK to openagentkernel.ai and the open-agent-kernel GitHub organization: Implementation Spec

How the move in `design.md` is carried out: the settings to make, the commands to run, and the changes to the
repository. Three kinds of work are involved. Settings in GitHub, AWS Route 53, Google Workspace, PyPI and the cloud
accounts are made by hand in the order of `plan.md`. Repository changes ship in two pull requests: PR A in phase 1
(this spec set, workflows that no longer name the owner, a bot identity action, and the redirect site generator
with its tests) and PR B in the cutover window (every reference rewritten). A third, small pull request in phase 3 announces the new name and the new home on the blog.

Evidence below was checked on 2026-12-01 against `develop` at `d54e8ba36`. The site file layout comes from the
`github-pages` artifact of the last successful `deploy-docs.yml` run: 234 MB, 1,269 HTML files.

## Design

### 1. Organization `open-agent-kernel`

Done by an owner in phase 1. Where an API exists, the call is given; the rest are in the organization settings UI.

- Profile: `gh api -X PATCH orgs/open-agent-kernel -f name="Open Agent Kernel" -f blog=https://openagentkernel.ai
  -f email=hello@openagentkernel.ai -f description="<one line from the README tagline>"`. Avatar: the OAK mark from
  `branding/` as a square PNG, uploaded in the UI.
- Member privileges: `-F members_can_create_repositories=false` on the same call. In the UI, under Member
  privileges: repository deletion and transfer, and visibility change, by owners only.
- 2FA: "Require two-factor authentication" switched on in phase 3, after
  `gh api "orgs/open-agent-kernel/members?filter=2fa_disabled"` returns an empty list. Switching it on earlier
  removes members without 2FA.
- Issue type: `gh api -X POST orgs/open-agent-kernel/issue-types -f name=Epic -f color=purple
  -f description="A large body of work that can be broken down into multiple stories and tasks" -F is_enabled=true`
  (copied from `yaalalabs`).
- Actions: `gh api -X PUT orgs/open-agent-kernel/actions/permissions/workflow -f default_workflow_permissions=read
  -F can_approve_pull_request_reviews=false`, and `gh api -X PUT
  orgs/open-agent-kernel/actions/permissions/fork-pr-contributor-approval -f approval_policy=all_external_contributors`
  (the repository's value today).
  - The repository today has `write` and `true`. An organization's restrictive choice caps its repositories, so
    both become read and false at the transfer (Behavioural change 12).
  - No job relies on the default: every job in `.github/workflows/` declares `permissions:`, at the top or per job
    (`lint-fix.yml`, `publish-chart.yaml`).
  - Pull requests are opened with the App token. The exception is the `GITHUB_TOKEN` fallback in
    `.github/workflows/dependency-update-copilot.yml:526`, used when the App token step fails (`continue-on-error`,
    `:190,333,484`). It then fails at `gh pr create` and deletes the branch (`:550-557`).
- Code security: the GitHub recommended security configuration applied to all repositories and set as the default
  for new ones, with secret scanning push protection on.
- Teams, created with `gh api -X POST orgs/open-agent-kernel/teams -f name=<team> -f privacy=closed`:

  | Team | Repository role | Members |
  |---|---|---|
  | `maintainers` | admin on `agent-kernel` and the nine module repositories | `amithad`, `tharindud` |
  | `core` | write on `agent-kernel` | 10 of the 12 members of `yaalalabs/ai` (decided 2026-12-09): `amithad`, `tharindud`, `manoj-bandara`, `SandunYL`, `yl-nuwan`, `induwara-yaala`, `lakindu-yl`, `malithaYL`, `pulindu-yl`, `anusan-yl` |

  The 9 people who are not yet members are invited with `POST orgs/open-agent-kernel/invitations`
  (`invitee_id`, `team_ids`). Team grants on `agent-kernel` are passed in the transfer call (section 10).
- Verified domain: Settings, Verified and approved domains, `openagentkernel.ai`. GitHub shows a TXT record name and
  value, which go into Route 53 (section 5).
- Pages domain: Settings, Pages, Add a domain, `openagentkernel.ai`, with its own TXT record.
- Organization profile repository `open-agent-kernel/.github` (public):
  - `profile/README.md`: the name, one paragraph from the root README, links to the site, docs, Discord and the
    main repository, and the note "Formerly under the Yaala Labs GitHub organization"
  - `CODE_OF_CONDUCT.md`, `CONTRIBUTING.md` and `SECURITY.md` pointing to the copies in `agent-kernel`, so the
    module repositories inherit them
- Third-party access: the HashiCorp Terraform Registry OAuth app is approved for the organization when the registry
  first asks for it (section 8).

### 2. GitHub Apps

- `open-agent-kernel-ci`: a new private GitHub App owned by `open-agent-kernel`, created in the organization settings
  (Developer settings, GitHub Apps), "Only on this account".
  - Repository permissions: Contents, Pull requests, Workflows and Issues: read and write; Metadata: read (implied).
    Organization permissions: Projects: read and write. No events, webhook inactive.
  - The first three match `agent-kernel-ci` (`gh api apps/agent-kernel-ci`). Issues and Projects are new: the
    rollover reads and edits the board and runs `closeIssue` on this App's token after the transfer (section 4).
    `agent-kernel-ci`'s repository projects permission is not copied, since no workflow uses a repository project.
  - Created on 2026-12-02 as App id 6020056 with the repository permissions; Projects is added before it is first
    installed, so no permission request has to be accepted later.
  - Installed on `open-agent-kernel` with "Only select repositories" once the nine module repositories exist
    (section 8), and `agent-kernel` added in the cutover window.
  - Its private key goes to the repository secrets `APP_ID` and `APP_PRIVATE_KEY` in the cutover window, replacing
    the `agent-kernel-ci` values. The secret names stay, so the 11 workflows that use them need no change for it.
- `agent-kernel-ci` (id 2244602) is unchanged until the cutover, when `APP_ID` and `APP_PRIVATE_KEY` take the new
  App's values. In phase 3 its installation on `yaalalabs` is removed (organization settings, GitHub Apps,
  Uninstall). The App is kept, so its bot account and its name on old commits stay.
- Rulesets: in the cutover window, the `Integration` bypass actor in `Protect Develop` and `Protect Tags` changes from
  2244602 to the `open-agent-kernel-ci` App id. Each ruleset is read with
  `gh api repos/open-agent-kernel/agent-kernel/rulesets/<id>`, only `bypass_actors` is edited, and the whole body is
  sent back with `-X PUT`, because a PUT replaces every rule.
  `Protect Tags` keeps its `RepositoryRole` 5 (admin) bypass.

### 3. Owner-agnostic workflows (PR A, phase 1)

Merged before the transfer. While the owner is still `yaalalabs`, every expression below evaluates to what is
hard-coded today. Three things change at merge: CI commits carry the id-based noreply address, the next Terraform
sync writes the module's real registry source, and `lint-fix.yml` sets the identity with global scope.

- `owner: yaalalabs` becomes `owner: ${{ github.repository_owner }}` in the App token step of 8 workflows:
  `auto-sync-skills-docs.yaml:141`, `deploy-docs.yml:103` (and the commented Hashnode job at `:212`),
  `lint-fix.yml:48`, `publish-docs-version.yml:27`, `publish.yaml:57`, `sync-terraform.yaml:66`,
  `test-github-app.yaml:55`, `test.yaml:43`. The ninth, `start-new-iteration.yaml:69`, is covered in section 4.
- `test-github-app.yaml:64`: the API call reads `https://api.github.com/repos/${{ github.repository }}`.
- `publish-chart.yaml:24`: `OCI_REGISTRY: oci://ghcr.io/${{ github.repository_owner }}/charts`.
- `sync-terraform.yaml`:
  - each matrix entry keeps `module` and gets `repo: 'terraform-aws-ak-common'` (name only); `link` is dropped
  - the target is `${{ github.repository_owner }}/${{ matrix.repo }}`
  - the registry link is built as `https://registry.terraform.io/modules/${OWNER}/ak-${MODULE_NAME}/${PROVIDER}/latest`
  - the commit message, tag message, step name (`:83`), release body `source` (`:177`) and "Synced from" line
    (`:186`) use the owner and `${{ github.repository }}`
  - the release body `source` was `yaalalabs/<module>/<provider>`, an address the registry does not have (it names
    each module `ak-<module>`). It becomes `${OWNER}/ak-${MODULE_NAME}/${PROVIDER}`, the address of the registry
    link. Found while implementing.
- Bot identity: a composite action `.github/actions/bot-identity/action.yml` replaces the 16 hard-coded
  `agent-kernel-ci[bot]` lines in 7 workflows.
  - inputs: `app-slug` (the token step's `app-slug` output), `token`
  - outputs: `name` (`<slug>[bot]`), `email` (`<user id>+<slug>[bot]@users.noreply.github.com`, the id from
    `gh api /users/<slug>%5Bbot%5D --jq .id`)
  - input `git-config` (`none`, `local` or `global`; default `none`): unless `none`, it also runs `git config` with
    that scope for `user.name` and `user.email`
  - used after the job's checkout in `auto-sync-skills-docs.yaml`, `publish-docs-version.yml`, `publish.yaml` and
    `test.yaml` (`local`), and for the `author`/`committer` inputs of `peter-evans/create-pull-request` in
    `deploy-docs.yml:175-176` (and the commented copy at `:284-285`)
  - `lint-fix.yml` and `sync-terraform.yaml` check out another ref (the branch to lint, the tag to sync), which may
    predate the action. Before that checkout they take the action from a sparse checkout of the workflow's own
    commit (`sparse-checkout: .github/actions`, `path: ci-actions`) and use `global`, which the later checkout keeps.
    `lint-fix.yml` set the identity with local scope before; `sync-terraform.yaml` already used global.
  - commits get the id-based noreply address, which links them to the bot account on GitHub
- `.github/release.yml`: `open-agent-kernel-ci[bot]` and `open-agent-kernel-ci` are added next to the two
  `agent-kernel-ci` entries.
- `copilot-review-request.yaml`: the comment at `:23` and the error message at `:57` say "resource owner: the
  repository's organization" instead of `yaalalabs`. The same text in
  `.agents/skills/ak-dev-testing-conventions/ci-workflows.md:15` follows (it was at `SKILL.md:586` when this spec
  was written).
- `.github/SPRINT_ROLLOVER.md`: names the repository as "this repository" instead of `yaalalabs/agent-kernel`, and
  the variables table shows the workflow's new `PROJECT_OWNER` and `PROJECT_REPOSITORY` values (`:396`, `:398`).
  The board link (`:4`), the not-found error (`:287`), the `PROJECT_NUMBER` row (`:397`), the App name (`:408`,
  `:421`) and the local-run example (`:432`) change in PR B (section 4).

### 4. Project board in the new organization

The board moves to `open-agent-kernel/projects/1` (`PVT_kwDOEvXaDM4BuM7K`), so one App token covers the board and
the issues, and the rollover needs no code change.

- Copy (phase 1, done 2026-12-02):
  - `copyProjectV2` with `projectId` `PVT_kwDOAoC7Zs4BdqzF` (`yaalalabs/projects/3`), `ownerId` of
    `open-agent-kernel`, `includeDraftIssues: true`
  - `updateProjectV2`: title "Open Agent Kernel", short description naming the old board as the live one until the
    cutover; private, as the old board is
  - `updateProjectV2Collaborators`: team `core` WRITER, team `maintainers` ADMIN
  - checked: the 9 views, every field and single-select option, and the 18 sprints (titles, start dates, durations)
    match; 9 of the 10 automations are there, without "Auto-add to project"; no items, and none of the 12 draft
    issues despite `includeDraftIssues`
- Item move, a one-off script run in the cutover window after the transfer, kept outside the repository and attached
  to #1031 with its output. It uses `ProjectsClient` from `.github/scripts/start_new_iteration.py` for its GraphQL
  calls and secondary rate limit retries, with a personal token (`project` scope).
  1. Compare the field definitions of both boards: names, types, options, sprint titles. Any difference stops the
     run; an option or sprint added to the old board after the copy is added to the new one first.
  2. Read every item of the old board in board order, with its content id (issue) or title, body and assignee ids
     (draft issue), and its values of Status, Size, Estimate, Iteration, Priority and Backlog Section.
  3. Add the items in that order: issues with `addProjectV2ItemById` (it returns the existing item when the issue is
     already there), draft issues with `addProjectV2DraftIssue` (skipped when a draft with the same title exists).
     Then archive each item that is only on the new board, with `archiveProjectV2Item`: the new board's "Auto-add
     sub-issues to project" adds the sub-issues of moved items, and the old board has those archived. Then move each
     item that is out of place with `updateProjectV2ItemPosition`, which reproduces the manual order of the 6
     unsorted views: added items land at the top, so adding in order alone reverses it.
  4. Set each non-empty value with `updateProjectV2ItemFieldValue`, single-select options and sprints matched by
     name, only where the new item's value differs. Clear each value that is empty on the old item but set on the
     new one with `clearProjectV2ItemFieldValue`, so a value an automation set does not remain.
  5. Wait a minute for the new board's automations ("Item added to project" sets a Status), then run steps 3 and 4
     again, which restores or clears any value an automation changed or archives any item it added.
  6. Check: read both boards again and compare, per item (issue number or draft title), position and every value.
     Print each difference; exit 1 if there is any.
- Rehearsed on 2026-12-10 into a second copy of the old board (`open-agent-kernel/projects/2`, deleted after), with
  the script `move_board_items.py`:
  - 159 items: 147 added, and the 12 draft issues, which this copy did include, matched by title; 145 moved into
    place; 360 values set; 20 sub-issues added by the automation archived; 673 mutations over two runs, with no
    rate limit hit. The check passed, and no issue was closed by "Auto-close issue".
  - "AK Sprint 19" was added to the old board after the copy, so step 1 stopped on `projects/1`. It was added there
    on 2026-12-10 by resending the 19 sprints with `updateProjectV2Field`, safe while the board has no items; step 1
    then passed.
- After the check passes, in the window:
  - "Auto-add to project" is re-created on the new board with the old one's filter, `is:issue is:open` (read from
    the old board's Workflows page on 2026-12-14), for `open-agent-kernel/agent-kernel`
  - `linkProjectV2ToRepository` links the new board to `agent-kernel`; `unlinkProjectV2FromRepository` removes the
    old board's link
  - the new board's short description is cleared
  - the old board: short description and README "Moved to https://github.com/orgs/open-agent-kernel/projects/1",
    then `updateProjectV2` with `closed: true`. It is not deleted.
- Items archived on the old board are not moved; they stay readable on the closed board.
- `start-new-iteration.yaml`:
  - PR A: `PROJECT_OWNER: ${{ github.repository_owner }}`, `PROJECT_REPOSITORY: ${{ github.repository }}`, and the
    token step's `owner: ${{ github.repository_owner }}`. Before the transfer these are today's values.
  - PR B: `PROJECT_NUMBER: "1"`
  - `.github/scripts/start_new_iteration.py` is unchanged. The token keeps `repositories: agent-kernel`, on the
    expectation that organization permissions are not narrowed by it; the `dry_run` after the move proves this, and
    if the board is not found, `repositories` is dropped from the token step.

### 5. DNS records in Route 53 (`openagentkernel.ai`)

Added in phase 1, in the AWS account that holds the zone.

| Name | Type | Value | For |
|---|---|---|---|
| `openagentkernel.ai` | A | `185.199.108.153`, `185.199.109.153`, `185.199.110.153`, `185.199.111.153` | GitHub Pages |
| `openagentkernel.ai` | AAAA | `2606:50c0:8000::153`, `2606:50c0:8001::153`, `2606:50c0:8002::153`, `2606:50c0:8003::153` | GitHub Pages |
| `www.openagentkernel.ai` | CNAME | `open-agent-kernel.github.io` | `www` to apex redirect by GitHub |
| as shown by GitHub | TXT | as shown by GitHub | organization verified domain (section 1) |
| as shown by GitHub | TXT | as shown by GitHub | Pages verified domain (section 1) |
| `openagentkernel.ai` | MX | `1 smtp.google.com` | Google Workspace mail (section 6) |
| `openagentkernel.ai` | TXT | `v=spf1 include:_spf.google.com ~all`, plus the Workspace and Search Console verification values | SPF, verification |
| `google._domainkey` | TXT | key from the Workspace admin console | DKIM |
| `_dmarc` | TXT | `v=DMARC1; p=none` | DMARC, no enforcement and no reports at first |

- Several TXT values on the apex share one record set.
- No CAA record is added. If one is added later, it must allow `letsencrypt.org`, which issues the Pages certificates.
- Until the cutover, `openagentkernel.ai` answers with GitHub's "site not found" page. Nothing links to it yet.
- `kernel.yaala.ai` at GoDaddy is not changed at any point (section 9).

### 6. Contact addresses

- Google Workspace admin console (Account, Domains): `openagentkernel.ai` added as a secondary domain, not a user
  alias domain, so no other user gets an address on it. Verified with its TXT record; Gmail is activated with the
  MX record, and DKIM is generated and switched on.
- Four email aliases on Amitha's Workspace account (Directory, Users, Alternate email addresses), decided on
  2026-12-02 in place of groups. Only Amitha receives these messages. A Google Group can later take over an address
  (the alias is removed first) without any file changing:

  | Address | Replaces | Used in |
  |---|---|---|
  | `security@openagentkernel.ai` | `agentkernel@yaalalabs.com` | `SECURITY.md:24,120` |
  | `conduct@openagentkernel.ai` | `agentkernel@yaalalabs.com` | `CODE_OF_CONDUCT.md:63` |
  | `privacy@openagentkernel.ai` | `privacy@yaalalabs.com` | `docs/src/pages/privacy-policy.md:11,86`, `docs/src/pages/cookie-policy.md:62` |
  | `hello@openagentkernel.ai` | `agentkernel@yaalalabs.com` | `ak-py/pyproject.toml:13`, the organization profile |

- Each address receives a test message sent from an account outside the Workspace, and the result is recorded in
  the phase 1 checklist.
- `agentkernel@yaalalabs.com` and `privacy@yaalalabs.com` are left as they are.

### 7. Helm chart at the new registry

- The 9 published versions are copied with their digests unchanged:

  ```bash
  gh auth refresh -h github.com -s write:packages                         # once; read:packages comes with it
  gh auth token | oras login ghcr.io -u amithad --password-stdin
  for v in 0.9.0 0.9.1 0.9.2 0.9.3 0.9.4 0.9.5 0.10.0 0.10.1 0.10.2; do
    oras cp "ghcr.io/yaalalabs/charts/agent-kernel:$v" "ghcr.io/open-agent-kernel/charts/agent-kernel:$v"
  done
  ```

  The tag list came from `https://ghcr.io/v2/yaalalabs/charts/agent-kernel/tags/list` (anonymous token). It is
  listed again just before the copy, in case a release has added one. The copy runs on 2026-12-09, without a freeze,
  and a top-up on 2026-12-11 copies any version released since. The release freeze starts before the top-up
  (section 8), so no release publishes a chart only to `yaalalabs` after it. A release that finished before the
  freeze starts `publish-chart.yaml` and `sync-terraform.yaml` with `gh workflow run` (`publish.yaml:223`, `:273`),
  so the tags are listed only once none of the three is queued or running, which this prints nothing for:

  ```bash
  for w in publish.yaml publish-chart.yaml sync-terraform.yaml; do
    gh run list --workflow "$w" --limit 10 --json status,url --jq '.[] | select(.status != "completed") | .url'
  done
  ```
- Package settings on `open-agent-kernel` (`charts/agent-kernel`):
  - visibility public (phase 1). The organization allowed only private packages, as it allows members only private
    repositories, so Settings, Packages, Package creation got Public first (2026-12-09).
  - after the transfer: "Connect repository" to `agent-kernel`, and Manage Actions access gives `agent-kernel` the
    Write role, so `publish-chart.yaml` can push with `GITHUB_TOKEN`
- A copied manifest still carries `org.opencontainers.image.source` = `https://github.com/yaalalabs/agent-kernel`, so
  GitHub does not link the package on its own. The manual connection above covers it.
- Check: for each version, `oras manifest fetch --descriptor` gives the same digest at both registries, and
  `helm pull oci://ghcr.io/open-agent-kernel/charts/agent-kernel --version <v>` works without logging in.

### 8. Terraform modules at the new namespace

- Nine public repositories with the same names are created in `open-agent-kernel`. Each is seeded from its old
  repository:

  ```bash
  git clone --mirror "https://github.com/yaalalabs/$repo.git" && cd "$repo.git"
  git push "https://github.com/open-agent-kernel/$repo.git" --all
  git push "https://github.com/open-agent-kernel/$repo.git" --tags
  ```

  `--all` and `--tags` are used, not `--mirror`: a mirror push would also send `refs/pull/*`, which GitHub rejects.
  Each new repository gets the old one's description, homepage, topics, issues, projects and wiki settings, and
  default branch, `maintainers` as admin, and `open-agent-kernel-ci`. The homepage stays `https://kernel.yaala.ai`,
  which redirects after the cutover, and changes to `https://openagentkernel.ai` in the window, with the
  repository's (section 10).
- Each module is published on registry.terraform.io (sign in with GitHub, Publish, Module, choose the repository).
  The namespace is the organization name. The registry imports every version tag.
- Check: for each of the 9 modules, the version list at
  `https://registry.terraform.io/v1/modules/open-agent-kernel/ak-<name>/<provider>/versions` equals the list for
  `yaalalabs/ak-<name>/<provider>`. Then `terraform init` runs in a scratch folder against
  `source = "open-agent-kernel/ak-serverless/aws"`, `version = "0.10.2"`, and the same for every module.
  - Exception, accepted on 2026-12-09: the three AWS modules lack 8 early beta versions (`0.1.2-b18`, `-b21` to
    `-b25`, `0.2.0-b1`, `0.2.4-b2`) whose tags were deleted from the old repositories, so there was nothing to
    mirror. The old namespace still serves them, since the commits it pins are on `develop`.
- The push runs on 2026-12-09, before the release freeze, and again on 2026-12-11, once the freeze has started
  (section 7), to send any tag released since; refs already there are unchanged. From then until the cutover no
  release runs: a release would sync only to the old repositories (the owner is still `yaalalabs`), and the new
  namespace would miss that version.
- `sync-terraform.yaml` reaches the new repositories through `github.repository_owner` (section 3), from the first
  release after the transfer.

### 9. Redirect site for `kernel.yaala.ai`

- Repository `yaalalabs/kernel-yaala-ai-redirect`, public. Pages: "Deploy from a branch", `main`, `/ (root)`. The
  custom domain is set only in the cutover window, because GitHub refuses a domain that another site still holds.
  A site published from a branch takes its custom domain from a `CNAME` file in the branch, so the generated `CNAME`
  is left out of the phase 1 commit and arrives in the window (section 12, step 2).
- Generator `scripts/redirect_site.py` (PR A), class `RedirectSiteBuilder`:
  - constructor: `build_dir: Path`, `out_dir: Path`, `new_origin: str = "https://openagentkernel.ai"`,
    `old_host: str = "kernel.yaala.ai"`, `moved_at: datetime | None = None` (the date of the feed entry; the time
    of the run when not given, a fixed date in the tests)
  - `build() -> RedirectSiteSummary` (a dataclass with the counts of stub pages, files copied unchanged, files
    rewritten or written fresh, and files left out)
  - CLI: `python scripts/redirect_site.py --build <dir> --out <dir>`, with `--new-origin` and `--old-host` for the
    constructor defaults. It exits with 1 and writes nothing when the build has no `index.html`, when the output
    directory holds anything but `.git`, or when one directory contains the other.
- Page mapping. The site is built with `trailingSlash: false` (`docs/docusaurus.config.js:20`), so routes are flat
  files: `docs/quick-start.html` serves `/docs/quick-start`, `docs.html` serves `/docs`, and `index.html` serves `/`.
  - Every `*.html` file except `404.html` becomes a stub at the same path. A file `p/q.html` maps to
    `/p/q`, `index.html` to `/`, and `p/index.html` to `/p/`.
  - The stub contains, in this order: a `<script>` that calls
    `location.replace(NEW_ORIGIN + location.pathname + location.search + location.hash)`, then
    `<link rel="canonical" href="NEW_ORIGIN/p/q">` and `<meta http-equiv="refresh" content="0; url=NEW_ORIGIN/p/q">`,
    then a short body with a link, for clients without script or refresh.
  - `404.html` holds the same script and a refresh to `NEW_ORIGIN/`, so a path missing from the build still lands on
    the same path at the new domain when scripts run.
- Other files:
  - copied unchanged, so images hotlinked from DEV articles, social cards and other sites keep loading:
    `img/`, `video/`, `assets/images/`, the docs images, `sitemap.xml` (old URLs, so crawlers revisit them and find
    the redirects), `blog/*.xsl`, `blog/*.css`
  - not copied: `assets/js/`, `assets/css/`, every `search-index.json`, the build's `CNAME` and `robots.txt`
  - `blog/rss.xml` and `blog/atom.xml`: copied with one entry added at the top that announces the move and links the
    new feed of the same format (`NEW_ORIGIN/blog/rss.xml` or `NEW_ORIGIN/blog/atom.xml`), so feed readers see it
  - `llms.txt` and `llms-full.txt`: replaced by a short notice with the new URLs of both files
  - written fresh: `CNAME` (`kernel.yaala.ai`), `.nojekyll` (Pages must not run Jekyll over the files),
    `robots.txt` (allow all, `Sitemap: https://kernel.yaala.ai/sitemap.xml`)
- Input: the `github-pages` artifact of the last `deploy-docs.yml` run on `develop` before the window:
  `gh run download <run id> -n github-pages`, then `tar -xf artifact.tar`. The artifact expires after one day, so it
  is downloaded on 2026-12-16, after a manual `deploy-docs.yml` run if nothing deployed that day. Routes do not
  change in this work, so the page list is final.
- A merge between the download and the window deploys pages and files the redirect site lacks. Merges stop in the
  window, so in it, before the domains move (section 12), the last `deploy-docs.yml` run on `develop` is compared
  with the one used. If a later run deployed, its artifact is downloaded, and the site regenerated and committed
  again.
- Output is committed to the redirect repository in phase 1 by hand. It is not a workflow. From the artifact of run
  48267377023 (235 MB) it is 28 MB: 1,269 stubs, 107 files copied, 7 written, and 1,431 scripts, styles and search
  indexes left out.

### 10. Repository transfer (cutover window)

- Settings export, run just before the transfer into a dated folder outside the repository:
  `rulesets` (list and each id), `environments` (each with its `deployment-branch-policies` and secret names),
  `actions/variables`, environment variables, `pages`, `actions/permissions`, `actions/permissions/workflow`, `teams`,
  `autolinks`, `hooks`.
- Transfer: `gh api -X POST repos/yaalalabs/agent-kernel/transfer -f new_owner=open-agent-kernel
  -F "team_ids[]=<maintainers id>" -F "team_ids[]=<core id>"`, then `maintainers` set to admin and `core` to write
  (the call grants a default role).
- The same export is run against `open-agent-kernel/agent-kernel` and compared with `diff`. Anything missing is
  re-created from the export. Expected differences: team ids and the App bypass actor (section 2).
- Repository settings: homepage `https://openagentkernel.ai`, for `agent-kernel` and the nine module repositories
  (section 8). Description and topics unchanged.
- Rollback: before the Pages domains move, the transfer can be reversed with a transfer back to `yaalalabs`. After
  that, failures are fixed forward.

### 11. CI identities for the new owner

Added in phase 1 next to the existing entries, with the same form as the existing entries (read first, then copied
with the owner changed).

The `sub` claim changes format with the transfer. GitHub gives repositories created, renamed or transferred after
2026-07-15 the immutable format, which adds the numeric owner and repository ids: `open-agent-kernel/.github`
already has the prefix `repo:open-agent-kernel@318102028/.github@1480263254`, while `yaalalabs/agent-kernel` keeps
`repo:yaalalabs/agent-kernel` (`use_immutable_subject: false`). The new subject is therefore
`repo:open-agent-kernel@318102028/agent-kernel@1022054597:environment:ci-tests`; the repository id survives the
transfer. Entries that match `sub` (AWS, Azure, a GCP `principal://.../subject/...` binding) use this form; claims
read on their own (`repository`, `repository_owner`, `repository_owner_id`, used by PyPI and the GCP condition) are
unaffected. The cutover checks the format (Testing) and turns on "Use immutable subject claim" if the transfer did
not (decided 2026-12-09).

| Identity | Where | New entry |
|---|---|---|
| PyPI trusted publisher | pypi.org, `agentkernel`, Publishing | owner `open-agent-kernel`, repository `agent-kernel`, workflow `publish.yaml`, environment `production` |
| TestPyPI trusted publisher | test.pypi.org | none (decided 2026-12-02): the last test publish was on 2025-10-16, and `publish.yaml` with `environment: test` fails at its upload step from the new owner until one is added |
| AWS role `vars.AWS_ROLE_NAME` in account `vars.AWS_ACCOUNT_ID_DEV` | IAM role trust policy | `token.actions.githubusercontent.com:sub` value `repo:open-agent-kernel@318102028/agent-kernel@1022054597:*` (and `repo:open-agent-kernel/agent-kernel:*`, added first, until cleanup) |
| Azure app `AZURE_CLIENT_ID` | Entra app registration, Federated credentials | one credential per existing subject, in the immutable form (organization id `318102028`, repository id `1022054597`) |
| GCP `GCP_WORKLOAD_IDENTITY_PROVIDER` | provider attribute condition, and the service account's IAM bindings | the condition and each `principalSet` that names the repository or owner, with the new values |

- PATs, re-issued in the cutover window for resource owner `open-agent-kernel`, repository `agent-kernel`, with the
  same permissions as today. Each is first checked on its token page: a token owned by the user, or already scoped
  to all organizations, stays.
  - `COPILOT_REVIEW_PAT` (`copilot-review-request.yaml`): Pull requests read and write, created by Amitha
  - `DEPENDABOT_ALERTS_TOKEN` (`dependency-update-copilot.yml:74`)
  - `MODULE_SYNC_TOKEN` (`publish.yaml:226`, triggers `sync-terraform.yaml`)
  - `COPILOT_REQUEST_TOKEN` (user-owned, Copilot Requests): expected to stay
- Proofs after the transfer:
  - `test-github-app.yaml` (App token and API call)
  - `integration-test-weekly.yaml` by `workflow_dispatch` (AWS, Azure and GCP logins)
  - the production PyPI publisher, `publish-chart.yaml` and `sync-terraform.yaml` are proven by the next release

### 12. Pages domains (cutover window)

In this order, each step checked before the next:

1. `gh api -X PUT repos/open-agent-kernel/agent-kernel/pages -f cname=openagentkernel.ai`. A Pages site holds one
   domain, so this also frees `kernel.yaala.ai`, which stops serving the site at once.
2. Right after step 1, without waiting for its certificate:
   `gh api -X PUT repos/yaalalabs/kernel-yaala-ai-redirect/pages -f cname=kernel.yaala.ai`. Then
   `gh api repos/yaalalabs/kernel-yaala-ai-redirect/contents/CNAME` must show the file on `main`; if it does not,
   the generated `CNAME` is committed and pushed.
3. Wait for both certificates, then set `-F https_enforced=true` on each site. From step 1 until then,
   `kernel.yaala.ai` shows GitHub's "site not found" page or a certificate error, and the stubs may send HTTPS
   visitors to `openagentkernel.ai` before its certificate is issued. This outage is expected, and its minutes are
   recorded.
4. PR B merges, and `deploy-docs.yml` deploys the site with its new URLs. Its `sync-devto` job then updates each of
   the 18 DEV articles once. 429 responses are already retried (`scripts/sync_blogs/devto.py:141-144`).

Rollback before PR B merges: the domain is removed from the redirect repository and set back on `agent-kernel`.

### 13. Reference rewrite (PR B, cutover window)

Mechanical replacements, applied to every tracked file outside the exclusions:

| Old | New |
|---|---|
| `https://kernel.yaala.ai` | `https://openagentkernel.ai` |
| `kernel.yaala.ai` (link text, badges, prose) | `openagentkernel.ai` |
| `github.com/yaalalabs/agent-kernel` (including `.git`, `/pkgs/container/charts%2Fagent-kernel`) | `github.com/open-agent-kernel/agent-kernel` |
| `git@github.com:yaalalabs/agent-kernel.git` (`agent/README.md:58`, `agent/build_index.sh:19`) | `git@github.com:open-agent-kernel/agent-kernel.git` |
| `img.shields.io/github/actions/workflow/status/yaalalabs/agent-kernel` (`README.md:19`) | `.../open-agent-kernel/agent-kernel` |
| `yaalalabs.github.io/agent-kernel` (`docs/README.md:133`) | `openagentkernel.ai` |
| `ghcr.io/yaalalabs/charts` | `ghcr.io/open-agent-kernel/charts` |
| `registry.terraform.io/modules/yaalalabs/`, `registry.terraform.io/namespaces/yaalalabs`, and `registry.terraform.io/modules/yaalalabs` with no trailing slash (`README.md:201`, `docs/docusaurus.config.js:504`, `docs/blog/2025-10-23-announcing-agent-kernel.md:118`) | the same with `open-agent-kernel` |
| Terraform sources `yaalalabs/ak-<name>/<provider>` (`.tf`, docs, skills, evals) | `open-agent-kernel/ak-<name>/<provider>` |
| `agentkernel@yaalalabs.com` | per file, section 6 |
| `privacy@yaalalabs.com` | `privacy@openagentkernel.ai` |
| Link text `[yaalalabs/agent-kernel]` (`docs/docs/intro.md:309`, every versioned `intro.md`, `docs/blog/2026-01-13-guardrails-content-safety.md:458`) | `[open-agent-kernel/agent-kernel]` |

- Exclusions: `docs/specs/**`, `CHANGELOG.md` (released sections; new sections come from the updated
  `towncrier.toml`), `docs/blog/.devto-sync-state.json`, and the old-host constants of `scripts/redirect_site.py`
  and `scripts/legacy_references.py` and their tests.
- Left as they are: `https://www.yaalalabs.com` and `https://yaalalabs.com` (company links in legal text and
  copyright lines), `NOTICE`, `author: yaalalabs` in the bundled skills, and the owner and repository fixtures in
  `.github/scripts/tests/test_start_new_iteration.py`, which are data.
- Scope includes every versioned docs snapshot (21 versions), because every chart version and module version exists
  at the new coordinates (sections 7 and 8).
- Hand edits in PR B:
  - `docs/docusaurus.config.js:18`: `organizationName: 'open-agent-kernel'`
  - `docs/static/CNAME`: `openagentkernel.ai`
  - `scripts/sync_blogs/utils/common.py:12`: `DEFAULT_SITE_URL = "https://openagentkernel.ai"`
  - `scripts/sync_blogs/devto.py:401` and `scripts/sync_blogs/hashnode.py:317`: the footer label is
    `urlparse(site_url).netloc` instead of the literal host; the docstrings at `devto.py:10` and `hashnode.py:11`
    say "the site (`--site-url`)"
  - `scripts/update_terraform_versions.py`: a module constant `REGISTRY_NAMESPACE = "open-agent-kernel"` builds both
    source patterns (`:60`, `:148`), and the docstring and messages say "OAK modules". Sources in the old namespace
    are no longer bumped, because no new version is published there. `scripts/README.md:253-280` follows.
  - `scripts/deploy/inject_dependencies.py`: `REGISTRY_TO_LOCAL_ROOTS` and the restored sources use the new
    namespace (mechanical), and `_is_yaalalabs_source` becomes `_is_oak_source`, matching `open-agent-kernel/`
    (`:204-206`, `:277`)
  - `scripts/update_chart_versions.py:22`: `CHART_REF` with the new registry
  - `ak-deployment/ak-k8s/chart/Chart.yaml`: `description` install lines and guide URL, `home`, `sources`
  - `ak-py/pyproject.toml`: author email `hello@openagentkernel.ai`, URLs at `:23-27`
  - `towncrier.toml:13-14`: the release and issue link templates
  - `.github/workflows/start-new-iteration.yaml:40`: `PROJECT_NUMBER: "1"`;
    `.github/SPRINT_ROLLOVER.md:4,287,397,408,421,432`: the new board's link and number, the App name
    `open-agent-kernel-ci`, and the local-run example (the owner row changed in PR A); the App permission note
    (`:415-421`) says the new App has had both permissions since it was created
  - `AGENTS.md:174-175`: of "Repository paths, the `yaalalabs/agent-kernel` URL and `kernel.yaala.ai` are
    unchanged.", only "Repository paths are unchanged." stays; the URL and the domain are replaced by a bullet giving
    today's locations (site, repository, chart, Terraform namespace) and saying that the
    old ones are rejected by `scripts/legacy_references.py`, without writing them out. `AGENTS.md:179` lists only
    the `yaalalabs` identifiers that remain (`author: yaalalabs` in the bundled skills, the
    `yaalalabs/ak-openai-demo` Docker Hub image)
  - `DEVELOPER_GUIDE.md:136`: the `COPILOT_REVIEW_PAT` resource owner is "the repository's organization"
  - `README.md`: the README had no note about the former name, so a two-sentence note goes before "Why OAK": OAK
    was previously called Agent Kernel, and in December 2026 it moved to its own GitHub organization and to
    `openagentkernel.ai`; old links and install coordinates keep working
- Changelog fragment `changelog.d/1031.changed.md`, for users: the docs moved to `openagentkernel.ai`, the repository
  to `open-agent-kernel/agent-kernel`; Helm and Terraform users should change to
  `oci://ghcr.io/open-agent-kernel/charts/agent-kernel` and `open-agent-kernel/ak-*`, because new versions are
  published only there; old links and coordinates keep working.

### 14. Old-reference guard (PR B)

- `scripts/legacy_references.py`, class `LegacyReferenceCheck`:
  - `PATTERNS`: compiled regexes for `kernel\.yaala\.ai`, `github\.com[/:]yaalalabs/agent-kernel`,
    `yaalalabs\.github\.io/agent-kernel`, `ghcr\.io/yaalalabs/`,
    `registry\.terraform\.io/(modules|namespaces)/yaalalabs`, `yaalalabs/ak-(common|serverless|containerized)\b`
    (sources in backticks and prose too, which docs and skills use),
    `(agentkernel|privacy)@yaalalabs\.com`, `shields\.io/[^\s)"']*yaalalabs/agent-kernel`,
    `github\.com/orgs/yaalalabs/projects/3`
  - `EXCLUDED`: the glob list of section 13
  - `LegacyReferenceCheck(root: Path = REPO_ROOT)`, with `tracked_files()` (`git ls-files -z` under `root`),
    `is_excluded(path)` and `find(paths: Iterable[Path]) -> list[LegacyReference]`, where `LegacyReference` is a
    dataclass (`path`, `line`, `text`). Excluded, missing and non-UTF-8 files are skipped; `text` is cut at
    `MAX_TEXT` (200) characters.
  - CLI, `main(argv)`: with no paths, it checks `git ls-files`; given paths, only those; `--root` sets the
    repository root. It prints `path:line: text` for each hit and, when there are hits, their count and the new
    locations on stderr, and exits 1
- CI: a step "Check for old OAK locations" in the `lint` job of `.github/workflows/code-quality.yml`, after
  `make lint-check-all`. It runs on every pull request to `develop`, so the open pull requests are caught when next
  pushed.
- It ships in PR B, because it fails until the rewrite is in.

### 15. Pointers at the old locations (phase 3)

- Each old module repository gets a commit on its default branch that puts this at the top of `README.md`: "Moved to
  `open-agent-kernel/<repo>`; registry source `open-agent-kernel/ak-<name>/<provider>`. This repository is archived
  and gets no new versions." The description becomes "Moved to open-agent-kernel/<repo>". Then it is archived with
  `gh api -X PATCH repos/yaalalabs/<repo> -F archived=true`. No tag is pushed, so the old registry namespace stays
  at its current versions.
- External profiles:
  - GitHub: `open-agent-kernel` profile (section 1); in `yaalalabs`, `agent-kernel` disappears from the pinned
    repositories
  - PyPI: project links from the next release (`ak-py/pyproject.toml`)
  - DEV: organization profile website URL
  - Discord: server description, channel topics and pinned messages that link the site or the repository
  - Terraform registry: the new namespace shows the module READMEs
  - Yaala Labs website: its OAK links
- Search Console: a Domain property for `openagentkernel.ai` (verified by TXT, section 5), the new sitemap submitted.
  If a property for `kernel.yaala.ai` exists, a Change of Address is tried, and the result is noted.
- Google Analytics: the data stream URL becomes `https://openagentkernel.ai`.
- Blog post (third pull request, `docs: announce the new name and home of Open Agent Kernel (#1031)`): a short post
  that announces the name Open Agent Kernel together with the new home, and says what users change (the chart and
  Terraform coordinates and their git remote). It is published at `/blog/agent-kernel-is-now-open-agent-kernel` and
  names only the new addresses, so `scripts/legacy_references.py` checks it like any other file. Its PNG banner is
  a page of its own, rendered with `branding/blog-banner/render.mjs --page` and not listed in `banners.json`
  (`scripts/sync_blogs/check_images.py` rejects SVG). Changed on 2026-12-14 from a post about the move only, with a
  banner from the template.

### 16. Cleanup (phase 3, and the next release)

| Old entry | Removed after |
|---|---|
| TestPyPI publisher for `yaalalabs`, if there is one | the cutover (no TestPyPI publish is planned) |
| AWS, Azure and GCP trust entries for `yaalalabs/agent-kernel` | the `integration-test-weekly.yaml` proof run |
| PATs scoped to `yaalalabs` (revoked) | their replacements' first successful run |
| `agent-kernel-ci` installation on `yaalalabs` | `test-github-app.yaml` and a rollover `dry_run` passing with `open-agent-kernel-ci` |
| PyPI publisher for `yaalalabs` | the next production release |

### Consumer changes

| File | PR | Change |
|---|---|---|
| 8 workflows with an App token step | A | `owner` from `github.repository_owner` |
| 7 workflows that commit | A | bot identity from `.github/actions/bot-identity` |
| `start-new-iteration.yaml` | A, B | owner and repository from context (A); project number 1 (B) |
| `publish-chart.yaml`, `sync-terraform.yaml`, `test-github-app.yaml` | A | owner from context |
| `copilot-review-request.yaml`, `.github/release.yml` | A | text, new bot |
| `.agents/skills/ak-dev-testing-conventions/ci-workflows.md` | A | `COPILOT_REVIEW_PAT` resource owner text |
| `.github/SPRINT_ROLLOVER.md` | A, B | repository text and owner row (A); new board and App (B) |
| `.github/actions/bot-identity/action.yml` (new) | A | bot identity |
| `scripts/redirect_site.py`, `scripts/test_redirect_site.py` (new) | A | redirect site generator and its tests |
| `.github/workflows/code-quality.yml` | A, B | runs the new script tests |
| Every file with an old reference (section 13) | B | rewritten |
| `scripts/legacy_references.py` (new), `code-quality.yml` | B | guard |
| `scripts/update_terraform_versions.py`, `scripts/update_chart_versions.py`, `scripts/sync_blogs/*`, `scripts/deploy/inject_dependencies.py` | B | new coordinates |
| `docs/blog/<date>-oak-moves-home.md`, `docs/static/img/blog/oak-moves-home-banner.png` (new) | C | announcement and its banner |

Verified unchanged: `dependency-update-copilot.yml` and `test-trusted-pr.yaml` mint App tokens without `owner`, so
they follow the repository by default. `deploy-docs.yml` needs no domain setting, because Pages reads the custom
domain from the repository settings.

### Config changes

- No `AKConfig` change, no new configuration field, no `AK_*` variable.
- Repository secrets: `APP_ID` and `APP_PRIVATE_KEY` take the `open-agent-kernel-ci` values; three PATs re-issued
  (section 11). No new secret. Repository variables unchanged.
- Workflow environment: in `start-new-iteration.yaml`, `PROJECT_OWNER` and `PROJECT_REPOSITORY` come from context,
  and `PROJECT_NUMBER` is `"1"`.

### Behavioural changes

1. The site, docs and blog answer at `https://openagentkernel.ai`. Old URLs redirect by instant meta refresh and
   script, not HTTP 301; query and fragment survive only with script on. Intentional: GitHub Pages cannot send a 301.
2. The repository is `open-agent-kernel/agent-kernel`; GitHub redirects the old path. Intentional.
3. New chart versions are published only to `oci://ghcr.io/open-agent-kernel/charts`, and new module versions only
   under `open-agent-kernel/ak-*`. Users on the old coordinates keep their versions but get no new ones until they
   change. Intentional, and stated in the changelog fragment.
4. Contact addresses change to `@openagentkernel.ai`. Intentional.
5. CI commits are authored by `open-agent-kernel-ci[bot]` with an id-based noreply address, which links them to
   the bot account.
   Intentional.
6. The project board is `open-agent-kernel/projects/1`. `yaalalabs/projects/3` is closed and points to it, and
   items archived on it are not moved. The sprint rollover works for the first time, because the new App has the
   Projects permission the old one lacked. Intentional.
7. A pull request that adds an old reference fails the Code Quality check. Intentional.
8. DEV articles carry the new canonical URL and footer after the first sync. Intentional.
9. Each visitor sees the cookie consent banner once more, because consent is stored per origin. Accepted.
10. The `copilot_code_review` rule may stop firing. If the check in section 11 shows that, the rule is removed.
11. `scripts/update_terraform_versions.py` no longer bumps sources in the old namespace. Intentional.
12. The repository's `GITHUB_TOKEN` default drops from write to read, and Actions can no longer create or approve
    pull requests with it (section 1). No job relies on the default. The dependency update's `GITHUB_TOKEN`
    fallback now fails at `gh pr create` instead of opening a pull request that never gets the required checks.
    Intentional.

**Non-changes:** the package name `agentkernel`, the `ak` CLI, `AKConfig`, `AK_*` variables, every Python API,
site routes and paths, the release process, the board's views, fields, sprints and item values, the Discord
invite, the old chart versions and old module versions, and the old mail addresses.

## Error handling

- Transfer or post-transfer checks fail before the domain move: transfer back to `yaalalabs`, restore the exported
  settings, and reschedule. The Pages domains have not moved, so the site is unaffected.
- `openagentkernel.ai` certificate is slow: wait; plain HTTP serves the site meanwhile. The stubs send visitors to
  `https://openagentkernel.ai`, which fails until the certificate is issued, so the outage of section 12, step 3
  lasts as long. If it takes more than two hours, the domains go back as in the rollback of section 12, and the
  step is retried later.
- `kernel.yaala.ai` certificate is slow on the redirect site: plain HTTP redirects work. HTTPS fails until the
  certificate is issued. If it takes more than two hours, the domain goes back to `agent-kernel` and the step is
  retried later.
- `open-agent-kernel-ci` token fails after the secret swap: every App-token workflow fails with an authentication
  error, and `test-github-app.yaml` shows it. Fix the installation or permissions; nothing is published in between,
  because releases are frozen.
- The board's item move stops part-way, or its check shows differences: run it again (adding an issue that is
  already there returns its item, and drafts are matched by title), then check again. The old board is not touched
  until the check passes, so it stays the live board; if the check cannot pass in the window, closing it moves to
  the next day.
- A cloud login fails in the weekly run: the old trust entry is still there, so the fix is the new entry's subject.
  No cleanup happens before the run passes.
- A Terraform namespace or chart copy check fails in phase 1: the window does not start, since PR B points to those
  coordinates.
- A test message does not arrive: the window does not start, since PR B points to the new addresses.
- DEV sync fails part-way: the sync-state pull request records what was sent, and a manual `deploy-docs.yml` run
  with `devto_post` retries one post.

## Testing

New and changed tests, in the style of the existing script tests (plain `test_*` functions run by `python <file>`):

- `scripts/test_redirect_site.py` (new), on a temporary build tree:
  - a page at `docs/quick-start.html` becomes a stub whose refresh and canonical point to
    `https://openagentkernel.ai/docs/quick-start`, and whose script keeps path, query and fragment
  - `index.html` maps to `/`, and `p/index.html` to `/p/`
  - `404.html` redirects by script and refreshes to the new root
  - images and `sitemap.xml` are copied byte for byte; `assets/js`, `assets/css` and `search-index.json` are not
  - `rss.xml` and `atom.xml` keep their entries and gain one at the top that links the new feed
  - `CNAME`, `.nojekyll` and `robots.txt` are written; `llms.txt` is the notice
  - also: a path a URL cannot hold raw is percent-encoded and HTML-escaped; a feed without entries gets the
    announcement before its closing tag, and one with neither is refused; the summary counts each kind of file; an
    output directory with files in it, or inside the build, is refused
- `scripts/test_legacy_references.py` (new): each pattern is found in a sample line; the new locations and
  `www.yaalalabs.com` are not reported; excluded, binary and missing files are skipped; the exit code is 1 with
  hits and 0 without; `tracked_files()` lists what `git ls-files` lists.
- `scripts/test_update_terraform_versions.py`: fixtures use `open-agent-kernel/ak-*`;
  `test_skip_non_yaalalabs_modules` becomes `test_skip_other_namespaces` and also asserts that a module from
  another namespace (`other-org/ak-common/aws`) is left alone, since a `yaalalabs/ak-*` fixture would trip the guard;
  `test_update_app_terraform_io` uses the new namespace.
- `scripts/test_update_chart_versions.py:11`: `CHART` uses the new registry.
- Board item move: no unit test, since it runs once. It is rehearsed before the window (plan, iteration 7): a second
  `copyProjectV2` of the old board, the script run into it, its check passing, then the rehearsal board deleted.
  An organization project can hold issues from another organization's repositories, so the rehearsal works before
  the transfer.
- `.github/workflows/code-quality.yml`: steps in the `lint` job for `test_redirect_site.py` (PR A) and
  `test_legacy_references.py` (PR B), not in `test-reusable.yaml`'s `script-tests` job. That job also runs from
  privileged triggers on a `checkout_ref`, which CodeQL flags as cache poisoning
  (`actions/cache-poisoning/poisonable-step`); `code-quality.yml` runs only on `pull_request`, with a read-only
  token.

Commands:

```bash
# PR A, from the repository root
(cd scripts && python test_redirect_site.py)

# PR B, from the repository root
(cd scripts && for t in test_redirect_site.py test_legacy_references.py test_update_terraform_versions.py \
  test_update_chart_versions.py; do python "$t" || exit 1; done)
python scripts/legacy_references.py        # no output, exit 0
(cd docs && NODE_ENV=production NODE_OPTIONS=--max-old-space-size=6144 npm run build)   # onBrokenLinks throws
```

Live checks, recorded in the cutover checklist:

```bash
curl -sI https://openagentkernel.ai | head -1                       # 200
curl -sI https://www.openagentkernel.ai | grep -i location          # https://openagentkernel.ai/
curl -s https://kernel.yaala.ai/docs/quick-start | grep -o 'url=[^"]*'   # url=https://openagentkernel.ai/docs/quick-start
curl -sI https://github.com/yaalalabs/agent-kernel/issues/603 | grep -i location   # open-agent-kernel/agent-kernel/issues/603
git ls-remote https://github.com/yaalalabs/agent-kernel HEAD        # resolves through the redirect
helm pull oci://ghcr.io/open-agent-kernel/charts/agent-kernel --version 0.10.2
gh workflow run start-new-iteration.yaml -R open-agent-kernel/agent-kernel -f dry_run=true   # reaches projects/1
gh api repos/open-agent-kernel/agent-kernel/actions/oidc/customization/sub --jq .sub_claim_prefix
#   repo:open-agent-kernel@318102028/agent-kernel@1022054597 (immutable format, section 11)
```
