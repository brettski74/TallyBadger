# TallyBadger architecture

This document is the **high-level map** of the system: subsystems, trust boundaries, and the main data paths. It is **decision-oriented**, not a file catalog. Day-to-day conventions, testing expectations, and delivery hygiene live in **[STYLE.md](STYLE.md)**.

## Product shape

TallyBadger is a **double-entry accounting** backend for small rental portfolios, exposed as a **FastAPI** HTTP API, with a **React + TypeScript + Vite** UI under `frontend/`. PostgreSQL holds authoritative ledger and configuration data. **[README.md](README.md)** is the **onboarding and operator** view (quick start, Compose, repo layout); this file is the **architecture** view—by design they overlap a little at the edges but should not copy long policy text from **[STYLE.md](STYLE.md)**.

## Subsystems

| Subsystem | Role | Primary locations |
|-----------|------|-------------------|
| **HTTP API** | REST-ish routes, request validation, orchestration | [`src/tallybadger/main.py`](src/tallybadger/main.py), [`src/tallybadger/api/routes/`](src/tallybadger/api/routes/) |
| **Financial reports** | Read-only aggregates over posted journal data (P&L-style), JSON + exports | [`src/tallybadger/api/routes/reports.py`](src/tallybadger/api/routes/reports.py), [`src/tallybadger/ledger/income_expense_report.py`](src/tallybadger/ledger/income_expense_report.py) |
| **CSV / bank import** | Uploaded CSV → templates + optional CEL → journal lines | [`src/tallybadger/api/routes/import_csv.py`](src/tallybadger/api/routes/import_csv.py), [`src/tallybadger/import_templates/`](src/tallybadger/import_templates/) |
| **Domain / ledger** | Journal rules, posting, invariants | [`src/tallybadger/ledger/`](src/tallybadger/ledger/) |
| **Import rules** | Rule evaluation (including CEL), templates | [`src/tallybadger/import_rules/`](src/tallybadger/import_rules/), [`src/tallybadger/import_templates/`](src/tallybadger/import_templates/) |
| **Persistence** | Database access, connection settings | [`src/tallybadger/db.py`](src/tallybadger/db.py), [`src/tallybadger/core/config.py`](src/tallybadger/core/config.py) |
| **Migrations** | Versioned schema applied in filename order | [`sql/`](sql/) (`NNN_*.sql`), [`src/tallybadger/db_migrations.py`](src/tallybadger/db_migrations.py) |
| **Backup / snapshot** | Portable snapshot archives (tar.gz export, `format_version` **2.4.0**; legacy ZIP import) | [`src/tallybadger/backup/`](src/tallybadger/backup/), [`src/tallybadger/api/routes/backup.py`](src/tallybadger/api/routes/backup.py) |
| **Authentication** | Users, Argon2id passwords, password policy (zxcvbn, history), Security settings, Sessions, Roles & Permissions, API keys, audit attribution, `tallybadger-admin` | [`src/tallybadger/auth/`](src/tallybadger/auth/), [`src/tallybadger/api/routes/auth.py`](src/tallybadger/api/routes/auth.py), [`users.py`](src/tallybadger/api/routes/users.py), [`roles.py`](src/tallybadger/api/routes/roles.py), [`api_keys.py`](src/tallybadger/api/routes/api_keys.py), [`security_settings.py`](src/tallybadger/api/routes/security_settings.py), [docs/authentication.md](docs/authentication.md) |
| **Captures** | Phone-uploaded **Captures** stored first (ADR-0006), then posted as a **Bill** through the scan-a-bill domain operation with the supplied PDF | [`src/tallybadger/captures/`](src/tallybadger/captures/), [`src/tallybadger/api/routes/captures.py`](src/tallybadger/api/routes/captures.py) |
| **Loans** | A **Loan**'s terms, rate and payment changes and **Loan reconciliations**; a pure calculation module (equivalent rates, standard payment, scheduled dates, projected Amortization schedule, unposted interest) and a `LoanService` beside `LedgerService` that posts through it. Payments are never split; interest is posted separately as Interest charges ([ADR-0007](docs/adr/0007-loan-interest-is-charged-separately-from-actuals.md)). A Loan owns its liability account over its dates (database exclusion constraint) | [`src/tallybadger/loans/`](src/tallybadger/loans/), [`src/tallybadger/api/routes/loans.py`](src/tallybadger/api/routes/loans.py) |
| **Companion app** | Native Kotlin Android client (a `core` module with the sync engine, API client and certificate pinning, plus a thin Android shell); built and signed by the Release workflow and bundled into the image, which serves it at `/companion-app/` | [`android/`](android/), [`src/tallybadger/api/routes/companion_app.py`](src/tallybadger/api/routes/companion_app.py), [docs/companion-app.md](docs/companion-app.md) |
| **Frontend** | SPA calling the API | [`frontend/`](frontend/) |
| **Local operations** | Compose-backed DB, API, frontend lifecycle | [`src/tallybadger/tbad.py`](src/tallybadger/tbad.py), [`docker-compose.yml`](docker-compose.yml), [`Makefile`](Makefile) |

