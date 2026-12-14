# #1007: Serverless — build the REST API from an OpenAPI body — Implementation Plan

Starts after #989 merges (design decision 4). Rebase this branch onto `develop` first.

## Iteration 1: Prove the risky AWS behaviours

- **Goal:** research claims A–D answered, and the three open questions that need a deployment
  (`fail_on_warnings`, `operationId` collisions, import warnings) checked, before the module is
  rewritten in full.
- **Files:** a throwaway branch of the module only; nothing committed.
- **Steps:**
  1. Apply `examples/aws-serverless/slack-openai` from `develop`; record the REST API id and URL.
  2. Swap in a minimal body (chat, one route with five segments, `/a2a/{proxy+}`, the authorizer with
     `result_ttl_in_seconds = 0`, the two gateway responses) and the `removed` blocks (spec §4), and
     apply as an upgrade.
  3. Check claims A (same id), B (header-less Slack event reaches the bypass), C (the plan shows the old
     resources as forgotten, and the apply needs no manual step) and D (the deep route and `/a2a/x/y`
     reach the Lambda).
  4. Read the apply output for import warnings. Add `GET /x-y` and `GET /x/y` to see whether a shared
     `operationId` is rejected. Try `api_base_path = "api/internal"` to see whether it applies.
- **Verify:** results recorded in `research/aws-claims-to-verify.md`. A failure on A changes the release
  type (design, Open questions). A failure on B or C sends the design back for review.

## Iteration 2: Render the document and replace the resources

- **Goal:** one route list with the `authorize` field, rendered into the body. The ladder, #989's
  protocol resources, the authorizer and gateway-response resources are forgotten. `terraform validate`
  passes at the end.
- **Files:** `serverless/state.tf`, `serverless/modules/api-gateway/variables.tf`,
  `serverless/modules/api-gateway/main.tf`, `serverless/modules/api-gateway/outputs.tf`.
- **Steps:**
  1. Spec §1: `chat_endpoint`, `user_endpoints`, `protocol_endpoints`, `complete_gateway_endpoints`;
     drop the `proxy_routes` argument.
  2. Spec §2: the `endpoints` type; remove `proxy_routes`.
  3. Spec §3: locals, authorizer, gateway responses.
  4. Spec §4: delete, `removed` blocks, `put_rest_api_mode`, precondition, deployment trigger; remove
     the `api_gateway_authorizer_id` output.
  - One iteration, not two: removing `proxy_routes` (steps 1–2) breaks #989's resources until step 4
    deletes them.
- **Verify:** `terraform fmt -check -recursive` and `terraform validate` in
  `ak-deployment/ak-aws/serverless`. Then the rendered-document checks from spec Testing (they need AWS credentials and the example's built
  Lambda packages from `build.sh`) on `openai`,
  `openai-auth`, `schedule-openai`, `slack-openai` and `a2a-mcp-openai`.

## Iteration 3: Root validation

- **Goal:** empty segments fail at plan time with a named error; #989's `/a2a` and `/mcp` refusals give
  the corrected reason.
- **Files:** `serverless/variables.tf`.
- **Steps:** spec §5, for `gateway_endpoints` and `agent_endpoint`, and the two refusal messages.
- **Verify:** the plan-time failures from spec Testing: `a//b`, a duplicate of the chat route, and
  `agent_endpoint = "a2a"` with A2A enabled. Each fails with its own message.

## Iteration 4: Tests

- **Goal:** the router test pins "no depth limit"; the acceptance set passes on AWS.
- **Files:** `ak-py/tests/test_lambda_router.py`.
- **Steps:**
  1. Add `test_dispatch_routes_a_template_deeper_than_three_segments` (spec, Testing).
  2. Deploy the acceptance set from `design.md` Verification as upgrades, including `openai-auth` with
     `result_ttl_in_seconds` removed (TTL 300) and one route with five or more segments. Call each route
     end to end.
  3. Run the weekly `aws-serverless` integration workflow on the branch.
- **Verify:** `cd ak-py && uv run pytest tests/test_lambda_router.py -q`; every acceptance call
  returns its expected status, including 401 for the TTL-300 call with no header.

## Iteration 5: Sync docs, skills and changelog

- **Docs** (from `design.md`, Documentation):
  - `ak-deployment/ak-aws/serverless/README.md`: drop "Three-Level Resource Creation" (`:10` on
    develop), "up to three resource levels" (`:802` on develop, `:800` after #989), and #989's "allows
    three path levels and no catch-all" (`:801` on #989's branch).
  - `ak-deployment/ak-aws/serverless/modules/api-gateway/README.md:11`, `:73`: same. Drop the
    `api_gateway_authorizer_id` row (`:69`) and #989's `proxy_routes` bullet and rows; reword its note
    that proxy routes carry no authorizer; describe the document, the authorizer opt-out,
    `put_rest_api_mode` and the `removed` blocks. After #989 merges these lines move (`:71`, `:75`;
    #989 adds `:12`, `:52`, `:76`, `:77`), so match on the text, not the numbers.
  - `ak-deployment/ak-aws/common/modules/authorizer/README.md:85`: drop "limitation: only three-level
    resource creation".
  - `docs/docs/deployment/aws-serverless.md:265-271`: say a path may have any number of segments.
    Do not suggest `{proxy+}` for user routes (design, Routing principle).
- **Skills:** on develop, no bundled or dev skill states the depth limit or names the deleted
  resources. #989 adds one: `.agents/skills/ak-dev-architecture/SKILL.md:698` (on #989's branch) says the
  flags "add `proxy_routes`" with `authorization = "NONE"`. Reword it to "add `/a2a` and `/mcp` routes
  with no API Gateway authorizer". Confirm with `ak-dev-sync-skills-from-branch` before merge.
- **The one Python touch, a comment only:** #989's `ak-py/src/agentkernel/deployment/aws/serverless/core/protocol_paths.py:16`
  says the templates are those "the Terraform `proxy_routes` create". Reword it to "the routes the
  Terraform renders for A2A and MCP". No code changes.
- **Changelog:** `changelog.d/1007.fixed.md`, covering behavioural changes 1–4, 6 and 7 in spec.md, and
  `changelog.d/1007.breaking.md` with the upgrade step: the deletion of anything added outside the
  module, and the removed `api_gateway_authorizer_id` output (design.md, open questions).
  Write it with `ak-dev-sync-changelog-from-branch`.
- **Verify:** `ak-dev-sync-docs-from-branch` and `ak-dev-sync-skills-from-branch` report nothing left.
