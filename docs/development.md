# Development environment

How to set up, run, check and operate NEXORA IT locally, with the detailed behaviour of the API.

## Verified versions

Checked together on Windows 11 x64. Other operating systems are untested.

| Tool or package | Version |
|---|---|
| Python | 3.14.1 |
| Node.js / npm | 24.11.0 / 11.6.1 |
| PostgreSQL | 18.7 |
| pip (in the virtual environment) | 26.3 |
| FastAPI / Uvicorn / Pydantic / pydantic-settings | 0.165.0 / 0.54.0 / 2.14.4 / 2.16.3 |
| SQLAlchemy / Alembic / psycopg (binary) | 2.1.9 / 1.20.1 / 3.3.9 |
| argon2-cffi | 25.1.0 |
| pytest / HTTPX | 9.2.0 / 0.28.1 |
| React | 19.3.1 |
| Vite / Tailwind CSS | 8.4.0 / 4.3.5 |
| TypeScript | 6.0.3 |
| ESLint / typescript-eslint | 10.15.0 / 8.74.0 |
| Playwright (Chromium) | 1.65.1 |
| React Router | 8.5.3 |
| Vitest | 5.1.2 |
| axe for Playwright (`@axe-core/playwright`) | 4.14.1 |

HTTPX is held below 0.29 to stay inside Starlette's declared range. pytest therefore shows a Starlette deprecation warning about `httpx`; this is known and accepted for now.

TypeScript is held at 6.0.3 because `typescript-eslint` 8.74.0 requires a version below 6.1.0. Installing it with TypeScript 7.0.2 fails with `ERESOLVE`.

## Setup

Commands are for PowerShell, starting at the repository root.

```powershell
# Backend
cd backend
python -m venv .venv
.venv\Scripts\python -m pip install --only-binary=:all: pip==26.3
.venv\Scripts\python -m pip install --only-binary=:all: -r requirements.lock

# Frontend
cd ..\frontend
npm ci

# End-to-end tests
cd ..\tests
npm ci
npx playwright install chromium
```

`playwright install` can remove browser builds it no longer recognises from the shared per-user cache. If other projects on the computer use Playwright, set `$env:PLAYWRIGHT_SKIP_BROWSER_GC = "1"` first.

## Checks

```powershell
# Backend (from backend/)
.venv\Scripts\python -m pip check
.venv\Scripts\python scripts\check_imports.py
.venv\Scripts\python -m pytest -v

# Frontend (from frontend/)
npm run typecheck
npm run lint
npm run test
npm run build

# Browser tests (from tests/); starts and stops both servers itself, no database
npm run typecheck
npm run test:e2e
```

