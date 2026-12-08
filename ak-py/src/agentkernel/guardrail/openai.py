from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from guardrails import GuardrailTripwireTriggered, instantiate_guardrails, load_pipeline_bundles, run_guardrails
from guardrails.registry import default_spec_registry
from openai import OpenAI

from ..core.base import Agent, Session
from ..core.config import AKConfig
from ..core.model import AgentReply, AgentReplyText, AgentRequest
from .guardrail import BaseGuardrailUtil, InputGuardrail, OutputGuardrail

log = logging.getLogger("ak.guardrail.openai")

_PIPELINE_STAGES = ("pre_flight", "input", "output")


@dataclass
class _CheckContext:
    """
    What the library's checks read: the OpenAI client the LLM-based checks call, and the conversation that
    conversation-aware checks (e.g. prompt injection detection) look at.
    """

    guardrail_llm: OpenAI
    conversation_history: list[dict[str, str]]

    def get_conversation_history(self) -> list[dict[str, str]]:
        return self.conversation_history


class BaseOpenAIGuardrail(ABC):
    """
    Base class for OpenAI guardrails with shared initialization logic.

    The configured checks run directly on the text being guarded: the user's prompt for the input guardrail, the
    agent's reply for the output guardrail. No model reply is generated, as with the Bedrock and Walled AI guardrails.
    """

    def __init__(self):
        self._stages: list[tuple[str, list[Any]]] = []
        self._guardrail_llm: OpenAI | None = None
        self._initialize_guardrails()

    @abstractmethod
    def _get_stages(self) -> tuple[str, ...]:
        """
        Get the stages of the guardrail config this guardrail runs, in order.
        """
        raise NotImplementedError

    @abstractmethod
    def _get_config_path(self) -> str | None:
        """
        Get the configuration path for this guardrail type.
        """
        raise NotImplementedError

    @abstractmethod
    def _get_guardrail_type(self) -> str:
        """
        Get the guardrail type name (input/output) for logging.
        """
        raise NotImplementedError

    def _initialize_guardrails(self):
        """
        Initialize the OpenAI guardrails client.
        """
        try:
            config_path = self._get_config_path()
            if config_path:
                config_file = Path(config_path)
                if not config_file.exists():
                    log.warning(f"Guardrail config file not found: {config_path}. Guardrails will be disabled.")
                    return

                pipeline = load_pipeline_bundles(config_file)
                for stage in _PIPELINE_STAGES:
                    if stage not in self._get_stages() and getattr(pipeline, stage) and getattr(pipeline, stage).guardrails:
                        log.warning(f"Guardrail config {config_path}: the {stage} stage is not run by the {self._get_guardrail_type()} guardrail")
                self._stages = [
                    (stage, instantiate_guardrails(getattr(pipeline, stage), default_spec_registry))
                    for stage in self._get_stages()
                    if getattr(pipeline, stage) is not None
                ]
                self._guardrail_llm = OpenAI()
                log.info(f"OpenAI {self._get_guardrail_type()} Guardrails initialized with config: {config_path}")
            else:
                log.warning("No guardrail config path specified. Guardrails will be disabled.")
        except ImportError as e:
            log.warning(f"openai-guardrails package not installed: {e}. Guardrails will be disabled.")
        except Exception as e:
            self._stages = []
            log.error(f"Failed to initialize OpenAI guardrails: {e}")

    def _enabled(self) -> bool:
        return any(guardrails for _, guardrails in self._stages)

    async def _check(self, text: str, conversation: list[dict[str, str]]) -> None:
        """
        Runs this guardrail's stages on the text, stage by stage.
        :param text: The text the checks run on.
        :param conversation: The conversation so far, for conversation-aware checks.
        :raises GuardrailTripwireTriggered: When a check trips.
        """
        ctx = _CheckContext(guardrail_llm=self._guardrail_llm, conversation_history=conversation)
        for stage, guardrails in self._stages:
            await run_guardrails(ctx, text, "text/plain", guardrails, stage_name=stage)


