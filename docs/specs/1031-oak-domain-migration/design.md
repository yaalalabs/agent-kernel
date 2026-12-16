# #1031: Move OAK to openagentkernel.ai and the open-agent-kernel GitHub organization

Open Agent Kernel (OAK) moves its website, documentation and blog from `kernel.yaala.ai` to `openagentkernel.ai`,
and its repositories from the `yaalalabs` GitHub organization to `open-agent-kernel`. Each step creates the new
location before it retires the old one, so old links, pinned installs and CI credentials keep working at every
point of the move.

## Motivation

Current state, verified on 2026-12-01 against `develop` at `d54e8ba36` and the live GitHub and DNS settings.

- Website and documentation
  - One Docusaurus site serves the website, the docs (21 versions in `docs/versions.json`) and the blog at
    `https://kernel.yaala.ai` (`docs/docusaurus.config.js:14`).
  - Hosted on GitHub Pages from this repository, built and deployed by Actions (`.github/workflows/deploy-docs.yml`).
    Pages settings: custom domain `kernel.yaala.ai`, HTTPS enforced, build type `workflow`.
  - `docs/static/CNAME` also holds `kernel.yaala.ai`.
  - DNS: `kernel.yaala.ai` is a CNAME to `yaalalabs.github.io` (TTL 3600) in the `yaala.ai` zone at GoDaddy.
  - GitHub Pages serves one custom domain per site and cannot answer with an HTTP 301, so the old host needs a
    second site to redirect it.
  - Analytics: GA4 property `G-TFXXDHX2H5` (`docs/docusaurus.config.js:348-350`).
  - Blog posts are cross-posted to DEV (organization already `dev.to/open-agent-kernel`). The canonical URL is
    built from the site URL, but the footer label is hard-coded as "kernel.yaala.ai" (`scripts/sync_blogs/devto.py:401`).
- New domain and organization
  - `openagentkernel.ai` is registered with DNS on AWS Route 53. No apex, `www`, CAA or MX records exist yet.
  - `open-agent-kernel` exists (created 2026-08-18): Free plan, no repositories, one member (amithad, owner),
    2FA not required, members can create repositories.
  - Its issue types are Task, Bug and Feature. `yaalalabs` also has Epic, which is set on the epic issues.
- References to the old locations in the repository
  - `kernel.yaala.ai`: 269 occurrences in 107 files.
  - `yaalalabs`: 2,515 occurrences in 817 files, 544 of those files in `docs/versioned_docs`.
  - Outside `docs/versioned_docs`:
    - 459 links to `https://github.com/yaalalabs/agent-kernel`
    - 28 references to `oci://ghcr.io/yaalalabs/charts`
    - Terraform registry sources `yaalalabs/ak-*` in 51 `.tf` files (modules, examples, `e2e`, `use-cases`)
  - The Terraform modules reference each other through the registry namespace (for example
    `ak-deployment/ak-aws/serverless/state.tf:147`).
  - Tooling that writes the old names: changelog link templates (`towncrier.toml:13-14`) and the version bumpers
    (`scripts/update_chart_versions.py:22`, `scripts/update_terraform_versions.py:60`).
- Contact addresses
  - `agentkernel@yaalalabs.com`: `ak-py/pyproject.toml:13`, `SECURITY.md:24,120`, `CODE_OF_CONDUCT.md:63`.
  - `privacy@yaalalabs.com`: `docs/src/pages/privacy-policy.md:11,86`, `docs/src/pages/cookie-policy.md:62`.
  - Yaala Labs mail runs on Google (MX records of `yaala.ai` and `yaalalabs.com`).
