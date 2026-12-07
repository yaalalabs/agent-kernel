# #925: Answer a malformed request body with 400 on the AWS WebSocket entry points — Implementation Plan

Four short iterations. Each one leaves the branch green. Details are in [spec.md](spec.md).

## Iteration 1: WebSocket Lambda router

- **Goal:** every WebSocket Lambda chat path answers a refused request with 400, its reason and a WARNING.
- **Files:** `deployment/aws/serverless/core/router/ws_lambda.py`, `ak-py/tests/test_ws_lambda_stream.py`
- **Steps:**
  1. Add the `except ValueError` branch to `_handle_msg_and_brdcst` and `_handle_queue_mode`
     (spec: WebSocket Lambda router).
  2. Move the stream error-chunk push into `_broadcast_stream_error`, and add the branch to
     `_handle_stream_direct` so it calls that method too.
  3. Change the two stream tests' expected status from 500 to 400 (spec: Testing).
- **Verify:** `uv run pytest tests/test_ws_lambda_stream.py tests/test_deployment_identity.py tests/test_serverless_trace_stages.py`

## Iteration 2: ECS WebSocket API

- **Goal:** the ECS chat route and custom routes answer a malformed body with 400 and its reason.
- **Files:** `deployment/aws/containerized/core/api/websocket_api.py`
- **Steps:**
  1. In `build_route_context`, wrap the parse lines and raise `WSRouteError(400, str(e))` on `ValueError`
     (spec: ECS WebSocket API).
- **Verify:** `uv run pytest tests/test_ecs_websocket_routes.py tests/test_deployment_identity.py tests/test_ecs_trace_stages.py`

## Iteration 3: Tests

- **Goal:** each surface has a test for each malformed body, and a test that a server fault is still a 500.
- **Files:** `ak-py/tests/test_malformed_request_body.py` (new)
- **Steps:** add `TestRESTLambda`, `TestWebSocketLambda` and `TestECSWebSocket` (spec: Testing).
- **Verify:**
  - `uv run pytest tests/test_malformed_request_body.py tests/test_ws_lambda_stream.py tests/test_ecs_websocket_routes.py tests/test_deployment_identity.py tests/test_lambda_router.py`
  - then the full `uv run pytest` and `make lint-check`.

## Iteration 4: Sync docs, skills and changelog

- **Dev skill:** `.agents/skills/ak-dev-architecture/SKILL.md:317`. Replace "still answer any body that
  fails to parse … with their generic 500" with the `ValueError` → 400 mapping, and note that a non-object
  JSON body is still 500.
- **Docs:** `docs/docs/deployment/aws-containerized.md:431-433` (custom routes). Add that a body that is
  not JSON is answered with 400 before the route runs.
- **Checked, no update needed:**
  - `docs/docs/deployment/aws-serverless.md`: no text about the status of a bad chat body.
  - User skills under `ak-py/src/agentkernel/skills/`: no mention of these handlers or statuses.
- **Confirm** with the `ak-dev-sync-docs-from-branch` and `ak-dev-sync-skills-from-branch` flows before merge.
- **Changelog:** one fragment, `changelog.d/925.fixed.md`, written with `ak-dev-sync-changelog-from-branch`.
  It covers spec "Behavioural changes" 1, 2 and 5. Items 3, 4 and 6 are covered by the same entry or are
  internal (log level).
