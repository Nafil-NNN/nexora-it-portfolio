"""User management regressions: password equality, admin limits, concurrent reads, paging, large work, audit.

Tests named "documents" record current behaviour that is a known limitation, so that a change
to it is noticed. The others are regression tests for earlier defects.
"""

import threading
import time
from contextlib import contextmanager

import pytest
from sqlalchemy import event, text

from app.auth import sessions
from app.errors import rate_limited
from db_tests import auth_support as a
from db_tests import user_support as u

RIGHT, WRONG = a.PASSWORD, "synthetic-wrong-guess-1"


@pytest.fixture
def pair(app_under_test):
    app = app_under_test
    _, admin = u.admin(app)
    target_id, _ = a.make_user(app)
    return app, admin, target_id


def attempt(admin, target_id, operation, guess):
    if operation == "reset":
        return u.reset(admin, target_id, guess)
    return u.patch(admin, target_id, is_active=True, temporary_password=guess)


def prepare(app, admin, target_id, operation):
    if operation == "reactivation":
        assert u.patch(admin, target_id, is_active=False).status_code == 200


# 1. A request that changes nothing must answer the same for a right and a wrong guess.


class BusyHashing:
    """Verification works; hashing finds no free slot, as under load."""

    def __init__(self, real):
        self.real = real

    def verify(self, stored, password):
        return self.real.verify(stored, password)

    def hash(self, _password, **_):
        raise rate_limited(1)


@pytest.mark.parametrize("operation", ["reset", "reactivation"])
def test_busy_hashing_does_not_reveal_whether_a_guess_was_right(pair, operation):
    app, admin, target_id = pair
    prepare(app, admin, target_id, operation)
    before = a.user_row(app, target_id)
    app.state.passwords = BusyHashing(app.state.passwords)

    right = attempt(admin, target_id, operation, RIGHT)
    wrong = attempt(admin, target_id, operation, WRONG)

    assert a.user_row(app, target_id) == before
    assert (right.status_code, right.text) == (wrong.status_code, wrong.text)


@pytest.mark.parametrize("operation", ["reset", "reactivation"])
def test_a_lock_timeout_does_not_reveal_whether_a_guess_was_right(pair, operation):
    app, admin, target_id = pair
    prepare(app, admin, target_id, operation)
    before = a.user_row(app, target_id)

    with app.state.db() as db, db.begin():
        sessions.lock_user(db, target_id, modify=False)  # held past the lock timeout
        right = attempt(admin, target_id, operation, RIGHT)
        wrong = attempt(admin, target_id, operation, WRONG)

    assert a.user_row(app, target_id) == before
    assert (right.status_code, right.text) == (wrong.status_code, wrong.text)
    assert (right.status_code, u.code(right)) == (409, "CONCURRENT_UPDATE")


@pytest.mark.parametrize("operation", ["reset", "reactivation"])
def test_a_temporary_password_equal_to_the_current_one_is_treated_like_any_other(pair, operation):
    """Nothing about the current password can be learned from the answer."""
    app, admin, target_id = pair
    email = a.user_row(app, target_id).email
    signed_in = a.SignedIn(app, email) if operation == "reset" else None
    prepare(app, admin, target_id, operation)
    before = a.user_row(app, target_id)

    response = attempt(admin, target_id, operation, RIGHT)

    assert response.status_code in (200, 204), response.text
    row = a.user_row(app, target_id)
    assert row.must_change_password and row.is_active and row.password_hash != before.password_hash
    assert a.session_rows(app, target_id) == []
    if signed_in:
        assert signed_in.me().status_code == 401
    # The user still has to choose something else before doing anything.
    browser = a.SignedIn(app, email, RIGHT)
    same = browser.change_password(RIGHT, RIGHT)
    assert (same.status_code, same.json()["error"]["details"][0]["field"]) == (422, "new_password")
    assert browser.change_password(RIGHT, a.OTHER_PASSWORD).status_code == 200


@pytest.mark.parametrize("operation", ["reset", "reactivation"])
def test_right_and_wrong_guesses_get_identical_answers(pair, operation):
    app, admin, first = pair
    second, _ = a.make_user(app)
    for target_id in (first, second):
        prepare(app, admin, target_id, operation)

    right = attempt(admin, first, operation, RIGHT)
    wrong = attempt(admin, second, operation, WRONG)

    assert right.status_code == wrong.status_code
    if operation == "reset":
        assert right.content == wrong.content == b""
    else:
        assert set(right.json()) == set(wrong.json())


# 2. Administrator requests leave hashing capacity for sign-in.


class HeldHashing:
    """The real hasher, except that creating a hash waits until released. Verifying is normal."""

    def __init__(self, real):
        self.real = real
        self.release = threading.Event()
        self.hashing = 0
        self.lock = threading.Lock()

    def hash(self, password):
        with self.lock:
            self.hashing += 1
        assert self.release.wait(20)
        return self.real.hash(password)

    def verify(self, stored, password):
        return self.real.verify(stored, password)

    def check_needs_rehash(self, stored):
        return self.real.check_needs_rehash(stored)