class OpenAIInputGuardrail(BaseGuardrailUtil, BaseOpenAIGuardrail, InputGuardrail):
    """
    OpenAI Input Guardrail using the openai-guardrails library.
    Validates input requests before they are sent to the agent.
    """

    def _get_config_path(self) -> str | None:
        """Get the input guardrail configuration path."""
        return AKConfig.get().guardrail.input.config_path

    def _get_guardrail_type(self) -> str:
        """Get the guardrail type name for logging."""
        return "Input"

    def _get_stages(self) -> tuple[str, ...]:
        """The user's prompt is checked by the pre_flight and input stages."""
        return ("pre_flight", "input")

    async def on_run(self, session: Session, agent: Agent, requests: list[AgentRequest]) -> list[AgentRequest] | AgentReply:
        """
        Validate input requests using OpenAI guardrails.

        :param session: Session object containing interaction state
        :param agent: Agent object that will process the requests
        :param requests: List of AgentRequest objects to validate

        :return: Original requests if validation passes or guardrails not configured,
                or AgentReply with the error message if guardrail is triggered
        :rtype: list[AgentRequest] | AgentReply
        """
        if not self._enabled():
            return requests

        try:
            # Extract text from requests
            input_text = self._extract_text_from_requests(requests)
            if not input_text:
                return requests

            # Validate input using guardrails
            try:
                await self._check(input_text, [{"role": "user", "content": input_text}])
                # If we get here, no guardrail was triggered
                log.debug("Input passed guardrail validation")
                return requests

            except GuardrailTripwireTriggered as e:
                # Guardrail was triggered - return error response
                log.warning(f"Input guardrail triggered: {e}")
                return AgentReplyText(
                    response="I apologize, but I'm unable to process this request as it may violate content safety guidelines. Please rephrase your question or try a different topic.",
                    prompt=input_text,
                )

        except ImportError as e:
            # Guardrails are enabled but package not installed
            log.error(f"openai-guardrails not available but guardrails are enabled: {e}")
            input_text = self._extract_text_from_requests(requests)
            return AgentReplyText(
                response="I apologize, but I'm unable to process your request at this time due to a configuration issue. Please contact support if this problem persists.",
                prompt=input_text,
            )
        except Exception as e:
            # Guardrails are enabled but validation failed
            log.error(f"Error during input guardrail validation: {e}")
            input_text = self._extract_text_from_requests(requests)
            return AgentReplyText(
                response="I apologize, but I'm unable to process your request at this time. Please try again or contact support if this issue continues.",
                prompt=input_text,
            )

    def name(self) -> str:
        return "OpenAIInputGuardrail"


class OpenAIOutputGuardrail(BaseGuardrailUtil, BaseOpenAIGuardrail, OutputGuardrail):
    """
    OpenAI Output Guardrail using the openai-guardrails library.
    Validates agent responses before they are returned to the user.
    """

    def _get_config_path(self) -> str | None:
        """
        Get the output guardrail configuration path.
        """
        return AKConfig.get().guardrail.output.config_path

    def _get_guardrail_type(self) -> str:
        """
        Get the guardrail type name for logging.
        """
        return "Output"

    def _get_stages(self) -> tuple[str, ...]:
        """
        The agent's reply is checked by the output stage.
        """
        return ("output",)

    async def on_run(self, session: Session, requests: list[AgentRequest], agent: Agent, agent_reply: AgentReply) -> AgentReply:
        """
        Validate output responses using OpenAI guardrails.

        :param session: Session object containing interaction state
        :param requests: List of agent requests being processed
        :param agent: Agent instance that generated the reply
        :param agent_reply: Agent reply to validate
        :return: Original reply if validation passes or guardrails are not configured,
                or modified reply with an error message if guardrail is triggered
        :rtype: AgentReply
        """
        if not self._enabled():
            return agent_reply

        try:
            # Extract text from reply
            output_text = self._extract_text_from_reply(agent_reply)
            if not output_text:
                return agent_reply

            # Validate output using guardrails
            try:
                prompt = getattr(agent_reply, "prompt", "") or ""
                await self._check(output_text, [{"role": "user", "content": prompt}, {"role": "assistant", "content": output_text}])
                # If we get here, no guardrail was triggered
                log.debug("Output passed guardrail validation")
                return agent_reply

            except GuardrailTripwireTriggered as e:
                # Guardrail was triggered - return safe response
                log.warning(f"Output guardrail triggered: {e}")
                return AgentReplyText(
                    response="I apologize, but I'm unable to provide this response as it may not meet content safety guidelines. Please try rephrasing your question.",
                    prompt=getattr(agent_reply, "prompt", ""),
                )

        except ImportError:
            log.warning("openai-guardrails not available, skipping validation")
            return agent_reply
        except Exception as e:
            log.error(f"Error during output guardrail validation: {e}")
            # On error, allow the reply to proceed rather than blocking
            return agent_reply

    def name(self) -> str:
        return "OpenAIOutputGuardrail"
