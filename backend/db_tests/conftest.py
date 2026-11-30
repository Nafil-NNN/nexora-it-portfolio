"""Database tests. Run them through scripts/db_foundation_test.py, never directly."""

import pytest
from sqlalchemy import text

from db_tests import auth_support, support, target
from test_support import audit_temp


@pytest.fixture(scope="session", autouse=True)
def remove_temporary_audit_folders():
    """Runs after the last test, whether the tests passed or not."""
    yield
    audit_temp.shared.remove()


@pytest.fixture(scope="session")
def db():
    if target.current is None:
        pytest.exit("Run scripts/db_foundation_test.py; no connection details are set.", returncode=2)
    return target.current


@pytest.fixture(scope="session")
def owner(db):
    engine = db.engine(target.OWNER_ROLE)
    support.assert_safe_to_rebuild(engine)  # before any test changes anything
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def app(db):
    engine = db.engine(target.APP_ROLE)
    yield engine
    engine.dispose()


@pytest.fixture
def migrated(owner):
    support.alembic(owner, "upgrade", "head")


@pytest.fixture
def clean_rows(owner, migrated):
    """For tests that commit synthetic rows: empty the nexora_test tables again afterwards."""
    yield
    with owner.begin() as connection:
        assert connection.execute(text("SELECT current_database()")).scalar_one() == target.DATABASE
        connection.execute(text(
            "TRUNCATE public.ticket_events, public.tickets, public.sessions, public.users"
            " RESTART IDENTITY"
        ))


@pytest.fixture
def app_under_test(db, clean_rows):
    with auth_support.application(db) as application:
        yield application
