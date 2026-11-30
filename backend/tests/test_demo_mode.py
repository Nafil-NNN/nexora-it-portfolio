"""The public demonstration: its one database target, its configuration and what it refuses.

No database is contacted. All values are synthetic.
"""

from itertools import product

import pytest
from fastapi.testclient import TestClient

from app.auth.client_ip import header_address
from app.config import AppEnv, Settings, SettingsError, load_migration_settings, load_settings
from app.db.guard import GuardError, check_migration_target
from app.db.runtime import RUNTIME_TARGETS, check_runtime_identity
from app.http import demo_refuses
from app.main import create_app

ORIGIN = "https://demo.example.com"
SECRET = "SYNTHETIC-db-password"
REMOTE = f"postgresql+psycopg://nexora_demo_app:{SECRET}@db.example.com/nexora_demo"


def settings(**changes) -> Settings:
    values = {
        "app_env": "production", "demo_mode": True, "allowed_origin": ORIGIN,
        # Nothing listens on port 1: these tests must not reach any database.
        "database_url": f"postgresql+psycopg://nexora_demo_app:{SECRET}@127.0.0.1:1/nexora_demo",
    }
    return Settings(_env_file=None, **(values | changes))


# Exactly one production database.


def test_the_only_production_targets_are_the_demonstration():
    assert {t for t in RUNTIME_TARGETS if t[0] is AppEnv.PRODUCTION} == {
        (AppEnv.PRODUCTION, "nexora_demo", "nexora_demo_app")}
    check_runtime_identity(AppEnv.PRODUCTION, "nexora_demo", "nexora_demo_app", "nexora_demo_app")
    assert check_migration_target(
        AppEnv.PRODUCTION, "nexora_demo", "nexora_demo_owner", "nexora_demo_owner",
        destructive=False) == "nexora_demo_app"


DATABASES = ["nexora_demo", "nexora_demo_copy", "nexora_dev", "nexora_test", "nexora_e2e",
             "neondb", "postgres"]
ROLES = ["nexora_demo_app", "nexora_demo_owner", "nexora_app", "neondb_owner", "postgres"]


@pytest.mark.parametrize("app_env,database,role", list(product(AppEnv, DATABASES, ROLES)))
def test_the_demonstration_names_open_nothing_else(app_env, database, role):
    runtime = (app_env, database, role) == (AppEnv.PRODUCTION, "nexora_demo", "nexora_demo_app")
    migration = (app_env, database, role) == (AppEnv.PRODUCTION, "nexora_demo", "nexora_demo_owner")
    if app_env is AppEnv.PRODUCTION or database.startswith("nexora_demo") or "demo" in role:
        if not runtime:
            with pytest.raises(GuardError):
                check_runtime_identity(app_env, database, role, role)
        if not migration:
            with pytest.raises(GuardError):
                check_migration_target(app_env, database, role, role, destructive=False)


def test_the_demonstration_database_cannot_be_downgraded():
    with pytest.raises(GuardError, match="downgrade"):
        check_migration_target(
            AppEnv.PRODUCTION, "nexora_demo", "nexora_demo_owner", "nexora_demo_owner",
            destructive=True)


# Configuration.


def test_production_must_be_the_demonstration():
    with pytest.raises(ValueError, match="DEMO_MODE must be true"):
        settings(demo_mode=False)


def test_demo_mode_is_not_for_development():
    with pytest.raises(ValueError, match="production and test only"):
        settings(app_env="development")


@pytest.mark.parametrize("query", ["", "?sslmode=require", "?sslmode=prefer", "?sslmode=disable",
                                   "?sslmode=verify-ca"])
def test_a_remote_production_database_needs_verified_tls(query):
    with pytest.raises(ValueError, match="verify-full") as caught:
        settings(database_url=REMOTE + query)
    assert SECRET not in str(caught.value.errors(include_input=False))


def test_verified_tls_is_accepted():
    settings(database_url=REMOTE + "?sslmode=verify-full&sslrootcert=/etc/ssl/certs/ca-certificates.crt")


