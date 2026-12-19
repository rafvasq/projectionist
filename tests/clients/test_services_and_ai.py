"""Unit tests for clients/overseerr.py, clients/radarr.py, clients/sonarr.py, clients/ai.py, config.py, and db.py."""

from __future__ import annotations

import json
from datetime import date
from unittest.mock import MagicMock, patch

import pytest
import requests

from projectionist.clients.ai import (
    AIParseError,
    AISession,
    MIN_ROW_KEYS,
    curate_row,
    read_movie,
    resolve_ai_settings,
    setup_ai_env,
)
from projectionist.clients.overseerr import OverseerrService, validate_overseerr_secret
from projectionist.clients.radarr import RadarrService
from projectionist.clients.sonarr import SonarrService
from projectionist.config import load_config, validate_config
from projectionist.db import Database
from tests.scripted_backend import scripted_session


# ==============================================================================
# Config & SQLite Database Tests
# ==============================================================================

def test_config_loads_sections_and_env_overrides(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "plex:\n  url: http://yaml-plex:32400\nusers:\n  - id: telegram:111\n    role: admin\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PLEX_TOKEN", "env_plex_tok")
    monkeypatch.setenv("PLEX_TV_LIBRARY", "Anime & Shows")
    monkeypatch.setenv("SONARR_URL", "http://sonarr:8989")
    monkeypatch.setenv("SONARR_API_KEY", "sonarr_sec")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tg_tok_123")
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "dc_tok_456")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "tw_tok_789")
    monkeypatch.setenv("OVERSEERR_WEBHOOK_SECRET", "wh_sec")

    cfg = load_config(cfg_file)
    assert cfg["plex"]["url"] == "http://yaml-plex:32400"
    assert cfg["plex"]["token"] == "env_plex_tok"
    assert cfg["plex"]["tv_library"] == "Anime & Shows"
    assert cfg["sonarr"]["url"] == "http://sonarr:8989"
    assert cfg["sonarr"]["api_key"] == "sonarr_sec"
    assert cfg["channels"]["telegram"]["bot_token"] == "tg_tok_123"
    assert cfg["channels"]["discord"]["bot_token"] == "dc_tok_456"
    assert cfg["channels"]["whatsapp"]["twilio_auth_token"] == "tw_tok_789"
    assert cfg["overseerr"]["webhook_secret"] == "wh_sec"
    assert cfg["users"] == [{"id": "telegram:111", "role": "admin"}]

    # Broken YAML raises ValueError instead of silently loading empty defaults
    bad_yaml = tmp_path / "broken.yaml"
    bad_yaml.write_text("plex:\n  url: [unterminated\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid YAML syntax"):
        load_config(bad_yaml)

    # validate_config surfaces misplaced keys, missing users, and invalid roles
    warns = validate_config({"cleaner": {"enabled": True}, "twilio": {}, "users": []})
    assert any("plugins:" in w for w in warns)
    assert any("channels:" in w for w in warns)
    assert any("No authorized users" in w for w in warns)

    clean_warns = validate_config(
        {
            "plex": {"url": "http://plex:32400", "token": "tok"},
            "channels": {"telegram": {"enabled": True, "bot_token": "123:ABC"}},
            "users": [{"id": "telegram:111", "role": "admin"}],
        }
    )
    assert clean_warns == []


def test_sqlite_db_wal_and_foreign_keys(tmp_path):
    db = Database(tmp_path / "wal.db")
    with db.connect() as conn:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        fk = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        assert mode.lower() == "wal"
        assert fk == 1
        conn.execute(
            "INSERT INTO tracked_collections (title, sender, created_at, protect, promote) VALUES (?, ?, ?, 1, 1)",
            ("Noir", "telegram:1", "2026-01-01T00:00:00Z"),
        )
        conn.execute(
            "INSERT INTO tracked_collection_items (collection_title, tmdb_id, title, media_type, status) VALUES (?, ?, ?, 'movie', 'pending')",
            ("Noir", "10", "Heat"),
        )
        conn.execute("DELETE FROM tracked_collections WHERE title = 'Noir'")
        rem = conn.execute("SELECT COUNT(*) FROM tracked_collection_items").fetchone()[0]
        assert rem == 0


