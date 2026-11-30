"""Argon2id parameters and the bounded hashing slots. Synthetic values only."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from argon2 import PasswordHasher

from app.auth import passwords
from app.auth.passwords import PasswordService, policy_problem
from app.errors import ApiError

GOOD = "synthetic-password-1"


@pytest.fixture(scope="module")
def service():
    return PasswordService()


def test_documented_parameters_are_used(service):
    hashed = service.hash(GOOD)
    _, kind, version, parameters, salt, digest = hashed.split("$")

    assert (kind, version, parameters) == ("argon2id", "v=19", "m=65536,t=3,p=4")
    assert len(salt) == 22 and len(digest) == 43  # 16 and 32 bytes in base64
    assert not service.needs_rehash(hashed)


def test_verify_accepts_only_the_right_password(service):
    hashed = service.hash(GOOD)

    assert service.verify(hashed, GOOD)
    assert not service.verify(hashed, GOOD + "x")
    assert not service.verify("not-a-hash", GOOD)


def test_unknown_account_does_the_same_work_and_fails(service, monkeypatch):
    checked, real = [], service._hasher

    class Recording:
        def verify(self, stored, password):
            checked.append(stored)
            return real.verify(stored, password)

    monkeypatch.setattr(service, "_hasher", Recording())

    assert not service.verify(None, GOOD)
    assert checked == [service._dummy_hash]
    assert checked[0].split("$")[3] == "m=65536,t=3,p=4"


def test_older_parameters_need_rehash(service):
    old = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash(GOOD)

    assert service.needs_rehash(old)
    assert service.verify(old, GOOD)


@pytest.mark.parametrize(
    "password,acceptable",
    [("a" * 11, False), ("a" * 12, True), ("a" * 128, True), ("a" * 129, False),
     ("            ", True), ("pässwörd-pässwörd", True), ("\ud800" * 12, False)],
)
def test_password_policy_has_length_rules_only(password, acceptable):
    assert (policy_problem(password) is None) is acceptable


def test_documented_limits():
    assert (passwords.SLOTS, passwords.SLOT_WAIT_SECONDS) == (4, 1.0)


class Gate:
    """Stands in for the hasher so that tests control how long a hash takes."""

    def __init__(self):
        self.release = threading.Event()
        self.running = 0
        self.most = 0
        self.lock = threading.Lock()

    def hash(self, _password):
        with self.lock:
            self.running += 1
            self.most = max(self.most, self.running)
        self.release.wait(5)
        with self.lock:
            self.running -= 1
        return "done"


def blocked_service(**limits):
    service, gate = PasswordService(**limits), Gate()
    service._hasher = gate
    return service, gate


def wait_for(condition):
    for _ in range(500):
        if condition():
            return
        threading.Event().wait(0.01)
    raise AssertionError("condition never became true")


def test_at_most_four_run_at_once():
    service, gate = blocked_service()
    with ThreadPoolExecutor(12) as pool:
        futures = [pool.submit(service.hash, GOOD) for _ in range(12)]
        wait_for(lambda: gate.running == 4 and service._waiting == 8)
        gate.release.set()
        assert [f.result(timeout=5) for f in futures] == ["done"] * 12
    assert gate.most == 4


def test_waiting_longer_than_the_limit_is_429():
    service, gate = blocked_service(slots=1, wait_seconds=0.05)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(service.hash, GOOD)
        wait_for(lambda: gate.running == 1)
        with pytest.raises(ApiError) as caught:
            service.hash(GOOD)
        gate.release.set()
        first.result(timeout=5)
    assert (caught.value.status, caught.value.code, caught.value.retry_after) == (429, "RATE_LIMITED", 1)
    assert service._waiting == 0


def test_the_waiting_queue_is_bounded():
    service, gate = blocked_service(slots=1, wait_seconds=5, max_waiting=2)
    with ThreadPoolExecutor(3) as pool:
        futures = [pool.submit(service.hash, GOOD) for _ in range(3)]
        wait_for(lambda: gate.running == 1 and service._waiting == 2)
        with pytest.raises(ApiError):
            service.hash(GOOD)  # refused at once, not queued
        gate.release.set()
        assert [f.result(timeout=5) for f in futures] == ["done"] * 3


def test_a_slot_is_released_after_an_error():
    service = PasswordService(slots=1, wait_seconds=0.05)

    class Broken:
        def hash(self, _password):
            raise RuntimeError("synthetic failure")

    real, service._hasher = service._hasher, Broken()
    for _ in range(3):
        with pytest.raises(RuntimeError):
            service.hash(GOOD)
    service._hasher = real
    assert service.hash(GOOD).startswith("$argon2id$")


# Administrator work: at most two of the four slots, with its own small share of the queue.


def test_documented_administrator_limits():
    assert (passwords.ADMIN_SLOTS, passwords.ADMIN_MAX_WAITING, passwords.MAX_WAITING) == (2, 4, 16)


def admin_hash(service):
    return service.hash(GOOD, administrative=True)


def test_at_most_two_administrator_hashes_run_and_four_wait():
    service, gate = blocked_service(wait_seconds=5)
    with ThreadPoolExecutor(6) as pool:
        futures = [pool.submit(admin_hash, service) for _ in range(6)]
        wait_for(lambda: gate.running == 2 and service._admin_waiting == 4)
        with pytest.raises(ApiError) as caught:
            admin_hash(service)  # the administrator queue is full: refused at once
        gate.release.set()
        assert [f.result(timeout=5) for f in futures] == ["done"] * 6
    assert caught.value.status == 429
    assert gate.most == 2 and (service._waiting, service._admin_waiting) == (0, 0)


def test_sign_in_uses_the_other_slots_while_administrator_work_is_saturated():
    service, gate = blocked_service(wait_seconds=5)
    with ThreadPoolExecutor(20) as pool:
        admins = [pool.submit(admin_hash, service) for _ in range(6)]
        wait_for(lambda: gate.running == 2 and service._admin_waiting == 4)
        auth = [pool.submit(service.hash, GOOD) for _ in range(2)]
        wait_for(lambda: gate.running == 4)  # two slots were left for sign-in
        queued = [pool.submit(service.hash, GOOD) for _ in range(12)]
        wait_for(lambda: service._waiting == 16)  # twelve places remained for sign-in
        with pytest.raises(ApiError):
            service.hash(GOOD)
        gate.release.set()
        assert all(f.result(timeout=10) == "done" for f in admins + auth + queued)
    assert gate.most == 4


def test_sign_in_can_use_all_four_slots_when_there_is_no_administrator_work():
    service, gate = blocked_service()
    with ThreadPoolExecutor(4) as pool:
        futures = [pool.submit(service.hash, GOOD) for _ in range(4)]
        wait_for(lambda: gate.running == 4)
        gate.release.set()
        assert [f.result(timeout=5) for f in futures] == ["done"] * 4


@pytest.mark.parametrize("slots,admin_slots", [(1, 2), (4, 1)], ids=["no-free-slot", "no-admin-permit"])
def test_an_administrator_wait_that_times_out_keeps_nothing(slots, admin_slots):
    service, gate = blocked_service(slots=slots, admin_slots=admin_slots, wait_seconds=0.05)
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(admin_hash if slots == 4 else service.hash, *([service] if slots == 4 else [GOOD]))
        wait_for(lambda: gate.running == 1)
        for _ in range(5):
            with pytest.raises(ApiError) as caught:
                admin_hash(service)
            assert caught.value.status == 429
        gate.release.set()
        first.result(timeout=5)
    assert (service._waiting, service._admin_waiting) == (0, 0)
    assert admin_hash(service) == "done"  # every permit and slot came back


def test_administrator_slot_and_permit_are_released_after_an_error():
    service = PasswordService(slots=1, admin_slots=1, wait_seconds=0.05)

    class Broken:
        def hash(self, _password):
            raise RuntimeError("synthetic failure")

    real, service._hasher = service._hasher, Broken()
    for _ in range(3):
        with pytest.raises(RuntimeError):
            admin_hash(service)
    service._hasher = real
    assert admin_hash(service).startswith("$argon2id$")
    assert service.hash(GOOD).startswith("$argon2id$")
