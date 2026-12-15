# #1031: Move OAK to openagentkernel.ai and the open-agent-kernel GitHub organization: Implementation Plan

Target: done by Tuesday 2026-12-22. Cutover window: Monday 2026-12-14. Release freeze: from Friday
2026-12-11 (iteration 5), before the chart and module top-ups, to the end of the window. Section numbers refer to `spec.md`. The dates moved one week on 2026-12-09,
when iterations 4 to 6 had not started. On 2026-12-14 the cutover was brought forward from Thursday 2026-12-17 to
that day, and phase 3 started with it.

Each iteration ends with a check, and the next starts only after it passes. Results (record names, App ids, test
messages, digests, timings) go into a checklist comment on #1031 as they happen.

## Phase 1: Prepare (2026-12-01 to 2026-12-14)

No user-visible change.

## Iteration 0: Spec pull request (2026-12-01)

- **Goal:** the design, spec and plan are on `develop` for reference during the work.
- **Files:** `docs/specs/1031-oak-domain-migration/{design,spec,plan}.md`
- **Steps:** shipped in the PR A pull request (iteration 4) instead of a pull request of its own, decided on
  2026-12-09.
- **Verify:** merged with PR A.

## Iteration 1: Organization and Apps (2026-12-01 to 2026-12-02)

- **Goal:** `open-agent-kernel` is ready to receive repositories, the new App exists, and the board is copied.
- **Steps:**
  1. Profile, member privileges, Epic issue type, Actions policy, code security configuration (§1).
  2. Teams `maintainers` and `core`; invitations to the 9 people (§1).
  3. `open-agent-kernel/.github` with `profile/README.md` and the community health files (§1), pushed once the
     addresses of iteration 2 receive mail.
  4. Create `open-agent-kernel-ci` with the permissions in §2, including the organization permission Projects; it
     is installed in iteration 6, when its first repositories exist.
  5. Copy the board to `open-agent-kernel/projects/1`, rename it, and give `core` and `maintainers` access (§4).
- **Verify:** the organization page shows the profile; `gh api orgs/open-agent-kernel/issue-types` lists Epic;
  both teams exist; the `open-agent-kernel-ci` id is recorded; the copied board matches the old one's views, fields,
  options and sprints.

## Iteration 2: DNS and mail (2026-12-02 to 2026-12-03)

- **Goal:** the new domain is verified for GitHub and Pages, and the four addresses receive mail.
- **Steps:**
  1. Route 53: Pages A, AAAA and `www`; the two GitHub TXT records; verify both domains in GitHub (§1, §5).
  2. Workspace: add `openagentkernel.ai` as a secondary domain; MX, SPF, DKIM, DMARC (§5, §6).
  3. Add the four aliases to Amitha's account and send a test message to each from outside the Workspace (§6).
  4. Search Console: Domain property for `openagentkernel.ai` (TXT) (§15).
- **Verify:** `dig` returns every record; GitHub shows both domains as verified; four test messages arrived.

## Iteration 3: CI identities for the new owner (2026-12-02 to 2026-12-11)

- **Goal:** every trust that names the repository also accepts `open-agent-kernel/agent-kernel`.
- **Steps:** the PyPI publisher (TestPyPI skipped); the AWS trust policy; Azure federated credentials; GCP provider
  condition and bindings. Each is read first, then the new entry is added in the same form (§11).
- **Verify:** each console lists both the old and the new entry. They are proven after the transfer (iteration 8).

## Iteration 4: PR A, owner-agnostic workflows and the redirect generator (2026-12-09 to 2026-12-11)

- **Goal:** workflows no longer name the owner, and the redirect generator exists. While the owner is still
  `yaalalabs`, only the three changes in §3 show: the bot's commit address, the Terraform release source, and the
  identity scope in `lint-fix.yml`.
- **Files:** 8 workflows with App token steps, `publish-chart.yaml`, `sync-terraform.yaml`, `test-github-app.yaml`,
  `start-new-iteration.yaml`, `copilot-review-request.yaml`, `.github/release.yml`, `.github/SPRINT_ROLLOVER.md`,
  `.github/actions/bot-identity/action.yml` (new), `scripts/redirect_site.py` and `scripts/test_redirect_site.py`
  (new), `.github/workflows/code-quality.yml`, `.agents/skills/ak-dev-testing-conventions/ci-workflows.md`, and
  the spec set (iteration 0).
- **Steps:** §3, §4 (the PR A part of `start-new-iteration.yaml`), §9 (generator only). Pull request title
  `ci: prepare workflows for the move to open-agent-kernel (#1031)`; no changelog fragment (`ci:`). The branch is
  `docs/1031-oak-domain-migration-spec`, which already holds the spec set.
- **Verify:** the iteration 12 test commands for PR A pass; after merge, `test-github-app.yaml` passes, and one
  commit by the bot shows the id-based address. The rollover is not run: it fails on the old board, as it always
  has, until the move.

