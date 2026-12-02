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
fixture_dir="$(mktemp -d)"
database_url="postgresql://tallybadger:smoke@db:5432/tallybadger"
instance_name="Image smoke test"
deploy_projects=("$project-prod" "$project-uat")

deploy_compose() {
  local directory="$1"
  shift
  docker compose --project-directory "$directory" --env-file "$directory/.env" -f "$directory/compose.yml" "$@"
}

cleanup() {
  local status=$?
  if (( status != 0 )); then
    docker logs "$project-app" >&2 || true
    docker logs "$project-failure" >&2 || true
  fi
  for deploy_project in "${deploy_projects[@]}"; do
    local directory="$fixture_dir/$deploy_project"
    if [[ -f "$directory/.env" ]]; then
      if (( status != 0 )); then
        deploy_compose "$directory" logs >&2 || true
      fi
      deploy_compose "$directory" down -v >/dev/null 2>&1 || true
    fi
  done
  docker rm -f -v "$project-app" "$project-failure" "$project-db" >/dev/null 2>&1 || true
  docker network rm "$project" >/dev/null 2>&1 || true
  docker image rm "$image" "$upgrade_image" "$uat_image" "$broken_image" >/dev/null 2>&1 || true
  rm -rf "$fixture_dir"
}
trap cleanup EXIT

docker build --build-arg "TALLYBADGER_RELEASE=$release" -t "$image" .
docker build --build-arg "TALLYBADGER_RELEASE=$uat_release" -t "$uat_image" .
# Distinguish the new image's files from the original ones.
docker build -t "$upgrade_image" - <<EOF
FROM $image
RUN printf '\\n# Upgrade smoke fixture\\n' | tee -a /opt/tallybadger/deploy/compose.yml >> /opt/tallybadger/deploy/tallybadger.sh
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
  -e "TALLYBADGER_DATABASE_URL=$database_url" \
  -e "TALLYBADGER_INSTANCE_NAME=$instance_name" -e TALLYBADGER_INSTANCE_KIND=uat "$image"
base_url="http://$(docker port "$project-app" 8080/tcp)"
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
curl -fsS "$base_url/accounts" | jq -e 'type == "array"'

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
  local reference="$1" directory="$2" file
  for file in compose.yml tallybadger.sh; do
    docker run --rm --entrypoint cat "$reference" "/opt/tallybadger/deploy/$file" | cmp - "$directory/$file"
  done
}

custom_uat_backups="$fixture_dir/custom-uat-backups"
unset TALLYBADGER_BASE_PORT

for kind in prod uat; do
  directory="$fixture_dir/$project-$kind"
  name="Deploy smoke $kind"
  settings=()
  selected_image="$image"
  if [[ "$kind" == uat ]]; then
    selected_image="$uat_image"
    settings=(--backup-dir "$custom_uat_backups" --backup-retention-days 7 --timezone America/Chicago)
  fi
  install_output="$(XDG_STATE_HOME="$fixture_dir/state" sh install.sh \
    --kind "$kind" --name "$name" --dir "$directory" --image "$selected_image" --yes "${settings[@]}")"
  assert_deploy_files "$selected_image" "$directory"
  port="$(sed -n 's/^TALLYBADGER_BASE_PORT=//p' "$directory/.env")"
  printf -v "${kind}_port" '%s' "$port"
  grep -Fq "TallyBadger is healthy: http://localhost:$port " <<< "$install_output"
  test "$(stat -c '%a' "$directory/.env")" = 600
  grep -Eq '^TALLYBADGER_DB_PASSWORD=[[:xdigit:]]{64}$' "$directory/.env"
  grep -Fxq "TALLYBADGER_INSTANCE_KIND=$kind" "$directory/.env"

  db_id="$(deploy_compose "$directory" ps -q db)"
  app_id="$(deploy_compose "$directory" ps -q app)"
  backup_id="$(deploy_compose "$directory" ps -q backup)"
  test -n "$backup_id"
  test -z "$(docker port "$db_id")"
  test "$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Name}}{{end}}{{end}}' "$db_id")" = "tb-$project-$kind-${port}_pgdata"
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
  docker logs "$backup_id" 2>&1 | grep -Fq 'Backup service started: daily at 03:00 local time'
done
test "$prod_port" != "$uat_port"

grep -v '^TZ=' "$fixture_dir/$project-prod/.env" > "$fixture_dir/no-tz.env"
env -u TZ docker compose --project-directory "$fixture_dir/$project-prod" \
  --env-file "$fixture_dir/no-tz.env" \
  -f "$fixture_dir/$project-prod/compose.yml" config | grep -Eq '^[[:space:]]*TZ:[[:space:]]*null$'

