"""Tests for CuratorPlugin, DigestPlugin, Overseerr webhook auth, APScheduler wiring, and CLI run-job."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from projectionist.app import build_kernel, create_app, create_scheduler, main
from projectionist.channels.base import OutboundDispatcher
from projectionist.core.models import OutgoingMessage
from projectionist.plugins.curator import run_curator
from projectionist.plugins.curator.runner import load_cooldown, load_curator_state, save_cooldown
from projectionist.plugins.digest import run_digest
from tests.conftest import make_movie
from tests.scripted_backend import scripted_session


class MemoryChannel:
    def __init__(self, name: str) -> None:
        self.name = name
        self.is_configured = True
        self.sent: list[tuple[str, OutgoingMessage]] = []

    def send(self, address: str, message: OutgoingMessage) -> str:
        self.sent.append((address, message))
        return f"{self.name}-{len(self.sent)}"

    def start(self, kernel) -> None:
        pass

    def stop(self) -> None:
        pass


def test_curator_plugin_toggle_count_zero_fix_and_cooldown():
    plex = MagicMock()
    plex._library_name = "Movies"
    movies = [make_movie(ratingKey=i, title=f"Film {i}", watched=False) for i in range(1, 25)]
    plex.fetch_movies.return_value = movies

    # 1. Disabled -> exits immediately without touching Plex
    assert run_curator(cfg={"plugins": {"curator": {"enabled": False}}}, plex=plex)["status"] == "disabled"
    plex.connect.assert_not_called()

    # 2. Enabled with count: 0 -> writes no collections
    res_zero = run_curator(cfg={"plugins": {"curator": {"enabled": True, "count": 0}}}, plex=plex)
    assert res_zero["collections_written"] == []

    # 3. Enabled with count: 1 + cooldown deduplication
    save_cooldown([1, 2, 3], surfaced_date=datetime.now().isoformat()[:10])
    assert {1, 2, 3} <= load_cooldown(max_weeks=3)

    scripted_ans = json.dumps({"result": {"name": "Late Night", "keys": list(range(4, 16))}})
    session, _ = scripted_session(scripted_ans)

    from contextlib import contextmanager

    @contextmanager
    def fake_ai_session(_model: str, **_kwargs):
        yield session

    with patch("projectionist.plugins.curator.runner.ai_session", fake_ai_session):
        res = run_curator(
            cfg={
                "ai": {"provider": "gemini", "model": "gemini-3.5-flash-lite"},
                "plugins": {"curator": {"enabled": True, "count": 1, "max_results": 10}},
            },
            plex=plex,
        )

    assert len(res["collections_written"]) == 1
    assert res["collections_written"][0][0] == "Late Night"
    assert load_curator_state() == [{"title": "Late Night", "library": "Movies"}]

    # 4. Transient AI outage keeps previous curator collection intact on Plex instead of wiping Home empty
    plex.delete_collection.reset_mock()

    @contextmanager
    def failing_ai_session(_model: str, **_kwargs):
        raise RuntimeError("Gemini 503 Unavailable")
        yield

    with patch("projectionist.plugins.curator.runner.ai_session", failing_ai_session):
        res_fail = run_curator(
            cfg={
                "ai": {"provider": "gemini", "model": "gemini-3.5-flash-lite"},
                "plugins": {"curator": {"enabled": True, "count": 1}},
            },
            plex=plex,
        )
    assert res_fail["status"] == "ai_error"
    plex.delete_collection.assert_not_called()
    assert load_curator_state() == [{"title": "Late Night", "library": "Movies"}]


def test_digest_plugin_timezone_resilience_vault_dedup_and_multichannel_fanout():
    now_utc = datetime.now(timezone.utc)
    naive_recent = datetime.now() - timedelta(days=2)  # naive datetime!
    old_unwatched = now_utc - timedelta(days=45)

    m_recent = make_movie(ratingKey=1, title="Brand New\nFilm", year=2025, added_at=naive_recent, watched=False, tmdb_id=700)
    m_vault = make_movie(ratingKey=2, title="Old Vault Gem", year=1999, added_at=old_unwatched, watched=False, genres=["Crime", "Drama"])
    from tests.conftest import make_show
    s_recent = make_show(ratingKey=300, title="Severance", year=2022, added_at=now_utc - timedelta(days=1), watched=False)

    plex = MagicMock()
    plex.fetch_movies.return_value = [m_recent, m_vault]
    plex.fetch_shows.return_value = [s_recent]

    tg = MemoryChannel("telegram")
    dc = MemoryChannel("discord")
    disp = OutboundDispatcher([tg, dc])

    # Disabled -> None
    assert run_digest(cfg={"plugins": {"digest": {"enabled": False}}}, plex=plex, dispatcher=disp) is None

    # Enabled -> fans out across configured channels
    cfg = {
        "users": [
            {"id": "telegram:10", "role": "admin"},
            {"id": "discord:20", "role": "user"},
        ],
        "plugins": {"digest": {"enabled": True}},
    }
    res = run_digest(cfg=cfg, plex=plex, dispatcher=disp)
    assert res is not None
    assert res["recent_count"] == 1 and res["recent_tv_count"] == 1 and res["vault_count"] == 1
    assert "\n" not in res["clean_movies"]
    assert "Severance (2022)" in res["clean_tv"]
    assert "*New & Updated Shows:*" in res["message"]
    assert tg.sent[0][1].template_vars["2"] == res["clean_tv"]  # type: ignore[index]

    # Vault picks strictly exclude recent movies
    _, vault_section = res["message"].split("*From Your Collection:*")
    assert "Brand New" not in vault_section
    assert "Old Vault Gem" in vault_section

    assert len(tg.sent) == 1 and len(dc.sent) == 1
    assert tg.sent[0][1].template_kind == "digest"


def test_daemon_app_overseerr_webhook_scheduler_and_cli(tmp_path):
    tg = MemoryChannel("telegram")
    disp = OutboundDispatcher([tg])
    plex = MagicMock()
    plex.fetch_movies.return_value = []

    cfg = {
        "plex": {"url": "http://plex:32400", "token": "tok"},
        "overseerr": {"webhook_secret": "topsecret"},
        "users": [{"id": "telegram:1", "role": "admin"}],
        "plugins": {
            "cleaner": {"enabled": True, "cron": "0 4 * * 4"},
            "curator": {"enabled": True, "cron": "0 3 * * 1"},
            "digest": {"enabled": True, "cron": "0 12 * * 5"},
        },
    }
    kernel = build_kernel(config=cfg, plex=plex, dispatcher=disp)

    # Scheduler registers collections_sync + all 3 enabled plugin jobs, and skips invalid cron without crashing
    kernel.register_job("broken_cron", lambda: None, cron="not a valid cron")
    scheduler = create_scheduler(kernel)
    job_ids = {j.id for j in scheduler.get_jobs()}
    assert job_ids == {"collections_sync", "cleaner", "curator", "digest"}

    # Flask /health (no version disclosure), /overseerr auth + proxy block + MediaAvailable broadcast + payload limit
    flask_app = create_app(config=cfg, kernel=kernel, testing=False)
    client = flask_app.test_client()

    health_json = client.get("/health").get_json()
    assert health_json == {"status": "ok"}
    assert client.post("/overseerr", data=b"x" * (1024 * 1024 + 64), content_type="application/json").status_code == 413
    assert client.post("/overseerr", json={"notification_type": "TEST"}).status_code == 403
    assert client.post(
        "/overseerr",
        json={"notification_type": "TEST"},
        headers={"Authorization": "Bearer topsecret", "X-Forwarded-For": "203.0.113.10"},
    ).status_code == 403
    assert client.post(
        "/overseerr",
        json={"notification_type": "MEDIA_AVAILABLE", "subject": "Dune: Part Two (2024)"},
        headers={"Authorization": "Bearer topsecret"},
    ).status_code == 200
    assert "Dune: Part Two (2024)" in tg.sent[-1][1].text

    # CLI `run-job` subcommand (plus dynamic plugin job + channel blueprint + core-only db.py)
    cfg_path = tmp_path / "cli_config.yaml"
    cfg_path.write_text("plugins:\n  cleaner:\n    enabled: false\n", encoding="utf-8")
    assert main(["run-job", "cleaner", "--config", str(cfg_path)]) == 0
    assert main(["run-job", "nonexistent_job", "--config", str(cfg_path)]) == 2

    # Seam 2: db.CORE_SCHEMA_SQL only defines core tables, while plugins register their own schemas
    from projectionist.db import CORE_SCHEMA_SQL
    assert "flagged_movies" not in CORE_SCHEMA_SQL
    assert "curator_state" not in CORE_SCHEMA_SQL

    # Seam 1 & Seam 3: Custom webhook channel mounts blueprint automatically & custom plugin job runs via CLI
    from flask import Blueprint

    class WebhookTestChannel:
        name = "slack"
        is_configured = True

        def send(self, address: str, message: OutgoingMessage) -> str:
            return "ok"

        def start(self, k) -> None:
            pass

        def stop(self) -> None:
            pass

        def create_blueprint(self, k, testing_getter=None):
            bp = Blueprint("slack_test", __name__)

            @bp.route("/slack/events", methods=["POST"])
            def _events():
                return "slack-ok", 200

            return bp

    ran_custom: list[bool] = []
    custom_kernel = build_kernel(config=cfg, plex=plex, channels=[WebhookTestChannel()])
    custom_kernel.register_job("my_plugin_job", lambda: ran_custom.append(True), cron="0 1 * * *")
    assert custom_kernel.run_cli_job("my_plugin_job") == 0
    assert ran_custom == [True]

    custom_client = create_app(config=cfg, kernel=custom_kernel).test_client()
    assert custom_client.post("/slack/events").status_code == 200
