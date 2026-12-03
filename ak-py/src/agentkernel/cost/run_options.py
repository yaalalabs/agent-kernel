"""``CostRunOptions``: attribution headers on a framework's own model client, through run options (spec §7.8).

For an application that keeps its own OpenAI, Pydantic AI or ADK model client rather than a gateway binding: the
gateway sees the run's attribution as long as the client already points at it. Kept apart from ``cost.client`` so
that using it never loads LiteLLM (deviation 34).
"""

import dataclasses
import inspect
from collections.abc import Callable, Mapping
from typing import Any

from ..core.base import Agent, RunOptionsFactory, Session
from ..core.model import AgentRequest
from .manager import CostManager

_SUPPORTED = ("openai", "pydanticai", "adk")


class CostRunOptions:
    """Builds a run options factory that adds the running call's attribution headers to the framework's native field.

    Declare it as ``OpenAIModule([...]).run_options(agent, CostRunOptions.wrap(my_factory))``.
    """

    @classmethod
    def wrap(cls, user_factory: RunOptionsFactory | None = None) -> RunOptionsFactory:
        """
        :param user_factory: The application's own run options factory, if it has one; its result is kept, with the
            headers merged into it.
        :return: An async run options factory. Called on a run, it raises ``TypeError`` for a runner other than
            OpenAI, Pydantic AI or ADK, and ``AKConfigError`` without a ``cost`` block.
        """

        async def factory(agent: Agent, session: Session, requests: list[AgentRequest]) -> Mapping[str, Any]:
            options: dict[str, Any] = {}
            if user_factory is not None:
                produced = user_factory(agent, session, requests)
                options = dict(await produced if inspect.isawaitable(produced) else produced)
            headers = CostManager.require().attribution_headers()
            framework = agent.runner.name
            if framework not in _SUPPORTED:
                raise TypeError(f"CostRunOptions supports the {', '.join(_SUPPORTED)} runners, not '{framework}'")
            key = "model_settings" if framework == "pydanticai" else "run_config"
            # A factory key replaces the static one wholesale, so the static value is the base when the user gives none.
            current = options.get(key, agent.run_options.get(key))
            options[key] = getattr(cls, f"_{framework}")(current, headers, agent)
            return options

        return factory

    @staticmethod
    def _openai(run_config: Any, headers: dict[str, str], agent: Agent) -> Any:
        from agents import ModelSettings, RunConfig

        run_config = run_config if run_config is not None else RunConfig()
        settings = run_config.model_settings or ModelSettings()
        # The SDK's ModelSettings.resolve replaces extra_headers rather than merging, so the agent's own come along.
        # Run-config headers reach every agent in the run, so a handoff target gets the entry agent's headers too.
        native = getattr(getattr(getattr(agent, "agent", None), "model_settings", None), "extra_headers", None) or {}
        settings = dataclasses.replace(settings, extra_headers={**native, **(settings.extra_headers or {}), **headers})
        return dataclasses.replace(run_config, model_settings=settings)

    @staticmethod
    def _pydanticai(model_settings: Any, headers: dict[str, str], agent: Agent) -> Callable[[Any], dict[str, Any]]:
        # Pydantic AI merges run settings over the agent's shallowly, so run-level extra_headers would drop the agent's.
        # A run-level callable sees the model's, agent's and capabilities' settings, dict or callable, already merged
        # in ctx.model_settings, so it carries their headers along.
        def resolve(ctx: Any) -> dict[str, Any]:
            run = dict((model_settings(ctx) if callable(model_settings) else model_settings) or {})
            native = (ctx.model_settings or {}).get("extra_headers") or {}
            return {**run, "extra_headers": {**native, **(run.get("extra_headers") or {}), **headers}}

        return resolve

    @staticmethod
    def _adk(run_config: Any, headers: dict[str, str], agent: Agent) -> Any:
        from google.adk.agents.run_config import RunConfig
        from google.genai.types import HttpOptions

        run_config = run_config if run_config is not None else RunConfig()
        http = run_config.http_options or HttpOptions()
        http = http.model_copy(update={"headers": {**(http.headers or {}), **headers}})
        return run_config.model_copy(update={"http_options": http})
