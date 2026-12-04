# Personal Coach — MVP design

Status: design for branch `feat/mvp` (one PR). Source of truth for the spec: `README.md`. This document is the
contract between `backend-python`, `frontend-react`, `devops`, and `qa-tester`. Where it says "MUST", tests check it.

---

## 0. Human-decision items (run proceeds under the stated assumption; flag in the PR)

| # | Decision | Assumption used |
|---|----------|-----------------|
| H1 | OpenAI model id (must support Structured Outputs **and** image input). Cost is on each user's key. | `infrastructure/.env.example` ships `OPENAI_MODEL=<model-id>` as a placeholder; per-user override stored in `credentials.meta.model`. No default is guessed. |
| H2 | Encryption scope at rest. | App-level Fernet for: API keys, Garmin bearer tokens, check-in text, chat messages, document text/summaries, free-text profile health fields, constraint descriptions. Numeric Garmin metrics/activities stay plaintext (queryable for charts); disk encryption is a deployment concern. |
| H3 | Health constraints extracted from documents/answers: apply immediately or after user confirmation? | **Apply immediately** (conservative = safer); user can deactivate one via `/profile` → Health or the Mini App. |
| H4 | Exercise-explanation cache shared across users (generic content, generated with the key of whoever asks first). | Shared, keyed by `(exercise_key, language)`. |
| H5 | Raw uploaded docs/files retained? | **No.** Deleted after parsing; only extracted text (encrypted) / parsed activity data kept. |
| H6 | Garmin response shapes are only partly documented. | Mapping is defensive (all fields optional, raw JSON kept). A human should capture one sanitized real response per endpoint into `backend/tests/fixtures/garmin/`; until then fixtures are hand-written from the reference client. |
| H7 | Onboarding order deviates from the spec list: keys are connected **before** goal intake, because the goal-realism check, document extraction (vision), and plan all need the user's OpenAI key. | As stated. Profile + health questions are deterministic (no LLM) and come first. |
| H8 | Prod deployment (k8s/Argo/hosting). | Out of MVP scope. MVP = local Docker + HTTPS tunnel for Telegram. CI runs `make check`. |

---

## 1. Process model and stack

**One backend image, separate compose services** (repo convention: each component runs separately):

| service | command | role |
|---------|---------|------|
| `postgres` | postgres:16 | data; init script creates `coach` and `coach_test` DBs |
| `migrate` | `alembic upgrade head` (one-shot) | api/bot/worker `depends_on: migrate: service_completed_successfully` |
| `api` | `uvicorn app.api.main:app --host 0.0.0.0 --port 8000` (`--reload` in dev) | Mini App REST API |
| `bot` | `python -m app.bot` | aiogram webhook on `bot:8081` (`POST /tg/webhook`, `GET /tg/healthz`; no host port) or long polling with `BOT_MODE=polling`; single replica |
| `worker` | `python -m app.worker` | periodic ticks + Postgres job-queue consumer; sends Telegram messages |
| `frontend` | Vite dev server :5173, proxies `/api` → `api:8000` and `/tg` → `bot:8081` (prod target: nginx static + `/api` proxy) | Mini App + webhook ingress |
| `tunnel` (profile `tunnel`, optional) | `cloudflare/cloudflared` quick tunnel to `http://frontend:5173` (or named tunnel via `CLOUDFLARED_TUNNEL_TOKEN`); any own tunnel to `localhost:$FRONTEND_PORT` works too | HTTPS for Telegram |

Processes communicate **only through Postgres** (`jobs` table, `SELECT … FOR UPDATE SKIP LOCKED`). Bot and API enqueue
(`/sync`, file parse, document extraction); the worker executes. The worker holds a Postgres advisory lock for its tick loop so a
second replica can't double-send. Uploaded files go to a shared named volume `uploads` mounted at `/data/uploads` in
api, bot, and worker, and are deleted after the parse job.

**Backend libs** (Python 3.12, managed with `uv`, `uv.lock` committed):
- `aiogram` 3: async, routers + middlewares + inline keyboards + WebApp menu button.
- `fastapi`, `uvicorn`, `pydantic` v2, `pydantic-settings`: API + config + all schemas (plan and LLM outputs share Pydantic models).
- `sqlalchemy[asyncio]` 2 + `asyncpg` + `alembic`: async ORM, JSONB, migrations.
- `openai` (official SDK): Structured Outputs with a Pydantic `response_format` (chat completions `parse` or the Responses API equivalent), image input for vision.
- `httpx`: Garmin client written directly (thin, controllable token cache/retry, easy to mock with `respx`). The official `garmin-connect-personal-api-python` package is **reference only** (endpoint paths/params), not a dependency.
- `fitdecode` (FIT), `gpxpy` (GPX), `defusedxml` + stdlib ElementTree (TCX), stdlib `csv`/`zipfile`, `pypdf` (PDF text + embedded images).
- `cryptography`: `MultiFernet` (supports key rotation).
- `structlog`: JSON logs with a redaction processor.
- No scheduler library. Per-user schedules are evaluated by DB-driven asyncio ticks (§6), so APScheduler would only add a second source of truth.
- Dev/test: `pytest`, `pytest-asyncio`, `respx`, `pytest-socket` (blocks all network except `postgres`), `ruff` (lint+format), `mypy`.

