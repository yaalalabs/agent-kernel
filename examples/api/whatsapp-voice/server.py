import logging

from agentkernel.framework.openai import OpenAIModule
from agentkernel.integration.whatsapp import WhatsAppWebhookRESTRequestHandler
from agentkernel.pipeline import IOHandler
from agents.realtime import RealtimeAgent

logging.basicConfig(level=logging.INFO)

general_agent = RealtimeAgent(
    name="general",
    handoff_description="Agent for general questions",
    instructions="You provide assistance with general queries. Give short and direct answers. Always reply in English.",
)

OpenAIModule([general_agent]).run_options(
    general_agent, model_config={"initial_model_settings": {"model_name": "gpt-realtime", "voice": "alloy"}}
)

if __name__ == "__main__":
    IOHandler.run(handlers=[WhatsAppWebhookRESTRequestHandler()])
