"""Request-handler Lambda: the chat route, plus A2A and MCP.

LambdaProtocolHost runs the same FastAPI app the pipeline's IOHandler serves (the A2A routes per agent, and the MCP
mount) on the API Gateway events registered below. Each call is enqueued like a REST chat request, runs on the
agent-runner Lambda, and its reply is read back from the response store: this Lambda never runs a model.

Building the host runs its checks on cold start: a REST execution mode, the API_BASE_PATH, API_VERSION and
AGENT_ENDPOINT variables Terraform sets, stateless MCP, the sqs transport, a shared response store and a wait within 27 s
(API Gateway stops waiting at 29 s). A deployment that could not work fails its init instead of failing calls later. The public a2a.url and
mcp.url (see config.yaml) are not checked.

The agents are registered first: the host builds the A2A cards and the MCP tools from the agent registry when it is
constructed (the in-memory registry here, so this Lambda imports the agents and needs their dependencies and memory).
"""

from agentkernel.aws import Lambda, LambdaProtocolHost
from agentkernel.openai import OpenAIModule

from lambda_agents import assistant

OpenAIModule([assistant])

protocol = LambdaProtocolHost()


# The routes are the resource templates the module's enable_a2a_server and enable_mcp_server flags create (see
# deploy/main.tf), one per verb: the router looks a route up by the template API Gateway matched and the method.
@Lambda.register("/a2a", method="GET")
@Lambda.register("/a2a", method="POST")
@Lambda.register("/a2a", method="DELETE")
@Lambda.register("/a2a/{proxy+}", method="GET")
@Lambda.register("/a2a/{proxy+}", method="POST")
@Lambda.register("/a2a/{proxy+}", method="DELETE")
def a2a(event, context):
    return protocol.handle(event, context)


@Lambda.register("/mcp", method="GET")
@Lambda.register("/mcp", method="POST")
@Lambda.register("/mcp", method="DELETE")
@Lambda.register("/mcp/{proxy+}", method="GET")
@Lambda.register("/mcp/{proxy+}", method="POST")
@Lambda.register("/mcp/{proxy+}", method="DELETE")
def mcp(event, context):
    return protocol.handle(event, context)


handler = Lambda.handler
