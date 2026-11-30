"""User management through the API: role matrix, reads, create, update, reset and self rules."""

import logging

import pytest

from app.errors import ApiError
from app.users import service
from db_tests import auth_support as a
from db_tests import user_support as u


def endpoints(target_id):
    path = f"{u.USERS}/{target_id}"
    return {
        "list": ("get", u.USERS, None),
        "detail": ("get", path, None),
        "create": ("post", u.USERS, {"email": "matrix@example.com", "full_name": "Matrix Person",
                                     "role": "employee", "temporary_password": u.TEMPORARY}),
        "update": ("patch", path, {"full_name": "Renamed Person"}),
        "reset": ("post", f"{path}/reset-password", {"temporary_password": u.TEMPORARY}),
    }


ALLOWED = {"list": 200, "detail": 200, "create": 201, "update": 200, "reset": 204}


@pytest.mark.parametrize("name", ALLOWED)
@pytest.mark.parametrize(
    "actor,status,error",
    [
        ("anonymous", 401, "UNAUTHENTICATED"),
        ("employee", 403, "FORBIDDEN"),
        ("it_support", 403, "FORBIDDEN"),
        ("temporary-admin", 403, "PASSWORD_CHANGE_REQUIRED"),
        ("admin", None, None),
    ],
)
def test_role_matrix(app_under_test, actor, status, error, name):
    app = app_under_test
    target_id, _ = a.make_user(app)
    method, path, body = endpoints(target_id)[name]
    if actor == "anonymous":
        http, headers = a.client(app), {"origin": a.ORIGIN}
    else:
        role = "admin" if "admin" in actor else actor
        _, email = a.make_user(app, role=role, must_change_password=actor == "temporary-admin")
        browser = a.SignedIn(app, email)
        http, headers = browser.http, browser.headers()
    before, count = a.user_row(app, target_id), u.count_users(app)

    response = http.request(method, path, json=body, headers=headers)

    if actor == "admin":
        assert response.status_code == ALLOWED[name], response.text
    else:
        assert (response.status_code, u.code(response)) == (status, error)
        assert a.user_row(app, target_id) == before and u.count_users(app) == count


def test_non_admins_cannot_read_even_their_own_record_or_learn_which_ids_exist(app_under_test):
    app = app_under_test
    own_id, email = a.make_user(app)
    browser = a.SignedIn(app, email)

    answers = [browser.http.get(f"{u.USERS}/{i}") for i in (own_id, own_id + 1, 10**12)]
    answers.append(u.patch(browser, own_id, role="admin"))
    answers.append(u.patch(browser, 10**12, role="admin"))

    assert [(r.status_code, u.code(r)) for r in answers] == [(403, "FORBIDDEN")] * 5
    assert a.user_row(app, own_id).role == "employee"


@pytest.mark.parametrize("name", ["create", "update", "reset"])
@pytest.mark.parametrize(
    "headers", [{"x-csrf-token": ""}, {"x-csrf-token": "c" * 43}, {"origin": "http://evil.example"}],
    ids=["no-token", "wrong-token", "foreign-origin"],
)
def test_every_change_needs_origin_and_csrf(app_under_test, name, headers):
    app = app_under_test
    target_id, _ = a.make_user(app)
    _, browser = u.admin(app)
    method, path, body = endpoints(target_id)[name]
    before, count = a.user_row(app, target_id), u.count_users(app)

    response = browser.http.request(method, path, json=body, headers=browser.headers(**headers))

    assert (response.status_code, u.code(response)) == (403, "CSRF_FAILED")
    assert a.user_row(app, target_id) == before and u.count_users(app) == count


