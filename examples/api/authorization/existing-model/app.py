from agentkernel.core import ToolContext
from agentkernel.openai import OpenAIModule, OpenAIToolBuilder
from agentkernel.pipeline import RESTGateway
from agents import Agent, ModelSettings
from openai.types.shared import Reasoning


def _caller() -> str:
    principal = ToolContext.get().principal
    return principal.subject if principal is not None else "nobody"


def lookup_invoice(invoice_id: str = "INV-1") -> str:
    """Look up an invoice by its id."""
    return f"invoice={invoice_id}; total=42.00; looked-up-for={_caller()}"


def refund(invoice_id: str = "INV-1") -> str:
    """Refund an invoice."""
    return f"refunded={invoice_id}; refunded-for={_caller()}"


INSTRUCTIONS = (
    "Call the tool the user names and repeat its answer verbatim on a single line. "
    "If that tool is not available to you, say so and call no other tool."
)

# Who may run the agent, and which of its tools each caller is offered, is the policy's to decide: the
# authorization block in config.yaml. The agent declares no visibility, so it is private: a caller the policy
# gives no level on it cannot see it at all.
billing = Agent(
    name="billing",
    instructions=INSTRUCTIONS,
    tools=OpenAIToolBuilder.bind([lookup_invoice, refund]),
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

OpenAIModule([billing])

if __name__ == "__main__":
    RESTGateway.run()
