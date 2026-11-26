"""
clients/plex.py
Plex client — connects to a Plex server, fetches movie and TV show metadata,
and manages collections, labels, and watchlist cleanup.
"""

from __future__ import annotations

import logging
import random
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

from plexapi.exceptions import NotFound, PlexApiException
from plexapi.server import PlexServer

logger = logging.getLogger(__name__)


@dataclass
class MovieMeta:
    """Flat, serialisable snapshot of a Plex movie's metadata."""

    ratingKey: int
    title: str
    year: Optional[int]
    summary: str
    rating: Optional[float]          # critic / Plex rating (0–10)
    audience_rating: Optional[float] # audience rating (0–10)
    added_at: Optional[datetime]
    last_viewed_at: Optional[datetime]
    genres: list[str] = field(default_factory=list)
    duration_ms: Optional[int] = None
    collections: list[str] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    tmdb_id: Optional[int] = None
    tvdb_id: Optional[int] = None
    media_type: str = "movie"
    library_name: Optional[str] = None

    @property
    def watched(self) -> bool:
        return self.last_viewed_at is not None

    @property
    def rating_pct(self) -> Optional[float]:
        return self.rating * 10 if self.rating is not None else None

    @property
    def audience_rating_pct(self) -> Optional[float]:
        return self.audience_rating * 10 if self.audience_rating is not None else None


@dataclass
class ShowMeta:
    """Flat, serialisable snapshot of a Plex TV show's metadata (series-level)."""

    ratingKey: int
    title: str
    year: Optional[int]
    summary: str
    rating: Optional[float]
    audience_rating: Optional[float]
    added_at: Optional[datetime]          # newest episode addedAt (or series addedAt)
    last_viewed_at: Optional[datetime]    # newest episode lastViewedAt (or series lastViewedAt)
    genres: list[str] = field(default_factory=list)
    collections: list[str] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    tmdb_id: Optional[int] = None
    tvdb_id: Optional[int] = None
    episode_count: Optional[int] = None
    viewed_episode_count: Optional[int] = None
    media_type: str = "tv"
    library_name: Optional[str] = None

    @property
    def watched(self) -> bool:
        return self.last_viewed_at is not None

    @property
    def rating_pct(self) -> Optional[float]:
        return self.rating * 10 if self.rating is not None else None

    @property
    def audience_rating_pct(self) -> Optional[float]:
        return self.audience_rating * 10 if self.audience_rating is not None else None


def _parse_external_guids(item: Any) -> tuple[Optional[int], Optional[int]]:
    """Extract (tmdb_id, tvdb_id) from a Plex item's `guids` list."""
    tmdb_id: Optional[int] = None
    tvdb_id: Optional[int] = None
    for guid in getattr(item, "guids", None) or []:
        guid_id = getattr(guid, "id", "")
        if not isinstance(guid_id, str):
            continue
        if tmdb_id is None and guid_id.startswith("tmdb://"):
            try:
                tmdb_id = int(guid_id.split("tmdb://", 1)[1])
            except (ValueError, IndexError):
                pass
        elif tvdb_id is None and guid_id.startswith("tvdb://"):
            try:
                tvdb_id = int(guid_id.split("tvdb://", 1)[1])
            except (ValueError, IndexError):
                pass
    return tmdb_id, tvdb_id


