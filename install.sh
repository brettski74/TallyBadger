#!/bin/sh
set -eu

fail() {
    printf 'TallyBadger installer: %s\n' "$*" >&2
    exit 1
}

usage() {
    printf '%s\n' 'Usage: sh install.sh [--kind uat|prod] [--name NAME] [--dir DIR]' \
        '  [--base-port PORT] [--image TAG] [--backup-dir DIR] [--backup-time HH:MM]' \
        '  [--backup-retention-days DAYS] [--timezone TZ] [--admin-user NAME] [--yes]'
}

ask() {
    if [ "$yes" = true ]; then
        printf '%s\n' "$2"
        return
    fi
    if [ -n "$2" ]; then
        printf '%s [%s]: ' "$1" "$2" >&2
    else
        printf '%s: ' "$1" >&2
    fi
    IFS= read -r answer || fail 'Input ended; use --yes for a non-interactive install.'
    printf '%s\n' "${answer:-$2}"
}

latest_release_tag() {
    response=$(curl -fsSL --max-time 10 \
        'https://api.github.com/repos/brettski74/TallyBadger/releases/latest' 2>/dev/null) || return 0
    printf '%s\n' "$response" | sed -n 's/.*"tag_name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1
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
    docker cp "$container:/opt/tallybadger/deploy/tbad" "$destination/tbad" || exit 1
)

# Writes $1 (a shipped tbad) to $3 with Instance directory $2 built in, replacing $3 atomically.
install_tbad() (
    source=$1
    target=$3
    mkdir -p -- "$(dirname -- "$target")" || exit 1
    staged="$target.tmp.$$"
    trap 'rm -f -- "$staged"' EXIT
    quoted=$(printf '%s\n' "$2" | sed "s/'/'\\\\''/g")
    TBAD_INSTANCE_LINE="instance_dir='$quoted'" awk '
        !done && /^instance_dir=$/ { print ENVIRON["TBAD_INSTANCE_LINE"]; done = 1; next }
        { print }
        END { if (!done) exit 1 }
    ' "$source" > "$staged" || exit 1
    chmod 755 "$staged" || exit 1
    mv -f -- "$staged" "$target"
)

