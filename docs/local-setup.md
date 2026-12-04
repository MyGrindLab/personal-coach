# Run Personal Coach locally

You need **Docker Desktop**, running. Nothing else gets installed.

## 1. Telegram (once)
- **@BotFather** → `/newbot` → copy the **bot token**.
- **@userinfobot** → copy **your numeric ID**.

## 2. Settings file
```
cd personal-coach
cp infrastructure/.env.example infrastructure/.env   # skip if it already exists
make gen-key                                         # → ENCRYPTION_KEYS
make gen-webhook-secret                              # → TELEGRAM_WEBHOOK_SECRET
```
Fill in `infrastructure/.env`:
```
TELEGRAM_BOT_TOKEN=<from BotFather>
ADMIN_TELEGRAM_IDS=<your numeric ID>
ALLOWED_TELEGRAM_IDS=<your ID>,<friends' IDs>
ENCRYPTION_KEYS=<make gen-key>
TELEGRAM_WEBHOOK_SECRET=<make gen-webhook-secret>
OPENAI_MODEL=gpt-6.2-astra
POSTGRES_PASSWORD=coach
FRONTEND_PORT=5180
BOT_MODE=webhook
```
- IDs are **digits only**, not usernames.
- Back up `ENCRYPTION_KEYS`. If you lose it, saved keys and health data can't be read.

## 3. HTTPS tunnel
Start your tunnel to **`http://localhost:5180`**. It serves both the Mini App and the bot webhook (`/tg/webhook`).
Put its address in `infrastructure/.env`, with no trailing slash:
```
MINI_APP_URL=https://<your-tunnel-host>
MINI_APP_ORIGIN=https://<your-tunnel-host>
```
(No tunnel of your own? `make tunnel` starts a free Cloudflare one and prints its address.)

## 4. Start
```
make up
make ps              # all services Up / healthy
make logs S=bot      # should show "bot.webhook_set"
```

## 5. Use it
In Telegram, open your bot and send **`/start`**, then connect your keys in the Mini App (button in the chat):
- OpenAI key: platform.openai.com/api-keys
- Garmin key (optional): connect.garmin.com/app/settings/personalApiToken

Then just chat: tell it about your training, ask questions, or say "make me a plan". There's no questionnaire.
Start fresh any time with **`/reset`** (or Mini App → Settings → Start over).

## Everyday
| command | what it does |
|---|---|
| `make up` | start / apply `.env` changes |
| `make down` | stop (data is kept) |
| `make logs S=bot` | logs of one service (`bot`, `api`, `worker`, `frontend`) |
| `make check` | lint + all tests |
| `make clean` | ⚠️ deletes the database |

## When something's wrong
- **Tunnel address changed:** update `MINI_APP_URL` and `MINI_APP_ORIGIN`, then run `make up`. Use `make up`, not `make restart`.
- **Bot is silent:** run `make logs S=bot`. A `bot.idle` line names the missing or wrong setting. Check that your ID is in `ALLOWED_TELEGRAM_IDS`.
- **Mini App shows "Blocked request"** or an error: `MINI_APP_URL` doesn't match the tunnel. Fix it and run `make up`.
- **`localhost:5180` says "Open this app from the bot":** that's normal. The Mini App only works inside Telegram.
- **No tunnel available?** Set `BOT_MODE=polling` and run `make up`. The bot then works without a tunnel, but the Mini App doesn't.