# ==============================================================================
# OverseerrService & Webhook Secret Tests
# ==============================================================================

def test_overseerr_secret_validation():
    assert validate_overseerr_secret("my-secret", "my-secret") is True
    assert validate_overseerr_secret("Bearer my-secret", "my-secret") is True
    assert validate_overseerr_secret("wrong", "my-secret") is False
    assert validate_overseerr_secret("", "my-secret") is False
    assert validate_overseerr_secret("my-secret", None) is False


@patch("requests.get")
def test_overseerr_search_percent_encoding_and_retries(mock_get):
    svc = OverseerrService("http://fake-host:5055/", "secret", timeout=8.0)
    assert svc.url == "http://fake-host:5055"
    assert svc.is_configured is True
    assert OverseerrService("", "").is_configured is False
    assert svc.search("") == []

    ok = MagicMock(status_code=200)
    ok.json.return_value = {
        "results": [
            {"id": 1, "mediaType": "movie", "title": "Spider-Man: Across"},
            {"id": 2, "mediaType": "person", "name": "Actor"},
            {"id": 3, "mediaType": "tv", "name": "Dark"},
        ]
    }
    mock_get.side_effect = [requests.Timeout("stalled"), ok]
    res = svc.search("Spider Man")
    assert res == [
        {"id": 1, "mediaType": "movie", "title": "Spider-Man: Across"},
        {"id": 3, "mediaType": "tv", "name": "Dark"},
    ]
    assert mock_get.call_args.kwargs["params"] == "query=Spider%20Man"


def test_overseerr_find_best_match():
    results = [
        {"mediaType": "tv", "id": 16118, "name": "Salem's Lot", "firstAirDate": "1979-11-17"},
        {"mediaType": "movie", "id": 100, "title": "Festival Film", "releaseDate": "2022-09-01"},
        {"mediaType": "movie", "id": 839, "title": "Duel", "releaseDate": "1971-12-25"},
    ]
    svc = OverseerrService("http://fake-host:5055", "secret")
    assert svc.find_best_match("Duel", 1971, media_list=results)[1]["id"] == 839
    assert svc.find_best_match("Festival Film", 2023, media_list=results)[1]["id"] == 100
    assert svc.find_best_match("Festival Film", 2020, media_list=results) == (None, None)
    assert svc.find_best_match("Salem's Lot", "1979", media_list=results, allow_tv=False) == (None, None)
    assert svc.find_best_match("Salem's Lot", "1979", media_list=results, allow_tv=True)[1]["id"] == 16118


@patch("requests.post")
@patch("requests.get")
def test_overseerr_details_and_request_media(mock_get, mock_post):
    svc = OverseerrService("http://fake-host:5055", "secret")
    mock_get.return_value = MagicMock(status_code=200, json=lambda: {"id": 123, "seasons": [{"seasonNumber": 1}]})
    assert svc.get_media_details("tv", 123)["id"] == 123
    assert svc.get_media_details("anime", 123) == {}

    mock_post.return_value = MagicMock(status_code=201)
    assert svc.request_media("movie", 603) is True
    assert svc.request_media("tv", "1399", seasons=[1, 2], is_4k=True) is True
    assert svc.request_media("movie", "bad_id") is False


