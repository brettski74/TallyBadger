#!/usr/bin/env bash
set -euo pipefail

project="tallybadger-smoke-$$"
image="$project:app"
fixture_dir="$(mktemp -d)"
database_url="postgresql://tallybadger:smoke@db:5432/tallybadger"
release="pr-1"
instance_name="Image smoke test"

cleanup() {
  local status=$?
  if (( status != 0 )); then
    docker logs "$project-app" >&2 || true
    docker logs "$project-failure" >&2 || true
  fi
  docker rm -f -v "$project-app" "$project-failure" "$project-db" >/dev/null 2>&1 || true
  docker network rm "$project" >/dev/null 2>&1 || true
  docker image rm "$image" >/dev/null 2>&1 || true
  rm -rf "$fixture_dir"
}
trap cleanup EXIT

docker build --build-arg "TALLYBADGER_RELEASE=$release" -t "$image" .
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
