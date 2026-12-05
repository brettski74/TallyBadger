#!/usr/bin/env bash
set -euo pipefail

project="tallybadger-smoke-$$"
release="20261130-0300"
image="$project:$release"
upgrade_release="20261130-0400"
upgrade_image="$project:$upgrade_release"
uat_release="pr-320"
uat_image="$project:$uat_release"
broken_tag="20261130-0500"
broken_image="$project:$broken_tag"
# The last commit before #322: its Instances are managed with tallybadger.sh, not tbad.
legacy_commit="a4a6f7db916e7e8f9dc4d6c3993cd1ff4ab33979"
legacy_release="20261129-0300"
legacy_image="$project:$legacy_release"
fixture_dir="$(mktemp -d)"
database_url="postgresql://tallybadger:smoke@db:5432/tallybadger"
instance_name="Image smoke test"
deploy_projects=("$project-prod" "$project-uat")
# Each Instance runs under its own OS user account.
prod_user="tbsmoke-prod-$$"
uat_user="tbsmoke-uat-$$"
legacy_user="tbsmoke-legacy-$$"

as_user() {
  local user="$1"
  shift
  (cd / && sudo -u "$user" -H -- "$@")
}

home_of() {
  getent passwd "$1" | cut -d: -f6
}

# The Instance's .env is private to its owner, so inspect it with sudo.
deploy_compose() {
  local directory="$1"
  shift
  sudo docker compose --project-directory "$directory" --env-file "$directory/.env" -f "$directory/compose.yml" "$@"
}

read_env() {
  sudo cat "$1/.env"
}

# Prints "<SHA-256 fingerprint> <subjectAltName>" for the certificate served at host:port.
served_certificate() {
  local pem
  pem="$(openssl s_client -connect "$1" -servername localhost < /dev/null 2>/dev/null | openssl x509)"
  printf '%s %s\n' "$(openssl x509 -noout -fingerprint -sha256 <<< "$pem" | cut -d= -f2)" \
    "$(openssl x509 -noout -ext subjectAltName <<< "$pem" | tail -n 1 | tr -d ' ')"
}

curl() {
  command curl --insecure "$@"
}

# reset-uat imports in-process in the app container (#336), so it needs no HTTP credential.
reset_uat_in_process=true
smoke_password='smoke passphrase 1'

# api URL [curl args...]: a signed-in request with that Instance's cookie jar and Origin.
api() {
  local url="$1" origin jar
  shift
  origin="$(sed -E 's|^(https?://[^/]+).*|\1|' <<< "$url")"
  jar="$fixture_dir/cookies-$(tr -c 'a-zA-Z0-9' _ <<< "$origin")"
  curl -fsS -b "$jar" -c "$jar" -H "Origin: $origin" "$@" "$url"
}

sign_in() {
  api "$1/auth/login" -H 'Content-Type: application/json' \
    --data "{\"username\":\"smoke\",\"password\":\"$smoke_password\"}" | jq -e '.username == "smoke"'
}

cleanup() {
  local status=$?
  if (( status != 0 )); then
    docker logs "$project-app" >&2 || true
    docker logs "$project-failure" >&2 || true
  fi
  local user directory
  for user in "$prod_user" "$uat_user" "$legacy_user"; do
    getent passwd "$user" >/dev/null || continue
    for directory in "$(home_of "$user")"/"$project"-*; do
      if sudo test -f "$directory/.env"; then
        if (( status != 0 )); then
          deploy_compose "$directory" logs >&2 || true
        fi
        deploy_compose "$directory" down -v >/dev/null 2>&1 || true
      fi
    done
    sudo userdel -r "$user" >/dev/null 2>&1 || true
  done
  docker rm -f -v "$project-app" "$project-failure" "$project-db" >/dev/null 2>&1 || true
  docker network rm "$project" >/dev/null 2>&1 || true
  docker image rm "$image" "$upgrade_image" "$uat_image" "$broken_image" "$legacy_image" >/dev/null 2>&1 || true
  rm -rf "$fixture_dir"
}
trap cleanup EXIT

docker build --build-arg "TALLYBADGER_RELEASE=$release" -t "$image" .
docker build --build-arg "TALLYBADGER_RELEASE=$uat_release" -t "$uat_image" .
# Distinguish the new image's files from the original ones.
docker build -t "$upgrade_image" - <<EOF
FROM $image
RUN printf '\\n# Upgrade smoke fixture\\n' | tee -a /opt/tallybadger/deploy/compose.yml >> /opt/tallybadger/deploy/tbad
ENV TALLYBADGER_RELEASE=$upgrade_release
EOF
docker run --rm --entrypoint sh "$image" -ec '
  if command -v node; then exit 1; fi
  scanimage --version
  test -n "$(find /usr/lib -name libsane-hpaio.so.1 -print -quit)"
'

docker network create "$project"
docker run -d --name "$project-db" --network "$project" --network-alias db \
  -e POSTGRES_USER=tallybadger -e POSTGRES_PASSWORD=smoke -e POSTGRES_DB=tallybadger \
  postgres:16-alpine
