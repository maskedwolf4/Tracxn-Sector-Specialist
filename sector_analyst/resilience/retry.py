"""Provider error taxonomy and retry with exponential backoff + jitter."""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from typing import Any, TypeVar

T = TypeVar("T")


class ProviderError(Exception):
    """A provider failure classified into one of fallbacks.json `error_classes`."""

    def __init__(self, error_class: str, detail: str = ""):
        super().__init__(f"{error_class}: {detail}")
        self.error_class = error_class


def backoff_delays(policy: dict[str, Any], rng: random.Random) -> list[float]:
    delays = list(policy.get("backoff_s", []))
    if policy.get("jitter"):
        delays = [d * (0.5 + rng.random()) for d in delays]
    return delays


def retry_call(fn: Callable[[], T], policy: dict[str, Any] | None, retry_on: list[str],
               sleep: Callable[[float], None] = time.sleep, rng: random.Random | None = None,
               on_retry: Callable[[int, ProviderError], None] | None = None) -> T:
    """Call fn; on ProviderError in retry_on, back off and retry up to policy.max_attempts."""
    policy = policy or {}
    attempts = int(policy.get("max_attempts", 1))
    delays = backoff_delays(policy, rng or random.Random(0))
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except ProviderError as e:
            if e.error_class not in retry_on or attempt == attempts:
                raise
            if on_retry:
                on_retry(attempt, e)
            sleep(delays[min(attempt - 1, len(delays) - 1)] if delays else 0)
    raise AssertionError("unreachable")
