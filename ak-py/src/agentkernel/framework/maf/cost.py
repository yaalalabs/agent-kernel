"""Microsoft Agent Framework binding for cost management (#954, spec.md "Framework bindings").

agent-framework-core has no LiteLLM client, so ``GatewayChatClient`` is one: a chat client that sends each request
through ``GatewayLiteLLM`` as a Chat Completions call, with the function-invocation, middleware and telemetry layers
the public MAF clients have.
"""

import json
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

from agent_framework import (
    BaseChatClient,
    ChatMiddlewareLayer,
    ChatResponse,
    ChatResponseUpdate,
    Content,
    FunctionInvocationLayer,
    FunctionTool,
    Message,
    ResponseStream,
)
from agent_framework.observability import ChatTelemetryLayer
from pydantic import BaseModel

from ...cost.client import GatewayLiteLLM

# Options passed to the Chat Completions call as they are.
_PASSED_OPTIONS = ("temperature", "top_p", "max_tokens", "stop", "seed", "frequency_penalty", "presence_penalty", "logit_bias")
# Contents a Chat Completions request has no place for: the model's own reasoning, usage, and the approval exchange the
# function-invocation layer has already resolved into calls and results.
_NOT_SENT = frozenset({"text_reasoning", "usage", "function_approval_request", "function_approval_response"})


