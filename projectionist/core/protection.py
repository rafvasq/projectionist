"""
core/protection.py
Shared protection contract ('Keep Forever' / custom protect_tag) between Chat Core
(Letterboxd collections, /keep, /unkeep, /drop) and optional plugins (Cleaner).
"""

from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

DEFAULT_PROTECT_LABEL = "Keep Forever"
BASE_PROTECT_TAGS = {"keep", "keep forever"}


def _raw_protect_tag(cfg: Optional[dict[str, Any]]) -> Any:
    if not isinstance(cfg, dict):
        return None
    cleaner_cfg = cfg.get("plugins", {}).get("cleaner", {})
    if isinstance(cleaner_cfg, dict) and "protect_tag" in cleaner_cfg:
        return cleaner_cfg["protect_tag"]
    return None


def protect_tags(cfg: Optional[dict[str, Any]] = None) -> set[str]:
    """Lowercased set of tags/collection names that protect a movie from deletion."""
    raw = _raw_protect_tag(cfg)
    if raw is None:
        raw = ["Keep", DEFAULT_PROTECT_LABEL]
    if isinstance(raw, str):
        tags = {raw.strip().lower()} if raw.strip() else set()
    elif isinstance(raw, (list, tuple, set)):
        tags = {t.strip().lower() for t in raw if isinstance(t, str) and t.strip()}
    else:
        tags = set()
    tags.update(BASE_PROTECT_TAGS)
    return tags


def primary_protect_label(cfg: Optional[dict[str, Any]] = None) -> str:
    """Primary Plex label applied when protecting a movie (/keep or collection import)."""
    raw = _raw_protect_tag(cfg)
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    if isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, str) and item.strip():
                return item.strip()
    return DEFAULT_PROTECT_LABEL


def movie_protect_labels(movie: Any, cfg: Optional[dict[str, Any]] = None) -> list[str]:
    """Return existing labels on `movie` that match the protection tag set."""
    protected = protect_tags(cfg)
    return [lbl for lbl in (getattr(movie, "labels", None) or []) if isinstance(lbl, str) and lbl.strip().lower() in protected]


def is_movie_protected(movie: Any, cfg: Optional[dict[str, Any]] = None) -> bool:
    """True when `movie` carries any protection tag as either a Plex label or collection."""
    protected = protect_tags(cfg)
    collections = getattr(movie, "collections", None) or []
    labels = getattr(movie, "labels", None) or []
    tags = {t.strip().lower() for t in list(collections) + list(labels) if isinstance(t, str)}
    return bool(tags & protected)


def protect_keys(
    plex: Any,
    keys: list[int],
    collection_name: str = "",
    cfg: Optional[dict[str, Any]] = None,
    library_name: Optional[str] = None,
) -> int:
    """Apply the primary protection label to `keys` in Plex and warn on partial failure."""
    label = primary_protect_label(cfg)
    if library_name:
        labelled = plex.add_label(keys, label, library_name=library_name)
    else:
        labelled = plex.add_label(keys, label)
    if isinstance(labelled, int) and labelled < len(keys):
        context = f" in '{collection_name}'" if collection_name else ""
        logger.warning(
            "Only %d of %d movies%s were tagged %s; unprotected items may be flagged by cleaner",
            labelled,
            len(keys),
            context,
            label,
        )
    return labelled if isinstance(labelled, int) else 0
