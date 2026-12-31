"""
core/requests.py
Core Capability #1: Conversational Media Requests.
Handles:
- AI intent parsing (`read_movie`) + Overseerr search
- Numbered / button confirmation (`WAITING_CONFIRM`)
- TV show season selection (`WAITING_SEASON`)
"""

from __future__ import annotations

import logging
import re
from datetime import date
from typing import TYPE_CHECKING, Any, Optional

from projectionist.clients.ai import MIN_FILM_YEAR, ai_session, read_movie
from projectionist.core.models import USER, Choice, OutgoingMessage, canonical_id, role_of
from projectionist.db import Database, record_media_request

if TYPE_CHECKING:
    from projectionist.core.engine import Kernel

logger = logging.getLogger(__name__)

WAITING_CONFIRM = "WAITING_CONFIRM"
WAITING_SEASON = "WAITING_SEASON"

_TRAILING_YEAR_RE = re.compile(r"^(.*?)\s*\(?((?:18|19|20)\d{2})\)?\s*$")


def _record_request_safely(
    db: Database,
    *,
    tmdb_id: int,
    media_type: str,
    title: Optional[str],
    sender: str,
    role: str,
    origin: str,
) -> None:
    try:
        record_media_request(
            db,
            tmdb_id=tmdb_id,
            media_type=media_type,
            title=title,
            sender=canonical_id(sender) or sender,
            role=role,
            origin=origin,
        )
    except Exception as exc:
        logger.warning("Failed to record media request for tmdb_id=%s: %s", tmdb_id, exc)


def _extract_trailing_year(text: str) -> tuple[str, Optional[int]]:
    """
    Split an optional trailing 4-digit release year (e.g. 'Title 2026' or 'Title (2026)')
    from a query. Leaves standalone numeric titles (e.g. '1917') and implausible years
    (e.g. 'Blade Runner 2049') intact.
    """
    stripped = text.strip()
    match = _TRAILING_YEAR_RE.match(stripped)
    if not match:
        return stripped, None
    title_part = match.group(1).rstrip(" -–—:").strip()
    year_val = int(match.group(2))
    if not title_part or not (MIN_FILM_YEAR <= year_val <= date.today().year + 2):
        return stripped, None
    return title_part, year_val


def start_search(kernel: Kernel, sender: str, text: str) -> None:
    """Search Overseerr directly first, falling back to AI intent parsing on empty results."""
    try:
        _start_search_inner(kernel, sender, text)
    except Exception as exc:
        logger.exception("Unhandled error in start_search for '%s': %s", text, exc)
        kernel.send(sender, OutgoingMessage("❌ Something went wrong while searching. Please try again."))


def _start_search_inner(kernel: Kernel, sender: str, text: str) -> None:
    if not kernel.overseerr:
        kernel.send(sender, OutgoingMessage("❌ Service unavailable. Could not connect to Overseerr."))
        return

    direct_query, target_year = _extract_trailing_year(text)
    media_list = kernel.overseerr.search(direct_query)
    if media_list is None:
        kernel.send(sender, OutgoingMessage("❌ Service unavailable. Could not connect to Overseerr."))
        return

    query = direct_query
    if not media_list:
        try:
            with ai_session(
                kernel.ai_model,
                api_key=getattr(kernel, "ai_api_key", None),
                base_url=getattr(kernel, "ai_base_url", None),
            ) as session:
                intent = read_movie(m=session, text=text)
            query = intent.title
            if intent.year is not None:
                target_year = intent.year
            logger.info("Extracted intent: %s", intent)
        except Exception as exc:
            logger.warning("AI intent parse error: %s", exc)
            query = direct_query

        if query.strip().lower() != direct_query.strip().lower():
            media_list = kernel.overseerr.search(query)
            if media_list is None:
                kernel.send(sender, OutgoingMessage("❌ Service unavailable. Could not connect to Overseerr."))
                return

    if target_year is not None:
        media_list.sort(
            key=lambda r: 0 if str(target_year) in (r.get("releaseDate") or r.get("firstAirDate") or "") else 1
        )

    if not media_list:
        kernel.send(
            sender,
            OutgoingMessage(f"❌ I figured out you meant '{query}', but I couldn't find it on TMDB."),
        )
        return

    options: dict[str, dict[str, Any]] = {}
    choices: list[Choice] = []
    for i, media in enumerate(media_list[:3], 1):
        title = media.get("title") or media.get("name")
        year = (media.get("releaseDate") or media.get("firstAirDate") or "").split("-")[0] or "Unknown Year"
        tmdb_id = media.get("id")
        media_type = media.get("mediaType", "movie")

        options[str(i)] = {
            "tmdbId": tmdb_id,
            "title": f"{title} ({year})",
            "mediaType": media_type,
        }
        type_icon = "🎬" if media_type == "movie" else "📺"
        choices.append(Choice(str(i), f"{title} ({year}) {type_icon}"))

    kernel.dialogs.set(sender, WAITING_CONFIRM, {"options": options})
    kernel.send(
        sender,
        OutgoingMessage(
            text="Reply with a number to request:",
            choices=tuple(choices),
            include_cancel=True,
        ),
    )


