from agentkernel.core import ToolContext
from agentkernel.openai import OpenAIModule, OpenAIToolBuilder
from agentkernel.pipeline import RESTGateway
from agents import Agent, ModelSettings
from openai.types.shared import Reasoning


def _caller() -> str:
    principal = ToolContext.get().principal
    return principal.subject if principal is not None else "nobody"


def lookup_ticket(ticket_id: str = "T-1") -> str:
    """Look up a support ticket by its id."""
    return f"ticket={ticket_id}; status=open; looked-up-for={_caller()}"


def refund(order_id: str = "O-1") -> str:
    """Refund an order. The tool policy offers it only at the admin level."""
    return f"refunded={order_id}; refunded-for={_caller()}"


def invoice_total(invoice_id: str = "INV-1") -> str:
    """Report an invoice's total."""
    return f"invoice={invoice_id}; total=42.00; reported-for={_caller()}"


INSTRUCTIONS = (
    "Call the tool the user names and repeat its answer verbatim on a single line. "
    "If that tool is not available to you, say so and call no other tool."
)

# Who may run each agent, and which of its tools each caller is offered, is the policy's to decide: the
# authorization block in config.yaml. Neither agent declares a visibility, so both are private: a caller
# the policy gives no level on an agent cannot see it at all.
triage = Agent(
    name="triage",
    instructions=INSTRUCTIONS,
    tools=OpenAIToolBuilder.bind([lookup_ticket, refund]),
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)
billing = Agent(
    name="billing",
    instructions=INSTRUCTIONS,
    tools=OpenAIToolBuilder.bind([invoice_total]),
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

OpenAIModule([triage, billing])

if __name__ == "__main__":
    RESTGateway.run()
