"""Check a running demonstration from the outside, as a visitor's browser and an attacker would.

    .venv\\Scripts\\python scripts\\verify_demo.py --url https://your-demo.onrender.com

It signs in with demo accounts, raises one ticket, and ends by using up the sign-in allowance of
your address (wait five minutes before signing in again, or before running it again). The demo
passwords are asked for at hidden prompts, or read from NEXORA_VERIFY_ADMIN_PASSWORD and
NEXORA_VERIFY_DEMO_PASSWORD, or with --saved from the newest file in NEXORA-demo-secrets.
Cookies, tokens and passwords are never printed.

With --anonymous no password is used: only the pages, headers, Origin check, quick sign-in (if it
is on) and sign-in limit are checked.

Exit code 0 only if every check passed.
"""

import argparse
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from getpass import getpass
from pathlib import Path

import httpx

EMPLOYEE = "aina.demo@example.com"
SUPPORT = "farid.demo@example.com"
ADMIN = "admin.demo@example.com"
BURST = ("ben.demo@example.com", "chitra.demo@example.com", "mei.demo@example.com", EMPLOYEE)
SIGN_INS_PER_ADDRESS = 10  # in five minutes
FORGED = ("x-forwarded-for", "true-client-ip", "x-real-ip", "cf-connecting-ip", "forwarded")


class Checks:
    def __init__(self) -> None:
        self.failed = 0

    def __call__(self, name: str, ok: bool, detail: str = "") -> None:
        self.failed += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))


def code(response: httpx.Response) -> str:
    try:
        return response.json()["error"]["code"]
    except (ValueError, KeyError, TypeError):
        return ""


class Visitor:
    """One browser session: its cookie, CSRF token and session reference."""

    def __init__(self, site: "Site", response: httpx.Response) -> None:
        self.site = site
        self.set_cookie = response.headers.get_list("set-cookie")
        self.cookie = self.set_cookie[0].split(";")[0]
        body = response.json()
        self.csrf, self.ref, self.role = body["csrf_token"], body["session_ref"], body["user"]["role"]
        self.id = body["user"]["id"]

    def headers(self, **changes) -> dict[str, str]:
        values = {"cookie": self.cookie, "x-session-ref": self.ref,
                  "x-csrf-token": self.csrf, "origin": self.site.origin}
        values.update({k.replace("_", "-"): v for k, v in changes.items()})
        return {k: v for k, v in values.items() if v is not None}

    def send(self, method: str, path: str, json=None, **changes) -> httpx.Response:
        return self.site.request(method, "/api/v1" + path, headers=self.headers(**changes), json=json)


class Site:
    def __init__(self, url: str, origin: str) -> None:
        self.url, self.origin = url.rstrip("/"), origin
        self.client = httpx.Client(base_url=self.url, timeout=120, follow_redirects=False)
        self.sign_ins = 0

    def request(self, method: str, path: str, **options) -> httpx.Response:
        self.client.cookies.clear()  # every request carries only what it is given
        return self.client.request(method, path, **options)

    def attempt(self, email: str, password: str, **headers) -> httpx.Response:
        self.sign_ins += 1
        return self.request("POST", "/api/v1/auth/login", json={"email": email, "password": password},
                            headers={"origin": self.origin, **headers})


