"""Attendee's REST API: one home for its URL, key, auth header and timeout (experimental, see ``adapter.py``)."""

from collections.abc import Mapping
from typing import Any, ClassVar

from ...core.util.factory import require_extra

with require_extra("attendee", "the Attendee edge"):
    import httpx


class AttendeeClient:
    """Calls Attendee's REST API: create a bot, post to its meeting chat, make it leave.

    A concrete wrapper of one external API, the role the LiveKit SDK plays for the LiveKit edge; not an abstraction over bot
    services. Each call opens its own connection, so one instance is safe to use from any thread's event loop: the
    lifecycle adapter's webhooks run on the API server's loop, the edge's chat posts on the edge's loop, and ``join`` on the
    caller's.

    A non-2xx answer raises ``httpx.HTTPStatusError`` (Attendee's body is ``error.response.text``); a transport failure raises
    ``httpx.HTTPError``. Nothing is caught here.
    """

    REQUEST_TIMEOUT_SECONDS: ClassVar[float] = 10.0

    def __init__(self, url: str, api_key: str):
        """
        :param url: Attendee's API base URL, such as ``http://attendee:8000``.
        :param api_key: Attendee's API key; sent as ``Authorization: Token <key>`` and never logged.
        """
        self._url = url.rstrip("/")
        self._api_key = api_key

    async def create_bot(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Create a bot: ``POST /api/v1/bots``. Returns Attendee's description of it."""
        return await self._post("/api/v1/bots", body)

    async def send_chat(self, bot_id: str, text: str, to_user_uuid: str | None = None) -> None:
        """Post ``text`` to the meeting chat, to everyone or (with ``to_user_uuid``) to one participant."""
        body: dict[str, Any] = {"message": text, "to": "everyone"}
        if to_user_uuid:
            body.update({"to": "specific_user", "to_user_uuid": to_user_uuid})
        await self._post(f"/api/v1/bots/{bot_id}/send_chat_message", body)

    async def leave(self, bot_id: str) -> None:
        """Make the bot leave its meeting: ``POST /api/v1/bots/{bot_id}/leave``."""
        await self._post(f"/api/v1/bots/{bot_id}/leave", {})

    async def _post(self, path: str, body: Mapping[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self.REQUEST_TIMEOUT_SECONDS) as client:
            response = await client.post(f"{self._url}{path}", json=dict(body), headers={"Authorization": f"Token {self._api_key}"})
        response.raise_for_status()
        try:
            answer = response.json()
        except ValueError:
            return {}
        return answer if isinstance(answer, dict) else {}
