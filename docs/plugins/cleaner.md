# Cleaner

`cleaner` manages disk space without surprise deletions. Idle media is placed into a **Leaving Soon** collection on Plex first, held for a configurable grace period, and only removed in small capped batches once the grace window expires.

Enabling `cleaner` also registers `/leaving` and `/log` in chat and adds cleaner status to `/status`.

## Configuration

```yaml [config.yaml]
plugins:
  cleaner:
    enabled: true
    cron: "0 4 * * 4"
    dry_run: true
    include_tv: false
    grace_days: 30
    max_deletions_per_run: 5
    leaving_soon_limit: 20
    max_age_days: 120
    protected_collections:
      - "Keep Forever"
```

::: warning Start in dry-run mode
`cleaner` defaults to `dry_run: true` and `include_tv: false`. Leave `dry_run: true` on for a cycle and check `/leaving` before enabling live deletions.
:::

## Retention rules

You can set a single `max_age_days` threshold or define a list of `rules` (evaluated as OR):

```yaml [config.yaml]
plugins:
  cleaner:
    enabled: true
    rules:
      - name: unwatched_stale
        watched: false
        idle_days: 120
      - name: watched_low_rated
        watched: true
        idle_days: 60
        rating_below: 7.0
        rating_source: audience # audience or critic
```

`idle_days` counts days since the item was last watched, or days since it was added if nobody has watched it.

## Protection rules

An item is never flagged or deleted when any of these apply:

- It carries a `Keep Forever` or `keep` Plex label (from `/keep` or added directly in Plex).
- It belongs to any collection listed in `protected_collections`.
- It belongs to a tracked Letterboxd collection imported through Projectionist.

Running `/keep <title>` on an item already queued in **Leaving Soon** rescues it from `flagged_movies` right away. Watching a queued item during its grace window also unqueues it on the next run if it no longer matches your retention rules.

## Deletion workflow

For items that have stayed queued past `grace_days` (capped at `max_deletions_per_run`, oldest idle first):

1. **Movies**: Removed through Radarr (`DELETE /api/v3/movie/{id}?deleteFiles=true`).
2. **TV series** (`include_tv: true`): Evaluated at the series level using latest episode added and latest episode watched timestamps, then removed through Sonarr (`DELETE /api/v3/series/{id}?deleteFiles=true`).
3. **Overseerr cleanup**: Matching movie or TV requests are cleared so the title shows up as unrequested if someone wants it again later.
4. **Watchlist cleanup**: Matching items are removed from the admin's Plex Watchlist so Radarr or Sonarr watchlist sync does not re-download them.
5. **Plex & admin summary**: **Leaving Soon** rows are refreshed on Plex, the run is saved to SQLite (`cleaner_runs`), and admins get a summary over chat.

## Chat commands

| Command | Description |
| --- | --- |
| `/leaving` | Shows everything currently queued in **Leaving Soon** with scheduled removal dates, reasons, and dry-run status. |
| `/log` | Prints a summary of the last five cleaner runs. |
