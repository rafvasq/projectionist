# Curator

`curator` generates weekly AI-themed collections from unwatched films in your library and pins them to your Plex Home and Library Recommended rows.

## Configuration

```yaml [config.yaml]
plugins:
  curator:
    enabled: true
    cron: "0 3 * * 1"
    count: 1
    max_results: 15
    cooldown_weeks: 3
```

## Options

| Option | Default | Description |
| --- | --- | --- |
| `enabled` | `false` | Enables the scheduled curator job. |
| `cron` | `"0 3 * * 1"` | Five-field cron schedule. |
| `count` | `1` | Number of themed rows to create per run. Set `count: 0` to clear previously created curator rows from Plex. |
| `max_results` | `15` | Maximum movies per row (at least 10 valid library matches are required per row). |
| `cooldown_weeks` | `3` | Number of weeks a surfaced movie stays excluded from future curator runs. |
| `run_on_startup` | `false` | Run immediately when the daemon starts in addition to the cron schedule. |

## How it works

1. Projectionist fetches unwatched movies from your configured Plex movie library and filters out any `ratingKey` surfaced within the last `cooldown_weeks`.
2. Your configured AI provider (`gemini` or `ollama`) proposes a creative row title and selects matching `ratingKey` IDs from the eligible catalog.
3. Any hallucinated keys outside your library are stripped, and if fewer than 10 valid films remain, Projectionist retries up to three times before skipping.
4. Once new rows are created and pinned on Plex Home, older curator rows recorded in `curator_state` are removed and the newly surfaced keys are written to `curator_cooldown`.

::: info Outage safety
Previous curator rows are only deleted from Plex after new rows succeed (or when you explicitly set `count: 0`). If your AI provider returns a timeout or `503` overnight, your existing Plex Home rows stay in place and admins receive an alert.
:::
