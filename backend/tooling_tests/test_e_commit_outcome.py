"""Whatever fails or interrupts around the seed's commit, both commands say how far it got.

Every case runs a real command against the throwaway server, injects one or two faults, checks
that each fault really happened, and compares what the command said with what is in the database.
Interrupts are support.Interrupt, which like Ctrl+C is not an Exception.
"""

import builtins
import functools
import gc
import shutil
import sys
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import Connection, Engine, text
from sqlalchemy.engine.base import RootTransaction
from sqlalchemy.pool import NullPool

from app import audit as audit_module
from app import seed
from scripts import run_e2e
from test_support import audit_temp
from tooling import e2e, preparation, processes
from tooling_tests import support
from tooling_tests.test_a_seed import command as seed_command
from tooling_tests.test_c_runner import NOTHING, python

APP, OWNER = "nexora_test_app", "nexora_test_owner"
NOT, UNSURE, DONE = "not committed", "uncertain", "committed"


@pytest.fixture(params=["seed", "runner"])
def which(request):
    return request.param


class Launches(list):
    """Records browser launches. The real one is replaced, so nothing is ever started."""

    def __call__(self, command, **options):
        self.append(command)
        shutil.rmtree(options["env"]["E2E_RUN_ROOT"])
        return processes.Outcome(0, 0)


@pytest.fixture
def launches(monkeypatch):
    seen = Launches()
    monkeypatch.setattr(processes, "run", seen)
    return seen


@pytest.fixture
def seeds(monkeypatch):
    """Counts the calls of the seed, to show that nothing is retried."""
    calls, original = [], seed.seed

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(seed, "seed", counted)
    return calls


def run_command(which, monkeypatch, server, audit_dir) -> int:
    if which == "seed":
        return seed_command(monkeypatch, server, audit_dir)
    owner, app = support.credentials(server, "e2e")
    answers = iter([owner, app])
    original = getattr(e2e.run, "func", e2e.run)
    monkeypatch.setattr(e2e, "run", functools.partial(original, server=support.where(server), command=NOTHING))
    monkeypatch.setattr(run_e2e, "has_console", lambda: True)
    monkeypatch.setattr(run_e2e, "getpass", lambda prompt: next(answers))
    monkeypatch.setenv("APP_ENV", "test")
    return run_e2e.main([])


def says(which, expected: str, code: int, output: str) -> None:
    """The exit code and the words both have to match how far the commit really got."""
    nothing = "Nothing was changed" if which == "seed" else "No data was committed"
    changed = "IS committed" if which == "seed" else "HAS CHANGED"
    if expected == DONE:
        assert code == 3 and changed in output, (code, output)
        assert nothing not in output and "may or may not" not in output, output
    elif expected == UNSURE:
        assert code == 4 and "may or may not" in output, (code, output)
        assert "Do not run this again" in output, output
        assert nothing not in output and changed not in output, output
    else:
        assert code == 1 and nothing in output, (code, output)
        assert changed not in output and "may or may not" not in output, output


# The faults. Each returns a list that records that it really happened.


def of_seed(engine: Engine) -> bool:
    """The seed's own engine: the application role, pooled (the preparation check is not)."""
    return engine.url.username == APP and not isinstance(engine.pool, NullPool)


def of_lock(engine: Engine) -> bool:
    return engine.url.username == OWNER