def test_overseerr_clear_requests():
    deleted: list[int] = []

    class Resp:
        def __init__(self, status=200, body=None):
            self.status_code, self._body = status, body or {}

        def json(self):
            return self._body

    def fake_req(method, url, **kwargs):
        path = url.split("/api/v1", 1)[1]
        if path == "/movie/99":
            return Resp(500)
        if method == "GET" and path.startswith("/movie/"):
            tmdb = int(path.rsplit("/", 1)[1])
            reqs = {1: [10, 11], 2: [12]}.get(tmdb, [])
            return Resp(200, {"mediaInfo": {"requests": [{"id": i} for i in reqs]}})
        if method == "GET" and path.startswith("/tv/"):
            tmdb = int(path.rsplit("/", 1)[1])
            reqs = {95396: [55]}.get(tmdb, [])
            return Resp(200, {"mediaInfo": {"requests": [{"id": i} for i in reqs]}})
        if method == "DELETE" and path == "/request/12":
            return Resp(500)
        if method == "DELETE" and path.startswith("/request/"):
            deleted.append(int(path.rsplit("/", 1)[1]))
            return Resp(204)
        raise AssertionError(f"unexpected {method} {path}")

    with patch("projectionist.clients.overseerr.requests.request", side_effect=fake_req):
        svc = OverseerrService("http://seerr:5055", "key")
        assert svc.clear_requests({1: "Heat", 3: "Alien"}) == []
        assert deleted == [10, 11]
        assert svc.clear_requests({95396: "Severance"}, media_type="tv") == []
        assert deleted == [10, 11, 55]
        assert svc.clear_requests({2: "Ronin"}) == ["Ronin: request 12 not deleted"]
        assert svc.clear_requests({99: "Broken"}) == ["Broken: could not read its requests"]


# ==============================================================================
# RadarrService Tests
# ==============================================================================

@patch("requests.delete")
@patch("requests.get")
def test_radarr_lookup_delete_and_lists(mock_get, mock_delete):
    svc = RadarrService("http://radarr:7878/", "key")
    assert svc.is_configured is True
    assert RadarrService().get_queue() is None

    mock_get.return_value = MagicMock(status_code=200, json=lambda: [{"id": 99, "title": "Heat"}], text="")
    assert svc.get_movie_by_tmdb_id(123)["id"] == 99

    mock_delete.return_value = MagicMock(status_code=200, text="")
    assert svc.delete_movie(99) is True
    assert svc.delete_movie("bad") is False

    mock_get.return_value = MagicMock(
        status_code=200,
        json=lambda: {"records": [{"movieId": 1}, "junk"], "totalRecords": 3},
        text="",
    )
    records, total = svc.get_queue()  # type: ignore[misc]
    assert records == [{"movieId": 1}] and total == 3

    mock_get.return_value = MagicMock(
        status_code=200,
        json=lambda: {"records": [{"id": 2}], "totalRecords": 1},
        text="",
    )
    assert svc.get_missing() == ([{"id": 2}], 1)


@patch("requests.delete")
@patch("requests.get")
def test_sonarr_lookup_delete_and_lists(mock_get, mock_delete):
    svc = SonarrService.from_config({"sonarr": {"url": "http://sonarr:8989/", "api_key": "skey"}})
    assert svc.url == "http://sonarr:8989"
    assert svc.is_configured is True
    assert SonarrService().get_queue() is None
    assert SonarrService().find_series(tvdb_id=1) is None

    series_data = [
        {"id": 10, "title": "Severance", "year": 2022, "tvdbId": 371980, "tmdbId": 95396},
        {"id": 20, "title": "The Bear", "year": 2022, "tvdbId": 403294},
    ]
    mock_get.return_value = MagicMock(status_code=200, json=lambda: series_data, text="")
    assert svc.find_series(tvdb_id=371980)["id"] == 10  # type: ignore[index]
    assert svc.find_series(tmdb_id=95396)["id"] == 10  # type: ignore[index]
    assert svc.find_series(title="the bear", year=2022)["id"] == 20  # type: ignore[index]
    assert svc.find_series(title="the bear", year=2019) is None

    mock_delete.return_value = MagicMock(status_code=200, text="")
    assert svc.delete_series(10, delete_files=True) is True
    assert svc.delete_series("bad") is False

    mock_get.return_value = MagicMock(
        status_code=200,
        json=lambda: {"records": [{"seriesId": 10}, "junk"], "totalRecords": 2},
        text="",
    )
    assert svc.get_queue() == ([{"seriesId": 10}], 2)

    mock_get.return_value = MagicMock(
        status_code=200,
        json=lambda: {"records": [{"id": 5, "seriesId": 10}], "totalRecords": 1},
        text="",
    )
    assert svc.get_missing() == ([{"id": 5, "seriesId": 10}], 1)


# ==============================================================================
# AI Hardening & Provider REST Tests
# ==============================================================================

