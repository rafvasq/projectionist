"""Tests for plugins/cleaner: retention rules, SQLite grace queue, Radarr/Overseerr/watchlist cleanup, and plugin isolation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from projectionist.app import build_kernel
from projectionist.channels.base import OutboundDispatcher
from projectionist.core.commands import CommandContext
from projectionist.core.models import IncomingMessage, OutgoingMessage
from projectionist.plugins.cleaner import run_cleaner
from projectionist.plugins.cleaner.queue import dequeue, due_keys, load_flagged, reconcile, save_flagged
from projectionist.plugins.cleaner.retention import Flag, flag_movies, load_rules
from tests.conftest import make_movie


class MemoryChannel:
    def __init__(self, name: str = "telegram") -> None:
        self.name = name
        self.is_configured = True
        self.sent: list[tuple[str, OutgoingMessage]] = []

    def send(self, address: str, message: OutgoingMessage) -> str:
        self.sent.append((address, message))
        return f"id-{len(self.sent)}"

    def start(self, kernel) -> None:
        pass

    def stop(self) -> None:
        pass


def test_retention_rules_and_protection():
    now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
    old_idle = make_movie(ratingKey=1, title="Idle", added_at=now - timedelta(days=200), last_viewed_at=None)
    watched_recently = make_movie(ratingKey=2, title="FreshWatch", added_at=now - timedelta(days=200), last_viewed_at=now - timedelta(days=5))
    protected_label = make_movie(ratingKey=3, title="Kept", added_at=now - timedelta(days=200), labels=["Keep Forever"])
    protected_coll = make_movie(ratingKey=4, title="CollKept", added_at=now - timedelta(days=200), collections=["Keep"])

    cfg = {"plugins": {"cleaner": {"enabled": True, "max_age_days": 120}}}
    flags = flag_movies([old_idle, watched_recently, protected_label, protected_coll], cfg, now=now)
    assert [f.movie.ratingKey for f in flags] == [1]
    assert "idle 200 days" in flags[0].reason

    with pytest.raises(ValueError):
        load_rules({"rules": [{"name": "bad", "when": {"unknown_op": 10}}]})


def test_queue_reconcile_grace_ordering_and_dequeue():
    now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
    m1 = make_movie(ratingKey=1, title="MoreIdle", tmdb_id=101)
    m2 = make_movie(ratingKey=2, title="LessIdle", tmdb_id=102)
    flags = [Flag(m2, "idle", "idle 130 days", 130), Flag(m1, "idle", "idle 200 days", 200)]

    q, added = reconcile(flags, {}, now - timedelta(days=35))
    assert len(added) == 2
    save_flagged(q)
    loaded = load_flagged()
    # Tied timestamp -> most idle (200 days) deleted first
    assert due_keys(loaded, grace_days=30, now=now) == ["1", "2"]
    assert dequeue(1) is True
    assert "1" not in load_flagged()


def test_cleaner_plugin_isolation_commands_keep_rescue_and_live_deletion():
    now = datetime.now(timezone.utc)
    ch = MemoryChannel("telegram")
    disp = OutboundDispatcher([ch])

    m_due = make_movie(ratingKey=1, title="Old Due", year=2018, tmdb_id=501, added_at=now - timedelta(days=200), watched=False)
    m_new_flag = make_movie(ratingKey=2, title="Newly Flagged", year=2019, tmdb_id=502, added_at=now - timedelta(days=150), watched=False)

    plex = MagicMock()
    plex.fetch_movies.return_value = [m_due, m_new_flag]
    plex.add_label.return_value = 1
    plex.remove_from_watchlist.return_value = []

    radarr = MagicMock(is_configured=True)
    radarr.get_movie_by_tmdb_id.return_value = {"id": 88}
    radarr.delete_movie.return_value = True
    radarr.get_queue.return_value = ([], 0)

    overseerr = MagicMock(is_configured=True)
    overseerr.is_reachable.return_value = True
    overseerr.clear_requests.return_value = []

    # 1. With cleaner disabled -> /leaving and /log are NOT registered!
    cfg_off = {
        "users": [{"id": "telegram:admin", "role": "admin"}],
        "plugins": {"cleaner": {"enabled": False}},
    }
    k_off = build_kernel(config=cfg_off, plex=plex, radarr=radarr, overseerr=overseerr, dispatcher=disp, spawn=lambda f, *a, **kw: f(*a, **kw))
    assert k_off.commands.get("leaving") is None
    assert k_off.commands.get("log") is None

    # 2. With cleaner enabled -> registers /leaving, /log, status hook, and protect rescue hook!
    cfg_on = {
        "users": [
            {"id": "telegram:admin", "role": "admin"},
            {"id": "telegram:user", "role": "user"},
        ],
        "plugins": {
            "cleaner": {
                "enabled": True,
                "dry_run": False,
                "grace_days": 30,
                "max_deletions_per_run": 10,
                "max_age_days": 120,
            }
        },
    }
    k_on = build_kernel(config=cfg_on, plex=plex, radarr=radarr, overseerr=overseerr, dispatcher=disp, spawn=lambda f, *a, **kw: f(*a, **kw))
    assert k_on.commands.get("leaving") is not None
    assert k_on.commands.get("log") is not None

    # Pre-seed m_due past grace period
    save_flagged(
        {
            "1": {
                "title": "Old Due",
                "year": 2018,
                "tmdb_id": 501,
                "rule": "idle",
                "reason": "idle 200 days",
                "idle_days": 200,
                "flagged_at": (now - timedelta(days=40)).isoformat(),
            }
        },
        k_on.db,
    )

    res = run_cleaner(kernel=k_on)
    assert res["status"] == "completed"
    assert res["deleted"] == ["Old Due"]
    assert res["flagged"] == ["Newly Flagged (2019)"]

    # Deleted via Radarr + cleared Overseerr requests + removed from watchlist + refreshed Leaving Soon
    radarr.delete_movie.assert_called_once_with(88, delete_files=True, add_import_exclusion=False)
    overseerr.clear_requests.assert_called_once_with({501: "Old Due"}, media_type="movie")
    plex.remove_from_watchlist.assert_called_once_with({501: "Old Due"})
    plex.upsert_collection.assert_called_once_with("Leaving Soon", [2])

    # Summary went ONLY to admin, NOT regular user
    assert [addr for addr, _ in ch.sent] == ["admin"]
    assert "Old Due" in ch.sent[0][1].text

    # /leaving, /log, and /status reflect the run
    ctx = CommandContext(sender="telegram:admin", kernel=k_on)
    assert "Newly Flagged (2019)" in k_on.commands.dispatch("/leaving", ctx).text  # type: ignore[union-attr]
    assert "removed 1 (Old Due)" in k_on.commands.dispatch("/log", ctx).text  # type: ignore[union-attr]
    assert "🧹 Cleaner:" in k_on.commands.dispatch("/status", ctx).text  # type: ignore[union-attr]

    # /keep on Newly Flagged rescues it from SQLite `flagged_movies` via the plugin's protect_hook!
    ch.sent.clear()
    k_on.handle_message(IncomingMessage("telegram:admin", "/keep Newly Flagged 2019"))
    assert "It's off the deletion queue." in ch.sent[-1][1].text
    assert load_flagged(k_on.db) == {}


def test_cleaner_dry_run_cap_deferral_and_failure_alerts():
    now = datetime.now(timezone.utc)
    ch = MemoryChannel("telegram")
    disp = OutboundDispatcher([ch])

    due1 = make_movie(ratingKey=1, title="Due One", year=2019, tmdb_id=11, added_at=now - timedelta(days=200), watched=False)
    due2 = make_movie(ratingKey=2, title="Due Two", year=2020, tmdb_id=12, added_at=now - timedelta(days=190), watched=False)

    plex = MagicMock()
    plex.fetch_movies.return_value = [due1, due2]
    plex.remove_from_watchlist.side_effect = RuntimeError("plex.tv timeout")

    radarr = MagicMock(is_configured=True)
    radarr.get_movie_by_tmdb_id.return_value = {"id": 50}
    radarr.delete_movie.return_value = True

    overseerr = MagicMock(is_configured=False)

    cfg = {
        "users": [{"id": "telegram:admin", "role": "admin"}],
        "plugins": {
            "cleaner": {
                "enabled": True,
                "dry_run": True,
                "grace_days": 30,
                "max_deletions_per_run": 1,
                "max_age_days": 120,
            }
        },
    }
    kernel = build_kernel(config=cfg, plex=plex, radarr=radarr, overseerr=overseerr, dispatcher=disp)

    # Seed both movies as past grace window
    past_flag = (now - timedelta(days=40)).isoformat()
    save_flagged(
        {
            "1": {"title": "Due One", "year": 2019, "tmdb_id": 11, "rule": "idle", "reason": "idle 200 days", "idle_days": 200, "flagged_at": past_flag},
            "2": {"title": "Due Two", "year": 2020, "tmdb_id": 12, "rule": "idle", "reason": "idle 190 days", "idle_days": 190, "flagged_at": past_flag},
        },
        kernel.db,
    )

    # 1. Dry run respects max_deletions_per_run=1, reports deferred=1, deletes nothing, keeps queue
    res_dry = run_cleaner(kernel=kernel)
    assert res_dry["dry_run"] is True
    assert res_dry["deleted"] == ["Due One"]
    assert res_dry["deferred"] == 1
    radarr.delete_movie.assert_not_called()
    assert len(load_flagged(kernel.db)) == 2
    assert "DRY RUN MODE" in ch.sent[-1][1].text
    assert "1 more are due" in ch.sent[-1][1].text

    # 2. Override `dry_run=False`: deletes 1 item, survives crashing watchlist step, and sends operational alert!
    ch.sent.clear()
    res_live = run_cleaner(kernel=kernel, dry_run=False)
    assert res_live["dry_run"] is False
    assert res_live["deleted"] == ["Due One"]
    assert len(res_live["cleanup_issues"]) == 1
    assert any("Projectionist Alert" in m.text for _, m in ch.sent)

    # 3. Plex connection error sends alert and records `plex_error`
    ch.sent.clear()
    plex.connect.side_effect = ConnectionError("Plex unreachable")
    res_err = run_cleaner(kernel=kernel)
    assert res_err["status"] == "plex_error"
    assert any("Cleaner failed to connect to Plex" in m.text for _, m in ch.sent)


def test_cleaner_include_tv_sonarr_deletion_and_sqlite_migration(tmp_path):
    import sqlite3
    from projectionist.db import Database
    from tests.conftest import make_show

    # 1. Verify automatic SQLite migration adds `tvdb_id`, `media_type`, and `library` to existing DBs
    mig_path = tmp_path / "migrated.db"
    raw = sqlite3.connect(str(mig_path))
    raw.execute(
        """CREATE TABLE flagged_movies (
            rating_key TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            year INTEGER,
            tmdb_id INTEGER,
            rule TEXT NOT NULL,
            reason TEXT NOT NULL,
            idle_days INTEGER,
            flagged_at TEXT NOT NULL
        )"""
    )
    raw.commit()
    raw.close()
    mig_db = Database(mig_path)
    with mig_db.connect() as conn:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(flagged_movies)").fetchall()}
    assert {"tvdb_id", "media_type", "library"}.issubset(cols)

    # 2. Cleaner with `include_tv: false` ignores shows; `include_tv: true` flags & deletes via Sonarr
    now = datetime.now(timezone.utc)
    ch = MemoryChannel("telegram")
    disp = OutboundDispatcher([ch])

    show_due = make_show(
        ratingKey=501,
        title="Cancelled Series",
        year=2020,
        tmdb_id=88001,
        tvdb_id=33001,
        added_at=now - timedelta(days=250),
        watched=False,
        library_name="TV Shows",
    )
    show_flag = make_show(
        ratingKey=502,
        title="Idle Series",
        year=2021,
        tmdb_id=88002,
        tvdb_id=33002,
        added_at=now - timedelta(days=160),
        watched=False,
        library_name="TV Shows",
    )

    plex = MagicMock()
    plex.fetch_movies.return_value = []
    plex.fetch_shows.return_value = [show_due, show_flag]
    plex.remove_shows_from_watchlist.return_value = []

    sonarr = MagicMock(is_configured=True)
    sonarr.find_series.return_value = {"id": 77}
    sonarr.delete_series.return_value = True

    overseerr = MagicMock(is_configured=True)
    overseerr.is_reachable.return_value = True
    overseerr.clear_requests.return_value = []

    # With include_tv=False -> fetch_shows is never called
    cfg_no_tv = {
        "users": [{"id": "telegram:admin", "role": "admin"}],
        "plugins": {"cleaner": {"enabled": True, "include_tv": False, "dry_run": False, "max_age_days": 120}},
    }
    k_no_tv = build_kernel(config=cfg_no_tv, plex=plex, sonarr=sonarr, overseerr=overseerr, dispatcher=disp)
    res_no_tv = run_cleaner(kernel=k_no_tv)
    assert res_no_tv["status"] == "no_candidates"
    plex.fetch_shows.assert_not_called()

    # With include_tv=True -> flags Idle Series, deletes due Cancelled Series via Sonarr, updates TV Leaving Soon row
    cfg_tv = {
        "plex": {"library": "Movies", "tv_library": "TV Shows"},
        "users": [{"id": "telegram:admin", "role": "admin"}],
        "plugins": {
            "cleaner": {
                "enabled": True,
                "include_tv": True,
                "dry_run": False,
                "grace_days": 30,
                "max_deletions_per_run": 5,
                "max_age_days": 120,
            }
        },
    }
    k_tv = build_kernel(config=cfg_tv, plex=plex, sonarr=sonarr, overseerr=overseerr, dispatcher=disp)
    save_flagged(
        {
            "501": {
                "title": "Cancelled Series",
                "year": 2020,
                "tmdb_id": 88001,
                "tvdb_id": 33001,
                "media_type": "tv",
                "library": "TV Shows",
                "rule": "idle",
                "reason": "idle 250 days",
                "idle_days": 250,
                "flagged_at": (now - timedelta(days=45)).isoformat(),
            }
        },
        k_tv.db,
    )

    res_tv = run_cleaner(kernel=k_tv)
    assert res_tv["status"] == "completed"
    assert res_tv["deleted"] == ["📺 Cancelled Series"]
    assert res_tv["flagged"] == ["📺 Idle Series (2021)"]

    sonarr.delete_series.assert_called_once_with(77, delete_files=True, add_import_exclusion=False)
    overseerr.clear_requests.assert_called_once_with({88001: "Cancelled Series"}, media_type="tv")
    plex.remove_shows_from_watchlist.assert_called_once_with(
        {88001: "Cancelled Series"},
        {33001: "Cancelled Series"},
    )
    plex.upsert_collection.assert_any_call("Leaving Soon", [502], library_name="TV Shows")

    ctx_tv = CommandContext(sender="telegram:admin", kernel=k_tv)
    leaving_out = k_tv.commands.dispatch("/leaving", ctx_tv).text  # type: ignore[union-attr]
    assert "📺 Idle Series (2021)" in leaving_out


def test_cleaner_media_request_clock_and_single_request_threshold(tmp_path):
    from projectionist.db import Database, get_media_request_summary, record_media_request

    now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
    db = Database(tmp_path / "cleaner_requests.db")

    # Old movie already in Plex, but freshly imported as part of a collection 30 days ago -> clock restarts!
    coll_recent = make_movie(ratingKey=1, title="CollRecent", tmdb_id=1001, added_at=now - timedelta(days=400))
    # Collection movie imported 200 days ago -> flagged at 180d
    coll_old = make_movie(ratingKey=2, title="CollOld", tmdb_id=1002, added_at=now - timedelta(days=200))
    # External movie (no row in media_requests) added 200 days ago -> flagged at 180d
    external_old = make_movie(ratingKey=3, title="ExternalOld", tmdb_id=1003, added_at=now - timedelta(days=200))
    # Single chat request (user) idle 200 days -> protected until 240d
    chat_user_200 = make_movie(ratingKey=4, title="ChatUser200", tmdb_id=1004, added_at=now - timedelta(days=200))
    # Single source_link request (admin) idle 250 days -> flagged past 240d
    link_admin_250 = make_movie(ratingKey=5, title="LinkAdmin250", tmdb_id=1005, added_at=now - timedelta(days=250))

    record_media_request(
        db, tmdb_id=1001, media_type="movie", title="CollRecent",
        sender="telegram:admin", role="admin", origin="collection",
        requested_at=(now - timedelta(days=30)).isoformat(),
    )
    record_media_request(
        db, tmdb_id=1002, media_type="movie", title="CollOld",
        sender="telegram:admin", role="admin", origin="collection",
        requested_at=(now - timedelta(days=200)).isoformat(),
    )
    record_media_request(
        db, tmdb_id=1004, media_type="movie", title="ChatUser200",
        sender="discord:user1", role="user", origin="chat",
        requested_at=(now - timedelta(days=200)).isoformat(),
    )
    record_media_request(
        db, tmdb_id=1005, media_type="movie", title="LinkAdmin250",
        sender="telegram:admin", role="admin", origin="source_link",
        requested_at=(now - timedelta(days=250)).isoformat(),
    )

    summary = get_media_request_summary(db, media_type="movie")
    assert summary[1001]["is_single_request"] is False
    assert summary[1004]["is_single_request"] is True
    assert summary[1005]["is_single_request"] is True

    cfg = {"plugins": {"cleaner": {"enabled": True, "max_age_days": 180}}}
    movies = [coll_recent, coll_old, external_old, chat_user_200, link_admin_250]
    flags = flag_movies(movies, cfg, now=now, request_summary=summary)
    assert [f.movie.ratingKey for f in flags] == [2, 3, 5]

    # Custom `rules` still evaluate with the updated effective_start clock
    cfg_rules = {
        "plugins": {
            "cleaner": {
                "enabled": True,
                "rules": [{"name": "idle_100", "when": {"idle_days_gte": 100}}],
            }
        }
    }
    flags_rules = flag_movies([coll_recent, coll_old], cfg_rules, now=now, request_summary=summary)
    assert [f.movie.ratingKey for f in flags_rules] == [2]
