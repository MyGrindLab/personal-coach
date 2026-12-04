# frontend/ — Telegram Mini App

- Stack: Vite 6 + React 18 + TypeScript (strict, `noUncheckedIndexedAccess`), `react-router-dom` v6 `HashRouter`,
  TanStack Query v5, i18next (`src/i18n/{en,ru}.json`, RU plurals use `_one/_few/_many/_other`), recharts.
- Commands (Docker only): `make test-frontend` (vitest), `make lint-frontend` (eslint + `tsc --noEmit` + prettier --check),
  `make fmt`, `make lock-frontend` after editing `package.json`, `make up-frontend` (Vite on host :`FRONTEND_PORT` from `infrastructure/.env`, default 5173; `/api` → `api:8000`).
- API contract: `src/api/types.ts` mirrors `docs/mvp-design.md` §4 and `backend/src/app/api/schemas.py`. Drift is a bug.
  All calls go through `src/api/client.ts` (`apiRequest`, sends `Authorization: tma <initData>`, throws `ApiError{status, code, fields}`);
  hooks per endpoint in `src/api/hooks.ts`. User-facing error text: `errorText()` in `src/i18n/errors.ts`.
  Drift guard: `src/api/contract.test.ts` checks types (keys/nullability/enums, compile-time exhaustive), the endpoint list,
  and every msw success body against `src/api/contract/openapi.json` — a snapshot of the backend's `/api/v1/openapi.json`.
  After a backend contract change: `curl -s localhost:$FRONTEND_PORT/api/v1/openapi.json > src/api/contract/openapi.json`, format, fix what fails.
  Note `make fmt` also runs ruff over `backend/`.
- Telegram: only via `src/telegram.ts` (wrapper over `telegram-web-app.js` loaded in `index.html`). No initData →
  `SessionGate` shows "Open from the bot". External links use `<ExternalLink>` (Telegram `openLink`).
- Styling: plain CSS in `src/styles.css` on Telegram theme variables (`--tg-theme-*`, with fallbacks). No CSS framework.
- Every async surface uses `QueryView` / `Loading` / `ErrorState` / `EmptyState` from `src/components/AsyncState.tsx`.
- Mocks: `src/mocks/handlers.ts` implements the whole contract with msw on in-memory state (`resetMockState()` after each test).
  Magic inputs: key containing `invalid` → 422 `invalid_key`; Garmin key containing `down` → 502; upload named `fail.*` → failed job.
  `VITE_USE_MOCKS=true` runs the app in a normal browser on these mocks (needs `public/mockServiceWorker.js`).
- Tests: colocated `*.test.ts(x)`, vitest + Testing Library + msw (`src/test/setup.ts`, `renderWithProviders` in `src/test/utils.tsx`).
  jsdom limits: recharts' `ResponsiveContainer` must be mocked (see `Charts.test.tsx`); multipart bodies can't be parsed by msw
  in jsdom, so upload tests override the `/uploads` handler.
- Dev server (`vite.config.ts`): `/api` → `API_PROXY_TARGET`, `/tg` (bot webhook) → `BOT_PROXY_TARGET` (default `bot:8081`);
  `allowedHosts` = `.trycloudflare.com` + hostnames of `MINI_APP_URL`/`WEBHOOK_BASE_URL` (`src/lib/devHosts.ts`, placeholders ignored).
