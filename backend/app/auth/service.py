"""Login, logout, password change and the local administrator commands.

Passwords are checked and hashed outside row locks, because hashing is slow. After locking,
the stored hash is compared again, so a change made in the meantime is never overwritten.
"""

import hmac
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import sessionmaker

from app.auth import sessions
from app.auth.passwords import PasswordService, policy_problem
from app.auth.rate_limit import RateLimits
from app.auth.sessions import Identity, NewSession
from app.db.models import Session as UserSession
from app.db.models import User
from app.errors import concurrent_update, csrf_failed, invalid_credentials, invalid_input

MAX_FAILURES = 5
LOCKOUT = timedelta(minutes=15)
ADMIN_GUARD_KEY = 7_310_001  # one fixed advisory lock for administrator and role changes


@dataclass(frozen=True)
class SignedIn:
    user: User
    session: NewSession


def login(
    factory: sessionmaker[OrmSession],
    passwords: PasswordService,
    email: str,
    password: str,
    presented: bytes | None,
) -> SignedIn:
    # A second round only if the stored hash changed while the password was being checked.
    for _ in range(2):
        with factory() as db, db.begin():
            row = db.execute(select(User.id, User.password_hash).where(User.email == email)).one_or_none()
        stored = row.password_hash if row else None
        correct = passwords.verify(stored, password)
        if row is None:
            _match_refused_login(factory, presented)
            break
        new_hash = passwords.hash(password) if correct and passwords.needs_rehash(stored) else None
        stale, result = _finish_login(factory, row.id, stored, correct, new_hash, presented)
        if not stale:
            if result is None:
                break
            return result
    raise invalid_credentials()


def _match_refused_login(factory: sessionmaker[OrmSession], presented: bytes | None) -> None:
    """Database work for an unknown email, like that for a refused known one.

    Refusing a known account locks its row and so commits a transaction that must reach disk.
    Without this, an unknown email would answer measurably faster and reveal which accounts exist.
    """
    with factory() as db, db.begin():
        if presented is not None:
            db.execute(select(UserSession.user_id).where(UserSession.token_hash == presented))
        sessions.lock_user(db, 0, modify=True)  # no such row
        sessions.db_now(db)
        db.execute(select(func.pg_current_xact_id()))  # makes the commit a real one


def _finish_login(factory, user_id, stored, correct, new_hash, presented) -> tuple[bool, SignedIn | None]:
    """Returns (stored hash changed, result). Failure counts are committed before any error."""
    with factory() as db, db.begin():
        owner = None
        if presented is not None:
            owner = db.execute(
                select(UserSession.user_id).where(UserSession.token_hash == presented)
            ).scalar_one_or_none()
        # The target, plus the owner of the presented session, in ascending id order.
        locked = {i: sessions.lock_user(db, i, modify=True) for i in sorted({user_id, owner} - {None})}
        user = locked[user_id]
        if user is None:
            return False, None
        if user.password_hash != stored:
            return True, None
        now = sessions.db_now(db)
        if not user.is_active or (user.locked_until is not None and user.locked_until > now):
            return False, None  # attempts while locked do not extend the lock
        if user.locked_until is not None:  # an earlier lock has run out
            user.failed_login_count, user.locked_until, user.updated_at = 0, None, now
        if not correct:
            user.failed_login_count += 1
            if user.failed_login_count >= MAX_FAILURES:
                user.locked_until = now + LOCKOUT
            user.updated_at = now
            return False, None
        if user.failed_login_count or new_hash:
            user.failed_login_count, user.updated_at = 0, now
            user.password_hash = new_hash or user.password_hash
        if presented is not None:
            sessions.delete_one(db, presented)
        sessions.delete_expired(db, user.id, now)
        return False, SignedIn(user, sessions.create(db, user.id, now))


def demo_login(
    factory: sessionmaker[OrmSession], email: str, role: str, presented: bytes | None
) -> SignedIn:
    """A new session for a demonstration account, without a password.

    The caller decides whether this is allowed at all and which accounts it may name. The
    password lock is neither honoured nor cleared: no password is being guessed here, and
    wrong guesses by one visitor must not shut the others out.
    """
    with factory() as db, db.begin():
        user_id = db.execute(select(User.id).where(User.email == email)).scalar_one_or_none()
        owner = None
        if presented is not None:
            owner = db.execute(
                select(UserSession.user_id).where(UserSession.token_hash == presented)
            ).scalar_one_or_none()
        # In ascending id order, as every writer locks accounts.
        locked = {i: sessions.lock_user(db, i, modify=True) for i in sorted({user_id, owner} - {None})}
        user = locked.get(user_id)
        if user is None or not user.is_active or user.role != role or user.must_change_password:
            raise invalid_credentials()
        now = sessions.db_now(db)
        if presented is not None:
            sessions.delete_one(db, presented)
        sessions.delete_expired(db, user.id, now)
        return SignedIn(user, sessions.create(db, user.id, now))


