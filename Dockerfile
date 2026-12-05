FROM node:24-bookworm-slim AS frontend

WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# The signed Capture app (#375). Release builds supply it with
# `--build-context capture-app=dist/capture-app`; without that, this stage is empty and the image bundles no APK.
FROM scratch AS capture-app

FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    fonts-dejavu-core \
    libpq5 \
    libsane-hpaio \
    sane-utils \
  && rm -rf /var/lib/apt/lists/*

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

COPY pyproject.toml README.md ./
COPY src ./src
COPY scripts/tbload scripts/tbsave ./scripts/

RUN pip install --no-cache-dir --upgrade pip \
  && pip install --no-cache-dir .

COPY --from=frontend /build/frontend/dist ./ui
COPY sql ./sql
COPY --from=capture-app / ./capture-app/
COPY deploy/compose.yml deploy/tbad deploy/tallybadger.sh /opt/tallybadger/deploy/

EXPOSE 8080

ARG TALLYBADGER_RELEASE=dev
ENV TALLYBADGER_RELEASE=${TALLYBADGER_RELEASE}
ENV TALLYBADGER_UI_DIR=/app/ui
ENV TALLYBADGER_SQL_DIR=/app/sql
ENV TALLYBADGER_CAPTURE_APP_DIR=/app/capture-app
ENV TALLYBADGER_DATABASE_URL=postgresql://tallybadger:tallybadger@db:5432/tallybadger

CMD ["sh", "-ec", "tallybadger-migrate --pending-only; exec tallybadger-api --port 8080"]
