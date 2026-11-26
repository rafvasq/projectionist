# Discord

Discord connects outbound over the Gateway API for DMs and sends replies over Discord REST, so no inbound ports or public URLs are required.

## Configuration

::: code-group

```yaml [config.yaml]
channels:
  discord:
    enabled: true
    bot_token: "<discord-bot-token>"
    allow_bang_commands: true
```

```bash [.env]
DISCORD_BOT_TOKEN=<discord-bot-token>
```

:::

## Setup

1. Open the [Discord Developer Portal](https://discord.com/developers/applications), create a **New Application**, and go to the **Bot** tab.
2. Copy the Bot token into `channels.discord.bot_token` (or `DISCORD_BOT_TOKEN`). You do not need to toggle any Privileged Gateway Intents because Projectionist only subscribes to `dm_messages`.
3. Under **OAuth2 > URL Generator**, check the `bot` scope (no special guild permissions needed) and invite the bot to any server you share with your household members so Discord allows DMs with the bot.
4. Start Projectionist and DM `/id` (or `!id`) to the bot.
5. Add the returned `discord:<id>` under `users` in `config.yaml` and restart:
   ```yaml
   users:
     - id: "discord:987654321098765432"
       role: admin
   ```

## Behavior

- **DMs only**: Messages and button clicks inside server channels are ignored.
- **Slash and bang commands**: Discord's client intercepts leading `/` inputs for native application commands, so `allow_bang_commands: true` lets you type `!status` or `/status` interchangeably in DMs.
- **Interactive buttons**: Choice prompts render as native Discord message buttons (primary action buttons plus a danger Cancel button).
