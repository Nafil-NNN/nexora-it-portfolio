# NEXORA IT

![NEXORA IT: an IT help desk built around access control](docs/media/banner.png)

A role-based IT help-desk ticketing application built with **React, TypeScript, FastAPI and PostgreSQL**.

[Watch the walkthrough (73 s)](docs/media/demo-walkthrough.mp4) · [Architecture](docs/architecture.md) · [Security](docs/security.md) · [Public demonstration](docs/deployment.md) · [Development guide](docs/development.md)

> A portfolio application with synthetic data. It is not a production system. A restricted hosted demonstration is [prepared](docs/deployment.md); no public link is offered yet.

## The problem

When IT problems arrive by chat, phone and email, requests get lost, nobody clearly owns them and managers cannot see what is open. A shared tool can also easily show people tickets that are none of their business.

## The solution

| For | NEXORA IT gives them |
|---|---|
| Employees | A simple way to report a problem and follow it |
| IT support | A queue of the work assigned to them, with a clear next step |
| Administrators | An overview of all work, assignment, closure and account management |
| The organisation | One owner for each active ticket, a recorded history, and access limited by role |

The server enforces every one of these rules, not only the interface.

## See it

| Animated sign-in | Live dashboard | Resolving a ticket |
|---|---|---|
| ![Animated sign-in page](docs/media/login.gif) | ![Dashboard counters and charts animating in](docs/media/dashboard.gif) | ![A dialog asks for a resolution note, then the progress bar fills](docs/media/ticket.gif) |

| Dashboard | Ticket list |
|---|---|
| ![Administrator dashboard with status counts, charts and newest requests](docs/media/screenshots/02-dashboard-admin.png) | ![Ticket list with status and priority filters](docs/media/screenshots/03-tickets.png) |
| **Ticket detail and assignment** | **User administration** |
| ![Ticket with actions, assignee choice and progress](docs/media/screenshots/06-ticket-admin.png) | ![User list with roles and account state](docs/media/screenshots/07-users.png) |

More screens: [sign in](docs/media/screenshots/01-sign-in.png), [new ticket](docs/media/screenshots/04-new-ticket.png), [resolve dialog](docs/media/screenshots/09-resolve-dialog.png), [access refused](docs/media/screenshots/11-access-refused.png).

![The same interface on desktop, tablet and phone](docs/media/responsive.png)

**Demonstration build:** visitors can enter as an administrator, IT support or employee with one click.

![Sign-in page with one-click cards for the administrator, IT support and employee roles](docs/media/screenshots/12-demo-quick-access.png)

## Features

- Sign in and out, forced replacement of temporary passwords, own password change.
- Three roles: employee, IT support and administrator.
- Tickets with title, description, priority, status, requester, assignee and timestamps.
- A checked workflow (Open, In progress, Resolved, Closed) with notes where they matter.
- Assignment by administrators, with protection against two people overwriting each other.
- Dashboard counts limited to what each role may see.
- Account administration: create, edit, change role, deactivate, reactivate, reset password.
- Responsive from 320 px, keyboard operable, with motion that respects "reduce motion".
- A restricted demonstration mode in which the server refuses every account and password change, with optional one-click entry by role.

Not included: ticket history screen, search, attachments, email, SLA tracking, asset management.

## Architecture

```mermaid
flowchart LR
    b["React app<br/>in the browser"] -->|"one origin<br/>cookie + CSRF + session reference"| p["Proxy"]
    p --> a["FastAPI<br/>checks, rules, transactions"]
    a -->|"low-privilege role"| d[("PostgreSQL")]
```

| Layer | Choice |
|---|---|
| Web client | React 19, TypeScript, React Router, Tailwind CSS 4, Vite |
| API | Python 3.14, FastAPI, Pydantic, SQLAlchemy 2, psycopg 3, Argon2id |
| Database | PostgreSQL 18, Alembic migrations |
| Tests | pytest, Vitest, Playwright, axe |
| Delivery | Docker image, GitHub Actions on Linux; free plans of Render and Neon for the demonstration |

[Architecture](docs/architecture.md) covers the system diagram, database ERD, sign-in and session flow, permissions, ticket lifecycle and design trade-offs.