class GatewayChatClient(FunctionInvocationLayer, ChatMiddlewareLayer, ChatTelemetryLayer, BaseChatClient):
    """
    A MAF chat client whose calls go through the cost gateway as the user of the run in progress.

    ``Agent(GatewayChatClient("gpt-4o"), ...)``. The model name is the one the gateway routes. The client holds no key,
    so one client is shared across runs. Needs a ``cost`` block.

    Sends text, images (data or URI), function calls and function results; any other content raises ``ValueError``.
    """

    OTEL_PROVIDER_NAME = "litellm"

    def __init__(self, model: str, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.model = model

    def _inner_get_response(self, *, messages: Sequence[Message], stream: bool, options: Mapping[str, Any], **kwargs: Any) -> Any:
        if stream:
            return ResponseStream(self._stream(messages, options), finalizer=ChatResponse.from_updates)
        return self._response(messages, options)

    async def _request(self, messages: Sequence[Message], options: Mapping[str, Any]) -> tuple[str, list[dict], dict[str, Any]]:
        options = await self._validate_options(options)
        sent = [{"role": "system", "content": options["instructions"]}] if options.get("instructions") else []
        sent += [entry for message in messages for entry in self._messages_of(message)]
        return options.get("model") or self.model, sent, self._kwargs_of(options)

    async def _response(self, messages: Sequence[Message], options: Mapping[str, Any]) -> ChatResponse:
        model, sent, kwargs = await self._request(messages, options)
        response = await GatewayLiteLLM().acompletion(model, sent, **kwargs)
        choice = response.choices[0]
        contents = self._text_of(choice.message.content)
        contents += [self._call_of(call.id, call.function.name, call.function.arguments) for call in choice.message.tool_calls or []]
        return ChatResponse(
            messages=[Message("assistant", contents)],
            response_id=response.id,
            model=response.model,
            finish_reason=choice.finish_reason,
            usage_details=self._usage_of(getattr(response, "usage", None)),
            raw_representation=response,
        )

    async def _stream(self, messages: Sequence[Message], options: Mapping[str, Any]) -> AsyncIterator[ChatResponseUpdate]:
        model, sent, kwargs = await self._request(messages, options)
        chunks = await GatewayLiteLLM().acompletion(model, sent, stream=True, **kwargs)
        calls: dict[int, dict[str, str]] = {}
        finish_reason = response_id = served = None
        usage = None
        try:
            async for chunk in chunks:
                response_id, served = chunk.id or response_id, chunk.model or served
                usage = self._usage_of(getattr(chunk, "usage", None)) or usage
                for choice in chunk.choices:
                    finish_reason = choice.finish_reason or finish_reason
                    if choice.delta.content:
                        yield ChatResponseUpdate(
                            role="assistant", contents=[Content.from_text(choice.delta.content)], response_id=response_id, model=served
                        )
                    # A streamed tool call arrives in fragments keyed by index; it is yielded whole at the end.
                    for fragment in choice.delta.tool_calls or []:
                        call = calls.setdefault(fragment.index, {"id": "", "name": "", "arguments": ""})
                        call["id"] = fragment.id or call["id"]
                        call["name"] += (fragment.function.name or "") if fragment.function else ""
                        call["arguments"] += (fragment.function.arguments or "") if fragment.function else ""
        finally:
            # A consumer that stops early closes this generator at its yield: close the gateway stream now, not at GC.
            aclose = getattr(chunks, "aclose", None)
            if aclose is not None:
                await aclose()
        contents = [self._call_of(call["id"], call["name"], call["arguments"]) for _, call in sorted(calls.items())]
        if usage:
            contents.append(Content.from_usage(usage))
        yield ChatResponseUpdate(role="assistant", contents=contents, response_id=response_id, model=served, finish_reason=finish_reason)

    # requests

    @classmethod
    def _messages_of(cls, message: Message) -> list[dict[str, Any]]:
        """One MAF message as Chat Completions messages: each function result is a ``tool`` message of its own."""
        parts: list[dict[str, Any]] = []
        calls: list[dict[str, Any]] = []
        results: list[dict[str, Any]] = []
        for content in message.contents:
            if content.type == "text":
                parts.append({"type": "text", "text": content.text})
            elif content.type in ("data", "uri") and (content.media_type or "").startswith("image/"):
                parts.append({"type": "image_url", "image_url": {"url": content.uri}})
            elif content.type == "function_call":
                arguments = content.arguments if isinstance(content.arguments, str) else json.dumps(content.arguments or {})
                calls.append({"id": content.call_id, "type": "function", "function": {"name": content.name, "arguments": arguments}})
            elif content.type == "function_result":
                results.append({"role": "tool", "tool_call_id": content.call_id, "content": cls._result_text(content.result)})
            elif content.type not in _NOT_SENT:
                raise ValueError(f"GatewayChatClient cannot send {content.type} content")
        sent: list[dict[str, Any]] = []
        if parts or calls:
            text_only = all(part["type"] == "text" for part in parts)
            text = "".join(part["text"] for part in parts) if text_only else parts
            # A message that only calls tools has no content (null), as Chat Completions writes it.
            entry: dict[str, Any] = {"role": message.role, "content": text or None}
            if calls:
                entry["tool_calls"] = calls
            sent.append(entry)
        return sent + results

    @staticmethod
    def _result_text(result: Any) -> str:
        return result if isinstance(result, str) else json.dumps(result, default=str)

    @staticmethod
    def _kwargs_of(options: Mapping[str, Any]) -> dict[str, Any]:
        kwargs = {name: options[name] for name in _PASSED_OPTIONS if options.get(name) is not None}
        tools = []
        for tool in options.get("tools") or []:
            if isinstance(tool, FunctionTool):
                tools.append(tool.to_json_schema_spec())
            elif isinstance(tool, Mapping):
                tools.append(dict(tool))
            else:
                raise ValueError(f"GatewayChatClient cannot send the tool {tool!r}")
        choice = options.get("tool_choice")
        allowed = choice.get("allowed_tools") if isinstance(choice, Mapping) else None
        if allowed is not None:
            # Chat Completions has no allowed_tools: the model is sent only the tools it may call.
            tools = [tool for tool in tools if (tool.get("function") or tool).get("name") in allowed]
        mode = choice.get("mode") if isinstance(choice, Mapping) else choice
        if not tools and (mode == "required" or (isinstance(choice, Mapping) and choice.get("required_function_name"))):
            raise ValueError("tool_choice requires a tool call, but no tool is left to send: allowed_tools names none of the tools")
        if tools:
            kwargs["tools"] = tools
            if isinstance(choice, Mapping):
                name = choice.get("required_function_name")
                choice = {"type": "function", "function": {"name": name}} if name else choice.get("mode")
            if choice:
                kwargs["tool_choice"] = choice
            if options.get("allow_multiple_tool_calls") is not None:
                kwargs["parallel_tool_calls"] = options["allow_multiple_tool_calls"]
        response_format = options.get("response_format")
        if isinstance(response_format, type) and issubclass(response_format, BaseModel):
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": response_format.__name__, "schema": response_format.model_json_schema()},
            }
        elif isinstance(response_format, Mapping):
            kwargs["response_format"] = dict(response_format)
        return kwargs

    # responses

    @staticmethod
    def _text_of(text: str | None) -> list[Content]:
        return [Content.from_text(text)] if text else []

    @staticmethod
    def _call_of(call_id: str, name: str, arguments: str | None) -> Content:
        return Content.from_function_call(call_id=call_id, name=name, arguments=arguments or "{}")

    @staticmethod
    def _usage_of(usage: Any) -> dict[str, int] | None:
        if not usage:
            return None
        return {
            "input_token_count": getattr(usage, "prompt_tokens", None),
            "output_token_count": getattr(usage, "completion_tokens", None),
            "total_token_count": getattr(usage, "total_tokens", None),
        }
