"""Server-side sessions, row locks and revalidation.

Locking rules, enforced by using these functions:
- Users are locked in ascending id order, before anything else.
- A session row is deleted only while its owner's user row is locked FOR NO KEY UPDATE.
- A state-changing request locks its actor (at least FOR SHARE) and only then re-reads its session.
All times come from the database clock, read after the locks are held.
"""

import base64
import binascii
import hashlib
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import sessionmaker

from app.db.models import Session as UserSession
from app.db.models import User
from app.errors import unauthenticated

IDLE_TIMEOUT = timedelta(minutes=30)
ABSOLUTE_TIMEOUT = timedelta(hours=8)
TOUCH_AFTER = timedelta(minutes=1)

TOKEN_BYTES = 32
COOKIE_LENGTH = 43  # 32 bytes in unpadded URL-safe base64
# Keeps this use of the hash apart from any other. Changing it changes every reference.
SESSION_REF_DOMAIN = b"nexora/session-ref/v1\x00"


def session_ref(token_hash: bytes) -> str:
    """The name a client uses for one session: 43 characters of unpadded URL-safe base64.

    It grants nothing: the cookie is still needed, and for changes the CSRF token. It cannot be
    turned back into the token hash or the cookie. It still tells sessions apart, so it is kept
    out of URLs, logs and messages.
    """
    digest = hashlib.sha256(SESSION_REF_DOMAIN + token_hash).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


@dataclass(frozen=True)
class Identity:
    """What a request knows about its signed-in user. A snapshot: revalidate before changing data."""

    session_id: int
    token_hash: bytes
    csrf_token: str
    user_id: int
    email: str
    full_name: str
    role: str
    must_change_password: bool

    @property
    def session_ref(self) -> str:
        return session_ref(self.token_hash)


@dataclass(frozen=True)
class NewSession:
    cookie_value: str
    csrf_token: str
    session_ref: str = field(repr=False)


