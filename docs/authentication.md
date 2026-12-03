# Authentication

People sign in with a username and password; the app then knows which **User** makes each request. Roles, API keys and audit attribution build on this later (spec [#322](https://github.com/brettski74/TallyBadger/issues/322)); for now every signed-in User can do everything.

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

## Route access

Each route declares exactly one requirement as a FastAPI dependency (`tallybadger.auth.access`): `public` (`/health`, `/auth/login`, the static UI) or `signed_in`. `tests/test_route_requirements.py` walks every route and fails when one has none, or more than one.

A User whose password was reset (`must_change_password`) may only use `/auth/me`, `/auth/password` and `/auth/logout`; other routes answer 403 until they choose a new password.

## Cross-site requests

Cookie-authenticated `POST`, `PUT`, `PATCH` and `DELETE` requests must send an `Origin` (or, failing that, `Referer`) whose host matches the request's `Host`, or a configured CORS origin; otherwise 403. Deployed Instances allow no CORS origins by default. With `TALLYBADGER_TLS=off` (dev) the Vite dev-server origins on loopback are allowed.

## Operators

| Command | Effect |
| --- | --- |
| `tbad create-admin [--username NAME]` | Create a User; the password is asked twice (hidden on a terminal, two lines on stdin otherwise) |
| `tbad reset-password <username>` | Set a temporary password, end the User's Sessions and require a new password at sign-in |
| `tbad status` | Includes `Users: yes`/`no` |

The installer creates the first admin unless run with `--yes`. `tbad upgrade` reminds you to run `tbad create-admin` when no User exists. Dev `tbad up` creates a `dev` User once and writes its password to `local/dev-credentials`.

The image command behind these is `tallybadger-admin`.
