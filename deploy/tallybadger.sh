#!/bin/sh
set -eu

bundle_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
env_file="$bundle_dir/.env"

compose() (
    unset COMPOSE_PROJECT_NAME TALLYBADGER_IMAGE TALLYBADGER_PORT TALLYBADGER_DB_VOLUME
    unset TALLYBADGER_DB_PASSWORD TALLYBADGER_INSTANCE_NAME TALLYBADGER_INSTANCE_KIND TZ
    docker compose --project-directory "$bundle_dir" --env-file "$env_file" -f "$bundle_dir/compose.yml" "$@"
)

has_setting() {
    grep -Eq "^[[:space:]]*(export[[:space:]]+)?$1[[:space:]]*=" "$env_file"
}

install() {
    chmod 600 "$env_file"
    if ! has_setting TALLYBADGER_DB_PASSWORD; then
        password=$(od -An -v -N32 -tx1 /dev/urandom | tr -d '[:space:]')
        if [ "${#password}" -ne 64 ]; then
            echo "Could not generate a database password." >&2
            exit 1
        fi
        printf '\nTALLYBADGER_DB_PASSWORD=%s\n' "$password" >> "$env_file"
    fi
    if ! has_setting TALLYBADGER_INSTANCE_NAME; then
        printf '\nTALLYBADGER_INSTANCE_NAME=TallyBadger\n' >> "$env_file"
    fi
    if ! has_setting TALLYBADGER_INSTANCE_KIND; then
        printf '\nTALLYBADGER_INSTANCE_KIND=uat\n' >> "$env_file"
    fi
    compose up -d --wait --wait-timeout 120
}

status() {
    if ! compose exec -T app python -c '
import json
import urllib.request

with urllib.request.urlopen("http://127.0.0.1:8080/health", timeout=3) as response:
    health = json.load(response)
print("Release:", health["release"])
print("Instance:", health["instance_name"])
print("Health:", health["status"])
'; then
        printf 'Release: unknown\nInstance: unknown\nHealth: unavailable\n'
        return 1
    fi
}

case "$#:${1-}" in
    1:install|1:status) ;;
    *) echo "Usage: $0 {install|status}" >&2; exit 2 ;;
esac

if [ ! -f "$env_file" ]; then
    echo "Copy .env.example to .env in $bundle_dir and configure the Instance first." >&2
    exit 1
fi

"$1"
