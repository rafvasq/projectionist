# Plugins Overview

Plugins are optional scheduled jobs configured under `plugins:` in `config.yaml`. Every plugin starts disabled (`enabled: false`) and only registers its cron schedule and extra chat commands when enabled.

| Plugin | Default schedule | What it does |
| --- | --- | --- |
| [Cleaner](/plugins/cleaner) | `0 4 * * 4` (Thu 4:00 AM) | Flags idle media into a **Leaving Soon** row, waits out a grace period, and deletes capped batches via Radarr and Sonarr. |
| [Curator](/plugins/curator) | `0 3 * * 1` (Mon 3:00 AM) | Builds fresh AI-themed rows from unwatched movies and pins them to Plex Home. |
| [Digest](/plugins/digest) | `0 12 * * 5` (Fri 12:00 PM) | Broadcasts a weekly recap of new movies, updated shows, and unwatched vault picks. |

## Scheduling and startup behavior

- **Timezone**: Cron schedules follow the `TZ` environment variable (`America/New_York` in the example `docker-compose.yml`).
- **Startup behavior**: Plugins wait for their cron window rather than running on every container restart. Set `run_on_startup: true` under any plugin block if you want it to run on launch too.
- **Fault isolation**: An invalid `cron` string on one plugin logs an error and skips only that job instead of taking down the daemon.

## Running jobs manually

You can run any job immediately from the CLI for testing or one-off runs without waiting on its cron schedule:

::: code-group

```bash [Docker Compose]
docker compose exec projectionist python -m projectionist run-job cleaner --dry-run
docker compose exec projectionist python -m projectionist run-job cleaner --no-dry-run
docker compose exec projectionist python -m projectionist run-job curator
docker compose exec projectionist python -m projectionist run-job digest
docker compose exec projectionist python -m projectionist run-job collections_sync
```

```bash [Local Python]
python -m projectionist run-job cleaner --dry-run
python -m projectionist run-job cleaner --no-dry-run
python -m projectionist run-job curator
python -m projectionist run-job digest
python -m projectionist run-job collections_sync
```

:::
