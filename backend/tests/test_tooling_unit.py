"""The tooling parts that need no database: the demo manifest, targets, guards and containment."""

import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from app import seed, seed_data
from app.config import AppEnv
from app.tickets.router import CreateTicketRequest, StatusRequest
from app.tickets.service import TRANSITIONS
from app.users.router import CreateUserRequest
from scripts import prepare_database, run_e2e
from tooling import e2e, preparation, processes

# The demo set. The seed calls the services directly, so the routes' input rules are checked here.


def test_the_demo_accounts_pass_the_api_rules():
    for account in seed_data.ACCOUNTS:
        checked = CreateUserRequest(
            email=account.email, full_name=account.full_name, role=account.role,
            temporary_password="synthetic-temporary-1",
        )
        assert (checked.email, checked.full_name) == (account.email, account.full_name)
        assert account.email.endswith("@example.com")
    assert Counter((a.role, a.active) for a in seed_data.ACCOUNTS) == {
        ("admin", True): 1, ("it_support", True): 2, ("it_support", False): 1, ("employee", True): 3}


def test_the_demo_tickets_pass_the_api_rules():
    for demo in seed_data.TICKETS:
        checked = CreateTicketRequest(
            title=demo.title, description=demo.description, priority=demo.priority)
        assert (checked.title, checked.description) == (demo.title, demo.description)
    assert len({t.title for t in seed_data.TICKETS}) == len(seed_data.TICKETS) == 24
    assert set(Counter(t.requester for t in seed_data.TICKETS).values()) == {8}
    assert set(Counter(t.priority for t in seed_data.TICKETS).values()) == {6}


def test_every_demo_story_follows_the_transition_rules():
    roles = {a.key: a.role for a in seed_data.ACCOUNTS}
    final, unassigned = Counter(), 0
    for demo in seed_data.TICKETS:
        status, assignee = "open", None
        for action in seed_data.STORIES[demo.story]:
            if action[0] == "assign":
                assignee = action[1]
                assert roles[assignee] == "it_support"
                continue
            who, new, note = action
            allowed, note_required = TRANSITIONS[(status, new)]
            assert roles[who] in allowed and (note or not note_required)
            assert roles[who] == "admin" or who == assignee
            assert StatusRequest(status=new, version=1, note=note).note == note
            status = new
        if not next(a for a in seed_data.ACCOUNTS if a.key == (assignee or "admin")).active:
            assert status in ("resolved", "closed")  # or deactivation would move it
        final[status] += 1
        unassigned += status == "open" and assignee is None
    assert dict(final) == seed_data.EXPECTED_BY_STATUS
    assert unassigned == seed_data.EXPECTED_UNASSIGNED


# Targets and guards.


def test_neither_tool_can_target_nexora_test_or_production():
    assert set(seed.TARGETS.values()) == {
        (AppEnv.DEVELOPMENT, "nexora_dev", "nexora_app"),
        (AppEnv.TEST, "nexora_e2e", "nexora_test_app"),
    }
    assert {(t.app_env, t.database, t.owner, t.app) for t in preparation.TARGETS.values()} == {
        (AppEnv.DEVELOPMENT, "nexora_dev", "nexora_owner", "nexora_app"),
        (AppEnv.TEST, "nexora_e2e", "nexora_test_owner", "nexora_test_app"),
    }


@pytest.mark.parametrize("identity", [
    (AppEnv.TEST, "nexora_test", "nexora_test_app", "nexora_test_app"),
    (AppEnv.PRODUCTION, "nexora_dev", "nexora_app", "nexora_app"),
    (AppEnv.TEST, "nexora_dev", "nexora_app", "nexora_app"),
    (AppEnv.DEVELOPMENT, "nexora_e2e", "nexora_test_app", "nexora_test_app"),
    (AppEnv.DEVELOPMENT, "nexora_dev", "nexora_owner", "nexora_owner"),
    (AppEnv.DEVELOPMENT, "nexora_dev", "nexora_app", "postgres"),
    (AppEnv.DEVELOPMENT, "nexora_dev_copy", "nexora_app", "nexora_app"),
])
def test_the_seed_refuses_every_other_identity(identity):
    with pytest.raises(seed.SeedRefused):
        seed.check_target(*identity)


