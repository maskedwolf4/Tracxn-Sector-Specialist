"""Common agent contract: agents never raise to the graph."""

from __future__ import annotations

import functools
import traceback
from collections.abc import Callable
from typing import Any

from sector_analyst.guardrails.budget import BudgetExceeded
from sector_analyst.models.schemas import AgentResult


def agent_guard(stage: str) -> Callable[[Callable[..., AgentResult]], Callable[..., AgentResult]]:
    """Convert any exception into AgentResult(status=failed|skipped_budget) and log it to the ledger."""

    def deco(fn: Callable[..., AgentResult]) -> Callable[..., AgentResult]:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> AgentResult:
            ctx = kwargs.get("ctx") or next((a for a in args if hasattr(a, "ledger")), None)
            cid = kwargs.get("company_id")
            try:
                return fn(*args, **kwargs)
            except BudgetExceeded as e:
                if ctx is not None:
                    ctx.event("BUDGET_EXCEEDED", str(e), company_id=cid or e.company_id, stage=stage, level="warning")
                return AgentResult(status="skipped_budget", reason_codes=["BUDGET_EXCEEDED"], degraded=True)
            except Exception as e:  # noqa: BLE001 - the contract is to never raise
                if ctx is not None:
                    ctx.event(
                        "AGENT_ERROR",
                        f"{type(e).__name__}: {e}\n{traceback.format_exc()[-1500:]}",
                        company_id=cid,
                        stage=stage,
                        level="error",
                    )
                return AgentResult(status="failed", reason_codes=["PROVIDER_FAILURE"], degraded=True)

        wrapper.__agent_guarded__ = True  # type: ignore[attr-defined]
        return wrapper

    return deco
