"""Administrator user management. There is no deletion: accounts are deactivated.

Lock order: the admin guard, then user rows in ascending id, then ticket rows
in ascending id, then session deletions and event inserts. Every change revalidates the acting
administrator after the locks are held. Passwords are hashed before locking.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import aliased
from sqlalchemy.orm import sessionmaker

from app.auth import sessions
from app.auth.passwords import PasswordService, policy_problem
from app.auth.service import ADMIN_GUARD_KEY
from app.auth.sessions import Identity
from app.db.models import Ticket, TicketEvent, User
from app.errors import (
    concurrent_update,
    conflict,
    forbidden,
    invalid_input,
    not_found,
    password_change_required,
)

ACTIVE_WORK = ("open", "in_progress")


@dataclass(frozen=True)
class Changes:
    """What an update asks for. None means "leave as it is"."""

    full_name: str | None = None
    role: str | None = None
    is_active: bool | None = None
    temporary_password: str | None = None


def _self_change() -> Exception:
    return conflict("SELF_CHANGE_FORBIDDEN", "You cannot do this to your own account")


def _require_admin(actor: User) -> None:
    """Checked on the locked row: the role may have changed since the request started."""
    if actor.must_change_password:
        raise password_change_required()
    if actor.role != "admin":
        raise forbidden()


def ensure_admin_remains(db: OrmSession, leaving_id: int) -> None:
    """Refuse to remove the last active administrator. Call while holding the admin guard."""
    others = db.execute(
        select(func.count()).select_from(User)
        .where(User.role == "admin", User.is_active, User.id != leaving_id)
    ).scalar_one()
    if not others:
        raise conflict("LAST_ADMIN", "At least one active administrator must remain")


def _temporary_password_hash(passwords: PasswordService, password: str) -> str:
    """Check the length rules and hash. Deliberately not compared with the current password:
    any difference in the answer would confirm a guess of it. The user must
    still choose a different password at the next sign-in.
    """
    problem = policy_problem(password)
    if problem:
        raise invalid_input("temporary_password", problem)
    return passwords.hash(password, administrative=True)


def _stored_hash(factory: sessionmaker[OrmSession], user_id: int) -> str:
    with factory() as db, db.begin():
        stored = db.execute(select(User.password_hash).where(User.id == user_id)).scalar_one_or_none()
    if stored is None:
        raise not_found()
    return stored


# Reads. No locks: a read already in flight may complete after a revocation.


def get_user(factory: sessionmaker[OrmSession], user_id: int) -> User:
    with factory() as db, db.begin():
        user = db.get(User, user_id)
    if user is None:
        raise not_found()
    return user


def list_users(
    factory: sessionmaker[OrmSession],
    *,
    role: str | None,
    is_active: bool | None,
    page: int,
    page_size: int,
) -> tuple[list[User], int]:
    filters = []
    if role is not None:
        filters.append(User.role == role)
    if is_active is not None:
        filters.append(User.is_active.is_(is_active))
    page_rows = (
        select(User).where(*filters)
        .order_by(User.created_at.desc(), User.id.desc())
        .limit(page_size).offset((page - 1) * page_size)
        .subquery()
    )
    totals = select(func.count().label("total")).select_from(User).where(*filters).subquery()
    row = aliased(User, page_rows)
    # One statement sees one snapshot, so the total always agrees with the items. The outer
    # join keeps the total when the page is empty.
    statement = (
        select(totals.c.total, row)
        .select_from(totals)
        .outerjoin(row, true())
        .order_by(page_rows.c.created_at.desc(), page_rows.c.id.desc())
    )
    with factory() as db, db.begin():
        rows = db.execute(statement).all()
    return [user for _, user in rows if user is not None], rows[0][0]


# Changes.


def create_user(
    factory: sessionmaker[OrmSession],
    passwords: PasswordService,
    identity: Identity,
    *,
    email: str,
    full_name: str,
    role: str,
    temporary_password: str,
) -> User:
    password_hash = _temporary_password_hash(passwords, temporary_password)
    try:
        with factory() as db, db.begin():
            actor, _, now = sessions.revalidate(db, identity, modify=False)
            _require_admin(actor)
            user = User(
                email=email, full_name=full_name, role=role, password_hash=password_hash,
                must_change_password=True, created_at=now, updated_at=now,
            )
            db.add(user)
            db.flush()
            db.refresh(user)
            return user
    except IntegrityError as error:
        if getattr(error.orig.diag, "constraint_name", None) == "uq_users_email":
            raise conflict("EMAIL_IN_USE", "That email address is already in use") from None
        raise


def _lock_active_tickets(db: OrmSession, assignee_id: int) -> list[Ticket]:
    """The assignee's open and in-progress tickets, locked in ascending id order."""
    return list(
        db.execute(
            select(Ticket)
            .where(Ticket.assignee_id == assignee_id, Ticket.status.in_(ACTIVE_WORK))
            .order_by(Ticket.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalars()
    )


def _unassign(db: OrmSession, tickets: list[Ticket], actor_id: int, now: datetime) -> None:
    """Return tickets to the open queue: one new version and one event for each."""
    for ticket in tickets:
        from_status, from_assignee = ticket.status, ticket.assignee_id
        ticket.status, ticket.assignee_id = "open", None
        ticket.version += 1
        ticket.updated_at = now
        db.add(
            TicketEvent(
                ticket_id=ticket.id, actor_id=actor_id, event_type="unassigned",
                from_status=from_status, to_status="open",
                from_assignee_id=from_assignee, to_assignee_id=None,
                ticket_version=ticket.version, created_at=now,
            )
        )


def update_user(
    factory: sessionmaker[OrmSession],
    passwords: PasswordService,
    identity: Identity,
    user_id: int,
    changes: Changes,
) -> tuple[User, tuple[str, ...]]:
    """Return the account and the audit actions that happened (none if nothing changed)."""
    if user_id == identity.user_id and (
        changes.is_active is False
        or changes.role not in (None, "admin")
        or changes.temporary_password is not None
    ):
        raise _self_change()

    stored = new_hash = None
    if changes.temporary_password is not None:
        # Refused early so that no hashing slot is used for a request that cannot succeed.
        current = get_user(factory, user_id)
        if current.is_active or changes.is_active is not True:
            raise invalid_input("temporary_password", "Allowed only when reactivating an account")
        stored = current.password_hash
        new_hash = _temporary_password_hash(passwords, changes.temporary_password)

    with factory() as db, db.begin():
        if changes.role is not None or changes.is_active is not None:
            # Taken before any row lock, so that two administrator changes run one after another.
            db.execute(select(func.pg_advisory_xact_lock(ADMIN_GUARD_KEY)))
        itself = user_id == identity.user_id
        actor, session, now = sessions.revalidate(
            db, identity, modify=itself, targets=() if itself else (user_id,)
        )
        _require_admin(actor)
        user = db.get(User, user_id)
        if user is None:
            raise not_found()

        role = changes.role or user.role
        active = user.is_active if changes.is_active is None else changes.is_active
        role_changed = role != user.role
        deactivating = user.is_active and not active
        reactivating = active and not user.is_active

        if reactivating and new_hash is None:
            raise invalid_input("temporary_password", "Required when reactivating an account")
        if new_hash is not None and not reactivating:
            raise invalid_input("temporary_password", "Allowed only when reactivating an account")
        if new_hash is not None and user.password_hash != stored:
            raise concurrent_update()
        if user.role == "admin" and user.is_active and (role != "admin" or not active):
            ensure_admin_remains(db, user.id)

        tickets: list[Ticket] = []
        if user.role == "it_support" and (role != "it_support" or not active):
            tickets = _lock_active_tickets(db, user.id)
            # One clock reading after all locks, used for everything written below. The wait
            # for the tickets may have outlasted the session.
            now = sessions.now_after_waiting(db, session)

        name_changed = changes.full_name is not None and changes.full_name != user.full_name
        if not (name_changed or role_changed or deactivating or reactivating):
            return user, ()  # nothing to change: no new timestamp, no sign-out

        _unassign(db, tickets, actor.id, now)
        if name_changed:
            user.full_name = changes.full_name
        user.role, user.is_active, user.updated_at = role, active, now
        if deactivating:
            user.deactivated_at = now
        if reactivating:
            user.deactivated_at = None
            user.password_hash, user.must_change_password = new_hash, True
            user.failed_login_count, user.locked_until = 0, None
        if role_changed or deactivating or reactivating:
            sessions.delete_all(db, user.id)
        happened = (
            ("user.update", name_changed),
            ("user.role_change", role_changed),
            ("user.deactivate", deactivating),
            ("user.reactivate", reactivating),
        )
        return user, tuple(action for action, done in happened if done)


def reset_password(
    factory: sessionmaker[OrmSession],
    passwords: PasswordService,
    identity: Identity,
    user_id: int,
    temporary_password: str,
) -> None:
    """Set a temporary password, unlock the account and end all of its sessions."""
    if user_id == identity.user_id:
        raise _self_change()
    stored = _stored_hash(factory, user_id)
    new_hash = _temporary_password_hash(passwords, temporary_password)
    with factory() as db, db.begin():
        actor, _, now = sessions.revalidate(db, identity, modify=False, targets=(user_id,))
        _require_admin(actor)
        user = db.get(User, user_id)
        if user is None:
            raise not_found()
        if user.password_hash != stored:
            raise concurrent_update()  # changed meanwhile: do not overwrite it blindly
        user.password_hash, user.must_change_password = new_hash, True
        user.failed_login_count, user.locked_until, user.updated_at = 0, None, now
        sessions.delete_all(db, user.id)
