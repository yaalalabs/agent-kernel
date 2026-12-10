"""The rest service: the REST API and the MCP server.

Each chat request and each MCP agent-tool call goes on the SQS input queue, and the agent runner service
(app_agent_runner.py) runs the agent. The agents are loaded here as well, because MCP builds one tool per
agent from the agents this process knows.
"""

from agentkernel.mcp import MCP
from agentkernel.pipeline import RESTGateway

import app_agents  # noqa: F401  (registers the agents)

mcp = MCP.get()


@mcp.tool
def agent_kernel_knowledge(prompt: str, session_id: str):
    """Dummy tool to test MCP"""
    return "Agent Kernel supports both MCP and A2A"


runner = RESTGateway.run

if __name__ == "__main__":
    runner()
