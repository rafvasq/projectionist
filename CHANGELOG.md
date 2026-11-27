# Changelog

## 1.0.0 (2026-11-27)

### Core & Architecture
- Single-container Python daemon (`python -m projectionist`) with an in-process scheduler and embedded SQLite storage (`data/projectionist.db`).
- Multi-channel chat support across **Telegram**, **Discord**, and **WhatsApp**.
- Role-based household access (`admin` and `user` roles) with `/id` account discovery on Telegram and Discord.
- Multi-step chat prompts (such as picking a search match, choosing TV seasons, or confirming a list import) expire automatically after 30 minutes so unfinished prompts never get in the way of a new request.
- Pluggable external link and list sources shipping with **Letterboxd** support for single film links, `boxd.it` short links, and full list imports with Plex Home collection pinning and live arrival updates as downloads finish.
- Full movie and TV show support across **Plex**, **Overseerr**, **Radarr**, and **Sonarr**, paired with **Gemini** or local **Ollama** inference.

### Commands & Plugins
- Admin commands: `/keep`, `/unkeep`, `/drop`, `/collections`, `/recent`, `/downloads`, `/monitored`, `/status`, and `/help` (plus `/leaving` and `/log` when `cleaner` is enabled).
- **`cleaner` plugin**: Rule-based storage management that queues idle movies (and optionally TV series via `include_tv`) into a **Leaving Soon** row on Plex for a configurable grace period before removing capped batches via Radarr/Sonarr, clearing Overseerr requests, and removing Plex Watchlist entries. Titles tagged `Keep Forever` (via `/keep` or imported collections) are always skipped.
- **`curator` plugin**: Scheduled AI-themed Plex Home rows built from unwatched library films, with multi-week cooldowns so picks do not repeat.
- **`digest` plugin**: Scheduled weekly recap of newly added movies, updated TV shows, and unwatched picks from your vault.

### Documentation & Packaging
- Multi-arch (`linux/amd64`, `linux/arm64`) Docker images on `ghcr.io/rafvasq/projectionist` with built-in `/health` container healthchecks.
- VitePress documentation site hosted on GitHub Pages.
