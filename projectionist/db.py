"""
db.py
Embedded SQLite database (WAL mode) for Projectionist core, with a schema
registration hook so optional plugins own their own tables and migrations.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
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
    protect INTEGER NOT NULL DEFAULT 1,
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
