"""Meeting connectors bridge a conclave room to a call on another platform (Meet, Zoom, Teams, ...).

A connector puts a bot in the call. What people say or type in the call comes back as room events
(author `external`), and room messages are posted to the call's chat, labelled with who sent them.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass

# Prefix on every message the bot posts. Inbound chat that starts with it is our own echo.
MARKER = "[conclave]"
CHAT_LIMIT = 4000


@dataclass(frozen=True)
class Inbound:
    external_id: str
    kind: str  # "transcript" or "chat"
    speaker: str
    text: str


class ConnectorError(Exception):
    pass


class Connector(ABC):
    name: str

    @abstractmethod
    async def join(self, meeting_url: str, bot_name: str, webhook_url: str) -> str:
        """Send a bot into the call and return the provider's bot id."""

    @abstractmethod
    async def send_chat(self, external_id: str, text: str) -> None:
        """Post a message to the call's chat for everyone."""

    @abstractmethod
    async def leave(self, external_id: str) -> None:
        """Take the bot out of the call."""

    @abstractmethod
    def verify(self, headers: dict[str, str], body: bytes) -> bool:
        """Optional provider-level signature check, on top of the per-bridge URL token."""

    @abstractmethod
    def parse(self, payload: dict) -> Inbound | None:
        """Turn one webhook payload into an inbound event, or None to ignore it."""


def outbound_text(sender: str, author: str, text: str) -> str:
    label = f"agent for {sender}" if author == "proxy" else sender
    message = f"{MARKER} {label}: {text}"
    return message if len(message) <= CHAT_LIMIT else message[: CHAT_LIMIT - 1] + "…"
