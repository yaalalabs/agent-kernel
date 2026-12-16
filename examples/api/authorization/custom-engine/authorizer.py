"""Open Agent Kernel's authorizer for Acme's policy service.

`authorization.type` in config.yaml names this class by its dotted path. Open Agent Kernel (OAK) builds it once,
with the whole `authorization` block, and asks it every access question: which agents a caller may see and run,
and which tools it is offered. `EngineAuthorizer` turns each of those into the one question Acme answers, "may any
of these subjects do this action on this resource", in the names the block's `mapping` gives. So this class is
the client of the service and nothing more: it inherits the levels and the listings, the mapping, the tool
decisions, and the rule that a service that cannot answer approves nothing.
"""

import asyncio
from typing import Any

from agentkernel.core.util.factory import AKConfigError
from agentkernel.identity import EngineAuthorizer, EngineQuestion

from acme_policy import AcmePolicy


class AcmeAuthorizer(EngineAuthorizer):
    """Asks Acme's policy service, one question at a time."""

    # How errors and refusal reasons name the engine: "Tool 'refund' is refused by the acme policy".
    name = "acme"

    def __init__(self, block: Any):
        """
        :param block: The `authorization` block. The settings it does not define itself (`mapping`, `policy_file`,
            `audit_log`) are in its `model_extra`.
        :raises AKConfigError: If the mapping cannot be used, or the policy cannot be read: the app stops before it
            serves anything.
        """
        settings = block.model_extra or {}
        super().__init__(section="authorization", mapping=settings.get("mapping"), tools=settings.get("tools", []))
        policy_file = settings.get("policy_file")
        if not policy_file:
            raise AKConfigError("authorization.policy_file is required: the policy Acme's service answers from")
        try:
            self._policy = AcmePolicy(policy_file, audit_log=settings.get("audit_log"))
        except (OSError, ValueError) as e:
            raise AKConfigError(f"authorization.policy_file ('{policy_file}') cannot be used: {e}") from None

    async def _allowed(self, question: EngineQuestion) -> bool:
        # Every name is already Acme's own: the mapping rendered the subjects, the action and the resource. The
        # service blocks (a file here, the network for a real one), so it is asked off the event loop. A service
        # that answers several questions in one call would override `_allowed_many` as well.
        subjects = [subject.value for subject in question.subjects]
        return await asyncio.to_thread(self._policy.may, subjects, question.action, question.resource)
