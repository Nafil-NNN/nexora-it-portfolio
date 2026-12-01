"""The session reference, without a database.

The session lookup, the touch and every service function are stand-ins, so these tests show
what the request checks let through. How they behave with real sessions is not shown here.
"""

import base64
import hashlib
import json
import logging
import re
from datetime import UTC, datetime

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import audit as audit_module
from app.auth import dependencies, sessions
from app.auth import service as auth_service
from app.auth.sessions import Identity, NewSession
from app.config import Settings
from app.dashboard import service as dashboard_service
from app.db.models import User
from app.errors import ApiError, unauthenticated
from app.main import create_app
from app.tickets import service as ticket_service
from app.users import service as user_service
from test_support import audit_temp

ORIGIN = "http://localhost:5173"
COOKIE = "c" * 43
CSRF = "K" * 43  # as long as a reference, so that only its content tells them apart
HEADER = "x-session-ref"
TOKEN_HASH = bytes(range(32))
# SHA-256 of "nexora/session-ref/v1", a NUL byte and the bytes 0 to 31, worked out outside the application.
VECTOR = "wqsFA79tmBbfANVuBPsjrdkgiQSEoF643dcTKF72HjU"
OTHER_REF = sessions.session_ref(bytes(32))

NEW_PASSWORD = {"current_password": "synthetic-password-1", "new_password": "synthetic-password-2"}
NEW_TICKET = {"title": "Synthetic title", "description": "Synthetic description", "priority": "low"}
NEW_USER = {
    "email": "new@example.com", "full_name": "New Person", "role": "employee",
    "temporary_password": "synthetic-password-1",
}

# The thirteen requests that act under a session: method, path, body, role allowed, and the
# service function that stands for the business access.
BOUND = [
    ("GET", "/api/v1/dashboard", None, "employee", "dashboard.ticket_counts"),
    ("GET", "/api/v1/tickets", None, "employee", "tickets.list_tickets"),
    ("GET", "/api/v1/tickets/5", None, "employee", "tickets.get_ticket"),
    ("GET", "/api/v1/users", None, "admin", "users.list_users"),
    ("GET", "/api/v1/users/5", None, "admin", "users.get_user"),
    ("POST", "/api/v1/auth/logout", None, "employee", "auth.logout"),
    ("POST", "/api/v1/auth/change-password", NEW_PASSWORD, "employee", "auth.change_password"),
    ("POST", "/api/v1/tickets", NEW_TICKET, "employee", "tickets.create_ticket"),
    ("PUT", "/api/v1/tickets/5/assignee", {"assignee_id": 3, "version": 1}, "admin", "tickets.assign_ticket"),
    ("POST", "/api/v1/tickets/5/status", {"status": "closed", "version": 1}, "admin", "tickets.change_status"),
    ("POST", "/api/v1/users", NEW_USER, "admin", "users.create_user"),
    ("PATCH", "/api/v1/users/5", {"full_name": "Other Name"}, "admin", "users.update_user"),
    ("POST", "/api/v1/users/5/reset-password", {"temporary_password": "synthetic-password-1"}, "admin",
     "users.reset_password"),
]
IDS = [f"{method} {path}" for method, path, *_ in BOUND]
SERVICES = {
    "auth": (auth_service, ["login", "logout", "change_password"]),
    "dashboard": (dashboard_service, ["ticket_counts"]),
    "tickets": (ticket_service, ["list_tickets", "get_ticket", "create_ticket", "assign_ticket", "change_status"]),
    "users": (user_service, ["list_users", "get_user", "create_user", "update_user", "reset_password"]),
}
# Looked up before the body to answer 404; not the business access of a change.
LOOKUPS = {"tickets.get_ticket", "users.get_user"}


def identity(role: str = "employee", temporary: bool = False) -> Identity:
    return Identity(
        session_id=1, token_hash=TOKEN_HASH, csrf_token=CSRF, user_id=7, email="synthetic@example.com",
        full_name="Synthetic Person", role=role, must_change_password=temporary,
    )


