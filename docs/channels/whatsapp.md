# WhatsApp

WhatsApp runs through Twilio's Messaging API and receives inbound messages over an HTTPS webhook at `/whatsapp` (or `/webhook/twilio`).

## Configuration

::: code-group

```yaml [config.yaml]
channels:
  whatsapp:
    enabled: true
    twilio_account_sid: "AC..."
    twilio_auth_token: "..."
    twilio_phone_number: "+14155238886"
    public_url: ""
    templates:
      availability: "HX..."
      new_collection: "HX..."
      cleaner: "HX..."
      digest: "HX..."
```

```bash [.env]
TWILIO_ACCOUNT_SID=AC...
TWILIO_AUTH_TOKEN=...
TWILIO_PHONE_NUMBER=+14155238886
```

:::

## Setup

1. Enable `channels.whatsapp` and fill in your Twilio Account SID, Auth Token, and WhatsApp sender number.
2. Expose port `5000` over HTTPS with your own reverse proxy, or use the bundled `ngrok` Compose profile (download `ngrok-policy.yml` alongside `docker-compose.yml` first):
   ```bash
   NGROK_AUTHTOKEN=... NGROK_DOMAIN=... docker compose --profile whatsapp up -d
   ```
   The bundled `ngrok-policy.yml` Traffic Policy <Badge type="warning" text="unreleased" /> allows only `POST` requests to `/whatsapp` and `/webhook/twilio` carrying an `X-Twilio-Signature` header and returns `404` for everything else (including `/overseerr` and `/health`) at the ngrok edge.
3. In the Twilio Console, set your WhatsApp sender's inbound webhook (HTTP POST) to `https://<your-domain>/whatsapp`.
4. Add authorized phone numbers in E.164 format under `users`:
   ```yaml
   users:
     - id: "whatsapp:+12345678900"
       role: admin
   ```

::: warning Webhook signature verification
Every POST to `/whatsapp` is checked against `X-Twilio-Signature` using `twilio_auth_token`. Unsigned or mismatched requests return `403`. If your reverse proxy strips `X-Forwarded-Proto` or `X-Forwarded-Host`, set `channels.whatsapp.public_url` to your external base URL (such as `https://bot.example.com`) so signature validation reconstructs the exact URL Twilio signed.
:::

## Meta Content Templates

WhatsApp blocks freeform outbound messages outside the 24-hour customer service window unless they use an approved Meta Content Template. You can configure optional Twilio `HX...` Content SIDs under `channels.whatsapp.templates`:

| Template key | Trigger | Variables passed |
| --- | --- | --- |
| `availability` | Requested movie or show becomes available on Plex | `{{1}}`: Title and year |
| `new_collection` | Admin imports a new Letterboxd collection | `{{1}}`: Collection summary line |
| `cleaner` | Cleaner finishes a run with deletions or newly flagged items | `{{1}}`: Inline run summary |
| `digest` | Scheduled weekly digest | `{{1}}`: Inline movie list, `{{2}}`: Inline TV show list |

Template variables are sanitized automatically to strip newlines, tabs, and repeated spaces that Meta's API rejects. If a template SID is omitted or Twilio returns an error, Projectionist falls back to a standard text message.
