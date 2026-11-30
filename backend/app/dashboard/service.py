"""Ticket counts within the signed-in user's scope.

All numbers come from one grouped statement, so they describe the same moment and always add
up, whatever is changing at the time. The scope is the same filter the ticket list uses.
"""

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import sessionmaker

from app.auth.sessions import Identity
from app.db.models import STATUSES, Ticket
from app.tickets.service import scope_filters


@dataclass(frozen=True)
class Counts:
    by_status: dict[str, int]  # every status, including those with no tickets
    total: int
    unassigned: int | None  # open tickets without an assignee; only for administrators


def ticket_counts(factory: sessionmaker[OrmSession], identity: Identity) -> Counts:
    statement = (
        select(
            Ticket.status,
            func.count(),
            func.count().filter(Ticket.assignee_id.is_(None)),
        )
        .where(*scope_filters(identity.role, identity.user_id))
        .group_by(Ticket.status)
    )
    # A read without locks: one already in flight may complete after a revocation.
    with factory() as db, db.begin():
        rows = {status: (count, without) for status, count, without in db.execute(statement)}

    by_status = {status: rows.get(status, (0, 0))[0] for status in STATUSES}
    return Counts(
        by_status=by_status,
        total=sum(by_status.values()),
        unassigned=rows.get("open", (0, 0))[1] if identity.role == "admin" else None,
    )
