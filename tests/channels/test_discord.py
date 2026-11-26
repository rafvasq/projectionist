"""Contract tests for channels/discord.py: **bold** rendering, 2,000-char chunking, REST DMs, Action Row buttons, !cmd alias, and /id."""

from __future__ import annotations

from unittest.mock import MagicMock

from projectionist.channels.base import OutboundDispatcher
from projectionist.channels.discord import (
    DiscordChannel,
    build_discord_components,
    normalize_discord_text,
    render_discord_markdown,
)
from projectionist.core.engine import Kernel
from projectionist.core.models import Choice, OutgoingMessage
from projectionist.core.requests import WAITING_CONFIRM


def test_discord_markdown_bang_normalization_and_components():
    assert render_discord_markdown("🎬 *Heat (1995)* and **Already Bold**") == "🎬 **Heat (1995)** and **Already Bold**"
    assert normalize_discord_text("!keep Heat 1995", allow_bang_commands=True) == "/keep Heat 1995"
    assert normalize_discord_text("!keep Heat 1995", allow_bang_commands=False) == "!keep Heat 1995"
    assert normalize_discord_text("!!!", allow_bang_commands=True) == "!!!"

    msg = OutgoingMessage(
        text="Pick:",
        choices=(Choice("1", "A" * 100), Choice("2", "Ronin (1998)")),
        include_cancel=True,
    )
    rows = build_discord_components(msg)
    assert len(rows) == 3  # 3 buttons <= 5 -> 1 full-width button per Action Row
    assert len(rows[0]["components"][0]["label"]) <= 80
    assert rows[2]["components"][0]["custom_id"] == "choice:0"


def test_discord_rest_dm_caching_chunking_and_inbound_handlers():
    mock_session = MagicMock()

    def fake_post(url, headers=None, json=None, timeout=None):
        if url.endswith("/users/@me/channels"):
            return MagicMock(status_code=200, json=lambda: {"id": "dm_chan_77"}, text="")
        if "/channels/dm_chan_77/messages" in url:
            return MagicMock(status_code=200, json=lambda: {"id": "dc_msg_99"}, text="")
        raise AssertionError(f"Unexpected URL {url}")

    mock_session.post.side_effect = fake_post
    dc = DiscordChannel(enabled=True, bot_token="DC_TOK", session=mock_session)

    # Long message > 2000 chars chunks on line boundaries, opening DM channel only once (cached)!
    big_text = "\n".join([f"*Movie {i}*" for i in range(250)])
    assert len(big_text) > 2000
    out = OutgoingMessage(text=big_text, choices=(Choice("1", "Pick 1"),), include_cancel=True)
    mid = dc.send("555666", out)
    assert mid == "dc_msg_99"

    dm_open_calls = [c for c in mock_session.post.call_args_list if c.args[0].endswith("/users/@me/channels")]
    msg_send_calls = [c for c in mock_session.post.call_args_list if "/messages" in c.args[0]]
    assert len(dm_open_calls) == 1
    assert len(msg_send_calls) >= 2
    # Components attached only to the final chunk, and every chunk <= 2000 chars
    for c in msg_send_calls[:-1]:
        assert "components" not in c.kwargs["json"]
        assert len(c.kwargs["json"]["content"]) <= 2000
    assert "components" in msg_send_calls[-1].kwargs["json"]
    assert "**Movie 0**" in msg_send_calls[0].kwargs["json"]["content"]

    # Inbound handlers: guild & bot messages ignored; !id works for unknown users; !status & button clicks work for admin
    mock_session.post.reset_mock()
    overseerr = MagicMock(is_configured=True)
    overseerr.is_reachable.return_value = True
    overseerr.request_media.return_value = True

    cfg = {"users": [{"id": "discord:555666", "role": "admin"}]}
    kernel = Kernel(
        config=cfg,
        overseerr=overseerr,
        dispatcher=OutboundDispatcher([dc]),
        spawn=lambda fn, *a, **k: fn(*a, **k),
    )

    # Guild message ignored
    dc.handle_dm_message(author_id="555666", is_bot=False, is_dm=False, content="!status", kernel=kernel)
    # Bot message ignored
    dc.handle_dm_message(author_id="555666", is_bot=True, is_dm=True, content="!status", kernel=kernel)
    mock_session.post.assert_not_called()

    # Unknown user DMing '!id' gets their Discord ID
    dc.handle_dm_message(author_id="111222", is_bot=False, is_dm=True, content="!id", kernel=kernel)
    sent_onboarding = mock_session.post.call_args_list[-1].kwargs["json"]["content"]
    assert "`discord:111222`" in sent_onboarding

    # Admin DMing '!status' triggers /status
    mock_session.post.reset_mock()
    dc.handle_dm_message(author_id="555666", is_bot=False, is_dm=True, content="!status", kernel=kernel)
    assert "**Status**" in mock_session.post.call_args.kwargs["json"]["content"]

    # Admin clicking Discord button 'choice:1' confirms pending request
    kernel.dialogs.set(
        "discord:555666",
        WAITING_CONFIRM,
        {"options": {"1": {"tmdbId": 603, "title": "The Matrix (1999)", "mediaType": "movie"}}},
    )
    dc.handle_button_interaction(author_id="555666", is_dm=True, custom_id="choice:1", kernel=kernel)
    overseerr.request_media.assert_called_once_with("movie", 603)
    assert kernel.dialogs.get("discord:555666") is None


def test_discord_six_button_packing_dm_open_failure_and_dispatcher_dedup():
    # 5 choices + Cancel = 6 buttons -> packs 2 per row into 3 Action Rows (<= 5 Discord limit)
    six_msg = OutgoingMessage(
        text="Choose:",
        choices=tuple(Choice(str(i), f"Option {i}") for i in range(1, 6)),
        include_cancel=True,
    )
    rows = build_discord_components(six_msg)
    assert len(rows) == 3
    assert all(len(r["components"]) == 2 for r in rows)

    # Failed DM channel open returns None cleanly
    bad_session = MagicMock()
    bad_session.post.return_value = MagicMock(status_code=403, text="Cannot DM user")
    dc = DiscordChannel(enabled=True, bot_token="TOK", session=bad_session)
    assert dc.send("12345", OutgoingMessage("Hello")) is None

    # OutboundDispatcher deduplicates recipients and skips unconfigured channels
    ok_session = MagicMock()
    ok_session.post.side_effect = [
        MagicMock(status_code=200, json=lambda: {"id": "dm1"}, text=""),
        MagicMock(status_code=200, json=lambda: {"id": "m1"}, text=""),
    ]
    dc_ok = DiscordChannel(enabled=True, bot_token="TOK", session=ok_session)
    disp = OutboundDispatcher([dc_ok])
    sent = disp.broadcast("Hi", ["discord:77", "discord:77", "telegram:unconfigured", "invalid"])
    assert sent == ["m1"]
