"""Unit tests for Core slash commands (/keep, /unkeep, /drop, /recent, /downloads, /monitored, /collections, /status, /help)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from projectionist.channels.base import OutboundDispatcher
from projectionist.core.commands import (
    WAITING_KEEP_CHOICE,
    CommandContext,
    apply_drop,
    apply_keep_change,
    find_movies,
    parse_command,
    split_title_year,
)
from projectionist.core.engine import Kernel
from projectionist.core.models import IncomingMessage, OutgoingMessage
from tests.conftest import make_movie, make_show


class MemoryChannel:
    name = "telegram"
    is_configured = True

    def __init__(self) -> None:
        self.sent: list[tuple[str, OutgoingMessage]] = []

    def send(self, address: str, message: OutgoingMessage) -> str:
        self.sent.append((address, message))
        return f"msg-{len(self.sent)}"

    def start(self, kernel: Kernel) -> None:
        pass

    def stop(self) -> None:
        pass


def sync_spawn(fn, *args, **kwargs):
    fn(*args, **kwargs)


def make_kernel(plex=None, radarr=None, sonarr=None, overseerr=None, config=None):
    ch = MemoryChannel()
    disp = OutboundDispatcher([ch])
    cfg = config or {"users": [{"id": "telegram:1", "role": "admin"}]}
    kernel = Kernel(
        config=cfg,
        plex=plex,
        radarr=radarr,
        sonarr=sonarr,
        overseerr=overseerr,
        dispatcher=disp,
        spawn=sync_spawn,
    )
    return kernel, ch


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Heat 1995", None),
        ("Keep the Lights On", None),
        ("/status", ("status", "")),
        ("/status@MyPlexBot", ("status", "")),
        ("  /KEEP   Heat 1995  ", ("keep", "Heat 1995")),
        ("/keep@ProjectionistBot Blade Runner 2049", ("keep", "Blade Runner 2049")),
    ],
)
def test_parse_command_and_bot_mention_stripping(text, expected):
    assert parse_command(text) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Heat 1995", ("Heat", 1995)),
        ("Heat (1995)", ("Heat", 1995)),
        ("Blade Runner 2049 2017", ("Blade Runner 2049", 2017)),
        ("2001", ("2001", None)),
    ],
)
def test_split_title_year(text, expected):
    assert split_title_year(text) == expected


def test_find_movies_exact_words_fuzzy_and_numeric_title():
    lib = [
        make_movie(ratingKey=1, title="Heat", year=1995),
        make_movie(ratingKey=2, title="Heat", year=1986),
        make_movie(ratingKey=3, title="The Big Lebowski", year=1998),
        make_movie(ratingKey=4, title="Blade Runner 2049", year=2017),
    ]
    found, exact = find_movies(lib, "Heat")
    assert [m.ratingKey for m in found] == [2, 1] and exact is True

    found_yr, exact_yr = find_movies(lib, "Heat 1995")
    assert [m.ratingKey for m in found_yr] == [1] and exact_yr is True

    found_article, exact_art = find_movies(lib, "Big Lebowski")
    assert [m.ratingKey for m in found_article] == [3] and exact_art is True

    found_typo, exact_typo = find_movies(lib, "Big Lebowsk")
    assert [m.ratingKey for m in found_typo] == [3] and exact_typo is False

    # Numeric title 'Blade Runner 2049' falls back cleanly without fuzzy false-positives
    found_num, exact_num = find_movies(lib, "Blade Runner 2049")
    assert [m.ratingKey for m in found_num] == [4] and exact_num is True


def test_keep_and_unkeep_exact_ambiguous_and_protect_hook():
    plex = MagicMock()
    plex.fetch_movies.return_value = [
        make_movie(ratingKey=10, title="Heat", year=1995),
        make_movie(ratingKey=11, title="Heat", year=1986),
        make_movie(ratingKey=12, title="Alien", year=1979, labels=["Keep", "Keep Forever"]),
    ]
    plex.add_label.return_value = 1
    plex.remove_label.return_value = 1

    kernel, ch = make_kernel(plex=plex)
    rescued_keys: list[int] = []
    kernel.register_protect_hook(lambda rk: (rescued_keys.append(rk) or True))

    # Exact single match with year -> tags immediately and triggers protect hook
    kernel.handle_message(IncomingMessage("telegram:1", "/keep Heat 1995"))
    assert "🔒 *Heat (1995)* is now tagged Keep Forever. It's off the deletion queue." in ch.sent[-1][1].text
    assert rescued_keys == [10]

    # Ambiguous match -> returns structured choices + stores WAITING_KEEP_CHOICE
    kernel.handle_message(IncomingMessage("telegram:1", "/keep Heat"))
    prompt = ch.sent[-1][1]
    assert "Which one should I keep?" in prompt.text
    assert [c.label for c in prompt.choices] == ["Heat (1986)", "Heat (1995)"]
    assert prompt.include_cancel is True
    assert kernel.dialogs.get("telegram:1").status == WAITING_KEEP_CHOICE  # type: ignore[union-attr]

    # Confirm choice via button tap
    kernel.handle_message(IncomingMessage("telegram:1", "2", is_button=True))
    assert "🔒 *Heat (1995)* is now tagged Keep Forever." in ch.sent[-1][1].text
    assert kernel.dialogs.get("telegram:1") is None

    # /unkeep removes all protection labels
    kernel.handle_message(IncomingMessage("telegram:1", "/unkeep Alien"))
    assert "🔓 *Alien (1979)* is no longer tagged Keep Forever." in ch.sent[-1][1].text
    assert plex.remove_label.call_count == 2


def test_drop_collection_confirmation_and_execution():
    plex = MagicMock()
    plex.list_collections.return_value = ["Leaving Soon", "Girl Bands"]
    plex.collection_keys.return_value = [1, 2]
    plex.delete_collection.return_value = True
    plex.remove_label.return_value = 2

    kernel, ch = make_kernel(plex=plex)
    kernel.tracker.save_collection(  # type: ignore[union-attr]
        "Girl Bands",
        "telegram:1",
        {"100": {"title": "Ladies and Gentlemen", "status": "pending", "mediaType": "movie"}},
    )

    # Leaving Soon is refused
    kernel.handle_message(IncomingMessage("telegram:1", "/drop Leaving Soon"))
    assert "No collection matching" in ch.sent[-1][1].text

    # Valid collection prompts with pending note and 2 choices
    kernel.handle_message(IncomingMessage("telegram:1", "/drop girl bands"))
    out = ch.sent[-1][1]
    assert "Drop the collection *Girl Bands* (2 films)?" in out.text
    assert "1 not downloaded yet" in out.text
    assert len(out.choices) == 2

    # Pick option 2 (delete + unprotect)
    kernel.handle_message(IncomingMessage("telegram:1", "2"))
    assert "🗑️ Deleted *Girl Bands*. Keep Forever removed from 2 films." in ch.sent[-1][1].text
    assert kernel.tracker.list_tracked() == {}  # type: ignore[union-attr]


def test_recent_downloads_monitored_collections_status_and_help():
    now = datetime.now(timezone.utc)
    plex = MagicMock()
    plex.fetch_movies.return_value = [
        make_movie(ratingKey=1, title="Anora", year=2024, added_at=now - timedelta(days=2)),
        make_movie(ratingKey=2, title="Old", year=1999, added_at=now - timedelta(days=40)),
    ]

    radarr = MagicMock(is_configured=True)
    radarr.get_queue.return_value = (
        [{"movieId": 5, "movie": {"title": "Dune", "year": 2021}, "size": 100, "sizeleft": 50, "status": "downloading", "timeleft": "00:15:00"}],
        1,
    )
    radarr.get_missing.return_value = (
        [
            {"id": 5, "title": "Dune", "year": 2021, "isAvailable": True},
            {"id": 6, "title": "Nosferatu", "year": 2024, "isAvailable": False, "added": "2026-10-01"},
        ],
        2,
    )
    overseerr = MagicMock(is_configured=True)
    overseerr.is_reachable.return_value = True

    kernel, ch = make_kernel(plex=plex, radarr=radarr, overseerr=overseerr)
    ctx = CommandContext(sender="telegram:1", kernel=kernel)

    assert "Anora (2024)" in kernel.commands.dispatch("/recent 7", ctx).text  # type: ignore[union-attr]
    assert "Usage: /recent" in kernel.commands.dispatch("/recent 999", ctx).text  # type: ignore[union-attr]

    dl_text = kernel.commands.dispatch("/downloads", ctx).text  # type: ignore[union-attr]
    assert "Dune (2021) - 50% · ~15m left" in dl_text

    mon_text = kernel.commands.dispatch("/monitored", ctx).text  # type: ignore[union-attr]
    assert "Nosferatu (2024) - not released yet" in mon_text
    assert "Dune" not in mon_text

    status_text = kernel.commands.dispatch("/status", ctx).text  # type: ignore[union-attr]
    assert "✅ Plex: 2 movies" in status_text
    assert "✅ Radarr: up" in status_text
    assert "✅ Overseerr: up" in status_text
    assert "Cleaner" not in status_text

    help_text = kernel.commands.dispatch("/help", ctx).text  # type: ignore[union-attr]
    assert "/keep <title> [year]" in help_text
    assert "/leaving" not in help_text


def test_command_edge_cases_errors_caps_and_formatting():
    # 1. Missing Plex / usage errors / capped choices / command-word titles
    k_no_plex, _ = make_kernel(plex=None, radarr=None, overseerr=None)
    ctx_none = CommandContext(sender="telegram:1", kernel=k_no_plex)
    assert "Usage: /keep" in k_no_plex.commands.dispatch("/keep", ctx_none).text  # type: ignore[union-attr]
    assert "Plex isn't available" in k_no_plex.commands.dispatch("/keep Heat", ctx_none).text  # type: ignore[union-attr]
    assert "Neither Radarr nor Sonarr is configured" in k_no_plex.commands.dispatch("/downloads", ctx_none).text  # type: ignore[union-attr]
    assert "Neither Radarr nor Sonarr is configured" in k_no_plex.commands.dispatch("/monitored", ctx_none).text  # type: ignore[union-attr]
    assert "Unknown command /bogus" in k_no_plex.commands.dispatch("/bogus", ctx_none).text  # type: ignore[union-attr]

    plex = MagicMock()
    # 7 fuzzy matches -> capped at MAX_CHOICES (5) with overflow notice
    plex.fetch_movies.return_value = [make_movie(ratingKey=i, title=f"Star Trek {i}", year=2000 + i) for i in range(1, 8)] + [
        make_movie(ratingKey=99, title="Keep the Lights On", year=2012)
    ]
    plex.add_label.return_value = 1

    kernel, _ = make_kernel(plex=plex)
    ctx = CommandContext(sender="telegram:1", kernel=kernel)

    res_cap = kernel.commands.dispatch("/keep Star Trek", ctx)
    assert res_cap is not None
    assert len(res_cap.choices) == 5
    assert "Showing top 5 of 7" in res_cap.text

    # Argument starting with a command word works cleanly
    res_word = kernel.commands.dispatch("/keep Keep the Lights On", ctx)
    assert res_word is not None and "🔒 *Keep the Lights On (2012)*" in res_word.text

    # /unkeep on untagged movie reports politely
    res_untagged = kernel.commands.dispatch("/unkeep Keep the Lights On", ctx)
    assert res_untagged is not None and "isn't tagged Keep Forever" in res_untagged.text

    # /drop with multiple matching collections lists them without modifying state
    plex.list_collections.return_value = ["Sci-Fi Gems", "Sci-Fi Classics"]
    res_ambig_drop = kernel.commands.dispatch("/drop Sci-Fi", ctx)
    assert res_ambig_drop is not None and "Several collections match" in res_ambig_drop.text

    # Multi-day ETA and warning icon in /downloads
    radarr = MagicMock(is_configured=True)
    radarr.get_queue.return_value = (
        [
            {
                "movieId": 1,
                "movie": {"title": "Stalled Film", "year": 2020},
                "size": 200,
                "sizeleft": 150,
                "status": "paused",
                "timeleft": "1.02:30:00",
                "trackedDownloadStatus": "warning",
            }
        ],
        1,
    )
    k_rad, _ = make_kernel(plex=plex, radarr=radarr)
    dl_out = k_rad.commands.dispatch("/downloads", CommandContext(sender="telegram:1", kernel=k_rad))
    assert dl_out is not None
    assert "⚠️ Stalled Film (2020) - 25% · paused · ~26h 30m left" in dl_out.text


def test_tv_show_and_sonarr_commands():
    now = datetime.now(timezone.utc)
    m_recent = make_movie(ratingKey=1, title="Anora", year=2024, added_at=now - timedelta(days=1))
    s_recent = make_show(ratingKey=201, title="Severance", year=2022, added_at=now - timedelta(hours=6), library_name="TV Shows")
    s_kept = make_show(ratingKey=202, title="The Bear", year=2022, labels=["Keep Forever"], library_name="TV Shows")

    plex = MagicMock()
    plex.has_tv_library.return_value = True
    plex.fetch_movies.return_value = [m_recent]
    plex.fetch_shows.return_value = [s_recent, s_kept]
    plex.add_label.return_value = 1
    plex.remove_label.return_value = 1

    radarr = MagicMock(is_configured=True)
    radarr.get_queue.return_value = ([], 0)
    radarr.get_missing.return_value = ([], 0)

    sonarr = MagicMock(is_configured=True)
    sonarr.get_queue.return_value = (
        [
            {
                "seriesId": 10,
                "episodeId": 101,
                "series": {"title": "Severance", "year": 2022},
                "episode": {"seasonNumber": 2, "episodeNumber": 3, "title": "Who Is Alive?"},
                "size": 1000,
                "sizeleft": 400,
                "status": "downloading",
                "timeleft": "00:08:00",
                "trackedDownloadStatus": "ok",
            }
        ],
        1,
    )
    sonarr.get_missing.return_value = (
        [
            # Episode 101 is already downloading -> suppressed from /monitored
            {
                "id": 101,
                "seriesId": 10,
                "series": {"title": "Severance", "year": 2022},
                "seasonNumber": 2,
                "episodeNumber": 3,
                "airDateUtc": "2025-01-31T00:00:00Z",
            },
            # Two missing episodes of The Bear -> collapsed into 1 line with count
            {
                "id": 201,
                "seriesId": 20,
                "series": {"title": "The Bear", "year": 2022},
                "seasonNumber": 3,
                "episodeNumber": 1,
                "airDateUtc": "2024-06-27T00:00:00Z",
            },
            {
                "id": 202,
                "seriesId": 20,
                "series": {"title": "The Bear", "year": 2022},
                "seasonNumber": 3,
                "episodeNumber": 2,
                "airDateUtc": "2024-06-27T00:00:00Z",
            },
            # Unaired future episode
            {
                "id": 301,
                "seriesId": 30,
                "series": {"title": "Stranger Things", "year": 2016},
                "seasonNumber": 5,
                "episodeNumber": 1,
                "airDateUtc": "2099-11-01T00:00:00Z",
            },
        ],
        4,
    )

    kernel, _ = make_kernel(plex=plex, radarr=radarr, sonarr=sonarr)
    ctx = CommandContext(sender="telegram:1", kernel=kernel)

    # /downloads includes Sonarr S02E03 episode
    dl_text = kernel.commands.dispatch("/downloads", ctx).text  # type: ignore[union-attr]
    assert "📺 Severance S02E03 - 60% · ~8m left" in dl_text

    # /monitored suppresses downloading ep, collapses The Bear (2 episodes missing), marks future ep
    mon_text = kernel.commands.dispatch("/monitored", ctx).text  # type: ignore[union-attr]
    assert "Severance" not in mon_text
    assert "📺 The Bear (2022) - 2 episodes missing" in mon_text
    assert "📺 Stranger Things (2016) S05E01 - not aired yet" in mon_text

    # /recent includes both movies and TV shows with 📺 badge
    rec_text = kernel.commands.dispatch("/recent", ctx).text  # type: ignore[union-attr]
    assert "📺 Severance (2022)" in rec_text
    assert "Anora (2024)" in rec_text

    # /keep and /unkeep target the TV Shows library section
    keep_out = kernel.commands.dispatch("/keep Severance", ctx)
    assert keep_out is not None and "🔒 *Severance (2022)*" in keep_out.text
    plex.add_label.assert_called_once_with([201], "Keep Forever", library_name="TV Shows")

    unkeep_out = kernel.commands.dispatch("/unkeep The Bear", ctx)
    assert unkeep_out is not None and "🔓 *The Bear (2022)*" in unkeep_out.text
    plex.remove_label.assert_called_once_with([202], "Keep Forever", library_name="TV Shows")

    # /status reports movies + shows + Sonarr health
    st_text = kernel.commands.dispatch("/status", ctx).text  # type: ignore[union-attr]
    assert "✅ Plex: 1 movies, 2 shows" in st_text
    assert "✅ Sonarr: up" in st_text
