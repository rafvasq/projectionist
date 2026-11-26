# Digest

`digest` sends a weekly recap of library activity and unwatched recommendations to all configured household users (`admin` and `user` roles alike).

## Configuration

```yaml [config.yaml]
plugins:
  digest:
    enabled: true
    cron: "0 12 * * 5"
```

## What's included

Each weekly broadcast contains up to three sections:

- **New Movies**: Movies added within the last 7 days (up to 7 shown inline with an overflow count), including genres, critic and audience scores, and direct `letterboxd.com/tmdb/<id>` links.
- **New & Updated Shows**: TV series with episodes added within the last 7 days when `plex.tv_library` exists on your server.
- **From Your Collection**: Three random unwatched picks from older items in your library, strictly deduplicated against the recent arrivals above.

If nothing new was added that week and you have no unwatched backlog, the broadcast is skipped quietly.

## Multi-channel delivery

- **Telegram & Discord**: Delivered as formatted Markdown / HTML DMs to every user listed in `users`.
- **WhatsApp**: If `channels.whatsapp.templates.digest` is set to a Twilio Content SID (`HX...`), Projectionist passes inline movie and TV summaries as template variables `{{1}}` and `{{2}}` so delivery works outside WhatsApp's 24-hour window, falling back to the full body message if unset.
