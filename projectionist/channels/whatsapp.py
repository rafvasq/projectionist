"""
channels/whatsapp.py
WhatsApp channel adapter via Twilio REST API & TwiML webhook:
- `1️⃣` numbered prompts, TwiML immediate replies, HMAC-SHA1 signature verification,
  and Meta Content API templates with newline sanitization and body fallback.
- Lazy-imports `twilio` so deployments using other channels do not initialize Twilio.
"""

from __future__ import annotations

import functools
import json
import logging
from typing import TYPE_CHECKING, Any, Optional, Union

from flask import Blueprint, Response, request

from projectionist.channels.base import chunk_text, format_numbered_choices
from projectionist.core.models import IncomingMessage, OutgoingMessage, canonical_id

if TYPE_CHECKING:
    from projectionist.core.engine import Kernel

logger = logging.getLogger(__name__)

WHATSAPP_MAX_LEN = 1600


def normalize_whatsapp_number(number: Optional[Union[str, int]]) -> str:
    """Normalize phone number to Twilio WhatsApp URI scheme ('whatsapp:+...')."""
    if number is None:
        return ""
    cleaned = str(number).strip()
    if not cleaned:
        return ""
    if cleaned.startswith("whatsapp:"):
        return f"whatsapp:{cleaned.split(':', 1)[1].strip()}"
    return f"whatsapp:{cleaned}"


def sanitize_template_variable(text: Optional[str]) -> str:
    """
    Sanitize text for Meta WhatsApp Content API template variables.
    Meta rejects newlines (\\r, \\n) in template variables; joins non-empty lines with ' • '.
    """
    if text is None:
        return ""
    cleaned = str(text).strip()
    if not cleaned:
        return ""
    parts = [line.strip() for line in cleaned.splitlines() if line.strip()]
    return " • ".join(parts) if parts else ""


