"""
channels/telegram.py
Telegram Bot API channel adapter:
- Outbound-only `getUpdates` long polling (no public URL, ngrok, or webhook certs needed)
- Private-chat-only security filter + `/id` onboarding helper for unconfigured users
- Safe HTML escaping (`<title>` -> `&lt;title&gt;`) + `*bold*` -> `<b>bold</b>` rendering
- Native `InlineKeyboardMarkup` buttons for `OutgoingMessage.choices` + `callback_query` routing
"""

from __future__ import annotations

import html
import logging
import re
import threading
import time
from typing import TYPE_CHECKING, Any, Optional

import requests

from projectionist.channels.base import chunk_text
from projectionist.core.commands import parse_command
from projectionist.core.models import IncomingMessage, OutgoingMessage, role_of

if TYPE_CHECKING:
    from projectionist.core.engine import Kernel

logger = logging.getLogger(__name__)

TELEGRAM_MAX_LEN = 4096
TELEGRAM_API_BASE = "https://api.telegram.org"
_BOLD_RE = re.compile(r"\*([^\*\n]+)\*")


def render_telegram_html(text: str) -> str:
    """
    Escape HTML special chars (`&`, `<`, `>`) FIRST so strings like `/keep <title> [year]`
    never break Telegram's HTML parser, then convert `*bold*` into `<b>bold</b>`.
    """
    escaped = html.escape(text or "", quote=False)
    return _BOLD_RE.sub(r"<b>\1</b>", escaped)


def build_inline_keyboard(message: OutgoingMessage) -> Optional[dict[str, Any]]:
    """Build Telegram InlineKeyboardMarkup from OutgoingMessage choices."""
    if not message.choices:
        return None
    rows: list[list[dict[str, str]]] = [
        [{"text": f"{c.key}. {c.label}"[:64], "callback_data": f"choice:{c.key}"}]
        for c in message.choices
    ]
    if message.include_cancel:
        rows.append([{"text": "❌ Cancel", "callback_data": "choice:0"}])
    return {"inline_keyboard": rows}


