"""Audit log of administrator actions: one JSON object per line, one file per UTC day.

What is written: time, source, action, outcome, actor id, target id and a reason code. Nothing
else can be passed in, so no password, hash, token, email or name can reach the file.

Limits, by design:
- Not atomic with the database. The record is written after the commit; if the process stops
  between the two, or the write fails, the change stands without a record. Failures are
  reported to the application log and counted.
- Files older than 30 days are deleted when a new day's first record is written and at startup.
- The directory and its files are checked before use, and restricted to the account running the
  application (on Windows also administrators and the system). If that cannot be done, nothing
  is written. The directory must be used for audit files only; links are refused.
- A write is repeated until the whole record is out. A record cut off by a failure stays in the
  file as an incomplete line, and the next record starts on a new line.
- Nothing is forced to disk (no fsync).
"""

import json
import logging
import os
import re
import threading
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from app import audit_permissions
from app.auth.rate_limit import SlidingWindow
from app.errors import ApiError

RETENTION_DAYS = 30
REFUSALS_PER_MINUTE = 60  # per actor, and for all anonymous requests together

ACTIONS = frozenset({
    "user.create", "user.update", "user.role_change", "user.deactivate", "user.reactivate",
    "user.password_reset",
})
OUTCOMES = frozenset({"success", "unchanged", "refused", "failed"})
SOURCES = frozenset({"api", "cli"})
_REASON = re.compile(r"[A-Z][A-Z_]{1,40}")
_FILE = re.compile(r"audit-(\d{4}-\d{2}-\d{2})\.jsonl")

logger = logging.getLogger("nexora.audit")


def _append(descriptor: int, data: bytes) -> None:
    """Write all of `data`; os.write may write only part of it."""
    if os.fstat(descriptor).st_size:
        os.lseek(descriptor, -1, os.SEEK_END)
        if os.read(descriptor, 1) != b"\n":  # an earlier record was cut off
            data = b"\n" + data
    remaining = memoryview(data)
    while remaining:
        written = os.write(descriptor, remaining)
        if written <= 0:
            raise OSError("audit write made no progress")
        remaining = remaining[written:]


class AuditLog:
    def __init__(self, directory: Path, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.directory = Path(directory)
        self.failures = 0
        self._clock = clock
        self._lock = threading.Lock()
        self._day: date | None = None
        self._refusals = SlidingWindow(
            REFUSALS_PER_MINUTE, 60, lambda: self._clock().timestamp(), max_keys=1000
        )

    def check(self) -> None:
        """Fail early if records cannot be written. Called at startup."""
        with self._lock:
            now = self._clock()
            self._prepare(now.date())
            os.close(self._open(now.date()))

    def record(
        self,
        action: str,
        outcome: str,
        *,
        actor_id: int | None,
        target_id: int | None,
        reason: str | None = None,
        source: str = "api",
    ) -> None:
        """Write one record. Never raises for a failed write: the action has already happened."""
        if action not in ACTIONS or outcome not in OUTCOMES or source not in SOURCES:
            raise ValueError("unknown audit action, outcome or source")
        if reason is not None and not _REASON.fullmatch(reason):
            raise ValueError("audit reasons are codes, not text")
        for value in (actor_id, target_id):
            if value is not None and type(value) is not int:
                raise ValueError("audit ids are integers")

        if outcome in ("refused", "failed") and not self._room_for_refusal(actor_id):
            return
        now = self._clock()
        line = json.dumps({
            "time": now.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "source": source, "action": action, "outcome": outcome,
            "actor_id": actor_id, "target_id": target_id, "reason": reason,
        }, separators=(",", ":")) + "\n"
        try:
            with self._lock:
                self._prepare(now.date())
                descriptor = self._open(now.date())
                try:
                    _append(descriptor, line.encode("ascii"))
                finally:
                    os.close(descriptor)
        except OSError as error:
            self.failures += 1
            logger.error(
                "AUDIT WRITE FAILED (%s): action=%s outcome=%s actor_id=%s target_id=%s reason=%s",
                type(error).__name__, action, outcome, actor_id, target_id, reason,
            )

    def _room_for_refusal(self, actor_id: int | None) -> bool:
        """Bound how fast refused requests can grow the files."""
        try:
            self._refusals.acquire(actor_id if actor_id is not None else "anonymous")
        except ApiError:
            logger.warning("audit: refusals from actor_id=%s are over the limit and not recorded", actor_id)
            return False
        return True

    def _prepare(self, today: date) -> None:
        """Make the directory ready: on first use all of it, afterwards the directory itself."""
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        audit_permissions.refuse_redirection(self.directory, directory=True)
        first = self._day is None
        if first and any(not _FILE.fullmatch(path.name) for path in self.directory.iterdir()):
            # Never rewrite the access list of a folder that is shared with other things.
            raise PermissionError("audit directory must hold only audit files")
        self._secure(self.directory, directory=True)
        if self._day != today:
            self._purge(today)
            for path in sorted(self.directory.iterdir()):
                if _FILE.fullmatch(path.name):
                    self._secure(path, directory=False)
            self._day = today

    def _secure(self, path: Path, *, directory: bool) -> None:
        if audit_permissions.secure(path, directory=directory):
            logger.warning("AUDIT PERMISSIONS REPAIRED: %s had wider access than allowed", path.name)

    def _open(self, today: date) -> int:
        """Open today's file for appending, after checking what it is and who can reach it."""
        path = self.directory / f"audit-{today.isoformat()}.jsonl"
        if os.path.lexists(path):
            audit_permissions.refuse_redirection(path, directory=False)
        flags = os.O_RDWR | os.O_APPEND | os.O_CREAT
        flags |= getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags, 0o600)
        try:
            self._secure(path, directory=False)
        except BaseException:
            os.close(descriptor)
            raise
        return descriptor

    def _purge(self, today: date) -> None:
        oldest_kept = today - timedelta(days=RETENTION_DAYS - 1)
        for path in self.directory.iterdir():
            match = _FILE.fullmatch(path.name)
            if not match:
                continue
            try:
                if date.fromisoformat(match.group(1)) < oldest_kept:
                    path.unlink()
            except (OSError, ValueError) as error:
                self.failures += 1
                logger.error("AUDIT RETENTION FAILED (%s): %s", type(error).__name__, path.name)
