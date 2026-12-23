"""Per-API-key sliding-window rate limiter with priority.

- ``high`` priority: customer-facing chat actions and their verification reads.
- ``low`` priority: background polling and ingestion.
High-priority waiters are served first; low-priority callers yield while any
high-priority caller is waiting. A 429 sets a shared cooldown for that key.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections import deque
from collections.abc import Callable

HIGH = "high"
LOW = "low"


class PriorityRateLimiter:
    def __init__(
        self,
        limit_per_minute: int = 28,
        window_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.limit = max(1, limit_per_minute)
        self.window = window_seconds
        self._clock = clock
        self._stamps: deque[float] = deque()
        self._cond: asyncio.Condition | None = None
        self._cond_loop: asyncio.AbstractEventLoop | None = None
        self._high_waiting = 0
        self._cooldown_until = 0.0
        self._total_acquired = 0

    def _get_cond(self) -> asyncio.Condition:
        loop = asyncio.get_running_loop()
        if self._cond is None or self._cond_loop is not loop:
            self._cond = asyncio.Condition()
            self._cond_loop = loop
        return self._cond

    async def acquire(self, priority: str = HIGH) -> None:
        is_high = priority == HIGH
        cond = self._get_cond()
        async with cond:
            if is_high:
                self._high_waiting += 1
            try:
                while True:
                    now = self._clock()
                    while self._stamps and self._stamps[0] <= now - self.window:
                        self._stamps.popleft()
                    if (
                        now >= self._cooldown_until
                        and len(self._stamps) < self.limit
                        and (is_high or self._high_waiting == 0)
                    ):
                        self._stamps.append(now)
                        self._total_acquired += 1
                        return
                    waits: list[float] = []
                    if now < self._cooldown_until:
                        waits.append(self._cooldown_until - now)
                    if len(self._stamps) >= self.limit:
                        waits.append(self._stamps[0] + self.window - now)
                    wait = min(waits) if waits else 0.02
                    try:
                        async with asyncio.timeout(max(0.005, min(wait, self.window))):
                            await cond.wait()
                    except TimeoutError:
                        pass
            finally:
                if is_high:
                    self._high_waiting -= 1
                    cond.notify_all()

    async def set_cooldown(self, seconds: float) -> None:
        cond = self._get_cond()
        async with cond:
            until = self._clock() + max(0.0, seconds)
            if until > self._cooldown_until:
                self._cooldown_until = until
            cond.notify_all()

    @property
    def acquired_count(self) -> int:
        return self._total_acquired

    @property
    def cooldown_remaining(self) -> float:
        return max(0.0, self._cooldown_until - self._clock())


# --- Registry: one limiter per API key -------------------------------------

_limiters: dict[str, PriorityRateLimiter] = {}
_limit_config: tuple[int, float] | None = None


def limiter_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]


def get_limiter(api_key: str, limit_per_minute: int = 28, window_seconds: float = 60.0) -> PriorityRateLimiter:
    """Return the shared limiter for an API key. One limiter per key per process."""
    global _limit_config
    config = (limit_per_minute, window_seconds)
    if _limit_config is not None and _limit_config != config:
        _limiters.clear()
    _limit_config = config
    key = limiter_key(api_key)
    limiter = _limiters.get(key)
    if limiter is None:
        limiter = PriorityRateLimiter(limit_per_minute=limit_per_minute, window_seconds=window_seconds)
        _limiters[key] = limiter
    return limiter


def reset_limiters() -> None:
    global _limit_config
    _limiters.clear()
    _limit_config = None
