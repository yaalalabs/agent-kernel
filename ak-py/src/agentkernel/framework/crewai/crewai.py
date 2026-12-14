import logging
from collections.abc import AsyncGenerator, Callable, Mapping
from datetime import datetime
from typing import Any, ClassVar
from uuid import uuid4

from crewai import Agent, Crew, Memory, Task
from crewai.hooks.dispatch import InterceptionPoint, get_global_hook_list
from crewai.hooks.tool_hooks import ToolCallHookContext, get_after_tool_call_hooks, register_after_tool_call_hook
from crewai.memory import MemoryRecord, ScopeInfo
from crewai.memory.storage.backend import StorageBackend as Storage
from crewai.tools import tool as crewai_tool
from crewai.tools.agent_tools.base_agent_tools import BaseAgentTool
from crewai.types.streaming import StreamChunkType
from crewai.utilities.string_utils import sanitize_tool_name
from pydantic import BaseModel

from ...core import Agent as BaseAgent
from ...core import Module, Runner, Runtime, Session, ToolBuilder, ToolContext, ToolGate
from ...core.config import AKConfig
from ...core.event import MessageEnd, MessageStart, StreamEvent, TextDelta, ToolCallArgs, ToolCallEnd, ToolCallStart
from ...core.model import AgentReply, AgentReplyAny, AgentReplyText, AgentRequest, AgentRequestAny, AgentRequestText
from ...core.util.error_util import user_facing_error_message
from ...trace import Trace

FRAMEWORK = "crewai"
# CrewAI sends structured output through instructor over litellm.completion itself, around the LLM gateway (#954).
STRUCTURED_OUTPUT_REFUSED = (
    "CrewAI structured output can't be used with cost management: CrewAI sends it through instructor, around the LLM "
    "gateway. Remove output_pydantic / output_json / response_model, or parse the text reply yourself."
)


