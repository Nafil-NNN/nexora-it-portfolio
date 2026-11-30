"""Argon2id password hashing with fixed parameters and a bounded number of parallel runs.

Each run uses 64 MiB, so at most four run at once. Others wait up to one second, and only a
limited number may wait at all; beyond that the caller is told to try again.

Administrator work (creating accounts, setting temporary passwords) may use at most two of the
four slots and only a few of the waiting places, so that it cannot shut out sign-in. Sign-in
and password change may use all four slots whenever they are free.
"""

import secrets
import threading
import time
from contextlib import contextmanager

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError

from app.errors import rate_limited

MEMORY_COST_KIB = 65536
TIME_COST = 3
PARALLELISM = 4
SALT_LENGTH = 16
HASH_LENGTH = 32

SLOTS = 4
SLOT_WAIT_SECONDS = 1.0
MAX_WAITING = 16  # everyone together
ADMIN_SLOTS = 2  # of SLOTS
ADMIN_MAX_WAITING = 4  # of MAX_WAITING

MIN_LENGTH = 12
MAX_LENGTH = 128


def policy_problem(password: str) -> str | None:
    """Why a new password is not acceptable, or None. No composition rules."""
    if not MIN_LENGTH <= len(password) <= MAX_LENGTH:
        return f"Must be {MIN_LENGTH} to {MAX_LENGTH} characters"
    try:
        password.encode("utf-8")
    except UnicodeEncodeError:
        return "Contains characters that cannot be stored"
    return None


class PasswordService:
    def __init__(
        self,
        *,
        slots: int = SLOTS,
        wait_seconds: float = SLOT_WAIT_SECONDS,
        max_waiting: int = MAX_WAITING,
        admin_slots: int = ADMIN_SLOTS,
        admin_max_waiting: int = ADMIN_MAX_WAITING,
    ) -> None:
        self._hasher = PasswordHasher(
            time_cost=TIME_COST,
            memory_cost=MEMORY_COST_KIB,
            parallelism=PARALLELISM,
            hash_len=HASH_LENGTH,
            salt_len=SALT_LENGTH,
            type=Type.ID,
        )
        self._slots = threading.BoundedSemaphore(slots)
        self._wait_seconds = wait_seconds
        self._max_waiting = max_waiting
        self._waiting = 0
        self._admin_slots = threading.BoundedSemaphore(admin_slots)
        self._admin_max_waiting = admin_max_waiting
        self._admin_waiting = 0
        self._lock = threading.Lock()
        # Checked for unknown emails, so they cost the same time as known ones.
        self._dummy_hash = self._hasher.hash(secrets.token_urlsafe(32))

    def _acquire(self, administrative: bool) -> None:
        """Take a slot (and, for administrator work, an administrator permit) or raise 429."""
        deadline = time.monotonic() + self._wait_seconds
        permit = administrative and self._admin_slots.acquire(blocking=False)
        slot = (permit or not administrative) and self._slots.acquire(blocking=False)
        if slot:
            return
        try:
            with self._lock:
                if self._waiting >= self._max_waiting or (
                    administrative and self._admin_waiting >= self._admin_max_waiting
                ):
                    raise rate_limited(1)
                self._waiting += 1
                self._admin_waiting += administrative
            try:
                remaining = lambda: max(0.0, deadline - time.monotonic())  # noqa: E731
                if administrative and not permit:
                    permit = self._admin_slots.acquire(timeout=remaining())
                if permit or not administrative:
                    slot = self._slots.acquire(timeout=remaining())
            finally:
                with self._lock:
                    self._waiting -= 1
                    self._admin_waiting -= administrative
            if not slot:
                raise rate_limited(1)
        finally:
            if permit and not slot:
                self._admin_slots.release()

    @contextmanager
    def _slot(self, administrative: bool = False):
        self._acquire(administrative)
        try:
            yield
        finally:
            self._slots.release()
            if administrative:
                self._admin_slots.release()

    def hash(self, password: str, *, administrative: bool = False) -> str:
        with self._slot(administrative):
            return self._hasher.hash(password)

    def verify(self, stored_hash: str | None, password: str) -> bool:
        """Check a password. With no stored hash, do the same work and answer False."""
        with self._slot():
            try:
                self._hasher.verify(stored_hash or self._dummy_hash, password)
            except (VerificationError, InvalidHashError):
                return False
        return stored_hash is not None

    def needs_rehash(self, stored_hash: str) -> bool:
        return self._hasher.check_needs_rehash(stored_hash)
