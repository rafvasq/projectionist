"""External catalog and list URL sources for Projectionist."""

from __future__ import annotations

from typing import Any, Optional

from projectionist.sources.base import ListPermissionError, ResolvedSource, Source, SourceItem, SourceList
from projectionist.sources.letterboxd import (
    LETTERBOXD_URL_RE,
    LetterboxdSource,
    extract_letterboxd_film_metadata,
    fetch_letterboxd_html,
    scrape_letterboxd_list,
)

BUILTIN_SOURCE_CLASSES: tuple[type, ...] = (LetterboxdSource,)
BUILTIN_SOURCES: tuple[Source, ...] = (LetterboxdSource(),)


def build_default_sources(cfg: Optional[dict[str, Any]] = None) -> list[Source]:
    """Instantiate built-in sources using `from_config(cfg)` when defined."""
    resolved_cfg = cfg or {}
    instances: list[Source] = []
    for cls in BUILTIN_SOURCE_CLASSES:
        factory = getattr(cls, "from_config", None)
        instances.append(factory(resolved_cfg) if callable(factory) else cls())
    return instances


__all__ = [
    "BUILTIN_SOURCES",
    "BUILTIN_SOURCE_CLASSES",
    "LETTERBOXD_URL_RE",
    "LetterboxdSource",
    "ListPermissionError",
    "ResolvedSource",
    "Source",
    "SourceItem",
    "SourceList",
    "build_default_sources",
    "extract_letterboxd_film_metadata",
    "fetch_letterboxd_html",
    "scrape_letterboxd_list",
]
