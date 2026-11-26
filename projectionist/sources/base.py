"""
sources/base.py
Protocol and normalized models for external catalog and list sources
(Letterboxd, and future providers like IMDb, Trakt, or MDBList).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, Protocol, Union, runtime_checkable


class ListPermissionError(PermissionError):
    """Raised when a non-admin attempts to resolve a multi-item list URL."""


@dataclass(frozen=True)
class SourceItem:
    """A single resolved movie or TV show from an external link."""

    title: str
    tmdb_id: Optional[int] = None
    year: Optional[int] = None
    media_type: str = "movie"


@dataclass(frozen=True)
class SourceList:
    """A resolved multi-title list from an external link."""

    title: str
    items: list[Union[str, dict[str, Any], SourceItem]]
    allow_tv: bool = False


ResolvedSource = Union[SourceItem, SourceList]


@runtime_checkable
class Source(Protocol):
    """Adapter contract for external URLs pasted into chat."""

    name: str
    label: str

    def match(self, text: str) -> Optional[str]:
        """Extract a supported URL from `text`, or return None."""
        ...

    def resolve(self, url: str, allow_lists: bool = True) -> Optional[ResolvedSource]:
        """
        Resolve `url` into a `SourceItem` or `SourceList`.
        Raises `ListPermissionError` if `url` resolves to a list and `allow_lists` is False.
        """
        ...
