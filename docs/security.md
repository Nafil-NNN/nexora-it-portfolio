# Security considerations and known limitations

NEXORA IT is a portfolio simulation for use with **synthetic data**, locally or as a restricted public demonstration. It has had no independent security audit and has no production clearance.

## What is in place

| Area | Measure |
|---|---|
| Passwords | Argon2id; temporary passwords must be replaced; no default accounts |
| Sessions | Server-side, HttpOnly cookie, only a hash of the token stored, idle and absolute expiry, revoked on account changes |
| Requests | Exact Origin check, CSRF token, session reference, no CORS |
| Authorization | Enforced in the API and in SQL; out-of-scope objects answer `404` |
| Input | Unknown fields refused, size limits, control and bidirectional override characters refused |
| Output | User text rendered as text, never as HTML; one error shape that does not echo values |
| Abuse | Sign-in, password change and ticket creation limits; account lockout; bounded hashing |
| Database | Least-privilege application role, checked before use; append-only ticket history |
| Secrets | None in the repository; passwords asked for at hidden prompts; `.env` ignored |
| Audit | Administrator account changes recorded with ids and codes only |
| Dependencies | Exact versions pinned. When last checked, `npm audit` (frontend and tests) and `pip-audit` (Python lock file) reported no known vulnerabilities |

API responses carry `nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store` and a restrictive content security policy. Pages served by the API use `Referrer-Policy: same-origin`, so that every browser sends a real `Origin` with their requests. `Strict-Transport-Security` is added when secure cookies are used.

## The public demonstration

| Measure | Detail |
|---|---|
| Changes allowed | Sign in and out, and ticket work. The server refuses every other change, including passwords and accounts, whatever the interface shows |
| Transport | HTTPS, `__Host-` Secure cookie, HSTS; the database is reached only over verified TLS |
| Web client | Served by the API with a content security policy that allows nothing from elsewhere |
| Database | One exact database name; the service holds only the low-privilege role |
| Indexing | Search engines are told not to index it |
| Quick sign-in | Off unless turned on, and only in demonstration mode. A request names one of three roles, never an account; the server holds the allowlist. It has the same Origin check and per-address limit as a password sign-in, and each visitor gets their own session |

Its own limits: demo passwords are shared, so anyone who has them can see and change tickets; text a visitor types stays until the next reset; anyone can lock a shared account for 15 minutes with wrong passwords; there is no bot protection. With quick sign-in on, anyone who has the address can enter those three accounts, the administrator included, within the restrictions above; visitors using one account share its tickets and ticket limits. The client address used for sign-in limits depends on the host's proxy behaving as measured at setup.

## Accepted limitations

Known and accepted for a demonstration.

- **Content already on screen stays** until the tab makes a request, is told of a change or is shown again.
- **Answers can arrive out of order.** A newer sign-in can be undone by a late cookie. The effect is a refusal or a sign-out, not access.
- **A tab can report "Your session ended" while the browser holds a newer session**, when another tab signs in while this tab's reads are still on their way. Nothing of any account is shown, and the tab recovers when brought to the front.
- **Sign-in is not bound to a session reference** and still replaces the session presented with it.
- **Reads are not atomic with revocation:** a read already in flight may complete.
- **Lockout and global limits can be used for denial of service:** someone can lock a known account.

## Other limits

**Features:** no ticket history or note display, no search or assignee filter, no editing of title, description or priority, no email, attachments, SLA tracking or asset management.

**Operation:** one API process; rate limits reset on restart; the audit log is not atomic with the database and is not tamper-evident; no backups or monitoring; only the demonstration database has a reset tool.

**Testing:** automated browser tests use Chromium; the demonstration's sign-in and role journeys were also checked in Firefox and WebKit, and not in Safari itself. Unit tests and the demo container also run on Linux. No load testing and no screen-reader check. Light theme only.

## Before any public deployment

Only the demonstration is supported. See [what a real deployment would still need](deployment.md#not-a-production-system).
