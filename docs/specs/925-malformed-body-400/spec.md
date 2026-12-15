# #925: Answer a malformed request body with 400 on the AWS WebSocket entry points — Implementation Spec

This spec says how to build [design.md](design.md). The idea in one line: give the WebSocket entry
points the `ValueError` → 400 / `Exception` → 500 mapping the REST Lambda router already has. Two files
change, plus the REST Lambda router's log line. No new classes, exceptions or config.

_Evidence at `develop` @ `ff7560a88`. Paths are relative to `ak-py/src/agentkernel/` unless they start
with a top-level folder._

## Design

### The existing mapping

From the REST Lambda router (#918), `rest_lambda.py:189-203`:

```python
try:
    request = self._parse_body(event)
    ...
# A request the parser or the operation refuses is the caller's error, answered with its reason.
except ValueError as e:
    self._log.warning(f"Rejected request: {type(e).__name__}")
    return (400, self._build_failure_body(request_id, message=str(e)))
except Exception as e:
    self._log.error(f"Request failed: {e}\n{traceback.format_exc()}")
    return (500, ...)
```

Rules:

1. The new branch is `except ValueError`, placed directly above the existing `except Exception`.
   Nothing inside the `try` moves.
2. It logs `Rejected request: <exception type>` at WARNING, with no traceback. Only the type: a
   `ValidationError`'s text repeats the start of the body, prompt included.
3. It replies with the reason (`str(e)`), in the surface's existing error shape.
4. Every other exception keeps today's 500 and ERROR log.

### WebSocket Lambda router: `ws_lambda.py`

**`_handle_msg_and_brdcst`** (`:111-141`) and **`_handle_queue_mode`** (`:408-463`) each get:

```python
# A request the parser or the operation refuses is the caller's error, answered with its reason.
except ValueError as e:
    self._log.warning(f"Rejected request: {type(e).__name__}")
    return 400, self._build_lambda_response(user_id=user_id, msg=str(e), success=False)
```

Reply body: `{"status": "FAILED", "message": "<reason>"}`, plus `user_id` when the principal was
already resolved.

**`_handle_stream_direct`** (`:368-406`) gets the same branch, and it still pushes the error chunk. The
push code (`:397-405`) moves, unchanged, into a new method that both branches call:

```python
def _broadcast_stream_error(self, event, error: Exception, user_id: str | None, session_id: str | None) -> None:
    """Best-effort push of a final error chunk to the stream's client."""
```

Why the stream branch is still right for a 400: `process_stream_chat_sync` raises `ValueError` only at
call time, for a refusal (`core/chat_service.py:904-916`). An error inside the agent mid-stream never
raises: the generator turns it into an error chunk (`:926-928`). So in practice a `ValueError` reaching
this `except` is a refusal. The only other calls in the `try` that could raise one are `json.loads(raw_chunk)`
and `broadcast`, and neither does here: the chunks are built by `ResponseBuilder.stream_chunk`, and the
endpoint URL is always built from the event. The REST SSE route maps the same raise to 400
(`api/handler.py:192-193`).

`_handle_default` and `_handle_direct_chat` go through `_handle_msg_and_brdcst`, so they get the fix
with no change of their own. `WSLambdaRouter._get_ws_handler_function` (custom routes) never parses the
body (`:507-509`) and is not touched.

### ECS WebSocket API: `websocket_api.py`

`ECSWebSocketRequestHandler.build_route_context` (`:336-372`) wraps lines 350-351:

```python
raw_body = await request.body()
try:
    payload = json.loads(raw_body) if raw_body else {}
    message = BaseRequest.from_payload(payload) if is_chat_request else payload
except ValueError as e:
    self._log.warning(f"Rejected request: {type(e).__name__}")
    raise self.WSRouteError(400, str(e)) from e
```

- `WSRouteError` is this method's own way to stop a route with a status (401 at `:358`, 500 at
  `:347` and `:366`). `_handle_chat` (`:467-468`) and `_wrap_custom_route` (`:317-318`) already return
  `build_error_http_response(e.status_code, e.message)`. This is the ECS form of the same pattern.
- Reply body: `{"status": "FAILED", "message": "<reason>"}` (`_body`, `:88-92`), status 400.
- The `:raises WSRouteError:` line of the docstring adds the 400 case.

### Consumer changes

- No public method changes its signature or return type.
- `WSLambdaRouter.dispatch` (`ws_lambda.py:592-625`) is unchanged: handlers return the 400 as a tuple.

### Config changes

No config changes.

### Behavioural changes

All intentional.

