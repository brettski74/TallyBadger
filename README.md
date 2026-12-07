# TallyBadger

Double-entry accounting for a **small set of rental properties**: journals, chart of accounts, bank import, mortgages, depreciation, and reporting—without the bloat of generic small-business packages.

**Stack today:** Python 3.11+, [FastAPI](https://fastapi.tiangolo.com/), PostgreSQL, Docker Compose, and a React + TypeScript + Vite frontend under `frontend/`.

**Where to read next:** **[ARCH.md](ARCH.md)** is the maintained map of subsystems, trust boundaries, and main data flows (including containers). **[STYLE.md](STYLE.md)** is how we code, test, and ship. This README stays **product- and operator-focused** (quick start, Docker, layout); it should not drift into duplicating ARCH/STYLE.

**Not built yet (honest inventory):** **MCP** helpers and **simplified non-accountant** flows. **Bank CSV import** is **implemented and usable** today (upload → column mapping / templates → CEL rule sets where configured → journal posting via the API); rough edges and future work include **duplicate handling**, **cheque reconciliation**, and **tighter settlement / accrual integration** with that pipeline—not “CSV missing.” Settlements / accrual obligations ([#7](https://github.com/brettski74/TallyBadger/issues/7)) and **import rules** ([#8](https://github.com/brettski74/TallyBadger/issues/8)) are documented in **`docs/import-rules-engine.md`** (CEL-only path for CSV).

---

## Where things are now

| Area | Status |
|------|--------|
| API shell | FastAPI app with `/health`, OpenAPI at `/docs`, and the built UI at `/` in the app image |
| Config | `tallybadger.core.config.Settings` — `TALLYBADGER_DATABASE_URL` (see below); journal **attachment** max upload size lives on **`ledger_settings.max_attachment_upload_bytes`** (default **5 MiB**), adjustable via `PATCH /ledger-settings` using a byte integer or a string with **`k`** (×1024) or **`M`** (×1048576); financial report PDF page size is **`ledger_settings.pdf_page_size`** (`us-letter` default, or `a4`) on the Configuration tab |
| Database | PostgreSQL in Compose; `sql/*.sql` migrations (ledger, accruals, settlements, …) |
| Bank CSV import (#40 / #9) | Upload and execute path in API (`import_csv` routes); templates + CEL rule sets; posts journals — usable; gaps: duplicates, cheque reconciliation, settlement wiring |
| Import rules (#8) | **CEL** rules: **`evaluate_cel`**, persisted rule sets (`/import-rules/cel/rule-sets`), **`POST /import-rules/cel/evaluate`**, CSV execute with `cel_rule_set_id`; **Import rules** tab in the SPA for editing sets — **see [docs/import-rules-engine.md](docs/import-rules-engine.md)** |
| Authentication & HTTPS ([#322](https://github.com/brettski74/TallyBadger/issues/322)) | Native HTTPS (or loopback `proxy`), username/password Sessions, password policy, Roles & Permissions, User and System API keys, audit attribution — **see [docs/authentication.md](docs/authentication.md)** |
| Backup / restore ([#67](https://github.com/brettski74/TallyBadger/issues/67)) | `POST /backup/export` and `POST /backup/import` (tar.gz Snapshots: `complete`, `data`, `configuration`, `financial`; legacy ZIP import); format: **[docs/backup-snapshot-format.md](docs/backup-snapshot-format.md)**; Configuration tab in the UI |
| Tests | `pytest` with one shared `http_client` fixture (`TestClient`) in `tests/conftest.py` (health, ledger, import rules, …); reports under `test-results/` |
| Container | `Dockerfile` + `docker-compose.yml` (`api` + `db`) |
| Front end | React + TypeScript + Vite: chart of accounts, journal entries, accrual plans, settlements |
| Loans ([#378](https://github.com/brettski74/TallyBadger/issues/378)) | **Loans** tab: create a mortgage (or other term loan) with its lender, liability and interest expense accounts, preview the standard payment and projected Amortization schedule (Canadian semi-annual compounding by default; standard payments round up to the cent, and interest for odd days is charged by the Loan's simple or compound odd-days method), see the standard payment filled in and worked out again as the terms change (or type the lender's figure to keep it), cross-check the terms against the lender's balance after the first payment (with a suggested start date or odd-days method when they differ), and record the opening Loan reconciliation. Each field explains whether it is required, changes the calculation or is for information only; the optional terms sit in a collapsed Advanced section. A collapsed "How to record a renewal" guide in the New Loan and Renew forms explains a normal renewal and rolling another balance (such as a HELOC) into it, and wherever a difference is absorbed by an account the choice includes "New account…" for Users who can create accounts. A payment posted to the Loan's account (journal form, API or CSV import) posts the Interest charges due up to its date, recomputed when earlier payments change. Each Loan's detail view shows its schedule: posted activity to today with running balances, interest not yet posted, the projected Amortization schedule to maturity, calendar-year interest (posted and projected) and the balance at maturity, exportable as CSV; a matured Loan is renewed in one step (closing Loan reconciliation at the lender's balance, then the Renewal on the same or a new liability account), and a Loan is paid out before maturity in one step (Interest charges to the payout date, any prepayment penalty, then a closing reconciliation to zero). Rate and payment changes, term corrections, on-demand Interest charges and Loan reconciliations against lender statements are recorded in the same view. Live warnings flag missed, short and extra payments, payments that don't cover a period's interest and a Loan matured with a balance; each can be acknowledged, and the Loans tab badge counts Loans with unacknowledged warnings ([ADR-0007](docs/adr/0007-loan-interest-is-charged-separately-from-actuals.md)) |
| Companion app ([#114](https://github.com/brettski74/TallyBadger/issues/114)) | Android app that photographs Bills and uploads them as Captures; Instance auto-posts or queues them for Capture review — **see [Companion app](#companion-app-photograph-bills-from-a-phone) and [docs/companion-app.md](docs/companion-app.md)** |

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
- **Debt:** mortgages as **Loans**: payments post whole, as the bank shows them, and the Loan charges interest separately from the account's actual balance ([ADR-0007](docs/adr/0007-loan-interest-is-charged-separately-from-actuals.md)); lines of credit later.
- **Bank import:** ingest downloaded transactions, match rules, learn patterns; **ambiguous rows stay uncategorised** until you confirm—good fit for later **MCP** helpers that suggest accounts but do not silently post money.
- **Reporting:** rent statements, year-end packs, export for tax prep—not legal advice, but structured data.

---

## Quick start (local)

```bash
cd /path/to/TallyBadger
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
npm ci --prefix frontend
make start
```

- UI: http://127.0.0.1:9080
- API and interactive docs: http://127.0.0.1:9081/docs

Set `TALLYBADGER_BASE_PORT` in the repo-root `.env` or export it in the shell
(which takes precedence). For example, `TALLYBADGER_BASE_PORT=9200 make start`
serves Vite on 9200, the API on 9201 and Postgres on 9202.

```bash
TALLYBADGER_BASE_PORT=9080
# Optional: override the default database URL, which uses BASE+2.
# TALLYBADGER_DATABASE_URL=postgresql://tallybadger:tallybadger@127.0.0.1:9082/tallybadger
```

Both local development and deployed Instances reserve ten consecutive ports:

| Host port | Local development (default BASE=9080) | Deployed Instance (first free block from 9090) |
| --- | --- | --- |
| BASE | Vite UI | UI and API |
| BASE+1 | API | Postgres, unpublished by default |
| BASE+2 | Postgres | Reserved |
| BASE+3 through BASE+9 | Reserved | Reserved |

Remove `TALLYBADGER_PORT`, `TALLYBADGER_FRONTEND_PORT`, and
`TALLYBADGER_DB_PORT` from older `.env` files. Set `TALLYBADGER_BASE_PORT`
instead. For standalone `tbsave` and `tbload`, export the dev base port in the
shell, or pass the target explicitly with `--base-url` (recommended for a deployed Instance).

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

`tbad up` makes sure a `dev` User exists (re-creating it after a database reset), with a random password written to
`local/dev-credentials` (git-ignored). Dev `tbad` also has `create-admin` and
`reset-password <username>`.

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

**LAN / VPN only: every Instance serves HTTPS and requires sign-in, but
TallyBadger is not hardened for direct internet exposure. Keep it on your
trusted LAN or VPN and use the host firewall to limit access to the app port.**

### Install

```sh
curl -fLO https://github.com/brettski74/TallyBadger/releases/latest/download/install.sh && sh install.sh
```

Before the first Release or to test a branch, download the same installer from
`https://raw.githubusercontent.com/brettski74/TallyBadger/<branch>/install.sh`.

The installer ends by creating the first admin User: it asks for a username
(default `admin`, or `--admin-user NAME`) and a password, asking again until the
password policy accepts it (see [Password policy](#password-policy)). With `--yes`
it skips this; run `tbad create-admin` before signing in.
Everyone must sign in; see [docs/authentication.md](docs/authentication.md).
After 5 failed sign-ins for a username or from an address, each further try
waits longer, doubling up to 15 minutes; restarting the app (`tbad restart`)
clears the waits.
To invite a bookkeeper or accountant, open **Configuration → Users**, create
their User with a Role, and give them the random temporary password
TallyBadger shows once. It works for one sign-in, where they choose their own
password. The same page changes Roles
(which signs the User out), disables Users and resets passwords. Built-in
Roles are **Administrator** (everything), **Bookkeeper** (everything except
managing Users, Roles and Security settings, and importing Snapshots) and
**Viewer** (read only); **Configuration → Roles** creates your own by ticking
Permissions. The UI shows each User only the tabs and buttons their Role
allows. See [Roles and Permissions](docs/authentication.md#roles-and-permissions).

### Password policy

Every new password (installer, `tbad create-admin`, and changing your own) must pass three rules, in order, and the first failure is
reported:

1. **Length**: at least the minimum (default 12, settable 8–128; never more than 1,024).
2. **History**: not one of the User's last *n* passwords, counting the current one
   (default 3; 0 turns it off).
3. **Strength**: [zxcvbn](https://github.com/dwolfhub/zxcvbn-python) estimates how
   many guesses would find the password (the username, the Instance name and
   `tallybadger` count as easy guesses). At the attacker's guess rate, those
   guesses must take at least the crack time (default `identity-thief` and
   `3y`): "An identity thief might crack that password in 2.5 years. We need
   3 years."

| Attacker | Guesses per second |
|---|---|
| `script-kiddie` | 100 |
| `identity-thief` (default) | 10,000 |
| `crime-ring` | 1,000,000 |
| `government` | 1,000,000,000 |

Change these, and the Session idle timeout and maximum lifetime, under
**Configuration → Security settings**. Durations are a whole number above 0
followed by `s`, `m`, `h`, `d` or `y` (a year is 365.24219 days). The UI shows
live feedback, with zxcvbn's warning and suggestions, as a new password is typed.

### Who changed what

Each record remembers who created and last updated it, and through which API key if one was used; changes made by the app itself, and everything from before Users existed, show as `system`. The journal entry and attachments dialogs and the cheque, account and party edit forms show it as `Created by X[ via K] on D · Updated by …`. Snapshots carry it across Instances unchanged. Details: [docs/authentication.md](docs/authentication.md#audit-attribution).

### Configure an Instance

The installer runs on Linux with Docker, the Docker Compose plugin, curl, and
`ss` (iproute2). No repo checkout, Python, or Node is needed. If GHCR requires
authentication, run `docker login ghcr.io` with package read access first.

At the image prompt, accept the latest Release tag or choose another tag
(for example, `pr-42` for UAT). If the latest Release cannot be found, enter a
tag or pass `--image TAG` with `--yes`. The installer copies `compose.yml` from
the selected image into a new directory (`~/tallybadger` by default), picks the first free 10-port block
(skipping blocks whose Postgres volume survives a stopped or removed Instance),
and installs the `tbad` management command to `~/.local/bin/tbad` with that
Instance directory built in. It prints the URL and management commands after
the Instance is healthy. If `~/.local/bin` is not on your `PATH`, the installer
warns you; add it in your login scripts (for example, `~/.profile`) so `tbad`
runs from any directory.

Each OS user account runs at most one Instance. The installer refuses when the
account already has a live Instance and names its directory; install a second
Instance (for example, UAT beside Prod) under a separate user account in the
`docker` group.
To install for real books, select `prod` and a timestamped Release tag
(`YYYYMMDD-HHMM`). To skip prompts, use e.g.
`sh install.sh --kind prod --name Prod --dir /srv/tb-prod --base-port 9100 --yes`;
run `sh install.sh --help` for all flags.

The installer saves the generated database password and Instance settings in
`.env`; keep it private. The directory, Compose project, named Postgres volume
and default backup directory are separate for each Instance. For temporary
database debugging only, add `TALLYBADGER_PUBLISH_DB=true` to the Instance's
`.env` and run `tbad install` to publish
Postgres at `127.0.0.1:BASE+1`. Remove the setting and run that management command
again to close the port. Docker restarts all three services automatically unless
they were deliberately stopped.

### Manage an Instance

`tbad` manages the owner's Instance from any directory:

| Command | Effect |
| --- | --- |
| `tbad up` | Start the Instance's services |
| `tbad down` | Stop and remove its containers (the database volume and backups stay) |
| `tbad restart` | Restart its services |
| `tbad status` | Show the Release, Instance name, health, certificate expiry and SHA-256 fingerprint (warning within 30 days of expiry), whether any User exists, service states and newest Snapshot |
| `tbad create-admin [--username NAME]` | Create a User (prompts for the password twice) |
| `tbad reset-password <username>` | Print a random one-sign-in temporary password for the User, end their Sessions and make them choose a new one at sign-in |
| `tbad logs [-f] [app\|db\|backup]` | Show recent logs for all services or one |
| `tbad install` | Re-apply `.env` and start the Instance |
| `tbad backup` | Take a `complete` Snapshot now |
| `tbad rotate-service-key` | Replace the backup service's System API key, then recreate `app` and `backup` |
| `tbad reset-uat [snapshot] [--with-users]` | Replace a UAT Instance's books (and with `--with-users`, its Users) with a Snapshot |
| `tbad upgrade <tag>` | Snapshot, then move the Instance to another image tag |
| `tbad install-cert [--force] <cert.pem> <key.pem>` | Check and install a certificate, then restart `app` |
| `tbad install-cert --self-signed` | Replace the certificate with a fresh self-signed one, then restart `app` |
| `tbad help` | List these commands |

### HTTPS

Every Instance serves the UI and API over HTTPS on BASE (`https://<host>:<BASE>`).
`TALLYBADGER_TLS` in `.env` picks how:

- `native` (default): the app serves TLS itself with the Instance's
  `tls/cert.pem` (may be a full chain) and `tls/key.pem` (symlinks into the
  pair `tls/current` names, swapped atomically on install). There is no plain-HTTP
  listener and no redirect.
- `proxy`: the app serves plain HTTP on `127.0.0.1:BASE` only, for a reverse
  proxy on the same host that terminates TLS. The app trusts the last
  `X-Forwarded-Proto`/`X-Forwarded-For` entry, which that one proxy hop adds.
- `off` is for local development only; `tbad` refuses it and the app refuses
  it on a Prod Instance.

On first start with neither file present, the app generates a self-signed
certificate valid for 825 days for the names in `TALLYBADGER_TLS_SANS`. The
installer fills that list with the host name, FQDN, non-loopback addresses,
`localhost`, `127.0.0.1` and `app`; edit it if the host is reached by other names.
Browsers warn about a self-signed certificate until you install one from your
own CA or a public CA:

```sh
tbad install-cert ./books.example.crt ./books.example.key
```

The app image checks that both files parse as PEM, the key matches the
certificate, the certificate has not expired and at least one of its names is in
`TALLYBADGER_TLS_SANS` (`--force` skips only that last check). A rejected
certificate leaves the current one in place. The app never overwrites existing
files at startup, and refuses to start if only one of them is present.

While an Instance uses the self-signed certificate, pass `--insecure` (or
`--cacert <instance>/tls/cert.pem`) to the `curl` examples below.

### Companion app (photograph Bills from a phone)

The **Companion app** is an Android app that photographs a **Bill** away from home and uploads it to your Instance when the phone can reach it. The Instance posts the Bill itself when nothing is in doubt; anything doubtful waits in **Capture review** (the **Captures** tab) for a User to post, merge or discard. It handles Bills only, never Invoices. Troubleshooting is in [docs/companion-app.md](docs/companion-app.md); the design is in [ARCH.md](ARCH.md) and [ADR-0006](docs/adr/0006-phone-captures-are-staged.md).

#### Set up a phone

You need a User whose Role grants `captures:create` (Administrator and Bookkeeper do), and an Instance running a TallyBadger image (a Release or a PR image): every image bundles the app built from its own source. Running from source (`make dev`) has no bundled app. The phone must be on the same LAN (or VPN) as the Instance.

1. Open the **Captures** tab and press the phone button (**Set up phone**) at the top right, next to refresh.
2. **Install the app.** Scan the download QR with the phone's camera and open the link. The phone's browser warns about the Instance's self-signed certificate; that is expected, so continue past it. Android then asks you to allow installs from that browser (Chrome, say) for this one install; allow it, open the downloaded file and tap **Install**. Play Protect may ask to scan the app; see [docs/companion-app.md](docs/companion-app.md#installing-the-app).
3. **Pair the phone.** Back in **Set up phone**, accept the suggested key name (or type your own, such as `Pixel`) and press **Pair phone**. This creates an API key with the phone's Permissions (`captures:create`, `accounts:read`, `parties:read`) for your own User and shows a pairing QR once. In the app, tap **Scan pairing code** and scan it. The QR carries the key's secret, so don't share a screenshot of it.

The app stores the key in Android's secure key storage and **pins the Instance's certificate public key**: from then on it trusts only that key, so no CA needs installing on the phone and a self-signed certificate is fine. A certificate renewal that keeps the same key (Let's Encrypt with `--reuse-key`, or your own CA re-issuing for the same key) keeps working. `tbad install-cert --self-signed`, or any new key, means the phone must be paired again (see [docs/companion-app.md](docs/companion-app.md#certificate-changed)). The app shows which Instance it is paired with, with its name and Prod or UAT kind, so you don't send real Bills to UAT.

The app lists your Captures from the last 90 days with their status (waiting, uploaded, posted, in review, discarded). You can capture with no network at all, and edit or delete a Capture until it uploads. **Unpair** deletes the key and the cached accounts and parties from the phone.

#### Sync

Background sync runs about hourly, when the app starts and after you save a Capture, but only while the phone is on an unmetered network (normally home Wi-Fi). Nothing is tied to a particular Wi-Fi name; the phone just tries, and "not reachable" means you are not home yet. **Sync now** uploads straight away. Android may delay background work, so the times are approximate. The account and party pick lists refresh after each upload and about once a day. Uploads go oldest first, a Capture interrupted mid-upload is safely sent again without creating a second Bill, and the phone deletes its copy of the photo once the Instance has the Capture. A notification reports uploads and any that went to review.

The app also notifies you, under **Sync problems**, when sync stops working:

- **At once** when the Instance's certificate key changed, the phone's key was revoked, or the key lacks a Permission the app needs. Each needs you to pair again (see [docs/companion-app.md](docs/companion-app.md)).
- When Captures have waited **2 days** and the Instance hasn't answered in that time (unreachable, or server errors). Being away from home fails the same way, so the app waits before telling you.
- When a Capture needs you: too large to upload (retake with fewer pages), or details the Instance refused.

Each problem is announced once, not on every hourly attempt. The notification goes away when sync next reaches the Instance.

#### Update the app

When the Instance bundles a newer app than the one installed, the app shows an update-available banner. Tap **Update app** (on the paired screen, it downloads from your Instance through the pinned connection, so there is no certificate warning; on the unpaired screen, **Update app (scan download code)** scans the download QR instead). Android then asks you to confirm the install. The app never installs anything without your tap, and updates install over the old app, keeping its Captures and pairing. Upgrade your Instance first (`tbad upgrade <tag>`), since the app comes from the Instance's image.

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
  directory are left untouched. The service signs in with the System API key,
  `TALLYBADGER_SERVICE_API_KEY` in `.env`, which `tbad` generates; run
  `tbad rotate-service-key` to replace it (see
  [docs/authentication.md](docs/authentication.md#api-keys)).
- **Manual backup:** Take an on-demand `complete` Snapshot at any time (for
  example, before risky changes):

  ```sh
  tbad backup
  ```

- **Restoring a Snapshot:** Load a `.tar.gz` Snapshot back into a running
  Instance through either:
  - **UI:** Open `https://<host>:<TALLYBADGER_BASE_PORT>`, go to the **Configuration**
    tab, choose the Snapshot `.tar.gz` file, pick a restore mode
    (`erase-reload` to replace the Instance's books with the Snapshot), and
    import.
  - **HTTP (`curl`):** From any machine on the LAN, using an API key with `backup:import` (or use `tbload --api-key`):

    ```sh
    curl -fsS -X POST \
      -H "Authorization: Bearer $TALLYBADGER_API_KEY" \
      --data-binary @./backups/tallybadger-complete-YYYYMMDD-HHMMSS.tar.gz \
      -H "Content-Type: application/gzip" \
      "https://<host>:<TALLYBADGER_BASE_PORT>/backup/import?restore_mode=erase-reload"
    ```

### Reset a UAT instance

`reset-uat` **replaces the UAT instance's books** with a Snapshot using
`erase-reload`. It imports inside the UAT `app` container, so it needs no API key.
UAT keeps its own Users, Roles, API keys and Security settings unless you add
`--with-users`, which restores the Snapshot's instead and signs everyone out.
Run it as the UAT Instance's owner:

```sh
# Choose a specific Snapshot file on the host:
tbad reset-uat /path/to/tallybadger-complete-YYYYMMDD-HHMMSS.tar.gz

# Or use the newest complete Prod Snapshot:
tbad reset-uat

# Also replace UAT's Users, Roles and API keys with Prod's:
tbad reset-uat --with-users
```

For the no-argument form, set `TALLYBADGER_PROD_BACKUP_DIR` in the UAT Instance's
`.env` to the Prod Instance's backup directory as seen from the UAT host,
for example `/mnt/tallybadger/prod/backups` on a NAS. The UAT account needs
read access to that directory. Paths in this setting
can be absolute or relative to the UAT Instance directory. The command picks
the newest `tallybadger-complete-*.tar.gz` by file modification time and does
not modify the source backups.

The command requires `TALLYBADGER_INSTANCE_KIND=uat` in `.env` and a running
app that reports itself as UAT. It refuses to reset a Prod instance.

### Upgrade and roll back

To upgrade an Instance to a newer image tag, run `upgrade <image-tag>`:

```sh
tbad upgrade 20261130-0400
tbad status
```

- `upgrade` first takes a `complete` **Snapshot** from the running **Release**
  into `TALLYBADGER_BACKUP_DIR` and prints its filename (`Saved snapshot: ...`).
  If the Snapshot fails, the upgrade aborts without changing `.env` or
  restarting containers.
- It then refreshes `compose.yml` and `~/.local/bin/tbad` from the new image,
  updates `TALLYBADGER_IMAGE` in `.env` to the new tag (replacing the tag on
  the configured image, or accepting a full image reference), and restarts
  `app` and `backup`. The new `app` container applies any pending SQL migrations
  on startup and must pass `/health`.
- A **Prod instance** requires a timestamped **Release** tag (`YYYYMMDD-HHMM`); a
  **UAT instance** can run any Release or `pr-<n>` tag that includes the
  deployment files. The installer never overwrites an existing Instance directory.
- If the new image fails to start, `upgrade` exits non-zero, reports the failure
  along with the previous image, and leaves the pre-upgrade Snapshot in place.

**Upgrading an Instance installed before `tbad`:**

Instances installed before HTTPS and sign-in (#322) are managed with
`./tallybadger.sh` in the Instance directory and have no `tbad`. Upgrade one in
two steps, as the Instance's user account:

```sh
cd ~/tallybadger-prod            # the Instance directory
./tallybadger.sh upgrade 20261201-0300
./tallybadger.sh status
```

1. The old `tallybadger.sh upgrade` takes its pre-upgrade Snapshot, copies the
   new image's `compose.yml` and a transitional `tallybadger.sh`, and starts the
   new Release. It already serves HTTPS on the same port, with a self-signed
   certificate naming only the container; scheduled backups fail until step 2
   adds the service API key.
2. Any command of the transitional `tallybadger.sh` (for example `status`) runs
   `finish-upgrade`: it adds `TALLYBADGER_TLS=native`, `TALLYBADGER_TLS_SANS`
   (this host's names and addresses, as the installer detects them) and
   `TALLYBADGER_SERVICE_API_KEY` to `.env` when missing, regenerates the
   self-signed certificate for those names, writes `~/.local/bin/tbad` for this
   Instance, restarts `app` and `backup`, offers `tbad create-admin` when no User
   exists, and removes `tallybadger.sh`. Use `tbad` from then on.

Each user account runs one Instance: `finish-upgrade` refuses, without changing
anything, when the account's `tbad` already manages another Instance. Move that
Instance to its own user account first.

**Rolling back to the previous Release:**

If an upgraded Release misbehaves or fails to start, roll back by running the
previous Release on a clean database and erase-reloading the pre-upgrade
**Snapshot**:

1. Confirm the pre-upgrade Snapshot file exists and is non-empty in
   `TALLYBADGER_BACKUP_DIR` (for example,
   `./backups/tallybadger-complete-YYYYMMDD-HHMMSS.tar.gz`).
2. From the Instance directory, stop the Instance and remove the Postgres
   volume so any schema changes from the newer Release are removed:

   ```sh
   docker compose down -v
   ```

3. Set `TALLYBADGER_IMAGE` in `.env` back to the previous Release, then restore
   its `compose.yml` and start it (use the same full image reference as
   in `.env`; `install` reuses the saved database password):

   ```sh
   container=$(docker create ghcr.io/brettski74/tallybadger:20261130-0300)
   docker cp "$container:/opt/tallybadger/deploy/compose.yml" compose.yml
   docker rm -v "$container"
   tbad install
   ```

4. Erase-reload the pre-upgrade Snapshot into the running previous Release
   (create a temporary admin with `tbad create-admin` first if needed, then
   import from the **Configuration** tab in the UI with `erase-reload`, or via
   `curl` with an API key carrying `backup:import`):

   ```sh
   curl -fsS -X POST \
     -H "Authorization: Bearer $TALLYBADGER_API_KEY" \
     --data-binary @./backups/tallybadger-complete-YYYYMMDD-HHMMSS.tar.gz \
     -H "Content-Type: application/gzip" \
     "https://<host>:<TALLYBADGER_BASE_PORT>/backup/import?restore_mode=erase-reload"
   ```

5. Confirm the Instance is healthy on the previous Release:

   ```sh
   tbad status
   ```

### Cut a Release

After the latest push CI run for `main` passes, the repository owner opens
**Actions → Release → Run workflow**, selects `main`, and runs the workflow.
If `main` changes before publication or its latest CI is not green, the workflow
refuses to publish. Once CI passes for the new head, run the workflow again.
The Release's UTC timestamp (`YYYYMMDD-HHMM`) is the git tag, the GHCR image tag,
and the release reported by TallyBadger. The published GitHub Release includes
`install.sh`, `tallybadger-companion.apk` and `tallybadger-companion-version.json` under **Assets**; the same app is bundled into the image (see [Companion app releases](#companion-app-releases-maintainers)).

### Companion app releases (maintainers)

Every image build compiles the Companion app from the same source (the Dockerfile's `companion-app` stage, JDK 17 and the Android SDK) and bundles `tallybadger-companion.apk` and `tallybadger-companion-version.json` into the image (`TALLYBADGER_COMPANION_APP_DIR`), where the Instance serves them at `/companion-app/apk` and `/companion-app/version`. So a Release image, a PR image and a local `docker build` each serve the app as it is in that code. The app's version name is the image's release (`20261205-0130`, `pr-374`); its version code is the build time (a Release uses its own timestamp), so each later image's app upgrades the one before, whether it is a Release or a PR image. The Release workflow also attaches the image's two files to the GitHub Release.

Image builds need BuildKit (Docker's default builder; on distributions that package it separately, install `docker-buildx`).

**Release signing key.** Android only upgrades an app in place when the new APK is signed with the same key, so one owner-generated keystore signs every Release and **must never change**: if it is lost or replaced, every phone must uninstall the app (losing waiting Captures) and pair again. Keep it outside the repository (the owner keeps it under `~/.config/tallybadger/`), never commit it, and back it up somewhere safe along with its passwords. To create one:

```sh
keytool -genkeypair -v -keystore release.jks -alias capture \
  -keyalg RSA -keysize 4096 -validity 10000
base64 -w0 release.jks   # for the first secret below
```

Add four repository secrets (**Settings → Secrets and variables → Actions**):

| Secret | Value |
|--------|-------|
| `COMPANION_APP_KEYSTORE_BASE64` | The keystore file, base64-encoded |
| `COMPANION_APP_KEYSTORE_PASSWORD` | The keystore password |
| `COMPANION_APP_KEY_ALIAS` | The key alias (`capture` above) |
| `COMPANION_APP_KEY_PASSWORD` | The key password |

The Release and PR image workflows pass them to `docker build` as BuildKit secrets (`--secret id=COMPANION_APP_KEYSTORE_BASE64,env=COMPANION_APP_KEYSTORE_BASE64`, and so on, with `--build-arg COMPANION_APP_SIGNING=required`); secrets never enter an image layer. Both **fail** when any secret is missing, so they never ship a debug-signed app, and a phone can move between PR images and Releases without reinstalling. An image built without the secrets (a local `docker build`, the CI image smoke test) and the CI debug APK sign with the **debug key**; debug-signed and release-signed builds can't upgrade each other, so a phone running one must uninstall before installing the other.

**Building locally.** You need JDK 17 and the Android SDK (`ANDROID_HOME`, or `sdk.dir` in `android/local.properties`):

```sh
cd android
./gradlew :core:test            # core module unit tests
./gradlew :app:assembleDebug    # app/build/outputs/apk/debug/app-debug.apk
```

Plain Gradle builds are version `dev` (version code 1), so they never outrank an image's app. An Instance run from source has no bundled app and offers nothing to install.

## Docker (local development)

```bash
PYTHONPATH=src .venv/bin/python -m tallybadger.dev_compose up --build
```

- The Compose wrapper resolves `TALLYBADGER_BASE_PORT` and derives the host
  mappings. Plain `docker compose` uses the default local block.
- Built UI and API: http://127.0.0.1:9081 (BASE+1), plain HTTP (`TALLYBADGER_TLS=off`). The app image runs pending SQL migrations before serving; a migration failure stops the container.
- Postgres: `localhost:9082` (BASE+2), user/db/password `tallybadger` (change for real deployments). Timezone is aligned in three places: the container clock (`TZ` and mounted `/etc/localtime`), persisted defaults on the `tallybadger` database and role (init script on first volume create; reapplied on every `make db-migrate` / `apply_sql_migrations`), and `SET TIME ZONE` on each app connection. Override with `TALLYBADGER_TIMEZONE`, `TALLYBADGER_IMPORT_TZ`, or `TZ` (see `tallybadger.core.timezone`).

The image defaults to `dev`. Set `--build-arg TALLYBADGER_RELEASE=<tag>` at image build time for a PR build (`pr-<n>`) or a Release (`YYYYMMDD-HHMM`).
Deploy bundles must set `TALLYBADGER_INSTANCE_KIND` explicitly to `prod` or `uat` in the Instance's `.env` and pass it into the app container with `TALLYBADGER_INSTANCE_NAME` (default `TallyBadger`). Only the exact value `prod` marks a Prod instance; an unset or unrecognized kind is treated as UAT.
`GET /health` reports `release`, `instance_name`, and `instance_kind` alongside `status` and `app`. The UI shows the release and a full-width warning for a UAT instance. If it cannot confirm the Instance's identity, it shows a warning instead.

**Local development only: the dev Compose stack runs `TALLYBADGER_TLS=off` over plain HTTP. Never expose it or its database to the internet.**

### Run a PR image on a UAT instance

GitHub Actions publishes `ghcr.io/brettski74/tallybadger:pr-<n>` as a
same-repository PR is updated, where `<n>` is the PR number. Fork PRs do not
publish images. Use PR images only on a UAT instance, with its own Compose
project, database volume, and host port.

For a new UAT Instance, use the installer linked in the PR and enter `pr-<n>`
at the image prompt. For an existing UAT Instance, run
`tbad upgrade pr-42` (substitute the PR number). Run the same
upgrade command after a PR update to pull the new image and refresh its
deployment files. Check that `GET /health` reports release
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

- UI: `http://127.0.0.1:9080`
- Backend API: `http://127.0.0.1:9081`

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
├── android/                # Companion app (Kotlin; `core` module + Android shell)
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

TallyBadger exports **tar.gz** snapshots (`format_version` **2.4.0**) and still imports legacy **ZIP** archives in the supported version window (see **[docs/backup-snapshot-format.md](docs/backup-snapshot-format.md)**).

- **UI:** **Configuration** tab — export scope, restore mode (how to handle duplicate keys on import), download and file picker.
- **API:** `POST /backup/export` streams **`application/gzip`** (`.tar.gz`). `POST /backup/import` accepts a **raw body** upload with **`restore_mode`** as a query parameter. Container (ZIP vs tar.gz) is detected from **magic bytes**, not filename. OpenAPI: `/docs`.
- **Proxies:** for large restores, disable upload buffering at the edge (e.g. nginx `proxy_request_buffering off`) so the API can stream the request body.
- **CLI:** **`tbsave`** (`scripts/tbsave`, installed with the package) — thin `curl` wrapper for export. **`-s` / `--scope`** (alias **`--export-type`**) selects export scope (`complete` = `data` plus Users, Roles, API keys and Security settings; `data` = configuration plus financial; `configuration`, `financial`, or **`full`** sent to the API as an alias for `complete`; prefixes such as `conf` / `fi` / `d` are resolved on the client). **Without `-o`**, the ZIP is written to **stdout** (binary); logs go to **stderr**. **`-o PATH`** writes a file, or **`PATH/<default-filename>.zip`** when `PATH` is a directory (timestamped names match the API). **`-f`** overwrites an existing file without prompting (non-interactive runs require **`-f`** to replace a file). **`tbload`** (`scripts/tbload`) — restore wrapper; default mode **`abort`**; **`--skip-user-data`** restores a `complete` Snapshot's data but keeps this Instance's Users, Roles, API keys and Security settings. **`-i` / `--input`** accepts a **ZIP file** or an **expanded snapshot directory** (top-level `*.json` plus optional `attachments/`). The CLI only checks that **`metadata.json`** exists in a directory; manifest, SHA-256, and other validation run on the server. **Stdin accepts ZIP only** (not expanded directories). Both CLIs need `curl` and Python 3.11+ on the host (not inside the API container). On an Instance with Users, both sign in with an API key: **`--api-key SECRET`**, or **`TALLYBADGER_API_KEY`** when the flag is absent (create one under **My API keys**; `tbsave` needs `backup:export`, `tbload` `backup:import`; see [docs/authentication.md](docs/authentication.md#user-api-keys)).
- **Expanded snapshot checksums:** after editing table JSON or `attachments/*` files in an expanded directory (or adding a new `member_manifest` entry by hand), run **`mkmeta`** (`scripts/mkmeta`, stdlib-only) to refresh **`member_manifest`** SHA-256 digests in **`metadata.json`**. By default, **`mkmeta`** updates the file in place (timestamped backup of the previous file) when any digest is missing or stale; if everything already matches, it exits without writing. **`--change` / `-c`** writes only when **`--input` and `--output` differ** or at least one digest would change (useful for in-place runs that must not touch the file when digests are already current). **`-r`** keeps at most three timestamped backups after a write. **`--check`** verifies without writing. Then restore with **`tbload`** as usual.

Error responses use plain-English prefixes (integrity vs validation vs database constraint) so you can tell checksum/manifest issues apart from business-rule checks and PostgreSQL FK/unique failures.

#### Local restore drill (reviewers / operators)

Use a throwaway database (Compose default is fine). Example with API on `http://127.0.0.1:9081` (when the dev Instance has Users, export `TALLYBADGER_API_KEY` from an API key with `backup:export` / `backup:import` created under **My API keys**, or pass `--api-key` to `tbsave` / `tbload`):

1. **Seed or create data** you care about (use the UI, integration tests, or restore a snapshot).
2. **Export:** `tbsave -o /tmp/tb-snap.tar.gz` or `curl -fsS -X POST -H "Authorization: Bearer $TALLYBADGER_API_KEY" -o /tmp/tb-snap.tar.gz "http://127.0.0.1:9081/backup/export?export_type=complete"` (or copy into `examples/tallybadger-complete-*.tar.gz` for local UAT).
3. **Wipe schema (optional):** `make dbempty` recreates the DB volume and applies `sql/*.sql` only.
4. **Import:** `tbload --mode erase-reload -i /tmp/tb-snap.tar.gz` or `curl -fsS -X POST -H "Authorization: Bearer $TALLYBADGER_API_KEY" --data-binary @/tmp/tb-snap.tar.gz -H "Content-Type: application/gzip" "http://127.0.0.1:9081/backup/import?restore_mode=erase-reload"` (see format spec for legacy ZIP `Content-Type`). Invalid modes such as `erase-spice-girls-music` are rejected. Mode prefixes (`a`, `o`, `e`, `erase-`) resolve to the single matching canonical value.
5. **Sanity check:** `curl -fsS http://127.0.0.1:9081/health` and confirm accounts / journals in the UI match expectations.

**Local UAT bootstrap:** place a complete snapshot at `examples/tallybadger-complete-*.tar.gz` (gitignored; see **`examples/README.md`**), start the API, export `TALLYBADGER_API_KEY` (with `backup:import` when Users exist), then run **`make dbclean`** (runs `tbload --mode erase-reload` on the newest match).

**Foundation configuration seed:** version-controlled expanded JSON under **`data/`** (see **`data/README.md`**); gitignored archive `data/seed_data.tar.gz`, refresh with **`make -C data regen`** or **`make -C data upgrade`**.

`make backup-restore-drill-help` prints a short pointer to this section.

---

## Kubernetes

Compose is the reference for a single host (e.g. a Celeron box with 16 GB RAM). For Kubernetes: run the same API image, managed Postgres (or a StatefulSet), inject `TALLYBADGER_DATABASE_URL` via secrets, and front with an Ingress. No K8s manifests ship in-repo yet.

---

## Working style

Stakeholder steers; implementation and dependencies are handled in-repo (`pyproject.toml`, `pip install -e ".[dev]"`). When something new is needed, it gets declared in `pyproject.toml` and installed like any other Python project—no hand-wavy “install this random CPAN module” detours.
