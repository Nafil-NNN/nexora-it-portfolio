"""Upgrade, downgrade and re-upgrade on nexora_test, and agreement between models and migrations."""

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import text

from app.config import AppEnv
from app.db.guard import GuardError
from app.db.models import Base
from db_tests import support
from db_tests.support import ALL_TABLES, APP_TABLES, alembic, public_tables


def snapshot(connection, schema="public") -> dict:
    """Columns, constraints, indexes and grants, in a form that can be compared."""
    queries = {
        "columns": """SELECT table_name, column_name, data_type, character_maximum_length,
                             is_nullable, column_default, is_identity, identity_generation
                        FROM information_schema.columns
                       WHERE table_schema = :s AND table_name <> 'alembic_version'""",
        "constraints": """SELECT c.relname, k.conname, pg_get_constraintdef(k.oid)
                            FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid
                            JOIN pg_namespace n ON n.oid = c.relnamespace
                           WHERE n.nspname = :s AND c.relname <> 'alembic_version'
                             AND k.contype <> 'n'""",
        "indexes": """SELECT tablename, indexname, indexdef FROM pg_indexes
                       WHERE schemaname = :s AND tablename <> 'alembic_version'""",
        "grants": """SELECT table_name, grantee, privilege_type FROM information_schema.role_table_grants
                      WHERE table_schema = :s AND grantee <> current_user""",
    }
    result = {}
    for name, query in queries.items():
        rows = connection.execute(text(query), {"s": schema})
        result[name] = sorted(
            tuple(str(v).replace(f"{schema}.", "") for v in row) for row in rows
        )
    return result


def revision(connection) -> list[str]:
    return list(connection.execute(text("SELECT version_num FROM alembic_version")).scalars())


def test_server_is_postgresql_18(owner):
    with owner.connect() as connection:
        assert connection.execute(text("SHOW server_version")).scalar_one().startswith("18.")


def test_upgrade_downgrade_and_upgrade_again(owner):
    alembic(owner, "upgrade", "head")
    alembic(owner, "downgrade", "base")
    with owner.connect() as connection:
        assert public_tables(connection) <= {"alembic_version"}

    expected = [("0001", {"users"}), ("0002", {"users", "sessions"}), ("0003", APP_TABLES)]
    for number, tables in expected:
        alembic(owner, "upgrade", number)
        with owner.connect() as connection:
            assert public_tables(connection) == tables | {"alembic_version"}
            assert revision(connection) == [number]
    with owner.connect() as connection:
        first = snapshot(connection)

    for number, tables in [("0002", {"users", "sessions"}), ("0001", {"users"}), ("base", set())]:
        alembic(owner, "downgrade", number)
        with owner.connect() as connection:
            assert public_tables(connection) == tables | {"alembic_version"}
    with owner.connect() as connection:
        assert revision(connection) == []

    alembic(owner, "upgrade", "head")
    with owner.connect() as connection:
        assert public_tables(connection) == ALL_TABLES
        assert snapshot(connection) == first


def test_models_match_migrated_tables(owner, migrated):
    with owner.connect() as connection:
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        assert compare_metadata(context, Base.metadata) == []


def test_models_match_checks_indexes_and_defaults(owner, migrated):
    """Autogenerate ignores check constraints, so build the models in a throwaway schema and compare."""
    with owner.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text("CREATE SCHEMA model_check"))
            connection.execute(text("SET LOCAL search_path = model_check"))
            Base.metadata.create_all(connection)
            connection.execute(text("SET LOCAL search_path = public"))
            from_models = snapshot(connection, "model_check")
            from_migrations = snapshot(connection, "public")
        finally:
            transaction.rollback()
    for part in ("columns", "constraints", "indexes"):
        assert from_models[part] == from_migrations[part], part


@pytest.mark.parametrize("app_env", [AppEnv.DEVELOPMENT, AppEnv.PRODUCTION])
def test_guard_refuses_wrong_environment_before_changing_anything(owner, migrated, app_env):
    with pytest.raises(GuardError):
        alembic(owner, "downgrade", "base", app_env=app_env)
    with owner.connect() as connection:
        assert public_tables(connection) == ALL_TABLES
        assert revision(connection) == ["0003"]


@pytest.mark.parametrize("action,target_revision", [("upgrade", "head"), ("downgrade", "base")])
def test_guard_refuses_the_application_role(owner, app, migrated, action, target_revision):
    with pytest.raises(GuardError):
        support.alembic(app, action, target_revision)
    with owner.connect() as connection:
        assert public_tables(connection) == ALL_TABLES
        assert revision(connection) == ["0003"]
