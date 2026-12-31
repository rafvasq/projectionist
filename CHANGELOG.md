# Changelog

## 1.2.0 (2026-12-31)

### Request Tracking & Retention
- **Core `media_requests` table**: Records successful media requests keyed by `(tmdb_id, media_type, sender)` with role, origin (`chat`, `source_link`, `collection`), and UTC timestamp without downgrading single-movie origins to `collection`.
- **Shared collection retention clocks**: Imported collections record a shared `media_requests` timestamp across both already-in-Plex and newly requested titles so the entire list ages together under the cleaner. Collection imports default to `protect=False`.
- **Two-tier cleaner retention**: Computes `idle_days` from the latest of `added_at`, `last_viewed_at`, and `media_requests.requested_at`. Single-movie adds via `chat` or `source_link` use `request_max_age_days` (default `max(max_age_days, 240)`), while collections and external additions use `max_age_days`.

### Search
- **Direct Overseerr search**: Searches Overseerr directly before falling back to AI intent parsing, extracts optional trailing release years, and instructs `read_movie` to keep specific titles verbatim and preserve explicit years.

## 1.1.0 (2026-12-18)

### Security & Hardening
- **Non-root hardened container**: `Dockerfile` now applies Debian OS package updates at build time, copies only `projectionist/`, and runs as non-root UID `10001` (`projectionist`).
- **Hardened `docker-compose.yml` defaults**: Added `read_only: true`, `tmpfs: [/tmp]`, `cap_drop: [ALL]`, `no-new-privileges:true`, memory/PID limits, and loopback port binding (`127.0.0.1:5000:5000`).
- **WhatsApp `ngrok` Traffic Policy**: Bundled `ngrok-policy.yml` (attached to release assets) restricts the `ngrok` edge to signed `POST` requests on `/whatsapp` and `/webhook/twilio`, returning `404` for everything else. Runs `ngrok` directly with `read_only: true` and `--inspect=false`.
- **Webhook & endpoint hardening**: `/health` now returns `{"status": "ok"}` without version metadata; `/overseerr` rejects requests carrying proxy forwarding headers (`X-Forwarded-For`, `X-Forwarded-Host`, `Forwarded`, `CF-Connecting-IP`) with `403`.
- **Secret, logging & scraping hygiene**: AI credentials are passed directly to `AISession` instead of mutating `os.environ`; inbound WhatsApp message bodies and unauthorized sender IDs are moved to `DEBUG`; Letterboxd list pagination is restricted to HTTPS `letterboxd.com` URLs.
- **CI vulnerability scanning**: Added `pip-audit` and Trivy (`v0.36.0`) image scanning to `.github/workflows/publish.yml`.

### Upgrade Notes
- **Linux permissions**: Ensure `./data` is writable by UID `10001` (`chown -R 10001:10001 data`).
- **Overseerr webhook**: If Overseerr calls Projectionist from another host, change the Compose port mapping back to `"5000:5000"` or connect both containers over a shared Docker network, and send requests directly (without proxy forwarding headers).
- **WhatsApp `ngrok` profile**: Download `ngrok-policy.yml` alongside `docker-compose.yml` before running `docker compose --profile whatsapp up -d`.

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
