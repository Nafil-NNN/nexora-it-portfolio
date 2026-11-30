# Technical showcase

How NEXORA IT is put together: [system](#system-architecture), [database](#database), [sign-in and sessions](#sign-in-and-sessions), [permissions](#permissions), [ticket lifecycle](#ticket-lifecycle) and the [decisions behind them](#design-decisions).

## System architecture

```mermaid
flowchart TB
    subgraph browser["Browser: untrusted"]
        spa["React + TypeScript single-page app<br/>session store and fence, role-aware screens<br/>every answer checked at run time"]
    end
    proxy["Vite development server<br/>serves the app and forwards /api<br/>(one origin, no CORS)"]
    subgraph api["FastAPI: one process"]
        guard["Request checks<br/>Origin, session, session reference, CSRF, password gate, role"]
        services["Services<br/>object scope, workflow rules, row locks, transactions"]
        limits["In-memory rate limits"]
    end
    db[("PostgreSQL 18<br/>low-privilege application role")]
    audit["Audit log<br/>JSON lines, ids and codes only"]
    migrate["Alembic migrations<br/>separate owner role"]

    spa -->|"HttpOnly cookie, X-CSRF-Token, X-Session-Ref"| proxy
    proxy --> guard
    guard --> services
    guard --- limits
    services -->|"SQLAlchemy 2, psycopg 3"| db
    services --> audit
    migrate -.-> db
```

| Layer | Folder | Responsibility |
|---|---|---|
| Screens | `frontend/src/pages`, `components` | What each role is offered. Convenience only, never the access rule |
| Client session and data | `frontend/src/session`, `data`, `api` | Who is signed in, discarding stale answers, checking every response |
| HTTP | `backend/app/*/router.py`, `auth/dependencies.py` | Check order, strict input validation, one error shape |
| Rules | `backend/app/*/service.py` | Authorization by object, ticket transitions, locking, transactions |
| Storage | `backend/app/db`, `backend/migrations` | Models, constraints, grants, and a guard on which database and role may be used |

In the [hosted demonstration](deployment.md) there is no development server: the API itself
serves the built web client, behind the host's HTTPS proxy.

## Database

```mermaid
erDiagram
    USERS ||--o{ SESSIONS : "signs in with"
    USERS ||--o{ TICKETS : "requests"
    USERS |o--o{ TICKETS : "is assigned"
    TICKETS ||--|{ TICKET_EVENTS : "has history"
    USERS ||--o{ TICKET_EVENTS : "acts in"

    USERS {
        bigint id PK
        varchar email UK
        varchar full_name
        text password_hash "Argon2id"
        text role "employee, it_support, admin"
        boolean is_active
        boolean must_change_password
        int failed_login_count
        timestamptz locked_until
        timestamptz deactivated_at
        timestamptz created_at
        timestamptz updated_at
    }
    SESSIONS {
        bigint id PK
        bigint user_id FK
        bytea token_hash UK "SHA-256 of the cookie token"
        text csrf_token
        timestamptz created_at
        timestamptz last_seen_at
        timestamptz expires_at
    }
    TICKETS {
        bigint id PK
        varchar title
        text description
        text priority "low, medium, high, urgent"
        text status "open, in_progress, resolved, closed"
        bigint requester_id FK
        bigint assignee_id FK "nullable"
        int version "optimistic concurrency"
        timestamptz created_at
        timestamptz updated_at
        timestamptz resolved_at
        timestamptz closed_at
    }
    TICKET_EVENTS {
        bigint id PK
        bigint ticket_id FK
        bigint actor_id FK
        text event_type "created, assigned, unassigned, status_changed"
        text from_status
        text to_status
        bigint from_assignee_id FK
        bigint to_assignee_id FK
        varchar note
        int ticket_version "unique per ticket"
        timestamptz created_at
    }
```

The database is a second line of defence, not only storage:

- Check constraints reject impossible tickets, for example work in progress with no assignee, or a closed ticket without a closing time.
- `ticket_events` is append-only for the application role: it may insert and read, never change or delete.
- Each committed ticket change raises `version` by one and writes exactly one event with that number.
- The application role cannot create or drop anything, and accounts are never deleted.

The schema is in three migrations; [models.py](../backend/app/db/models.py) mirrors them.

## Sign-in and sessions

Sessions live on the server, so access can be taken away at once. The cookie holds a random token that scripts cannot read; only its hash is stored.

```mermaid
sequenceDiagram
    participant B as Browser
    participant A as API
    participant D as PostgreSQL

    B->>A: POST /auth/login (Origin checked, attempts counted)
    A->>D: read account
    A->>A: verify Argon2id hash outside any lock
    A->>D: lock account, re-check, create session (stores token hash)
    A-->>B: HttpOnly cookie, user, CSRF token, session reference

    B->>A: GET /tickets (cookie + X-Session-Ref)
    A->>D: find live session by token hash
    A->>A: does the reference name this session?
    A-->>B: only the tickets this role may see

    B->>A: POST /tickets/7/status (+ Origin, X-CSRF-Token, version)
    A->>D: lock actor, re-read session, lock ticket
    A->>A: role, scope, version and transition rules
    A->>D: update ticket and append one event, commit
    A-->>B: updated ticket

    B->>A: request naming an older session
    A-->>B: 409 SESSION_MISMATCH, nothing read or changed
    B->>A: GET /auth/me (the failed request is not sent again)
```

| Property | Rule |
|---|---|
| Lifetime | 30 minutes idle, 8 hours absolute |
| Revocation | Logout, password change or reset, role change and deactivation delete sessions |
| Passwords | Argon2id (64 MiB, 3 passes, 4 lanes), 12 to 128 characters |
| Guessing | 5 failures lock the account for 15 minutes; limits per address and for the whole application; one answer for every kind of failed sign-in |
| Cross-site requests | Exact `Origin` on every change, plus a CSRF token for signed-in changes; no CORS |
| Shared cookie across tabs | Every signed-in request names its session (`X-Session-Ref`), so a tab cannot read or act as an account it does not know about |

**The tab problem.** All tabs of a browser share one cookie. If one tab signs in as someone else, another tab could otherwise show the first person's page and act with the second person's session. The session reference closes this: the API refuses the request, and the web client hides the page until it has checked who is signed in.

## Permissions

| Action | Visitor | Employee | IT support | Administrator |
|---|---|---|---|---|
| Sign in | Yes | Yes | Yes | Yes |
| Sign out, change own password | No | Yes | Yes | Yes |
| See tickets and dashboard counts | No | Own requests | Assigned to them | All |
| Create a ticket | No | Yes | No | No |
| Start, resolve, reopen resolved work | No | No | Assigned to them | All |
| Assign and unassign | No | No | No | Yes |
| Close, cancel, reopen closed | No | No | No | Yes |
| Manage accounts | No | No | No | Yes |

- Enforced by the API. Hiding a button is only convenience.
- A ticket outside someone's scope answers `404`, so its existence is not revealed. A visible ticket with a forbidden action answers `403`.
- Scope is part of the SQL query, not a filter applied afterwards.
- A requester can never be assigned to their own ticket. Administrators cannot deactivate, demote or reset themselves, and one active administrator always remains.
- Until a temporary password is replaced, only the account endpoints work.
- A test lists every route, and fails when a new route is not added to the [access matrix](../backend/db_tests/test_v_access_matrix.py).

## Ticket lifecycle

```mermaid
stateDiagram-v2
    state "Open" as open
    state "In progress" as progress
    state "Resolved" as resolved
    state "Closed" as closed

    [*] --> open : employee creates
    open --> progress : start (assigned support or admin)
    progress --> resolved : resolve, note required
    resolved --> closed : close (admin)
    resolved --> progress : reopen, reason required
    open --> closed : cancel (admin), reason required
    closed --> open : reopen (admin), reason required, assignee cleared
```

Any other change is refused with `409 INVALID_TRANSITION`. Starting or reopening needs an active IT support assignee. Unassigning work in progress returns it to Open.

```mermaid
flowchart LR
    e["Employee<br/>raises a ticket"] --> a["Administrator<br/>assigns IT support"]
    a --> s["IT support<br/>starts work"]
    s --> r["IT support<br/>resolves with a note"]
    r --> c["Administrator<br/>closes"]
```

**Two people at once.** Every change sends the `version` it last read. If the ticket moved on, the answer is `409 VERSION_CONFLICT` and nothing is overwritten. When IT support is deactivated or changes role, their unfinished tickets return to the queue in the same transaction.

## Design decisions

| Choice | Why | Cost |
|---|---|---|
| Server-side sessions, not JWT | Access can be revoked immediately; no signing keys | A database read for each request |
| Synchronous SQLAlchemy | Simpler to follow and debug | Less concurrency |
| Explicit row locks in one fixed order, plus a version number | No silent overwrites or lock cycles between known paths | More code and concurrency tests |
| Separate owner and application database roles | A flaw in the API cannot change the schema or erase history | More setup |
| One origin through a proxy | No CORS configuration to get wrong | The proxy is part of the deployment |
| Rate limits in memory | No extra service | One process only; reset on restart |
| No component, chart or icon library | Small dependency surface | Charts and icons are hand-written |
| Changes are never resent automatically | A lost answer cannot create a duplicate | The user has to retry |

## API

Base path `/api/v1`. Every error has one shape: `{"error": {"code", "message", "details"}}`. In development, interactive documentation is at `/docs` on the API's port. Endpoint behaviour is described in [development.md](development.md#authentication).
