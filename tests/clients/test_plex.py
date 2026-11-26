"""Unit tests for clients/plex.py and MovieMeta."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from plexapi.exceptions import NotFound

from projectionist.clients.plex import MovieMeta, PlexClient, from_config
from tests.conftest import make_movie


def test_movie_meta_properties():
    now = datetime.now(timezone.utc)
    m = MovieMeta(
        ratingKey=101,
        title="Blade Runner 2049",
        year=2017,
        summary="A young blade runner...",
        rating=8.0,
        audience_rating=8.8,
        added_at=now,
        last_viewed_at=now,
        genres=["Sci-Fi", "Mystery"],
        duration_ms=9840000,
        collections=["Cyberpunk"],
        labels=["Keep Forever"],
        tmdb_id=335984,
    )
    assert m.watched is True
    assert m.rating_pct == 80.0
    assert m.audience_rating_pct == 88.0
    assert m.tmdb_id == 335984

    m_unwatched = make_movie(ratingKey=102, title="Primer", watched=False, rating=None, audience_rating=None, duration_minutes=None)
    assert m_unwatched.watched is False
    assert m_unwatched.rating_pct is None
    assert m_unwatched.audience_rating_pct is None
    assert m_unwatched.duration_ms is None

    assert make_movie(duration_ms=7200000).duration_ms == 7200000
    assert make_movie(duration_minutes=90).duration_ms == 5400000


def test_plex_client_from_config():
    cfg = {
        "plex": {
            "url": "http://plex.local:32400",
            "token": "TOKEN_123",
            "library": "Feature Films",
        }
    }
    client1 = from_config(cfg)
    assert client1._url == "http://plex.local:32400"
    assert client1._token == "TOKEN_123"
    assert client1._library_name == "Feature Films"
    assert client1.is_configured is True
    assert PlexClient("", "").is_configured is False


def test_promote_collection_helper():
    mock_coll = MagicMock()
    mock_coll.title = "Curator's Pick"
    PlexClient._promote_collection(mock_coll)
    mock_coll.visibility().promoteHome.assert_called_once()
    mock_coll.visibility().promoteRecommended.assert_called_once()

    mock_coll_error = MagicMock()
    mock_coll_error.visibility.side_effect = RuntimeError("Visibility unsupported")
    PlexClient._promote_collection(mock_coll_error)


def test_upsert_add_delete_and_labels():
    mock_item = MagicMock(ratingKey=1)
    bad_item = MagicMock(ratingKey=2)
    bad_item.removeLabel.side_effect = RuntimeError("plex error")

    mock_collection = MagicMock()
    mock_section = MagicMock()
    mock_section.title = "Movies"
    mock_section.all.return_value = [mock_item, bad_item]
    mock_section.collection.return_value = mock_collection
    mock_section.createCollection.return_value = mock_collection

    mock_server = MagicMock()
    mock_server.library.section.return_value = mock_section

    with patch("projectionist.clients.plex.PlexServer", return_value=mock_server):
        client = PlexClient("http://localhost:32400", "token", library="Movies")
        client.upsert_collection("Weekly Picks", [1])
        mock_section.createCollection.assert_called_once_with("Weekly Picks", items=[mock_item])
        mock_collection.sortUpdate.assert_called_once_with(sort="custom")

        client.add_to_collection("Existing Row", [1], promote=True)
        mock_collection.addItems.assert_called_once_with([mock_item])

        assert client.add_label([1], label="Keep Forever") == 1
        mock_item.addLabel.assert_called_once_with("Keep Forever")

        assert client.remove_label([1, 2], label="Keep Forever") == 1
        assert client.remove_label([], label="Keep Forever") == 0

        assert client.delete_collection("Old Row") is True
        mock_section.collection.side_effect = NotFound("Missing")
        assert client.delete_collection("Missing Row") is False


def test_movie_to_meta_tmdb_id_parsing_and_caching():
    mock_raw = MagicMock(
        ratingKey=42,
        title="The Matrix",
        year=1999,
        summary="A computer hacker...",
        rating=8.7,
        audienceRating=9.0,
        addedAt=None,
        lastViewedAt=None,
        genres=[],
        duration=8160000,
        collections=[],
        labels=[],
    )
    guid_imdb = MagicMock(id="imdb://tt0133093")
    guid_tmdb = MagicMock(id="tmdb://603")
    mock_raw.guids = [guid_imdb, guid_tmdb]

    meta = PlexClient._movie_to_meta(mock_raw)
    assert meta.ratingKey == 42 and meta.tmdb_id == 603

    calls = 0

    class FakeSection:
        title = "Movies"

        def all(self):
            nonlocal calls
            calls += 1
            return [mock_raw]

    sec = FakeSection()
    mock_server = MagicMock()
    mock_server.library.section.return_value = sec
    with patch("projectionist.clients.plex.PlexServer", return_value=mock_server):
        client = PlexClient("http://localhost:32400", "token", library="Movies")
        assert len(client.fetch_movies()) == 1
        assert len(client.fetch_movies()) == 1
        assert calls == 1


class _Guid:
    def __init__(self, gid: str):
        self.id = gid


class _WatchItem:
    def __init__(self, tmdb: int, mtype: str = "movie"):
        self.type = mtype
        self.guids = [_Guid("imdb://tt1"), _Guid(f"tmdb://{tmdb}")]


class _FakeAccount:
    def __init__(self, tmdb_ids, sticky=(), fail=()):
        self.items = {t: _WatchItem(t) for t in tmdb_ids}
        self.items[9999] = _WatchItem(9999, mtype="show")
        self.sticky, self.fail = set(sticky), set(fail)

    def watchlist(self):
        return list(self.items.values())

    def onWatchlist(self, item):
        return any(i is item for i in self.items.values())

    def removeFromWatchlist(self, item):
        tmdb = next(t for t, i in self.items.items() if i is item)
        if tmdb in self.fail:
            raise RuntimeError("plex.tv said no")
        if tmdb not in self.sticky:
            del self.items[tmdb]


def _client_with(account):
    client = PlexClient("http://localhost:32400", "token")
    client._server = MagicMock()
    client._server.myPlexAccount.return_value = account
    return client


def test_remove_from_watchlist():
    account = _FakeAccount([1, 2, 3])
    assert _client_with(account).remove_from_watchlist({1: "Heat", 3: "Alien", 4: "Not On It"}) == []
    assert set(account.items) == {2, 9999}

    bad_acc = _FakeAccount([1, 2, 3], sticky=[1], fail=[2])
    problems = _client_with(bad_acc).remove_from_watchlist({1: "Heat", 2: "Ronin", 3: "Alien"})
    assert "Heat: still on the watchlist after removal" in problems
    assert any(p.startswith("Ronin: not removed from the watchlist") for p in problems)

    unreachable = PlexClient("http://localhost:32400", "token")
    unreachable._server = MagicMock()
    unreachable._server.myPlexAccount.side_effect = RuntimeError("no network")
    assert unreachable.remove_from_watchlist({1: "Heat"})[0].startswith("could not read the Plex watchlist")


def test_show_meta_fetch_shows_and_tv_watchlist():
    from datetime import datetime, timedelta, timezone
    from plexapi.exceptions import NotFound
    from tests.conftest import make_show

    s = make_show(ratingKey=200, title="Severance", year=2022, watched=False, tvdb_id=371980, tmdb_id=95396)
    assert s.watched is False
    assert s.audience_rating_pct == 85.0
    assert s.media_type == "tv"

    t_series = datetime(2023, 1, 1, tzinfo=timezone.utc)
    t_ep_old = datetime(2023, 2, 1, tzinfo=timezone.utc)
    t_ep_new = datetime(2025, 1, 17, tzinfo=timezone.utc)

    raw_show = MagicMock(
        ratingKey=200,
        title="Severance",
        year=2022,
        summary="Macrodata refinement.",
        rating=8.7,
        audienceRating=9.0,
        addedAt=t_series,
        lastViewedAt=None,
        genres=[],
        collections=[],
        labels=[],
        leafCount=19,
        viewedLeafCount=9,
    )
    raw_show.guids = [_Guid("tvdb://371980"), _Guid("tmdb://95396")]

    ep1 = MagicMock(grandparentRatingKey=200, addedAt=t_ep_old)
    ep2 = MagicMock(grandparentRatingKey=200, addedAt=t_ep_new)

    tv_sec = MagicMock()
    tv_sec.all.return_value = [raw_show]
    tv_sec.searchEpisodes.return_value = [ep1, ep2]

    mock_server = MagicMock()
    mock_server.library.section.return_value = tv_sec
    with patch("projectionist.clients.plex.PlexServer", return_value=mock_server):
        client = PlexClient("http://localhost:32400", "token", library="Movies", tv_library="TV Shows")
        assert client.has_tv_library() is True
        shows = client.fetch_shows()
        assert len(shows) == 1
        assert shows[0].title == "Severance"
        assert shows[0].tvdb_id == 371980 and shows[0].tmdb_id == 95396
        assert shows[0].added_at == t_ep_new
        assert shows[0].episode_count == 19 and shows[0].viewed_episode_count == 9
        # Cached on second call
        assert len(client.fetch_shows()) == 1
        assert tv_sec.all.call_count == 1

    # Graceful empty list when TV library does not exist on server
    no_tv_server = MagicMock()
    no_tv_server.library.section.side_effect = NotFound("No TV Shows")
    with patch("projectionist.clients.plex.PlexServer", return_value=no_tv_server):
        client_no_tv = PlexClient("http://localhost:32400", "token")
        assert client_no_tv.has_tv_library() is False
        assert client_no_tv.fetch_shows() == []

    # TV watchlist removal matches both tmdb:// and tvdb:// without touching movie items
    class _ShowWatchAccount:
        def __init__(self):
            show_tmdb = MagicMock(type="show", guids=[_Guid("tmdb://95396")])
            show_tvdb = MagicMock(type="show", guids=[_Guid("tvdb://121361")])
            movie_same = MagicMock(type="movie", guids=[_Guid("tmdb://95396")])
            self.items = [show_tmdb, show_tvdb, movie_same]

        def watchlist(self):
            return list(self.items)

        def onWatchlist(self, item):
            return item in self.items

        def removeFromWatchlist(self, item):
            self.items.remove(item)

    acc = _ShowWatchAccount()
    issues = _client_with(acc).remove_shows_from_watchlist(
        {95396: "Severance"},
        {121361: "Game of Thrones"},
    )
    assert issues == []
    assert len(acc.items) == 1 and acc.items[0].type == "movie"
