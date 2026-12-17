"""The ``execution`` section: the execution mode, the queues, the response store and realtime."""

from collections.abc import Mapping
from typing import Any, ClassVar

from pydantic import BaseModel, Field, model_validator

from ..model import ExecutionMode
from ..util.factory import AKConfigError
from .backends import _DynamoDBConfig, _RedisConfig, _ValkeyConfig


class _ResponseStoreRedisConfig(_RedisConfig):
    prefix: str = Field(default="ak:responses:", description="Key prefix for Redis response storage")


class _ResponseStoreValkeyConfig(_ValkeyConfig):
    prefix: str = Field(default="ak:responses:", description="Key prefix for Valkey response storage")


class _ResponseStoreDynamoDBConfig(_DynamoDBConfig):
    table_name: str | None = Field(
        default=None,
        description="DynamoDB table name for session storage.",
    )


class _ResponseStoreConfig(BaseModel):
    type: str = Field(
        default=None,
        description="Response store backend: a built-in short name (in_memory, redis, valkey, dynamodb) or a dotted path to a ResponseStore subclass",
    )
    retry_count: int = Field(default=5, description="Number of retry attempts for response store reads")
    delay: float = Field(default=5, description="Delay in seconds between response store reads retry attempts")
    redis: _ResponseStoreRedisConfig | None = None
    valkey: _ResponseStoreValkeyConfig | None = None
    dynamodb: _ResponseStoreDynamoDBConfig | None = None


class _InputQueueConfig(BaseModel):
    url: str = Field(default=None, description="Input queue URL (sqs: queue URL; servicebus: https://<namespace>.servicebus.windows.net/<queue>)")
    max_receive_count: int = Field(
        default=3, description="Maximum number of times a message can be received from input queue before being treated as permanently failed"
    )
    no_of_consumers: int = Field(
        default=5,
        description=(
            "Number of independent consumer threads that each poll the input queue in a continuous "
            "loop. Used by the in-process pipeline (agent-runner worker threads) and by ECS "
            "containerized deployments; not used in serverless (Lambda) mode, which has no consumer "
            "threads. Override via env var AK_EXECUTION__QUEUES__INPUT__NO_OF_CONSUMERS."
        ),
    )


class _OutputQueueConfig(BaseModel):
    url: str = Field(default=None, description="Output queue URL (sqs: queue URL; servicebus: https://<namespace>.servicebus.windows.net/<queue>)")
    max_receive_count: int = Field(
        default=3, description="Maximum number of times a message can be received from output queue before being treated as permanently failed"
    )
    no_of_consumers: int = Field(
        default=2,
        description=(
            "Number of independent consumer threads that each poll the output queue in a continuous "
            "loop. Used by the in-process pipeline (response-handler worker threads) and by ECS "
            "containerized deployments; not used in serverless (Lambda) mode, which has no consumer "
            "threads. Override via env var AK_EXECUTION__QUEUES__OUTPUT__NO_OF_CONSUMERS."
        ),
    )


class _InMemoryQueueConfig(BaseModel):
    ack_wait: float = Field(
        default=300.0,
        description=(
            "Seconds an unacknowledged in-memory message stays invisible before redelivery. "
            "Redelivery rescues stuck worker threads; keep this above your longest expected agent run "
            "or a slow run will be executed again."
        ),
    )
    dedup_window: float = Field(default=300.0, description="Seconds within which a repeated message_deduplication_id is dropped")


