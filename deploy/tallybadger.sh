#!/bin/sh
set -eu

require_release_image() {
    case "$1" in
        *@*|*[[:space:]]*) ;;
        *) if printf '%s\n' "${1##*:}" | grep -Eq '^[0-9]{8}-[0-9]{4}$'; then
               return 0
           fi ;;
    esac
    echo "Prod requires a Release image tag (YYYYMMDD-HHMM)." >&2
    return 1
}

bundle_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
env_file="$bundle_dir/.env"

compose() (
    unset COMPOSE_PROJECT_NAME TALLYBADGER_IMAGE TALLYBADGER_BASE_PORT TALLYBADGER_DB_VOLUME
    unset TALLYBADGER_PORT TALLYBADGER_FRONTEND_PORT TALLYBADGER_DB_PORT
    unset TALLYBADGER_DB_PASSWORD TALLYBADGER_INSTANCE_NAME TALLYBADGER_INSTANCE_KIND TZ
    unset TALLYBADGER_BACKUP_DIR TALLYBADGER_BACKUP_RETENTION_DAYS TALLYBADGER_BACKUP_TIME
    if [ "$(read_setting TALLYBADGER_PUBLISH_DB)" = true ]; then
        db_port=$((base + 1))
        override=$(mktemp)
        trap 'rm -f "$override"' EXIT
        cat > "$override" <<EOF
services:
  db:
    ports:
      - "127.0.0.1:$db_port:5432"
EOF
        docker compose --project-directory "$bundle_dir" --env-file "$env_file" \
            -f "$bundle_dir/compose.yml" -f "$override" "$@"
    else
        docker compose --project-directory "$bundle_dir" --env-file "$env_file" -f "$bundle_dir/compose.yml" "$@"
    fi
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
                } else {
                    sub(/[[:space:]]+#.*$/, "", line)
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
    chmod 600 "$tmp_env" || return 1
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

copy_deploy_files() (
    reference=$1
    destination=$2
    case "$reference" in
        *.*/*|*:*/*|localhost/*) docker pull -- "$reference" || exit 1 ;;
        *) docker image inspect -- "$reference" >/dev/null 2>&1 || docker pull -- "$reference" || exit 1 ;;
    esac
    container=$(docker create --pull=never -- "$reference") || exit 1
    trap 'docker rm -v "$container" >/dev/null' EXIT
    docker cp "$container:/opt/tallybadger/deploy/compose.yml" "$destination/compose.yml" || exit 1
    docker cp "$container:/opt/tallybadger/deploy/tallybadger.sh" "$destination/tallybadger.sh" || exit 1
    chmod +x "$destination/tallybadger.sh"
)

refresh_deploy_files() (
    stage=$(mktemp -d "$bundle_dir/.deploy.XXXXXX") || exit 1
    trap 'rm -rf -- "$stage"' EXIT
    copy_deploy_files "$1" "$stage" || exit 1
    mv -- "$stage/compose.yml" "$stage/tallybadger.sh" "$bundle_dir"
)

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

latest_prod_snapshot() (
    LC_ALL=C
    export LC_ALL
    source_dir=$(read_setting TALLYBADGER_PROD_BACKUP_DIR)
    if [ -z "$source_dir" ]; then
        echo "Set TALLYBADGER_PROD_BACKUP_DIR in .env or pass a Snapshot file to reset-uat." >&2
        exit 1
    fi
    case "$source_dir" in
        /*) ;;
        *) source_dir="$bundle_dir/$source_dir" ;;
    esac
    newest=
    for candidate in "$source_dir"/tallybadger-complete-*.tar.gz; do
        [ ! -L "$candidate" ] && [ -f "$candidate" ] || continue
        if [ -z "$newest" ] || [ ! "$newest" -nt "$candidate" ]; then
            newest=$candidate
        fi
    done
    if [ -z "$newest" ]; then
        printf 'No complete Snapshots found in %s.\n' "$source_dir" >&2
        exit 1
    fi
    printf '%s\n' "$newest"
)

reset_uat() {
    kind=$(read_setting TALLYBADGER_INSTANCE_KIND)
    case "$kind" in
        prod) echo "reset-uat refuses to reset a Prod instance." >&2; return 1 ;;
        uat) ;;
        *) printf 'reset-uat requires TALLYBADGER_INSTANCE_KIND=uat in .env (found: %s).\n' "${kind:-unset}" >&2; return 1 ;;
    esac

    if [ "$#" -eq 1 ]; then
        snapshot=$1
    else
        snapshot=$(latest_prod_snapshot) || return 1
    fi
    if [ ! -f "$snapshot" ] || [ ! -r "$snapshot" ]; then
        printf 'Snapshot is not a readable file: %s\n' "$snapshot" >&2
        return 1
    fi

    compose exec -T app python -c '
import json
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

base_url = "http://127.0.0.1:8080"
try:
    with urlopen(base_url + "/health", timeout=3) as response:
        kind = json.load(response).get("instance_kind")
except (URLError, TimeoutError, ValueError) as exc:
    sys.exit(f"Could not verify that the running instance is UAT: {exc}")

if kind == "prod":
    sys.exit("reset-uat refuses to reset a Prod instance.")
if kind != "uat":
    sys.exit(f"reset-uat requires a running UAT instance (reported kind: {kind!r}).")

request = Request(
    base_url + "/backup/import?restore_mode=erase-reload",
    data=sys.stdin.buffer,
    headers={"Content-Type": "application/octet-stream"},
    method="POST",
)
try:
    with urlopen(request, timeout=300) as response:
        warning = json.load(response).get("format_deprecation_warning")
except HTTPError as exc:
    detail = exc.read().decode("utf-8", errors="replace").strip()
    sys.exit(f"Snapshot import failed (HTTP {exc.code}): {detail}")
except (URLError, TimeoutError) as exc:
    sys.exit(f"Snapshot import failed: {exc}")
if warning:
    print(warning, file=sys.stderr)
' < "$snapshot" || return 1
    printf 'Reset UAT from %s\n' "$snapshot"
}

upgrade() {
    target=$1
    previous_image=$(read_setting TALLYBADGER_IMAGE)
    new_image=$(resolve_image "$target")
    if [ "$(read_setting TALLYBADGER_INSTANCE_KIND)" = prod ]; then
        require_release_image "$new_image" || return 1
    fi

    ensure_backup_dir
    backup_dir=$(resolve_backup_dir)

    if ! snapshot_output=$(backup); then
        echo "Pre-upgrade snapshot failed; aborting upgrade to $new_image." >&2
        exit 1
    fi
    printf '%s\n' "$snapshot_output"
    snapshot_name=$(printf '%s\n' "$snapshot_output" | sed -n 's/^Saved snapshot: //p' | head -n 1)

    if ! refresh_deploy_files "$new_image" ||
        ! set_setting TALLYBADGER_IMAGE "$new_image" ||
        ! compose up -d --wait --wait-timeout 120; then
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
    1:install|2:upgrade|1:backup|1:reset-uat|2:reset-uat|1:status) ;;
    *) echo "Usage: $0 {install|upgrade <tag>|backup|reset-uat [snapshot]|status}" >&2; exit 2 ;;
esac

if [ ! -f "$env_file" ]; then
    echo "Copy .env.example to .env in $bundle_dir and configure the Instance first." >&2
    exit 1
fi
for legacy in TALLYBADGER_PORT TALLYBADGER_FRONTEND_PORT TALLYBADGER_DB_PORT; do
    if has_setting "$legacy"; then
        echo "Remove $legacy from $env_file and set TALLYBADGER_BASE_PORT instead." >&2
        exit 1
    fi
done

base=$(read_setting TALLYBADGER_BASE_PORT)
case "$base" in
    ''|0*|*[!0-9]*|??????*) echo "TALLYBADGER_BASE_PORT must be an integer from 1 to 65526." >&2; exit 1 ;;
esac
if [ "$base" -gt 65526 ]; then
    echo "TALLYBADGER_BASE_PORT must be an integer from 1 to 65526." >&2
    exit 1
fi

cmd=$1
shift
case "$cmd" in
    reset-uat) reset_uat "$@" ;;
    *) "$cmd" "$@" ;;
esac