prod_env="$fixture_dir/$project-prod/.env"
uat_env="$fixture_dir/$project-uat/.env"
prod_dir="$fixture_dir/$project-prod"
uat_dir="$fixture_dir/$project-uat"
prod_url="http://127.0.0.1:$prod_port"
uat_url="http://127.0.0.1:$uat_port"
test "$(grep '^TALLYBADGER_DB_PASSWORD=' "$prod_env")" != "$(grep '^TALLYBADGER_DB_PASSWORD=' "$uat_env")"
uat_password="$(grep '^TALLYBADGER_DB_PASSWORD=' "$uat_env")"
printf '\nTALLYBADGER_PUBLISH_DB=true\n' >> "$uat_env"
"$fixture_dir/$project-uat/tallybadger.sh" install
test "$(grep '^TALLYBADGER_DB_PASSWORD=' "$uat_env")" = "$uat_password"
test "$(docker port "$(deploy_compose "$uat_dir" ps -q db)" 5432/tcp)" = "127.0.0.1:$((uat_port + 1))"

create_account() {
  curl -fsS -H 'Content-Type: application/json' \
    --data "{\"name\":\"$2\",\"type\":\"asset\"}" "$1/accounts" >/dev/null
}

create_account "$prod_url" "First Prod account"
create_account "$uat_url" "UAT-only account"

for kind in prod uat; do
  directory="$fixture_dir/$project-$kind"
  port_var="${kind}_port"
  if [[ "$kind" == prod ]]; then
    backup_dir="$directory/backups"
  else
    backup_dir="$custom_uat_backups"
  fi

  status_output="$("$directory/tallybadger.sh" status)"
  printf '%s\n' "$status_output"
  if [[ "$kind" == prod ]]; then
    grep -Fxq "Release: $release" <<< "$status_output"
  else
    grep -Fxq "Release: $uat_release" <<< "$status_output"
  fi
  grep -Fxq "Instance: Deploy smoke $kind" <<< "$status_output"
  grep -Fxq 'Health: ok' <<< "$status_output"
  grep -Fxq 'Newest snapshot: none' <<< "$status_output"
  curl -fsS "http://127.0.0.1:${!port_var}/health" | jq -e --arg kind "$kind" '
    .status == "ok" and .instance_name == ("Deploy smoke " + $kind) and .instance_kind == $kind
  '
  curl -fsS "http://127.0.0.1:${!port_var}/accounts" | jq -e 'type == "array"'

  expired_snapshot="$backup_dir/tallybadger-complete-20200101-020000.tar.gz"
  unrelated_file="$backup_dir/keep-me.txt"
  printf 'expired' > "$expired_snapshot"
  printf 'keep' > "$unrelated_file"
  touch -d '45 days ago' "$expired_snapshot" "$unrelated_file"

  "$directory/tallybadger.sh" backup
  test ! -e "$expired_snapshot"
  test -f "$unrelated_file"

  shopt -s nullglob
  snapshots=("$backup_dir"/tallybadger-complete-*.tar.gz)
  shopt -u nullglob
  test "${#snapshots[@]}" -eq 1
  snapshot="${snapshots[0]}"
  tar -xzOf "$snapshot" metadata.json | jq -e '.export_type == "complete"'

  status_after_backup="$("$directory/tallybadger.sh" status)"
  grep -Fxq "Newest snapshot: $(basename "$snapshot")" <<< "$status_after_backup"
  if [[ "$kind" == prod ]]; then
    prod_snapshot="$snapshot"
  fi
done

deploy_compose "$prod_dir" exec -T backup touch -d '1 day ago' "/backups/${prod_snapshot##*/}"
create_account "$prod_url" "Second Prod account"
"$prod_dir/tallybadger.sh" backup
printf '\nTALLYBADGER_PROD_BACKUP_DIR=../%s-prod/backups\n' "$project" >> "$uat_env"

"$uat_dir/tallybadger.sh" reset-uat "$prod_snapshot"
curl -fsS "$uat_url/accounts" | jq -e 'map(.name) |
  index("First Prod account") != null and index("Second Prod account") == null and
  index("UAT-only account") == null'

"$uat_dir/tallybadger.sh" reset-uat
curl -fsS "$uat_url/accounts" | jq -e 'map(.name) |
  index("First Prod account") != null and index("Second Prod account") != null and
  index("UAT-only account") == null'

