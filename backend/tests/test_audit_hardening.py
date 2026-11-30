"""Existing audit folders and files are verified and restricted; short writes are completed.

The access tests use Windows access lists, the platform this project is verified on.
"""

import errno
import json
import logging
import os
import subprocess
from datetime import UTC, datetime, timedelta

import pytest

from app.audit import AuditLog

USERS_SID = "*S-1-5-32-545"
USERS = "BUILTIN" + chr(92) + "Users"
windows = pytest.mark.skipif(os.name != "nt", reason="Windows access lists")

TODAY = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)


def make_log(directory, now=TODAY):
    return AuditLog(directory, lambda: now)


def write(log, target=2):
    log.record("user.password_reset", "success", actor_id=1, target_id=target)


def icacls(*arguments) -> str:
    return subprocess.run(["icacls", *map(str, arguments)], capture_output=True, text=True, check=True).stdout


def open_to_users(path) -> None:
    rights = "(OI)(CI)R" if path.is_dir() else "R"
    icacls(path, "/grant", f"{USERS_SID}:{rights}")
    assert USERS in icacls(path)


def existing_folder(tmp_path, *names):
    folder = tmp_path / "audit"
    folder.mkdir()
    for name in names:
        (folder / name).write_bytes(b'{"old":1}\n')
    return folder


# Existing directories and files.


@windows
def test_an_existing_open_directory_is_restricted_at_startup(tmp_path, caplog):
    folder = existing_folder(tmp_path)
    open_to_users(folder)

    with caplog.at_level(logging.WARNING):
        make_log(folder).check()

    assert USERS not in icacls(folder)
    assert "AUDIT PERMISSIONS REPAIRED" in caplog.text


@windows
def test_existing_open_files_are_restricted(tmp_path):
    folder = existing_folder(tmp_path, "audit-2026-03-01.jsonl", "audit-2026-03-10.jsonl")
    for path in folder.iterdir():
        open_to_users(path)

    log = make_log(folder)
    log.check()
    write(log)

    for path in folder.iterdir():
        assert USERS not in icacls(path), path.name
    assert (folder / "audit-2026-03-10.jsonl").read_bytes().startswith(b'{"old":1}\n')


@windows
def test_access_opened_while_running_is_closed_before_the_next_record(tmp_path, caplog):
    log = make_log(tmp_path / "audit")
    write(log)
    today = log.directory / "audit-2026-03-10.jsonl"
    open_to_users(log.directory)
    open_to_users(today)

    with caplog.at_level(logging.WARNING):
        write(log, target=3)

    assert USERS not in icacls(log.directory) and USERS not in icacls(today)
    assert len(today.read_bytes().splitlines()) == 2
    assert "AUDIT PERMISSIONS REPAIRED" in caplog.text


@windows
def test_a_folder_that_holds_other_files_is_refused_and_left_alone(tmp_path):
    folder = existing_folder(tmp_path, "notes.txt")
    open_to_users(folder)
    before = icacls(folder)

    with pytest.raises(OSError, match="only audit files"):
        make_log(folder).check()

    assert icacls(folder) == before
    assert sorted(p.name for p in folder.iterdir()) == ["notes.txt"]


@windows
def test_a_linked_folder_is_refused_and_its_target_left_alone(tmp_path):
    target = tmp_path / "elsewhere"
    target.mkdir()
    open_to_users(target)
    link = tmp_path / "audit"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    before = icacls(target)

    with pytest.raises(OSError, match="link"):
        make_log(link).check()

    assert icacls(target) == before and list(target.iterdir()) == []


def test_a_hard_linked_audit_file_is_refused(tmp_path):
    other = tmp_path / "someone-elses-file.txt"
    other.write_bytes(b"keep\n")
    folder = existing_folder(tmp_path)
    os.link(other, folder / "audit-2026-03-10.jsonl")

    with pytest.raises(OSError, match="link"):
        make_log(folder).check()

    assert other.read_bytes() == b"keep\n"


@windows
def test_a_folder_owned_by_an_untrusted_account_is_refused(tmp_path, monkeypatch):
    from app import audit_permissions

    folder = existing_folder(tmp_path)
    before = icacls(folder)
    monkeypatch.setattr(audit_permissions, "current_user_sid", lambda: "S-1-5-21-1-2-3-1001")

    with pytest.raises(OSError, match="owner"):
        make_log(folder).check()

    assert icacls(folder) == before


def test_nothing_is_written_if_access_cannot_be_restricted(tmp_path, monkeypatch, caplog):
    from app import audit_permissions

    log = make_log(tmp_path / "audit")
    write(log)
    today = log.directory / "audit-2026-03-10.jsonl"
    content = today.read_bytes()

    def cannot(*_args, **_kwargs):
        raise PermissionError("synthetic: access cannot be restricted")

    monkeypatch.setattr(audit_permissions, "secure", cannot)
    with caplog.at_level(logging.ERROR):
        write(log, target=3)

    assert today.read_bytes() == content and log.failures == 1
    assert "AUDIT WRITE FAILED (PermissionError)" in caplog.text
    with pytest.raises(PermissionError):
        make_log(log.directory).check()


def test_files_keep_working_across_days_with_restricted_access(tmp_path):
    now = [TODAY]
    log = AuditLog(tmp_path / "audit", lambda: now[0])
    for _ in range(3):
        write(log)
        now[0] += timedelta(days=1)

    assert len(list(log.directory.glob("audit-*.jsonl"))) == 3 and log.failures == 0


# Partial writes.


def records(log):
    path = log.directory / "audit-2026-03-10.jsonl"
    return path.read_bytes()


def test_short_writes_are_completed(tmp_path, monkeypatch):
    log = make_log(tmp_path / "audit")
    log.check()
    real = os.write
    with monkeypatch.context() as patch:
        patch.setattr(os, "write", lambda fd, data: real(fd, bytes(data[:7])))
        write(log)
        write(log, target=3)

    lines = records(log).split(b"\n")
    assert [json.loads(line)["target_id"] for line in lines[:-1]] == [2, 3] and lines[-1] == b""
    assert log.failures == 0


def test_a_write_that_makes_no_progress_is_a_reported_failure(tmp_path, monkeypatch, caplog):
    log = make_log(tmp_path / "audit")
    log.check()
    with monkeypatch.context() as patch, caplog.at_level(logging.ERROR):
        patch.setattr(os, "write", lambda fd, data: 0)
        write(log)

    assert log.failures == 1 and "AUDIT WRITE FAILED" in caplog.text


def test_a_record_cut_short_does_not_damage_the_next_one(tmp_path, monkeypatch, caplog):
    log = make_log(tmp_path / "audit")
    log.check()
    real, calls = os.write, []

    def disk_fills_up(fd, data):
        calls.append(1)
        if len(calls) > 1:
            raise OSError(errno.ENOSPC, "synthetic: no space")
        return real(fd, bytes(data[:20]))

    with monkeypatch.context() as patch, caplog.at_level(logging.ERROR):
        patch.setattr(os, "write", disk_fills_up)
        write(log)
    write(log, target=3)

    lines = records(log).split(b"\n")
    assert len(lines) == 3 and lines[-1] == b""
    assert len(lines[0]) == 20  # the fragment stays, alone on its line
    assert json.loads(lines[1])["target_id"] == 3
    assert log.failures == 1 and "AUDIT WRITE FAILED" in caplog.text


def test_records_end_with_one_newline_byte(tmp_path):
    log = make_log(tmp_path / "audit")
    write(log)

    assert records(log).endswith(b"}\n") and b"\r" not in records(log)
