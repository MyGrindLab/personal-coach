# Root Makefile — the one entry point. `devops` owns this file.
#
# Contract:
#   - Every target executes inside a container. No host toolchain, ever.
#   - Keep the target names: the agents, the skills, and CI depend on them.
#   - `make check` is exactly the gate CI runs (.github/workflows/ci.yml).
#   - Each component stays independently runnable (`up-frontend`, `up-backend`).
#   - No .env is needed for `make check`; `make up` reads the optional
#     infrastructure/.env (cp infrastructure/.env.example infrastructure/.env).
#
# Compose details live in infrastructure/ (base file + e2e overlay). Local setup
# only for now: prod deployment is not wired up yet (the Dockerfiles keep their
# `prod` stages and infrastructure/frontend/nginx.conf for when it is).

SHELL := /bin/bash

# Dev containers run as you, so files they write into the repo stay yours.
export HOST_UID := $(shell id -u)
export HOST_GID := $(shell id -g)

# Local config. Optional: when it's missing (CI, `make check`), compose falls
# back to the defaults in the compose file. It feeds ${...} interpolation here
# (--env-file) and the containers' environment (env_file: in the compose file).
ENV_FILE     := infrastructure/.env
ENV_FLAG     := $(if $(wildcard $(ENV_FILE)),--env-file $(ENV_FILE))

COMPOSE_FILE_BASE := infrastructure/docker-compose.yml
COMPOSE      := docker compose $(ENV_FLAG) -f $(COMPOSE_FILE_BASE) --project-directory .
RUN          := $(COMPOSE) run --rm --build
# The backend image is built only by the `migrate` service (see the compose file),
# so one-shot backend runs build through it, then run without --build.
RUN_BACKEND  := $(COMPOSE) build --quiet migrate && $(COMPOSE) run --rm

# E2E stack: separate compose project (own volumes), fixed fake credentials.
# These are test fixtures, not secrets — the E2E specs sign initData with the
# same token and use the same user id.
export E2E_BOT_TOKEN     ?= 1000000001:E2E-fake-token-not-a-real-bot
export E2E_TELEGRAM_ID   ?= 100000001
export E2E_FRONTEND_PORT ?= 5174
COMPOSE_E2E := docker compose $(ENV_FLAG) -p personal-coach-e2e -f $(COMPOSE_FILE_BASE) \
               -f infrastructure/docker-compose.e2e.yml --project-directory .

# Component commands (run inside the containers).
FRONTEND_TEST := npm run test
FRONTEND_LINT := npm run lint && npm run typecheck && npm run format:check
FRONTEND_FMT  := npm run format
# Prod bundle check (tsc already runs in lint). Output goes to /tmp, not frontend/dist.
FRONTEND_BUILD := npx --no-install vite build --outDir /tmp/dist --emptyOutDir --logLevel warn
BACKEND_TEST  := alembic upgrade head && pytest -p no:cacheprovider $(ARGS)
BACKEND_LINT  := ruff check . && ruff format --check . && mypy src
BACKEND_FMT   := ruff format . && ruff check --fix .

# `make logs S=backend` is shorthand for all backend services.
BACKEND_SERVICES := migrate api bot worker
SVC = $(if $(filter backend,$(S)),$(BACKEND_SERVICES),$(S))

.DEFAULT_GOAL := help
.PHONY: help up up-frontend up-backend down restart ps logs build rebuild \
        sh-frontend sh-backend test test-frontend test-backend e2e e2e-down \
        lint lint-frontend lint-backend build-frontend fmt check migrate migration \
        lock-backend lock-frontend gen-key tunnel clean

help: ## Show available targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(MAKEFILE_LIST) \
	  | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

## --- run ---------------------------------------------------------------

up: ## Start the full stack (detached; tunnel not included — see `make tunnel`)
	$(COMPOSE) up -d --build --renew-anon-volumes --remove-orphans

up-frontend: ## Start only the frontend (Vite on :FRONTEND_PORT, default 5173; /api errors until the api is up)
	$(COMPOSE) up -d --build --renew-anon-volumes frontend

up-backend: ## Start postgres, migrate, api, bot, worker
	$(COMPOSE) up -d --build api bot worker

down: ## Stop the stack, keep volumes
	$(COMPOSE) --profile '*' down --remove-orphans

restart: down up ## Restart the full stack

ps: ## Show container status
	$(COMPOSE) --profile '*' ps -a

logs: ## Tail logs (make logs S=<service>; S=backend = migrate+api+bot+worker)
	$(COMPOSE) --profile '*' logs -f --tail=200 $(SVC)

## --- build -------------------------------------------------------------

build: ## Build all dev images
	$(COMPOSE) build

rebuild: ## Rebuild all dev images from scratch (no cache, fresh base images)
	$(COMPOSE) build --no-cache --pull

