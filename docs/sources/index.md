# Sources Overview

Sources turn external catalog and list URLs pasted into chat into normalized movie or show metadata (`SourceItem` for single titles and `SourceList` for curated lists).

Unlike `projectionist/clients/` (which connect to your configured self-hosted services), modules in `projectionist/sources/` handle external third-party links and feed straight into `CollectionTracker` and Overseerr without leaking HTML parsing or site-specific rules into `projectionist/core/`.

| Source | Supported links | Single title access | List import access |
| --- | --- | --- | --- |
| [Letterboxd](/sources/letterboxd) | `letterboxd.com/film/...`, `boxd.it/...`, `letterboxd.com/<user>/list/...` | All authorized users | `admin` role |

## How source links flow

1. When a chat message arrives, `Kernel` checks each registered `Source` via `source.match(text)`.
2. Single-title links resolve to a `SourceItem` and trigger an immediate Overseerr request for any authorized household user (`admin` or `user`).
3. List links resolve to a `SourceList` (restricted to `admin` users) and prompt whether to download the missing items and pin a protected Plex collection, or download only.

To build a new source (such as IMDb, Trakt, or MDBList), see [Extending Projectionist](/extending#adding-a-source).
