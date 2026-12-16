"""RunContext: everything a tool call needs (config, ledger, budget, providers, resilience state)."""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sector_analyst.config import Settings, load_settings
from sector_analyst.guardrails.budget import Budget
from sector_analyst.resilience.circuit_breaker import CircuitBreaker
from sector_analyst.resilience.rate_limit import TokenBucket
from sector_analyst.store.ledger import Ledger

MODES = ("live", "replay", "fault", "mock")


@dataclass
class RunContext:
    run_id: str
    ledger: Ledger
    budget: Budget
    mode: str = "mock"
    settings: Settings = field(default_factory=load_settings)
    eval_mode: bool = False
    use_cache: bool = True
    llm: Any = None  # LLM provider object (see tools/llm.py)
    search: dict[str, Any] = field(default_factory=dict)  # step name -> provider(query, max_results)
    transport: Any = None  # fetch transport: .get(url) -> RawResponse
    resolve: Callable[[str], list[str]] | None = None
    extract: Any = None  # tavily-extract style provider(url) -> text
    embedder: Any = None  # embedding provider(texts) -> vectors (see tools/embed.py)
    breakers: dict[str, CircuitBreaker] = field(default_factory=dict)
    limiters: dict[str, TokenBucket] = field(default_factory=dict)
    sleep: Callable[[float], None] = time.sleep
    rng: random.Random = field(default_factory=lambda: random.Random(load_settings().guardrails.scale["random_seed"]))
    corrections: Any = None
    extras: dict[str, Any] = field(default_factory=dict)

    def event(
        self,
        code: str,
        detail: str = "",
        *,
        company_id: str | None = None,
        stage: str | None = None,
        level: str = "info",
    ) -> None:
        self.ledger.event(self.run_id, code, detail, company_id=company_id, stage=stage, level=level)

    def breaker(self, name: str) -> CircuitBreaker:
        if name not in self.breakers:
            self.breakers[name] = CircuitBreaker(name)
        return self.breakers[name]
