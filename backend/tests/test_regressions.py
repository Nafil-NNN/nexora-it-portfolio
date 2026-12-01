"""Regression tests that need no database."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import TimeoutError as PoolTimeout

from app.auth.rate_limit import AUTH_KEYS, MAX_KEYS, TICKET_KEYS, RateLimits
from app.config import Settings
from app.errors import ApiError
from app.main import create_app


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_attempt_refused_by_the_global_limit_is_not_charged_to_the_address():
    clock = Clock()
    limits = RateLimits(login_per_ip=2, login_global=1, clock=clock)
    limits.login_attempt("a")
    for _ in range(5):  # someone else, while the shared allowance is used up
        with pytest.raises(ApiError):
            limits.login_attempt("b")
        limits_b = len(limits.login_ip._hits.get("b", ()))
        assert limits_b == 0
    clock.now += 61

    limits.login_attempt("b")


def test_all_stores_together_stay_within_the_key_cap():
    limits = RateLimits()
    auth = (limits.login_ip, limits.login_all, limits.password)
    stores = (*auth, limits.tickets)

    # Authentication keeps the capacity it had before tickets were added.
    assert (limits.login_ip._max_keys, limits.password._max_keys) == (9_000, 999)
    assert sum(1 if s is limits.login_all else s._max_keys for s in auth) == AUTH_KEYS == 10_000
    assert limits.tickets._max_keys == TICKET_KEYS == 1_000
    assert AUTH_KEYS + TICKET_KEYS == MAX_KEYS == 11_000

    for n in range(MAX_KEYS + 500):
        limits.login_ip.acquire(f"address-{n}")
        limits.password.acquire(n)
        limits.tickets.acquire(n)
    limits.login_all.acquire("all")
    assert (len(limits.login_ip), len(limits.password), len(limits.tickets)) == (9_000, 999, 1_000)
    assert sum(len(s) for s in stores) <= MAX_KEYS


def test_an_exhausted_database_pool_is_a_retryable_429_not_a_500():
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url="postgresql+psycopg://nexora_test_app@127.0.0.1:1/nexora_test",
        allowed_origin="http://localhost:5173",
    )
    app = create_app(settings)

    @app.get("/_test/busy")
    def busy():
        raise PoolTimeout("QueuePool limit reached")

    response = TestClient(app).get("/_test/busy")

    assert (response.status_code, response.json()["error"]["code"]) == (429, "RATE_LIMITED")
    assert response.headers["retry-after"] == "1"
    assert "QueuePool" not in response.text