@pytest.mark.parametrize("admin, demo", [
    ("short", "a-long-password-1"), ("a-long-password-1", "short"),
    ("a-long-password-1", "a-long-password-1"),
])
def test_demo_passwords_are_checked_and_never_shown(admin, demo):
    passwords = seed.SeedPasswords(admin, demo)
    with pytest.raises(seed.SeedRefused) as caught:
        passwords.check()
    assert admin not in str(caught.value) and demo not in str(caught.value)
    assert repr(passwords) == "SeedPasswords(***)"


@pytest.mark.parametrize("run, arguments, app_env", [
    (seed.main, ["dev"], "development"), (seed.main, ["e2e"], "test"),
    (prepare_database.main, ["dev", "--apply"], "development"),
    (run_e2e.main, [], "test"),
])
def test_commands_need_the_environment_and_a_real_terminal(run, arguments, app_env, monkeypatch, capsys):
    def never(*_):
        raise AssertionError("a password was asked for")

    for module in (seed, prepare_database, run_e2e):
        monkeypatch.setattr(module, "getpass", never)
        monkeypatch.setattr(module, "has_console", lambda: False)
    assert run(arguments) == 2
    assert "APP_ENV" in capsys.readouterr().out
    monkeypatch.setenv("APP_ENV", app_env)
    assert run(arguments) == 2
    assert "interactive terminal" in capsys.readouterr().out


@pytest.mark.parametrize("run", [seed.main, prepare_database.main])
@pytest.mark.parametrize("target", ["nexora_test", "test", "prod"])
def test_commands_accept_no_other_target(run, target, capsys):
    with pytest.raises(SystemExit):
        run([target])


def test_there_is_no_reset():
    """Reset is disabled: no option, and no statement that could empty."""
    with pytest.raises(SystemExit):
        run_e2e.main(["--reset"])
    for module in (e2e, seed, preparation):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert not re.search(r"(?i)\b(truncate\s+(table\s+)?public|delete\s+from|drop\s+table)\b", source)


def test_the_shell_does_not_pass_settings_to_the_browser_run(monkeypatch):
    for name in ("MIGRATION_DATABASE_URL", "DATABASE_URL", "PGPASSWORD", "PGHOST",
                 "E2E_AUDIT_DIR", "RATE_LIMIT_LOGIN_GLOBAL", "AUDIT_LOG_DIR"):
        monkeypatch.setenv(name, "from-the-shell")
    env = e2e._child_environment(
        "synthetic-app-password", preparation.Server(), seed.SeedPasswords("a" * 12, "b" * 12),
        Path("synthetic-run-folder"))
    assert "from-the-shell" not in env.values()
    assert env["E2E_DATA"] == "1" and "synthetic-app-password" in env["E2E_API_DATABASE_URL"]


# Process containment (Windows job objects).

SPAWN = (
    "import subprocess, sys, pathlib, time;"
    "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)']);"
    "pathlib.Path(r'{pid}').write_text(str(p.pid));"
)


def alive(pid: int) -> bool:
    done = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
    return str(pid) in done.stdout


def contained(code: str, tmp_path, timeout: float = 60) -> processes.Outcome:
    import os

    return processes.run([sys.executable, "-c", code], cwd=tmp_path, env=dict(os.environ),
                         timeout=timeout)


@pytest.mark.skipif(sys.platform != "win32", reason="job objects are Windows only")
def test_a_command_that_leaves_nothing_behind(tmp_path):
    assert contained("raise SystemExit(3)", tmp_path) == processes.Outcome(3, 0)


@pytest.mark.skipif(sys.platform != "win32", reason="job objects are Windows only")
def test_processes_left_behind_are_stopped(tmp_path):
    pid = tmp_path / "pid"
    outcome = contained(SPAWN.format(pid=pid), tmp_path)
    assert outcome.returncode == 0 and outcome.stragglers >= 1
    assert not alive(int(pid.read_text()))


@pytest.mark.skipif(sys.platform != "win32", reason="job objects are Windows only")
def test_a_timeout_stops_the_whole_tree(tmp_path):
    pid = tmp_path / "pid"
    with pytest.raises(subprocess.TimeoutExpired):
        contained(SPAWN.format(pid=pid) + "time.sleep(120)", tmp_path, timeout=5)
    assert not alive(int(pid.read_text()))
