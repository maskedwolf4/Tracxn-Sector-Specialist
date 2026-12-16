"""Token-bucket rate limiter per provider (requests/min, tokens/min)."""

from __future__ import annotations

import threading
import time
from typing import Any


class TokenBucket:
    def __init__(self, per_minute: float, clock: Any = time.monotonic, sleep: Any = time.sleep):
        self.rate = per_minute / 60.0
        self.capacity = max(1.0, per_minute)
        self.tokens = self.capacity
        self.clock, self.sleep = clock, sleep
        self.updated = clock()
        self._lock = threading.Lock()

    def acquire(self, n: float = 1.0) -> float:
        """Block until n tokens are available; returns seconds waited."""
        n = min(n, self.capacity)
        waited = 0.0
        while True:
            with self._lock:
                now = self.clock()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                if self.tokens >= n:
                    self.tokens -= n
                    return waited
                need = (n - self.tokens) / self.rate
            self.sleep(need)
            waited += need
