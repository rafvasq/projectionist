"""
tests/conftest.py
Shared fixtures & safety guardrails for Projectionist tests:
- `isolate_sqlite_db` (autouse): gives every test an isolated temporary SQLite WAL database
- `disable_network_modifications` (autouse): blocks unmocked mutating HTTP requests & live Discord connects
- `make_movie`: factory helper for `MovieMeta`
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from projectionist.clients.plex import MovieMeta, ShowMeta
from projectionist.db import set_db


def make_movie(
    ratingKey: int = 1,
    title: str = "Test Movie",
    year: int = 2020,
    watched: bool = False,
    added_days_ago: int = 60,
    rating: float | None = 7.0,
    audience_rating: float | None = 7.5,
    duration_minutes: int | None = 100,
    genres: list[str] | None = None,
    summary: str = "",
    collections: list[str] | None = None,
    labels: list[str] | None = None,
    tmdb_id: int | None = None,
    last_viewed_at: datetime | None = None,
    added_at: datetime | None = None,
    duration_ms: int | None = None,
) -> MovieMeta:
    now = datetime.now(tz=timezone.utc)
    if last_viewed_at is None:
        last_viewed = now - timedelta(days=1) if watched else None
    else:
        last_viewed = last_viewed_at

    resolved_added_at = added_at if added_at is not None else (now - timedelta(days=added_days_ago))

    if duration_ms is not None:
        resolved_duration_ms = duration_ms
    elif duration_minutes is not None:
        resolved_duration_ms = duration_minutes * 60 * 1000
    else:
        resolved_duration_ms = None

    return MovieMeta(
        ratingKey=ratingKey,
        title=title,
        year=year,
        summary=summary,
        rating=rating,
        audience_rating=audience_rating,
        added_at=resolved_added_at,
        last_viewed_at=last_viewed,
        genres=genres or [],
        duration_ms=resolved_duration_ms,
        collections=collections or [],
        labels=labels or [],
        tmdb_id=tmdb_id,
    )


def make_show(
    ratingKey: int = 100,
    title: str = "Test Show",
    year: int = 2022,
    watched: bool = False,
    added_days_ago: int = 60,
    rating: float | None = 8.0,
    audience_rating: float | None = 8.5,
    genres: list[str] | None = None,
    summary: str = "",
    collections: list[str] | None = None,
    labels: list[str] | None = None,
    tmdb_id: int | None = None,
    tvdb_id: int | None = None,
    last_viewed_at: datetime | None = None,
    added_at: datetime | None = None,
    episode_count: int = 10,
    viewed_episode_count: int | None = None,
    library_name: str = "TV Shows",
) -> ShowMeta:
    now = datetime.now(tz=timezone.utc)
    last_viewed = last_viewed_at if last_viewed_at is not None else (now - timedelta(days=1) if watched else None)
    resolved_added_at = added_at if added_at is not None else (now - timedelta(days=added_days_ago))
    viewed_eps = viewed_episode_count if viewed_episode_count is not None else (episode_count if watched else 0)

    return ShowMeta(
        ratingKey=ratingKey,
        title=title,
        year=year,
        summary=summary,
        rating=rating,
        audience_rating=audience_rating,
        added_at=resolved_added_at,
        last_viewed_at=last_viewed,
        genres=genres or [],
        collections=collections or [],
        labels=labels or [],
        tmdb_id=tmdb_id,
        tvdb_id=tvdb_id,
        episode_count=episode_count,
        viewed_episode_count=viewed_eps,
        library_name=library_name,
    )


@pytest.fixture(autouse=True)
def isolate_sqlite_db(tmp_path):
    """Ensure every test operates on its own isolated temporary SQLite database."""
    db_instance = set_db(tmp_path / "test_projectionist.db")
    yield db_instance


@pytest.fixture(autouse=True)
def disable_network_modifications(monkeypatch):
    """
    Block unmocked mutating HTTP requests and live Discord gateway connections so tests
    can never accidentally request media, delete files, or message real users.
    """
    def _block_request(*args, **kwargs):
        raise RuntimeError(f"Network modification blocked in tests! Attempted call with args: {args}")

    monkeypatch.setattr("requests.post", _block_request)
    monkeypatch.setattr("requests.put", _block_request)
    monkeypatch.setattr("requests.patch", _block_request)
    monkeypatch.setattr("requests.delete", _block_request)

    monkeypatch.setattr("requests.Session.post", _block_request)
    monkeypatch.setattr("requests.Session.put", _block_request)
    monkeypatch.setattr("requests.Session.patch", _block_request)
    monkeypatch.setattr("requests.Session.delete", _block_request)

    async def _block_discord_start(*args, **kwargs):
        raise RuntimeError("Live Discord gateway connection blocked in tests!")

    try:
        import discord
        monkeypatch.setattr(discord.Client, "start", _block_discord_start)
    except ImportError:
        pass
