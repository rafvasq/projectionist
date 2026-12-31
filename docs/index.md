# Projectionist

Projectionist lets you run your Plex server from a chat thread on Telegram, Discord, or WhatsApp. You can ask for movies or shows in plain English, drop in Letterboxd links to build pinned Plex collections, and let optional background jobs handle library cleanup, themed rows, and weekly recaps.

Everything runs inside a single Python daemon backed by SQLite in WAL mode.

<div class="arch-frame">
  <img src="/architecture.svg" alt="Projectionist Architecture" />
</div>

## What's built in

- **Conversational requests**: Ask by title or describe a plot. Pick from buttons on Telegram and Discord (or numbered replies on WhatsApp), select seasons for TV shows, and get pinged when Overseerr marks it available.
- **Letterboxd collections**: Send a Letterboxd film or list URL. Projectionist requests missing titles, builds and pins the collection on Plex Home, records a shared `media_requests` timestamp for the list <Badge type="warning" text="unreleased" />, and tracks arrivals as downloads finish.
- **Household roles**: Give friends or family `role: user` so they can request titles and get availability updates while keeping admin commands and list imports locked to `role: admin`.
- **Optional plugins**: Turn on [`cleaner`](/plugins/cleaner), [`curator`](/plugins/curator), or [`digest`](/plugins/digest) independently in `config.yaml`.

## Prerequisites

- **Plex Media Server** and **Overseerr**
- **Radarr** for movie downloads and cleanup, plus **Sonarr** if you manage TV shows
- A **Gemini** API key or a local **Ollama** instance
- One or more chat channels: [Telegram](/channels/telegram), [Discord](/channels/discord), or [WhatsApp](/channels/whatsapp)

## Quickstart

::: code-group

```bash [Docker Compose]
curl -LO https://raw.githubusercontent.com/rafvasq/projectionist/main/docker-compose.yml
curl -LO https://raw.githubusercontent.com/rafvasq/projectionist/main/config.example.yaml
cp config.example.yaml config.yaml

# Edit config.yaml with your Plex, Overseerr, AI, and channel credentials
docker compose up -d
```

```bash [Local Python]
git clone https://github.com/rafvasq/projectionist.git
cd projectionist
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp config.example.yaml config.yaml
python -m projectionist
```

:::

::: tip Finding your chat ID
With Telegram or Discord enabled, DM `/id` to your bot before adding yourself to `config.yaml`. The bot replies with your exact `telegram:<id>` or `discord:<id>` string, and ignores everything else from unknown senders.
:::

## Minimal config

Here is the smallest working setup using Telegram and Gemini:

```yaml [config.yaml]
plex:
  url: "http://host.docker.internal:32400"
  token: "<plex-token>"
  library: "Movies"
  tv_library: "TV Shows"

overseerr:
  url: "http://host.docker.internal:5055"
  api_key: "<overseerr-api-key>"
  webhook_secret: "<random-secret>"

radarr:
  url: "http://host.docker.internal:7878"
  api_key: "<radarr-api-key>"

ai:
  provider: gemini
  model: "gemini-3.5-flash-lite"
  api_key: "<gemini-api-key>"

channels:
  telegram:
    enabled: true
    bot_token: "<botfather-token>"

users:
  - id: "telegram:123456789"
    role: admin
```

See [Configuration](/configuration) for Sonarr, Ollama, environment variables, and plugin settings.

## Commands

Messages starting with `/` (or `!` on Discord) run admin commands. Any other message is treated as a media request or a Letterboxd link.

| Command | Access | What it does |
| --- | --- | --- |
| `/keep <title> [year]` | <Badge type="info" text="Admin" /> | Tags a movie or TV show `Keep Forever` and pulls it off the deletion queue if flagged. |
| `/unkeep <title> [year]` | <Badge type="info" text="Admin" /> | Removes protection labels from a movie or TV show. |
| `/drop <collection>` | <Badge type="info" text="Admin" /> | Deletes a Plex collection and asks whether to keep `Keep Forever` on its films. |
| `/collections` | <Badge type="info" text="Admin" /> | Lists imported Letterboxd collections that are still waiting on downloads. |
| `/recent [days]` | <Badge type="info" text="Admin" /> | Lists movies and shows added within the last `N` days (default `7`, max `365`). |
| `/downloads` | <Badge type="info" text="Admin" /> | Shows active Radarr and Sonarr downloads with progress and ETA. |
| `/monitored` | <Badge type="info" text="Admin" /> | Lists monitored movies and episodes still waiting on a release. |
| `/status` | <Badge type="info" text="Admin" /> | Checks Plex, Radarr, Sonarr, Overseerr, and enabled plugins. |
| `/help` | <Badge type="info" text="Admin" /> | Prints active commands for the current config. |
| `/leaving` | <Badge type="tip" text="Cleaner" /> | Lists items queued for deletion with scheduled dates and reasons. |
| `/log` | <Badge type="tip" text="Cleaner" /> | Summarizes the last five cleaner runs. |
