"""Hexagonal chat channel adapters for Projectionist."""

from projectionist.channels.base import Channel, OutboundDispatcher, chunk_text, format_numbered_choices
from projectionist.channels.discord import DiscordChannel
from projectionist.channels.telegram import TelegramChannel
from projectionist.channels.whatsapp import WhatsAppChannel, create_whatsapp_blueprint

__all__ = [
    "Channel",
    "DiscordChannel",
    "OutboundDispatcher",
    "TelegramChannel",
    "WhatsAppChannel",
    "chunk_text",
    "create_whatsapp_blueprint",
    "format_numbered_choices",
]
