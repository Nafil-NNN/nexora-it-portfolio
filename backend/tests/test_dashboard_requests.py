"""Dashboard rules that need no database."""

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.dashboard.router import ByStatus, DashboardOut
from app.db.models import STATUSES
from app.main import create_app

PATH = "/api/v1/dashboard"


@pytest.fixture(scope="module")
def client():
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url="postgresql+psycopg://nexora_test_app@127.0.0.1:1/nexora_test",
        allowed_origin="http://localhost:5173",
    )
    return TestClient(create_app(settings))


def test_anonymous_is_401_without_a_database(client):
    response = client.get(PATH)

    assert (response.status_code, response.json()["error"]["code"]) == (401, "UNAUTHENTICATED")
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_the_dashboard_is_read_only(client, method):
    response = client.request(method, PATH, headers={"origin": "http://localhost:5173"})

    assert response.status_code == 405


def test_every_status_has_a_field():
    assert tuple(ByStatus.model_fields) == STATUSES


def test_it_takes_no_parameters(client):
    operation = client.get("/openapi.json").json()["paths"][PATH]

    assert list(operation) == ["get"]
    assert "parameters" not in operation["get"] and "requestBody" not in operation["get"]


def test_unassigned_is_left_out_unless_set():
    counts = {"open": 0, "in_progress": 0, "resolved": 0, "closed": 0}

    assert "unassigned" not in DashboardOut(by_status=counts, total=0).model_dump(exclude_none=True)
    assert DashboardOut(by_status=counts, total=0, unassigned=0).model_dump(exclude_none=True)["unassigned"] == 0
