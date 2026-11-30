# The public demonstration: one process serving the web client and the API.
# No database tooling, migration or owner credential is in this image.

FROM node:24-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
ENV VITE_PUBLIC_DEMO=true
RUN npm run build

FROM python:3.14-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /srv
COPY backend/requirements.lock ./
RUN pip install --only-binary=:all: -r requirements.lock && useradd --uid 10001 --no-create-home app
COPY backend/app/ ./app/
COPY --from=web /web/dist/ ./web/
ENV WEB_DIST_DIR=/srv/web AUDIT_LOG_DIR=/tmp/nexora-audit PORT=10000
USER app
EXPOSE 10000
# One process: the rate limits are in memory. Forwarding headers are read by the application only.
CMD ["sh", "-c", "exec uvicorn app.main:create_app --factory --host 0.0.0.0 --port \"$PORT\" --workers 1 --no-proxy-headers --no-server-header"]