class _KafkaQueueConfig(BaseModel):
    bootstrap_servers: str = Field(default="localhost:9092", description="Kafka bootstrap servers (host:port, comma-separated)")
    input_topic: str = Field(default="agent-input", description="Topic carrying chat requests")
    output_topic: str = Field(default="agent-output", description="Topic carrying agent replies")
    group_id: str = Field(
        default="agent-kernel",
        description="Consumer group id prefix; the input and output consumers append their queue name to it",
    )
    dlq_suffix: str = Field(
        default=".dlq",
        description="Suffix appended to a topic name for its dead-letter topic, where permanently failed records are routed",
    )
    retry_backoff: float = Field(default=2.0, description="Seconds to wait before an in-process retry of a failed record")
    delivery_timeout: float = Field(default=30.0, description="Seconds to wait for the broker to confirm a produced message before failing the send")
    metadata_timeout: float = Field(
        default=5.0,
        description="Seconds to wait for topic metadata during the startup partition-capacity check (the check is skipped on timeout)",
    )
    client_config: dict[str, Any] = Field(
        default_factory=dict,
        description="Passthrough settings merged into the confluent-kafka producer and consumer configs (SASL, TLS, tuning)",
    )


class _NatsQueueConfig(BaseModel):
    url: str = Field(default="nats://localhost:4222", description="NATS server URL (comma-separated for a cluster)")
    input_stream: str = Field(default="AGENT_REQUESTS", description="JetStream stream carrying chat requests")
    input_subject_prefix: str = Field(default="chat.req", description="Subject prefix for chat requests")
    output_stream: str = Field(default="AGENT_REPLIES", description="JetStream stream carrying agent replies")
    output_subject_prefix: str = Field(default="chat.out", description="Subject prefix for agent replies")
    partitions: int = Field(
        default=32,
        description=(
            "Number of partition subjects per stream, each served by its own durable consumer. Sessions hash to a "
            "partition, so this caps how many messages can be in flight at once: keep it at or above "
            "no_of_consumers x replicas. Changing it re-maps sessions, so size it up front (idle partitions cost "
            "almost nothing)."
        ),
    )
    ack_wait: float = Field(
        default=300.0,
        description=(
            "Seconds the server waits for an acknowledgement before redelivering. Must exceed your longest agent "
            "turn: a turn that outlives it is redelivered and executed a second time."
        ),
    )
    retry_backoff: float = Field(default=2.0, description="Seconds to delay a redelivery after a failed message (nak delay)")
    duplicate_window: float = Field(default=300.0, description="Seconds within which a repeated dedup id is dropped by the stream (SQS parity)")
    max_age: float = Field(
        default=86400.0,
        description="Seconds before an unconsumed message is discarded. A safety net: work-queue messages are otherwise kept forever",
    )
    request_timeout: float = Field(default=10.0, description="Seconds to wait for a NATS request (publish, ack, management call) to complete")
    auto_provision: bool = Field(
        default=False,
        description=(
            "Create the streams and per-partition consumers at startup if missing. Convenient for local and dev "
            "clusters; leave false in production, where the objects are managed declaratively (NACK CRs) and a "
            "missing object should fail loudly instead of being created with defaults."
        ),
    )


class _PubSubQueueConfig(BaseModel):
    project_id: str | None = Field(
        default=None,
        description="GCP project that owns the topics and subscriptions. Unset uses the project of Application Default Credentials",
    )
    input_topic: str = Field(default="agent-input", description="Topic carrying chat requests")
    input_subscription: str = Field(
        default="agent-input",
        description="Subscription the agent runner pulls chat requests from. Must have message ordering enabled",
    )
    output_topic: str = Field(default="agent-output", description="Topic carrying agent replies")
    output_subscription: str = Field(
        default="agent-output",
        description="Subscription the response handler pulls replies from. Must have message ordering enabled",
    )
    dlq_suffix: str = Field(
        default="-dlq",
        description="Suffix appended to a topic name for its dead-letter topic, where permanently failed messages are copied",
    )
    ack_wait: float = Field(
        default=300.0,
        description=(
            "Seconds a fetched message stays leased before Pub/Sub redelivers it. Must exceed your longest agent turn: "
            "a turn that outlives it is redelivered and executed a second time."
        ),
    )
    request_timeout: float = Field(default=10.0, description="Seconds to wait for a Pub/Sub call (publish, ack, admin) to complete")
    auto_provision: bool = Field(
        default=False,
        description=(
            "Create the topics, dead-letter topics and subscriptions at startup if missing. For the emulator and dev only; "
            "leave false in production, where Terraform owns them and a missing object should fail loudly."
        ),
    )


