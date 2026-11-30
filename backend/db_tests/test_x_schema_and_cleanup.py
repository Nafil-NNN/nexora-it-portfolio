"""The application on a freshly rebuilt schema, and nothing left over from earlier tests."""

from sqlalchemy import text

from app.auth import sessions
from app.config import AppEnv
from app.db.runtime import verify_connection
from db_tests import auth_support as a
from db_tests import integration_support as i
from db_tests import support, target
from db_tests.test_d_privileges import GRANTED
from test_support import audit_temp


def grants(connection) -> dict:
    rows = connection.execute(text(
        "SELECT table_name, privilege_type FROM information_schema.role_table_grants"
        " WHERE table_schema = 'public' AND grantee = :role"), {"role": target.APP_ROLE}).all()
    found = {name: set() for name in support.ALL_TABLES}
    for table, privilege in rows:
        found[table].add(privilege)
    return found


def test_the_application_works_on_a_schema_rebuilt_from_nothing(db, owner, clean_rows):
    support.alembic(owner, "downgrade", "base")
    with owner.connect() as connection:
        assert support.public_tables(connection) <= {"alembic_version"}
    support.alembic(owner, "upgrade", "head")
    with owner.connect() as connection:
        assert grants(connection) == GRANTED

    with a.application(db) as app:  # the runtime guard checks the new grants on connect
        admin = i.first_admin(app)
        employee = i.onboard(app, admin, "fresh@example.com", "employee")
        support_user = i.onboard(app, admin, "fresh.support@example.com", "it_support")
        ticket = employee.send("POST", "/tickets", {
            "title": "First after rebuild", "description": "Synthetic description.", "priority": "low",
        }, expect=201)
        admin.send("PUT", f"/tickets/{ticket['id']}/assignee",
                   {"assignee_id": support_user.id, "version": 1})
        support_user.send("POST", f"/tickets/{ticket['id']}/status",
                          {"status": "in_progress", "version": 2, "note": None})
        assert admin.get("/dashboard")["by_status"]["in_progress"] == 1
        assert ticket["id"] == 1 and admin.id == 1  # identities start again with a new schema
        with app.state.db() as session, session.begin():
            assert sessions.db_now(session).tzinfo is not None


def test_no_object_grant_or_membership_was_left_behind(db, owner, app, migrated):
    with owner.connect() as connection:
        assert support.public_tables(connection) == support.ALL_TABLES
        assert grants(connection) == GRANTED
        leftovers = connection.execute(text(
            "SELECT 'function ' || proname FROM pg_proc WHERE pronamespace = 'public'::regnamespace"
            " UNION ALL SELECT 'view ' || viewname FROM pg_views WHERE schemaname = 'public'"
            " UNION ALL SELECT 'materialized view ' || matviewname FROM pg_matviews WHERE schemaname = 'public'"
            " UNION ALL SELECT 'schema ' || nspname FROM pg_namespace"
            "   WHERE nspname !~ '^pg_' AND nspname NOT IN ('public', 'information_schema')"
            " UNION ALL SELECT 'membership of ' || r.rolname FROM pg_auth_members m"
            "   JOIN pg_roles r ON r.oid = m.member WHERE r.rolname LIKE 'nexora%'")).scalars().all()
        assert leftovers == []
        sequences = connection.execute(text(
            "SELECT count(*) FROM pg_class WHERE relkind = 'S' AND relnamespace = 'public'::regnamespace"
        )).scalar_one()
        assert sequences == 4
    # The application's own startup check still accepts its role.
    raw = app.raw_connection()
    try:
        verify_connection(raw.driver_connection, AppEnv.TEST)
    finally:
        raw.close()


def test_application_audit_folders_are_inside_the_run_folder_that_is_removed(app_under_test):
    directory = app_under_test.state.settings.audit_log_dir

    assert audit_temp.shared.root is not None
    assert audit_temp.shared.root in directory.parents
    assert audit_temp.shared.root.name.startswith(audit_temp.RUN_PREFIX)