**Frontend libs**: Vite + React 18 + TS (strict), `react-router` (HashRouter, because Telegram passes launch data in the URL),
`@tanstack/react-query`, `i18next` + `react-i18next`, `recharts`, the official `telegram-web-app.js` script + a small typed
wrapper `src/telegram.ts` (chosen over `@telegram-apps/sdk` to avoid its frequent breaking majors; also easy to stub
in tests/E2E). Tests: `vitest` + `@testing-library/react` + `msw`. Lint: `eslint` + `prettier` + `tsc --noEmit`.

---

## 2. Backend package layout (`backend/`)

```
backend/
  pyproject.toml  uv.lock  alembic.ini  CLAUDE.md
  alembic/                      env.py (async), versions/0001_initial.py
  src/app/
    config.py                   Settings (pydantic-settings), single source of env vars
    logging.py                  structlog setup + secret/PII redaction
    crypto.py                   MultiFernet encrypt/decrypt; SQLAlchemy EncryptedText/EncryptedJSON TypeDecorators
    i18n/                       t(key, lang, **kw); locales/{en,ru}/{common,onboarding,coach,errors}.json
    db/                         base.py, session.py, models/*.py (one file per aggregate)
    domain/                     services, no Telegram/HTTP imports
      users.py  allowlist.py  profile.py  onboarding.py (state machine)
      goals.py  checkins.py  readiness.py  notifications.py
      health/   safety.py (red-flag guard)  constraints.py
      plans/    schema.py (Pydantic plan schema)  validate.py (hard filter)  service.py
    llm/        base.py (LLMClient Protocol + errors)  openai_client.py  fake.py  factory.py
    garmin/     base.py (GarminClient Protocol + errors)  client.py (httpx)  fake.py  mapping.py  sync.py
    ingest/     fit.py gpx.py tcx.py csv_.py zip_.py  activities.py (normalize+dedupe)  documents.py (pdf/image/text)
    coach/      prompts.py (system prompt + per-purpose templates)  context.py (ContextBundle)  service.py
                (chat_reply, assess_goal, generate_plan, adjust_today, morning, review, weekly, explain_exercise, extract_document)
    notify/     base.py (Notifier Protocol)  telegram.py (aiogram Bot.send_*)  fake.py
    jobs/       queue.py (enqueue/claim/complete/fail, backoff)  handlers.py (kind → handler)
    api/        main.py  auth.py (initData)  deps.py  errors.py  schemas.py
                routes/{me,credentials,profile,goals,plan,metrics,activities,health,uploads,sync,jobs,readiness}.py
    bot/        __main__.py  middlewares.py (allowlist, user, i18n, safety)  keyboards.py
                routers/{start,onboarding,profile,commands,chat,files,callbacks,admin}.py
    worker/     __main__.py  ticks.py (sync, notifications, key_expiry)  runner.py (queue consumer)
  tests/        unit/  integration/ (real Postgres `coach_test`)  fixtures/{garmin/*.json, files/*.fit|gpx|tcx|csv|zip|pdf|png}
```

Rules: handlers (bot routers, API routes) stay thin and call `domain/` or `coach/`. Providers are constructed only through
`llm/factory.py`, the `garmin/` factory, and `notify/`. Tests override these three seams, and **no test may hit OpenAI, Garmin, or Telegram**
(`pytest-socket` enforces it). A unit test checks that every i18n key exists in both en and ru.

---

## 3. Data model (migration `0001_initial`, all tables; `_enc` = Fernet-encrypted column)

