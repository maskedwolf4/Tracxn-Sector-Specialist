from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from sector_analyst.guardrails.budget import Budget
from sector_analyst.resilience.retry import ProviderError
from sector_analyst.runtime import RunContext
from sector_analyst.store.ledger import Ledger
from sector_analyst.tools.llm import LLMResponse

FIXTURES = Path(__file__).parent / "fixtures"


class ScriptedLLM:
    """Test double: returns queued responses or raises queued ProviderErrors, recording calls."""

    def __init__(self, script: list[Any] | Callable[..., Any]):
        self.script = script
        self.calls: list[dict[str, Any]] = []

    def complete(self, model: str, system: str, user: str, **kw: Any) -> LLMResponse:
        self.calls.append({"model": model, "system": system, "user": user, **kw})
        item = self.script(model, system, user, **kw) if callable(self.script) else self.script.pop(0)
        if isinstance(item, ProviderError):
            raise item
        text = item if isinstance(item, str) else json.dumps(item)
        return LLMResponse(text, 100, 50)


@pytest.fixture
def make_ctx(tmp_path: Path):
    def _make(**kw: Any) -> RunContext:
        ledger = Ledger(tmp_path / "ledger.db")
        budget = kw.pop("budget", None) or Budget(max_cost_usd=kw.pop("max_cost", None))
        ctx = RunContext(run_id=kw.pop("run_id", "test-run"), ledger=ledger, budget=budget, mode="mock",
                         sleep=lambda s: None, **kw)
        ledger.create_run(ctx.run_id, "h", "c", ctx.mode, {})
        return ctx

    return _make
