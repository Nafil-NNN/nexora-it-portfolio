"""Local administrator commands, and the runtime database guard against real roles."""

import pytest
from sqlalchemy import text

from app.auth import service
from app.config import AppEnv
from app.db.guard import GuardError
from app.db.runtime import verify_connection
from db_tests import auth_support as a
from db_tests import target


def create_admin(app, email="admin@example.com", password=a.PASSWORD):
    return service.create_first_admin(app.state.db, app.state.passwords, email, "Synthetic Admin", password)


def reset(app, email="admin@example.com", password=a.OTHER_PASSWORD):
    service.reset_admin_password(app.state.db, app.state.passwords, email, password)


def test_first_administrator_can_sign_in_and_only_one_can_be_created(app_under_test):
    app = app_under_test
    user_id = create_admin(app)

    row = a.user_row(app, user_id)
    assert (row.role, row.is_active, row.must_change_password) == ("admin", True, False)
    assert "$m=65536,t=3,p=4$" in row.password_hash and a.PASSWORD not in row.password_hash
    assert a.SignedIn(app, "admin@example.com").body["user"]["role"] == "admin"
    with pytest.raises(service.AdminError, match="already exists"):
        create_admin(app, "second@example.com")


@pytest.mark.parametrize("password", ["short", "x" * 129])
def test_administrator_passwords_follow_the_policy(app_under_test, password):
    with pytest.raises(service.AdminError, match="12 to 128"):
        create_admin(app_under_test, password=password)


def test_bootstrap_refuses_an_email_in_use(app_under_test):
    _, email = a.make_user(app_under_test)

    with pytest.raises(service.AdminError, match="already in use"):
        create_admin(app_under_test, email)


def test_reset_sets_a_temporary_password_unlocks_and_revokes_sessions(app_under_test):
    app = app_under_test
    user_id = create_admin(app)
    browser = a.SignedIn(app, "admin@example.com")
    a.execute(app, "UPDATE users SET failed_login_count = 5, locked_until = clock_timestamp() + interval '5 min'")

    reset(app)

    row = a.user_row(app, user_id)
    assert (row.must_change_password, row.failed_login_count, row.locked_until) == (True, 0, None)
    assert a.session_rows(app, user_id) == []
    assert browser.me().status_code == 401
    assert a.post_login(a.client(app), "admin@example.com", a.PASSWORD).status_code == 401
    again = a.post_login(a.client(app), "admin@example.com", a.OTHER_PASSWORD)
    assert again.json()["user"]["must_change_password"] is True


def test_reset_refuses_the_same_password_and_non_administrators(app_under_test):
    app = app_under_test
    create_admin(app)
    _, employee = a.make_user(app)

    with pytest.raises(service.AdminError, match="differ"):
        reset(app, password=a.PASSWORD)
    for email in [employee, "nobody@example.com"]:
        with pytest.raises(service.AdminError, match="No active administrator"):
            reset(app, email)


def test_guard_accepts_the_test_application_role(app_under_test):
    with app_under_test.state.engine.connect() as connection:
        assert connection.execute(text("SELECT current_user")).scalar_one() == target.APP_ROLE


def test_wrong_environment_is_refused_before_any_query(db, clean_rows):
    changes = {"app_env": "development", **a.default_limits()}
    with a.application(db, **changes) as app:
        with pytest.raises(GuardError, match="not an allowed application target"):
            with app.state.engine.connect():
                pass
        response = a.post_login(a.client(app), "nobody@example.com")

    assert (response.status_code, response.json()["error"]["code"]) == (500, "INTERNAL_ERROR")
    assert "nexora" not in response.text


def test_guard_refuses_the_owner_role(db, owner, migrated):
    connection = owner.raw_connection()
    try:
        with pytest.raises(GuardError, match="not an allowed application target"):
            verify_connection(connection.driver_connection, AppEnv.TEST)
    finally:
        connection.close()


@pytest.mark.parametrize(
    "grant,revoke",
    [
        ("GRANT DELETE ON public.users TO nexora_test_app",
         "REVOKE DELETE ON public.users FROM nexora_test_app"),
        ("GRANT UPDATE ON public.ticket_events TO nexora_test_app",
         "REVOKE UPDATE ON public.ticket_events FROM nexora_test_app"),
        ("GRANT CREATE ON SCHEMA public TO nexora_test_app",
         "REVOKE CREATE ON SCHEMA public FROM nexora_test_app"),
    ],
    ids=["delete-users", "update-events", "create-in-schema"],
)
def test_guard_refuses_a_role_with_too_much_privilege(db, owner, clean_rows, grant, revoke):
    with owner.begin() as connection:
        connection.execute(text(grant))
    try:
        with a.application(db) as app:
            with pytest.raises(GuardError, match="Refusing"):
                with app.state.engine.connect():
                    pass
    finally:
        with owner.begin() as connection:
            connection.execute(text(revoke))
    with a.application(db) as app:  # accepted again once the grant is gone
        with app.state.engine.connect():
            pass