def logout(factory: sessionmaker[OrmSession], identity: Identity, csrf_token: str) -> None:
    with factory() as db, db.begin():
        # FOR NO KEY UPDATE, so that logout waits for this user's changes already in flight.
        _, session, _ = sessions.revalidate(db, identity, modify=True)
        if not hmac.compare_digest(session.csrf_token.encode(), csrf_token.encode()):
            raise csrf_failed()
        sessions.delete_one(db, identity.token_hash)


def change_password(
    factory: sessionmaker[OrmSession],
    passwords: PasswordService,
    limits: RateLimits,
    identity: Identity,
    current: str,
    new: str,
) -> SignedIn:
    problem = policy_problem(new)
    if problem:
        raise invalid_input("new_password", problem)
    if new == current:
        raise invalid_input("new_password", "Must differ from the current password")

    # Counted before checking, so parallel guesses cannot all slip under the limit.
    attempt = limits.password.acquire(identity.user_id)
    wrong = False
    try:
        # A second round only if the stored hash changed while it was being checked: a sign-in
        # elsewhere may have rehashed the same password. A reset or deactivation removes the
        # session instead, so revalidation refuses it.
        for _ in range(2):
            with factory() as db, db.begin():
                stored = db.execute(
                    select(User.password_hash).where(User.id == identity.user_id)
                ).scalar_one_or_none()
            if not passwords.verify(stored, current):
                wrong = True
                raise invalid_credentials()
            new_hash = passwords.hash(new)
            with factory() as db, db.begin():
                user, _, now = sessions.revalidate(db, identity, modify=True)
                if user.password_hash == stored:
                    user.password_hash, user.must_change_password, user.updated_at = new_hash, False, now
                    sessions.delete_all(db, user.id)
                    return SignedIn(user, sessions.create(db, user.id, now))
        raise concurrent_update()
    finally:
        if not wrong:  # right password, or the check never finished
            limits.password.release(identity.user_id, attempt)


# Local administrator commands (python -m app.cli). No HTTP route reaches these.


class AdminError(RuntimeError):
    """A refused administrator command. The message is safe to show."""


def _check_new_admin_password(password: str) -> None:
    problem = policy_problem(password)
    if problem:
        raise AdminError(f"Password: {problem}")


def create_first_admin(
    factory: sessionmaker[OrmSession],
    passwords: PasswordService,
    email: str,
    full_name: str,
    password: str,
) -> int:
    _check_new_admin_password(password)
    new_hash = passwords.hash(password)
    with factory() as db, db.begin():
        db.execute(select(func.pg_advisory_xact_lock(ADMIN_GUARD_KEY)))
        admins = db.execute(
            select(func.count()).select_from(User).where(User.role == "admin", User.is_active)
        ).scalar_one()
        if admins:
            raise AdminError("An active administrator already exists")
        if db.execute(select(User.id).where(User.email == email)).first():
            raise AdminError("That email address is already in use")
        user = User(
            email=email, full_name=full_name, password_hash=new_hash, role="admin",
            must_change_password=False,
        )
        db.add(user)
        db.flush()
        return user.id


def reset_admin_password(
    factory: sessionmaker[OrmSession], passwords: PasswordService, email: str, password: str
) -> int:
    """Set a temporary password for an active administrator, unlock it and revoke its sessions."""
    _check_new_admin_password(password)
    with factory() as db, db.begin():
        row = db.execute(
            select(User.id, User.password_hash).where(
                User.email == email, User.role == "admin", User.is_active
            )
        ).one_or_none()
    if row is None:
        raise AdminError("No active administrator has that email address")
    if passwords.verify(row.password_hash, password):
        raise AdminError("Password: Must differ from the current password")
    new_hash = passwords.hash(password)
    with factory() as db, db.begin():
        user = sessions.lock_user(db, row.id, modify=True)
        if user is None or user.role != "admin" or not user.is_active or user.password_hash != row.password_hash:
            raise AdminError("The account changed while the command ran; run it again")
        now = sessions.db_now(db)
        user.password_hash, user.must_change_password = new_hash, True
        user.failed_login_count, user.locked_until, user.updated_at = 0, None, now
        sessions.delete_all(db, user.id)
    return row.id
