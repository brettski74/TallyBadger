# TallyBadger

Double-entry accounting for a **small set of rental properties**: journals, chart of accounts, bank import, mortgages, depreciation, and reporting—without the bloat of generic small-business packages.

**Stack today:** Python 3.11+, [FastAPI](https://fastapi.tiangolo.com/), PostgreSQL, Docker Compose, and a React + TypeScript + Vite frontend under `frontend/`.

**Where to read next:** **[ARCH.md](ARCH.md)** is the maintained map of subsystems, trust boundaries, and main data flows (including containers). **[STYLE.md](STYLE.md)** is how we code, test, and ship. This README stays **product- and operator-focused** (quick start, Docker, layout); it should not drift into duplicating ARCH/STYLE.

**Not built yet (honest inventory):** end-user **auth**, **MCP** helpers, and **simplified non-accountant** flows. **Bank CSV import** is **implemented and usable** today (upload → column mapping / templates → CEL rule sets where configured → journal posting via the API); rough edges and future work include **duplicate handling**, **cheque reconciliation**, and **tighter settlement / accrual integration** with that pipeline—not “CSV missing.” Settlements / accrual obligations ([#7](https://github.com/brettski74/TallyBadger/issues/7)) and **import rules** ([#8](https://github.com/brettski74/TallyBadger/issues/8)) are documented in **`docs/import-rules-engine.md`** (CEL-only path for CSV).

---

## Where things are now

| Area | Status |
|------|--------|
| API shell | FastAPI app with `/health`, OpenAPI at `/docs`, and the built UI at `/` in the app image |
| Config | `tallybadger.core.config.Settings` — `TALLYBADGER_DATABASE_URL` (see below); journal **attachment** max upload size lives on **`ledger_settings.max_attachment_upload_bytes`** (default **5 MiB**), adjustable via `PATCH /ledger-settings` using a byte integer or a string with **`k`** (×1024) or **`M`** (×1048576); financial report PDF page size is **`ledger_settings.pdf_page_size`** (`us-letter` default, or `a4`) on the Configuration tab |
| Database | PostgreSQL in Compose; `sql/*.sql` migrations (ledger, accruals, settlements, …) |
| Bank CSV import (#40 / #9) | Upload and execute path in API (`import_csv` routes); templates + CEL rule sets; posts journals — usable; gaps: duplicates, cheque reconciliation, settlement wiring |
| Import rules (#8) | **CEL** rules: **`evaluate_cel`**, persisted rule sets (`/import-rules/cel/rule-sets`), **`POST /import-rules/cel/evaluate`**, CSV execute with `cel_rule_set_id`; **Import rules** tab in the SPA for editing sets — **see [docs/import-rules-engine.md](docs/import-rules-engine.md)** |
| Backup / restore ([#67](https://github.com/brettski74/TallyBadger/issues/67)) | `POST /backup/export` and `POST /backup/import` (complete JSON ZIP); format: **[docs/backup-snapshot-format.md](docs/backup-snapshot-format.md)**; Configuration tab in the UI |
| Tests | `pytest` + `TestClient` (health, ledger, import rules, …); reports under `test-results/` |
| Container | `Dockerfile` + `docker-compose.yml` (`api` + `db`) |
| Front end | React + TypeScript + Vite: chart of accounts, journal entries, accrual plans, settlements |

---

## Double-entry (what that actually means)

Every business event is recorded as a **balanced journal entry**: one or more lines debiting accounts and one or more lines crediting accounts, with **total debits = total credits** for that entry.

- **Accounts** are buckets (Cash, Accounts Receivable, Rental Income, Repairs Expense, Loan Payable, …).
- **A transaction** is not “one number in one place”—it is a **set of lines** that explain the economic story (e.g. rent earned but not yet received increases receivable and income together).

That invariant is what keeps the books internally consistent and makes reports (balance sheet, income statement) reconcile to each other.

---

## Accrual vs cash (and the “exchange of value” idea)

**Cash basis:** recognise revenue when cash is received and expenses when cash is paid.

**Accrual basis:** recognise **revenue when it is earned** (usually when you have delivered the good/service—e.g. the rental period passes or you invoice) and **expenses when they are incurred** (when you owe them or consume the benefit—not necessarily when you pay the bill).

So accrual is **not** only “money changed hands.” Often it is the opposite: you record rent **earned** for March even if the tenant pays on April 2, and you record a repair **when the work is done** even if you pay the tradie next month. Cash movements then appear as movements in **Cash** paired with **Receivable**, **Payable**, or similar—still in balanced journal entries.

TallyBadger is aimed at **accrual** semantics for the ledger, while still letting you **reconcile cash** (bank lines) against those accrual entries.

*(Tax rules in your jurisdiction may differ from pure GAAP-style accrual; the app should produce clear reports so you or your accountant can map to filings.)*

---

## Product direction (from your notes, consolidated)

- **Properties & units** as dimensions on transactions (which building, which tenant).
- **Assets & depreciation** schedules; **budgets** and cash-flow goals.
- **Debt:** mortgages and lines of credit as liabilities with interest/principal split where needed.
- **Bank import:** ingest downloaded transactions, match rules, learn patterns; **ambiguous rows stay uncategorised** until you confirm—good fit for later **MCP** helpers that suggest accounts but do not silently post money.
- **Reporting:** rent statements, year-end packs, export for tax prep—not legal advice, but structured data.

---

## Quick start (local)

```bash
cd /path/to/TallyBadger
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
uvicorn tallybadger.main:app --reload --host 127.0.0.1 --port 8080

# apply migrations
tallybadger-migrate
# or
make db-migrate
```

- API: http://127.0.0.1:8080  
- Interactive docs: http://127.0.0.1:8080/docs  

Optional `.env` at the repo root (or environment variables, which win). Set the ports when the defaults clash with other apps on the machine; `make up`, `tbad`, Vite's dev proxy, `docker compose`, `tbload`/`tbsave` and CORS all follow them:

```bash
TALLYBADGER_PORT=8080           # API
TALLYBADGER_FRONTEND_PORT=5173  # Vite dev server
TALLYBADGER_DB_PORT=5432        # host port for the Compose Postgres
# Defaults to postgresql://tallybadger:tallybadger@127.0.0.1:$TALLYBADGER_DB_PORT/tallybadger
TALLYBADGER_DATABASE_URL=postgresql://tallybadger:tallybadger@127.0.0.1:5432/tallybadger
```

URLs below assume the default ports.

Run tests — **single** backend report (`test-results/pytest.html` / `pytest.xml`; last command wins):

```bash
make test          # full suite: Docker DB + migrate + all tests (incl. integration)
make test-unit     # skip integration (no DB required)
make test-integration   # integration tests only (DB must be up / migrated)
```

See [docs/import-rules-engine.md](docs/import-rules-engine.md) for import rules behaviour (#8), including the CEL spike endpoint (`/import-rules/cel/evaluate`).

Quick dev control targets:

```bash
make up           # start db + api + frontend in background
make status       # show service status
make logs         # show api/frontend logs
make down         # stop all services
```

Equivalent direct CLI (no environment argument):

```bash
PYTHONPATH=src .venv/bin/python -m tallybadger.tbad up
PYTHONPATH=src .venv/bin/python -m tallybadger.tbad status
PYTHONPATH=src .venv/bin/python -m tallybadger.tbad logs api
PYTHONPATH=src .venv/bin/python -m tallybadger.tbad down
```

Run frontend tests:

```bash
make frontend-install
make frontend-test
```

Frontend test report location:

- `test-results/frontend-vitest.html` (static HTML; open directly in browser)

Backend test report (same paths for every target; last run wins):

- `test-results/pytest.xml`
- `test-results/pytest.html`

### Continuous integration

GitHub Actions runs two checks on every pull request, regardless of its base
branch, and again on pushes to `main` after a merge:

- **Backend tests:** `make test`, including migrations and integration tests against the PostgreSQL 16 service in Docker Compose.
- **Frontend tests:** `make frontend-test` with Node.js 24.

Each check uploads the JUnit XML and HTML reports to the workflow run's
**Artifacts** section, including reports generated by failing tests.

---

## Deploy an Instance on a LAN

**LAN only: TallyBadger has no application-level authentication. Anyone who can
reach the app port can access and modify the books. Never expose it to the
internet; use the host firewall to limit access to your trusted LAN.**

### Install from a Release

On a Linux host with Docker and the Docker Compose plugin, download
`tallybadger-deploy.tar.gz` from the chosen [GitHub Release](https://github.com/brettski74/TallyBadger/releases).
Extract it into a dedicated directory for this Instance to get
[`compose.yml`](deploy/compose.yml), [`.env.example`](deploy/.env.example), and
[`tallybadger.sh`](deploy/tallybadger.sh). No repo checkout, Python, or Node is
needed on the host. If GHCR requires authentication, run `docker login ghcr.io`
with package read access before installing.

```sh
tar -xzf tallybadger-deploy.tar.gz
cp .env.example .env
# Edit .env: replace <tag> in TALLYBADGER_IMAGE with the downloaded Release's tag.
# Set the Instance options below before installing.
sh tallybadger.sh install
sh tallybadger.sh status
```

- **Image:** Set `TALLYBADGER_IMAGE` to the full image reference, including its
  tag. Use a timestamped Release tag (`YYYYMMDD-HHMM`) for the Prod instance.
- **Identity:** Set `TALLYBADGER_INSTANCE_NAME` to the display name and
  `TALLYBADGER_INSTANCE_KIND` to exactly `prod` or `uat`. If omitted, install
  writes `TallyBadger` and `uat`, respectively. Set `prod` explicitly for real books.
- **Isolation:** Give each Instance its own directory, `COMPOSE_PROJECT_NAME`
  and `TALLYBADGER_PORT`. Postgres data is stored in the named volume
  `<project>_<TALLYBADGER_DB_VOLUME>`; don't change its name or project after
  install unless you intend to use a different database.
- **Time zone:** By default the containers use the host time zone. Set `TZ` to
  an IANA name in `.env` if the Instance should use a different time zone.
- **Backups:** Set `TALLYBADGER_BACKUP_DIR` to a host path (default
  `./backups`, e.g. a NAS mount), `TALLYBADGER_BACKUP_RETENTION_DAYS` to how
  many days of snapshots to keep (default `30`), and optionally
  `TALLYBADGER_BACKUP_TIME` (`HH:MM`, 24-hour local time, default `03:00`).

Install generates and saves the database password in `.env` on the first run.
Keep this file private and retain it with the Instance; re-running install
reuses the saved password. Only the app port is published. Open
`http://<host>:<TALLYBADGER_PORT>`, or use `status` to see the running Release,
Instance name, HTTP health, and newest Snapshot. Docker restarts all three
services (`app`, `db`, and `backup`) automatically unless they were deliberately
stopped.

### Backups and restoring a Snapshot

Backups are `complete` **Snapshots** (`.tar.gz`) exported through the app's own
`/backup/export` endpoint — never raw database dumps — so they include
attachments and can be loaded into newer Releases.

- **Nightly backups:** The `backup` service runs inside the Instance's Compose
  stack (nothing extra to install on the host), writes a `complete` Snapshot to
  `TALLYBADGER_BACKUP_DIR` each night at `TALLYBADGER_BACKUP_TIME` (default
  `03:00` local time), and deletes `tallybadger-complete-*.tar.gz` Snapshots
  older than `TALLYBADGER_BACKUP_RETENTION_DAYS` (default `30`). Expired files
  are only pruned after the new Snapshot succeeds; unrelated files in the
  directory are left untouched.
- **Manual backup:** Take an on-demand `complete` Snapshot at any time (for
  example, before risky changes) from the Instance directory:

  ```sh
  sh tallybadger.sh backup
  ```

- **Restoring a Snapshot:** Load a `.tar.gz` Snapshot back into a running
  Instance through either:
  - **UI:** Open `http://<host>:<TALLYBADGER_PORT>`, go to the **Configuration**
    tab, choose the Snapshot `.tar.gz` file, pick a restore mode
    (`erase-reload` to replace the Instance's books with the Snapshot), and
    import.
  - **HTTP (`curl`):** From any machine on the LAN:

    ```sh
    curl -fsS -X POST \
      --data-binary @./backups/tallybadger-complete-YYYYMMDD-HHMMSS.tar.gz \
      -H "Content-Type: application/gzip" \
      "http://<host>:<TALLYBADGER_PORT>/backup/import?restore_mode=erase-reload"
    ```

### Reset a UAT instance

`reset-uat` **replaces the UAT instance's books** with a Snapshot using
`erase-reload`. Run it from the UAT Instance directory:

```sh
# Choose a specific Snapshot file on the host:
sh tallybadger.sh reset-uat /path/to/tallybadger-complete-YYYYMMDD-HHMMSS.tar.gz

# Or use the newest complete Prod Snapshot:
sh tallybadger.sh reset-uat
```

For the no-argument form, set `TALLYBADGER_PROD_BACKUP_DIR` in the UAT Instance's
`.env` to the Prod Instance's backup directory as seen from the UAT host,
for example `/mnt/tallybadger/prod/backups` on a NAS. Paths in this setting
can be absolute or relative to the UAT Instance directory. The command picks
the newest `tallybadger-complete-*.tar.gz` by file modification time and does
not modify the source backups.

The command requires `TALLYBADGER_INSTANCE_KIND=uat` in `.env` and a running
app that reports itself as UAT. It refuses to reset a Prod instance.

### Upgrade and roll back

To upgrade an Instance to a newer image tag, run `upgrade <image-tag>` from the
Instance directory:

```sh
sh tallybadger.sh upgrade 20261130-0400
sh tallybadger.sh status
```

- `upgrade` first takes a `complete` **Snapshot** from the running **Release**
  into `TALLYBADGER_BACKUP_DIR` and prints its filename (`Saved snapshot: ...`).
  If the Snapshot fails, the upgrade aborts without changing `.env` or
  restarting containers.
- It then updates `TALLYBADGER_IMAGE` in `.env` to the new tag (replacing the
  tag on the configured image, or accepting a full image reference) and restarts
  `app` and `backup`. The new `app` container applies any pending SQL migrations
  on startup and must pass `/health`.
- Use a timestamped **Release** tag (`YYYYMMDD-HHMM`) for a **Prod instance**; a
  **UAT instance** can run any Release or `pr-<n>` tag. If a new Release also
  changes `compose.yml` or `tallybadger.sh`, extract the new
  `tallybadger-deploy.tar.gz` over the Instance directory without overwriting
  `.env` before running `upgrade`.
- If the new image fails to start, `upgrade` exits non-zero, reports the failure
  along with the previous image, and leaves the pre-upgrade Snapshot in place.

**Rolling back to the previous Release:**

If an upgraded Release misbehaves or fails to start, roll back by running the
previous Release on a clean database and erase-reloading the pre-upgrade
**Snapshot**:

1. Confirm the pre-upgrade Snapshot file exists and is non-empty in
   `TALLYBADGER_BACKUP_DIR` (for example,
   `./backups/tallybadger-complete-YYYYMMDD-HHMMSS.tar.gz`).
2. Edit `.env` in the Instance directory and set `TALLYBADGER_IMAGE` back to the
   previous Release tag.
3. Recreate the Postgres volume so any schema changes from the newer Release are
   removed, then start the previous Release (`install` reuses the saved database
   password in `.env`):

   ```sh
   docker compose down -v
   sh tallybadger.sh install
   ```

4. Erase-reload the pre-upgrade Snapshot into the running previous Release (from
   the **Configuration** tab in the UI with `erase-reload`, or via `curl`):

   ```sh
   curl -fsS -X POST \
     --data-binary @./backups/tallybadger-complete-YYYYMMDD-HHMMSS.tar.gz \
     -H "Content-Type: application/gzip" \
     "http://<host>:<TALLYBADGER_PORT>/backup/import?restore_mode=erase-reload"
   ```

5. Confirm the Instance is healthy on the previous Release:

   ```sh
   sh tallybadger.sh status
   ```

### Cut a Release

After the latest push CI run for `main` passes, the repository owner opens
**Actions → Release → Run workflow**, selects `main`, and runs the workflow.
If `main` changes before publication or its latest CI is not green, the workflow
refuses to publish. Once CI passes for the new head, run the workflow again.
The Release's UTC timestamp (`YYYYMMDD-HHMM`) is the git tag, the GHCR image tag,
and the release reported by TallyBadger. The published GitHub Release includes
`tallybadger-deploy.tar.gz` under **Assets**.

## Docker (local development)

```bash
docker compose up --build
```

- UI and API: http://127.0.0.1:8080. The app image runs pending SQL migrations before serving; a migration failure stops the container.
- Postgres: `localhost:5432`, user/db/password `tallybadger` (change for real deployments). Timezone is aligned in three places: the container clock (`TZ` and mounted `/etc/localtime`), persisted defaults on the `tallybadger` database and role (init script on first volume create; reapplied on every `make db-migrate` / `apply_sql_migrations`), and `SET TIME ZONE` on each app connection. Override with `TALLYBADGER_TIMEZONE`, `TALLYBADGER_IMPORT_TZ`, or `TZ` (see `tallybadger.core.timezone`).

The image defaults to `dev`. Set `--build-arg TALLYBADGER_RELEASE=<tag>` at image build time for a PR build (`pr-<n>`) or a Release (`YYYYMMDD-HHMM`).
Deploy bundles must set `TALLYBADGER_INSTANCE_KIND` explicitly to `prod` or `uat` in the Instance's `.env` and pass it into the app container with `TALLYBADGER_INSTANCE_NAME` (default `TallyBadger`). Only the exact value `prod` marks a Prod instance; an unset or unrecognized kind is treated as UAT.
`GET /health` reports `release`, `instance_name`, and `instance_kind` alongside `status` and `app`. The UI shows the release and a full-width warning for a UAT instance. If it cannot confirm the Instance's identity, it shows a warning instead.

**LAN only: there is no application-level authentication. Never expose the app or database to the internet.**

### Run a PR image on a UAT instance

GitHub Actions publishes `ghcr.io/brettski74/tallybadger:pr-<n>` as a
same-repository PR is updated, where `<n>` is the PR number. Fork PRs do not
publish images. Use PR images only on a UAT instance, with its own Compose
project, database volume, and host port.

In that UAT instance's Compose file, set the app service's `image:` to the PR
image (for example, `ghcr.io/brettski74/tallybadger:pr-42`) instead of
`build:`, and keep `TALLYBADGER_INSTANCE_KIND=uat` in the app environment.
If GHCR requires authentication, log in to `ghcr.io` with an account that has
package read access. From the UAT instance directory, run:

```sh
docker compose up -d --pull always
```

Pull again after the PR is updated. Check that `GET /health` reports release
`pr-42` (or your PR's tag) and `instance_kind: uat`. Closing or merging the
PR removes its tag from GHCR; switch the UAT instance to another image before
you need to pull it again.

To retry cleanup for a closed PR, manually run the **PR image** workflow with
its PR number. This also removes untagged versions that can be attributed to
that PR; other images are left alone.

---

## Frontend

```bash
make frontend-install
make frontend-dev
```

- UI: `http://127.0.0.1:5173`
- Backend API: `http://127.0.0.1:8080`

Use `VITE_API_BASE_URL` when the API host/port differs from local defaults.

When started via `make up`, service logs are written to `local/logs/` and pid files to `local/run/`.

---

## Repository layout

```
├── pyproject.toml          # Dependencies & packaging
├── src/tallybadger/        # Application code
│   ├── main.py             # FastAPI app factory wiring
│   ├── api/routes/         # HTTP routers
│   └── core/               # Settings, shared utilities
├── tests/                  # Pytest
├── sql/                    # SQL migrations / reference DDL
├── frontend/               # React + TypeScript + Vite UI
├── Dockerfile
└── docker-compose.yml
```

---

## Money in code (non-negotiable)

Use **decimal types** (e.g. Python `Decimal` or integer minor units), not binary floats, for currency amounts.

---

## Backup and recovery

### PostgreSQL (host-level)

- **Database:** regular `pg_dump` (logical) or filesystem snapshots of the Postgres data volume. For Compose, the named volume `pgdata` holds data; back it up with your host backup strategy or dump from the container.
- **Application code:** configuration and SQL migrations live in git; secrets do not.

### Application snapshot (tar.gz / legacy ZIP)

TallyBadger exports **tar.gz** snapshots (`format_version` **2.0.0**) and still imports legacy **ZIP** archives in the supported version window (see **[docs/backup-snapshot-format.md](docs/backup-snapshot-format.md)**).

- **UI:** **Configuration** tab — export scope, restore mode (how to handle duplicate keys on import), download and file picker.
- **API:** `POST /backup/export` streams **`application/gzip`** (`.tar.gz`). `POST /backup/import` accepts a **raw body** upload with **`restore_mode`** as a query parameter. Container (ZIP vs tar.gz) is detected from **magic bytes**, not filename. OpenAPI: `/docs`.
- **Proxies:** for large restores, disable upload buffering at the edge (e.g. nginx `proxy_request_buffering off`) so the API can stream the request body.
- **CLI:** **`tbsave`** (`scripts/tbsave`, installed with the package) — thin `curl` wrapper for export. **`-s` / `--scope`** selects export scope (`complete`, `configuration`, `financial`, or **`full`** sent to the API as an alias for `complete`; prefixes such as `conf` / `fi` are resolved on the client). **Without `-o`**, the ZIP is written to **stdout** (binary); logs go to **stderr**. **`-o PATH`** writes a file, or **`PATH/<default-filename>.zip`** when `PATH` is a directory (timestamped names match the API). **`-f`** overwrites an existing file without prompting (non-interactive runs require **`-f`** to replace a file). **`tbload`** (`scripts/tbload`) — restore wrapper; default mode **`abort`**. **`-i` / `--input`** accepts a **ZIP file** or an **expanded snapshot directory** (top-level `*.json` plus optional `attachments/`). The CLI only checks that **`metadata.json`** exists in a directory; manifest, SHA-256, and other validation run on the server. **Stdin accepts ZIP only** (not expanded directories). Both CLIs need `curl` and Python 3.11+ on the host (not inside the API container).
- **Expanded snapshot checksums:** after editing table JSON or `attachments/*` files in an expanded directory (or adding a new `member_manifest` entry by hand), run **`mkmeta`** (`scripts/mkmeta`, stdlib-only) to refresh **`member_manifest`** SHA-256 digests in **`metadata.json`**. By default, **`mkmeta`** updates the file in place (timestamped backup of the previous file) when any digest is missing or stale; if everything already matches, it exits without writing. **`--change` / `-c`** writes only when **`--input` and `--output` differ** or at least one digest would change (useful for in-place runs that must not touch the file when digests are already current). **`-r`** keeps at most three timestamped backups after a write. **`--check`** verifies without writing. Then restore with **`tbload`** as usual.

Error responses use plain-English prefixes (integrity vs validation vs database constraint) so you can tell checksum/manifest issues apart from business-rule checks and PostgreSQL FK/unique failures.

#### Local restore drill (reviewers / operators)

Use a throwaway database (Compose default is fine). Example with API on `http://127.0.0.1:8080`:

1. **Seed or create data** you care about (use the UI, integration tests, or restore a snapshot).
2. **Export:** `tbsave -o /tmp/tb-snap.tar.gz` or `curl -fsS -X POST -o /tmp/tb-snap.tar.gz "http://127.0.0.1:8080/backup/export?export_type=complete"` (or copy into `examples/tallybadger-complete-*.tar.gz` for local UAT).
3. **Wipe schema (optional):** `make dbempty` recreates the DB volume and applies `sql/*.sql` only.
4. **Import:** `tbload --mode erase-reload -i /tmp/tb-snap.tar.gz` or `curl -fsS -X POST --data-binary @/tmp/tb-snap.tar.gz -H "Content-Type: application/gzip" "http://127.0.0.1:8080/backup/import?restore_mode=erase-reload"` (see format spec for legacy ZIP `Content-Type`). Invalid modes such as `erase-spice-girls-music` are rejected. Mode prefixes (`a`, `o`, `e`, `erase-`) resolve to the single matching canonical value.
5. **Sanity check:** `curl -fsS http://127.0.0.1:8080/health` and confirm accounts / journals in the UI match expectations.

**Local UAT bootstrap:** place a complete snapshot at `examples/tallybadger-complete-*.tar.gz` (gitignored; see **`examples/README.md`**), start the API, then run **`make dbclean`** (runs `tbload --mode erase-reload` on the newest match).

**Foundation configuration seed:** version-controlled expanded JSON under **`data/`** (see **`data/README.md`**); gitignored archive `data/seed_data.tar.gz`, refresh with **`make -C data regen`** or **`make -C data upgrade`**.

`make backup-restore-drill-help` prints a short pointer to this section.

---

## Kubernetes

Compose is the reference for a single host (e.g. a Celeron box with 16 GB RAM). For Kubernetes: run the same API image, managed Postgres (or a StatefulSet), inject `TALLYBADGER_DATABASE_URL` via secrets, and front with an Ingress. No K8s manifests ship in-repo yet.

---

## Working style

Stakeholder steers; implementation and dependencies are handled in-repo (`pyproject.toml`, `pip install -e ".[dev]"`). When something new is needed, it gets declared in `pyproject.toml` and installed like any other Python project—no hand-wavy “install this random CPAN module” detours.
