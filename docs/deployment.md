# Public demonstration

**Live demonstration:** <https://nexora-it-demo.onrender.com>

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

## Quick sign-in

With `DEMO_QUICK_LOGIN` = `true`, the sign-in page offers **Administrator**, **IT Support** and **Employee** cards that need no password. Email and password sign-in stays. `render.yaml` turns it on for the hosted demonstration, so anyone who has the address can enter; no password or account address is in the web client.

The accounts are shared: visitors see each other's tickets, and the employee account's ticket limits apply to all of them together. Sessions are separate, so signing out ends only your own.

`demo_database.py logins --host <endpoint host> --project <project id>` shows, read-only, whether each demo account matches the saved passwords, and copies one to the clipboard.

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
| `DEMO_QUICK_LOGIN` | `false` by default; see quick sign-in |
| `DATABASE_URL` | The `nexora_demo_app` role on the **direct** (not pooled) endpoint, with `sslmode=verify-full` |
| `ALLOWED_ORIGIN` | The service's exact `https` address; on Render it defaults to the service's own address |
| `TRUSTED_PROXIES`, `CLIENT_IP_HEADER` | `127.0.0.1/32` and `cf-connecting-ip` on Render, as measured below |

## Setting up a copy

Use free plans only. If either service asks for payment, stop.

1. **Neon.** Create a free project with PostgreSQL 18 in the region nearest your visitors (the blueprint uses Singapore). Note the project id and, with connection pooling **off**, the endpoint host and the `neondb_owner` password.
2. **Database.** In your own terminal, from `backend/`, with dependencies installed:

   ```powershell
   $env:APP_ENV = 'production'
   .venv\Scripts\python scripts\demo_database.py setup --host <endpoint host> --project <project id>
   ```

   Type the database name to confirm, then paste the `neondb_owner` password or Neon's connection string. It is checked at once and asked again if refused. Everything else is automatic: it generates the role and demo passwords, saves them with the `DATABASE_URL` to a new file in `NEXORA-demo-secrets` in your home folder, creates the two roles and the database, runs the migrations, adds the demo data and checks the result. The file is readable only by your account but is not encrypted: move its contents to a password manager, then delete it. Setup refuses if the roles or database already exist; `diagnose` shows, without changing anything, what exists. `provision` does the same with passwords you choose.
3. **Render.** Create a free account, give it access to this repository only, and choose **New → Blueprint**. Check that the plan shown is **Free**. Enter `DATABASE_URL` from the saved file; it is the only value asked for. Do not add a payment method. Render applies later changes to `render.yaml` by itself.

## Replacing the application password

If the `DATABASE_URL` may have been seen:

```powershell
$env:APP_ENV = 'production'
.venv\Scripts\python scripts\demo_database.py rotate-app --host <endpoint host> --project <project id>
```

The application role changes its own password; no data changes. The current one is read from the newest saved file (or pasted), a new file is saved, and the new `DATABASE_URL` is put on the clipboard. Paste it into the service's `DATABASE_URL` in Render's Environment page and choose **Save and deploy**. The service cannot reach the database until then.

## The proxy

Sign-in limits are per visitor address, and the host's proxy decides what the application sees. Measured on the running service (December 2026):

| Seen by the application | Result |
|---|---|
| Connecting address | `127.0.0.1` in all of 40 connections |
| `CF-Connecting-IP` | The visitor's address, unaffected by other forged headers; a request that sends this header itself is refused at the edge |
| `X-Forwarded-For` | Entries sent by the visitor are kept, so it is not used |

Hence `TRUSTED_PROXIES` = `127.0.0.1/32` and `CLIENT_IP_HEADER` = `cf-connecting-ip` in `render.yaml`. This holds only while all traffic passes through the host's edge: measure again if the hosting changes. `CLIENT_IP_DIAGNOSTICS` = `true` logs what arrives with each sign-in; leave it off otherwise, as the log then holds addresses.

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

This **deletes every ticket and session** and adds the demo data again, in one transaction: if anything fails, nothing changes. It refuses unless the database is `nexora_demo`, reached as its owner on the Neon endpoint and project it was created for, and holds exactly the synthetic demo accounts. `reset --unattended` reads the values from environment variables.

The daily schedule belongs in a **separate private repository** holding a copy of the reset code, so that the database owner's password is never stored beside public code. Its five secrets are stored once with `demo_database.py github-secrets --repo <owner/name> --host <endpoint host> --project <project id>`, which refuses a repository that is not private and first checks the database read-only. Copy the code there again after a schema or demo data change, and run the command again after changing demo passwords.

## Not a production system

A real deployment would still need backups with tested restores, monitoring, durable audit logs, shared rate limit storage, bot protection and an independent security review.
