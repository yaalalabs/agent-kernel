# #1045: One name per reply mode — Implementation Spec

`execution.mode` becomes a closed set of six names, each naming one working reply mode;
`execution.message_type` and `ReplyMessageType` are deleted. Every old spelling fails at load with
an error naming its replacement, in `config.yaml`, `AK_*` env vars, Terraform and Helm.
Requirements come from [design.md](design.md); this spec says how each is built.

## Design

### 1. `ExecutionMode` (`core/model.py:316`)

```python
class ExecutionMode(str, Enum):
    """How a request is invoked, which fixes both the transport and the reply granularity."""

    REST = "rest"                                  # JSON reply, caller waits
    REST_STREAMING = "rest_streaming"              # SSE
    REST_POLLING = "rest_polling"                  # submit, then poll
    WEBSOCKET = "websocket"                        # one WebSocket message
    WEBSOCKET_STREAMING = "websocket_streaming"    # WebSocket chunks
    REALTIME = "realtime"                          # realtime sockets
```

- `ReplyMessageType` is deleted from the module. Its three source consumers (`core/config.py`,
  `webhook_host.py`, and the enum itself) are all changed here; it is exported from neither
  `agentkernel.core` nor `agentkernel`, so no public name is withdrawn.
- The class docstring is rewritten: the "How much of the reply each message carries is
  `execution.message_type`" sentence names a setting that no longer exists.

### 2. `_ExecutionConfig` (`core/config.py:913`)

Three class constants replace `STREAM_MIGRATION_MESSAGE`'s single-purpose form, and one `before`
validator replaces `_reject_legacy_stream` and `_check_message_type`.

```python
class _ExecutionConfig(BaseModel):
    #: Old mode value -> the sentence naming its replacement(s).
    REMOVED_MODES: ClassVar[Mapping[str, str]] = {
        "stream": "...use rest_streaming (SSE) or websocket_streaming (WebSocket chunks)",
        "rest_sync": "...use rest (one JSON reply) or rest_streaming (SSE)",
        "rest_async": "...use rest_polling",
        "async": "...use websocket (one message) or websocket_streaming (chunks)",
    }
    MESSAGE_TYPE_REMOVED_MESSAGE: ClassVar[str] = (
        "execution.message_type was removed: the mode name now carries it. Use "
        "execution.mode rest_streaming for SSE, websocket_streaming for WebSocket chunks, "
        "rest / websocket for one whole reply (env: AK_EXECUTION__MODE, AK_EXECUTION__MESSAGE_TYPE)"
    )

    mode: ExecutionMode | None = Field(default=None, description=...)
    # queues / response_store / realtime unchanged

    @model_validator(mode="before")
    @classmethod
    def _reject_removed_settings(cls, data: Any) -> Any:
        """Fail each removed spelling with its migration message, not a bare enum error."""
```

Rules this follows, and why:

1. **One `before` validator, not `after`.** The incoming data is the only place a deleted field is
   still visible: `_ExecutionConfig` does not forbid extra keys, so by the `after` stage
   `message_type` has been dropped silently. Verified that the env var reaches the same place:
   `AK_EXECUTION__MESSAGE_TYPE=delta` arrives as `{'message_type': 'delta', ...}` in the `before`
   validator of a nested model that declares no such field, so YAML and env are covered by one
   check.
2. **`AKConfigError`, raised from the validator.** It is not a `ValueError`, so pydantic re-raises
   it unchanged and `AKConfig.get()` surfaces the migration message rather than a validation
   wrapper — the behaviour `_reject_legacy_stream` already relies on.
3. **`message_type` is checked before `mode`.** A config carrying both gets the message about the
   field that no longer exists, which is the one that explains the new naming.
4. **`rest_sync` and `async` name both replacements.** The old value alone does not say which was
   meant, and guessing is what would silently turn an SSE deployment into a JSON one.
5. **`stream` keeps its entry.** It was already removed; its old message points at the pair this
   change deletes, so it is rewritten rather than dropped.

