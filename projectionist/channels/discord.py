"""
channels/discord.py
Discord channel adapter:
- Outbound: HTTP v10 REST DM sender (`POST /users/@me/channels` -> `POST /channels/{id}/messages`)
  with `**bold**` Markdown rendering, 2,000-char line chunking, and native Discord Action Row buttons.
- Inbound: `discord.py` gateway listener in a daemon thread (DMs only, `!cmd` -> `/cmd` alias,
  `/id` onboarding helper, and button click `InteractionType.component` handling).
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
from typing import TYPE_CHECKING, Any, Optional

import requests

from projectionist.channels.base import chunk_text
from projectionist.core.commands import parse_command
from projectionist.core.models import IncomingMessage, OutgoingMessage, role_of

if TYPE_CHECKING:
    from projectionist.core.engine import Kernel

logger = logging.getLogger(__name__)

DISCORD_MAX_LEN = 2000
DISCORD_API_BASE = "https://discord.com/api/v10"
_SINGLE_BOLD_RE = re.compile(r"(?<!\*)\*([^\*\n]+)\*(?!\*)")


def render_discord_markdown(text: str) -> str:
    """Convert single-asterisk `*bold*` into Discord `**bold**` without mangling existing `**`."""
    return _SINGLE_BOLD_RE.sub(r"**\1**", text or "")


def _truncate_button_label(text: str, limit: int = 80) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def build_discord_components(message: OutgoingMessage) -> list[dict[str, Any]]:
    """
    Build Discord message `components` (Action Rows + Buttons) from OutgoingMessage.choices.
    Discord permits up to 5 Action Rows per message and up to 5 buttons per row.
    """
    if not message.choices:
        return []

    buttons: list[dict[str, Any]] = [
        {
            "type": 2,
            "style": 1,  # Primary (Blurple)
            "label": _truncate_button_label(f"{c.key}. {c.label}"),
            "custom_id": f"choice:{c.key}",
        }
        for c in message.choices
    ]
    if message.include_cancel:
        buttons.append(
            {
                "type": 2,
                "style": 4,  # Danger (Red)
                "label": "❌ Cancel",
                "custom_id": "choice:0",
            }
        )

    per_row = 1 if len(buttons) <= 5 else 2
    rows: list[dict[str, Any]] = []
    for idx in range(0, min(len(buttons), 25), per_row):
        rows.append({"type": 1, "components": buttons[idx : idx + per_row]})
        if len(rows) == 5:
            break
    return rows


def normalize_discord_text(text: str, allow_bang_commands: bool = True) -> str:
    """Rewrite `!cmd ...` to `/cmd ...` when bang-command aliasing is enabled."""
    cleaned = (text or "").strip()
    if allow_bang_commands and len(cleaned) > 1 and cleaned.startswith("!") and cleaned[1].isalpha():
        return "/" + cleaned[1:]
    return cleaned


class DiscordChannel:
    """Hexagonal adapter for Discord DMs (REST outbound + discord.py gateway inbound)."""

    name = "discord"

    def __init__(
        self,
        enabled: bool = False,
        bot_token: Optional[str] = None,
        allow_bang_commands: bool = True,
        session: Optional[requests.Session] = None,
        api_base: str = DISCORD_API_BASE,
    ) -> None:
        self.enabled = bool(enabled)
        self.bot_token = (bot_token or "").strip()
        self.allow_bang_commands = bool(allow_bang_commands)
        self.session = session or requests.Session()
        self._rest_lock = threading.Lock()
        self.api_base = api_base.rstrip("/")
        self._dm_channel_cache: dict[str, str] = {}
        self._cache_lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._client: Optional[Any] = None
        self._thread: Optional[threading.Thread] = None

    @classmethod
    def from_config(cls, cfg: dict[str, Any]) -> DiscordChannel:
        dc_cfg = (cfg.get("channels") or {}).get("discord") or {}
        return cls(
            enabled=bool(dc_cfg.get("enabled", False)),
            bot_token=dc_cfg.get("bot_token"),
            allow_bang_commands=bool(dc_cfg.get("allow_bang_commands", True)),
        )

    @property
    def is_configured(self) -> bool:
        return bool(self.enabled and self.bot_token)

    @property
    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bot {self.bot_token}",
            "Content-Type": "application/json",
        }

    def _get_dm_channel_id(self, user_id: str) -> Optional[str]:
        with self._cache_lock:
            cached = self._dm_channel_cache.get(user_id)
        if cached:
            return cached

        try:
            with self._rest_lock:
                resp = self.session.post(
                    f"{self.api_base}/users/@me/channels",
                    headers=self._headers,
                    json={"recipient_id": str(user_id)},
                    timeout=10.0,
                )
            if resp.status_code in (200, 201):
                cid = (resp.json() or {}).get("id")
                if cid:
                    with self._cache_lock:
                        self._dm_channel_cache[user_id] = str(cid)
                    return str(cid)
            logger.error("Discord open DM failed for %s (HTTP %d): %s", user_id, resp.status_code, resp.text[:200])
        except Exception as exc:
            logger.error("Discord open DM error for %s: %s", user_id, exc)
        return None

    def send(self, address: str, message: OutgoingMessage) -> Optional[str]:
        if not self.is_configured:
            logger.warning("DiscordChannel: not configured.")
            return None

        user_id = str(address).strip()
        if not user_id:
            return None

        channel_id = self._get_dm_channel_id(user_id)
        if not channel_id:
            return None

        rendered = render_discord_markdown(message.text)
        parts = chunk_text(rendered, DISCORD_MAX_LEN)
        components = build_discord_components(message)

        last_id: Optional[str] = None
        for idx, part in enumerate(parts):
            payload: dict[str, Any] = {"content": part}
            if components and idx == len(parts) - 1:
                payload["components"] = components
            try:
                with self._rest_lock:
                    resp = self.session.post(
                        f"{self.api_base}/channels/{channel_id}/messages",
                        headers=self._headers,
                        json=payload,
                        timeout=15.0,
                    )
                if resp.status_code in (200, 201):
                    mid = (resp.json() or {}).get("id")
                    if mid is not None:
                        last_id = str(mid)
                else:
                    logger.error(
                        "Discord send message failed to %s (HTTP %d): %s",
                        user_id,
                        resp.status_code,
                        resp.text[:200],
                    )
            except Exception as exc:
                logger.error("Discord send message error to %s: %s", user_id, exc)
        return last_id

    # ------------------------------------------------------------------
    # Pure Inbound Handlers (Directly testable without live gateway)
    # ------------------------------------------------------------------

    def handle_dm_message(
        self,
        *,
        author_id: str | int,
        is_bot: bool,
        is_dm: bool,
        content: str,
        kernel: Kernel,
    ) -> None:
        if is_bot or not is_dm:
            return

        uid_str = str(author_id).strip()
        if not uid_str:
            return

        text = normalize_discord_text(content, allow_bang_commands=self.allow_bang_commands)
        if not text:
            return

        sender = f"discord:{uid_str}"
        if role_of(sender, kernel.users) is None:
            parsed = parse_command(text)
            if parsed and parsed[0] == "id":
                self.send(uid_str, OutgoingMessage(f"🪪 Your Projectionist ID is: `{sender}`"))
            return

        kernel.handle_message(IncomingMessage(sender=sender, text=text, is_button=False))

    def handle_button_interaction(
        self,
        *,
        author_id: str | int,
        is_dm: bool,
        custom_id: str,
        kernel: Kernel,
    ) -> None:
        if not is_dm:
            return
        uid_str = str(author_id).strip()
        sender = f"discord:{uid_str}"
        if role_of(sender, kernel.users) is None:
            return
        if (custom_id or "").startswith("choice:"):
            choice_key = custom_id.split(":", 1)[1].strip()
            kernel.handle_message(IncomingMessage(sender=sender, text=choice_key, is_button=True))

    # ------------------------------------------------------------------
    # Gateway Lifecycle
    # ------------------------------------------------------------------

    def _gateway_runner(self, kernel: Kernel) -> None:
        import discord

        intents = discord.Intents.none()
        intents.dm_messages = True

        channel_self = self

        class _Client(discord.Client):
            async def on_ready(self) -> None:
                logger.info("DiscordChannel connected as %s", self.user)

            async def on_message(self, message: discord.Message) -> None:
                is_dm = message.guild is None
                is_bot = bool(getattr(message.author, "bot", False))
                kernel.spawn(
                    channel_self.handle_dm_message,
                    author_id=message.author.id,
                    is_bot=is_bot,
                    is_dm=is_dm,
                    content=message.content or "",
                    kernel=kernel,
                )

            async def on_interaction(self, interaction: discord.Interaction) -> None:
                if interaction.type != discord.InteractionType.component:
                    return
                try:
                    await interaction.response.defer()
                except Exception:
                    pass
                data = interaction.data or {}
                custom_id = str(data.get("custom_id") or "")
                is_dm = interaction.guild_id is None
                user_obj = interaction.user
                if user_obj is not None:
                    kernel.spawn(
                        channel_self.handle_button_interaction,
                        author_id=user_obj.id,
                        is_dm=is_dm,
                        custom_id=custom_id,
                        kernel=kernel,
                    )

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        client = _Client(intents=intents)
        self._client = client
        try:
            loop.run_until_complete(client.start(self.bot_token))
        except Exception as exc:
            logger.error("Discord gateway stopped: %s", exc)
        finally:
            try:
                loop.close()
            except Exception:
                pass

    def start(self, kernel: Kernel) -> None:
        if not self.is_configured:
            return
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._gateway_runner, args=(kernel,), daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._client and self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self._client.close(), self._loop)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
