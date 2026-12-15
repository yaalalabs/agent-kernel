# Messaging Integrations (`ak-py/src/agentkernel/integration/adapter/` + `integration/<platform>/`)

Reference file of `ak-dev-architecture`. Its `SKILL.md` says when to read this file.

Seven platforms — Slack, WhatsApp, Messenger, Instagram, Telegram, Teams, Gmail — behind one seam
(#524). **A platform integration is two pure translation functions with a queue between them**: the
agent never runs inside a webhook turn, so a slow LLM call can no longer become a platform delivery
timeout and a redelivered event.

```
Platform --webhook--> WebhookRESTRequestHandler --> InboundAdapter.verify/parse --> IntegrationProducer
Platform --poll-----> PollerRunner ---------------> (same adapter surface) ------> input queue
                                                                                       |
                                    AgentRunner (platform-agnostic, ChatService) <------+
                                                     |
                    output queue --> ResponseHandler --dispatch on `integration`--> OutboundAdapter.deliver
                                                                       (paused run --> OutboundAdapter.deliver_paused)
```

- **`InboundAdapter`** (`adapter/base.py`): `name`, `source`, `webhook_path`, optional
  `challenge_path`; `verify(raw)` (concrete no-op by default — Slack and Teams verify inside their
  SDK's dispatch), `parse(raw) -> InboundParseResult`, `challenge(raw)`, `success_response()`.
  `InboundParseResult` carries a **list** of `InboundRequest` (one Meta delivery can hold several
  messages; an empty list means "legitimately ignored", never an exception) plus the SDK-owned HTTP
  response when the platform produced one (Bolt's `handle`, the Bot Framework's invoke response).
  An adapter never imports ChatService/AgentService/Runtime.
- **`InboundRequest`**: `session_id` (the platform's conversation key, and the queue `group_id`),
  `request_id` (the platform's own message id, and the `dedup_id` — this is what makes a webhook
  retry safe), the prebuilt `requests` list, a flat string-valued `reply_context`, and the sender's
  identity (#603): `user_id` (the platform's sender id, which becomes `Principal.subject`), `namespace`
  (the scope that id is unique within: a Slack team id, a Teams tenant id, a WhatsApp
  `phone_number_id`, a Meta page id, a Telegram bot id, the Gmail inbox address; it becomes
  `Principal.namespace`, so the same sender id under two scopes is two principals) and `claims`
  (platform facts about the sender, such as Gmail's `Authentication-Results`). Gmail's `user_id` is
  the bare lowercased address parsed from `From` (`Alice <A@X.com>` is `a@x.com`), while the reply
  still goes to the header as written.
- **`OutboundAdapter`**: `deliver(reply, reply_context)`, `deliver_error(message, reply_context)`,
  `deliver_paused(reply, reply_context)`, `acknowledge(reply_context) -> dict` (edge-side
  typing/read/"thinking" feedback, whose return value is merged into the reply context), and the
  shared `split_reply` chunker and `format_pause` renderer driven by
  `MESSAGE_LIMIT`/`MAX_CHUNKS` and `DECISIONS`/`DECIDABLE_KINDS`/`DENY_COLLECTS_REASON`. `deliver_paused` is
  concrete, not abstract: the default renders `format_pause(reply)` through `deliver`, and
  overriding it is how Slack and Telegram declare they can draw a pause with real controls
  (#609). Both overrides put each question's controls **against that question** rather than
  gathering the rows under the whole text, by the only means their platform allows: Slack emits a
  section plus an actions block per interruption, Telegram sends one message per interruption
  (its keyboard is attached to a message and always renders at its foot). `_pause_template(reply)`
  hands back the chosen wording's two halves so either can place the opening and closing lines
  itself, and `_decidable(interruption)` is the shared rule that an `input_required` question gets
  no controls. Instances are factory-cached and shared across consumer threads, and
  each call runs on its own event loop: no per-message state on `self`, loop-bound clients per call.
- **`IntegrationAdapterFactory`** resolves only the **outbound** half, by the `integration`
  attribute: a built-in short name (overridable per platform via `<platform>.outbound_adapter`), or
  a dotted path. The inbound half is constructed by the application, so bring-your-own inbound is
  just passing a different instance.
- **`IntegrationProducer`** stamps `ATTR_INTEGRATION` and the `reply_`-prefixed context (8 KB
  serialized budget, `ValueError` naming the adapter) and delegates to `pipeline.RequestProducer`.
  It deliberately does **not** stamp `USER_ID`: that attribute is the WebSocket-entered marker.
  It does build the run's principal (`_principal`, #603): `provider` `messaging:<adapter name>`
  (`realtime:<name>` for a `Source.REALTIME` adapter), `subject` the sender id, `namespace` and
  `claims` from the `InboundRequest`; a delivery naming no sender runs anonymous. The runner stays
  platform-agnostic and reads it like any other principal.
- **Attachments never ride the queue.** Each adapter downloads at the edge (where the platform token
  is) and calls `AttachmentStorageManager.offload` (`core/multimodal/storage/storage_manager.py`),
  which stores the bytes and substitutes `AgentRequestAttachmentRef`. Consequence: an
  attachment-bearing message requires `multimodal.enabled: true` and rejects
  `storage_type: session_cache`; a message with no attachments is never rejected. Shared with the
  thread path, which supplies its own two error messages.
- **Hosting**: `WebhookRESTRequestHandler(adapter)` mounts the adapter's routes and sets
  `requires_pipeline = True`; its read-only `adapter` property exposes the hosted adapter. When the
  adapter's `missing_verification_settings()` is non-empty (say `whatsapp.app_secret` unset), it
  logs a WARNING at construction and enqueues every delivery with `user_id` cleared, so it runs as
  the anonymous principal: a sender id the poster chose never becomes a `messaging:` principal the
  schedule tools or the sandbox act as. On AWS
  Lambda the same handler is served by `deployment/aws/serverless/core/webhook_host.py::LambdaWebhookHost`
  (#760): the application builds `LambdaWebhookHost(handler)` at module scope and registers its
  `(event, context)` endpoints with `Lambda.register` on the existing `RESTLambdaRouter` — `handle` on
  `POST webhook_path`, `challenge` on `GET challenge_path`. The host drives the handler on one event
  loop per execution environment, while `core/event_translator.py::LambdaEventTranslator` turns the
  API Gateway v1 event into a real Starlette `Request` and the result or `HTTPException` back into the
  proxy response FastAPI would send. Both modules import FastAPI, so `agentkernel.aws` exports
  `LambdaWebhookHost` lazily and `Lambda` never imports them. The host's constructor runs
  `LambdaWebhookGuard`, which fails the cold start on a non-webhook handler, a non-REST mode, a streaming mode (platform adapters deliver whole messages), a non-`sqs`
  transport, missing `API_BASE_PATH`/`API_VERSION`/`AGENT_ENDPOINT`, or an adapter whose
  `missing_verification_settings()` is non-empty (default `[]`; WhatsApp, Messenger, Instagram and
  Telegram override it — Slack and Teams refuse to construct without their secrets). The built-in
  paths have one definition, `adapter/routes.py::BUILTIN_WEBHOOK_ROUTES` (`WebhookRoute`), read by the
  six adapters and by `adapter/route_matcher.py::WebhookRouteMatcher`, the fastapi-free
  `APIGatewayAuthorizer(bypass=...)` callable that lets those routes past the Lambda authorizer by
  method and path only (never headers; authorizer TTL must be 0); `PollerRunner(adapter)` hosts a `PollingInboundAdapter` in its own
  process at one replica (its `mark_handled` state is per process), waiting on
  `ThreadRunner.shutdown_event` between iterations so a long interval still drains promptly.
- **Testing**: `adapter/testing.py::IntegrationAdapterContract` is the reusable conformance suite
  (the `QueueTransportContract` pattern), subclassed once per built-in in
  `tests/test_integration_adapter_contract.py`; `tests/test_integration_roundtrip.py` drives a
  platform event through the whole `in_memory` topology to a recording outbound adapter.
- **A2A and MCP on AWS Lambda (#932)**: the request-handler Lambda serves both through
  `deployment/aws/serverless/core/protocol_host.py::LambdaProtocolHost`, the mirror of `LambdaWebhookHost`
  (queue mode, `rest`/`rest_polling`, `sqs`). The application builds `LambdaProtocolHost()` at module scope and
  registers `handle` with one stacked `@Lambda.register` per `(path, method)`, the set `core/protocol_paths.py::ProtocolPaths.ROUTES`
  defines and the tests pin against the Terraform verbs (the router looks a route up by the API Gateway resource template,
  e.g. `/api/v1/a2a/{proxy+}`). The host runs the
  `RESTAPI.build_app(handlers=[])` app that `IOHandler` serves, through `LambdaEventTranslator.call_app` (the ASGI
  `receive()` blocks until the response is complete, so the buffered MCP SSE body is not empty); the queue workers are
  unchanged. `AppLifespan` starts the app's lifespan once per execution environment. `LambdaProtocolGuard` fails the
  cold start on a non-REST mode, missing base-path variables or stateful MCP (`mcp.stateless_http`, since any call can land on another instance); when A2A or agent MCP runs (`RESTAPI.agent_protocol_surfaces()`) it
  also requires the `sqs` transport, a wait within 27 s (`(retry_count - 1) x delay`, API Gateway's 29 s less a 2 s margin) and runs `IOHandler.check_deployment`, the ECS startup checks, so a tool-only MCP needs no queue. Auth is
  as on ECS: the routes carry no API Gateway authorizer and the request-handler Lambda authenticates
  the bearer token through its own `identity` block (A2A: no token is the anonymous principal, which an `authorization` block granting `authenticated` refuses, a bad one a 401; MCP: either is a 401 from FastMCP). Terraform:
  `enable_a2a_server` and `enable_mcp_server` (both need `queue_mode` and a REST `execution_mode`, checked at plan) add the `/a2a` and `/mcp` routes with no API Gateway authorizer, one API Gateway method per verb.
  `agentkernel.aws` exports `LambdaProtocolHost` and `ProtocolPaths` lazily. WebSocket
  WebSocket mode (`websocket`, `websocket_streaming`) is #985; direct mode is #959.