def test_list_filters_pages_sorts_and_shows_only_safe_fields(app_under_test):
    app = app_under_test
    admin_id, browser = u.admin(app)
    made = [a.make_user(app, role="employee")[0] for _ in range(3)]
    support = a.make_user(app, role="it_support")[0]
    a.execute(app, "UPDATE users SET is_active = false, deactivated_at = clock_timestamp() WHERE id = :i", i=made[0])
    newest_first = [support, *reversed(made), admin_id]

    def listing(query=""):
        response = browser.http.get(u.USERS + query)
        assert response.status_code == 200, response.text
        return response.json()

    everything = listing()
    assert [i["id"] for i in everything["items"]] == newest_first
    assert (everything["page"], everything["page_size"], everything["total"]) == (1, 20, 5)
    for item in everything["items"]:
        assert set(item) == {"id", "email", "full_name", "role", "is_active", "must_change_password"}
    pages = [listing(f"?page={n}&page_size=2") for n in (1, 2, 3, 4)]
    assert [i["id"] for p in pages for i in p["items"]] == newest_first
    assert [p["total"] for p in pages] == [5] * 4 and pages[3]["items"] == []
    assert [i["id"] for i in listing("?role=employee")["items"]] == list(reversed(made))
    assert [i["id"] for i in listing("?is_active=false")["items"]] == [made[0]]
    assert listing("?role=employee&is_active=true")["total"] == 2
    assert [i["id"] for i in listing("?role=it_support&is_active=true")["items"]] == [support]


@pytest.mark.parametrize(
    "query",
    ["?page=0", "?page=-1", "?page_size=101", "?page_size=0", "?page=abc", "?page=1000001",
     "?role=owner", "?is_active=yes", "?sort=email", "?page=1&page=2"],
)
def test_bad_list_parameters_are_422(app_under_test, query):
    _, browser = u.admin(app_under_test)

    response = browser.http.get(u.USERS + query)

    assert (response.status_code, u.code(response)) == (422, "VALIDATION_ERROR")


def test_detail_and_unknown_accounts(app_under_test):
    app = app_under_test
    _, browser = u.admin(app)
    target_id, email = a.make_user(app, role="it_support")

    found = browser.http.get(f"{u.USERS}/{target_id}")

    assert found.json() == {"id": target_id, "email": email, "full_name": "Synthetic Person",
                            "role": "it_support", "is_active": True, "must_change_password": False}
    for response in [browser.http.get(f"{u.USERS}/999999"), u.patch(browser, 999999, full_name="X"),
                     u.reset(browser, 999999),
                     browser.http.patch(f"{u.USERS}/999999", content=b"junk", headers=browser.headers())]:
        assert (response.status_code, u.code(response)) == (404, "NOT_FOUND")
    for bad in ["0", "-1", "abc", str(2**63)]:
        assert browser.http.get(f"{u.USERS}/{bad}").status_code == 422


def test_a_created_user_must_change_the_temporary_password(app_under_test):
    app = app_under_test
    _, browser = u.admin(app)

    response = u.create(browser, email="  New.Admin@Example.com ", full_name=" New Admin ", role="admin")

    assert response.status_code == 201
    body = response.json()
    assert body == {"id": body["id"], "email": "new.admin@example.com", "full_name": "New Admin",
                    "role": "admin", "is_active": True, "must_change_password": True}
    row = a.user_row(app, body["id"])
    assert "$m=65536,t=3,p=4$" in row.password_hash and row.created_at == row.updated_at
    newcomer = a.SignedIn(app, "new.admin@example.com", u.TEMPORARY)
    gated = newcomer.http.get(u.USERS)
    assert (gated.status_code, u.code(gated)) == (403, "PASSWORD_CHANGE_REQUIRED")
    changed = newcomer.change_password(u.TEMPORARY, a.OTHER_PASSWORD)
    assert changed.status_code == 200
    newcomer.adopt(changed.json())
    assert newcomer.http.get(u.USERS).status_code == 200


@pytest.mark.parametrize("password", ["short", "x" * 129])
def test_create_follows_the_password_policy(app_under_test, password):
    app = app_under_test
    _, browser = u.admin(app)

    response = u.create(browser, temporary_password=password)

    assert (response.status_code, response.json()["error"]["details"][0]["field"]) == (422, "temporary_password")
    assert u.count_users(app) == 1


def test_email_must_be_unique_whatever_its_case(app_under_test):
    app = app_under_test
    _, browser = u.admin(app)
    assert u.create(browser).status_code == 201

    response = u.create(browser, email=" CREATED@example.com", full_name="Someone Else")

    assert (response.status_code, u.code(response)) == (409, "EMAIL_IN_USE")
    assert u.count_users(app) == 2


