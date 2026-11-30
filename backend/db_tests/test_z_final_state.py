"""Runs last: nexora_test is left migrated to head and holding no rows."""

from sqlalchemy import text

from db_tests.support import ALL_TABLES, APP_TABLES, public_tables


def test_database_is_left_at_head_and_empty(owner, migrated):
    with owner.connect() as connection:
        assert public_tables(connection) == ALL_TABLES
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "0003"
        for table in sorted(APP_TABLES):
            assert connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0, table
        schemas = connection.execute(text(
            "SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg\\_%'"
            " AND nspname <> 'information_schema' ORDER BY 1")).scalars().all()
        assert schemas == ["public"]