class World:
    """An application whose session lookup and services only note that they were called."""

    def __init__(self, monkeypatch) -> None:
        self.identity: Identity | None = identity()
        self.target: str | None = None
        self.looked_up = 0
        self.touched = 0
        self.reached: list[str] = []
        self.counted: list[int] = []
        self.audit_dir = audit_temp.shared.new_dir()
        self.app = create_app(Settings(
            _env_file=None, app_env="test", allowed_origin=ORIGIN, audit_log_dir=self.audit_dir,
            # Nothing listens on port 1: these tests must not reach any database.
            database_url="postgresql+psycopg://nexora_test_app@127.0.0.1:1/nexora_test",
        ))
        self.client = TestClient(self.app, cookies={"nexora_session": COOKIE})
        monkeypatch.setattr(sessions, "authenticate", self._authenticate)
        monkeypatch.setattr(sessions, "touch", self._touch)
        for prefix, (module, names) in SERVICES.items():
            for name in names:
                monkeypatch.setattr(module, name, self._service(f"{prefix}.{name}"))
        for quota in (self.app.state.limits.tickets, self.app.state.limits.password):
            monkeypatch.setattr(quota, "acquire", lambda user_id: self.counted.append(user_id) or 0.0)
            monkeypatch.setattr(quota, "release", lambda *_: None)

    def _authenticate(self, _factory, _token_hash):
        self.looked_up += 1
        if self.identity is None:
            raise unauthenticated()
        return self.identity, True

    def _touch(self, _factory, _identity) -> None:
        self.touched += 1

    def _service(self, name):
        def stand_in(*_args, **_kwargs):
            self.reached.append(name)
            if name in LOOKUPS and name != self.target:
                return None
            raise ApiError(418, "REACHED", name)

        return stand_in

    def send(self, method, path, body=None, *, ref=..., headers=None, **options):
        """With the right Origin, CSRF token and reference unless told otherwise."""
        if headers is None:
            headers = [("origin", ORIGIN), ("x-csrf-token", CSRF)]
            if ref is ...:
                ref = self.identity.session_ref if self.identity else OTHER_REF
            if ref is not None:
                headers.append((HEADER, ref))
        if body is not None:
            options["json"] = body
        return self.client.request(method, path, headers=headers, **options)

    def audit_lines(self) -> list[dict]:
        return [json.loads(line) for path in sorted(self.audit_dir.glob("audit-*.jsonl"))
                for line in path.read_text(encoding="ascii").splitlines()]


@pytest.fixture
def world(monkeypatch):
    return World(monkeypatch)


def code(response):
    return response.json()["error"]["code"]


def assert_refused_for_the_reference(world: World, response) -> None:
    assert (response.status_code, code(response)) == (409, "SESSION_MISMATCH")
    assert response.json()["error"]["details"] == []
    assert "set-cookie" not in response.headers  # the cookie belongs to a live session
    assert response.headers["cache-control"] == "no-store"
    assert (world.reached, world.touched, world.counted) == ([], 0, [])


# Every route is either bound or a named exception.

# The two demo routes come before any session exists, like sign-in itself.
EXCEPTIONS = {("GET", "/api/v1/health"), ("POST", "/api/v1/auth/login"), ("GET", "/api/v1/auth/me"),
              ("GET", "/api/v1/auth/demo-accounts"), ("POST", "/api/v1/auth/demo-login")}
DOCUMENTATION = {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}
BINDING = {dependencies.current_identity, dependencies.verified_identity, dependencies.logout_identity}


def api_routes(routes):
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        elif hasattr(route, "original_router"):  # an included router
            yield from api_routes(route.original_router.routes)
        else:
            assert getattr(route, "path", None) in DOCUMENTATION, f"a route of an unknown kind: {route!r}"


def dependency_calls(dependant):
    for needed in dependant.dependencies:
        yield needed.call
        yield from dependency_calls(needed)


def template(path: str) -> str:
    return re.sub(r"/5(?=/|$)", "/{id}", path)