for attempt in {1..60}; do
  if docker exec "$project-db" pg_isready -h 127.0.0.1 -U tallybadger -d tallybadger; then
    break
  fi
  sleep 1
done
docker exec "$project-db" pg_isready -h 127.0.0.1 -U tallybadger -d tallybadger

docker run -d --name "$project-app" --network "$project" -p 127.0.0.1::8080 \
  -e "TALLYBADGER_DATABASE_URL=$database_url" -e TALLYBADGER_TLS_SANS=smoke.example,127.0.0.1 \
  -e "TALLYBADGER_INSTANCE_NAME=$instance_name" -e TALLYBADGER_INSTANCE_KIND=uat "$image"
base_url="https://$(docker port "$project-app" 8080/tcp)"
curl --fail --silent --show-error --max-time 2 --retry 30 --retry-all-errors --retry-delay 1 \
  "$base_url/health" | jq -e --arg release "$release" --arg name "$instance_name" '
  .status == "ok" and .app == "TallyBadger" and .release == $release
  and .instance_name == $name and .instance_kind == "uat"
'
index="$(curl -fsS "$base_url/")"
asset="$(sed -nE 's|.*<script[^>]+src="(/assets/[^"]+)".*|\1|p' <<< "$index")"
test -n "$asset"
curl -fsS "$base_url$asset" -o "$fixture_dir/app.js"
test -s "$fixture_dir/app.js"
# Every image bundles the Companion app built from its own source, versioned by its release and build time.
curl -fsS "$base_url/companion-app/version" | jq -e --arg release "$release" '
  .version_name == $release and .version_code > 1
'
curl -fsS -o "$fixture_dir/capture.apk" -w '%{content_type}' "$base_url/companion-app/apk" |
  grep -Fxq 'application/vnd.android.package-archive'
test "$(head -c 2 "$fixture_dir/capture.apk")" = PK
test "$(curl -sS -o "$fixture_dir/anonymous.json" -w '%{http_code}' "$base_url/accounts")" = 401
jq -e '.users_exist == false' "$fixture_dir/anonymous.json"
printf '%s\n%s\n' "$smoke_password" "$smoke_password" |
  docker exec -i "$project-app" tallybadger-admin create-admin --username smoke
sign_in "$base_url"
api "$base_url/accounts" | jq -e 'type == "array"'
served_certificate "$(docker port "$project-app" 8080/tcp)" | grep -E ' DNS:smoke.example,IPAddress:127.0.0.1$' > /dev/null
if command curl -fsS --max-time 2 "http://$(docker port "$project-app" 8080/tcp)/health"; then
  echo "The app answered plain HTTP in native TLS mode." >&2
  exit 1
fi
docker logs "$project-app" 2>&1 | grep -F 'Generated a self-signed certificate for smoke.example, 127.0.0.1' > /dev/null

if docker run --rm -e "TALLYBADGER_DATABASE_URL=$database_url" --network "$project" \
  -e TALLYBADGER_TLS=off -e TALLYBADGER_INSTANCE_KIND=prod "$image" > "$fixture_dir/off-prod.log" 2>&1; then
  echo "A Prod app unexpectedly started with TALLYBADGER_TLS=off." >&2
  exit 1
fi
grep -Fq 'TALLYBADGER_TLS=off is for development only' "$fixture_dir/off-prod.log"
if docker run --rm -e "TALLYBADGER_DATABASE_URL=$database_url" --network "$project" \
  -e TALLYBADGER_TLS=off -e TALLYBADGER_INSTANCE_KIND=uat "$image" > "$fixture_dir/off-uat.log" 2>&1; then
  echo "A UAT app unexpectedly started with TALLYBADGER_TLS=off." >&2
  exit 1
fi
grep -Fq 'TALLYBADGER_TLS=off is for development only' "$fixture_dir/off-uat.log"

printf "SELECT 'smoke migration failure'::integer;\n" > "$fixture_dir/999_smoke_failure.sql"
printf "SELECT 'already applied migration was replayed'::integer;\n" > "$fixture_dir/001_placeholder.sql"
docker run -d --name "$project-failure" --network "$project" \
  -e "TALLYBADGER_DATABASE_URL=$database_url" \
  --mount "type=bind,source=$fixture_dir/001_placeholder.sql,target=/app/sql/001_placeholder.sql,readonly" \
  --mount "type=bind,source=$fixture_dir/999_smoke_failure.sql,target=/app/sql/999_smoke_failure.sql,readonly" \
  "$image"
exit_code="$(timeout 30 docker wait "$project-failure")"
test "$exit_code" -ne 0
docker logs "$project-failure" 2>&1 | grep -F 'invalid input syntax for type integer: "smoke migration failure"'
echo "Deployed app image smoke test passed."

assert_deploy_files() {
  local reference="$1" directory="$2" tbad="$3"
  docker run --rm --entrypoint cat "$reference" /opt/tallybadger/deploy/compose.yml | cmp - "$directory/compose.yml"
  docker run --rm --entrypoint cat "$reference" /opt/tallybadger/deploy/tbad | grep -v '^instance_dir=' |
    cmp - <(grep -v '^instance_dir=' "$tbad")
  grep -Fxq "instance_dir='$directory'" "$tbad"
  test -x "$tbad"
  test ! -e "$directory/tallybadger.sh"
}

chmod 755 "$fixture_dir"
install -m 644 install.sh "$fixture_dir/install.sh"
for user in "$prod_user" "$uat_user"; do
  sudo useradd --create-home --groups docker --shell /bin/sh "$user"
  # Lets the UAT account read Prod's backups for reset-uat, and this script inspect both.
  sudo chmod 755 "$(home_of "$user")"
done
prod_home="$(home_of "$prod_user")"
uat_home="$(home_of "$uat_user")"
custom_uat_backups="$uat_home/custom-uat-backups"
unset TALLYBADGER_BASE_PORT

for kind in prod uat; do
  user_var="${kind}_user"
  home_var="${kind}_home"
  user="${!user_var}"
  home="${!home_var}"
  directory="$home/$project-$kind"
  tbad="$home/.local/bin/tbad"
  name="Deploy smoke $kind"
  settings=()
  path="/usr/bin:/bin"
  selected_image="$image"
  if [[ "$kind" == uat ]]; then
    selected_image="$uat_image"
    path="$home/.local/bin:$path"
    settings=(--backup-dir "$custom_uat_backups" --backup-retention-days 7 --timezone America/Chicago)
  fi
  install_output="$(as_user "$user" env PATH="$path" sh "$fixture_dir/install.sh" \
    --kind "$kind" --name "$name" --dir "$directory" --image "$selected_image" --yes "${settings[@]}" \
    2> "$fixture_dir/$kind-install.err")"
  cat "$fixture_dir/$kind-install.err" >&2
  if [[ "$kind" == prod ]]; then
    grep -Fq '~/.local/bin is not on your PATH' "$fixture_dir/$kind-install.err"
  elif grep -Fq '~/.local/bin is not on your PATH' "$fixture_dir/$kind-install.err"; then
    echo "The installer warned about PATH although ~/.local/bin is on it." >&2
    exit 1
  fi
  assert_deploy_files "$selected_image" "$directory" "$tbad"
  port="$(read_env "$directory" | sed -n 's/^TALLYBADGER_BASE_PORT=//p')"
  printf -v "${kind}_port" '%s' "$port"
  grep -Fq "TallyBadger is healthy: https://localhost:$port " <<< "$install_output"
  grep -Fxq '  tbad status' <<< "$install_output"
  test "$(sudo stat -c '%a %U' "$directory/.env")" = "600 $user"
  read_env "$directory" | grep -E '^TALLYBADGER_DB_PASSWORD=[[:xdigit:]]{64}$' > /dev/null
  read_env "$directory" | grep -Fx "TALLYBADGER_INSTANCE_KIND=$kind" > /dev/null
  read_env "$directory" | grep -Fx 'TALLYBADGER_TLS=native' > /dev/null
  sans="$(read_env "$directory" | sed -n "s/^TALLYBADGER_TLS_SANS='\\(.*\\)'$/\\1/p")"
  [[ ",$sans," == ",$(hostname),"*",localhost,127.0.0.1,app," ]]
  served_certificate "127.0.0.1:$port" | grep -F "DNS:$(hostname)," > /dev/null
  test "$(sudo stat -L -c '%a %U' "$directory/tls/key.pem")" = "600 $user"
  test "$(sudo stat -L -c '%U' "$directory/tls/cert.pem")" = "$user"

  db_id="$(deploy_compose "$directory" ps -q db)"
  app_id="$(deploy_compose "$directory" ps -q app)"
  backup_id="$(deploy_compose "$directory" ps -q backup)"
  test -n "$backup_id"
  test -z "$(docker port "$db_id")"
  test "$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Name}}{{end}}{{end}}' "$db_id")" = "tb-$project-$kind-${port}_pgdata"
  test "$(docker inspect --format '{{.State.Health.Status}}' "$app_id")" = healthy
  for container in "$db_id" "$app_id" "$backup_id"; do
    test "$(docker inspect --format '{{.HostConfig.RestartPolicy.Name}}' "$container")" = unless-stopped
  done
  docker exec "$db_id" sh -ec 'test "${TZ+set}" != set || test -n "$TZ"'
  docker exec "$app_id" python -c 'import os; assert os.environ.get("TZ") != ""'
  docker exec "$backup_id" python -c 'import os; assert os.environ.get("TZ") != ""'
  if [[ "$kind" == uat ]]; then
    docker exec "$backup_id" python -c '
from datetime import datetime
dt = datetime.now().astimezone()
offset = dt.utcoffset()
assert offset is not None and offset.total_seconds() in (-21600, -18000), dt.isoformat()
'
  fi
  docker logs "$backup_id" 2>&1 | grep -F 'Backup service started: daily at 03:00 local time' > /dev/null
done
test "$prod_port" != "$uat_port"

prod_dir="$prod_home/$project-prod"
uat_dir="$uat_home/$project-uat"
prod_env="$prod_dir/.env"
uat_env="$uat_dir/.env"
prod_url="https://127.0.0.1:$prod_port"
uat_url="https://127.0.0.1:$uat_port"

prod_tbad() {
  as_user "$prod_user" "$prod_home/.local/bin/tbad" "$@"
}

uat_tbad() {
  as_user "$uat_user" "$uat_home/.local/bin/tbad" "$@"
}

if as_user "$prod_user" sh "$fixture_dir/install.sh" --kind uat --name Second --image "$uat_image" --yes \
  > /dev/null 2> "$fixture_dir/second-install.err"; then
  echo "A second Instance unexpectedly installed in the Prod account." >&2
  exit 1
fi
grep -Fq "This account already has an Instance at $prod_dir." "$fixture_dir/second-install.err"
test ! -e "$prod_home/tallybadger-second"
assert_deploy_files "$image" "$prod_dir" "$prod_home/.local/bin/tbad"
echo "A second install in the Prod account was refused."

read_env "$prod_dir" | grep -v '^TZ=' > "$fixture_dir/no-tz.env"
sudo env -u TZ docker compose --project-directory "$prod_dir" \
  --env-file "$fixture_dir/no-tz.env" \
  -f "$prod_dir/compose.yml" config | grep -E '^[[:space:]]*TZ:[[:space:]]*null$' > /dev/null

test "$(read_env "$prod_dir" | grep '^TALLYBADGER_DB_PASSWORD=')" != "$(read_env "$uat_dir" | grep '^TALLYBADGER_DB_PASSWORD=')"
uat_password="$(read_env "$uat_dir" | grep '^TALLYBADGER_DB_PASSWORD=')"
as_user "$uat_user" sh -c 'printf "\nTALLYBADGER_PUBLISH_DB=true\n" >> "$1"' sh "$uat_env"
uat_tbad install
test "$(read_env "$uat_dir" | grep '^TALLYBADGER_DB_PASSWORD=')" = "$uat_password"
test "$(docker port "$(deploy_compose "$uat_dir" ps -q db)" 5432/tcp)" = "127.0.0.1:$((uat_port + 1))"

for kind in prod uat; do
  printf '%s\n%s\n' "$smoke_password" "$smoke_password" | "${kind}_tbad" create-admin --username smoke
done
sign_in "$prod_url"
sign_in "$uat_url"

create_account() {
  api "$1/accounts" -H 'Content-Type: application/json' \
    --data "{\"name\":\"$2\",\"type\":\"asset\"}" >/dev/null
}

create_account "$prod_url" "First Prod account"
create_account "$uat_url" "UAT-only account"

# url username: a Viewer that only that Instance has, until reset-uat --with-users.
create_viewer() {
  local viewer_role
  viewer_role="$(api "$1/roles" | jq -e '.[] | select(.name == "Viewer") | .id')"
  api "$1/users" -H 'Content-Type: application/json' \
    --data "{\"username\":\"$2\",\"password\":\"$smoke_password\",\"role_id\":$viewer_role}" >/dev/null
}
create_viewer "$prod_url" prodclerk
create_viewer "$uat_url" uatclerk

grep -Fq 'Application startup complete' <<< "$(prod_tbad logs app)"
grep -Fq 'Backup service started' <<< "$(prod_tbad logs)"
prod_tbad down
test -z "$(deploy_compose "$prod_dir" ps -aq)"
if prod_tbad status > "$fixture_dir/down-status"; then
  echo "status unexpectedly succeeded with the Prod Instance down." >&2
  exit 1
fi
grep -Fxq 'Health: unavailable' "$fixture_dir/down-status"
grep -Fxq 'app: stopped' "$fixture_dir/down-status"
prod_tbad up
api "$prod_url/accounts" | jq -e 'any(.[]; .name == "First Prod account")'
app_before_restart="$(deploy_compose "$prod_dir" ps -q app)"
prod_tbad restart
test "$(deploy_compose "$prod_dir" ps -q app)" != "$app_before_restart"
api "$prod_url/accounts" | jq -e 'any(.[]; .name == "First Prod account")'
echo "tbad up, down, restart and logs managed the Prod Instance."

for kind in prod uat; do
  user_var="${kind}_user"
  home_var="${kind}_home"
  user="${!user_var}"
  directory="${!home_var}/$project-$kind"
  port_var="${kind}_port"
  if [[ "$kind" == prod ]]; then
    backup_dir="$directory/backups"
  else
    backup_dir="$custom_uat_backups"
  fi

  status_output="$("${kind}_tbad" status)"
  printf '%s\n' "$status_output"
  if [[ "$kind" == prod ]]; then
    grep -Fxq "Release: $release" <<< "$status_output"
  else
    grep -Fxq "Release: $uat_release" <<< "$status_output"
  fi
  grep -Fxq "Instance: Deploy smoke $kind" <<< "$status_output"
  grep -Fxq 'Health: ok' <<< "$status_output"
  grep -Fxq 'Users: yes' <<< "$status_output"
  for service in app db backup; do
    grep -Fxq "$service: running" <<< "$status_output"
  done
  grep -Fxq 'Newest snapshot: none' <<< "$status_output"
  fingerprint="$(served_certificate "127.0.0.1:${!port_var}" | cut -d' ' -f1)"
  grep -Fxq "Certificate SHA-256: $fingerprint" <<< "$status_output"
  grep -Eq '^Certificate expires: [0-9]{4}-[0-9]{2}-[0-9]{2} \(in 82[45] days\)$' <<< "$status_output"
  if grep -q '^Warning:' <<< "$status_output"; then
    echo "status warned about a fresh certificate." >&2
    exit 1
  fi
  curl -fsS "https://127.0.0.1:${!port_var}/health" | jq -e --arg kind "$kind" '
    .status == "ok" and .instance_name == ("Deploy smoke " + $kind) and .instance_kind == $kind
  '
  api "https://127.0.0.1:${!port_var}/accounts" | jq -e 'type == "array"'

  expired_snapshot="$backup_dir/tallybadger-complete-20200101-020000.tar.gz"
  unrelated_file="$backup_dir/keep-me.txt"
  as_user "$user" sh -ec 'printf expired > "$1"; printf keep > "$2"; touch -d "45 days ago" "$1" "$2"' \
    sh "$expired_snapshot" "$unrelated_file"

  "${kind}_tbad" backup
  test ! -e "$expired_snapshot"
  test -f "$unrelated_file"

  shopt -s nullglob
  snapshots=("$backup_dir"/tallybadger-complete-*.tar.gz)
  shopt -u nullglob
  test "${#snapshots[@]}" -eq 1
  snapshot="${snapshots[0]}"
  tar -xzOf "$snapshot" metadata.json | jq -e '.export_type == "complete"'

  status_after_backup="$("${kind}_tbad" status)"
  grep -Fxq "Newest snapshot: $(basename "$snapshot")" <<< "$status_after_backup"
  if [[ "$kind" == prod ]]; then
    prod_snapshot="$snapshot"
  fi
done

deploy_compose "$prod_dir" exec -T backup touch -d '1 day ago' "/backups/${prod_snapshot##*/}"
create_account "$prod_url" "Second Prod account"
prod_tbad backup

service_key() {
  read_env "$1" | sed -n 's/^TALLYBADGER_SERVICE_API_KEY=//p'
}

# url key [curl args...]: the HTTP status of a Bearer request (POST Snapshot export by default).
bearer_status() {
  local url="$1" key="$2"
  shift 2
  curl -sS -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $key" "${@:--XPOST}" "$url"
}

old_key="$(service_key "$prod_dir")"
test -n "$old_key"
export_url="$prod_url/backup/export?export_type=configuration"
test "$(bearer_status "$export_url" "$old_key")" = 200
test "$(bearer_status "$prod_url/accounts" "$old_key" -XGET)" = 403
test "$(bearer_status "$prod_url/backup/import" "$old_key")" = 403
prod_tbad rotate-service-key
new_key="$(service_key "$prod_dir")"
test -n "$new_key" && test "$new_key" != "$old_key"
test "$(bearer_status "$export_url" "$old_key")" = 401
test "$(bearer_status "$export_url" "$new_key")" = 200
prod_tbad backup | grep -F 'Saved snapshot: ' > /dev/null
test "$(sudo stat -c '%a %U' "$prod_env")" = "600 $prod_user"
echo "The backup service exported with the System API key, which rotate-service-key replaced."

if "$reset_uat_in_process"; then
as_user "$uat_user" sh -c 'printf "\nTALLYBADGER_PROD_BACKUP_DIR=%s\n" "$2" >> "$1"' sh "$uat_env" "$prod_dir/backups"

uat_tbad reset-uat "$prod_snapshot"
api "$uat_url/accounts" | jq -e 'map(.name) |
  index("First Prod account") != null and index("Second Prod account") == null and
  index("UAT-only account") == null'

uat_tbad reset-uat
api "$uat_url/accounts" | jq -e 'map(.name) |
  index("First Prod account") != null and index("Second Prod account") != null and
  index("UAT-only account") == null'
api "$uat_url/users" | jq -e 'map(.username) | index("uatclerk") != null and index("prodclerk") == null'

uat_tbad reset-uat --with-users
if api "$uat_url/users" >/dev/null 2>&1; then
  echo "reset-uat --with-users left a UAT Session signed in." >&2
  exit 1
fi
sign_in "$uat_url"
api "$uat_url/users" | jq -e 'map(.username) | index("prodclerk") != null and index("uatclerk") == null'
api "$uat_url/accounts" | jq -e 'any(.[]; .name == "Second Prod account")'

assert_prod_refuses_reset() {
  local output
  if output=$(prod_tbad reset-uat "$prod_snapshot" 2>&1); then
    echo "reset-uat unexpectedly succeeded against Prod." >&2
    exit 1
  fi
  printf '%s\n' "$output"
  grep -Fq 'reset-uat refuses to reset a Prod instance' <<< "$output"
  api "$prod_url/accounts" | jq -e 'any(.[]; .name == "Second Prod account")'
}

assert_prod_refuses_reset
as_user "$prod_user" sed -i 's/^TALLYBADGER_INSTANCE_KIND=prod$/TALLYBADGER_INSTANCE_KIND=uat/' "$prod_env"
assert_prod_refuses_reset
as_user "$prod_user" sed -i 's/^TALLYBADGER_INSTANCE_KIND=uat$/TALLYBADGER_INSTANCE_KIND=prod/' "$prod_env"
echo "UAT erase-reload (with and without --with-users) and Prod refusal smoke tests passed."
fi

# Certificates for install-cert, made with the app image's own crypto library.
cert_dir="$fixture_dir/certs"
mkdir -m 755 "$cert_dir"
docker run --rm --entrypoint python -v "$cert_dir:/certs" -e "HOST_NAME=$(hostname)" "$image" -c '
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

now = datetime.now(timezone.utc)


def write(name, san, not_after, days_valid=1, key=None):
    key = key or ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, san)])
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(not_after - timedelta(days=days_valid)).not_valid_after(not_after)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(san)]), critical=False)
            .sign(key, hashes.SHA256()))
    Path(f"/certs/{name}-cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    Path(f"/certs/{name}-key.pem").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


host = os.environ["HOST_NAME"]
write("good", host, now + timedelta(days=20), days_valid=40)
write("other", "other.example.com", now + timedelta(days=90), days_valid=90)
write("expired", host, now - timedelta(days=1), days_valid=30)
write("mismatch", host, now + timedelta(days=90), days_valid=90)
os.replace("/certs/good-key.pem", "/certs/mismatch-key.pem")
write("good", host, now + timedelta(days=20), days_valid=40)
for path in Path("/certs").iterdir():
    path.chmod(0o644)
'

uat_fingerprint() {
  served_certificate "127.0.0.1:$uat_port" | cut -d' ' -f1
}

assert_install_cert_rejected() {
  local name="$1" message="$2" before
  before="$(uat_fingerprint)"
  if uat_tbad install-cert "$cert_dir/$name-cert.pem" "$cert_dir/$name-key.pem" 2> "$fixture_dir/install-cert.err"; then
    echo "install-cert unexpectedly accepted the $name certificate." >&2
    exit 1
  fi
  grep -Fq "$message" "$fixture_dir/install-cert.err"
  test "$(uat_fingerprint)" = "$before"
}

assert_install_cert_rejected mismatch 'does not match the certificate'
assert_install_cert_rejected expired 'expired on'
assert_install_cert_rejected other 'names none of TALLYBADGER_TLS_SANS'

uat_tbad install-cert "$cert_dir/good-cert.pem" "$cert_dir/good-key.pem"
good_fingerprint="$(openssl x509 -noout -fingerprint -sha256 -in "$cert_dir/good-cert.pem" | cut -d= -f2)"
curl --fail --silent --max-time 2 --retry 30 --retry-all-errors --retry-delay 1 "$uat_url/health" > /dev/null
test "$(uat_fingerprint)" = "$good_fingerprint"
status_output="$(uat_tbad status)"
grep -Fxq "Certificate SHA-256: $good_fingerprint" <<< "$status_output"
grep -Eq '^Warning: the certificate expires in (19|20) days; renew it with tbad install-cert\.$' <<< "$status_output"

uat_tbad install-cert --force "$cert_dir/other-cert.pem" "$cert_dir/other-key.pem"
curl --fail --silent --max-time 2 --retry 30 --retry-all-errors --retry-delay 1 "$uat_url/health" > /dev/null
served_certificate "127.0.0.1:$uat_port" | grep -F ' DNS:other.example.com' > /dev/null

uat_tbad install-cert --self-signed
curl --fail --silent --max-time 2 --retry 30 --retry-all-errors --retry-delay 1 "$uat_url/health" > /dev/null
served_certificate "127.0.0.1:$uat_port" | grep -F " DNS:$(hostname)," > /dev/null
test "$(sudo stat -L -c '%a %U' "$uat_dir/tls/key.pem")" = "600 $uat_user"
echo "install-cert installed, rejected and regenerated UAT certificates."

as_user "$uat_user" sh -c 'printf "\nTALLYBADGER_TLS=proxy\n" >> "$1"' sh "$uat_env"
uat_tbad up
test "$(docker port "$(deploy_compose "$uat_dir" ps -q app)" 8080/tcp)" = "127.0.0.1:$uat_port"
command curl -fsS "http://127.0.0.1:$uat_port/health" | jq -e '.status == "ok"'
uat_tbad backup | grep -F 'Saved snapshot: ' > /dev/null
as_user "$uat_user" sed -i 's/^TALLYBADGER_TLS=proxy$/TALLYBADGER_TLS=off/' "$uat_env"
if uat_tbad up 2> "$fixture_dir/tls-off.err"; then
  echo "tbad unexpectedly accepted TALLYBADGER_TLS=off." >&2
  exit 1
fi
grep -Fq 'TALLYBADGER_TLS must be native or proxy' "$fixture_dir/tls-off.err"
as_user "$uat_user" sed -i '/^TALLYBADGER_TLS=off$/d' "$uat_env"
uat_tbad up
curl -fsS "$uat_url/health" | jq -e '.status == "ok"'
echo "proxy mode published plain HTTP on 127.0.0.1 only; off was refused."

prod_backup_dir="$prod_dir/backups"
prod_password="$(read_env "$prod_dir" | grep '^TALLYBADGER_DB_PASSWORD=')"
shopt -s nullglob
before_upgrade_snapshots=("$prod_backup_dir"/tallybadger-complete-*.tar.gz)
shopt -u nullglob

upgrade_output="$(prod_tbad upgrade "$upgrade_release")"
printf '%s\n' "$upgrade_output"
pre_upgrade_snapshot_name="$(sed -n 's/^Saved snapshot: //p' <<< "$upgrade_output" | head -n 1)"
test -n "$pre_upgrade_snapshot_name"
pre_upgrade_snapshot="$prod_backup_dir/$pre_upgrade_snapshot_name"
test -f "$pre_upgrade_snapshot"
tar -xzOf "$pre_upgrade_snapshot" metadata.json | jq -e '.export_type == "complete"'

shopt -s nullglob
after_upgrade_snapshots=("$prod_backup_dir"/tallybadger-complete-*.tar.gz)
shopt -u nullglob
test "${#after_upgrade_snapshots[@]}" -eq "$(( ${#before_upgrade_snapshots[@]} + 1 ))"

test "$(sudo stat -c '%a %U' "$prod_env")" = "600 $prod_user"
read_env "$prod_dir" | grep -Fx "TALLYBADGER_IMAGE=$upgrade_image" > /dev/null
assert_deploy_files "$upgrade_image" "$prod_dir" "$prod_home/.local/bin/tbad"
test "$(read_env "$prod_dir" | grep '^TALLYBADGER_DB_PASSWORD=')" = "$prod_password"

status_after_upgrade="$(prod_tbad status)"
printf '%s\n' "$status_after_upgrade"
grep -Fxq "Release: $upgrade_release" <<< "$status_after_upgrade"
grep -Fxq 'Instance: Deploy smoke prod' <<< "$status_after_upgrade"
grep -Fxq 'Health: ok' <<< "$status_after_upgrade"
grep -Fxq "Newest snapshot: $pre_upgrade_snapshot_name" <<< "$status_after_upgrade"
curl -fsS "https://127.0.0.1:${prod_port}/health" | jq -e --arg release "$upgrade_release" '
  .status == "ok" and .release == $release
  and .instance_name == "Deploy smoke prod" and .instance_kind == "prod"
'
api "https://127.0.0.1:${prod_port}/accounts" | jq -e 'type == "array"'

read_env "$prod_dir" > "$fixture_dir/prod-before-refusal.env"
prod_app_id="$(deploy_compose "$prod_dir" ps -q app)"
if prod_tbad upgrade pr-1 > "$fixture_dir/refused-upgrade.out" 2> "$fixture_dir/refused-upgrade.err"; then
  echo "Prod upgrade unexpectedly accepted a PR image tag." >&2
  exit 1
fi
grep -Fxq 'Prod requires a Release image tag (YYYYMMDD-HHMM).' "$fixture_dir/refused-upgrade.err"
read_env "$prod_dir" | cmp - "$fixture_dir/prod-before-refusal.env"
test "$(deploy_compose "$prod_dir" ps -q app)" = "$prod_app_id"
test "$(prod_tbad status)" = "$status_after_upgrade"
after_refusal_snapshots=("$prod_backup_dir"/tallybadger-complete-*.tar.gz)
test "${#after_refusal_snapshots[@]}" -eq "${#after_upgrade_snapshots[@]}"
echo "Prod refused a PR image tag without changing the Instance."

if prod_tbad upgrade "$broken_tag" > "$fixture_dir/failed-upgrade.out" 2> "$fixture_dir/failed-upgrade.err"; then
  echo "upgrade unexpectedly succeeded for a missing/unstartable image tag." >&2
  exit 1
fi
failed_snapshot_name="$(sed -n 's/^Saved snapshot: //p' "$fixture_dir/failed-upgrade.out" | head -n 1)"
test -n "$failed_snapshot_name"
failed_snapshot="$prod_backup_dir/$failed_snapshot_name"
test -f "$failed_snapshot"
tar -xzOf "$failed_snapshot" metadata.json | jq -e '.export_type == "complete"'
grep -Fq "Upgrade to $broken_image failed" "$fixture_dir/failed-upgrade.err"
grep -Fq "$failed_snapshot" "$fixture_dir/failed-upgrade.err"

deploy_compose "$uat_dir" stop app
if uat_tbad status > "$fixture_dir/stopped-status"; then
  echo "status unexpectedly succeeded with the UAT app stopped." >&2
  exit 1
fi
grep -Fxq 'Health: unavailable' "$fixture_dir/stopped-status"
if uat_tbad upgrade "$upgrade_release" > "$fixture_dir/aborted-upgrade.out" 2> "$fixture_dir/aborted-upgrade.err"; then
  echo "upgrade unexpectedly succeeded when pre-upgrade snapshot could not be taken." >&2
  exit 1
fi
read_env "$uat_dir" | grep -Fx "TALLYBADGER_IMAGE=$uat_image" > /dev/null
grep -Fq 'Pre-upgrade snapshot failed' "$fixture_dir/aborted-upgrade.err"
echo "Two deployed Instances passed install, backup, pruning, UAT reset, upgrade, and status smoke tests."

# A pre-#322 Instance upgrades with its own tallybadger.sh, then any command of the transitional
# tallybadger.sh that upgrade copied in finishes the move to tbad.
git cat-file -e "$legacy_commit^{commit}" 2>/dev/null ||
  git fetch --quiet --depth 1 https://github.com/brettski74/TallyBadger.git "$legacy_commit"
git archive "$legacy_commit" | docker build --build-arg "TALLYBADGER_RELEASE=$legacy_release" -t "$legacy_image" -
git show "$legacy_commit:install.sh" > "$fixture_dir/legacy-install.sh"
sudo useradd --create-home --groups docker --shell /bin/sh "$legacy_user"
sudo chmod 755 "$(home_of "$legacy_user")"
legacy_home="$(home_of "$legacy_user")"
legacy_dir="$legacy_home/$project-legacy"
legacy_tbad="$legacy_home/.local/bin/tbad"
as_user "$legacy_user" sh "$fixture_dir/legacy-install.sh" --kind prod --name "Legacy smoke" --dir "$legacy_dir" \
  --image "$legacy_image" --yes > /dev/null
legacy_port="$(read_env "$legacy_dir" | sed -n 's/^TALLYBADGER_BASE_PORT=//p')"
command curl -fsS "http://127.0.0.1:$legacy_port/accounts" -H 'Content-Type: application/json' \
  --data '{"name":"Legacy account","type":"asset"}' > /dev/null
as_user "$legacy_user" "$legacy_dir/tallybadger.sh" upgrade "$release"
read_env "$legacy_dir" > "$fixture_dir/legacy.env"
if grep -Eq '^TALLYBADGER_(TLS|TLS_SANS|SERVICE_API_KEY)=' "$fixture_dir/legacy.env"; then
  echo "The old upgrade unexpectedly wrote a #322 setting." >&2
  exit 1
fi
curl -fsS --retry 10 --retry-all-errors --retry-delay 1 "https://127.0.0.1:$legacy_port/health" |
  jq -e --arg release "$release" '.status == "ok" and .release == $release'
sudo test -x "$legacy_dir/tallybadger.sh"
test ! -e "$legacy_tbad"
echo "The old tallybadger.sh upgraded a pre-#322 Instance, which serves HTTPS."

finish_output="$(as_user "$legacy_user" "$legacy_dir/tallybadger.sh" status < /dev/null)"
grep -Fxq 'No User exists yet: run tbad create-admin.' <<< "$finish_output"
grep -Fq 'From now on, manage this Instance with tbad' <<< "$finish_output"
assert_deploy_files "$image" "$legacy_dir" "$legacy_tbad"
legacy_env="$(read_env "$legacy_dir")"
head -n "$(wc -l < "$fixture_dir/legacy.env")" <<< "$legacy_env" | cmp - "$fixture_dir/legacy.env"
grep -Fxq 'TALLYBADGER_TLS=native' <<< "$legacy_env"
grep -Eq '^TALLYBADGER_SERVICE_API_KEY=tb_[0-9a-f]{16}_[A-Za-z0-9_-]{43}$' <<< "$legacy_env"
legacy_sans="$(sed -n "s/^TALLYBADGER_TLS_SANS='\\(.*\\)'$/\\1/p" <<< "$legacy_env")"
[[ ",$legacy_sans," == ",$(hostname),"*",localhost,127.0.0.1,app," ]]
served_certificate "127.0.0.1:$legacy_port" | grep -F "DNS:$(hostname)," > /dev/null
test "$(sudo stat -L -c '%a %U' "$legacy_dir/tls/key.pem")" = "600 $legacy_user"
test "$(sudo stat -c '%a %U' "$legacy_dir/.env")" = "600 $legacy_user"
grep -Fxq "Release: $release" <<< "$(as_user "$legacy_user" "$legacy_tbad" status)"
grep -q '^Saved snapshot: ' <<< "$(as_user "$legacy_user" "$legacy_tbad" backup)"
test "$(deploy_compose "$legacy_dir" exec -T db psql -U tallybadger -d tallybadger -tAc \
  "SELECT count(*) FROM accounts WHERE name = 'Legacy account'")" = 1
echo "tallybadger.sh finished the upgrade: tbad, service key and TLS SANs are in place."
