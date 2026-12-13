# #925: Answer a malformed request body with 400 on the AWS WebSocket entry points

The AWS Lambda WebSocket router and the ECS WebSocket API answer a request body they cannot parse
with a 500 and an ERROR traceback. After this change they answer 400 with the reason and log a
warning. The fix uses the mapping the REST Lambda router and the presentation wrappers already use:
`ValueError` → 400, anything else → 500.

_Evidence at `develop` @ `ff7560a88`. Paths are relative to `ak-py/src/agentkernel/` unless they start
with a top-level folder. `ws_lambda.py` is `deployment/aws/serverless/core/router/ws_lambda.py`,
`rest_lambda.py` is the file beside it, and `websocket_api.py` is
`deployment/aws/containerized/core/api/websocket_api.py`._

## At a glance

| Request | REST Lambda | WebSocket Lambda | ECS WebSocket |
|---|---|---|---|
| Body not JSON (`hello`) | 400 already | 500 → **400** | 500 → **400** |
| Body fails `ChatRunRequest` (`"requests": []`) | 400 already | 500 → **400** | 500 → **400** |
| Body carries `user_id` | 400 already | 500 → **400** | 500 → **400** |
| `body` missing | 400 already | 500 → **400** | 400 already |
| `session_id` missing | 400 already | 500 → **400** (queue, stream direct); direct chat still 200 | 400 already |
| Log for the cases above | WARNING | ERROR + traceback → **WARNING** | ERROR + traceback → **WARNING** |

- No new classes, exceptions or config. No change to any reply shape.

## Motivation

- Each malformed body fails at the parse step, before any agent runs:
  - `json.loads` raises `JSONDecodeError` (`ws_lambda.py:57`, `websocket_api.py:350`).
  - `BaseRequest.from_payload` raises `ValidationError` for an internal field (`core/model.py:785`)
    and `ValueError` for `user_id` (`core/model.py:827`, `:835`).
  - `JSONDecodeError` and `ValidationError` are both `ValueError` subclasses (checked on this branch).
- The WebSocket Lambda handlers send every error to `except Exception` → 500:
  - `_handle_msg_and_brdcst` (`ws_lambda.py:136`), which serves `$default` and the direct chat route;
  - `_handle_stream_direct` (`ws_lambda.py:395`);
  - `_handle_queue_mode` (`ws_lambda.py:458`).
- The ECS WebSocket API parses in `build_route_context` (`websocket_api.py:349-351`), and both callers
  send what it raises to `except Exception` → 500 (`_handle_chat` `:469-471`, `_wrap_custom_route` `:319-332`).
- Other surfaces already map this error to 400:
  - REST Lambda, from #918: `except ValueError` → 400 with `str(e)` and a WARNING, ahead of
    `except Exception` → 500 (`rest_lambda.py:194-203`, `:373-378`).
  - The pipeline request handler (`pipeline/request_handler.py:349`, `:639`, `:761`) and the REST API
    (`api/handler.py:151`, `:193`) map `ValueError` → 400 the same way.
  - `.agents/skills/ak-dev-architecture/SKILL.md:222-226` documents it: `ValueError` 400,
    `PermissionError` 403, `AgentNotFoundError` 404, anything else 500.
- `.agents/skills/ak-dev-architecture/SKILL.md:317` already records the gap ("still answer any body
  that fails to parse … with their generic 500").

## Requirements

### WebSocket Lambda router (`ws_lambda.py`)

- `_handle_msg_and_brdcst`, `_handle_stream_direct` and `_handle_queue_mode` each get one
  `except ValueError` branch, ahead of their existing `except Exception`.
  - It logs `Rejected request: <exception type>` at WARNING, with no traceback. Only the type: a
    `ValidationError`'s text repeats the start of the body, prompt included. The caller still gets the reason.
  - The REST Lambda router's two `Rejected request` lines change to the same, so all three surfaces log alike.
  - It returns `400, self._build_lambda_response(user_id=user_id, msg=str(e), success=False)`.
- `_handle_stream_direct` still pushes its error chunk to the client on a 400, as it does on a 500.
  - The existing push code moves, unchanged, into one method that both branches call.
- Nothing else in the handlers moves.

### ECS WebSocket API (`websocket_api.py`)

- `build_route_context` wraps the two parse lines (`:350-351`) and raises `WSRouteError(400, str(e))`
  on `ValueError`, with the same WARNING.
  - `WSRouteError` is how this method already stops a route with a status (401 and 500 today). Both
    callers already return its status (`:317`, `:467`).
  - It covers the chat route and custom routes. A custom route only runs `json.loads`, so for it only
    non-JSON is refused.

### REST Lambda router (`rest_lambda.py`)

- No change. It already follows the pattern.

### Configuration

- No configuration changes.

### Tests

- Each surface has a test per malformed body that asserts 400, the reason in the reply, one WARNING,
  no ERROR, and that the chat service and queue are not called.
- A server fault (not a `ValueError`) on each WebSocket Lambda handler is still a 500.

## Non-goals

- **A JSON value that is not an object** (`[1, 2]`). `from_payload` raises `TypeError` for it
  (`core/model.py:848`), which is outside the `ValueError` pattern, so it stays a 500 on all three
  surfaces. See Open questions.
- No change to what the client sees over the WebSocket. Neither stack configures a route response
  (no `aws_apigatewayv2_route_response` in any `.tf`), so the status only reaches API Gateway's logs
  and metrics.
- No change to `BaseRequest.from_payload` or anything else in `core/`.

## Open questions

- **Non-object JSON body → 400 too?** It needs `from_payload` to raise `ValueError` instead of
  `TypeError` for a non-dict, a `core/` change that touches the pipeline `/ws` gateway as well.
  Default: a follow-up issue.
- **A WebSocket Lambda frame on a connection with no stored principal** becomes 400, because
  `_connection_principal` raises `ValueError` (`ws_lambda.py:104`). ECS answers a valid frame on such a
  connection with 401; a malformed one gets 400 there too, as ECS parses the body before the principal lookup.
  Accept 400 here, or raise a different error there in a follow-up? Default: accept; the client cannot
  see the status either way (Non-goals).
- **WebSocket Lambda direct chat discards the chat-service status** (`_handle_direct_chat`), so a
  refusal such as a missing `session_id` is pushed as a body and the Lambda returns 200. Pre-existing,
  not changed here. Default: a follow-up issue.