def test_every_route_is_bound_or_a_named_exception(world):
    found = {
        (method, re.sub(r"\{\w+\}", "{id}", route.path)): set(dependency_calls(route.dependant))
        for route in api_routes(world.app.routes)
        for method in route.methods
    }
    bound = {(method, template(path)) for method, path, *_ in BOUND}

    assert len(bound) == 13
    assert set(found) == bound | EXCEPTIONS, "list a new route as bound, or justify an exception"
    for route, calls in found.items():
        if route in bound:
            assert calls & BINDING, f"{route} is not bound to a session reference"
            assert dependencies.bootstrap_identity not in calls, route
        else:
            assert not calls & BINDING, route
            assert (dependencies.bootstrap_identity in calls) is (route == ("GET", "/api/v1/auth/me")), route
    described = {
        (method.upper(), re.sub(r"\{\w+\}", "{id}", path))
        for path, methods in world.app.openapi()["paths"].items()
        for method in methods
    }
    assert described == set(found)  # nothing the walk did not see


@pytest.mark.parametrize("method,path,body,role,target", BOUND, ids=IDS)
def test_each_bound_request_refuses_another_session(world, method, path, body, role, target):
    world.identity, world.target = identity(role), target
    for ref in (None, OTHER_REF):
        assert_refused_for_the_reference(world, world.send(method, path, body, ref=ref))


# The right reference gets through.


@pytest.mark.parametrize("method,path,body,role,target", BOUND, ids=IDS)
def test_each_bound_request_goes_on_with_its_own_reference(world, method, path, body, role, target):
    world.identity, world.target = identity(role), target

    response = world.send(method, path, body)

    assert (response.status_code, code(response)) == (418, "REACHED")
    assert world.reached[-1] == target
    assert world.touched == 1


def test_the_header_name_may_be_written_in_any_case(world):
    world.target = "dashboard.ticket_counts"
    headers = [("X-Session-Ref", world.identity.session_ref)]

    assert code(world.send("GET", "/api/v1/dashboard", headers=headers)) == "REACHED"


# Exactly one value, character for character.


def non_canonical(ref: str) -> str:
    """A different last character that decodes to the same bytes."""
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    other = ref[:-1] + alphabet[alphabet.index(ref[-1]) ^ 1]
    assert other != ref and base64.urlsafe_b64decode(other + "=") == base64.urlsafe_b64decode(ref + "=")
    return other


REF = sessions.session_ref(TOKEN_HASH)
WRONG_HEADERS = {
    "missing": [],
    "empty": [(HEADER, "")],
    "another session": [(HEADER, OTHER_REF)],
    "the CSRF token": [(HEADER, CSRF)],
    "one character short": [(HEADER, REF[:-1])],
    "one character long": [(HEADER, REF + "A")],
    "very long": [(HEADER, "A" * 8000)],
    "padded": [(HEADER, REF + "=")],
    "not canonical": [(HEADER, non_canonical(REF))],
    "other letter case": [(HEADER, REF.swapcase())],
    "not ASCII": [(HEADER.encode(), REF[:-1].encode() + b"\xe9")],
    "given twice": [(HEADER, REF), (HEADER, REF)],
    "right then wrong": [(HEADER, REF), (HEADER, OTHER_REF)],
    "wrong then right": [(HEADER, OTHER_REF), (HEADER, REF)],
    "joined by a comma": [(HEADER, f"{REF}, {REF}")],
    "under another name": [("x-csrf-ref", REF)],
}


@pytest.mark.parametrize("wrong", WRONG_HEADERS.values(), ids=WRONG_HEADERS)
@pytest.mark.parametrize("method,path", [("GET", "/api/v1/dashboard"), ("POST", "/api/v1/auth/logout")])
def test_anything_but_the_exact_reference_is_refused(world, method, path, wrong):
    headers = [("origin", ORIGIN), ("x-csrf-token", CSRF), *wrong]

    assert_refused_for_the_reference(world, world.send(method, path, headers=headers))


