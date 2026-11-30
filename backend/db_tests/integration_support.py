"""Helpers for the integration tests: a browser that only uses the HTTP API."""

import json

from sqlalchemy import select

from app.auth import service
from app.db.models import Ticket, TicketEvent
from db_tests import auth_support as a

API = "/api/v1"
ADMIN_PASSWORD = "synthetic-admin-password-1"
TEMPORARY = "synthetic-temporary-1"
OWN = "synthetic-own-password-1"


class Visitor:
    """One browser. Keeps its cookie, CSRF token and session reference the way a front end must."""

    def __init__(self, app, email: str = "", address: str = "testclient"):
        self.app, self.email, self.csrf, self.ref, self.user = app, email, "", "", None
        self.http = a.client(app, address)

    def sign_in(self, password: str, expect: int = 200):
        response = a.post_login(self.http, self.email, password)
        assert response.status_code == expect, response.text
        if expect == 200:
            self._remember(response.json())
        return response

    def _remember(self, body: dict) -> None:
        self.csrf, self.user, self.ref = body["csrf_token"], body["user"], body["session_ref"]
        self.http.headers["x-session-ref"] = self.ref

    @property
    def id(self) -> int:
        return self.user["id"]

    def headers(self) -> dict:
        return {"origin": a.ORIGIN, "x-csrf-token": self.csrf, "x-session-ref": self.ref}

    def get(self, path: str, expect: int = 200):
        response = self.http.get(API + path)
        assert response.status_code == expect, f"GET {path}: {response.status_code} {response.text[:200]}"
        return response.json() if response.content else None

    def send(self, method: str, path: str, body: dict | None = None, expect: int = 200):
        response = self.http.request(method, API + path, json=body, headers=self.headers())
        assert response.status_code == expect, \
            f"{method} {path}: {response.status_code} {response.text[:200]}"
        return response.json() if response.content else None

    def change_password(self, current: str, new: str) -> None:
        self._remember(self.send("POST", "/auth/change-password",
                                 {"current_password": current, "new_password": new}))

    def logout(self) -> None:
        self.send("POST", "/auth/logout", expect=204)


def first_admin(app, email: str = "boss@example.com") -> Visitor:
    """The way a real installation starts: the local command's service, then sign-in."""
    service.create_first_admin(app.state.db, app.state.passwords, email, "Synthetic Boss", ADMIN_PASSWORD)
    admin = Visitor(app, email)
    admin.sign_in(ADMIN_PASSWORD)
    return admin


def new_account(admin: Visitor, email: str, role: str) -> int:
    return admin.send("POST", "/users", {"email": email, "full_name": f"Synthetic {role}", "role": role,
                                         "temporary_password": TEMPORARY}, expect=201)["id"]


def onboard(app, admin: Visitor, email: str, role: str) -> Visitor:
    """Created by the administrator, then signed in and past the forced password change."""
    new_account(admin, email, role)
    person = Visitor(app, email)
    person.sign_in(TEMPORARY)
    person.change_password(TEMPORARY, OWN)
    return person


def history(app, ticket_id: int) -> list[tuple]:
    with app.state.db() as db, db.begin():
        rows = db.execute(select(TicketEvent.__table__).where(TicketEvent.ticket_id == ticket_id)
                          .order_by(TicketEvent.ticket_version)).all()
    return [(e.ticket_version, e.event_type, e.from_status, e.to_status, e.from_assignee_id,
             e.to_assignee_id, e.actor_id) for e in rows]


def stored_counts(app, *, requester=None, assignee=None) -> dict:
    """Counts worked out from the raw rows, independently of the application's queries."""
    with app.state.db() as db, db.begin():
        rows = db.execute(select(Ticket.status, Ticket.requester_id, Ticket.assignee_id)).all()
    if requester is not None:
        rows = [r for r in rows if r.requester_id == requester]
    if assignee is not None:
        rows = [r for r in rows if r.assignee_id == assignee]
    by_status = {s: sum(r.status == s for r in rows) for s in ("open", "in_progress", "resolved", "closed")}
    result = {"by_status": by_status, "total": len(rows)}
    if requester is None and assignee is None:
        result["unassigned"] = sum(r.status == "open" and r.assignee_id is None for r in rows)
    return result


def audit_records(app) -> list[dict]:
    directory = app.state.settings.audit_log_dir
    return [json.loads(line) for path in sorted(directory.glob("audit-*.jsonl"))
            for line in path.read_text(encoding="ascii").splitlines()]