@pytest.mark.parametrize("parameter", ["host=elsewhere.example", "hostaddr=203.0.113.5",
                                       "dbname=neondb", "user=postgres", "service=x", "options=-c x=1"])
def test_production_url_parameters_cannot_redirect_the_connection(parameter):
    with pytest.raises(ValueError, match="may only carry"):
        settings(database_url=f"{REMOTE}?sslmode=verify-full&{parameter}")


def test_the_migration_connection_needs_verified_tls_too(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MIGRATION_DATABASE_URL",
                       f"postgresql+psycopg://nexora_demo_owner:{SECRET}@db.example.com/nexora_demo")
    with pytest.raises(SettingsError, match="verify-full") as caught:
        load_migration_settings(tmp_path / "missing.env")
    assert SECRET not in str(caught.value)


def test_the_owner_role_is_never_accepted_by_the_api():
    with pytest.raises(ValueError, match="low-privilege"):
        settings(database_url=f"postgresql+psycopg://nexora_demo_owner:{SECRET}@127.0.0.1/nexora_demo")


def test_a_client_address_header_needs_trusted_proxies():
    with pytest.raises(ValueError, match="needs TRUSTED_PROXIES"):
        settings(client_ip_header="cf-connecting-ip")


def test_diagnostics_are_only_for_the_demonstration():
    with pytest.raises(ValueError, match="only in demo mode"):
        settings(app_env="test", demo_mode=False, client_ip_diagnostics=True)


def test_demo_settings_come_from_the_environment(monkeypatch, tmp_path):
    for name, value in {
        "APP_ENV": "production", "DEMO_MODE": "true", "ALLOWED_ORIGIN": ORIGIN,
        "DATABASE_URL": REMOTE + "?sslmode=verify-full", "TRUSTED_PROXIES": "10.0.0.0/8",
        "CLIENT_IP_HEADER": "cf-connecting-ip",
    }.items():
        monkeypatch.setenv(name, value)
    loaded = load_settings(tmp_path / "missing.env")

    assert loaded.demo_mode and loaded.client_ip_header == "cf-connecting-ip"
    assert loaded.secure_cookies and not loaded.api_docs_enabled


# What a visitor cannot do.


REFUSED = [
    ("POST", "/api/v1/auth/change-password"),
    ("POST", "/api/v1/users"),
    ("PATCH", "/api/v1/users/2"),
    ("POST", "/api/v1/users/2/reset-password"),
    ("DELETE", "/api/v1/users/2"),
    ("PUT", "/api/v1/users/2"),
    ("POST", "/api/v1/users/"),
    ("POST", "/api/v1/auth/login/"),
    ("POST", "/api/v1/tickets/1/status/"),
    ("PATCH", "/api/v1/tickets/1"),
    ("DELETE", "/api/v1/tickets/1"),
    ("POST", "/api/v1/anything-added-later"),
]
ALLOWED = [
    ("POST", "/api/v1/auth/login"), ("POST", "/api/v1/auth/logout"), ("POST", "/api/v1/tickets"),
    ("PUT", "/api/v1/tickets/7/assignee"), ("POST", "/api/v1/tickets/7/status"),
    ("GET", "/api/v1/users"), ("GET", "/api/v1/auth/me"), ("HEAD", "/"),
]


@pytest.mark.parametrize("method,path", REFUSED)
def test_the_demonstration_refuses_account_and_unlisted_changes(tmp_path, method, path):
    client = TestClient(create_app(settings(audit_log_dir=tmp_path / "audit")), base_url=ORIGIN)
    response = client.request(method, path, json={}, headers={"origin": ORIGIN})

    assert (response.status_code, response.json()["error"]["code"]) == (403, "DEMO_RESTRICTED")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-robots-tag"] == "noindex, nofollow"


@pytest.mark.parametrize("method,path", ALLOWED)
def test_signing_in_and_ticket_work_are_not_restricted(method, path):
    assert not demo_refuses(method, path)


