# Directory Structure

Reference file of `ak-dev-architecture`. Its `SKILL.md` says when to read this file.

```
ak-py/src/agentkernel/
├── core/                    # Framework-agnostic abstractions
│   ├── base.py              # Session, Agent, Runner
│   ├── module.py            # Module
│   ├── runtime.py           # Runtime, GlobalRuntime
│   ├── service.py           # AgentService
│   ├── config.py            # AKConfig
│   ├── model.py             # Request/Reply models
│   ├── tool.py              # ToolContext, ToolBuilder
│   ├── hooks.py             # PreHook, PostHook
│   ├── builder.py           # SessionStoreBuilder, A2ACardBuilder
│   ├── registry.py          # AgentRegistry ABC, InMemoryAgentRegistry, AgentRegistryFactory, the registry.agents overlay, AgentDescriptorPage
│   ├── chat_service.py      # ChatService, RequestBuilder, AgentHandler, ResponseBuilder
│   ├── logger.py            # Logging setup
│   ├── util/                # Shared utilities
│   │   ├── factory.py       # resolve_dotted/require_extra/AKConfigError for pluggable-backend factories
│   │   ├── pagination.py    # encode_cursor/decode_cursor/clamp_limit + MAX_PAGE_SIZE: shared cursor pagination for resource listings (threads, scheduled tasks)
│   │   └── driver/          # Shared DB connection drivers (Redis, Valkey, DynamoDB, Cosmos DB, Firestore)
│   └── session/             # Session store implementations
│       ├── base.py           # SessionStore, SessionCache
│       ├── serde.py          # Session (de)serialization helpers
│       ├── in_memory.py
│       ├── redis.py
│       ├── valkey.py          # ValkeySessionStore (requires the `valkey` extra)
│       ├── dynamodb.py
│       ├── cosmosdb.py
│       └── firestore.py
├── framework/               # Framework adapters
│   ├── openai/              # OpenAI Agents SDK adapter
│   ├── crewai/              # CrewAI adapter
│   ├── langgraph/           # LangGraph adapter
│   ├── adk/                 # Google ADK adapter
│   ├── smolagents/          # Smolagents adapter
│   ├── pydanticai/          # Pydantic AI adapter
│   ├── maf/                 # Microsoft Agent Framework adapter
│   └── claude/              # Claude Agent SDK adapter (drives the Claude Code CLI; transcript kept on the AK session via the SDK SessionStore)
│                            #   openai/, adk/, maf/, smolagents/, crewai/, langgraph/ each hold cost.py: the
│                            #   cost-management binding (#954), exported lazily from the package and agentkernel/<fw>.py
├── a2ui/                    # A2UI labelling capability: A2UIPostHook (labels a parsed JSON reply
│   │                        #   `application/a2ui+json`), NoOpA2UIPostHook, A2UIPostHookFactory.
│   │                        #   A capability, not an integration — it adds no surface of its own,
│   │                        #   and it is the only place in src/ that names A2UI. Also answers by
│   │                        #   agent name for surfaces that describe it (#762): A2UIPostHook.scopes
│   │                        #   (the one scoping rule), A2UIPostHookFactory.labels (enabled + in
│   │                        #   scope), EXTENSION_URI (the v0.9.1 A2A extension id) and a2a_data
│   │                        #   (an A2UI object as the binding's one-item list)
│   └── hook.py
├── api/                     # API layers
│   ├── handler.py           # REST API handler
│   ├── http.py              # RESTAPI class (run() delegates to pipeline IOHandler: see activation rule)
│   ├── a2a/                 # Agent-to-Agent server on a2a-sdk 1.2.3, A2A 1.0 only (#762): the SDK's
│   │                        #   create_rest_routes + create_agent_card_routes per agent (no /v1, no
│   │                        #   /{tenant}); executor enqueues via RestHandler.request (#780), sends a
│   │                        #   labelled reply as a data part (media_type + metadata.mimeType), raises
│   │                        #   InternalError on failure; one card per registry descriptor exposed on a2a,
│   │                        #   built by A2ACardBuilder, whichever process hosts the agent
│   └── mcp/                 # MCP server (agent tools enqueue via RestHandler.request, #780)
├── pipeline/                # Queue execution pipeline (#495): see `pipeline.md`
│   ├── envelope.py           # QueueMessage + attribute constants, QueueName
│   ├── consumer.py           # ConsumerLoop: generic batch/retry/permanent-failure machinery
│   ├── agent_runner.py       # AgentRunner, StreamAgentRunner
│   ├── response_handler.py   # ResponseHandler
│   ├── request_handler.py    # RestHandler (relocated; request() is enqueue + wait for A2A/MCP, #780) + pipeline RequestHandler
│   ├── io_handler.py         # IOHandler: single-/two-process topologies + fail-fasts
│   ├── thread_runner.py      # ThreadRunner (relocated)
│   ├── testing.py            # QueueTransportContract (BYO/conformance test suite)
│   ├── transport/            # base.py (ABCs + factory), in_memory.py, sqs.py, kafka.py, nats.py, pubsub.py, servicebus.py, bookkeeping.py
│   ├── response_store/       # base, factory (ResponseStoreFactory), in_memory, redis, valkey, dynamodb
│   └── ws/                   # gateway tier: base.py (WS ABCs), registry.py, handler.py (/ws), endpoint.py (/internal/push), push.py, gateway.py (entry point)
├── deployment/              # Cloud deployment adapters
│   ├── common/              # Shared across Lambda + ECS
│   │   ├── thread_runner.py     # SHIM → pipeline/thread_runner.py (keeps os._exit patch target)
│   │   ├── response_store.py    # SHIM → pipeline/response_store/base.py
│   │   ├── rest_handler.py      # SHIM → pipeline/request_handler.py (keeps AKConfig patch target)
│   │   └── websocket_service.py # SHIM → pipeline/ws/base.py
│   ├── aws/
│   │   ├── serverless/      # Lambda handlers: Lambda, ResponseHandler, ServerlessAgentRunner, etc.
│   │   │   └── core/router/ws_lambda.py  # LambdaWSHandler (renamed from BaseWSHandler): subclasses AWSWebSocketHandler, adds Lambda-event parsing only
│   │   ├── containerized/   # ECS Fargate WebSocket API (queue mode runs the shared pipeline IOHandler/AgentRunner)
│   │   │   ├── core/
│   │   │   │   ├── sqs_consumer.py      # ECSSQSConsumer: extends RawQueueConsumer: SQS poll loop
│   │   │   │   └── api/
│   │   │   │       └── websocket_api.py # ECSWebSocketHandlerBase, ECSWebSocketSystemRequestHandler, ECSWebSocketRequestHandler, AWSWebsocketAPI (extends RESTAPI; queue mode hands off to IOHandler)
│   │   └── core/            # Shared AWS-only: SQSHandler, ResponseStore, websocket_service.py (WebSocketConnectionStore, DynamoDB, AWSWebSocketHandler, API Gateway Management API push, extends WebSocketHandlerABC)
│   ├── azure/               # Azure Functions handler
│   └── gcp/                 # Cloud Run: CloudRun (akcloudrun.py: run() always starts IOHandler, so the edge in queue mode),
│                            #   CloudRunAgentRunner (akagentrunner.py: serves Pub/Sub push deliveries on POST /pubsub/push
│                            #   through PubSubPushReceiver), GCPAuthorizer (akauthorizer.py)
├── integration/             # Integrations (messaging platforms + conversation threads + AG-UI)
│   ├── thread/              # Conversation Thread Support: AgentThreadRequestHandler (direct) and
│   │                        #   ThreadRequestHandler (queue pipeline), ThreadRecorder,
│   │                        #   ConversationThreadManager, models, naming, store/ backends (alias: agentkernel.thread)
│   ├── agui/                # AG-UI protocol surface: AGUIRequestHandler (routes), queue_handler.py
│   │                        #   (AGUIPipelineRequestHandler, queue mode), mapping.py
│   │                        #   (StreamEvent -> AG-UI events), run_input.py (RunAgentInput parsing),
│   │                        #   state.py (shared-state accessors + the state/client-context tools)
│   │                        #   (alias: agentkernel.agui)
│   ├── adapter/             # Messaging-integration seam (#524): base.py (InboundAdapter,
│   │                        #   PollingInboundAdapter, OutboundAdapter, InboundRequest,
│   │                        #   InboundParseResult), factory.py (IntegrationAdapterFactory),
│   │                        #   producer.py (IntegrationProducer), webhook.py
│   │                        #   (WebhookRESTRequestHandler), poller.py (PollerRunner),
│   │                        #   meta.py (shared Meta webhook auth + Send API), testing.py
│   │                        #   (IntegrationAdapterContract). Lazy exports.
│   ├── slack/               # each platform: adapter.py holding its Inbound/Outbound pair
│   ├── whatsapp/
│   ├── messenger/
│   ├── instagram/
│   ├── telegram/
│   ├── teams/
│   └── gmail/               # the only PollingInboundAdapter
├── knowledgebase/           # Knowledge base backends
│   ├── base.py              # KnowledgeBase ABC (3 abstract members, 5 gated operations)
│   ├── model.py             # KnowledgeCapabilities + record TypedDicts
│   ├── errors.py            # KnowledgeError / KnowledgeCapabilityError / KnowledgePathError
│   ├── knowledgebuilder.py  # KnowledgeBuilder (exposes capability-gated KB tools to agents)
│   ├── document.py          # DocumentKnowledgeBase (store composition, writability folding)
│   ├── store/               # Storage axis: bytes at paths
│   │   ├── base.py          # DocumentStore ABC + from_uri()
│   │   ├── local.py         # LocalDocumentStore
│   │   └── s3.py            # S3DocumentStore (boto3)
│   ├── okf/                 # Representation axis: Open Knowledge Format
│   │   ├── manager.py       # OKFManager (search/fetch/browse/write over a store)
│   │   ├── model.py         # OKFConcept / OKFBundle / TrustTier / DiagnosticCode
│   │   ├── parser.py        # OKFParserUtil (pure text -> concepts)
│   │   ├── roles.py         # OKFRole / OKFAssignment / OKFRoleRegistry (config -> permissions)
│   │   ├── capability.py    # OKFCapabilityManager (the only reader of the `okf` config block)
│   │   ├── prompts.py       # OKFPromptComposer (per-role mandates + the navigation protocol)
│   │   └── tools.py         # OKFToolFactory (the per-agent SystemTool closures)
│   ├── chroma.py            # ChromaDB (vector)
│   ├── neo4j.py             # Neo4j (graph)
│   └── starburst.py         # Starburst/Trino (read-only SQL)
├── guardrail/               # Guardrail providers
│   ├── guardrail.py         # Factory + base
│   ├── openai.py            # OpenAI guardrails
│   ├── bedrock.py           # AWS Bedrock guardrails
│   └── walledai.py          # Walled AI guardrails (safety + PII redaction)
├── trace/                   # Observability
│   ├── base.py              # BaseTrace (+ optional, non-abstract fetch_spans(query))
│   ├── trace.py             # Trace factory (+ Trace.fetch_spans + fetch_traces facade: TraceQuery or keyword filters)
│   ├── fetch.py             # SpanKind, SpanStatus, TraceQuery, SpanUsage, FetchedSpan, FetchedTrace, OTelSpanClassifier (provider-neutral read model); TraceFetcher (internal base of the built-in fetchers)
│   ├── testing.py           # TraceFetchContract conformance suite (imports pytest; test code only)
│   ├── langfuse/            # Langfuse adapter (+ fetch.py: v2 observations API; runners flush on AWS Lambda)
│   ├── openllmetry/         # OpenLLMetry adapter (+ fetch.py: Traceloop warehouse REST API)
│   ├── logfire/             # Pydantic Logfire adapter (+ fetch.py: SQL Query API, needs LOGFIRE_READ_TOKEN)
│   └── cloudwatch/          # AWS CloudWatch adapter (OpenTelemetry → X-Ray OTLP, SigV4-signed; + fetch.py: Logs Insights on aws/spans)
├── sandbox/                 # Sandbox capability (execute code/commands in an isolated env)
│   ├── base.py              # Sandbox, SandboxProvider ABCs
│   ├── model.py             # SandboxCapabilities, SandboxResult, SandboxSession, policy/principal
│   ├── errors.py            # SandboxError hierarchy
│   ├── manager.py           # ExecutionManager (profile routing, sessions, fail-closed enforcement)
│   ├── factory.py           # SandboxProviderFactory + ExecutionBrokerFactory
│   ├── principal.py         # PrincipalResolver, AgentPrincipalResolver
│   ├── tools.py             # Eight agent-facing system tools (+ conditional install_packages)
│   ├── permission.py        # SandboxPermissionGuard, PermissionAuditContext (languages / package installs)
│   ├── packages.py          # PackageSpecRule ABC, python/node rules, PackageSpecRuleFactory, PackageInstaller
│   ├── hooks.py             # SandboxPreHook (task-completion ingestion)
│   ├── testing.py           # FakeSandboxProvider + SandboxProviderContract (BYO test suite)
│   ├── providers/           # local_subprocess, docker, kubernetes, e2b, daytona, ec2_ssm, boxd;
│   │                        #   process.py: ProcessKiller (env-marker kill for docker/kubernetes)
│   └── broker/              # embedded, thread, queue flavors + BrokerWorkerCore + QueueBrokerWorker
├── cost/                    # Cost management (#954): every model call through an LLM gateway as the run's user
│   ├── model.py             # Budget, BudgetChange, Attribution, UserKey, KeyRecord, UsageQuery/UsageReport/ModelUsage, UsageCursor
│   ├── errors.py            # UnsupportedCapabilityError, UsageRetrievalError, GatewayAttributionError
│   ├── attribution.py       # AttributionResolver (user_id_of: issuer|subject; current(): the run in progress)
│   ├── manager.py           # CostManager (process singleton: gateway, key store, key manager, authorizer)
│   ├── client.py            # GatewayLiteLLM (the only gateway call path) + GatewayLiteLLMModule (litellm stand-in, rebound)
│   ├── budget.py            # BudgetChangeAuthorizer ABC + BudgetChangeAuthorizerFactory (no built-in rule)
│   ├── handler.py           # CostRESTRequestHandler (/api/v1/cost/budgets, /api/v1/cost/usage; lazily exported)
│   ├── testing.py           # LLMGatewayContract, UserKeyStoreContract, BudgetChangeAuthorizerContract (BYO test suites)
│   ├── gateway/             # LLMGateway ABC + factory (base.py), litellm.py, agentgateway.py
│   └── keys/                # UserKeyStore ABC + factory (store.py), in_memory, redis_like/redis/valkey, dynamodb;
│                            #   manager.py: UserKeyManager (get-or-create, pending/active, forget)
├── schedule/                # Scheduling capability (deferred + recurring chat execution)
│   ├── model.py             # ScheduledTask, ScheduledTaskPage, ScheduleStatus, occurrence tokens
│   ├── errors.py            # ScheduleError
│   ├── manager.py           # ScheduleManager (validation, ownership, trigger bodies, recording)
│   ├── timing.py            # OccurrenceCalculator (at/cron/timezone interpretation)
│   ├── handler.py           # ScheduleRESTRequestHandler (management routes; lazily exported)
│   ├── tools.py             # The five agent-facing system tools
│   ├── provider/            # ScheduleProvider ABC + factory; local, eventbridge
│   └── store/               # ScheduleStore ABC + builder; in_memory, redis, valkey, dynamodb
├── secret/                  # Secret resolution (env -> cache -> provider)
│   ├── base.py              # SecretProvider ABC
│   ├── manager.py           # SecretManager (current(), get/invalidate/clear)
│   ├── cache.py             # SecretCache (TTL'd provider hits)
│   ├── factory.py           # SecretProviderFactory
│   ├── errors.py            # SecretError, SecretNotFoundError
│   ├── testing.py           # SecretProviderContract (BYO test suite)
│   └── providers/           # env, aws_ssm, kubernetes
├── cli/                     # CLI interface
│   └── cli.py               # Interactive CLI
├── identity/                # Identity (#603): who a request acts as, and what it may do
│   ├── errors.py            # AuthenticationError
│   ├── authz/               # Authorizer ABC + Decision (base.py), AuthorizerFactory, StaticAuthorizer with
│   │                        #   GrantTable/ToolPolicyTable/SubjectMatcher (static.py), AccessGate (gate.py),
│   │                        #   testing.py (AuthorizerContract)
│   ├── credential/          # Credentials: store.py (CredentialStore, CredentialCipher, CredentialStoreFactory),
│   │                        #   in_memory.py, redis_like.py, redis.py, valkey.py, dynamodb.py, testing.py (CredentialStoreContract)
│   ├── registry/            # Store-backed agent registries: base.py (StoreBackedAgentRegistry), redis_like.py,
│   │                        #   redis.py, valkey.py, dynamodb.py, testing.py (AgentRegistryContract)
│   └── provider/            # IdentityProvider ABC + RequestContext (base.py), RequestAuthenticator (request.py),
│                            #   IdentityProviderFactory, static/oidc/cognito/entra/firebase, roles.py, testing.py (contract suites)
├── skills/                  # Bundled end-user skills (ak-init, ak-build, ak-test, ...)
├── test/                    # Test automation
└── core/multimodal/         # Multimodal support
    ├── factory.py            # MultimodalPreHookFactory (NoOp when disabled)
    ├── hooks.py              # MultimodalPreHook (describe + save + inject)
    ├── tools.py              # AnalyzeAttachmentsTool (SystemTool)
    └── storage/              # Pluggable attachment stores
        ├── base.py            # AttachmentStore ABC, AttachmentData
        ├── storage_manager.py # AttachmentStorageManager (high-level API)
        ├── in_memory.py       # InMemoryAttachmentStore
        ├── redis.py           # RedisAttachmentStore
        ├── dynamodb.py        # DynamoDBAttachmentStore
        └── session_cache.py   # SessionNonVolatileCacheAttachmentStore (legacy)
```
