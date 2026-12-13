"""Send the bot into a meeting: ``uv run python join.py <meeting-url> [bot-name]``.

It builds the same ``AttendeeLifecycleAdapter`` the server does, from the same ``AK_ATTENDEE__*`` variables, and
asks Attendee to start a bot. Attendee then calls the server's webhook and media websocket; the media token is derived
from the webhook secret, so this script and the server agree on it without sharing any state. Anyone who can run this
script holds the Attendee API key.
"""

import asyncio
import sys

from agentkernel.integration.attendee import AttendeeLifecycleAdapter


async def main(meeting_url: str, bot_name: str) -> None:
    # The bot asks to join as a guest; its result is the session id (the meeting code), which is also the meeting's
    # memory. recording_settings.format "none": the agent needs only the live audio, and Attendee's default (an mp4)
    # needs recording storage.
    session_id = await AttendeeLifecycleAdapter().join(meeting_url, bot_name, recording_settings={"format": "none"})
    print(f"Sent the bot to the meeting: session_id={session_id}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("usage: join.py <meeting-url> [bot-name]")
    asyncio.run(main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "Agent"))
