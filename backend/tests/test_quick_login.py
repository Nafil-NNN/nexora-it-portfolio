"""Quick sign-in where no database is needed: when it is off, and what is checked first."""

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import AppEnv, Settings
from app.http import SecurityMiddleware, demo_refuses
from app.main import create_app

ORIGIN = "https://demo.example.com"


def settings(**changes) -> Settings:
    values = {"app_env": AppEnv.PRODUCTION, "demo_mode": True, "allowed_origin": ORIGIN,
              "database_url": "postgresql+psycopg://nexora_demo_app:x@127.0.0.1:1/nexora_demo"}
    return Settings(_env_file=None, **values | changes)


def enter(client, **headers):
    return client.post("/api/v1/auth/demo-login", json={"role": "admin"}, headers=headers)


def test_quick_sign_in_is_off_unless_asked_for():
    client = TestClient(create_app(settings()), base_url=ORIGIN)

    assert client.get("/api/v1/auth/demo-accounts").json() == {"accounts": []}
    response = enter(client, origin=ORIGIN)
    assert response.status_code == 404 and "set-cookie" not in response.headers


def test_quick_sign_in_needs_demo_mode():
    with pytest.raises(ValidationError, match="DEMO_QUICK_LOGIN"):
        settings(app_env=AppEnv.TEST, demo_mode=False, demo_quick_login=True)


def test_quick_sign_in_lists_roles_without_addresses():
    client = TestClient(create_app(settings(demo_quick_login=True)), base_url=ORIGIN)

    body = client.get("/api/v1/auth/demo-accounts").json()

    assert [a["role"] for a in body["accounts"]] == ["admin", "it_support", "employee"]
    assert "@" not in str(body)


def test_quick_sign_in_checks_the_origin_before_anything_else():
    client = TestClient(create_app(settings(demo_quick_login=True)), base_url=ORIGIN)

    for headers in ({}, {"origin": "https://evil.example"}, {"origin": "null"}):
        assert enter(client, **headers).json()["error"]["code"] == "CSRF_FAILED"


def test_the_demonstration_accepts_quick_sign_in_and_nothing_near_it():
    assert not demo_refuses("POST", "/api/v1/auth/demo-login")
    assert demo_refuses("POST", "/api/v1/auth/demo-accounts")


def test_pages_keep_the_referrer_to_this_site_and_the_api_sends_none():
    """Firefox and Safari send "Origin: null" from a page served with "no-referrer"."""
    sent: dict[str, str] = {}

    async def application(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    wrapped = SecurityMiddleware(application, hsts=True, demo=True, web=True)
    client = TestClient(wrapped, base_url=ORIGIN)
    for path in ("/", "/admin/users", "/api/v1/health"):
        sent[path] = client.get(path).headers["referrer-policy"]

    assert sent == {"/": "same-origin", "/admin/users": "same-origin", "/api/v1/health": "no-referrer"}
