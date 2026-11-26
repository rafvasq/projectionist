"""Unit & webhook contract tests for channels/whatsapp.py and channels/base.py."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from twilio.request_validator import RequestValidator

from projectionist.app import create_app
from projectionist.channels.base import OutboundDispatcher, chunk_text, format_numbered_choices
from projectionist.channels.whatsapp import (
    WhatsAppChannel,
    normalize_whatsapp_number,
    sanitize_template_variable,
)
from projectionist.core.engine import Kernel
from projectionist.core.models import Choice, OutgoingMessage


def test_chunk_text_and_numbered_choice_formatter():
    assert chunk_text("short", 20) == ["short"]
    long_lines = "line1\nline2\nline3"
    assert chunk_text(long_lines, 11) == ["line1\nline2", "line3"]
    assert chunk_text("abcdefghij", 4) == ["abcd", "efgh", "ij"]

    msg = OutgoingMessage(
        text="Reply with a number to request:",
        choices=(Choice("1", "Heat (1995) 🎬"), Choice("2", "Ronin (1998) 🎬")),
        include_cancel=True,
    )
    rendered = format_numbered_choices(msg)
    assert "1️⃣ Heat (1995) 🎬" in rendered
    assert "2️⃣ Ronin (1998) 🎬" in rendered
    assert "❌ Reply 0 to Cancel" in rendered


def test_whatsapp_channel_template_sanitization_and_fallback():
    assert normalize_whatsapp_number("  +15551234567 ") == "whatsapp:+15551234567"
    assert sanitize_template_variable("Line 1\n\nLine 2\r\nLine 3") == "Line 1 • Line 2 • Line 3"

    mock_twilio = MagicMock()
    mock_twilio.messages.create.return_value = MagicMock(sid="SM_OK")
    ch = WhatsAppChannel(
        enabled=True,
        account_sid="AC1",
        auth_token="TOK1",
        from_number="+15550000000",
        templates={"digest": "HX_DIGEST_1"},
        client=mock_twilio,
    )

    sid = ch.send(
        "+15551112222",
        OutgoingMessage(
            text="Fallback Body",
            template_kind="digest",
            template_vars={"1": "Film A\nFilm B", "2": "None"},
        ),
    )
    assert sid == "SM_OK"
    kwargs = mock_twilio.messages.create.call_args.kwargs
    assert kwargs["content_sid"] == "HX_DIGEST_1"
    assert json.loads(kwargs["content_variables"]) == {"1": "Film A • Film B", "2": "None"}

    # Template error falls back automatically to direct body
    mock_twilio.messages.create.reset_mock()
    mock_twilio.messages.create.side_effect = [RuntimeError("Meta 24h template fail"), MagicMock(sid="SM_FALLBACK")]
    sid2 = ch.send(
        "+15551112222",
        OutgoingMessage(text="Direct Body", template_kind="digest", template_vars={"1": "X"}),
    )
    assert sid2 == "SM_FALLBACK"
    assert mock_twilio.messages.create.call_count == 2
    assert mock_twilio.messages.create.call_args_list[1].kwargs["body"] == "Direct Body"


@pytest.mark.parametrize("path", ["/whatsapp", "/webhook/twilio"])
def test_whatsapp_webhook_hmac_security_and_twiml(path):
    token = "twilio_secret_token"
    cfg = {
        "users": [{"id": "whatsapp:+15551234567", "role": "admin"}],
        "overseerr": {"webhook_secret": "seerr_secret"},
        "channels": {
            "whatsapp": {
                "enabled": True,
                "twilio_account_sid": "AC1",
                "twilio_auth_token": token,
                "twilio_phone_number": "whatsapp:+15550000000",
                "verify_signature": True,
            }
        },
    }
    wa_ch = WhatsAppChannel(
        enabled=True,
        account_sid="AC1",
        auth_token=token,
        from_number="+15550000000",
        verify_signature=True,
        client=MagicMock(),
    )
    kernel = Kernel(config=cfg, dispatcher=OutboundDispatcher([wa_ch]), spawn=lambda fn, *a, **k: None)
    flask_app = create_app(config=cfg, kernel=kernel, whatsapp_channel=wa_ch, testing=False)
    client = flask_app.test_client()

    # 1. Unsigned forged request -> 403
    resp_forged = client.post(path, data={"From": "whatsapp:+15551234567", "Body": "0"})
    assert resp_forged.status_code == 403

    # 2. Valid HMAC signature -> 200 TwiML
    url = f"http://localhost{path}"
    form = {"From": "whatsapp:+15551234567", "Body": "0"}
    sig = RequestValidator(token).compute_signature(url, form)
    resp_ok = client.post(path, data=form, headers={"X-Twilio-Signature": sig})
    assert resp_ok.status_code == 200
    assert b"Cancelled" in resp_ok.data

    # 3. X-Forwarded-Proto / Host behind ngrok/proxy
    proxy_url = f"https://bot.example.com{path}"
    proxy_sig = RequestValidator(token).compute_signature(proxy_url, form)
    resp_proxy = client.post(
        path,
        data=form,
        headers={
            "X-Twilio-Signature": proxy_sig,
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "bot.example.com",
        },
    )
    assert resp_proxy.status_code == 200

    # 4. Unauthorized WhatsApp sender stays completely silent even on '/id'
    stranger_form = {"From": "whatsapp:+19999999999", "Body": "/id"}
    stranger_sig = RequestValidator(token).compute_signature(url, stranger_form)
    resp_stranger = client.post(path, data=stranger_form, headers={"X-Twilio-Signature": stranger_sig})
    assert resp_stranger.status_code == 200
    assert b"<Response />" in resp_stranger.data or b"<Response></Response>" in resp_stranger.data


def test_whatsapp_missing_token_fails_closed():
    wa_ch = WhatsAppChannel(enabled=True, auth_token="", verify_signature=True, client=MagicMock())
    kernel = Kernel(config={}, dispatcher=OutboundDispatcher([wa_ch]))
    app = create_app(config={}, kernel=kernel, whatsapp_channel=wa_ch, testing=False)
    resp = app.test_client().post("/whatsapp", data={"From": "whatsapp:+1555", "Body": "Hi"}, headers={"X-Twilio-Signature": "abc"})
    assert resp.status_code == 403


def test_whatsapp_public_url_tampered_body_local_bypass_and_full_flow():
    token = "tok_xyz"
    mock_twilio = MagicMock()
    mock_twilio.messages.create.return_value = MagicMock(sid="SM_OUT")

    overseerr = MagicMock(is_configured=True)
    overseerr.search.return_value = [
        {"id": 949, "mediaType": "movie", "title": "Heat", "releaseDate": "1995-12-15"}
    ]
    overseerr.request_media.return_value = True

    cfg = {
        "users": [{"id": "whatsapp:+15551234567", "role": "admin"}],
        "overseerr": {"webhook_secret": "sec"},
    }
    # 1. public_url overrides request.url
    wa_pub = WhatsAppChannel(
        enabled=True,
        account_sid="AC",
        auth_token=token,
        from_number="+15550000000",
        verify_signature=True,
        public_url="https://custom.ngrok.app",
        client=mock_twilio,
    )
    kernel = Kernel(
        config=cfg,
        overseerr=overseerr,
        dispatcher=OutboundDispatcher([wa_pub]),
        spawn=lambda fn, *a, **k: fn(*a, **k),
    )
    app = create_app(config=cfg, kernel=kernel, whatsapp_channel=wa_pub, testing=False)
    client = app.test_client()

    form = {"From": "whatsapp:+15551234567", "Body": "Heat 1995"}
    valid_sig = RequestValidator(token).compute_signature("https://custom.ngrok.app/whatsapp", form)

    # Tampered body rejected
    resp_tampered = client.post(
        "/whatsapp",
        data={"From": "whatsapp:+15551234567", "Body": "Tampered"},
        headers={"X-Twilio-Signature": valid_sig},
    )
    assert resp_tampered.status_code == 403

    # Wrong token signature rejected
    wrong_sig = RequestValidator("wrong_token").compute_signature("https://custom.ngrok.app/whatsapp", form)
    assert client.post("/whatsapp", data=form, headers={"X-Twilio-Signature": wrong_sig}).status_code == 403

    # Full WhatsApp search -> numbered TwiML/REST -> confirm flow
    from unittest.mock import patch

    with patch("projectionist.core.requests.ai_session"), patch("projectionist.core.requests.read_movie", side_effect=RuntimeError("fallback")):
        resp_search = client.post("/whatsapp", data=form, headers={"X-Twilio-Signature": valid_sig})
    assert resp_search.status_code == 200
    assert b"Searching..." in resp_search.data
    sent_body = mock_twilio.messages.create.call_args.kwargs["body"]
    assert "1️⃣ Heat (1995) 🎬" in sent_body
    assert "❌ Reply 0 to Cancel" in sent_body

    # Confirm choice '1'
    confirm_form = {"From": "whatsapp:+15551234567", "Body": "1"}
    confirm_sig = RequestValidator(token).compute_signature("https://custom.ngrok.app/whatsapp", confirm_form)
    resp_confirm = client.post("/whatsapp", data=confirm_form, headers={"X-Twilio-Signature": confirm_sig})
    assert b"Requested *Heat (1995)*!" in resp_confirm.data

    # 2. verify_signature=False local-dev bypass
    wa_dev = WhatsAppChannel(enabled=True, verify_signature=False, client=mock_twilio, from_number="+15550000000")
    dev_app = create_app(config=cfg, kernel=kernel, whatsapp_channel=wa_dev, testing=False)
    resp_dev = dev_app.test_client().post("/whatsapp", data={"From": "whatsapp:+15551234567", "Body": "0"})
    assert resp_dev.status_code == 200 and b"Cancelled" in resp_dev.data
