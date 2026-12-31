# Letterboxd

`LetterboxdSource` is built in and active out of the box with no API key or `config.yaml` setup required.

## Supported URLs

- **Film pages**: `https://letterboxd.com/film/<slug>/`
- **Short links**: `https://boxd.it/<id>` (follows redirects to either a film page or a list)
- **User lists**: `https://letterboxd.com/<username>/list/<slug>/`

## Behavior

- **Single film links**: Extracts the embedded TMDB ID (`data-tmdb-id`) and requests the film directly in Overseerr. Available to both `admin` and `user` roles.
- **Multi-page lists**: Walks pagination across all pages of the list (`a.next`), keeping pagination strictly on HTTPS `letterboxd.com` URLs <Badge type="info" text="v1.1+" />, extracts every film title and year, and asks the `admin` whether to build and pin a Plex collection or request the titles without a collection. Imported collections record a shared `media_requests` timestamp across already-in-Plex and newly requested titles so they age together in the cleaner <Badge type="warning" text="unreleased" />.
- **Arrival tracking**: Imported collections are stored in SQLite (`tracked_collections`, `tracked_collection_items`). As downloads finish and Overseerr fires `/overseerr`, newly available films are added to the Plex collection automatically and progress updates go to the importer.

## Cloudflare and FlareSolverr

Letterboxd occasionally challenges automated HTTP requests with Cloudflare. `LetterboxdSource` tries direct HTTPS requests first (two attempts) and automatically falls back to a local [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr) instance if direct fetches are blocked (`http://host.docker.internal:8191/v1` or `http://localhost:8191/v1`).

::: tip Optional FlareSolverr container
You only need FlareSolverr if Letterboxd blocks direct requests from your IP. If direct scraping works on your home connection, nothing extra is needed.
:::