| table | key columns |
|-------|-------------|
| `users` | id PK, telegram_id BIGINT UNIQUE, first_name, language (`en`/`ru`), timezone (IANA, default `UTC`), morning_time TIME default 07:00, weekly_summary_time TIME default 19:00, weekly_summary_enabled bool, onboarding_state, onboarding_step, is_admin, training_hold bool, training_hold_reason, created_at |
| `allowlist` | telegram_id PK, invited_by (user id; null = env), created_at. IDs in env `ALLOWED_TELEGRAM_IDS` + `ADMIN_TELEGRAM_IDS` are allowed without a row. |
| `profiles` | user_id PK/FK, data JSONB (non-sensitive: age, sex, height_cm, weight_kg, sports[], experience, weekly_volume{hours,km}, availability{days[], minutes, preferred_time}, equipment[], location, skipped[]), health_enc (EncryptedJSON: injuries, health_issues, medications, preferences), meta JSONB (conversation bookkeeping, never shown: asked{topic: time}, pending; migration `0003`), updated_at |
| `health_constraints` | id, user_id, kind (`max_hr_zone`, `max_hr_bpm`, `max_rpe`, `max_session_min`, `no_impact`, `avoid_tag`, `avoid_exercise`, `no_training`), value JSONB, description_enc, source (`profile`/`document`/`chat`/`manual`), document_id NULL, active bool, created_at |
| `documents` | id, user_id, filename, mime, status (`queued`/`done`/`failed`), text_enc, summary_enc, created_at |
| `credentials` | (user_id, provider `openai`/`garmin`) PK, secret_enc, last4, status (`valid`/`invalid`/`expired`), meta JSONB (openai `model`; garmin `key_expires_at`), bearer_enc, bearer_expires_at, last_error, updated_at |
| `sync_state` | user_id PK, last_sync_at, last_success_at, last_error, backfill_done bool, activities_cursor |
| `goals` | id, user_id, status (`draft`/`proposed`/`active`/`archived`), sport, description, target JSONB {distance_km?, target_time_s?, event_date?, metric?}, assessment JSONB {realistic, reason, adjusted_target}, created_at |
| `plans` | id, user_id, goal_id, version int, status (`proposed`/`active`/`superseded`), body JSONB (Plan schema §5.6), created_at, accepted_at |
| `plan_sessions` | id, plan_id, user_id, date, payload JSONB (Session), status (`planned`/`done`/`skipped`/`modified`), activity_id NULL; index (user_id, date) |
| `exercise_explanations` | (exercise_key, language) PK, content JSONB, created_at |
| `checkins` | id, user_id, local_date, text_enc, parsed JSONB {fatigue, soreness, mood, sleep_quality: 1–10 or null, pain_locations[]}, red_flag bool, created_at |
| `daily_metrics` | (user_id, date) PK, sleep_s, sleep_score, hrv_avg, hrv_status, bb_max, bb_min, resting_hr, stress_avg, steps, vo2max, weight_kg, spo2_avg, raw JSONB, updated_at |
| `activities` | id, user_id, source (`garmin`/`upload`), external_id, start_time timestamptz, sport, duration_s, distance_m, avg_hr, max_hr, avg_speed, elev_gain_m, training_load, aerobic_te, anaerobic_te, hr_zone_s JSONB, laps JSONB, raw JSONB, file_sha256, reviewed_at; UNIQUE(user_id, source, external_id), UNIQUE(user_id, file_sha256); cross-source dedupe = same sport and start_time within ±60 s |
| `physiology` | user_id PK, max_hr, resting_hr, lthr, hr_zones JSONB (5 zones, bpm bounds), source, updated_at |
| `messages` | id, user_id, role (`user`/`assistant`), kind (`chat`/`morning`/`review`/`weekly`/`onboarding`), content_enc, created_at |
| `jobs` | id, user_id, kind, payload JSONB, status (`queued`/`running`/`done`/`failed`), attempts, run_after, last_error, created_at; index (status, run_after) |
| `sent_notifications` | (user_id, kind, key) PK, sent_at: idempotency for morning/weekly/expiry/review (`key` = local date, activity id, …) |
| `safety_events` | id, user_id, source (`chat`/`checkin`/`onboarding`/`document`), matched (rule ids, never the text), created_at |

Only task T1 creates `0001_initial`. A later task that needs a schema change adds a new revision on top of the current head; only one backend task at a time may touch `alembic/versions/`.

---

## 4. Mini App ↔ API contract (`/api/v1`, JSON, same origin via proxy)

**Auth:** every request except `GET /healthz` sends `Authorization: tma <Telegram.WebApp.initData>`.
Server (`api/auth.py`): parse it as a query string and remove `hash`. The data-check string is the remaining `key=value` pairs sorted by key and
joined by `\n`. `secret = HMAC_SHA256(key=b"WebAppData", msg=BOT_TOKEN)`. The request is valid iff `hmac.compare_digest(hex(HMAC_SHA256(secret, dcs)), hash)`
and `now - auth_date <= INITDATA_MAX_AGE_S` (default 86400). `user.id` must also be allowlisted AND have a `users` row
(created by the bot on `/start`); otherwise 403 `not_allowed` / 403 `start_bot_first`.

**Errors:** `{"error": {"code": str, "message": str}}`. Codes: `unauthorized` 401, `not_allowed`/`start_bot_first` 403, `not_found` 404,
`garmin_not_connected` 409, `validation_error` 422 (+`fields`), `invalid_key` 422, `payload_too_large` 413, `upstream_unavailable` 502. Secrets are never returned, only `last4`.

| method + path | request | response 2xx |
|---------------|---------|--------------|
| `GET /healthz` | – | `{"status":"ok"}` (checks DB) |
| `GET /me` | – | `Me` = `{user:{telegram_id, first_name, language, timezone, morning_time:"HH:MM", weekly_summary_enabled, weekly_summary_time, onboarding_state, training_hold}, connections:{openai:{status:"missing"\|"valid"\|"invalid", last4, model}, garmin:{status:"missing"\|"valid"\|"invalid"\|"expired", last4, key_expires_at:"YYYY-MM-DD"\|null, days_left, last_sync_at, last_error}}}` |
| `PATCH /me/settings` | any of `{language, timezone (IANA, validated with zoneinfo), morning_time, weekly_summary_enabled, weekly_summary_time}` | `Me` |
| `POST /me/reset` | `{scope:"start_over"\|"delete_all"}` | `start_over`: 200 `Me` (coaching data wiped; account, keys, Garmin data kept). `delete_all`: 204 (everything incl. the user row; the allowlist entry stays). 422 on any other scope. Same domain functions as the bot's `/reset` (`domain/reset.py`) |
| `PUT /credentials/openai` | `{api_key, model?}` | `{status:"valid", last4, model}`. Validated with `LLMClient.validate_key()`; 422 `invalid_key` |
| `DELETE /credentials/openai` | – | 204 |
| `PUT /credentials/garmin` | `{api_key, key_expires_at:"YYYY-MM-DD"}` | `{status:"valid", last4, key_expires_at}`. Validated by a token exchange; on success enqueues `garmin_sync{backfill_days:28}`; 422 `invalid_key`, 502 `upstream_unavailable` |
| `DELETE /credentials/garmin` | – | 204 |
| `POST /sync` | – | 202 `{job_id}`; 409 `garmin_not_connected` |
| `POST /uploads` | multipart `file` (≤ `MAX_UPLOAD_MB`, default 200; .fit .gpx .tcx .csv .zip .pdf .png .jpg .jpeg .txt) | 202 `{job_id, kind:"activity_import"\|"document"}`. This path exists because bot file downloads are capped at 20 MB and full Garmin exports are larger. |
| `GET /jobs/{id}` | – | `{id, kind, status, last_error}` |
| `GET /profile` | – | `{data:{…§3 profiles.data}, health:{injuries, health_issues, medications, preferences}, skipped:[]}` |
| `PATCH /profile` | partial of the same | same as GET; health edits enqueue constraint re-extraction |
| `GET /health/constraints` | – | `[{id, kind, value, description, source, active}]` |
| `PATCH /health/constraints/{id}` | `{active: bool}` | the constraint |
| `GET /goals/active` | – | `Goal` `{id, status, sport, description, target, assessment}`, or 404 |
| `GET /plan/sessions?from=&to=` (≤ 42 days) | – | `[{id, date, status, session: Session}]` |
| `GET /metrics/daily?from=&to=` (≤ 180 days) | – | `[{date, sleep_h, sleep_score, hrv_avg, hrv_status, bb_max, bb_min, resting_hr, stress_avg, steps, vo2max, weight_kg}]` (nulls allowed) |
| `GET /metrics/weekly-load?weeks=12` | – | `[{week_start, duration_min, distance_km, sessions, training_load}]` |
| `GET /activities?limit=20&before=<iso>` | – | `[{id, start_time, sport, duration_s, distance_m, avg_hr, training_load}]` |
| `GET /readiness/today` | – | `{date, score: 0–100 or null, label:"high"\|"moderate"\|"low"\|"unknown", factors:[{name, value, baseline, effect}]}` |