`_check_message_type` is deleted: the two pairs it rejected are unrepresentable.

#### Properties

```python
_STREAMING_MODES: ClassVar[frozenset[ExecutionMode]] = frozenset(
    {ExecutionMode.REST_STREAMING, ExecutionMode.WEBSOCKET_STREAMING}
)
_WEBSOCKET_MODES: ClassVar[frozenset[ExecutionMode]] = frozenset(
    {ExecutionMode.WEBSOCKET, ExecutionMode.WEBSOCKET_STREAMING}
)

@property
def is_websocket(self) -> bool: return self.mode in self._WEBSOCKET_MODES

@property
def is_delta(self) -> bool: return self.mode in self._STREAMING_MODES

@property
def is_sse(self) -> bool: return self.mode == ExecutionMode.REST_STREAMING
```

- `is_delta` no longer needs its `and self.mode != REALTIME` term: `realtime` is simply not in the
  set. The docstring explaining why realtime was excluded is kept, since the reason (realtime has
  its own runner and delivery) is still what the set membership encodes.
- `is_sse` is now a direct comparison rather than `is_delta and not is_websocket`. Same truth
  table; `rest_streaming` is the only member of `_STREAMING_MODES` that is not a WebSocket mode.
- `resolved_message_type` is deleted.

### 3. Consumer changes

Each startup check keeps its rule; the values it compares and the text it raises change.

| File | Change |
|---|---|
| `pipeline/io_handler.py:96` | log drops `message_type=...`; `mode=` already carries it |
| `pipeline/io_handler.py:137` | `mode == REALTIME` unchanged |
| `pipeline/io_handler.py:227,239` | reads `is_websocket` / `is_sse` / `mode != REALTIME`: logic unchanged, SSE error text renamed to `rest_streaming` / `websocket_streaming` |
| `pipeline/agent_runner.py:267` | `mode == REALTIME` unchanged |
| `pipeline/request_handler.py:365,387,408,501,655` | `REST_SYNC` → `REST`, `REST_ASYNC` → `REST_POLLING`; `_effective_mode`'s `or ExecutionMode.REST_SYNC` default → `REST` |
| `pipeline/ws/gateway.py:85-89` | `is_websocket` unchanged; message names `async` → names both WebSocket modes |
| `deployment/gcp/akcloudrun.py:122` | `is_websocket or mode == REALTIME` unchanged; message names `rest_sync or rest_async` → `rest or rest_polling` |
| `deployment/aws/serverless/core/router/rest_lambda.py:39,72,76,78` | `REST_ASYNC` → `REST_POLLING`, `REST_SYNC` → `REST` |
| `deployment/aws/serverless/core/router/rest_lambda.py:52` | `is_sse` check unchanged; message renamed |
| `deployment/aws/serverless/core/webhook_host.py:94,118-131` | see below |

**`LambdaWebhookGuard._check_mode` loses its second check.** Today it tests `REST_MODES` and then
`resolved_message_type != COMPLETE`. With one name per pair the allowed list expresses both:

```python
ALLOWED_MODES = (ExecutionMode.REST, ExecutionMode.REST_POLLING)
```

`rest_streaming` is excluded by the list, so the message-type branch has nothing left to catch.
This is the one consumer whose shape changes rather than its values.

**Verified unchanged**: `pipeline/response_handler.py` and `pipeline/ws/push.py` read only the
booleans; `core/chat_service.py` reads none of these.

### 4. Config changes

- **Removed**: `execution.message_type` (and `AK_EXECUTION__MESSAGE_TYPE`).
- **Changed**: `execution.mode`'s allowed values and its `description`, which currently enumerates
  the old four.
- **No new fields.** No existing `AKConfig` model is reused or subclassed here, because nothing new
  is configured.
- **Effect on existing YAML and env vars**: every file or variable naming an old value now fails at
  load with the replacement named. Deliberate; see design.md's Migration.
