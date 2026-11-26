"""
core/dialogs.py
SQLite-backed per-user multi-turn dialog store with automatic TTL expiration.
Prevents stale prompts from hijacking messages hours or days later.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from projectionist.core.models import canonical_id
from projectionist.db import Database, get_db

DEFAULT_DIALOG_TTL_SECONDS = 1800  # 30 minutes


@dataclass(frozen=True)
class DialogState:
    sender: str
    status: str
    payload: dict[str, Any]
    updated_at: datetime
    expires_at: datetime


class DialogStore:
    """Manages active multi-step prompts per sender in SQLite with TTL expiration."""

    def __init__(self, db: Optional[Database] = None, ttl_seconds: int = DEFAULT_DIALOG_TTL_SECONDS) -> None:
        self._db = db
        self.ttl_seconds = max(1, int(ttl_seconds))

    @property
    def db(self) -> Database:
        return self._db or get_db()

    def get(self, sender: str, now: Optional[datetime] = None) -> Optional[DialogState]:
        """Return active DialogState for `sender`, or None if absent or expired."""
        uid = canonical_id(sender)
        if not uid:
            return None
        current = now or datetime.now(timezone.utc)
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT sender, status, payload_json, updated_at, expires_at FROM dialogs WHERE sender = ?",
                (uid,),
            ).fetchone()
            if row is None:
                return None

            expires_at = datetime.fromisoformat(row["expires_at"])
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)

            if expires_at <= current:
                conn.execute("DELETE FROM dialogs WHERE sender = ?", (uid,))
                return None

            updated_at = datetime.fromisoformat(row["updated_at"])
            if updated_at.tzinfo is None:
                updated_at = updated_at.replace(tzinfo=timezone.utc)

            try:
                payload = json.loads(row["payload_json"])
                if not isinstance(payload, dict):
                    payload = {}
            except ValueError:
                payload = {}

            return DialogState(
                sender=uid,
                status=row["status"],
                payload=payload,
                updated_at=updated_at,
                expires_at=expires_at,
            )

    def set(
        self,
        sender: str,
        status: str,
        payload: Optional[dict[str, Any]] = None,
        now: Optional[datetime] = None,
        ttl_seconds: Optional[int] = None,
    ) -> None:
        """Persist dialog state for `sender`, or clear it when `status == 'IDLE'`."""
        uid = canonical_id(sender)
        if not uid:
            return
        if not status or status == "IDLE":
            self.clear(uid)
            return

        current = now or datetime.now(timezone.utc)
        ttl = self.ttl_seconds if ttl_seconds is None else max(1, int(ttl_seconds))
        expires = current + timedelta(seconds=ttl)
        payload_str = json.dumps(payload or {}, ensure_ascii=False)

        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO dialogs (sender, status, payload_json, updated_at, expires_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(sender) DO UPDATE SET
                    status = excluded.status,
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at,
                    expires_at = excluded.expires_at
                """,
                (uid, status, payload_str, current.isoformat(), expires.isoformat()),
            )

    def clear(self, sender: str) -> bool:
        """Delete any active dialog for `sender`. Returns True if a row was removed."""
        uid = canonical_id(sender)
        if not uid:
            return False
        with self.db.connect() as conn:
            cur = conn.execute("DELETE FROM dialogs WHERE sender = ?", (uid,))
            return cur.rowcount > 0
