# Deployment readiness

NEXORA IT is **not deployed**. It is built for local use, and the API deliberately refuses to start with `APP_ENV=production` because no production database target is defined.

## Intended architecture

```mermaid
flowchart LR
    u["Browser"] -->|HTTPS| r["Reverse proxy<br/>TLS, static web client,<br/>security headers"]
    r -->|"/api on loopback"| a["One API process"]
    a --> d[("PostgreSQL 18<br/>private, persistent")]
    a --> l["Audit log on a<br/>persistent disk"]
```

One origin, so no CORS. One API process, because rate limits are held in memory.

## Required before a production deployment

1. A production database target and matching connection guard, with tests.
2. HTTPS with an `https` allowed origin, which turns on the `__Host-` secure cookie and HSTS.
3. Security headers for the static web client, including a content security policy.
4. Trusted proxy addresses, and an API that cannot be reached around the proxy.
5. Secrets supplied by the host's environment; the migration (owner) credential kept away from the API.
6. Verified installation on the target system. Only Windows has been tested.
7. Backups with a tested restore, monitoring and log retention.
8. For a shared public demo: scheduled reset of synthetic data or read-only accounts. No reset tool exists today.
9. A security review of lockout and rate limit behaviour, account enumeration by timing, database timeouts and paging on large lists.
