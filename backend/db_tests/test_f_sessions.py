"""Session expiry and touch, CSRF, request order, and rate limits through the API."""

import pytest

from app.auth.rate_limit import RateLimits
from db_tests import auth_support as a


def code(response):
    return response.json()["error"]["code"]


@pytest.fixture
def signed_in(app_under_test):
    user_id, email = a.make_user(app_under_test)
    return app_under_test, user_id, a.SignedIn(app_under_test, email)


def last_seen(app, user_id):
    return a.session_rows(app, user_id)[0].last_seen_at


@pytest.mark.parametrize(
    "created,seen,expires_in,alive",
    [
        (3600, 29 * 60, 3600, True),
        (3600, 30 * 60 + 1, 3600, False),  # idle for 30 minutes
        (8 * 3600 - 60, 30, 60, True),
        (8 * 3600 + 1, 30, -1, False),  # absolute lifetime over, however active
    ],
    ids=["idle-ok", "idle-expired", "absolute-ok", "absolute-expired"],
)
def test_expiry(signed_in, created, seen, expires_in, alive):
    app, _, browser = signed_in
    a.age_session(app, browser.token_hash, created=created, seen=seen, expires_in=expires_in)

    assert browser.me().status_code == (200 if alive else 401)


def test_touch_happens_at_most_once_a_minute_and_stays_within_expiry(signed_in):
    app, user_id, browser = signed_in
    a.age_session(app, browser.token_hash, created=600, seen=30, expires_in=3600)
    before = last_seen(app, user_id)
    assert browser.me().status_code == 200
    assert last_seen(app, user_id) == before

    a.age_session(app, browser.token_hash, created=600, seen=90, expires_in=20)
    before = last_seen(app, user_id)
    assert browser.me().status_code == 200

    row = a.session_rows(app, user_id)[0]
    assert before < row.last_seen_at <= row.expires_at


def test_inactive_account_loses_access_at_once(signed_in):
    app, user_id, browser = signed_in
    a.execute(app, "UPDATE users SET is_active = false, deactivated_at = clock_timestamp() WHERE id = :i", i=user_id)

    assert browser.me().status_code == 401
    assert browser.logout().status_code == 401


def test_tampered_or_unknown_cookie_is_401(signed_in):
    app, _, browser = signed_in
    swapped = ("A" if browser.cookie[0] != "A" else "B") + browser.cookie[1:]
    for value in [swapped, "x" * 43, browser.cookie + "x"]:
        http = a.client(app)
        http.cookies.set(a.COOKIE, value)
        assert http.get("/api/v1/auth/me").status_code == 401


@pytest.mark.parametrize("path", ["logout", "change-password"])
@pytest.mark.parametrize(
    "headers",
    [{"x-csrf-token": ""}, {"x-csrf-token": "c" * 43}, {"x-csrf-token": "wrong"},
     {"origin": "http://evil.example"}, {"origin": "null"}, {"origin": "http://testserver:81"}],
    ids=["no-token", "other-token", "short-token", "foreign", "null", "port"],
)
def test_failed_csrf_or_origin_changes_nothing_and_does_not_extend(signed_in, path, headers):
    app, user_id, browser = signed_in
    a.age_session(app, browser.token_hash, created=600, seen=300, expires_in=3600)
    before = a.session_rows(app, user_id)

    response = browser.http.post(
        f"/api/v1/auth/{path}", headers=browser.headers(**headers),
        content=b'{"current_password":"%s","new_password":"%s"}'
        % (a.PASSWORD.encode(), a.OTHER_PASSWORD.encode()),
    )

    assert (response.status_code, code(response)) == (403, "CSRF_FAILED")
    assert a.session_rows(app, user_id) == before
    assert browser.me().status_code == 200


def test_another_users_csrf_token_is_refused(app_under_test):
    app = app_under_test
    first = a.SignedIn(app, a.make_user(app)[1])
    second = a.SignedIn(app, a.make_user(app)[1])

    assert first.logout(**{"x-csrf-token": second.csrf}).status_code == 403


def test_logout_needs_no_content_type_but_change_password_does(signed_in):
    _, _, browser = signed_in
    wrong_type = browser.http.post("/api/v1/auth/change-password", content=b"{}",
                                   headers=browser.headers(**{"content-type": "text/plain"}))
    unknown_field = browser.http.post(
        "/api/v1/auth/change-password", headers=browser.headers(),
        json={"current_password": a.PASSWORD, "new_password": a.OTHER_PASSWORD, "role": "admin"},
    )

    assert wrong_type.status_code == 415
    assert unknown_field.status_code == 422
    assert browser.logout().status_code == 204


def test_login_limit_per_address_with_retry_after_and_no_account_difference(db, clean_rows):
    with a.application(db, **a.default_limits()) as app:
        clock = {"now": 1000.0}
        app.state.limits = RateLimits(clock=lambda: clock["now"])
        _, email = a.make_user(app)
        known, unknown = a.client(app, "198.51.100.1"), a.client(app, "198.51.100.2")

        for http, who in [(known, email), (unknown, "nobody@example.com")]:
            answers = [a.post_login(http, who, "wrong-password-xyz").status_code for _ in range(10)]
            blocked = a.post_login(http, who, a.PASSWORD)
            assert answers == [401] * 10
            assert (blocked.status_code, code(blocked), blocked.headers["retry-after"]) == (429, "RATE_LIMITED", "300")

        spoofed = a.post_login(known, email, **{"x-forwarded-for": "203.0.113.77"})
        assert spoofed.status_code == 429  # forwarding headers are ignored by default
        clock["now"] += 300
        a.execute(app, "UPDATE users SET locked_until = NULL, failed_login_count = 0")
        assert a.post_login(known, email).status_code == 200


def test_every_attempt_with_the_right_origin_counts(db, clean_rows):
    with a.application(db, **a.default_limits()) as app:
        http = a.client(app)
        for _ in range(20):  # refused before counting
            assert http.post("/api/v1/auth/login", content=b"x", headers={"origin": "null"}).status_code == 403
        for _ in range(10):  # counted although unusable
            assert http.post("/api/v1/auth/login", content=b"x", headers={"origin": a.ORIGIN}).status_code == 415
        assert a.post_login(http, "nobody@example.com").status_code == 429


def test_global_login_limit_behind_a_trusted_proxy(db, clean_rows):
    with a.application(db, trusted_proxies=("10.0.0.1",), **a.default_limits()) as app:
        proxy = a.client(app, "10.0.0.1")

        def attempt(address):
            return a.post_login(proxy, "nobody@example.com", **{"x-forwarded-for": address})

        per_address = [attempt("203.0.113.5").status_code for _ in range(11)]
        assert per_address == [401] * 10 + [429]
        others = [attempt(f"203.0.113.{n}").status_code for n in range(100, 151)]
        assert others == [401] * 50 + [429]  # 10 + 50 reaches the global 60 per minute


def test_override_raises_the_limit_only_in_test(db, clean_rows):
    with a.application(db, rate_limit_login_per_ip=2, rate_limit_login_global=100) as app:
        http = a.client(app)
        answers = [a.post_login(http, "nobody@example.com").status_code for _ in range(3)]
    assert answers == [401, 401, 429]