class CrewAISession(Storage):
    """
    CrewAISession class provides a session for CrewAI based agents.
    """

    def __init__(self):
        """
        Initializes a CrewAISession instance.
        """
        self._items: list[MemoryRecord] = []
        self._log = logging.getLogger("ak.crewai.session")

    @staticmethod
    def _normalize_scope(scope: str | None) -> str:
        if not scope:
            return "/"
        normalized = scope if scope.startswith("/") else f"/{scope}"
        return normalized.rstrip("/") or "/"

    @classmethod
    def _is_in_scope(cls, record_scope: str, scope_prefix: str | None) -> bool:
        if scope_prefix is None:
            return True
        normalized_scope = cls._normalize_scope(record_scope)
        normalized_prefix = cls._normalize_scope(scope_prefix)
        return normalized_prefix == "/" or normalized_scope == normalized_prefix or normalized_scope.startswith(f"{normalized_prefix}/")

    @staticmethod
    def _metadata_matches(record: MemoryRecord, metadata_filter: dict[str, Any] | None) -> bool:
        if metadata_filter is None:
            return True
        return all(record.metadata.get(key) == value for key, value in metadata_filter.items())

    def save(self, records: list[MemoryRecord]) -> None:
        """
        Saves memory records to the session.
        :param records: The memory records to save.
        """
        self._log.debug(f"save: {records}")
        for record in records:
            stored = record.model_copy(deep=True)
            for index, existing in enumerate(self._items):
                if existing.id == stored.id:
                    self._items[index] = stored
                    break
            else:
                self._items.append(stored)

    def search(
        self,
        query_embedding: list[float],
        scope_prefix: str | None = None,
        categories: list[str] | None = None,
        metadata_filter: dict[str, Any] | None = None,
        limit: int = 10,
        min_score: float = 0.0,
    ) -> list[tuple[MemoryRecord, float]]:
        """
        Searches for memory records in the session.
        :param query_embedding: Embedding vector for the query.
        :param scope_prefix: Optional scope prefix to filter by.
        :param categories: Optional categories to filter by.
        :param metadata_filter: Optional metadata filter.
        :param limit: Maximum number of results to return.
        :param min_score: Minimum similarity score threshold.
        :return: Matching memory records with similarity scores.
        """
        self._log.debug(f"search: {scope_prefix}, {categories}, {metadata_filter}, {limit}, {min_score}")
        if limit <= 0:
            return []

        results: list[tuple[MemoryRecord, float]] = []
        for record in self._items:
            if not self._is_in_scope(record.scope, scope_prefix):
                continue
            if categories and not all(category in set(record.categories) for category in categories):
                continue
            if not self._metadata_matches(record, metadata_filter):
                continue

            if not query_embedding or not record.embedding:
                score = 1.0
            else:
                length = min(len(query_embedding), len(record.embedding))
                query = query_embedding[:length]
                embedding = record.embedding[:length]
                dot = sum(left * right for left, right in zip(query, embedding))
                query_norm = sum(value * value for value in query) ** 0.5
                embedding_norm = sum(value * value for value in embedding) ** 0.5
                score = 0.0 if query_norm == 0 or embedding_norm == 0 else dot / (query_norm * embedding_norm)

            if score >= min_score:
                results.append((record.model_copy(deep=True), score))

        results.sort(key=lambda item: (item[1], item[0].created_at), reverse=True)
        return results[:limit]

    def reset(self, scope_prefix: str | None = None) -> None:
        """
        Resets the session by clearing all items.
        :param scope_prefix: Optional scope prefix to reset.
        """
        self._log.debug(f"reset: {scope_prefix}")
        if scope_prefix is None:
            self._items = []
            return
        self._items = [record for record in self._items if not self._is_in_scope(record.scope, scope_prefix)]

    def list_scopes(self, parent: str = "/") -> list[str]:
        """
        Lists immediate child scopes under the parent scope.
        :param parent: Parent scope path.
        :return: Immediate child scope paths.
        """
        normalized_parent = self._normalize_scope(parent)
        children: set[str] = set()
        for record in self._items:
            scope = self._normalize_scope(record.scope)
            if normalized_parent == "/":
                remainder = scope.strip("/")
            elif scope.startswith(f"{normalized_parent}/"):
                remainder = scope[len(normalized_parent) + 1 :]
            else:
                continue
            if remainder:
                children.add(f"{normalized_parent.rstrip('/')}/{remainder.split('/')[0]}")
        return sorted(children)

    def list_categories(self, scope_prefix: str | None = None) -> dict[str, int]:
        """
        Lists categories and their counts within a scope.
        :param scope_prefix: Optional scope prefix to filter by.
        :return: Mapping of category name to record count.
        """
        categories: dict[str, int] = {}
        for record in self._items:
            if not self._is_in_scope(record.scope, scope_prefix):
                continue
            for category in record.categories:
                categories[category] = categories.get(category, 0) + 1
        return categories

    def get_scope_info(self, scope: str) -> ScopeInfo:
        """
        Returns summary information for a scope.
        :param scope: Scope path.
        :return: Scope information.
        """
        normalized_scope = self._normalize_scope(scope)
        records = [record for record in self._items if self._is_in_scope(record.scope, normalized_scope)]
        categories = sorted({category for record in records for category in record.categories})
        created_at = [record.created_at for record in records]
        return ScopeInfo(
            path=normalized_scope,
            record_count=len(records),
            categories=categories,
            oldest_record=min(created_at) if created_at else None,
            newest_record=max(created_at) if created_at else None,
            child_scopes=self.list_scopes(normalized_scope),
        )

    def list_records(self, scope_prefix: str | None = None, limit: int = 200, offset: int = 0) -> list[MemoryRecord]:
        """
        Lists stored memory records.
        :param scope_prefix: Optional scope prefix to filter by.
        :param limit: Maximum number of records to return.
        :param offset: Number of records to skip.
        :return: Matching memory records.
        """
        if limit <= 0:
            return []
        records = [record for record in self._items if self._is_in_scope(record.scope, scope_prefix)]
        return [record.model_copy(deep=True) for record in records[offset : offset + limit]]

    def count(self, scope_prefix: str | None = None) -> int:
        """
        Counts stored memory records.
        :param scope_prefix: Optional scope prefix to filter by.
        :return: Number of matching records.
        """
        return len([record for record in self._items if self._is_in_scope(record.scope, scope_prefix)])

    def delete(
        self,
        scope_prefix: str | None = None,
        categories: list[str] | None = None,
        record_ids: list[str] | None = None,
        older_than: datetime | None = None,
        metadata_filter: dict[str, Any] | None = None,
    ) -> int:
        """
        Deletes matching memory records.
        :return: Number of records deleted.
        """
        remaining: list[MemoryRecord] = []
        deleted = 0
        record_id_set = set(record_ids) if record_ids else None
        for record in self._items:
            matches = self._is_in_scope(record.scope, scope_prefix)
            matches = matches and (record_id_set is None or record.id in record_id_set)
            matches = matches and (not categories or all(category in set(record.categories) for category in categories))
            matches = matches and (older_than is None or record.created_at < older_than)
            matches = matches and self._metadata_matches(record, metadata_filter)
            if matches:
                deleted += 1
            else:
                remaining.append(record)
        self._items = remaining
        return deleted

    def update(self, record: MemoryRecord) -> None:
        """
        Updates an existing memory record.
        :param record: Memory record to update.
        """
        for index, existing in enumerate(self._items):
            if existing.id == record.id:
                self._items[index] = record.model_copy(deep=True)
                return
        self._items.append(record.model_copy(deep=True))

    def get_record(self, record_id: str) -> MemoryRecord | None:
        """
        Returns a memory record by id.
        :param record_id: Memory record id.
        :return: Matching memory record, if any.
        """
        for record in self._items:
            if record.id == record_id:
                return record.model_copy(deep=True)
        return None


