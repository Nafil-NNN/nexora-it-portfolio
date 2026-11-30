"""Helpers for the user management tests: an administrator, synthetic tickets and ticket history."""

from sqlalchemy import select

from app.db.models import Ticket, TicketEvent, User
from app.auth import sessions
from db_tests import auth_support as a

USERS = "/api/v1/users"
TEMPORARY = "synthetic-temporary-1"


def admin(app) -> tuple[int, a.SignedIn]:
    user_id, email = a.make_user(app, role="admin")
    return user_id, a.SignedIn(app, email)


def code(response) -> str:
    return response.json()["error"]["code"]


def create(browser, **changes):
    body = {"email": "created@example.com", "full_name": "Created Person", "role": "employee",
            "temporary_password": TEMPORARY} | changes
    return browser.http.post(USERS, json=body, headers=browser.headers())


def patch(browser, user_id, **body):
    return browser.http.patch(f"{USERS}/{user_id}", json=body, headers=browser.headers())


def reset(browser, user_id, password=TEMPORARY):
    return browser.http.post(f"{USERS}/{user_id}/reset-password",
                             json={"temporary_password": password}, headers=browser.headers())


def count_users(app) -> int:
    with app.state.db() as db, db.begin():
        return len(db.execute(select(User.id)).all())


def active_admins(app) -> list[int]:
    with app.state.db() as db, db.begin():
        return list(db.execute(select(User.id).where(User.role == "admin", User.is_active)).scalars())


def make_ticket(app, requester: int, status: str = "open", assignee: int | None = None) -> int:
    with app.state.db() as db, db.begin():
        now = sessions.db_now(db)
        ticket = Ticket(
            title=f"Synthetic {status} ticket", description="Synthetic ticket for a test.",
            priority="medium", requester_id=requester, assignee_id=assignee, status=status,
            created_at=now, updated_at=now,
            resolved_at=now if status in ("resolved", "closed") and assignee else None,
            closed_at=now if status == "closed" else None,
        )
        db.add(ticket)
        db.flush()
        return ticket.id


def ticket(app, ticket_id: int):
    with app.state.db() as db, db.begin():
        return db.execute(select(Ticket.__table__).where(Ticket.id == ticket_id)).one()


def events(app, ticket_id: int | None = None):
    query = select(TicketEvent.__table__).order_by(TicketEvent.ticket_id, TicketEvent.ticket_version)
    if ticket_id is not None:
        query = query.where(TicketEvent.ticket_id == ticket_id)
    with app.state.db() as db, db.begin():
        return db.execute(query).all()
