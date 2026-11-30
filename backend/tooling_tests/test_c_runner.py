"""The browser test runner: real browser runs, refusals, honest failures and containment.

The server on port 8000 and the web server on 5173 are the real ones, started by Playwright.
Only the database is the throwaway one.
"""

import builtins
import functools
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from app import audit as audit_module
from app import seed, seed_data
from app.config import AUDIT_LOG_DIR
from scripts import run_e2e
from test_support import audit_temp
from tooling import e2e, processes
from tooling_tests import support


def run(server, **options):
    owner, app = support.credentials(server, "e2e")
    return e2e.run(owner, app, server=support.where(server), **options)


def python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


# A well-behaved stand-in for the launcher removes the run folder it was given.
TIDY = "import os, shutil; shutil.rmtree(os.environ['E2E_RUN_ROOT'])"
NOTHING = python(TIDY)


def app_audit_state() -> list:
    if not AUDIT_LOG_DIR.exists():
        return []
    return [(p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(AUDIT_LOG_DIR.iterdir())]


def ports_free() -> bool:
    for port in (8000, 5173):
        for host in ("127.0.0.1", "::1"):
            family = socket.AF_INET6 if ":" in host else socket.AF_INET
            with socket.socket(family) as probe:
                probe.settimeout(1)
                if probe.connect_ex((host, port)) == 0:
                    return False
    return True


def alive(pid: int) -> bool:
    done = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
    return str(pid) in done.stdout


# Real browser runs.


def test_a_real_run_passes_and_cleans_up(prepared, capfd, snapshot):
    audit_before, folders_before = app_audit_state(), audit_temp.nexora_folders()

    result = run(prepared)

    output = capfd.readouterr()
    assert result.ok, (result, output.out[-3000:], output.err[-3000:])
    assert "6 passed" in output.out, output.out[-3000:]  # 3 smoke and 3 with data
    assert support.counts(prepared)["users"] == 7
    assert app_audit_state() == audit_before
    assert audit_temp.nexora_folders() == folders_before
    assert ports_free()
    assert prepared.passwords["nexora_test_app"] not in output.out + output.err
    assert prepared.passwords["nexora_test_owner"] not in output.out + output.err

    # There is no reset: a second run finds the data and changes nothing.
    before = snapshot()
    with pytest.raises(e2e.RunRefused, match="holds data.*disabled"):
        run(prepared)
    assert snapshot() == before


def test_a_failing_browser_run_still_cleans_up(prepared, capfd):
    audit_before, folders_before = app_audit_state(), audit_temp.nexora_folders()
    result = run(prepared, arguments=("no-such-test-file",))
    capfd.readouterr()
    assert result.returncode != 0 and not result.ok
    assert (result.stragglers, result.leftover) == (0, False)
    assert audit_temp.nexora_folders() == folders_before
    assert app_audit_state() == audit_before
    assert ports_free()


# Nothing is ever emptied.


@pytest.mark.parametrize("address", [
    "someone@company.com", "admin.demo@example.com", "e2e.journey@example.com",
])
def test_any_data_is_refused_and_left_alone(prepared, snapshot, address):
    prepared.run(
        "nexora_e2e",
        "INSERT INTO users (email, full_name, password_hash, role)"
        f" VALUES ('{address}', 'Existing', 'x', 'employee')",
    )
    before = snapshot()
    with pytest.raises(e2e.RunRefused, match="holds data") as caught:
        run(prepared, command=NOTHING)
    assert snapshot() == before and address not in str(caught.value)


# Serialization and preconditions.


def test_only_one_run_at_a_time(prepared):
    with prepared.admin("nexora_e2e") as holder:
        holder.execute(f"SELECT pg_advisory_lock({e2e.RUN_LOCK_KEY})")
        with pytest.raises(e2e.RunRefused, match="Another browser test run"):
            run(prepared, command=NOTHING)
    assert support.counts(prepared) == support.EMPTY_COUNTS


def test_the_lock_is_held_while_the_tests_run(prepared, tmp_path):
    flag = tmp_path / "seen"
    # The child asks the server, as superuser, whether the run lock is taken.
    code = (
        "import psycopg, pathlib;"
        f"c = psycopg.connect(host='127.0.0.1', port={prepared.port}, dbname='nexora_e2e', user='postgres');"
        f"free = c.execute('SELECT pg_try_advisory_lock({e2e.RUN_LOCK_KEY})').fetchone()[0];"
        f"pathlib.Path(r'{flag}').write_text(str(free));" + TIDY
    )
    assert run(prepared, command=python(code)).ok
    assert flag.read_text() == "False"


def test_an_unprepared_database_is_refused(empty):
    with pytest.raises(e2e.RunRefused, match="not prepared"):
        run(empty, command=NOTHING)
    assert support.relations(empty) == []


# Failures after the seed has committed say so.


def assert_disclosed(caught):
    assert "HAS CHANGED" in str(caught.value) and "committed" in str(caught.value)


def test_audit_failures_stop_the_run_and_disclose_the_commit(prepared, monkeypatch):
    def fail(*_):
        raise OSError("synthetic write failure")

    def never(*args, **kwargs):
        raise AssertionError("the browser tests must not run")

    monkeypatch.setattr(audit_module, "_append", fail)
    monkeypatch.setattr(processes, "run", never)
    with pytest.raises(e2e.RunFailed, match="8 audit record.* not run") as caught:
        run(prepared, command=NOTHING)
    assert_disclosed(caught)
    assert support.counts(prepared)["tickets"] == 24


@pytest.mark.parametrize("failure", [
    OSError("synthetic"), KeyboardInterrupt(), subprocess.TimeoutExpired("x", 1),
    processes.ProcessError("synthetic"),
], ids=["error", "interrupt", "timeout", "containment"])
def test_any_failure_after_seeding_discloses_the_commit(prepared, monkeypatch, failure):
    folders_before = audit_temp.nexora_folders()

    def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(processes, "run", fail)
    with pytest.raises(e2e.RunFailed, match=type(failure).__name__) as caught:
        run(prepared, command=NOTHING)
    assert_disclosed(caught)
    assert support.counts(prepared)["users"] == len(seed_data.ACCOUNTS)
    assert audit_temp.nexora_folders() == folders_before


def test_an_interrupted_audit_write_discloses_the_commit(prepared, monkeypatch):
    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(seed.AuditLog, "record", interrupt)
    with pytest.raises(e2e.RunFailed, match="cut short") as caught:
        run(prepared, command=NOTHING)
    assert_disclosed(caught)


def test_a_failure_before_seeding_claims_no_commit(prepared, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("synthetic")

    monkeypatch.setattr(seed, "seed", fail)
    with pytest.raises(OSError):
        run(prepared, command=NOTHING)
    assert support.counts(prepared) == support.EMPTY_COUNTS


def command(monkeypatch, server):
    owner, app = support.credentials(server, "e2e")
    answers = iter([owner, app])
    original = getattr(e2e.run, "func", e2e.run)
    monkeypatch.setattr(e2e, "run", functools.partial(
        original, server=support.where(server), command=python("raise SystemExit(7)")))
    monkeypatch.setattr(run_e2e, "has_console", lambda: True)
    monkeypatch.setattr(run_e2e, "getpass", lambda prompt: next(answers))
    monkeypatch.setattr(builtins, "input", lambda prompt: "")
    monkeypatch.setenv("APP_ENV", "test")
    return run_e2e.main([])


def test_the_command_says_the_database_changed_when_the_tests_fail(prepared, monkeypatch, capsys):
    assert command(monkeypatch, prepared) == 3
    output = capsys.readouterr().out
    assert "exit code 7" in output and "HAS CHANGED" in output
    # Run again: refused, and nothing is claimed to have changed.
    assert command(monkeypatch, prepared) == 1
    output = capsys.readouterr().out
    assert "Nothing was changed" in output and "HAS CHANGED" not in output


@pytest.mark.parametrize("failure, code, words", [
    (e2e.RunFailed("Synthetic."), 3, "HAS CHANGED"),
    (seed.CommitUncertain(), 4, "may or may not"),
    (OSError("synthetic"), 1, "No data was committed"),
])
def test_the_command_reports_each_kind_of_failure(prepared, monkeypatch, capsys, failure, code, words):
    def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(e2e, "run", fail)
    monkeypatch.setattr(run_e2e, "has_console", lambda: True)
    monkeypatch.setattr(run_e2e, "getpass", lambda prompt: "unused")
    monkeypatch.setenv("APP_ENV", "test")
    assert run_e2e.main([]) == code
    assert words in capsys.readouterr().out


# The child process: environment, failure, containment.


def test_the_child_gets_only_what_it_needs(prepared, tmp_path, monkeypatch):
    monkeypatch.setenv("MIGRATION_DATABASE_URL", "postgresql+psycopg://x:y@localhost/z")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://x:y@localhost/z")
    monkeypatch.setenv("PGPASSWORD", "from-the-shell")
    monkeypatch.setenv("E2E_AUDIT_DIR", str(tmp_path))
    monkeypatch.setenv("RATE_LIMIT_LOGIN_GLOBAL", "5")
    listing = tmp_path / "names"
    code = (f"import os, pathlib; pathlib.Path(r'{listing}').write_text(chr(10).join(sorted(os.environ)));"
            + TIDY)
    assert run(prepared, command=python(code)).ok
    names = set(listing.read_text().upper().split())
    assert {"E2E_DATA", "E2E_RUN_ROOT", "E2E_API_DATABASE_URL", "E2E_ADMIN_PASSWORD",
            "E2E_DEMO_PASSWORD"} <= names
    assert not names & {"MIGRATION_DATABASE_URL", "DATABASE_URL", "PGPASSWORD", "E2E_AUDIT_DIR",
                        "RATE_LIMIT_LOGIN_GLOBAL"}


def test_a_failing_child_is_reported(prepared):
    result = run(prepared, command=python(TIDY + "; raise SystemExit(7)"))
    assert (result.returncode, result.ok) == (7, False)


SPAWN = (
    "import subprocess, sys, pathlib, time;"
    "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)']);"
    "pathlib.Path(r'{pid}').write_text(str(p.pid));"
)


def test_a_process_left_behind_is_stopped_and_reported(prepared, tmp_path):
    pid = tmp_path / "pid"
    result = run(prepared, command=python(SPAWN.format(pid=pid) + TIDY))
    assert result.returncode == 0 and result.stragglers >= 1 and not result.ok
    assert not alive(int(pid.read_text()))


def test_a_run_that_takes_too_long_is_stopped_with_its_children(prepared, tmp_path, monkeypatch):
    pid = tmp_path / "pid"
    monkeypatch.setattr(e2e, "TIMEOUT_SECONDS", 5)
    with pytest.raises(e2e.RunFailed, match="TimeoutExpired"):
        run(prepared, command=python(SPAWN.format(pid=pid) + "time.sleep(120)"))
    time.sleep(0.5)
    assert not alive(int(pid.read_text()))


# Only this run's own folder is ever removed.


def test_this_runs_folder_is_removed_if_the_child_leaves_it(prepared, tmp_path):
    record = tmp_path / "folder"
    code = ("import os, pathlib; root = pathlib.Path(os.environ['E2E_RUN_ROOT']);"
            "(root / 'audit').mkdir(); (root / 'audit' / 'x').write_text('x');"
            f"pathlib.Path(r'{record}').write_text(str(root))")
    result = run(prepared, command=python(code))
    folder = Path(record.read_text())
    assert result.leftover and not result.ok
    assert folder.name.startswith(e2e.LAUNCHER_PREFIX) and not folder.exists()


@pytest.mark.parametrize("own_folder_left", [False, True], ids=["tidy child", "folder left"])
def test_another_runs_folder_is_never_touched(prepared, tmp_path, own_folder_left):
    """One exists before the run and one appears during it, as from a concurrent smoke run.
    The runner removes something only when its own folder is left, so both cases matter.
    """
    existing = Path(tempfile.mkdtemp(prefix=e2e.LAUNCHER_PREFIX))
    record = tmp_path / "appeared"
    code = (
        "import tempfile, pathlib;"
        f"other = pathlib.Path(tempfile.mkdtemp(prefix='{e2e.LAUNCHER_PREFIX}'));"
        "(other / 'file').write_text('keep');"
        f"pathlib.Path(r'{record}').write_text(str(other))" + ("" if own_folder_left else "; " + TIDY)
    )
    appeared = None
    try:
        result = run(prepared, command=python(code))
        appeared = Path(record.read_text())
        assert (result.leftover, result.ok) == (own_folder_left, not own_folder_left)
        assert existing.exists() and (appeared / "file").read_text() == "keep"
    finally:
        existing.rmdir()
        if appeared and appeared.exists():
            (appeared / "file").unlink()
            appeared.rmdir()


def test_the_runner_will_not_remove_a_folder_replaced_by_a_link(prepared, tmp_path):
    keep = tmp_path / "keep"
    keep.mkdir()
    (keep / "file").write_text("must survive")
    record = tmp_path / "folder"
    code = (
        "import os, pathlib, subprocess; root = os.environ['E2E_RUN_ROOT']; os.rmdir(root);"
        f"subprocess.run(['cmd', '/c', 'mklink', '/J', root, r'{keep}'], check=True, capture_output=True);"
        f"pathlib.Path(r'{record}').write_text(root)"
    )
    try:
        with pytest.raises(e2e.RunFailed, match="PermissionError"):
            run(prepared, command=python(code))
        assert (keep / "file").read_text() == "must survive"
    finally:
        Path(record.read_text()).rmdir()  # removes the junction only


# The seed's temporary audit folder cannot be removed.


@pytest.fixture
def stuck_folder(monkeypatch):
    """Make removing the seed's own folder fail. Yields the folders it failed for and a list
    holding the kind of failure, which a test may replace. The folders are removed afterwards.
    """
    original, folders, failure = shutil.rmtree, [], [PermissionError]

    def rmtree(path, *args, **kwargs):
        name = Path(path).name
        if name.startswith(audit_temp.RUN_PREFIX) and not name.startswith(e2e.LAUNCHER_PREFIX):
            folders.append(Path(path))
            raise failure[0]("synthetic removal failure")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(audit_temp.shutil, "rmtree", rmtree)
    yield folders, failure
    monkeypatch.undo()
    for folder in folders:
        if folder.exists():
            original(folder)


def never(*args, **kwargs):
    raise AssertionError("the browser tests must not run")


def raising(error):
    def fail(*args, **kwargs):
        raise error

    return fail


@pytest.mark.parametrize("kind", [PermissionError, support.Interrupt])
def test_a_seed_folder_that_stays_prevents_success(prepared, monkeypatch, capsys, stuck_folder, kind):
    folders, failure = stuck_folder
    failure[0] = kind
    monkeypatch.setattr(processes, "run", never)
    expected = f"could not be removed .{kind.__name__}.*not run"
    with pytest.raises(e2e.RunFailed, match=expected) as caught:
        run(prepared, command=NOTHING)
    assert_disclosed(caught)
    assert len(folders) == 1 and folders[0].exists()
    assert str(folders[0]) in capsys.readouterr().out
    assert support.counts(prepared)["tickets"] == 24


def test_audit_failures_and_a_stuck_folder_are_both_reported(prepared, monkeypatch, stuck_folder):
    monkeypatch.setattr(audit_module, "_append", raising(OSError("synthetic write failure")))
    monkeypatch.setattr(processes, "run", never)
    with pytest.raises(e2e.RunFailed, match="8 audit record.*could not be removed.*not run") as caught:
        run(prepared, command=NOTHING)
    assert_disclosed(caught)
    assert len(stuck_folder[0]) == 1


@pytest.mark.parametrize("kind", [PermissionError, support.Interrupt])
@pytest.mark.parametrize("error", [
    seed.CommitUncertain(), seed.SeedRefused("synthetic refusal"), OSError("synthetic seed failure"),
], ids=["uncertain", "refused", "failed"])
def test_a_stuck_folder_does_not_replace_what_the_seed_reported(
    prepared, monkeypatch, capsys, stuck_folder, error, kind
):
    folders, failure = stuck_folder
    failure[0] = kind
    monkeypatch.setattr(seed, "seed", raising(error))
    with pytest.raises(type(error)) as caught:
        run(prepared, command=NOTHING)
    assert caught.value is error
    assert len(folders) == 1 and "folder not removed" in capsys.readouterr().out


def test_a_stuck_folder_keeps_an_interrupted_audit_write_disclosed(prepared, monkeypatch, stuck_folder):
    monkeypatch.setattr(seed.AuditLog, "record", raising(support.Interrupt()))
    with pytest.raises(e2e.RunFailed, match="cut short") as caught:
        run(prepared, command=NOTHING)
    assert_disclosed(caught)
    assert len(stuck_folder[0]) == 1


def test_a_stuck_folder_prevents_success_when_nothing_was_seeded(prepared, monkeypatch, stuck_folder):
    monkeypatch.setattr(seed, "seed", lambda *a, **k: seed.SeedResult(seed.ALREADY_SEEDED))
    monkeypatch.setattr(processes, "run", never)
    with pytest.raises(e2e.RunRefused, match="not empty at seeding time"):
        run(prepared, command=NOTHING)
    assert len(stuck_folder[0]) == 1


@pytest.mark.parametrize("uncertain, code, words", [
    (False, 3, "HAS CHANGED"), (True, 4, "may or may not"),
])
def test_the_command_with_a_stuck_folder(
    prepared, monkeypatch, capsys, stuck_folder, uncertain, code, words
):
    if uncertain:
        monkeypatch.setattr(seed, "seed", raising(seed.CommitUncertain()))
    assert command(monkeypatch, prepared) == code
    output = capsys.readouterr().out
    assert words in output and "folder not removed" in output
    assert "No data was committed" not in output and "exit code" not in output
    assert len(stuck_folder[0]) == 1
