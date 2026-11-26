"""Unit tests for core/models.py, core/dialogs.py (including TTL expiration), core/protection.py, and core/events.py."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from projectionist.core.dialogs import DialogStore
from projectionist.core.events import EventBus, MediaAvailable
from projectionist.core.models import (
    ADMIN,
    USER,
    canonical_id,
    everyone_except,
    importer_or_admins,
    load_users,
    role_of,
    split_user_id,
    user_ids,
)
from projectionist.core.protection import (
    is_movie_protected,
    movie_protect_labels,
    primary_protect_label,
    protect_tags,
)
from tests.conftest import make_movie


def test_identity_canonicalization_and_splitting():
    assert canonical_id(None) == ""
    assert canonical_id("   ") == ""
    assert canonical_id("+15551234567") == "whatsapp:+15551234567"
    assert canonical_id("  Telegram:12345  ") == "telegram:12345"
    assert canonical_id("98765", default_channel="discord") == "discord:98765"
    assert canonical_id("bare_without_default") == ""
    assert split_user_id("discord:42") == ("discord", "42")
    assert split_user_id("") == ("", "")


def test_roles_and_recipient_helpers():
    cfg = {
        "users": [
            {"id": "telegram:100", "role": "admin"},
            {"id": "discord:200", "role": "user"},
            {"id": "whatsapp:+15550001111"},  # defaults to user
        ]
    }
    users = load_users(cfg)
    assert users == {
        "telegram:100": ADMIN,
        "discord:200": USER,
        "whatsapp:+15550001111": USER,
    }
    assert role_of("telegram:100", users) == ADMIN
    assert role_of("discord:200", users) == USER
    assert role_of("telegram:999", users) is None
    assert user_ids(users, ADMIN) == ["telegram:100"]

    # Importer still authorized -> gets progress directly; removed importer -> falls back to admins
    assert importer_or_admins("discord:200", users) == ["discord:200"]
    assert importer_or_admins("discord:removed", users) == ["telegram:100"]

    assert everyone_except("telegram:100", users) == ["discord:200", "whatsapp:+15550001111"]

    with pytest.raises(ValueError):
        load_users({"users": [{"id": "unprefixed", "role": "admin"}]})
    with pytest.raises(ValueError):
        load_users({"users": [{"id": "telegram:1", "role": "superuser"}]})


def test_dialog_store_crud_and_ttl_expiration():
    store = DialogStore(ttl_seconds=600)
    t0 = datetime(2026, 11, 24, 12, 0, 0, tzinfo=timezone.utc)

    assert store.get("telegram:1", now=t0) is None
    store.set("telegram:1", "WAITING_CONFIRM", {"options": {"1": {"title": "Heat"}}}, now=t0)

    # Alive inside TTL window
    state = store.get("telegram:1", now=t0 + timedelta(minutes=5))
    assert state is not None
    assert state.status == "WAITING_CONFIRM"
    assert state.payload["options"]["1"]["title"] == "Heat"

    # Expired at or past TTL -> deleted and returns None
    assert store.get("telegram:1", now=t0 + timedelta(minutes=10)) is None
    assert store.get("telegram:1", now=t0 + timedelta(minutes=1)) is None  # row was pruned

    # Setting IDLE clears dialog
    store.set("discord:2", "WAITING_SEASON", {"tmdbId": 1}, now=t0)
    store.set("discord:2", "IDLE", now=t0)
    assert store.get("discord:2", now=t0) is None


def test_protection_contract():
    cfg = {"plugins": {"cleaner": {"protect_tag": "Vault"}}}
    assert primary_protect_label(cfg) == "Vault"
    assert {"vault", "keep", "keep forever"} <= protect_tags(cfg)

    m_label = make_movie(labels=["Vault", "4K"])
    m_coll = make_movie(collections=["Vault"])
    m_plain = make_movie(labels=["4K"], collections=["Sci-Fi"])

    assert is_movie_protected(m_label, cfg) is True
    assert movie_protect_labels(m_label, cfg) == ["Vault"]
    assert is_movie_protected(m_coll, cfg) is True
    assert movie_protect_labels(m_coll, cfg) == []
    assert is_movie_protected(m_plain, cfg) is False


def test_event_bus_isolates_subscriber_failures():
    bus = EventBus()
    received: list[str] = []

    def broken(_ev: MediaAvailable) -> None:
        raise RuntimeError("boom")

    def healthy(ev: MediaAvailable) -> None:
        received.append(ev.title_for_var)

    bus.subscribe(MediaAvailable, broken)
    bus.subscribe(MediaAvailable, healthy)
    bus.emit(MediaAvailable(tmdb_id=1, title_for_var="Heat (1995)", message_text="Ready!"))
    assert received == ["Heat (1995)"]
