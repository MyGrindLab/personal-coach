# Personal Coach

A Telegram bot that coaches you toward your training goals. It looks at **how you feel** (what you write to it), **your Garmin data** (pulled through the Garmin Connect Personal API, or from files you upload), and **your medical documents** (a doctor's summary, blood tests). From that it tells you what to do, in plain words, with numbers and a short reason.

- **Who it's for:** the owner and a few invited friends (an allowlist of Telegram IDs). Each user brings **their own** OpenAI API key and Garmin Personal API key, and each user's data is kept separate.
- **Languages:** Russian and English. The language is detected from Telegram and can be switched per user. All bot text and coach replies are in the user's language.
- **Tone (required):** concrete and to the point ("только по делу"), with a short "why" for each piece of advice. No filler and no generic motivation. This applies to every message, including scheduled ones.

> Status: specification only. No component is scaffolded yet. Jira project and Confluence links: see `.claude/docs/project.md` (not filled in yet).

## What the coach does

| When | What the user gets |
|------|--------------------|
| Any time | Answers to questions: short, concrete, with brief reasoning |
| Every morning (user's timezone) | **Morning plan:** readiness (sleep, HRV, Body Battery + how you said you feel) → today's workout → 1–3 concrete actions |
| After each newly synced activity | **Post-workout review:** what went well, what to change next time |
| Every Sunday | **Weekly summary:** training load, progress toward the goal, next week's plan |

Plans follow the user's goals (for example a race, its date and a target time) and adapt to how they feel, their Garmin data, and limits from their medical documents.

## Inputs

1. **Check-ins:** free text about fatigue, pain, mood or sleep, stored per day.
2. **Garmin Connect Personal API** ([docs](https://developer.garmin.com/gc-developer-program/personal/personal-api), [reference client](https://github.com/garmin/connect-personal-api-python))
   - The user creates a key in Garmin Connect → Settings → Personal API Token. Keys expire after 30, 90 or 180 days, or 1 year; the bot warns before expiry.
   - The key is exchanged for a 24 h bearer token at `POST https://personal.connectapi.garmin.com/personalapitoken-service/personal-api/personal-api-key/token` with the header `Authorization: ApiKey <key>`. There's no refresh token, so the bot exchanges the key again.
   - Pull-only (no webhooks): a periodic sync every 1–2 h plus a manual `/sync` command.
   - Data: sleep, HRV, Body Battery, stress, daily heart rate, VO2max, HR zones, steps, weight, SpO2, daily summaries, activities (details plus a ZIP/FIT download).
   - Garmin terms: personal use only, not a public multi-user commercial service. That's why the bot is invite-only.
3. **Garmin files** uploaded to the bot: `.fit`, `.gpx`, `.tcx`, `.csv`, `.zip` (including the full Garmin data export). They go through the same parser as API activity downloads.
4. **Other documents** (PDF, images, text) such as a doctor's summary: text is extracted and used as health context and limits.

## Architecture

```
Telegram ──► backend (Python)
              ├─ bot           — chat, commands, file uploads, check-ins
              ├─ API           — for the Mini App (auth: Telegram WebApp initData)
              ├─ worker        — Garmin sync, file parsing, scheduled messages
              └─ coach         — builds context, calls OpenAI with the user's key
             Postgres          — users, encrypted keys, goals, check-ins, Garmin data, documents
Telegram Mini App (frontend, React + TS) — enter keys, goals, language, timezone, notification schedule, charts
```

| path | what it is | owner agent |
|------|-----------|-------------|
| `frontend/` | Telegram Mini App (React + TypeScript) | `frontend-react` |
| `backend/` | Bot, API, worker/scheduler, coach logic (Python) | `backend-python` |
| `infrastructure/` | docker-compose + Dockerfiles, one service per component | `devops` |
| `Makefile` | the one entry point for everything | `devops` |
| `CHANGELOG.md` | one line per feature/fix | whoever runs the skill |

Frameworks, libraries and commands are chosen when each component is scaffolded, and are then documented in that component's own `CLAUDE.md`.

## Security and privacy
- API keys and health data are **encrypted at rest**, isolated per user, and never logged or committed.
- Keys are entered in the Mini App, not pasted into chat.
- The Telegram allowlist controls who can use the bot.

## Running it

**Short step-by-step guide: [docs/local-setup.md](docs/local-setup.md).**

**Everything runs in Docker.** You don't need node or Python installed on your machine.

```
cp infrastructure/.env.example infrastructure/.env   # once; fill in the <...>
make help          # list the interface
make up            # run the whole stack
make gen-webhook-secret   # value for TELEGRAM_WEBHOOK_SECRET
make tunnel        # optional: HTTPS URL, if you don't run your own tunnel
make check         # lint + test + frontend build — the pre-PR gate, identical to CI
```

Local config lives in `infrastructure/.env` (gitignored; the template is `infrastructure/.env.example`). It is optional for `make check` and CI; `make up` needs at least the Telegram token, the allowlist, and `ENCRYPTION_KEYS` (`make gen-key`). Set `FRONTEND_PORT` there if 5173 is taken.

**Telegram needs HTTPS.** Point one tunnel (your own, or `make tunnel`) at `http://localhost:$FRONTEND_PORT`: it serves the Mini App and the bot webhook (`/tg/webhook`, proxied to the bot). Put its URL in `MINI_APP_URL` and `MINI_APP_ORIGIN`, then `make up`; repeat whenever the tunnel URL changes. `BOT_MODE=polling` skips the webhook.

`infrastructure/` is for local development only for now; production deployment is not set up yet (the Dockerfiles keep their `prod` stages for it).

**First-time setup** (once per clone): run `/mcp` to authenticate Jira/Confluence, and optionally `/install-github-app` for the `@claude` GitHub Action. Then start with `/feature <first task>`.

## Working on it with Claude Code

- `/feature <Jira key | description>` — **architect-led**: design → split → build → test → PR.
- `/fix <Jira key | description>` — **qa-led**: qa-tester reproduces the bug and finds the root cause at file:line → the owning implementer fixes it → PR.
- `/jira-task`, `/analyze-project`, `/docs-update`, `/prod-check` — backlog, audit, Confluence docs, and read-only prod checks.

Subagents: `architect`, `backend-python`, `frontend-react`, `qa-tester`, `devops`. MCP servers: `atlassian` (Jira/Confluence over OAuth) and `playwright` (E2E). Hooks block direct pushes to the main branch and destructive commands, and auto-format edited files.

**Each run leaves behind:** a `CHANGELOG.md` line under `[Unreleased]`, and an agent trace posted as a PR comment (spec: `.claude/docs/run-report.md`).

**Autonomy contract:** `/feature` and `/fix` run on their own between two human gates: (1) you check the test code before the PR opens, and (2) you approve and merge the PR.
