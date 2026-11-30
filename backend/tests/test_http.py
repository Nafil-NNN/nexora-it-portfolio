"""Request checks that are decided before the database is needed, and the runtime guard rules."""

import logging
from itertools import product

import pytest
from fastapi import Response
from fastapi.testclient import TestClient

from app.auth import router
from app.auth.dependencies import cookie_name
from app.cli import clean_email, clean_name, main
from app.config import AppEnv, Settings
from app.db.guard import GuardError
from app.db.runtime import check_runtime_identity
from app.main import create_app
from app.auth.service import AdminError

ORIGIN = "http://localhost:5173"
SECRET = "SYNTHETIC-db-password"
LOGIN = {"email": "someone@example.com", "password": "synthetic-password-1"}


def make_settings(**changes) -> Settings:
    values = {
        "app_env": "test",
        # Nothing listens on port 1: these tests must not reach any database.
        "database_url": f"postgresql+psycopg://nexora_test_app:{SECRET}@127.0.0.1:1/nexora_test",
        "allowed_origin": ORIGIN,
    }
    return Settings(_env_file=None, **(values | changes))


@pytest.fixture(scope="module")
def client():
    return TestClient(create_app(make_settings(rate_limit_login_per_ip=10_000, rate_limit_login_global=10_000)))


def error_code(response):
    return response.json()["error"]["code"]


MUTATIONS = ["/api/v1/auth/login", "/api/v1/auth/logout", "/api/v1/auth/change-password"]
BAD_ORIGINS = [None, "null", "http://evil.example", "http://localhost:5174", "https://localhost:5173",
               "http://localhost:5173/", "HTTP://LOCALHOST:5173", "http://localhost"]


@pytest.mark.parametrize("path,origin", list(product(MUTATIONS, BAD_ORIGINS)))
def test_wrong_origin_is_refused_on_every_mutation(client, path, origin):
    headers = {"referer": ORIGIN + "/"}  # there is no Referer fallback
    if origin is not None:
        headers["origin"] = origin
    response = client.post(path, content=b"not even json", headers=headers)

    assert (response.status_code, error_code(response)) == (403, "CSRF_FAILED")


def test_two_origin_headers_are_refused(client):
    response = client.post(MUTATIONS[0], json=LOGIN, headers=[("origin", ORIGIN), ("origin", ORIGIN)])

    assert response.status_code == 403


@pytest.mark.parametrize("content_type", [None, "text/plain", "application/x-www-form-urlencoded",
                                          "multipart/form-data", "application/jsonx"])
def test_login_requires_json(client, content_type):
    headers = {"origin": ORIGIN} | ({"content-type": content_type} if content_type else {})
    response = client.post(MUTATIONS[0], content=b"{}", headers=headers)

    assert (response.status_code, error_code(response)) == (415, "UNSUPPORTED_MEDIA_TYPE")


@pytest.mark.parametrize(
    "body",
    [b"", b"not json", b"[]", b"{}", b'{"email":"a@example.com"}',
     b'{"email":"a@example.com","password":"x","remember":true}',
     b'{"email":5,"password":"x"}', b'{"email":"a@example.com","password":12345678901234}',
     b'{"email":"","password":"x"}', b'{"email":"a\\u0000@example.com","password":"x"}',
     b'{"email":"a@example.com","password":""}',
     b'{"email":"a@example.com","password":"\\ud800"}',
     b'{"email":"a@example.com","password":"' + b"p" * 129 + b'"}',
     b'{"email":"' + b"e" * 255 + b'","password":"x"}',
     b'{"email":"a@example.com","password":"' + b"p" * 20_000 + b'"}'],
)
def test_invalid_login_bodies_are_422_in_the_standard_shape(client, body):
    response = client.post(MUTATIONS[0], content=body,
                           headers={"origin": ORIGIN, "content-type": "application/json; charset=utf-8"})

    assert (response.status_code, error_code(response)) == (422, "VALIDATION_ERROR")
    assert set(response.json()["error"]) == {"code", "message", "details"}


def test_validation_errors_do_not_echo_values(client):
    body = {"email": "a@example.com", "password": "MARKER-secret" * 20, "extra": "MARKER-extra"}
    response = client.post(MUTATIONS[0], json=body, headers={"origin": ORIGIN})

    assert response.status_code == 422
    assert "MARKER" not in response.text


@pytest.mark.parametrize("path", ["/api/v1/auth/logout", "/api/v1/auth/change-password"])
@pytest.mark.parametrize("cookie", [None, "short", "!" * 43])
def test_no_session_is_401_before_csrf_content_type_or_body(path, cookie):
    client = TestClient(create_app(make_settings()), cookies={"nexora_session": cookie} if cookie else None)
    response = client.post(path, content=b"garbage", headers={"origin": ORIGIN})

    assert (response.status_code, error_code(response)) == (401, "UNAUTHENTICATED")


