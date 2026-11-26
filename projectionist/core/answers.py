"""
core/answers.py
Read-only library & download formatters for Core slash commands (/recent, /downloads, /monitored)
supporting both movies (Plex Movies + Radarr) and TV shows (Plex TV Shows + Sonarr).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

MAX_LISTED = 15


def to_utc(dt: Optional[datetime]) -> Optional[datetime]:
    """Ensure a datetime is timezone-aware in UTC."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def movie_label(item: Any, show_type_icon: bool = False) -> str:
    year = getattr(item, "year", None)
    base = f"{item.title} ({year})" if year else str(item.title)
    if show_type_icon and getattr(item, "media_type", "movie") == "tv":
        return f"{base} 📺"
    return base


def more_lines(total: int, shown: int) -> list[str]:
    return [f"…and {total - shown} more"] if total > shown else []


def recent(items: list[Any], days: int = 7, now: Optional[datetime] = None) -> str:
    """Movies and TV shows added/updated in the library in the last `days` days, newest first."""
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    added = sorted(
        ((to_utc(m.added_at), m) for m in items if getattr(m, "added_at", None) is not None),
        key=lambda pair: pair[0],  # type: ignore[arg-type, return-value]
        reverse=True,
    )
    fresh = [(when, m) for when, m in added if when is not None and when >= since]
    if not fresh:
        return f"Nothing has been added in the last {days} days."

    lines = []
    for when, m in fresh[:MAX_LISTED]:
        prefix = "📺 " if getattr(m, "media_type", "movie") == "tv" else ""
        lines.append(f"- {prefix}{movie_label(m)} · {when:%b %d}")
    return f"🆕 *Added in the last {days} days ({len(fresh)})*\n" + "\n".join(lines + more_lines(len(fresh), MAX_LISTED))