Vitest 5.1.2 needs a working directory with an upper-case drive letter. Started from `d:\...` it loads itself twice and stops with `Cannot read properties of undefined (reading 'config')`; this was reproduced from a process started in a lower-case path, as some editors and tools do. This invocation works either way (PowerShell, with your own path after `D:\`):

```powershell
Set-Location D:\path\to\NEXORA-IT\frontend
npm run test
```

In `cmd.exe` use `cd /d D:\path\to\NEXORA-IT\frontend` first.

`npm run test:e2e` runs `tests/run.mjs`, which gives the API its own temporary audit folder and removes it afterwards, also when tests fail. The configuration refuses a run folder that holds anything unexpected, including links. It refuses to start if port 8000 or 5173 is in use, and fails if the project's `backend/logs/audit` changed during the run. Running `playwright test` directly is refused. A launcher that is killed outright leaves a `nexora-test-run-e2e-*` folder in the temporary directory; delete it by hand.

## Web client

Sign-in and password change, dashboard, tickets and user administration, on the routes and shared components. No chart, icon or font package is used.

- `src/api/`: types written by hand, one description per operation, and the only function that sends requests (same origin, 15-second limit, no retries). Success is only the documented status; the session answer is also checked field by field. Every other answer a screen reads is checked for its values and nullability (`validate.ts`).
- `src/session/`: the session, in memory only. Whenever it is in doubt who is signed in, or whether anyone is (a tab is shown again, another tab reports a change, a refused token, a sign-in, sign-out or password change), the session is fenced: the page is hidden but kept, no request of the user starts, nobody can be signed in, and answers still on their way are dropped. A failed check keeps it fenced until a retry succeeds.
- Every request made under a session carries `X-Session-Ref`, reads included; an operation is bound unless marked `unbound` (health, sign-in, `/auth/me`). The reference is checked in the session answer, kept in memory only and never given to screens. On `409 SESSION_MISMATCH` the session is fenced and checked with `/auth/me`; the request is not sent again. Another account or role starts with fresh pages and no notices. The same account with a new session keeps the page and unsent text, and `epoch` in the session state moves on: a screen must discard what it read under an earlier epoch.
- `src/data/`: screens read through `useResource` and change through `useAction`. Data belongs to one `epoch`: under a later one it is thrown away and read again only when the user chooses "Load again".
- `src/pages/`: one file per screen. Which actions are offered is in `src/lib/workflow.ts`; the API decides what is allowed.
- No change is ever sent a second time by itself. After the API's CSRF refusal (403) the session is checked and the user has to ask again, also when the account is the same.
- A change without an answer is reported as possibly saved, and after an unclear sign-in, sign-out or password change the session is checked before anything else. That check says who is signed in at that moment, not what became of the request; screens must not word it as done or not done.
- Because answers are dropped at every check, switching away and back while a request is running discards its answer.
- Tabs tell each other about sign-in, sign-out and password changes, and a tab asks who is signed in when it becomes visible. That request counts as activity, so it extends the idle time of a live session.
- **Limit:** what is already on screen stays until the tab makes a request, is told of a change or is shown again.
- After signing in, a visitor is returned only to a known page written exactly, with plain filters.
- Dialogs close while fenced. Anything else drawn outside the page's own frame must do the same.
- The development server also serves <http://localhost:5173/gallery.html> with every shared component. It is not part of the production build.
- `tests/e2e/ui/` answers `/api` itself, so those tests need no database. One test compares the frontend's list of operations and answer fields with the API's OpenAPI document; request bodies are not described there and are not compared. These tests are left out of a run with data.
- Keyboard, zoom, axe and motion checks are scripted. No screen-reader check has been made.
- **Motion** (`index.css`): content enters by movement, never by fading; nothing that holds data has an exit animation, and transitions are off behind a fence, so a session change hides at once. Only a dialog the user dismisses moves out. Reduced motion turns it all off, and the sign-in background has a pause button.

## Database roles and databases

Once, on a new PostgreSQL 18 server that has none of these names. Check first, and if this is interrupted, inspect what exists before doing anything else. Run in `psql` as the superuser; `\password` asks for each password without showing or storing it. Use a different password for each role.

```sql
CREATE ROLE nexora_owner      LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE nexora_app        LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE nexora_test_owner LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE nexora_test_app   LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
\password nexora_owner
\password nexora_app
\password nexora_test_owner
\password nexora_test_app

CREATE DATABASE nexora_dev  OWNER nexora_owner      ENCODING 'UTF8' TEMPLATE template0;
CREATE DATABASE nexora_test OWNER nexora_test_owner ENCODING 'UTF8' TEMPLATE template0;
CREATE DATABASE nexora_e2e  OWNER nexora_test_owner ENCODING 'UTF8' TEMPLATE template0;
REVOKE CONNECT, TEMPORARY ON DATABASE nexora_dev, nexora_test, nexora_e2e FROM PUBLIC;
GRANT CONNECT ON DATABASE nexora_dev TO nexora_owner, nexora_app;
GRANT CONNECT ON DATABASE nexora_test, nexora_e2e TO nexora_test_owner, nexora_test_app;

\connect nexora_dev
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO nexora_owner;
GRANT USAGE ON SCHEMA public TO nexora_app;

\connect nexora_test
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO nexora_test_owner;
GRANT USAGE ON SCHEMA public TO nexora_test_app;

\connect nexora_e2e
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO nexora_test_owner;
GRANT USAGE ON SCHEMA public TO nexora_test_app;
```

Table privileges are granted by the migrations. The server should listen on `localhost` only.

## Running locally

**In VS Code:** open the repository folder, then Terminal → Run Task → **NEXORA: Start both**. The API's terminal asks for the `nexora_app` database password (hidden; nothing is stored). Open <http://localhost:5173> and sign in with a demo account.

**In two terminals**, which is the same thing:

```powershell
# Terminal 1, from backend/. One process only: rate limits are held in memory
.venv\Scripts\python scripts\run_dev_api.py

# Terminal 2, from frontend/ (path with an upper-case drive letter)
npm run dev
```

**To stop:** press Ctrl+C in each terminal (in VS Code, or "Terminal: Kill" on each task terminal). Stop both before running browser tests, which refuse to start while port 8000 or 5173 is in use.

`run_dev_api.py` serves `nexora_dev` only. For other settings, set them as under Settings and run `.venv\Scripts\python -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --no-proxy-headers`. The database is checked when first used, so apply the migrations first, and a wrong password shows only then. The development server forwards `/api` to the API, so the browser sees one origin. `GET /api/v1/health` needs no sign-in, does not touch the database and returns only `{"status":"ok"}`. `/docs`, `/redoc` and `/openapi.json` are served in `development` and `test` only.

## Database smoke test

Needs the local PostgreSQL databases and roles. It runs a read-only `SELECT 1` against the two test databases as `nexora_test_app` and asks for that role's password at a hidden prompt. Run it in your own terminal, from `backend/`:

```powershell
.venv\Scripts\python scripts\db_smoke.py
```

The result is also written to `backend/db-smoke.log`, which Git ignores and which holds no password.

## Dependencies

- Python: direct pins are in `requirements.txt` and `requirements-dev.txt`; the full set is in `requirements.lock`. The lock was produced on Windows and has no file hashes.
- Node: `frontend/` and `tests/` each have their own `package-lock.json`.

## Settings

The application reads environment variables, and outside production also a `.env` file in the repository root. See `.env.example`. Startup fails if a required setting is missing or invalid, and error messages do not repeat values.

| Setting | Rule |
|---|---|
| `APP_ENV` | Required in the real environment (never only in `.env`): `development`, `test` or `production` |
| `DATABASE_URL` | Required, `postgresql+psycopg://`, low-privilege role |
| `ALLOWED_ORIGIN` | Required, exactly one origin; `https` in production |
| `TRUSTED_PROXIES` | Optional list of IPs or networks; empty by default |
| `MIGRATION_DATABASE_URL` | Read by the migration tool only |
| `AUDIT_LOG_DIR` | Optional absolute path for the audit log; default `backend/logs/audit` |
| `DEMO_MODE` | Turns off account and password changes; required in `production`, refused in `development` |
| `CLIENT_IP_HEADER`, `CLIENT_IP_DIAGNOSTICS` | For a hosted copy behind a proxy; see [deployment](deployment.md) |
| `WEB_DIST_DIR` | Optional absolute path of the built web client, which the API then serves |
| `RATE_LIMIT_*` | Accepted only when `APP_ENV` is `test` |

`ALLOWED_ORIGIN` is not a CORS setting: the frontend and API share one origin and CORS stays disabled. For local development open the site as `http://localhost:5173`, not `127.0.0.1`.

## Database migrations

Tables are `users`, `sessions`, `tickets` and `ticket_events`, in three revisions under `backend/migrations`. Every run first checks `APP_ENV`, the database name and the role against an exact list, and downgrades are allowed only in `test`. Offline SQL generation is disabled because it cannot be checked.

```powershell
# from backend/, with APP_ENV set in the shell and MIGRATION_DATABASE_URL available
.venv\Scripts\python -m alembic current
.venv\Scripts\python -m alembic upgrade head
```

Prepare the development and end-to-end databases with the script below, not with `alembic` by hand.

## Preparing the development and end-to-end databases

`scripts/prepare_database.py` checks `nexora_dev` or `nexora_e2e` and, only with `--apply`, runs the migrations. Without it the session is read-only. It asks for the owner and application role passwords at hidden prompts.

```powershell
# from backend/
$env:APP_ENV = 'test';        .venv\Scripts\python scripts\prepare_database.py e2e          # check only
$env:APP_ENV = 'test';        .venv\Scripts\python scripts\prepare_database.py e2e --apply
$env:APP_ENV = 'development'; .venv\Scripts\python scripts\prepare_database.py dev          # then --apply
```

It accepts only two states: an untouched database, which `--apply` migrates, and one fully at the head revision, which is verified. It stops, changing nothing, on a partly migrated database, on other schemas or objects, other grants or role attributes, an unknown revision, tables that differ from the models, or if the application role cannot sign in with the right identity. The application role is checked before anything is migrated. `--apply` takes a lock, checks again, migrates in one transaction and verifies the grants and the application role. It never downgrades, drops or empties, and does not accept `nexora_test`. Results are appended to `backend/db-preparation-<database>.log` (ignored by Git, no passwords). If it reports "applied but not verified", do not use that database. A new migration must be added to `tooling/preparation.py` before the script will run.

## Demo data

```powershell
# from backend/, with the API stopped
$env:APP_ENV = 'development'; .venv\Scripts\python -m app.seed dev
```

Creates one administrator, two active and one deactivated IT support, three employees (all `@example.com`) and 24 invented tickets, only into an empty, prepared `nexora_dev` or `nexora_e2e`. It asks for the database password, a new administrator password and one password shared by the other demo accounts (local synthetic use only).

- All or nothing: one transaction; the API's own services do the work, so history and versions are real. No session is left.
- Run again, it reports "already seeded" and changes nothing, as long as the seven accounts are exactly as seeded and the 24 tickets exist; tickets added since are fine. Any other data is refused. There is no reset.
- Audit records are written after the commit. Exit codes: 1 refused, failed or interrupted with nothing committed; 3 the data **is committed**, but audit records may be missing or the command was cut short; 4 the commit was not confirmed.

### How far did a seed get?

This applies to `app.seed` and to `scripts\run_e2e.py`. A failure or Ctrl+C is reported by how far the one commit got: nothing committed (1), committed (3) or not confirmed (4). Neither command retries by itself.

After exit code 4, or if the command ended without saying (the window was closed, the process was killed, or Ctrl+C was pressed again while it was reporting), **do not run it again**. Look first, with the read-only check for that database (`prepare_database.py dev` or `e2e`, without `--apply`):

- `users 7` and `tickets 24`: the demo data was committed. Its audit records may be missing.
- every count 0: nothing was committed at the time of the check. Decide before running anything again.
- anything else, or the check refuses: stop.

## Browser tests with data

```powershell
# from backend/. nexora_e2e must be prepared; ports 8000 and 5173 free
$env:APP_ENV = 'test'; .venv\Scripts\python scripts\run_e2e.py
```

Seeds `nexora_e2e` with random account passwords that are never shown, runs all browser tests, and leaves the data there. A database that holds data is refused. **There is no reset**, so a database takes one such run. If anything fails or interrupts the run after the seed has committed, the message says that `nexora_e2e` has changed (exit code 3; 4 means the commit was not confirmed, and the tests are not run; see [How far did a seed get?](#how-far-did-a-seed-get)). If the seed's audit records cannot be written, or its temporary audit folder cannot be removed, the tests are not run. One run at a time. Traces, videos and screenshots are off. While it runs, the application role password and the test account passwords are in the environment of its child processes, readable by other programs of the same Windows user.

## Tooling tests

```powershell
# from backend/; no passwords, about 17 minutes
.venv\Scripts\python scripts\disposable_tooling_test.py
```

Runs `backend/tooling_tests` on a throwaway PostgreSQL server that it creates and deletes; the installed server is not used. Needs the PostgreSQL programs (`PG_BIN` if not in the default folder), Node, the Playwright browser and free ports 8000 and 5173. The result is written to `backend/tooling-test.log`.

## Authentication

| Endpoint | Purpose |
|---|---|
| `POST /api/v1/auth/login` | Email and password; sets the session cookie, returns the user, CSRF token and session reference |
| `POST /api/v1/auth/logout` | Ends the current session |
| `GET /api/v1/auth/me` | The signed-in user, CSRF token and session reference |
| `POST /api/v1/auth/change-password` | Signs out every session and issues a new one |

Every state-changing request needs the configured `Origin`. Signed-in changes also need the `X-CSRF-Token` header. While a password is temporary, only these account endpoints work.

**Session reference.** `session_ref` names one session. It is in the answers of sign-in, `/auth/me` and password change. Every other request made under a session, reads included, sends it once in `X-Session-Ref`: dashboard, tickets, users, sign-out and password change. Sign-in, `/auth/me` and `/health` do not.

- A missing, repeated or different value is `409 SESSION_MISMATCH`. Nothing is carried out, the session is not extended and the cookie is not cleared. Without a live session the answer is still `401`.
- It is checked after `Origin` and the session, and before CSRF, the password gate, role, input and limits.
- A refused account change is audited without an actor, because the request did not name the cookie's session. Such records share the limit for anonymous refusals.
- The reference grants nothing by itself. It is not logged, and does not belong in URLs or browser storage.
- The web client sends it with every request made under a session (see [Web client](#web-client)).

Before using a database connection the API checks that the real database and role are an allowed pair for `APP_ENV` (`development`: `nexora_dev` as `nexora_app`; `test`: `nexora_test` or `nexora_e2e` as `nexora_test_app`) and that the role has no extra privileges. No production target is defined yet, so the API does not start in production.

### Administrator commands

There are no default accounts. Run these in your own terminal from `backend/`, with `APP_ENV` and `DATABASE_URL` available; passwords are asked for at hidden prompts.

```powershell
.venv\Scripts\python -m app.cli create-admin
.venv\Scripts\python -m app.cli reset-admin-password
```

`create-admin` refuses if an active administrator exists. `reset-admin-password` sets a temporary password, unlocks the account and ends its sessions. Use synthetic data only.

## User management

For administrators only. Every response holds `id`, `email`, `full_name`, `role`, `is_active` and `must_change_password`, and nothing else about an account.

| Endpoint | Purpose |
|---|---|
| `GET /api/v1/users` | List, newest first. Filters `role` and `is_active=true|false`; `page` and `page_size` (default 20, at most 100) |
| `GET /api/v1/users/{id}` | One account |
| `POST /api/v1/users` | Create with a temporary password |
| `PATCH /api/v1/users/{id}` | Change `full_name`, `role` or `is_active`; reactivating also needs `temporary_password` |
| `POST /api/v1/users/{id}/reset-password` | Set a temporary password and unlock |

- Accounts are never deleted. Deactivation, a role change and a password reset sign the user out.
- A temporary password must be replaced before anything else can be done, and the new one must differ from it. A temporary password set by an administrator is not compared with the old password.
- Creating accounts and setting passwords may use at most two of the four hashing slots, so sign-in keeps capacity.
- Administrators cannot deactivate, demote or reset themselves, and one active administrator always remains.
- When IT support is deactivated or changes role, their open and in-progress tickets return to the open, unassigned queue, with one history entry each. Resolved and closed tickets keep them as the past assignee. All of it happens together or not at all.

## Tickets

| Endpoint | Who | Purpose |
|---|---|---|
| `POST /api/v1/tickets` | Employee | `title` (5-150), `description` (10-5000), `priority` (`low`, `medium`, `high`, `urgent`) |
| `GET /api/v1/tickets` | All | Newest first; filters `status`, `priority`; `page`, `page_size` (default 20, at most 100) |
| `GET /api/v1/tickets/{id}` | All | One ticket |
| `PUT /api/v1/tickets/{id}/assignee` | Admin | `assignee_id` (or `null`) and `version` |
| `POST /api/v1/tickets/{id}/status` | Assigned IT support, admin | `status`, `version`, `note` |

- Employees see tickets they requested, IT support those assigned to them, administrators all. Anything else is `404`.
- An employee may create 10 tickets in 10 minutes and 50 in 24 hours (rolling). Beyond that: `429` with `Retry-After`. Only created tickets count. The counts are in memory: a restart clears them, and one API process is assumed.
- Send the `version` you last read. If the ticket changed, the answer is `409 VERSION_CONFLICT`: reload and retry.

| Change | Who | Note |
|---|---|---|
| open to in_progress | Assigned support, admin | Optional; needs an active assignee |
| in_progress to resolved | Assigned support, admin | Required |
| resolved to closed | Admin | Optional |
| resolved to in_progress | Assigned support, admin | Required; assignee must be active IT support |
| closed to open | Admin | Required; clears the assignee |
| open to closed | Admin | Required |

- A ticket's requester cannot be its assignee (`409 ASSIGNEE_IS_REQUESTER`). A requester who later became an administrator can still change its status.
- Title, description and note need at least one letter, number, punctuation mark or symbol (emoji count). Titles refuse bidirectional override and isolate characters.
- Assign only active IT support, while the ticket is not closed. Unassigning in-progress work returns it to open; a resolved ticket keeps an assignee.
- Title, description and priority cannot be edited. Notes and history are stored but not shown.
- A title is a single line. A session that expires while a change waits for a ticket changes nothing (`401`).
- The create request may be up to 64 KiB; other requests 16 KiB.

## Dashboard

`GET /api/v1/dashboard`, for any signed-in user, takes no parameters and returns counts only:

```json
{"by_status":{"open":4,"in_progress":2,"resolved":1,"closed":7},"total":14,"unassigned":3}
```

- The counts cover what the user may see: employees the tickets they requested, IT support those assigned to them, administrators all. Every status is listed, including zero.
- `unassigned` (open tickets without an assignee) is present for administrators only.
- All numbers come from one query, so they add up and describe the same moment.

## Audit log

Account changes by administrators, through the API or the local commands, are written as one JSON object per line:

```json
{"time":"2026-01-01T08:00:00.000Z","source":"api","action":"user.password_reset","outcome":"success","actor_id":1,"target_id":2,"reason":null}
```

- Actions: `user.create`, `user.update`, `user.role_change`, `user.deactivate`, `user.reactivate`, `user.password_reset`. Outcomes: `success`, `unchanged`, `refused`, `failed`. `reason` is a code such as `FORBIDDEN`.
- Only ids and codes are written: no passwords, hashes, tokens, emails or names.
- Success is written after the database commit. Refused requests are limited to 60 records a minute for each actor, and 60 for all anonymous requests together.
- One file per UTC day in `backend/logs/audit/` (or `AUDIT_LOG_DIR`, an absolute path), ignored by Git. Files older than 30 days are deleted at startup and when a new day's first record is written.
- Before use, the directory and every audit file are checked and, if needed, restricted to the account running the application (on Windows also administrators and the system). A repair is reported in the application log. If access cannot be restricted, or the owner is another account, nothing is written.
- Use a folder for audit files only: a folder holding anything else is refused and left unchanged, as are linked folders and hard-linked files. The folder must be on a file system with access control (such as NTFS).
- The application does not start, and the commands change nothing, if the log cannot be opened. A write that fails later is reported in the application log; the change itself stands.
- **Not atomic:** a stop between the commit and the write loses that record. Records are not forced to disk, so a power failure can lose recent ones. A record cut off by a failure stays as an incomplete line; readers must skip lines that are not valid JSON. Run one API process, and avoid running the commands at the same moment as heavy API use.

## Database tests

`backend/db_tests` checks migrations, constraints, privileges, authentication, user management, tickets, the dashboard and whole journeys across them against the real `nexora_test` database. **It removes and recreates the tables there and writes synthetic rows that it removes afterwards.** For a moment it also grants the test application role extra privileges and creates an extra table, schema and function, then removes them all. It stops first if any table holds a row. Run it in your own terminal, from `backend/`; it asks for the `nexora_test_owner` and `nexora_test_app` passwords at hidden prompts and keeps them in memory only:

```powershell
.venv\Scripts\python scripts\db_foundation_test.py
```

It takes about seven minutes. The result, with the tested commit, whether the working tree was clean, the duration and the time of each test and file, is written to `backend/db-foundation-test.log`, which Git ignores. Refused statements and connections made on purpose also appear in the PostgreSQL server log. Plain `pytest` does not run these tests.

| Files | Cover |
|---|---|
| `test_a` to `test_d` | Migrations, constraints, event shapes, privileges |
| `test_e` to `test_n` | Sign-in, sessions, users, audit log and their races |
| `test_o` to `test_s` | Tickets, ticket races and ticket policies |
| `test_t` | Dashboard |
| `test_u` to `test_x` | Journeys across modules, access matrix for every route, real-request races, rebuilt schema and leftovers |
| `test_z` | The database is left at head and empty |

A new route must be added to the access matrix in `test_v_access_matrix.py`, or that test fails.

Tests keep their temporary audit folders under one `nexora-test-run-*` folder in the system temporary directory and remove it when the session ends, also after failures. The database test result file records `temporary folders left by this run`, and the run fails if it is not 0 (a unit run started at the same moment would be counted too). A test process that is killed outright can leave its run folder behind; delete that folder by hand.