- **Field descriptions surface in generated docs**, so `mode`'s new description is written as user
  documentation: one clause per name.

### 5. Terraform

Per stack, one allowed-names list:

| Module | `execution_mode` allowed values |
|---|---|
| `ak-aws/containerized` | all six |
| `ak-aws/serverless` | `rest`, `rest_streaming` **excluded**, `rest_polling`, `websocket`, `websocket_streaming` |
| `ak-gcp/containerized`, `ak-gcp/serverless` | `rest`, `rest_streaming`, `rest_polling` |

- Each `validation` block's `error_message` names the replacement for every old value, so
  `terraform plan` is where a user with old tfvars learns the new name.
- ECS keeps its second validation (`queue_mode || contains([...])`), rekeyed: `rest_polling`
  requires `queue_mode = true`.
- The `message_type` variable is deleted from `ak-aws/{containerized,serverless}/variables.tf`,
  `ak-gcp/{containerized,serverless}/variables.tf`, and
  `ak-aws/containerized/modules/{rest-service,agent-runner}/variables.tf`, along with every
  `AK_EXECUTION__MESSAGE_TYPE` injection.

**ECS injects `AK_EXECUTION__MODE` unconditionally.** In `modules/rest-service/main.tf` the
assignment moves out of the `var.websocket_mode ? {...} : {}` branch (the WebSocket-only env vars
stay in it), and in `modules/agent-runner/main.tf` out of the
`contains(["async", "realtime"], ...)` branch. This matches Lambda (`serverless/state.tf:635`) and
GCP (`*/queue_mode.tf:32`), which already inject it always. Without this the new name is validated
at `plan` and then discarded, and an SSE deployment that got its streaming from
`message_type = "delta"` alone would silently stop streaming.

Rekeyed expressions:

| Location | Today | After |
|---|---|---|
| `ak-aws/containerized/state.tf:25` | `execution_mode == "async"` | `contains(["websocket", "websocket_streaming"], ...)` |
| `ak-aws/containerized/state.tf:86` | `== "rest_async"` | `== "rest_polling"` |
| `ak-aws/containerized/state.tf:103-109` | `== "rest_sync" && message_type == "delta"` | `== "rest_streaming"` |
| `ak-aws/serverless/state.tf:39` | `== "async"` | `contains(["websocket", "websocket_streaming"], ...)` |
| `ak-aws/serverless/state.tf:77` | `== "rest_async"` | `== "rest_polling"` |
| `ak-gcp/{containerized,serverless}/state.tf` | `== "rest_async"` | `== "rest_polling"` |
| `modules/agent-runner/main.tf:39` | `contains(["async", "realtime"], ...)` | the three socket modes (see above: this branch now gates only the WebSocket env vars) |

### 6. Helm (`ak-deployment/ak-k8s/chart`)

A new `agent-kernel.executionValidate` helper beside `agent-kernel.secretStoreValidate`
(`templates/_helpers.tpl:181`), included from the same place (`configmap-env.yaml:1`), so one
include carries every render-time check:

```
{{- define "agent-kernel.executionValidate" -}}
{{- if hasKey .Values.execution "messageType" }}
{{- fail "execution.messageType was removed: the mode name carries it. Use execution.mode websocket_streaming / rest_streaming for chunks, websocket / rest for one whole reply" }}
{{- end }}
{{- $modes := list "rest" "rest_streaming" "rest_polling" "websocket" "websocket_streaming" "realtime" }}
{{- if not (has .Values.execution.mode $modes) }}
{{- fail (printf "execution.mode %q is not one of %s. rest_sync -> rest or rest_streaming; rest_async -> rest_polling; async -> websocket or websocket_streaming; stream was removed" .Values.execution.mode (join ", " $modes)) }}
{{- end }}
{{- end }}
```

- `hasKey` rather than `with`: `messageType: null` must fail too, since an unknown values key is
  otherwise ignored in silence.
- `values.yaml` drops the `messageType` comment lines and sets `mode: rest`; the comment above it
  lists the six names.
