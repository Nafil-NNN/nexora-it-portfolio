"""In-memory rate limits for a single API process. A restart clears them.

Sliding window: at most `limit` accepted attempts in the last `window` seconds.
A refused attempt is not recorded, so waiting the Retry-After time is enough.
Ticket creation has two such windows over one record per employee.
"""

import math
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Hashable

from app.errors import ApiError, rate_limited

AUTH_KEYS = 10_000  # sign-in and password stores together
TICKET_KEYS = 1_000  # one per employee who created a ticket in the last day
MAX_KEYS = AUTH_KEYS + TICKET_KEYS  # for all stores together
PASSWORD_KEYS = 999
IP_KEYS = AUTH_KEYS - PASSWORD_KEYS - 1

LOGIN_PER_IP = (10, 5 * 60)
LOGIN_GLOBAL = (60, 60)
PASSWORD_CHANGE = (5, 15 * 60)
TICKETS_SHORT = (10, 10 * 60)
TICKETS_DAILY = (50, 24 * 60 * 60)

Clock = Callable[[], float]


class SlidingWindow:
    def __init__(self, limit: int, window: float, clock: Clock, max_keys: int = MAX_KEYS) -> None:
        self.limit = limit
        self.window = window
        self._clock = clock
        self._max_keys = max_keys
        self._hits: OrderedDict[Hashable, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._hits)

    def _make_room(self, now: float) -> None:
        if len(self._hits) < self._max_keys:
            return
        expired = [k for k, hits in self._hits.items() if not hits or hits[-1] <= now - self.window]
        for key in expired:
            del self._hits[key]
        while len(self._hits) >= self._max_keys:
            self._hits.popitem(last=False)  # least recently used

    def acquire(self, key: Hashable) -> float:
        """Record an attempt and return its time stamp, or raise 429."""
        with self._lock:
            now = self._clock()
            hits = self._hits.get(key)
            if hits is None:
                self._make_room(now)
                hits = self._hits[key] = deque()
            self._hits.move_to_end(key)
            while hits and hits[0] <= now - self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                raise rate_limited(max(1, math.ceil(hits[0] + self.window - now)))
            hits.append(now)
            return now

    def release(self, key: Hashable, stamp: float) -> None:
        """Forget one recorded attempt, for example a password that turned out to be right."""
        with self._lock:
            hits = self._hits.get(key)
            if hits and stamp in hits:
                hits.remove(stamp)


class LayeredWindow:
    """Several (limit, window) rules over one record of accepted attempts for each key.

    All rules are checked and the attempt recorded under one lock, so parallel requests cannot
    pass a limit. Memory is bounded: `max_keys` keys, each at most the largest limit of stamps.
    """

    def __init__(
        self, rules: tuple[tuple[int, float], ...], clock: Clock, *, max_keys: int
    ) -> None:
        self.rules = rules
        self._longest = max(window for _, window in rules)
        self._clock = clock
        self._max_keys = max_keys
        self._hits: OrderedDict[Hashable, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._hits)

    def _make_room(self, now: float) -> None:
        if len(self._hits) < self._max_keys:
            return
        expired = [k for k, hits in self._hits.items() if hits[-1] <= now - self._longest]
        for key in expired:
            del self._hits[key]
        while len(self._hits) >= self._max_keys:
            self._hits.popitem(last=False)  # least recently used

    def acquire(self, key: Hashable) -> float:
        """Record an attempt and return its time stamp, or raise 429."""
        with self._lock:
            now = self._clock()
            hits = self._hits.get(key)
            if hits is not None:
                self._hits.move_to_end(key)
                while hits and hits[0] <= now - self._longest:
                    hits.popleft()
                # A rule is full while its limit-th newest attempt is inside its window.
                waits = [
                    hits[-limit] + window - now
                    for limit, window in self.rules
                    if len(hits) >= limit and hits[-limit] > now - window
                ]
                if waits:
                    raise rate_limited(max(1, math.ceil(max(waits))))
            else:
                self._make_room(now)
                hits = self._hits[key] = deque()
            hits.append(now)
            return now

    def release(self, key: Hashable, stamp: float) -> None:
        """Forget one recorded attempt: nothing was created after all."""
        with self._lock:
            hits = self._hits.get(key)
            if hits and stamp in hits:
                hits.remove(stamp)
                if not hits:
                    del self._hits[key]


class RateLimits:
    def __init__(
        self,
        *,
        login_per_ip: int | None = None,
        login_global: int | None = None,
        password_change: int | None = None,
        tickets_short: int | None = None,
        tickets_daily: int | None = None,
        clock: Clock = time.monotonic,
    ) -> None:
        self.login_ip = SlidingWindow(
            login_per_ip or LOGIN_PER_IP[0], LOGIN_PER_IP[1], clock, max_keys=IP_KEYS)
        self.login_all = SlidingWindow(
            login_global or LOGIN_GLOBAL[0], LOGIN_GLOBAL[1], clock, max_keys=1)
        self.password = SlidingWindow(
            password_change or PASSWORD_CHANGE[0], PASSWORD_CHANGE[1], clock, max_keys=PASSWORD_KEYS)
        self.tickets = LayeredWindow(
            ((tickets_short or TICKETS_SHORT[0], TICKETS_SHORT[1]),
             (tickets_daily or TICKETS_DAILY[0], TICKETS_DAILY[1])),
            clock, max_keys=TICKET_KEYS)

    def login_attempt(self, client_key: str) -> None:
        # Per address first: a blocked address then stops using up the shared allowance.
        stamp = self.login_ip.acquire(client_key)
        try:
            self.login_all.acquire("all")
        except ApiError:
            # Refused by the shared limit: do not also use up this address's allowance.
            self.login_ip.release(client_key, stamp)
            raise