class _CrewAIStreamMapper:
    """
    Translates CrewAI ``StreamChunk`` objects into Agent Kernel stream events for one run.

    CrewAI exposes text and tool-call fragments, but no message boundary and no tool result, so
    message ids are generated here and a tool call is closed when text resumes or the stream ends.
    State is per-run; a ``Runner`` instance is shared across sessions.
    """

    def __init__(self):
        """
        Initializes a per-run mapper.
        """
        self._message_id: str | None = None
        self._index_ids: dict[int, str] = {}
        self._open_calls: set[str] = set()

    def events(self, chunk: Any) -> list[StreamEvent]:
        """
        Maps one CrewAI stream chunk onto zero or more AK events.
        :param chunk: A ``crewai.types.streaming.StreamChunk``.
        :return: The AK events this chunk produces.
        """
        if getattr(chunk, "chunk_type", None) == StreamChunkType.TOOL_CALL and getattr(chunk, "tool_call", None) is not None:
            return self._tool_call(chunk.tool_call)
        content = getattr(chunk, "content", None)
        if not content:
            return []
        events = self._close_calls()
        events.extend(self._open_message())
        events.append(TextDelta(message_id=self._message_id, content=content))
        return events

    def close(self) -> list[StreamEvent]:
        """
        Closes every boundary the stream left open.
        :return: The closing events.
        """
        events = self._close_calls()
        events.extend(self._close_message())
        return events

    def _open_message(self) -> list[StreamEvent]:
        if self._message_id is not None:
            return []
        self._message_id = uuid4().hex
        return [MessageStart(message_id=self._message_id)]

    def _close_message(self) -> list[StreamEvent]:
        if self._message_id is None:
            return []
        message_id, self._message_id = self._message_id, None
        return [MessageEnd(message_id=message_id)]

    def _close_calls(self) -> list[StreamEvent]:
        if not self._open_calls:
            return []
        events = [ToolCallEnd(tool_call_id=call_id) for call_id in self._open_calls]
        self._open_calls.clear()
        self._index_ids.clear()
        return events

    def _tool_call(self, tool_call: Any) -> list[StreamEvent]:
        events = self._close_message()
        index = getattr(tool_call, "index", 0)
        call_id = getattr(tool_call, "tool_id", None) or self._index_ids.get(index)
        if call_id is None:
            call_id = uuid4().hex
        self._index_ids[index] = call_id
        if call_id not in self._open_calls:
            self._open_calls.add(call_id)
            events.append(ToolCallStart(tool_call_id=call_id, name=getattr(tool_call, "tool_name", None) or ""))
        arguments = getattr(tool_call, "arguments", None)
        if arguments:
            events.append(ToolCallArgs(tool_call_id=call_id, delta=arguments))
        return events