- `configmap-env.yaml:16-18` loses the `AK_EXECUTION__MESSAGE_TYPE` block.

### 7. Behavioural changes

Numbered and exhaustive. All intentional; this is a breaking change.

1. `execution.mode: rest_sync | rest_async | async` fails at load. Was: accepted.
   Justification: a bare `rest_sync` is ambiguous between `rest` and `rest_streaming`.
2. `execution.message_type` in YAML fails at load. Was: honoured.
3. `AK_EXECUTION__MESSAGE_TYPE` fails at load. Was: honoured.
4. `ReplyMessageType` and `_ExecutionConfig.resolved_message_type` no longer exist. Was: importable
   (`ReplyMessageType` from `agentkernel.core.model` only, never re-exported).
5. `_ExecutionConfig.STREAM_MIGRATION_MESSAGE` is replaced by `REMOVED_MODES` and
   `MESSAGE_TYPE_REMOVED_MESSAGE`.
6. `terraform plan` rejects every old `execution_mode`, and `message_type` is an undeclared
   variable (a warning, not an error — the mode validation is what carries the migration).
7. Lambda + `rest_streaming` fails at `terraform plan`. Was: `plan` passed, the Lambda raised at
   init. This is the acceptance criterion that moves a failure left.
8. ECS injects `AK_EXECUTION__MODE` in every mode. Was: WebSocket and realtime only. An ECS REST
   deployment whose `config.yaml` and tfvars disagreed on the mode previously ran on the
   `config.yaml` value and now runs on the tfvars value.
9. `helm template` fails on an unknown `execution.mode` and on any `execution.messageType`. Was:
   rendered, pods failed at start (mode) or the key was ignored (messageType).
10. `LambdaWebhookGuard` raises one error for a streaming mode instead of two possible errors.
    Same inputs refused.

**Non-changes** — verified, not assumed:

- `is_websocket`, `is_delta`, `is_sse` keep their names, signatures and truth values for every
  configuration that remains expressible.
- `StreamChunk`, `QueueMessage` and every message attribute are untouched; the mode is not
  serialized, so nothing in flight or stored needs migrating.
- No queue, response-store, session or identity configuration changes.
- Azure's Terraform declares neither variable and is not touched.
- `docs/versioned_docs/version-0.10.1/` keeps the old names (a frozen release snapshot).

## Error handling

- **Removed setting present**: `AKConfigError` from the `before` validator, message naming the
  replacement. Raised at `AKConfig.get()`, i.e. process start, before any tier runs.
- **Unknown mode value** (a typo, not an old name): pydantic's own enum `ValidationError` listing
  the six valid values. Deliberately not intercepted — the enum message is already the right one.
- **Terraform**: `terraform plan` fails on the `validation` block with the replacement named.
- **Helm**: `helm template`/`install` fails on the `fail` with the replacement named.
- **Missing optional dependency**: not applicable; nothing optional is involved.

## Testing

### Rewritten

- **`tests/test_config.py`, `TestExecutionMessageType` (line 572)** → `TestExecutionMode`:
  - the 8-pair matrix and `_REJECTED_PAIRS` go; the six names are valid and nothing else is
  - `test_resolved_message_type_default` is deleted with the property
  - `test_predicates` parametrizes the three booleans over the six names
  - the `STREAM_MIGRATION_MESSAGE` assertions (lines 640-642) become one case per entry in
    `REMOVED_MODES`, asserting the message names the replacement, from YAML **and** from
    `AK_EXECUTION__MODE`
  - new: `message_type` in YAML and `AK_EXECUTION__MESSAGE_TYPE` each raise
    `MESSAGE_TYPE_REMOVED_MESSAGE` — the env case is the one that pins the `before`-validator
    behaviour the whole removal rests on
  - new: a typo'd mode raises pydantic's enum error naming the six values
- **`tests/test_lambda_router.py`**: the "refuses `rest_sync` + `delta` at init" cases become
  `rest_streaming`, with and without queues.
