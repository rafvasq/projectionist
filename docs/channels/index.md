# Channels Overview

Projectionist talks to users through hexagonal channel adapters. You can enable a single adapter or run Telegram, Discord, and WhatsApp side by side in the same process.

Every user in `config.yaml` is identified by `<channel>:<address>`, so broadcasts like arrival notifications, new collection notices, and weekly digests route each person's copy through their own platform automatically.

```yaml [config.yaml]
users:
  - id: "telegram:123456789"
    role: admin
  - id: "discord:987654321098765432"
    role: user
  - id: "whatsapp:+12345678900"
    role: user
```

## Comparing channels

| Channel | Inbound transport | Public URL needed | Choice UI | Cost |
| --- | --- | --- | --- | --- |
| [Telegram](/channels/telegram) | Outbound long-polling | No | Inline buttons | Free |
| [Discord](/channels/discord) | Outbound DM gateway | No | Message buttons | Free |
| [WhatsApp](/channels/whatsapp) | HTTPS webhook (`/whatsapp`) | Yes (reverse proxy or `ngrok`) | Numbered text replies | Twilio per-message rates |

::: tip Fastest starting point
If you are setting up Projectionist for the first time, start with [Telegram](/channels/telegram). You only need a free `@BotFather` token and zero port forwarding or tunnel setup.
:::