def handle_confirm_choice(
    kernel: Kernel,
    sender: str,
    choice: str,
    payload: dict[str, Any],
    reply: Any,
) -> None:
    """Continuation handler for WAITING_CONFIRM."""
    options = payload.get("options", {})
    selected = options[choice]
    media_type = selected.get("mediaType", "movie")
    tmdb_id = selected.get("tmdbId")
    title = selected.get("title", "")

    if media_type == "movie":
        success = kernel.overseerr.request_media("movie", tmdb_id) if kernel.overseerr else False
        kernel.dialogs.clear(sender)
        if success:
            if tmdb_id is not None:
                _record_request_safely(
                    kernel.db,
                    tmdb_id=int(tmdb_id),
                    media_type="movie",
                    title=title,
                    sender=sender,
                    role=role_of(sender, kernel.users) or USER,
                    origin="chat",
                )
            reply(OutgoingMessage(f"🎬 Requested *{title}*! I'll notify you when it's ready."))
        else:
            reply(OutgoingMessage("❌ Failed to request the movie. It might already be requested."))
        return

    kernel.dialogs.set(
        sender,
        WAITING_SEASON,
        {
            "tmdbId": tmdb_id,
            "title": title,
        },
    )
    reply(
        OutgoingMessage(
            text=f"📺 *{title}* is a TV Show.",
            choices=(
                Choice("1", "All Seasons"),
                Choice("2", "First Season Only"),
                Choice("3", "Latest Season Only"),
            ),
            include_cancel=True,
        )
    )


def handle_season_choice(
    kernel: Kernel,
    sender: str,
    choice: str,
    payload: dict[str, Any],
    reply: Any,
) -> None:
    """Continuation handler for WAITING_SEASON ('1', '2', or '3')."""
    tmdb_id = payload.get("tmdbId")
    title = payload.get("title", "")
    details = kernel.overseerr.get_media_details("tv", tmdb_id) if kernel.overseerr else {}
    total_seasons = len([s for s in details.get("seasons", []) if s.get("seasonNumber", 0) > 0]) or 1

    if choice == "1":
        seasons = list(range(1, total_seasons + 1))
    elif choice == "2":
        seasons = [1]
    else:
        seasons = [total_seasons]

    success = kernel.overseerr.request_media("tv", tmdb_id, seasons=seasons) if kernel.overseerr else False
    kernel.dialogs.clear(sender)
    if success:
        if tmdb_id is not None:
            _record_request_safely(
                kernel.db,
                tmdb_id=int(tmdb_id),
                media_type="tv",
                title=title,
                sender=sender,
                role=role_of(sender, kernel.users) or USER,
                origin="chat",
            )
        reply(OutgoingMessage(f"📺 Requested *{title}*! I'll notify you when it's ready."))
    else:
        reply(OutgoingMessage("❌ Failed to request the TV show. It might already be requested."))