The frontend mirrors these as TS types in `frontend/src/api/types.ts` and the backend as Pydantic models in `api/schemas.py`. Any drift between them is a bug.

---

## 5. Coach design

### 5.1 Chat-first onboarding (`domain/onboarding.py`; state in `users.onboarding_state` + `onboarding_step`, bookkeeping in `profiles.meta`)
States: `new` (no valid OpenAI key) → `chatting` (key, no accepted plan) → `active` (a plan was accepted). Migration `0003` mapped the old questionnaire states (ACTIVE → active, PLAN_PROPOSED → chatting, earlier → chatting with a valid key, else new).
- No questionnaire. `/start` sends three short lines (who I am, not a doctor, what I do). Without a valid key it adds one WebApp button "Connect OpenAI key" (`/#/connect`); free text then gets a short "the coach needs your key" reply with the same button and nothing is stored. Files still work: activity imports run; documents are deferred until the key exists.
- Key saved in the Mini App → the API enqueues `onboarding_advance` (only for `new`), which moves to `chatting`, releases deferred documents, enqueues `constraints_extract` for stored health text, and sends "Connected, just write to me". The same transition happens if the user writes first.
- With a key, all free text goes to `coach.chat_reply` (red-flag guard first). One structured call returns the reply + check-in + `profile_updates` (only explicitly stated facts; health fields go to `health_enc`, run the guard once, and enqueue `constraints_extract`, not on a match) + `intent` (`none | wants_plan | sets_goal | plan_change`) + the follow-up topic it asked, declined topics, and whether it suggested Garmin. The prompt: answer what was asked, at most ONE follow-up question and only when it changes the advice, never re-ask what's in the profile / already asked / declined, mention Garmin at most once.
- `sets_goal` → `assess_goal` → Accept adjusted / Keep mine / Rephrase. `wants_plan` (or an accepted goal) → no goal: ask for it once; health unknown and not asked: ask once ("…or say 'none'"), `meta.pending=plan`; the next message resolves it ("none"/"skip" without an LLM call, health facts, or anything else drops the pending plan); then `generate_plan` with a conservative-intensity note when health is none/declined/unknown → Accept / Change… / exercise buttons. Accept → `active`. `plan_change` → regenerate with the message as the change request (an active plan keeps running until a new one is accepted).
- `onboarding_step`: `edit:<key>` (`/profile` field edit), `checkin`, `goal` (after `/goal` or Rephrase), `plan_change` (after "Change…"), `reset:<ts>` (`/reset` confirmation).
- `/profile` (any state): facts + one button per field; tapping one asks that single field (the user chose it). Health edits re-run constraint extraction. `/goal` asks for a new goal; `/plan` shows the week (or the pending proposal).
- `/reset`: Start over / Delete all my data / Cancel; the confirm is valid for 10 minutes and only from the latest prompt. Start over wipes the coaching side (profile+meta, goals, plans, sessions, check-ins, chat, constraints, documents and their files, safety events, sent notifications, non-running coaching jobs) and clears the hold; keeps the account, keys, Garmin data. Delete all removes the user row (cascade) and their uploads; the allowlist entry stays.

### 5.2 Message routing (bot)
Middlewares, in order: allowlist (non-allowed users get one localized "invite only" reply and nothing is stored) → user load/create → i18n → **safety guard**.
Free text: a pending step (profile edit, check-in, goal, plan change) handles it; otherwise without a valid OpenAI key → "connect your key"; otherwise → `coach.chat_reply` + the intent handling of 5.1. Files: `.fit/.gpx/.tcx/.csv/.zip` → `activity_import` job; `.pdf/.txt`/photos/images → `document` job; >20 MB → reply with a link to the Mini App Upload page.
Commands: `/start /profile /goal /plan /today /checkin /sync /lang /help /clearhold /reset`, plus `/invite <telegram_id>` (admin only).