## Deployment and containers

[`Dockerfile`](Dockerfile) builds a single app image: Node builds the UI, and the Python runtime serves it at `/` alongside the API on port 8080. The image contains the SQL migrations and applies those not yet recorded in Postgres before serving; migration failure stops startup. [`docker-compose.yml`](docker-compose.yml) runs **`api` + `db`** (Postgres) for local use. `make up` still runs the API and Vite separately and proxies dev UI requests to FastAPI.

The standalone `install.sh` copies the [Compose file](deploy/) from the selected image
into the Instance directory, installs the [`tbad` management script](deploy/tbad) to
`~/.local/bin/tbad` with that directory built in, and runs one **Instance** as **`app` + `db`
+ `backup`** (Postgres 16, plus a nightly snapshot runner built from the same
app image). The app serves the UI and API on a single HTTPS origin on BASE
([ADR-0004](docs/adr/0004-app-serves-tls-itself.md)). Each Instance
has its own Compose project/network, named Postgres volume, and host backup
directory, with its base port and identity set in that Instance's `.env`.
The installer creates a database password, TLS SANs, and the System API key in that file, and starts all three
services. Each OS user account runs at most one Instance: the installer refuses
when the account's Instance registry or `~/.local/bin/tbad` points at an
existing Instance directory. `tbad up/down/restart/logs` drive the Instance's
Compose project, and `tbad status` reports the running Release, Instance name,
health (from `/health`), service states, and newest **Snapshot**. The `backup`
service and `tbad backup` both export `complete` Snapshots through
`POST /backup/export` with the System API key (`TALLYBADGER_SERVICE_API_KEY`, which
`tbad` generates in `.env` and `tbad rotate-service-key` replaces) and prune expired
ones on the host backup path.
Every image builds the Companion app from its own source (Dockerfile stage `companion-app`) and carries it in `TALLYBADGER_COMPANION_APP_DIR` (`tallybadger-companion.apk` and `tallybadger-companion-version.json`). Release and PR images sign it with the owner's keystore, passed as BuildKit secrets; other builds use the debug key. Only an Instance run from source bundles no app.
`tbad upgrade <image-tag>` takes
a `complete` Snapshot before refreshing `compose.yml` and `~/.local/bin/tbad`, updating
`TALLYBADGER_IMAGE`, and recreating `app`
and `backup` (which runs pending migrations on startup); rollback runs the
previous Release and erase-reloads that pre-upgrade Snapshot. All three services
restart unless stopped.
Instances installed before #322 have `tallybadger.sh` instead of `tbad`. Their old
`tallybadger.sh upgrade` copies the image's `compose.yml` and a transitional
[`deploy/tallybadger.sh`](deploy/tallybadger.sh), and the new Release starts on the
old `.env` (native TLS for the container's own name, no service API key). Any
command of the transitional script runs `finish-upgrade`: it adds the missing TLS
settings, SANs and service API key to `.env`, regenerates the self-signed
certificate, installs `~/.local/bin/tbad` from the image, restarts the Instance,
offers `create-admin`, and deletes itself.

`TALLYBADGER_TLS` selects how the app serves BASE. `native` (the installer's
default) has uvicorn serve TLS on container port 8080 with the Instance's
bind-mounted `tls/cert.pem` and `tls/key.pem` ([`tallybadger.tls`](src/tallybadger/tls.py)), symlinks through `tls/current` to a pair directory; installing a pair writes a new directory and swaps `current` in one rename, and startup resolves `current` once so it always reads a matching pair (a flat pair from older Instances moves into this layout at startup);
when both are missing it generates a self-signed pair for `TALLYBADGER_TLS_SANS`,
and it refuses to start with only one. `proxy` serves plain HTTP published on
127.0.0.1 only, for a reverse proxy on the same host. `off` is development
only: the app refuses it on every deployed Instance (any release other than `dev`) and `tbad` refuses it outright. Callers on the
Compose network (healthcheck, `backup`, the `tbad` commands that exec into
`app`) use `https://app:8080` or `https://127.0.0.1:8080` without verifying the
certificate. `tbad install-cert` checks a certificate in the app image before
swapping it in and restarting `app`; `tbad status` reports its expiry and
fingerprint.

The installer writes `TALLYBADGER_INSTANCE_KIND` explicitly. Only `prod` identifies a Prod instance; anything else is treated as UAT. The UI warns if it cannot confirm Instance identity through `/health`.

`TALLYBADGER_BASE_PORT` reserves ten consecutive host ports. For deployed
Instances, the installer looks for free blocks at 9090, 9100, and up. BASE serves
the UI and API, BASE+1 is reserved for Postgres, and BASE+2 through BASE+9 are
reserved. Local development defaults to BASE=9080: BASE serves Vite, BASE+1
serves the API, BASE+2 serves Postgres, and BASE+3 through BASE+9 are reserved.
The development Compose wrapper derives the two container host mappings from
the same base that Vite and `tbad` use.

## Trust boundaries

- **Clients → API:** Only the app port is published, and it serves HTTPS (in `proxy` mode, plain HTTP on 127.0.0.1 for the host's reverse proxy; the app trusts only the last `X-Forwarded-Proto`/`X-Forwarded-For` entry, which that one hop appends). The certificate's private key lives in the Instance directory, readable only by the Instance's owner. Every route declares exactly one access requirement: only `/health`, `/auth/login` and the static UI are public; everything else needs a signed-in **User** (a `tallybadger_session` cookie whose SHA-256 hash names a live **Session**). Failed sign-ins are counted in the one app process's memory, per username and per client IP; after 5, each attempt waits a doubling delay capped at 15 minutes (no lockout, cleared on restart). Each User has one **Role**, a set of `<resource>:<action>` **Permissions** read on every request; each route names the Permission it needs (or is signed-in only), and a missing one answers 403 naming it. Built-in Roles (Administrator, Bookkeeper, Viewer, and System for the System user only) can't be changed; `users:manage`, `roles:manage` and `security-settings:update` guard Users, Roles and the Security settings (password policy and Session lifetimes). The UI hides tabs and controls the User's `/auth/me` Permissions don't allow, as a convenience only; the server's 403 is the boundary. Password strength is judged server-side only; the UI asks `/auth/password-check`, which scores for another username only for `users:manage` (403 otherwise). No User can disable their own User (409). Programs send `Authorization: Bearer <API key>` instead: only the key's SHA-256 is stored, Bearer requests never touch Sessions, the Origin check or sign-in throttling, and a key may call only routes whose Permission both the key and its User's Role carry. Users create their own keys (`api-keys:create`) with Permissions their Role grants, see the secret once, and revoke them; `users:manage` alone lets an administrator see and revoke anyone's but the System key. A User who must change their password gets the same 403s through their API keys (the System key has no password). `tbsave`/`tbload` send one with `--api-key` or `TALLYBADGER_API_KEY`. The `backup` service's System API key (secret in the Instance `.env`, never in Snapshots, which carry only API-key hashes; [ADR-0005](docs/adr/0005-system-api-key-lives-in-env.md)) carries `backup:export` and its User holds the System Role, so it can call only `POST /backup/export`. Cookie-authenticated `POST`/`PUT`/`PATCH`/`DELETE` requests must carry an `Origin` or `Referer` matching the host. CORS is not access control; deployed Instances allow no cross-origin callers. Each request's actor (the User's username, plus the API key's name for Bearer requests) is worked out once at the boundary and handed to the domain services, which name it on their database connection; triggers stamp the six audit fields (`created_by`/`_via`/`_at`, `updated_by`/`_via`/`_at`) on audited rows, and writes outside a request are `system` ([ADR-0003](docs/adr/0003-audit-fields-store-usernames.md)). Keep the port on a trusted LAN. The **Companion app** is one more Bearer client, and its API key secret lives on a phone that can be lost, so it narrows its own trust: it keeps the secret in Android's secure key storage, sends only to the URL it paired with, and accepts only a certificate whose **public key** matches the SHA-256 in its pairing QR (CA-signed or not; a renewal that keeps the key still matches, a new key means pairing again). The phone's key carries only `captures:create`, `accounts:read` and `parties:read`, and revoking it makes a lost phone harmless. `/companion-app/apk` and `/companion-app/version` are public because the phone has no key before pairing and the APK holds no secret; the APK is signed with the owner's release key, which lives outside the repo and the image, and Android's installer, not the Instance, decides whether to install it. All HTTP input is still untrusted until validated (Pydantic models, explicit checks).
- **API → database:** By default the deployed database has no published host port. For debugging, operators can opt in to a loopback-only binding on BASE+1. Services on the Instance's Compose network reach it directly over that network; the Docker host and operators with Docker access are trusted. Use parameterized queries and transactions; deployed schema changes enter through the SQL migrations packaged with the app image.
- **Snapshot files:** Treat exports as **data at rest** that may move between environments. Integrity is described in the format spec (manifest + hashes). Import enforces **`format_version`** (see format doc) and **`schema_version`** compatibility: restores from an **older** applied migration into a **newer** database are allowed when the snapshot’s migration id is recorded on the target; restores from a **newer** snapshot than the target schema are rejected.

## Important data flows

```mermaid
flowchart LR
  subgraph clients [Clients]
    UI[Browser SPA]
    Scripts[Scripts / operators]
  end
  subgraph api [FastAPI]
    Routes[Route modules]
    Svc[Domain services]
  end
  DB[(PostgreSQL)]
  Snap[(Snapshot archive)]
  UI --> Routes
  Scripts --> Routes
  Routes --> Svc
  Svc --> DB
  Svc --> Snap
  Snap --> Svc
```

1. **Ledger operations** — UI or API client sends journal-related requests → route handlers → ledger (and related) services → PostgreSQL under a transaction where invariants require it.
2. **Bank CSV import** — Client uploads CSV → import route validates rows, applies **templates** and optional **CEL rule sets**, then posts **journal entries** through ledger services → PostgreSQL. Rows may include **`line[]`** maps with optional **`obligation-id`** to settle accrual obligations in the same batch ([#151](https://github.com/brettski74/TallyBadger/issues/151)). Same trust rules as other HTTP input; ambiguous business cases should stay visible to the operator (README product notes).
3. **Import rules and CEL** — Evaluation and rule-set APIs run in-process against submitted or stored definitions; details and API surface are documented under `docs/` (see links below).
4. **Backup / restore** — Export reads the database and writes a versioned **tar.gz** snapshot (**`format_version` 2.4.0**) per **[docs/backup-snapshot-format.md](docs/backup-snapshot-format.md)**. Scopes: `configuration`, `financial`, `data` (both), and `complete` (`data` plus Users, Roles, API keys and Security settings, never Sessions, the System user, built-in Roles or System keys). Importing user data ends every Session and re-ensures the System user, built-in Roles and System API key; `skip_user_data` leaves the target's user data alone. `tbad reset-uat` imports in-process in the UAT `app` container (no HTTP credential), skipping user data unless `--with-users`. Import also accepts **legacy ZIP** archives in the supported version window. Import validates metadata and members, then applies rows according to export mode and API-chosen restore behaviour. When schema or included tables change, update **snapshot code, integration tests, format documentation, and `format_version`** when the on-wire layout or semantics require it (see [STYLE.md](STYLE.md)).
5. **Capture upload** — The **Companion app** sends `POST /captures` (multipart PDF plus JSON details, API key with `captures:create`). The route bounds the upload by `max_attachment_upload_bytes`, accepts only PDF, and the Capture service stores a `captures` row keyed by the phone's `client_id` (a repeat returns the stored Capture, 200), then calls `LedgerService.create_accrual_plan_from_document`, the operation behind scan-a-bill, so the Bill (one-off accrual plan, accrual entry, payable obligation, attached PDF) is identical; `cash` also records a settlement. The posted Capture keeps its record and drops its document. Before posting, the review rules (`captures/review.py`) assess the Capture: unknown, inactive or invalid party/accounts, a possible duplicate (same party and amount within 14 days), or a User whose Role lacks `accrual-plans:create`/`attachments:create` send it to `pending_review` (still 201) with every reason stored on the row as `{code, message, matches?}`; a posting error is kept as `post_failed`. Nothing is posted until a reviewer acts. Writes are attributed to the key's User and key name. On the phone, each **Capture** is held locally and uploaded oldest first once a pinned HTTPS call to the Instance succeeds (about hourly, on app start and after saving, on an unmetered network, or on **Sync now**); the image is deleted once the Instance answers 200 or 201 for its `client_id`, and the app then reads `GET /captures/status` to show whether it was posted, is in review or was discarded.
6. **Capture review** — A User with `captures:read` lists pending Captures (`GET /captures?status=`, with `pending_count` for the tab badge), reads one with its reasons and live `duplicate_matches`, and fetches its PDF. With `captures:review` they `PATCH` the details (reasons are recomputed against the books and the reviewer's own Permissions), then `post` (the same posting operation as the automatic path, attributed to the reviewer; the rules run again and block everything except a possible duplicate the reviewer has seen), `merge` into an existing journal entry (attaches the PDF, entry lines untouched, recorded as `posted` with `merged_entry_id`) or `discard` (optional reason). Each runs under a per-Capture advisory lock and only while `pending_review` (otherwise 409); all drop the document and record `reviewed_by` / `reviewed_via` next to the uploader's `uploaded_by` / `uploaded_via`.
7. **Payment → Interest charge** — A payment reaches a Loan's liability account like any other journal line: journal form, API or CSV import, never split ([ADR-0007](docs/adr/0007-loan-interest-is-charged-separately-from-actuals.md)). In the same transaction, every journal create, update and delete, every import row and batch unload, every settlement (including Captures') and every accrual plan create, update and cancel (including document accruals) calls the Loan posting hook (`LedgerService._post_loan_interest` → `LoanService.after_journal_write`) with the (account, date) of each touched line. For each Loan whose account has a touched line from its start date to its end, under a per-Loan advisory lock, the hook refuses a line on or before the latest Loan reconciliation (422 naming the Loan and date), deletes the Loan's Interest charges after the earliest touched date and posts every charge due up to the later of the previous charge horizon and the latest touched date, never after today (`LoanService.recompute_charges`, computed by `loans/calc.py` from the account's actual balance history). Charges are Loan-owned entries (`journal_entries.loan_id`, `loan_entry_kind`), attributed to the request's Actor, need no Loan Permission, and are refused by journal edit and delete (409). On demand (`POST /loans/{id}/interest-charges` with `as_of`, `loans:manage`, `LoanService.post_interest_to`), the same recompute runs after `as_of` and adds a partial charge dated `as_of` on the daily basis; `as_of` must be after the latest Loan reconciliation and not after today or the Loan's end. The next charge covers only the days after it, and a later recompute keeps its date. A **Loan reconciliation** (`LoanService.record_reconciliation`, also the entry point for Renew's and Pay out's closing ones) takes the same lock, posts the charges due up to its date with one dated on it, then a Loan-owned `reconciliation_adjustment` for the rest of the difference to the lender's balance (to interest expense unless another account is named), and recomputes any later charges; the account is then frozen on and before that date. Removing the latest one (never the opening one, nor a paid-out Loan's closing one) deletes its adjustment and recomputes the charges after it. Adding or deleting a rate change (`POST`/`DELETE /loans/{id}/changes`) or correcting terms (`PATCH /loans/{id}`) recomputes the same way from the earliest date it affects, refused on or before the latest Loan reconciliation (#385). **Pay out** (`POST /loans/{id}/payout`, `LoanService.payout`; a renewed Loan can't be paid out, nor a paid-out one renewed, 409) runs in one transaction: charges to the payout date, a Loan-owned `prepayment_penalty` entry, then sets `payout_date` (ending the Loan's range) and records a closing reconciliation to zero; a non-zero remaining balance without a named adjustment account is refused (422 `payout_remaining_balance` with the amount) and nothing is written. **Renew** (`POST /loans/{id}/renew`, `LoanService.renew`), once the Loan has matured, records its closing reconciliation dated the maturity date and, in the same transaction, creates the **Renewal** starting on that date (so it covers the days after it) at the lender's balance, with `predecessor_loan_id` set: on the same liability account (`reuse`, default for the same lender) or on a new one (`new`, default for another lender) that the balance moves to in a `balance_transfer` the Renewal owns, leaving the old account at zero. A renewed Loan's closing reconciliation can't be removed (409). The schedule view (`GET /loans/{id}/schedule`, `?format=csv`) reads the account's entries to today, adds the interest built up since the last charge (not posted), and projects from there to maturity. **Loan warnings** (#386: missed, short and prepaid payments matched to scheduled dates within the Loan's grace period, a posted payment below its period's posted Interest charges (keyed by the scheduled date) or a projected one below its period's interest (keyed by the change it follows), maturity with a balance and no Renewal or payout) are worked out live from that view by the pure `loans/warnings.py` on every Loan read and never stored or checked on a journal write, so they never block posting; only acknowledgements are stored (`POST /loans/{id}/warnings/{key}/acknowledge`). `GET /loans` returns each Loan's unacknowledged count and the number of Loans with any, for the tab badge.
8. **Migrations and local bootstrap** — `sql/*.sql` advances schema; local UAT loads a gitignored complete snapshot from `examples/` via **`tbload`** / **`make dbclean`** (see [STYLE.md](STYLE.md)).

## Deeper reference (do not duplicate here)

| Topic | Document |
|-------|----------|
| Users, Sessions, Roles, Permissions, API keys, password policy, audit attribution | [docs/authentication.md](docs/authentication.md) |
| Companion app: pairing, sync, review reasons, troubleshooting | [docs/companion-app.md](docs/companion-app.md) |
| Journal / obligation / settlement / import-batch ER and unload scope | [docs/ledger-data-model.md](docs/ledger-data-model.md) |
| Snapshot archive layout, `format_version`, export modes | [docs/backup-snapshot-format.md](docs/backup-snapshot-format.md) |
| Import rules engine scope and API | [docs/import-rules-engine.md](docs/import-rules-engine.md) |
| CEL helpers and functions | [docs/cel-function-reference.md](docs/cel-function-reference.md) |

## When to update this document

Update **ARCH.md** when work **moves or introduces a subsystem boundary**, changes **security or trust assumptions**, adds a **new external integration**, or changes **data lifecycle** (backup, migration, or restore strategy) in a way future readers would still assume the old picture.

**Localized bugfixes** or internal refactors that preserve those boundaries do not require an architecture rewrite; a short PR note such as “no architecture change” is enough.

## Reconciliation notes (issue #75)

Representative modules were checked against this narrative: `src/tallybadger/` (API, ledger, CSV import, backup, config, migrations), `frontend/`, and `sql/`. **Known gaps** (not “missing CSV”): richer **duplicate detection**, **cheque reconciliation**, and **deeper settlement / accrual integration** with bank import—see README inventory for product framing.
