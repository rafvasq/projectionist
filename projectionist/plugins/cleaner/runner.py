"""
plugins/cleaner/runner.py
Execution pipeline for the Cleaner plugin:
- Evaluates retention rules on movies (and TV series when `include_tv: true`)
- Reconciles `flagged_movies` in SQLite
- Deletes due movies via Radarr and due TV series via Sonarr (`max_deletions_per_run` cap)
- Clears Overseerr movie/TV requests and Plex watchlist entries
- Maintains the 'Leaving Soon' Plex home row(s)
- Reports summaries and operational alerts to admins across configured chat channels
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Optional

from projectionist.clients.overseerr import OverseerrService
from projectionist.clients.plex import PlexClient
from projectionist.clients.radarr import RadarrService
from projectionist.clients.sonarr import SonarrService
from projectionist.config import load_config
from projectionist.core.models import ADMIN, OutgoingMessage, load_users, user_ids
from projectionist.db import Database, get_db, get_media_request_summary
from projectionist.plugins.cleaner.queue import (
    due_keys,
    load_flagged,
    reconcile,
    record_cleaner_run,
    save_flagged,
    sort_key,
)
from projectionist.plugins.cleaner.retention import cleaner_config, flag_movies

if TYPE_CHECKING:
    from projectionist.channels.base import OutboundDispatcher
    from projectionist.core.engine import Kernel

logger = logging.getLogger(__name__)

COLLECTION_LEAVING_SOON = "Leaving Soon"
DEFAULT_GRACE_DAYS = 30
DEFAULT_MAX_DELETIONS = 10
DEFAULT_LEAVING_SOON_LIMIT = 25


def _entry_title(entry: dict[str, Any]) -> str:
    prefix = "📺 " if entry.get("media_type") == "tv" else ""
    base = f"{entry['title']} ({entry['year']})" if entry.get("year") else str(entry["title"])
    return f"{prefix}{base}"


def _flagged_lines(flagged: list[dict[str, Any]], per_rule: int = 5) -> str:
    by_rule: dict[str, list[str]] = {}
    for entry in flagged:
        by_rule.setdefault(entry["rule"], []).append(_entry_title(entry))
    lines = []
    for rule, titles in by_rule.items():
        more = f" +{len(titles) - per_rule} more" if len(titles) > per_rule else ""
        lines.append(f"- *{rule}* ({len(titles)}): {', '.join(titles[:per_rule])}{more}")
    return "\n".join(lines)


def format_summary_message(
    deleted_titles: list[str],
    failed_titles: list[str],
    dry_run: bool,
    flagged: Optional[list[dict[str, Any]]] = None,
    deferred: int = 0,
    grace_days: int = DEFAULT_GRACE_DAYS,
) -> str:
    """Format the plain-text chat cleaner summary."""
    def fmt(lst: list[str]) -> str:
        return "\n".join([f"- {t}" for t in lst])

    msg = "🧹 *Deletion Engine Summary*\n\n"
    if dry_run:
        msg += "⚠️ *DRY RUN MODE* (No files were actually deleted)\n\n"

    if deleted_titles:
        msg += f"✅ *Removed ({len(deleted_titles)})*\n{fmt(deleted_titles)}\n"
    if failed_titles:
        msg += f"\n❌ *Failed ({len(failed_titles)})*\n{fmt(failed_titles)}\n"
    if deferred:
        msg += f"\n⏳ {deferred} more are due and will go in later runs.\n"
    if flagged:
        msg += (
            f"\n🆕 *Flagged ({len(flagged)})*: leaving in {grace_days} days unless you /keep them\n"
            f"{_flagged_lines(flagged)}\n"
        )
    return msg.rstrip()


def format_template_summary(
    deleted_titles: list[str],
    failed_titles: list[str],
    dry_run: bool,
    flagged: Optional[list[dict[str, Any]]] = None,
) -> str:
    """Format condensed single-variable text for Meta WhatsApp Content API templates."""
    parts = []
    if dry_run:
        parts.append("⚠️ DRY RUN (No files deleted)")
    if deleted_titles or not flagged:
        parts.append(f"✅ Removed ({len(deleted_titles)}): {', '.join(deleted_titles)[:100]}")
    if failed_titles:
        parts.append(f"❌ Failed ({len(failed_titles)}): {', '.join(failed_titles)[:100]}")
    if flagged:
        shown = ", ".join(_entry_title(e) for e in flagged[:3])
        more = f" +{len(flagged) - 3} more" if len(flagged) > 3 else ""
        parts.append(f"🆕 Flagged ({len(flagged)}): {shown}{more}")
    return " • ".join(parts)


def refresh_leaving_soon_row(
    plex: PlexClient,
    queue: dict[str, Any],
    by_key: dict[str, Any],
    del_cfg: dict[str, Any],
    include_tv: bool = False,
) -> None:
    """Keep Plex 'Leaving Soon' row(s) in step with the deletion queue, soonest first."""
    if not del_cfg.get("leaving_soon_row", True):
        return
    limit = del_cfg.get("leaving_soon_limit", DEFAULT_LEAVING_SOON_LIMIT)

    ordered_keys = [k for k in sorted(queue, key=lambda k: sort_key(queue[k])) if k in by_key]
    movie_keys = [int(k) for k in ordered_keys if getattr(by_key[k], "media_type", "movie") != "tv"]
    if limit and limit > 0:
        movie_keys = movie_keys[:limit]

    try:
        if movie_keys:
            plex.upsert_collection(COLLECTION_LEAVING_SOON, movie_keys)
        else:
            plex.delete_collection(COLLECTION_LEAVING_SOON)
    except Exception as exc:
        logger.warning("Could not refresh the Movies Leaving Soon row: %s", exc)

    if include_tv and hasattr(plex, "has_tv_library") and callable(plex.has_tv_library):
        try:
            if plex.has_tv_library():
                raw_tv_lib = getattr(plex, "_tv_library_name", None)
                tv_lib = raw_tv_lib if isinstance(raw_tv_lib, str) and raw_tv_lib else "TV Shows"
                tv_keys = [int(k) for k in ordered_keys if getattr(by_key[k], "media_type", "movie") == "tv"]
                if limit and limit > 0:
                    tv_keys = tv_keys[:limit]
                if tv_keys:
                    plex.upsert_collection(COLLECTION_LEAVING_SOON, tv_keys, library_name=tv_lib)
                else:
                    plex.delete_collection(COLLECTION_LEAVING_SOON, library_name=tv_lib)
        except Exception as exc:
            logger.warning("Could not refresh the TV Leaving Soon row: %s", exc)


def _send_admin_alert(
    body: str,
    dispatcher: Optional[OutboundDispatcher],
    admins: list[str],
) -> None:
    if dispatcher and dispatcher.is_configured and admins:
        dispatcher.broadcast(OutgoingMessage(f"🚨 *Projectionist Alert*\n\n{body}"), recipients=admins)


def _execute_cleaner(
    cfg: dict[str, Any],
    db: Database,
    dry_run: Optional[bool] = None,
    plex: Optional[PlexClient] = None,
    radarr: Optional[RadarrService] = None,
    sonarr: Optional[SonarrService] = None,
    overseerr: Optional[OverseerrService] = None,
    dispatcher: Optional[OutboundDispatcher] = None,
    users: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    del_cfg = cleaner_config(cfg)
    if not del_cfg.get("enabled", False):
        logger.info("Cleaner plugin is disabled in config. Exiting.")
        return {
            "status": "disabled",
            "dry_run": False,
            "deleted": [],
            "failed": [],
        }

    is_dry_run = bool(dry_run) if dry_run is not None else bool(del_cfg.get("dry_run", True))
    include_tv = bool(del_cfg.get("include_tv", False))
    grace_days = int(del_cfg.get("grace_days", DEFAULT_GRACE_DAYS))
    max_per_run = max(0, int(del_cfg.get("max_deletions_per_run", DEFAULT_MAX_DELETIONS)))
    resolved_users = users if users is not None else load_users(cfg)
    admins = user_ids(resolved_users, ADMIN)

    if plex is None:
        plex = PlexClient.from_config(cfg)
    try:
        plex.connect()
        movies = plex.fetch_movies(force_refresh=True)
        shows: list[Any] = []
        if include_tv and hasattr(plex, "fetch_shows"):
            fetched_shows = plex.fetch_shows(force_refresh=True)
            if isinstance(fetched_shows, list):
                shows = fetched_shows
        items: list[Any] = list(movies) + shows
    except Exception as exc:
        logger.error("Failed to connect or fetch media from Plex: %s", exc)
        _send_admin_alert(f"Cleaner failed to connect to Plex: {exc}", dispatcher, admins)
        return {
            "status": "plex_error",
            "dry_run": is_dry_run,
            "deleted": [],
            "failed": [f"Plex Connection Error: {exc}"],
        }

    now = datetime.now(timezone.utc)
    movie_req_summary: Optional[dict[int, dict[str, Any]]] = None
    tv_req_summary: Optional[dict[int, dict[str, Any]]] = None
    try:
        movie_req_summary = get_media_request_summary(db, media_type="movie")
        if shows:
            tv_req_summary = get_media_request_summary(db, media_type="tv")
    except Exception as exc:
        logger.warning("Failed to load media request summary for cleaner: %s", exc)

    try:
        flags = flag_movies(list(movies), cfg, now=now, request_summary=movie_req_summary)
        if shows:
            flags += flag_movies(shows, cfg, now=now, request_summary=tv_req_summary)
    except ValueError as exc:
        logger.error("Invalid deletion rules: %s", exc)
        _send_admin_alert(f"Cleaner not run, fix deletion rules in config: {exc}", dispatcher, admins)
        return {"status": "config_error", "dry_run": is_dry_run, "deleted": [], "failed": [str(exc)]}

    queue, added = reconcile(flags, load_flagged(db), now)
    save_flagged(queue, db)
    by_key = {str(m.ratingKey): m for m in items}
    due = [by_key[k] for k in due_keys(queue, grace_days, now) if k in by_key]
    to_delete, deferred = due[:max_per_run], max(0, len(due) - max_per_run)

    if not to_delete and not added:
        refresh_leaving_soon_row(plex, queue, by_key, del_cfg, include_tv=include_tv)
        return {
            "status": "no_candidates",
            "dry_run": is_dry_run,
            "deleted": [],
            "failed": [],
            "queued": len(queue),
        }

    due_movies = [m for m in to_delete if getattr(m, "media_type", "movie") != "tv"]
    due_shows = [s for s in to_delete if getattr(s, "media_type", "movie") == "tv"]

    if due_movies:
        if radarr is None:
            radarr = RadarrService.from_config(cfg)
        if not radarr.is_configured:
            logger.error("Radarr URL and API Key must be configured to delete movies.")
            _send_admin_alert(
                "Radarr service is not configured (missing URL or API key). Cleaner cannot delete movie candidates.",
                dispatcher,
                admins,
            )
            return {
                "status": "radarr_not_configured",
                "dry_run": is_dry_run,
                "deleted": [],
                "failed": [f"{m.title} (Radarr Not Configured)" for m in due_movies],
            }

    if due_shows:
        if sonarr is None:
            sonarr = SonarrService.from_config(cfg)
        if not sonarr.is_configured:
            logger.error("Sonarr URL and API Key must be configured to delete TV series.")
            _send_admin_alert(
                "Sonarr service is not configured (missing URL or API key). Cleaner cannot delete TV candidates.",
                dispatcher,
                admins,
            )
            return {
                "status": "sonarr_not_configured",
                "dry_run": is_dry_run,
                "deleted": [],
                "failed": [f"📺 {s.title} (Sonarr Not Configured)" for s in due_shows],
            }

    deleted_titles: list[str] = []
    failed_titles: list[str] = []
    deleted_movie_tmdb: dict[int, str] = {}
    deleted_tv_tmdb: dict[int, str] = {}
    deleted_tv_tvdb: dict[int, str] = {}

    for item in to_delete:
        is_tv = getattr(item, "media_type", "movie") == "tv"
        display_name = f"📺 {item.title}" if is_tv else str(item.title)

        if is_tv:
            assert sonarr is not None
            tvdb_id = getattr(item, "tvdb_id", None)
            tmdb_id = getattr(item, "tmdb_id", None)
            try:
                series_rec = sonarr.find_series(
                    tvdb_id=tvdb_id,
                    tmdb_id=tmdb_id,
                    title=item.title,
                    year=getattr(item, "year", None),
                )
                if not series_rec or not series_rec.get("id"):
                    failed_titles.append(f"{display_name} (Not in Sonarr)")
                    continue

                sonarr_id = series_rec["id"]
                if is_dry_run:
                    deleted_titles.append(display_name)
                else:
                    if sonarr.delete_series(sonarr_id, delete_files=True, add_import_exclusion=False):
                        deleted_titles.append(display_name)
                        if tmdb_id:
                            deleted_tv_tmdb[int(tmdb_id)] = item.title
                        if tvdb_id:
                            deleted_tv_tvdb[int(tvdb_id)] = item.title
                        queue.pop(str(item.ratingKey), None)
                    else:
                        failed_titles.append(f"{display_name} (API Error)")
            except Exception as exc:
                logger.error("Exception processing TV deletion for '%s': %s", item.title, exc)
                failed_titles.append(f"{display_name} (Exception: {exc})")
            continue

        assert radarr is not None
        if not item.tmdb_id:
            failed_titles.append(f"{item.title} (No TMDB ID)")
            continue

        try:
            radarr_movie = radarr.get_movie_by_tmdb_id(item.tmdb_id)
            if not radarr_movie:
                failed_titles.append(f"{item.title} (Not in Radarr)")
                continue

            radarr_id = radarr_movie.get("id")
            if not radarr_id:
                failed_titles.append(f"{item.title} (Invalid Radarr ID)")
                continue

            if is_dry_run:
                deleted_titles.append(item.title)
            else:
                if radarr.delete_movie(radarr_id, delete_files=True, add_import_exclusion=False):
                    deleted_titles.append(item.title)
                    deleted_movie_tmdb[item.tmdb_id] = item.title
                    queue.pop(str(item.ratingKey), None)
                else:
                    failed_titles.append(f"{item.title} (API Error)")
        except Exception as exc:
            logger.error("Exception processing deletion for '%s': %s", item.title, exc)
            failed_titles.append(f"{item.title} (Exception: {exc})")

    if deleted_titles and not is_dry_run:
        save_flagged(queue, db)

    cleanup_issues: list[str] = []
    if deleted_movie_tmdb or deleted_tv_tmdb or deleted_tv_tvdb:
        try:
            overseerr = overseerr or OverseerrService.from_config(cfg)
            if overseerr.is_configured:
                if deleted_movie_tmdb:
                    cleanup_issues += overseerr.clear_requests(deleted_movie_tmdb, media_type="movie")
                if deleted_tv_tmdb:
                    cleanup_issues += overseerr.clear_requests(deleted_tv_tmdb, media_type="tv")
        except Exception as exc:
            logger.error("Overseerr cleanup failed: %s", exc)
            cleanup_issues.append(f"Overseerr cleanup failed: {exc}")

        try:
            if deleted_movie_tmdb:
                cleanup_issues += plex.remove_from_watchlist(deleted_movie_tmdb)
            if (deleted_tv_tmdb or deleted_tv_tvdb) and hasattr(plex, "remove_shows_from_watchlist"):
                cleanup_issues += plex.remove_shows_from_watchlist(deleted_tv_tmdb, deleted_tv_tvdb)
        except Exception as exc:
            logger.error("Watchlist cleanup failed: %s", exc)
            cleanup_issues.append(f"Watchlist cleanup failed: {exc}")

    refresh_leaving_soon_row(plex, queue, by_key, del_cfg, include_tv=include_tv)

    if dispatcher and dispatcher.is_configured and admins:
        if deleted_titles or added:
            msg_body = format_summary_message(
                deleted_titles,
                failed_titles,
                is_dry_run,
                flagged=added,
                deferred=deferred,
                grace_days=grace_days,
            )
            dispatcher.broadcast(
                OutgoingMessage(
                    text=msg_body,
                    template_kind="cleaner",
                    template_vars={
                        "1": format_template_summary(deleted_titles, failed_titles, is_dry_run, flagged=added)
                    },
                ),
                recipients=admins,
            )

        if failed_titles or cleanup_issues:
            parts = []
            if failed_titles:
                parts.append(
                    f"Cleaner encountered {len(failed_titles)} deletion failure(s):\n"
                    + "\n".join([f"- {t}" for t in failed_titles])
                )
            if cleanup_issues:
                parts.append(
                    "Removed, but cleaning up requests and the watchlist was incomplete:\n"
                    + "\n".join([f"- {i}" for i in cleanup_issues])
                )
            _send_admin_alert("\n\n".join(parts), dispatcher, admins)

    return {
        "status": "completed",
        "dry_run": is_dry_run,
        "deleted": deleted_titles,
        "failed": failed_titles,
        "cleanup_issues": cleanup_issues,
        "flagged": [_entry_title(e) for e in added],
        "queued": len(queue),
        "deferred": deferred,
    }


def run_cleaner(
    kernel: Optional[Kernel] = None,
    cfg: Optional[dict[str, Any]] = None,
    config_path: Optional[str] = None,
    db: Optional[Database] = None,
    dry_run: Optional[bool] = None,
    plex: Optional[PlexClient] = None,
    radarr: Optional[RadarrService] = None,
    sonarr: Optional[SonarrService] = None,
    overseerr: Optional[OverseerrService] = None,
    dispatcher: Optional[OutboundDispatcher] = None,
) -> dict[str, Any]:
    """Run one cleaner pass and record it in SQLite `cleaner_runs`."""
    resolved_cfg = cfg if cfg is not None else (kernel.config if kernel else load_config(config_path))
    resolved_db = db or (kernel.db if kernel else get_db())
    resolved_plex = plex or (kernel.plex if kernel else None)
    resolved_radarr = radarr or (kernel.radarr if kernel else None)
    resolved_sonarr = sonarr or (kernel.sonarr if kernel else None)
    resolved_overseerr = overseerr or (kernel.overseerr if kernel else None)
    resolved_dispatcher = dispatcher or (kernel.dispatcher if kernel else None)
    resolved_users = kernel.users if kernel else None

    result = _execute_cleaner(
        cfg=resolved_cfg,
        db=resolved_db,
        dry_run=dry_run,
        plex=resolved_plex,
        radarr=resolved_radarr,
        sonarr=resolved_sonarr,
        overseerr=resolved_overseerr,
        dispatcher=resolved_dispatcher,
        users=resolved_users,
    )
    record_cleaner_run(result, db=resolved_db)
    return result
