#!/bin/sh
# Transitional script for Instances installed before tbad (#322). Their old tallybadger.sh
# upgrade copied this file in; any command finishes the move to tbad, then removes it.
set -eu

bundle_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
env_file="$bundle_dir/.env"
tbad_path="$HOME/.local/bin/tbad"

fail() {
    printf 'tallybadger.sh: %s\n' "$*" >&2
    exit 1
}

compose() (
    unset COMPOSE_PROJECT_NAME TALLYBADGER_IMAGE TALLYBADGER_BASE_PORT TALLYBADGER_DB_VOLUME
    unset TALLYBADGER_PORT TALLYBADGER_FRONTEND_PORT TALLYBADGER_DB_PORT
    unset TALLYBADGER_DB_PASSWORD TALLYBADGER_INSTANCE_NAME TALLYBADGER_INSTANCE_KIND TZ
    unset TALLYBADGER_BACKUP_DIR TALLYBADGER_BACKUP_RETENTION_DAYS TALLYBADGER_BACKUP_TIME
    unset TALLYBADGER_TLS TALLYBADGER_TLS_SANS TALLYBADGER_SERVICE_API_KEY TALLYBADGER_PUBLISH_APP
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
                } else {
                    sub(/[[:space:]]+#.*$/, "", line)
                }
                val = line
            }
        }
        END { if (val != "") print val }
    ' "$env_file"
}

add_setting() {
    has_setting "$1" && return 0
    case "$2" in
        *[!a-zA-Z0-9_./:@+-]*) printf "\n%s='%s'\n" "$1" "$2" >> "$env_file" ;;
        *) printf '\n%s=%s\n' "$1" "$2" >> "$env_file" ;;
    esac
}

# Same names install.sh puts in TALLYBADGER_TLS_SANS for a new Instance.
detect_tls_sans() {
    host=$(hostname 2>/dev/null || uname -n)
    fqdn=$(hostname -f 2>/dev/null || true)
    {
        printf '%s\n' "$host"
        [ "$fqdn" = "$host" ] || printf '%s\n' "$fqdn"
        if command -v ip >/dev/null 2>&1; then
            for family in -4 -6; do
                ip -o "$family" addr show scope global 2>/dev/null | awk '{ sub(/\/.*/, "", $4); print $4 }'
            done
        else
            hostname -I 2>/dev/null | tr ' ' '\n'
        fi
        printf '%s\n' localhost 127.0.0.1 app
    } | awk 'NF && !seen[$0]++' | paste -sd, -
}

new_service_key() {
    key_id=$(od -An -v -N8 -tx1 /dev/urandom | tr -d '[:space:]')
    random=$(dd if=/dev/urandom bs=32 count=1 2>/dev/null | base64 | tr '+/' '-_' | tr -d '=[:space:]')
    if [ "${#key_id}" -ne 16 ] || [ "${#random}" -ne 43 ]; then
        fail 'Could not generate a service API key.'
    fi
    printf 'tb_%s_%s\n' "$key_id" "$random"
}