# Prints the Instance directory built into an installed tbad; fails if $1 is not one.
tbad_instance_dir() {
    line=$(grep -m 1 "^instance_dir='" "$1" 2>/dev/null) || return 1
    value=${line#instance_dir=\'}
    value=${value%\'}
    [ -n "$value" ] || return 1
    printf '%s\n' "$value" | sed "s/'\\\\''/'/g"
}

one_instance_per_account() {
    existing=
    if [ -f "$registry" ]; then
        while IFS= read -r candidate; do
            if [ -n "$candidate" ] && [ -d "$candidate" ]; then
                existing=$candidate
                break
            fi
        done < "$registry"
    fi
    if [ -z "$existing" ] && { [ -e "$tbad_path" ] || [ -L "$tbad_path" ]; }; then
        existing=$(tbad_instance_dir "$tbad_path") ||
            fail "$tbad_path already exists and is not a TallyBadger Instance's tbad; move it aside first."
        [ -d "$existing" ] || existing=
    fi
    [ -z "$existing" ] ||
        fail "This account already has an Instance at $existing. Install each Instance under a separate user account."
}

slugify() {
    LC_ALL=C tr '[:upper:]' '[:lower:]' | LC_ALL=C sed 's/[^a-z0-9][^a-z0-9]*/-/g; s/^-//; s/-$//'
}

# Names and addresses this host answers to, for the generated certificate (TALLYBADGER_TLS_SANS).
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

detect_host_timezone() {
    if [ -r /etc/timezone ]; then
        tz=$(tr -d '[:space:]' < /etc/timezone)
        if [ -n "$tz" ]; then
            printf '%s\n' "$tz"
            return
        fi
    fi
    target=$(readlink /etc/localtime 2>/dev/null || true)
    case "$target" in
        *zoneinfo/*) printf '%s\n' "${target#*zoneinfo/}" ;;
        *) printf 'UTC\n' ;;
    esac
}

claimed_base() {
    [ -r "$1/.env" ] || return 0
    awk '
        /^[ \t]*(export[ \t]+)?COMPOSE_PROJECT_NAME[ \t]*=/ { instance = 1 }
        /^[ \t]*(export[ \t]+)?TALLYBADGER_BASE_PORT[ \t]*=/ {
            sub(/^[^=]+=[ \t]*/, "")
            sub(/[ \t]+#.*/, "")
            gsub(/[\047" \t\r]/, "")
            base = $0
        }
        END { if (instance && base ~ /^[0-9]+$/) print base }
    ' "$1/.env"
}

occupied_ports() {
    sockets=$(ss -H -tuan) || fail 'Could not read host ports with ss (iproute2).'
    printf '%s\n' "$sockets" | awk '{ sub(/^.*:/, "", $5); if ($5 ~ /^[0-9]+$/) print $5 }'
    published=$(docker ps --format '{{.Ports}}') || fail 'Could not query Docker published ports.'
    printf '%s\n' "$published" | awk '
        { while (match($0, /:[0-9]+->/)) {
            print substr($0, RSTART + 1, RLENGTH - 3)
            $0 = substr($0, RSTART + RLENGTH)
        } }
    '
    # A stopped Instance has no containers, but its tb-<slug>-<base>_<volume> database volume survives.
    volumes=$(docker volume ls --format '{{.Name}}') || fail 'Could not query Docker volumes.'
    printf '%s\n' "$volumes" | sed -n 's/^tb-.*-\([0-9][0-9]*\)_[^_]*$/\1/p' |
        awk '{ for (offset = 0; offset < 10; offset++) print $1 + offset }'
    docker_dirs=$(docker ps -a --filter label=com.docker.compose.project.working_dir \
        --format '{{.Label "com.docker.compose.project.working_dir"}}') || fail 'Could not query Docker Instances.'
    {
        printf '%s\n' "$docker_dirs"
        if [ -f "$registry" ]; then
            cat "$registry"
        fi
        printf '%s\n' "$HOME"/tallybadger-* "$(dirname -- "$dir")"/*
    } | while IFS= read -r candidate; do
        if [ -n "$candidate" ]; then
            claimed_base "$candidate"
        fi
    done | awk '{ for (offset = 0; offset < 10; offset++) print $1 + offset }'
}

choose_base() {
    printf '%s\n' "$ports" | awk -v requested="$1" '
        /^[0-9]+$/ { occupied[$1] = 1 }
        END {
            for (base = (requested ? requested : 9090); base <= 65526; base += 10) {
                for (i = 0; i < 10 && !(base + i in occupied); i++) {}
                if (i == 10) { print base; exit }
                if (requested) exit
            }
        }
    '
}

dotenv() {
    case "$2" in
        *"'"*|*'
'*) fail "$1 cannot contain single quotes or newlines." ;;
        *[!a-zA-Z0-9_./:@+-]*) printf "%s='%s'\n" "$1" "$2" ;;
        *) printf '%s=%s\n' "$1" "$2" ;;
    esac
}

read_secret() {
    printf '%s: ' "$1" >&2
    stty -echo 2>/dev/null || true
    IFS= read -r secret || { stty echo 2>/dev/null || true; fail 'Input ended; use --yes and run tbad create-admin later.'; }
    stty echo 2>/dev/null || true
    printf '\n' >&2
    printf '%s\n' "$secret"
}

# Repeats the password prompt until the app accepts it (tallybadger-admin exits 2 on a rejected password).
create_first_admin() {
    admin_user=${admin_user:-$(ask 'Admin username' admin)}
    while :; do
        first=$(read_secret "Password for $admin_user")
        second=$(read_secret 'Repeat it')
        if printf '%s\n%s\n' "$first" "$second" | "$tbad_path" create-admin --username "$admin_user"; then
            return
        else
            rc=$?
        fi
        [ "$rc" -eq 2 ] || fail "Could not create the admin User $admin_user; run tbad create-admin once it is fixed."
    done
}

yes=false
kind= name= dir= base= image= backup_dir= backup_time= retention= timezone= admin_user=
while [ "$#" -gt 0 ]; do
    case "$1" in
        --help|-h) usage; exit ;;
        --yes) yes=true; shift; continue ;;
        --kind|--name|--dir|--base-port|--image|--backup-dir|--backup-time|--backup-retention-days|--timezone|--admin-user)
            [ "$#" -ge 2 ] && [ -n "$2" ] || fail "$1 needs a value."
            case "$2" in --*) fail "$1 needs a value." ;; esac
            ;;
        *) fail "Unknown option: $1 (see --help)." ;;
    esac
    case "$1" in
        --kind) kind=$2 ;;
        --name) name=$2 ;;
        --dir) dir=$2 ;;
        --base-port) base=$2 ;;
        --image) image=$2 ;;
        --backup-dir) backup_dir=$2 ;;
        --backup-time) backup_time=$2 ;;
        --backup-retention-days) retention=$2 ;;
        --timezone) timezone=$2 ;;
        --admin-user) admin_user=$2 ;;
    esac
    shift 2
done

registry="${XDG_STATE_HOME:-$HOME/.local/state}/tallybadger/instances"
tbad_path="$HOME/.local/bin/tbad"
one_instance_per_account

kind=${kind:-$(ask 'Instance kind (uat or prod)' uat)}
case "$kind" in
    uat) default_name=UAT ;;
    prod) default_name=Prod ;;
    *) fail 'Instance kind must be uat or prod.' ;;
esac
name=${name:-$(ask 'Instance name' "$default_name")}
default_dir="$HOME/tallybadger"
available_dir=$default_dir
suffix=2
while [ -e "$available_dir" ] || [ -L "$available_dir" ]; do
    available_dir="$default_dir-$suffix"
    suffix=$((suffix + 1))
done
dir=${dir:-$(ask 'Instance directory' "$available_dir")}
case "$dir" in
    '~/'*) dir="$HOME/${dir#'~/'}" ;;
    /*) ;;
    *) dir="$PWD/$dir" ;;
esac
existing_directory() {
    fail "$dir already exists. To update an existing Instance, run tbad upgrade <tag> as its owner."
}
[ ! -e "$dir" ] && [ ! -L "$dir" ] || existing_directory

docker compose version >/dev/null || fail 'Docker with the Compose plugin is required.'
ports=$(occupied_ports) || exit 1
if [ -z "$base" ]; then
    first=$(choose_base '')
    [ -n "$first" ] || fail 'No free 10-port block at or above 9090.'
    base=$(ask 'Base port' "$first")
fi
case "$base" in
    ''|0*|*[!0-9]*|??????*) fail 'TALLYBADGER_BASE_PORT must be an integer from 1 to 65526.' ;;
esac
[ "$base" -le 65526 ] || fail 'TALLYBADGER_BASE_PORT must be an integer from 1 to 65526.'
[ -n "$(choose_base "$base")" ] || fail "Port block $base-$((base + 9)) is already in use or claimed."

if [ -z "$image" ]; then
    image=$(ask 'Image tag or reference' "$(latest_release_tag)")
fi
[ -n "$image" ] || fail 'No image selected; specify --image TAG.'
tag=${image##*:}
case "$image" in
    ''|*[!A-Za-z0-9_./:-]*) fail 'Invalid image tag or reference.' ;;
esac
if [ "$kind" = prod ] && ! printf '%s\n' "$tag" | grep -Eq '^[0-9]{8}-[0-9]{4}$'; then
    fail 'Prod requires a Release image tag (YYYYMMDD-HHMM).'
fi
if ! printf '%s\n' "$tag" | grep -Eq '^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$'; then
    fail 'Invalid image tag or reference.'
fi
case "$image" in
    *:*) ;;
    *) image="ghcr.io/brettski74/tallybadger:$image" ;;
esac
backup_dir=${backup_dir:-$(ask 'Backup directory' "$dir/backups")}
backup_time=${backup_time:-$(ask 'Backup time' 03:00)}
retention=${retention:-$(ask 'Backup retention (days)' 30)}
timezone=${timezone:-$(ask 'Timezone' "$(detect_host_timezone)")}
printf '%s\n' "$backup_time" | grep -Eq '^([01][0-9]|2[0-3]):[0-5][0-9]$' || fail 'Backup time must be HH:MM.'
case "$retention" in
    ''|*[!0-9]*) fail 'Backup retention must be a non-negative number of days.' ;;
esac

project_slug=$(basename -- "$dir" | slugify)
settings=$(
    dotenv COMPOSE_PROJECT_NAME "tb-${project_slug:-$kind}-$base" &&
    dotenv TALLYBADGER_IMAGE "$image" &&
    dotenv TALLYBADGER_BASE_PORT "$base" &&
    dotenv TALLYBADGER_DB_VOLUME pgdata &&
    dotenv TALLYBADGER_INSTANCE_KIND "$kind" &&
    dotenv TALLYBADGER_INSTANCE_NAME "$name" &&
    dotenv TALLYBADGER_BACKUP_DIR "$backup_dir" &&
    dotenv TALLYBADGER_BACKUP_TIME "$backup_time" &&
    dotenv TALLYBADGER_BACKUP_RETENTION_DAYS "$retention" &&
    dotenv TZ "$timezone" &&
    dotenv TALLYBADGER_TLS native &&
    dotenv TALLYBADGER_TLS_SANS "$(detect_tls_sans)"
) || exit 1

stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
copy_deploy_files "$image" "$stage" || fail "Could not get Instance files from $image."

mkdir -p -- "$(dirname -- "$dir")"
mkdir -- "$dir" || {
    [ ! -e "$dir" ] && [ ! -L "$dir" ] || existing_directory
    fail "Could not create $dir."
}
cd -- "$dir"
dir=$(pwd -P)
mv -- "$stage/compose.yml" .
(umask 077; printf '%s\n' "$settings" > .env)
mkdir -p -- "$(dirname -- "$registry")"
printf '%s\n' "$dir" >> "$registry"
install_tbad "$stage/tbad" "$dir" "$tbad_path" || fail "Could not write $tbad_path."
"$tbad_path" install
if [ "$yes" = false ]; then
    create_first_admin
fi
printf '\nTallyBadger is healthy: https://localhost:%s (or use this host\047s LAN address).\n' "$base"
printf 'It uses a self-signed certificate until you install one; browsers will warn until then.\n'
printf 'Manage this Instance with tbad:\n'
printf '  tbad %s\n' status 'up | down | restart' 'logs [-f] [app|db|backup]' backup 'upgrade <tag>' \
    'reset-uat [snapshot] (UAT only)' 'install-cert <cert.pem> <key.pem> | --self-signed' \
    'create-admin [--username NAME]' 'reset-password <username>' rotate-service-key
if [ "$yes" = true ]; then
    printf '\nNo admin User yet: run tbad create-admin to create one, then sign in.\n'
fi
case ":$PATH:" in
    *":$HOME/.local/bin:"*|*":$HOME/.local/bin/:"*) ;;
    *) printf '%s\n' "Warning: ~/.local/bin is not on your PATH, so the tbad command won't be found." \
        "Add it in your login scripts (for example, export PATH=\"\$HOME/.local/bin:\$PATH\" in ~/.profile)," \
        "then log in again. Until then, run $tbad_path." >&2 ;;
esac
