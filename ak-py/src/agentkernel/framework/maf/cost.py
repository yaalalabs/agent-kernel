"""Cost management binding for Microsoft Agent Framework (spec §7.5): a chat client routed through the cost gateway.

MAF core has no LiteLLM client, so this adapts MAF's messages, options and replies to LiteLLM's OpenAI format.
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
    Message,
    UsageDetails,
    prepend_instructions_to_messages,
)
from agent_framework.observability import ChatTelemetryLayer

from ...cost.client import GatewayLiteLLM
from ...cost.manager import CostManager

_PASSED_OPTIONS = ("temperature", "top_p", "max_tokens", "stop", "seed", "frequency_penalty", "presence_penalty", "user", "response_format")


class GatewayChatClient(FunctionInvocationLayer, ChatMiddlewareLayer, ChatTelemetryLayer, BaseChatClient):
    """A MAF chat client sent to the cost gateway, with the running call's attribution headers on every request.

    Use it as an agent's client: ``Agent(GatewayChatClient("openai/gpt-5"), instructions=..., tools=[...])``. MAF runs
    the tools, middleware and telemetry; this client makes the model calls through LiteLLM.
    """

    OTEL_PROVIDER_NAME = "litellm"

    def __init__(self, model: str, **kwargs: Any) -> None:
        """
        :param model: The LiteLLM model name, e.g. ``"openai/gpt-5"``.
        :raises AKConfigError: Without a ``cost`` block.
        """
        CostManager.require()
        super().__init__(**kwargs)
        self.model = model

    def _inner_get_response(self, *, messages: Sequence[Message], stream: bool, options: Mapping[str, Any], **kwargs: Any) -> Any:
        if stream:
            return self._build_response_stream(self._stream(messages, options), response_format=options.get("response_format"))
        return self._response(messages, options)

    async def _request(self, messages: Sequence[Message], options: Mapping[str, Any]) -> dict[str, Any]:
        options = await self._validate_options(options)
        prompt = prepend_instructions_to_messages(list(messages), options.get("instructions"))
        call: dict[str, Any] = {"model": options.get("model") or self.model, "messages": _openai_messages(prompt)}
        call.update({key: options[key] for key in _PASSED_OPTIONS if options.get(key) is not None})
        if tools := options.get("tools"):
            specs = [tool.to_json_schema_spec() if hasattr(tool, "to_json_schema_spec") else tool for tool in tools]
            choice = options.get("tool_choice")
            if isinstance(choice, Mapping):  # {"mode": ..., "required_function_name": ..., "allowed_tools": [...]}
                if (allowed := choice.get("allowed_tools")) is not None:
                    specs = [spec for spec in specs if spec.get("function", {}).get("name") in allowed]
                    if not specs and choice.get("mode") == "required":
                        raise ValueError("tool_choice requires a tool call, but allowed_tools leaves none")
                name = choice.get("required_function_name")
                choice = {"type": "function", "function": {"name": name}} if name else choice.get("mode")
            if specs:  # an empty tools list is an error to OpenAI, so no tools means no tool fields
                call["tools"] = specs
                if choice is not None:
                    call["tool_choice"] = choice
                if options.get("allow_multiple_tool_calls") is not None:
                    call["parallel_tool_calls"] = options["allow_multiple_tool_calls"]
        return call

    async def _response(self, messages: Sequence[Message], options: Mapping[str, Any]) -> ChatResponse:
        reply = await GatewayLiteLLM().acompletion(**await self._request(messages, options))
        choice = reply.choices[0]
        contents = [Content.from_text(choice.message.content)] if choice.message.content else []
        contents += [
            Content.from_function_call(call.id, call.function.name, arguments=call.function.arguments) for call in choice.message.tool_calls or []
        ]
        return ChatResponse(
            messages=[Message("assistant", contents)],
            response_id=reply.id,
            model=reply.model,
            finish_reason=choice.finish_reason,
            usage_details=_usage(getattr(reply, "usage", None)),
            response_format=options.get("response_format"),
        )

    async def _stream(self, messages: Sequence[Message], options: Mapping[str, Any]) -> AsyncIterator[ChatResponseUpdate]:
        chunks = await GatewayLiteLLM().acompletion(**await self._request(messages, options), stream=True)
        calls: dict[int, tuple[str, str]] = {}  # tool-call index -> (call_id, name); only a call's first delta has them
        async for chunk in chunks:
            choice = chunk.choices[0] if chunk.choices else None
            delta = choice.delta if choice is not None else None
            contents = [Content.from_text(delta.content)] if delta is not None and delta.content else []
            for call in (delta.tool_calls if delta is not None else None) or []:
                call_id, name = calls.setdefault(call.index, (call.id, call.function.name))
                contents.append(Content.from_function_call(call_id, name, arguments=call.function.arguments or ""))
            if usage := _usage(getattr(chunk, "usage", None)):
                contents.append(Content.from_usage(usage))
            yield ChatResponseUpdate(
                role="assistant",
                contents=contents,
                response_id=chunk.id,
                message_id=chunk.id,
                model=chunk.model,
                finish_reason=choice.finish_reason if choice is not None else None,
            )


def _openai_messages(messages: Sequence[Message]) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for message in messages:
        parts: list[dict[str, Any]] = []
        calls: list[dict[str, Any]] = []
        for content in message.contents:
            if content.type == "text":
                parts.append({"type": "text", "text": content.text})
            elif content.type in ("data", "uri") and (content.media_type or "").startswith("image/"):
                parts.append({"type": "image_url", "image_url": {"url": content.uri}})
            elif content.type == "data":
                parts.append({"type": "file", "file": {"file_data": content.uri}})
            elif content.type == "uri":
                parts.append({"type": "file", "file": {"file_id": content.uri, "format": content.media_type}})
            elif content.type == "function_call":
                arguments = content.arguments if isinstance(content.arguments, str) else json.dumps(content.arguments or {})
                calls.append({"id": content.call_id, "type": "function", "function": {"name": content.name, "arguments": arguments}})
            elif content.type == "function_result":
                converted.append({"role": "tool", "tool_call_id": content.call_id, "content": _result_text(content.result)})
            # Reasoning and other provider-specific contents are not sent back.
        if not parts and not calls:
            continue
        text_only = all(part["type"] == "text" for part in parts)
        entry: dict[str, Any] = {"role": str(message.role), "content": "".join(part["text"] for part in parts) if text_only else parts}
        if calls:
            entry["tool_calls"] = calls
        converted.append(entry)
    return converted


def _result_text(result: Any) -> str:
    if isinstance(result, str):
        return result
    if isinstance(result, list) and all(isinstance(item, Content) for item in result):
        return "".join(item.text or "" for item in result)
    return json.dumps(result, default=str)


def _usage(usage: Any) -> UsageDetails | None:
    if usage is None:
        return None
    cached = getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", None)
    counts = {
        "input_token_count": usage.prompt_tokens,
        "output_token_count": usage.completion_tokens,
        "total_token_count": usage.total_tokens,
        "cache_read_input_token_count": cached,
    }
    return UsageDetails(**{key: value for key, value in counts.items() if value is not None})
