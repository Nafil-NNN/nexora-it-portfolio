"""Helpers for the ticket tests: signed-in people, API calls and a history consistency check."""

from dataclasses import dataclass

from sqlalchemy import select

from app.db.models import Ticket, TicketEvent, User
from db_tests import auth_support as a

TICKETS = "/api/v1/tickets"
GOOD = {"title": "Laptop cannot join Wi-Fi", "description": "Demo: fails after restart.",
        "priority": "medium"}


@dataclass
class Person:
    id: int
    email: str
    browser: a.SignedIn

    @property
    def http(self):
        return self.browser.http

    def headers(self, **changes):
        return self.browser.headers(**changes)

    def get(self, ticket_id):
        return self.http.get(f"{TICKETS}/{ticket_id}")

    def listing(self, query=""):
        return self.http.get(TICKETS + query)

    def create(self, **changes):
        return self.http.post(TICKETS, json=GOOD | changes, headers=self.headers())

    def assign(self, ticket_id, assignee_id, version):
        return self.http.put(f"{TICKETS}/{ticket_id}/assignee",
                             json={"assignee_id": assignee_id, "version": version}, headers=self.headers())

    def status(self, ticket_id, status, version, note=None):
        return self.http.post(f"{TICKETS}/{ticket_id}/status",
                              json={"status": status, "version": version, "note": note},
                              headers=self.headers())


def person(app, role, **changes) -> Person:
    user_id, email = a.make_user(app, role=role, **changes)
    return Person(user_id, email, a.SignedIn(app, email))


@dataclass
class Team:
    app: object
    employee: Person
    support: Person
    admin: Person

    def ticket(self, status="open", assigned=None) -> dict:
        """A ticket brought to `status` through the API. Open ones are unassigned by default."""
        assigned = status != "open" if assigned is None else assigned
        response = self.employee.create()
        assert response.status_code == 201, response.text
        current = response.json()
        steps = {"open": [], "in_progress": ["in_progress"], "resolved": ["in_progress", "resolved"],
                 "closed": ["in_progress", "resolved", "closed"]}[status]
        if assigned:
            current = ok(self.admin.assign(current["id"], self.support.id, current["version"]))
        for step in steps:
            note = None if step == "in_progress" else f"Synthetic note for {step}"
            current = ok(self.admin.status(current["id"], step, current["version"], note))
        return current


def ok(response) -> dict:
    assert response.status_code in (200, 201), response.text
    return response.json()


def team(app) -> Team:
    return Team(app, person(app, "employee"), person(app, "it_support"), person(app, "admin"))


def code(response) -> str:
    return response.json()["error"]["code"]


def row(app, ticket_id):
    with app.state.db() as db, db.begin():
        return db.execute(select(Ticket.__table__).where(Ticket.id == ticket_id)).one()


def events(app, ticket_id=None):
    query = select(TicketEvent.__table__).order_by(TicketEvent.ticket_id, TicketEvent.ticket_version)
    if ticket_id is not None:
        query = query.where(TicketEvent.ticket_id == ticket_id)
    with app.state.db() as db, db.begin():
        return db.execute(query).all()


def counts(app):
    with app.state.db() as db, db.begin():
        return len(db.execute(select(Ticket.id)).all()), len(db.execute(select(TicketEvent.id)).all())


def assert_history_is_consistent(app) -> None:
    """For tickets created through the API: one event per version, each continuing the last."""
    with app.state.db() as db, db.begin():
        tickets = db.execute(select(Ticket.__table__)).all()
        support = {u.id for u in db.execute(
            select(User.id).where(User.role == "it_support", User.is_active)).all()}
    for ticket in tickets:
        if ticket.status in ("open", "in_progress") and ticket.assignee_id is not None:
            assert ticket.assignee_id in support, f"ticket {ticket.id}: active work on a non-support account"
        history = events(app, ticket.id)
        assert [e.ticket_version for e in history] == list(range(1, ticket.version + 1)), ticket.id
        assert history[0].event_type == "created"
        for before, after in zip(history, history[1:]):
            assert (after.from_status, after.from_assignee_id) == (before.to_status, before.to_assignee_id)
            assert after.created_at >= before.created_at
        assert (history[-1].to_status, history[-1].to_assignee_id) == (ticket.status, ticket.assignee_id)
        assert history[-1].created_at == ticket.updated_at
