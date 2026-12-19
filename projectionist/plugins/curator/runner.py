"""
plugins/curator/runner.py
Optional AI Themed Rows (Curator) plugin runner backed by SQLite (`curator_state`, `curator_cooldown`).
"""

from __future__ import annotations

import json
import logging
import random
import sqlite3
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Optional, Set

from projectionist.clients.ai import ai_session, curate_row, resolve_ai_settings
from projectionist.clients.plex import MovieMeta, PlexClient
from projectionist.config import load_config
from projectionist.db import Database, get_db, register_schema

if TYPE_CHECKING:
    from projectionist.core.engine import Kernel

logger = logging.getLogger(__name__)

DEFAULT_MAX_RESULTS = 15
DEFAULT_COOLDOWN_WEEKS = 3

CURATOR_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS curator_state (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    library TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS curator_cooldown (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rating_key INTEGER NOT NULL,
    surfaced_date TEXT NOT NULL
);
"""


def ensure_curator_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(CURATOR_SCHEMA_SQL)


register_schema("curator", ensure_curator_schema)


def _curator_db(db: Optional[Database] = None) -> Database:
    store = db or get_db()
    store.ensure_plugin_schema("curator", ensure_curator_schema)
    return store


def curator_config(cfg: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(cfg, dict):
        return {}
    plugins_cfg = cfg.get("plugins")
    if isinstance(plugins_cfg, dict) and isinstance(plugins_cfg.get("curator"), dict):
        return plugins_cfg["curator"]
    return {}


def load_curator_state(db: Optional[Database] = None) -> list[dict[str, str]]:
    store = _curator_db(db)
    with store.connect() as conn:
        rows = conn.execute("SELECT title, library FROM curator_state ORDER BY id").fetchall()
    return [{"title": r["title"], "library": r["library"]} for r in rows]


def save_curator_state(records: list[dict[str, str]], db: Optional[Database] = None) -> None:
    store = _curator_db(db)
    now_iso = datetime.now().isoformat()
    with store.connect() as conn:
        conn.execute("DELETE FROM curator_state")
        for rec in records:
            if rec.get("title"):
                conn.execute(
                    "INSERT INTO curator_state (title, library, created_at) VALUES (?, ?, ?)",
                    (str(rec["title"]), str(rec.get("library") or "Movies"), now_iso),
                )


def load_cooldown(max_weeks: int = DEFAULT_COOLDOWN_WEEKS, db: Optional[Database] = None) -> Set[int]:
    """Return ratingKeys surfaced within the last `max_weeks` weeks, pruning older rows."""
    store = _curator_db(db)
    cutoff = (datetime.now() - timedelta(weeks=max_weeks)).isoformat()[:10]
    with store.connect() as conn:
        conn.execute("DELETE FROM curator_cooldown WHERE surfaced_date <= ?", (cutoff,))
        rows = conn.execute("SELECT DISTINCT rating_key FROM curator_cooldown").fetchall()
    return {int(r["rating_key"]) for r in rows}


def save_cooldown(new_keys: list[int], db: Optional[Database] = None, surfaced_date: Optional[str] = None) -> None:
    if not new_keys:
        return
    store = _curator_db(db)
    stamp = surfaced_date or datetime.now().isoformat()[:10]
    with store.connect() as conn:
        for key in new_keys:
            conn.execute(
                "INSERT INTO curator_cooldown (rating_key, surfaced_date) VALUES (?, ?)",
                (int(key), stamp),
            )


def _pick(keys: list[int], seen: set[int], max_results: int) -> list[int]:
    if max_results <= 0:
        return []
    shuffled = list(keys)
    random.shuffle(shuffled)
    fresh = [k for k in shuffled if k not in seen][:max_results]
    seen.update(fresh)
    return fresh


def _build_payload(movies: list[MovieMeta]) -> list[dict[str, Any]]:
    return [
        {
            "ratingKey": m.ratingKey,
            "title": m.title,
            "year": m.year,
            "genres": m.genres,
            "rating": m.rating_pct,
        }
        for m in movies
    ]


def _delete_previous_collections(
    client: PlexClient,
    db: Database,
    keep_records: Optional[list[dict[str, str]]] = None,
) -> None:
    keep_pairs = {
        (rec.get("title"), rec.get("library"))
        for rec in (keep_records or [])
    }
    for rec in load_curator_state(db):
        title = rec.get("title")
        lib_name = rec.get("library")
        if title and (title, lib_name) not in keep_pairs:
            try:
                client.delete_collection(title, library_name=lib_name)
            except Exception as exc:
                logger.warning("Could not delete previous curator collection '%s': %s", title, exc)


def run_curator(
    kernel: Optional[Kernel] = None,
    cfg: Optional[dict[str, Any]] = None,
    config_path: Optional[str] = None,
    db: Optional[Database] = None,
    plex: Optional[PlexClient] = None,
) -> dict[str, Any]:
    """Generate weekly AI-themed Plex collections from unwatched movies."""
    resolved_cfg = cfg if cfg is not None else (kernel.config if kernel else load_config(config_path))
    cur_cfg = curator_config(resolved_cfg)
    if not cur_cfg.get("enabled", False):
        logger.info("Curator plugin is disabled in config. Exiting.")
        return {
            "status": "disabled",
            "collections_written": [],
            "records": [],
            "surfaced_keys": [],
        }

    resolved_db = db or (kernel.db if kernel else get_db())
    client = plex or (kernel.plex if kernel else None) or PlexClient.from_config(resolved_cfg)
    try:
        client.connect()
        all_movies = client.fetch_movies(force_refresh=True)
    except Exception as exc:
        logger.error("Curator failed to connect or fetch movies from Plex: %s", exc)
        if kernel is not None:
            kernel.alert_admins(f"Curator failed to connect to Plex: {exc}")
        return {
            "status": "plex_error",
            "collections_written": [],
            "records": [],
            "surfaced_keys": [],
        }

    raw_count = cur_cfg.get("count", 1)
    count = max(0, int(raw_count)) if raw_count is not None else 1
    if count == 0:
        _delete_previous_collections(client, resolved_db)
        save_curator_state([], resolved_db)
        return {
            "status": "completed",
            "collections_written": [],
            "records": [],
            "surfaced_keys": [],
        }

    raw_max = cur_cfg.get("max_results", DEFAULT_MAX_RESULTS)
    max_results = int(raw_max) if raw_max is not None else DEFAULT_MAX_RESULTS
    raw_cd = cur_cfg.get("cooldown_weeks", DEFAULT_COOLDOWN_WEEKS)
    cooldown_weeks = int(raw_cd) if raw_cd is not None else DEFAULT_COOLDOWN_WEEKS

    cooldown_keys = load_cooldown(cooldown_weeks, resolved_db)
    movies = [m for m in all_movies if not m.watched]

    ai_model, ai_api_key, ai_base_url = resolve_ai_settings(resolved_cfg)

    movie_seen: set[int] = set(cooldown_keys)
    exclude_themes: list[str] = []
    collections_written: list[tuple[str, int]] = []
    collections_created_records: list[dict[str, str]] = []
    all_surfaced_keys: list[int] = []
    ai_errors: list[str] = []

    for i in range(count):
        available_movies = [m for m in movies if m.ratingKey not in movie_seen]
        if len(available_movies) < 10:
            logger.warning("Not enough eligible movies left (%d) to curate row. Stopping.", len(available_movies))
            break

        payload = _build_payload(available_movies)
        movies_json = json.dumps(payload, ensure_ascii=False)
        exclude_str = (
            "\nDo NOT reuse any of these existing collection themes: "
            + ", ".join(exclude_themes)
            + ".\n"
            if exclude_themes
            else ""
        )

        try:
            with ai_session(ai_model, api_key=ai_api_key, base_url=ai_base_url) as session:
                result = curate_row(
                    m=session,
                    movies_json=movies_json,
                    exclude_themes_str=exclude_str,
                    valid_keys={m.ratingKey for m in available_movies},
                )
            name, keys = result.name, result.keys
        except Exception as exc:
            logger.error("AI curate error: %s", exc)
            ai_errors.append(str(exc))
            name, keys = "Curator's Pick", []

        keys = _pick(keys, movie_seen, max_results)
        if keys:
            client.upsert_collection(name, keys)
            collections_created_records.append({"title": name, "library": client._library_name})
            exclude_themes.append(name)
            collections_written.append((name, len(keys)))
            all_surfaced_keys.extend(keys)

    if collections_created_records:
        _delete_previous_collections(client, resolved_db, keep_records=collections_created_records)
        save_curator_state(collections_created_records, resolved_db)
        save_cooldown(all_surfaced_keys, resolved_db)
    elif ai_errors:
        logger.warning("Curator produced 0 rows due to AI errors; retaining existing Plex collections.")
        if kernel is not None:
            kernel.alert_admins(f"Curator failed to generate new themed rows ({ai_errors[0]}). Previous rows were kept.")

    return {
        "status": "ai_error" if (ai_errors and not collections_created_records) else "completed",
        "collections_written": collections_written,
        "records": collections_created_records,
        "surfaced_keys": all_surfaced_keys,
    }