LIBRARY = set(range(1, 31))


def _row_json(keys, name="Midnight Reels"):
    return json.dumps({"name": name, "keys": keys})


def _intent_json(title, year=None):
    return json.dumps({"title": title, "year": year})


def test_ai_curate_row_and_read_movie_offline(monkeypatch):
    assert MIN_ROW_KEYS == 10
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert setup_ai_env({"ai": {"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "k"}}) == "gemini/gemini-2.5-flash"
    import os
    assert "GEMINI_API_KEY" not in os.environ
    assert resolve_ai_settings({"ai": {"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "k"}}) == (
        "gemini/gemini-2.5-flash",
        "k",
        None,
    )
    assert resolve_ai_settings({"ai": {"provider": "ollama", "base_url": "http://ollama:11434/"}}) == (
        "ollama/llama3",
        None,
        "http://ollama:11434",
    )
    with pytest.raises(ValueError, match="Unknown AI provider"):
        setup_ai_env({"ai": {"provider": "bad"}})

    session, backend = scripted_session(_row_json([1, 2, 3]), _row_json(list(range(1, 13))))
    res = curate_row(m=session, movies_json="[]", exclude_themes_str="", valid_keys=LIBRARY)
    assert res.keys == list(range(1, 13)) and backend.idx == 2

    twelve_with_unknown = _row_json(list(range(1, 11)) + [98, 99])
    session2, _ = scripted_session(*[twelve_with_unknown] * 3)
    assert curate_row(m=session2, movies_json="[]", exclude_themes_str="", valid_keys=LIBRARY).keys == list(range(1, 11))

    session3, _ = scripted_session(*[_row_json(list(range(1, 8)) + [99])] * 3)
    with pytest.raises(ValueError, match="only 7"):
        curate_row(m=session3, movies_json="[]", exclude_themes_str="", valid_keys=LIBRARY)

    bad_session, b_bad = scripted_session("not json", _row_json(list(range(1, 13))))
    with pytest.raises(AIParseError):
        curate_row(m=bad_session, movies_json="[]", exclude_themes_str="", valid_keys=LIBRARY)
    assert b_bad.idx == 1

    s_good, b_good = scripted_session(_intent_json("Edward Scissorhands", 1990))
    assert read_movie(m=s_good, text="scissorhands").year == 1990 and b_good.idx == 1

    s_future, _ = scripted_session(_intent_json("Upcoming", date.today().year + 2))
    assert read_movie(m=s_future, text="upcoming").year == date.today().year + 2

    s_bad_yr, b_bad_yr = scripted_session(_intent_json("Heat", 3024), _intent_json("Heat", 3024))
    out = read_movie(m=s_bad_yr, text="heat")
    assert (out.title, out.year) == ("Heat", None) and b_bad_yr.idx == 2

    s_empty, _ = scripted_session(_intent_json("  ", 1990), _intent_json("", 1990))
    with pytest.raises(ValueError):
        read_movie(m=s_empty, text="blank")


@patch("projectionist.clients.ai.requests.post")
def test_ai_session_gemini_and_ollama_rest_calls(mock_post, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    mock_post.return_value = MagicMock(
        status_code=200,
        json=lambda: {"candidates": [{"content": {"parts": [{"text": '{"title": "Heat", "year": 1995}'}]}}]},
    )
    gem_out = read_movie(AISession("gemini/gemini-3.5-flash-lite", api_key="direct_key"), "Heat 95")
    assert (gem_out.title, gem_out.year) == ("Heat", 1995)
    assert mock_post.call_args.kwargs["headers"]["x-goog-api-key"] == "direct_key"

    monkeypatch.delenv("OLLAMA_API_BASE", raising=False)
    mock_post.return_value = MagicMock(
        status_code=200,
        json=lambda: {"message": {"content": '{"title": "Ronin", "year": 1998}'}},
    )
    ol_out = read_movie(AISession("ollama/llama3", base_url="http://ollama:11434"), "Ronin")
    assert (ol_out.title, ol_out.year) == ("Ronin", 1998)
    assert mock_post.call_args.args[0] == "http://ollama:11434/api/chat"