1. **WebSocket Lambda, malformed body → 400.** `$default`, direct chat, stream direct and queue mode
   answer 400 with the parser's reason, instead of 500 `"Request processing failed"` /
   `"Stream request processing failed"`.
2. **WebSocket Lambda, `body is required` and `session_id is required` → 400.** These checks
   (`ws_lambda.py:358`, `:385`, `:429`, `:435`) raise `ValueError`, so they get the branch too. REST
   and ECS (`websocket_api.py:451`, `:456`) already answer them with 400. Direct chat has no
   `session_id` check of its own and discards `process_chat_request`'s status, so a missing
   `session_id` there still returns 200 (pre-existing, see design.md Open questions).
3. **WebSocket Lambda stream direct, a chat-service refusal → 400.** A `ValueError` from
   `process_stream_chat_sync` (missing `prompt`, no agent available) is 400, with the same error
   chunk pushed as before.
4. **WebSocket Lambda, a frame on a connection with no stored principal → 400** (was 500). It raises
   `ValueError` at `ws_lambda.py:104`.
5. **ECS WebSocket, malformed body → 400** with the reason, instead of 500 `"Request processing failed"`.
   A custom route answers a body that is not JSON with 400 instead of 500 `"Route processing failed"`.
   Nothing is pushed to the client in either case, before or after: the custom route's push needs a
   resolved context (`:320`).
6. **Logs.** Each case above logs one WARNING `Rejected request: <exception type>` instead of an ERROR with a
   traceback. The REST Lambda router's two `Rejected request` lines log the type too (they logged the reason).

**Non-changes:**

- REST Lambda router: its replies are unchanged; only its log line changes (behavioural change 6).
- A JSON body that is not an object: still 500 everywhere (`TypeError`, see design.md Non-goals).
- The client sees nothing new over the WebSocket: no route response is configured.
- ECS: a connection with no stored principal is still 401.
- Every reply shape, `BaseRequest.from_payload`, `ChatRunRequest`, and all public exports.

## Error handling

| Failure | Raised as | WebSocket Lambda | ECS WebSocket |
|---|---|---|---|
| Not JSON | `JSONDecodeError` | 400 | 400 |
| Internal field | `ValidationError` | 400 | 400 |
| `user_id` | `ValueError` | 400 | 400 |
| Missing `body` / `session_id` | `ValueError` | 400 (direct chat: `session_id` still 200) | 400 (already) |
| JSON non-object | `TypeError` | 500 (unchanged) | 500 (unchanged) |
| No stored principal | `ValueError` / `WSRouteError(401)` | 400 | 401 (unchanged) |
| Agent, queue, store or broadcast fault | other | 500 (unchanged) | 500 (unchanged) |

- Concurrency: nothing new is shared.
- Cost: one more `except` clause; no work on the happy path.

## Testing

**New file `ak-py/tests/test_malformed_request_body.py`.** Bodies: not JSON, an internal field, a `user_id`.

- `TestRESTLambda`: pins the REST Lambda router's existing behaviour. The direct and queued routes answer 400 with one
  WARNING, and never reach the chat service or the queue.
- `TestWebSocketLambda`:
  - each of `_handle_default`, `_handle_direct_chat`, `_handle_stream_direct`, `_handle_queue_mode`
    answers each body with 400 and the reason; it doesn't call `get_principal`, the chat service, SQS
    or `broadcast`; it logs one WARNING and no ERROR;
  - queue mode answers a frame missing `body` or `session_id` with 400 and that reason;
  - a stream refusal (`process_stream_chat_sync` raising `ValueError`) is 400, and the error chunk is
    still pushed with `error`, `done` and `session_id`;
  - a server fault (`get_principal` raising `RuntimeError`) is still 500 on every handler.
- `TestECSWebSocket`:
  - the chat route answers each body with 400 and one WARNING; it doesn't call `get_principal`, the chat
    service or SQS;
  - a custom route answers a body that is not JSON with 400 and doesn't run the route;
  - a custom route still receives `[1, 2]`;
  - a connection without a principal is still 401.

**Existing tests that change:** `tests/test_ws_lambda_stream.py`,
`test_handle_stream_direct_broadcasts_error_chunk_on_failure` and `…_with_session_id_on_failure`. Their
mock raises `ValueError` from `process_stream_chat_sync` at call time, the refusal path, so the expected
status goes from 500 to 400. Their error-chunk assertions are unchanged and still pass.

No patch target moves.

**Run:**

```bash
cd ak-py
uv run pytest tests/test_malformed_request_body.py tests/test_ws_lambda_stream.py \
  tests/test_ecs_websocket_routes.py tests/test_deployment_identity.py tests/test_lambda_router.py
```
