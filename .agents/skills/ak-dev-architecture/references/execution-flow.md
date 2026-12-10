# Execution Flow

Reference file of `ak-dev-architecture`. Its `SKILL.md` says when to read this file.

Chat surfaces enter through their layer first (see the chat execution layering diagram in `core-abstractions.md`): REST and
deployment adapters via the ChatService presentation wrappers, the thread handler via the ChatService
execution core with a prebuilt request list, messaging integrations via the pipeline queue (their
adapter builds the request list at the edge and the Agent Runner executes it), A2A and MCP via the
pipeline queue too (their executors enqueue through `RestHandler.request` with a `protocol` tag and
poll the response store for the one whole reply, #780), and the CLI via AgentService directly. From
AgentService down, the pipeline is identical everywhere:

```
User Input
    → AgentService.run(prompt) / run_multi(requests)
        → AgentRequestText(prompt=prompt)
        → Runtime.run(agent, session, requests)
            → async with session:                    # acquire lock, set context
            → PreHooks (agent hooks, then system)    # guardrails, multimodal, RAG, etc.
            → agent.runner.run(agent, session, requests)  # framework execution
            → PostHooks (system, then agent hooks)   # output guardrails
            → session_store.store(session)           # persist state
            → clear volatile cache                   # cleanup
        → AgentReply
    → response text
```

### Streaming Execution Flow

```
User Input
    → AgentService.stream_multi(requests)
        → Runtime.stream(agent, session, requests)
            → async with session:                    # acquire lock, set context
            → PreHooks (agent hooks, then system)    # halt → yield StreamChunk(error, done=True)
            → agent.runner.stream(agent, session, requests)  # async generator of StreamEvents
                → for every event: PostHook.on_stream_event()  # pass, rewrite, drop, or emit a list
                → yield StreamChunk(delta=..., event=...)  # delta set only for TextDelta, taken from the emitted event
                → on StreamHalt: closes for open boundaries, then StreamChunk(error=..., done=True), session NOT stored
            → session_store.store(session)           # persist state
            → yield StreamChunk(done=True)
            → clear volatile cache                   # cleanup
    → REST: SSE (`text/event-stream`) when execution.mode=rest_sync + execution.message_type=delta (`is_sse`)
    → AWS Lambda serverless (async + delta; the REST router refuses rest_sync + delta at init): each StreamChunk sent as a separate SQS/WebSocket `STREAM_CHUNK` message
    → AWS ECS containerized (async + delta): queue mode: `StreamAgentRunner` fans out one SQS output message per
      chunk, `ResponseHandler` broadcasts each as `STREAM_CHUNK`; direct mode: `ECSWebSocketRequestHandler`
      broadcasts chunks inline via `ChatService.process_stream_chat_async`
```

Every consumer above sees chunks **as the run produces them**, async and sync alike: the sync surfaces
drive the same async generator through `iterate_async_sync` (see the ChatService section of `core-abstractions.md`, #741).

### Multimodal Execution Flow

When multimodal is enabled and the request contains images/files:

```
User Input (text + image/file)
    → Runtime.run(agent, session, requests)
        → MultimodalPreHook.on_run()
            → Describe attachments via vision LLM (LiteLLM)
            → Save binary data to storage backend
            → Replace requests: drop images/files, inject metadata into text
        → agent.runner.run(agent, session, modified_requests)
            → Agent sees text with attachment IDs + descriptions
            → Agent may call analyze_attachments(ids, prompt) for details
                → Retrieves binary from storage, calls LLM, returns analysis text
        → PostHooks
    → AgentReply (no binary data in conversation history)
```