class WhatsAppChannel:
    """Hexagonal adapter for WhatsApp over Twilio."""

    name = "whatsapp"

    def __init__(
        self,
        enabled: bool = False,
        account_sid: Optional[str] = None,
        auth_token: Optional[str] = None,
        from_number: Optional[str] = None,
        verify_signature: bool = True,
        public_url: Optional[str] = None,
        templates: Optional[dict[str, str]] = None,
        client: Optional[Any] = None,
    ) -> None:
        self.enabled = bool(enabled)
        self.account_sid = account_sid or ""
        self.auth_token = auth_token or ""
        self.from_number = normalize_whatsapp_number(from_number) if from_number else ""
        self.verify_signature = bool(verify_signature)
        self.public_url = (public_url or "").strip() or None
        self.templates = {k: str(v).strip() for k, v in (templates or {}).items() if v and str(v).strip()}

        if client is not None:
            self.client = client
        elif self.enabled and self.account_sid and self.auth_token:
            try:
                from twilio.rest import Client
                self.client = Client(self.account_sid, self.auth_token)
            except Exception as exc:
                logger.error("Failed to initialize Twilio Client: %s", exc)
                self.client = None
        else:
            self.client = None

    @classmethod
    def from_config(cls, cfg: dict[str, Any]) -> WhatsAppChannel:
        wa_cfg = (cfg.get("channels") or {}).get("whatsapp") or {}
        return cls(
            enabled=bool(wa_cfg.get("enabled", False)),
            account_sid=wa_cfg.get("twilio_account_sid"),
            auth_token=wa_cfg.get("twilio_auth_token"),
            from_number=wa_cfg.get("twilio_phone_number"),
            verify_signature=bool(wa_cfg.get("verify_signature", True)),
            public_url=wa_cfg.get("public_url"),
            templates=wa_cfg.get("templates") if isinstance(wa_cfg.get("templates"), dict) else {},
        )

    @property
    def is_configured(self) -> bool:
        return bool(self.enabled and self.client and self.from_number)

    def start(self, kernel: Kernel) -> None:
        """Webhook-driven channel; inbound handled by Flask blueprint."""
        return None

    def stop(self) -> None:
        return None

    def create_blueprint(
        self,
        kernel: Kernel,
        testing_getter: Optional[Any] = None,
    ) -> Blueprint:
        """Return the Flask Blueprint exposing `/whatsapp` and `/webhook/twilio`."""
        return create_whatsapp_blueprint(
            kernel=kernel,
            channel=self,
            testing_getter=testing_getter,
        )

    def send(self, address: str, message: OutgoingMessage) -> Optional[str]:
        """Send a WhatsApp message via Twilio, using Meta templates (with fallback) when configured."""
        if not self.is_configured:
            logger.warning("WhatsAppChannel: not configured.")
            return None

        target = normalize_whatsapp_number(address)
        if not target:
            logger.warning("WhatsAppChannel: invalid recipient address %r", address)
            return None

        content_sid = self.templates.get(message.template_kind or "") if message.template_kind else None
        if content_sid:
            try:
                kwargs: dict[str, Any] = {
                    "from_": self.from_number,
                    "to": target,
                    "content_sid": content_sid,
                }
                if message.template_vars:
                    sanitized = {
                        str(k): sanitize_template_variable(str(v))
                        for k, v in message.template_vars.items()
                    }
                    kwargs["content_variables"] = json.dumps(sanitized)
                msg = self.client.messages.create(**kwargs)
                sid = getattr(msg, "sid", None)
                logger.info("Sent WhatsApp template (%s) to %s (SID: %s)", content_sid, target, sid)
                return sid
            except Exception as template_err:
                logger.warning(
                    "WhatsApp template (%s) failed to %s: %s. Falling back to body message.",
                    content_sid,
                    target,
                    template_err,
                )

        rendered = format_numbered_choices(message)
        last_sid: Optional[str] = None
        try:
            for part in chunk_text(rendered, WHATSAPP_MAX_LEN):
                msg = self.client.messages.create(
                    from_=self.from_number,
                    to=target,
                    body=part,
                )
                last_sid = getattr(msg, "sid", None)
            logger.info("Sent WhatsApp message to %s (SID: %s)", target, last_sid)
            return last_sid
        except Exception as exc:
            logger.error("Failed to send WhatsApp message to %s: %s", target, exc)
            return None

    def validate_webhook_request(
        self,
        request_obj: Any,
        testing: bool = False,
        validator: Optional[Any] = None,
        webhook_url: Optional[str] = None,
    ) -> bool:
        """Validate incoming Twilio HTTP POST signature (fails closed when auth_token missing)."""
        if testing or getattr(request_obj, "testing", False):
            return True
        if not self.verify_signature:
            return True

        if not self.auth_token and validator is None:
            logger.error(
                "Rejecting Twilio request: no channels.whatsapp.twilio_auth_token configured."
            )
            return False

        signature = request_obj.headers.get("X-Twilio-Signature", "")
        if not signature:
            logger.warning("Twilio signature validation failed: missing X-Twilio-Signature header.")
            return False

        if validator is None:
            from twilio.request_validator import RequestValidator
            val = RequestValidator(self.auth_token)
        else:
            val = validator

        path = getattr(request_obj, "full_path", getattr(request_obj, "path", ""))
        if path.endswith("?"):
            path = path[:-1]

        if webhook_url:
            target_url = webhook_url
        elif self.public_url:
            target_url = f"{self.public_url.rstrip('/')}{path}"
        else:
            target_url = getattr(request_obj, "url", "")
            proto = request_obj.headers.get("X-Forwarded-Proto")
            host = request_obj.headers.get("X-Forwarded-Host")
            if proto and host:
                target_url = f"{proto}://{host}{path}"

        try:
            post_vars = request_obj.form.to_dict()
        except Exception:
            post_vars = {}

        is_valid = val.validate(target_url, post_vars, signature)
        if not is_valid:
            logger.warning("Twilio signature verification failed for URL: %s", target_url)
        return is_valid


def create_whatsapp_blueprint(
    kernel: Kernel,
    channel: WhatsAppChannel,
    testing_getter: Optional[Any] = None,
) -> Blueprint:
    """Create the Flask Blueprint handling `/whatsapp` and `/webhook/twilio`."""
    bp = Blueprint("whatsapp", __name__)

    def require_twilio_auth(fn: Any) -> Any:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            is_testing = bool(testing_getter()) if callable(testing_getter) else False
            if not channel.validate_webhook_request(request, testing=is_testing):
                return Response("Forbidden: Invalid Twilio request signature", status=403)
            return fn(*args, **kwargs)

        return wrapper

    @bp.route("/whatsapp", methods=["POST"])
    @bp.route("/webhook/twilio", methods=["POST"])
    @require_twilio_auth
    def receive_whatsapp() -> str:
        from twilio.twiml.messaging_response import MessagingResponse

        raw_sender = request.form.get("From", "")
        text = (request.form.get("Body") or "").strip()
        sender = canonical_id(raw_sender, default_channel="whatsapp")
        logger.info("Received WhatsApp message (%d chars)", len(text))
        logger.debug("WhatsApp message from %s: %s", sender, text)

        twiml_resp = MessagingResponse()

        def collect_twiml(out: OutgoingMessage) -> None:
            twiml_resp.message(format_numbered_choices(out))

        kernel.handle_message(
            IncomingMessage(sender=sender, text=text, is_button=False),
            reply=collect_twiml,
        )
        return str(twiml_resp)

    return bp
