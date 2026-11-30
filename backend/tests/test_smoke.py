"""Smoke tests: the API starts, follows the documentation policy, and hashing works."""

import pytest
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi.testclient import TestClient

from app.config import Settings, SettingsError, load_settings
from app.main import create_app


def client(app_env: str) -> TestClient:
    settings = Settings(
        _env_file=None,
        app_env=app_env,
        database_url="postgresql+psycopg://nexora_app@localhost/nexora_dev",
        allowed_origin="https://tickets.example.com",
        demo_mode=app_env == "production",
    )
    return TestClient(create_app(settings))


@pytest.mark.parametrize("app_env", ["development", "test", "production"])
def test_health_returns_only_ok(app_env):
    response = client(app_env).get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_api_documentation_is_available_only_outside_production(path):
    assert client("development").get(path).status_code == 200
    assert client("test").get(path).status_code == 200
    assert client("production").get(path).status_code == 404


def test_startup_fails_without_configuration(monkeypatch, tmp_path):
    monkeypatch.setattr("app.main.load_settings", lambda: load_settings(tmp_path / "missing.env"))

    with pytest.raises(SettingsError, match="APP_ENV"):
        create_app()


def test_argon2id_hash_and_verify():
    # Library defaults, to prove the package works. Authentication is not implemented yet.
    hasher = PasswordHasher()
    hashed = hasher.hash("synthetic-smoke-value")

    assert hashed.startswith("$argon2id$")
    assert hasher.verify(hashed, "synthetic-smoke-value")
    with pytest.raises(VerifyMismatchError):
        hasher.verify(hashed, "some-other-value")