class _ServiceBusQueueConfig(BaseModel):
    ack_wait: float = Field(
        default=300.0,
        description=(
            "Seconds a received message's session lock is renewed while the agent works: at least ack_wait, "
            "and up to 2 x ack_wait for a message taken on a freshly accepted session. After that the lock "
            "lapses and the message is redelivered (within the queue's lock duration). Keep it above your "
            "longest agent turn, or a slow turn runs twice."
        ),
    )
    connection_string: str | None = Field(
        default=None,
        description=(
            "Service Bus connection string, for the local emulator and development only. Unset uses Azure "
            "managed identity (DefaultAzureCredential) against the namespace in input.url / output.url."
        ),
    )


class _QueuesConfig(BaseModel):
    type: str = Field(
        description=(
            "Queue transport: in_memory | sqs | kafka | nats | pubsub | servicebus, or a dotted path to a QueueTransport "
            "subclass. Mandatory whenever this block is declared: the transport decides the "
            "deployment topology, so it is declared by the application rather than inferred from "
            "whichever queue coordinates a deployment happens to inject. Omitting the whole block "
            "leaves the single-process 'in_memory' transport."
        ),
    )
    input: _InputQueueConfig = Field(default_factory=_InputQueueConfig, description="Input queue configuration for queue execution mode")
    output: _OutputQueueConfig = Field(default_factory=_OutputQueueConfig, description="Output queue configuration for queue execution mode")
    in_memory: _InMemoryQueueConfig | None = Field(default=None, description="in_memory transport settings")
    kafka: _KafkaQueueConfig | None = Field(default=None, description="kafka transport settings")
    nats: _NatsQueueConfig | None = Field(default=None, description="nats transport settings")
    pubsub: _PubSubQueueConfig | None = Field(default=None, description="pubsub (Google Cloud Pub/Sub) transport settings")
    servicebus: _ServiceBusQueueConfig | None = Field(default=None, description="servicebus transport settings")
    batch_size: int | None = Field(
        default=None,
        description=(
            "NOT used in serverless deployments"
            "Max number of messages fetched per SQS receive call, common to input and output queues. "
            "Only used by ECS containerized deployments — never set for serverless (Lambda) mode, which "
            "controls batch size via the Event Source Mapping instead. "
            "Controlled by the Terraform deployment via env var AK_EXECUTION__QUEUES__BATCH_SIZE — do not set in config.yaml."
        ),
    )


class _RealtimeConfig(BaseModel):
    """Realtime-mode playback pacing.

    Outbound model audio is paced so the edge holds ``playback_lead_ms`` of audio ahead of
    wall-clock. A larger lead absorbs the per-chunk latency and jitter of a store-and-forward
    broker (SQS adds more than Kafka/NATS), trading a little added latency for smoother playback;
    a small lead is right for a low-latency transport. Only read when ``execution.mode`` is
    ``realtime``.
    """

    playback_lead_ms: int = Field(
        default=50,
        ge=0,
        description="Audio buffered ahead of playback at the edge, in milliseconds (higher = smoother over higher-latency transports)",
    )
    input_batch_ms: int = Field(
        default=100,
        ge=0,
        description="Mic audio batched into this many milliseconds per input-queue message; 0 passes every frame through (lowest input latency, many more messages)",
    )


