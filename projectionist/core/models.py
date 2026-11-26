"""
core/models.py
Domain primitives for Projectionist's Chat Core:
- Namespaced user identities ('whatsapp:+...', 'telegram:...', 'discord:...') and roles
- Recipient resolution helpers (importer-or-admins, everyone-except-sender)
- Normalized IncomingMessage, OutgoingMessage, and interactive Choice envelopes
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

ADMIN = "admin"
USER = "user"
VALID_ROLES = (ADMIN, USER)
KNOWN_CHANNELS = ("whatsapp", "telegram", "discord")


def canonical_id(raw: Optional[str | int], default_channel: Optional[str] = None) -> str:
    """
    Normalize a user identifier into '<channel>:<address>'.
    - Existing '<channel>:<address>' strings keep their lowercase channel prefix.
    - Bare '+...' phone numbers default to 'whatsapp:+...'.
    - When `default_channel` is supplied, unprefixed values get '<default_channel>:<value>'.
    - Blank/None returns ''.
    """
    if raw is None:
        return ""
    cleaned = str(raw).strip()
    if not cleaned:
        return ""

    if ":" in cleaned:
        prefix, _, rest = cleaned.partition(":")
        prefix_clean = prefix.strip().lower()
        rest_clean = rest.strip()
        if prefix_clean and rest_clean:
            return f"{prefix_clean}:{rest_clean}"
        return ""

    if default_channel:
        return f"{default_channel.strip().lower()}:{cleaned}"

    if cleaned.startswith("+"):
        return f"whatsapp:{cleaned}"

    return ""


def split_user_id(user_id: Optional[str]) -> tuple[str, str]:
    """Split '<channel>:<address>' into (channel, address), or ('', '') if invalid."""
    norm = canonical_id(user_id)
    if not norm or ":" not in norm:
        return "", ""
    prefix, _, rest = norm.partition(":")
    return prefix, rest


def load_users(cfg: Optional[dict[str, Any]]) -> dict[str, str]:
    """
    Parse `users` list ([{id: '<channel>:<id>', role: 'admin'|'user'}]) into {canonical_id: role}.
    Missing `role` defaults to 'user'. Raises ValueError on malformed entries.
    """
    if not isinstance(cfg, dict):
        return {}

    entries = cfg.get("users") or []
    if not isinstance(entries, list):
        raise ValueError("`users` must be a list of {id, role} mappings")

    result: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError(f"users entries must be mappings, got: {entry!r}")
        raw_id = entry.get("id")
        uid = canonical_id(raw_id)
        role = entry.get("role") or USER
        if not uid or role not in VALID_ROLES:
            raise ValueError(
                f"users entries need a prefixed id (e.g. 'telegram:123') and role admin/user, got: {entry!r}"
            )
        result[uid] = role
    return result


def role_of(sender: Optional[str], users: dict[str, str]) -> Optional[str]:
    """Return the sender's role ('admin' or 'user'), or None if unauthorized."""
    uid = canonical_id(sender)
    return users.get(uid) if uid else None


def user_ids(users: dict[str, str], role: Optional[str] = None) -> list[str]:
    """Return all allowed canonical user IDs, optionally filtered by role."""
    return [uid for uid, r in users.items() if role is None or r == role]


def importer_or_admins(sender: Optional[str], users: dict[str, str]) -> list[str]:
    """Send collection progress to the importer if still authorized, else fall back to admins."""
    uid = canonical_id(sender)
    if uid and uid in users:
        return [uid]
    return user_ids(users, ADMIN)


def everyone_except(sender: Optional[str], users: dict[str, str]) -> list[str]:
    """Return all authorized user IDs except `sender`."""
    uid = canonical_id(sender)
    return [u for u in user_ids(users) if u != uid]


@dataclass(frozen=True)
class Choice:
    """One selectable option in an interactive prompt."""
    key: str
    label: str


@dataclass(frozen=True)
class IncomingMessage:
    """Normalized inbound message or button selection from any chat channel."""
    sender: str
    text: str
    is_button: bool = False


@dataclass(frozen=True)
class OutgoingMessage:
    """
    Normalized outbound message.
    - Channels with native buttons (Telegram, Discord) render `choices` as inline buttons.
    - Text-only channels (WhatsApp) append `1️⃣ <label>` lines and `❌ Reply 0 to Cancel`.
    - `template_kind` / `template_vars` carry optional WhatsApp Meta template metadata.
    """
    text: str
    choices: tuple[Choice, ...] = ()
    include_cancel: bool = False
    template_kind: Optional[str] = None
    template_vars: Optional[dict[str, str]] = None