def pages(site: Site, check: Checks) -> None:
    started = time.monotonic()
    health = site.request("GET", "/api/v1/health")
    check("the service answers", health.status_code == 200 and health.json() == {"status": "ok"},
          f"first answer after {time.monotonic() - started:.1f} s")
    page = site.request("GET", "/")
    h = page.headers
    check("the web client is served", page.status_code == 200 and 'id="root"' in page.text)
    policy = h.get("content-security-policy", "")
    check("strict content policy on the page",
          "default-src 'none'" in policy and "script-src 'self'" in policy and "unsafe" not in policy)
    check("page headers: no sniffing, no framing, referrer kept to this site, no store",
          (h.get("x-content-type-options"), h.get("x-frame-options"), h.get("referrer-policy"),
           h.get("cache-control")) == ("nosniff", "DENY", "same-origin", "no-store"))
    check("HSTS is sent", "max-age=" in h.get("strict-transport-security", ""))
    check("search engines are told not to index", "noindex" in h.get("x-robots-tag", ""))
    check("API answers forbid all content",
          health.headers.get("content-security-policy") == "default-src 'none'; frame-ancestors 'none'")
    asset = page.text.split('src="', 1)[1].split('"', 1)[0] if 'src="' in page.text else "/missing"
    built = site.request("GET", asset)
    check("built files are served and cacheable",
          built.status_code == 200 and "immutable" in built.headers.get("cache-control", ""))
    check("deep links answer with the page", 'id="root"' in site.request("GET", "/admin/users").text)
    check("unknown API paths are not found", site.request("GET", "/api/v1/nothing").status_code == 404)
    check("API documentation is off", '"openapi"' not in site.request("GET", "/openapi.json").text)
    check("no cross-origin access is offered", not any(
        n.startswith("access-control-") for n in site.request(
            "GET", "/api/v1/health", headers={"origin": "https://evil.example"}).headers))
    if site.url.startswith("https://"):
        plain = httpx.get("http://" + site.url.removeprefix("https://") + "/", timeout=60)
        check("plain HTTP is redirected to HTTPS", plain.status_code in (301, 307, 308)
              and plain.headers.get("location", "").startswith("https://"), str(plain.status_code))


def origin_checks(site: Site, check: Checks) -> None:
    body = {"email": EMPLOYEE, "password": "not-the-password"}
    for name, headers in (("missing", {}), ("foreign", {"origin": "https://evil.example"})):
        response = site.request("POST", "/api/v1/auth/login", json=body, headers=headers)
        check(f"sign-in with a {name} Origin is refused",
              (response.status_code, code(response)) == (403, "CSRF_FAILED"))


