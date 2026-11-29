import agent  # noqa: F401  registers the benchmark agent (mock or real) before AK's handler runs
from agentkernel.aws import ResponseHandler

handler = ResponseHandler.handle