def test_every_changing_route_is_either_allowed_or_an_account_change():
    app = create_app(settings())
    changing = {
        (method.upper(), path.replace("{ticket_id}", "1").replace("{user_id}", "1"))
        for path, operations in app.openapi()["paths"].items()
        for method in operations if method.upper() not in ("GET", "HEAD", "OPTIONS")
    }
    refused = {item for item in changing if demo_refuses(*item)}

    assert refused == {
        ("POST", "/api/v1/auth/change-password"), ("POST", "/api/v1/users"),
        ("PATCH", "/api/v1/users/1"), ("POST", "/api/v1/users/1/reset-password"),
    }


def test_nothing_is_restricted_outside_the_demonstration():
    app = create_app(settings(app_env="test", demo_mode=False))
    response = TestClient(app).post("/api/v1/users", json={}, headers={"origin": "http://evil.example"})

    assert response.json()["error"]["code"] == "CSRF_FAILED"
    assert "x-robots-tag" not in response.headers


# The client address.


@pytest.mark.parametrize("peer,values,expected", [
    ("10.1.2.3", ["203.0.113.7"], "203.0.113.7"),
    ("10.1.2.3", ["2001:db8::1"], "2001:db8::1"),
    ("10.1.2.3", [], "10.1.2.3"),
    ("10.1.2.3", ["203.0.113.7", "198.51.100.9"], "10.1.2.3"),  # sent twice
    ("10.1.2.3", ["203.0.113.7, 198.51.100.9"], "10.1.2.3"),    # a list is not one address
    ("10.1.2.3", ["not-an-address"], "10.1.2.3"),
    ("198.51.100.4", ["203.0.113.7"], "198.51.100.4"),          # the peer is not a trusted proxy
    ("unknown", ["203.0.113.7"], "unknown"),
])
def test_a_client_address_header_counts_only_from_a_trusted_proxy(peer, values, expected):
    assert header_address(peer, values, ["10.0.0.0/8"]) == expected


# The web client served by the API.


@pytest.fixture
def built(tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>NEXORA IT</title>", encoding="utf-8")
    (tmp_path / "assets" / "app-abc123.js").write_text("export {}", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside the assets", encoding="utf-8")
    return tmp_path


def web(built) -> TestClient:
    return TestClient(create_app(settings(web_dist_dir=built)), base_url=ORIGIN)


@pytest.mark.parametrize("path", ["/", "/tickets", "/admin/users/3", "/docs", "/secret.txt",
                                  "/../secret.txt", "/%2e%2e/secret.txt"])
def test_every_other_path_answers_with_the_page(built, path):
    response = web(built).get(path)

    assert response.status_code == 200
    assert response.text.startswith("<!doctype html>")
    assert response.headers["cache-control"] == "no-store"


def test_the_page_has_a_strict_content_policy(built):
    headers = web(built).get("/").headers
    policy = headers["content-security-policy"]

    assert "default-src 'none'" in policy and "script-src 'self'" in policy
    assert "unsafe" not in policy and "http" not in policy
    assert headers["x-frame-options"] == "DENY"
    assert "strict-transport-security" in headers


def test_built_files_are_served_and_cached(built):
    response = web(built).get("/assets/app-abc123.js")

    assert response.status_code == 200 and "javascript" in response.headers["content-type"]
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"


@pytest.mark.parametrize("path", ["/assets/missing.js", "/assets/../secret.txt",
                                  "/assets/%2e%2e/secret.txt", "/api", "/api/v1/nothing"])
def test_missing_files_and_unknown_api_paths_are_not_found(built, path):
    response = web(built).get(path)

    assert "outside the assets" not in response.text
    if "secret" not in path:
        assert response.status_code == 404
        assert response.headers["cache-control"] == "no-store"


def test_a_missing_build_stops_startup(tmp_path):
    with pytest.raises(RuntimeError, match="built web client"):
        create_app(settings(web_dist_dir=tmp_path))