class CrewAIRunner(Runner):
    """
    CrewAIRunner class provides a runner for CrewAI based agents.
    """

    TRANSCRIPT_KEY = f"{FRAMEWORK}_transcript"
    """
    Session data key holding the conversation transcript.
    """
    TRANSCRIPT_MAX_LINES = 20
    """
    Maximum number of transcript lines (user and assistant entries) kept in the session.
    """

    def __init__(self):
        """
        Initializes a CrewAIRunner instance.
        """
        super().__init__(FRAMEWORK)
        self._log = logging.getLogger("ak.crewai.runner")
        self._context_warned = False
        """Whether the unsupported-framework_context warning was already logged."""

    def _transcript(self, session: Session) -> list[str] | None:
        """
        Returns the conversation transcript associated with the session.
        The transcript keeps the recent user prompts and agent replies as plain text so
        follow-up prompts can be answered with deterministic conversational context,
        independent of memory embedding or recall behaviour.
        :param session: The session to retrieve the transcript for.
        :return: The transcript for the session, or None if no session is provided.
        """
        if session is None:
            return None
        transcript = session.get(self.TRANSCRIPT_KEY)
        if transcript is None:
            transcript = session.set(self.TRANSCRIPT_KEY, [])
        return transcript

    @staticmethod
    def _describe(prompt: str, transcript: list[str] | None) -> str:
        """
        Builds the task description for the prompt, prepending the recent conversation
        so the agent can resolve references to earlier turns.
        :param prompt: The current user prompt.
        :param transcript: The conversation transcript, if any.
        :return: The task description.
        """
        if not transcript:
            return prompt
        history = "\n".join(transcript)
        return f"Previous conversation:\n{history}\n\nCurrent request:\n{prompt}"

    def _memory(self, session: Session) -> Memory | None:
        """
        Returns the unified memory associated with the session.
        :param session: The session to retrieve the memory for.
        :return: The unified memory for the session, or None if the session is not provided.
        """
        if session is None:
            self._log.debug("Running without session")
            return None
        if session.get(FRAMEWORK) is None:
            self._log.debug("Creating new CrewAISession")
            previous = session.set(FRAMEWORK, CrewAISession())
        else:
            self._log.debug("Reusing existing CrewAISession")
            previous = session.get(FRAMEWORK)
        return Memory(storage=previous)

    @staticmethod
    def _prompt(requests: list[AgentRequest]) -> tuple[str, AgentReplyText | None]:
        """
        Builds the text prompt from the request list.
        :param requests: The requests to the agent.
        :return: The prompt and, when the requests cannot be served, the reply to return instead.
        """
        prompt = ""
        for req in requests:
            if isinstance(req, AgentRequestAny):  # AgentRequestAny is handled only by pre-hooks, not by the agent itself
                continue
            if isinstance(req, AgentRequestText):
                prompt = prompt + "\n" + req.prompt if prompt else req.prompt
            else:
                return prompt, AgentReplyText(
                    response="Sorry. Agent kernel CrewAI runner is unable to handle content other than text at the moment",
                    prompt=prompt,
                )
        if prompt.strip() == "":
            return prompt, AgentReplyText(response="Sorry. No valid text prompt found in the requests")
        return prompt, None

    async def _build_crew(
        self, agent: Any, session: Session, requests: list[AgentRequest], prompt: str, *, stream: bool
    ) -> tuple[Crew, list[str] | None]:
        """
        Builds the one-shot Crew for this run.
        :param agent: The CrewAI agent to run.
        :param session: The session to use for the agent.
        :param requests: The requests to the agent.
        :param prompt: The text prompt already extracted from the requests.
        :param stream: Whether the crew is being built for streaming.
        :return: The Crew and the transcript it was built from.
        """
        output_pydantic = getattr(agent, "output_pydantic", None)
        output_json = getattr(agent, "output_json", None)
        if (output_pydantic or output_json) is not None and AKConfig.get().cost is not None:
            raise ValueError(STRUCTURED_OUTPUT_REFUSED)
        # Resolved once per run: the static options with a declared factory's result merged over them.
        options = await agent.resolve_run_options(session, requests)
        memory = self._memory(session)
        if memory:
            try:
                memory.remember(content=prompt)
            except Exception as e:
                # Memory is an enrichment on top of the transcript; a failure (e.g. no
                # embedder configured) must not fail the run.
                self._log.warning(f"Unable to persist prompt to CrewAI memory, continuing without memory: {e}")
                memory = None

        transcript = self._transcript(session)
        schema = output_pydantic or output_json
        expected_output = f"A structured response conforming to the {schema.__name__} schema" if schema is not None else "An answer is plain text"
        task = Task(
            description=self._describe(prompt, transcript),
            expected_output=expected_output,
            agent=agent.agent,
            output_pydantic=output_pydantic,
            output_json=output_json,
        )
        # `verbose=False` is a default the resolved options may override; agents/tasks/memory/stream are written last.
        crew = Crew(**self._native_kwargs({"verbose": False, **options}, agents=agent.crew, tasks=[task], memory=memory, stream=stream))
        return crew, transcript

    def _warn_context_unsupported(self, session: Session) -> None:
        """
        Warns once that CrewAI has no per-run caller-state slot.
        :param session: The session whose stored context is being ignored.
        """
        # CrewAI's kickoff(inputs=...) are template-interpolation variables, not a context/state object, so
        # there is no per-run caller-state slot. Warn once, and leave the stored context untouched.
        if not self._context_warned and session is not None and session.get_framework_context():
            self._log.warning("framework_context is set but CrewAI does not support per-run caller context/state; ignoring it.")
            self._context_warned = True

    @staticmethod
    def _reply_from_output(reply: Any, prompt: str) -> AgentReply:
        """
        Maps a ``CrewOutput`` onto an AK reply.
        :param reply: The native CrewAI output.
        :param prompt: The prompt the run was given.
        :return: A structured reply when the output carries one, otherwise a text reply.
        """
        if isinstance(getattr(reply, "pydantic", None), BaseModel):
            return AgentReplyAny(content=reply.pydantic.model_dump(mode="json"), prompt=prompt)
        if isinstance(getattr(reply, "json_dict", None), dict):
            return AgentReplyAny(content=reply.json_dict, prompt=prompt)
        if hasattr(reply, "raw"):
            raw_reply = reply.raw
            reply_text = "" if raw_reply is None else str(raw_reply)
        else:
            reply_text = "" if reply is None else str(reply)
        return AgentReplyText(response=reply_text, prompt=prompt)

    def _update_transcript(self, transcript: list[str] | None, prompt: str, reply: AgentReply) -> None:
        """
        Appends one completed turn to the session transcript.
        :param transcript: The transcript to update, or None when there is no session.
        :param prompt: The user prompt.
        :param reply: The agent reply.
        """
        if transcript is not None:
            transcript.append(f"User: {prompt}")
            transcript.append(f"Assistant: {str(reply)}")
            del transcript[: -self.TRANSCRIPT_MAX_LINES]

    async def run(self, agent: Any, session: Session, requests: list[AgentRequest]) -> AgentReply:
        """
        Runs the CrewAI agent with provided multi modal inputs.
        :param agent: The CrewAI agent to run.
        :param session: The session to use for the agent.
        :param requests: The requests to the agent.
        :return: The result of the agent's execution.
        """
        context: ToolContext | None = None
        prompt = ""
        try:
            context = ToolContext(Runtime.current(), agent, session, requests).set()
            prompt, invalid = self._prompt(requests)
            if invalid is not None:
                return invalid

            crew, transcript = await self._build_crew(agent, session, requests, prompt, stream=False)
            self._warn_context_unsupported(session)
            reply = await crew.kickoff_async(inputs={})
            agent_reply = self._reply_from_output(reply, prompt)
            self._update_transcript(transcript, prompt, agent_reply)
            return agent_reply
        except Exception as e:
            return AgentReplyText(response=user_facing_error_message(e), prompt=prompt)
        finally:
            if context is not None:
                context.reset()

    async def stream(self, agent: Any, session: Session, requests: list[AgentRequest]) -> AsyncGenerator[StreamEvent, None]:
        """
        Streams the CrewAI agent response as Agent Kernel stream events.

        A ``Crew`` built with ``stream=True`` returns a ``CrewStreamingOutput`` whose async iterator
        yields text and tool-call fragments as the crew runs. CrewAI exposes no message boundary and
        no tool result on that path, so message ids are generated per turn, a tool call is closed
        when prose resumes or the stream ends, and no ``ToolCallResult`` is emitted.

        :param agent: The CrewAI agent to run.
        :param session: The session to use for the agent.
        :param requests: The requests to the agent.
        :return: An async generator yielding StreamEvent objects.
        """
        context: ToolContext | None = None
        try:
            context = ToolContext(Runtime.current(), agent, session, requests).set()
            prompt, invalid = self._prompt(requests)
            if invalid is not None:
                message_id = uuid4().hex
                yield MessageStart(message_id=message_id)
                yield TextDelta(message_id=message_id, content=invalid.response)
                yield MessageEnd(message_id=message_id)
                return

            crew, transcript = await self._build_crew(agent, session, requests, prompt, stream=True)
            self._warn_context_unsupported(session)
            streaming = await crew.kickoff_async(inputs={})
            mapper = _CrewAIStreamMapper()
            try:
                async for chunk in streaming:
                    for event in mapper.events(chunk):
                        yield event
                for event in mapper.close():
                    yield event
            finally:
                close = getattr(streaming, "aclose", None)
                if close is not None:
                    await close()

            # After a normal drain only: a disconnect or framework error leaves the stored turn intact.
            try:
                output = streaming.result
            except Exception as e:
                self._log.warning(f"CrewAI streaming completed without a final result, so the transcript was not updated: {e}")
                return
            self._update_transcript(transcript, prompt, self._reply_from_output(output, prompt))
        finally:
            if context is not None:
                context.reset()


