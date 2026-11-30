"""Rate limits with a controllable clock, and client address selection."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from app.auth.client_ip import client_address, limit_key
from app.auth.rate_limit import MAX_KEYS, RateLimits, SlidingWindow
from app.errors import ApiError


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def refused(action) -> ApiError:
    with pytest.raises(ApiError) as caught:
        action()
    assert (caught.value.status, caught.value.code) == (429, "RATE_LIMITED")
    return caught.value


def test_default_limits():
    limits = RateLimits()

    assert (limits.login_ip.limit, limits.login_ip.window) == (10, 300)
    assert (limits.login_all.limit, limits.login_all.window) == (60, 60)
    assert (limits.password.limit, limits.password.window) == (5, 900)
    assert MAX_KEYS == 11_000


def test_window_slides_and_reports_retry_after():
    clock = Clock()
    window = SlidingWindow(3, 60, clock)
    for _ in range(3):
        window.acquire("a")
        clock.now += 10
    assert refused(lambda: window.acquire("a")).retry_after == 30
    clock.now += 29
    assert refused(lambda: window.acquire("a")).retry_after == 1
    clock.now += 1
    window.acquire("a")  # the first attempt has left the window


def test_refused_attempts_do_not_extend_the_block():
    clock = Clock()
    window = SlidingWindow(1, 60, clock)
    window.acquire("a")
    for _ in range(100):
        refused(lambda: window.acquire("a"))
    clock.now += 60
    window.acquire("a")


def test_keys_are_independent():
    window = SlidingWindow(1, 60, Clock())
    window.acquire("a")
    window.acquire("b")
    refused(lambda: window.acquire("a"))


def test_release_forgets_one_attempt():
    window = SlidingWindow(1, 60, Clock())
    stamp = window.acquire("a")
    window.release("a", stamp)
    window.acquire("a")


def test_key_cap_evicts_expired_first_then_least_recently_used():
    clock = Clock()
    window = SlidingWindow(1, 60, clock, max_keys=3)
    window.acquire("old")
    clock.now += 61
    window.acquire("b")
    window.acquire("c")
    window.acquire("d")  # "old" has expired and is dropped
    assert list(window._hits) == ["b", "c", "d"]
    window.acquire("e")  # nothing expired: the least recently used goes
    assert list(window._hits) == ["c", "d", "e"]
    assert len(window) == 3


def test_limit_holds_under_parallel_attempts():
    window = SlidingWindow(10, 60, Clock())

    def attempt(_):
        try:
            window.acquire("a")
            return True
        except ApiError:
            return False

    with ThreadPoolExecutor(20) as pool:
        assert sum(pool.map(attempt, range(200))) == 10


def test_blocked_address_does_not_use_the_global_allowance():
    limits = RateLimits(login_per_ip=2, login_global=3, clock=Clock())
    limits.login_attempt("a")
    limits.login_attempt("a")
    for _ in range(10):
        refused(lambda: limits.login_attempt("a"))
    limits.login_attempt("b")
    refused(lambda: limits.login_attempt("c"))  # global limit


TRUSTED = ["127.0.0.1", "10.0.0.0/8"]


@pytest.mark.parametrize(
    "peer,header,trusted,expected",
    [
        ("203.0.113.9", ["198.51.100.1"], [], "203.0.113.9"),  # ignored by default
        ("203.0.113.9", ["198.51.100.1"], TRUSTED, "203.0.113.9"),  # peer not trusted
        ("127.0.0.1", ["198.51.100.1"], TRUSTED, "198.51.100.1"),
        ("127.0.0.1", ["6.6.6.6, 198.51.100.1"], TRUSTED, "198.51.100.1"),  # spoof on the left
        ("127.0.0.1", ["198.51.100.1, 10.1.2.3"], TRUSTED, "198.51.100.1"),  # skip trusted hop
        ("127.0.0.1", ["6.6.6.6", "198.51.100.1"], TRUSTED, "198.51.100.1"),  # two headers
        ("127.0.0.1", ["garbage"], TRUSTED, "127.0.0.1"),
        ("127.0.0.1", ["198.51.100.1, nonsense"], TRUSTED, "127.0.0.1"),
        ("127.0.0.1", ["198.51.100.1:4000"], TRUSTED, "127.0.0.1"),
        ("127.0.0.1", ["10.0.0.1"], TRUSTED, "127.0.0.1"),  # only trusted addresses
        ("127.0.0.1", [""], TRUSTED, "127.0.0.1"),
        ("127.0.0.1", [], TRUSTED, "127.0.0.1"),
        ("::ffff:127.0.0.1", ["2001:db8::1"], TRUSTED, "2001:db8::1"),
        ("testclient", ["198.51.100.1"], TRUSTED, "testclient"),
    ],
)
def test_client_address(peer, header, trusted, expected):
    assert client_address(peer, header, trusted) == expected


def test_ipv6_is_grouped_by_64_and_mapped_ipv4_is_ipv4():
    assert limit_key("2001:db8:1:2::1") == limit_key("2001:db8:1:2:ffff::9") == "2001:db8:1:2::/64"
    assert limit_key("2001:db8:1:3::1") != limit_key("2001:db8:1:2::1")
    assert limit_key("::ffff:198.51.100.1") == limit_key("198.51.100.1") == "198.51.100.1"
    assert limit_key("fe80::1%12") == "fe80::/64"
