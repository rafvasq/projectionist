"""
channels/base.py
Hexagonal Channel port, OutboundDispatcher, line-aware text chunker,
and numbered-choice fallback formatter.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Callable, Iterable, Optional, Protocol

from projectionist.core.models import OutgoingMessage, canonical_id, split_user_id

if TYPE_CHECKING:
    from projectionist.core.engine import Kernel

logger = logging.getLogger(__name__)

KEYCAP = "️⃣"


def format_numbered_choices(message: OutgoingMessage) -> str:
    """
    Render an OutgoingMessage with `choices` into plain numbered text (`1️⃣ ...`)
    for channels without interactive buttons (WhatsApp).
    """
    if not message.choices:
        return message.text

    lines = [
        f"{c.key}{KEYCAP} {c.label}" if c.key.isdigit() else f"{c.key}. {c.label}"
        for c in message.choices
    ]
    body = f"{message.text}\n\n" + "\n".join(lines)
    if message.include_cancel:
        body += "\n\n❌ Reply 0 to Cancel"
    return body


def chunk_text(text: str, max_len: int) -> list[str]:
    """
    Split `text` into chunks of at most `max_len` characters, breaking on newline
    boundaries whenever possible and hard-slicing only single lines longer than `max_len`.
    """
    if max_len <= 0:
        raise ValueError("max_len must be positive")
    if len(text) <= max_len:
        return [text]

    chunks: list[str] = []
    current_lines: list[str] = []
    current_len = 0

    for line in text.split("\n"):
        # If a single line exceeds max_len, flush current buffer first and slice the long line
        if len(line) > max_len:
            if current_lines:
                chunks.append("\n".join(current_lines))
                current_lines = []
                current_len = 0
            for idx in range(0, len(line), max_len):
                chunks.append(line[idx : idx + max_len])
            continue

        added_len = len(line) if not current_lines else len(line) + 1
        if current_len + added_len > max_len and current_lines:
            chunks.append("\n".join(current_lines))
            current_lines = [line]
            current_len = len(line)
        else:
            current_lines.append(line)
            current_len += added_len

    if current_lines:
        chunks.append("\n".join(current_lines))

    return chunks


class Channel(Protocol):
    """Port implemented by every chat platform adapter."""

    name: str

    @property
    def is_configured(self) -> bool: ...

    def send(self, address: str, message: OutgoingMessage) -> Optional[str]: ...

    def start(self, kernel: Kernel) -> None: ...

    def stop(self) -> None: ...

    # Optional hook for HTTP webhook-driven channels (returns a Flask Blueprint or None):
    # def create_blueprint(self, kernel: Kernel, testing_getter: Optional[Callable[[], bool]] = None) -> Optional[Any]: ...


class OutboundDispatcher:
    """Routes OutgoingMessages to registered Channel adapters by user ID prefix."""

    def __init__(self, channels: Optional[Iterable[Channel]] = None) -> None:
        self._channels: dict[str, Channel] = {}
        for ch in channels or ():
            self.register(ch)

    def register(self, channel: Channel) -> None:
        self._channels[channel.name.lower()] = channel

    def get(self, name: str) -> Optional[Channel]:
        return self._channels.get(name.lower())

    def all_channels(self) -> list[Channel]:
        return list(self._channels.values())

    @property
    def is_configured(self) -> bool:
        return any(ch.is_configured for ch in self._channels.values())

    def send(self, recipient: str, message: OutgoingMessage | str) -> Optional[str]:
        prefix, address = split_user_id(recipient)
        if not prefix or not address:
            logger.warning("OutboundDispatcher: invalid recipient id %r", recipient)
            return None

        channel = self._channels.get(prefix)
        if channel is None or not channel.is_configured:
            logger.warning("OutboundDispatcher: channel %r is not configured for %s", prefix, recipient)
            return None

        out = message if isinstance(message, OutgoingMessage) else OutgoingMessage(str(message))
        try:
            return channel.send(address, out)
        except Exception as exc:
            logger.error("OutboundDispatcher: send via %s to %s failed: %s", prefix, recipient, exc)
            return None

    def broadcast(
        self,
        message: OutgoingMessage | str,
        recipients: Iterable[str],
    ) -> list[str]:
        out = message if isinstance(message, OutgoingMessage) else OutgoingMessage(str(message))
        seen: set[str] = set()
        msg_ids: list[str] = []
        for raw in recipients:
            norm = canonical_id(raw)
            if not norm or norm in seen:
                continue
            seen.add(norm)
            mid = self.send(norm, out)
            if mid:
                msg_ids.append(mid)
        return msg_ids
