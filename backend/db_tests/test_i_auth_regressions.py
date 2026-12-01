"""Regression tests for: guard, touch, password change, enumeration, pool."""

import time
from contextlib import contextmanager

import pytest
from sqlalchemy import event, text

from app.auth import sessions
from app.config import AppEnv
from app.db import runtime
from app.db.guard import GuardError
from db_tests import auth_support as a
from db_tests import target

APP = target.APP_ROLE


def code(response):
    return response.json()["error"]["code"]


# 1. Runtime privilege guard: every kind of excess must be refused.

EXCESS = {
    "references": (f"GRANT REFERENCES ON public.users TO {APP}",
                   f"REVOKE REFERENCES ON public.users FROM {APP}"),
    "trigger": (f"GRANT TRIGGER ON public.tickets TO {APP}",
                f"REVOKE TRIGGER ON public.tickets FROM {APP}"),
    "maintain": (f"GRANT MAINTAIN ON public.sessions TO {APP}",
                 f"REVOKE MAINTAIN ON public.sessions FROM {APP}"),
    "column-update": (f"GRANT UPDATE (note) ON public.ticket_events TO {APP}",
                      f"REVOKE UPDATE (note) ON public.ticket_events FROM {APP}"),
    "column-select": (f"GRANT SELECT (version_num) ON public.alembic_version TO {APP}",
                      f"REVOKE SELECT (version_num) ON public.alembic_version FROM {APP}"),
    "grant-option": (f"GRANT SELECT ON public.users TO {APP} WITH GRANT OPTION",
                     f"REVOKE GRANT OPTION FOR SELECT ON public.users FROM {APP}"),
    "sequence": (f"GRANT USAGE ON SEQUENCE public.users_id_seq TO {APP}",
                 f"REVOKE USAGE ON SEQUENCE public.users_id_seq FROM {APP}"),
    "extra-table": (f"CREATE TABLE public.review_extra (id int); GRANT SELECT ON public.review_extra TO {APP}",
                    "DROP TABLE public.review_extra"),
    "schema-create": (f"CREATE SCHEMA review_extra; GRANT CREATE ON SCHEMA review_extra TO {APP}",
                      "DROP SCHEMA review_extra"),
    "definer-function": (
        "CREATE FUNCTION public.review_definer() RETURNS int LANGUAGE sql SECURITY DEFINER AS 'SELECT 1'",
        "DROP FUNCTION public.review_definer()"),
}


def run(owner, statements: str) -> None:
    with owner.begin() as connection:
        for statement in statements.split("; "):
            connection.execute(text(statement))


@pytest.mark.parametrize("name", EXCESS)
def test_guard_refuses_every_kind_of_excess(db, owner, clean_rows, name):
    grant, revoke = EXCESS[name]
    run(owner, grant)
    try:
        with a.application(db) as app:
            with pytest.raises(GuardError):
                with app.state.engine.connect():
                    pass
    finally:
        run(owner, revoke)
    with a.application(db) as app:  # and accepts the clean role again
        with app.state.engine.connect():
            pass


def test_guard_refuses_a_redirected_search_path(app_under_test):
    connection = app_under_test.state.engine.raw_connection()
    try:
        raw = connection.driver_connection
        with raw.cursor() as cursor:
            cursor.execute("SET search_path = pg_catalog")
        raw.commit()
        with pytest.raises(GuardError):
            runtime.verify_connection(raw, AppEnv.TEST)
    finally:
        connection.invalidate()


# 2. Session touch: concurrent requests must not each write.


def test_second_touch_within_a_minute_writes_nothing(app_under_test):
    app = app_under_test
    user_id, email = a.make_user(app)
    browser = a.SignedIn(app, email)
    a.age_session(app, browser.token_hash, created=600, seen=120, expires_in=3600)
    first, due = sessions.authenticate(app.state.db, browser.token_hash)
    second, also_due = sessions.authenticate(app.state.db, browser.token_hash)
    assert due and also_due  # two requests that both saw a touch as due

    sessions.touch(app.state.db, first)
    after_first = a.session_rows(app, user_id)[0].last_seen_at
    time.sleep(0.05)
    sessions.touch(app.state.db, second)

    assert a.session_rows(app, user_id)[0].last_seen_at == after_first


# 3. Password change revalidation.


def change_while_held(app, browser, user_id, meanwhile):
    """Start a password change, let it verify, change something while it waits for the lock."""
    with a.threads() as pool:
        with app.state.db() as db, db.begin():
            user = sessions.lock_user(db, user_id, modify=True)
            pending = pool.submit(browser.change_password)
            a.wait_until_blocked(app)
            meanwhile(db, user)
        return pending.result(timeout=15)


def test_a_rehash_of_the_same_password_does_not_fail_a_password_change(app_under_test):
    app = app_under_test
    user_id, email = a.make_user(app)
    browser = a.SignedIn(app, email)
    a.execute(app, "UPDATE users SET password_hash = :h WHERE id = :i", h=a.weak_hash(a.PASSWORD), i=user_id)

    def rehash(_db, user):  # what a sign-in elsewhere does when parameters are upgraded
        user.password_hash = app.state.passwords.hash(a.PASSWORD)

    response = change_while_held(app, browser, user_id, rehash)

    assert response.status_code == 200, response.text
    assert a.post_login(a.client(app), email, a.OTHER_PASSWORD).status_code == 200


