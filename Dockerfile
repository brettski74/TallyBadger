# syntax=docker/dockerfile:1
FROM node:24-bookworm-slim AS frontend

WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# The Companion app (#375): every image builds the APK from its own source and serves it at /companion-app/apk.
# The APK is platform-independent, so this stage runs on the build host's platform.
# Signing: pass the owner's keystore as BuildKit secrets (see README, "Companion app releases"); without them the APK is
# debug-signed, unless COMPANION_APP_SIGNING=required (Release and PR images), which fails the build instead.
FROM --platform=$BUILDPLATFORM eclipse-temurin:17-jdk AS companion-app

ARG ANDROID_CMDLINE_TOOLS=13114758
ARG ANDROID_CMDLINE_TOOLS_SHA256=7ec965280a073311c339e571cd5de778b9975026cfcbe79f2b1cdcb1e15317ee
ENV ANDROID_HOME=/opt/android-sdk
RUN apt-get update && apt-get install -y --no-install-recommends curl unzip \
  && rm -rf /var/lib/apt/lists/* \
  && curl -fsSL -o /tmp/cmdline-tools.zip \
    "https://dl.google.com/android/repository/commandlinetools-linux-${ANDROID_CMDLINE_TOOLS}_latest.zip" \
  && echo "${ANDROID_CMDLINE_TOOLS_SHA256}  /tmp/cmdline-tools.zip" | sha256sum -c - \
  && mkdir -p "$ANDROID_HOME/cmdline-tools" \
  && unzip -q /tmp/cmdline-tools.zip -d "$ANDROID_HOME/cmdline-tools" \
  && mv "$ANDROID_HOME/cmdline-tools/cmdline-tools" "$ANDROID_HOME/cmdline-tools/latest" \
  && rm /tmp/cmdline-tools.zip \
  && yes | "$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager" --licenses > /dev/null \
  && "$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager" "platforms;android-36" "build-tools;35.0.0" > /dev/null

WORKDIR /build/android
COPY android/ ./

# The version name is the image's release; the version code is the build time (or COMPANION_APP_BUILT_AT, which a
# Release sets to its own name), so every later image's app upgrades the earlier one.
ARG TALLYBADGER_RELEASE=dev
ARG COMPANION_APP_BUILT_AT=
ARG COMPANION_APP_SIGNING=optional
RUN --mount=type=cache,target=/root/.gradle \
    --mount=type=secret,id=COMPANION_APP_KEYSTORE_BASE64,env=COMPANION_APP_KEYSTORE_BASE64 \
    --mount=type=secret,id=COMPANION_APP_KEYSTORE_PASSWORD,env=COMPANION_APP_KEYSTORE_PASSWORD \
    --mount=type=secret,id=COMPANION_APP_KEY_ALIAS,env=COMPANION_APP_KEY_ALIAS \
    --mount=type=secret,id=COMPANION_APP_KEY_PASSWORD,env=COMPANION_APP_KEY_PASSWORD \
    export COMPANION_APP_VERSION_NAME="$TALLYBADGER_RELEASE" COMPANION_APP_SIGNING \
      COMPANION_APP_BUILT_AT="${COMPANION_APP_BUILT_AT:-$(date -u +%Y%m%d-%H%M)}" \
  && ./gradlew --no-daemon :app:assembleRelease :app:writeVersionMetadata \
  ; status=$? \
  ; rm -rf app/build/signing \
  ; [ "$status" -eq 0 ] \
  && mkdir -p /out \
  && cp app/build/outputs/apk/release/app-release.apk /out/tallybadger-companion.apk \
  && cp app/build/outputs/companion-app-version.json /out/tallybadger-companion-version.json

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
COPY --from=companion-app /out/ ./companion-app/
COPY deploy/compose.yml deploy/tbad deploy/tallybadger.sh /opt/tallybadger/deploy/

EXPOSE 8080

ARG TALLYBADGER_RELEASE=dev
ENV TALLYBADGER_RELEASE=${TALLYBADGER_RELEASE}
ENV TALLYBADGER_UI_DIR=/app/ui
ENV TALLYBADGER_SQL_DIR=/app/sql
ENV TALLYBADGER_COMPANION_APP_DIR=/app/companion-app
ENV TALLYBADGER_DATABASE_URL=postgresql://tallybadger:tallybadger@db:5432/tallybadger

CMD ["sh", "-ec", "tallybadger-migrate --pending-only; exec tallybadger-api --port 8080"]
