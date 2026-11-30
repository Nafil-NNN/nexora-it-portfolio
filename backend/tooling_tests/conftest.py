"""Fixtures. Every database used here belongs to the throwaway server in cluster.py."""

import pytest

from app import seed
from test_support import audit_temp
from tooling_tests import cluster, support


@pytest.fixture(scope="session", autouse=True)
def remove_temporary_audit_folders():
    yield
    audit_temp.shared.remove()


@pytest.fixture(scope="session")
def server():
    if cluster.current is None:
        pytest.exit("Run scripts/disposable_tooling_test.py; there is no throwaway server.", 2)
    return cluster.current


@pytest.fixture
def empty(server):
    """Fresh, never migrated databases with the documented owners and grants."""
    for database in cluster.DATABASES:
        server.create_database(database)
    return server


@pytest.fixture
def prepared(empty):
    support.apply(empty, "e2e")
    return empty


@pytest.fixture
def audit_dir():
    return audit_temp.shared.new_dir()


@pytest.fixture
def engine(prepared, audit_dir):
    """The guarded application engine for nexora_e2e, as the seed command builds it."""
    built = seed.engine_for(
        "e2e", prepared.passwords["nexora_test_app"], audit_dir,
        host=cluster.HOST, port=prepared.port,
    )
    yield built
    built.dispose()


@pytest.fixture
def snapshot(server):
    """Every row of the application tables, to show that nothing at all changed."""

    def take(database: str = "nexora_e2e") -> dict:
        with server.admin(database) as connection:
            return {
                table: connection.execute(f"SELECT * FROM public.{table} ORDER BY id").fetchall()
                for table in support.TABLES
            }

    return take
