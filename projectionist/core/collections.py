"""
core/collections.py
Core Capability #2: External Source Links, List Collections & CollectionTracker (SQLite-backed).
Handles:
- External source link & list ingestion (`Source` protocol in `sources/`)
- Interactive list confirmation (WAITING_LB_COLLECTION)
- Batch Overseerr requests + Plex collection creation + Keep Forever protection
- Startup/periodic Plex reconciliation (`sync_tracked_collections`)
- Live `MediaAvailable` arrival progress to the importer + household announcements
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple, Union

from projectionist.clients.overseerr import OverseerrService
from projectionist.clients.plex import MovieMeta, PlexClient
from projectionist.core.events import MediaAvailable
from projectionist.core.models import (
    ADMIN,
    USER,
    Choice,
    OutgoingMessage,
    canonical_id,
    everyone_except,
    importer_or_admins,
    load_users,
    role_of,
)
from projectionist.core.protection import protect_keys
from projectionist.db import Database, get_db, record_media_request
from projectionist.sources.base import ListPermissionError, Source, SourceItem, SourceList

if TYPE_CHECKING:
    from projectionist.core.engine import Kernel

logger = logging.getLogger(__name__)

WAITING_LB_COLLECTION = "WAITING_LB_COLLECTION"


def _tv_library_name(client: Any) -> str:
    raw = getattr(client, "_tv_library_name", None)
    return raw if isinstance(raw, str) and raw else "TV Shows"


def _fetch_shows_safe(client: Any, force_refresh: bool = False) -> list[Any]:
    if client is None or not hasattr(client, "fetch_shows"):
        return []
    try:
        res = client.fetch_shows(force_refresh=force_refresh)
        return res if isinstance(res, list) else []
    except Exception:
        return []


def _format_preview_list(items: List[str], max_items: int = 5) -> str:
    """Format movie list for chat message preview."""
    if not items:
        return "None"
    if len(items) <= max_items:
        return ", ".join(items)
    return f"{', '.join(items[:max_items])} (+{len(items) - max_items} more)"


class CollectionTracker:
    """
    SQLite-backed tracker for Letterboxd collections waiting on downloads.
    Once every item in a tracked collection becomes available in Plex, the tracking
    record is pruned while the Plex collection and Keep Forever labels remain.
    """

    def __init__(
        self,
        plex: Optional[PlexClient] = None,
        overseerr: Optional[OverseerrService] = None,
        db: Optional[Database] = None,
        config: Optional[dict[str, Any]] = None,
    ) -> None:
        self.plex = plex
        self.overseerr = overseerr
        self._db = db
        self.config = config or {}

    @property
    def db(self) -> Database:
        return self._db or get_db()

    @classmethod
    def from_config(cls, cfg: dict[str, Any], db: Optional[Database] = None) -> CollectionTracker:
        plex = PlexClient.from_config(cfg) if cfg.get("plex") else None
        overseerr = OverseerrService.from_config(cfg) if cfg.get("overseerr") else None
        return cls(plex=plex, overseerr=overseerr, db=db, config=cfg)

    # ------------------------------------------------------------------
    # SQLite persistence
    # ------------------------------------------------------------------

    def list_tracked(self) -> Dict[str, Dict[str, Any]]:
        """Return all active tracked collections and their items."""
        with self.db.connect() as conn:
            colls = conn.execute(
                "SELECT title, sender, created_at, protect, promote FROM tracked_collections ORDER BY created_at"
            ).fetchall()
            if not colls:
                return {}
            items_rows = conn.execute(
                """
                SELECT collection_title, tmdb_id, title, year, media_type, status, rating_key
                FROM tracked_collection_items
                """
            ).fetchall()

        result: Dict[str, Dict[str, Any]] = {}
        for c in colls:
            result[c["title"]] = {
                "title": c["title"],
                "sender": c["sender"],
                "created_at": c["created_at"],
                "protect": bool(c["protect"]),
                "promote": bool(c["promote"]),
                "items": {},
            }
        for it in items_rows:
            parent = result.get(it["collection_title"])
            if parent is not None:
                parent["items"][str(it["tmdb_id"])] = {
                    "title": it["title"],
                    "year": it["year"],
                    "mediaType": it["media_type"],
                    "status": it["status"],
                    "ratingKey": it["rating_key"],
                }
        return result

    def save_collection(
        self,
        title: str,
        sender: Optional[str],
        items: Dict[str, Dict[str, Any]],
        protect: bool = False,
        promote: bool = True,
        created_at: Optional[str] = None,
    ) -> None:
        """Upsert a tracked collection and replace its item rows atomically."""
        if not any(it.get("status") == "pending" for it in items.values()):
            self.remove_collection(title)
            return

        stamp = created_at or datetime.now(timezone.utc).isoformat()
        norm_sender = canonical_id(sender) or sender
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO tracked_collections (title, sender, created_at, protect, promote)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(title) DO UPDATE SET
                    sender = excluded.sender,
                    created_at = excluded.created_at,
                    protect = excluded.protect,
                    promote = excluded.promote
                """,
                (title, norm_sender, stamp, int(bool(protect)), int(bool(promote))),
            )
            conn.execute("DELETE FROM tracked_collection_items WHERE collection_title = ?", (title,))
            for tmdb_str, it in items.items():
                conn.execute(
                    """
                    INSERT INTO tracked_collection_items
                        (collection_title, tmdb_id, title, year, media_type, status, rating_key)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        title,
                        str(tmdb_str),
                        str(it.get("title") or ""),
                        it.get("year"),
                        str(it.get("mediaType") or "movie"),
                        str(it.get("status") or "pending"),
                        it.get("ratingKey"),
                    ),
                )

    def remove_collection(self, title: str) -> bool:
        """Delete a tracked collection (cascade deletes its items). True if removed."""
        with self.db.connect() as conn:
            cur = conn.execute("DELETE FROM tracked_collections WHERE title = ?", (title,))
            return cur.rowcount > 0

    def _mark_items_available(self, updates: Dict[str, List[Tuple[str, Optional[int]]]]) -> None:
        """
        Mark (tmdb_id, rating_key) pairs available per collection and prune finished collections
        in a single ACID transaction.
        """
        with self.db.connect() as conn:
            for coll_title, pairs in updates.items():
                for tmdb_str, rating_key in pairs:
                    conn.execute(
                        """
                        UPDATE tracked_collection_items
                        SET status = 'available', rating_key = COALESCE(?, rating_key)
                        WHERE collection_title = ? AND tmdb_id = ?
                        """,
                        (rating_key, coll_title, str(tmdb_str)),
                    )
                pending = conn.execute(
                    """
                    SELECT COUNT(*) AS cnt FROM tracked_collection_items
                    WHERE collection_title = ? AND status = 'pending'
                    """,
                    (coll_title,),
                ).fetchone()
                if pending and int(pending["cnt"]) == 0:
                    conn.execute("DELETE FROM tracked_collections WHERE title = ?", (coll_title,))

    # ------------------------------------------------------------------
    # Reconciliation & Availability
    # ------------------------------------------------------------------

    def sync_tracked_collections(self, plex: Optional[PlexClient] = None) -> None:
        """
        Reconcile all pending items across tracked collections against Plex.
        Matches by TMDB ID first, then falls back to exact case-insensitive title.
        """
        tracked = self.list_tracked()
        if not tracked:
            return

        client = plex or self.plex
        if not client:
            logger.warning("No PlexClient available for sync_tracked_collections")
            return

        try:
            movies = client.fetch_movies(force_refresh=True)
        except Exception as e:
            logger.error("Error fetching Plex movies during sync: %s", e)
            return

        movies_by_tmdb: Dict[int, Any] = {m.tmdb_id: m for m in movies if m.tmdb_id is not None}
        movies_by_title: Dict[str, Any] = {m.title.lower().strip(): m for m in movies if m.title}

        need_tv = any(
            it.get("mediaType") == "tv" and it.get("status") == "pending"
            for cdata in tracked.values()
            for it in (cdata.get("items") or {}).values()
        )
        shows = _fetch_shows_safe(client, force_refresh=True) if need_tv else []
        shows_by_tmdb: Dict[int, Any] = {s.tmdb_id: s for s in shows if getattr(s, "tmdb_id", None) is not None}
        shows_by_title: Dict[str, Any] = {s.title.lower().strip(): s for s in shows if getattr(s, "title", None)}
        tv_lib = _tv_library_name(client)

        db_updates: Dict[str, List[Tuple[str, Optional[int]]]] = {}
        for coll_title, coll_data in tracked.items():
            items = coll_data.get("items", {})
            movie_keys_to_add: List[int] = []
            tv_keys_to_add: List[int] = []
            matched_pairs: List[Tuple[str, Optional[int]]] = []

            for tmdb_str, item in items.items():
                if item.get("status") != "pending":
                    continue
                is_tv = item.get("mediaType") == "tv"
                by_tmdb = shows_by_tmdb if is_tv else movies_by_tmdb
                by_title = shows_by_title if is_tv else movies_by_title

                matched_obj: Optional[Any] = None
                try:
                    matched_obj = by_tmdb.get(int(tmdb_str))
                except (ValueError, TypeError):
                    pass

                if not matched_obj and item.get("title"):
                    matched_obj = by_title.get(item["title"].lower().strip())

                if matched_obj:
                    if is_tv:
                        tv_keys_to_add.append(matched_obj.ratingKey)
                    else:
                        movie_keys_to_add.append(matched_obj.ratingKey)
                    matched_pairs.append((tmdb_str, matched_obj.ratingKey))

            if movie_keys_to_add:
                try:
                    client.add_to_collection(
                        coll_title,
                        movie_keys_to_add,
                        promote=coll_data.get("promote", True),
                    )
                    if coll_data.get("protect", False):
                        protect_keys(client, movie_keys_to_add, coll_title, self.config)
                except Exception as e:
                    logger.error("Error syncing movies to collection '%s': %s", coll_title, e)

            if tv_keys_to_add:
                try:
                    client.add_to_collection(
                        coll_title,
                        tv_keys_to_add,
                        promote=coll_data.get("promote", True),
                        library_name=tv_lib,
                    )
                    if coll_data.get("protect", False):
                        protect_keys(client, tv_keys_to_add, coll_title, self.config, library_name=tv_lib)
                except Exception as e:
                    logger.error("Error syncing shows to collection '%s': %s", coll_title, e)

            if matched_pairs:
                db_updates[coll_title] = matched_pairs

        if db_updates:
            self._mark_items_available(db_updates)

    def handle_media_available(
        self,
        tmdb_id: int,
        title_hint: Optional[str] = None,
        plex: Optional[PlexClient] = None,
        max_retries: int = 3,
        retry_delay: float = 2.0,
    ) -> List[Dict[str, Any]]:
        """
        Check if a newly available movie belongs to active tracked collections.
        Adds it to the Plex collection, applies protection, updates SQLite, and returns matches.
        """
        tracked = self.list_tracked()
        if not tracked:
            return []

        item_key = str(tmdb_id)
        matched = [
            (coll_title, coll_data)
            for coll_title, coll_data in tracked.items()
            if item_key in coll_data.get("items", {})
            and coll_data["items"][item_key].get("status") == "pending"
        ]
        if not matched:
            return []

        client = plex or self.plex
        expect_tv = any(
            coll_data["items"][item_key].get("mediaType") == "tv"
            for _, coll_data in matched
        )
        plex_item: Optional[Any] = None

        if client:
            for attempt in range(max_retries):
                try:
                    candidates: list[Any] = (
                        _fetch_shows_safe(client, force_refresh=True)
                        if expect_tv
                        else list(client.fetch_movies(force_refresh=True))
                    )
                    for m in candidates:
                        if getattr(m, "tmdb_id", None) == tmdb_id:
                            plex_item = m
                            break
                        if title_hint and m.title and m.title.lower().strip() == title_hint.lower().strip():
                            plex_item = m
                            break
                    if plex_item:
                        break
                except Exception as e:
                    logger.debug("Error querying Plex for new media (attempt %d): %s", attempt + 1, e)
                if attempt < max_retries - 1 and retry_delay > 0:
                    time.sleep(retry_delay)

        results: List[Dict[str, Any]] = []
        db_updates: Dict[str, List[Tuple[str, Optional[int]]]] = {}
        tv_lib = _tv_library_name(client)

        for coll_title, coll_data in matched:
            r_key = plex_item.ratingKey if plex_item else None
            is_tv = coll_data["items"][item_key].get("mediaType") == "tv"
            if plex_item and client:
                try:
                    if is_tv:
                        client.add_to_collection(
                            coll_title,
                            [plex_item.ratingKey],
                            promote=coll_data.get("promote", True),
                            library_name=tv_lib,
                        )
                        if coll_data.get("protect", False):
                            protect_keys(client, [plex_item.ratingKey], coll_title, self.config, library_name=tv_lib)
                    else:
                        client.add_to_collection(
                            coll_title,
                            [plex_item.ratingKey],
                            promote=coll_data.get("promote", True),
                        )
                        if coll_data.get("protect", False):
                            protect_keys(client, [plex_item.ratingKey], coll_title, self.config)
                except Exception as e:
                    logger.error("Error adding %d to collection '%s': %s", tmdb_id, coll_title, e)

            db_updates[coll_title] = [(item_key, r_key)]
            items = coll_data["items"]
            ready_count = 1 + sum(
                1 for k, it in items.items() if k != item_key and it.get("status") == "available"
            )
            total_count = len(items)
            results.append({
                "collection_title": coll_title,
                "ready_count": ready_count,
                "total_count": total_count,
                "sender": coll_data.get("sender"),
            })

        self._mark_items_available(db_updates)
        return results

    def process_letterboxd_collection(
        self,
        sender: str,
        list_title: str,
        titles: List[Union[str, Dict[str, Any], SourceItem]],
        create_collection: bool = True,
        allow_tv: bool = False,
    ) -> Dict[str, Any]:
        """
        Match resolved source list items against Plex, request missing items via Overseerr,
        pin/protect the Plex collection(s) when `create_collection=True`, and persist pending items.
        Supports pre-resolved `tmdb_id` fast-paths as well as mixed movie/TV lists (`allow_tv=True`).
        """
        client = self.plex if create_collection else None
        os_service = self.overseerr
        norm_sender = canonical_id(sender) or sender
        sender_role = role_of(norm_sender, load_users(self.config)) or USER
        import_stamp = datetime.now(timezone.utc).isoformat()

        has_explicit_tv = any(
            (isinstance(it, SourceItem) and it.media_type == "tv")
            or (isinstance(it, dict) and (it.get("media_type") or it.get("mediaType")) == "tv")
            for it in titles
        )
        effective_allow_tv = bool(allow_tv or has_explicit_tv)

        plex_by_tmdb: Dict[int, MovieMeta] = {}
        plex_by_title: Dict[str, MovieMeta] = {}
        shows_by_tmdb: Dict[int, Any] = {}
        shows_by_title: Dict[str, Any] = {}
        if client:
            try:
                for m in client.fetch_movies():
                    if m.tmdb_id:
                        plex_by_tmdb[m.tmdb_id] = m
                    if m.title:
                        plex_by_title[m.title.lower().strip()] = m
            except Exception as e:
                logger.error("Error fetching Plex movies: %s", e)

            if effective_allow_tv:
                for s in _fetch_shows_safe(client):
                    if getattr(s, "tmdb_id", None):
                        shows_by_tmdb[s.tmdb_id] = s
                    if getattr(s, "title", None):
                        shows_by_title[s.title.lower().strip()] = s

        requested_titles: List[str] = []
        skipped_titles: List[str] = []
        failed_titles: List[str] = []
        unreachable_titles: List[str] = []
        already_in_plex_movie_keys: List[int] = []
        already_in_plex_tv_keys: List[int] = []
        already_in_plex_titles: List[str] = []
        tracked_items: Dict[str, Dict[str, Any]] = {}

        for item in titles:
            known_tmdb: Optional[int] = None
            known_type: Optional[str] = None
            if isinstance(item, SourceItem):
                raw_title = item.title
                target_year = str(item.year) if item.year else None
                known_tmdb = item.tmdb_id
                known_type = item.media_type
            elif isinstance(item, dict):
                raw_title = str(item.get("title") or "")
                target_year = str(item.get("year")) if item.get("year") else None
                raw_id = item.get("tmdb_id") if item.get("tmdb_id") is not None else item.get("tmdbId")
                if raw_id is not None:
                    try:
                        known_tmdb = int(raw_id)
                    except (ValueError, TypeError):
                        known_tmdb = None
                raw_mt = item.get("media_type") or item.get("mediaType")
                if isinstance(raw_mt, str) and raw_mt in ("movie", "tv"):
                    known_type = raw_mt
            else:
                match = re.match(r"^(.*?)\s*\((\d{4})\)$", str(item))
                if match:
                    raw_title = match.group(1).strip()
                    target_year = match.group(2)
                else:
                    raw_title = str(item).strip()
                    target_year = None

            if known_tmdb is not None:
                tmdb_id: Optional[int] = known_tmdb
                media_type = known_type or "movie"
                movie_title = raw_title or f"TMDB #{known_tmdb}"
                year = target_year or ""
            else:
                if not os_service:
                    failed_titles.append(raw_title)
                    continue

                media_list = os_service.search(raw_title)
                if media_list is None:
                    unreachable_titles.append(raw_title)
                    continue
                if not media_list:
                    failed_titles.append(raw_title)
                    continue

                media_type, media_item = os_service.find_best_match(
                    raw_title,
                    target_year=target_year,
                    media_list=media_list,
                    allow_tv=effective_allow_tv if known_type is None else (known_type == "tv"),
                )
                if not media_item or not media_type:
                    failed_titles.append(raw_title)
                    continue

                tmdb_id = media_item.get("id")
                movie_title = media_item.get("title") if media_type == "movie" else media_item.get("name") or raw_title
                year = (
                    media_item.get("releaseDate") if media_type == "movie" else media_item.get("firstAirDate") or ""
                ).split("-")[0]

            plex_match: Optional[Any] = None
            if client:
                if media_type == "tv":
                    if tmdb_id in shows_by_tmdb:
                        plex_match = shows_by_tmdb[tmdb_id]  # type: ignore[index]
                    elif raw_title.lower().strip() in shows_by_title:
                        plex_match = shows_by_title[raw_title.lower().strip()]
                else:
                    if tmdb_id in plex_by_tmdb:
                        plex_match = plex_by_tmdb[tmdb_id]  # type: ignore[index]
                    elif raw_title.lower().strip() in plex_by_title:
                        plex_match = plex_by_title[raw_title.lower().strip()]

            if plex_match:
                if media_type == "tv":
                    already_in_plex_tv_keys.append(plex_match.ratingKey)
                else:
                    already_in_plex_movie_keys.append(plex_match.ratingKey)
                already_in_plex_titles.append(movie_title)
                if tmdb_id is not None:
                    try:
                        record_media_request(
                            self.db,
                            tmdb_id=int(tmdb_id),
                            media_type=media_type,
                            title=movie_title,
                            sender=norm_sender,
                            role=sender_role,
                            origin="collection",
                            requested_at=import_stamp,
                        )
                    except Exception as exc:
                        logger.warning("Failed to record media request for tmdb_id=%s: %s", tmdb_id, exc)
                if create_collection:
                    tracked_items[str(tmdb_id)] = {
                        "title": movie_title,
                        "year": year,
                        "mediaType": media_type,
                        "status": "available",
                        "ratingKey": plex_match.ratingKey,
                    }
            else:
                if not os_service or tmdb_id is None:
                    failed_titles.append(movie_title)
                    continue
                if media_type == "tv":
                    success = os_service.request_media("tv", tmdb_id, seasons=[1])
                else:
                    success = os_service.request_media("movie", tmdb_id)

                if success:
                    requested_titles.append(movie_title)
                    try:
                        record_media_request(
                            self.db,
                            tmdb_id=int(tmdb_id),
                            media_type=media_type,
                            title=movie_title,
                            sender=norm_sender,
                            role=sender_role,
                            origin="collection",
                            requested_at=import_stamp,
                        )
                    except Exception as exc:
                        logger.warning("Failed to record media request for tmdb_id=%s: %s", tmdb_id, exc)
                else:
                    skipped_titles.append(movie_title)

                if create_collection:
                    tracked_items[str(tmdb_id)] = {
                        "title": movie_title,
                        "year": year,
                        "mediaType": media_type,
                        "status": "pending",
                        "ratingKey": None,
                    }

        already_in_plex_keys = already_in_plex_movie_keys + already_in_plex_tv_keys
        if create_collection and client:
            if already_in_plex_movie_keys:
                try:
                    client.add_to_collection(list_title, already_in_plex_movie_keys, promote=True)
                except Exception as e:
                    logger.error("Error adding existing movies to Plex collection '%s': %s", list_title, e)

            if already_in_plex_tv_keys:
                tv_lib = _tv_library_name(client)
                try:
                    client.add_to_collection(list_title, already_in_plex_tv_keys, promote=True, library_name=tv_lib)
                except Exception as e:
                    logger.error("Error adding existing shows to Plex collection '%s': %s", list_title, e)

            if any(it["status"] == "pending" for it in tracked_items.values()):
                self.save_collection(
                    title=list_title,
                    sender=sender,
                    items=tracked_items,
                    protect=False,
                    promote=True,
                )

        msg = f"✅ *{list_title}* processed!\n\n"
        if create_collection:
            msg += (
                f"📁 *Plex Collection*: Created with {len(already_in_plex_keys)} film(s) "
                f"already in Plex (Promoted to Home).\n"
            )
        msg += f"📥 *Requested ({len(requested_titles)})*: {_format_preview_list(requested_titles)}\n"
        if skipped_titles:
            msg += f"⏭️ *Already Requested/Skipped ({len(skipped_titles)})*: {_format_preview_list(skipped_titles)}\n"
        if failed_titles:
            msg += f"❌ *Not Found on TMDB ({len(failed_titles)})*: {_format_preview_list(failed_titles)}\n"
        if unreachable_titles:
            msg += (
                f"⚠️ *Overseerr didn't respond ({len(unreachable_titles)})*: "
                f"{_format_preview_list(unreachable_titles)} — send the link again to retry.\n"
            )
        if create_collection and requested_titles:
            msg += (
                f"\n🍿 I'll automatically add the remaining {len(requested_titles)} films "
                f"to the collection as they download!"
            )

        return {
            "list_title": list_title,
            "already_in_plex_keys": already_in_plex_keys,
            "already_in_plex_titles": already_in_plex_titles,
            "requested": requested_titles,
            "skipped": skipped_titles,
            "failed": failed_titles,
            "unreachable": unreachable_titles,
            "total_tracked": len(tracked_items),
            "ready_count": len(already_in_plex_keys),
            "message": msg,
        }

    process_collection = process_letterboxd_collection


# ==============================================================================
# Chat Flows & Event Handlers
# ==============================================================================

def _serialize_list_item(item: Union[str, dict[str, Any], SourceItem]) -> Union[str, dict[str, Any]]:
    if isinstance(item, SourceItem):
        return {
            "title": item.title,
            "tmdb_id": item.tmdb_id,
            "year": item.year,
            "media_type": item.media_type,
        }
    return item


def _resolve_single_item(kernel: Kernel, item: SourceItem) -> tuple[Optional[int], str, str]:
    """Return (tmdb_id, media_type, display_title), falling back to Overseerr search when tmdb_id is None."""
    if item.tmdb_id is not None:
        return int(item.tmdb_id), item.media_type, item.title

    if not kernel.overseerr:
        return None, item.media_type, item.title

    media_list = kernel.overseerr.search(item.title)
    if not media_list:
        return None, item.media_type, item.title

    matched_type, matched_obj = kernel.overseerr.find_best_match(
        item.title,
        target_year=item.year,
        media_list=media_list,
        allow_tv=(item.media_type == "tv"),
    )
    if not matched_obj or not matched_type:
        return None, item.media_type, item.title

    found_id = matched_obj.get("id")
    display = (matched_obj.get("title") if matched_type == "movie" else matched_obj.get("name")) or item.title
    return (int(found_id) if found_id is not None else None), matched_type, str(display)


def handle_source_url(kernel: Kernel, source: Source, url: str, sender: str, is_admin: bool) -> None:
    """Async flow for an incoming link matched by an external `Source` adapter."""
    kernel.send(sender, OutgoingMessage(f"🔍 Checking {source.label}... This may take a minute."))

    try:
        resolved = source.resolve(url, allow_lists=is_admin)
    except ListPermissionError:
        kernel.send(sender, OutgoingMessage("📋 List imports are admin-only. Single title links work for everyone."))
        return
    except Exception as exc:
        logger.error("Source '%s' processing error for %s: %s", source.name, url, exc)
        kernel.send(sender, OutgoingMessage(f"❌ Error processing the {source.label} link."))
        return

    if isinstance(resolved, SourceItem):
        tmdb_id, media_type, title = _resolve_single_item(kernel, resolved)
        if tmdb_id and kernel.overseerr:
            if media_type == "tv":
                success = kernel.overseerr.request_media("tv", tmdb_id, seasons=[1])
            else:
                success = kernel.overseerr.request_media("movie", tmdb_id)
            if success:
                try:
                    record_media_request(
                        kernel.db,
                        tmdb_id=int(tmdb_id),
                        media_type=media_type,
                        title=title,
                        sender=canonical_id(sender) or sender,
                        role=ADMIN if is_admin else USER,
                        origin="source_link",
                    )
                except Exception as exc:
                    logger.warning("Failed to record media request for tmdb_id=%s: %s", tmdb_id, exc)
            msg = (
                f"✅ Successfully requested *{title}* directly from {source.label}!"
                if success
                else f"❌ Failed to request *{title}*. It might already be requested."
            )
        else:
            msg = f"❌ Could not find *{resolved.title}* on TMDB via {source.label}."
        kernel.send(sender, OutgoingMessage(msg))
        return

    if not isinstance(resolved, SourceList) or not resolved.items:
        kernel.send(sender, OutgoingMessage("❌ Could not find any titles on that list."))
        return

    clean_title = (resolved.title or f"{source.label} List").strip()
    serialized_items = [_serialize_list_item(it) for it in resolved.items]
    kernel.dialogs.set(
        sender,
        WAITING_LB_COLLECTION,
        {
            "url": url,
            "source": source.name,
            "list_title": clean_title,
            "titles": serialized_items,
            "allow_tv": bool(resolved.allow_tv),
        },
    )

    kernel.send(
        sender,
        OutgoingMessage(
            text=f"📋 Found {source.label} list: *{clean_title}* ({len(serialized_items)} titles).",
            choices=(
                Choice("1", "Download & create Plex Collection"),
                Choice("2", "Download only (no collection)"),
            ),
            include_cancel=True,
        ),
    )


def _run_collection_import(
    kernel: Kernel,
    sender: str,
    list_title: str,
    titles: list[Any],
    create_collection: bool,
    allow_tv: bool = False,
) -> None:
    if not kernel.tracker:
        return
    try:
        result = kernel.tracker.process_collection(
            sender=sender,
            list_title=list_title,
            titles=titles,
            create_collection=create_collection,
            allow_tv=allow_tv,
        )
    except Exception as exc:
        logger.exception("Collection import failed for '%s': %s", list_title, exc)
        kernel.send(sender, OutgoingMessage(f"❌ Something went wrong while importing *{list_title}*."))
        return
    kernel.send(sender, OutgoingMessage(result["message"]))

    if create_collection:
        others = everyone_except(sender, kernel.users)
        if others:
            total = result["total_tracked"]
            ready = result["ready_count"]
            coming = total - ready
            films = f"{total} film" if total == 1 else f"{total} films"
            detail = f"{films}, {ready} ready, {coming} on their way" if coming else f"{films}, all ready"
            body = f"📁 New collection: *{list_title}* ({detail})"
            kernel.broadcast(
                OutgoingMessage(
                    text=body,
                    template_kind="new_collection",
                    template_vars={"1": body},
                ),
                recipients=others,
            )


def handle_lb_collection_choice(
    kernel: Kernel,
    sender: str,
    choice: str,
    payload: dict[str, Any],
    reply: Any,
) -> None:
    """Continuation handler for WAITING_LB_COLLECTION ('1' or '2')."""
    list_title = payload.get("list_title", "Collection")
    titles = payload.get("titles", [])
    allow_tv = bool(payload.get("allow_tv", False))
    create_collection = choice == "1"
    kernel.dialogs.clear(sender)

    if create_collection:
        reply(
            OutgoingMessage(
                f"🎬 Processing *{list_title}* ({len(titles)} titles) for Plex Collection & Overseerr download..."
            )
        )
    else:
        reply(OutgoingMessage(f"📥 Processing *{list_title}* ({len(titles)} titles) for download..."))

    kernel.spawn(_run_collection_import, kernel, sender, list_title, titles, create_collection, allow_tv)


def handle_media_available_event(kernel: Kernel, event: MediaAvailable) -> None:
    """
    EventBus subscriber for `MediaAvailable`.
    Routes collection arrival progress to the list importer (or admins if removed),
    otherwise broadcasts general media availability to all authorized users.
    """
    collection_notified = False
    if not event.is_test and event.tmdb_id and kernel.tracker:
        try:
            matched = kernel.tracker.handle_media_available(
                int(event.tmdb_id),
                title_hint=event.title_hint,
            )
            if matched:
                collection_notified = True
                for match in matched:
                    coll_title = match["collection_title"]
                    ready_count = match["ready_count"]
                    total_count = match["total_count"]
                    target_sender = match.get("sender")

                    coll_msg = (
                        f"🍿 *{event.title_for_var}* is now available on Plex and added to your "
                        f"*{coll_title}* collection! ({ready_count}/{total_count} ready)"
                    )
                    if ready_count == total_count:
                        coll_msg += (
                            f"\n\n🎉 All {total_count} films in *{coll_title}* are now "
                            f"downloaded and in your Plex collection!"
                        )

                    recipients = importer_or_admins(target_sender, kernel.users)
                    for uid in recipients:
                        kernel.send(uid, OutgoingMessage(coll_msg))
        except Exception as exc:
            logger.error("Error handling MediaAvailable for collections: %s", exc)

    if not collection_notified:
        kernel.broadcast(
            OutgoingMessage(
                text=event.message_text,
                template_kind="availability",
                template_vars={"1": event.title_for_var},
            )
        )
