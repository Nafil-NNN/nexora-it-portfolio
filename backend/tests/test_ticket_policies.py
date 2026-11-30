"""The ticket creation limit and the text rules, without a database."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import ValidationError

from app.auth.rate_limit import TICKET_KEYS, RateLimits
from app.errors import ApiError
from app.tickets.router import CreateTicketRequest, StatusRequest

MINUTE, DAY = 60, 24 * 60 * 60


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def quota():
    clock = Clock()
    return RateLimits(clock=clock).tickets, clock


def retry_after(quota, key="a") -> int:
    with pytest.raises(ApiError) as caught:
        quota.acquire(key)
    assert (caught.value.status, caught.value.code) == (429, "RATE_LIMITED")
    return caught.value.retry_after


def test_the_default_limits(quota):
    assert quota[0].rules == ((10, 10 * MINUTE), (50, DAY))


def test_ten_in_ten_minutes_with_exact_boundaries(quota):
    window, clock = quota
    for _ in range(10):
        window.acquire("a")
        clock.now += 1  # accepted at 0..9 s

    assert retry_after(window) == 590  # the first one leaves at 600 s
    clock.now = 1000 + 599.5
    assert retry_after(window) == 1
    clock.now = 1000 + 600
    window.acquire("a")
    assert retry_after(window) == 1  # the second one leaves at 601 s


def test_fifty_in_24_hours_even_when_spread_out(quota):
    window, clock = quota
    for _ in range(5):
        for _ in range(10):
            window.acquire("a")
        clock.now += 10 * MINUTE

    assert retry_after(window) == DAY - 50 * MINUTE
    clock.now = 1000 + DAY - 1
    assert retry_after(window) == 1
    clock.now = 1000 + DAY
    for _ in range(10):  # the first ten have left the day
        window.acquire("a")
    assert retry_after(window) == 10 * MINUTE  # the longer of the two waits


def test_the_longer_wait_is_reported_when_both_limits_are_full(quota):
    window, clock = quota
    for _ in range(5):
        for _ in range(10):
            window.acquire("a")
        clock.now += 10 * MINUTE
    clock.now -= 10 * MINUTE  # back to the moment of the last ten

    assert retry_after(window) == DAY - 40 * MINUTE


def test_refused_attempts_are_not_counted(quota):
    window, clock = quota
    for _ in range(10):
        window.acquire("a")
    for _ in range(500):
        retry_after(window)
    clock.now += 10 * MINUTE

    for _ in range(10):
        window.acquire("a")
    assert len(window._hits["a"]) == 20


def test_employees_are_counted_separately(quota):
    window, _ = quota
    for _ in range(10):
        window.acquire(1)

    retry_after(window, 1)
    window.acquire(2)


def test_a_released_attempt_is_not_counted_and_leaves_no_empty_key(quota):
    window, _ = quota
    stamps = [window.acquire("a") for _ in range(10)]
    window.release("a", stamps[-1])
    window.acquire("a")
    retry_after(window)

    other = window.acquire("b")
    window.release("b", other)
    window.release("b", other)  # twice is harmless
    assert "b" not in window._hits


def test_parallel_attempts_cannot_pass_the_limit(quota):
    window, _ = quota

    def attempt(_):
        try:
            window.acquire("a")
            return True
        except ApiError:
            return False

    with ThreadPoolExecutor(32) as pool:
        assert sum(pool.map(attempt, range(500))) == 10


def test_memory_is_bounded(quota):
    window, clock = quota
    for key in range(TICKET_KEYS + 300):
        window.acquire(key)
    assert len(window) == TICKET_KEYS
    assert 0 not in window._hits and TICKET_KEYS + 299 in window._hits  # least recently used goes

    for _ in range(100):  # one busy employee never holds more than the daily limit
        for _ in range(10):
            try:
                window.acquire("busy")
            except ApiError:
                pass
        clock.now += 10 * MINUTE
    assert len(window._hits["busy"]) <= 50


def test_expired_keys_are_dropped_before_live_ones():
    clock = Clock()
    window = RateLimits(clock=clock).tickets
    window.acquire("old")
    clock.now += DAY
    for key in range(TICKET_KEYS - 1):
        window.acquire(key)
    window.acquire("new")

    assert "old" not in window._hits and 0 in window._hits


def test_ticket_creation_does_not_use_the_sign_in_stores(quota):
    limits = RateLimits()
    for _ in range(10):
        limits.tickets.acquire(1)

    assert (len(limits.login_ip), len(limits.login_all), len(limits.password)) == (0, 0, 0)


# Text rules.

GOOD = {"title": "Laptop cannot join Wi-Fi", "description": "Demo: fails after restart.", "priority": "low"}


def text_of(codepoint: int, times: int) -> str:
    return chr(codepoint) * times


# Characters with no letter, number, punctuation or symbol in them (and that trimming keeps).
INVISIBLE = {
    "zero-width space": text_of(0x200B, 20),
    "zero-width joiner": text_of(0x200D, 20),
    "word joiner": text_of(0x2060, 20),
    "byte order mark": text_of(0xFEFF, 20),
    "left-to-right marks": text_of(0x200E, 20),
    "combining marks only": text_of(0x0301, 20),
    "variation selectors": text_of(0xFE0F, 20),
    "spaces around zero-width": chr(0x200B) + " " * 20 + chr(0x200B),
    "unassigned": text_of(0xFFFF, 20),
    "private use": text_of(0xE000, 20),
}
VISIBLE_TEXT = {
    "Malay": "Komputer riba tidak boleh sambung",
    "Chinese": "笔记本电脑无法连接无线网络请帮忙处理",
    "Arabic": "الحاسوب لا يتصل بالشبكة",
    "Tamil": "மடிக்கணினி இணைக்கவில்லை",
    "Thai": "โน้ตบุ๊กต่อไวไฟไม่ได้เลย",
    "emoji": "💻🔥📶❌🙏💻🔥📶❌🙏",
    "joined emoji": ("👩" + chr(0x200D) + "💻") * 5,
    "digits": "1234567890",
    "punctuation": "!?!?!?!?!?",
    "symbols": "+=<>$+=<>$",
}


@pytest.mark.parametrize("value", INVISIBLE.values(), ids=INVISIBLE.keys())
@pytest.mark.parametrize("field", ["title", "description", "note"])
def test_text_with_nothing_visible_is_refused(field, value):
    with pytest.raises(ValidationError):
        if field == "note":
            StatusRequest.model_validate({"status": "resolved", "version": 2, "note": value})
        else:
            CreateTicketRequest.model_validate(GOOD | {field: value})


@pytest.mark.parametrize("value", VISIBLE_TEXT.values(), ids=VISIBLE_TEXT.keys())
def test_text_in_any_language_or_in_emoji_is_kept_unchanged(value):
    created = CreateTicketRequest.model_validate(GOOD | {"title": value, "description": value})
    noted = StatusRequest.model_validate({"status": "resolved", "version": 2, "note": value})

    assert (created.title, created.description, noted.note) == (value, value, value)


def test_one_visible_character_among_invisible_ones_is_enough():
    value = text_of(0x200B, 10) + "a"

    assert CreateTicketRequest.model_validate(GOOD | {"title": value}).title == value


# Left-to-right and right-to-left override, and the four isolate characters.
OVERRIDES_AND_ISOLATES = [0x202D, 0x202E, 0x2066, 0x2067, 0x2068, 0x2069]


@pytest.mark.parametrize("codepoint", OVERRIDES_AND_ISOLATES, ids=lambda c: f"U+{c:04X}")
def test_titles_refuse_bidirectional_overrides_and_isolates(codepoint):
    value = "Invoice " + chr(codepoint) + "gpj.exe"

    with pytest.raises(ValidationError):
        CreateTicketRequest.model_validate(GOOD | {"title": value})
    # The rule covers titles; descriptions and notes keep them.
    assert CreateTicketRequest.model_validate(GOOD | {"description": value}).description == value
    assert StatusRequest.model_validate({"status": "resolved", "version": 2, "note": value}).note == value


@pytest.mark.parametrize("codepoint", [0x200E, 0x200F, 0x061C, 0x202A, 0x202B, 0x202C],
                         ids=lambda c: f"U+{c:04X}")
def test_titles_keep_direction_marks_and_embeddings(codepoint):
    value = "Printer " + chr(codepoint) + " offline"

    assert CreateTicketRequest.model_validate(GOOD | {"title": value}).title == value