- Bindings to the owner name `yaalalabs` that a transfer breaks
  - PyPI and TestPyPI trusted publishing (`.github/workflows/publish.yaml:35`, environments `production` and `test`).
    The OIDC token names the owner, so publishing fails until a publisher for the new owner exists.
  - Cloud OIDC in `.github/workflows/integration-test-weekly.yaml`: AWS role (`:122`), Azure login (`:277`),
    GCP workload identity (`:288`). Their trust conditions name the repository.
  - GitHub App `agent-kernel-ci` (id 2244602, owned by `yaalalabs`, private):
    - its `APP_ID` and `APP_PRIVATE_KEY` secrets are used by 11 workflows, 9 of them with `owner: yaalalabs`
    - its bot identity `agent-kernel-ci[bot]` is hard-coded 21 times in 8 files under `.github/`
      (git author and committer in 7 workflows, and `.github/release.yml`)
    - bypass actor in both rulesets
  - Repository settings to carry over: rulesets `Protect Develop` (6931563) and `Protect Tags` (8950918),
    6 environments (`ci-test`, `ci-tests`, `copilot`, `github-pages`, `production`, `test`), 27 secrets, 8 variables.
  - Access comes from `yaalalabs` teams `ai` (write, 12 members) and `ai-admin` (admin, 2 members). Team grants
    do not exist in another organization.
  - Fine-grained PATs with resource owner `yaalalabs` (`.github/workflows/copilot-review-request.yaml:23`).
    Secrets that may hold such PATs: `COPILOT_REVIEW_PAT`, `COPILOT_REQUEST_TOKEN`, `DEPENDABOT_ALERTS_TOKEN`,
    `MODULE_SYNC_TOKEN`.
  - Helm chart at `oci://ghcr.io/yaalalabs/charts` (`.github/workflows/publish-chart.yaml:24`), 9 published versions
    (0.9.0 to 0.10.2). GHCR packages belong to the organization and do not move with a repository [1].
  - Nine Terraform module repositories `yaalalabs/terraform-{aws,azurerm,google}-ak-{common,serverless,containerized}`,
    filled by `.github/workflows/sync-terraform.yaml:21-57`. The registry namespace is the GitHub organization
    name, and the registry does not follow a GitHub transfer [2].
- Project board `yaalalabs/projects/3`
  - The rollover workflow mints one App token for `owner: yaalalabs` and uses it for both the board and the
    repository's issues (`.github/workflows/start-new-iteration.yaml:39-41,69`).
  - The rollover has never worked: `agent-kernel-ci` has repository permissions only (contents, pull requests and
    workflows: write; repository projects: write; metadata: read; `gh api apps/agent-kernel-ci`), so its token
    cannot see the organization's board. All 4 runs (2026-10-05 to 2026-11-30) failed with "Could not resolve to a
    ProjectV2 with the number 3". It has no issues permission either, which closing finished issues needs.
  - Contents: 148 issues from `yaalalabs/agent-kernel` and 12 draft issues; 9 views, 6 of them in manual order (no
    sort field); custom fields Status, Size, Estimate, Iteration (18 sprints), Priority and Backlog Section;
    10 automations, including "Auto-add to project" and "Auto-add sub-issues to project". Private.
  - Copying a project keeps its views, custom fields and automations except auto-add, and leaves out items,
    collaborators, and team and repository links [7]. A copy made on 2026-12-02 matched every field, option and
    sprint (titles, start dates, durations), but brought none of the 12 draft issues.
  - GitHub Free, the new organization's plan, allows 1 auto-add workflow [6]; the board uses one.
- Copilot reviews
  - The `copilot_code_review` rule in `Protect Develop` only fires when the PR author holds a Copilot license, and
    the review is billed to the author (`.github/workflows/copilot-review-request.yaml:6-9`).
  - The `Request Copilot` label workflow bills each review to the license of the `COPILOT_REVIEW_PAT` owner.
  - A license from outside the repository's organization, such as a personal license, can request reviews by
    default. Organization owners and repository admins can block this [4].
- What a repository transfer keeps [3]
  - issues, pull requests, wiki, stars, watchers; webhooks, secrets, deploy keys
  - web and git redirects from the old path, lost if a repository or fork is later created at that path
  - not redirected: GitHub Pages `*.github.io` URLs (`yaalalabs.github.io/agent-kernel`, listed in `docs/README.md:133`)
  - not stated by the docs, so verified after the transfer: rulesets, environments, variables, issue types
- Size of the move: 195 stars, 92 forks, 142 open issues, 19 open pull requests, 136 branches.