def test_administrator_requests_cannot_shut_out_sign_in(app_under_test):
    app = app_under_test
    _, admin = u.admin(app)
    targets = [a.make_user(app)[0] for _ in range(12)]
    _, email = a.make_user(app)
    service = app.state.passwords
    held = HeldHashing(service._hasher)
    service._hasher = held
    try:
        with a.threads(12) as pool:
            running = [pool.submit(u.reset, admin, target) for target in targets]
            try:
                deadline = time.monotonic() + 5
                while held.hashing < 2 and time.monotonic() < deadline:
                    time.sleep(0.01)
                time.sleep(0.3)  # let the others queue or be refused
                busy = held.hashing
                logins = [a.post_login(a.client(app), email).status_code for _ in range(5)]
            finally:
                held.release.set()
            resets = [f.result(timeout=30).status_code for f in running]
    finally:
        service._hasher = held.real

    assert busy == 2  # administrator work never took more than two of the four slots
    assert logins == [200] * 5
    assert set(resets) <= {204, 429} and 204 in resets and 429 in resets


# 3. A read already in flight may complete after a revocation.


@contextmanager
def before_statement(app, containing: str, action):
    """Run `action` once, on another connection, just before the first matching statement."""
    done = []

    def hook(_conn, _cursor, statement, *_rest):
        if not done and containing in " ".join(statement.split()):
            done.append(True)
            action()

    event.listen(app.state.engine, "before_cursor_execute", hook)
    try:
        yield done
    finally:
        event.remove(app.state.engine, "before_cursor_execute", hook)


@pytest.mark.parametrize("path", ["", "/{target}"], ids=["list", "detail"])
def test_documents_a_read_in_flight_completes_and_the_next_is_refused(app_under_test, path):
    app = app_under_test
    admin_id, admin = u.admin(app)
    target_id, _ = a.make_user(app)
    url = u.USERS + path.format(target=target_id)
    marker = "LIMIT" if not path else "FROM users WHERE users.id ="

    def deactivate():
        with app.state.db() as db, db.begin():
            a.revoke_account(db, admin_id)

    with before_statement(app, marker, deactivate) as ran:
        in_flight = admin.http.get(url)

    assert ran and in_flight.status_code == 200
    assert admin.http.get(url).status_code == 401


# 4. Pagination.


def test_total_and_items_come_from_one_snapshot(app_under_test):
    app = app_under_test
    _, admin = u.admin(app)
    for _ in range(3):
        a.make_user(app)

    with before_statement(app, "LIMIT", lambda: a.make_user(app)) as ran:
        page = admin.http.get(u.USERS + "?page_size=100").json()

    assert ran and len(page["items"]) == page["total"]


def test_an_empty_page_past_the_end_still_reports_the_total(app_under_test):
    app = app_under_test
    _, admin = u.admin(app)
    a.make_user(app)

    page = admin.http.get(u.USERS + "?page=9&page_size=5").json()

    assert (page["items"], page["total"]) == ([], 2)
    assert admin.http.get(u.USERS + "?role=it_support").json()["total"] == 0


def test_documents_offset_pages_shift_when_accounts_are_added(app_under_test):
    app = app_under_test
    _, admin = u.admin(app)
    for _ in range(3):
        a.make_user(app)
    first = admin.http.get(u.USERS + "?page=1&page_size=2").json()

    a.make_user(app)  # newest first, so everything moves down by one
    second = admin.http.get(u.USERS + "?page=2&page_size=2").json()

    assert first["items"][-1]["id"] == second["items"][0]["id"]  # seen twice


# 5. Large deactivation.


def test_a_large_deactivation_is_complete_and_uses_one_time(app_under_test):
    app = app_under_test
    _, admin = u.admin(app)
    requester, _ = a.make_user(app)
    support, _ = a.make_user(app, role="it_support")
    with app.state.db() as db, db.begin():
        db.execute(text(
            "INSERT INTO tickets (title, description, priority, status, requester_id, assignee_id)"
            " SELECT 'Synthetic bulk ticket', 'Synthetic ticket for a test.', 'low', 'in_progress', :r, :s"
            " FROM generate_series(1, 1000)"), {"r": requester, "s": support})

    assert u.patch(admin, support, is_active=False).status_code == 200

    with app.state.db() as db, db.begin():
        left = db.execute(text("SELECT count(*) FROM tickets WHERE assignee_id IS NOT NULL")).scalar_one()
        history = db.execute(text(
            "SELECT count(*), count(DISTINCT ticket_id), count(DISTINCT created_at) FROM ticket_events")).one()
    assert (left, tuple(history)) == (0, (1000, 1000, 1))


# 6. The audit trail is covered by test_n_security_policy.py.