def sessions(site: Site, check: Checks, admin_password: str, demo_password: str) -> None:
    def sign_in(email: str, password: str) -> Visitor:
        started = time.monotonic()
        response = site.attempt(email, password)
        check(f"sign in as {email}", response.status_code == 200,
              f"{response.status_code}, {time.monotonic() - started:.1f} s")
        if response.status_code != 200:
            raise SystemExit("Cannot continue without signing in.")
        return Visitor(site, response)

    employee = sign_in(EMPLOYEE, demo_password)
    cookie = employee.set_cookie[0]
    parts = {p.strip().lower() for p in cookie.split(";")[1:]}
    check("session cookie is __Host-, Secure, HttpOnly, SameSite=Lax, path /, no Domain or expiry",
          cookie.startswith("__Host-nexora_session=") and {"secure", "httponly", "samesite=lax", "path=/"} <= parts
          and not any(p.startswith(("domain", "max-age", "expires")) for p in parts))
    second = sign_in(EMPLOYEE, demo_password)
    support = sign_in(SUPPORT, demo_password)
    admin = sign_in(ADMIN, admin_password)

    ticket = {"title": "Deployment check", "description": "Raised by the verification script.",
              "priority": "low"}
    for name, changes in (("no CSRF token", {"x_csrf_token": None}),
                          ("a wrong CSRF token", {"x_csrf_token": "x" * 43}),
                          ("another session's CSRF token", {"x_csrf_token": second.csrf}),
                          ("a foreign Origin", {"origin": "https://evil.example"})):
        response = employee.send("POST", "/tickets", ticket, **changes)
        check(f"a change with {name} is refused", (response.status_code, code(response)) == (403, "CSRF_FAILED"))
    response = employee.send("GET", "/tickets", x_session_ref=None)
    check("a request without a session reference is refused", code(response) == "SESSION_MISMATCH")
    response = employee.send("GET", "/tickets", x_session_ref=second.ref)
    check("one session cannot use another's reference", code(response) == "SESSION_MISMATCH")
    check("a request without a cookie is refused",
          employee.send("GET", "/tickets", cookie=None).status_code == 401)

    created = employee.send("POST", "/tickets", ticket)
    check("an employee can raise a ticket", created.status_code == 201, str(created.status_code))
    check("an employee sees only their own tickets", all(
        t["requester"]["id"] == employee.id
        for t in employee.send("GET", "/tickets?page_size=100").json()["items"]))
    other = next((t["id"] for t in admin.send("GET", "/tickets?page_size=100").json()["items"]
                  if t["requester"]["id"] != employee.id), None)
    check("another person's ticket is 404 for an employee",
          other is not None and employee.send("GET", f"/tickets/{other}").status_code == 404)
    for who in (employee, support):
        response = who.send("GET", "/users")
        check(f"{who.role} cannot list accounts", (response.status_code, code(response)) == (403, "FORBIDDEN"))
    accounts = admin.send("GET", "/users?page_size=100")
    check("the administrator can list accounts", accounts.status_code == 200)
    emails = [a["email"] for a in accounts.json()["items"]]
    check("only synthetic accounts exist", bool(emails) and all(e.endswith(".demo@example.com") for e in emails))

    target = next(a["id"] for a in accounts.json()["items"] if a["email"] == EMPLOYEE)
    new = "synthetic-Replacement-1"
    for name, method, path, body, who in (
        ("change a password", "POST", "/auth/change-password",
         {"current_password": demo_password, "new_password": new}, employee),
        ("create an account", "POST", "/users",
         {"email": "x@example.com", "full_name": "X", "role": "admin", "temporary_password": new}, admin),
        ("edit or deactivate an account", "PATCH", f"/users/{target}", {"is_active": False}, admin),
        ("reset a password", "POST", f"/users/{target}/reset-password", {"temporary_password": new}, admin),
    ):
        response = who.send(method, path, body)
        check(f"the demonstration refuses to {name}",
              (response.status_code, code(response)) == (403, "DEMO_RESTRICTED"))

    response = second.send("POST", "/auth/logout")
    check("sign out works", response.status_code == 204, str(response.status_code))
    check("a signed-out session is dead", second.send("GET", "/tickets").status_code == 401)
    check("signing one session out leaves the other", employee.send("GET", "/tickets").status_code == 200)
    for who in (employee, support, admin):
        who.send("POST", "/auth/logout")


def burst(site: Site, check: Checks, demo_password: str) -> None:
    """Four sign-ins at once: the memory and processor peak of the password hashing."""
    def one(email: str) -> tuple[int, float]:
        started = time.monotonic()
        return site.attempt(email, demo_password).status_code, time.monotonic() - started

    with ThreadPoolExecutor(len(BURST)) as threads:
        results = list(threads.map(one, BURST))
    statuses = [status for status, _ in results]
    check("four simultaneous sign-ins are answered", all(s == 200 for s in statuses),
          f"{statuses}, slowest {max(t for _, t in results):.1f} s")
    check("the service is still up", site.request("GET", "/api/v1/health").status_code == 200)


def quick_login(site: Site, check: Checks) -> None:
    """Password-free demonstration sign-in: only the listed roles, with every other control."""
    offered = [a["role"] for a in site.request("GET", "/api/v1/auth/demo-accounts").json()["accounts"]]

    def enter(role: str, **headers) -> httpx.Response:
        if "origin" not in headers:  # a wrong Origin is refused before the attempt is counted
            site.sign_ins += 1
        return site.request("POST", "/api/v1/auth/demo-login", json={"role": role},
                            headers={"origin": site.origin, **headers})

    if not offered:
        response = enter("admin")
        site.sign_ins -= 1  # refused as not there, before the attempt is counted
        check("quick sign-in is off", response.status_code == 404, str(response.status_code))
        return
    check("quick sign-in offers exactly the three roles", offered == ["admin", "it_support", "employee"])
    check("quick sign-in with a foreign Origin is refused",
          code(enter("admin", origin="https://evil.example")) == "CSRF_FAILED")
    visitors = {}
    for role in offered:
        response = enter(role)
        ok = response.status_code == 200 and response.json()["user"]["role"] == role
        check(f"quick sign-in as {role}", ok, str(response.status_code))
        if not ok:
            return
        visitors[role] = Visitor(site, response)
    admin, support, employee = (visitors[role] for role in offered)
    check("only the administrator may list accounts",
          [v.send("GET", "/users").status_code for v in (admin, support, employee)] == [200, 403, 403])
    response = admin.send("POST", f"/users/{employee.id}/reset-password",
                          {"temporary_password": "synthetic-Replacement-1"})
    check("a quick administrator cannot reset a password", code(response) == "DEMO_RESTRICTED")
    check("one session cannot use another's reference",
          code(admin.send("GET", "/tickets", x_session_ref=employee.ref)) == "SESSION_MISMATCH")
    check("signing one visitor out leaves the others",
          employee.send("POST", "/auth/logout").status_code == 204
          and employee.send("GET", "/tickets").status_code == 401
          and admin.send("GET", "/tickets").status_code == 200)
    for visitor in (admin, support):
        visitor.send("POST", "/auth/logout")