def test_a_reset_during_a_password_change_wins(app_under_test):
    app = app_under_test
    user_id, email = a.make_user(app)
    browser = a.SignedIn(app, email)
    temporary = "synthetic-temporary-9"

    def reset(db, user):
        user.password_hash = app.state.passwords.hash(temporary)
        db.flush()
        sessions.delete_all(db, user.id)

    response = change_while_held(app, browser, user_id, reset)

    assert (response.status_code, code(response)) == (401, "UNAUTHENTICATED")
    assert a.session_rows(app, user_id) == []
    assert a.post_login(a.client(app), email, temporary).status_code == 200


def test_deactivation_during_a_password_change_wins(app_under_test):
    app = app_under_test
    user_id, email = a.make_user(app)
    browser = a.SignedIn(app, email)
    before = a.user_row(app, user_id).password_hash

    response = change_while_held(app, browser, user_id, lambda db, user: a.revoke_account(db, user.id))

    assert response.status_code == 401
    assert a.user_row(app, user_id).password_hash == before


def test_a_hash_that_keeps_changing_is_a_409_and_costs_no_allowance(app_under_test):
    app = app_under_test
    user_id, email = a.make_user(app)
    browser = a.SignedIn(app, email)
    real = app.state.passwords

    class Restless:
        """Rehashes the stored password behind every check."""

        def verify(self, stored, password):
            correct = real.verify(stored, password)
            a.execute(app, "UPDATE users SET password_hash = :h WHERE id = :i",
                      h=real.hash(password), i=user_id)
            return correct

        def hash(self, password):
            return real.hash(password)

    app.state.passwords = Restless()
    response = browser.change_password()
    app.state.passwords = real

    assert (response.status_code, code(response)) == (409, "CONCURRENT_UPDATE")
    assert browser.me().status_code == 200
    assert not app.state.limits.password._hits.get(user_id)


# 5. Account enumeration: unknown and known emails must do comparable database work.


@contextmanager
def statements(app):
    seen = []

    def record(_conn, _cursor, statement, *_rest):
        seen.append(" ".join(statement.split()))

    event.listen(app.state.engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(app.state.engine, "before_cursor_execute", record)


def next_transaction_id(app) -> int:
    with app.state.engine.connect() as connection:
        return int(connection.execute(text("SELECT pg_snapshot_xmax(pg_current_snapshot())::text")).scalar_one())


@pytest.mark.parametrize("kind", ["unknown", "wrong-password", "locked", "inactive"])
def test_every_refused_login_locks_and_commits_a_transaction(app_under_test, kind):
    app = app_under_test
    changes = {}
    if kind == "inactive":
        with app.state.db() as db, db.begin():
            now = sessions.db_now(db)
        changes = {"is_active": False, "deactivated_at": now, "created_at": now, "updated_at": now}
    user_id, email = a.make_user(app, **changes)
    if kind == "locked":
        a.execute(app, "UPDATE users SET locked_until = clock_timestamp() + interval '5 min' WHERE id = :i", i=user_id)
    if kind == "unknown":
        email = "nobody@example.com"
    password = "wrong-password-xyz" if kind == "wrong-password" else a.PASSWORD
    http = a.client(app)
    before = next_transaction_id(app)

    with statements(app) as seen:
        for _ in range(4):
            assert a.post_login(http, email, password).status_code == 401

    assert sum("FOR NO KEY UPDATE" in s for s in seen) == 4
    # A transaction that takes a number must flush the log when it commits.
    assert next_transaction_id(app) - before >= 4


# 6. Database pool exhaustion.


def test_exhausted_pool_answers_quickly_and_recovers(db, clean_rows, monkeypatch):
    monkeypatch.setattr(runtime, "POOL_SIZE", 1, raising=False)
    monkeypatch.setattr(runtime, "MAX_OVERFLOW", 0, raising=False)
    monkeypatch.setattr(runtime, "POOL_TIMEOUT_SECONDS", 0.3, raising=False)
    with a.application(db) as app:
        _, email = a.make_user(app)
        browser = a.SignedIn(app, email)
        held = app.state.engine.connect()
        try:
            started = time.monotonic()
            busy = browser.me()
            waited = time.monotonic() - started
        finally:
            held.close()
        assert (busy.status_code, code(busy)) == (429, "RATE_LIMITED")
        assert busy.headers["retry-after"] == "1"
        assert waited < 5
        assert browser.me().status_code == 200


def test_requests_do_not_hold_a_connection_while_hashing(db, clean_rows, monkeypatch):
    monkeypatch.setattr(runtime, "POOL_SIZE", 1, raising=False)
    monkeypatch.setattr(runtime, "MAX_OVERFLOW", 0, raising=False)
    with a.application(db) as app:
        _, email = a.make_user(app)
        held_while_hashing = []
        real = app.state.passwords

        class Watching:
            def __getattr__(self, name):
                method = getattr(real, name)

                def watched(*args):
                    held_while_hashing.append(app.state.engine.pool.checkedout())
                    return method(*args)

                return watched

        app.state.passwords = Watching()
        browser = a.SignedIn(app, email)
        assert browser.change_password().status_code == 200

    assert held_while_hashing and set(held_while_hashing) == {0}
