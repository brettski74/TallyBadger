# Authentication

People sign in with a username and password; the app then knows which **User** makes each request. Programs such as the nightly backup use an **API key** instead (below). Roles, User API keys and audit attribution build on this later (spec [#322](https://github.com/brettski74/TallyBadger/issues/322)); for now every signed-in User can do everything.

## Users

- Usernames are lowercased, 3–32 characters of `a–z`, `0–9`, `.`, `_` and `-`, unique, and cannot be renamed.
- Passwords are 12–1024 characters and are stored as Argon2id hashes (`argon2-cffi` defaults). A hash made with older parameters is replaced at the next sign-in.
- The `system` User exists from the migration, has no password and cannot sign in.

## Sessions

`POST /auth/login` with `{"username", "password"}` sets the `tallybadger_session` cookie (`HttpOnly`, `SameSite=Strict`, `Path=/`, and `Secure` unless `TALLYBADGER_TLS=off`) and returns `{"username", "role", "permissions", "must_change_password"}`. A wrong username or password always answers 401 `Invalid username or password.`.

The cookie holds 256 random bits; the database keeps only its SHA-256 hash, with the User, creation and last-seen times, client IP and user agent. A Session ends after 8 hours idle or 7 days in all. Last-seen is written at most once a minute and expired Sessions are deleted as people sign in. Sessions are never in Snapshots.

| Route | Effect |
| --- | --- |
| `POST /auth/login` | Start a Session (public) |
| `GET /auth/me` | The signed-in User, same shape as login |
| `POST /auth/logout` | End this Session |
| `POST /auth/password` | `{"current_password", "new_password"}`; ends the User's other Sessions |

## Sign-in throttling

Failed sign-ins are counted in the app's memory, separately for each username (lowercased, whether or not it exists) and each client IP. After 5 failures for a username or from an IP, the next attempt must wait 1 second, and each further failure doubles the wait up to 15 minutes. There is no permanent lockout. While a wait runs, `POST /auth/login` answers 429 `Too many failed sign-ins. Try again in 4 seconds.` with a `Retry-After` header (in seconds) and does not check the password, so the answer is the same for every username. A successful sign-in clears that username's count (not the IP's); restarting the app clears all counts. Only `/auth/login` is throttled: requests with a live Session or an API key never are.

With `TALLYBADGER_TLS=proxy` the client IP is the last `X-Forwarded-For` entry, the one the trusted proxy hop appends.

Without a live Session every other route answers 401 `{"detail": "Sign in required.", "users_exist": …}`. `users_exist` lets the UI show "Run `tbad create-admin`" on a fresh Instance.

## Users admin

**Configuration → Users** lets any signed-in User invite and manage other Users without the shell (Roles will put it behind `users:manage`). It lists every User with their status: Active, Must change password, Disabled, or System user (read-only).

| Route | Effect |
| --- | --- |
| `GET /users` | Every User (`username`, `is_system`, `is_active`, `must_change_password`, `password_changed_at`, `created_at`, `updated_at`), the System user first |
| `POST /users` | `{"username", "password"}` creates a User with that temporary password and `must_change_password`; 201 |
| `PATCH /users/{username}` | `{"is_active": false}` disables the User and ends all their Sessions; `true` enables them again. You can't disable yourself (409) |
| `POST /users/{username}/password` | `{"password"}` sets a new temporary password, ends all the User's Sessions and requires a change at next sign-in |

Users are never deleted, so their name stays on what they did. A disabled User can't sign in. The System user can't be edited or disabled (409 `The System user can't be edited or disabled.`). An unknown username answers 404, a taken one 409, and a bad username or password 422 with the reason. The log records each creation, disable, enable and reset with who did it, never the password.

## Route access

Each route declares exactly one requirement as a FastAPI dependency (`tallybadger.auth.access`): `public` (`/health`, `/auth/login`, the static UI), `signed_in`, or `backup_export` (`POST /backup/export`: a signed-in User or an API key with `backup:export`). `tests/test_route_requirements.py` walks every route and fails when one has none, or more than one.

A User whose password was reset (`must_change_password`) may only use `/auth/me`, `/auth/password` and `/auth/logout`; other routes answer 403 until they choose a new password.

## API keys

A program sends `Authorization: Bearer <secret>`. The secret is `tb_<key id>_<random>`: 16 hex digits naming the key, then 43 base64url characters (32 random bytes). The database keeps only the SHA-256 of the whole secret, looked up by key id and compared in constant time, with the owning User, a name, its Permissions, and `expires_at`, `last_used_at` (written at most once a minute) and `revoked_at`. API keys are never in Snapshots.

- An unknown, malformed, revoked or expired key, or one whose User is inactive, answers 401 `{"detail": "Invalid API key: unknown, revoked or expired."}`.
- A Bearer request never reads or sets the Session cookie, never creates a Session and skips the cross-site check below. API keys cannot sign in at `/auth/login`.
- A key may call only routes whose requirement names a Permission it carries; every other route answers 403 `API key refused: <method> <path> needs a signed-in User.`. Until Roles arrive (#331) the only such route is `POST /backup/export` (`backup:export`).

### The System API key

The `backup` service exports Snapshots as the `system` User with the System API key, which carries `backup:export` only. Its secret is `TALLYBADGER_SERVICE_API_KEY` in the Instance `.env` ([ADR-0005](adr/0005-system-api-key-lives-in-env.md)); `tbad` creates one when `.env` lacks it (`tbad install`, `tbad up`, `tbad upgrade`, and the transitional `tallybadger.sh` that finishes upgrading an Instance installed before #322) and passes it to `app` and `backup`. At startup the app makes that secret the one live System API key and revokes any other. Without it, the backup service reports `no service API key` and the app logs a warning.

`tbad rotate-service-key` writes a new secret and recreates `app` and `backup`; the old secret stops working at once.

## Cross-site requests

Cookie-authenticated `POST`, `PUT`, `PATCH` and `DELETE` requests must send an `Origin` (or, failing that, `Referer`) whose host matches the request's `Host`, or a configured CORS origin; otherwise 403. Deployed Instances allow no CORS origins by default. With `TALLYBADGER_TLS=off` (dev) the Vite dev-server origins on loopback are allowed.

## Operators

| Command | Effect |
| --- | --- |
| `tbad create-admin [--username NAME]` | Create a User; the password is asked twice (hidden on a terminal, two lines on stdin otherwise) |
| `tbad reset-password <username>` | Set a temporary password, end the User's Sessions and require a new password at sign-in |
| `tbad status` | Includes `Users: yes`/`no` |
| `tbad rotate-service-key` | Replace the System API key and recreate `app` and `backup` |

The installer creates the first admin unless run with `--yes`. `tbad upgrade` reminds you to run `tbad create-admin` when no User exists; the transitional `tallybadger.sh` offers to run it when it finishes upgrading an Instance installed before #322. Dev `tbad up` creates a `dev` User once and writes its password to `local/dev-credentials`.

The image command behind these is `tallybadger-admin`.