def test_logout_without_a_session_clears_the_cookie(client):
    response = client.post("/api/v1/auth/logout", headers={"origin": ORIGIN})

    assert response.status_code == 401
    assert response.headers["set-cookie"].startswith('nexora_session=""') or "Max-Age=0" in response.headers["set-cookie"]


def test_me_without_a_session_is_401(client):
    response = client.get("/api/v1/auth/me")

    assert (response.status_code, error_code(response)) == (401, "UNAUTHENTICATED")


def test_unknown_routes_and_methods_use_the_error_shape(client):
    assert error_code(client.get("/api/v1/nothing")) == "NOT_FOUND"
    assert error_code(client.get("/api/v1/auth/login")) == "METHOD_NOT_ALLOWED"


def test_security_headers(client):
    headers = client.get("/api/v1/health").headers

    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["cache-control"] == "no-store"
    assert headers["content-security-policy"] == "default-src 'none'; frame-ancestors 'none'"
    assert "strict-transport-security" not in headers
    assert not any(name.startswith("access-control-") for name in headers)  # no CORS


PRODUCTION = {"app_env": "production", "allowed_origin": "https://tickets.example.com", "demo_mode": True}


def test_production_sends_hsts():
    app = create_app(make_settings(**PRODUCTION))

    assert "strict-transport-security" in TestClient(app).get("/api/v1/health").headers


def test_an_environment_without_a_database_target_refuses_to_start(monkeypatch):
    monkeypatch.setattr("app.db.runtime.RUNTIME_TARGETS", frozenset())
    app = create_app(make_settings(**PRODUCTION))

    with pytest.raises(GuardError, match="no database target"):
        with TestClient(app):
            pass


def test_database_failure_is_a_plain_500_and_logs_no_values(client, caplog):
    with caplog.at_level(logging.DEBUG):
        response = client.post(MUTATIONS[0], json=LOGIN, headers={"origin": ORIGIN})

    assert (response.status_code, error_code(response)) == (500, "INTERNAL_ERROR")
    for text in (response.text, caplog.text):
        assert SECRET not in text and LOGIN["password"] not in text and LOGIN["email"] not in text


@pytest.mark.parametrize("secure", [True, False])
def test_cookie_flags(secure):
    class State:
        settings = make_settings(
            app_env="production" if secure else "development",
            allowed_origin="https://tickets.example.com" if secure else ORIGIN,
            demo_mode=secure,
        )

    class App:
        state = State()

    class FakeRequest:
        app = App()

    response = Response()
    router._set_cookie(FakeRequest(), response, "v" * 43)
    cookie = response.headers["set-cookie"]
    parts = {p.strip().lower() for p in cookie.split(";")}

    assert cookie.startswith(("__Host-nexora_session=" if secure else "nexora_session=") + "v" * 43)
    assert {"httponly", "samesite=lax", "path=/"} <= parts
    assert ("secure" in parts) is secure
    assert not any(p.startswith(("domain", "max-age", "expires")) for p in parts)
    assert cookie_name(secure) in cookie


PAIRS = list(product(AppEnv, ["nexora_dev", "nexora_test", "nexora_e2e", "postgres", "x_test"],
                     ["nexora_app", "nexora_test_app", "nexora_owner", "nexora_test_owner", "postgres"]))
ALLOWED = {
    (AppEnv.DEVELOPMENT, "nexora_dev", "nexora_app"),
    (AppEnv.TEST, "nexora_test", "nexora_test_app"),
    (AppEnv.TEST, "nexora_e2e", "nexora_test_app"),
}
# The demonstration target is checked on its own in test_demo_mode.py.


@pytest.mark.parametrize("app_env,database,role", PAIRS)
def test_runtime_guard_accepts_only_exact_application_pairs(app_env, database, role):
    if (app_env, database, role) in ALLOWED:
        check_runtime_identity(app_env, database, role, role)
    else:
        with pytest.raises(GuardError):
            check_runtime_identity(app_env, database, role, role)


def test_runtime_guard_refuses_a_switched_role():
    with pytest.raises(GuardError, match="session_user"):
        check_runtime_identity(AppEnv.TEST, "nexora_test", "nexora_test_app", "postgres")


def test_cli_refuses_to_run_without_a_terminal(monkeypatch, capsys):
    monkeypatch.setattr("app.cli.has_console", lambda: False)

    assert main(["create-admin"]) == 2
    assert "interactive terminal" in capsys.readouterr().out


def test_cli_input_rules():
    assert clean_email("  Admin@Example.COM ") == "admin@example.com"
    assert clean_name("  Aina Demo ") == "Aina Demo"
    for bad in ["", "a", "a@b", "a b@example.com", "a@example..com", "ä@example.com"]:
        with pytest.raises(AdminError):
            clean_email(bad)
    for bad in ["", "   ", "x" * 101, "a\tb"]:
        with pytest.raises(AdminError):
            clean_name(bad)