class _ExecutionConfig(BaseModel):
    #: Removed ``execution.mode`` value -> the clause naming what to use instead. ``rest_sync`` and
    #: ``async`` name two each: the old value alone never said which half of the pair was meant, and
    #: guessing would quietly turn a streaming deployment into a whole-reply one.
    REMOVED_MODES: ClassVar[Mapping[str, str]] = {
        "stream": "use rest_streaming (SSE over REST) or websocket_streaming (chunks over WebSocket)",
        "rest_sync": "use rest (one JSON reply) or rest_streaming (SSE)",
        "rest_async": "use rest_polling",
        "async": "use websocket (one message per reply) or websocket_streaming (one per chunk)",
    }
    MESSAGE_TYPE_REMOVED_MESSAGE: ClassVar[str] = (
        "execution.message_type was removed: the execution.mode name now carries it. Use mode "
        "rest_streaming for SSE, websocket_streaming for chunks over WebSocket, or rest / websocket / "
        "rest_polling for one whole reply (env: AK_EXECUTION__MODE, AK_EXECUTION__MESSAGE_TYPE)"
    )

    #: Modes delivering one message per chunk. Realtime is deliberately absent: it streams, but has
    #: its own runner and delivery, so a voice turn must never reach the token-streaming path.
    _STREAMING_MODES: ClassVar[frozenset[ExecutionMode]] = frozenset({ExecutionMode.REST_STREAMING, ExecutionMode.WEBSOCKET_STREAMING})
    _WEBSOCKET_MODES: ClassVar[frozenset[ExecutionMode]] = frozenset({ExecutionMode.WEBSOCKET, ExecutionMode.WEBSOCKET_STREAMING})

    mode: ExecutionMode | None = Field(
        default=None,
        description=(
            "Invocation mode, one name per working reply mode: rest (REST, wait for one JSON reply), "
            "rest_streaming (REST, SSE chunks), rest_polling (REST, submit then poll), websocket (one "
            "WebSocket message per reply), websocket_streaming (one WebSocket message per chunk), "
            "realtime (persistent realtime sockets, e.g. the LiveKit voice edge). Unset runs as rest."
        ),
    )
    # The default carries the transport type explicitly: `type` is mandatory inside a declared
    # queues block, and a config that declares no block at all still runs single-process on the
    # in-process pipeline, whose topology needs no queue coordinates.
    queues: _QueuesConfig | None = Field(
        default_factory=lambda: _QueuesConfig(type="in_memory"),
        description="Queue transport and queue settings for queue-based execution",
    )
    response_store: _ResponseStoreConfig | None = Field(
        default=None,
        description="Response storage for the queue-backed REST modes (rest, rest_streaming, rest_polling); the websocket modes push replies and do not use it",
    )
    realtime: _RealtimeConfig = Field(
        default_factory=_RealtimeConfig,
        description="Realtime execution playback pacing (used only when execution.mode is realtime)",
    )

    @model_validator(mode="before")
    @classmethod
    def _reject_removed_settings(cls, data: Any) -> Any:
        """Fail each removed spelling with the name that replaced it, not a bare enum error.

        This runs ``before`` rather than ``after`` because the incoming data is the only place a
        deleted field is still visible: the model does not forbid extra keys, so by the ``after``
        stage ``message_type`` has been dropped in silence. Environment variables land here too
        (``AK_EXECUTION__MESSAGE_TYPE`` arrives as a ``message_type`` key), so one check covers
        YAML and the environment. ``AKConfigError`` is not a ``ValueError``, so pydantic re-raises
        it unchanged and the caller sees the migration message rather than a validation wrapper.
        """
        if not isinstance(data, dict):
            return data
        # Checked first: a config carrying both gets told about the setting that no longer exists,
        # which is the message explaining the new naming.
        if "message_type" in data:
            raise AKConfigError(cls.MESSAGE_TYPE_REMOVED_MESSAGE)
        mode = data.get("mode")
        replacement = cls.REMOVED_MODES.get(mode) if isinstance(mode, str) else None
        if replacement:
            raise AKConfigError(f"execution.mode '{mode}' was removed: {replacement} (env: AK_EXECUTION__MODE)")
        return data

    @property
    def is_websocket(self) -> bool:
        """Replies are delivered over WebSocket."""
        return self.mode in self._WEBSOCKET_MODES

    @property
    def is_delta(self) -> bool:
        """Replies are token-streamed as chunks by ``StreamAgentRunner``."""
        return self.mode in self._STREAMING_MODES

    @property
    def is_sse(self) -> bool:
        """Replies streamed over REST as SSE (``rest_streaming``)."""
        return self.mode == ExecutionMode.REST_STREAMING