class CrewAIToolGate:
    """
    The tool gate of CrewAI runs (#603): two tool-call hooks, registered once for the process.

    CrewAI keeps one list of tool-call hooks for the whole process and every executor runs it around every tool
    call, whichever agent of a crew makes the call. `before_tool_call` goes first in the before list, ahead of
    the hooks the application registered (kept, in their order), and blocks a call to a tool the run's
    ToolFilter does not allow, so the tool is not run and no hook after it sees the call. CrewAI then answers
    the call with a line of its own ("Tool execution blocked by hook"), and `after_tool_call`, last in the
    after list so nothing replaces it, puts the filter's reason in its place, so the model reads why.

    The run is found through the ToolContext the runner set: context variables reach the thread a crew is
    kicked off on. A crew the application runs itself has no run of ours and is not gated.

    CrewAI serves a tool to the model under a sanitized form of its name (`Refund Order` as `refund_order`),
    which is the name a hook is given; the tool the call selected, also in the hook's context, carries the name
    the agent declared, and that is the name the call is decided by. Two declared names that sanitize alike
    therefore never share a decision.

    Left alone: the tools CrewAI adds to an agent that may delegate (delegate work to a coworker, ask one a
    question). They are how a crew moves work, not tools the application declared. The tools a coworker then
    calls are declared under the agent the run started with (`CrewAIAgent.get_tool_names`) and gated by its
    filter. Not reached: a tool that is not run through an executor.
    """

    @classmethod
    def install(cls) -> None:
        """
        Registers the two hooks in CrewAI's process-wide lists, the before hook first and the after hook last; a
        second call registers nothing. CrewAI's live before list is changed in place, as CrewAI asks of it.
        """
        before = get_global_hook_list(InterceptionPoint.PRE_TOOL_CALL)
        if cls.before_tool_call not in before:
            before.insert(0, cls.before_tool_call)
        if cls.after_tool_call not in get_after_tool_call_hooks():
            register_after_tool_call_hook(cls.after_tool_call)

    @staticmethod
    def before_tool_call(context: ToolCallHookContext) -> bool | None:
        """
        The hook CrewAI runs ahead of a tool call.
        :param context: CrewAI's description of the call.
        :return: False to block a call the run's filter refuses; None to let the call go on.
        """
        return False if CrewAIToolGate.refusal(context) is not None else None

    @staticmethod
    def after_tool_call(context: ToolCallHookContext) -> str | None:
        """
        The hook CrewAI runs after a tool call, a blocked one included.
        :param context: CrewAI's description of the call, with the result so far.
        :return: The reason, as the result of a call the run's filter refuses; None to keep the result of any other.
        """
        return CrewAIToolGate.refusal(context)

    @staticmethod
    def refusal(context: ToolCallHookContext) -> str | None:
        """
        Returns why the run's tool filter refuses a call, or None when the run is not gated, the tool is allowed
        or the tool is one of CrewAI's own delegation tools. It never raises: CrewAI lets a call through when a
        hook fails, so a failure here refuses the call.
        :param context: CrewAI's description of the call.
        """
        try:
            tool_filter = ToolGate.current()
            if tool_filter is None:
                return None
            if isinstance(getattr(context.tool, "_original_tool", None), BaseAgentTool):
                return None
            declared = getattr(context.tool, "name", None)
            if not isinstance(declared, str) or not declared:
                # No selected tool to read the declared name from: find it by the served name, and refuse a
                # served name two declared names share rather than pick one of them.
                called = sanitize_tool_name(context.tool_name)
                matches = {name for name in (*tool_filter.allowed, *tool_filter.reasons) if sanitize_tool_name(name) == called}
                if len(matches) > 1:
                    return f"Tool '{called}' is ambiguous: {sorted(matches)} are all served under that name"
                declared = matches.pop() if matches else context.tool_name
        except Exception as error:
            return f"{ToolGate.FAILED}: {type(error).__name__}"
        return ToolGate.refusal(declared)


