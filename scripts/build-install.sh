#!/bin/sh
set -eu

if [ "$#" -ne 1 ]; then
    echo "Usage: $0 <default-image-tag> (writes install.sh to stdout)" >&2
    exit 2
fi
case "$1" in
    ''|[.-]*|*[!A-Za-z0-9_.-]*) echo "Invalid image tag." >&2; exit 2 ;;
esac
[ "${#1}" -le 128 ] || { echo "Invalid image tag." >&2; exit 2; }

root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
printf '#!/bin/sh\nset -eu\n\ndefault_image=%s\n\n' "$1"
printf "write_instance_files() {\n    cat > compose.yml <<'TALLYBADGER_COMPOSE'\n"
cat "$root/deploy/compose.yml"
printf "TALLYBADGER_COMPOSE\n    cat > tallybadger.sh <<'TALLYBADGER_MANAGEMENT'\n"
cat "$root/deploy/tallybadger.sh"
printf 'TALLYBADGER_MANAGEMENT\n    chmod +x tallybadger.sh\n}\n\n'
cat "$root/deploy/install.in.sh"
