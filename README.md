# NEXORA IT

![NEXORA IT: an IT help desk built around access control](docs/media/banner.png)

A role-based IT help-desk application built with **React, TypeScript, FastAPI and PostgreSQL**: employees raise tickets, IT support works them, and administrators assign and close them. The server enforces who may see and do what.

## Try the live demo

### **[nexora-it-demo.onrender.com](https://nexora-it-demo.onrender.com)**

Choose a role on the sign-in page. One click, no password.

| Role | What to try |
|---|---|
| **Employee** | Raise a ticket and follow it. You see only your own requests |
| **Administrator** | See every ticket, assign it to IT support, close it. Accounts are view-only |
| **IT Support** | Start and resolve the tickets assigned to you |

> The first visit can take about a minute while the free server wakes. It is a shared demonstration with invented data, reset on a daily schedule: do not enter personal or confidential information.

![Sign-in page with one-click cards for the three roles](docs/media/screenshots/sign-in.png)

## Overview

When IT problems arrive by chat, phone and email, requests get lost, nobody clearly owns them and managers cannot see what is open. A shared tool can also easily show people tickets that are none of their business. NEXORA IT gives each active ticket one owner and a recorded history, with access limited by role.

## Key features

- **Three roles** with separate views and permissions, enforced by the API and in SQL.
- **A checked ticket workflow:** Open, In progress, Resolved, Closed, with notes where they matter.
- **Assignment without silent overwrites** when two people act at once.
- **Account administration:** create, edit, deactivate and reset, with forced replacement of temporary passwords.
- **Dashboards** limited to what each role may see.
- **Responsive from 320 px**, keyboard operable, and motion that respects "reduce motion".
- **A restricted demonstration mode** in which the server refuses every account and password change.

Not included: ticket history screen, search, attachments, email, SLA tracking or asset management.

## Screenshots

| Dashboard | Ticket list |
|---|---|
| ![Administrator dashboard with status counts, charts and newest requests](docs/media/screenshots/dashboard.png) | ![Ticket list with status and priority filters](docs/media/screenshots/tickets.png) |
| **Ticket detail and assignment** | **User administration** |
| ![Ticket with actions, assignee choice and progress](docs/media/screenshots/ticket-detail.png) | ![User list with roles and account state](docs/media/screenshots/users.png) |

| Live dashboard | Resolving a ticket | Access refused by role |
|---|---|---|
| ![Dashboard counters and charts animating in](docs/media/dashboard.gif) | ![A dialog asks for a resolution note, then the progress bar fills](docs/media/ticket.gif) | ![A page saying the signed-in role may not open this screen](docs/media/screenshots/access-refused.png) |

![The same interface on desktop, tablet and phone](docs/media/responsive.png)

## Technology

| Layer | Choice |
|---|---|
| Web client | React 19, TypeScript, React Router, Tailwind CSS 4, Vite |
| API | Python 3.14, FastAPI, Pydantic, SQLAlchemy 2, psycopg 3 |
| Database | PostgreSQL 18, Alembic migrations |
| Tests | pytest, Vitest, Playwright, axe |
| Delivery | Docker, GitHub Actions; Render and Neon free plans for the demo |

## Architecture

```mermaid
flowchart LR
    b["React app<br/>in the browser"] -->|"HTTPS, one origin<br/>cookie, CSRF token,<br/>session reference"| a["FastAPI<br/>checks, rules, transactions<br/>also serves the built app"]
    a -->|"verified TLS<br/>low-privilege role"| d[("PostgreSQL")]
    m["Migrations and reset<br/>separate owner role,<br/>never on the web service"] -.-> d
```

Decisions worth a look:

- **Server-side sessions instead of JWT,** so access can be revoked at once. Only a hash of the token is stored.
- **A session reference on every signed-in request.** Browser tabs share one cookie; without it, a tab could act as an account it does not know has signed in.
- **Authorization in the SQL query,** `404` for anything out of scope, and a test that fails when a new route has no access rule.
- **Row locks in a fixed order plus version numbers,** tested with requests made to collide.
- **Separate database roles:** the running application cannot change the schema or rewrite ticket history.

[Architecture](docs/architecture.md) has the system diagram, database ERD, sign-in flow, permission table and trade-offs. [Public demonstration](docs/deployment.md) describes the hosting.

## Security and limitations

Argon2id passwords, revocable sessions, exact Origin and CSRF checks, server-side authorization, account lockout and rate limits, and least-privilege database access.

**This is a portfolio project, not a production system, and has not been independently audited.** In particular:

- The demo accounts are shared. Anyone can enter them, the administrator included, and see what others typed until the next reset.
- No bot protection; rate limits and the audit log are lost when the server restarts.
- One server process, no backups or monitoring, no uptime guarantee.

[Security considerations](docs/security.md) lists the controls and the accepted limitations.

## Testing

| Suite | Tests |
|---|---|
| Backend unit | 973 |
| Database, authorization and concurrency, on real PostgreSQL | 928 |
| Database tooling and demonstration reset, on a throwaway server | 244 |
| Web client unit | 315 |
| Browser, with a stand-in API, including axe accessibility checks | 105 |
| Browser, with the real API and database | 23 |

Continuous integration runs the unit and stand-in browser tests on Linux and checks the demo image against PostgreSQL 18; the database suites are run locally. All counted suites passed in December 2026, except the real-database browser journeys, last run before the demonstration mode was added, as were 71 further launcher and runner tests not counted above. Coverage is not measured. Automated browser tests use Chromium; sign-in and the demo's role journeys were also checked in Firefox and WebKit.

## Run it locally

**You need:** Python 3.14, Node.js 24, PostgreSQL 18 and Git. The steps are tested on Windows 11 only.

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

3. **Prepare and seed** the development database (from `backend/`; passwords are asked for at hidden prompts, and there are no defaults):

   ```powershell
   $env:APP_ENV = 'development'
   .venv\Scripts\python scripts\prepare_database.py dev
   .venv\Scripts\python scripts\prepare_database.py dev --apply
   .venv\Scripts\python -m app.seed dev
   ```

4. **Start.** In VS Code: Terminal → Run Task → **NEXORA: Start both**. Or in two terminals:

   ```powershell
   # Terminal 1, from backend\  (asks for the nexora_app database password)
   .venv\Scripts\python scripts\run_dev_api.py

   # Terminal 2, from frontend\
   npm run dev
   ```

5. Open <http://localhost:5173> and sign in as `admin.demo@example.com`, `farid.demo@example.com` (IT support) or `aina.demo@example.com` (employee) with the passwords you chose.

More: [development guide](docs/development.md).

## Repository layout

```text
backend/    API, database models, migrations, operations tools and tests
frontend/   Web client and its unit tests
tests/      Browser tests
docs/       Architecture, security, deployment, development and media
.github/    Continuous integration
LICENSE     MIT
Dockerfile  The demo image; render.yaml describes its hosting
```

## Development approach

NEXORA IT was developed using an AI-assisted software engineering workflow, combining project planning, system architecture, iterative development, automated testing, code review, and manual acceptance testing. AI development tools were leveraged to accelerate implementation, improve productivity, and support technical problem-solving throughout the software development lifecycle.

## Licence

[MIT](LICENSE). Dependencies keep their own licences.
