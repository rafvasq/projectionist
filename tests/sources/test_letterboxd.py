"""Unit and protocol tests for `sources/` (`LetterboxdSource` and custom `Source` extensibility)."""

from __future__ import annotations

from typing import Optional
from unittest.mock import MagicMock, patch

import pytest

from projectionist.channels.base import OutboundDispatcher
from projectionist.core.collections import WAITING_LB_COLLECTION
from projectionist.core.engine import Kernel
from projectionist.core.models import IncomingMessage, OutgoingMessage
from projectionist.sources import (
    LetterboxdSource,
    ListPermissionError,
    ResolvedSource,
    Source,
    SourceItem,
    SourceList,
    extract_letterboxd_film_metadata,
    fetch_letterboxd_html,
    scrape_letterboxd_list,
)


@patch("time.sleep", return_value=None)
@patch("requests.post")
@patch("requests.Session.get")
def test_letterboxd_html_flaresolverr_and_source_protocol(mock_get, mock_post, _sleep):
    src = LetterboxdSource()
    assert isinstance(src, Source)
    assert src.match("check out https://boxd.it/abc12 please") == "https://boxd.it/abc12"
    assert src.match("just plain text") is None

    mock_get.return_value = MagicMock(status_code=403)
    mock_post.return_value = MagicMock(
        status_code=200,
        json=lambda: {"solution": {"response": "<html>ok</html>", "url": "https://letterboxd.com/r"}},
    )
    html, resolved = fetch_letterboxd_html("https://letterboxd.com/test")
    assert html == "<html>ok</html>" and resolved.endswith("/r")

    page1 = """<html><head><meta property="og:title" content="90s Thrillers • Letterboxd"/></head>
    <body><div class="react-component" data-component-class="LazyPoster" data-item-name="Se7en (1995)"></div>
    <a class="next" href="/u/list/90s/page/2/">Next</a></body></html>"""
    page2 = """<html><body><div class="react-component" data-component-class="LazyPoster" data-item-name="Fargo (1996)"></div></body></html>"""

    with patch(
        "projectionist.sources.letterboxd.fetch_letterboxd_html",
        side_effect=lambda u, session=None: (page2 if "page/2" in u else page1, u),
    ):
        title, films = scrape_letterboxd_list("https://letterboxd.com/u/list/90s/")
        assert title == "90s Thrillers"
        assert films == ["Se7en (1995)", "Fargo (1996)"]

    # Off-domain / non-HTTPS pagination links are ignored
    evil_page = """<html><head><meta property="og:title" content="Trap • Letterboxd"/></head>
    <body><div class="react-component" data-component-class="LazyPoster" data-item-name="Heat (1995)"></div>
    <a class="next" href="http://127.0.0.1:8080/internal">Next</a></body></html>"""
    seen_pagination: list[str] = []

    def _track_fetch(u: str, session=None):
        seen_pagination.append(u)
        return evil_page, u

    with patch("projectionist.sources.letterboxd.fetch_letterboxd_html", side_effect=_track_fetch):
        title, films = scrape_letterboxd_list("https://letterboxd.com/u/list/trap/")
        assert title == "Trap"
        assert films == ["Heat (1995)"]
        assert seen_pagination == ["https://letterboxd.com/u/list/trap/"]

    with patch(
        "projectionist.sources.letterboxd.fetch_letterboxd_html",
        side_effect=lambda u, session=None: (page2 if "page/2" in u else page1, u),
    ):

        resolved_list = src.resolve("https://letterboxd.com/u/list/90s/", allow_lists=True)
        assert isinstance(resolved_list, SourceList)
        assert resolved_list.title == "90s Thrillers"
        assert resolved_list.items == ["Se7en (1995)", "Fargo (1996)"]

        with pytest.raises(ListPermissionError):
            src.resolve("https://letterboxd.com/u/list/90s/", allow_lists=False)

    film_html = (
        '<html><head><meta property="og:type" content="video.movie"/>'
        '<meta property="og:title" content="Fight Club • Letterboxd"/></head>'
        '<body data-tmdb-id="550"></body></html>'
    )
    assert extract_letterboxd_film_metadata(film_html) == (550, "Fight Club")

    with patch(
        "projectionist.sources.letterboxd.fetch_letterboxd_html",
        return_value=(film_html, "https://letterboxd.com/film/fight-club/"),
    ):
        resolved_item = src.resolve("https://boxd.it/fight", allow_lists=False)
        assert resolved_item == SourceItem(title="Fight Club", tmdb_id=550, media_type="movie")


