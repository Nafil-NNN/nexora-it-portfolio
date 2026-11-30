"""Every database and role pair outside the exact list is refused. No database needed."""

from itertools import product

import pytest

from app.config import AppEnv
from app.db.guard import GuardError, check_migration_target

DATABASES = ["nexora_dev", "nexora_test", "nexora_e2e", "postgres", "template1", "x_test", "nexora_test2"]
ROLES = ["nexora_owner", "nexora_app", "nexora_test_owner", "nexora_test_app", "postgres", "x_test_owner"]
ALLOWED = {
    (AppEnv.DEVELOPMENT, "nexora_dev", "nexora_owner"): "nexora_app",
    (AppEnv.TEST, "nexora_test", "nexora_test_owner"): "nexora_test_app",
    (AppEnv.TEST, "nexora_e2e", "nexora_test_owner"): "nexora_test_app",
}


@pytest.mark.parametrize("app_env,database,role", list(product(AppEnv, DATABASES, ROLES)))
def test_only_listed_targets_are_accepted(app_env, database, role):
    key = (app_env, database, role)
    if key in ALLOWED:
        assert check_migration_target(app_env, database, role, role, destructive=False) == ALLOWED[key]
    else:
        with pytest.raises(GuardError):
            check_migration_target(app_env, database, role, role, destructive=False)


def test_switched_role_is_refused():
    with pytest.raises(GuardError, match="session_user"):
        check_migration_target(
            AppEnv.TEST, "nexora_test", "nexora_test_owner", "postgres", destructive=False
        )


def test_destructive_changes_are_for_test_only():
    with pytest.raises(GuardError, match="downgrade"):
        check_migration_target(
            AppEnv.DEVELOPMENT, "nexora_dev", "nexora_owner", "nexora_owner", destructive=True
        )
    assert check_migration_target(
        AppEnv.TEST, "nexora_test", "nexora_test_owner", "nexora_test_owner", destructive=True
    )
