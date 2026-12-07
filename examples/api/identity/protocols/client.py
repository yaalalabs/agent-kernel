"""Clients for the two protocols, each sending the same bearer token.

Neither client does anything specific to Open Agent Kernel: a bearer token is what an MCP client and an
A2A client already know how to send, and it is the credential every OAK surface reads.
"""

import json
from uuid import uuid4

import httpx
from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
from a2a.helpers import get_message_text
from a2a.types import Message, Part, Role, SendMessageRequest
from fastmcp.client import Client

REQUEST_TIMEOUT_SECONDS = 60.0


class MCPHttpClient:
    """Calls an agent through its MCP tool."""

    def __init__(self, server_url: str, token: str | None = None) -> None:
        self.server_url = server_url
        # FastMCP sends a string given as `auth` as `Authorization: Bearer <token>`.
        self.token = token
        self.session_id = str(uuid4())

    async def tools(self) -> list[str]:
        async with Client(self.server_url, auth=self.token) as client:
            return [tool.name for tool in await client.list_tools()]

    async def send(self, message: str, tool: str = "assistant") -> str:
        async with Client(self.server_url, auth=self.token) as client:
            response = await client.call_tool(tool, {"prompt": message, "session_id": self.session_id})
            text = response.content[0].text
            try:
                result = json.loads(text)
            except json.JSONDecodeError:
                return str(text)
            return str(result.get("raw", result)) if isinstance(result, dict) else str(result)


class A2AHttpClient:
    """Sends a message to an agent over A2A."""

    def __init__(self, base_url: str, token: str | None = None) -> None:
        self.base_url = base_url
        self.headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
        self.context_id = uuid4().hex

    async def card(self):
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS, headers=self.headers) as httpx_client:
            return await A2ACardResolver(httpx_client=httpx_client, base_url=self.base_url).get_agent_card()

    async def send(self, message: str) -> str:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS, headers=self.headers) as httpx_client:
            # The factory calls the card's HTTP+JSON interface and sends the A2A-Version: 1.0 header.
            config = ClientConfig(streaming=False, httpx_client=httpx_client, supported_protocol_bindings=["HTTP+JSON"])
            client = ClientFactory(config).create(await self.card())
            request = SendMessageRequest(
                message=Message(
                    role=Role.ROLE_USER, message_id=uuid4().hex, context_id=self.context_id, parts=[Part(text=message)]
                )
            )
            return [get_message_text(item.message) async for item in client.send_message(request)][0]