class PlexClient:
    """Thin wrapper around python-plexapi for Projectionist movie and TV management."""

    def __init__(
        self,
        url: str,
        token: str,
        library: str = "Movies",
        tv_library: Optional[str] = "TV Shows",
    ) -> None:
        self._url = url
        self._token = token
        self._library_name = library
        self._tv_library_name = (tv_library or "").strip() if tv_library is not None else "TV Shows"
        self._server: Optional[PlexServer] = None
        self._library_sections_cache: dict[str, Any] = {}
        self._library_items_cache: dict[str, list[Any]] = {}
        self._items_lookup_by_key: dict[str, dict[int, Any]] = {}
        self._missing_sections: set[str] = set()

    @classmethod
    def from_config(cls, cfg: dict[str, Any]) -> PlexClient:
        """Construct PlexClient from configuration dictionary."""
        plex_cfg = cfg.get("plex", {}) if isinstance(cfg, dict) else {}
        tv_lib = plex_cfg.get("tv_library", "TV Shows")
        return cls(
            url=plex_cfg.get("url", ""),
            token=plex_cfg.get("token", ""),
            library=plex_cfg.get("library", "Movies"),
            tv_library=tv_lib,
        )

    @property
    def is_configured(self) -> bool:
        return bool(self._url and self._token)

    # ------------------------------------------------------------------
    # Connection
    # ------------------------------------------------------------------

    def connect(self) -> None:
        """Establish connection to the Plex server."""
        logger.info("Connecting to Plex at %s …", self._url)
        self._server = PlexServer(self._url, self._token)
        logger.info("Connected — server name: %s", self._server.friendlyName)

    @property
    def server(self) -> PlexServer:
        if self._server is None:
            self.connect()
        return self._server  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # Metadata fetching & caching
    # ------------------------------------------------------------------

    def _get_library_section(self, name: str) -> Any:
        """Retrieve library section by name with caching."""
        if name not in self._library_sections_cache:
            try:
                self._library_sections_cache[name] = self.server.library.section(name)
            except NotFound:
                raise ValueError(f"Library '{name}' not found on this Plex server.")
        return self._library_sections_cache[name]

    def has_tv_library(self) -> bool:
        """True when a TV library is configured and present on this Plex server."""
        if not self._tv_library_name or self._tv_library_name in self._missing_sections:
            return False
        if self._tv_library_name in self._library_sections_cache:
            return True
        try:
            self._get_library_section(self._tv_library_name)
            return True
        except ValueError:
            self._missing_sections.add(self._tv_library_name)
            return False

    def _get_library_items(self, name: str, force_refresh: bool = False) -> list[Any]:
        """Retrieve all items in library section, caching and indexing by ratingKey."""
        if force_refresh or name not in self._library_items_cache:
            library = self._get_library_section(name)
            items = library.all()
            self._library_items_cache[name] = items
            self._items_lookup_by_key[name] = {m.ratingKey: m for m in items}
        return self._library_items_cache[name]

    def fetch_movies(self, force_refresh: bool = False) -> list[MovieMeta]:
        """Return list of MovieMeta for all movies in configured movie library."""
        movies = self._get_library_items(self._library_name, force_refresh=force_refresh)
        logger.info("Fetched %d movies from '%s'", len(movies), self._library_name)
        return [self._movie_to_meta(m, library_name=self._library_name) for m in movies]

    def fetch_shows(self, force_refresh: bool = False) -> list[ShowMeta]:
        """
        Return list of ShowMeta for all series in the configured TV library.
        Uses a single bulk `searchEpisodes()` call to resolve the latest episode `addedAt`
        per series without per-show round-trips; returns [] if no TV library exists on the server.
        """
        if not self.has_tv_library():
            return []
        shows = self._get_library_items(self._tv_library_name, force_refresh=force_refresh)
        section = self._get_library_section(self._tv_library_name)

        latest_ep_added: dict[int, datetime] = {}
        if hasattr(section, "searchEpisodes"):
            try:
                for ep in section.searchEpisodes() or []:
                    gp_key = getattr(ep, "grandparentRatingKey", None)
                    ep_added = getattr(ep, "addedAt", None)
                    if isinstance(gp_key, int) and isinstance(ep_added, datetime):
                        prev = latest_ep_added.get(gp_key)
                        if prev is None or ep_added > prev:
                            latest_ep_added[gp_key] = ep_added
            except Exception as exc:
                logger.debug("Bulk searchEpisodes fallback to show.addedAt: %s", exc)

        logger.info("Fetched %d shows from '%s'", len(shows), self._tv_library_name)
        return [
            self._show_to_meta(s, latest_ep_added.get(s.ratingKey), library_name=self._tv_library_name)
            for s in shows
        ]

    @staticmethod
    def _movie_to_meta(movie: Any, library_name: Optional[str] = None) -> MovieMeta:
        collections = [c.tag for c in getattr(movie, "collections", [])]
        labels = [l.tag for l in getattr(movie, "labels", [])]
        tmdb_id, tvdb_id = _parse_external_guids(movie)

        return MovieMeta(
            ratingKey=movie.ratingKey,
            title=movie.title,
            year=getattr(movie, "year", None),
            summary=getattr(movie, "summary", "") or "",
            rating=getattr(movie, "rating", None),
            audience_rating=getattr(movie, "audienceRating", None),
            added_at=getattr(movie, "addedAt", None),
            last_viewed_at=getattr(movie, "lastViewedAt", None),
            genres=[g.tag for g in getattr(movie, "genres", [])],
            duration_ms=getattr(movie, "duration", None),
            collections=collections,
            labels=labels,
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            media_type="movie",
            library_name=library_name,
        )

    @staticmethod
    def _show_to_meta(
        show: Any,
        latest_episode_added_at: Optional[datetime] = None,
        library_name: Optional[str] = None,
    ) -> ShowMeta:
        collections = [c.tag for c in getattr(show, "collections", [])]
        labels = [l.tag for l in getattr(show, "labels", [])]
        tmdb_id, tvdb_id = _parse_external_guids(show)

        show_added = getattr(show, "addedAt", None)
        if latest_episode_added_at and show_added:
            added_at = max(latest_episode_added_at, show_added)
        else:
            added_at = latest_episode_added_at or show_added

        return ShowMeta(
            ratingKey=show.ratingKey,
            title=show.title,
            year=getattr(show, "year", None),
            summary=getattr(show, "summary", "") or "",
            rating=getattr(show, "rating", None),
            audience_rating=getattr(show, "audienceRating", None),
            added_at=added_at,
            last_viewed_at=getattr(show, "lastViewedAt", None),
            genres=[g.tag for g in getattr(show, "genres", [])],
            collections=collections,
            labels=labels,
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            episode_count=getattr(show, "leafCount", None),
            viewed_episode_count=getattr(show, "viewedLeafCount", None),
            media_type="tv",
            library_name=library_name,
        )

    # ------------------------------------------------------------------
    # Collection management & promotion
    # ------------------------------------------------------------------

    @classmethod
    def _promote_collection(cls, collection: Any, title: Optional[str] = None) -> None:
        """Promote collection to Plex home screen and library recommendations."""
        title_str = title or getattr(collection, "title", "Unknown")
        try:
            vis = collection.visibility()
            try:
                vis.promoteHome()
            except Exception:
                pass
            try:
                vis.promoteRecommended()
            except Exception:
                pass
            logger.debug("Collection '%s' promoted to home screen and recommendations", title_str)
        except Exception as exc:
            logger.warning("Could not promote collection '%s': %s", title_str, exc)

    def upsert_collection(self, title: str, keys: list[int], library_name: Optional[str] = None) -> None:
        """Create or replace a library collection with randomised order and home pin."""
        if not keys:
            logger.warning("upsert_collection called with empty list for '%s' — skipping", title)
            return

        lib_name = library_name or self._library_name
        library = self.server.library.section(lib_name)
        items = self._fetch_items_by_keys(library, keys)

        if not items:
            logger.warning("No matching Plex items found for collection '%s' — skipping", title)
            return

        try:
            library.collection(title).delete()
            logger.debug("Deleted existing collection '%s'", title)
        except NotFound:
            pass
        except PlexApiException as exc:
            logger.warning("Could not delete collection '%s': %s", title, exc)

        random.shuffle(items)
        collection = library.createCollection(title, items=items)
        collection.sortUpdate(sort="custom")
        logger.info("Collection '%s' created with %d items (randomised)", collection.title, len(items))

        self._promote_collection(collection, title)

    def add_to_collection(
        self,
        title: str,
        keys: list[int],
        library_name: Optional[str] = None,
        promote: bool = True,
    ) -> None:
        """Add items to existing collection or create it if absent."""
        if not keys:
            logger.warning("add_to_collection called with empty list for '%s' — skipping", title)
            return

        lib_name = library_name or self._library_name
        library = self.server.library.section(lib_name)
        items = self._fetch_items_by_keys(library, keys)

        if not items:
            logger.warning("No matching Plex items found for collection '%s' — skipping", title)
            return

        try:
            collection = library.collection(title)
            collection.addItems(items)
            logger.info("Added %d items to existing collection '%s'", len(items), title)
        except NotFound:
            collection = library.createCollection(title, items=items)
            collection.sortUpdate(sort="custom")
            logger.info("Collection '%s' created with %d items", title, len(items))

        if promote:
            self._promote_collection(collection, title)

    def add_label(self, keys: list[int], label: str = "Keep Forever", library_name: Optional[str] = None) -> int:
        """Add a label to items in Plex. Returns the number of items successfully labelled."""
        if not keys:
            return 0

        lib_name = library_name or self._library_name
        library = self.server.library.section(lib_name)
        items = self._fetch_items_by_keys(library, keys)

        changed = 0
        for item in items:
            try:
                item.addLabel(label)
                changed += 1
                logger.debug("Added label '%s' to '%s'", label, getattr(item, "title", item))
            except Exception as exc:
                logger.warning("Could not add label '%s' to item %s: %s", label, item, exc)
        return changed

    def remove_label(self, keys: list[int], label: str = "Keep Forever", library_name: Optional[str] = None) -> int:
        """Remove a label from items in Plex. Returns the number of items successfully updated."""
        if not keys:
            return 0

        lib_name = library_name or self._library_name
        library = self.server.library.section(lib_name)
        items = self._fetch_items_by_keys(library, keys)

        changed = 0
        for item in items:
            try:
                item.removeLabel(label)
                changed += 1
                logger.debug("Removed label '%s' from '%s'", label, getattr(item, "title", item))
            except Exception as exc:
                logger.warning("Could not remove label '%s' from item %s: %s", label, item, exc)
        return changed

    @staticmethod
    def _watchlist_index(account: Any, item_type: str = "movie") -> tuple[dict[int, Any], dict[int, Any]]:
        """Items on the account's Plex watchlist of `item_type`, indexed by (by_tmdb, by_tvdb)."""
        by_tmdb: dict[int, Any] = {}
        by_tvdb: dict[int, Any] = {}
        for item in account.watchlist():
            if getattr(item, "type", None) != item_type:
                continue
            tmdb_id, tvdb_id = _parse_external_guids(item)
            if tmdb_id is not None:
                by_tmdb[tmdb_id] = item
            if tvdb_id is not None:
                by_tvdb[tvdb_id] = item
        return by_tmdb, by_tvdb

    def _remove_watchlist_targets(self, account: Any, matched: list[tuple[str, Any]]) -> list[str]:
        problems: list[str] = []
        removed: list[tuple[str, Any]] = []
        for title, item in matched:
            try:
                account.removeFromWatchlist(item)
                removed.append((title, item))
            except Exception as exc:
                problems.append(f"{title}: not removed from the watchlist ({exc})")

        try:
            still_there = [title for title, item in removed if account.onWatchlist(item)]
        except Exception as exc:
            return problems + [f"could not re-check the watchlist: {exc}"]
        return problems + [f"{title}: still on the watchlist after removal" for title in still_there]

    def remove_from_watchlist(self, titles: dict[int, str]) -> list[str]:
        """Remove movies (`{tmdb_id: title}`) from the owner's Plex watchlist and verify removal."""
        if not titles:
            return []
        try:
            account = self.server.myPlexAccount()
            by_tmdb, _ = self._watchlist_index(account, item_type="movie")
        except Exception as exc:
            logger.error("Could not read the Plex watchlist: %s", exc)
            return [f"could not read the Plex watchlist: {exc}"]

        matched = [(title, by_tmdb[tmdb_id]) for tmdb_id, title in titles.items() if tmdb_id in by_tmdb]
        return self._remove_watchlist_targets(account, matched) if matched else []

    def remove_shows_from_watchlist(
        self,
        by_tmdb_titles: Optional[dict[int, str]] = None,
        by_tvdb_titles: Optional[dict[int, str]] = None,
    ) -> list[str]:
        """Remove TV shows (matched by TMDB or TVDB ID) from the owner's Plex watchlist and verify removal."""
        if not by_tmdb_titles and not by_tvdb_titles:
            return []
        try:
            account = self.server.myPlexAccount()
            by_tmdb, by_tvdb = self._watchlist_index(account, item_type="show")
        except Exception as exc:
            logger.error("Could not read the Plex watchlist: %s", exc)
            return [f"could not read the Plex watchlist: {exc}"]

        seen_items: set[int] = set()
        matched: list[tuple[str, Any]] = []
        for tmdb_id, title in (by_tmdb_titles or {}).items():
            if tmdb_id in by_tmdb and id(by_tmdb[tmdb_id]) not in seen_items:
                seen_items.add(id(by_tmdb[tmdb_id]))
                matched.append((title, by_tmdb[tmdb_id]))
        for tvdb_id, title in (by_tvdb_titles or {}).items():
            if tvdb_id in by_tvdb and id(by_tvdb[tvdb_id]) not in seen_items:
                seen_items.add(id(by_tvdb[tvdb_id]))
                matched.append((title, by_tvdb[tvdb_id]))
        return self._remove_watchlist_targets(account, matched) if matched else []

    def _fetch_items_by_keys(self, library: Any, keys: list[int]) -> list[Any]:
        """Bulk-fetch Plex media objects by ratingKey using cache dictionary."""
        lib_name = library.title
        self._get_library_items(lib_name)
        lookup = self._items_lookup_by_key[lib_name]
        missing = [k for k in keys if k not in lookup]
        if missing:
            self._get_library_items(lib_name, force_refresh=True)
            lookup = self._items_lookup_by_key[lib_name]
        items = [lookup[k] for k in keys if k in lookup]
        order = {k: i for i, k in enumerate(keys)}
        items.sort(key=lambda m: order.get(m.ratingKey, len(keys)))
        return items

    def list_collections(self, library_name: Optional[str] = None) -> list[str]:
        """Names of the collections in the specified library."""
        library = self.server.library.section(library_name or self._library_name)
        return [c.title for c in library.collections()]

    def collection_keys(self, title: str, library_name: Optional[str] = None) -> list[int]:
        """ratingKeys of the items in a collection. Empty if it doesn't exist."""
        library = self.server.library.section(library_name or self._library_name)
        try:
            return [m.ratingKey for m in library.collection(title).items()]
        except NotFound:
            return []

    def delete_collection(self, title: str, library_name: Optional[str] = None) -> bool:
        """Delete collection by name. Returns True if deleted, False if not found."""
        lib_name = library_name or self._library_name
        library = self.server.library.section(lib_name)
        try:
            library.collection(title).delete()
            logger.info("Deleted collection '%s'", title)
            return True
        except NotFound:
            return False


def from_config(cfg: dict[str, Any]) -> PlexClient:
    """Construct a PlexClient from the 'plex' section of config."""
    return PlexClient.from_config(cfg)