## Decisions

Made by Amitha on 2026-12-01.

- Repository name in the new organization: `agent-kernel`, unchanged.
- Terraform modules: new repositories in `open-agent-kernel` and a new registry namespace; the old repositories
  are archived with a moved notice.
- `kernel.yaala.ai` is redirected by a GitHub Pages site, not by a server-side 301.
- Copilot: reviews keep using Amitha's personal Copilot license; the organization buys no Copilot plan.
- Project board (changed on 2026-12-02): copied to `open-agent-kernel`, with its items moved in the cutover
  window; `yaalalabs/projects/3` is closed after the cutover with a pointer to the new board.
- CI App: a new GitHub App `open-agent-kernel-ci` owned by `open-agent-kernel` (the name `oak-ci` was taken on
  GitHub, 2026-12-02). `agent-kernel-ci` is retired after the cutover.
- Helm chart: every published version is copied to the new registry.
- Contact addresses: new addresses on `openagentkernel.ai`.
- Teams: `maintainers` (admin; amithad, tharindud) and `core` (write; 10 of the 12 members of `ai`, decided
  2026-12-09).
- Docs location: the same site, at `openagentkernel.ai/docs`.
- Redirect repository: `yaalalabs/kernel-yaala-ai-redirect`.
- Contact addresses: `security@`, `conduct@`, `privacy@` and `hello@openagentkernel.ai`.
- Entity naming: Yaala Labs stays the data controller in the legal pages, the copyright holder in `NOTICE`, and
  `author: yaalalabs` in the bundled skills. Only locations change.
- Cutover window: Monday 2026-12-14 (moved from 2026-12-10 to Thursday 2026-12-17 on 2026-12-09, then brought
  forward on 2026-12-14). Releases freeze from Friday 2026-12-11, before the chart and module top-ups, until then.
- Target: the migration is complete by 2026-12-22.

## Requirements

### Old and new locations

| Old location | New location | How an old link keeps working |
|---|---|---|
| `kernel.yaala.ai/<path>` | `openagentkernel.ai/<path>` | Redirect page per path on GitHub Pages (instant meta refresh) |
| `github.com/yaalalabs/agent-kernel` | `github.com/open-agent-kernel/agent-kernel` | GitHub transfer redirect (web and git) |
| `yaalalabs.github.io/agent-kernel` | `openagentkernel.ai` | None (Pages URLs are not redirected); accepted |
| `oci://ghcr.io/yaalalabs/charts/agent-kernel` | `oci://ghcr.io/open-agent-kernel/charts/agent-kernel` | Old package kept; every version also at the new one |
| Terraform `yaalalabs/ak-<name>/<provider>` | `open-agent-kernel/ak-<name>/<provider>` | Old namespace kept and frozen; every version also at the new one |
| `yaalalabs/terraform-<provider>-ak-<name>` | `open-agent-kernel/terraform-<provider>-ak-<name>` | Old repo archived with a moved notice |
| `agentkernel@yaalalabs.com`, `privacy@yaalalabs.com` | Addresses on `openagentkernel.ai` | Old addresses keep delivering |
| PyPI `agentkernel` | Unchanged | Project URLs updated from the next release |

### Sequence

- Three phases, in this order. Each ends with a check, and the next starts only after the check passes:
  1. Prepare, with no user-visible change apart from three small CI ones of PR A (spec section 3):
     - organization settings, teams, issue type, the new App
     - identities for the new owner, Route 53 records, contact addresses
     - the Helm chart versions and the Terraform modules published at the new coordinates
     - the redirect site built but not on the domain
     - workflows made owner-agnostic (merged; no change in behaviour while the owner is still `yaalalabs`)
     - the reference rewrite pull request opened, not merged
  2. Cutover window: transfer the repository, switch it to the new App, run the identity checks, move the Pages
     domain to `openagentkernel.ai`, put `kernel.yaala.ai` on the redirect site, merge the reference rewrite.
  3. Leave pointers at the old locations, announce the move, and retire the old credentials.