## Engineering decisions

- **Server-side sessions instead of JWT,** so access can be revoked at once. Only a hash of the token is stored.
- **A session reference on every signed-in request.** Browser tabs share one cookie; without this, a tab could act as an account it does not know has signed in.
- **Authorization in the SQL query,** with `404` for anything outside a user's scope, and a test that fails when a new route has no access rule.
- **Row locks in a fixed order plus version numbers,** tested with requests made to collide.
- **Separate database roles:** the running application cannot change the schema or rewrite ticket history.
- **No automatic resend of changes.** An unanswered change is reported as possibly saved.

## Security

Argon2id passwords, revocable sessions, Origin and CSRF checks, server-side authorization, account lockout and rate limits, least-privilege database access and no secrets in the repository. It has **not** been independently audited. See [security and known limitations](docs/security.md).

## Testing

| Suite | Tests |
|---|---|
| Backend unit | 970 |
| Database, authorization and concurrency, on real PostgreSQL | 921 |
| Database tooling and demonstration reset, on a throwaway server | 299 (2 deselected) |
| Web client unit | 315 |
| Browser, with a stand-in API, including axe accessibility checks | 105 |
| Browser, with the real API and database | 23 |

All passed at their latest run (November 2026); the real-database browser journeys and part of the tooling suite were last run before the demonstration mode was added. Continuous integration runs the unit and stand-in browser tests on Linux and checks the demonstration image against PostgreSQL 18. Coverage is not measured; automated browser tests use Chromium; sign-in and the demonstration's role journeys were also checked in Firefox and WebKit.

## Run it locally

**You need:** Windows 11 (the steps below are untested elsewhere), Python 3.14, Node.js 24, PostgreSQL 18 and Git.

1. **Install dependencies** (PowerShell, from the repository root):

   ```powershell
   cd backend
   python -m venv .venv
   .venv\Scripts\python -m pip install --only-binary=:all: pip==26.3
   .venv\Scripts\python -m pip install --only-binary=:all: -r requirements.lock
   cd ..\frontend
   npm ci
   ```

2. **Create the database roles and databases** once: [database setup](docs/development.md#database-roles-and-databases).

3. **Prepare and seed** the development database (from `backend/`; passwords are asked for at hidden prompts):

   ```powershell
   $env:APP_ENV = 'development'
   .venv\Scripts\python scripts\prepare_database.py dev
   .venv\Scripts\python scripts\prepare_database.py dev --apply
   .venv\Scripts\python -m app.seed dev
   ```

   You choose an administrator password and one password for the other demo accounts. There are no default passwords.

4. **Start.** In VS Code: Terminal → Run Task → **NEXORA: Start both**. Or in two terminals:

   ```powershell
   # Terminal 1, from backend\  (asks for the nexora_app database password)
   .venv\Scripts\python scripts\run_dev_api.py

   # Terminal 2, from frontend\
   npm run dev
   ```

5. Open <http://localhost:5173>. Stop with Ctrl+C in both terminals.

| Demo account | Role |
|---|---|
| `admin.demo@example.com` | Administrator |
| `farid.demo@example.com`, `mei.demo@example.com` | IT support |
| `aina.demo@example.com`, `ben.demo@example.com`, `chitra.demo@example.com` | Employee |

**Try this:** sign in as an employee and raise a ticket; assign it as the administrator; start and resolve it as IT support; close it as the administrator. Then, as IT support, open `/admin/users` to see access refused.

## Project structure

```text
backend/    API, database models, migrations, tooling and tests
frontend/   Web client and its unit tests
tests/      Browser tests
docs/       Documentation and media
.vscode/    Tasks that start the application
.github/    Continuous integration
Dockerfile  The demonstration image (with render.yaml for hosting)
```

## Development approach

NEXORA IT was developed using an AI-assisted software engineering workflow, combining project planning, system architecture, iterative development, automated testing, code review, and manual acceptance testing. AI development tools were leveraged to accelerate implementation, improve productivity, and support technical problem-solving throughout the software development lifecycle.

## Licence

No licence has been chosen yet. All rights are reserved.