### 5.3 Red-flag guard (`domain/health/safety.py`): deterministic, runs BEFORE any LLM call
- Normalize (lowercase, `ё→е`, collapse spaces), then match curated RU+EN regex stems: chest pain/pressure, fainting/loss of consciousness, shortness of breath at rest, palpitations/irregular heartbeat, severe dizziness, one-sided numbness/weakness/slurred speech, coughing blood, dark/cola-coloured urine after exercise, sudden severe headache. No negation handling (false positives are acceptable).
- On a match: no LLM call. Send a fixed localized message (stop training, see a doctor, call emergency services if acute), set `users.training_hold=true`, and write `safety_events` (rule ids only). While on hold, the morning plan and weekly plan are replaced by a short hold reminder. Chat still answers, but the system prompt says "no training prescriptions". `/clearhold` or the button "Checked by a doctor / false alarm" clears the hold.
- Applies to chat, check-ins, onboarding health answers, and extracted document text. For documents it creates a `no_training` constraint and notifies the user, but doesn't block the upload.

### 5.4 Context assembly (`coach/context.py` → `ContextBundle`, rendered as compact text blocks, budget about 6k tokens)
System prompt (`prompts.py`): role = personal endurance/strength coach, not a doctor; reply in `{language}`; concrete, with numbers and at most one short "why" per piece of advice; no filler or motivation; never exceed HARD constraints; never diagnose. Then these blocks, listed by priority (truncation drops from the bottom first):
1. HARD health constraints (verbatim, always included) + the training_hold flag.
2. Profile summary (non-skipped fields).
3. Active goal + assessment + days to the event.
4. Today's readiness (deterministic, `domain/readiness.py`: HRV vs 7-day baseline, sleep hours/score, BB max, RHR vs baseline, latest check-in → score + factors).
5. Plan: current week's sessions + today.
6. Last 14 days of `daily_metrics` as a compact table.
7. Last 10 activities (sport, date, duration, distance, avg HR, load, zone split).
8. Last 7 check-ins (parsed + short text).
9. Document summaries (≤ 800 chars each, at most 3).
10. Last 20 chat messages.

### 5.5 LLM layer (`llm/base.py`)
```
class LLMClient(Protocol):
    async def text(self, messages: list[Msg], *, purpose: Purpose) -> str
    async def structured(self, messages: list[Msg], schema: type[T], *, purpose: Purpose) -> T
    async def image_to_text(self, image: bytes, mime: str, *, purpose: Purpose) -> str
    async def validate_key(self) -> None
errors: LLMAuthError, LLMQuotaError, LLMUnavailable, LLMRefusal
```
`factory.for_user(user)` decrypts the user's key and returns an `OpenAIClient`. Tests inject `FakeLLM`, which returns canned responses per `Purpose` and records calls so tests can assert on prompts.
`LLMAuthError`/`LLMQuotaError` → credential marked `invalid` and the user is told to update the key in the Mini App. Scheduled messages then fall back to a deterministic template (readiness numbers + planned session).
Purposes and output schemas: `chat_reply → ChatReply{reply, checkin: CheckinExtract|null, plan_change_request: bool}`, `goal_assessment → GoalAssessment`, `plan_generate → Plan`, `plan_adjust_day → Session`, `morning/review/weekly → text`, `exercise_explain → ExerciseExplanation{how_to, sets_reps, cues[], mistakes[], easier, harder}`, `doc_extract → DocExtract{summary, conditions[], constraints[], red_flags[]}`, `constraints_extract → ConstraintProposals{items[]}`.
Structured Outputs strict mode requires every field to be present, so optional values are expressed as nullable. The schemas in `plans/schema.py` follow that rule.

### 5.6 Plan schema + hard filter (`domain/plans/`)
`Plan{title, rationale, phases[{name, weeks, focus}], weeks[{index, start_date, focus, sessions[Session]}]}`
`Session{date, sport, type(easy|long|interval|tempo|strength|mobility|rest|cross), title, duration_min, intensity{hr_zone 1–5|null, pace_min_km{from,to}|null, rpe 1–10|null}, blocks[{kind warmup|main|cooldown, description, repeats|null, exercises[Exercise]}], why}`
`Exercise{exercise_key (snake_case EN slug ≤ 40 chars), name (localized), sets|null, reps|null, duration_s|null, rest_s|null, load_hint|null, tags[impact|spinal_load|overhead|jumping|high_intensity|heavy_lifting|balance]}`
Generation: detailed sessions only for the next 2 weeks; later weeks are a phase outline. The Sunday weekly job generates the next week's sessions (applied automatically, with a "Change" button).
`validate.py` is deterministic and MUST run on every generated or adjusted session. It flags violations of active constraints: zone above max, RPE above max, duration above max, banned tags/exercises, and any non-rest session while `no_training` or a hold is active. It also flags sessions on days outside the user's availability. On violations the LLM gets one re-ask that lists them. Sessions that still violate are replaced by `rest`/`mobility` with `why` naming the constraint.