def test_the_reference_is_no_csrf_token(world):
    headers = [("origin", ORIGIN), ("x-csrf-token", world.identity.session_ref),
               (HEADER, world.identity.session_ref)]

    response = world.send("POST", "/api/v1/auth/logout", headers=headers)

    assert (response.status_code, code(response)) == (403, "CSRF_FAILED")
    assert (world.reached, world.touched) == ([], 0)


# The order of the checks.


@pytest.mark.parametrize("method,path,body,role,target", [row for row in BOUND if row[0] != "GET"],
                         ids=[name for name in IDS if not name.startswith("GET")])
def test_changes_check_origin_before_the_session_and_reference(world, method, path, body, role, target):
    world.identity = identity(role)
    headers = [("origin", "http://evil.example"), ("x-csrf-token", CSRF), (HEADER, OTHER_REF)]

    response = world.send(method, path, body, headers=headers)

    assert (response.status_code, code(response)) == (403, "CSRF_FAILED")
    assert world.looked_up == 0


@pytest.mark.parametrize("method,path,body,role,target", BOUND, ids=IDS)
def test_no_session_is_401_whatever_the_reference_says(world, method, path, body, role, target):
    world.identity = None

    response = world.send(method, path, body, ref=OTHER_REF)

    assert (response.status_code, code(response)) == (401, "UNAUTHENTICATED")
    # Only sign-out clears the cookie, as before.
    assert ("set-cookie" in response.headers) is (path == "/api/v1/auth/logout")


@pytest.mark.parametrize("method,path,body,role,target", [row for row in BOUND if row[0] != "GET"],
                         ids=[name for name in IDS if not name.startswith("GET")])
def test_the_reference_is_checked_before_the_csrf_token(world, method, path, body, role, target):
    world.identity = identity(role)

    both_wrong = [("origin", ORIGIN), ("x-csrf-token", "wrong"), (HEADER, OTHER_REF)]
    assert_refused_for_the_reference(world, world.send(method, path, body, headers=both_wrong))

    token_wrong = [("origin", ORIGIN), ("x-csrf-token", "wrong"), (HEADER, world.identity.session_ref)]
    response = world.send(method, path, body, headers=token_wrong)
    assert (response.status_code, code(response)) == (403, "CSRF_FAILED")
    assert (world.reached, world.touched) == ([], 0)


@pytest.mark.parametrize("method,path,body", [
    ("GET", "/api/v1/dashboard", None), ("GET", "/api/v1/users", None), ("POST", "/api/v1/tickets", NEW_TICKET),
])
def test_the_reference_is_checked_before_the_password_gate(world, method, path, body):
    world.identity = identity("admin", temporary=True)

    assert_refused_for_the_reference(world, world.send(method, path, body, ref=OTHER_REF))
    assert code(world.send(method, path, body)) == "PASSWORD_CHANGE_REQUIRED"


@pytest.mark.parametrize("method,path,body", [
    ("GET", "/api/v1/users", None),
    ("GET", "/api/v1/users/5", None),
    ("POST", "/api/v1/users", NEW_USER),
    ("PUT", "/api/v1/tickets/5/assignee", {"assignee_id": 3, "version": 1}),
    ("POST", "/api/v1/tickets/5/status", {"status": "closed", "version": 1}),
])
def test_the_reference_is_checked_before_the_role(world, method, path, body):
    world.identity = identity("employee")

    assert_refused_for_the_reference(world, world.send(method, path, body, ref=OTHER_REF))
    assert code(world.send(method, path, body)) == "FORBIDDEN"