class CrewAIAgent(BaseAgent):
    """
    CrewAIAgent class provides an agent wrapping for CrewAI based agents.
    """

    RESERVED_RUN_OPTIONS: ClassVar[Mapping[str, str]] = {
        "agents": "the crew is the module's agent list",
        "tasks": "the runner builds one Task per run from the prompt",
        "memory": "the CrewAISession memory stored on the Agent Kernel session",
        "stream": "the runner sets it per run: True for stream(), False for run()",
    }

    def __init__(
        self,
        name: str,
        runner: CrewAIRunner,
        agent: Agent,
        crew: list[Agent],
        output_pydantic: type[BaseModel] | None = None,
        output_json: type[BaseModel] | None = None,
    ):
        """
        Initializes a CrewAIAgent instance.
        :param name: Name of the agent.
        :param runner: Runner associated with the agent.
        :param agent: The CrewAI agent instance.
        :param crew: List of CrewAI agents in the crew.
        :param output_pydantic: Optional Pydantic model class forwarded to the Task built per run,
        making the agent produce structured output (returned as an AgentReplyAny).
        :param output_json: Optional Pydantic model class forwarded to the Task built per run as its
        JSON output schema (returned as an AgentReplyAny).
        """
        super().__init__(name, runner)
        self._agent = agent
        self._crew = crew
        self._output_pydantic = output_pydantic
        self._output_json = output_json
        self._attach_system_tools()
        self._setup_system_prompt()

    @property
    def agent(self) -> Agent:
        """
        Returns the CrewAI agent instance.
        """
        return self._agent

    @property
    def output_pydantic(self) -> type[BaseModel] | None:
        """
        Returns the Pydantic model class used for structured task output, if configured.
        """
        return self._output_pydantic

    @output_pydantic.setter
    def output_pydantic(self, model: type[BaseModel] | None) -> None:
        """
        Sets the Pydantic model class forwarded to the Task built per run.
        :param model: The Pydantic model class, or None to disable structured output.
        """
        self._output_pydantic = model

    @property
    def output_json(self) -> type[BaseModel] | None:
        """
        Returns the Pydantic model class used as the JSON output schema, if configured.
        """
        return self._output_json

    @output_json.setter
    def output_json(self, model: type[BaseModel] | None) -> None:
        """
        Sets the Pydantic model class forwarded to the Task built per run as its JSON output schema.
        :param model: The Pydantic model class, or None to disable structured output.
        """
        self._output_json = model

    @property
    def crew(self) -> list[Agent]:
        """
        Returns the list of CrewAI agents in the crew.
        """
        return self._crew

    def get_description(self):
        """
        Returns the description of the agent.
        """
        return self.agent.goal or self.agent.backstory

    def get_tool_names(self) -> list[str]:
        """
        Returns the names of the tools a run of the agent can call: the native agent's own and, when it may
        delegate, those of its coworkers, the other agents of the crew. A run's tool filter is this agent's
        whichever agent of the crew ends up calling a tool, so a policy for this agent names their tools too.

        Not reported: the delegation tools CrewAI adds for an agent that allows delegation when a crew runs.
        The tool gate leaves those alone.
        """
        return list(self._declared_tools())

    def _tool_descriptions(self) -> dict[str, str]:
        """
        Returns the description of each declared tool by name.
        """
        return {name: tool.description or "" for name, tool in self._declared_tools().items()}

    def _declared_tools(self) -> dict[str, Any]:
        """
        Returns the tools a run can call by name, the agent's own first; a name two agents share is kept once.
        """
        declared: dict[str, Any] = {}
        reachable = (
            [self.agent, *(coworker for coworker in self._crew if coworker is not self.agent)] if self.agent.allow_delegation else [self.agent]
        )
        for agent in reachable:
            for tool in agent.tools or []:
                declared.setdefault(tool.name, tool)
        return declared

    def attach_tool(self, tool: Any) -> None:
        """
        Accepts a raw Callable and wraps it with CrewAIToolBuilder before attaching,
        so the base Agent._attach_system_tools() can pass raw functions generically.
        :param tool: Raw Python callable or already-wrapped CrewAI tool.
        """
        # Delegate to the tool builder to handle binding
        self._append_tools(self.agent, CrewAIToolBuilder.bind([tool]))

    def override_system_prompt(self, prompt: str) -> None:
        """
        Appends the given prompt text to the CrewAI agent's backstory.
        Called by the base Agent._setup_system_prompt() at init when multimodal is enabled.
        """
        if prompt not in self._agent.backstory:
            self._agent.backstory += "\n" + prompt