def _parse_time(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return to_utc(datetime.fromisoformat(str(value).replace("Z", "+00:00")))
    except ValueError:
        return None


def _ago(value: Optional[str], now: datetime) -> str:
    when = _parse_time(value)
    if when is None:
        return "not searched yet"
    hours = int((now - when).total_seconds() // 3600)
    if hours < 1:
        return "searched just now"
    return f"searched {hours}h ago" if hours < 48 else f"searched {hours // 24}d ago"


def _eta(timeleft: Optional[str]) -> str:
    """Radarr/Sonarr 'd.hh:mm:ss' or 'hh:mm:ss' as '~1h 12m left'."""
    if not timeleft:
        return ""
    try:
        days_part, _, clock = timeleft.rpartition(".")
        hours, minutes, _seconds = (int(x) for x in clock.split(":"))
        total_minutes = (int(days_part) * 24 if days_part else 0) * 60 + hours * 60 + minutes
    except ValueError:
        return ""
    if total_minutes < 1:
        return "almost done"
    h, m = divmod(total_minutes, 60)
    return f"~{h}h {m}m left" if h else f"~{m}m left"


def _progress_suffix(record: dict[str, Any]) -> tuple[str, str]:
    size, left = record.get("size") or 0, record.get("sizeleft") or 0
    parts = [f"{round((size - left) / size * 100)}%"] if size else []
    status = record.get("status")
    if status and str(status).lower() != "downloading":
        parts.append(str(status))
    eta = _eta(record.get("timeleft"))
    if eta:
        parts.append(eta)
    warn = "⚠️ " if record.get("trackedDownloadStatus") in ("warning", "error") or record.get("errorMessage") else ""
    suffix = f" - {' · '.join(parts)}" if parts else ""
    return warn, suffix


def _movie_queue_line(record: dict[str, Any]) -> str:
    movie = record.get("movie") or {}
    title = movie.get("title") or record.get("title") or "Unknown"
    label = f"{title} ({movie['year']})" if movie.get("year") else str(title)
    warn, suffix = _progress_suffix(record)
    return f"- {warn}{label}{suffix}"


def _sonarr_queue_line(record: dict[str, Any]) -> str:
    series = record.get("series") or {}
    ep = record.get("episode") or {}
    s_title = series.get("title")
    season_num = ep.get("seasonNumber")
    ep_num = ep.get("episodeNumber")

    if s_title and isinstance(season_num, int) and isinstance(ep_num, int):
        label = f"📺 {s_title} S{season_num:02d}E{ep_num:02d}"
    elif s_title:
        label = f"📺 {s_title}"
    else:
        label = f"📺 {record.get('title') or 'Unknown Episode'}"

    warn, suffix = _progress_suffix(record)
    return f"- {warn}{label}{suffix}"


def downloading(
    radarr_queue: Optional[tuple[list[dict[str, Any]], int]] = None,
    sonarr_queue: Optional[tuple[list[dict[str, Any]], int]] = None,
) -> str:
    """What Radarr and/or Sonarr are downloading right now, with progress and ETA."""
    movie_records, movie_total = radarr_queue or ([], 0)
    tv_records, tv_total = sonarr_queue or ([], 0)
    total = movie_total + tv_total

    if not movie_records and not tv_records:
        return "Nothing is downloading."

    all_lines = [_movie_queue_line(r) for r in movie_records] + [_sonarr_queue_line(r) for r in tv_records]
    shown = all_lines[:MAX_LISTED]
    return f"⬇️ *Downloading ({total})*\n" + "\n".join(shown + more_lines(max(total, len(all_lines)), len(shown)))


def monitored(
    radarr_queue: Optional[tuple[list[dict[str, Any]], int]] = None,
    radarr_missing: Optional[tuple[list[dict[str, Any]], int]] = None,
    sonarr_queue: Optional[tuple[list[dict[str, Any]], int]] = None,
    sonarr_missing: Optional[tuple[list[dict[str, Any]], int]] = None,
    now: Optional[datetime] = None,
) -> str:
    """Monitored movies (Radarr) and TV series episodes (Sonarr) waiting for a release."""
    now = now or datetime.now(timezone.utc)
    entries: list[tuple[str, str]] = []  # (sort_key, formatted_line)

    if radarr_missing is not None:
        queued_movie_ids = {r.get("movieId") for r in (radarr_queue[0] if radarr_queue else [])}
        for m in radarr_missing[0]:
            if m.get("id") in queued_movie_ids:
                continue
            label = f"{m.get('title')} ({m['year']})" if m.get("year") else str(m.get("title"))
            note = "not released yet" if m.get("isAvailable") is False else _ago(m.get("lastSearchTime"), now)
            entries.append((str(m.get("added") or ""), f"- {label} - {note}"))

    if sonarr_missing is not None:
        queued_ep_ids = {
            r.get("episodeId") or (r.get("episode") or {}).get("id")
            for r in (sonarr_queue[0] if sonarr_queue else [])
        }
        by_series: dict[Any, list[dict[str, Any]]] = {}
        for ep in sonarr_missing[0]:
            if ep.get("id") in queued_ep_ids:
                continue
            series = ep.get("series") or {}
            key = series.get("id") or ep.get("seriesId") or series.get("title") or ep.get("id")
            by_series.setdefault(key, []).append(ep)

        for eps in by_series.values():
            first = eps[0]
            series = first.get("series") or {}
            s_title = series.get("title") or first.get("seriesTitle") or "Unknown Series"
            year_part = f" ({series['year']})" if series.get("year") else ""
            count = len(eps)

            # Check if earliest missing episode has already aired
            air_dates = [_parse_time(e.get("airDateUtc")) for e in eps]
            valid_air = [d for d in air_dates if d is not None]
            unreleased = bool(valid_air) and min(valid_air) > now

            if count == 1:
                s_num, e_num = first.get("seasonNumber"), first.get("episodeNumber")
                code = f" S{s_num:02d}E{e_num:02d}" if isinstance(s_num, int) and isinstance(e_num, int) else ""
                note = "not aired yet" if unreleased else _ago(first.get("lastSearchTime"), now)
                line = f"- 📺 {s_title}{year_part}{code} - {note}"
            else:
                note = "not aired yet" if unreleased else f"{count} episodes missing"
                line = f"- 📺 {s_title}{year_part} - {note}"

            sort_stamp = str(series.get("added") or first.get("airDateUtc") or "")
            entries.append((sort_stamp, line))

    entries.sort(key=lambda pair: pair[0], reverse=True)
    if not entries:
        return "Nothing is waiting on a release."

    shown = [line for _, line in entries[:MAX_LISTED]]
    return f"⏳ *Waiting for a release ({len(entries)})*\n" + "\n".join(shown + more_lines(len(entries), len(shown)))
