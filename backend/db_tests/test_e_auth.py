"""Sign in, lockout, rehash, password change and the forced change, through the real API."""

import hashlib
import logging

import pytest
from fastapi import Depends

from app.auth import sessions
from app.auth.dependencies import ready_identity, ready_verified_identity
from db_tests import auth_support as a


def code(response):
    return response.json()["error"]["code"]


def test_login_returns_the_user_and_a_protected_cookie(app_under_test):
    app = app_under_test
    user_id, email = a.make_user(app, role="it_support")
    http = a.client(app)

    response = a.post_login(http, f"  {email.upper()} ")

    assert response.status_code == 200
    assert response.json()["user"] == {
        "id": user_id, "email": email, "full_name": "Synthetic Person",
        "role": "it_support", "must_change_password": False,
    }
    cookie = response.headers["set-cookie"].lower()
    assert cookie.startswith("nexora_session=") and "httponly" in cookie and "samesite=lax" in cookie
    assert "domain" not in cookie and "secure" not in cookie  # local HTTP in test
    (row,) = a.session_rows(app, user_id)
    value = http.cookies[a.COOKIE]
    assert row.token_hash == sessions.hash_cookie(value)
    assert row.token_hash != hashlib.sha256(value.encode()).digest()  # hash of the raw token
    assert value.encode() not in bytes(row.token_hash) and value not in row.csrf_token
    assert row.csrf_token == response.json()["csrf_token"] and len(row.csrf_token) == 43
    assert (row.expires_at - row.created_at).total_seconds() == 8 * 3600
    assert row.last_seen_at == row.created_at
    assert http.get("/api/v1/auth/me").json() == response.json()


def test_every_failed_login_looks_the_same(app_under_test):
    app = app_under_test
    _, email = a.make_user(app)
    _, locked = a.make_user(app)
    _, inactive = a.make_user(app)
    a.execute(app, "UPDATE users SET locked_until = clock_timestamp() + interval '5 min' WHERE email = :e", e=locked)
    a.execute(app, "UPDATE users SET is_active = false, deactivated_at = clock_timestamp() WHERE email = :e", e=inactive)
    attempts = [
        ("nobody@example.com", a.PASSWORD), (email, "wrong-password-xyz"),
        (locked, a.PASSWORD), (inactive, a.PASSWORD),
    ]

    responses = [a.post_login(a.client(app), e, p) for e, p in attempts]

    assert {r.status_code for r in responses} == {401}
    assert len({r.text for r in responses}) == 1
    assert code(responses[0]) == "INVALID_CREDENTIALS"
    assert not any("set-cookie" in r.headers for r in responses)


def test_five_failures_lock_and_further_attempts_do_not_extend(app_under_test):
    app = app_under_test
    user_id, email = a.make_user(app)
    for attempt in range(1, 5):
        a.post_login(a.client(app), email, "wrong-password-xyz")
        row = a.user_row(app, user_id)
        assert (row.failed_login_count, row.locked_until) == (attempt, None)

    a.post_login(a.client(app), email, "wrong-password-xyz")
    locked = a.user_row(app, user_id)
    assert locked.failed_login_count == 5
    assert 14 * 60 < (locked.locked_until - locked.updated_at).total_seconds() <= 15 * 60

    for password in ["wrong-password-xyz", a.PASSWORD]:
        assert a.post_login(a.client(app), email, password).status_code == 401
    after = a.user_row(app, user_id)
    assert (after.failed_login_count, after.locked_until) == (5, locked.locked_until)


def test_after_the_lock_runs_out_the_count_starts_again(app_under_test):
    app = app_under_test
    user_id, email = a.make_user(app, failed_login_count=5)
    a.execute(app, "UPDATE users SET locked_until = clock_timestamp() - interval '1 second' WHERE id = :i", i=user_id)

    assert a.post_login(a.client(app), email, "wrong-password-xyz").status_code == 401
    row = a.user_row(app, user_id)
    assert (row.failed_login_count, row.locked_until) == (1, None)


def test_success_resets_the_count(app_under_test):
    app = app_under_test
    user_id, email = a.make_user(app, failed_login_count=4)

    a.SignedIn(app, email)

    row = a.user_row(app, user_id)
    assert (row.failed_login_count, row.locked_until) == (0, None)


def test_old_hash_parameters_are_upgraded_at_login(app_under_test):
    app = app_under_test
    user_id, email = a.make_user(app, password_hash=a.weak_hash(a.PASSWORD))

    a.SignedIn(app, email)

    stored = a.user_row(app, user_id).password_hash
    assert "$m=65536,t=3,p=4$" in stored
    a.SignedIn(app, email)
    assert a.user_row(app, user_id).password_hash == stored  # not rehashed again


def test_failed_login_does_not_rehash(app_under_test):
    app = app_under_test
    old = a.weak_hash(a.PASSWORD)
    user_id, email = a.make_user(app, password_hash=old)

    a.post_login(a.client(app), email, "wrong-password-xyz")

    assert a.user_row(app, user_id).password_hash == old


def test_login_replaces_the_presented_session_and_clears_expired_ones(app_under_test):
    app = app_under_test
    first_id, first = a.make_user(app)
    second_id, second = a.make_user(app)
    browser = a.SignedIn(app, first)
    stale = a.SignedIn(app, second)
    a.age_session(app, stale.token_hash, created=9 * 3600, seen=2 * 3600, expires_in=-3600)

    response = a.post_login(browser.http, second)  # presents the first user's cookie

    assert response.status_code == 200
    assert a.session_rows(app, first_id) == []
    assert len(a.session_rows(app, second_id)) == 1  # new one only: the expired one is gone
    assert response.cookies[a.COOKIE] != browser.cookie


