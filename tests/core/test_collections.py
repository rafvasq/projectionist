"""Unit & flow tests for Core Capability #2: Letterboxd Collections & MediaAvailable routing."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from projectionist.channels.base import OutboundDispatcher
from projectionist.core.collections import WAITING_LB_COLLECTION, CollectionTracker
from projectionist.core.engine import Kernel
from projectionist.core.events import MediaAvailable
from projectionist.core.models import IncomingMessage, OutgoingMessage
from tests.conftest import make_movie


class MultiMemoryChannel:
    def __init__(self, name: str) -> None:
        self.name = name
        self.is_configured = True
        self.sent: list[tuple[str, OutgoingMessage]] = []

    def send(self, address: str, message: OutgoingMessage) -> str:
        self.sent.append((address, message))
        return f"{self.name}-{len(self.sent)}"

    def start(self, kernel: Kernel) -> None:
        pass

    def stop(self) -> None:
        pass


def sync_spawn(fn, *args, **kwargs):
    fn(*args, **kwargs)


def test_collection_tracker_sync_media_available_and_auto_pruning():
    plex = MagicMock()
    plex.fetch_movies.return_value = [
        make_movie(ratingKey=10, title="Heat", year=1995, tmdb_id=949),
        make_movie(ratingKey=20, title="Thief", year=1981, tmdb_id=None),
    ]
    plex.add_label.return_value = 2

    tracker = CollectionTracker(plex=plex)
    tracker.save_collection(
        "Michael Mann",
        "telegram:100",
        {
            "949": {"title": "Heat", "year": "1995", "mediaType": "movie", "status": "pending", "ratingKey": None},
            "11524": {"title": "Thief", "year": "1981", "mediaType": "movie", "status": "pending", "ratingKey": None},
        },
        protect=True,
    )

    # Sync matches Heat by TMDB ID and Thief by title, honors explicit protect=True, and prunes finished collection!
    tracker.sync_tracked_collections()
    plex.add_to_collection.assert_called_once_with("Michael Mann", [10, 20], promote=True)
    plex.add_label.assert_called_once_with([10, 20], "Keep Forever")
    assert tracker.list_tracked() == {}


def test_letterboxd_list_import_announcement_and_cross_channel_progress():
    tg = MultiMemoryChannel("telegram")
    dc = MultiMemoryChannel("discord")
    wa = MultiMemoryChannel("whatsapp")
    dispatcher = OutboundDispatcher([tg, dc, wa])

    plex = MagicMock()
    plex.fetch_movies.return_value = [make_movie(ratingKey=1, title="Heat", year=1995, tmdb_id=949)]
    plex.add_label.return_value = 1

    overseerr = MagicMock(is_configured=True)
    overseerr.search.side_effect = lambda q: (
        [{"id": 949, "mediaType": "movie", "title": "Heat", "releaseDate": "1995-12-15"}]
        if "Heat" in q
        else [{"id": 1538, "mediaType": "movie", "title": "Collateral", "releaseDate": "2004-08-06"}]
    )
    overseerr.find_best_match.side_effect = lambda title, target_year=None, media_list=None, allow_tv=False: (
        "movie",
        media_list[0],
    )
    overseerr.request_media.return_value = True

    cfg = {
        "users": [
            {"id": "telegram:admin1", "role": "admin"},
            {"id": "discord:user1", "role": "user"},
            {"id": "whatsapp:+15551112222", "role": "user"},
        ]
    }
    kernel = Kernel(config=cfg, plex=plex, overseerr=overseerr, dispatcher=dispatcher, spawn=sync_spawn)

    # Regular user cannot import a list, but CAN request a single film link
    with patch("projectionist.sources.letterboxd.fetch_letterboxd_html", return_value=('<html><head><meta property="og:type" content="video.movie"/><meta property="og:title" content="Collateral"/></head><body data-tmdb-id="1538"></body></html>', "https://letterboxd.com/film/collateral/")):
        kernel.handle_message(IncomingMessage("discord:user1", "https://boxd.it/shortfilm"))
    assert any("Successfully requested *Collateral*" in m.text for _, m in dc.sent)

    kernel.handle_message(IncomingMessage("discord:user1", "https://letterboxd.com/u/list/mann/"))
    assert "admin-only" in dc.sent[-1][1].text

    # Admin pastes list URL -> gets prompt with choices -> selects '1' (Collection + Download)
    with patch("projectionist.sources.letterboxd.scrape_letterboxd_list", return_value=("Mann Classics", ["Heat (1995)", "Collateral (2004)"])):
        kernel.handle_message(IncomingMessage("telegram:admin1", "https://letterboxd.com/u/list/mann/"))

    assert kernel.dialogs.get("telegram:admin1").status == WAITING_LB_COLLECTION  # type: ignore[union-attr]
    replies: list[OutgoingMessage] = []
    kernel.handle_message(IncomingMessage("telegram:admin1", "1", is_button=True), reply=replies.append)
    assert "Processing *Mann Classics*" in replies[-1].text

    # Importer got full report on Telegram; other household members on Discord AND WhatsApp got the announcement!
    assert any("*Mann Classics* processed!" in m.text for _, m in tg.sent)
    assert any("📁 New collection: *Mann Classics* (2 films, 1 ready, 1 on their way)" in m.text for _, m in dc.sent)
    wa_ann = [m for _, m in wa.sent if "New collection: *Mann Classics*" in m.text]
    assert len(wa_ann) == 1 and wa_ann[0].template_kind == "new_collection"

    # Now Collateral finishes downloading -> Overseerr emits MediaAvailable!
    plex.fetch_movies.return_value = [
        make_movie(ratingKey=1, title="Heat", year=1995, tmdb_id=949),
        make_movie(ratingKey=2, title="Collateral", year=2004, tmdb_id=1538),
    ]
    tg.sent.clear()
    dc.sent.clear()
    wa.sent.clear()

    kernel.events.emit(
        MediaAvailable(
            tmdb_id=1538,
            title_for_var="Collateral (2004)",
            message_text="🍿 *Collateral (2004)* is now available to watch on Plex!",
            title_hint="Collateral",
        )
    )

    # Progress goes ONLY to the importer on Telegram (2/2 ready + completion celebration), and collection is pruned!
    assert len(tg.sent) == 1
    assert "(2/2 ready)" in tg.sent[0][1].text
    assert "All 2 films in *Mann Classics*" in tg.sent[0][1].text
    assert dc.sent == [] and wa.sent == []
    assert kernel.tracker.list_tracked() == {}  # type: ignore[union-attr]

    # Verify imported collections do not auto-apply Keep Forever labels
    plex.add_label.assert_not_called()

    # Verify media_requests recorded the single external link and BOTH collection items (already-in-Plex + newly requested)
    # with a single shared requested_at timestamp for the collection import
    with kernel.db.connect() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT tmdb_id, media_type, title, sender, role, origin, requested_at "
                "FROM media_requests ORDER BY sender, tmdb_id"
            ).fetchall()
        ]

    assert [(r["tmdb_id"], r["media_type"], r["title"], r["sender"], r["role"], r["origin"]) for r in rows] == [
        (1538, "movie", "Collateral", "discord:user1", "user", "source_link"),
        (949, "movie", "Heat", "telegram:admin1", "admin", "collection"),
        (1538, "movie", "Collateral", "telegram:admin1", "admin", "collection"),
    ]
    assert rows[1]["requested_at"] == rows[2]["requested_at"]
