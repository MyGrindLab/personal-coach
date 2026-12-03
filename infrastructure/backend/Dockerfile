# syntax=docker/dockerfile:1.7
#
# One backend image, four roles (api, bot, worker, migrate) — the role is the
# compose `command`. Build context is backend/ (see infrastructure/docker-compose.yml).
#
# Targets:
#   dev  — all dependency groups (pytest, ruff, mypy, ...); backend/ is bind-mounted
#          over /app by compose, so code changes apply without a rebuild.
#   prod — runtime deps only, code baked in, non-root.
#          Not used by compose/CI yet (local setup only); kept for the future prod deploy.
#
# The venv lives at /opt/venv (outside /app) so the dev bind mount never hides it.
# The project itself is not installed into the venv: PYTHONPATH=/app/src makes
# `app` importable in both targets, and the mounted source wins in dev.

ARG PYTHON_IMAGE=python:3.12-slim-bookworm
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13

FROM ${UV_IMAGE} AS uv

# --- base: runtime OS layer shared by every target ---------------------------
FROM ${PYTHON_IMAGE} AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --home-dir /home/app --create-home app \
 # Upload volume mount point. Sticky + world-writable so the dev containers,
 # which run as the host user's uid, can write to the named volume too.
 && mkdir -p /data/uploads && chmod 1777 /data/uploads
WORKDIR /app

# --- deps-dev: every dependency group, cached on the lockfile only -------------
FROM base AS deps-dev
COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project --all-groups

# --- deps-prod: runtime dependencies only ------------------------------------
FROM base AS deps-prod
COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project --no-dev

# --- dev ---------------------------------------------------------------------
FROM deps-dev AS dev
# Tool caches go to /tmp: the dev containers run as the host uid and the
# bind-mounted backend/ may not be writable for cache dirs on Linux CI.
ENV HOME=/tmp \
    RUFF_CACHE_DIR=/tmp/.ruff_cache \
    MYPY_CACHE_DIR=/tmp/.mypy_cache \
    UV_CACHE_DIR=/tmp/.uv-cache
# No source COPY: compose always bind-mounts backend/ over /app, so the dev image
# only changes when the lockfile does (no image churn on every `run --build`).
EXPOSE 8000
CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload", "--reload-dir", "/app/src"]

# --- prod --------------------------------------------------------------------
FROM base AS prod
COPY --from=deps-prod /opt/venv /opt/venv
COPY --chown=app:app alembic.ini ./
COPY --chown=app:app alembic ./alembic
COPY --chown=app:app src ./src
USER app
EXPOSE 8000
CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