def test_role_is_checked_before_input_and_input_before_rules(app_under_test):
    app = app_under_test
    _, admin = u.admin(app)
    _, email = a.make_user(app)
    employee = a.SignedIn(app, email)

    assert employee.http.post(u.USERS, content=b"junk", headers=employee.headers()).status_code == 403
    assert u.create(admin, email=email, full_name="").status_code == 422  # not 409
    wrong_type = admin.http.post(u.USERS, content=b"{}",
                                 headers=admin.headers(**{"content-type": "text/plain"}))
    assert wrong_type.status_code == 415


def test_rename_keeps_sessions_and_a_no_op_changes_nothing(app_under_test):
    app = app_under_test
    _, admin = u.admin(app)
    target_id, email = a.make_user(app)
    target = a.SignedIn(app, email)

    renamed = u.patch(admin, target_id, full_name="  Better Name ")
    after = a.user_row(app, target_id)
    again = u.patch(admin, target_id, full_name="Better Name", role="employee", is_active=True)

    assert renamed.json()["full_name"] == "Better Name" and again.status_code == 200
    assert after.updated_at > after.created_at
    assert a.user_row(app, target_id) == after
    assert target.me().status_code == 200


def test_role_change_signs_the_user_out(app_under_test):
    app = app_under_test
    _, admin = u.admin(app)
    target_id, email = a.make_user(app)
    target = a.SignedIn(app, email)

    response = u.patch(admin, target_id, role="admin")

    assert response.json()["role"] == "admin"
    assert a.session_rows(app, target_id) == [] and target.me().status_code == 401
    assert a.SignedIn(app, email).http.get(u.USERS).status_code == 200  # new role applies


def test_deactivate_then_reactivate(app_under_test):
    app = app_under_test
    _, admin = u.admin(app)
    target_id, email = a.make_user(app, failed_login_count=3)
    target = a.SignedIn(app, email)

    off = u.patch(admin, target_id, is_active=False)

    assert off.json()["is_active"] is False
    row = a.user_row(app, target_id)
    assert row.deactivated_at == row.updated_at
    assert a.session_rows(app, target_id) == [] and target.me().status_code == 401
    assert a.post_login(a.client(app), email).status_code == 401

    missing = u.patch(admin, target_id, is_active=True)
    short = u.patch(admin, target_id, is_active=True, temporary_password="short")
    assert (missing.status_code, short.status_code) == (422, 422)
    a.execute(app, "UPDATE users SET failed_login_count = 5, locked_until = clock_timestamp() + interval '5 min' WHERE id = :i", i=target_id)

    on = u.patch(admin, target_id, is_active=True, temporary_password=u.TEMPORARY)

    assert (on.json()["is_active"], on.json()["must_change_password"]) == (True, True)
    row = a.user_row(app, target_id)
    assert (row.deactivated_at, row.locked_until, row.failed_login_count) == (None, None, 0)
    assert a.post_login(a.client(app), email, a.PASSWORD).status_code == 401
    assert a.post_login(a.client(app), email, u.TEMPORARY).status_code == 200


@pytest.mark.parametrize("body", [{}, {"is_active": True}, {"is_active": False}, {"full_name": "Other"}])
def test_a_temporary_password_cannot_be_used_to_test_guesses(app_under_test, body):
    app = app_under_test
    _, admin = u.admin(app)
    target_id, email = a.make_user(app)
    before = a.user_row(app, target_id)

    right = u.patch(admin, target_id, temporary_password=a.PASSWORD, **body)
    wrong = u.patch(admin, target_id, temporary_password="synthetic-other-guess", **body)

    assert right.status_code == 422 and right.text == wrong.text
    assert a.user_row(app, target_id) == before