def rate_limit(site: Site, check: Checks) -> None:
    """Forged address headers must not buy more attempts. Uses an address that has no account."""
    allowed = SIGN_INS_PER_ADDRESS - site.sign_ins
    accepted, limited_after, edge = 0, None, set()
    for number in range(allowed + 8):
        name = FORGED[number % len(FORGED)]
        value = f"198.51.100.{number + 1}"
        response = site.attempt("nobody@example.com", "not-the-password",
                                **{name: f"for={value}" if name == "forwarded" else value})
        if response.status_code == 429:
            limited_after = accepted
            break
        if response.status_code == 401:
            accepted += 1
        else:
            edge.add(f"{name}: {response.status_code}")
    check("forged address headers do not bypass the sign-in limit",
          limited_after is not None and limited_after <= allowed,
          f"{limited_after} more attempts accepted of at most {allowed}"
          + (f"; refused before the application: {', '.join(sorted(edge))}" if edge else ""))
    for name in FORGED:
        response = site.attempt("nobody@example.com", "not-the-password",
                                **{name: "for=203.0.113.250" if name == "forwarded" else "203.0.113.250"})
        check(f"still limited with a forged {name}", response.status_code != 401, str(response.status_code))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="verify_demo.py")
    parser.add_argument("--url", required=True)
    parser.add_argument("--origin", help="the configured ALLOWED_ORIGIN, if it differs from --url")
    parser.add_argument("--anonymous", action="store_true", help="only the checks that need no account")
    parser.add_argument("--saved", action="store_true",
                        help="read the demo passwords from the saved file instead of asking")
    options = parser.parse_args(argv)
    if options.saved and not options.anonymous:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from scripts.demo_database import saved_passwords

        saved = saved_passwords()
        os.environ["NEXORA_VERIFY_ADMIN_PASSWORD"] = saved["admin"]
        os.environ["NEXORA_VERIFY_DEMO_PASSWORD"] = saved["demo"]
    if not options.anonymous:
        admin_password = os.environ.get("NEXORA_VERIFY_ADMIN_PASSWORD") or getpass("Demo administrator password: ")
        demo_password = os.environ.get("NEXORA_VERIFY_DEMO_PASSWORD") or getpass("Demo accounts password: ")
    site = Site(options.url, options.origin or options.url.rstrip("/"))
    check = Checks()
    try:
        pages(site, check)
        origin_checks(site, check)
        if not options.anonymous:
            sessions(site, check, admin_password, demo_password)
            burst(site, check, demo_password)
        else:
            quick_login(site, check)
        rate_limit(site, check)
    except httpx.HTTPError as error:
        check("the service stayed reachable", False, type(error).__name__)
    scope = " (anonymous checks only)" if options.anonymous else ""
    print(f"\n{'ALL CHECKS PASSED' if not check.failed else f'{check.failed} CHECK(S) FAILED'}{scope}")
    return 1 if check.failed else 0


if __name__ == "__main__":
    sys.exit(main())
