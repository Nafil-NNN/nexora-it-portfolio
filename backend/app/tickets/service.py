"""Tickets: create, read, assign and change status.

Scope is applied in SQL: employees see tickets they requested, IT support those assigned to
them, administrators all. A ticket outside the scope looks exactly like one that does not exist.

Every change locks users in ascending id order (the actor and any current or new assignee),
rechecks the actor's session and role, then locks the ticket. If the ticket's assignee or
version moved in between, the answer is a version conflict rather than locking more users.
Each committed change raises the version by one and writes exactly one event.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Select, func, select, true
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import aliased, sessionmaker

from app.auth import sessions
from app.auth.sessions import Identity
from app.db.models import Ticket, TicketEvent, User
from app.errors import conflict, forbidden, invalid_input, not_found, password_change_required

# (from, to) -> (roles allowed, note required). Any other pair is not a transition.
TRANSITIONS: dict[tuple[str, str], tuple[tuple[str, ...], bool]] = {
    ("open", "in_progress"): (("it_support", "admin"), False),
    ("in_progress", "resolved"): (("it_support", "admin"), True),
    ("resolved", "closed"): (("admin",), False),
    ("resolved", "in_progress"): (("it_support", "admin"), True),
    ("closed", "open"): (("admin",), True),
    ("open", "closed"): (("admin",), True),
}


@dataclass(frozen=True)
class Person:
    id: int
    full_name: str


@dataclass(frozen=True)
class TicketView:
    """A ticket as the API shows it. History and notes are not included."""

    id: int
    title: str
    description: str
    priority: str
    status: str
    requester: Person
    assignee: Person | None
    version: int
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None
    closed_at: datetime | None


def _version_conflict() -> Exception:
    return conflict("VERSION_CONFLICT", "Ticket changed; reload and retry")


def scope_filters(role: str, user_id: int) -> list:
    """Which tickets a user may see. Used by the ticket reads and the dashboard."""
    if role == "admin":
        return []
    if role == "it_support":
        return [Ticket.assignee_id == user_id]
    return [Ticket.requester_id == user_id]


def _with_people(tickets) -> tuple[Select, type, type]:
    """Select the given ticket entity together with the requester's and assignee's names."""
    requester, assignee = aliased(User), aliased(User)
    query = (
        select(tickets, requester.full_name, assignee.full_name)
        .join(requester, requester.id == tickets.requester_id)
        .outerjoin(assignee, assignee.id == tickets.assignee_id)
    )
    return query, requester, assignee


def _view(ticket: Ticket, requester_name: str, assignee_name: str | None) -> TicketView:
    return TicketView(
        id=ticket.id, title=ticket.title, description=ticket.description, priority=ticket.priority,
        status=ticket.status, requester=Person(ticket.requester_id, requester_name),
        assignee=None if ticket.assignee_id is None else Person(ticket.assignee_id, assignee_name),
        version=ticket.version, created_at=ticket.created_at, updated_at=ticket.updated_at,
        resolved_at=ticket.resolved_at, closed_at=ticket.closed_at,
    )


def _read(db: OrmSession, ticket_id: int, *filters) -> TicketView:
    query, _, _ = _with_people(Ticket)
    row = db.execute(
        query.where(Ticket.id == ticket_id, *filters).execution_options(populate_existing=True)
    ).one_or_none()
    if row is None:
        raise not_found()
    return _view(*row)


# Reads. No locks: a read already in flight may complete after a revocation.


def get_ticket(factory: sessionmaker[OrmSession], identity: Identity, ticket_id: int) -> TicketView:
    with factory() as db, db.begin():
        return _read(db, ticket_id, *scope_filters(identity.role, identity.user_id))


def list_tickets(
    factory: sessionmaker[OrmSession],
    identity: Identity,
    *,
    status: str | None,
    priority: str | None,
    page: int,
    page_size: int,
) -> tuple[list[TicketView], int]:
    filters = scope_filters(identity.role, identity.user_id)
    if status is not None:
        filters.append(Ticket.status == status)
    if priority is not None:
        filters.append(Ticket.priority == priority)
    page_rows = (
        select(Ticket).where(*filters)
        .order_by(Ticket.created_at.desc(), Ticket.id.desc())
        .limit(page_size).offset((page - 1) * page_size)
        .subquery()
    )
    totals = select(func.count().label("total")).select_from(Ticket).where(*filters).subquery()
    row, requester, assignee = aliased(Ticket, page_rows), aliased(User), aliased(User)
    # One statement, so one snapshot: the total always agrees with the items.
    statement = (
        select(totals.c.total, row, requester.full_name, assignee.full_name)
        .select_from(totals)
        .outerjoin(row, true())
        .outerjoin(requester, requester.id == page_rows.c.requester_id)
        .outerjoin(assignee, assignee.id == page_rows.c.assignee_id)
        .order_by(page_rows.c.created_at.desc(), page_rows.c.id.desc())
    )
    with factory() as db, db.begin():
        rows = db.execute(statement).all()
    items = [_view(ticket, by, to) for _, ticket, by, to in rows if ticket is not None]
    return items, rows[0][0]


# Changes.


def _require(actor: User, *roles: str) -> None:
    """Checked on the locked row: the account may have changed since the request started."""
    if actor.must_change_password:
        raise password_change_required()
    if actor.role not in roles:
        raise forbidden()


def create_ticket(
    factory: sessionmaker[OrmSession],
    identity: Identity,
    *,
    title: str,
    description: str,
    priority: str,
) -> TicketView:
    with factory() as db, db.begin():
        actor, _, now = sessions.revalidate(db, identity, modify=False)
        _require(actor, "employee")
        ticket = Ticket(
            title=title, description=description, priority=priority, status="open",
            requester_id=actor.id, version=1, created_at=now, updated_at=now,
        )
        db.add(ticket)
        db.flush()
        db.add(TicketEvent(
            ticket_id=ticket.id, actor_id=actor.id, event_type="created", to_status="open",
            ticket_version=1, created_at=now,
        ))
        db.flush()
        return _read(db, ticket.id)


def _lock_ticket(
    db: OrmSession,
    identity: Identity,
    ticket_id: int,
    roles: tuple[str, ...],
    *,
    new_assignee: int | None = None,
) -> tuple[User, Ticket, datetime]:
    """Lock users, recheck the actor, lock the ticket and check the actor may see it."""
    seen = db.execute(
        select(Ticket.assignee_id, Ticket.version).where(Ticket.id == ticket_id)
    ).one_or_none()
    involved = {new_assignee, seen.assignee_id if seen else None} - {None}
    actor, session, _ = sessions.revalidate(db, identity, modify=False, shared=tuple(involved))
    _require(actor, *roles)
    if seen is None:
        raise not_found()
    ticket = db.execute(
        select(Ticket).where(Ticket.id == ticket_id).with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    # One clock reading after all locks, used for everything written. The wait for the ticket
    # may have outlasted the session.
    now = sessions.now_after_waiting(db, session)
    if ticket is None or (actor.role == "it_support" and ticket.assignee_id != actor.id):
        raise not_found()
    if (ticket.assignee_id, ticket.version) != (seen.assignee_id, seen.version):
        raise _version_conflict()  # never lock further users after a ticket
    return actor, ticket, now


def _record(db, ticket: Ticket, actor: User, now: datetime, event_type: str, **before_and_note) -> None:
    ticket.version += 1
    ticket.updated_at = now
    db.add(TicketEvent(
        ticket_id=ticket.id, actor_id=actor.id, event_type=event_type, to_status=ticket.status,
        to_assignee_id=ticket.assignee_id, ticket_version=ticket.version, created_at=now,
        **before_and_note,
    ))
    db.flush()


def assign_ticket(
    factory: sessionmaker[OrmSession],
    identity: Identity,
    ticket_id: int,
    *,
    assignee_id: int | None,
    version: int,
) -> TicketView:
    with factory() as db, db.begin():
        actor, ticket, now = _lock_ticket(
            db, identity, ticket_id, ("admin",), new_assignee=assignee_id
        )
        if version != ticket.version:
            raise _version_conflict()
        if ticket.status == "closed":
            raise conflict("TICKET_CLOSED", "A closed ticket cannot be reassigned")
        if assignee_id == ticket.assignee_id:
            raise invalid_input("assignee_id", "This would not change the assignee")
        before = {"from_status": ticket.status, "from_assignee_id": ticket.assignee_id}

        if assignee_id is None:
            if ticket.status == "resolved":
                raise conflict("ASSIGNEE_REQUIRED", "A resolved ticket keeps an assignee")
            ticket.assignee_id, ticket.status = None, "open"
            _record(db, ticket, actor, now, "unassigned", **before)
        else:
            if assignee_id == ticket.requester_id:
                raise conflict("ASSIGNEE_IS_REQUESTER", "A requester cannot work on their own ticket")
            assignee = db.get(User, assignee_id)  # locked FOR SHARE above
            if assignee is None or assignee.role != "it_support":
                raise invalid_input("assignee_id", "Must be an IT support user")
            if not assignee.is_active:
                raise conflict("ASSIGNEE_INACTIVE", "That account is not active")
            ticket.assignee_id = assignee_id
            _record(db, ticket, actor, now, "assigned", **before)
        return _read(db, ticket.id)


def change_status(
    factory: sessionmaker[OrmSession],
    identity: Identity,
    ticket_id: int,
    *,
    status: str,
    version: int,
    note: str | None,
) -> TicketView:
    with factory() as db, db.begin():
        actor, ticket, now = _lock_ticket(db, identity, ticket_id, ("it_support", "admin"))
        if version != ticket.version:
            raise _version_conflict()
        rule = TRANSITIONS.get((ticket.status, status))
        if rule is None:
            raise conflict("INVALID_TRANSITION", "That status change is not possible")
        roles, note_required = rule
        if actor.role not in roles:
            raise forbidden()
        if note_required and note is None:
            raise invalid_input("note", "Give a reason or resolution note")

        if status == "in_progress":  # starting or reopening needs someone who can work on it
            if ticket.assignee_id is None:
                raise conflict("ASSIGNEE_REQUIRED", "Assign the ticket first")
            assignee = db.get(User, ticket.assignee_id)  # locked FOR SHARE above
            if not assignee.is_active or assignee.role != "it_support":
                raise conflict("ASSIGNEE_INACTIVE", "The assignee is not active IT support")

        before = {"from_status": ticket.status, "from_assignee_id": ticket.assignee_id, "note": note}
        reopening_closed = ticket.status == "closed"
        ticket.status = status
        if status == "in_progress":
            ticket.resolved_at = None
        elif status == "resolved":
            ticket.resolved_at = now
        elif status == "closed":
            ticket.closed_at = now
        if reopening_closed:  # back to the queue, for assignment again
            ticket.assignee_id, ticket.resolved_at, ticket.closed_at = None, None, None
        _record(db, ticket, actor, now, "status_changed", **before)
        return _read(db, ticket.id)
