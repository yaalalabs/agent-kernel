---
sidebar_position: 7
---

# Configuration

Configure Open Agent Kernel via environment variables or configuration files. This sub module class 'AKConfig' is exported as 'Config'. Its unlikely that you will directly use this class in your code (i.e. need for Advanced usage).

:::tip
For detailed information about session and memory management configuration, see:
- [Choosing a Memory Backend](./memory-backends.md) - Beginner comparison and recommended setup
- [Session Management](/docs/core-concepts/session) - Session configuration and storage backends
- [Memory Management](/docs/architecture/memory-management) - Advanced memory features and caching
:::

## Configuration File

OAK supports YAML and JSON configuration files. By default, it looks for `config.yaml` in the current working directory.

:::note
Test harness configuration (comparison mode, evaluator, llm models) is **not** part of `config.yaml`. It lives in a separate `test-config.yaml` file that is only loaded when running tests; see the [Test Configuration](#test-configuration) section below and [Testing](/docs/testing/overview). A legacy `test:` section in `config.yaml` is ignored.
:::

### Basic Configuration File

Create `config.yaml`:

```yaml
# Core settings
library_version: "0.1.0"

# Session management
session:
  type: redis  # 'in_memory', 'redis', 'valkey', 'dynamodb', 'cosmosdb', or 'firestore'
  redis:
    url: redis://localhost:6379
    ttl: 604800  # 7 days in seconds
    prefix: "ak:sessions:"
  valkey:  # Used when type is 'valkey' (requires the agentkernel[valkey] extra)
    url: valkey://localhost:6379  # use valkeys:// for SSL
    ttl: 604800  # 7 days in seconds
    prefix: "ak:sessions:"
  dynamodb:
    table_name: agent-kernel-sessions
    ttl: 604800  # 7 days in seconds

# API server
api:
  host: 0.0.0.0
  port: 8000
  custom_router_prefix: /custom
  max_file_size: 10485760  # Maximum file size in bytes (default: 10 MB) that can be sent as attachments
  enabled_routes:
    agents: true

# Agent-to-Agent communication
# Every agent is served unless its descriptor's surfaces leave a2a out (see the registry block below).
a2a:
  enabled: true
  url: http://localhost:8000/a2a
  task_store_type: redis

# Model Context Protocol
# The MCP server is always mounted at /mcp on the main API server.
# Full endpoint: http://{api.host}:{api.port}/mcp - use api.port to change the port.
mcp:
  enabled: true
  expose_agents: true  # Every agent becomes a tool unless its descriptor's surfaces leave mcp out
  url: "http://localhost:8000/mcp"  # Public URL of the endpoint, named by the OAuth resource metadata (default: http://localhost:8000/mcp)
  stateless_http: false  # Serve older (2025-11-25) MCP clients statelessly; 2026-07-28 clients always are (default: false)

# WebSocket API configuration (for AWS serverless deployments)
websocket_api:
  connection_table:
    table_name: "websocket-connections"
    ttl: 3600  # Connection TTL in seconds for automatic cleanup
  chat_route: "chat"  # Default route for chat messages

# Execution configuration (for AWS serverless and containerized deployments)
execution:
  mode: rest  # rest | rest_streaming | rest_polling | websocket | websocket_streaming | realtime. Unset runs as rest
  queues:
    type: sqs  # Queue transport: in_memory | sqs | kafka | nats | pubsub | servicebus, or a dotted path to a QueueTransport subclass. Mandatory whenever this block is declared
    input:
      url: "https://sqs.us-east-1.amazonaws.com/123456789012/agent-input"  # Input SQS queue URL
      max_receive_count: 3  # Maximum number of times a message can be received from input queue before being treated as permanently failed
      no_of_consumers: 5  # Containerized deployments only - consumer threads polling the input queue (ignored by serverless)
    output:
      url: "https://sqs.us-east-1.amazonaws.com/123456789012/agent-output"  # Output SQS queue URL
      max_receive_count: 3  # Maximum number of times a message can be received from output queue before being treated as permanently failed
      no_of_consumers: 2  # Containerized deployments only - consumer threads polling the output queue (default: 2, ignored by serverless)
    # pubsub:  # Google Cloud Pub/Sub (type: pubsub, `pubsub` extra). The GCP modules inject these as AK_EXECUTION__QUEUES__PUBSUB__*
    #   project_id: my-project  # Unset uses the Application Default Credentials project
    #   input_topic: agent-input  # Topic carrying chat requests
    #   input_subscription: agent-input  # Subscription the agent runner pulls (ordering enabled)
    #   output_topic: agent-output  # Topic carrying agent replies
    #   output_subscription: agent-output  # Subscription the response handler pulls (ordering enabled)
    #   dlq_suffix: "-dlq"  # Dead-letter topic suffix: permanently failed messages are copied there
    #   ack_wait: 300  # Seconds a pulled message stays leased before redelivery: exceed your longest turn
    #   request_timeout: 10  # Seconds to wait for a Pub/Sub call
    #   auto_provision: false  # Create missing topics/subscriptions at startup (emulator and dev only)
  response_store:
    type: redis  # Response store type: redis, valkey, or dynamodb (required for rest and rest_polling modes)
    retry_count: 5  # Number of retry attempts for response store reads
    delay: 5  # Delay in seconds between response store reads retry attempts
    redis:
      url: "redis://localhost:6379"  # Redis connection URL for response storage
      prefix: "ak:responses:"  # Key prefix for Redis response storage
      ttl: 604800  # Redis saved value TTL in seconds
    valkey:  # Used when type is 'valkey' (requires the agentkernel[valkey] extra)
      url: "valkey://localhost:6379"  # Valkey connection URL for response storage
      prefix: "ak:responses:"  # Key prefix for Valkey response storage
      ttl: 604800  # Valkey saved value TTL in seconds
    dynamodb:
      table_name: "agent-responses"  # DynamoDB table name for response storage
      ttl: 604800  # DynamoDB item TTL in seconds (0 disables)

# Multimodal attachment support (optional, see /docs/advanced/multimodal)
multimodal:
  enabled: true
  storage_type: in_memory  # in_memory | redis | dynamodb | session_cache
  max_attachments: 20
  description_max_length: 200
  description_model: gpt-6-luna  # Vision LLM for brief attachment descriptions
  analysis_model: gpt-6-luna  # Vision LLM for the analyze_attachments tool
  redis:
    url: "redis://localhost:6379"
    ttl: 604800
    prefix: "ak:attachments:"
  dynamodb:
    table_name: "ak-attachments"
    ttl: 604800

# Conversation threads (optional - feature is enabled by the presence of this block;
# the thread routes serve authenticated callers only, so an identity block is needed too.
# See /docs/advanced/threads)
thread:
  type: in_memory  # in_memory | redis | valkey | dynamodb | firestore | cosmosdb
  naming:
    model: gpt-6-luna  # LLM used to auto-name threads (requires the thread extra)
    max_length: 80
  redis:
    url: "redis://localhost:6379"
    ttl: 2592000
    prefix: "ak:thread:"
  valkey:
    url: "valkey://localhost:6379"
    ttl: 2592000
    prefix: "ak:thread:"
  dynamodb:
    table_name: "ak-agent-threads"
    ttl: 0

# Deferred and recurring chats (optional - feature is enabled by the presence of this block.
# A bare `schedule:` block works as-is: local provider, in_memory store.
# See /docs/advanced/scheduling)
schedule:
  provider:
    type: local  # local | eventbridge, or a dotted path to a ScheduleProvider subclass
    eventbridge:  # required when provider.type is eventbridge - all three are supplied by the AWS Terraform modules
      group_name: "ak-agent-schedules"
      role_arn: "arn:aws:iam::123456789012:role/ak-scheduler-execution"
      queue_arn: "arn:aws:sqs:us-east-1:123456789012:agent-input"
  store:
    type: in_memory  # in_memory | redis | valkey | dynamodb, or a dotted path to a ScheduleStore subclass
    redis:
      url: "redis://localhost:6379"
      ttl: 0  # 0 disables expiry - scheduled tasks carry no default TTL
      prefix: "ak:schedule:"
    valkey:
      url: "valkey://localhost:6379"
      ttl: 0
      prefix: "ak:schedule:"
    dynamodb:
      table_name: "ak-agent-schedules"  # partition key 'task_id' (S), no sort key, TTL on 'expiry_time'
      ttl: 0
  agents: []  # Agents the schedule tools attach to; omit for all agents

# Open Knowledge Format knowledge bases (optional - the capability is enabled by the presence
# of this block. Each database must name at least one agent, and each named agent is given the
# matching tools and instructions automatically. See /docs/advanced/knowledge-bases)
okf:
  databases:
    warehouse:  # the key is what agents pass as the `backend` argument to the KB tools
      type: local  # local | s3, or a dotted path to a DocumentStore subclass
      uri: ./bundle  # a filesystem path, an s3://bucket/prefix, or your store's own location
      description: "Analytics warehouse concepts, one per table."  # surfaced to the agent
      refresh_seconds: 300  # how stale the manifest may get before a re-walk; null disables it
      consumer: [Support_Agent]  # read access
      producer: [Ingest_Agent]   # read and write; instructed to add new knowledge
      curator: [Steward_Agent]   # read and write; instructed to maintain existing knowledge

# Secret resolution (always available - the default env provider costs nothing, so there is no
# enabled flag. A set, non-empty environment variable named by the key always wins.
# See /docs/advanced/secrets)
secret:
  prefix: ""  # Deployment scope; required by aws_ssm (injected as AK_SECRET__PREFIX by the AWS Terraform modules), ignored by env and kubernetes
  provider:
    type: env  # env | aws_ssm | kubernetes, or a dotted path to a SecretProvider subclass
    kubernetes:
      mount_path: /var/run/secrets/agentkernel  # Directory the Kubernetes Secrets are mounted under; read only by the kubernetes provider
  cache_ttl: 300  # Seconds a provider hit is served from the process cache; 0 disables caching

# Identity (optional - without this block every request is the anonymous principal and an
# Authorization header is ignored; with it, a credential that is present must validate. The thread,
# schedule and AG-UI handlers refuse to construct without it. See /docs/advanced/identity-and-access)
identity:
  provider:
    type: static  # static | oidc | cognito | entra | firebase, or a dotted path to an IdentityProvider subclass
    # oidc serves any OpenID Connect issuer; Auth0, Keycloak and Okta are configurations of it. oidc, cognito,
    # entra and firebase need the auth extra (agentkernel[auth]); static needs nothing extra.
    issuer: "https://<tenant>.<region>.auth0.com/"  # required by oidc (Auth0 issues it with the trailing slash); derived by cognito, entra and firebase
    audience: "<api-identifier>"  # required by oidc: the audience a token must carry
    jwks_uri: null  # discovered from the issuer when omitted
    algorithms: [RS256, ES256]  # allowed signing algorithms; an empty list, none, an unknown name or a symmetric one fails at startup
    leeway: 30  # seconds of clock skew tolerated on exp and nbf
    required_claims: []  # claims a token must carry beyond the standard set
    claims:
      subject: sub  # claim path of the subject; dotted segments reach into a nested claim
      groups: groups  # claim path of the group list, e.g. realm_access.roles (Keycloak) or https://<namespace>/roles (Auth0)
    cognito:  # required when type is cognito
      region: eu-west-1
      user_pool_id: eu-west-1_XXXXXXXXX
      token_use: access  # access | id; any other value is a startup error
    entra:  # required when type is entra
      tenant_id: "<tenant-id>"
    firebase:  # required when type is firebase
      project_id: "<project-id>"
    static:  # required when type is static: credential secret key -> principal; at least one entry
      principals:
        ALICE_TOKEN:  # names a secret resolved through the secret capability (the environment wins); the value is never in the file
          subject: alice
          kind: user  # user | agent | service
          groups: [ops]
          roles: []  # roles the provider issues directly; a role_mapper replaces them
          claims: {}
  role_mapper:  # optional - derives Principal.roles from the provider's facts, replacing a static entry's roles
    type: mapping  # mapping, or a dotted path to a RoleMapper subclass (its own settings arrive in model_extra)
    pass_through: null  # a claim path whose string or list value becomes roles as it is
    mapping:  # group name, or a value of a claim listed in claims -> the roles it grants
      ops: [admin]
    claims: []  # claim paths whose string or list values are also looked up in mapping; only groups by default,
                # since a user sets many of their own claims (a display name, a username, an email)
  credentials:  # optional - keeps each request's credential, encrypted, so a tool can get a token for a downstream service
    encryption_key: AK_CREDENTIAL_KEY  # secret key name of a base64url-encoded 32-byte key; required by every store but in_memory
    inbound_ttl: 300  # seconds a request's credential is kept, at most
    store:
      type: in_memory  # in_memory | redis | valkey | dynamodb, or a dotted path to a CredentialStore subclass
      redis: {url: "redis://localhost:6379", prefix: "ak:cred:"}  # no ttl: each credential expires with its token
      dynamodb: {table_name: ak-credentials}  # partition key credential_key (S), TTL on expiry_time
    exchangers:  # one per downstream audience
      - audience: https://api.example.com
        type: passthrough  # forwards the inbound token unchanged (development only) | rfc8693 | a dotted path to a TokenExchanger
        scopes: []
      - audience: orders-api
        type: rfc8693  # OAuth 2.0 Token Exchange at a token endpoint, made as the run's agent (the auth extra)
        scopes: [orders.read]  # asked for when a tool names none
        rfc8693:  # required when type is rfc8693, refused under any other type
          token_endpoint: https://idp.example/realms/corp/protocol/openid-connect/token
          client_id: oak-agents  # the default client, for an agent that declares none (registry.agents.<id>.identity)
          client_secret_key: OAK_AGENTS_CLIENT_SECRET  # secret key name of that client's secret; set with client_id, or not at all
          client_auth: basic  # basic | post
          subject_token_type: urn:ietf:params:oauth:token-type:access_token  # what the inbound credential is
          requested_token_type: null  # omitted, the authorization server's default (an access token)
          timeout: 10  # seconds to wait for one exchange

# Authorization (optional - presence enables it. Without this block nothing is restricted. With it a caller
# runs only the agents a grant gives it a level on, and sees only the agents it may see. See "Authorization" below)
authorization:
  type: static  # static | casbin | openfga | authzen, or a dotted path to an Authorizer subclass (its own settings arrive in model_extra)
  static:  # required when type is static
    grants:  # who holds which level on which agents; with none, every agent is denied to every principal
      - subjects: [group:ops]  # '*' | authenticated | user:<subject> | group:<name> | role:<name> | provider:<name>
        agents: [support-triage]  # an agent id | '*' | tag:<name>
        level: write  # read | write | admin; a principal holds the highest level its grants give
      - subjects: [provider:messaging:slack]  # a name ending in ':' matches by prefix (provider:messaging:)
        agents: ["tag:help"]
        level: read
    tools:  # per agent: which tools each level is offered. Published for each run, applied to the
            # listings, and enforced by every framework adapter's tool gate (see "Authorization" below)
      - agent: support-triage
        tiers: {refund_order: admin}  # tool -> the lowest level offered it; unlisted tools are read
        allow: null  # when set, the only tools the agent offers
        deny: [purge_queue]  # never offered; wins over allow
  casbin:  # required when type is casbin (the casbin extra): the grants are rules in a Casbin policy file
    policy: policy.csv  # read once at startup; a relative path is read from the working directory
    model: null  # a Casbin model of your own; omitted, the packaged one (p, <subject>, <resource>, <level>)
    tools: []  # the tool policy, as under static
    mapping: {}  # the names the policy uses, where they are not OAK's own; the keys are listed under authzen
  openfga:  # required when type is openfga (the openfga extra): the grants are tuples in an OpenFGA store
    api_url: http://openfga:8080
    store_id: 01HVMMBCMGZNT3SED4Z17ECXCA
    authorization_model_id: null  # omitted, the store's latest model
    api_token_key: null  # secret key name of the API token; omitted, no token is sent
    timeout: 5  # seconds to wait for one request; more than 0.1. A request is not retried
    membership_relation: member  # the relation between a caller and its groups, roles and provider
    tools: []
    mapping: {}  # as under authzen, with two defaults of its own: subject.everyone null, subject.authenticated access:authenticated
  authzen:  # required when type is authzen (the auth extra): any decision point that speaks the OpenID Authorization API 1.0
    pdp_url: https://pdp.internal  # the decision point's base address
    token_key: null  # secret key name of the bearer token; omitted, none is sent
    timeout: 5  # seconds to wait for one request
    batch_size: 50  # the most evaluations one request carries
    subject_properties:  # the property each fact about the caller is sent as; null leaves one out
      subjects: subjects
      groups: groups
      roles: roles
      provider: provider
      namespace: namespace
      anonymous: anonymous
    tools: []
    mapping:  # the names an existing policy uses; every key is optional, and the defaults are shown
      subject:  # null for a form the policy does not have
        everyone: "*"
        authenticated: authenticated
        user: "user:{subject}"  # placeholders: {subject}, {namespace}, {provider}
        group: "group:{name}"
        role: "role:{name}"
        provider: "provider:{name}"
      resource:
        agent: "agent:{id}"
        tag: "tag:{name}"  # null when the policy holds nothing about tags
      levels: {read: read, write: write, admin: admin}
      tool: null  # set, the engine decides each tool call and tools must be empty:
                  # {resource: "tool:{agent}/{tool}", action: call, names: {}}

# Agent registry (optional - without this block agent descriptors live in the memory of the process that
# loads the agents, and an agent is on every surface unless its code narrows them with Module.describe.
# See "Agent Registry" below)
registry:
  type: in_memory  # in_memory | redis | valkey | dynamodb, or a dotted path to an AgentRegistry subclass
  redis:  # required when type is redis; descriptors do not expire, so a ttl here is refused at startup
    url: redis://localhost:6379
    prefix: "ak:registry:"
  valkey:  # required when type is valkey
    url: valkey://localhost:6379
    prefix: "ak:registry:"
  dynamodb:  # required when type is dynamodb; partition key agent_id (S), no sort key
    table_name: ak-agent-registry
  agents:  # catalog fields set per agent id, over what the agent's code declares
    support-triage:
      description: Triage support tickets  # catalog text: the A2A card and the MCP tool carry it
      version: "1.2.0"  # quoted: YAML reads 1.2 or 2 as a number, which is refused
      owner: cx-platform
      tags: [support]
      visibility: internal  # private | internal | public; who may see the agent once an authorization block exists (see below)
      surfaces: [rest, agui]  # rest | a2a | mcp | agui; [] = none; omitted = what the code declared (every surface by default)
      identity:  # how the agent identifies itself: the client an rfc8693 token exchange is made as
        client_id: support-triage-agent
        client_secret_key: SUPPORT_TRIAGE_CLIENT_SECRET  # secret key name, never the secret itself

# Messaging platform integrations
slack:
  agent: ""  # Default agent for Slack
  agent_acknowledgement: ""  # Acknowledgement message
  bot_token: ""  # Bot token
  bot_token_key: "SLACK_BOT_TOKEN"  # Secret key used when bot_token is empty
  signing_secret: ""  # Signing secret for request verification
  signing_secret_key: "SLACK_SIGNING_SECRET"  # Secret key used when signing_secret is empty

whatsapp:
  agent: ""  # Default agent for WhatsApp
  agent_acknowledgement: ""  # Acknowledgement message
  verify_token: ""  # Webhook verify token
  verify_token_key: "AK_WHATSAPP__VERIFY_TOKEN"  # Secret key used when verify_token is empty
  access_token: ""  # Business API access token
  access_token_key: "AK_WHATSAPP__ACCESS_TOKEN"  # Secret key used when access_token is empty
  app_secret: ""  # App secret for signature verification
  app_secret_key: "AK_WHATSAPP__APP_SECRET"  # Secret key used when app_secret is empty
  phone_number_id: ""  # Business phone number ID
  api_version: "v24.0"  # API version

messenger:
  agent: ""  # Default agent for Facebook Messenger
  verify_token: ""  # Webhook verify token
  verify_token_key: "AK_MESSENGER__VERIFY_TOKEN"  # Secret key used when verify_token is empty
  access_token: ""  # Page access token
  access_token_key: "AK_MESSENGER__ACCESS_TOKEN"  # Secret key used when access_token is empty
  app_secret: ""  # App secret for signature verification
  app_secret_key: "AK_MESSENGER__APP_SECRET"  # Secret key used when app_secret is empty
  api_version: "v24.0"  # Graph API version

instagram:
  agent: ""  # Default agent for Instagram
  verify_token: ""  # Webhook verify token
  verify_token_key: "AK_INSTAGRAM__VERIFY_TOKEN"  # Secret key used when verify_token is empty
  access_token: ""  # Business access token
  access_token_key: "AK_INSTAGRAM__ACCESS_TOKEN"  # Secret key used when access_token is empty
  app_secret: ""  # App secret for signature verification
  app_secret_key: "AK_INSTAGRAM__APP_SECRET"  # Secret key used when app_secret is empty
  instagram_account_id: ""  # Business Account ID (IGSID)
  api_version: "v21.0"  # Graph API version

telegram:
  agent: ""  # Default agent for Telegram
  bot_token: ""  # Bot token from BotFather
  bot_token_key: "AK_TELEGRAM__BOT_TOKEN"  # Secret key used when bot_token is empty
  webhook_secret: ""  # Optional webhook security token
  webhook_secret_key: "AK_TELEGRAM__WEBHOOK_SECRET"  # Secret key used when webhook_secret is empty
  api_version: "bot"  # Bot API version prefix

teams:
  agent: ""  # Default agent for Microsoft Teams
  agent_acknowledgement: ""  # Message sent when a Teams message is received
  app_id: ""  # Azure Bot / Entra ID application (client) ID
  app_password: ""  # Azure Bot / Entra ID application client secret
  app_password_key: "AK_TEAMS__APP_PASSWORD"  # Secret key used when app_password is empty
  tenant_id: ""  # Bot app registration's own tenant; empty for a multi-tenant bot

# A2UI labelling (optional - off unless `enabled` is true)
# Labels a JSON reply as A2UI so a client receives the document as an object with its format
# named, instead of a JSON string. See /docs/advanced/a2ui
a2ui:
  enabled: true
  agents:
    - expenses  # omit for every agent

# Guardrails configuration
guardrail:
  input:
    enabled: false  # Enable input guardrails
    type: openai  # Guardrail provider: openai, bedrock, or walledai
    pii: true  # Enable PII redaction/unmasking (WalledAI only)
    # OpenAI-specific fields:
    config_path: ""  # Path to guardrail configuration JSON file (OpenAI only)
    # Bedrock-specific fields:
    id: ""  # AWS Bedrock guardrail ID (Bedrock only)
    version: "DRAFT"  # AWS Bedrock guardrail version (Bedrock only)
  output:
    enabled: false  # Enable output guardrails
    type: openai  # Guardrail provider: openai, bedrock, or walledai
    pii: true  # Enable PII redaction/unmasking (WalledAI only)
    # OpenAI-specific fields:
    config_path: ""  # Path to guardrail configuration JSON file (OpenAI only)
    # Bedrock-specific fields:
    id: ""  # AWS Bedrock guardrail ID (Bedrock only)
    version: "DRAFT"  # AWS Bedrock guardrail version (Bedrock only)

# Logging configuration (optional)
# If omitted, default loggers will not be overridden
logging:
  ak:
    level: WARNING  # Agent Kernel log level: TRACE, DEBUG, INFO, WARNING, ERROR, CRITICAL
  system:
    level: WARNING  # System/root logger level: TRACE, DEBUG, INFO, WARNING, ERROR, CRITICAL
```
> Logging is auto-configured when the configuration is first loaded, i.e., at the first `Config.get()` call, which every application entry point performs during startup. Merely importing the library does not read `config.yaml` or change logging. Once configuration loads, OAK may configure the OAK logger and the system/root logger and may add or change handlers/formatters.
> Use `logging.ak.level` to control OAK's own logger verbosity, and `logging.system.level` only if you want OAK to affect the process-wide/root logger. If you do **not** want OAK to modify application-wide logging, avoid enabling root/system logger.
> Every line OAK's formatter writes starts with a UTC timestamp at millisecond precision, e.g. `2026-10-21T08:15:12.345Z`.
> `TRACE` sits below `DEBUG` and adds one line per request-path stage (`REQUEST_HANDLER_START`, `INPUT_ENQUEUED`, `AGENT_RECEIVED`, `AGENT_START`, `AGENT_FIRST_CHUNK`, `AGENT_DONE`, `OUTPUT_ENQUEUED`, `OUTPUT_RECEIVED`, `RESPONSE_DELIVERED`, and `RESPONSE_POLL_START` / `RESPONSE_FOUND` for synchronous REST), for benchmarking where a request spends its time:
> `2026-10-21T08:15:12.345Z - ak.pipeline.agent_runner - TRACE - [AGENT_DONE] request_id=<id>`
> Each stage is written once per request. In a streaming mode, `AGENT_FIRST_CHUNK` marks the first chunk, and `OUTPUT_RECEIVED` / `RESPONSE_DELIVERED` are written for the last chunk only.
> **Note:** the first stage, `REQUEST_HANDLER_START`, is written when OAK's request handler starts. Authentication (the identity dependency or an API Gateway authorizer) and request body parsing run before it and are not traced.
> `agentkernel.core.TraceLine.parse(line)` reads such a line back (timestamp, stage, request id, and an optional `message="..."` written before `request_id`) and returns `None` for any other line, so it also works on lines with a log-backend prefix such as CloudWatch's.

### JSON Configuration

Alternatively, use `config.json`:

```json
{
  "logging": {
    "ak": {
      "level": "WARNING"
    },
    "system": {
      "level": "WARNING"
    }
  },
  "session": {
    "type": "redis",
    "redis": {
      "url": "redis://localhost:6379",
      "ttl": 604800,
      "prefix": "ak:sessions:"
    },
    "valkey": {
      "url": "valkey://localhost:6379",
      "ttl": 604800,
      "prefix": "ak:sessions:"
    },
    "dynamodb": {
      "table_name": "agent-kernel-sessions",
      "ttl": 604800
    }
  },
  "api": {
    "host": "0.0.0.0",
    "port": 8000,
    "custom_router_prefix": "/custom",
    "max_file_size": 10485760,
    "enabled_routes": {
      "agents": true
    }
  },
  "a2a": {
    "enabled": true,
    "url": "http://localhost:8000/a2a",
    "task_store_type": "redis"
  },
  "mcp": {
    "enabled": true,
    "expose_agents": true,
    "url": "http://localhost:8000/mcp",
    "stateless_http": false
  },
  "websocket_api": {
    "connection_table": {
      "table_name": "websocket-connections",
      "ttl": 3600
    },
    "chat_route": "chat"
  },
  "execution": {
    "mode": "rest",
    "queues": {
      "type": "sqs",
      "input": {
        "url": "https://sqs.us-east-1.amazonaws.com/123456789012/agent-input",
        "max_receive_count": 3,
        "no_of_consumers": 5
      },
      "output": {
        "url": "https://sqs.us-east-1.amazonaws.com/123456789012/agent-output",
        "max_receive_count": 3,
        "no_of_consumers": 2
      }
    },
    "response_store": {
      "type": "redis",
      "retry_count": 5,
      "delay": 5,
      "redis": {
        "url": "redis://localhost:6379",
        "prefix": "ak:responses:",
        "ttl": 604800
      },
      "valkey": {
        "url": "valkey://localhost:6379",
        "prefix": "ak:responses:",
        "ttl": 604800
      },
      "dynamodb": {
        "table_name": "agent-responses",
        "ttl": 604800
      }
    }
  },
  "slack": {
    "agent": "",
    "agent_acknowledgement": ""
  },
  "whatsapp": {
    "agent": "",
    "agent_acknowledgement": "",
    "verify_token": "",
    "access_token": "",
    "app_secret": "",
    "phone_number_id": "",
    "api_version": "v24.0"
  },
  "messenger": {
    "agent": "",
    "verify_token": "",
    "access_token": "",
    "app_secret": "",
    "api_version": "v24.0"
  },
  "instagram": {
    "agent": "",
    "verify_token": "",
    "access_token": "",
    "app_secret": "",
    "instagram_account_id": "",
    "api_version": "v21.0"
  },
  "telegram": {
    "agent": "",
    "bot_token": "",
    "webhook_secret": "",
    "api_version": "bot"
  },
  "teams": {
    "agent": "",
    "agent_acknowledgement": "",
    "app_id": "",
    "app_password": "",
    "tenant_id": ""
  },
  "guardrail": {
    "input": {
      "enabled": false,
      "type": "openai",
      "model": "gpt-6-luna",
      "config_path": ""
    },
    "output": {
      "enabled": false,
      "type": "openai",
      "model": "gpt-6-luna",
      "config_path": ""
    }
  },
  "logging": {  // Optional - if omitted, default loggers will not be overridden
    "ak": {
      "level": "WARNING"
    },
    "system": {
      "level": "WARNING"
    }
  }
}
```

### Custom Configuration File Path

Override the default configuration file path:

```bash
export AK_CONFIG_PATH_OVERRIDE=custom-config.yaml
# or
export AK_CONFIG_PATH_OVERRIDE=conf/agent-kernel.json
```

## Environment Variables

All configuration parameters can be set using environment variables with the `AK_` prefix. Use double underscores ('__') to separate nested configuration levels.
A name can have single underscores ('_') in its body.

### Core Configuration

```bash
# Library version (auto-detected from package metadata)
export AK_LIBRARY_VERSION=0.1.0
```

### Session Storage

```bash
# Session storage type
export AK_SESSION__TYPE=redis  # Options: 'in_memory', 'redis', 'valkey', 'dynamodb', 'cosmosdb', 'firestore' (default: 'in_memory')

# Redis configuration
export AK_SESSION__REDIS__URL=redis://localhost:6379  # default: redis://localhost:6379
export AK_SESSION__REDIS__TTL=604800  # TTL in seconds (default: 604800 = 7 days)
export AK_SESSION__REDIS__PREFIX=ak:sessions:  # Key prefix (default: ak:sessions:)

# Valkey configuration (requires the agentkernel[valkey] extra)
export AK_SESSION__VALKEY__URL=valkey://localhost:6379  # default: valkey://localhost:6379 (use valkeys:// for SSL)
export AK_SESSION__VALKEY__TTL=604800  # TTL in seconds (default: 604800 = 7 days)
export AK_SESSION__VALKEY__PREFIX=ak:sessions:  # Key prefix (default: ak:sessions:)

# DynamoDB configuration (requires the agentkernel[aws] extra)
export AK_SESSION__DYNAMODB__TABLE_NAME=agent-kernel-sessions  # DynamoDB table name (required)
export AK_SESSION__DYNAMODB__TTL=604800  # TTL in seconds (default: 604800 = 7 days, 0 to disable)

# Cosmos DB configuration (requires the agentkernel[azure] extra)
export AK_SESSION__COSMOSDB__CONNECTION_STRING="DefaultEndpointsProtocol=https;AccountName=your-account;AccountKey=...;TableEndpoint=https://your-account.table.cosmos.azure.com:443/;"  # required
export AK_SESSION__COSMOSDB__TABLE_NAME=sessions  # Cosmos DB table name (required)
export AK_SESSION__COSMOSDB__TTL=604800  # TTL in seconds (default: 604800 = 7 days, 0 to disable)

# Firestore configuration (requires the agentkernel[gcp] extra)
export AK_SESSION__FIRESTORE__COLLECTION_NAME=ak_sessions  # default: ak_sessions
export AK_SESSION__FIRESTORE__PROJECT_ID=my-project  # optional; inferred from credentials
export AK_SESSION__FIRESTORE__TTL=604800  # TTL in seconds (default: 604800 = 7 days, 0 to disable)

# Optional process-local session cache (Redis, Valkey, DynamoDB, Cosmos DB, Firestore)
export AK_SESSION__CACHE__SIZE=256  # Number of sessions to cache; omit this var entirely to disable caching
```

:::note Valkey and the Redis-only surfaces
The session store (`session.type`) and the async response store
(`execution.response_store.type`) both support `valkey` as a first-class backend. The multimodal
attachment store (`multimodal.storage_type`) and the A2A task store (`a2a.task_store_type`) remain
Redis-only for now. Because Valkey is wire-compatible with the Redis protocol, you can still use a
Valkey server for those surfaces by pointing their existing `redis` config blocks at it with the
`redis://` scheme. First-class `valkey` support for those surfaces is tracked as a follow-up.
:::

### API Server

```bash
# API server configuration
export AK_API__HOST=0.0.0.0  # default: 0.0.0.0
export AK_API__PORT=8000  # default: 8000
export AK_API__MAX_FILE_SIZE=10485760  # Maximum file size in bytes (default: 10485760 = 10 MB)

# API route configuration
export AK_API__ENABLED_ROUTES__AGENTS=true  # Enable agent routes (default: true)
```

### Agent-to-Agent (A2A) Server

```bash
# Enable A2A functionality
export AK_A2A__ENABLED=true  # default: false
export AK_A2A__URL=http://localhost:8000/a2a  # default: http://localhost:8000/a2a
export AK_A2A__TASK_STORE_TYPE=redis  # Options: 'in_memory', 'redis' (default: 'in_memory')
```

Which agents A2A serves is set per agent, not here: see [Agent Registry](#agent-registry). `AK_A2A__AGENTS` was
removed, and setting it stops the application at startup.

### Model Context Protocol (MCP) Server

```bash
# Enable MCP functionality
export AK_MCP__ENABLED=true  # default: false
export AK_MCP__EXPOSE_AGENTS=true  # Expose agents as MCP tools (default: false)
export AK_MCP__URL=https://agents.example.com/mcp  # Public URL of the MCP endpoint (default: http://localhost:8000/mcp)
export AK_MCP__STATELESS_HTTP=false  # Run in stateless HTTP mode, no Mcp-Session-Id (default: false)
# Note: MCP is always served at /mcp on the main API server. Use AK_API__PORT to change the port.
```

Which agents become MCP tools is set per agent, not here: see [Agent Registry](#agent-registry). `AK_MCP__AGENTS` was
removed, and setting it stops the application at startup.

### Secret Resolution

See [Secret Resolution](../advanced/secrets.md) for the resolution order and providers.

```bash
export AK_SECRET__PROVIDER__TYPE=aws_ssm  # Options: 'env', 'aws_ssm', 'kubernetes', or a dotted path to a SecretProvider subclass (default: 'env')
export AK_SECRET__PROVIDER__KUBERNETES__MOUNT_PATH=/var/run/secrets/agentkernel  # Where the Kubernetes Secrets are mounted; kubernetes provider only (default: /var/run/secrets/agentkernel)
export AK_SECRET__PREFIX=myproduct-dev-agents  # Deployment scope; required by aws_ssm, ignored by env and kubernetes (default: '')
export AK_SECRET__CACHE_TTL=300  # Seconds a provider hit is cached; 0 disables caching (default: 300)
```

### Identity

See [Identity and access](../advanced/identity-and-access.md) for the providers and what each surface does with the principal.

```bash
export AK_IDENTITY__PROVIDER__TYPE=oidc  # Options: 'static', 'oidc', 'cognito', 'entra', 'firebase', or a dotted path to an IdentityProvider subclass
export AK_IDENTITY__PROVIDER__ISSUER=https://<tenant>.<region>.auth0.com/  # oidc only: the issuer URL (Auth0 issues it with the trailing slash)
export AK_IDENTITY__PROVIDER__AUDIENCE=<api-identifier>  # oidc only: the audience a token must carry
export AK_IDENTITY__PROVIDER__CLAIMS__GROUPS=https://<namespace>/roles  # claim path of the group list (default: groups)
export AK_IDENTITY__PROVIDER__COGNITO__REGION=eu-west-1  # cognito only
export AK_IDENTITY__PROVIDER__COGNITO__USER_POOL_ID=eu-west-1_XXXXXXXXX  # cognito only
export AK_IDENTITY__PROVIDER__ENTRA__TENANT_ID=<tenant-id>  # entra only
export AK_IDENTITY__PROVIDER__FIREBASE__PROJECT_ID=<project-id>  # firebase only
export AK_IDENTITY__CREDENTIALS__ENCRYPTION_KEY=AK_CREDENTIAL_KEY  # secret key name of the credential store's AES-GCM key
export AK_IDENTITY__CREDENTIALS__STORE__TYPE=redis  # in_memory (default) | redis | valkey | dynamodb
export AK_IDENTITY__CREDENTIALS__INBOUND_TTL=300  # seconds a request's credential is kept, at most
export AK_IDENTITY__CREDENTIALS__EXCHANGERS='[{"audience": "orders-api", "type": "rfc8693", "rfc8693": {"token_endpoint": "https://idp.example/token", "client_id": "oak-agents", "client_secret_key": "OAK_AGENTS_CLIENT_SECRET"}}]'  # JSON list, one exchanger per audience
```

- **Credentials.** `identity.credentials` keeps the credential of each authenticated request that can start a
  run, encrypted, for the run's tools, which ask for a token with `ToolContext.get().credentials.token_for(audience)`
  ([credentials for downstream calls](../advanced/identity-and-access.md#credentials-for-downstream-calls)).
  Every store but `in_memory` needs `encryption_key`, the store blocks take no `ttl`, an unknown key in the
  block stops the application, and an `in_memory` store is refused on a broker transport, on AWS Lambda (queued
  routes, WebSocket routes) and on the ECS WebSocket API.
- **Exchangers.** Each `exchangers` entry issues the tokens for one audience. `passthrough` forwards the
  caller's token unchanged and is for development. `rfc8693` exchanges it at an authorization server's token
  endpoint (OAuth 2.0 Token Exchange), as the client the run's agent declares under `registry.agents.<id>.identity`
  or, for an agent that declares none, the default client of its `rfc8693` block; it needs `agentkernel[auth]`.
  A dotted path names a `TokenExchanger` of your own
  ([token exchange](../advanced/identity-and-access.md#token-exchange-rfc8693)).

### Authorization

An `authorization` block decides which agents each principal may run and see. Without it nothing is restricted.
See [Authorization](../advanced/identity-and-access.md#authorization) for grants, levels, visibility, the policy
engines and what each surface answers.

```bash
export AK_AUTHORIZATION__TYPE=static  # Options: 'static', 'casbin', 'openfga', 'authzen', or a dotted path to an Authorizer subclass (default: 'static')
export AK_AUTHORIZATION__STATIC__GRANTS='[{"subjects": ["group:ops"], "agents": ["support-triage"], "level": "write"}]'  # JSON list of grants
export AK_AUTHORIZATION__STATIC__TOOLS='[{"agent": "support-triage", "deny": ["purge_queue"]}]'  # JSON list of per-agent tool policies
export AK_AUTHORIZATION__CASBIN__POLICY=/etc/agentkernel/policy.csv  # casbin only: the policy file
export AK_AUTHORIZATION__OPENFGA__API_URL=http://openfga:8080  # openfga only
export AK_AUTHORIZATION__OPENFGA__STORE_ID=01HVMMBCMGZNT3SED4Z17ECXCA  # openfga only
export AK_AUTHORIZATION__OPENFGA__API_TOKEN_KEY=OPENFGA_API_TOKEN  # openfga only: secret key name of the API token
export AK_AUTHORIZATION__AUTHZEN__PDP_URL=https://pdp.internal  # authzen only: the decision point's base address
export AK_AUTHORIZATION__AUTHZEN__TOKEN_KEY=PDP_TOKEN  # authzen only: secret key name of the bearer token
```

- **Grants.** Each grant gives its subjects a level (`read`, `write` or `admin`) on its agents, and a principal
  holds the highest level its grants give. The policy denies by default: an agent nobody is granted is run by
  nobody, a caller without a credential included, unless a grant names `*`.
- **Tool policy.** `tiers`, `allow` and `deny` decide which tools each level is offered. The decision is published
  for every run and narrows the tools and skills the catalog and A2A cards list. A call to a denied tool is
  not run on any supported framework (the OpenAI Agents SDK, Pydantic AI, Microsoft Agent Framework, the Claude Agent SDK, Google ADK, CrewAI, LangGraph and smolagents) or realtime call, and is answered with the reason,
  except on an OpenAI Agents SDK realtime call, which answers `Tool <name> not found`. On the OpenAI Agents SDK, Pydantic AI, the Claude Agent SDK and Microsoft Agent Framework the tool is also hidden from the model. Tools the provider runs are logged, not gated
  ([where a denied tool is stopped](../advanced/identity-and-access.md#where-a-denied-tool-is-stopped)).
- **Policy engines.** `static` keeps the grants in the block. `casbin` reads them from a Casbin policy file,
  `openfga` asks an OpenFGA store, and `authzen` asks any policy decision point that speaks the OpenID
  Authorization API 1.0 (Cerbos, for one). Each takes the same `tools` list as `static`, and a `mapping` that names
  the subjects, resources and levels of a policy that already exists, so the engine is asked in that policy's own
  names; with `mapping.tool` the engine decides each tool call as well. `casbin` and `openfga` have an extra of
  their own name and `authzen` needs `agentkernel[auth]`. An engine that cannot answer approves nothing: the
  request fails and the run does not start ([policy engines](../advanced/identity-and-access.md#policy-engines)).
- **Every process.** Put the same block in the configuration of the process that accepts requests and of the
  process that runs the agents: the first answers early and filters the listings, the second enforces every run.
  A policy engine must be within reach of both: the Casbin files in each image, the engine's address and token
  secret in each environment.
- **Startup checks.** An unusable grant or policy, a tool policy naming a tool its agent does not have, and an
  engine setting that cannot be used (a missing Casbin file, a policy line the model does not define, an address
  that is not `http` or `https`, an unknown `mapping` placeholder) stop the application. A grant that matches no
  agent or tag is logged as a warning.

### Agent Registry

Every agent has a **descriptor**: its id, name, version, description, tags, the tools it reports and the surfaces
it is served on. The agent registry keeps the descriptors, and the agent catalog (`GET /api/v1/agents`), A2A cards,
MCP agent tools and the AG-UI listing are all built from them.

```bash
export AK_REGISTRY__TYPE=redis  # Options: 'in_memory', 'redis', 'valkey', 'dynamodb', or a dotted path to an AgentRegistry subclass (default: 'in_memory')
export AK_REGISTRY__REDIS__URL=redis://localhost:6379  # redis only (the valkey block takes the same keys)
export AK_REGISTRY__REDIS__PREFIX=ak:registry:  # default: 'ak:registry:'
export AK_REGISTRY__DYNAMODB__TABLE_NAME=ak-agent-registry  # dynamodb only; partition key agent_id (S), no sort key
export AK_REGISTRY__AGENTS__BILLING__SURFACES='["rest"]'  # a per-agent field; the id arrives lowercased (see below)
```

- **Backend.** Without a `registry` block, or with `type: in_memory`, descriptors live in the process that loads the
  agents. A store-backed type (`redis`, `valkey`, `dynamodb`) shares them, so a process that only accepts requests
  (the IO process of a split deployment) can list agents that run in another process and serve them over the queue.
  It shares what is known about an agent, not the agent: a handler that runs agents in its own process still needs
  the agent loaded there. A store type needs its connection block; the same extras as the session store apply
  (`agentkernel[redis]`, `[valkey]`, `[aws]`). A key the `registry` block does not take is a startup error.
- **Descriptors do not expire.** A descriptor is written when its agent is loaded and never again while the process
  runs, so a `ttl` would remove running agents from every listing; one set under a store block is refused at
  startup. Nothing removes a descriptor when a process exits either. After a deployment that renames or removes an
  agent, delete its record from the store: on Redis or Valkey the key `<prefix>agent:<id>` and the member `<id>` of
  the set `<prefix>index:all`, on DynamoDB the item whose `agent_id` is the id.
- **Per-agent fields.** `registry.agents.<id>` sets `description`, `version`, `owner`, `tags`, `visibility`,
  `surfaces` and `identity` for one agent, over what the code declares. The same fields can be declared in code with
  `Module.describe(agent, description=..., surfaces=[...])`; where both set a field, the configuration wins, and
  a field left out here keeps what the code declared (inside `identity` too: naming only its `subject` keeps a
  `client_id` the code set). An unknown key under an agent is a startup error, so a misspelt `surfaces` cannot
  silently leave an agent exposed.
  Each process applies its own `registry.agents` block to what it reads from the registry, so a restriction set in
  the configuration of the process that serves a surface holds there for agents another process hosts. Where
  processes are configured differently, each serves an agent as its own configuration describes it. Set through
  the environment, an id arrives lowercased (`AK_REGISTRY__AGENTS__Billing__SURFACES` reads as `billing`), so an
  entry also applies to the agent whose id differs from its key only in case, unless another entry names that agent
  exactly. A registry passed to `Runtime(sessions, registry=...)` in code is used as given, without these fields.
- **Surfaces.** `surfaces` lists where the agent is served: `rest`, `a2a`, `mcp`, `agui`. An agent that declares
  none, in code or here, is on every surface; `[]` puts it on none. `a2a`, `mcp` and `agui` decide whether the
  agent can be reached on that protocol at all. `rest` does the same for the REST API: an agent kept off it is
  left out of the catalog (`GET /api/v1/agents`), a chat request that names it is answered with the 404 an unknown
  agent gets, and a chat request that names no agent runs the first agent that is on `rest`. That covers the chat
  and multipart routes, the thread chat routes, WebSocket chat and a chat request that schedules a task. The four
  surfaces are all `surfaces` governs: a messaging integration, the CLI, a task an agent schedules with the
  schedule tool and another agent handing off still reach an agent whatever its `surfaces`, `[]` included. A task
  created by a chat request keeps the surface that request came in by, and its occurrences are served the agents
  on it. Where requests are queued to an agent runner in another process, both processes decide, each from the
  agent's descriptor as it holds it. The process that accepts a request answers the 404 itself, before anything
  is queued, for a named agent its registry does not know or keeps off the surface, and the runner checks again
  when the request runs. So a restriction set in either process holds, and neither can add an agent to a surface
  the other keeps it off. The accepting process checks only when its registry knows at least one agent: load the
  same agent modules there as in the runner, or share the registry, since an agent it does not know is a 404
  there. A process that knows no agent at all queues every request and leaves the answer to the runner. This
  replaces the `a2a.agents`,
  `mcp.agents` and `agui.agents` lists. Those lists named the agents a surface served, where `surfaces` is set per
  agent, so removing a list is not enough to keep what it did: give every agent the list left out a `surfaces`
  value without that surface. There is no allow-list any more: an agent added later with no `surfaces` is on
  every surface, so set it for each new agent that should not be.
- **Visibility.** `visibility` (`private`, `internal`, `public`) is recorded on the descriptor and published in the
  catalog. With an [`authorization`](#authorization) block it decides who may see an agent they hold no level on:
  `private` (the default) nobody, `internal` every authenticated caller, `public` everyone. A caller is then listed
  only the agents it holds a level on or may see, on the catalog, A2A, MCP and AG-UI alike, and an agent it may not
  see answers like one that does not exist. Without the block `visibility` changes nothing: every agent on a surface
  is listed to every caller, and `surfaces` is what keeps an agent off a listing.
- **Description.** The description is catalog text for people and other agents. It is what an A2A card and an
  MCP tool publish; an agent's instructions are never published. Left undeclared, it is the description the
  agent's framework keeps for it, where it has one apart from the instructions
  ([which field per framework](./module.md#describing-an-agent)); setting `description: ""` here keeps that
  native text off every surface.

#### Bring your own registry

`registry.type` also takes a dotted path to a subclass of `AgentRegistry` (`from agentkernel import AgentRegistry`),
which is built with no arguments, so it reads its own settings. A registry keeps two things under an agent id: the
agent object, which exists only in the process that loaded it, and its descriptor, which other processes may read.

| Method | Answers for |
|---|---|
| `register(descriptor, agent)`, `deregister(id)` | this process; `register` raises `AgentRegistrationError` when this process already hosts a different agent under the id, and replaces the descriptor when it is the same agent |
| `get(id)`, `agents()` | the agents this process hosts |
| `descriptor(id)`, `descriptors()` | every agent the registry knows, whichever process hosts it |
| `is_empty()`, `list(...)`, `clear()` | provided by the base class; override `is_empty` when the store can answer it without reading every record |

A registry over a store other processes share can subclass `StoreBackedAgentRegistry`
(`agentkernel.identity.registry.base`), which keeps the hosted agents and leaves four store operations to implement:
`_put`, `_remove`, `descriptor` and `descriptors`. Run the conformance suite against it:

```python
from uuid import uuid4

import pytest
from agentkernel.identity.registry.testing import AgentRegistryContract


class TestMyRegistry(AgentRegistryContract):
    @pytest.fixture
    def namespace(self):
        # Every case starts from an empty registry, so each test gets a store, table or key prefix of its own.
        name = f"registry-test-{uuid4().hex}"
        yield name
        MyRegistry(namespace=name).drop()  # whatever removes that test's records from your store

    @pytest.fixture
    def registry(self, namespace):
        return MyRegistry(namespace=namespace)

    @pytest.fixture
    def peer(self, namespace):  # a second instance over the same store; omit for a registry that shares nothing
        return MyRegistry(namespace=namespace)
```

The factory builds your class with no arguments, so give test-only parameters such as `namespace` a default
that reads your own settings.

### Test Configuration {#test-configuration-env-vars}

These variables configure the test harness (`AKTestConfig`), which is separate from the application configuration; see the [Test Configuration](#test-configuration) section below for the `test-config.yaml` file and full details. `AK_TEST__MODE` accepts the renamed `score`/`llm`/`fallback` values, and `AK_TEST__JUDGE__*` was renamed to `AK_TEST__LLM__*`:

```bash
# Test comparison mode
export AK_TEST__MODE=fallback  # Options: 'score', 'llm', 'fallback' (default: 'fallback')

# Evaluator backend: built-in short name, or a dotted path to your own AKEvaluator subclass
export AK_TEST__EVALUATOR=deepeval  # default: 'deepeval'

# Llm configuration (for LLM-based evaluation)
export AK_TEST__LLM__MODEL=gpt-6-luna  # LLM model (default: gpt-6-luna)
export AK_TEST__LLM__PROVIDER=openai  # LLM provider (default: openai)
export AK_TEST__LLM__EMBEDDING_MODEL=text-embedding-3-small  # Embedding model (default: text-embedding-3-small)
```

### Messaging Platform Integrations

#### Slack

```bash
export AK_SLACK__AGENT=my-agent  # Default agent for Slack interactions
export AK_SLACK__AGENT_ACKNOWLEDGEMENT="Processing your request..."  # Acknowledgement message
```

#### WhatsApp

```bash
export AK_WHATSAPP__AGENT=my-agent  # Default agent for WhatsApp interactions
export AK_WHATSAPP__AGENT_ACKNOWLEDGEMENT="Processing..."  # Acknowledgement message
export AK_WHATSAPP__VERIFY_TOKEN=your-verify-token  # Webhook verify token
export AK_WHATSAPP__ACCESS_TOKEN=your-access-token  # Business API access token
export AK_WHATSAPP__APP_SECRET=your-app-secret  # App secret for signature verification
export AK_WHATSAPP__PHONE_NUMBER_ID=your-phone-id  # Business phone number ID
export AK_WHATSAPP__API_VERSION=v24.0  # API version (default: v24.0)
```

#### Facebook Messenger

```bash
export AK_MESSENGER__AGENT=my-agent  # Default agent for Messenger interactions
export AK_MESSENGER__VERIFY_TOKEN=your-verify-token  # Webhook verify token
export AK_MESSENGER__ACCESS_TOKEN=your-access-token  # Page access token
export AK_MESSENGER__APP_SECRET=your-app-secret  # App secret for signature verification
export AK_MESSENGER__API_VERSION=v24.0  # Graph API version (default: v24.0)
```

#### Instagram

```bash
export AK_INSTAGRAM__AGENT=my-agent  # Default agent for Instagram interactions
export AK_INSTAGRAM__VERIFY_TOKEN=your-verify-token  # Webhook verify token
export AK_INSTAGRAM__ACCESS_TOKEN=your-access-token  # Business access token
export AK_INSTAGRAM__APP_SECRET=your-app-secret  # App secret for signature verification
export AK_INSTAGRAM__INSTAGRAM_ACCOUNT_ID=your-ig-account-id  # Business Account ID (IGSID)
export AK_INSTAGRAM__API_VERSION=v21.0  # Graph API version (default: v21.0)
```

#### Telegram

```bash
export AK_TELEGRAM__AGENT=my-agent  # Default agent for Telegram interactions
export AK_TELEGRAM__BOT_TOKEN=your-bot-token  # Bot token from BotFather
export AK_TELEGRAM__WEBHOOK_SECRET=your-webhook-secret  # Optional webhook security token
export AK_TELEGRAM__API_VERSION=bot  # Bot API version prefix (default: bot)
```

### Trace / Observability

```bash
# Enable tracing functionality
export AK_TRACE__ENABLED=true  # default: false
export AK_TRACE__TYPE=langfuse  # Options: 'langfuse', 'openllmetry', 'logfire', 'cloudwatch' (default: 'langfuse')

# Langfuse-specific configuration (required when using Langfuse)
export LANGFUSE_PUBLIC_KEY=pk-lf-...  # Your Langfuse public key
export LANGFUSE_SECRET_KEY=sk-lf-...  # Your Langfuse secret key
export LANGFUSE_HOST=https://cloud.langfuse.com  # Langfuse host (or self-hosted instance)

# OpenLLMetry (Traceloop) configuration (required when using OpenLLMetry)
export TRACELOOP_API_KEY=your-api-key  # Your Traceloop API key
export TRACELOOP_BASE_URL=https://api.traceloop.com  # Optional: Traceloop base URL (for self-hosted)
```

### A2UI

```bash
# Enable A2UI labelling
export AK_A2UI__ENABLED=true  # default: false
export AK_A2UI__AGENTS="expenses,support"  # Comma-separated list (default: every agent)
```

### Guardrails Configuration

```bash
# Enable input guardrails
export AK_GUARDRAIL__INPUT__ENABLED=true  # default: false
export AK_GUARDRAIL__INPUT__TYPE=openai  # Options: 'openai', 'bedrock', 'walledai' (default: openai)
export AK_GUARDRAIL__INPUT__PII=true  # WalledAI only (default: true)

# OpenAI-specific input guardrail configuration
export AK_GUARDRAIL__INPUT__CONFIG_PATH=/path/to/guardrails_input.json  # Path to guardrail config file

# Bedrock-specific input guardrail configuration
export AK_GUARDRAIL__INPUT__ID=your-guardrail-id  # AWS Bedrock guardrail ID
export AK_GUARDRAIL__INPUT__VERSION=1  # AWS Bedrock guardrail version (default: DRAFT)

# Walled AI-specific input guardrail configuration
export WALLED_API_KEY=your-walledai-api-key

# Enable output guardrails
export AK_GUARDRAIL__OUTPUT__ENABLED=true  # default: false
export AK_GUARDRAIL__OUTPUT__TYPE=openai  # Options: 'openai', 'bedrock', 'walledai' (default: openai)
export AK_GUARDRAIL__OUTPUT__PII=true  # WalledAI only (default: true)

# OpenAI-specific output guardrail configuration
export AK_GUARDRAIL__OUTPUT__CONFIG_PATH=/path/to/guardrails_output.json  # Path to guardrail config file

# Bedrock-specific output guardrail configuration
export AK_GUARDRAIL__OUTPUT__ID=your-guardrail-id  # AWS Bedrock guardrail ID
export AK_GUARDRAIL__OUTPUT__VERSION=1  # AWS Bedrock guardrail version
```

### Execution Configuration (AWS Serverless)

```bash
# Execution mode
export AK_EXECUTION__MODE=rest  # Options: 'rest', 'rest_streaming', 'rest_polling', 'websocket', 'websocket_streaming', 'realtime'

# Queue configuration
export AK_EXECUTION__QUEUES__INPUT__URL=https://sqs.us-east-1.amazonaws.com/123456789012/agent-input
export AK_EXECUTION__QUEUES__INPUT__MAX_RECEIVE_COUNT=3
export AK_EXECUTION__QUEUES__OUTPUT__URL=https://sqs.us-east-1.amazonaws.com/123456789012/agent-output
export AK_EXECUTION__QUEUES__OUTPUT__MAX_RECEIVE_COUNT=3

# Containerized deployments only - ignored by serverless
export AK_EXECUTION__QUEUES__INPUT__NO_OF_CONSUMERS=5   # Consumer threads polling the input queue (default: 5)
export AK_EXECUTION__QUEUES__OUTPUT__NO_OF_CONSUMERS=2  # Consumer threads polling the output queue (default: 2)
export AK_EXECUTION__QUEUES__BATCH_SIZE=10  # Max messages per SQS receive call; set by Terraform, never in config.yaml

# Response store configuration
export AK_EXECUTION__RESPONSE_STORE__TYPE=redis  # Options: 'redis', 'valkey', 'dynamodb'
export AK_EXECUTION__RESPONSE_STORE__RETRY_COUNT=5
export AK_EXECUTION__RESPONSE_STORE__DELAY=5

# Redis response store
export AK_EXECUTION__RESPONSE_STORE__REDIS__URL=redis://localhost:6379
export AK_EXECUTION__RESPONSE_STORE__REDIS__PREFIX=ak:responses:
export AK_EXECUTION__RESPONSE_STORE__REDIS__TTL=604800

# Valkey response store (requires the agentkernel[valkey] extra)
export AK_EXECUTION__RESPONSE_STORE__VALKEY__URL=valkey://localhost:6379
export AK_EXECUTION__RESPONSE_STORE__VALKEY__PREFIX=ak:responses:
export AK_EXECUTION__RESPONSE_STORE__VALKEY__TTL=604800

# DynamoDB response store
export AK_EXECUTION__RESPONSE_STORE__DYNAMODB__TABLE_NAME=agent-responses
export AK_EXECUTION__RESPONSE_STORE__DYNAMODB__TTL=604800
```

**Execution Modes**: one name per reply mode. The name fixes both where the reply goes and how
much of it each message carries, so there is nothing else to set.

- `rest` - Synchronous REST: sends the request to the queue and waits for the whole reply from the response store (requires queues and response_store)
- `rest_streaming` - SSE (`text/event-stream`) on `POST /api/v1/chat`, one message per `StreamChunk` as it is produced (requires queues and a chunk-capable response_store)
- `rest_polling` - Asynchronous REST: submits the request and returns immediately with a `request_id`, then poll for the reply from the response store (requires queues and response_store)
- `websocket` - One `CHAT_RESPONSE` message carrying the whole reply over the connection (queues optional, response_store not used)
- `websocket_streaming` - One `STREAM_CHUNK` message per chunk, ending with `done: true` (queues optional, response_store not used)
- `realtime` - Persistent realtime sockets, such as the [LiveKit](../integrations/livekit) voice gateway or the [Attendee](../integrations/attendee) meeting bot

Unset `mode` runs as `rest`. Every built-in framework adapter supports the streaming modes.

#### Migrating from `mode` + `message_type`

`execution.message_type` was removed: the mode name carries it. Every old spelling fails on load
with a message naming its replacement, in `config.yaml` and in `AK_EXECUTION__MODE` /
`AK_EXECUTION__MESSAGE_TYPE` alike — nothing is remapped silently, because a bare `rest_sync` did
not say whether streaming was wanted.

| Old `mode` | Old `message_type` | New `mode` |
|---|---|---|
| `rest_sync` | unset or `complete` | `rest` |
| `rest_sync` | `delta` | `rest_streaming` |
| `rest_async` | unset or `complete` | `rest_polling` |
| `async` | unset or `complete` | `websocket` |
| `async` | `delta` | `websocket_streaming` |
| `realtime` | unset or `delta` | `realtime` |
| `stream` (removed earlier) | — | `rest_streaming` or `websocket_streaming` |

The two pairs that no transport could deliver — `rest_async` + `delta` and `realtime` + `complete`
— have no name, so they can no longer be written.

**Upgrade order**: the package, the Terraform modules and the Helm chart all validate these names,
so move them together. A `main.tf` using a new name against an older published module version is
rejected at `terraform plan`.

**Set the mode in your deployment too, not only in `config.yaml`.** The AWS ECS and Lambda
modules, the Cloud Run modules in queue mode and the Helm chart all inject `AK_EXECUTION__MODE`,
which wins over `config.yaml`, and its default is `rest`. Set `execution_mode` in your tfvars, or
`execution.mode` in your Helm values, to the same name as `config.yaml`. Streaming used to be
settable in `config.yaml` alone, through `message_type: delta`, because these deployments injected
a message type only when you set one. Now streaming is part of the mode name, so a deployment that
leaves its mode at the default stops streaming on upgrade, with no error: `rest_streaming` turns
into JSON replies and `websocket_streaming` into whole WebSocket messages. The ECS modules
previously injected the mode only for the WebSocket and realtime modes; they now inject it in every
mode.

**Notes**:
- Queues and response_store are required for the REST modes
- For the WebSocket modes, queues are optional but response_store is not used since responses are broadcast directly through the WebSocket connection
- When queues are not configured, the request handler processes requests directly without queuing
- `execution.queues.type` is mandatory whenever an `execution.queues` block is declared: the transport is what decides the topology, and the queue URLs a deployment injects per component are never used to infer it

### Logging Configuration (Optional)

```bash
# Agent Kernel logging level
export AK_LOGGING__AK__LEVEL=INFO  # Options: 'TRACE', 'DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'

# System/root logger level
export AK_LOGGING__SYSTEM__LEVEL=WARNING  # Options: 'TRACE', 'DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'
```

If the `logging` section is omitted from the configuration, default loggers will not be overridden.

## Test Configuration

Test harness configuration (comparison mode, evaluator backend, llm models) is separate from the application configuration described above. It is defined by the `AKTestConfig` class (exported from `agentkernel.test`) and loaded from its own file, `test-config.yaml`, resolved from the current working directory. It is only loaded when the testing utilities are used; importing `agentkernel` or running your application never reads it, and the application's `config.yaml` never carries test settings.

### Test Configuration File

Create `test-config.yaml` in the directory you run your tests from:

```yaml
mode: fallback  # Test comparison mode: score, llm, or fallback (default: fallback)
evaluator: deepeval  # Built-in evaluator short name, or a dotted path to your own AKEvaluator subclass (default: deepeval)
llm:
  model: gpt-6-luna  # LLM model for llm evaluation (default: gpt-6-luna)
  provider: openai  # LLM provider for llm evaluation (default: openai)
  embedding_model: text-embedding-3-small  # Embedding model, unconsumed by any built-in v1 metric (default: text-embedding-3-small)
```

Note that the file is un-nested: since it contains only test configuration, there is no top-level `test:` key.

If `test-config.yaml` is missing, defaults apply silently (no warning is printed). Score and fallback tests need no configuration file at all.

**Test Modes:**
- `score` - Deterministic, offline string-match scoring via the configured evaluator (DeepEval uses `Scorer.quasi_exact_match_score`; Opik uses `LevenshteinRatio`)
- `llm` - LLM-as-judge evaluation via the configured evaluator (DeepEval and Opik use a `GEval` metric; JEV asks one yes/no Noul question) for semantic similarity
- `fallback` - Tries score first, falls back to llm if score fails

**Evaluator backend:** `evaluator` selects the pluggable scoring backend used by both `score` and `llm` modes. Built-in values are `deepeval` (the default, requires the `test` extra), `opik` (requires the `opik` extra) and `jev` (requires the `jev` extra); any other value is treated as a dotted path to your own `AKEvaluator` subclass (`agentkernel.test.AKEvaluator`), see [Bring your own evaluator](../testing/cli-testing.md#bring-your-own-evaluator). Opik's `GEval` judge runs entirely locally against the LLM configured under `llm:` below, it does not require an Opik Cloud account, API key, or self-hosted server (OAK disables its trace logging by default). `jev` is a hosted judge ([TypeSafe JEV](https://docs.typesafe.ai)) that works only with `mode: llm` (`score` and `fallback` raise `AKMetricNotSupported`); it reads `TYPESAFE_API_KEY` from the environment, ignores the `llm:` block, and sends the user input, expected output and actual output to `api.typesafe.ai`.

### Custom Test Configuration File Path

Override the default `test-config.yaml` path:

```bash
export AK_TEST_CONFIG_PATH_OVERRIDE=/path/to/test-config.yaml
```

### Test Environment Variables

All test configuration parameters can be set using environment variables with the `AK_TEST__` prefix. These take precedence over `test-config.yaml` values:

```bash
# Test comparison mode
export AK_TEST__MODE=fallback  # Options: 'score', 'llm', 'fallback' (default: 'fallback')

# Evaluator backend
export AK_TEST__EVALUATOR=deepeval  # Built-in short name, or a dotted path (default: 'deepeval')

# Llm configuration (for LLM-based evaluation)
export AK_TEST__LLM__MODEL=gpt-6-luna  # LLM model (default: gpt-6-luna)
export AK_TEST__LLM__PROVIDER=openai  # LLM provider (default: openai)
export AK_TEST__LLM__EMBEDDING_MODEL=text-embedding-3-small  # Embedding model (default: text-embedding-3-small)
```

:::warning Migration note
Earlier versions read test configuration from a `test:` section in the application's `config.yaml`. That section is now ignored; move its contents (un-nested, without the `test:` key) to a sibling `test-config.yaml`.

A later release renamed the comparison modes (`fuzzy`→`score`, `judge`→`llm`) and the `judge:`/`AK_TEST__JUDGE__*` block to `llm:`/`AK_TEST__LLM__*`. Setting `mode: fuzzy` or `mode: judge` (or `AK_TEST__MODE=fuzzy`/`judge`) now raises a configuration error naming the new spelling. A leftover `judge:` key in `test-config.yaml` or `AK_TEST__JUDGE__*` environment variable, however, is silently ignored rather than raising: it is treated as an unknown field, and `llm` keeps its own default instead of reading from it, so rename it to `llm:`/`AK_TEST__LLM__*` to have it take effect. It also added the `evaluator` key (default `deepeval`) and moved thresholds from a 0-100 scale to `[0.0, 1.0]`.
:::

For how the test harness uses these settings, see [Testing](../testing/overview.md).

## Configuration Schema

### Complete Configuration Reference

```yaml
# Core configuration
library_version: "0.1.0"       # Library version (auto-detected)

# Session storage configuration
session:
  type: "in_memory"             # Storage type: 'in_memory', 'redis', 'valkey', 'dynamodb', 'cosmosdb', or 'firestore'
  redis:                        # Redis-specific settings
    url: "redis://localhost:6379"  # Redis connection URL (supports rediss:// for SSL)
    ttl: 604800                 # Session TTL in seconds (7 days)
    prefix: "ak:sessions:"      # Redis key prefix
  valkey:                       # Valkey-specific settings (requires the agentkernel[valkey] extra)
    url: "valkey://localhost:6379"  # Valkey connection URL (supports valkeys:// for SSL)
    ttl: 604800                 # Session TTL in seconds (7 days)
    prefix: "ak:sessions:"      # Valkey key prefix
  dynamodb:                     # DynamoDB-specific settings
    table_name: "agent-kernel-sessions"  # DynamoDB table name (required)
    ttl: 604800                 # Item TTL in seconds (7 days, 0 to disable)
  cosmosdb:                     # Cosmos DB-specific settings (requires the agentkernel[azure] extra)
    connection_string: "DefaultEndpointsProtocol=https;AccountName=your-account;AccountKey=...;TableEndpoint=https://your-account.table.cosmos.azure.com:443/;"  # Cosmos DB connection string (required)
    table_name: "sessions"      # Cosmos DB table name (required)
    ttl: 604800                 # Session TTL in seconds (7 days, 0 to disable)
  firestore:                    # Firestore-specific settings (requires the agentkernel[gcp] extra)
    collection_name: "ak_sessions"  # Firestore collection name
    project_id: "my-project"    # GCP project ID (optional; inferred from credentials)
    database_id: "(default)"    # Firestore database ID (optional)
    ttl: 604800                 # Session TTL in seconds (7 days, 0 to disable)
  cache:                        # Optional process-local session cache; omit this whole block to disable
    size: 256                   # Number of sessions to cache (size: 0 raises an error, omit `cache` instead)

# API server configuration
api:
  host: "0.0.0.0"              # API server host
  port: 8000                    # API server port
  custom_router_prefix: "/custom" # API path prefix for custom routes
  max_file_size: 10485760       # Maximum file size in bytes (default: 10 MB)
  enabled_routes:               # Route configuration
    agents: true                # Enable agent interaction routes

# Agent-to-Agent communication
a2a:
  enabled: false                # Enable A2A functionality
  url: "http://localhost:8000/a2a"  # A2A endpoint URL
  task_store_type: "in_memory"  # Task storage: 'in_memory' or 'redis'

# Model Context Protocol
# The MCP server is always mounted at /mcp on the main API server (not configurable).
# Full endpoint: http://{api.host}:{api.port}/mcp - adjust api.port to move the port.
mcp:
  enabled: false                # Enable MCP functionality
  expose_agents: false          # Expose agents as MCP tools
  url: "http://localhost:8000/mcp"  # Public URL clients reach the endpoint at (behind a proxy, the public one). With an
                                # OpenID-family identity provider it is the resource the RFC 9728 metadata names
  stateless_http: false         # Older (2025-11-25) clients only: each request is independent, no Mcp-Session-Id;
                                # set it when several replicas serve /mcp. 2026-07-28 clients are always stateless (default: false)

# Messaging platform integrations
slack:
  agent: ""                     # Default agent for Slack interactions
  agent_acknowledgement: ""     # Acknowledgement message when message received
  bot_token: ""                 # Slack bot token
  bot_token_key: "SLACK_BOT_TOKEN"  # Secret key used when bot_token is empty
  signing_secret: ""            # Slack signing secret for request verification
  signing_secret_key: "SLACK_SIGNING_SECRET"  # Secret key used when signing_secret is empty

whatsapp:
  agent: ""                     # Default agent for WhatsApp interactions
  agent_acknowledgement: ""     # Acknowledgement message when message received
  verify_token: ""              # WhatsApp webhook verify token
  verify_token_key: "AK_WHATSAPP__VERIFY_TOKEN"  # Secret key used when verify_token is empty
  access_token: ""              # WhatsApp Business API access token
  access_token_key: "AK_WHATSAPP__ACCESS_TOKEN"  # Secret key used when access_token is empty
  app_secret: ""                # WhatsApp app secret for signature verification
  app_secret_key: "AK_WHATSAPP__APP_SECRET"  # Secret key used when app_secret is empty
  phone_number_id: ""           # WhatsApp Business phone number ID
  api_version: "v24.0"          # WhatsApp API version

messenger:
  agent: ""                     # Default agent for Facebook Messenger interactions
  verify_token: ""              # Facebook Messenger webhook verify token
  verify_token_key: "AK_MESSENGER__VERIFY_TOKEN"  # Secret key used when verify_token is empty
  access_token: ""              # Facebook Page access token
  access_token_key: "AK_MESSENGER__ACCESS_TOKEN"  # Secret key used when access_token is empty
  app_secret: ""                # Facebook app secret for signature verification
  app_secret_key: "AK_MESSENGER__APP_SECRET"  # Secret key used when app_secret is empty
  api_version: "v24.0"          # Facebook Graph API version

instagram:
  agent: ""                     # Default agent for Instagram interactions
  verify_token: ""              # Instagram webhook verify token
  verify_token_key: "AK_INSTAGRAM__VERIFY_TOKEN"  # Secret key used when verify_token is empty
  access_token: ""              # Instagram Business access token
  access_token_key: "AK_INSTAGRAM__ACCESS_TOKEN"  # Secret key used when access_token is empty
  app_secret: ""                # Instagram app secret for signature verification
  app_secret_key: "AK_INSTAGRAM__APP_SECRET"  # Secret key used when app_secret is empty
  instagram_account_id: ""      # Instagram Business Account ID (IGSID)
  api_version: "v21.0"          # Instagram Graph API version

telegram:
  agent: ""                     # Default agent for Telegram interactions
  bot_token: ""                 # Telegram bot token from BotFather
  bot_token_key: "AK_TELEGRAM__BOT_TOKEN"  # Secret key used when bot_token is empty
  webhook_secret: ""            # Optional secret token for webhook security
  webhook_secret_key: "AK_TELEGRAM__WEBHOOK_SECRET"  # Secret key used when webhook_secret is empty
  api_version: "bot"            # Telegram Bot API version prefix

teams:
  agent: ""                     # Default agent for Microsoft Teams interactions
  agent_acknowledgement: ""     # Message sent as an acknowledgement when a Teams message is received
  app_id: ""                    # Azure Bot / Entra ID application (client) ID
  app_password: ""              # Azure Bot / Entra ID application client secret
  app_password_key: "AK_TEAMS__APP_PASSWORD"  # Secret key used when app_password is empty
  tenant_id: ""                 # Entra ID tenant that owns the bot's app registration. Required
                                # only for a single-tenant registration; empty for a multi-tenant
                                # bot. Also the fallback tenant for the app-only token used to
                                # download attachments whose URL is not pre-authenticated

# Realtime voice integrations (execution.mode: realtime)
livekit:
  agent: ""                     # Default agent for LiveKit calls
  url: ""                       # LiveKit server WebSocket URL
  api_key: ""                   # LiveKit API key; empty resolves AK_LIVEKIT__API_KEY through the secret provider
  api_secret: ""                # LiveKit API secret; empty resolves AK_LIVEKIT__API_SECRET through the secret provider

attendee:                       # Experimental: a realtime agent in a Google Meet call (see Integrations > Attendee)
  agent: ""                     # Default agent for Attendee calls
  url: ""                       # Attendee API base URL, e.g. http://attendee:8000
  public_url: ""                # Open Agent Kernel's public https:// base URL that Attendee calls back (webhooks and the media websocket)
  api_key: ""                   # Attendee API key; empty resolves AK_ATTENDEE__API_KEY through the secret provider
  webhook_secret: ""            # Attendee webhook secret (base64); empty resolves AK_ATTENDEE__WEBHOOK_SECRET through the secret provider

# Trace / Observability
trace:
  enabled: false                # Enable tracing
  type: "langfuse"              # Trace provider: 'langfuse', 'openllmetry', 'logfire', or 'cloudwatch'

# Guardrails configuration
guardrail:
  input:                        # Input guardrail configuration
    enabled: false              # Enable input guardrails
    type: "openai"              # Guardrail provider: 'openai', 'bedrock', or 'walledai'
    pii: true           # Enable PII redaction/unmasking (WalledAI only)
    config_path: ""             # Path to guardrail configuration JSON file
  output:                       # Output guardrail configuration
    enabled: false              # Enable output guardrails
    type: "openai"              # Guardrail provider: 'openai', 'bedrock', or 'walledai'
    pii: true           # Enable PII redaction/unmasking (WalledAI only)
    config_path: ""             # Path to guardrail configuration JSON file

# Execution configuration (for AWS serverless and containerized deployments)
execution:
  mode: "rest"                  # rest | rest_streaming | rest_polling | websocket | websocket_streaming | realtime
  queues:                       # Queue transport + coordinates for queue-based execution
    type: "sqs"                 # in_memory | sqs | kafka | nats | pubsub | servicebus, or a dotted path to a QueueTransport subclass - mandatory whenever this block is declared
    input:
      url: "https://sqs.us-east-1.amazonaws.com/123456789012/agent-input"  # Input SQS queue URL
      max_receive_count: 3      # Max receive count before message is treated as failed
      no_of_consumers: 5        # Containerized only - consumer threads polling the input queue (ignored by serverless)
    output:
      url: "https://sqs.us-east-1.amazonaws.com/123456789012/agent-output"  # Output SQS queue URL
      max_receive_count: 3      # Max receive count before message is treated as failed
      no_of_consumers: 2        # Containerized only - consumer threads polling the output queue (default: 2, ignored by serverless)
    # batch_size is ECS-only and Terraform-controlled via AK_EXECUTION__QUEUES__BATCH_SIZE - do not set here
  response_store:               # Response storage configuration (required for rest and rest_polling modes)
    type: "redis"               # Response store type: 'redis', 'valkey', or 'dynamodb'
    retry_count: 5              # Number of retry attempts for response store reads
    delay: 5                    # Delay in seconds between response store reads retry attempts
    redis:
      url: "redis://localhost:6379"  # Redis connection URL
      prefix: "ak:responses:"        # Key prefix for Redis response storage
      ttl: 604800                     # Redis TTL in seconds
    dynamodb:
      table_name: "agent-responses"  # DynamoDB table name for response storage
      ttl: 604800                     # DynamoDB TTL in seconds (0 to disable)

# Logging configuration (optional)
# If omitted, default loggers will not be overridden
logging:
  ak:                           # Agent Kernel logger configuration
    level: "WARNING"            # Log level: 'TRACE', 'DEBUG', 'INFO', 'WARNING', 'ERROR', or 'CRITICAL'
  system:                       # System/root logger configuration
    level: "WARNING"            # Log level: 'TRACE', 'DEBUG', 'INFO', 'WARNING', 'ERROR', or 'CRITICAL'
```

## Configuration Precedence

Configuration values are resolved in the following order (highest to lowest priority):

1. **Environment variables** (with `AK_` prefix)
2. **Configuration file** (YAML/JSON)
3. **Default values** (defined in the schema)

## Loading Configuration

```python
from agentkernel.core import Config

# Get the current configuration instance
config = Config.get() # or config = Config()

# Access configuration values
print(f"API port: {config.api.port}")
print(f"Session storage: {config.session.type}")
print(f"Redis URL: {config.session.redis.url}")
```
### Dynamically reloading config
You can reload the configs from scratch by calling __init__(). However, this might not change the behaviour of the core modules, if its not refering to the AKConfig instance again.

```python
from agentkernel import Config
import os

os.environ["AK_LOGGING__AK__LEVEL"] = "DEBUG"  # Set Agent Kernel logging level to DEBUG
config.__init__()
print(f"AK logging level: {config.logging.ak.level}") # will show DEBUG
```

## Your Application configs
You can include your application configs to the same config.yaml file. Derive a class from AKConfig and setup your modules.
Please note that these should be instantiated by you.

```python
from agentkernel import Config
from pydantic import Field

class ApplicationConfig(Config):
  monogdb_url: str = Field(default="mongo://localhost:27017", description="MongoDB URL")

# Get the current configuration instance
config = ApplicationConfig()

# Access configuration values
print(config.model_dump())
```


## Environment Configuration Examples

### Development Setup

```bash
# Set logging to DEBUG level with in-memory storage
export AK_LOGGING__AK__LEVEL=DEBUG
export AK_SESSION__TYPE=in_memory
export AK_API__PORT=8000
```

### Production Setup

```bash
# Production configuration with Redis
export AK_LOGGING__AK__LEVEL=WARNING
export AK_SESSION__TYPE=redis
export AK_SESSION__REDIS__URL=redis://prod-redis:6379
export AK_SESSION__REDIS__TTL=86400  # 1 day
export AK_API__HOST=0.0.0.0
export AK_API__PORT=8000
```

### Production Setup with DynamoDB (AWS Serverless)

```bash
# Production configuration with DynamoDB
export AK_LOGGING__AK__LEVEL=WARNING
export AK_SESSION__TYPE=dynamodb
export AK_SESSION__DYNAMODB__TABLE_NAME=agent-kernel-sessions-prod
export AK_SESSION__DYNAMODB__TTL=86400  # 1 day
export AK_API__HOST=0.0.0.0
export AK_API__PORT=8000
```

### A2A Enabled Setup

```bash
# Enable Agent-to-Agent communication with Redis
export AK_A2A__ENABLED=true
export AK_A2A__TASK_STORE_TYPE=redis
export AK_SESSION__TYPE=redis
export AK_SESSION__REDIS__URL=redis://localhost:6379
```

### A2A Enabled Setup with DynamoDB (AWS)

```bash
# Enable Agent-to-Agent communication with DynamoDB
export AK_A2A__ENABLED=true
export AK_A2A__TASK_STORE_TYPE=redis  # A2A tasks still use Redis or in-memory
export AK_SESSION__TYPE=dynamodb
export AK_SESSION__DYNAMODB__TABLE_NAME=agent-kernel-sessions
```

### MCP Enabled Setup

```bash
# Enable Model Context Protocol
export AK_MCP__ENABLED=true
export AK_MCP__EXPOSE_AGENTS=true
```

Every agent becomes a tool. To leave one out, list the surfaces it should be on under
`registry.agents.<id>.surfaces` (see [Agent Registry](#agent-registry)).

### Observability / Tracing Setup

**Langfuse:**

```bash
# Enable Langfuse tracing
export AK_TRACE__ENABLED=true
export AK_TRACE__TYPE=langfuse

# Langfuse credentials
export LANGFUSE_PUBLIC_KEY=pk-lf-...
export LANGFUSE_SECRET_KEY=sk-lf-...
export LANGFUSE_HOST=https://cloud.langfuse.com
```

Install the langfuse extra:

```bash
uv add "agentkernel[langfuse]"
```

**OpenLLMetry (Traceloop):**

```bash
# Enable OpenLLMetry tracing
export AK_TRACE__ENABLED=true
export AK_TRACE__TYPE=openllmetry

# Traceloop credentials
export TRACELOOP_API_KEY=your-api-key
# Optional: for self-hosted
export TRACELOOP_BASE_URL=https://api.traceloop.com
```

Install the openllmetry extra:

```bash
uv add "agentkernel[openllmetry]"
```

**Pydantic Logfire:**

```bash
# Enable Logfire tracing
export AK_TRACE__ENABLED=true
export AK_TRACE__TYPE=logfire

# Logfire credentials (optional: without a token, Logfire runs locally and does not ship traces)
export LOGFIRE_TOKEN=your-write-token
```

Install the logfire extra:

```bash
uv add "agentkernel[logfire]"
```

**AWS CloudWatch:**

```bash
# Enable CloudWatch tracing
export AK_TRACE__ENABLED=true
export AK_TRACE__TYPE=cloudwatch

# Spans go to the X-Ray OTLP endpoint of this region, signed with the standard AWS credential chain
export AWS_REGION=us-east-1
# Optional: export through the CloudWatch agent or an OpenTelemetry collector instead
# export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=http://localhost:4318/v1/traces
# Optional: service name shown in CloudWatch (default: AgentKernel)
# export OTEL_SERVICE_NAME=my-agent
```

Install the cloudwatch extra:

```bash
uv add "agentkernel[cloudwatch]"
```

CloudWatch Transaction Search must be enabled in the account, and the agent's role needs `AWSXrayWriteOnlyAccess`. See [Traceability](../advanced/traceability.md#getting-started-with-aws-cloudwatch).

## Validation and Error Handling

OAK validates all configuration values at startup:

- **Invalid session storage types** will raise validation errors
- **Invalid port numbers** will be rejected
- **Malformed Redis URLs** will cause connection failures
- **Invalid boolean values** will be rejected

Example validation errors:

```bash
# These will cause validation errors:
export AK_SESSION__TYPE=invalid_storage  # Must be 'in_memory', 'redis', 'valkey', 'dynamodb', 'cosmosdb', or 'firestore'
export AK_A2A__TASK_STORE_TYPE=invalid   # Must be 'in_memory' or 'redis'
export AK_TRACE__TYPE=invalid_tracer     # Must be 'langfuse', 'openllmetry', 'logfire', 'cloudwatch', or a dotted BaseTrace path
export AK_EXECUTION__MODE=invalid        # Must be one of the six execution mode names ('stream' was removed)
```

## Best Practices

1. **Use environment variables for secrets** (Redis passwords, API keys, AWS credentials)
2. **Use configuration files for static settings** (ports, URLs, feature flags)
3. **Set appropriate TTL values** for your use case
4. **Use Redis or DynamoDB for production** session storage
   - Use **DynamoDB** for non-performance-critical deployments
   - Use **Redis** for performance-critical deployments
5. **Set appropriate logging levels for your environment**
6. **Use specific agent lists** instead of "*" in production for security
7. **Ensure DynamoDB table has correct schema** (partition key: 'session_id', sort key: 'key')

## Summary

- Configure via environment variables (with `AK_` prefix) or YAML/JSON files
- Environment variables take precedence over file configuration
- Support for nested configuration using underscore delimiter
- Built-in validation ensures configuration integrity
- Flexible session storage options (in-memory, Redis, Valkey, DynamoDB, Cosmos DB, Firestore)
- Execution modes (`rest`, `rest_streaming`, `rest_polling`, `websocket`, `websocket_streaming`, `realtime`) and queue settings live under `execution`
- Optional multimodal and conversation-thread features via their own config blocks
- Optional A2A and MCP functionality with granular control
- DynamoDB recommended for non-performance-critical deployments
