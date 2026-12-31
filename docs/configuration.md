# Configuration

Projectionist reads `config.yaml` on startup and layers any matching environment variables on top. Invalid YAML syntax fails fast so you never boot with a half-broken config by mistake, and missing or misplaced keys log clear startup warnings.

## File locations

- **Config file**: `./config.yaml` (mounted read-only at `/app/config.yaml` in Docker, or pass `--config /path/to/config.yaml`).
- **Database**: `./data/projectionist.db` (override the directory with `PROJECTIONIST_DATA_DIR`).
- **Timezone**: Set `TZ` in `docker-compose.yml` (for example `America/New_York`) so cron schedules match your local clock.

## Media services

```yaml [config.yaml]
plex:
  url: "http://host.docker.internal:32400"
  token: "<plex-token>"
  library: "Movies"
  tv_library: "TV Shows"

overseerr:
  url: "http://host.docker.internal:5055"
  api_key: "<overseerr-api-key>"
  webhook_secret: "<long-random-secret>"
  timeout: 15

radarr:
  url: "http://host.docker.internal:7878"
  api_key: "<radarr-api-key>"

sonarr:
  url: "http://host.docker.internal:8989"
  api_key: "<sonarr-api-key>"
```

`sonarr` and `tv_library` are optional. If your Plex server only has movies, Projectionist skips TV lookups automatically.

::: info Container hardening <Badge type="info" text="v1.1+" />
The Docker image runs as non-root UID `10001` (`projectionist`) with `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, and loopback port binding (`127.0.0.1:5000:5000`). On Linux, make sure `./data` is writable by UID `10001` (`chown -R 10001:10001 data`). If Overseerr runs on a separate machine, change the port mapping to `5000:5000` or connect both containers on a shared Docker network.
:::

### Overseerr webhook

To get instant arrival notifications and automatic Letterboxd collection updates when downloads land in Plex:

1. In Overseerr, open **Settings > Notifications > Webhook**.
2. Set **Webhook URL** to `http://host.docker.internal:5000/overseerr` (or `http://<projectionist-container>:5000/overseerr` on a shared Docker network).
3. Set **Authorization Header** to match `overseerr.webhook_secret` (`Bearer <secret>` and raw `<secret>` both work).
4. Enable **Media Available** and save.

::: warning Direct requests only <Badge type="info" text="v1.1+" />
`/overseerr` rejects requests that include proxy forwarding headers (`X-Forwarded-For`, `X-Forwarded-Host`, `Forwarded`, or `CF-Connecting-IP`) with `403`, keeping the webhook strictly internal even if an external tunnel shares port `5000`.
:::

## AI providers

Projectionist uses an LLM for two jobs: turning vague natural-language queries into a clean title and year, and curating themed rows when the `curator` plugin is enabled.

::: code-group

```yaml [Gemini]
ai:
  provider: gemini
  model: "gemini-3.5-flash-lite"
  api_key: "<gemini-api-key>"
```

```yaml [Ollama]
ai:
  provider: ollama
  model: "llama3"
  base_url: "http://ollama:11434"
```

:::

::: tip Running Ollama in Compose
Start the bundled Ollama service with `docker compose --profile ollama up -d`, then pull your model once with `docker compose exec ollama ollama pull llama3`.
:::

## Users and roles

Every sender must be listed under `users` using `<channel>:<address>` format. Unknown senders are ignored everywhere except the `/id` onboarding command on Telegram and Discord.

```yaml [config.yaml]
users:
  - id: "telegram:123456789"
    role: admin
  - id: "discord:987654321098765432"
    role: user
  - id: "whatsapp:+12345678900"
    role: user
```

| Role | Capabilities |
| --- | --- |
| `admin` | Media requests, Letterboxd list and film imports, all `/` commands, operational alerts, and arrival notifications. |
| `user` | Media requests, single Letterboxd film links, weekly digests, and arrival notifications. |

## Environment variables

You can keep secrets out of `config.yaml` by setting environment variables in `.env` or your container runtime. Environment variables always win over `config.yaml` values.

| Variable | Overrides |
| --- | --- |
| `PLEX_URL`, `PLEX_TOKEN` | `plex.url`, `plex.token` |
| `PLEX_LIBRARY`, `PLEX_TV_LIBRARY` | `plex.library`, `plex.tv_library` |
| `GEMINI_API_KEY` | `ai.api_key` |
| `OLLAMA_API_BASE` | `ai.base_url` |
| `OVERSEERR_URL`, `OVERSEERR_API_KEY` | `overseerr.url`, `overseerr.api_key` |
| `OVERSEERR_WEBHOOK_SECRET` | `overseerr.webhook_secret` |
| `RADARR_URL`, `RADARR_API_KEY` | `radarr.url`, `radarr.api_key` |
| `SONARR_URL`, `SONARR_API_KEY` | `sonarr.url`, `sonarr.api_key` |
| `TELEGRAM_BOT_TOKEN` | `channels.telegram.bot_token` |
| `DISCORD_BOT_TOKEN` | `channels.discord.bot_token` |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER` | `channels.whatsapp.*` |
| `PROJECTIONIST_DATA_DIR` | Directory holding `projectionist.db` |
| `HOST`, `PORT` | HTTP bind host (`0.0.0.0`) and port (`5000`) |

::: details Full config.yaml reference
```yaml
plex:
  url: "http://localhost:32400"
  token: "YOUR_PLEX_TOKEN_HERE"
  library: "Movies"
  tv_library: "TV Shows"

overseerr:
  url: "http://localhost:5055"
  api_key: "YOUR_OVERSEERR_API_KEY_HERE"
  webhook_secret: "CHANGE_ME_LONG_RANDOM_SECRET"
  timeout: 15

radarr:
  url: "http://localhost:7878"
  api_key: "YOUR_RADARR_API_KEY_HERE"
  timeout: 15

sonarr:
  url: "http://localhost:8989"
  api_key: "YOUR_SONARR_API_KEY_HERE"
  timeout: 15

ai:
  provider: gemini
  model: "gemini-3.5-flash-lite"
  api_key: "YOUR_GEMINI_API_KEY_HERE"

users:
  - id: "telegram:123456789"
    role: admin

channels:
  telegram:
    enabled: true
    bot_token: "YOUR_TELEGRAM_BOTFATHER_TOKEN"
    poll_timeout: 25
  discord:
    enabled: false
    bot_token: "YOUR_DISCORD_BOT_TOKEN"
    allow_bang_commands: true
  whatsapp:
    enabled: false
    twilio_account_sid: "ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
    twilio_auth_token: "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
    twilio_phone_number: "+14155238886"
    public_url: ""
    templates:
      availability: ""
      new_collection: ""
      cleaner: ""
      digest: ""

collections:
  sync_cron: "0 */6 * * *"

plugins:
  cleaner:
    enabled: false
    cron: "0 4 * * 4"
    dry_run: true
    include_tv: false
    grace_days: 30
    max_deletions_per_run: 10
    max_age_days: 120
    request_max_age_days: 240
    protect_tag: "Keep Forever"
    leaving_soon_row: true
    leaving_soon_limit: 25
  curator:
    enabled: false
    cron: "0 3 * * 1"
    count: 1
    max_results: 15
    cooldown_weeks: 3
  digest:
    enabled: false
    cron: "0 12 * * 5"
```
:::