class TelegramChannel:
    """Hexagonal adapter for Telegram Bot API (long-polling + HTML + inline buttons)."""

    name = "telegram"

    def __init__(
        self,
        enabled: bool = False,
        bot_token: Optional[str] = None,
        poll_timeout: int = 25,
        session: Optional[requests.Session] = None,
        api_base: str = TELEGRAM_API_BASE,
    ) -> None:
        self.enabled = bool(enabled)
        self.bot_token = (bot_token or "").strip()
        self.poll_timeout = max(1, int(poll_timeout))
        self.session = session or requests.Session()
        self._send_lock = threading.Lock()
        self.api_base = api_base.rstrip("/")
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._offset: Optional[int] = None

    @classmethod
    def from_config(cls, cfg: dict[str, Any]) -> TelegramChannel:
        tg_cfg = (cfg.get("channels") or {}).get("telegram") or {}
        return cls(
            enabled=bool(tg_cfg.get("enabled", False)),
            bot_token=tg_cfg.get("bot_token"),
            poll_timeout=int(tg_cfg.get("poll_timeout", 25)),
        )

    @property
    def is_configured(self) -> bool:
        return bool(self.enabled and self.bot_token)

    def _endpoint(self, method: str) -> str:
        return f"{self.api_base}/bot{self.bot_token}/{method}"

    def _redact(self, msg: Any) -> str:
        text = str(msg)
        if self.bot_token:
            return text.replace(self.bot_token, "<REDACTED>")
        return text

    def _api_post(self, method: str, payload: dict[str, Any], timeout: float = 15.0) -> Optional[dict[str, Any]]:
        try:
            with self._send_lock:
                resp = self.session.post(self._endpoint(method), json=payload, timeout=timeout)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict) and data.get("ok"):
                    return data
            logger.error(
                "Telegram %s failed (HTTP %d): %s",
                method,
                resp.status_code,
                self._redact(resp.text[:200]),
            )
        except Exception as exc:
            logger.error("Telegram %s error: %s", method, self._redact(exc))
        return None

    def send(self, address: str, message: OutgoingMessage) -> Optional[str]:
        if not self.is_configured:
            logger.warning("TelegramChannel: not configured.")
            return None

        chat_id = str(address).strip()
        if not chat_id:
            return None

        rendered = render_telegram_html(message.text)
        parts = chunk_text(rendered, TELEGRAM_MAX_LEN)
        markup = build_inline_keyboard(message)

        last_id: Optional[str] = None
        for idx, part in enumerate(parts):
            payload: dict[str, Any] = {
                "chat_id": chat_id,
                "text": part,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            }
            if markup and idx == len(parts) - 1:
                payload["reply_markup"] = markup

            res = self._api_post("sendMessage", payload)
            if res and isinstance(res.get("result"), dict):
                mid = res["result"].get("message_id")
                if mid is not None:
                    last_id = str(mid)
        return last_id

    def _answer_callback(self, callback_id: str) -> None:
        self._api_post("answerCallbackQuery", {"callback_query_id": callback_id}, timeout=5.0)

    def sync_commands_menu(self, kernel: Kernel) -> None:
        """Register slash commands in Telegram's native command menu (best effort)."""
        if not self.is_configured:
            return
        commands = [
            {"command": spec.name, "description": spec.summary[:256]}
            for spec in kernel.commands.all()
        ]
        self._api_post("setMyCommands", {"commands": commands}, timeout=10.0)

    def process_update(self, update: dict[str, Any], kernel: Kernel) -> None:
        """Process a single Telegram Update object (`message` or `callback_query`)."""
        if not isinstance(update, dict):
            return

        # 1. Button tap via InlineKeyboardMarkup
        if "callback_query" in update and isinstance(update["callback_query"], dict):
            cq = update["callback_query"]
            cq_id = cq.get("id")
            if cq_id:
                self._answer_callback(str(cq_id))

            msg = cq.get("message") or {}
            chat = msg.get("chat") or {}
            if chat.get("type") != "private":
                return

            from_user = cq.get("from") or {}
            user_id = from_user.get("id")
            if user_id is None:
                return

            sender = f"telegram:{user_id}"
            if role_of(sender, kernel.users) is None:
                return

            data = str(cq.get("data") or "")
            if data.startswith("choice:"):
                choice_key = data.split(":", 1)[1].strip()
                kernel.handle_message(
                    IncomingMessage(sender=sender, text=choice_key, is_button=True),
                )
            return

        # 2. Standard text message
        msg = update.get("message")
        if not isinstance(msg, dict):
            return

        chat = msg.get("chat") or {}
        if chat.get("type") != "private":
            # Security: ignore group/supergroup/channel chats
            return

        from_user = msg.get("from") or {}
        user_id = from_user.get("id")
        if user_id is None:
            return

        text = (msg.get("text") or "").strip()
        if not text:
            return

        sender = f"telegram:{user_id}"
        if role_of(sender, kernel.users) is None:
            parsed = parse_command(text)
            if parsed and parsed[0] == "id":
                self._api_post(
                    "sendMessage",
                    {
                        "chat_id": str(chat.get("id", user_id)),
                        "text": f"🪪 Your Projectionist ID is: <code>{sender}</code>",
                        "parse_mode": "HTML",
                    },
                )
            return

        kernel.handle_message(IncomingMessage(sender=sender, text=text, is_button=False))

    def _poll_loop(self, kernel: Kernel) -> None:
        logger.info("TelegramChannel: long-polling started.")
        self.sync_commands_menu(kernel)
        poll_session = requests.Session()
        try:
            while not self._stop_event.is_set():
                payload: dict[str, Any] = {
                    "timeout": self.poll_timeout,
                    "allowed_updates": ["message", "callback_query"],
                }
                if self._offset is not None:
                    payload["offset"] = self._offset

                try:
                    resp = poll_session.post(
                        self._endpoint("getUpdates"),
                        json=payload,
                        timeout=self.poll_timeout + 10,
                    )
                    if resp.status_code == 200:
                        data = resp.json()
                        for upd in (data.get("result") or []) if isinstance(data, dict) else []:
                            upd_id = upd.get("update_id")
                            if isinstance(upd_id, int):
                                self._offset = upd_id + 1
                            try:
                                self.process_update(upd, kernel)
                            except Exception as exc:
                                logger.error("Telegram update handler error: %s", self._redact(exc))
                    elif resp.status_code == 409:
                        logger.warning("Telegram getUpdates conflict (HTTP 409: another bot instance may be polling).")
                        self._stop_event.wait(5.0)
                    else:
                        logger.warning("Telegram getUpdates returned HTTP %d", resp.status_code)
                        self._stop_event.wait(3.0)
                except Exception as exc:
                    if not self._stop_event.is_set():
                        logger.warning("Telegram polling transient error: %s", self._redact(exc))
                        self._stop_event.wait(3.0)
        finally:
            poll_session.close()

    def start(self, kernel: Kernel) -> None:
        if not self.is_configured:
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._poll_loop, args=(kernel,), daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
