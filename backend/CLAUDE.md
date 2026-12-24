# backend/ — bot, Mini App API, worker (Python 3.12, uv)

Design contract: `docs/mvp-design.md`. Package `app` lives in `src/app` (on `PYTHONPATH` in the image, not installed).

**Stack:** FastAPI + uvicorn (`app.api.main:app`), aiogram 3 (`python -m app.bot`), worker (`python -m app.worker`), SQLAlchemy 2 async + asyncpg + Alembic, pydantic-settings, `cryptography` MultiFernet, structlog JSON. Tests: pytest + pytest-asyncio (auto mode) + respx + pytest-socket. Lint: ruff (lint + format), mypy `--strict` on `src`.

**Commands (Docker only, from repo root):** `make test-backend [ARGS="-k foo"]` (migrates `coach_test`, then pytest) · `make lint-backend` · `make fmt` · `make up-backend` · `make migrate` · `make migration M="msg"` · `make lock-backend` after editing `pyproject.toml` · `make gen-key`.

**Conventions**
- Env vars are declared only in `app/config.py` (`get_settings()`); `<...>` placeholders from `infrastructure/.env.example` count as unset; local values go in `infrastructure/.env`.
- Encrypted columns use `EncryptedText` / `EncryptedJSON` (`app/crypto.py`) and end in `_enc`. JSON columns aren't mutation-tracked: reassign the dict to persist a change.
- Enums are `StrEnum` + `db.base.str_enum(...)` (VARCHAR + CHECK). `jobs.kind` is a plain string (`JobKind` lists the kinds).
- Schema changes go in a new Alembic revision on top of head. Never edit `0001_initial`. `tests/integration/test_schema.py` fails if models and migrations drift.
- Providers are built only through `llm/factory.py`, `garmin/factory.py`, and `notify/factory.py`. Tests use the `fake_llm` / `fake_garmin` / `fake_notifier` fixtures. Sockets are blocked except to `postgres`.
- User-facing text goes through `app.i18n.t("ns.key", lang, **kw)`. Every key must exist in both `locales/en` and `locales/ru` (enforced by a test).
- Never log secrets or user/document text. The redaction processor drops values under keys matching `token|secret|api_key|authorization|initdata|password|bearer|cookie|text|content`. After rendering, `scrub()` also strips secret-looking patterns and values registered via `register_secret()` from every string (incl. tracebacks and stdlib log lines).
- Bot runs in `BOT_MODE=webhook` (default; aiohttp on :8081, `POST /tg/webhook` checked against `TELEGRAM_WEBHOOK_SECRET`, `GET /tg/healthz`, registered at `<WEBHOOK_BASE_URL or MINI_APP_URL>/tg/webhook`, never deleted on shutdown) or `polling` (deletes the webhook first); a missing secret or non-https base idles with one error log (`app/bot/webhook.py`).
- Handlers (bot routers, API routes) stay thin and call `domain/` or `coach/`. `jobs/queue.py` functions only flush; the caller owns the transaction.
- A new table with a `user_id` column must be classified in `domain/reset.py` (`START_OVER_DELETES` / `START_OVER_KEEPS`) and seeded in `tests/integration/bot/test_reset.py`; the test fails otherwise.
- LLM chat payloads in tests come from `tests/chat.py` (`chat_json(...)`, `updates(...)`), so a schema change is one edit.
- Integration tests use the `db` fixture (a transaction rolled back after each test). Code that opens its own sessions needs `app_engine` and must clean up its rows.