MALFORMED = [
    ("GET", "/api/v1/tickets/abc", {}),
    ("GET", "/api/v1/tickets/0", {}),
    ("GET", "/api/v1/users/abc", {}),
    ("GET", "/api/v1/tickets?page=0", {}),
    ("GET", "/api/v1/tickets?page=1&page=2", {}),
    ("GET", "/api/v1/users?unknown=1", {}),
    ("POST", "/api/v1/tickets", {"content": b"garbage", "type": "application/json"}),
    ("POST", "/api/v1/tickets", {"content": b"garbage", "type": "text/plain"}),
    ("POST", "/api/v1/tickets", {"content": b"x" * 100_000, "type": "application/json"}),
    ("POST", "/api/v1/auth/change-password", {"content": b"[]", "type": "application/json"}),
    ("POST", "/api/v1/users", {"content": b"{}", "type": "application/json"}),
    ("PATCH", "/api/v1/users/abc", {"content": b"garbage", "type": "application/json"}),
    ("POST", "/api/v1/tickets/abc/status", {"content": b"garbage", "type": "application/json"}),
]


@pytest.mark.parametrize("method,path,what", MALFORMED, ids=[f"{m} {p}" for m, p, _ in MALFORMED])
def test_the_reference_is_checked_before_any_input(world, method, path, what):
    world.identity = identity("admin")
    headers = [("origin", ORIGIN), ("x-csrf-token", CSRF), (HEADER, OTHER_REF)]
    options = {}
    if what:
        headers.append(("content-type", what["type"]))
        options["content"] = what["content"]

    assert_refused_for_the_reference(world, world.send(method, path, headers=headers, **options))


# The exceptions.


@pytest.mark.parametrize("ref", [None, OTHER_REF, "garbage"])
def test_me_answers_for_whatever_session_the_cookie_holds(world, ref):
    response = world.send("GET", "/api/v1/auth/me", ref=ref)

    assert response.status_code == 200
    assert response.json()["session_ref"] == VECTOR
    assert response.json()["csrf_token"] == CSRF
    assert world.touched == 1


@pytest.mark.parametrize("ref", [None, OTHER_REF])
def test_sign_in_needs_no_reference_and_names_the_new_session(world, monkeypatch, ref):
    new_ref = sessions.session_ref(b"n" * 32)
    user = User(id=8, email="other@example.com", full_name="Other Person", role="employee",
                must_change_password=False)
    result = auth_service.SignedIn(user, NewSession("v" * 43, "t" * 43, new_ref))
    monkeypatch.setattr(auth_service, "login", lambda *_: result)

    response = world.send("POST", "/api/v1/auth/login", {"email": "a@example.com", "password": "x"}, ref=ref)

    # The new session's, not that of the cookie the request came with.
    assert (response.status_code, response.json()["session_ref"]) == (200, new_ref)
    assert world.looked_up == 0


def test_password_change_names_the_session_it_created(world, monkeypatch):
    new_ref = sessions.session_ref(b"n" * 32)
    user = User(id=7, email="synthetic@example.com", full_name="Synthetic Person", role="employee",
                must_change_password=False)
    result = auth_service.SignedIn(user, NewSession("v" * 43, "t" * 43, new_ref))
    monkeypatch.setattr(auth_service, "change_password", lambda *_: result)

    response = world.send("POST", "/api/v1/auth/change-password", NEW_PASSWORD)

    assert (response.status_code, response.json()["session_ref"]) == (200, new_ref)
    assert new_ref != world.identity.session_ref


def test_health_needs_nothing(world):
    assert world.client.get("/api/v1/health", headers={HEADER: "garbage"}).status_code == 200


# How a reference is made.


def test_the_reference_is_the_documented_hash_of_the_token_hash():
    assert sessions.session_ref(TOKEN_HASH) == VECTOR
    assert identity().session_ref == VECTOR


def test_a_reference_is_canonical_distinct_and_unlike_the_other_values():
    hashes = [hashlib.sha256(str(number).encode()).digest() for number in range(200)]
    refs = [sessions.session_ref(value) for value in hashes]

    assert len(set(refs)) == len(refs)
    for value, ref in zip(hashes, refs, strict=True):
        assert re.fullmatch(r"[A-Za-z0-9_-]{43}", ref)
        assert base64.urlsafe_b64encode(base64.urlsafe_b64decode(ref + "=")).decode().rstrip("=") == ref
        assert ref != base64.urlsafe_b64encode(value).decode().rstrip("=")
    assert VECTOR != CSRF


