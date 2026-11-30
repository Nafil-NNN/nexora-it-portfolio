"""Helpers for the authentication tests: a real app on nexora_test with synthetic accounts."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta

from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app.auth import sessions
from app.config import Settings
from app.db.models import Session as UserSession
from app.db.models import User
from app.main import create_app
from db_tests import target
from test_support import audit_temp

ORIGIN = "http://testserver"
COOKIE = "nexora_session"
PASSWORD = "synthetic-password-1"
OTHER_PASSWORD = "synthetic-password-2"

_numbers = iter(range(1, 100_000))
_hashes: dict[str, str] = {}


def settings(db: target.Target, **changes) -> Settings:
    url = db.engine(target.APP_ROLE).url.render_as_string(hide_password=False)
    values = {
        "app_env": "test",
        "database_url": url,
        "allowed_origin": ORIGIN,
        "rate_limit_login_per_ip": 100_000,
        "rate_limit_login_global": 100_000,
        "rate_limit_tickets_short": 100_000,
        "rate_limit_tickets_daily": 100_000,
    }
    if "audit_log_dir" not in changes:
        values["audit_log_dir"] = audit_temp.shared.new_dir()
    return Settings(_env_file=None, **(values | changes))


def default_limits() -> dict:
    names = ("login_per_ip", "login_global", "tickets_short", "tickets_daily")
    return {f"rate_limit_{name}": None for name in names}


@contextmanager
def application(db: target.Target, **changes):
    app = create_app(settings(db, **changes))
    try:
        yield app
    finally:
        app.state.engine.dispose()


def client(app, address: str = "testclient") -> TestClient:
    return TestClient(app, client=(address, 50000))


def make_user(app, role: str = "employee", password: str = PASSWORD, **changes) -> tuple[int, str]:
    email = f"auth{next(_numbers)}@example.com"
    if password not in _hashes:
        _hashes[password] = app.state.passwords.hash(password)
    values = {
        "email": email, "full_name": "Synthetic Person", "password_hash": _hashes[password],
        "role": role, "must_change_password": False,
    } | changes
    with app.state.db() as db, db.begin():
        user = User(**values)
        db.add(user)
        db.flush()
        return user.id, values["email"]


def weak_hash(password: str) -> str:
    return PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash(password)


def post_login(http: TestClient, email: str, password: str = PASSWORD, **headers):
    return http.post("/api/v1/auth/login", json={"email": email, "password": password},
                     headers={"origin": ORIGIN} | headers)


class SignedIn:
    """A signed-in browser: its own client, cookie, CSRF token and session reference.

    The reference is the one given at sign-in. It changes only when a test calls `adopt`, so a
    session replaced behind the test's back is never followed silently.
    """

    def __init__(self, app, email: str, password: str = PASSWORD, address: str = "testclient"):
        self.http = client(app, address)
        response = post_login(self.http, email, password)
        assert response.status_code == 200, response.text
        self.adopt(response.json())
        self.cookie = self.http.cookies[COOKIE]
        self.token_hash = sessions.hash_cookie(self.cookie)

    def adopt(self, body: dict) -> None:
        """Take over a session answer's CSRF token and reference, as the web client must.

        `cookie` and `token_hash` stay those of the original sign-in.
        """
        self.body, self.csrf, self.ref = body, body["csrf_token"], body["session_ref"]
        self.http.headers["x-session-ref"] = self.ref

    def headers(self, **changes) -> dict:
        return {"origin": ORIGIN, "x-csrf-token": self.csrf, "x-session-ref": self.ref} | changes

    def me(self):
        return self.http.get("/api/v1/auth/me")

    def logout(self, **headers):
        return self.http.post("/api/v1/auth/logout", headers=self.headers(**headers))

    def change_password(self, current=PASSWORD, new=OTHER_PASSWORD, **headers):
        return self.http.post("/api/v1/auth/change-password",
                              json={"current_password": current, "new_password": new},
                              headers=self.headers(**headers))


def identity(app, browser: SignedIn):
    return sessions.authenticate(app.state.db, browser.token_hash)[0]


def user_row(app, user_id: int):
    with app.state.db() as db, db.begin():
        return db.execute(select(User.__table__).where(User.id == user_id)).one()


def session_rows(app, user_id: int):
    with app.state.db() as db, db.begin():
        return db.execute(
            select(UserSession.__table__).where(UserSession.user_id == user_id).order_by(UserSession.id)
        ).all()


def age_session(app, token_hash: bytes, *, created: int, seen: int, expires_in: int) -> None:
    """Move a session in time. Arguments are seconds ago, seconds ago and seconds from now."""
    with app.state.db() as db, db.begin():
        now = sessions.db_now(db)
        db.query(UserSession).filter(UserSession.token_hash == token_hash).update({
            "created_at": now - timedelta(seconds=created),
            "last_seen_at": now - timedelta(seconds=seen),
            "expires_at": now + timedelta(seconds=expires_in),
        })


def execute(app, statement: str, **values) -> None:
    with app.state.db() as db, db.begin():
        db.execute(text(statement), values)


def revoke_account(db, user_id: int) -> None:
    """What deactivation must do (the endpoint comes later): lock, change, delete sessions."""
    user = sessions.lock_user(db, user_id, modify=True)
    now = sessions.db_now(db)
    user.is_active, user.deactivated_at, user.updated_at = False, now, now
    db.flush()
    sessions.delete_all(db, user_id)


# Synchronization for the race tests: wait until the database says a request is blocked.


def blocked_count(app) -> int:
    with app.state.engine.connect() as connection:
        return connection.execute(text(
            "SELECT count(*) FROM pg_stat_activity"
            " WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )).scalar_one()


def wait_until_blocked(app, count: int = 1, seconds: float = 4.0) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if blocked_count(app) >= count:
            return
        time.sleep(0.02)
    raise AssertionError(f"expected {count} request(s) to be waiting for a lock")


@contextmanager
def threads(count: int = 2):
    pool = ThreadPoolExecutor(count)
    try:
        yield pool
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


class HeldChange:
    """A state-changing request caught in flight: actor locked and revalidated, not yet committed.

    Stands in for a ticket change, which starts with the same call.
    """

    def __init__(self, app, who, effect: str):
        self.app, self.who, self.effect = app, who, effect
        self.locked, self.go = threading.Event(), threading.Event()
        self.committed_at: float | None = None

    def run(self) -> str:
        with self.app.state.db() as db:
            with db.begin():
                user, _, _ = sessions.revalidate(db, self.who, modify=False)
                self.locked.set()
                assert self.go.wait(10)
                db.add(self._ticket(user.id))
            self.committed_at = time.monotonic()
        return "committed"

    def _ticket(self, user_id: int):
        from app.db.models import Ticket

        return Ticket(title=self.effect, description="Synthetic change made in flight.",
                      priority="low", requester_id=user_id)


def ticket_count(app, title: str) -> int:
    from app.db.models import Ticket

    with app.state.db() as db, db.begin():
        return db.execute(select(func.count()).select_from(Ticket).where(Ticket.title == title)).scalar_one()
