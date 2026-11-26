"""
plugins/cleaner/commands.py
Chat commands (/leaving, /log) and /status provider contributed by the Cleaner plugin.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from projectionist.core.answers import MAX_LISTED, more_lines
from projectionist.core.commands import CommandContext, load_library_all, load_library_movies
from projectionist.db import Database
from projectionist.plugins.cleaner.queue import deletion_date, load_cleaner_runs, load_flagged, sort_key
from projectionist.plugins.cleaner.retention import cleaner_config, flag_movies


def _entry_label(entry: dict[str, Any]) -> str:
    prefix = "📺 " if entry.get("media_type") == "tv" else ""
    base = f"{entry['title']} ({entry['year']})" if entry.get("year") else str(entry["title"])
    return f"{prefix}{base}"


def _names(titles: list[str], shown: int = 3) -> str:
    return ", ".join(titles[:shown]) + (f" +{len(titles) - shown}" if len(titles) > shown else "")


def format_leaving(items: list[Any], config: dict[str, Any], db: Optional[Database] = None) -> str:
    """Format the deletion queue with dates, reasons, and cleaner mode."""
    del_cfg = cleaner_config(config)
    grace_days = int(del_cfg.get("grace_days", 30))
    if not del_cfg.get("enabled", False):
        mode = "Cleaner is disabled in config, so nothing will be deleted."
    elif del_cfg.get("dry_run", True):
        mode = "Cleaner is in dry-run mode in config: nothing is actually deleted."
    else:
        mode = "⚠️ Cleaner is active: these will be deleted on schedule."

    try:
        flags = flag_movies(items, config)
    except ValueError as exc:
        return f"❌ Problem with the deletion rules in config: {exc}"

    queue = load_flagged(db)
    in_library = {str(m.ratingKey) for m in items}
    queued = sorted((e for k, e in queue.items() if k in in_library), key=sort_key)
    unqueued = sum(1 for f in flags if str(f.movie.ratingKey) not in queue)
    if not queued and not unqueued:
        return f"✅ Nothing is flagged for deletion right now.\n\n{mode}"

    lines = [
        f"- {_entry_label(e)} - leaves {deletion_date(e, grace_days):%b %d} ({e['reason']})"
        for e in queued[:MAX_LISTED]
    ]
    lines += more_lines(len(queued), MAX_LISTED)
    if unqueued:
        lines.append(f"{unqueued} more will be flagged at the next cleaner run.")
    return (
        f"🧹 *Flagged for deletion ({len(queued)})*\n"
        + "\n".join(lines)
        + f"\n\n{mode}\nUse /keep <title> to save one."
    )


def _run_summary(run: dict[str, Any]) -> str:
    status = run.get("status")
    stopped = {
        "plex_error": "couldn't reach Plex",
        "config_error": "stopped: fix the deletion rules",
        "radarr_not_configured": "stopped: Radarr isn't configured",
        "sonarr_not_configured": "stopped: Sonarr isn't configured",
    }
    if status in stopped:
        return stopped[status]
    deleted = run.get("deleted") or []
    failed = run.get("failed") or []
    issues = run.get("cleanup_issues") or []
    parts = []
    if deleted:
        parts.append(f"removed {len(deleted)} ({_names(deleted)})")
    if failed:
        parts.append(f"{len(failed)} failed")
    if issues:
        parts.append(f"{len(issues)} cleanup issue{'s' if len(issues) != 1 else ''}")
    if run.get("flagged"):
        parts.append(f"flagged {run['flagged']}")
    if run.get("deferred"):
        parts.append(f"{run['deferred']} deferred")
    if not parts:
        parts.append("nothing to do")
    return " · ".join(parts + [f"{run.get('queued', 0)} queued"])


def cleaner_run_line(run: dict[str, Any]) -> str:
    """One cleaner run as 'Oct 26 12:44 · dry run · nothing to do · 115 queued'."""
    try:
        stamp = f"{datetime.fromisoformat(run['at']):%b %d %H:%M}"
    except (KeyError, ValueError):
        stamp = "unknown time"
    mode = "dry run" if run.get("dry_run") else "live"
    return f"{stamp} · {mode} · {_run_summary(run)}"


def format_cleaner_log(runs: list[dict[str, Any]]) -> str:
    if not runs:
        return "The cleaner hasn't run yet."
    return "📜 *Recent cleaner runs*\n" + "\n".join(f"- {cleaner_run_line(run)}" for run in runs)


def cmd_leaving(ctx: CommandContext, args: str) -> str:
    include_tv = bool(cleaner_config(ctx.config).get("include_tv", False))
    items, error = load_library_all(ctx.plex) if include_tv else load_library_movies(ctx.plex)
    return error or format_leaving(items or [], ctx.config, ctx.kernel.db)


def cmd_log(ctx: CommandContext, args: str) -> str:
    return format_cleaner_log(load_cleaner_runs(ctx.kernel.db))


def cleaner_status_line(db: Database) -> str:
    runs = load_cleaner_runs(db, limit=1)
    return f"🧹 Cleaner: {cleaner_run_line(runs[0])}" if runs else "🧹 Cleaner: hasn't run yet"