- Add before remove: every publisher, trust policy, token and address for the new owner exists before the cutover.
  The old ones are removed in phase 3, after one successful run from the new owner. Old addresses keep delivering.
- The reference rewrite merges only after `openagentkernel.ai` serves the site, so canonical links never point to a
  domain that is not live.
- Every artifact the rewrite points to exists at the new coordinates before the cutover.
- No release between seeding the new module repositories and the cutover, so both locations hold the same versions.
- If `yaala.ai` is a verified Pages domain of `yaalalabs`, the transferred repository stops serving `kernel.yaala.ai`
  the moment it moves. The redirect site takes the domain right after, in the same window.

### Organization settings (`open-agent-kernel`)

- Plan: Free.
- Profile: display name "Open Agent Kernel", description, URL `https://openagentkernel.ai`, avatar from `branding/`,
  public email `hello@openagentkernel.ai` (see Contact addresses).
- Domain verification through Route 53 TXT records:
  - `openagentkernel.ai` as a verified domain of the organization
  - `openagentkernel.ai` as a verified GitHub Pages domain (prevents takeover of the custom domain)
- Member privileges:
  - base permission: read (already set)
  - repository creation: owners only (now members can create)
  - repository deletion, transfer and visibility change: owners only
  - 2FA required for all members, switched on after every invited member has 2FA
- Teams (see Decisions):
  - `maintainers`: admin on `agent-kernel` and the module repositories; members from `ai-admin`
  - `core`: write on `agent-kernel`; members from `ai`
  - repository access granted through teams, not to individuals
