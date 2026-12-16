"""Generic fallback-chain runner driven by config/fallbacks.json.

try step -> retry listed error classes with backoff -> next step -> record degraded + reason code.
Steps are callables supplied by the tool layer; a missing callable means the step is skipped.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sector_analyst.config import load_settings
from sector_analyst.resilience.circuit_breaker import CircuitBreaker
from sector_analyst.resilience.retry import ProviderError, retry_call


@dataclass
class ChainResult:
    value: Any = None
    step: str | None = None
    ok: bool = False
    degraded: bool = False
    reason_codes: list[str] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)  # (step, error_class)
    status: str | None = None  # e.g. "failed" when the chain ends in a terminal step
    step_cfg: dict[str, Any] = field(default_factory=dict)


def run_chain(
    chain: str,
    steps: dict[str, Callable[[], Any]],
    *,
    breakers: dict[str, CircuitBreaker] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    rng: random.Random | None = None,
    cfg: list[dict[str, Any]] | None = None,
    on_event: Callable[[str, str], None] | None = None,
    breaker_errors: set[str] | None = None,
) -> ChainResult:
    spec = cfg if cfg is not None else load_settings().fallbacks.chains[chain]
    health = breaker_errors or {"timeout", "http_429", "http_5xx", "connection_error"}  # provider-health errors
    res = ChainResult()
    for step in spec:
        name = step["name"]
        fn = steps.get(name)
        if fn is None:
            if step.get("status"):  # terminal step such as "fail"
                res.status = step["status"]
                res.reason_codes.append(step.get("reason_code", "PROVIDER_FAILURE"))
                res.step = name
                return res
            continue
        br = (breakers or {}).get(name)
        if br is not None and not br.allow():
            res.errors.append((name, "circuit_open"))
            if on_event:
                on_event("circuit_open", name)
            continue
        policy = step.get("retry") or ({"max_attempts": step["max_attempts"]} if "max_attempts" in step else None)

        def _on_retry(attempt: int, e: ProviderError, _n: str = name, _br: CircuitBreaker | None = br) -> None:
            res.errors.append((_n, e.error_class))
            if _br is not None and e.error_class in health:
                _br.record(False)

        try:
            value = retry_call(fn, policy, step.get("retry_on", []), sleep=sleep, rng=rng, on_retry=_on_retry)
        except ProviderError as e:
            res.errors.append((name, e.error_class))
            if br is not None and e.error_class in health:
                br.record(False)
            if on_event:
                on_event("step_failed", f"{chain}.{name}: {e.error_class}")
            continue
        if br is not None:
            br.record(True)
        res.value, res.step, res.ok, res.step_cfg = value, name, True, step
        if step.get("status"):
            res.status = step["status"]
        if step.get("degraded"):
            res.degraded = True
        if step.get("reason_code") and (step.get("degraded") or step.get("status")):
            res.reason_codes.append(step["reason_code"])
        if res.degraded and on_event:
            on_event(step.get("reason_code", "DEGRADED_FALLBACK"), f"{chain}.{name}")
        return res
    res.status = res.status or "failed"
    if "PROVIDER_FAILURE" not in res.reason_codes:
        res.reason_codes.append("PROVIDER_FAILURE")
    return res
