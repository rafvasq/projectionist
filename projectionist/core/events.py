"""
core/events.py
Lightweight typed in-process event bus decoupling external webhooks and core actions
from downstream subscribers (Collections tracker, channel notifications, plugins).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Optional, Type, TypeVar

logger = logging.getLogger(__name__)

E = TypeVar("E")


@dataclass(frozen=True)
class MediaAvailable:
    """Emitted when Overseerr notifies that a requested title is available (or sends a test)."""
    tmdb_id: Optional[int]
    title_for_var: str
    message_text: str
    title_hint: Optional[str] = None
    is_test: bool = False


class EventBus:
    """Synchronous in-process pub/sub dispatcher with per-subscriber error isolation."""

    def __init__(self) -> None:
        self._subscribers: dict[type[Any], list[Callable[[Any], Any]]] = {}

    def subscribe(self, event_type: Type[E], handler: Callable[[E], Any]) -> None:
        self._subscribers.setdefault(event_type, []).append(handler)

    def emit(self, event: Any) -> None:
        handlers = list(self._subscribers.get(type(event), ()))
        for handler in handlers:
            try:
                handler(event)
            except Exception as exc:
                logger.error("Event handler %s failed on %r: %s", handler, event, exc)
