"""Small bounded LRU cache with per-entry TTL. Errors are never cached."""

from __future__ import annotations

import copy
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any


class BoundedLRUCache:
    def __init__(
        self, max_entries: int = 500, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.max_entries = max_entries
        self._clock = clock
        self._data: OrderedDict[str, tuple[Any, float]] = OrderedDict()

    def get(self, key: str) -> Any | None:
        item = self._data.get(key)
        if item is None:
            return None
        value, expires_at = item
        if self._clock() >= expires_at:
            del self._data[key]
            return None
        self._data.move_to_end(key)
        return copy.deepcopy(value)

    def set(self, key: str, value: Any, ttl: float) -> None:
        if isinstance(value, dict) and "error" in value:
            return  # never cache errors
        if ttl <= 0:
            return
        self._data[key] = (copy.deepcopy(value), self._clock() + ttl)
        self._data.move_to_end(key)
        while len(self._data) > self.max_entries:
            self._data.popitem(last=False)

    def clear(self) -> None:
        self._data.clear()

    def __len__(self) -> int:
        return len(self._data)
