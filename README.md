# Projectionist

![Tests](https://github.com/rafvasq/projectionist/actions/workflows/test.yml/badge.svg)
![Release](https://img.shields.io/github/v/release/rafvasq/projectionist)
![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)

Run your Plex library from a chat on your phone. Request movies and shows in plain language, turn Letterboxd lists into pinned Plex collections, and manage storage and downloads over **Telegram**, **Discord**, or **WhatsApp**.

**[Documentation](https://rafvasq.github.io/projectionist/)** · [Configuration](docs/configuration.md) · [Channels](docs/channels/index.md) · [Sources](docs/sources/index.md) · [Plugins](docs/plugins/index.md) · [Architecture](docs/architecture.md) · [Extending](docs/extending.md)

---

## How it works

<p align="center">
  <img src="assets/architecture.svg" alt="Projectionist Architecture" width="100%" />
</p>

### Core

- **Requests**: Ask for a title or describe a film in plain language (`"the movie with the guy who has scissors for hands"`). Pick from inline buttons on Telegram and Discord (or numbered replies on WhatsApp), choose seasons for TV shows, and get notified when it lands on Plex.
- **Letterboxd collections**: Paste a Letterboxd list or film link to request every missing title, build and pin the collection on your Plex home screen, share one retention clock across the list, and track arrival progress (`3/10 ready`).
- **Admin commands & roles**: Give household members `role: user` so they can request titles and get arrival notices while keeping slash commands and list imports restricted to `role: admin`.

### Optional plugins

Each plugin is off by default and toggled independently under `plugins:` in `config.yaml`:

- **`cleaner`**: Flags movies (and optionally TV series when `include_tv: true`) nobody has added or watched within your retention rules, holds them for a grace period (30 days by default) in a **Leaving Soon** Plex collection, then deletes a capped batch per run via Radarr/Sonarr and clears Overseerr requests and Plex watchlist entries. Starts in `dry_run: true` and adds `/leaving` and `/log`.
- **`curator`**: Generates creative AI-themed collections from unwatched library films and pins them to Plex Home, with a multi-week cooldown so picks don't repeat.
- **`digest`**: Broadcasts a weekly summary of recent movie and TV arrivals alongside unwatched picks from your vault.

---

## Example chat

```text
You:   Heat 1995
Bot:   Reply with a number to request:
       [1. Heat (1995) 🎬]  [2. Heat (1986) 🎬]  [❌ Cancel]
You:   1
Bot:   🎬 Requested Heat (1995)! I'll notify you when it's ready.

       ... later ...
Bot:   🍿 Heat (1995) is now available to watch on Plex!

You:   https://letterboxd.com/dave/list/official-top-250-narrative-feature-films/
Bot:   📋 Found Letterboxd list: Official Top 250 (250 films).
       [1. Download & create Plex Collection]  [2. Download only]  [❌ Cancel]

You:   /keep Heat 1995
Bot:   🔒 Heat (1995) is now tagged Keep Forever.
You:   /downloads
Bot:   ⬇️ Downloading (1)
       - Thief (1981) - 42% · ~12m left
```

*(WhatsApp renders choices as `1️⃣`, `2️⃣`, and `0` to cancel instead of inline buttons.)*

---

## Requirements

- **Plex Media Server**, **Overseerr**, **Radarr**, and optionally **Sonarr**
- **Gemini** API key or local **Ollama**
- At least one chat channel:
  - **Telegram**: free `@BotFather` token, outbound polling (no public URL or tunnel)
  - **Discord**: free bot token via DM, outbound gateway (no public URL or tunnel)
  - **WhatsApp**: Twilio account + public webhook URL (or the bundled `ngrok` Compose profile)
- Optional: [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr) if Cloudflare blocks Letterboxd scraping on your network

---

## Quick start

### 1. Download Compose and config files

```bash
curl -LO https://raw.githubusercontent.com/rafvasq/projectionist/main/docker-compose.yml
curl -LO https://raw.githubusercontent.com/rafvasq/projectionist/main/config.example.yaml
curl -LO https://raw.githubusercontent.com/rafvasq/projectionist/main/ngrok-policy.yml
cp config.example.yaml config.yaml
```

### 2. Configure `config.yaml`

Minimal setup using Telegram (full reference in [`config.example.yaml`](config.example.yaml)):

```yaml
plex:
  url: "http://host.docker.internal:32400"
  token: "<plex-token>"
  library: "Movies"

overseerr:
  url: "http://host.docker.internal:5055"
  api_key: "<overseerr-api-key>"
  webhook_secret: "<long-random-string>"

radarr:
  url: "http://host.docker.internal:7878"
  api_key: "<radarr-api-key>"

sonarr:
  url: "http://host.docker.internal:8989"
  api_key: "<sonarr-api-key>"

ai:
  provider: gemini
  model: "gemini-3.5-flash-lite"
  api_key: "<gemini-api-key>"

channels:
  telegram:
    enabled: true
    bot_token: "<botfather-token>"

users:
  - id: "telegram:123456789"   # DM /id to your bot to get this
    role: admin

plugins:
  cleaner:
    enabled: true
    dry_run: true
    grace_days: 30
    max_age_days: 120
  curator:
    enabled: false
  digest:
    enabled: true
```

### 3. Start the daemon

```bash
docker compose up -d
```

Projectionist runs as a single container with an in-process scheduler and an embedded SQLite database in `./data/projectionist.db`.

For local LLM inference with Ollama:

```bash
docker compose --profile ollama up -d
docker compose exec ollama ollama pull llama3
```

---

## Channel & webhook setup

### Channels

- **Telegram**: Message `@BotFather`, run `/newbot`, and put the token in `channels.telegram.bot_token`. Start Projectionist, DM `/id` to the bot, and add the returned `telegram:<id>` to `users`.
- **Discord**: Create an app in the Discord Developer Portal, copy the Bot token into `channels.discord.bot_token`, and invite the bot to a server you share so it can DM you. DM `/id` (or `!id`) to get your `discord:<id>`. Both `/cmd` and `!cmd` work in DMs.
- **WhatsApp**: Enable `channels.whatsapp` with your Twilio credentials and point Twilio's webhook (HTTP POST) to `https://<domain>/whatsapp`. Signatures are verified with `twilio_auth_token` (set `public_url` if your proxy strips forwarded headers). To run the bundled ngrok tunnel (which uses `ngrok-policy.yml` to expose only signed `POST` requests to `/whatsapp` and `/webhook/twilio`):
  ```bash
  NGROK_AUTHTOKEN=... NGROK_DOMAIN=... docker compose --profile whatsapp up -d
  ```

### Overseerr webhook

In Overseerr under **Settings > Notifications > Webhook**:
1. Set **Webhook URL** to `http://<projectionist-host>:5000/overseerr`.
2. Set **Authorization Header** to the same secret as `overseerr.webhook_secret`.
3. Enable **Media Available** and save.

---

## Commands

Messages starting with `/` (or `!` on Discord) run admin commands. Everything else is treated as a request or Letterboxd link.

| Command | Description |
| --- | --- |
| `/keep <title> [year]` | Tag a library movie or TV show `Keep Forever` (fuzzy-matched; rescues queued items). |
| `/unkeep <title> [year]` | Remove protection labels from a movie or TV show. |
| `/drop <collection>` | Delete a Plex collection, with the choice to keep or remove `Keep Forever` on its films. |
| `/collections` | Show imported Letterboxd collections still waiting on downloads. |
| `/recent [days]` | List movies and shows added in the last `N` days (default `7`, max `365`). |
| `/downloads` | Active Radarr and Sonarr downloads with progress and ETA. |
| `/monitored` | Monitored movies and TV episodes waiting for a release. |
| `/status` | Reachability of Plex, Radarr, Sonarr, Overseerr, and active plugins. |
| `/help` | List active commands. |
| `/leaving` | *(Cleaner plugin)* Movies and shows queued for deletion with dates, reasons, and mode. |
| `/log` | *(Cleaner plugin)* Summary of the cleaner's last five runs. |

---

## CLI & development

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt

# Run the daemon locally
python -m projectionist

# Run any scheduled job once on demand
python -m projectionist run-job cleaner --dry-run
python -m projectionist run-job curator
python -m projectionist run-job digest
python -m projectionist run-job collections_sync

# Run the offline test suite
python -m pytest tests/ -v
```

To work on the VitePress docs site locally (requires Node.js 20+):

```bash
cd docs
npm ci
npm run docs:dev
```

See [`CONTRIBUTING.md`](CONTRIBUTING.md) for full contributor and build instructions.

---

## License

[MIT](LICENSE)
