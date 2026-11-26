"""Pure-Python tests for Kernel middleware, request flows, TV season selection, role gating, and dialog expiration."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from projectionist.channels.base import OutboundDispatcher
from projectionist.core.engine import Kernel
from projectionist.core.models import IncomingMessage, OutgoingMessage
from projectionist.core.requests import WAITING_CONFIRM, WAITING_SEASON


class MemoryChannel:
    name = "discord"
    is_configured = True

    def __init__(self) -> None:
        self.sent: list[tuple[str, OutgoingMessage]] = []

    def send(self, address: str, message: OutgoingMessage) -> str:
        self.sent.append((address, message))
        return f"dc-{len(self.sent)}"

    def start(self, kernel: Kernel) -> None:
        pass

    def stop(self) -> None:
        pass


def sync_spawn(fn, *args, **kwargs):
    fn(*args, **kwargs)


def build_test_kernel(overseerr=None, plex=None):
    ch = MemoryChannel()
    cfg = {
        "users": [
            {"id": "discord:admin1", "role": "admin"},
            {"id": "discord:user1", "role": "user"},
        ]
    }
    kernel = Kernel(
        config=cfg,
        plex=plex,
        overseerr=overseerr or MagicMock(is_configured=True),
        dispatcher=OutboundDispatcher([ch]),
        spawn=sync_spawn,
    )
    return kernel, ch


def test_unauthorized_sender_is_ignored_and_roles_enforced():
    kernel, ch = build_test_kernel()
    replies: list[OutgoingMessage] = []

    # Unknown user -> completely silent
    kernel.handle_message(IncomingMessage("discord:stranger", "Inception"), reply=replies.append)
    assert replies == [] and ch.sent == []

    # Regular user attempting admin slash command -> polite refusal
    kernel.handle_message(IncomingMessage("discord:user1", "/status"), reply=replies.append)
    assert "Commands are for admins" in replies[-1].text


def test_movie_and_tv_request_flow_plus_cancel_and_fallthrough():
    overseerr = MagicMock(is_configured=True)
    overseerr.search.return_value = [
        {"id": 157336, "mediaType": "movie", "title": "Interstellar", "releaseDate": "2014-11-05"},
        {"id": 1396, "mediaType": "tv", "name": "Breaking Bad", "firstAirDate": "2008-01-20"},
    ]
    overseerr.request_media.return_value = True
    overseerr.get_media_details.return_value = {
        "seasons": [{"seasonNumber": 0}, {"seasonNumber": 1}, {"seasonNumber": 2}, {"seasonNumber": 3}]
    }

    kernel, ch = build_test_kernel(overseerr=overseerr)
    immediate: list[OutgoingMessage] = []

    with patch("projectionist.core.requests.ai_session"), patch("projectionist.core.requests.read_movie") as mock_read:
        mock_read.return_value = MagicMock(title="Interstellar", year=2014)
        kernel.handle_message(IncomingMessage("discord:user1", "Interstellar 2014"), reply=immediate.append)

    assert immediate[-1].text == "🔍 Searching..."
    prompt = ch.sent[-1][1]
    assert prompt.text == "Reply with a number to request:"
    assert [c.label for c in prompt.choices] == ["Interstellar (2014) 🎬", "Breaking Bad (2008) 📺"]
    assert kernel.dialogs.get("discord:user1").status == WAITING_CONFIRM  # type: ignore[union-attr]

    # Invalid digit keeps dialog alive
    kernel.handle_message(IncomingMessage("discord:user1", "9"), reply=immediate.append)
    assert "Invalid choice" in immediate[-1].text
    assert kernel.dialogs.get("discord:user1").status == WAITING_CONFIRM  # type: ignore[union-attr]

    # Pick TV show ('2') -> transitions to WAITING_SEASON with 3 choices
    kernel.handle_message(IncomingMessage("discord:user1", "2"), reply=immediate.append)
    season_prompt = immediate[-1]
    assert "Breaking Bad (2008)" in season_prompt.text
    assert len(season_prompt.choices) == 3
    assert kernel.dialogs.get("discord:user1").status == WAITING_SEASON  # type: ignore[union-attr]

    # Pick Latest Season ('3') -> requests season [3] and clears dialog
    kernel.handle_message(IncomingMessage("discord:user1", "3"), reply=immediate.append)
    overseerr.request_media.assert_called_with("tv", 1396, seasons=[3])
    assert "Requested *Breaking Bad (2008)*" in immediate[-1].text
    assert kernel.dialogs.get("discord:user1") is None

    # Start another dialog, then send non-digit text -> resets to IDLE and falls through to new search!
    kernel.dialogs.set("discord:user1", WAITING_CONFIRM, {"options": {"1": {"tmdbId": 1, "title": "Old", "mediaType": "movie"}}})
    with patch("projectionist.core.requests.ai_session"), patch("projectionist.core.requests.read_movie", side_effect=RuntimeError("offline")):
        kernel.handle_message(IncomingMessage("discord:user1", "Arrival"), reply=immediate.append)
    assert immediate[-1].text == "🔍 Searching..."
    overseerr.search.assert_called_with("Arrival")

    # Universal '0' cancel clears active state
    kernel.handle_message(IncomingMessage("discord:user1", "0"), reply=immediate.append)
    assert immediate[-1].text == "❌ Cancelled."
    assert kernel.dialogs.get("discord:user1") is None


def test_expired_dialog_does_not_hijack_new_numeric_title():
    overseerr = MagicMock(is_configured=True)
    overseerr.search.return_value = []
    kernel, _ = build_test_kernel(overseerr=overseerr)
    past = datetime.now(timezone.utc) - timedelta(hours=2)

    # Plant an expired WAITING_CONFIRM state from 2 hours ago
    kernel.dialogs.set(
        "discord:user1",
        WAITING_CONFIRM,
        {"options": {"1": {"tmdbId": 999, "title": "Stale", "mediaType": "movie"}}},
        now=past,
        ttl_seconds=60,
    )

    replies: list[OutgoingMessage] = []
    with patch("projectionist.core.requests.ai_session"), patch("projectionist.core.requests.read_movie", side_effect=RuntimeError("skip")):
        # User searches the movie "1917" — because the old dialog expired, it triggers a fresh search instead of "Invalid choice"!
        kernel.handle_message(IncomingMessage("discord:user1", "1917"), reply=replies.append)

    assert replies[-1].text == "🔍 Searching..."
    overseerr.search.assert_called_once_with("1917")


def test_error_boundaries_and_concurrent_sqlite_access():
    import threading

    overseerr = MagicMock(is_configured=True)
    overseerr.search.side_effect = RuntimeError("Overseerr exploded")
    overseerr.request_media.side_effect = RuntimeError("Request exploded")

    plex = MagicMock()
    plex.fetch_movies.side_effect = RuntimeError("Plex exploded")

    kernel, ch = build_test_kernel(plex=plex, overseerr=overseerr)

    # 1. Unhandled exception inside start_search notifies user instead of hanging silently
    with patch("projectionist.core.requests.ai_session"), patch("projectionist.core.requests.read_movie", side_effect=RuntimeError("skip")):
        kernel.handle_message(IncomingMessage("discord:user1", "Some Movie"))
    assert any("Something went wrong while searching" in m.text for _, m in ch.sent)

    # 2. Unhandled exception inside command handler notifies admin cleanly
    from projectionist.core.commands import CommandSpec

    def _boom(_arg: str, _ctx) -> OutgoingMessage:
        raise RuntimeError("Unexpected plugin command crash")

    kernel.commands.register(CommandSpec(name="boom", usage="/boom", handler=_boom, summary="Explode"))
    ch.sent.clear()
    kernel.handle_message(IncomingMessage("discord:admin1", "/boom"))
    assert any("Something went wrong running /boom" in m.text for _, m in ch.sent)

    # 3. Unhandled exception inside continuation clears dialog and notifies user
    ch.sent.clear()
    kernel.dialogs.set(
        "discord:user1",
        WAITING_CONFIRM,
        {"options": {"1": {"tmdbId": 603, "title": "The Matrix (1999)", "mediaType": "movie"}}},
    )
    kernel.handle_message(IncomingMessage("discord:user1", "1", is_button=True))
    assert kernel.dialogs.get("discord:user1") is None
    assert any("Something went wrong while processing your selection" in m.text for _, m in ch.sent)

    # 4. Concurrent multi-thread SQLite access completes with zero locking errors
    errors: list[Exception] = []

    def worker(idx: int) -> None:
        try:
            sender = f"telegram:u{idx}"
            for step in range(5):
                kernel.dialogs.set(sender, WAITING_CONFIRM, {"step": step})
                _ = kernel.dialogs.get(sender)
            kernel.dialogs.clear(sender)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)
    assert errors == []
