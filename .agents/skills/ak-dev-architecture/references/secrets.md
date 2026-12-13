# Secret Resolution (`ak-py/src/agentkernel/secret/`)

Reference file of `ak-dev-architecture`. Its `SKILL.md` says when to read this file.

Resolves an environment-variable-style key (`^[A-Z][A-Z0-9_]*$`, the names SDKs already read) to a
secret value in a **fixed** order: process environment → process cache → configured provider. A set,
non-empty env var always wins (`""` is a miss, never cached, re-read every call). Always available,
no `enabled` flag: selecting a provider other than `env` is the only opt-in. Nothing in the package
ever writes `os.environ` — callers hand the value to the SDK explicitly
(`set_default_openai_key(SecretManager.current().get("OPENAI_API_KEY"))`).

**Every credential the framework reads itself goes through it (#858)** — not those an SDK reads from the
environment on its own (OpenAI guardrails, Langfuse/Logfire/OpenLLMetry sending, the evaluators' LiteLLM
judge), which `docs/docs/advanced/secrets.md` lists under "Environment only" — and `tests/test_secret_consumers.py`
enforces it two ways: an AST scan fails on any `os.environ`/`os.getenv` read under `src/agentkernel/`
(outside `secret/`) whose literal key looks like a credential (`KEY|TOKEN|SECRET|PASSWORD|...`) or whose key
is computed, short of a reviewed allow-list; and a table of consumers asserts the three behaviours each must
have (env wins without asking the provider, provider used when the env is unset, provider failure raises
`SecretError`). Two shapes:
- **Direct reads** keep their env name: `SecretManager.current().get("WALLED_API_KEY", default=None)` —
  Walled AI, Neo4j/Starburst passwords (Starburst's no longer at import time), the E2B/Daytona
  `api_key_env` key, and the OpenAI realtime runner (`model_config["api_key"]` for the SDK's
  `RealtimeRunner.run`, off the loop; a configured `model_config` key wins, `None` keeps the SDK's own
  lookup). The ADK realtime runner stays environment-only: ADK builds its own Gemini client.
- **Secret-valued `AKConfig` fields** fall back only when empty, under the key their `*_key` field names, at
  the point of use: `config.access_token or SecretManager.current().get(config.access_token_key, default="")`.
  Slack (bot token and signing secret, passed to Bolt explicitly since `AsyncApp` would read only the env)
  and Gmail (client id/secret) follow the same shape.
  Never inside `AKConfig` or a validator — `SecretManager` is built from `AKConfig`, so that would recurse.
  Covered: whatsapp/messenger/instagram `verify_token`/`access_token`/`app_secret`, telegram
  `bot_token`/`webhook_secret`, teams `app_password`, livekit `api_key`/`api_secret`, attendee `api_key`/`webhook_secret`, and
  `websocket_api.push_auth_token` through `pipeline/ws/push.py::push_auth_token(config)` (one resolver for
  its four readers). A new secret field gets the same fallback and a row in the consumer table.

`tests/conftest.py` installs an env-only `SecretManager` per test (autouse), so consumers never build one
from a mocked `AKConfig`; tests of the manager itself reset it in their own fixture.

- **`SecretManager`** (`manager.py`): process-wide singleton (`current()`, `RLock` guards construction
  only, `reset()` for tests). Unlike `ScheduleManager.get()` it never returns `None`. `get(key,
  default=_UNSET)` raises `ValueError` on a malformed key, `SecretNotFoundError` on a miss without
  `default`, and propagates `SecretError` from the provider (never masked by `default`).
  `invalidate(key)` / `clear()` drop cache entries. Resolution takes no manager lock; the provider is
  called outside any lock.
- **`SecretProvider`** (`base.py`): the ABC — `get_secret(key) -> str | None` (`None` = miss;
  raise `SecretError` only on backend failure) plus a `create(_SecretConfig)` classmethod that
  receives the **whole** `secret` block (so `secret.prefix` is shared across backends). Providers own
  their addressing, never cache, never fall back, and must tolerate concurrent calls. `describe(key)`
  (non-abstract, no I/O) names where the backend looks — `SSM parameter /ak/<prefix>/<key>` — and
  `SecretManager.describe(key, field=None)` joins field → env var → that location into the "set ..."
  phrase `SecretNotFoundError` and every consumer's missing-credential error use (#858 follow-up), so a
  user on `aws_ssm` is told the exact parameter to create.
- **`SecretCache`** (`cache.py`): TTL'd dict of provider hits only; lock-free reads of immutable
  `(value, expires_at)` tuples, write lock for set/evict/clear. `cache_ttl: 0` disables it.
- **`SecretProviderFactory`** (`factory.py`): `get(config)` maps `env` / `kubernetes` / `aws_ssm`
  (the last behind `require_extra("aws", ...)`; `kubernetes` is stdlib-only and needs no extra) or a dotted path via `resolve_dotted(..., base=SecretProvider)`;
  anything else is `AKConfigError`.
- **Providers** (`providers/`): `EnvSecretProvider` (reads `os.environ` verbatim),
  `KubernetesSecretProvider` (Kubernetes Secrets mounted into the pod as files,
  `<mount_path>/<secret-name>/<KEY>`; stdlib only, exported from `agentkernel.secret`; lists the mount
  on every call, so rotation and new Secrets need no memo; the same key in two Secrets, a missing
  `mount_path`, a candidate whose realpath leaves `mount_path` (symlinks are followed, but never out of the
  mount) or any other `OSError` on the mount or a Secret directory → `SecretError`, empty file → miss; no I/O at construction; never calls the API
  server) and `AWSSMSecretProvider` (`GetParameter(WithDecryption=True)` on `/ak/{prefix}/{key.lower()}`;
  `ParameterNotFound` → `None`, other `ClientError`/`BotoCoreError` → `SecretError`; lazy boto3
  client; empty or nested prefix → `AKConfigError`). The provider is the only layer that transforms
  the key.
- **`testing.py`**: `SecretProviderContract` pytest suite (override the `provider` fixture and
  `seed`; `reads_environment` flag). Not re-exported from `agentkernel.secret` so the package stays
  pytest-free.

### Configuration (`_SecretConfig` in `config.py`)

```yaml
secret:
  prefix: myproduct-dev-agents  # deployment scope; required by aws_ssm, ignored by env and kubernetes
  provider:
    type: env                   # env | aws_ssm | kubernetes, or a dotted path to a SecretProvider
    kubernetes:
      mount_path: /var/run/secrets/agentkernel  # read only by the kubernetes provider
  cache_ttl: 300                # seconds; 0 disables caching (rotation-pickup window)
```

Terraform side (`ak-deployment/ak-aws/{serverless,containerized}/`): `ssm_enabled` (default `false`,
`count`-gated) grants `ssm:GetParameter` only, on
`arn:aws:ssm:<region>:<account>:parameter/ak/<prefix>/*`, and injects `AK_SECRET__PREFIX = var.prefix`,
to every tier that resolves framework credentials: the request handler Lambda (serverless) / REST service
(containerized) always — in queue mode it still verifies messaging-integration webhooks, and the ECS REST
service also delivers their replies — plus, in queue mode, the agent runner and (serverless) the response
handler, which delivers integration replies (#858 widened this from "the agent tier only"). The WS
connection handler never gets it. Terraform never sets
`secret.provider.type` (the app's `config.yaml` does, like `thread.type`) and never creates the
parameters — not even placeholders: an `aws_ssm_parameter` refreshes the decrypted value into state
whatever `ignore_changes` says, and a placeholder value is a real-looking credential the adapters would
cache for the life of the process. The weekly CI seeds the parameters before the deploy
(`run_single_test.py --action seed-secrets`) and deletes them after a successful destroy
(`--action delete-secrets`). To add a provider, use the `ak-dev-new-secret-provider` skill.