def test_custom_source_plugs_into_kernel_and_collection_tracker():
    class FakeChannel:
        name = "telegram"
        is_configured = True

        def __init__(self) -> None:
            self.sent: list[tuple[str, OutgoingMessage]] = []

        def send(self, address: str, message: OutgoingMessage) -> str:
            self.sent.append((address, message))
            return "ok"

        def start(self, kernel: Kernel) -> None:
            pass

        def stop(self) -> None:
            pass

    class FakeImdbSource:
        name = "imdb"
        label = "IMDb"

        def match(self, text: str) -> Optional[str]:
            return text if text.startswith("https://www.imdb.com/") else None

        def resolve(self, url: str, allow_lists: bool = True) -> Optional[ResolvedSource]:
            if "/list/" in url:
                if not allow_lists:
                    raise ListPermissionError("Admin only")
                return SourceList(title="IMDb Top Noir", items=["Double Indemnity (1944)"])
            return SourceItem(title="Sunset Boulevard", tmdb_id=599, media_type="movie")

    ch = FakeChannel()
    overseerr = MagicMock(is_configured=True)
    overseerr.request_media.return_value = True

    kernel = Kernel(
        config={
            "users": [
                {"id": "telegram:admin", "role": "admin"},
                {"id": "telegram:user", "role": "user"},
            ]
        },
        overseerr=overseerr,
        dispatcher=OutboundDispatcher([ch]),
        spawn=lambda fn, *a, **kw: fn(*a, **kw),
    )
    kernel.register_source(FakeImdbSource())

    # User requests single IMDb title
    kernel.handle_message(IncomingMessage("telegram:user", "https://www.imdb.com/title/tt0043014/"))
    overseerr.request_media.assert_called_once_with("movie", 599)
    assert any("requested *Sunset Boulevard* directly from IMDb" in m.text for _, m in ch.sent)

    # User blocked from IMDb list; Admin gets IMDb list prompt
    kernel.handle_message(IncomingMessage("telegram:user", "https://www.imdb.com/list/ls12345/"))
    assert "admin-only" in ch.sent[-1][1].text

    kernel.handle_message(IncomingMessage("telegram:admin", "https://www.imdb.com/list/ls12345/"))
    assert kernel.dialogs.get("telegram:admin").status == WAITING_LB_COLLECTION  # type: ignore[union-attr]
    assert "Found IMDb list: *IMDb Top Noir*" in ch.sent[-1][1].text


def test_source_from_config_title_fallback_and_mixed_tv_fast_path():
    from projectionist.config import load_config
    from projectionist.sources import build_default_sources
    from tests.conftest import make_movie, make_show

    # Seam 6: config["sources"] normalization + Source.from_config(cfg)
    cfg = load_config("nonexistent_default_cfg.yaml")
    assert cfg["sources"] == {}
    built = build_default_sources({"sources": {"letterboxd": {"flaresolverr_url": "http://flare:8191/v1"}}})
    assert isinstance(built[0], LetterboxdSource)
    assert built[0].flaresolverr_endpoints == ["http://flare:8191/v1"]

    # Seam 4: SourceItem with tmdb_id=None falls back to Overseerr search + find_best_match
    class TitleOnlyImdbSource:
        name = "imdb"
        label = "IMDb"

        def match(self, text: str) -> Optional[str]:
            return text if text.startswith("https://imdb.example/") else None

        def resolve(self, url: str, allow_lists: bool = True) -> Optional[ResolvedSource]:
            if "/list/" in url:
                return SourceList(
                    title="Mixed Sci-Fi",
                    items=[
                        SourceItem(title="Blade Runner", tmdb_id=78, year=1982, media_type="movie"),
                        SourceItem(title="Severance", tmdb_id=95396, year=2022, media_type="tv"),
                        SourceItem(title="Andor", tmdb_id=83867, year=2022, media_type="tv"),
                    ],
                    allow_tv=True,
                )
            return SourceItem(title="Heat", year=1995, tmdb_id=None, media_type="movie")

    class MemCh:
        name = "telegram"
        is_configured = True

        def __init__(self) -> None:
            self.sent: list[tuple[str, OutgoingMessage]] = []

        def send(self, addr: str, msg: OutgoingMessage) -> str:
            self.sent.append((addr, msg))
            return "ok"

        def start(self, k: Kernel) -> None:
            pass

        def stop(self) -> None:
            pass

    ch = MemCh()
    overseerr = MagicMock(is_configured=True)
    overseerr.search.return_value = [{"id": 949, "mediaType": "movie", "title": "Heat", "releaseDate": "1995-12-15"}]
    overseerr.find_best_match.return_value = ("movie", {"id": 949, "title": "Heat"})
    overseerr.request_media.return_value = True

    plex = MagicMock()
    plex._tv_library_name = "TV Shows"
    plex.fetch_movies.return_value = [make_movie(ratingKey=11, title="Blade Runner", year=1982, tmdb_id=78)]
    plex.fetch_shows.return_value = [make_show(ratingKey=22, title="Severance", year=2022, tmdb_id=95396, library_name="TV Shows")]
    plex.add_label.return_value = 1

    kernel = Kernel(
        config={"users": [{"id": "telegram:admin", "role": "admin"}]},
        plex=plex,
        overseerr=overseerr,
        dispatcher=OutboundDispatcher([ch]),
        sources=[TitleOnlyImdbSource()],
        spawn=lambda fn, *a, **kw: fn(*a, **kw),
    )

    # Single title without tmdb_id resolves via Overseerr fallback
    kernel.handle_message(IncomingMessage("telegram:admin", "https://imdb.example/title/tt0113277"))
    overseerr.search.assert_called_once_with("Heat")
    overseerr.request_media.assert_called_once_with("movie", 949)

    # Seam 5: Pre-resolved tmdb_id fast-path skips Overseerr search and pins Movie + TV collections
    overseerr.search.reset_mock()
    overseerr.request_media.reset_mock()

    kernel.handle_message(IncomingMessage("telegram:admin", "https://imdb.example/list/scifi"))
    kernel.handle_message(IncomingMessage("telegram:admin", "1", is_button=True))

    overseerr.search.assert_not_called()
    plex.add_to_collection.assert_any_call("Mixed Sci-Fi", [11], promote=True)
    plex.add_to_collection.assert_any_call("Mixed Sci-Fi", [22], promote=True, library_name="TV Shows")
    overseerr.request_media.assert_called_once_with("tv", 83867, seasons=[1])
