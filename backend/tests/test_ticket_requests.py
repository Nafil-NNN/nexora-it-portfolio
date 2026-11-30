"""Ticket request rules that need no database."""

import json

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings
from app.main import create_app
from app.tickets.router import AssignRequest, CreateTicketRequest, ListQuery, StatusRequest
from app.tickets.service import TRANSITIONS

ORIGIN = "http://localhost:5173"
GOOD = {"title": "Laptop cannot join Wi-Fi", "description": "Demo: fails after restart.", "priority": "medium"}


@pytest.fixture(scope="module")
def client():
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url="postgresql+psycopg://nexora_test_app@127.0.0.1:1/nexora_test",
        allowed_origin=ORIGIN,
    )
    return TestClient(create_app(settings))


@pytest.mark.parametrize("path", ["/api/v1/tickets", "/api/v1/tickets/1", "/api/v1/tickets/abc",
                                  "/api/v1/tickets?page=0"])
def test_anonymous_reads_are_401_before_input_is_checked(client, path):
    response = client.get(path)

    assert (response.status_code, response.json()["error"]["code"]) == (401, "UNAUTHENTICATED")


@pytest.mark.parametrize("method,path", [("post", "/api/v1/tickets"), ("put", "/api/v1/tickets/1/assignee"),
                                         ("post", "/api/v1/tickets/1/status")])
def test_writes_check_origin_then_session_before_the_body(client, method, path):
    wrong = client.request(method, path, content=b"junk", headers={"origin": "http://evil.example"})
    anonymous = client.request(method, path, content=b"junk", headers={"origin": ORIGIN})

    assert (wrong.status_code, wrong.json()["error"]["code"]) == (403, "CSRF_FAILED")
    assert (anonymous.status_code, anonymous.json()["error"]["code"]) == (401, "UNAUTHENTICATED")


@pytest.mark.parametrize("method,path", [("delete", "/api/v1/tickets/1"), ("patch", "/api/v1/tickets/1"),
                                         ("put", "/api/v1/tickets/1")])
def test_tickets_cannot_be_deleted_or_edited(client, method, path):
    assert client.request(method, path, headers={"origin": ORIGIN}).status_code == 405


@pytest.mark.parametrize("path", ["/api/v1/tickets/1/events", "/api/v1/tickets/1/history"])
def test_there_is_no_history_endpoint(client, path):
    assert client.get(path).status_code == 404


@pytest.mark.parametrize(
    "change",
    [
        {"title": "abcd"}, {"title": "   abcd   "}, {"title": "t" * 151}, {"title": "bad\ntitle"},
        {"title": "nul\x00title"}, {"title": 12345},
        {"title": "two\u2028lines"}, {"title": "two\u2029lines"},
        {"description": "too short"}, {"description": " " * 20}, {"description": "d" * 5001},
        {"description": "nul\x00 in the middle"}, {"description": "escape\x1b sequence here"},
        {"priority": "critical"}, {"priority": "Medium"}, {"priority": None},
        {"status": "closed"}, {"requester_id": 1}, {"assignee_id": 1}, {"version": 9}, {"id": 7},
    ],
)
def test_create_rejects_bad_or_extra_fields(change):
    with pytest.raises(ValidationError):
        CreateTicketRequest.model_validate(GOOD | change)


def test_create_trims_and_keeps_line_breaks():
    request = CreateTicketRequest.model_validate(
        GOOD | {"title": "  Five5  ", "description": "  line one\r\n\tline two  "})

    assert (request.title, request.description) == ("Five5", "line one\r\n\tline two")
    assert CreateTicketRequest.model_validate(GOOD | {"description": "d" * 5000})
    assert CreateTicketRequest.model_validate(GOOD | {"title": "é" * 150})


@pytest.mark.parametrize("body", [{}, {"version": 1}, {"assignee_id": 1}, {"assignee_id": "1", "version": 1},
                                  {"assignee_id": 0, "version": 1}, {"assignee_id": 1, "version": 0},
                                  {"assignee_id": 1, "version": "1"}, {"assignee_id": 1, "version": True},
                                  {"assignee_id": 1, "version": 1, "status": "closed"}])
def test_assignment_needs_exactly_an_assignee_and_a_version(body):
    with pytest.raises(ValidationError):
        AssignRequest.model_validate(body)


def test_unassigning_is_an_explicit_null():
    assert AssignRequest.model_validate({"assignee_id": None, "version": 3}).assignee_id is None


@pytest.mark.parametrize("change", [{"status": "cancelled"}, {"status": None}, {"version": 0},
                                    {"note": ""}, {"note": "   "}, {"note": "n" * 501}, {"note": 5},
                                    {"note": "nul\x00"}, {"assignee_id": 2}])
def test_status_request_rules(change):
    with pytest.raises(ValidationError):
        StatusRequest.model_validate({"status": "resolved", "version": 2, "note": "Done"} | change)


def test_the_transition_table_matches_the_architecture():
    assert TRANSITIONS == {
        ("open", "in_progress"): (("it_support", "admin"), False),
        ("in_progress", "resolved"): (("it_support", "admin"), True),
        ("resolved", "closed"): (("admin",), False),
        ("resolved", "in_progress"): (("it_support", "admin"), True),
        ("closed", "open"): (("admin",), True),
        ("open", "closed"): (("admin",), True),
    }


def test_list_query_defaults_and_bounds():
    query = ListQuery.model_validate({})
    assert (query.page, query.page_size, query.status, query.priority) == (1, 20, None, None)
    for bad in [{"page": "0"}, {"page_size": "101"}, {"status": "done"}, {"priority": "p1"}, {"requester_id": "1"}]:
        with pytest.raises(ValidationError):
            ListQuery.model_validate(bad)


def test_escaped_json_of_a_full_description_fits_the_create_limit():
    from app.tickets.router import CREATE_MAX_BYTES

    body = json.dumps(GOOD | {"title": "\U0001F600" * 150, "description": "\U0001F600" * 5000})

    assert len(body.encode()) < CREATE_MAX_BYTES
