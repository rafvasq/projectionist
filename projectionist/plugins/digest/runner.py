"""
plugins/digest/runner.py
Optional Weekly Digest plugin runner:
- Timezone-safe UTC comparisons for newly added movies and TV shows (last 7 days)
- Strict deduplication of unwatched vault picks from recent arrivals
- Channel-agnostic broadcast across WhatsApp (with Meta template variables 1 & 2), Telegram, and Discord
"""

from __future__ import annotations

import logging
import random
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Optional

from projectionist.clients.plex import PlexClient
from projectionist.config import load_config
from projectionist.core.answers import to_utc
from projectionist.core.models import OutgoingMessage, load_users, user_ids

if TYPE_CHECKING:
    from projectionist.channels.base import OutboundDispatcher
    from projectionist.core.engine import Kernel

logger = logging.getLogger(__name__)


def digest_config(cfg: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(cfg, dict):
        return {}
    plugins_cfg = cfg.get("plugins")
    if isinstance(plugins_cfg, dict) and isinstance(plugins_cfg.get("digest"), dict):
        return plugins_cfg["digest"]
    return {}


def format_digest_movie(item: Any, emoji: str = "🎬") -> str:
    """Format a single movie or TV show entry with genres, ratings, and optional Letterboxd link."""
    year_str = f" ({item.year})" if getattr(item, "year", None) else ""
    lines = [f"{emoji} *{item.title}*{year_str}"]

    parts = []
    genres = getattr(item, "genres", None) or []
    if genres:
        parts.append(", ".join(genres[:3]))
    rating_pct = getattr(item, "rating_pct", None)
    if rating_pct is not None:
        parts.append(f"🍅 {int(rating_pct)}%")
    audience_pct = getattr(item, "audience_rating_pct", None)
    if audience_pct is not None:
        parts.append(f"👥 {int(audience_pct)}%")
    if parts:
        lines.append(" · ".join(parts))

    is_tv = getattr(item, "media_type", "movie") == "tv"
    tmdb_id = getattr(item, "tmdb_id", None)
    if tmdb_id and not is_tv:
        lines.append(f"letterboxd.com/tmdb/{tmdb_id}")

    return "\n".join(lines)


def _inline_template_list(items: list[Any], emoji: str, limit: int = 7) -> str:
    if not items:
        return "None this week."
    shown = items[:limit]
    clean_items = []
    for item in shown:
        title_clean = str(item.title).replace("\n", " ").strip()
        year_part = f" ({item.year})" if getattr(item, "year", None) else ""
        clean_items.append(f"{emoji} {title_clean}{year_part}")
    out = " • ".join(clean_items)
    if len(items) > len(shown):
        out += f" (+{len(items) - len(shown)} more)"
    return out


def build_digest_message(
    recent_movies: list[Any],
    random_picks: list[Any],
    recent_shows: Optional[list[Any]] = None,
) -> tuple[str, str, str]:
    """
    Construct digest markdown body and inline strings for WhatsApp Meta template variables.
    Returns (msg_body, clean_movies_var, clean_tv_var).
    """
    shows_list = recent_shows or []
    display_movies = recent_movies[:7]
    display_shows = shows_list[:7]

    clean_movies = _inline_template_list(recent_movies, "🎬", limit=7)
    clean_tv = _inline_template_list(shows_list, "📺", limit=7)

    msg_lines = ["🍿 *Weekly Plex Digest*\n"]

    if recent_movies:
        msg_lines.append("*New Movies:*")
        msg_lines.append("")
        for m in display_movies:
            msg_lines.append(format_digest_movie(m, emoji="🎬"))
            msg_lines.append("")
        if len(recent_movies) > 7:
            msg_lines.append(f"...and {len(recent_movies) - 7} more movies added this week!")
            msg_lines.append("")

    if shows_list:
        msg_lines.append("*New & Updated Shows:*")
        msg_lines.append("")
        for s in display_shows:
            msg_lines.append(format_digest_movie(s, emoji="📺"))
            msg_lines.append("")
        if len(shows_list) > 7:
            msg_lines.append(f"...and {len(shows_list) - 7} more shows updated this week!")
            msg_lines.append("")

    if random_picks:
        msg_lines.append("*From Your Collection:*")
        msg_lines.append("")
        for p in random_picks:
            icon = "📺" if getattr(p, "media_type", "movie") == "tv" else "🎲"
            msg_lines.append(format_digest_movie(p, emoji=icon))
            msg_lines.append("")

    msg = "\n".join(msg_lines).strip()
    return msg, clean_movies, clean_tv


def run_digest(
    kernel: Optional[Kernel] = None,
    cfg: Optional[dict[str, Any]] = None,
    config_path: Optional[str] = None,
    plex: Optional[PlexClient] = None,
    dispatcher: Optional[OutboundDispatcher] = None,
    users: Optional[dict[str, str]] = None,
) -> Optional[dict[str, Any]]:
    """Generate and broadcast the Weekly Plex Digest across configured channels."""
    resolved_cfg = cfg if cfg is not None else (kernel.config if kernel else load_config(config_path))
    dg_cfg = digest_config(resolved_cfg)
    if not dg_cfg.get("enabled", False):
        logger.info("Digest plugin is disabled in config. Exiting.")
        return None

    resolved_dispatcher = dispatcher or (kernel.dispatcher if kernel else None)
    if resolved_dispatcher is None or not resolved_dispatcher.is_configured:
        logger.info("No configured chat channel for digest delivery. Exiting.")
        return None

    client = plex or (kernel.plex if kernel else None) or PlexClient.from_config(resolved_cfg)
    try:
        client.connect()
        movies = client.fetch_movies(force_refresh=True)
    except Exception as exc:
        logger.error("Failed to fetch media from Plex for digest: %s", exc)
        return None

    shows: list[Any] = []
    if hasattr(client, "fetch_shows"):
        try:
            fetched_shows = client.fetch_shows(force_refresh=True)
            if isinstance(fetched_shows, list):
                shows = fetched_shows
        except Exception as exc:
            logger.warning("Could not fetch TV shows for digest: %s", exc)

    now = datetime.now(timezone.utc)
    seven_days_ago = now - timedelta(days=7)

    recent_movies = [
        m for m in movies
        if m.added_at and (to_utc(m.added_at) >= seven_days_ago)  # type: ignore[operator]
    ]
    recent_movies.sort(
        key=lambda x: to_utc(x.added_at) or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )

    recent_shows = [
        s for s in shows
        if s.added_at and (to_utc(s.added_at) >= seven_days_ago)  # type: ignore[operator]
    ]
    recent_shows.sort(
        key=lambda x: to_utc(x.added_at) or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )

    recent_movie_keys = {m.ratingKey for m in recent_movies}
    vault_candidates = [m for m in movies if not m.watched and m.ratingKey not in recent_movie_keys]
    random_picks = random.sample(vault_candidates, min(3, len(vault_candidates))) if vault_candidates else []

    if not recent_movies and not recent_shows and not random_picks:
        logger.info("No new media and no unwatched vault picks. Skipping digest.")
        return None

    msg, clean_movies, clean_tv = build_digest_message(recent_movies, random_picks, recent_shows=recent_shows)
    resolved_users = users if users is not None else (kernel.users if kernel else load_users(resolved_cfg))
    recipients = user_ids(resolved_users)

    sent_ids = resolved_dispatcher.broadcast(
        OutgoingMessage(
            text=msg,
            template_kind="digest",
            template_vars={"1": clean_movies, "2": clean_tv},
        ),
        recipients=recipients,
    )
    logger.info("Sent Weekly Plex Digest to %d recipient(s).", len(sent_ids))

    return {
        "recent_count": len(recent_movies),
        "recent_tv_count": len(recent_shows),
        "vault_count": len(random_picks),
        "message": msg,
        "clean_movies": clean_movies,
        "clean_tv": clean_tv,
        "sent_ids": sent_ids,
    }
