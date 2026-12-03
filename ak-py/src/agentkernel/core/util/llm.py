from typing import Any


def litellm_client() -> Any:
    """
    The client for Agent Kernel's own LiteLLM calls: ``litellm`` itself, or with a ``cost`` block ``GatewayLiteLLM``,
    which takes the same ``completion`` / ``acompletion`` calls (plus ``attribution=``) and sends them through the
    gateway with the run's attribution headers.
    :raises ImportError: If litellm is not installed.
    :raises AKConfigError: If the ``cost`` block cannot be served.
    """
    from ..config import AKConfig  # imported here so core/util keeps no module-scope dependency on core/config

    if AKConfig.get().cost is None:
        import litellm  # optional dependency: callers keep their ImportError fallback

        return litellm
    from ...cost.client import GatewayLiteLLM  # lazy: core never imports cost without a cost block

    return GatewayLiteLLM()
