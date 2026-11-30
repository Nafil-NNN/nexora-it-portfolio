"""Least privilege: what the application role may and may not do."""

from itertools import product

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, OperationalError

from db_tests import target
from db_tests.support import add_session, add_ticket, add_user, rolled_back

GRANTED = {
    "users": {"SELECT", "INSERT", "UPDATE"},
    "sessions": {"SELECT", "INSERT", "UPDATE", "DELETE"},
    "tickets": {"SELECT", "INSERT", "UPDATE"},
    "ticket_events": {"SELECT", "INSERT"},
    "alembic_version": set(),
}
PRIVILEGES = ["SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER", "MAINTAIN"]


@pytest.mark.parametrize("table,privilege", list(product(GRANTED, PRIVILEGES)))
def test_table_privileges_are_exact(app, migrated, table, privilege):
    with app.connect() as connection:
        has = connection.execute(
            text("SELECT has_table_privilege(current_user, :t, :p)"),
            {"t": f"public.{table}", "p": privilege},
        ).scalar_one()
    assert has == (privilege in GRANTED[table])


def test_public_has_no_table_privileges_and_no_column_grants_exist(owner, migrated):
    with owner.connect() as connection:
        public = connection.execute(text(
            "SELECT count(*) FROM information_schema.role_table_grants"
            " WHERE table_schema = 'public' AND grantee = 'PUBLIC'")).scalar_one()
        columns = connection.execute(text(
            "SELECT count(*) FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid"
            " WHERE c.relnamespace = 'public'::regnamespace AND a.attacl IS NOT NULL")).scalar_one()
    assert (public, columns) == (0, 0)


def test_application_role_has_no_sequence_privileges(app, migrated):
    with app.connect() as connection:
        rows = connection.execute(text(
            "SELECT c.relname, has_sequence_privilege(current_user, c.oid, 'USAGE, SELECT, UPDATE')"
            " FROM pg_class c WHERE c.relkind = 'S' AND c.relnamespace = 'public'::regnamespace")).all()
    assert len(rows) == 4
    assert not any(has for _, has in rows)


def test_application_role_has_no_special_attributes_or_memberships(app):
    with app.connect() as connection:
        attributes = connection.execute(text(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls"
            " FROM pg_roles WHERE rolname = current_user")).one()
        memberships = connection.execute(text(
            "SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member"
            " WHERE r.rolname = current_user")).scalar_one()
    assert not any(attributes) and memberships == 0


DENIED = [
    "CREATE TABLE public.intruder (id int)",
    "CREATE TEMPORARY TABLE intruder (id int)",
    "CREATE SCHEMA intruder",
    "ALTER TABLE public.users ADD COLUMN intruder int",
    "ALTER TABLE public.users DROP CONSTRAINT ck_users_role_valid",
    "CREATE INDEX ON public.tickets (priority)",
    "DROP TABLE public.ticket_events",
    "TRUNCATE public.users CASCADE",
    "TRUNCATE public.sessions",
    "TRUNCATE public.tickets CASCADE",
    "TRUNCATE public.ticket_events",
    "DELETE FROM public.users",
    "DELETE FROM public.tickets",
    "DELETE FROM public.ticket_events",
    "UPDATE public.ticket_events SET note = 'changed'",
    "SELECT * FROM public.alembic_version",
    "INSERT INTO public.alembic_version VALUES ('x')",
    "UPDATE public.alembic_version SET version_num = 'x'",
    "DELETE FROM public.alembic_version",
    "SELECT nextval(pg_get_serial_sequence('public.users', 'id'))",
    "SET ROLE nexora_test_owner",
]


@pytest.mark.parametrize("statement", DENIED)
def test_statement_is_denied(app, migrated, statement):
    with rolled_back(app) as connection:
        with pytest.raises(DBAPIError) as caught:
            connection.execute(text(statement))
    assert caught.value.orig.sqlstate == "42501", caught.value.orig  # insufficient_privilege


def test_application_role_cannot_choose_identity_values(app, migrated):
    with rolled_back(app) as connection:
        with pytest.raises(DBAPIError) as caught:
            add_user(connection, id=1)
    assert caught.value.orig.sqlstate == "428C9"  # generated always


def test_row_locks_needed_by_the_design_are_possible(app, migrated):
    with rolled_back(app) as connection:
        user = add_user(connection)
        add_session(connection, user)
        add_ticket(connection, user)
        for query in (
            "SELECT id FROM users FOR SHARE", "SELECT id FROM users FOR NO KEY UPDATE",
            "SELECT id FROM sessions FOR UPDATE", "SELECT id FROM tickets FOR UPDATE",
        ):
            assert connection.execute(text(query)).first()


@pytest.mark.parametrize("role", [target.OWNER_ROLE, target.APP_ROLE])
def test_test_roles_cannot_connect_to_the_development_database(db, role):
    engine = db.engine(role, database="nexora_dev")
    with pytest.raises(OperationalError) as caught:
        with engine.connect():
            pass
    assert "permission denied for database" in " ".join(str(caught.value.orig).split())