sh-frontend: ## Shell into the frontend container (exec if running, else one-shot)
	@if [ -n "$$($(COMPOSE) ps -q --status running frontend)" ]; then \
	  $(COMPOSE) exec frontend bash; \
	else $(RUN) --no-deps frontend bash; fi

sh-backend: ## Shell into the api container (exec if running, else one-shot)
	@if [ -n "$$($(COMPOSE) ps -q --status running api)" ]; then \
	  $(COMPOSE) exec api bash; \
	else $(RUN_BACKEND) api bash; fi

## --- verify ------------------------------------------------------------

test: test-frontend test-backend ## Run every test suite

test-frontend: ## Run frontend tests (vitest run) in its container
	$(RUN) --no-deps -e CI=true frontend sh -c '$(FRONTEND_TEST)'

test-backend: ## Run backend tests against coach_test (make test-backend ARGS="-k foo")
	$(COMPOSE) up -d --wait postgres
	$(RUN_BACKEND) --no-deps api sh -c 'export DATABASE_URL="$$TEST_DATABASE_URL"; $(BACKEND_TEST)'

e2e: ## Start the isolated E2E stack (frontend :5174; fake bot token)
	$(COMPOSE_E2E) up -d --build --renew-anon-volumes --wait postgres api worker frontend
	@echo "E2E stack up: http://localhost:$(E2E_FRONTEND_PORT)  (api: same origin, /api/v1/...)"
	@echo "Sign initData with E2E_BOT_TOKEN=$(E2E_BOT_TOKEN), user id $(E2E_TELEGRAM_ID). Stop: make e2e-down"

e2e-down: ## Stop the E2E stack (keeps its volumes)
	$(COMPOSE_E2E) down --remove-orphans

lint: lint-frontend lint-backend ## Lint every component

lint-frontend: ## eslint + tsc --noEmit + prettier --check
	$(RUN) --no-deps frontend sh -c '$(FRONTEND_LINT)'

lint-backend: ## ruff check + ruff format --check + mypy
	$(RUN_BACKEND) --no-deps api sh -c '$(BACKEND_LINT)'

build-frontend: ## Production build of the frontend (vite build) — catches prod-only errors
	$(RUN) --no-deps -e CI=true frontend sh -c '$(FRONTEND_BUILD)'

fmt: ## Format all code in place
	$(RUN_BACKEND) --no-deps api sh -c '$(BACKEND_FMT)'
	$(RUN) --no-deps frontend sh -c '$(FRONTEND_FMT)'

check: lint test build-frontend ## Full pre-PR gate (lint + test + frontend prod build) — must be green before a PR is opened (= CI)

## --- data --------------------------------------------------------------

migrate: ## Apply database migrations (dev DB)
	$(RUN) migrate

migration: ## New alembic revision, autogenerated: make migration M="add foo"
	@test -n "$(M)" || { echo 'usage: make migration M="<message>"'; exit 1; }
	$(RUN_BACKEND) api alembic revision --autogenerate -m "$(M)"

## --- dependencies / tools ----------------------------------------------

lock-backend: ## Regenerate backend/uv.lock (uv lock in a container)
	$(COMPOSE) run --rm backend-tools uv lock

lock-frontend: ## Regenerate frontend/package-lock.json (npm in a container)
	$(COMPOSE) run --rm frontend-tools npm install --package-lock-only --ignore-scripts

gen-key: ## Print a new Fernet key for ENCRYPTION_KEYS
	@$(COMPOSE) run --rm -T backend-tools python -c \
	  "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"

tunnel: ## HTTPS tunnel to the frontend for Telegram; prints the URL
	@if grep -qE '^CLOUDFLARED_TUNNEL_TOKEN=.+' $(ENV_FILE) 2>/dev/null; then \
	  $(COMPOSE) --profile tunnel-named up -d tunnel-named \
	  && echo "Named tunnel started; URL = the hostname configured for it in Cloudflare."; \
	else \
	  $(COMPOSE) --profile tunnel up -d tunnel || exit 1; \
	  echo "Waiting for the quick-tunnel URL..."; \
	  for i in $$(seq 1 30); do \
	    url=$$($(COMPOSE) --profile tunnel logs tunnel 2>&1 | grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' | tail -1); \
	    if [ -n "$$url" ]; then \
	      echo "$$url"; \
	      echo "Set MINI_APP_URL=$$url and MINI_APP_ORIGIN=$$url in $(ENV_FILE), then: make up  (not restart: that would also restart the tunnel and change the URL)"; \
	      exit 0; \
	    fi; sleep 2; \
	  done; \
	  echo "No tunnel URL after 60s — see: make logs S=tunnel"; exit 1; \
	fi

clean: ## Stop everything and delete volumes (destroys local data, incl. E2E)
	$(COMPOSE) --profile '*' down -v --remove-orphans
	$(COMPOSE_E2E) down -v --remove-orphans
