# Authentication

People sign in with a username and password; the app then knows which **User** makes each request. Programs such as the nightly backup use an **API key** instead (below). Each User has one **Role**, a named set of **Permissions** that decides what they may do (below). Changes are attributed to the acting User and, when an API key is used, the key's name (below).

## Users

- Usernames are lowercased, 3–32 characters of `a–z`, `0–9`, `.`, `_` and `-`, unique, and cannot be renamed.
- Passwords are stored as Argon2id hashes (`argon2-cffi` defaults). A hash made with older parameters is replaced at the next sign-in. Every new password must pass the [password policy](#password-policy).
- The `system` User exists from the migration, has no password and cannot sign in.

## Sessions

`POST /auth/login` with `{"username", "password"}` sets the `tallybadger_session` cookie (`HttpOnly`, `SameSite=Strict`, `Path=/`, and `Secure` unless `TALLYBADGER_TLS=off`) and returns `{"username", "role", "permissions", "must_change_password"}`. A wrong username or password always answers 401 `Invalid username or password.`.

The cookie holds 256 random bits; the database keeps only its SHA-256 hash, with the User, creation and last-seen times, client IP and user agent. A Session ends when idle longer than `session_idle_timeout` (default 8h) or older than `session_max_lifetime` (default 7d); both are [Security settings](#security-settings) and are checked on every request, so a change applies to Sessions already signed in. The cookie's `Max-Age` is the max lifetime at sign-in. Last-seen is written at most once a minute and expired Sessions are deleted as people sign in. Sessions are never in Snapshots.

| Route | Effect |
| --- | --- |
| `POST /auth/login` | Start a Session (public) |
| `GET /auth/me` | The signed-in User, same shape as login |
| `POST /auth/logout` | End this Session |
| `POST /auth/password` | `{"current_password", "new_password"}`; ends the User's other Sessions. 422 with the first policy failure |
| `POST /auth/password-check` | `{"password"}` → `{"acceptable", "guesses_log10", "required_log10", "strength", "warning", "suggestions"}`: the policy verdict for the signed-in User and zxcvbn's feedback, for live UI hints. An optional `"username"` judges another User's temporary password with their username, skipping the history rule so it reveals nothing about their passwords; naming another User needs `users:manage` (403 `Missing permission users:manage.` otherwise) |

## Sign-in throttling

Failed sign-ins are counted in the app's memory, separately for each username (lowercased, whether or not it exists) and each client IP. After 5 failures for a username or from an IP, the next attempt must wait 1 second, and each further failure doubles the wait up to 15 minutes. There is no permanent lockout. While a wait runs, `POST /auth/login` answers 429 `Too many failed sign-ins. Try again in 4 seconds.` with a `Retry-After` header (in seconds) and does not check the password, so the answer is the same for every username. A successful sign-in clears that username's count (not the IP's); restarting the app clears all counts. Only `/auth/login` is throttled: requests with a live Session or an API key never are.

With `TALLYBADGER_TLS=proxy` the client IP is the last `X-Forwarded-For` entry, the one the trusted proxy hop appends.

Without a live Session every other route answers 401 `{"detail": "Sign in required.", "users_exist": …}`. `users_exist` lets the UI show "Run `tbad create-admin`" on a fresh Instance.

## Users admin

**Configuration → Users** lets a User with `users:manage` invite and manage other Users without the shell. It lists every User with their status (Active, Must change password, Disabled, or System user, read-only) and their Role, which can be changed in place.

| Route | Effect |
| --- | --- |
| `GET /users` | Every User (`username`, `is_system`, `is_active`, `must_change_password`, `password_changed_at`, `created_at`, `updated_at`, `role_id`, `role`), the System user first |
| `POST /users` | `{"username", "role_id"}` creates a User with that Role, a generated temporary password and `must_change_password`; 201 with the User and `temporary_password` |
| `PATCH /users/{username}` | `{"is_active": false}` disables the User and ends all their Sessions; `true` enables them again. You can't disable yourself (409 `You can't disable your own User.`). `{"role_id"}` gives them another Role and ends all their Sessions (re-assigning the same Role changes nothing) |
| `POST /users/{username}/password` | Gives the User a new generated temporary password, ends all their Sessions and requires a change at next sign-in; answers the User and `temporary_password` |

Users are never deleted, so their name stays on what they did. A disabled User can't sign in. The System user can't be edited or disabled (409 `The System user can't be edited or disabled.`). An unknown username answers 404, a taken one 409, and a bad username 422 with the reason. An unknown `role_id` answers 422 `No Role with id 7.`, and the System Role 422 `The System Role belongs to the System user and can't be assigned to bea.`. The log records each creation, disable, enable, reset and Role change with who did it, never the password.

A temporary password is 16 random uppercase letters, lowercase letters and digits from Python's `secrets` CSPRNG, with at least one of each, longer when `password_min_length` or the strength rule needs it. Only its Argon2 hash is stored, it isn't added to the password history, and only the response that creates it shows it. It works for one sign-in: that sign-in clears the hash, and the Session it opens can only choose a new password, without giving the current one.

## Route access

Each route declares exactly one requirement as a FastAPI dependency (`tallybadger.auth.access`): `public` (`/health`, `/auth/login`, the static UI), signed-in only (`/date-range/resolve`, `/auth/me`, `/auth/password`, `/auth/password-check`, `/auth/logout`, and the API docs at `/docs` and `/openapi.json`), or `needs("<resource>:<action>")` for one Permission. The scanner's `…/scan` endpoints need `scanner:use` and their resource's `create` together. `tests/test_route_requirements.py` walks every route and fails when one has no requirement, more than one, or a different Permission from the catalogue table below.

A signed-in User or API key without the route's Permission gets 403 `{"detail": "Missing permission journal-entries:delete."}`; the UI shows that message.

The UI reads `permissions` from `/auth/me` (`useCan` in `frontend/src/auth/permissions.ts`) and shows only what the User may do; the server still checks every request, so a page opened before a Role change still shows the 403 message. A tab shows with its resource's `read`: Settlements with `settlements:create`, CSV import with `import-batches:read` or `imports:execute`, and Configuration with any of `ledger-settings:read`, `backup:export`, `backup:import`, `users:manage`, `roles:manage` or `security-settings:read`. A tab the User can't see opens their first visible one instead. Inside a tab, create, edit (`update`) and delete controls and their keyboard shortcuts show only with that action; without `update`, rows offer View where the page has one. Configuration shows Users with `users:manage`, Roles with `roles:manage`, API keys with `users:manage` and `api-keys:create`, Security settings with `security-settings:read` (read-only without `security-settings:update`), ledger settings with `ledger-settings:read` (Save needs `update`), Download backup with `backup:export` and Restore from backup with `backup:import`. So a Viewer sees every readable tab with no write controls, and a Bookkeeper sees no Users, Roles, Security settings Save or Snapshot restore.

A User whose password was reset (`must_change_password`) may only use `/auth/me`, `/auth/password`, `/auth/password-check` and `/auth/logout`; other routes answer 403 until they choose a new password. The same holds for their API keys, which can reach none of those routes; the System API key is exempt.

## Roles and Permissions

A Permission is `<resource>:<action>`. The catalogue is fixed in code (`tallybadger.auth.permissions`) and listed at `GET /permissions` (`[{"name", "resource", "action"}]`, `roles:manage`):

| Resource | Actions | Notes |
| --- | --- | --- |
| `accounts` | read, create, update | includes account ledger lines |
| `parties` | read, create, update | includes subtype suggestions |
| `journal-entries` | read, create, update, delete | settlement preview = read; deleting a review message = update |
| `attachments` | read, create, delete | journal entry attachments |
| `accrual-plans` | read, create, update, delete | preview = create |
| `obligations` | read, update | status changes |
| `settlements` | create | |
| `cheques` | read, create, update | series and series preview = create; filter options = read |
| `imports` | execute | CSV execute |
| `import-batches` | read, delete | delete = unload |
| `import-templates` | read, create, update, delete | |
| `cel-rule-sets` | read, create, update, delete | CEL evaluate = read |
| `filter-presets` | read, create, update, delete | journal entry and cheque register presets |
| `ledger-settings` | read, update | `GET /ledger-settings` also accepts `accounts:read`, so a phone key can read the upload limit |
| `reports` | read | all reports and exports |
| `scanner` | use | flatbed, and the `…/scan` endpoints with their resource's create |
| `captures` | create, read, review | `create`: `POST /captures` and `GET /captures/status` (phone upload and status lookup; status shows only Captures uploaded with the caller's own keys); `read` and `review`: Capture review (later tickets). Administrator and Bookkeeper hold all three, Viewer `captures:read` |
| `loans` | read, manage | `read`: `GET /loans`, `GET /loans/{id}` (#380) and `GET /loans/{id}/schedule`, also as CSV with `?format=csv` (#384); `manage`: every Loan write: `POST /loans` and `POST /loans/preview` (#380), `POST /loans/{id}/interest-charges` (#382), `POST /loans/{id}/reconciliations` and `DELETE /loans/{id}/reconciliations/{reconciliation_id}` (#383), `PATCH /loans/{id}`, `POST /loans/{id}/changes` and `DELETE /loans/{id}/changes/{change_id}` (#385), `POST /loans/{id}/renew` (#387), `POST /loans/{id}/payout` (#388), `POST /loans/{id}/warnings/{key}/acknowledge` (#386). Administrator and Bookkeeper hold both, Viewer `loans:read` |
| `backup` | export, import | |
| `users` | manage | Users and password resets |
| `roles` | manage | Roles and the catalogue |
| `api-keys` | create | your own keys; everyone's also needs `users:manage` |
| `security-settings` | read, update | |

Each User has exactly one Role. Four are built in, seeded by migration `038_roles_and_permissions`, and can't be edited or deleted (409 `Built-in Role 'Viewer' can't be edited or deleted.`):

| Role | Permissions |
| --- | --- |
| Administrator | all |
| Bookkeeper | all except `users:manage`, `roles:manage`, `security-settings:update` and `backup:import` |
| Viewer | every `:read` |
| System | `backup:export` only; held by the System user, and assignable to nobody else (also enforced by a database trigger) |

Users who existed before Roles became Administrators; `tbad create-admin` and the dev `dev` User are Administrators too. A Role's Permissions are read on every request, so editing a Role applies to its Users at once, and an API key can use only Permissions that both it and its User's Role carry.

**Configuration → Roles** lists every Role with its Permissions and Users. Built-in Roles open read-only; custom Roles are created and edited by ticking Permissions from the full list, and deleted when no User holds them.

| Route (all `roles:manage`) | Effect |
| --- | --- |
| `GET /roles` | Every Role (`id`, `name`, `is_builtin`, `permissions` in catalogue order, `users`, `created_at`, `updated_at`), built-in first |
| `POST /roles` | `{"name", "permissions"}` creates a custom Role; 201 |
| `PATCH /roles/{id}` | `{"name"?, "permissions"?}` renames it and/or replaces its Permissions |
| `DELETE /roles/{id}` | Deletes it; 204. While Users hold it, 409 `Role Accountant is still assigned to Users bea, cara.` |

A Role name is 1–64 characters and unique (409 `Role 'Viewer' already exists.`); an unknown Permission answers 422 `Unknown permission accounts:fly.`. The log records each Role created, updated and deleted, and each User's Role change, with who did it.

## Password policy

`tallybadger.auth.policy` applies three rules in order and reports the first failure, on every password write: changing your own, `create-admin` and the installer prompt. Generated temporary passwords are checked against it too.

1. **Length**: at least `password_min_length` characters (and never more than 1,024): `Password must be at least 12 characters (got 9).`
2. **History**: not among the User's last `password_history` passwords, counting the current one (0 turns it off): `Password was used recently: choose one not among your last 3.` `user_password_history` keeps that many hashes per User.
3. **Strength**: the Python `zxcvbn` port, server-side only, on at most the first 100 characters, with the username, the Instance name and `tallybadger` as user inputs. It passes when `guesses` ≥ the attacker's rate × `password_crack_time` in seconds: `An identity thief might crack that password in 2.5 years. We need 3 years.`

| Attacker (case-insensitive) | Guesses per second |
| --- | --- |
| `script-kiddie` | 100 |
| `identity-thief` | 10,000 |
| `crime-ring` | 1,000,000 |
| `government` | 1,000,000,000 |

The defaults, `identity-thief` × `3y`, need 9.47×10¹¹ guesses. The UI calls `/auth/password-check` as each new password is typed and shows whether it is acceptable, its `strength` (that crack-time sentence, for acceptable passwords too), and zxcvbn's warning and suggestions.

## Security settings

A single `security_settings` row, shown under **Configuration → Security settings** and served at `GET`/`PATCH /security-settings` (`security-settings:read` to read, `security-settings:update` to change). `PATCH` takes any subset of the fields; an invalid value answers 422 and changes nothing.

| Setting | Default | Allowed |
| --- | --- | --- |
| `password_min_length` | 12 | 8–128 |
| `password_history` | 3 | 0–24 |
| `password_attacker` | `identity-thief` | an attacker above |
| `password_crack_time` | `3y` | a duration |
| `session_idle_timeout` | `8h` | 5m–30d |
| `session_max_lifetime` | `7d` | ≥ the idle timeout, ≤ 365d |

A duration is a whole number above 0 followed by `s`, `m`, `h`, `d` or `y`; a year is 365.24219 days. Responses also carry `password_required_log10`, the log₁₀ of the guesses the strength rule needs, and the [audit fields](#audit-attribution) naming who last changed the settings.

## API keys

A program sends `Authorization: Bearer <secret>`. The secret is `tb_<key id>_<random>`: 16 hex digits naming the key, then 43 base64url characters (32 random bytes). The database keeps only the SHA-256 of the whole secret, looked up by key id and compared in constant time, with the owning User, a name, its Permissions, and `expires_at`, `last_used_at` (written at most once a minute) and `revoked_at`. User API key rows (hashes only, never secrets) are included in `complete` Snapshots; System API keys are never in Snapshots.

- An unknown, malformed, revoked or expired key, or one whose User is inactive, answers 401 `{"detail": "Invalid API key: unknown, revoked or expired."}`.
- A Bearer request never reads or sets the Session cookie, never creates a Session and skips the cross-site check below. API keys cannot sign in at `/auth/login`.
- A key may call only routes that name a Permission, and only when both the key and its User's Role carry it (otherwise 403 `Missing permission <name>.`). Signed-in-only routes such as `/auth/me` answer 403 `API key refused: <method> <path> needs a signed-in User.`.

### User API keys

A User with `api-keys:create` opens **My API keys** in the header's user menu to create keys for their own programs (the Android companion app, scripts). They pick a name (unique among their live keys), an optional expiry and Permissions from those their Role grants. The dialog's **Phone (Companion app)** button selects `captures:create`, `accounts:read` and `parties:read`, and a key with `captures:create` shows a pairing QR (`{v: 2, url, key, sha256}`, where `sha256` is the SHA-256 of the certificate's public key, so a renewal that keeps the key doesn't force re-pairing) beside its secret. The secret and QR are shown once, on creation, and can't be retrieved afterwards. The list shows each key's Permissions, created, last-used and expiry dates and status; **Revoke** stops a key at once and keeps its row. Administrators (`users:manage`) see and revoke every User's keys under **Configuration → API keys**, where the System API key is listed read-only.

An API key acts for its User with **key Permissions ∩ the User's current Role**, worked out on every request: removing a Permission from the Role limits the key at once, and disabling the User blocks all their keys at once.

| Route (all `api-keys:create`) | Effect |
| --- | --- |
| `POST /api-keys` | `{"name", "permissions", "expires_at"?}` creates a key for you; 201 with `secret` this once and `public_key_sha256` (lowercase hex SHA-256 of the public key (SubjectPublicKeyInfo) of the certificate the app serves, `null` when it serves none, as behind `TALLYBADGER_TLS=proxy`). 422 for a bad name, no Permissions, a Permission your Role lacks or a past expiry; 409 `You already have an API key named 'phone'.` |
| `GET /api-keys` | Your keys (`id`, `name`, `username`, `permissions`, `is_system`, `created_at`, `last_used_at`, `expires_at`, `revoked_at` and the [audit fields](#audit-attribution)), never a secret. Needs `api-keys:create`. `?all=true` lists every User's and needs `users:manage` instead |
| `DELETE /api-keys/{id}` | Revokes your key (`api-keys:create`), or anyone's with `users:manage` alone (otherwise 403); 204, and revoking again changes nothing. The System API key answers 409 |

Creating and revoking a key are logged with its name, its User and who acted, never the secret.

`tbsave` and `tbload` send `Authorization: Bearer` with `--api-key SECRET`, or `TALLYBADGER_API_KEY` when the flag is absent; curl reads the header from a private temp file, so the secret never shows in the process list. A key for `tbsave` needs `backup:export`; one for `tbload` needs `backup:import`.

### The System API key

The `backup` service exports Snapshots as the `system` User with the System API key, which carries `backup:export` only and is further limited by the System Role, so it can call only `POST /backup/export`. Its secret is `TALLYBADGER_SERVICE_API_KEY` in the Instance `.env` ([ADR-0005](adr/0005-system-api-key-lives-in-env.md)); `tbad` creates one when `.env` lacks it (`tbad install`, `tbad up`, `tbad upgrade`, and the transitional `tallybadger.sh` that finishes upgrading an Instance installed before #322) and passes it to `app` and `backup`. At startup the app makes that secret the one live System API key and revokes any other. Without it, the backup service reports `no service API key` and the app logs a warning.

`tbad rotate-service-key` writes a new secret and recreates `app` and `backup`; the old secret stops working at once.

## Audit attribution

Every audited record (journal entries with their lines, attachments, cheques, accrual plans and obligations, settlement allocations, import batches, accounts, parties and their match patterns, import templates, CEL rule sets, ledger settings, register filter presets, Users, Roles, API keys and the Security settings) carries six fields, returned by the API on each such record ([ADR-0003](adr/0003-audit-fields-store-usernames.md)):

| Field | Holds |
| --- | --- |
| `created_by`, `updated_by` | the acting User's username, as text (no foreign key) |
| `created_via`, `updated_via` | the API key's name when the request used one; `null` for a Session |
| `created_at`, `updated_at` | when; `null` on rows from before this was recorded on tables that had no timestamps |

The request boundary works out the actor once (the signed-in User, or the API key's User and key name) and hands it to the domain services, which name it on their database connection; triggers stamp the fields, so every write path is covered. Writes made outside a request (startup, the nightly backup, migrations) are attributed to `system`, as are all rows that existed before this shipped. Recording an API key's `last_used_at` or a sign-in's password rehash does not count as an update. A Snapshot import keeps the archive's audit values unchanged. The UI shows `Created by X[ via K] on D · Updated by …` in the journal entry dialog, the attachments dialog and the cheque, account and party edit forms.

## Cross-site requests

Cookie-authenticated `POST`, `PUT`, `PATCH` and `DELETE` requests must send an `Origin` (or, failing that, `Referer`) whose host matches the request's `Host`, or a configured CORS origin; otherwise 403. Deployed Instances allow no CORS origins by default. With `TALLYBADGER_TLS=off` (dev) the Vite dev-server origins on loopback are allowed.

## Operators

| Command | Effect |
| --- | --- |
| `tbad create-admin [--username NAME]` | Create a User; the password is asked twice (hidden on a terminal, two lines on stdin otherwise) |
| `tbad reset-password <username>` | Print a generated temporary password for the User, end their Sessions and require a new password at sign-in |
| `tbad status` | Includes `Users: yes`/`no` |
| `tbad rotate-service-key` | Replace the System API key and recreate `app` and `backup` |

The installer creates the first admin unless run with `--yes`. `tbad upgrade` reminds you to run `tbad create-admin` when no User exists; the transitional `tallybadger.sh` offers to run it when it finishes upgrading an Instance installed before #322. Dev `tbad up` makes sure a `dev` User exists and writes its password to `local/dev-credentials`; when the database has lost `dev` (for example after a reset), it re-creates the User and refreshes the file.

The image command behind these is `tallybadger-admin`.
