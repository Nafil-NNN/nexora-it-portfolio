"""Races on separate real connections. Each waits until the database reports a request blocked."""

import time

import pytest

from app.auth import service, sessions
from app.errors import ApiError
from db_tests import auth_support as a


def code(response):
    return response.json()["error"]["code"]


def account(app, **changes):
    user_id, email = a.make_user(app, **changes)
    return user_id, email


def test_06_login_against_a_password_reset_leaves_no_session(app_under_test):
    app = app_under_test
    user_id, email = account(app)
    with a.threads() as pool:
        with app.state.db() as db, db.begin():
            user = sessions.lock_user(db, user_id, modify=True)
            login = pool.submit(a.post_login, a.client(app), email)  # verifies, then waits
            a.wait_until_blocked(app)
            user.password_hash = app.state.passwords.hash(a.OTHER_PASSWORD)
            db.flush()
            sessions.delete_all(db, user_id)
        response = login.result(timeout=15)

    assert response.status_code == 401
    assert a.session_rows(app, user_id) == []


def test_06_login_against_deactivation_leaves_no_session(app_under_test):
    app = app_under_test
    user_id, email = account(app)
    with a.threads() as pool:
        with app.state.db() as db, db.begin():
            sessions.lock_user(db, user_id, modify=True)
            login = pool.submit(a.post_login, a.client(app), email)
            a.wait_until_blocked(app)
            a.revoke_account(db, user_id)
        response = login.result(timeout=15)

    assert response.status_code == 401
    assert a.session_rows(app, user_id) == []


def test_07_logout_against_deactivation_is_only_401(app_under_test):
    app = app_under_test
    user_id, email = account(app)
    browser = a.SignedIn(app, email)
    with a.threads() as pool:
        with app.state.db() as db, db.begin():
            a.revoke_account(db, user_id)
            logout = pool.submit(browser.logout)
            a.wait_until_blocked(app)
        response = logout.result(timeout=15)

    assert (response.status_code, code(response)) == (401, "UNAUTHENTICATED")


def test_07_two_logouts_of_one_session(app_under_test):
    app = app_under_test
    user_id, email = account(app)
    browser = a.SignedIn(app, email)
    second = a.client(app)
    second.cookies.set(a.COOKIE, browser.cookie)
    with a.threads() as pool:
        with app.state.db() as db, db.begin():
            sessions.lock_user(db, user_id, modify=False)  # both logouts must wait
            first = pool.submit(browser.logout)
            other = pool.submit(second.post, "/api/v1/auth/logout", headers=browser.headers())
            a.wait_until_blocked(app, 2)
        statuses = sorted([first.result(timeout=15).status_code, other.result(timeout=15).status_code])

    assert statuses == [204, 401]
    assert a.session_rows(app, user_id) == []


def test_08_touch_cannot_revive_a_session_being_revoked(app_under_test):
    app = app_under_test
    user_id, email = account(app)
    browser = a.SignedIn(app, email)
    a.age_session(app, browser.token_hash, created=600, seen=120, expires_in=3600)  # touch is due
    with a.threads() as pool:
        with app.state.db() as db, db.begin():
            sessions.lock_user(db, user_id, modify=True)
            sessions.delete_all(db, user_id)  # not yet committed
            read = pool.submit(browser.me)  # still sees the session, then waits on its row
            a.wait_until_blocked(app)
        response = read.result(timeout=15)

    assert response.status_code == 401
    assert a.session_rows(app, user_id) == []


def test_11_two_first_administrator_commands_create_one(app_under_test):
    app = app_under_test
    from sqlalchemy import func, select

    def create(number):
        try:
            service.create_first_admin(app.state.db, app.state.passwords,
                                       f"boot{number}@example.com", "Synthetic Admin", a.PASSWORD)
            return "created"
        except service.AdminError as error:
            return str(error)

    with a.threads() as pool:
        with app.state.db() as db, db.begin():
            db.execute(select(func.pg_advisory_xact_lock(service.ADMIN_GUARD_KEY)))
            results = [pool.submit(create, n) for n in (1, 2)]
            a.wait_until_blocked(app, 2)
        outcomes = sorted(f.result(timeout=15) for f in results)

    assert outcomes == ["An active administrator already exists", "created"]


def test_12_parallel_wrong_passwords_cannot_pass_the_lockout(app_under_test):
    app = app_under_test
    user_id, email = account(app)
    with a.threads(12) as pool:
        attempts = [pool.submit(a.post_login, a.client(app), email, f"wrong-password-{n}") for n in range(12)]
        statuses = [f.result(timeout=30).status_code for f in attempts]

    assert set(statuses) <= {401, 429}
    row = a.user_row(app, user_id)
    assert row.failed_login_count == min(5, statuses.count(401))
    assert statuses.count(401) >= 5 and row.locked_until is not None
    assert a.post_login(a.client(app), email).status_code == 401