def test_administrators_cannot_deactivate_demote_or_reset_themselves(app_under_test):
    app = app_under_test
    a.make_user(app, role="admin")  # another administrator exists: only the self rule applies
    admin_id, admin = u.admin(app)
    before = a.user_row(app, admin_id)

    refused = [
        u.patch(admin, admin_id, is_active=False),
        u.patch(admin, admin_id, role="employee"),
        u.patch(admin, admin_id, role="it_support", full_name="Sneaky"),
        u.patch(admin, admin_id, temporary_password=u.TEMPORARY),
        u.reset(admin, admin_id),
    ]

    assert [(r.status_code, u.code(r)) for r in refused] == [(409, "SELF_CHANGE_FORBIDDEN")] * 5
    assert a.user_row(app, admin_id) == before
    assert u.patch(admin, admin_id, full_name="My New Name", role="admin", is_active=True).status_code == 200
    assert admin.me().status_code == 200


def test_the_last_active_administrator_cannot_be_removed(app_under_test):
    app = app_under_test
    from app.auth.service import ADMIN_GUARD_KEY
    from sqlalchemy import func, select

    only, _ = u.admin(app)
    with app.state.db() as db, db.begin():
        db.execute(select(func.pg_advisory_xact_lock(ADMIN_GUARD_KEY)))
        with pytest.raises(ApiError) as caught:
            service.ensure_admin_remains(db, only)
    assert (caught.value.status, caught.value.code) == (409, "LAST_ADMIN")
    other, _ = a.make_user(app, role="admin")
    with app.state.db() as db, db.begin():
        service.ensure_admin_remains(db, only)
    assert sorted(u.active_admins(app)) == sorted([only, other])


def test_reset_unlocks_forces_a_change_and_ends_sessions(app_under_test):
    app = app_under_test
    _, admin = u.admin(app)
    target_id, email = a.make_user(app)
    target = a.SignedIn(app, email)
    a.execute(app, "UPDATE users SET failed_login_count = 5, locked_until = clock_timestamp() + interval '5 min' WHERE id = :i", i=target_id)

    response = u.reset(admin, target_id)

    assert response.status_code == 204 and response.content == b""
    row = a.user_row(app, target_id)
    assert (row.must_change_password, row.failed_login_count, row.locked_until) == (True, 0, None)
    assert a.session_rows(app, target_id) == [] and target.me().status_code == 401
    assert a.post_login(a.client(app), email, a.PASSWORD).status_code == 401
    assert a.post_login(a.client(app), email, u.TEMPORARY).json()["user"]["must_change_password"] is True


def test_reset_checks_the_new_password(app_under_test):
    app = app_under_test
    _, admin = u.admin(app)
    target_id, _ = a.make_user(app)
    before = a.user_row(app, target_id)

    for password in ["short", "x" * 129]:
        response = u.reset(admin, target_id, password)
        assert (response.status_code, response.json()["error"]["details"][0]["field"]) == (422, "temporary_password")
    assert a.user_row(app, target_id) == before


def test_reset_of_an_inactive_account_leaves_it_inactive(app_under_test):
    app = app_under_test
    _, admin = u.admin(app)
    target_id, email = a.make_user(app)
    assert u.patch(admin, target_id, is_active=False).status_code == 200

    assert u.reset(admin, target_id).status_code == 204

    assert a.user_row(app, target_id).is_active is False
    assert a.post_login(a.client(app), email, u.TEMPORARY).status_code == 401


def test_responses_and_logs_hold_no_passwords_hashes_or_tokens(app_under_test, caplog):
    app = app_under_test
    _, admin = u.admin(app)
    with caplog.at_level(logging.DEBUG):
        created = u.create(admin)
        user_id = created.json()["id"]
        texts = [created.text, u.reset(admin, user_id, "synthetic-temporary-2").text,
                 u.patch(admin, user_id, is_active=False).text,
                 u.patch(admin, user_id, is_active=True, temporary_password="synthetic-temporary-3").text,
                 admin.http.get(u.USERS).text, admin.http.get(f"{u.USERS}/{user_id}").text,
                 u.create(admin).text, u.create(admin, temporary_password="short-secret").text]

    for text in [*texts, caplog.text]:
        for secret in [u.TEMPORARY, "synthetic-temporary-2", "synthetic-temporary-3", "short-secret",
                       "$argon2id$", admin.cookie]:
            assert secret not in text
    assert not any(word in t for t in texts for word in ["password_hash", "locked_until", "failed_login"])
