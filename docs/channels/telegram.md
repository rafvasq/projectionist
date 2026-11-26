# Telegram

Telegram uses outbound long-polling against the Bot API, so it works behind home NAT or CGNAT without a public URL, reverse proxy, or tunnel.

## Configuration

::: code-group

```yaml [config.yaml]
channels:
  telegram:
    enabled: true
    bot_token: "<botfather-token>"
    poll_timeout: 25
```

```bash [.env]
TELEGRAM_BOT_TOKEN=<botfather-token>
```

:::

## Setup

1. Open Telegram, message `@BotFather`, and send `/newbot` to create your bot and get its API token.
2. Set `channels.telegram.bot_token` in `config.yaml` (or `TELEGRAM_BOT_TOKEN` in your environment) and set `enabled: true`.
3. Start Projectionist and open a private chat with your new bot.
4. Send `/id` to the bot. It replies with your `telegram:<id>` string.
5. Add that ID under `users` in `config.yaml` and restart Projectionist:
   ```yaml
   users:
     - id: "telegram:123456789"
       role: admin
   ```

## Behavior

- **Private chats only**: Group, supergroup, and channel updates are ignored so strangers in shared groups cannot trigger your server.
- **Inline buttons**: Multi-choice prompts (request matches, TV season selection, collection prompts, and `/drop` confirmations) render as inline keyboard buttons with a Cancel action.
- **Command menu sync**: On startup, Projectionist pushes active slash commands to Telegram's native `/` menu automatically.
- **Log redaction**: Transient network errors scrub your bot token before writing to container logs.