assert_prod_refuses_reset() {
  local output
  if output=$("$prod_dir/tallybadger.sh" reset-uat "$prod_snapshot" 2>&1); then
    echo "reset-uat unexpectedly succeeded against Prod." >&2
    exit 1
  fi
  printf '%s\n' "$output"
  grep -Fq 'reset-uat refuses to reset a Prod instance' <<< "$output"
  curl -fsS "$prod_url/accounts" | jq -e 'any(.[]; .name == "Second Prod account")'
}

assert_prod_refuses_reset
sed -i 's/^TALLYBADGER_INSTANCE_KIND=prod$/TALLYBADGER_INSTANCE_KIND=uat/' "$prod_env"
assert_prod_refuses_reset
sed -i 's/^TALLYBADGER_INSTANCE_KIND=uat$/TALLYBADGER_INSTANCE_KIND=prod/' "$prod_env"
echo "UAT erase-reload and Prod refusal smoke tests passed."

prod_backup_dir="$prod_dir/backups"
prod_password="$(grep '^TALLYBADGER_DB_PASSWORD=' "$prod_env")"
shopt -s nullglob
before_upgrade_snapshots=("$prod_backup_dir"/tallybadger-complete-*.tar.gz)
shopt -u nullglob

upgrade_output="$("$prod_dir/tallybadger.sh" upgrade "$upgrade_release")"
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

test "$(stat -c '%a' "$prod_env")" = 600
grep -Fxq "TALLYBADGER_IMAGE=$upgrade_image" "$prod_env"
assert_deploy_files "$upgrade_image" "$prod_dir"
test "$(grep '^TALLYBADGER_DB_PASSWORD=' "$prod_env")" = "$prod_password"

status_after_upgrade="$("$prod_dir/tallybadger.sh" status)"
printf '%s\n' "$status_after_upgrade"
grep -Fxq "Release: $upgrade_release" <<< "$status_after_upgrade"
grep -Fxq 'Instance: Deploy smoke prod' <<< "$status_after_upgrade"
grep -Fxq 'Health: ok' <<< "$status_after_upgrade"
grep -Fxq "Newest snapshot: $pre_upgrade_snapshot_name" <<< "$status_after_upgrade"
curl -fsS "http://127.0.0.1:${prod_port}/health" | jq -e --arg release "$upgrade_release" '
  .status == "ok" and .release == $release
  and .instance_name == "Deploy smoke prod" and .instance_kind == "prod"
'
curl -fsS "http://127.0.0.1:${prod_port}/accounts" | jq -e 'type == "array"'

cp "$prod_env" "$fixture_dir/prod-before-refusal.env"
prod_app_id="$(deploy_compose "$prod_dir" ps -q app)"
if "$prod_dir/tallybadger.sh" upgrade pr-1 > "$fixture_dir/refused-upgrade.out" 2> "$fixture_dir/refused-upgrade.err"; then
  echo "Prod upgrade unexpectedly accepted a PR image tag." >&2
  exit 1
fi
grep -Fxq 'Prod requires a Release image tag (YYYYMMDD-HHMM).' "$fixture_dir/refused-upgrade.err"
cmp "$prod_env" "$fixture_dir/prod-before-refusal.env"
test "$(deploy_compose "$prod_dir" ps -q app)" = "$prod_app_id"
test "$("$prod_dir/tallybadger.sh" status)" = "$status_after_upgrade"
after_refusal_snapshots=("$prod_backup_dir"/tallybadger-complete-*.tar.gz)
test "${#after_refusal_snapshots[@]}" -eq "${#after_upgrade_snapshots[@]}"
echo "Prod refused a PR image tag without changing the Instance."

if "$prod_dir/tallybadger.sh" upgrade "$broken_tag" > "$fixture_dir/failed-upgrade.out" 2> "$fixture_dir/failed-upgrade.err"; then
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
if "$uat_dir/tallybadger.sh" status > "$fixture_dir/stopped-status"; then
  echo "status unexpectedly succeeded with the UAT app stopped." >&2
  exit 1
fi
grep -Fxq 'Health: unavailable' "$fixture_dir/stopped-status"
if "$uat_dir/tallybadger.sh" upgrade "$upgrade_release" > "$fixture_dir/aborted-upgrade.out" 2> "$fixture_dir/aborted-upgrade.err"; then
  echo "upgrade unexpectedly succeeded when pre-upgrade snapshot could not be taken." >&2
  exit 1
fi
grep -Fxq "TALLYBADGER_IMAGE=$uat_image" "$uat_env"
grep -Fq 'Pre-upgrade snapshot failed' "$fixture_dir/aborted-upgrade.err"
echo "Two deployed Instances passed install, backup, pruning, UAT reset, upgrade, and status smoke tests."
