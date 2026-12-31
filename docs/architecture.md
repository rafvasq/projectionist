# Architecture

Projectionist runs as a single Python process (`python -m projectionist`) built around a central `Kernel`, hexagonal channel adapters, external source resolvers, an in-process `APScheduler`, a `waitress` WSGI server for webhooks, and a single SQLite database in WAL mode.

<div class="arch-frame">
  <img src="/architecture.svg" alt="Projectionist Architecture" />
</div>

The standalone diagram file lives in the repository at [`assets/architecture.svg`](https://github.com/rafvasq/projectionist/blob/main/assets/architecture.svg).

## Project layout

```text
projectionist/
├── projectionist/
│   ├── __main__.py         # `python -m projectionist` CLI entrypoint
│   ├── app.py              # Daemon builder, Waitress WSGI server, APScheduler
│   ├── config.py           # YAML + env loader and startup config validator
│   ├── db.py               # Thread-safe SQLite WAL wrapper and plugin schema hooks
│   ├── core/
│   │   ├── engine.py       # Kernel, worker pool, and inbound message pipeline
│   │   ├── models.py       # Canonical user IDs, roles, Choice, OutgoingMessage
│   │   ├── dialogs.py      # Expiring per-sender dialog state (30m TTL)
│   │   ├── requests.py     # Natural-language search and TV season selection
│   │   ├── collections.py  # Source URL dispatch and SQLite CollectionTracker
│   │   ├── commands.py     # Slash command parser, registry, and core commands
│   │   ├── answers.py      # Pure formatting helpers for commands and queues
│   │   ├── protection.py   # Keep Forever label contract
│   │   └── events.py       # In-process EventBus (MediaAvailable)
│   ├── channels/           # WhatsApp, Telegram, Discord adapters + OutboundDispatcher
│   ├── sources/            # External link & list resolvers (Letterboxd)
│   ├── clients/            # Configured service clients (Plex, Overseerr, Radarr, Sonarr, AI)
│   └── plugins/            # Optional cleaner, curator, and digest plugins
├── docs/                   # VitePress documentation site
└── tests/                  # Offline test suite
```

## Inbound message pipeline

Every text message or button tap from Telegram, Discord, or WhatsApp is normalized into an `IncomingMessage(sender="<channel>:<address>", text="...", is_button=...)` and passed into `Kernel.handle_message`:

1. **Role check**: Looks up `sender` in `users`. Unknown senders are dropped right away.
2. **Universal cancel**: Sending `0` (or tapping a Cancel button) clears any active dialog for that sender.
3. **Slash commands**: Inputs matching `/cmd` are role-checked (`admin` by default), clear any pending dialog, and run on the background worker pool.
4. **External sources**: Registered `Source` adapters check `source.match(text)`. Single-item links resolve and request directly via Overseerr; multi-item list links verify `admin` access and open a collection confirmation prompt.
5. **Active dialog continuations**: Checks `DialogStore` for an unexpired `WAITING_*` state (`WAITING_CONFIRM`, `WAITING_SEASON`, `WAITING_LB_COLLECTION`, `WAITING_KEEP_CHOICE`). Valid choices run the continuation; invalid digits prompt again; free text clears the old state and falls through to a fresh search so stale prompts never trap a user.
6. **Natural-language search**: Sends `"Searching..."` immediately and hands the query to `start_search` on the worker pool.

## SQLite state

All runtime state lives in `data/projectionist.db` with `journal_mode=WAL`, `foreign_keys=ON`, and `busy_timeout=5000`:

| Table | Purpose |
| --- | --- |
| `dialogs` | Active multi-turn prompts per sender with `expires_at` timestamps (default 30 minutes). |
| `media_requests` <Badge type="warning" text="unreleased" /> | Successful media requests keyed by `(tmdb_id, media_type, sender)` with role, origin (`chat`, `source_link`, `collection`), and timestamp. |
| `tracked_collections` | Imported Letterboxd collections with importer sender, protection, and pinning flags. |
| `tracked_collection_items` | Individual TMDB items (`pending` vs `found_in_plex`) linked via `ON DELETE CASCADE`. |
| `flagged_movies` | Cleaner grace-period queue storing `rating_key`, `tmdb_id`, `tvdb_id`, `media_type`, and `flagged_at`. |
| `cleaner_runs` | JSON summaries of the last five cleaner runs for `/log` and `/status`. |
| `curator_state` | Currently pinned curator collection names so the next run can replace them cleanly. |
| `curator_cooldown` | Recently surfaced `rating_key` entries pruned by `cooldown_weeks`. |

## Event reconciliation

When Overseerr posts `MEDIA_AVAILABLE` to `/overseerr`, `app.py` verifies `Authorization` in constant time and emits a `MediaAvailable` event on `Kernel.events`:

- If the TMDB ID matches a pending item in `tracked_collection_items`, `CollectionTracker` refreshes Plex, adds the newly arrived film to its Plex collection, re-promotes the row on Plex Home, and sends arrival progress (`4/12 ready`) to the person who imported the list. Once every item in a list is in Plex, the tracking row prunes itself automatically.
- Otherwise, Projectionist broadcasts a general availability notice to all configured users.
- A background `collections_sync` job also runs on startup and every 6 hours (`collections.sync_cron`) so downloads that finished while Overseerr or Projectionist was offline still reconcile cleanly.