def test_a_new_session_carries_the_reference_of_its_own_token():
    rows = []

    class Database:
        def add(self, row):
            rows.append(row)

        def flush(self):
            pass

    now = datetime.now(UTC)
    first, second = (sessions.create(Database(), 1, now) for _ in range(2))

    for new, row in zip((first, second), rows, strict=True):
        assert sessions.hash_cookie(new.cookie_value) == row.token_hash
        assert new.session_ref == sessions.session_ref(row.token_hash)
        assert new.session_ref not in repr(new)
    assert first.session_ref != second.session_ref


# The API's description.


def test_the_session_answers_describe_the_reference(world):
    description = world.app.openapi()
    for path, method in [("/api/v1/auth/login", "post"), ("/api/v1/auth/me", "get"),
                         ("/api/v1/auth/change-password", "post")]:
        schema = description["paths"][path][method]["responses"]["200"]["content"]["application/json"]["schema"]
        assert schema["$ref"].endswith("/SignedInOut")
    answer = description["components"]["schemas"]["SignedInOut"]
    assert answer["properties"]["session_ref"]["type"] == "string"
    assert "session_ref" in answer["required"]


# Nothing is repeated back, logged or recorded.


def secrets_of(world: World) -> list[str]:
    return [world.identity.session_ref, OTHER_REF, CSRF, COOKIE]


def test_refusals_repeat_and_log_no_reference_or_token(world, caplog):
    with caplog.at_level(logging.DEBUG):
        for method, path, body, role, _target in BOUND:
            world.identity = identity(role)
            response = world.send(method, path, body, ref=OTHER_REF)
            assert_refused_for_the_reference(world, response)
            for value in secrets_of(world):
                assert value not in response.text and value not in str(response.headers)

    for value in secrets_of(world):
        assert value not in caplog.text
        assert value not in json.dumps(world.audit_lines())


ACCOUNT_CHANGES = [
    ("POST", "/api/v1/users", NEW_USER, "user.create", None),
    ("PATCH", "/api/v1/users/5", {"full_name": "Other Name"}, "user.update", 5),
    ("POST", "/api/v1/users/5/reset-password", {"temporary_password": "synthetic-password-1"},
     "user.password_reset", 5),
]


@pytest.mark.parametrize("method,path,body,action,target", ACCOUNT_CHANGES)
def test_a_mismatched_account_change_is_recorded_without_an_actor(world, method, path, body, action, target):
    world.identity = identity("admin")

    assert_refused_for_the_reference(world, world.send(method, path, body, ref=OTHER_REF))

    [line] = world.audit_lines()
    assert {key: line[key] for key in line if key != "time"} == {
        "source": "api", "action": action, "outcome": "refused",
        "actor_id": None, "target_id": target, "reason": "SESSION_MISMATCH",
    }


def test_other_refusals_still_name_the_account(world):
    world.identity = identity("admin")
    headers = [("origin", ORIGIN), ("x-csrf-token", "wrong"), (HEADER, world.identity.session_ref)]

    world.send("POST", "/api/v1/users", NEW_USER, headers=headers)

    [line] = world.audit_lines()
    assert (line["actor_id"], line["reason"]) == (7, "CSRF_FAILED")


def test_a_failed_audit_write_does_not_change_the_answer(world, monkeypatch, caplog):
    def full_disk(*_):
        raise OSError("synthetic")

    monkeypatch.setattr(audit_module, "_append", full_disk)
    world.identity = identity("admin")

    with caplog.at_level(logging.DEBUG):
        response = world.send("POST", "/api/v1/users", NEW_USER, ref=OTHER_REF)

    assert_refused_for_the_reference(world, response)
    assert world.app.state.audit.failures == 1
    assert "AUDIT WRITE FAILED" in caplog.text and "actor_id=None" in caplog.text
    for value in secrets_of(world):
        assert value not in caplog.text
