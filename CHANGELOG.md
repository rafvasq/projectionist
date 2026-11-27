# Changelog

## 1.0.0 (2026-11-27)

### Core & Architecture
- Unified single-daemon runtime (`python -m projectionist`) powered by `Waitress`, in-process `APScheduler`, and an embedded SQLite WAL database (`data/projectionist.db`).
- Multi-channel chat adapters (`projectionist/channels/`) supporting **Telegram** (long-polling + inline buttons), **Discord** (DM gateway + interactive buttons), and **WhatsApp** (Twilio webhook with fail-closed HMAC verification + Meta Content Template variables).
- Role-based household access (`admin` and `user` roles) with `/id` self-discovery on Telegram and Discord and expiring 30-minute SQLite dialog states.
- Pluggable external link and list `Source` protocol (`projectionist/sources/`) shipping with built-in **Letterboxd** film, short-link (`boxd.it`), and multi-page list imports, automatic Plex Home collection pinning, `Keep Forever` labeling, and live Overseerr arrival tracking.
- Full movie and TV show parity across **Plex**, **Overseerr**, **Radarr**, and **Sonarr**, with direct REST integration for **Gemini** and **Ollama**.

### Commands & Plugins
- Admin commands: `/keep`, `/unkeep`, `/drop`, `/collections`, `/recent`, `/downloads`, `/monitored`, `/status`, `/help` (plus `/leaving` and `/log` when `cleaner` is enabled).
- **`cleaner` plugin**: Rule-based retention (`max_age_days` or custom `idle_days` / `added_days` / `last_watched_days` conditions), configurable grace queue (`Leaving Soon` row on Plex), per-run deletion cap, Radarr and opt-in Sonarr (`include_tv`) deletion, Overseerr request cleanup, and Plex Watchlist cleanup.
- **`curator` plugin**: Scheduled AI-themed Plex Home rows from unwatched library films with multi-week cooldown deduplication and LLM outage preservation.
- **`digest` plugin**: Scheduled weekly movie, updated TV show, and unwatched vault recap broadcast across all configured channels.

### Documentation & Packaging
- Published multi-arch (`linux/amd64`, `linux/arm64`) container images to `ghcr.io/rafvasq/projectionist` with built-in `/health` Docker healthchecks.
- Added VitePress documentation site under `docs/` deployed via GitHub Pages.
