"""Per-provider circuit breaker (closed -> open -> half-open), settings from fallbacks.json."""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any

from sector_analyst.config import load_settings


class CircuitBreaker:
    def __init__(self, name: str, clock: Any = time.monotonic, cfg: dict[str, Any] | None = None):
        c = cfg or load_settings().fallbacks.circuit_breaker
        self.name, self.clock = name, clock
        self.window = deque(maxlen=int(c["window_calls"]))
        self.min_calls = int(c["min_calls_before_evaluating"])
        self.open_rate = float(c["error_rate_open"])
        self.open_s = float(c["open_duration_s"])
        self.probes = int(c["half_open_probe_calls"])
        self.state = "closed"
        self.opened_at = 0.0
        self._probe_ok = 0
        self._lock = threading.Lock()

    def allow(self) -> bool:
        with self._lock:
            if self.state == "open" and self.clock() - self.opened_at >= self.open_s:
                self.state, self._probe_ok = "half_open", 0
            return self.state != "open"

    def record(self, success: bool) -> None:
        with self._lock:
            if self.state == "half_open":
                if not success:
                    self.state, self.opened_at = "open", self.clock()
                    return
                self._probe_ok += 1
                if self._probe_ok >= self.probes:
                    self.state = "closed"
                    self.window.clear()
                return
            self.window.append(success)
            if len(self.window) >= self.min_calls:
                err = self.window.count(False) / len(self.window)
                if err >= self.open_rate:
                    self.state, self.opened_at = "open", self.clock()