class CrewAIModule(Module):
    """
    CrewAIModule class provides a module for CrewAI based agents.
    """

    def __init__(
        self,
        agents: list[Agent],
        runner: CrewAIRunner = None,
        output_pydantic: dict[str, type[BaseModel]] | None = None,
        output_json: dict[str, type[BaseModel]] | None = None,
    ):
        """
        Initializes a CrewAIModule instance.
        :param agents: List of agents in the module.
        :param runner: Custom runner associated with the module.
        :param output_pydantic: Optional mapping of agent role to the Pydantic model class forwarded
        to the Task built per run, making the agent produce structured output (returned as an
        AgentReplyAny).
        :param output_json: Optional mapping of agent role to the Pydantic model class forwarded to
        the Task built per run as its JSON output schema (returned as an AgentReplyAny).
        """
        super().__init__()
        if runner is not None:
            self.runner = runner
        elif AKConfig.get().trace.enabled:
            self.runner = Trace.get().crewai()
        else:
            self.runner = CrewAIRunner()
        self._output_pydantic = output_pydantic or {}
        self._output_json = output_json or {}
        self.load(agents)

    def _wrap(self, agent: Agent, agents: list[Agent]) -> BaseAgent:
        """
        Wraps the provided agent in a CrewAIAgent instance.
        :param agent: Agent to wrap.
        :param agents: List of agents in the module.
        :return: CrewAIAgent instance.
        """
        return CrewAIAgent(
            agent.role,
            self.runner,
            agent,
            agents,
            output_pydantic=self._output_pydantic.get(agent.role),
            output_json=self._output_json.get(agent.role),
        )

    def load(self, agents: list[Agent]) -> "CrewAIModule":
        """
        Loads the specified agents into the module. By replacing the current agents. With an `authorization`
        block the tool gate's hooks are registered first, once for the process; without the block CrewAI's
        hook lists are left as they are.
        :param agents: List of agents to load.
        :return: CrewAIModule instance.
        """
        if Runtime.access_gate() is not None:
            CrewAIToolGate.install()
        super().load(agents)
        return self

    def _native_agent_name(self, agent: Agent) -> str:
        """
        CrewAI agents are registered under their `role`.
        :param agent: The native CrewAI agent.
        :return: The registered agent name.
        """
        return agent.role


class CrewAIToolBuilder(ToolBuilder):
    """
    Tool builder for CrewAI.

    Wraps generic tool functions into CrewAI-compatible tool definitions
    using the ``@tool`` decorator from the CrewAI SDK.
    """

    @classmethod
    def bind(cls, funcs: list[Callable]) -> list[Any]:
        """
        Bind generic tool functions to CrewAI tool definitions.

        :param funcs: List of generic tool functions to bind.
        :return: List of CrewAI-compatible tool definitions.
        :raises TypeError: If any item in funcs is not callable.
        """
        tools = []
        for func in funcs:
            if not callable(func):
                raise TypeError(f"Expected a callable, got {type(func).__name__}")
            tools.append(crewai_tool(func))
        return tools
