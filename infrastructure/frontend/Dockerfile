# syntax=docker/dockerfile:1.7
#
# Telegram Mini App. Build context is frontend/; nginx config comes from the
# `infra` additional build context (infrastructure/frontend/).
#
# Targets:
#   dev  — Vite dev server on :5173 with HMR; frontend/ is bind-mounted over /app,
#          node_modules stays in the image (anonymous volume in compose).
#   prod — `npm run build` → static files served by unprivileged nginx on :5173 (same as dev),
#          with /api proxied to the backend (same origin, like the dev proxy).
#          Not used by compose/CI yet (local setup only); kept for the future prod deploy.

ARG NODE_IMAGE=node:22-bookworm-slim
ARG NGINX_IMAGE=nginxinc/nginx-unprivileged:1.28-alpine

# --- deps: cached on the manifest + lockfile only ----------------------------
FROM ${NODE_IMAGE} AS deps
WORKDIR /app
ENV npm_config_update_notifier=false npm_config_fund=false npm_config_audit=false
COPY package.json package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci

# --- dev ---------------------------------------------------------------------
FROM deps AS dev
# Dev containers run as the host uid; npm/vite/tsc need a writable HOME and a
# writable node_modules top level (node_modules/.vite, node_modules/.tmp).
# No source COPY: compose bind-mounts frontend/ over /app (node_modules stays
# the image's via an anonymous volume), so the image only changes with the lockfile.
ENV HOME=/tmp
RUN chmod 1777 /app/node_modules
EXPOSE 5173
CMD ["npm", "run", "dev", "--", "--host", "0.0.0.0", "--port", "5173"]

# --- build -------------------------------------------------------------------
FROM deps AS build
COPY . .
RUN npm run build

# --- prod --------------------------------------------------------------------
FROM ${NGINX_IMAGE} AS prod
# Rendered by the image's envsubst entrypoint into /etc/nginx/conf.d/default.conf.
ENV API_UPSTREAM=http://api:8000 \
    MAX_UPLOAD_MB=200 \
    NGINX_ENVSUBST_FILTER='^(API_UPSTREAM|MAX_UPLOAD_MB)$'
COPY --from=infra nginx.conf /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 5173
