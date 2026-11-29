import agent  # noqa: F401  registers the benchmark agent (mock or real) before AK's handler runs
from agentkernel.aws import WebsocketConnectionHandler

handler = WebsocketConnectionHandler.handler