def test_failed_login_keeps_the_presented_session(app_under_test):
    app = app_under_test
    _, email = a.make_user(app)
    browser = a.SignedIn(app, email)

    assert a.post_login(browser.http, email, "wrong-password-xyz").status_code == 401
    assert browser.me().status_code == 200


def test_logout_ends_only_the_current_session(app_under_test):
    app = app_under_test
    user_id, email = a.make_user(app)
    one, two = a.SignedIn(app, email), a.SignedIn(app, email)

    response = one.logout()

    assert response.status_code == 204 and response.content == b""
    assert 'max-age=0' in response.headers["set-cookie"].lower()
    assert len(a.session_rows(app, user_id)) == 1
    assert two.me().status_code == 200
    one.http.cookies.set(a.COOKIE, one.cookie)  # replay the old cookie
    assert one.me().status_code == 401
    again = one.logout()
    assert (again.status_code, code(again)) == (401, "UNAUTHENTICATED")
    assert "set-cookie" in again.headers


def test_change_password_revokes_every_session_and_issues_a_new_one(app_under_test):
    app = app_under_test
    user_id, email = a.make_user(app)
    browser, other = a.SignedIn(app, email), a.SignedIn(app, email)

    response = browser.change_password()

    assert response.status_code == 200
    assert response.json()["user"]["must_change_password"] is False
    assert response.json()["csrf_token"] != browser.csrf
    assert response.cookies[a.COOKIE] != browser.cookie
    assert len(a.session_rows(app, user_id)) == 1
    assert other.me().status_code == 401
    assert browser.me().status_code == 200  # the client now holds the new cookie
    assert a.post_login(a.client(app), email, a.PASSWORD).status_code == 401
    assert a.post_login(a.client(app), email, a.OTHER_PASSWORD).status_code == 200


@pytest.mark.parametrize(
    "current,new,status,field",
    [
        ("wrong-password-xyz", a.OTHER_PASSWORD, 401, None),
        (a.PASSWORD, a.PASSWORD, 422, "new_password"),
        (a.PASSWORD, "short", 422, "new_password"),
        (a.PASSWORD, "x" * 129, 422, "new_password"),
    ],
)
def test_refused_password_changes_change_nothing(app_under_test, current, new, status, field):
    app = app_under_test
    user_id, email = a.make_user(app)
    browser = a.SignedIn(app, email)
    before = a.user_row(app, user_id).password_hash

    response = browser.change_password(current, new)

    assert response.status_code == status
    if field:
        assert response.json()["error"]["details"][0]["field"] == field
    assert a.user_row(app, user_id).password_hash == before
    assert browser.me().status_code == 200


def test_wrong_current_password_is_limited_and_right_ones_are_not_counted(app_under_test):
    app = app_under_test
    _, email = a.make_user(app)
    browser = a.SignedIn(app, email)
    passwords = [a.PASSWORD, a.OTHER_PASSWORD]
    for turn in range(7):  # successful changes never fill the allowance
        assert browser.change_password(passwords[turn % 2], passwords[(turn + 1) % 2]).status_code == 200
        browser.adopt(browser.me().json())
    current = passwords[7 % 2]

    for _ in range(5):
        assert browser.change_password("wrong-password-xyz", "synthetic-password-9").status_code == 401
    blocked = browser.change_password(current, "synthetic-password-9")

    assert (blocked.status_code, code(blocked)) == (429, "RATE_LIMITED")
    assert 0 < int(blocked.headers["retry-after"]) <= 900


def test_temporary_password_allows_only_me_change_and_logout(app_under_test):
    app = app_under_test

    @app.get("/_test/read")
    def read(_=Depends(ready_identity)):
        return {"ok": True}

    @app.post("/_test/change")
    def change(_=Depends(ready_verified_identity)):
        return {"ok": True}

    user_id, email = a.make_user(app, must_change_password=True)
    browser = a.SignedIn(app, email)
    assert browser.body["user"]["must_change_password"] is True
    assert browser.me().status_code == 200
    for response in [browser.http.get("/_test/read"),
                     browser.http.post("/_test/change", headers=browser.headers())]:
        assert (response.status_code, code(response)) == (403, "PASSWORD_CHANGE_REQUIRED")

    changed = browser.change_password()
    browser.adopt(changed.json())

    assert changed.status_code == 200
    assert a.user_row(app, user_id).must_change_password is False
    assert browser.http.get("/_test/read").status_code == 200
    assert browser.http.post("/_test/change", headers=browser.headers()).status_code == 200
    assert browser.logout().status_code == 204


def test_passwords_and_tokens_are_not_logged(app_under_test, caplog):
    app = app_under_test
    _, email = a.make_user(app)
    with caplog.at_level(logging.DEBUG):
        browser = a.SignedIn(app, email)
        a.post_login(a.client(app), email, "wrong-password-xyz")
        browser.change_password()
        browser.adopt(browser.me().json())
        browser.logout()

    for secret in [a.PASSWORD, a.OTHER_PASSWORD, "wrong-password-xyz", browser.cookie, browser.csrf, "$argon2id$"]:
        assert secret not in caplog.text
