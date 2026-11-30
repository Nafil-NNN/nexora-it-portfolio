"""User management request rules that need no database."""

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings
from app.main import create_app
from app.users import rules
from app.users.router import CreateUserRequest, ListQuery, ResetPasswordRequest, UpdateUserRequest

ORIGIN = "http://localhost:5173"
READS = ["/api/v1/users", "/api/v1/users/1", "/api/v1/users/abc", "/api/v1/users?page=0"]
WRITES = [("post", "/api/v1/users"), ("patch", "/api/v1/users/1"), ("post", "/api/v1/users/1/reset-password"),
          ("patch", "/api/v1/users/abc")]


@pytest.fixture(scope="module")
def client():
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url="postgresql+psycopg://nexora_test_app@127.0.0.1:1/nexora_test",
        allowed_origin=ORIGIN,
    )
    return TestClient(create_app(settings))


@pytest.mark.parametrize("path", READS)
def test_anonymous_reads_are_401_before_input_is_checked(client, path):
    response = client.get(path)

    assert (response.status_code, response.json()["error"]["code"]) == (401, "UNAUTHENTICATED")


@pytest.mark.parametrize("method,path", WRITES)
def test_writes_check_origin_then_session_before_the_body(client, method, path):
    wrong = client.request(method, path, content=b"garbage", headers={"origin": "http://evil.example"})
    anonymous = client.request(method, path, content=b"garbage", headers={"origin": ORIGIN})

    assert (wrong.status_code, wrong.json()["error"]["code"]) == (403, "CSRF_FAILED")
    assert (anonymous.status_code, anonymous.json()["error"]["code"]) == (401, "UNAUTHENTICATED")


def test_there_is_no_way_to_delete_a_user(client):
    assert client.delete("/api/v1/users/1", headers={"origin": ORIGIN}).status_code == 405


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"full_name": None},
        {"role": None},
        {"is_active": None},
        {"temporary_password": None},
        {"is_active": "false"},
        {"is_active": 0},
        {"role": "superuser"},
        {"full_name": "   "},
        {"full_name": "x" * 101},
        {"email": "new@example.com"},
        {"password_hash": "x"},
        {"must_change_password": False},
    ],
)
def test_update_accepts_only_known_non_null_fields(body):
    with pytest.raises(ValidationError):
        UpdateUserRequest.model_validate(body)


@pytest.mark.parametrize(
    "change",
    [
        {"email": "not-an-email"}, {"email": "a@b"}, {"email": 5}, {"full_name": ""},
        {"full_name": "a\nb"}, {"role": "Admin"}, {"temporary_password": 123456789012},
        {"is_active": False}, {"id": 7},
    ],
)
def test_create_rejects_bad_or_extra_fields(change):
    body = {"email": "new@example.com", "full_name": "New Person", "role": "employee",
            "temporary_password": "synthetic-temporary-1"} | change
    with pytest.raises(ValidationError):
        CreateUserRequest.model_validate(body)


def test_create_normalizes_email_and_name():
    request = CreateUserRequest.model_validate(
        {"email": "  New.Person@Example.COM ", "full_name": "  New Person ", "role": "employee",
         "temporary_password": "synthetic-temporary-1"})

    assert (request.email, request.full_name) == ("new.person@example.com", "New Person")


def test_reset_needs_exactly_the_temporary_password():
    for body in [{}, {"temporary_password": "x", "extra": 1}, {"password": "x"}]:
        with pytest.raises(ValidationError):
            ResetPasswordRequest.model_validate(body)


def test_list_query_defaults_and_bounds():
    query = ListQuery.model_validate({})
    assert (query.page, query.page_size, query.role, query.is_active) == (1, 20, None, None)
    assert ListQuery.model_validate({"page_size": "100"}).page_size == 100
    for bad in [{"page": "0"}, {"page_size": "101"}, {"page_size": "0"}, {"page": "x"},
                {"role": "owner"}, {"is_active": "1"}, {"is_active": "yes"}, {"sort": "email"}]:
        with pytest.raises(ValidationError):
            ListQuery.model_validate(bad)


def test_account_rules_are_shared_with_the_commands():
    with pytest.raises(ValueError, match="plain email"):
        rules.email("a b@example.com")
    with pytest.raises(ValueError, match="1 to 100"):
        rules.full_name("")