def hash_cookie(value: str | None) -> bytes | None:
    """The stored form of a cookie value, or None if it cannot be one of our tokens."""
    if not value or len(value) != COOKIE_LENGTH:
        return None
    try:
        token = base64.b64decode(value + "=", altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        return None
    return hashlib.sha256(token).digest() if len(token) == TOKEN_BYTES else None


def db_now(db: OrmSession) -> datetime:
    return db.execute(select(func.clock_timestamp())).scalar_one()


def is_live(session: UserSession, now: datetime) -> bool:
    return now < session.expires_at and now - session.last_seen_at < IDLE_TIMEOUT


def lock_user(db: OrmSession, user_id: int, *, modify: bool) -> User | None:
    """FOR NO KEY UPDATE when `modify`, else FOR SHARE. Returns the current row."""
    query = select(User).where(User.id == user_id).execution_options(populate_existing=True)
    query = query.with_for_update(key_share=True) if modify else query.with_for_update(read=True)
    return db.execute(query).scalar_one_or_none()


def _find(db: OrmSession, token_hash: bytes) -> tuple[UserSession, User] | None:
    query = (
        select(UserSession, User)
        .join(User, User.id == UserSession.user_id)
        .where(UserSession.token_hash == token_hash)
        .execution_options(populate_existing=True)
    )
    row = db.execute(query).one_or_none()
    return (row[0], row[1]) if row else None


def authenticate(factory: sessionmaker[OrmSession], token_hash: bytes | None) -> tuple[Identity, bool]:
    """Read the session without locks. Returns the identity and whether a touch is due."""
    if token_hash is None:
        raise unauthenticated()
    with factory() as db, db.begin():
        found = _find(db, token_hash)
        now = db_now(db)
        if found is None or not found[1].is_active or not is_live(found[0], now):
            raise unauthenticated()
        session, user = found
        identity = Identity(
            session_id=session.id,
            token_hash=token_hash,
            csrf_token=session.csrf_token,
            user_id=user.id,
            email=user.email,
            full_name=user.full_name,
            role=user.role,
            must_change_password=user.must_change_password,
        )
        return identity, now - session.last_seen_at >= TOUCH_AFTER


def touch(factory: sessionmaker[OrmSession], identity: Identity) -> None:
    """Update last_seen_at in its own short transaction. Never inserts, so nothing is revived."""
    with factory() as db, db.begin():
        changed = db.execute(
            update(UserSession)
            .where(
                UserSession.id == identity.session_id,
                UserSession.token_hash == identity.token_hash,
                UserSession.expires_at > func.clock_timestamp(),
                UserSession.last_seen_at > func.clock_timestamp() - IDLE_TIMEOUT,
                # False for the second of two concurrent requests, so only one writes.
                UserSession.last_seen_at <= func.clock_timestamp() - TOUCH_AFTER,
            )
            .values(last_seen_at=func.least(func.clock_timestamp(), UserSession.expires_at))
        ).rowcount
    if not changed:
        authenticate(factory, identity.token_hash)  # raises 401 if it is gone or expired


def revalidate(
    db: OrmSession,
    identity: Identity,
    *,
    modify: bool,
    targets: tuple[int, ...] = (),
    shared: tuple[int, ...] = (),
) -> tuple[User, UserSession, datetime]:
    """Inside the caller's transaction: lock the actor, then re-read the session and account.

    Every state-changing request calls this first. A logout, reset or deactivation that committed
    before the lock makes it fail; one that comes later has to wait for this transaction.

    `targets` are other accounts this request changes. They are locked FOR NO KEY UPDATE
    together with the actor, one at a time in ascending id order. `shared` are accounts this
    request only depends on, such as a ticket's assignee: locked FOR SHARE. Read them with db.get().
    """
    modes = {user_id: False for user_id in shared}
    modes[identity.user_id] = modify
    modes |= {target: True for target in targets}
    locked = {user_id: lock_user(db, user_id, modify=modes[user_id]) for user_id in sorted(modes)}
    user = locked[identity.user_id]
    session = db.execute(
        select(UserSession)
        .where(UserSession.id == identity.session_id, UserSession.token_hash == identity.token_hash)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    now = db_now(db)
    if user is None or not user.is_active or session is None or not is_live(session, now):
        raise unauthenticated()
    return user, session, now


def now_after_waiting(db: OrmSession, session: UserSession) -> datetime:
    """For writers that lock further rows after `revalidate`: the session may have expired
    while they waited. Returns the clock reading to write with, or raises 401.
    """
    now = db_now(db)
    if not is_live(session, now):
        raise unauthenticated()
    return now


def create(db: OrmSession, user_id: int, now: datetime) -> NewSession:
    token = secrets.token_bytes(TOKEN_BYTES)
    token_hash = hashlib.sha256(token).digest()
    csrf_token = secrets.token_urlsafe(32)
    db.add(
        UserSession(
            user_id=user_id,
            token_hash=token_hash,
            csrf_token=csrf_token,
            created_at=now,
            last_seen_at=now,
            expires_at=now + ABSOLUTE_TIMEOUT,
        )
    )
    db.flush()
    cookie_value = base64.urlsafe_b64encode(token).decode().rstrip("=")
    return NewSession(cookie_value, csrf_token, session_ref(token_hash))


# Deleting. The caller must already hold the owner's user row FOR NO KEY UPDATE.


def delete_one(db: OrmSession, token_hash: bytes) -> None:
    db.execute(delete(UserSession).where(UserSession.token_hash == token_hash))


def delete_all(db: OrmSession, user_id: int) -> None:
    db.execute(delete(UserSession).where(UserSession.user_id == user_id))


def delete_expired(db: OrmSession, user_id: int, now: datetime) -> None:
    db.execute(
        delete(UserSession).where(
            UserSession.user_id == user_id,
            or_(UserSession.expires_at <= now, UserSession.last_seen_at <= now - IDLE_TIMEOUT),
        )
    )
