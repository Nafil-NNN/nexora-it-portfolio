"""Keep unit tests independent of the developer's environment and .env file."""

import os

import pytest

from test_support import audit_temp

# Set before any test builds an app, so that no test writes to the project's audit folder.
os.environ["AUDIT_LOG_DIR"] = str(audit_temp.shared.new_dir())

SETTING_NAMES = (
    "APP_ENV",
    "DATABASE_URL",
    "MIGRATION_DATABASE_URL",
    "ALLOWED_ORIGIN", "RENDER_EXTERNAL_URL",
    "TRUSTED_PROXIES",
    "RATE_LIMIT_LOGIN_PER_IP",
    "RATE_LIMIT_LOGIN_GLOBAL",
    "RATE_LIMIT_PASSWORD_CHANGE",
    "RATE_LIMIT_TICKETS_SHORT",
    "RATE_LIMIT_TICKETS_DAILY",
)


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in SETTING_NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(scope="session", autouse=True)
def remove_temporary_audit_folders():
    """Runs after the last test, whether the tests passed or not."""
    yield
    audit_temp.shared.remove()
