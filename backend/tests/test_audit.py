"""The audit log by itself: format, retention, failures, access and flooding."""

import json
import logging
import os
import subprocess
from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.audit import REFUSALS_PER_MINUTE, RETENTION_DAYS, AuditLog


class Clock:
    def __init__(self, now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC)):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def log(tmp_path, clock):
    return AuditLog(tmp_path / "audit", clock)


def records(log):
    return [json.loads(line) for path in sorted(log.directory.glob("audit-*.jsonl"))
            for line in path.read_text(encoding="ascii").splitlines()]


def write(log, outcome="success", actor=1, **changes):
    values = {"actor_id": actor, "target_id": 2} | changes
    log.record("user.password_reset", outcome, **values)


def test_a_record_holds_exactly_the_expected_fields(log):
    write(log)
    log.record("user.create", "refused", actor_id=None, target_id=None, reason="CSRF_FAILED", source="cli")

    assert records(log) == [
        {"time": "2026-03-10T12:00:00.000Z", "source": "api", "action": "user.password_reset",
         "outcome": "success", "actor_id": 1, "target_id": 2, "reason": None},
        {"time": "2026-03-10T12:00:00.000Z", "source": "cli", "action": "user.create",
         "outcome": "refused", "actor_id": None, "target_id": None, "reason": "CSRF_FAILED"},
    ]


def test_time_is_written_in_utc(tmp_path):
    kuala_lumpur = timezone(timedelta(hours=8))
    log = AuditLog(tmp_path / "audit", Clock(datetime(2026, 3, 11, 7, 30, tzinfo=kuala_lumpur)))
    write(log)

    assert records(log)[0]["time"] == "2026-03-10T23:30:00.000Z"


@pytest.mark.parametrize(
    "changes",
    [
        {"action": "user.delete"}, {"outcome": "ok"}, {"source": "web"},
        {"reason": "someone@example.com"}, {"reason": "Password was wrong"}, {"reason": "A" * 60},
        {"actor_id": "1"}, {"target_id": "someone@example.com"}, {"actor_id": True},
    ],
)
def test_free_text_cannot_enter_the_log(log, changes):
    values = {"action": "user.create", "outcome": "refused", "actor_id": 1, "target_id": 2,
              "reason": "FORBIDDEN"} | changes
    with pytest.raises(ValueError):
        log.record(values.pop("action"), values.pop("outcome"), **values)
    assert not log.directory.exists() or records(log) == []


def test_one_file_a_day_and_old_ones_are_deleted(log, clock):
    for _ in range(RETENTION_DAYS + 5):
        write(log)
        clock.now += timedelta(days=1)

    names = sorted(p.name for p in log.directory.iterdir())
    assert len(names) == RETENTION_DAYS == 30
    assert names[0] == "audit-2026-03-15.jsonl" and names[-1] == "audit-2026-04-13.jsonl"


def test_old_files_are_deleted_at_startup_after_a_long_stop(log, clock):
    write(log)
    clock.now += timedelta(days=90)

    AuditLog(log.directory, clock).check()

    assert sorted(p.name for p in log.directory.iterdir()) == ["audit-2026-06-08.jsonl"]


def test_check_fails_when_the_directory_cannot_be_used(tmp_path):
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="ascii")

    with pytest.raises(OSError):
        AuditLog(blocker / "audit").check()


def test_a_failed_write_is_reported_and_counted_but_not_raised(tmp_path, caplog):
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="ascii")
    log = AuditLog(blocker / "audit")

    with caplog.at_level(logging.ERROR):
        write(log)

    assert log.failures == 1
    assert "AUDIT WRITE FAILED" in caplog.text
    assert "action=user.password_reset outcome=success actor_id=1 target_id=2" in caplog.text


def test_refusals_are_bounded_per_actor_but_successes_are_not(log, clock, caplog):
    with caplog.at_level(logging.WARNING):
        for _ in range(REFUSALS_PER_MINUTE + 20):
            write(log, "refused", actor=None, reason="UNAUTHENTICATED")
        for _ in range(REFUSALS_PER_MINUTE + 20):
            write(log, "success", actor=None)
    write(log, "refused", actor=7, reason="FORBIDDEN")  # another source is not affected

    outcomes = [r["outcome"] for r in records(log)]
    assert outcomes.count("refused") == REFUSALS_PER_MINUTE + 1
    assert outcomes.count("success") == REFUSALS_PER_MINUTE + 20
    assert "over the limit" in caplog.text
    clock.now += timedelta(seconds=61)
    write(log, "refused", actor=None, reason="UNAUTHENTICATED")
    assert [r["outcome"] for r in records(log)].count("refused") == REFUSALS_PER_MINUTE + 2


USERS_GROUP = "BUILTIN" + chr(92) + "Users"


def listing(path) -> str:
    return subprocess.run(["icacls", str(path)], capture_output=True, text=True, check=True).stdout


def test_a_new_directory_is_closed_to_other_users(tmp_path, clock):
    # A parent that everyone can read, as a data drive often is, so that inheritance would show.
    parent = tmp_path / "open-parent"
    parent.mkdir()
    if os.name == "nt":
        subprocess.run(["icacls", str(parent), "/grant", "*S-1-5-32-545:(OI)(CI)R"],  # Users group
                       check=True, capture_output=True)
        assert USERS_GROUP in listing(parent)
    else:
        parent.chmod(0o755)
    log = AuditLog(parent / "audit", clock)

    write(log)

    for path in [log.directory, next(log.directory.glob("audit-*.jsonl"))]:
        if os.name == "nt":
            for group in ["Everyone", USERS_GROUP, "Authenticated Users"]:
                assert group not in listing(path), listing(path)
        else:
            assert path.stat().st_mode & 0o077 == 0
