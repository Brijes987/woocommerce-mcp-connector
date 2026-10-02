"""Async token-bucket rate limiter with an injectable clock and sleep."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

from .errors import ESCALATE, ConnectorError, ErrorCode


class TokenBucket:
    def __init__(
        self,
        rate: float,
        *,
        capacity: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if rate <= 0:
            raise ValueError("rate must be > 0")
        self.rate = rate
        # A bucket smaller than one token could never be satisfied (e.g. rate=0.5).
        self.capacity = capacity if capacity is not None else max(1.0, rate)
        self._clock = clock
        self._sleep = sleep
        self._tokens = self.capacity
        self._last = clock()
        self._lock = asyncio.Lock()

    def _refill(self) -> None:
        now = self._clock()
        self._tokens = min(self.capacity, self._tokens + (now - self._last) * self.rate)
        self._last = now

    async def acquire(self, max_wait: float | None = None) -> None:
        """Take one token, waiting if needed. Raises TIMEOUT if the wait would exceed max_wait."""
        async with self._lock:
            self._refill()
            if self._tokens >= 1:
                self._tokens -= 1
                return
            wait = (1 - self._tokens) / self.rate
            if max_wait is not None and wait > max_wait:
                raise ConnectorError(
                    ErrorCode.TIMEOUT,
                    "The connector's local rate limit would exceed the time budget for this call.",
                    guidance=ESCALATE,
                )
            await self._sleep(wait)
            # Refill AFTER sleeping so the slept time is credited exactly once.
            self._refill()
            self._tokens = max(0.0, self._tokens - 1)