- Issue types: add `Epic` with the same name and description as in `yaalalabs`, before the transfer.
- Actions policy:
  - default `GITHUB_TOKEN` permission: read (the repository has write today; every job declares its own permissions)
  - Actions may not create or approve pull requests (workflows use the App token for that; the repository allows it
    today)
  - workflows on fork pull requests need approval for all external contributors (the repository's setting today)
- Code security defaults for new repositories: Dependabot alerts, secret scanning, push protection.
- An organization `.github` repository with `profile/README.md` (the organization page) and default community
  health files for repositories that have none (the module repositories).

### CI App

- A new private GitHub App `open-agent-kernel-ci` (bot `open-agent-kernel-ci[bot]`) owned by `open-agent-kernel`,
  installed on `agent-kernel` and the nine new module repositories.
  - Repository permissions: contents, pull requests and workflows: write, as `agent-kernel-ci` has; issues: write,
    which the rollover's issue closing needs.
  - Organization permission: projects: read and write, for the rollover on the new board.
  - Not copied: repository projects, since no workflow uses a repository project.
- In the cutover window, the repository's `APP_ID` and `APP_PRIVATE_KEY` secrets are replaced with the new App's.
  The secret names stay, so the 11 workflows need no change for this.
- Both rulesets name the new App as the bypass actor in place of `agent-kernel-ci` (2244602). `Protect Tags` keeps
  its repository admin bypass.
- Workflows derive the bot's git name and email from the token step's `app-slug` output instead of hard-coding
  `agent-kernel-ci[bot]`. `.github/release.yml` lists the new bot next to the old one.
- `agent-kernel-ci` is unchanged until the cutover. After the secret swap nothing uses it, and its installation on
  `yaalalabs` is removed in phase 3. The App itself is kept, not deleted.

### Repository transfer

- `yaalalabs/agent-kernel` is transferred, not recreated, so issues, stars, forks and redirects are kept.
- Done in an announced freeze window: no release, no running workflow, no merge except the cutover pull requests.
- Before the transfer, the settings are exported as JSON: rulesets, environments (protection rules and secret names),
  variables, Pages, Actions permissions, team access.
- After the transfer, the settings are compared with the export, and anything missing is re-created.
- No repository or fork is ever created at `yaalalabs/agent-kernel` afterwards, not even a placeholder. It would
  end the transfer redirect [3], which covers what a placeholder cannot:
  - deep links (issues, pull requests, files, releases, badges) land on the same page in the new repository
  - links we cannot edit keep working: PyPI metadata of every released version, the `home` and `sources` of every
    published chart version, search results, bookmarks, other people's posts
  - `git clone`, `git fetch` and `git push` on stale remotes, and `git+https` installs, reach the real repository
    instead of an unrelated one
- Repository homepage set to `https://openagentkernel.ai`; description and topics unchanged.
- Contributors are told to run `git remote set-url origin`; the redirect covers them until they do.

### CI identities

- Workflows stop hard-coding the owner: `owner: yaalalabs` in 9 workflows, the chart registry owner and the module
  repository owner read `${{ github.repository_owner }}`. The rollover's project owner and number change with the
  board (see Project board).
- Added before the transfer, next to the old entries, for `open-agent-kernel/agent-kernel`:
  - the PyPI trusted publisher, same workflow file and environment. TestPyPI gets none (decided 2026-12-02): the
    last test publish was on 2025-10-16
  - the AWS IAM role trust policy subject
  - the Azure federated credentials of the `AZURE_CLIENT_ID` app registration
  - the GCP workload identity provider attribute condition
  - subjects in GitHub's immutable format, `repo:open-agent-kernel@318102028/agent-kernel@1022054597:...`: GitHub
    gives it to transferred repositories, and `open-agent-kernel/.github` already has it (found 2026-12-09)
- Every PAT secret is checked, and those scoped to `yaalalabs` are re-issued for the new resource owner.
- Each binding is proven by one real run after the transfer: `test-github-app.yaml` and a manual run of
  `integration-test-weekly.yaml`. The PyPI publisher is proven by the next production release.

### Project board

- The board moves to `open-agent-kernel/projects/1`, so the board, the repository and the App are in one
  organization.
- Phase 1 (done 2026-12-02): the copy, named "Open Agent Kernel", private, with `core` (write) and `maintainers`
  (admin) as collaborators. Its description names the old board as the live one until the cutover.
- Cutover window, after the transfer:
  - the items move: every issue and draft issue, in the old board's order, with the values of the six custom fields
  - a check compares the two boards item by item, including order, and must show no difference
  - "Auto-add to project" is re-created by hand with the old filter, and the board is linked to the repository
  - the old board is closed, its description points to the new one, and it is unlinked from the repository
- Items already archived on the old board are not moved; they stay readable on the closed board.
- The rollover workflow keeps one App token, now from `open-agent-kernel-ci`, for both the board and the issues.
  Its `PROJECT_OWNER` and `PROJECT_NUMBER` name the new board; `PROJECT_REPOSITORY` comes from the context.
- After the move, a new issue and a new sub-issue are checked to reach the board through auto-add.

### Copilot reviews

- No Copilot plan in the organization; reviews use Amitha's personal license.
- The organization and repository setting that allows reviews with licenses from outside the organization stays
  on (the default) [4].
- `COPILOT_REVIEW_PAT` is re-issued by Amitha with resource owner `open-agent-kernel`; the `Request Copilot` label
  workflow is proven by one labelled pull request.
- The `copilot_code_review` rule stays in `Protect Develop` and is checked on one pull request by Amitha. If it does
  not fire, the rule is removed and the label workflow covers reviews.
- `COPILOT_REQUEST_TOKEN` (user-owned, used by `auto-sync-skills-docs.yaml`) and the Copilot coding agent
  (`copilot` environment) are each proven by one run.

### Website and documentation domain

- The docs stay on the same site, at the same paths: `openagentkernel.ai/docs/...`. A subdomain was considered and
  not chosen.
- No route changes in this work, so every old path maps to the same new path.
- Hosting stays GitHub Pages, from the transferred repository, on the apex domain `openagentkernel.ai`.
- Route 53 records:
  - apex A and AAAA records for GitHub Pages
  - `www` CNAME to `open-agent-kernel.github.io` (GitHub then redirects `www` to the apex)
  - the Pages verification TXT record
- HTTPS enforced once GitHub has issued the certificate.
- Site configuration follows the new domain and repository: `url`, structured data, `editUrl`, navbar and footer
  links, `docs/static/CNAME` (`docs/docusaurus.config.js:14,18,192-273,321-340,453,495-496`).
- Legal pages name the new domain (`docs/src/pages/privacy-policy.md:7`, `docs/src/pages/cookie-policy.md:7,46`).
  Cookie consent is stored per origin, so each visitor sees the banner once more.
- Analytics: same GA4 property; its data stream URL is updated.
- Search Console: `openagentkernel.ai` added and its sitemap submitted. A Change of Address from `kernel.yaala.ai`
  is attempted; it may require server-side redirects (not verified). The per-page redirects and canonical links
  carry the move either way.
- Blog sync: the footer label comes from the site URL instead of being hard-coded. The next sync updates every
  DEV article once, with its new canonical URL.

### Redirect site for `kernel.yaala.ai`

- A separate repository, `yaalalabs/kernel-yaala-ai-redirect`, published with GitHub Pages under the custom domain
  `kernel.yaala.ai`. Being in `yaalalabs`, it keeps the existing CNAME to `yaalalabs.github.io`, so no DNS change is
  needed.
- One page for every route of the last `kernel.yaala.ai` build, including every docs version and blog post. Each
  page has:
  - an instant meta refresh to the same path on `https://openagentkernel.ai`
  - a canonical link to that URL
  - a script that does the same redirect and also keeps the query string and fragment
- A `404.html` that redirects any other path, by script, to the same path on the new domain.
- Google treats an instant meta refresh as a permanent redirect [5].
- The page list is generated once from the final build; routes do not change during this work.
- Kept for at least 12 months, as Google advises for redirects [5]: the repository, the DNS record and `yaala.ai`.
- HTTPS: GitHub issues a certificate for `kernel.yaala.ai` to the redirect site after the domain moves, and HTTPS on
  the old host can fail until then. The move is made at a low-traffic time and the gap is recorded.

### Contact addresses

- `openagentkernel.ai` is added to Yaala Labs' Google Workspace, with its MX, SPF, DKIM and DMARC records in Route 53.
- Addresses, each an email alias on Amitha's Workspace account (changed from groups on 2026-12-02); a group can
  take over an address later without any file changing:
  - `security@openagentkernel.ai`: vulnerability reports (`SECURITY.md`)
  - `conduct@openagentkernel.ai`: Code of Conduct reports (`CODE_OF_CONDUCT.md`)
  - `privacy@openagentkernel.ai`: legal pages
  - `hello@openagentkernel.ai`: package author (`ak-py/pyproject.toml`) and the organization profile
- Each address receives a test message from outside the Workspace before any file points to it.
- `agentkernel@yaalalabs.com` and `privacy@yaalalabs.com` keep delivering for at least 12 months.

### Artifacts at the new coordinates

All published in phase 1.

- Helm chart
  - All 9 published versions (0.9.0 to 0.10.2) are copied to `oci://ghcr.io/open-agent-kernel/charts`, each with the
    same chart archive.
  - The new package is public; it is connected to the repository after the transfer. An anonymous `helm pull`
    succeeds for every version.
  - `publish-chart.yaml` pushes new versions to the new registry.
  - The old package is kept, never deleted.
  - `Chart.yaml` `home`, `sources` and `description`, and `scripts/update_chart_versions.py`, use the new registry.
- Terraform modules
  - Nine new repositories with the same names in `open-agent-kernel`, seeded by mirroring the old ones (all branches
    and tags), so every released version is published under the new namespace.
  - Published on the registry under the `open-agent-kernel` namespace. `terraform init` with the new source succeeds
    for every module at `0.10.2`.
  - `sync-terraform.yaml` targets the new repositories from the cutover on.
  - Module-to-module sources move to the new namespace in the next release.
  - `scripts/update_terraform_versions.py` matches the new namespace.
- PyPI: the package name `agentkernel` is unchanged. The URLs in `ak-py/pyproject.toml:23-27` point to the new
  site and repository, visible on PyPI from the next release.

### Reference rewrite

- One pull request, merged in the cutover window:
  - `https://kernel.yaala.ai` and bare `kernel.yaala.ai` become `https://openagentkernel.ai` and `openagentkernel.ai`
  - `github.com/yaalalabs/agent-kernel` becomes `github.com/open-agent-kernel/agent-kernel`
  - `registry.terraform.io/modules/yaalalabs` and `/namespaces/yaalalabs` use `open-agent-kernel`
  - Terraform sources `yaalalabs/ak-*` become `open-agent-kernel/ak-*`
  - `ghcr.io/yaalalabs/charts` and the GHCR package page URL use `open-agent-kernel`
  - `@yaalalabs.com` contact addresses become the new addresses
- Rewritten:
  - root files (`README.md`, `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`), `docs/docs`, `docs/src`,
    `docs/plugins/llms-txt`
  - every versioned docs snapshot: both the chart and the modules exist at the new coordinates for every version
  - blog posts: URLs only (post bodies keep their names, as decided in the rebrand)
  - `examples/`, `use-cases/`, `e2e/`, `ak-deployment/`, bundled skills and their evals, dev skills
  - `.github/`, `scripts/` and their tests, `towncrier.toml`, unreleased `changelog.d/` fragments
- Not rewritten: `docs/specs/**` (historical records), released sections of `CHANGELOG.md` (redirects cover them),
  the blog sync state files, and the Yaala Labs attribution (see Decisions).
- An existing CI workflow fails a pull request that adds `kernel.yaala.ai`, `github.com/yaalalabs` or a
  `@yaalalabs.com` address outside the excluded paths. This also catches the 19 open pull requests when they are
  next updated.
- Done when the production docs build passes (`onBrokenLinks: 'throw'`) and a search finds no old reference outside
  the exclusions.

### Pointers at the old locations

- Old module repositories: a final commit puts a moved notice in the README and the description, naming the new
  repository and registry source. Then they are archived, not deleted.
- Old registry namespace: its modules stay published.
- The `yaalalabs` organization profile and the Yaala Labs website link to the new organization and domain.
- External profiles point to the new locations: PyPI (through the next release), DEV, Discord, the Terraform
  registry. The full list is in `spec.md`.
- The move is announced in a blog post, on Discord, and in the notes of the first release from the new organization.

### Cleanup

- After one successful run each from the new owner, these are removed: the old PyPI publisher, the old cloud
  trust subjects, and the old PATs. A `yaalalabs` publisher on TestPyPI, if there is one, goes with them.
- `agent-kernel-ci`'s installation on `yaalalabs` is removed (see CI App).

## Non-goals

- Renaming code identifiers (`agentkernel`, `ak`, `AKConfig`, `AK_*`), deferred by the rebrand.
- Changing site routes, the docs structure, or the hosting provider of the site.
- Deleting anything at an old location: repositories, packages, registry modules, DNS records, mail addresses.
- Editing `docs/specs/**` or released `CHANGELOG.md` sections.
- Re-enabling the Hashnode sync.
- Moving `yaalalabs` repositories that are not part of OAK.

## Open questions

None. All were settled on 2026-12-01 (see Decisions).

## References

1. GitHub Docs, "About permissions for GitHub Packages":
   https://docs.github.com/en/packages/learn-github-packages/about-permissions-for-github-packages
2. HashiCorp Discuss, "Renaming GitHub namespace with modules published":
   https://discuss.hashicorp.com/t/renaming-github-namespace-with-modules-published/27762
3. GitHub Docs, "Transferring a repository":
   https://docs.github.com/en/repositories/creating-and-managing-repositories/transferring-a-repository
4. GitHub Docs, "GitHub Copilot code review":
   https://docs.github.com/en/copilot/concepts/agents/code-review
5. Google Search Central, "Redirects and Google Search":
   https://developers.google.com/search/docs/crawling-indexing/301-redirects
6. GitHub Docs, "Adding items automatically":
   https://docs.github.com/en/issues/planning-and-tracking-with-projects/automating-your-project/adding-items-automatically
7. GitHub Docs, "Copying an existing project":
   https://docs.github.com/en/issues/planning-and-tracking-with-projects/creating-projects/copying-an-existing-project
