"""
plugins/cleaner/retention.py
Retention rule evaluation for the Cleaner plugin.
Honors the shared Core protection contract (`core.protection.is_movie_protected`).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

from projectionist.clients.plex import MovieMeta
from projectionist.core.answers import to_utc
from projectionist.core.protection import is_movie_protected

DEFAULT_MAX_AGE_DAYS = 120
DEFAULT_REQUEST_MAX_AGE_DAYS = 240
VALID_CONDITIONS = {
    "idle_days_gte",
    "idle_days_lt",
    "added_days_gte",
    "added_days_lt",
    "last_watched_days_gte",
    "last_watched_days_lt",
}


@dataclass(frozen=True)
class Flag:
    movie: MovieMeta
    rule: str
    reason: str
    idle_days: int


def cleaner_config(cfg: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(cfg, dict):
        return {}
    plugins_cfg = cfg.get("plugins")
    if isinstance(plugins_cfg, dict) and isinstance(plugins_cfg.get("cleaner"), dict):
        return plugins_cfg["cleaner"]
    return {}


def load_rules(del_cfg: dict[str, Any]) -> list[tuple[str, dict[str, float]]]:
    """Validate and normalize retention rules from `plugins.cleaner` config."""
    raw_rules = del_cfg.get("rules")
    if raw_rules is None:
        days = del_cfg.get("max_age_days", DEFAULT_MAX_AGE_DAYS)
        if not isinstance(days, (int, float)) or isinstance(days, bool) or days < 0:
            raise ValueError(f"max_age_days must be a non-negative number, got {days!r}")
        return [("idle", {"idle_days_gte": float(days)})]

    if not isinstance(raw_rules, list) or not raw_rules:
        raise ValueError("rules must be a non-empty list")

    rules: list[tuple[str, dict[str, float]]] = []
    for entry in raw_rules:
        if not isinstance(entry, dict) or not entry.get("name") or not isinstance(entry.get("when"), dict) or not entry["when"]:
            raise ValueError(f"each rule needs a name and a non-empty 'when' mapping, got {entry!r}")
        when: dict[str, float] = {}
        for cond, val in entry["when"].items():
            if cond not in VALID_CONDITIONS:
                raise ValueError(f"unknown condition {cond!r} in rule {entry['name']!r}")
            if not isinstance(val, (int, float)) or isinstance(val, bool) or val < 0:
                raise ValueError(f"{cond} in rule {entry['name']!r} must be a non-negative number, got {val!r}")
            when[cond] = float(val)
        rules.append((str(entry["name"]), when))
    return rules


def _metrics(
    movie: MovieMeta,
    now: datetime,
    request_info: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, float]]:
    added = to_utc(movie.added_at)
    if added is None:
        return None
    viewed = to_utc(movie.last_viewed_at)
    effective_start = max(added, viewed or added)
    if request_info:
        raw_req_at = request_info.get("latest_requested_at")
        if isinstance(raw_req_at, str) and raw_req_at:
            try:
                raw_req_at = datetime.fromisoformat(raw_req_at)
            except ValueError:
                raw_req_at = None
        req_at = to_utc(raw_req_at) if isinstance(raw_req_at, datetime) else None
        if req_at is not None and req_at > effective_start:
            effective_start = req_at
    return {
        "idle_days": (now - effective_start).days,
        "added_days": (now - added).days,
        "last_watched_days": (now - viewed).days if viewed else math.inf,
    }


def _matches(when: dict[str, float], metrics: dict[str, float]) -> bool:
    for key, value in when.items():
        cond, _, op = key.rpartition("_")
        actual = metrics[cond]
        if (op == "gte" and not actual >= value) or (op == "lt" and not actual < value):
            return False
    return True


def _reason(when: dict[str, float], metrics: dict[str, float]) -> str:
    parts: list[str] = []
    for key in when:
        cond = key.rpartition("_")[0]
        if cond == "idle_days":
            text = f"idle {metrics['idle_days']} days"
        elif cond == "added_days":
            text = f"added {metrics['added_days']} days ago"
        elif metrics["last_watched_days"] == math.inf:
            text = "never watched"
        else:
            text = f"last watched {metrics['last_watched_days']} days ago"
        if text not in parts:
            parts.append(text)
    return ", ".join(parts)


def flag_movies(
    movies: list[MovieMeta],
    cfg: dict[str, Any],
    now: Optional[datetime] = None,
    request_summary: Optional[dict[int, dict[str, Any]]] = None,
) -> list[Flag]:
    """Movies matching a retention rule, skipping any protected by label or collection."""
    del_cfg = cleaner_config(cfg)
    has_custom_rules = del_cfg.get("rules") is not None
    rules = load_rules(del_cfg)
    now = now or datetime.now(timezone.utc)

    base_days = float(del_cfg.get("max_age_days", DEFAULT_MAX_AGE_DAYS)) if not has_custom_rules else 0.0
    if has_custom_rules:
        req_days = 0.0
    else:
        raw_req_days = del_cfg.get("request_max_age_days")
        if raw_req_days is None:
            req_days = max(base_days, float(DEFAULT_REQUEST_MAX_AGE_DAYS))
        else:
            if not isinstance(raw_req_days, (int, float)) or isinstance(raw_req_days, bool) or raw_req_days < 0:
                raise ValueError(f"request_max_age_days must be a non-negative number, got {raw_req_days!r}")
            req_days = float(raw_req_days)

    flags: list[Flag] = []
    for movie in movies:
        if is_movie_protected(movie, cfg):
            continue
        req_info = (
            request_summary.get(int(movie.tmdb_id))
            if (request_summary is not None and movie.tmdb_id is not None)
            else None
        )
        metrics = _metrics(movie, now, request_info=req_info)
        if metrics is None:
            continue
        active_rules = rules
        if not has_custom_rules and req_info and req_info.get("is_single_request"):
            active_rules = [("idle", {"idle_days_gte": req_days})]
        for name, when in active_rules:
            if _matches(when, metrics):
                flags.append(Flag(movie, name, _reason(when, metrics), int(metrics["idle_days"])))
                break
    return flags
