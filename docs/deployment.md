# Public demonstration

NEXORA IT can run as a **restricted public demonstration** with synthetic data, on the free plans of [Render](https://render.com/docs/free) (web service) and [Neon](https://neon.com/docs/introduction/plans) (PostgreSQL). It is not a production system.

## Architecture

```mermaid
flowchart LR
    u["Browser"] -->|HTTPS| r["Render proxy<br/>TLS"]
    r --> a["One container, one process<br/>web client + API"]
    a -->|"verified TLS<br/>low-privilege role"| d[("Neon PostgreSQL 18<br/>database nexora_demo")]
    t["Database tool<br/>run by the maintainer"] -.->|"owner role"| d
```

One origin, so no CORS. One process, because rate limits are held in memory. The database owner's password and the migration and reset tool are never on the web service; the tool is not even in the image.

## What a visitor can and cannot do

| Allowed | Refused by the server |
|---|---|
| Sign in with a demo account and sign out | Change a password |
| Raise tickets (within the usual limits) | Create, edit, deactivate or reactivate accounts |
| Assign, progress, resolve, close and reopen tickets, by role | Reset a password |

Every page says that this is a public demonstration and that personal or confidential information must not be entered.

## Free-plan limitations

- **Slow first visit.** The service sleeps after 15 minutes without traffic and takes about a minute to wake. The database also sleeps and adds a short delay.
- **Slow sign-in.** Password hashing keeps its full strength on a small share of a processor, so signing in can take several seconds, and simultaneous sign-ins may be told to try again.
- **Nothing on disk lasts.** The audit log is lost at every restart, and rate limit counts start again.
- **Quotas.** Monthly hours and database compute are limited, and a free service can be suspended when they run out. There is no uptime guarantee.
- **Shared data.** Visitors see each other's changes until the data is reset.

## Configuration

| Variable | Value |
|---|---|
| `APP_ENV` | `production` |
| `DEMO_MODE` | `true`; the application refuses to start in production without it |
| `DATABASE_URL` | The `nexora_demo_app` role on the **direct** (not pooled) endpoint, with `sslmode=verify-full` |
| `ALLOWED_ORIGIN` | The service's exact `https` address |
| `TRUSTED_PROXIES`, `CLIENT_IP_HEADER` | Set after measuring the proxy, below |

## Setting up a copy

Use free plans only. If either service asks for payment, stop.

1. **Neon.** Create a free project with PostgreSQL 18 in the region nearest your visitors (the blueprint uses Singapore). Note the project id and, with connection pooling **off**, the endpoint host and the `neondb_owner` password.
2. **Database.** In your own terminal, from `backend/`, with dependencies installed:

   ```powershell
   $env:APP_ENV = 'production'
   .venv\Scripts\python scripts\demo_database.py provision
   ```

   It asks for the host, project id and passwords at hidden prompts, creates the two roles and the database, runs the migrations, checks the application role and adds the demo data. Use two new database passwords of at least 24 letters and digits, and keep them in a password manager. Typing shows one `*` for each character received; if a paste produces only one, paste with a right-click instead. A new password that is not accepted is asked for again. `demo_database.py password-test` reports what your terminal delivers without connecting anywhere. Provisioning refuses if the roles or database already exist. If it fails, it names the step and the server's reason; `demo_database.py diagnose` then shows, without changing anything, what exists.
3. **Render.** Create a free account, give it access to this repository only, and choose **New → Blueprint**. Check that the plan shown is **Free**. Enter `DATABASE_URL` (the command prints its form) and `ALLOWED_ORIGIN`.

## Measuring the proxy

Sign-in limits are per visitor address, and the host's proxy decides what the application sees. Do not share the demonstration until this is done.

1. Add `CLIENT_IP_DIAGNOSTICS` = `true`, redeploy and try one sign-in.
2. In the service log, read the `client address check` line: the peer address, `x-forwarded-for` and `cf-connecting-ip`.
3. Set `TRUSTED_PROXIES` to the peer's network and `CLIENT_IP_HEADER` to `cf-connecting-ip` if that header holds your own public address.
4. Confirm that the line's `used=` value is your address, then remove `CLIENT_IP_DIAGNOSTICS`. The log holds addresses while it is on.
5. Run the verification below, then try signing in from a second network (a phone on mobile data): it must not be limited by what your first network did.

## Verification

```powershell
# from backend/
.venv\Scripts\python scripts\verify_demo.py --url https://<your-service>.onrender.com
```

It checks HTTPS redirect, security headers, cookie flags, Origin and CSRF checks, role access, session separation, the demonstration's refusals and that forged address headers do not get past the sign-in limit. `--anonymous` runs the checks that need no password. The continuous integration workflow runs the same script against the container image on Linux, limited to 512 MB and 0.1 CPU.

## Resetting the data

```powershell
$env:APP_ENV = 'production'
.venv\Scripts\python scripts\demo_database.py reset
```

This **deletes every ticket and session** and adds the demo data again, in one transaction: if anything fails, nothing changes. It refuses unless the database is `nexora_demo`, reached as its owner on the Neon endpoint and project it was created for, and holds exactly the synthetic demo accounts. `reset --unattended` reads the values from environment variables, for a scheduled job that keeps them as secrets. No schedule is set up.

## Not a production system

A real deployment would still need backups with tested restores, monitoring, durable audit logs, shared rate limit storage, bot protection and an independent security review.