# Prints the Instance directory built into an installed tbad; fails if $1 is not one.
tbad_instance_dir() {
    line=$(grep -m 1 "^instance_dir='" "$1" 2>/dev/null) || return 1
    value=${line#instance_dir=\'}
    value=${value%\'}
    [ -n "$value" ] || return 1
    printf '%s\n' "$value" | sed "s/'\\\\''/'/g"
}

one_instance_per_account() {
    [ -e "$tbad_path" ] || [ -L "$tbad_path" ] || return 0
    existing=$(tbad_instance_dir "$tbad_path") ||
        fail "$tbad_path already exists and is not a TallyBadger Instance's tbad; move it aside first."
    if [ "$existing" != "$bundle_dir" ] && [ -d "$existing" ]; then
        fail "This account already has an Instance at $existing. Each user account runs one Instance:" \
            "move this one to a separate user account, then run its tallybadger.sh there."
    fi
}

copy_tbad() (
    image=$1
    destination=$2
    docker image inspect -- "$image" >/dev/null 2>&1 || docker pull -- "$image" || exit 1
    container=$(docker create --pull=never -- "$image") || exit 1
    trap 'docker rm -v "$container" >/dev/null' EXIT
    docker cp "$container:/opt/tallybadger/deploy/tbad" "$destination" || exit 1
)

# Writes $1 (a shipped tbad) to $tbad_path with this Instance directory built in, atomically.
install_tbad() (
    mkdir -p -- "$(dirname -- "$tbad_path")" || exit 1
    staged="$tbad_path.tmp.$$"
    trap 'rm -f -- "$staged"' EXIT
    quoted=$(printf '%s\n' "$bundle_dir" | sed "s/'/'\\\\''/g")
    TBAD_INSTANCE_LINE="instance_dir='$quoted'" awk '
        !done && /^instance_dir=$/ { print ENVIRON["TBAD_INSTANCE_LINE"]; done = 1; next }
        { print }
        END { if (!done) exit 1 }
    ' "$1" > "$staged" || exit 1
    chmod 755 "$staged" || exit 1
    mv -f -- "$staged" "$tbad_path"
)

offer_create_admin() {
    [ "$(compose exec -T app tallybadger-admin users-exist 2>/dev/null || true)" = no ] || return 0
    if [ -t 0 ]; then
        printf 'No User exists yet. Create the first admin now? [Y/n] '
        IFS= read -r answer || answer=n
        case "$answer" in
            ''|y|Y|yes) "$tbad_path" create-admin && return 0 ;;
        esac
    fi
    echo 'No User exists yet: run tbad create-admin.'
}

finish_upgrade() {
    [ -f "$env_file" ] || fail "$env_file is missing; this directory is not an Instance."
    image=$(read_setting TALLYBADGER_IMAGE)
    [ -n "$image" ] || fail "TALLYBADGER_IMAGE is not set in $env_file."
    one_instance_per_account

    stage=$(mktemp -d "$bundle_dir/.deploy.XXXXXX") || exit 1
    trap 'rm -rf -- "$stage"' EXIT
    copy_tbad "$image" "$stage/tbad" || fail "Could not get tbad from $image."

    sans=$(read_setting TALLYBADGER_TLS_SANS) || exit 1
    # The old upgrade let Docker create tls/ (owned by root) and the app named only the container
    # in its certificate; hand tls/ to the owner and regenerate it for this host's names.
    if [ -z "$sans" ] || [ ! -O "$bundle_dir/tls" ]; then
        mkdir -p "$bundle_dir/tls"
        sans=${sans:-$(detect_tls_sans)}
        compose run --rm --no-deps -T -e "TALLYBADGER_TLS_SANS=$sans" --entrypoint sh app -ec \
            'chown "$1" /app/tls && python -m tallybadger.tls self-signed' sh "$(id -u):$(id -g)" ||
            fail 'Could not create a certificate for this host.'
    fi
    add_setting TALLYBADGER_TLS native
    add_setting TALLYBADGER_TLS_SANS "$sans"
    has_setting TALLYBADGER_SERVICE_API_KEY || add_setting TALLYBADGER_SERVICE_API_KEY "$(new_service_key)"
    chmod 600 "$env_file"

    install_tbad "$stage/tbad" || fail "Could not write $tbad_path."
    "$tbad_path" restart
    offer_create_admin
    rm -f -- "$bundle_dir/tallybadger.sh"

    printf '\nFinished upgrading to tbad; tallybadger.sh has been removed.\n'
    printf 'From now on, manage this Instance with tbad (for example, tbad status).\n'
    case ":$PATH:" in
        *":$HOME/.local/bin:"*|*":$HOME/.local/bin/:"*) ;;
        *) printf '%s\n' "Warning: ~/.local/bin is not on your PATH, so the tbad command won't be found." \
            "Add it in your login scripts (for example, export PATH=\"\$HOME/.local/bin:\$PATH\" in ~/.profile)," \
            "then log in again. Until then, run $tbad_path." >&2 ;;
    esac
}

finish_upgrade
