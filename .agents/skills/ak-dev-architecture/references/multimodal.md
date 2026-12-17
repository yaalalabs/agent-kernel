# Multimodal (`ak-py/src/agentkernel/core/multimodal/`)

Reference file of `ak-dev-architecture`. Its `SKILL.md` says when to read this file.

Provides image and file attachment support via a pluggable storage and PreHook architecture. When enabled, attachments are automatically processed, described via a vision LLM, and stored outside the session to prevent memory bloat.

### Key Components

- **`MultimodalPreHook`** (`hooks.py`): System `PreHook` that intercepts `AgentRequestImage` / `AgentRequestFile` entries, calls a vision LLM (via LiteLLM) for a brief description, saves binary data to a storage backend, strips consumed attachments from the request list, and injects attachment metadata (IDs + descriptions) into the last `AgentRequestText`. Source-form classification lives in `AttachmentSource` (`core/multimodal/source.py`, spec #523 §8, extended to the thread path by #669) and is shared by **both** paths, so a form one handles and the other mishandles is structurally impossible: bare base64 and base64 `data:` URIs are described and stored; `http://`/`https://`/`s3://` references and non-base64 `data:` URIs are **not** fetched or stored (no network I/O/SSRF exposure in a system pre-hook) and are left on the request list so the adapter resolves them itself. Thread mode adds one thing on top of the same verdict: `ConversationThreadManager.store_attachments` gives every attachment a store record and an `attachment_id` so a thread's history is uniform — base64 as bytes, a remote reference as a `url` with no bytes and its request passed through unreplaced (a ref would be stripped before the agent runs)
- **`MultimodalPreHookFactory`** (`factory.py`): Returns `MultimodalPreHook` when `config.multimodal.enabled` is `True`, otherwise a `NoOpPreHook`
- **`AnalyzeAttachmentsTool`** (`tools.py`): A `SystemTool` auto-registered on all agents when multimodal is enabled. Lets the agent retrieve and analyze stored attachments (images and PDFs) on demand via the `analyze_attachments(attachment_ids, prompt)` function
- **`AttachmentStorageManager`** (`storage/storage_manager.py`): High-level API that delegates to the configured `AttachmentStore` backend. Generates UUIDs for attachment IDs and serializes `AttachmentData` dicts
- **`AttachmentStore`** (`storage/base.py`): Abstract base with `save()`, `get()`, `delete()` methods
- **`AttachmentData`** (`storage/base.py`): Dataclass: `id`, `type`, `data` (base64; empty when `url` is set), `name`, `mime_type`, `description`, `timestamp`, `url` (a remote reference recorded without its bytes — a reader wanting bytes checks `url` first rather than trusting `data`)

### Storage Backends

| Backend | Class | Module | Key traits |
|---------|-------|--------|------------|
| In-memory | `InMemoryAttachmentStore` | `storage/in_memory.py` | `ClassVar` dict, ephemeral, zero setup |
| Redis | `RedisAttachmentStore` | `storage/redis.py` | Persistent, TTL, shared `RedisDriver` (lazy connect, retry, ping/reconnect) |
| DynamoDB | `DynamoDBAttachmentStore` | `storage/dynamodb.py` | Serverless/AWS, TTL via `expiry_time`; `_put` refuses an item over `MAX_ITEM_BYTES` (400 KB) with a `ValueError` before writing |
| Session cache | `SessionNonVolatileCacheAttachmentStore` | `storage/session_cache.py` | Legacy, stores in `nv_cache` (not recommended) |

### Execution Flow

```
User sends {text + image/file}
  → MultimodalPreHook.on_run()
    → AttachmentSource.extract()                  # classify source form (shared with the thread path)
    → is_base64 (bare base64 or data:<mime>;base64,<payload>):
        → _describe_attachment_briefly()          # Vision LLM via LiteLLM
        → AttachmentStorageManager.save_attachment()  # store binary
        → Strip AgentRequestImage/AgentRequestFile from requests
    → not is_base64 (http(s):// / s3:// / non-base64 data: URI):
        → Leave the request on the list undescribed; adapter resolves it
    → Inject "[Attached Images/Files:]\n- <id>: <description>" into last AgentRequestText
  → Agent sees text with attachment metadata (+ any undescribed remote/data URIs)
  → Agent calls analyze_attachments(ids, prompt) when detailed analysis is needed
    → AttachmentStorageManager.get_attachment_data()
    → LiteLLM vision call with binary + user prompt
    → Returns analysis text (clean for conversation history)
```

### Configuration (`_MultimodalConfig` in `core/config/multimodal.py`)

```yaml
multimodal:
  enabled: true
  storage_type: in_memory        # in_memory | redis | dynamodb | session_cache
  max_attachments: 20
  description_max_length: 200
  description_model: gpt-6-luna  # LiteLLM model for brief descriptions (PreHook)
  analysis_model: gpt-6-luna     # LiteLLM model for detailed analysis (tool)
  redis:
    url: "redis://localhost:6379"
    ttl: 604800
    prefix: "ak:attachments:"
  dynamodb:
    table_name: "ak-attachments"
    ttl: 604800
```
