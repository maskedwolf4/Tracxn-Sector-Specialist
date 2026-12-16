"""L5 budgets: hard per-run and per-company caps on cost, calls, searches, fetches and wall time."""

from __future__ import annotations

import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from sector_analyst.config import load_settings


class BudgetExceeded(Exception):
    def __init__(self, scope: str, what: str, company_id: str | None = None):
        super().__init__(f"{scope} budget exceeded: {what}")
        self.scope, self.what, self.company_id = scope, what, company_id


_KIND_LIMIT = {"llm": "max_llm_calls", "search": "max_searches", "fetch": "max_fetches"}


@dataclass
class _Counter:
    cost: float = 0.0
    tokens: int = 0
    calls: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    started: float = field(default_factory=time.monotonic)


class Budget:
    """Check (`reserve`) before every external call, then `charge` the actual cost."""

    def __init__(
        self,
        max_cost_usd: float | None = None,
        clock: Any = time.monotonic,
        spent_cost: float = 0.0,
        spent_by_company: dict[str, float] | None = None,
        calls_by_company: dict[str, dict[str, int]] | None = None,
        run_calls: dict[str, int] | None = None,
        on_reserve: Any = None,
    ):
        b = load_settings().guardrails.budget
        self.run_limits = b.per_run.model_copy()
        if max_cost_usd is not None:
            self.run_limits.max_cost_usd = max_cost_usd
        self.co_limits = b.per_company
        self.clock = clock
        self._lock = threading.Lock()
        self.run = _Counter(cost=spent_cost, started=clock())
        self.run.calls.update(run_calls or {})  # resume: run caps continue (a call in flight at a kill counts twice)
        self.on_reserve = on_reserve
        self.companies: dict[str, _Counter] = defaultdict(lambda: _Counter(started=clock()))
        for cid, c in (spent_by_company or {}).items():
            if cid:
                self.companies[cid] = _Counter(cost=c, started=clock())
        for cid, calls in (calls_by_company or {}).items():  # resume: per-company caps continue where they were
            self.companies[cid].calls.update(calls)
        self.stopped = False

    def start_company(self, company_id: str, reset: bool = False) -> None:
        """Restart the company's wall clock; reset=True also zeroes its counters (a company restarting from scratch
        on resume must take the same path as in a cold run)."""
        with self._lock:
            if reset:
                self.companies[company_id] = _Counter(started=self.clock())
            else:
                self.companies[company_id].started = self.clock()

    def calls_of(self, company_id: str) -> dict[str, int]:
        with self._lock:
            return dict(self.companies[company_id].calls)

    def _check(self, scope: str, ctr: _Counter, limits: Any, kind: str, est: float, cid: str | None) -> None:
        if ctr.cost + est > limits.max_cost_usd + 1e-12:
            raise BudgetExceeded(scope, "max_cost_usd", cid)
        lim_name = _KIND_LIMIT.get(kind)
        lim = getattr(limits, lim_name, None) if lim_name else None
        if lim is not None and ctr.calls[kind] + 1 > lim:
            raise BudgetExceeded(scope, lim_name or kind, cid)
        wall = (limits.max_wall_minutes * 60) if limits.max_wall_minutes else limits.max_wall_seconds
        if wall and self.clock() - ctr.started > wall:
            raise BudgetExceeded(scope, "wall_time", cid)

    def reserve(self, company_id: str | None, kind: str, est_cost: float = 0.0) -> None:
        with self._lock:
            if self.stopped:
                raise BudgetExceeded("run", "stopped", company_id)
            try:
                self._check("run", self.run, self.run_limits, kind, est_cost, company_id)
            except BudgetExceeded:
                self.stopped = True
                raise
            if company_id:
                self._check("company", self.companies[company_id], self.co_limits, kind, est_cost, company_id)
            self.run.calls[kind] += 1
            if company_id:
                self.companies[company_id].calls[kind] += 1
            if self.on_reserve is not None:
                self.on_reserve(kind)

    def charge(self, company_id: str | None, cost: float, tokens: int = 0) -> None:
        with self._lock:
            self.run.cost += cost
            self.run.tokens += tokens
            if company_id:
                self.companies[company_id].cost += cost
                self.companies[company_id].tokens += tokens

    def remaining(self, company_id: str, kind: str) -> int:
        """Calls of `kind` still allowed for this company (and the run)."""
        lim_name = _KIND_LIMIT[kind]
        with self._lock:
            left = []
            co = getattr(self.co_limits, lim_name, None)
            if co is not None:
                left.append(co - self.companies[company_id].calls[kind])
            rl = getattr(self.run_limits, lim_name, None)
            if rl is not None:
                left.append(rl - self.run.calls[kind])
            return max(0, min(left)) if left else 10**9

    def remaining_run_usd(self) -> float:
        return self.run_limits.max_cost_usd - self.run.cost
