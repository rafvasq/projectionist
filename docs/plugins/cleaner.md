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
    max_deletions_per_run: 10
    max_age_days: 120
    request_max_age_days: 240
    protect_tag: "Keep Forever"
    leaving_soon_row: true
    leaving_soon_limit: 25
```

::: warning Start in dry-run mode
`cleaner` defaults to `dry_run: true` and `include_tv: false`. Leave `dry_run: true` on for a cycle and check `/leaving` before enabling live deletions.
:::

## Retention rules

You can set a single `max_age_days` threshold or define a list of named `rules` (each rule's `when` conditions must all match, and multiple rules combine as OR):

```yaml [config.yaml]
plugins:
  cleaner:
    enabled: true
    rules:
      - name: idle_long
        when:
          idle_days_gte: 120
      - name: added_old_watched
        when:
          added_days_gte: 90
          last_watched_days_gte: 60
```

Supported `when` conditions are `idle_days_gte`, `idle_days_lt`, `added_days_gte`, `added_days_lt`, `last_watched_days_gte`, and `last_watched_days_lt`. `idle_days` counts days since the latest of when the item was added, when it was last watched, and when it was last requested or imported in a collection via `media_requests` (unwatched items treat `last_watched_days` as infinite).

Without custom `rules`, items requested individually via chat or single source links use `request_max_age_days` (defaulting to `max(max_age_days, 240)`), while collection imports and external additions use `max_age_days` <Badge type="warning" text="unreleased" />.

## Protection rules

An item is never flagged or deleted when any of these apply:

- It carries a `Keep Forever` or `keep` Plex label (from `/keep` or added directly in Plex).
- It carries a label or belongs to a Plex collection matching `protect_tag` (which accepts a single string or a list of names).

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