## Iteration 5: Helm chart at the new registry (2026-12-09, top-up Friday 2026-12-11)

- **Goal:** every chart version is public at `ghcr.io/open-agent-kernel/charts/agent-kernel`.
- **Steps:** the copy runs early, without a freeze, and a top-up on the freeze day adds any later version (decided
  2026-12-09).
  1. 2026-12-09: wait until no `publish.yaml`, `publish-chart.yaml` or `sync-terraform.yaml` run is queued or
     running, list the tags, `oras cp` each, set the package public (§7).
  2. Friday 2026-12-11: announce the release freeze on Discord and in #1031; it starts then (moved from Monday
     2026-12-14 on 2026-12-09). It starts before the top-ups, so no release publishes a chart or module only to
     `yaalalabs` after them (§7, §8).
  3. Friday 2026-12-11: wait for pending runs again, list the tags again, and `oras cp` each version not yet copied
     (§7).
- **Verify:** after each copy, digests match for every version and anonymous `helm pull` works for every version.

## Iteration 6: Terraform modules at the new namespace (2026-12-09, top-up Friday 2026-12-11)

- **Goal:** every module version is published under `open-agent-kernel`.
- **Steps:** run early, like iteration 5, with a top-up once the freeze starts (decided 2026-12-09).
  1. 2026-12-09: create the nine repositories, push branches and tags from the old ones, set descriptions,
     `maintainers` access, and install `open-agent-kernel-ci` on them (§2, §8).
  2. 2026-12-09: publish each module on the registry, approving the HashiCorp app for the organization when asked
     (§1, §8).
  3. Friday 2026-12-11, after the freeze starts: run the push again, which sends any tag released since; the
     registry imports new tags on its own (§8).
- **Verify:** for each module the two version lists match, and `terraform init` at `0.10.2` succeeds (§8).

## Iteration 7: Cutover preparation (from 2026-12-10, done on Monday 2026-12-14)

- **Goal:** everything the window needs is ready and approved.
- **Steps:**
  1. PR B: the rewrite, hand edits and changelog fragment (§13), the guard and its CI step (§14). Title
     `chore: move OAK to openagentkernel.ai and open-agent-kernel (#1031)`. Reviewed and approved, not merged.
     Opened 2026-12-10 as #1074.
  2. Run `deploy-docs.yml` manually if nothing deployed today, download its `github-pages` artifact, run the
     generator, and commit the output to `yaalalabs/kernel-yaala-ai-redirect` with Pages from `main`, no custom
     domain (§9). The generated `CNAME` is left out of the commit (§9). 2026-12-10: generated from run 48290902643
     (`develop` at `3a1af05c3`) and checked locally. 2026-12-14: the repository, created by an organization owner,
     has the site on `main` (`874f142`, no `CNAME`) and Pages built at `yaalalabs.github.io/kernel-yaala-ai-redirect`.
  3. Run the settings export against `yaalalabs/agent-kernel` once, to check the script (§10). 2026-12-10: two runs
     gave identical output.
  4. Rehearse the board item move into a second copy of the old board, then delete that copy; note the old
     "Auto-add to project" filter (§4, spec Testing). 2026-12-10: the check passed, and "AK Sprint 19" was
     added to `open-agent-kernel/projects/1` (§4). Any sprint or option added to the old board later is added the same
     way before the window.
  5. Announce the window (time, expected length, what users see) on Discord.
- **Verify:** PR B is green and approved; the generated site, served locally with `python3 -m http.server`, sends
  sample pages, a missing path and the feeds to the right targets; the rehearsal's board check shows no difference.

## Phase 2: Cutover window (Monday 2026-12-14)

## Iteration 8: Cutover

- **Goal:** the repository, site and old domain are in their new places, with every reference rewritten.
- **Steps**, in order, each checked before the next:
  1. Confirm no workflow is running and the freeze holds.
  2. Export settings; transfer with the team ids; set team roles; export again and diff; re-create anything
     missing; set the homepage of `agent-kernel` and the nine module repositories (§8, §10). Check that
     `sub_claim_prefix` is `repo:open-agent-kernel@318102028/agent-kernel@1022054597`, and turn on "Use immutable
     subject claim" if it is not (§11).
  3. Add `agent-kernel` to `open-agent-kernel-ci`; replace `APP_ID` and `APP_PRIVATE_KEY`; change the ruleset bypass
     actors (§2).
  4. Re-issue the PATs that are scoped to `yaalalabs` (§11).
  5. Run `test-github-app.yaml` (§11).
  6. Connect the chart package to the repository and give it Write access (§7).
  7. If `deploy-docs.yml` deployed after the redirect site was built, rebuild it from that run (§9). Move the Pages
     domains back to back: `openagentkernel.ai` on `agent-kernel`, then `kernel.yaala.ai` on the redirect
     repository; wait for both certificates (§12, steps 1 to 3).
  8. Merge `develop` into PR B, rewrite the old references it brought in (18 lines in 8 files by 2026-12-14, in
     docs, a README and changelog fragments), and check that `python scripts/legacy_references.py` exits 0 and CI
     passes. Then merge PR B; wait for `deploy-docs.yml` and its DEV sync (§12, step 4).
  9. Move the board: the item script and its check, "Auto-add to project", the repository link, then close the old
     board (§4).
  10. Run the live checks (spec, Testing); dispatch `integration-test-weekly.yaml`.
  11. End the freeze and announce it on Discord.