def after_call(monkeypatch, owner, name, match, failure):
    """Do the real thing, then fail: for closing and disposing."""
    original, hits = getattr(owner, name), []

    def wrapped(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        if match(self) and not hits:
            hits.append(name)
            raise failure
        return result

    monkeypatch.setattr(owner, name, wrapped)
    return hits


def dispose_seed_engine(monkeypatch, failure):
    return after_call(monkeypatch, Engine, "dispose", of_seed, failure)


def dispose_lock_engine(monkeypatch, failure):
    """The runner's own engine, the only writable one: the preparation check disposes read-only
    engines of the same role before anything is seeded.
    """
    writable, original = [], preparation.engine_for

    def engine_for(*args, **kwargs):
        engine = original(*args, **kwargs)
        if not kwargs["read_only"]:
            writable.append(engine)
        return engine

    monkeypatch.setattr(preparation, "engine_for", engine_for)
    return after_call(
        monkeypatch, Engine, "dispose", lambda e: any(e is lock for lock in writable), failure)


def close_seed_connection(monkeypatch, failure):
    return after_call(monkeypatch, Connection, "__exit__", lambda c: of_seed(c.engine), failure)


def close_lock_connection(monkeypatch, failure):
    return after_call(monkeypatch, Connection, "__exit__", lambda c: of_lock(c.engine), failure)


def commit(monkeypatch, *, applied: bool, failure):
    """The seed's one commit. `applied`: the server commits but the answer never arrives."""
    original, hits = RootTransaction.commit, []

    def wrapped(self):
        if not of_seed(self.connection.engine):
            return original(self)
        hits.append("commit")
        if applied:
            original(self)
        raise failure

    monkeypatch.setattr(RootTransaction, "commit", wrapped)
    return hits


def rollback(monkeypatch, failure):
    original, hits = RootTransaction.rollback, []

    def wrapped(self):
        if of_seed(self.connection.engine) and not hits:
            hits.append("rollback")
            raise failure
        return original(self)

    monkeypatch.setattr(RootTransaction, "rollback", wrapped)
    return hits


def during_seeding(monkeypatch, failure):
    hits = []

    def fail(self):
        hits.append("seeding")
        raise failure

    monkeypatch.setattr(seed._Seeding, "sign_out", fail)  # the last step before the commit
    return hits


def check(prepared, which, expected, rows, code, capsys, *hits):
    output = capsys.readouterr().out
    assert all(len(h) == 1 for h in hits), hits
    says(which, expected, code, output)
    assert (support.counts(prepared)["tickets"] == 24) is rows
    if not rows:
        assert support.counts(prepared) == support.EMPTY_COUNTS
    return output


# 1. Not committed.


@pytest.mark.parametrize("failure", [support.Interrupt(), OSError("synthetic")], ids=["interrupt", "error"])
def test_a_failure_before_the_commit(prepared, audit_dir, monkeypatch, capsys, launches, seeds, which, failure):
    hit = during_seeding(monkeypatch, failure)
    code = run_command(which, monkeypatch, prepared, audit_dir)
    check(prepared, which, NOT, False, code, capsys, hit, seeds)
    assert launches == [] and support.audit_records(audit_dir) == []


def test_an_interrupted_disposal_before_the_commit(prepared, audit_dir, monkeypatch, capsys, launches, which):
    seeding = during_seeding(monkeypatch, OSError("synthetic"))
    disposal = dispose_seed_engine(monkeypatch, support.Interrupt())
    code = run_command(which, monkeypatch, prepared, audit_dir)
    check(prepared, which, NOT, False, code, capsys, seeding, disposal)
    assert launches == []


# 2. Uncertain: the commit was not confirmed, whether or not it reached the database.


@pytest.mark.parametrize("applied", [False, True], ids=["never applied", "applied, answer lost"])
@pytest.mark.parametrize("failure", [support.Interrupt(), OSError("synthetic")], ids=["interrupt", "error"])
def test_an_unconfirmed_commit(
    prepared, audit_dir, monkeypatch, capsys, launches, seeds, which, applied, failure
):
    hit = commit(monkeypatch, applied=applied, failure=failure)
    code = run_command(which, monkeypatch, prepared, audit_dir)
    check(prepared, which, UNSURE, applied, code, capsys, hit, seeds)
    assert launches == [] and support.audit_records(audit_dir) == []
    # The read-only check the message points to does show which it was.
    found = support.check(prepared, "e2e")
    assert (found.rows["tickets"] == 24) is applied


AFTERWARDS = {
    "seed connection close": (close_seed_connection, ("seed", "runner")),
    "seed engine disposal": (dispose_seed_engine, ("seed", "runner")),
    "lock connection close": (close_lock_connection, ("runner",)),
    "lock engine disposal": (dispose_lock_engine, ("runner",)),
}
LATER = [
    pytest.param(command, fault, id=f"{command}: {name}")
    for name, (fault, commands) in AFTERWARDS.items()
    for command in commands
]


@pytest.mark.parametrize("failure", [support.Interrupt(), OSError("synthetic")], ids=["interrupt", "error"])
@pytest.mark.parametrize("command, fault", LATER)
def test_a_later_failure_does_not_replace_uncertain(
    prepared, audit_dir, monkeypatch, capsys, launches, command, fault, failure
):
    first = commit(monkeypatch, applied=True, failure=OSError("synthetic lost answer"))
    second = fault(monkeypatch, failure)
    code = run_command(command, monkeypatch, prepared, audit_dir)
    check(prepared, command, UNSURE, True, code, capsys, first, second)
    assert launches == []


@pytest.mark.parametrize("failure", [support.Interrupt(), OSError("synthetic")], ids=["interrupt", "error"])
def test_a_failing_rollback_does_not_replace_uncertain(
    prepared, audit_dir, monkeypatch, capsys, launches, which, failure
):
    first = commit(monkeypatch, applied=False, failure=OSError("synthetic"))
    second = rollback(monkeypatch, failure)
    code = run_command(which, monkeypatch, prepared, audit_dir)
    check(prepared, which, UNSURE, False, code, capsys, first, second)
    assert launches == []


# 3. Committed.


@pytest.mark.parametrize("command, fault", LATER)
def test_an_interrupt_after_the_commit(
    prepared, audit_dir, monkeypatch, capsys, launches, seeds, command, fault
):
    """The first case, with the seed engine's disposal, is the failure as first found."""
    hit = fault(monkeypatch, support.Interrupt())
    code = run_command(command, monkeypatch, prepared, audit_dir)
    check(prepared, command, DONE, True, code, capsys, hit, seeds)
    if fault in (close_seed_connection, dispose_seed_engine):
        assert launches == []


@pytest.mark.parametrize("fault", [close_lock_connection, dispose_lock_engine])
def test_an_ordinary_close_failure_never_hides_the_commit(
    prepared, audit_dir, monkeypatch, capsys, launches, fault
):
    hit = fault(monkeypatch, OSError("synthetic"))
    code = run_command("runner", monkeypatch, prepared, audit_dir)
    output = capsys.readouterr().out
    assert len(hit) == 1 and support.counts(prepared)["tickets"] == 24
    if fault is dispose_lock_engine:  # warned, and the passed run stands
        assert code == 0 and "did not close cleanly" in output
    else:
        says("runner", DONE, code, output)


# 4. Audit and cleanup failures together with an interrupted disposal.


def audit_write_fails(monkeypatch):
    hits = []

    def fail(*_):
        hits.append(1)
        raise OSError("synthetic write failure")

    monkeypatch.setattr(audit_module, "_append", fail)
    return hits


def test_audit_failures_and_an_interrupted_disposal(
    prepared, audit_dir, monkeypatch, capsys, launches, which
):
    writes = audit_write_fails(monkeypatch)
    disposal = dispose_seed_engine(monkeypatch, support.Interrupt())
    code = run_command(which, monkeypatch, prepared, audit_dir)
    check(prepared, which, DONE, True, code, capsys, disposal)
    assert len(writes) == 8 and launches == []


def test_an_interrupted_audit_write_and_disposal(
    prepared, audit_dir, monkeypatch, capsys, launches, which
):
    hits = []

    def interrupt(*args, **kwargs):
        hits.append(1)
        raise support.Interrupt

    monkeypatch.setattr(seed.AuditLog, "record", interrupt)
    disposal = dispose_seed_engine(monkeypatch, support.Interrupt())
    code = run_command(which, monkeypatch, prepared, audit_dir)
    check(prepared, which, DONE, True, code, capsys, hits, disposal)
    assert launches == []


@pytest.mark.parametrize("expected", [UNSURE, DONE])
def test_a_stuck_audit_folder_and_an_interrupted_disposal(
    prepared, audit_dir, monkeypatch, capsys, launches, expected
):
    original, stuck = shutil.rmtree, []

    def rmtree(path, *args, **kwargs):
        name = Path(path).name
        if name.startswith(audit_temp.RUN_PREFIX) and not name.startswith(e2e.LAUNCHER_PREFIX):
            stuck.append(Path(path))
            raise PermissionError("synthetic removal failure")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(audit_temp.shutil, "rmtree", rmtree)
    hits = [dispose_seed_engine(monkeypatch, support.Interrupt())]
    if expected == UNSURE:
        hits.append(commit(monkeypatch, applied=True, failure=OSError("synthetic")))
    try:
        code = run_command("runner", monkeypatch, prepared, audit_dir)
        output = check(prepared, "runner", expected, True, code, capsys, *hits)
        assert len(stuck) == 1 and str(stuck[0]) in output and launches == []
    finally:
        monkeypatch.undo()
        for folder in stuck:
            original(folder, ignore_errors=True)


def test_an_interrupt_while_the_result_is_being_printed(
    prepared, audit_dir, monkeypatch, capsys, launches, which
):
    module, words = (seed, "Seeded") if which == "seed" else (run_e2e, "browser tests exit code")
    original, hits = builtins.print, []

    def printing(*args, **kwargs):
        if args and str(args[0]).startswith(words) and not hits:
            hits.append(1)
            raise support.Interrupt
        return original(*args, **kwargs)

    monkeypatch.setattr(module, "print", printing, raising=False)
    code = run_command(which, monkeypatch, prepared, audit_dir)
    check(prepared, which, DONE, True, code, capsys, hits)


# 5. No window: interrupt at every line the two commands execute, one run each.

TRACED = {seed.__file__, e2e.__file__, run_e2e.__file__}


class LineInterrupt:
    """Raise at the n-th line executed in the traced files (never, if n is 0)."""

    def __init__(self, n: int) -> None:
        self.n, self.lines, self.hit = n, 0, None

    def __call__(self, frame, event, arg):
        if frame.f_code.co_filename not in TRACED:
            return None
        return self.line

    def line(self, frame, event, arg):
        if event == "line":
            self.lines += 1
            if self.lines == self.n:
                code = frame.f_code
                self.hit = f"{Path(code.co_filename).name}:{frame.f_lineno} {code.co_name}"
                raise support.Interrupt  # this also ends the tracing
        return self.line


def one_row_seeding(monkeypatch):
    """One account and one audit record instead of the demo set: the same commit, much faster."""

    def accounts(self):
        with self.factory.begin() as session:
            session.execute(text("INSERT INTO users (email, full_name, password_hash, role)"
                                 " VALUES ('one@example.com', 'One', 'x', 'employee')"))
        self.audit.append(("user.create", None, 1))

    monkeypatch.setattr(seed._Seeding, "accounts", accounts)
    for name in ("tickets", "leavers", "sign_out"):
        monkeypatch.setattr(seed._Seeding, name, lambda self: None)


def reset(server):
    gc.collect()  # a connection abandoned by the interrupt must not keep its locks
    server.run(
        "postgres",
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'nexora_e2e'")
    server.run("nexora_e2e",
               "TRUNCATE public.sessions, public.tickets, public.ticket_events, public.users")


def traced_command(which, n, monkeypatch, server, audit_dir):
    tracer, code, escaped = LineInterrupt(n), None, None
    folders = audit_temp.nexora_folders()
    previous = sys.gettrace()
    try:
        with monkeypatch.context() as patch:
            one_row_seeding(patch)
            patch.setattr(processes, "run", Launches())
            sys.settrace(tracer)
            try:
                code = run_command(which, patch, server, audit_dir)
            except support.Interrupt as error:
                escaped = error
            finally:
                sys.settrace(previous)
    finally:
        # An interrupt between making a folder and guarding it leaves it behind.
        for name in audit_temp.nexora_folders() - folders:
            shutil.rmtree(Path(tempfile.gettempdir()) / name, ignore_errors=True)
    return tracer, code, escaped


def test_an_interrupt_at_any_line_never_hides_the_commit(
    prepared, audit_dir, monkeypatch, capsys, which
):
    audit_temp.shared.new_dir()  # so that the run folder is not counted as new below
    baseline, code, escaped = traced_command(which, 0, monkeypatch, prepared, audit_dir)
    assert (code, escaped) == (0, None), capsys.readouterr().out
    capsys.readouterr()
    assert baseline.lines > 30

    wrong, seen = [], {True: 0, False: 0}
    for n in range(1, baseline.lines + 1):
        reset(prepared)
        tracer, code, escaped = traced_command(which, n, monkeypatch, prepared, audit_dir)
        output = capsys.readouterr().out
        assert tracer.hit, f"line {n} was not reached"
        rows = support.counts(prepared)["users"] == 1
        seen[rows] += 1
        nothing = "Nothing was changed" in output or "No data was committed" in output
        changed = "IS committed" in output or "HAS CHANGED" in output
        if rows and (escaped or code not in (3, 4) or nothing or not (changed or code == 4)):
            wrong.append((tracer.hit, "committed", code, escaped is not None, output[-200:]))
        if not rows and changed:
            wrong.append((tracer.hit, "not committed", code, escaped is not None, output[-200:]))
    print(f"{which}: {baseline.lines} interrupt points, with data {seen[True]}, without {seen[False]}")
    assert seen[True] and seen[False]
    assert not wrong, "\n".join(map(str, wrong))
