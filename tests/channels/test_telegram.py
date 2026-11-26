"""Contract tests for channels/telegram.py: HTML escaping, inline buttons, callback_query, private-chat filter, and /id."""

from __future__ import annotations

from unittest.mock import MagicMock

from projectionist.channels.base import OutboundDispatcher
from projectionist.channels.telegram import TelegramChannel, build_inline_keyboard, render_telegram_html
from projectionist.core.engine import Kernel
from projectionist.core.models import Choice, OutgoingMessage
from projectionist.core.requests import WAITING_CONFIRM


def test_render_telegram_html_escapes_angle_brackets_before_bold():
    raw = "*Commands*\n/keep <title> [year] - protect a movie & show"
    rendered = render_telegram_html(raw)
    assert rendered == "<b>Commands</b>\n/keep &lt;title&gt; [year] - protect a movie &amp; show"


def test_telegram_inline_keyboard_and_outbound_send():
    mock_session = MagicMock()
    mock_session.post.return_value = MagicMock(
        status_code=200,
        json=lambda: {"ok": True, "result": {"message_id": 777}},
        text="",
    )
    tg = TelegramChannel(enabled=True, bot_token="123:ABC", session=mock_session)

    out = OutgoingMessage(
        text="Pick a film for *Tonight*:",
        choices=(Choice("1", "Heat (1995) 🎬"), Choice("2", "Ronin (1998) 🎬")),
        include_cancel=True,
    )
    mid = tg.send("999888", out)
    assert mid == "777"
    payload = mock_session.post.call_args.kwargs["json"]
    assert payload["chat_id"] == "999888"
    assert payload["parse_mode"] == "HTML"
    assert payload["text"] == "Pick a film for <b>Tonight</b>:"
    kb = payload["reply_markup"]["inline_keyboard"]
    assert kb == [
        [{"text": "1. Heat (1995) 🎬", "callback_data": "choice:1"}],
        [{"text": "2. Ronin (1998) 🎬", "callback_data": "choice:2"}],
        [{"text": "❌ Cancel", "callback_data": "choice:0"}],
    ]
    assert build_inline_keyboard(OutgoingMessage("Plain")) is None


def test_telegram_inbound_private_filter_id_onboarding_and_button_callback():
    mock_session = MagicMock()
    mock_session.post.return_value = MagicMock(
        status_code=200,
        json=lambda: {"ok": True, "result": {"message_id": 1}},
        text="",
    )
    tg = TelegramChannel(enabled=True, bot_token="123:ABC", session=mock_session)
    overseerr = MagicMock(is_configured=True)
    overseerr.request_media.return_value = True

    cfg = {"users": [{"id": "telegram:42", "role": "admin"}]}
    kernel = Kernel(
        config=cfg,
        overseerr=overseerr,
        dispatcher=OutboundDispatcher([tg]),
        spawn=lambda fn, *a, **k: fn(*a, **k),
    )

    # 1. Group chat message is ignored even if from authorized user_id 42!
    tg.process_update(
        {
            "update_id": 1,
            "message": {
                "chat": {"id": -100555, "type": "supergroup"},
                "from": {"id": 42},
                "text": "/status",
            },
        },
        kernel,
    )
    mock_session.post.assert_not_called()

    # 2. Unknown user in private chat sending '/id@MyBot' gets their Projectionist ID; normal text is ignored
    tg.process_update(
        {
            "update_id": 2,
            "message": {"chat": {"id": 999, "type": "private"}, "from": {"id": 999}, "text": "Heat"},
        },
        kernel,
    )
    mock_session.post.assert_not_called()

    tg.process_update(
        {
            "update_id": 3,
            "message": {"chat": {"id": 999, "type": "private"}, "from": {"id": 999}, "text": "/id@MyPlexBot"},
        },
        kernel,
    )
    sent_id_payload = mock_session.post.call_args.kwargs["json"]
    assert "<code>telegram:999</code>" in sent_id_payload["text"]

    # 3. Authorized user taps an inline button ('choice:1') -> acknowledges callback & confirms movie request!
    mock_session.post.reset_mock()
    kernel.dialogs.set(
        "telegram:42",
        WAITING_CONFIRM,
        {"options": {"1": {"tmdbId": 949, "title": "Heat (1995)", "mediaType": "movie"}}},
    )
    tg.process_update(
        {
            "update_id": 4,
            "callback_query": {
                "id": "cq_123",
                "from": {"id": 42},
                "message": {"chat": {"id": 42, "type": "private"}},
                "data": "choice:1",
            },
        },
        kernel,
    )

    methods_called = [call.args[0].rsplit("/", 1)[-1] for call in mock_session.post.call_args_list]
    assert "answerCallbackQuery" in methods_called
    assert "sendMessage" in methods_called
    overseerr.request_media.assert_called_once_with("movie", 949)
    assert kernel.dialogs.get("telegram:42") is None


def test_telegram_chunking_menu_sync_and_unauthorized_callback():
    mock_session = MagicMock()
    mock_session.post.return_value = MagicMock(
        status_code=200,
        json=lambda: {"ok": True, "result": {"message_id": 10}},
        text="",
    )
    tg = TelegramChannel(enabled=True, bot_token="123:ABC", session=mock_session)
    kernel = Kernel(config={"users": [{"id": "telegram:1", "role": "admin"}]}, dispatcher=OutboundDispatcher([tg]))

    tg.sync_commands_menu(kernel)
    assert mock_session.post.call_args.args[0].endswith("/setMyCommands")

    # > 4096 chars splits cleanly and attaches inline keyboard only on final chunk
    mock_session.post.reset_mock()
    huge = "\n".join([f"Line {i} " + ("x" * 60) for i in range(90)])
    assert len(huge) > 4096
    tg.send("1", OutgoingMessage(text=huge, choices=(Choice("1", "Go"),), include_cancel=True))
    calls = mock_session.post.call_args_list
    assert len(calls) >= 2
    assert "reply_markup" not in calls[0].kwargs["json"]
    assert "reply_markup" in calls[-1].kwargs["json"]

    # Unauthorized callback_query answers spinner but does NOT invoke handle_message
    mock_session.post.reset_mock()
    tg.process_update(
        {
            "update_id": 99,
            "callback_query": {
                "id": "cq_unauth",
                "from": {"id": 9999},
                "message": {"chat": {"id": 9999, "type": "private"}},
                "data": "choice:1",
            },
        },
        kernel,
    )
    assert len(mock_session.post.call_args_list) == 1
    assert mock_session.post.call_args.args[0].endswith("/answerCallbackQuery")


def test_telegram_error_logs_redact_bot_token(caplog):
    secret_tok = "999888777:SUPER_SECRET_BOT_TOKEN_XYZ"
    bad_session = MagicMock()
    bad_session.post.side_effect = ConnectionError(
        f"HTTPSConnectionPool: Max retries exceeded with url: /bot{secret_tok}/sendMessage"
    )
    tg = TelegramChannel(enabled=True, bot_token=secret_tok, session=bad_session)
    with caplog.at_level("ERROR"):
        assert tg.send("42", OutgoingMessage("hello")) is None
    assert secret_tok not in caplog.text
    assert "<REDACTED>" in caplog.text
