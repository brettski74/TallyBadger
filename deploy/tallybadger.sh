#!/bin/sh
set -eu

bundle_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
env_file="$bundle_dir/.env"

compose() (
    unset COMPOSE_PROJECT_NAME TALLYBADGER_IMAGE TALLYBADGER_PORT TALLYBADGER_DB_VOLUME
    unset TALLYBADGER_DB_PASSWORD TALLYBADGER_INSTANCE_NAME TALLYBADGER_INSTANCE_KIND TZ
    unset TALLYBADGER_BACKUP_DIR TALLYBADGER_BACKUP_RETENTION_DAYS TALLYBADGER_BACKUP_TIME
    docker compose --project-directory "$bundle_dir" --env-file "$env_file" -f "$bundle_dir/compose.yml" "$@"
)

has_setting() {
    grep -Eq "^[[:space:]]*(export[[:space:]]+)?$1[[:space:]]*=" "$env_file"
}

read_setting() {
    awk -v key="$1" '
        /^[[:space:]]*(export[[:space:]]+)?[A-Za-z_][A-Za-z0-9_]*[[:space:]]*=/ {
            line = $0
            sub(/^[[:space:]]*(export[[:space:]]+)?/, "", line)
            name = line
            sub(/[[:space:]]*=.*$/, "", name)
            if (name == key) {
                sub(/^[^=]*=[[:space:]]*/, "", line)
                sub(/[[:space:]]*$/, "", line)
                if ((line ~ /^".*"$/) || (line ~ /^\047.*\047$/)) {
                    line = substr(line, 2, length(line) - 2)
                }
                val = line
            }
        }
        END { if (val != "") print val }
    ' "$env_file"
}

detect_host_timezone() {
    if [ -r /etc/timezone ]; then
        tz=$(tr -d '[:space:]' < /etc/timezone)
        if [ -n "$tz" ]; then
            printf '%s\n' "$tz"
            return 0
        fi
    fi
    if [ -L /etc/localtime ]; then
        target=$(readlink /etc/localtime 2>/dev/null || true)
        case "$target" in
            *zoneinfo/*)
                printf '%s\n' "${target#*zoneinfo/}"
                return 0
                ;;
        esac
    fi
    return 1
}

resolve_backup_dir() {
    backup_dir=$(read_setting TALLYBADGER_BACKUP_DIR)
    if [ -z "$backup_dir" ]; then
        backup_dir="backups"
    fi
    case "$backup_dir" in
        /*) ;;
        ./*) backup_dir="$bundle_dir/${backup_dir#./}" ;;
        *) backup_dir="$bundle_dir/$backup_dir" ;;
    esac
    printf '%s\n' "$backup_dir"
}

ensure_backup_dir() {
    mkdir -p "$(resolve_backup_dir)"
}

set_setting() {
    key=$1
    value=$2
    tmp_env="$bundle_dir/.env.tmp.$$"
    if ! awk -v key="$key" -v val="$value" '
        BEGIN { updated = 0 }
        /^[[:space:]]*(export[[:space:]]+)?[A-Za-z_][A-Za-z0-9_]*[[:space:]]*=/ {
            line = $0
            sub(/^[[:space:]]*(export[[:space:]]+)?/, "", line)
            name = line
            sub(/[[:space:]]*=.*$/, "", name)
            if (name == key) {
                if (!updated) {
                    print key "=" val
                    updated = 1
                }
                next
            }
        }
        { print }
        END {
            if (!updated) {
                print key "=" val
            }
        }
    ' "$env_file" > "$tmp_env"; then
        rm -f "$tmp_env"
        return 1
    fi
    chmod 600 "$tmp_env"
    mv "$tmp_env" "$env_file"
}

resolve_image() {
    target=$1
    case "$target" in
        ""|-*|*[[:space:]]*|*\\*)
            echo "Invalid image tag '$target': must be non-empty without whitespace." >&2
            return 2
            ;;
        */*|*:*|*@*)
            printf '%s\n' "$target"
            return 0
            ;;
    esac

    current=$(read_setting TALLYBADGER_IMAGE)
    if [ -z "$current" ]; then
        echo "TALLYBADGER_IMAGE is not set in $env_file." >&2
        return 1
    fi

    base=${current%%@*}
    case "$base" in
        */*)
            prefix="${base%/*}/"
            last_segment="${base##*/}"
            ;;
        *)
            prefix=""
            last_segment="$base"
            ;;
    esac
    case "$last_segment" in
        *:*) repo="${prefix}${last_segment%:*}" ;;
        *) repo="$base" ;;
    esac
    printf '%s:%s\n' "$repo" "$target"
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
    if ! has_setting TZ; then
        if host_tz=$(detect_host_timezone); then
            printf '\nTZ=%s\n' "$host_tz" >> "$env_file"
        fi
    fi
    ensure_backup_dir
    compose up -d --wait --wait-timeout 120
}

backup() {
    compose exec -T backup tallybadger-backup once
}

upgrade() {
    target=$1
    previous_image=$(read_setting TALLYBADGER_IMAGE)
    new_image=$(resolve_image "$target")

    ensure_backup_dir
    backup_dir=$(resolve_backup_dir)

    if ! snapshot_output=$(backup); then
        echo "Pre-upgrade snapshot failed; aborting upgrade to $new_image." >&2
        exit 1
    fi
    printf '%s\n' "$snapshot_output"
    snapshot_name=$(printf '%s\n' "$snapshot_output" | sed -n 's/^Saved snapshot: //p' | head -n 1)

    set_setting TALLYBADGER_IMAGE "$new_image"

    if ! compose up -d --wait --wait-timeout 120; then
        echo "Upgrade to $new_image failed (previous image: ${previous_image:-unknown})." >&2
        if [ -n "$snapshot_name" ]; then
            echo "Pre-upgrade snapshot is preserved at: $backup_dir/$snapshot_name" >&2
        else
            echo "Pre-upgrade snapshot is preserved in: $backup_dir" >&2
        fi
        exit 1
    fi
}

status() {
    latest=$(compose exec -T backup tallybadger-backup latest 2>/dev/null || echo none)
    if ! compose exec -T app python -c '
import json
import urllib.request

with urllib.request.urlopen("http://127.0.0.1:8080/health", timeout=3) as response:
    health = json.load(response)
print("Release:", health["release"])
print("Instance:", health["instance_name"])
print("Health:", health["status"])
'; then
        printf 'Release: unknown\nInstance: unknown\nHealth: unavailable\nNewest snapshot: %s\n' "$latest"
        return 1
    fi
    printf 'Newest snapshot: %s\n' "$latest"
}

case "$#:${1-}" in
    1:install|1:backup|1:status|2:upgrade) ;;
    *) echo "Usage: $0 {install|upgrade <image-tag>|backup|status}" >&2; exit 2 ;;
esac

if [ ! -f "$env_file" ]; then
    echo "Copy .env.example to .env in $bundle_dir and configure the Instance first." >&2
    exit 1
fi

cmd=$1
shift
"$cmd" "$@"
