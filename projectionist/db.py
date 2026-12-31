"""
db.py
Embedded SQLite database (WAL mode) for Projectionist core, with a schema
registration hook so optional plugins own their own tables and migrations.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, Optional, Union

from projectionist.config import get_data_dir

SchemaHook = Callable[[sqlite3.Connection], None]

CORE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS dialogs (
    sender TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tracked_collections (
    title TEXT PRIMARY KEY,
    sender TEXT,
    created_at TEXT NOT NULL,
    protect INTEGER NOT NULL DEFAULT 0,
    promote INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS tracked_collection_items (
    collection_title TEXT NOT NULL,
    tmdb_id TEXT NOT NULL,
    title TEXT NOT NULL,
    year TEXT,
    media_type TEXT NOT NULL DEFAULT 'movie',
    status TEXT NOT NULL DEFAULT 'pending',
    rating_key INTEGER,
    PRIMARY KEY (collection_title, tmdb_id),
    FOREIGN KEY (collection_title) REFERENCES tracked_collections(title) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS media_requests (
    tmdb_id INTEGER NOT NULL,
    media_type TEXT NOT NULL DEFAULT 'movie',
    title TEXT,
    sender TEXT NOT NULL,
    role TEXT NOT NULL,
    origin TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    PRIMARY KEY (tmdb_id, media_type, sender)
);
"""

_SCHEMA_HOOKS_LOCK = threading.Lock()
_SCHEMA_HOOKS: dict[str, SchemaHook] = {}


def register_schema(name: str, hook: SchemaHook) -> None:
    """Register a plugin or extension schema initializer executed on Database initialization."""
    with _SCHEMA_HOOKS_LOCK:
        _SCHEMA_HOOKS[name] = hook


class Database:
    """Thread-safe SQLite WAL database wrapper."""

    def __init__(self, path: Optional[Union[Path, str]] = None) -> None:
        self.path = Path(path) if path is not None else (get_data_dir() / "projectionist.db")
        self._lock = threading.RLock()
        self._initialized = False
        self._applied_hooks: set[str] = set()

    def _open(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def ensure_schema(self) -> None:
        with self._SCHEMA_SNAPSHOT() as hooks:
            with self._lock:
                if self._initialized and self.path.exists() and set(hooks).issubset(self._applied_hooks):
                    return
                conn = self._open()
                try:
                    with conn:
                        if not self._initialized or not self.path.exists():
                            conn.executescript(CORE_SCHEMA_SQL)
                        for name, hook in hooks.items():
                            if name not in self._applied_hooks or not self._initialized:
                                hook(conn)
                                self._applied_hooks.add(name)
                    self._initialized = True
                finally:
                    conn.close()

    @staticmethod
    @contextmanager
    def _SCHEMA_SNAPSHOT() -> Iterator[dict[str, SchemaHook]]:
        with _SCHEMA_HOOKS_LOCK:
            snap = dict(_SCHEMA_HOOKS)
        yield snap

    def ensure_plugin_schema(self, name: str, hook: SchemaHook) -> None:
        """Ensure `hook` has been registered and applied on this Database instance."""
        register_schema(name, hook)
        self.ensure_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """Yield a transaction-managed SQLite connection under a re-entrant thread lock."""
        self.ensure_schema()
        with self._lock:
            conn = self._open()
            try:
                with conn:
                    yield conn
            finally:
                conn.close()


_DEFAULT_DB_LOCK = threading.Lock()
_DEFAULT_DB: Optional[Database] = None


def get_db() -> Database:
    """Return the process-wide Database instance."""
    global _DEFAULT_DB
    with _DEFAULT_DB_LOCK:
        if _DEFAULT_DB is None:
            _DEFAULT_DB = Database()
        return _DEFAULT_DB


def set_db(db: Optional[Union[Database, Path, str]]) -> Database:
    """Override the process-wide Database instance (used by app startup and test fixtures)."""
    global _DEFAULT_DB
    with _DEFAULT_DB_LOCK:
        if db is None:
            _DEFAULT_DB = Database()
        elif isinstance(db, Database):
            _DEFAULT_DB = db
        else:
            _DEFAULT_DB = Database(db)
        return _DEFAULT_DB


def record_media_request(
    db: Database,
    *,
    tmdb_id: int,
    media_type: str = "movie",
    title: Optional[str],
    sender: str,
    role: str,
    origin: str,
    requested_at: Optional[str] = None,
) -> None:
    """
    Insert or update a successful media request keyed by (tmdb_id, media_type, sender).
    Never downgrades a single-item origin ('chat', 'source_link') to 'collection'.
    """
    stamp = requested_at or datetime.now(timezone.utc).isoformat()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO media_requests (tmdb_id, media_type, title, sender, role, origin, requested_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(tmdb_id, media_type, sender) DO UPDATE SET
                title = COALESCE(excluded.title, media_requests.title),
                role = excluded.role,
                origin = CASE
                    WHEN media_requests.origin IN ('chat', 'source_link') AND excluded.origin = 'collection'
                        THEN media_requests.origin
                    ELSE excluded.origin
                END,
                requested_at = CASE
                    WHEN excluded.requested_at > media_requests.requested_at
                        THEN excluded.requested_at
                    ELSE media_requests.requested_at
                END
            """,
            (int(tmdb_id), str(media_type), title, str(sender), str(role), str(origin), stamp),
        )


def get_media_request_summary(
    db: Database,
    media_type: str = "movie",
) -> dict[int, dict[str, object]]:
    """Aggregate media_requests by tmdb_id for a given media_type."""
    with db.connect() as conn:
        rows = conn.execute(
            """
            SELECT tmdb_id, origin, requested_at
            FROM media_requests
            WHERE media_type = ?
            """,
            (str(media_type),),
        ).fetchall()

    summary: dict[int, dict[str, object]] = {}
    for row in rows:
        tid = int(row["tmdb_id"])
        origin = str(row["origin"])
        req_at = str(row["requested_at"])
        entry = summary.get(tid)
        if entry is None:
            summary[tid] = {
                "latest_requested_at": req_at,
                "is_single_request": origin in ("chat", "source_link"),
                "origins": {origin},
            }
        else:
            if req_at > str(entry["latest_requested_at"]):
                entry["latest_requested_at"] = req_at
            if origin in ("chat", "source_link"):
                entry["is_single_request"] = True
            origins = entry["origins"]
            if isinstance(origins, set):
                origins.add(origin)
    return summary