- **Verify:** every live check passes, including the rollover `dry_run` on the new board; the outage on
  `kernel.yaala.ai`, from step 7 until both certificates are issued, is recorded.
- **Rollback:** before step 7, transfer back (§10); between steps 7 and 8, put `kernel.yaala.ai` back on
  `agent-kernel` (§12).

## Phase 3: Pointers, announcement and cleanup (2026-12-14 to 2026-12-22)

## Iteration 9: Proofs (started Monday 2026-12-14)

- **Goal:** the parts that only a real run can prove are proven.
- **Steps:**
  1. `integration-test-weekly.yaml` result (AWS, Azure, GCP logins) (§11).
  2. Copilot: one pull request by Amitha (does `copilot_code_review` fire?), one `Request Copilot` label, one
     `auto-sync-skills-docs.yaml` run (`COPILOT_REQUEST_TOKEN`); remove the rule if it does not fire (spec,
     Behavioural change 10).
  3. Board: a new issue and a new sub-issue reach `open-agent-kernel/projects/1` through auto-add.
  4. The 18 DEV articles show the new canonical URL.
- **Verify:** each result recorded on #1031.

## Iteration 10: Pointers and announcement (started Monday 2026-12-14)

- **Goal:** old locations point to new ones, and users hear about the new name and the move.
- **Files:** `docs/blog/<date>-oak-moves-home.md` and its PNG banner (PR C).
- **Steps:** moved notices and archiving for the nine old module repositories; external profiles; Search Console
  sitemap and Change of Address attempt; Google Analytics stream URL; PR C `docs: announce the new name and home
  of Open Agent Kernel (#1031)`; Discord post (§15).
- **Verify:** the old module repositories show as archived with the notice; the blog post is live and on DEV.

## Iteration 11: Cleanup (Tuesday 2026-12-22)

- **Goal:** nothing old still grants access, except what the next release needs.
- **Steps:** remove the old TestPyPI publisher if there is one, the cloud trust entries and the old PATs; uninstall `agent-kernel-ci`
  from `yaalalabs`; require 2FA once no member is without it (§1, §16).
- **Verify:** each console lists only the new entry; `start-new-iteration.yaml` with `dry_run` still passes.
- **After the target date:** the next production release proves the PyPI publisher, `publish-chart.yaml` and
  `sync-terraform.yaml` from the new organization; the old PyPI publisher is removed after it (§16).

## Iteration 12: Tests

Run in iteration 4 (PR A) and iteration 7 (PR B), from spec, Testing.

- PR A: `scripts/test_redirect_site.py`; the `lint` job of `code-quality.yml` runs it (not `test-reusable.yaml`,
  which CodeQL flags for cache poisoning).
- Board item move: the rehearsal in iteration 7.
- PR B: `scripts/test_legacy_references.py`; `scripts/test_update_terraform_versions.py` and
  `scripts/test_update_chart_versions.py` with the new coordinates; `python scripts/legacy_references.py` returns
  nothing; the production docs build passes.

## Iteration 13: Sync docs, skills and changelog

Done inside PR B, and confirmed with `ak-dev-sync-docs-from-branch`, `ak-dev-sync-skills-from-branch` and
`ak-dev-sync-changelog-from-branch` before it merges.

- Docs: every surface in spec §13, including all 21 versioned snapshots, `docs/src`, `docs/static/robots.txt`,
  `docs/static/CNAME`, `docs/README.md:133`, `docs/SETUP.md`, `scripts/README.md`, `CONTRIBUTING.md`, the legal pages
  and the deployment READMEs.
- Dev skills: `.agents/skills/ak-dev-code-quality/SKILL.md:221` (clone URL), `.agents/skills/ak-dev-review-pr/SKILL.md:7`
  (example URL), and `.agents/skills/ak-dev-testing-conventions/ci-workflows.md:15` (the `COPILOT_REVIEW_PAT`
  resource owner `yaalalabs` becomes the repository's organization, in PR A with the workflow text). `AGENTS.md:174-175`
  (naming and locations rule).
- Bundled skills: `ak-cloud-deploy` (Terraform sources, chart reference, example links) and its `evals/evals.json`,
  `ak-add-capabilities` (docs and example links). The `author: yaalalabs` metadata stays.
- Changelog: `changelog.d/1031.changed.md` (spec §13). PR A (`ci:`) and PR C (`docs:`) need none.