### 5.7 Exercise explanations
Each session message carries inline buttons "How to: <name>" (callback `ex:<exercise_key>`, within Telegram's 64-byte callback limit). Look up `exercise_explanations(key, lang)`; on a miss, call `exercise_explain`, store the result, and reply.

### 5.8 Garmin
`GarminClient` Protocol: `exchange_token(api_key) -> (bearer, expires_at)`, `daily_sleep(date)`, `hrv(date)`, `body_battery(start, end)`, `daily_summaries(start, end)`, `stress(start, end)`, `activities(start, end | cursor)`, `activity(id)`, `activity_fit(id) -> bytes` (ZIP → FIT), `hr_zones()`, `vo2max(start, end)`, `profile_settings()`. Base URL comes from `GARMIN_API_BASE`.
Token: cached encrypted in `credentials`; re-exchanged when less than 10 min is left, or once on a 401. A 401/403 on the exchange sets status `invalid` and notifies the user once. 429/5xx → exponential backoff and job retry (max 5 attempts).
`sync.py`: calls are sequential per user, with a global concurrency of 2. The window is the last 3 days (sleep data arrives late) or `backfill_days`. For each new activity: details + FIT → `ingest/fit.py` (laps, HR zones) → upsert. If it isn't a backfill and the activity started within the last 48 h, enqueue `post_workout_review`. A new activity is matched to the `plan_sessions` row with the same date and sport, which becomes `done`.

---

## 6. Worker: ticks and jobs
Ticks are asyncio loops that run under the advisory lock:
- `sync_tick` every 10 min: enqueue `garmin_sync` for users with valid Garmin credentials whose `last_sync_at` is older than `GARMIN_SYNC_INTERVAL_MIN` (90).
- `notify_tick` every 5 min, per `active` user (accepted plan, not blocked) in their local timezone: morning (local time ≥ morning_time and no `sent_notifications(morning, date)`) → `morning` job; Sunday at or after weekly_summary_time → `weekly`; Garmin key `days_left ∈ {7,3,1,0}` → `key_expiry` (key `exp:<date>:<n>`). `post_workout_review` (enqueued by the sync/import) needs only state ≠ `new` and a valid OpenAI key, so `chatting` users get reviews too.

Job kinds: `garmin_sync`, `activity_import`, `document`, `morning`, `post_workout_review`, `weekly`, `key_expiry`, `onboarding_advance`. The `morning` job runs a quick sync first if the last sync is older than 60 min, then computes readiness; if readiness is low or the check-in reports pain it calls `adjust_today`, validates the result, and sends the message with exercise buttons.
Idempotency: the `sent_notifications` row is inserted in the same transaction that marks the job done. The Telegram send happens before the commit, so a crash can cause a duplicate message but never a missed one.
`/sync` while a `garmin_sync` job for that user is queued or running reuses that job.

## 7. Ingest
- FIT (fitdecode): session/lap/record → summary, laps, and HR-zone seconds computed from `physiology.hr_zones`.
- GPX/TCX: track points → duration, distance, HR.
- CSV: header map for the Garmin Connect activities export; any other CSV is rejected with a message.
- ZIP: iterate, including nested zips, and import `.fit/.gpx/.tcx`. Limits: ≤ 5000 entries, ≤ 2 GB uncompressed, plus a compression-ratio guard.
- Dedupe by sha256 and by the ±60 s rule.
- Documents: PDF → pypdf text; pages with no text → embedded images → vision; images → vision; text files as is. Then `doc_extract` → summary + constraints, and the red-flag guard runs on the text.

## 8. Security and observability
`MultiFernet(ENCRYPTION_KEYS)`: the first key encrypts, all keys decrypt. Logs: structlog JSON that redacts `api_key|authorization|token|initData|secret` and never logs message or document text. initData is validated on every request. CORS allows only `MINI_APP_ORIGIN` (in practice requests are same-origin). Upload size and extension are checked in both the API and the bot. `GET /healthz` checks the DB.

---

## 9. Infrastructure

Files:
- `infrastructure/docker-compose.yml`, with the `tunnel` service behind `profiles: [tunnel]`.
- `infrastructure/backend/Dockerfile`: targets `dev` and `prod`, `uv sync --frozen`, non-root user, `src` mounted in dev.
- `infrastructure/frontend/Dockerfile`: `dev` = node + Vite; `prod` = build → nginx with the `/api` proxy (`infrastructure/frontend/nginx.conf`). The `prod` stages are kept for later; `infrastructure/` currently covers local setup only (no prod overlay, no prod CI build).
- `infrastructure/postgres/init.sql`: creates `coach_test`.
- `infrastructure/docker-compose.check.yml`: overlay for the gate (`lint`, `test`, `build-frontend`, `fmt`, `check`). The Makefile runs it as project `personal-coach-check` with no `--env-file` and `env_file` reset, so the gate never reads `infrastructure/.env` and behaves like CI (own test postgres volume, default credentials).

Local config is `infrastructure/.env` (gitignored; `cp infrastructure/.env.example infrastructure/.env`). Compose uses `env_file: { path: ./infrastructure/.env, required: false }`, and the Makefile adds `--env-file infrastructure/.env` for `${...}` interpolation only when the file exists, so `make check` works in CI without it. Test settings default to safe dummy values.

`infrastructure/.env.example` (every value is either a placeholder or a non-secret default):
`TELEGRAM_BOT_TOKEN=<from BotFather>` `ADMIN_TELEGRAM_IDS=<comma-separated ids>` `ALLOWED_TELEGRAM_IDS=<comma-separated ids>` `MINI_APP_URL=<https://… tunnel url>`
`ENCRYPTION_KEYS=<output of make gen-key>` `POSTGRES_USER=coach` `POSTGRES_PASSWORD=coach` (local default; applies only to a fresh volume) `POSTGRES_DB=coach` `DATABASE_URL=postgresql+asyncpg://coach:<…>@postgres:5432/coach`
`OPENAI_MODEL=<model id with structured outputs + vision>` `GARMIN_API_BASE=https://personal.connectapi.garmin.com` `GARMIN_SYNC_INTERVAL_MIN=90`
`INITDATA_MAX_AGE_S=86400` `MINI_APP_ORIGIN=<https://…>` `BOT_MODE=webhook` `TELEGRAM_WEBHOOK_SECRET=<output of make gen-webhook-secret>` `# WEBHOOK_BASE_URL=` (defaults to `MINI_APP_URL`) `MAX_UPLOAD_MB=200` `UPLOAD_DIR=/data/uploads` `LOG_LEVEL=INFO` `CLOUDFLARED_TUNNEL_TOKEN=<optional, for a stable URL>`.

Makefile bodies. Variables: `COMPOSE := docker compose -f infrastructure/docker-compose.yml --project-directory .` and `RUN := $(COMPOSE) run --rm`.
- `up`: everything except the tunnel. `up-backend`: postgres, migrate, api, bot, worker. `up-frontend`: frontend only (the `/api` proxy just errors without the api).
- `down`, `ps`, `logs`, `build`, `rebuild`, `clean`: standard compose commands.
- `sh-backend`: shell in the api container. `sh-frontend`: shell in the frontend container.
- `test-backend`: one-shot api container with `DATABASE_URL` pointed at `coach_test`; it runs `alembic upgrade head` and then the `pytest` suite.
- `test-frontend`: one-shot frontend container running the `test` npm script (`vitest` in run mode).
- `lint-backend`: `ruff check`, `ruff format --check`, `mypy src`.
- `lint-frontend`: the `lint` and `typecheck` npm scripts, plus `prettier --check`.
- `fmt`: ruff format + `ruff check --fix` + `prettier --write`.
- `migrate`: run the `migrate` service.
- New targets: `migration M=<msg>` (alembic autogenerate), `lock-backend` (`uv lock` in a container), `lock-frontend` (regenerate `package-lock.json` in a container), `gen-key` (prints a Fernet key), `gen-webhook-secret` (prints a 48-char `TELEGRAM_WEBHOOK_SECRET`), `tunnel` (optional: start the tunnel profile and print the URL from its logs), `e2e` (stack up with the E2E bot token).
- `check` stays `lint test`. CI: `.github/workflows/ci.yml` runs `make check` on every PR.

Dev HTTPS: one tunnel to the frontend (your own, pointed at `http://localhost:$FRONTEND_PORT`, or the optional `make tunnel`) serves both the Mini App and the bot webhook: Vite proxies `/api` → `api:8000` and `/tg` → `bot:8081`, so Telegram posts to `<tunnel>/tg/webhook` (the frontend gets `BOT_PROXY_TARGET`, `MINI_APP_URL`, `WEBHOOK_BASE_URL` from compose; `allowedHosts` comes from `MINI_APP_URL`). Put the URL in `MINI_APP_URL`/`MINI_APP_ORIGIN` in `infrastructure/.env` and run `make up`; at startup the bot sets the menu button and registers the webhook (with `TELEGRAM_WEBHOOK_SECRET`) at `WEBHOOK_BASE_URL` (default `MINI_APP_URL`). Re-run `make up` whenever the tunnel URL changes. `BOT_MODE=polling` needs no inbound URL. The bot's compose healthcheck probes `/tg/healthz` only in webhook mode and treats "not listening" (idle without a token, E2E) as healthy.

---

## 10. Frontend (`frontend/`)
`src/telegram.ts`: typed wrapper for initData, user language, theme params, MainButton, BackButton, `ready()`/`expand()`. `src/api/{client.ts,types.ts,hooks.ts}`: fetch with the `tma` header and parsing of the error shape. `src/i18n/{en,ru}.json`: language from `/me`, falling back to Telegram's `language_code`. Styling uses Telegram theme CSS variables.
Pages (HashRouter):
- `/` Dashboard: readiness card, today's session, connection banners, hold banner.
- `/connect`: OpenAI key form; Garmin key form with a guide and an expiry select (30/90/180/365 days from the creation date → computed `key_expires_at`); statuses, delete, and "Sync now".
- `/settings`: language, timezone (auto-detected via `Intl`, editable select), morning time, weekly summary toggle and time.
- `/charts`: 30/90-day sleep, HRV, Body Battery, RHR; 12-week load (recharts).
- `/plan`: week view of sessions.
- `/upload`: file upload + job status polling.
- `/profile`: view/edit profile + health-constraint toggles.

Opened outside Telegram (no initData) → an "Open from the bot" screen. Every async surface has loading, empty, and error states.

---

## 11. Task list (owner · files · done when)
Parallel groups: **A** = {T1, T2, T3} → **B** = {T4, T5, T7} after T1 (and T2, to run anything) → **C** = {T6 after T7, T9 after T4} → **D** = T8 after T5 + T7 → **E** = T10.
Same-agent tasks within a group run as separate instances on disjoint files. Only T1 writes `alembic/versions/` unless a task says otherwise.

- **T1 backend-python: scaffold + schema + seams.** Files: `backend/pyproject.toml`, `uv.lock` (via `make lock-backend`), `alembic*`, `src/app/{config,logging,crypto}.py`, `i18n/`, `db/`, `llm/{base,fake,factory}.py`, `garmin/{base,fake}.py`, `notify/*`, `jobs/queue.py`, `api/main.py` (/healthz), `bot/__main__.py` and `worker/__main__.py` stubs, `tests/conftest.py` (pytest-socket, test DB, fake factories), `backend/CLAUDE.md`. Done: all §3 tables in `0001_initial`; crypto round-trip + key-rotation tests; i18n parity test; backend half of `make check` green; `make up-backend` runs all three services healthy.
- **T2 devops: infra + Makefile + CI.** Files: `infrastructure/**`, `Makefile`, `infrastructure/.env.example`, `.github/workflows/ci.yml`. Inputs: §1, §9; entrypoints `app.api.main:app`, `python -m app.bot`, `python -m app.worker`; `backend/alembic.ini`; frontend npm scripts `dev`, `build`, `test`, `lint`, `typecheck`. Done: every Makefile target has a body; `make check` runs with no `.env`; `make up` starts postgres/migrate/api/bot/worker/frontend; `make tunnel` prints an https URL; `make gen-key` works.
- **T3 frontend-react: full Mini App UI on mocks.** Files: `frontend/**` (incl. `package.json`, lockfile generated in a container, `frontend/CLAUDE.md`). Inputs: §4 contract, §10. Done: all pages built against `msw` handlers that implement §4; vitest tests for API-client error parsing, Connect form validation, Settings save, charts rendering with nulls, and the non-Telegram fallback; lint + typecheck green.
- **T4 backend-python: API.** Files: `src/app/api/**`. Done: initData validator with Telegram-spec test vectors (valid, bad hash, expired, not allowlisted, no user row); every §4 endpoint and error code; credential PUTs validated through the fakes; upload size/extension checks + job enqueue; integration tests on `coach_test`.
- **T5 backend-python: Garmin + ingest + queue consumer.** Files: `src/app/garmin/{client,mapping,sync}.py`, `src/app/ingest/**`, `jobs/handlers.py` (sync/import/document-parse handlers), `worker/runner.py`, `tests/fixtures/**`. Done: respx tests for token caching, re-exchange on 401, invalid key, and 429 backoff; mapping from fixtures to `daily_metrics`/`activities`; fit/gpx/tcx/csv/zip parsers (incl. nested zips and the zip-bomb guard) with dedupe; job claim with SKIP LOCKED + retry tests.
- **T7 backend-python: coach layer + safety + plans.** Files: `src/app/coach/**`, `domain/{health/**,plans/**,readiness,goals,checkins}.py`, `llm/openai_client.py`. Done: table-driven RU/EN red-flag tests (positives + safe phrases); a context-assembly test asserting constraints are always present and truncation order holds; plan-validator tests for every constraint kind + re-ask + fallback to rest; FakeLLM tests for assess_goal, generate_plan, explain_exercise cache hit/miss, doc_extract → constraints; LLMAuthError → degraded template.
- **T6 backend-python: bot** (after T7). Files: `src/app/bot/**`, `domain/{onboarding,profile,allowlist,users}.py`. Done: middleware order per §5.2; state-machine tests (every transition, skip, re-ask on invalid input, CONNECT advance, GOAL_CONFIRM branches, plan accept → ACTIVE); `/profile` single-field edit; file routing by extension and the 20 MB limit; admin `/invite`; a non-allowlisted user gets one reply and nothing is stored; hold + `/clearhold`.
- **T9 frontend-react: wire to the real API** (after T4). Files: `frontend/src/api/**`, Vite proxy config. Done: TS types match `api/schemas.py` 1:1 (any drift listed); the app works in Telegram through `make up` + `make tunnel`; msw handlers kept for tests.
- **T8 backend-python: scheduled flows** (after T5 + T7). Files: `worker/ticks.py`, `jobs/handlers.py` (morning/review/weekly/key_expiry/onboarding_advance), `domain/notifications.py`. Done: timezone-aware due-time tests (DST; users at UTC+14 and UTC−10); idempotency (two ticks → one message); a hold suppresses plans; a review is triggered once per new activity; the weekly job creates next-week sessions that pass the validator; expiry warnings at 7/3/1/0 days.
- **T10 qa-tester: test strategy + E2E** (after everything else). Files: `backend/tests/**` (gaps only), `frontend/src/**/*.test.tsx`, `e2e/` specs. Strategy: unit (safety, validator, readiness, parsers, crypto, initData) → integration (API on `coach_test`, job queue, sync with respx, onboarding through the bot handlers with fake Notifier/LLM) → Playwright E2E against `make e2e`, with a `window.Telegram` stub injected via `addInitScript` and initData signed with the E2E bot token (Connect → Settings → Charts → Upload). Done: `make check` green; a report on coverage of the §5.3/§5.6 invariants; no test opens a socket outside the compose network.

The `/feature` runner adds the CHANGELOG line (`Added`) before the PR.

---

## Rationale (for the PR trace)
Postgres is the only shared state. One backend image runs as separate `api`/`bot`/`worker` services that talk through a `jobs` table and DB-driven ticks, and the Mini App talks to `api` through the `/api/v1` contract authenticated by Telegram initData. Safety is deterministic code on both sides of the LLM (a red-flag guard before it, a plan validator after it), and OpenAI, Garmin, and Telegram sit behind Protocols so tests never touch the network.
Rejected: Celery + Redis for jobs and scheduling. That adds a broker service for a handful of invited users, and per-user timezone schedules would still need custom code; `SKIP LOCKED` on Postgres is enough at this scale.
