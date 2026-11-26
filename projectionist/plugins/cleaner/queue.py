"""
plugins/cleaner/queue.py
SQLite-backed deletion grace queue (`flagged_movies`, supporting movies & TV shows)
and run history (`cleaner_runs`).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from typing import Any, Optional

from projectionist.db import Database, get_db, register_schema
from projectionist.plugins.cleaner.retention import Flag

RUN_HISTORY_LIMIT = 5

CLEANER_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS flagged_movies (
    rating_key INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    year INTEGER,
    tmdb_id INTEGER,
    tvdb_id INTEGER,
    media_type TEXT NOT NULL DEFAULT 'movie',
    library TEXT,
    rule TEXT NOT NULL,
    reason TEXT NOT NULL,
    idle_days INTEGER NOT NULL DEFAULT 0,
    flagged_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cleaner_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ran_at TEXT NOT NULL,
    summary_json TEXT NOT NULL
);
"""


def ensure_cleaner_schema(conn: sqlite3.Connection) -> None:
    """Create cleaner tables and apply column migrations if missing."""
    conn.executescript(CLEANER_SCHEMA_SQL)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(flagged_movies)").fetchall()}
    if "tvdb_id" not in cols:
        conn.execute("ALTER TABLE flagged_movies ADD COLUMN tvdb_id INTEGER;")
    if "media_type" not in cols:
        conn.execute("ALTER TABLE flagged_movies ADD COLUMN media_type TEXT NOT NULL DEFAULT 'movie';")
    if "library" not in cols:
        conn.execute("ALTER TABLE flagged_movies ADD COLUMN library TEXT;")


register_schema("cleaner", ensure_cleaner_schema)


def _cleaner_db(db: Optional[Database] = None) -> Database:
    store = db or get_db()
    store.ensure_plugin_schema("cleaner", ensure_cleaner_schema)
    return store


def load_flagged(db: Optional[Database] = None) -> dict[str, dict[str, Any]]:
    """Load the deletion queue keyed by str(rating_key)."""
    store = _cleaner_db(db)
    with store.connect() as conn:
        rows = conn.execute(
            """
            SELECT rating_key, title, year, tmdb_id, tvdb_id, media_type, library, rule, reason, idle_days, flagged_at
            FROM flagged_movies
            """
        ).fetchall()
    return {
        str(r["rating_key"]): {
            "title": r["title"],
            "year": r["year"],
            "tmdb_id": r["tmdb_id"],
            "tvdb_id": r["tvdb_id"],
            "media_type": r["media_type"] or "movie",
            "library": r["library"],
            "rule": r["rule"],
            "reason": r["reason"],
            "idle_days": r["idle_days"],
            "flagged_at": r["flagged_at"],
        }
        for r in rows
    }


def save_flagged(queue: dict[str, dict[str, Any]], db: Optional[Database] = None) -> None:
    """Replace the deletion queue atomically in SQLite."""
    store = _cleaner_db(db)
    with store.connect() as conn:
        conn.execute("DELETE FROM flagged_movies")
        for key_str, entry in queue.items():
            conn.execute(
                """
                INSERT INTO flagged_movies
                    (rating_key, title, year, tmdb_id, tvdb_id, media_type, library, rule, reason, idle_days, flagged_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(key_str),
                    str(entry["title"]),
                    entry.get("year"),
                    entry.get("tmdb_id"),
                    entry.get("tvdb_id"),
                    str(entry.get("media_type") or "movie"),
                    entry.get("library"),
                    str(entry["rule"]),
                    str(entry["reason"]),
                    int(entry.get("idle_days", 0)),
                    str(entry["flagged_at"]),
                ),
            )


def reconcile(
    flags: list[Flag],
    queue: dict[str, dict[str, Any]],
    now: datetime,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """
    Build the updated deletion queue from current flags:
    - Still-flagged items keep their original `flagged_at`.
    - Newly flagged items are stamped `now`.
    - Items no longer flagged drop off the queue.
    """
    fresh: dict[str, dict[str, Any]] = {}
    added: list[dict[str, Any]] = []
    for flag in flags:
        item = flag.movie
        key = str(item.ratingKey)
        entry = {
            "title": item.title,
            "year": item.year,
            "tmdb_id": getattr(item, "tmdb_id", None),
            "tvdb_id": getattr(item, "tvdb_id", None),
            "media_type": getattr(item, "media_type", "movie"),
            "library": getattr(item, "library_name", None),
            "rule": flag.rule,
            "reason": flag.reason,
            "idle_days": flag.idle_days,
            "flagged_at": queue.get(key, {}).get("flagged_at") or now.isoformat(),
        }
        fresh[key] = entry
        if key not in queue:
            added.append(entry)
    return fresh, added


def deletion_date(entry: dict[str, Any], grace_days: int) -> datetime:
    return datetime.fromisoformat(entry["flagged_at"]) + timedelta(days=grace_days)


def sort_key(entry: dict[str, Any]) -> tuple[str, int]:
    """Oldest flag first; ties broken by most idle first."""
    return entry["flagged_at"], -int(entry.get("idle_days", 0))


def due_keys(queue: dict[str, dict[str, Any]], grace_days: int, now: datetime) -> list[str]:
    """Keys whose grace window has passed, ordered for deletion."""
    due = [k for k, e in queue.items() if deletion_date(e, grace_days) <= now]
    return sorted(due, key=lambda k: sort_key(queue[k]))


def dequeue(rating_key: int | str, db: Optional[Database] = None) -> bool:
    """Atomically remove an item from `flagged_movies` (e.g. when rescued by `/keep`)."""
    store = _cleaner_db(db)
    with store.connect() as conn:
        cur = conn.execute("DELETE FROM flagged_movies WHERE rating_key = ?", (int(rating_key),))
        return cur.rowcount > 0


def load_cleaner_runs(db: Optional[Database] = None, limit: int = RUN_HISTORY_LIMIT) -> list[dict[str, Any]]:
    """Return the most recent cleaner runs, newest first."""
    store = _cleaner_db(db)
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT summary_json FROM cleaner_runs ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    runs: list[dict[str, Any]] = []
    for r in rows:
        try:
            data = json.loads(r["summary_json"])
            if isinstance(data, dict):
                runs.append(data)
        except ValueError:
            pass
    return runs


def record_cleaner_run(
    result: dict[str, Any],
    db: Optional[Database] = None,
    limit: int = RUN_HISTORY_LIMIT,
) -> None:
    """Record a completed cleaner run and prune history beyond `limit`."""
    if result.get("status") == "disabled":
        return
    entry = {
        "at": datetime.now().astimezone().isoformat(timespec="minutes"),
        "status": result.get("status"),
        "dry_run": bool(result.get("dry_run")),
        "deleted": result.get("deleted", []),
        "failed": result.get("failed", []),
        "cleanup_issues": result.get("cleanup_issues", []),
        "flagged": len(result.get("flagged", [])),
        "queued": result.get("queued", 0),
        "deferred": result.get("deferred", 0),
    }
    store = _cleaner_db(db)
    with store.connect() as conn:
        conn.execute(
            "INSERT INTO cleaner_runs (ran_at, summary_json) VALUES (?, ?)",
            (entry["at"], json.dumps(entry, ensure_ascii=False)),
        )
        conn.execute(
            """
            DELETE FROM cleaner_runs
            WHERE id NOT IN (SELECT id FROM cleaner_runs ORDER BY id DESC LIMIT ?)
            """,
            (int(limit),),
        )
