# Security considerations and known limitations

NEXORA IT is a portfolio simulation for **local use with synthetic data**. It has had no independent security audit and has no production clearance.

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

API responses carry `nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store` and a restrictive content security policy. `Strict-Transport-Security` is added when secure cookies are used.

## Accepted limitations

Known and accepted for a local demonstration.

- **Content already on screen stays** until the tab makes a request, is told of a change or is shown again.
- **Answers can arrive out of order.** A newer sign-in can be undone by a late cookie. The effect is a refusal or a sign-out, not access.
- **A tab can report "Your session ended" while the browser holds a newer session**, when another tab signs in while this tab's reads are still on their way. Nothing of any account is shown, and the tab recovers when brought to the front.
- **Sign-in is not bound to a session reference** and still replaces the session presented with it.
- **Reads are not atomic with revocation:** a read already in flight may complete.
- **Lockout and global limits can be used for denial of service:** someone can lock a known account.

## Other limits

**Features:** no ticket history or note display, no search or assignee filter, no editing of title, description or priority, no email, attachments, SLA tracking or asset management.

**Operation:** one API process; rate limits reset on restart; the audit log is not atomic with the database and is not tamper-evident; no backups, monitoring or database reset tool.

**Testing:** Windows 11, Chromium and local HTTP only. No real HTTPS deployment, no load or performance testing, no screen-reader check, no Firefox or Safari. Light theme only.

## Before any public deployment

See [deployment readiness](deployment.md#required-before-a-production-deployment).