- **`tests/test_lambda_webhook_host.py:305-325`**: the mode guard cases take the new names; the
  `message_type`-only rejection case (line 315-316) becomes a `rest_streaming` mode rejection,
  since the two checks merged.

### Mechanically updated

**45 `_ExecutionConfig(...)` constructions across 26 test files**, 31 of which pass `message_type`.
Each collapses to one `mode=`:

| Today | After |
|---|---|
| `mode=ASYNC, message_type="delta"` | `mode=WEBSOCKET_STREAMING` |
| `mode=ASYNC` (or `message_type="complete"`) | `mode=WEBSOCKET` |
| `mode=REST_SYNC, message_type="delta"` | `mode=REST_STREAMING` |
| `mode=REST_SYNC` / unset | `mode=REST` / unset |
| `mode=REST_ASYNC` | `mode=REST_POLLING` |
| `mode=REALTIME` | unchanged |

Files: `test_gcp_cloudrun.py`, `test_pipeline_io_handler.py`, `test_ecs_trace_stages.py`,
`test_api_http.py`, `test_pipeline_response_handler.py`, `test_lambda_router.py`,
`test_deployment_identity.py`, `test_rest_handler_poll.py`, `test_pipeline_agent_runner.py`,
`test_a2ui_hook.py`, `test_ecs_websocket_routes.py`, `test_ecs_shared_pipeline.py`,
`test_akresponsehandler.py`, `test_pipeline_ws.py`, `test_realtime_hooks.py`,
`test_realtime_pool.py`, `test_serverless_trace_stages.py`, `test_pipeline_protocol_routing.py`,
`test_api_multipart_fields.py`, `test_config.py`, `test_ws_lambda_stream.py`,
`test_identity_credentials.py`, `test_trace_realtime.py`, `test_thread_integration.py`,
`test_serverless_status_propagation.py`, `test_serverless_integration_delivery.py`.

**`AK_EXECUTION__MODE` / `AK_EXECUTION__MESSAGE_TYPE` monkeypatches** in
`test_pipeline_io_handler.py`, `test_thread_pipeline_recording.py`,
`test_protocol_pipeline_roundtrip.py`, `test_lambda_webhook_host.py`,
`test_pipeline_request_handler.py`, `test_ecs_shared_pipeline.py`: the `setenv` of
`AK_EXECUTION__MESSAGE_TYPE` goes, the `setenv` of `AK_EXECUTION__MODE` takes the new name. The
`delenv(..., raising=False)` calls in `test_api_http.py` and `test_chat_internal_fields.py` stay —
they clear a variable that must now be absent.

**Parametrized `(mode, message_type)` pairs** in `test_thread_pipeline_recording.py:102-108`,
`test_protocol_pipeline_roundtrip.py:140-142` and `test_pipeline_request_handler.py:90-96` become
single-value `mode` parametrizations.

### Riskiest consumer

The ECS Terraform change (behavioural change 8) has no Python test. It is covered by the two
`terraform validate`/`plan` checks in the iteration that makes it, and by
`examples/aws-containerized/openai-sse-queue-mode` in the weekly integration matrix — whose
`config.yaml` declares the mode itself, so the test exercises agreement between the two sources
rather than the Terraform injection alone. Called out here so a reviewer knows it rests on the
example run, not on a unit test.

### CI

`.github/workflows/chart-test.yaml:78-83` renders the chart with
`--set execution.mode=async --set execution.messageType=delta` and asserts
`AK_EXECUTION__MESSAGE_TYPE: "delta"` in the output. It becomes
`--set execution.mode=websocket_streaming`, asserting `AK_EXECUTION__MODE: "websocket_streaming"`.
Without this the chart job fails on the first run.

### Running

```bash
cd ak-py && uv run pytest
cd ak-deployment/ak-aws/containerized && terraform validate
helm template smoke ak-deployment/ak-k8s/chart --set execution.mode=websocket_streaming
```
