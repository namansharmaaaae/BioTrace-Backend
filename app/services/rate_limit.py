"""Small in-memory sliding-window rate limiter.

Fine for a single backend instance, which is this project's scale. With several
instances each would count separately; move this to a shared store then.
"""
import math
import time
from collections import deque
from threading import Lock

from fastapi import HTTPException, status

_PRUNE_ABOVE_KEYS = 1000  # drop idle keys once this many are tracked


class RateLimiter:
    def __init__(self, limit: int, window_seconds: int, message: str):
        self.limit = limit
        self.window = window_seconds
        self.message = message
        self._events: dict = {}
        self._lock = Lock()  # endpoints run in several threads

    def _recent(self, key, now: float) -> deque:
        events = self._events.get(key, deque())
        while events and events[0] <= now - self.window:
            events.popleft()
        return events

    def _raise_if_full(self, events: deque, now: float) -> None:
        if len(events) >= self.limit:
            wait = self.window if not events else events[0] + self.window - now
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS, self.message,
                headers={"Retry-After": str(max(1, math.ceil(wait)))},
            )

    def _store(self, key, events: deque, now: float) -> None:
        events.append(now)
        self._events[key] = events
        if len(self._events) > _PRUNE_ABOVE_KEYS:
            cutoff = now - self.window
            self._events = {k: v for k, v in self._events.items() if v and v[-1] > cutoff}

    def check(self, key) -> None:
        """Raise 429 if the key has used up its limit. Counts nothing."""
        now = time.monotonic()
        with self._lock:
            self._raise_if_full(self._recent(key, now), now)

    def record(self, key) -> None:
        """Count one event without checking (e.g. a failed login)."""
        now = time.monotonic()
        with self._lock:
            self._store(key, self._recent(key, now), now)

    def hit(self, key) -> None:
        """Check and count in one atomic step (e.g. one upload)."""
        now = time.monotonic()
        with self._lock:
            events = self._recent(key, now)
            self._raise_if_full(events, now)
            self._store(key, events, now)

    def clear(self, key) -> None:
        with self._lock:
            self._events.pop(key, None)