def test_12_right_password_is_refused_if_the_lock_commits_first(app_under_test):
    app = app_under_test
    user_id, email = account(app)
    with a.threads() as pool:
        with app.state.db() as db, db.begin():
            user = sessions.lock_user(db, user_id, modify=True)
            login = pool.submit(a.post_login, a.client(app), email)
            a.wait_until_blocked(app)
            user.failed_login_count = 5
            user.locked_until = sessions.db_now(db) + service.LOCKOUT
        response = login.result(timeout=15)

    assert response.status_code == 401
    assert a.session_rows(app, user_id) == []


def test_13_logins_presenting_each_others_sessions_do_not_deadlock(app_under_test):
    app = app_under_test
    _, first = account(app)
    _, second = account(app)
    one, two = a.SignedIn(app, first), a.SignedIn(app, second)
    cookies = [one.cookie, two.cookie]

    def cross(email, cookie):
        http = a.client(app)
        http.cookies.set(a.COOKIE, cookie)
        return a.post_login(http, email)

    with a.threads() as pool:
        for _ in range(15):
            left = pool.submit(cross, first, cookies[1])
            right = pool.submit(cross, second, cookies[0])
            responses = [left.result(timeout=20), right.result(timeout=20)]
            assert [r.status_code for r in responses] == [200, 200], [r.text for r in responses]
            cookies = [r.cookies[a.COOKIE] for r in responses]


def logout_waits_for_the_change(app, browser, change_owner, request, title):
    """The change is in flight; `request` must not finish before it has committed."""
    change = a.HeldChange(app, a.identity(app, change_owner), title)
    with a.threads() as pool:
        running = pool.submit(change.run)
        try:
            assert change.locked.wait(5)
            pending = pool.submit(request)
            a.wait_until_blocked(app)
            assert not pending.done()
        finally:
            change.go.set()
        assert running.result(timeout=15) == "committed"
        response = pending.result(timeout=15)
    assert a.ticket_count(app, title) == 1
    return response


def refused_afterwards(app, who, title):
    change = a.HeldChange(app, who, title)
    change.go.set()
    with pytest.raises(ApiError) as caught:
        change.run()
    assert caught.value.status == 401
    assert a.ticket_count(app, title) == 0


def test_15_logout_waits_for_a_change_from_the_same_session(app_under_test):
    app = app_under_test
    _, email = account(app)
    browser = a.SignedIn(app, email)
    who = a.identity(app, browser)

    response = logout_waits_for_the_change(app, browser, browser, browser.logout, "Change before logout")

    assert response.status_code == 204
    refused_afterwards(app, who, "Change after logout")


def test_15_change_waits_for_a_logout_and_then_fails(app_under_test):
    app = app_under_test
    user_id, email = account(app)
    browser = a.SignedIn(app, email)
    change = a.HeldChange(app, a.identity(app, browser), "Change during logout")
    change.go.set()
    with a.threads() as pool:
        with app.state.db() as db, db.begin():
            sessions.revalidate(db, a.identity(app, browser), modify=True)  # logout's lock
            sessions.delete_one(db, browser.token_hash)
            running = pool.submit(change.run)
            a.wait_until_blocked(app)
        with pytest.raises(ApiError) as caught:
            running.result(timeout=15)

    assert caught.value.status == 401
    assert a.ticket_count(app, "Change during logout") == 0
    assert a.session_rows(app, user_id) == []


def test_16_login_presenting_a_session_waits_for_its_owners_change(app_under_test):
    app = app_under_test
    _, mine = account(app)
    other_id, theirs = account(app)
    their_browser = a.SignedIn(app, theirs)
    who = a.identity(app, their_browser)
    intruder = a.client(app)
    intruder.cookies.set(a.COOKIE, their_browser.cookie)

    response = logout_waits_for_the_change(
        app, their_browser, their_browser, lambda: a.post_login(intruder, mine), "Change before login"
    )

    assert response.status_code == 200
    assert a.session_rows(app, other_id) == []
    refused_afterwards(app, who, "Change after login")


def test_05_revoking_an_account_waits_for_its_change(app_under_test):
    app = app_under_test
    user_id, email = account(app)
    browser = a.SignedIn(app, email)
    who = a.identity(app, browser)

    def deactivate():
        with app.state.db() as db, db.begin():
            a.revoke_account(db, user_id)

    logout_waits_for_the_change(app, browser, browser, deactivate, "Change before revocation")
    refused_afterwards(app, who, "Change after revocation")


def test_17_logout_of_a_busy_account_times_out_and_can_be_retried(app_under_test):
    app = app_under_test
    user_id, email = account(app)
    browser = a.SignedIn(app, email)
    with app.state.db() as db, db.begin():
        sessions.lock_user(db, user_id, modify=False)  # held longer than lock_timeout
        started = time.monotonic()
        response = browser.logout()
        waited = time.monotonic() - started

    assert (response.status_code, code(response)) == (409, "CONCURRENT_UPDATE")
    assert 4.5 < waited < 12
    assert len(a.session_rows(app, user_id)) == 1
    assert browser.logout().status_code == 204
